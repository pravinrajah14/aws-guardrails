"""Version-bound drafts, scoped feedback and interpreter-confirmed clarification."""
import copy
import hashlib
import json
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

import engine
import evidence
import verifier
import workflow


class AuthoringService:
    def __init__(self, output=None, cache_size=64, ttl=1800):
        self.output = Path(output or Path(engine.HERE) / 'authoring-runs')
        self.cache_size, self.ttl = cache_size, ttl
        self.cache, self.drafts, self.questions = OrderedDict(), OrderedDict(), {}
        self.lock = threading.RLock()

    def dependencies(self, scope):
        schema = engine.read_schema()
        selection = evidence.select(engine.load('records.json', []), scope, schema['version'])
        paths = [Path(engine.HERE) / name for name in
                 ('engine.py', 'heads.py', 'evidence.py', 'contract.py', 'authoring.py', 'verifier.py')]
        paths += [Path(engine.CTX) / name for name in
                  ('records.json', 'schema.cedarschema', 'tools_list.json', 'glossary.json', 'heads_params.json')]
        hashes = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths if path.exists()}
        dogwood = Path(engine.DOGWOOD)
        if dogwood.is_file():
            hashes['dogwood_binary'] = hashlib.sha256(dogwood.read_bytes()).hexdigest()
        return evidence.digest({'files': hashes, 'scope': scope, 'selection': selection,
                                'model': engine.CHAT_MODEL, 'model_host': engine.OLLAMA,
                                'solver_scope': verifier.SCOPE})

    def _save(self, category, identity, data):
        folder = self.output / category
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / (identity + '.json')).open('x') as stream:
            json.dump(data, stream, indent=2, allow_nan=False)

    def _session(self, identity, revision=None):
        draft = self.drafts.get(identity)
        if not draft or time.monotonic() - draft['created'] > self.ttl:
            raise ValueError('Draft expired. Read the rule again.')
        if revision is not None and (type(revision) is not int or revision != draft['revision']):
            raise ValueError('This draft has changed. Use its latest revision.')
        if draft['dependency_key'] != self.dependencies(draft['scope']):
            raise ValueError('Context, schema or implementation changed. Read the rule again.')
        return draft

    def _response(self, draft):
        result = copy.deepcopy(draft['result'])
        result.update(draft_id=draft['id'], revision=draft['revision'],
                      dependency_key=draft['dependency_key'], regressions=copy.deepcopy(draft['regressions']))
        return result

    def start(self, sentence, scope=None):
        if not isinstance(sentence, str) or not 0 < len(sentence.strip()) <= 4000:
            raise ValueError('Enter a rule between 1 and 4000 characters.')
        sentence, scope = sentence.strip(), evidence.scope_for(scope)
        start = time.perf_counter()
        dependency = self.dependencies(scope)
        key = evidence.digest({'sentence': sentence, 'dependency': dependency})
        with self.lock:
            cached = self.cache.get(key)
            hit = cached is not None and time.monotonic() - cached['created'] < self.ttl
            result = copy.deepcopy(cached['result']) if hit else None
            if hit:
                self.cache.move_to_end(key)
        if not hit:
            result = engine.read_rule(sentence, scope)
        if self.dependencies(scope) != dependency:
            raise ValueError('Context changed while creating the draft. Read it again.')
        result['cache'] = {'hit': hit, 'model_called': not hit and result['classification'].get('source') == 'model'}
        result['timing']['request_total'] = round(time.perf_counter() - start, 4)
        identity = uuid.uuid4().hex
        draft = {'id': identity, 'created': time.monotonic(), 'revision': 0, 'sentence': sentence,
                 'scope': scope, 'dependency_key': dependency, 'result': result,
                 'resolutions': {}, 'regressions': []}
        with self.lock:
            if not hit and result['classification'].get('source') == 'grammar':
                self.cache[key] = {'created': time.monotonic(), 'result': copy.deepcopy(result)}
                while len(self.cache) > self.cache_size:
                    self.cache.popitem(last=False)
            self.drafts[identity] = draft
            while len(self.drafts) > self.cache_size * 2:
                expired_id, _ = self.drafts.popitem(last=False)
                self.questions = {k: v for k, v in self.questions.items() if v['draft_id'] != expired_id}
            response = self._response(draft)
        self._save('drafts', identity, response)
        return response

    def answer(self, identity, revision, key, value):
        start = time.perf_counter()
        with self.lock:
            draft = self._session(identity, revision)
            decision = next((d for d in draft['result']['decisions'] if d['key'] == key and d['status'] == 'open'), None)
            if not decision or not any(evidence.canonical(c['value']) == evidence.canonical(value)
                                       for c in decision['candidates']):
                raise ValueError('Choose a currently offered unresolved decision.')
            resolutions = {**draft['resolutions'], key: value}
            result = engine.read_rule(draft['sentence'], draft['scope'],
                                      classification=draft['result']['classification'], resolutions=resolutions)
            if draft['dependency_key'] != self.dependencies(draft['scope']):
                raise ValueError('Context changed while answering. Read the rule again.')
            for regression in draft['regressions']:
                if result['policy'] and verifier.replay(result['policy'], regression['case']) != regression['expected_allow']:
                    raise ValueError('This choice contradicts a previously confirmed example.')
            result['cache'] = {'hit': False, 'model_called': False, 'classification_reused': True}
            result['timing']['request_total'] = round(time.perf_counter() - start, 4)
            if result['policy']:
                for regression in draft['regressions']:
                    regression['passed'] = True
            draft.update(result=result, resolutions=resolutions, revision=draft['revision'] + 1)
            response = self._response(draft)
            self._save('answers', uuid.uuid4().hex, {'decision': key, 'value': value, 'scope_of_answer': 'this draft only', 'draft': response})
            return response

    def question(self, identity, revision, key):
        with self.lock, workflow.LOCK:
            draft = self._session(identity, revision)
            result = draft['result']
            decision = next((d for d in result['decisions'] if d['key'] == key and d['status'] == 'open'), None)
            if not decision or len(decision['candidates']) < 2:
                raise ValueError('Two offered interpretations are required.')
            if any(k != key for k in result['open']):
                return {'status': 'resolve_other_decisions', 'reason': 'Resolve the other open decisions before isolating this one.'}
            if result.get('issues'):
                return {'status': 'needs_review', 'reason': 'Resolve requirement or representation issues first.'}
            candidates = [copy.deepcopy(result['form']) for _ in decision['candidates']]
            for form, candidate in zip(candidates, decision['candidates']):
                form[key] = candidate['value']
            try:
                comparison = None
                for index, left in enumerate(candidates):
                    for right in candidates[index+1:]:
                        comparison = verifier.find_disagreement(left, right)
                        if comparison['status'] != 'bounded_model_equivalent':
                            break
                    if comparison and comparison['status'] != 'bounded_model_equivalent':
                        break
            except (ValueError, KeyError, TypeError) as error:
                return {'status': 'unsupported', 'reason': str(error), 'scope': verifier.SCOPE}
            if comparison['status'] != 'disagreement':
                return comparison
            verdicts = [verifier.replay(verifier.compile_form(form), comparison['case']) for form in candidates]
            question_id = uuid.uuid4().hex
            question = {**comparison, 'question_id': question_id, 'draft_id': identity,
                        'revision': revision, 'decision': key, 'candidates': candidates,
                        'candidate_verdicts': verdicts,
                        'dependency_key': draft['dependency_key'], 'status': 'needs_answer',
                        'scope_of_answer': 'the stored example and this draft; no new organizational convention'}
            self._save('questions', question_id, question)
            self.questions[question_id] = copy.deepcopy(question)
            return question

    def answer_question(self, question_id, allow):
        if type(allow) is not bool:
            raise ValueError('Answer must be allow or block.')
        with self.lock, workflow.LOCK:
            question = self.questions.get(question_id)
            if not question:
                raise ValueError('Unknown or expired question.')
            if 'answer' in question:
                if question['answer'] != allow:
                    raise ValueError('Conflicting answer to the same stored example.')
                return self._response(self._session(question['draft_id']))
            draft = self._session(question['draft_id'], question['revision'])
            remaining = [candidate for candidate, verdict in zip(question['candidates'], question['candidate_verdicts'])
                         if verdict == allow]
            if not remaining:
                raise ValueError('No represented interpretation matches this answer.')
            previous = copy.deepcopy(draft)
            if len(remaining) == 1:
                value = remaining[0][question['decision']]
                response = self.answer(draft['id'], draft['revision'], question['decision'], value)
                if not response['policy'] or verifier.replay(response['policy'], question['case']) != allow:
                    self.drafts[draft['id']] = previous
                    raise ValueError('Selected interpretation did not reproduce the confirmed answer.')
            else:
                values = {evidence.canonical(form[question['decision']]) for form in remaining}
                decision = next(d for d in draft['result']['decisions'] if d['key'] == question['decision'])
                decision['candidates'] = [c for c in decision['candidates'] if evidence.canonical(c['value']) in values]
                decision['why'] = f'The confirmed example leaves {len(values)} interpretations. Another question or an explicit choice is needed.'
                draft['revision'] += 1
            regression = {'question_id': question_id, 'case': question['case'], 'expected_allow': allow,
                          'source': 'explicit answer to stored Dogwood-confirmed witness',
                          'remaining_interpretations': len(remaining), 'passed': bool(draft['result']['policy'])}
            draft['regressions'].append(regression)
            question['answer'] = allow
            self._save('regressions', question_id, regression)
            self._save('question-answers', question_id, {'answer': allow, 'draft': self._response(draft)})
            return self._response(draft)

    def promote(self, identity, revision, key, replace_ids, approved_by):
        with self.lock, engine.ANSWER_LOCK:
            draft = self._session(identity, revision)
            if not isinstance(approved_by, str) or not approved_by.strip():
                raise ValueError('Name the local reviewer approving this convention.')
            decision = next((d for d in draft['result']['decisions']
                             if d['key'] == key and d['source'] == 'author_answer'), None)
            if not decision or draft['result']['status'] != 'draft_ready':
                raise ValueError('Only an explicit answer in a valid draft can be promoted.')
            if not isinstance(replace_ids, list) or any(not isinstance(i, str) for i in replace_ids):
                raise ValueError('List the convention IDs being explicitly superseded.')
            form = draft['result']['form']
            selection = draft['result']['evidence_selection']
            cue = draft['result']['facts'].get('vague_time', {}).get('word') if key == 'window' else None
            applicable = {r['id'] for r in selection['eligible']
                          if r['kind'] == 'convention' and evidence.matches(r, form, key, cue)}
            if set(replace_ids) != applicable:
                raise ValueError('Explicitly list every applicable convention this decision replaces.')
            records = engine.load('records.json', [])
            identity = 'confirmed-' + uuid.uuid4().hex
            applies = {k: form[k] for k in ('rule_type', 'action', 'applies_when') if k in form}
            related = engine.RELATED.get(form['rule_type'])
            if related:
                applies[related] = form[related]
            record = {'id': identity, 'source_id': 'local-approval/' + identity, 'version': '1',
                      'kind': 'convention', **draft['scope'], 'schema_version': engine.read_schema()['version'],
                      'review_status': 'approved', 'approved_by': approved_by.strip(),
                      'effective_from': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                      'title': 'Explicitly confirmed ' + key + ' convention', 'values': {key: decision['value']},
                      'applies_to': applies, 'cues': {key: cue} if cue else {}, 'supersedes': replace_ids,
                      'origin': {'draft_id': draft['id'], 'sentence': draft['sentence'],
                                 'note': 'Local prototype approval; no production identity authentication'}}
            records.append(record)
            engine.save('records.json', records)
            self._save('promotions', identity, record)
            return {'status': 'convention_saved', 'record': record, 'requires_reread': True}

    def compare(self, identity, revision, reference):
        with self.lock, workflow.LOCK:
            draft = self._session(identity, revision)
            result = workflow.from_draft(self._response(draft), reference)
            result['authoring_draft_id'] = identity
            result['authoring_revision'] = revision
            return result


service = AuthoringService()
