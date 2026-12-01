"""Regression tests for unsafe inference and emission boundaries; no model needed."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import engine
import heads
from contract import input_issues


class EngineContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = engine.read_schema()

    def test_null_candidate_can_settle(self):
        r = heads.decision_details({'null': .95, '"manager"': .05}, 'evidence_role', .8, .9)
        self.assertTrue(r['settled'])
        self.assertIsNone(r['value'])

    def test_insufficient_mass_stays_open(self):
        r = heads.decision_details({'"1h"': .99, '"24h"': .01}, 'window', .8, .9, .1, .3)
        self.assertFalse(r['settled'])

    def test_prior_alone_never_settles(self):
        r = heads.decision_details({'"1h"': .99, '"24h"': .01}, 'window', .8, .9, 0, 0)
        self.assertFalse(r['settled'])

    def test_stricter_rival_requires_higher_threshold(self):
        r = heads.decision_details({'"1h"': .15, '"24h"': .85}, 'window', .8, .9)
        self.assertFalse(r['settled'])
        self.assertEqual(r['need'], .9)

    def test_limit_window_has_reverse_order(self):
        r = heads.decision_details({'"1h"': .85, '"24h"': .15}, 'window', .8, .9, rule_type='limit')
        self.assertFalse(r['settled'])

    def test_invalid_threshold_rejected(self):
        with self.assertRaises(ValueError):
            heads.decision_details({'null': 1}, 'evidence_role', .4, .9)

    def test_decimal_and_multiple_conditions_block_emission(self):
        s = 'No production refunds over $500.50.'
        problems = input_issues(s, engine.parse(s), {'action': 'IssueRefund'}, self.schema)
        self.assertGreaterEqual(len(problems), 2)

    def test_request_cannot_establish_response_role(self):
        problems = input_issues('Manager approval requested.', {}, {
            'action': 'IssueRefund', 'evidence_action': 'RequestApproval',
            'evidence_outcome': 'attempt', 'evidence_role': 'manager'}, self.schema)
        self.assertTrue(problems)

    def test_duplicate_answers_do_not_multiply_evidence(self):
        with tempfile.TemporaryDirectory() as d, patch.object(engine, 'CTX', d):
            f = {'rule_type': 'prerequisite', 'action': 'IssueRefund', 'evidence_action': 'RequestApproval'}
            def record(_):
                return engine.record_answer(f, 'window', '24h', 'Approved recently', 'recently')
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(record, range(24)))
            self.assertEqual(len(engine.load('answers.json')), 1)
            engine.record_answer(f, 'window', '1h', 'Approved recently', 'recently')
            self.assertEqual(len(engine.load('answers.json')), 2)

    def test_mixed_condition_never_reaches_validator(self):
        sentence = 'No production refunds over $500.'
        cls = {'rule_type': 'single_condition', 'action': 'IssueRefund', 'related_action': 'none'}
        with patch.object(engine, 'attend', return_value=([], None)), \
             patch.object(engine, 'classify', return_value=(cls, 0, {})), \
             patch.object(engine, 'check') as check:
            r = engine.read_rule(sentence)
        self.assertEqual(r['status'], 'needs_review')
        self.assertIsNone(r['policy'])
        check.assert_not_called()

    def test_simple_rule_validates_in_real_dogwood(self):
        form = {'rule_type': 'single_condition', 'action': 'IssueRefund', 'effect': 'block',
                'condition': {'field': 'amount', 'op': '>', 'value': 5000}}
        policy, error = engine.render(form, self.schema)
        self.assertIsNone(error)
        self.assertTrue(engine.check(policy, self.schema)['valid'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
