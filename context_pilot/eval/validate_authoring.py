"""Evidence-gate ablation, independent behavioral probes and scoped latency samples."""
import argparse
import copy
import hashlib
import importlib.util
import json
import math
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import authoring
import engine
import evidence
import verifier

SENTENCE = 'Only refund if a manager approved it recently.'
SCOPE = evidence.DEFAULT_SCOPE


def quantiles(values):
    ordered = sorted(values)
    return {'n': len(values), 'p50_ms': round(ordered[(len(ordered)-1)//2] * 1000, 2),
            'p95_ms': round(ordered[math.ceil(.95*len(ordered))-1] * 1000, 2),
            'min_ms': round(ordered[0] * 1000, 2), 'max_ms': round(ordered[-1] * 1000, 2)}


def ablation():
    path = ROOT / 'eval/2026-10-29-evidence/legacy_heads.py'
    spec = importlib.util.spec_from_file_location('frozen_legacy_heads', path)
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    schema = engine.read_schema()
    params = engine.load('heads_params.json')
    original = engine.load('library.json')[0]
    query = {**original['form'], 'evidence_role': None}
    good = []
    for index in range(4):
        good.append({'id': 'good-'+str(index), 'source_id': 'good/'+str(index), 'version': '1',
                     **SCOPE, 'kind': 'convention', 'review_status': 'approved',
                     'approved_by': 'synthetic experiment curator', 'effective_from': '2026-01-01T00:00:00Z',
                     'schema_version': schema['version'], 'applies_to': {'rule_type': 'prerequisite',
                     'action': 'IssueRefund', 'evidence_action': 'RequestApproval'}, 'values': {'evidence_role': 'director'}})
    bad = {**copy.deepcopy(good[0]), 'id': 'other', 'source_id': 'other', 'values': {'evidence_role': 'manager'}}
    scenarios = [('clean', good, 'director')]
    for name, change in [('foreign', {'organization': 'other-company'}), ('expired', {'effective_until': '2020-01-01T00:00:00Z'}),
                         ('unreviewed', {'review_status': 'pending'}), ('incompatible_schema', {'schema_version': 'old'}),
                         ('example_only', {'kind': 'example'})]:
        record = {**copy.deepcopy(bad), **change}
        scenarios.append((name, good + [copy.deepcopy(record) for _ in range(100)], 'director'))
    scenarios.append(('duplicate_conflict', good + [copy.deepcopy(bad) for _ in range(100)], None))
    replacement = copy.deepcopy(good)
    replacement[0]['supersedes'] = ['other']
    scenarios.append(('superseded', replacement + [copy.deepcopy(bad) for _ in range(100)], 'director'))
    rows = []
    real_load = engine.load
    for name, records, expected in scenarios:
        library = []
        for record in records:
            value = record['values']['evidence_role']
            form = {**original['form'], 'evidence_role': value}
            sentence = original['sentence'].replace('manager', value)
            library.append({**record, 'sentence': sentence, 'form': form})
        def load(filename, default=None):
            if filename == 'library.json':
                return library
            if filename == 'answers.json':
                return []
            return real_load(filename, default)
        with patch.object(engine, 'load', side_effect=load):
            before = legacy.live_decide(query, 'evidence_role', None, schema, params)
        after = evidence.decision(evidence.select(records, SCOPE, schema['version']), query, 'evidence_role')
        before_value = before['value'] if before['settled'] else None
        after_value = after['value'] if after['settled'] else None
        rows.append({'case': name, 'expected_settlement': expected, 'old_settlement': before_value,
                     'new_settlement': after_value, 'old_pass': before_value == expected,
                     'new_pass': after_value == expected, 'old_support': before['p_top'],
                     'new_support': after['p_top'], 'records': records})
    return rows


def refund_case(approved_amount=40, requested_amount=40, refund_amount=40, order='o', role='manager', approved=True, age=100, response=True):
    inp = {'order_id': order, 'amount': requested_amount}
    history = [{'time': 100000-age-1, 'action': 'RequestApproval', 'kind': 'request', 'input': inp, 'output': None, 'request_id': 'a'}]
    if response:
        history.append({'time': 100000-age, 'action': 'RequestApproval', 'kind': 'response', 'input': inp,
                        'output': {'approved': approved, 'approver_role': role, 'approved_amount': approved_amount}, 'request_id': 'a'})
    return {'history': history, 'request': {'time': 100000, 'action': 'IssueRefund', 'kind': 'request',
            'input': {'order_id': 'o', 'amount': refund_amount, 'customer': 'c'}, 'output': None, 'request_id': 'r'}}


def behavior(policy, amount=40, threshold=None):
    def case(**changes):
        return refund_case(**{'approved_amount': amount, 'requested_amount': amount, 'refund_amount': amount, **changes})
    cases = [('matching', case(), True), ('different_order', case(order='other'), False),
             ('wrong_role', case(role='support'), False), ('rejected', case(approved=False), False),
             ('request_only', case(response=False), False),
             ('different_approved_amount', case(approved_amount=amount-15), False),
             ('refund_actual_approved_amount', case(approved_amount=amount-15, refund_amount=amount-15), True),
             ('three_hours', case(age=10800), True), ('window_boundary', case(age=86400), True),
             ('expired', case(age=86401), False),
             ('approval_request_amount_is_not_authority', case(requested_amount=amount+35), True)]
    if threshold is not None:
        for value, expected in [(threshold-1, True), (threshold, False), (threshold+1, False)]:
            trace = case(refund_amount=value)
            trace['history'] = []
            cases.append(('without_approval_at_'+str(value), trace, expected))
    return [{'case': name, 'expected': expected, 'actual': verifier.replay(policy, case), 'trace': case}
            for name, case, expected in cases]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--with-model', action='store_true')
    args = parser.parse_args()
    output = ROOT / 'eval/2026-10-29-evidence' / datetime.now(timezone.utc).strftime('run-%Y%m%dT%H%M%S%fZ')
    output.mkdir(parents=True)
    start = time.perf_counter()
    rows = ablation()
    with tempfile.TemporaryDirectory() as folder:
        service = authoring.AuthoringService(Path(folder) / 'runs')
        uncached, cached, update, questions = [], [], [], []
        for _ in range(30):
            service.cache.clear()
            t = time.perf_counter(); draft = service.start(SENTENCE); uncached.append(time.perf_counter()-t)
            t = time.perf_counter(); service.start(SENTENCE); cached.append(time.perf_counter()-t)
        probes = behavior(draft['policy'])
        conflict_scope = {'organization': 'conflict-demo', 'environment': 'production'}
        for _ in range(20):
            draft = service.start(SENTENCE, conflict_scope)
            t = time.perf_counter(); service.answer(draft['draft_id'], 0, 'window', '24h'); update.append(time.perf_counter()-t)
        for _ in range(10):
            draft = service.start(SENTENCE, conflict_scope)
            t = time.perf_counter(); q = service.question(draft['draft_id'], 0, 'window'); questions.append(time.perf_counter()-t)
            assert q['runtime_confirmed'] and q['status'] == 'needs_answer', q
        models = []
        if args.with_model:
            for sentence, threshold in [("Refunds of $500 or more require manager approval granted for the same order recently.", 500),
                                        ("A refund may proceed only after a manager has approved that same refund recently.", None),
                                        ("Reimbursements need a manager's approval from recently for that same order.", None)]:
                t = time.perf_counter(); result = service.start(sentence)
                elapsed = round((time.perf_counter()-t)*1000, 2)
                expected = {'rule_type': 'prerequisite', 'action': 'IssueRefund', 'evidence_action': 'RequestApproval',
                            'evidence_outcome': 'outcome', 'evidence_role': 'manager', 'same_item': ['order_id'],
                            'evidence_bindings': {'approved_amount': 'amount'}, 'window': '24h',
                            'unrestricted': 'allowed', 'evidence_min': None,
                            'applies_when': {'field': 'amount', 'op': '>=', 'value': threshold} if threshold else None}
                model_probes = behavior(result['policy'], 600 if threshold else 40, threshold) if result['status'] == 'draft_ready' else []
                models.append({'sentence': sentence, 'elapsed_ms': round((time.perf_counter()-t)*1000, 2),
                               'status': result['status'], 'model_called': result['cache']['model_called'],
                               'expected_form': expected, 'form_matches': result['form'] == expected,
                               'authoring_elapsed_ms': elapsed, 'behavioral_probes': model_probes, 'result': result})
    summary = {'evidence_cases': len(rows), 'old_evidence_checks_passed': sum(r['old_pass'] for r in rows),
               'new_evidence_checks_passed': sum(r['new_pass'] for r in rows),
               'behavioral_probes': len(probes), 'behavioral_probes_passed': sum(r['expected']==r['actual'] for r in probes),
               'latency': {'uncached_supported_grammar': quantiles(uncached), 'cached_supported_grammar': quantiles(cached),
                           'structured_answer': quantiles(update), 'solver_question': quantiles(questions)},
               'model_smoke_tests': [{'sentence': r['sentence'], 'status': r['status'], 'elapsed_ms': r['elapsed_ms'],
                                      'authoring_elapsed_ms': r['authoring_elapsed_ms'], 'model_called': r['model_called'],
                                      'form_matches': r['form_matches'], 'probes_passed': sum(x['actual']==x['expected'] for x in r['behavioral_probes']),
                                      'probes': len(r['behavioral_probes'])} for r in models],
               'elapsed_seconds': round(time.perf_counter()-start, 2),
               'limits': ['Synthetic fixtures; not an AWS comparison or independent user study.',
                          'Evidence ablation isolates the old settlement gate, using the current parser/schema for both arms.',
                          'Latency is local sequential wall time with warm OS caches; includes file audit writes, not browser rendering.',
                          'Grammar/model routes are reported separately. No production or concurrent-load latency guarantee.',
                          'Behavioral expectations are fixture requirements, not proof of unrestricted language interpretation.'],
               'source_sha256': {name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
                                 for name in ['engine.py','local_http.py','evidence.py','authoring.py','verifier.py','workflow.py','heads.py','contract.py',
                                              'server.py','static/app.js','static/app.css','static/workflow.js','static/index.html',
                                              'test_evidence.py','test_authoring.py','test_contract.py','test_workflow.py','README.md',
                                              'eval/validate_authoring.py','eval/2026-10-29-evidence/legacy_heads.py']}}
    (output/'results.json').write_text(json.dumps({'summary': summary,'evidence': rows,'behavior': probes,'model': models}, indent=2))
    (output/'summary.json').write_text(json.dumps(summary, indent=2))
    sources = output / 'source'; sources.mkdir()
    for name in summary['source_sha256']:
        target = sources / name; target.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(ROOT/name, target)
    shutil.copytree(ROOT/'context', sources/'context')
    latency = '\n'.join(f"| {name.replace('_',' ')} | {v['n']} | {v['p50_ms']} | {v['p95_ms']} |" for name,v in summary['latency'].items())
    report = f"""# Private context-engine validation

Evidence gate: old {summary['old_evidence_checks_passed']}/{len(rows)}, updated {summary['new_evidence_checks_passed']}/{len(rows)} synthetic contract checks. These are targeted stress cases, not general accuracy percentages.

Generated policy: {summary['behavioral_probes_passed']}/{len(probes)} independently specified refund histories matched their expected Dogwood verdicts.

| Local path | Samples | p50 ms | p95 ms |
|---|---:|---:|---:|
{latency}

Uncached means the application result cache was cleared; it does not mean cold process, cold model or cold OS. Grammar and structured answers make no model calls. Solver measurements include interpreter confirmation. These measurements exclude browser rendering and concurrent load.

## Model-assisted smoke tests

""" + '\n'.join(f"- {r['status']} · form matches: {r['form_matches']} · {r['authoring_elapsed_ms']} ms authoring · {len(r['behavioral_probes'])} behavioral probes · {r['sentence']}" for r in models) + '\n\n## Interpretation limits\n\n' + '\n'.join('- '+v for v in summary['limits']) + '\n'
    (output/'REPORT.md').write_text(report)
    print(json.dumps(summary, indent=2));print('Saved:',output)
    assert all(r['new_pass'] for r in rows)
    assert all(r['expected'] == r['actual'] for r in probes)
    assert all(r['form_matches'] and all(p['expected']==p['actual'] for p in r['behavioral_probes']) for r in models)


if __name__ == '__main__':
    main()
