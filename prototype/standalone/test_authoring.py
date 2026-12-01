"""End-to-end authoring checks with real Dogwood/Z3 and isolated context files."""
import copy
import json
import shutil
import tempfile
import unittest
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import authoring
import engine
import evidence
import verifier
import workflow

SENTENCE = 'Only refund if a manager approved it recently.'
CONFLICT = {'organization': 'conflict-demo', 'environment': 'production'}


class AuthoringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(engine.CTX, self.root / 'context')
        self.context_patch = patch.object(engine, 'CTX', str(self.root / 'context'))
        self.context_patch.start()
        self.addCleanup(self.context_patch.stop)
        self.service = authoring.AuthoringService(self.root / 'runs')

    def test_complete_refund_compiles_with_response_amount_binding(self):
        result = self.service.start(SENTENCE)
        self.assertEqual(result['status'], 'draft_ready')
        self.assertEqual(result['form']['evidence_bindings'], {'approved_amount': 'amount'})
        self.assertIn('output.approved_amount: context.input.amount', result['policy'])
        self.assertEqual(result['intent']['version'], 'intent-v2')
        self.assertFalse(result['cache']['model_called'])

    def test_same_sentence_uses_organization_specific_convention(self):
        first = self.service.start(SENTENCE)
        second = self.service.start(SENTENCE, {'organization': 'second-store', 'environment': 'production'})
        self.assertEqual(first['form']['window'], '24h')
        self.assertEqual(second['form']['window'], '1h')
        self.assertEqual(second['form']['evidence_role'], 'manager')
        self.assertEqual(second['intent']['provenance']['evidence_role']['source'], 'sentence')

    def test_explicit_value_overrides_convention(self):
        result = self.service.start('Only refund if a manager approved it within the last 1 hour.')
        self.assertEqual(result['status'], 'draft_ready')
        self.assertEqual(result['form']['window'], '1h')
        self.assertEqual(result['intent']['provenance']['window']['source'], 'sentence')

    def test_explicit_any_approver_is_distinct_from_unknown_role(self):
        result = self.service.start('Only refund if any approver approved it recently.')
        self.assertEqual(result['status'], 'draft_ready')
        self.assertIsNone(result['form']['evidence_role'])
        self.assertEqual(result['intent']['provenance']['evidence_role']['status'], 'settled')

    def test_conflicting_conventions_stop_draft(self):
        result = self.service.start(SENTENCE, CONFLICT)
        self.assertEqual(result['status'], 'needs_clarification')
        self.assertEqual(result['open'], ['window'])
        self.assertIsNone(result['policy'])

    def test_no_context_leaves_omissions_open(self):
        result = self.service.start(SENTENCE, {'organization': 'empty-demo', 'environment': 'production'})
        self.assertEqual(result['status'], 'needs_clarification')
        self.assertIn('evidence_bindings', result['open'])
        self.assertIsNone(result['policy'])

    def test_answer_never_calls_model_or_silently_creates_convention(self):
        result = self.service.start(SENTENCE, CONFLICT)
        records = engine.load('records.json')
        with patch.object(engine, 'classify', side_effect=AssertionError('No reclassification')):
            answer = self.service.answer(result['draft_id'], 0, 'window', '24h')
        self.assertEqual(answer['status'], 'draft_ready')
        self.assertEqual(engine.load('records.json'), records)
        self.assertEqual(self.service.start(SENTENCE, CONFLICT)['status'], 'needs_clarification')

    def test_stale_revision_and_settled_field_edits_are_rejected(self):
        result = self.service.start(SENTENCE, CONFLICT)
        with self.assertRaises(ValueError):
            self.service.answer(result['draft_id'], 0, 'evidence_role', None)
        self.service.answer(result['draft_id'], 0, 'window', '24h')
        with self.assertRaises(ValueError):
            self.service.answer(result['draft_id'], 0, 'window', '1h')

    def test_context_change_invalidates_draft_and_cache(self):
        result = self.service.start(SENTENCE, CONFLICT)
        records = engine.load('records.json')
        records[0]['title'] += ' updated'
        engine.save('records.json', records)
        with self.assertRaises(ValueError):
            self.service.answer(result['draft_id'], 0, 'window', '24h')
        self.assertFalse(self.service.start(SENTENCE, CONFLICT)['cache']['hit'])

    def test_exact_repeat_uses_cache_but_scope_does_not_cross(self):
        self.service.start(SENTENCE)
        with patch.object(engine, 'read_rule', side_effect=AssertionError('Should reuse exact draft')):
            cached = self.service.start(SENTENCE)
        self.assertTrue(cached['cache']['hit'])
        self.assertFalse(self.service.start(SENTENCE, CONFLICT)['cache']['hit'])

    def test_question_answer_is_bound_to_stored_witness(self):
        result = self.service.start(SENTENCE, CONFLICT)
        question = self.service.question(result['draft_id'], 0, 'window')
        self.assertEqual(question['status'], 'needs_answer')
        self.assertTrue(question['runtime_confirmed'])
        with patch.object(verifier, 'find_disagreement', side_effect=AssertionError('Do not regenerate question')):
            answer = self.service.answer_question(question['question_id'], question['right_allow'])
        self.assertEqual(answer['status'], 'draft_ready')
        self.assertEqual(answer['regressions'][0]['case'], question['case'])
        self.assertEqual(verifier.replay(answer['policy'], question['case']), question['right_allow'])
        with self.assertRaises(ValueError):
            self.service.answer_question(question['question_id'], not question['right_allow'])

    def test_stale_question_does_not_overwrite_direct_answer(self):
        result = self.service.start(SENTENCE, CONFLICT)
        question = self.service.question(result['draft_id'], 0, 'window')
        self.service.answer(result['draft_id'], 0, 'window', '1h')
        with self.assertRaises(ValueError):
            self.service.answer_question(question['question_id'], question['right_allow'])

    def test_promoting_answer_requires_explicit_replacement_and_review(self):
        result = self.service.start(SENTENCE, CONFLICT)
        answer = self.service.answer(result['draft_id'], 0, 'window', '24h')
        with self.assertRaises(ValueError):
            self.service.promote(result['draft_id'], 1, 'window', [], 'Reviewer')
        ids = [r['id'] for r in answer['evidence_selection']['eligible'] if r['kind'] == 'convention' and 'window' in r['values']]
        self.service.promote(result['draft_id'], 1, 'window', ids, 'Reviewer')
        updated = self.service.start(SENTENCE, CONFLICT)
        self.assertEqual(updated['status'], 'draft_ready')
        self.assertEqual(updated['form']['window'], '24h')
        self.assertFalse(updated['cache']['hit'])

    def test_mandatory_requirement_conflict_stops_explicit_override(self):
        records = engine.load('records.json')
        requirement = copy.deepcopy(next(r for r in records if r['id'] == 'refund-recently-v2'))
        requirement.update(id='mandatory-role', source_id='requirements/role', kind='requirement',
                           cues={}, supersedes=[], values={'evidence_role': 'director'})
        records.append(requirement)
        engine.save('records.json', records)
        result = self.service.start(SENTENCE)
        self.assertEqual(result['status'], 'needs_review')
        self.assertIsNone(result['policy'])
        self.assertEqual(result['requirement_conflicts'][0]['decision'], 'evidence_role')

    def test_unavailable_model_never_emits_keyword_guessed_policy(self):
        with patch.object(engine, 'chat_json', side_effect=ConnectionError('offline')):
            result = self.service.start('Refund after compliance signoff, please.')
        self.assertEqual(result['status'], 'needs_review')
        self.assertIsNone(result['policy'])

    def test_unrestricted_model_language_is_not_cached_without_artifact_pin(self):
        classification = {'rule_type': 'single_condition', 'action': 'IssueRefund', 'related_action': 'none'}
        with patch.object(engine, 'classify', return_value=(classification, .2, {})) as classify:
            self.service.start('Never refund over $799.')
            self.service.start('Never refund over $799.')
        self.assertEqual(classify.call_count, 2)

    def test_wrong_approved_amount_is_rejected_by_policy_itself(self):
        result = self.service.start(SENTENCE)
        case = {'history': [
            {'time': 100, 'action': 'RequestApproval', 'kind': 'request', 'request_id': 'a',
             'input': {'order_id': 'o', 'amount': 40}, 'output': None},
            {'time': 101, 'action': 'RequestApproval', 'kind': 'response', 'request_id': 'a',
             'input': {'order_id': 'o', 'amount': 40},
             'output': {'approved': True, 'approver_role': 'manager', 'approved_amount': 25}}],
            'request': {'time': 102, 'action': 'IssueRefund', 'kind': 'request', 'request_id': 'r',
                        'input': {'order_id': 'o', 'customer': 'c', 'amount': 40}, 'output': None}}
        self.assertFalse(verifier.replay(result['policy'], case))
        case['request']['input']['amount'] = 25
        self.assertTrue(verifier.replay(result['policy'], case))

    def test_unsupported_matching_field_is_not_silently_dropped(self):
        form = {**workflow.REFUNDS, 'same_item': ['unknown_field']}
        policy, reason = engine.render(form, engine.read_schema())
        self.assertIsNone(policy)
        self.assertIn('matching field', reason)

    def test_emitted_bundle_has_immutable_initial_audit_record(self):
        result = self.service.start(SENTENCE)
        saved = json.loads((self.root / 'runs' / 'drafts' / (result['draft_id'] + '.json')).read_text())
        self.assertEqual(saved['policy_sha256'], result['policy_sha256'])
        self.assertEqual(saved['intent'], result['intent'])

    def test_verification_consumes_exact_artifact_without_reclassification(self):
        result = self.service.start(SENTENCE)
        with patch.object(engine, 'read_rule', side_effect=AssertionError('Do not re-author this policy')):
            compared = self.service.compare(result['draft_id'], 0, 'refund_approval')
        self.assertEqual(compared['status'], 'checks_passed_in_scope')
        self.assertEqual(compared['draft']['policy_sha256'], result['policy_sha256'])
        self.assertEqual(compared['authoring_draft_id'], result['draft_id'])

    def test_expired_draft_is_not_accepted(self):
        result = self.service.start(SENTENCE, CONFLICT)
        self.service.drafts[result['draft_id']]['created'] -= 2000
        with self.assertRaises(ValueError):
            self.service.answer(result['draft_id'], 0, 'window', '24h')

    def test_answer_cannot_change_to_unoffered_value(self):
        result = self.service.start(SENTENCE, CONFLICT)
        with self.assertRaises(ValueError):
            self.service.answer(result['draft_id'], 0, 'window', '72h')

    def test_unknown_mandatory_requirement_is_never_silently_dropped(self):
        records = engine.load('records.json')
        requirement = copy.deepcopy(records[0])
        requirement.update(id='unsupported-requirement', source_id='requirements/one-use', kind='requirement',
                           values={'approval_consumed_once': True})
        records.append(requirement)
        engine.save('records.json', records)
        result = self.service.start(SENTENCE)
        self.assertEqual(result['status'], 'needs_review')
        self.assertIsNone(result['policy'])
        self.assertEqual(result['requirement_conflicts'][0]['reason'], 'unrepresented_requirement')

    def test_binary_answer_preserves_all_consistent_interpretations(self):
        records = engine.load('records.json')
        third = copy.deepcopy(next(r for r in records if r['id'] == 'conflicting-window'))
        third.update(id='third-window', source_id='conflict-demo/third-window', values={'window': '30m'})
        records.append(third)
        engine.save('records.json', records)
        result = self.service.start(SENTENCE, CONFLICT)
        question = self.service.question(result['draft_id'], 0, 'window')
        answer = question['candidate_verdicts'].count(True) > 1
        updated = self.service.answer_question(question['question_id'], answer)
        self.assertEqual(updated['status'], 'needs_clarification')
        self.assertIsNone(updated['policy'])
        self.assertEqual(len(next(d for d in updated['decisions'] if d['key']=='window')['candidates']), 2)
        second = self.service.question(updated['draft_id'], updated['revision'], 'window')
        final = self.service.answer_question(second['question_id'], second['candidate_verdicts'][0])
        self.assertEqual(final['status'], 'draft_ready')
        self.assertEqual(len(final['regressions']), 2)
        self.assertTrue(all(r['passed'] for r in final['regressions']))
        self.assertTrue(all(verifier.replay(final['policy'], r['case']) == r['expected_allow'] for r in final['regressions']))

    def test_slow_model_request_does_not_block_supported_grammar(self):
        entered, release = threading.Event(), threading.Event()
        original = engine.classify
        def classify(sentence, items, schema):
            if sentence == 'Do not refund above $799.':
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('Test release timed out')
                return {'rule_type': 'single_condition', 'action': 'IssueRefund', 'related_action': 'none'}, 1, {}
            return original(sentence, items, schema)
        with patch.object(engine, 'classify', side_effect=classify), ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(self.service.start, 'Do not refund above $799.')
            try:
                self.assertTrue(entered.wait(1))
                fast = pool.submit(self.service.start, SENTENCE)
                self.assertEqual(fast.result(timeout=1)['status'], 'draft_ready')
            finally:
                release.set()
            self.assertEqual(slow.result()['status'], 'draft_ready')


if __name__ == '__main__':
    unittest.main()
