"""Authority and duplicate invariants, independent of language-model output."""
import copy
import unittest
from datetime import datetime, timezone

import evidence


NOW = datetime(2026, 10, 29, tzinfo=timezone.utc)
SCOPE = {'organization': 'a', 'environment': 'prod'}
FORM = {'rule_type': 'prerequisite', 'action': 'IssueRefund', 'applies_when': None}


def record(identity='one', value='24h', **changes):
    item = {'id': identity, 'source_id': identity, 'version': '1', 'kind': 'convention',
            **SCOPE, 'schema_version': 'schema-1', 'review_status': 'approved',
            'approved_by': 'test curator', 'effective_from': '2026-01-01T00:00:00Z',
            'applies_to': {'action': 'IssueRefund'}, 'values': {'window': value}}
    item.update(changes)
    return item


def decide(records, form=None):
    return evidence.decision(evidence.select(records, SCOPE, 'schema-1', NOW), form or FORM, 'window')


class EvidenceTests(unittest.TestCase):
    def test_ineligible_records_have_zero_influence(self):
        base = decide([record()])
        for change in [{'organization': 'b'}, {'environment': 'dev'}, {'review_status': 'pending'},
                       {'schema_version': 'wrong'}, {'effective_until': '2020-01-01T00:00:00Z'},
                       {'effective_from': '2030-01-01T00:00:00Z'}, {'approved_by': ''}]:
            with self.subTest(change=change):
                result = decide([record(), record('bad', '1h', **change)])
                for key in ('value', 'settled', 'mass', 'posterior'):
                    self.assertEqual(result[key], base[key])

    def test_copying_source_cannot_increase_support(self):
        original = record()
        copies = [{**original, 'id': str(i)} for i in range(100)]
        a, b = decide([original]), decide([original] + copies)
        for key in ('value', 'settled', 'mass', 'posterior', 'effective_n'):
            self.assertEqual(a[key], b[key])
        self.assertEqual(len(b['excluded']), 100)

    def test_duplicate_conflicting_source_cannot_win_majority(self):
        bad = record('conflict', '1h')
        result = decide([record(), bad] + [copy.deepcopy(bad) for _ in range(100)])
        self.assertFalse(result['settled'])
        self.assertTrue(result['conflict'])
        self.assertEqual(result['p_top'], .5)

    def test_different_content_under_same_source_version_is_excluded(self):
        result = decide([record(), record('copy', '1h', source_id='one')])
        self.assertFalse(result['settled'])
        self.assertTrue(all('inconsistent_source_version' in r['reasons'] for r in result['excluded']))

    def test_examples_never_become_conventions(self):
        result = decide([record(kind='example')])
        self.assertFalse(result['settled'])
        self.assertEqual(result['mass'], 0)
        self.assertFalse(result['evidence'][0]['can_settle'])

    def test_requirements_dominate_conventions(self):
        result = decide([record(), record('mandatory', '1h', kind='requirement')])
        self.assertEqual(result['value'], '1h')
        self.assertTrue(result['settled'])
        self.assertEqual(result['source'], 'requirement')

    def test_conflicting_requirements_never_vote(self):
        result = decide([record(kind='requirement'), record('other', '1h', kind='requirement')])
        self.assertFalse(result['settled'])

    def test_foreign_supersession_cannot_remove_local_evidence(self):
        result = decide([record(), record('foreign', '1h', organization='b', supersedes=['one'])])
        self.assertEqual(result['value'], '24h')

    def test_full_supersession_uses_current_version(self):
        result = decide([record(), record('new', '1h', version='2', supersedes=['one'])])
        self.assertEqual(result['value'], '1h')
        self.assertIn('superseded', result['excluded'][0]['reasons'])

    def test_convention_cannot_supersede_requirement(self):
        result = decide([record(kind='requirement'), record('new', '1h', supersedes=['one'])])
        self.assertEqual(result['value'], '24h')
        self.assertEqual(result['source'], 'requirement')

    def test_narrow_override_does_not_remove_broad_convention_elsewhere(self):
        narrow = record('new', '1h', supersedes=['one'], applies_to={'action': 'IssueRefund', 'applies_when': None})
        self.assertEqual(decide([record(), narrow])['value'], '1h')
        other = {**FORM, 'applies_when': {'field': 'amount', 'op': '>', 'value': 500}}
        self.assertEqual(decide([record(), narrow], other)['value'], '24h')

    def test_partial_supersession_preserves_other_decisions(self):
        old = record(values={'window': '24h', 'evidence_role': 'manager'})
        new = record('new', '1h', supersedes=['one'])
        selection = evidence.select([old, new], SCOPE, 'schema-1', NOW)
        self.assertEqual(evidence.decision(selection, FORM, 'evidence_role')['value'], 'manager')
        self.assertEqual(evidence.decision(selection, FORM, 'window')['value'], '1h')

    def test_cue_and_action_must_match(self):
        r = record(cues={'window': 'recently'})
        selection = evidence.select([r], SCOPE, 'schema-1', NOW)
        self.assertFalse(evidence.decision(selection, FORM, 'window', 'immediately')['settled'])
        self.assertFalse(evidence.decision(selection, {**FORM, 'action': 'Deploy'}, 'window', 'recently')['settled'])
        self.assertTrue(evidence.decision(selection, FORM, 'window', 'recently')['settled'])

    def test_required_value_conflicts_with_explicit_intent(self):
        selection = evidence.select([record(kind='requirement')], SCOPE, 'schema-1', NOW)
        conflicts = evidence.requirement_conflicts(selection, {**FORM, 'window': '1h'})
        self.assertEqual(conflicts[0]['decision'], 'window')

    def test_effective_until_is_exclusive(self):
        selection = evidence.select([record(effective_until=NOW.isoformat())], SCOPE, 'schema-1', NOW)
        self.assertEqual(selection['eligible'], [])

    def test_record_order_does_not_change_decision(self):
        rows = [record(), record('other', '1h')]
        self.assertEqual(decide(rows), decide(list(reversed(rows))))

    def test_malformed_dates_are_excluded(self):
        selection = evidence.select([record(effective_from='not a date')], SCOPE, 'schema-1', NOW)
        self.assertIn('invalid_effective_date', selection['excluded'][0]['reasons'])

    def test_scope_requires_both_dimensions(self):
        with self.assertRaises(ValueError):
            evidence.scope_for({'organization': 'a'})


if __name__ == '__main__':
    unittest.main()
