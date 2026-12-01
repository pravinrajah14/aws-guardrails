"""Part 2 integration and safety tests; real Z3 and real Dogwood."""
import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import engine,verifier,workflow

class WorkflowTests(unittest.TestCase):
    def test_planted_semantic_errors_have_real_runtime_counterexamples(self):
        for key,mutations in workflow.MUTATIONS.items():
            for mutation in mutations:
                if mutation=='none':continue
                with self.subTest(reference=key,mutation=mutation):
                    result=verifier.find_disagreement(workflow.demo_candidate(key,mutation),workflow.reference(key)['form'])
                    self.assertEqual(result['status'],'disagreement',result)
                    self.assertTrue(result['runtime_confirmed'])
                    self.assertNotEqual(result['left_allow'],result['right_allow'])

    def test_canonical_reference_passes_bounded_and_runtime_checks(self):
        for ref in workflow.REFERENCES.values():
            with self.subTest(reference=ref['id']):
                r=verifier.verify(ref['form'],ref['form'],authority='test reference')
                self.assertEqual(r['status'],'checks_passed_in_scope',r)
                self.assertGreater(r['conformance']['checked'],0)

    def test_repair_creates_and_replays_counterexample_regressions(self):
        r=workflow.run_demo('refund_approval','multiple',save=False)
        self.assertEqual(r['status'],'checks_passed_in_scope',r)
        self.assertEqual(r['repairs'],1)
        self.assertTrue(r['regressions'])
        self.assertTrue(all(x['passed'] for x in r['regressions']))
        self.assertEqual(r['form'],workflow.REFUNDS)
        self.assertEqual([s['kind'] for s in r['steps']],['verify','repair','verify'])

    def test_zero_budget_stops_without_repair(self):
        r=workflow.run_demo('refund_limit','count_completed',save=False,max_repairs=0)
        self.assertEqual(r['status'],'repair_budget_exhausted')
        self.assertEqual(r['repairs'],0)

    def test_no_authority_no_automatic_settlement(self):
        r=workflow.repair(workflow.REFUNDS,workflow.REFUNDS,None)
        self.assertEqual(r['status'],'needs_reference')
        self.assertEqual(verifier.verify(workflow.REFUNDS)['status'],'needs_reference')

    def test_raw_policy_cannot_claim_a_different_form(self):
        f=workflow.demo_candidate('refund_amount','inverted')
        bad=verifier.compile_form(f)
        r=verifier.verify(workflow.AMOUNT,workflow.AMOUNT,bad,'external reference')
        self.assertEqual(r['status'],'policy_form_mismatch')
        fixed=workflow.repair(workflow.AMOUNT,workflow.AMOUNT,'external reference',bad)
        self.assertEqual(fixed['status'],'checks_passed_in_scope')
        self.assertTrue(fixed['steps'][1]['recompile'])

    def test_unknown_is_never_a_pass(self):
        with patch.object(verifier,'find_disagreement',return_value={'status':'unknown','reason':'timeout'}):
            r=workflow.run_demo('refund_approval','none',save=False)
        self.assertEqual(r['status'],'unknown')
        self.assertFalse(any(s['kind']=='repair' for s in r['steps']))

    def test_encoding_mismatch_stops_instead_of_repairing(self):
        with patch.object(verifier,'find_disagreement',return_value={'status':'encoding_mismatch'}):
            r=workflow.run_demo('refund_approval','window',save=False)
        self.assertEqual(r['status'],'encoding_mismatch')
        self.assertEqual(r['repairs'],0)

    def test_unsupported_scope_does_not_look_verified(self):
        f={**workflow.REFUNDS,'action':'Deploy'}
        r=verifier.verify(f,workflow.REFUNDS,authority='external reference')
        self.assertEqual(r['status'],'unsupported')
        f={**workflow.REFUNDS,'window':'72h'}
        self.assertEqual(verifier.verify(f,workflow.REFUNDS,authority='external reference')['status'],'unsupported')

    def test_completed_quota_is_exhausted_at_the_boundary(self):
        fixture=json.loads((Path(__file__).parent/'eval/part2-validation/count-off-by-one-counterexample.json').read_text())
        policy=verifier.compile_form(fixture['form'])
        self.assertFalse(verifier.replay(policy,fixture['case']))
        w=verifier.World();expr=w.allows(fixture['form'])
        # A new refund must be blocked after one counted completion at max_count=1.
        w.s.add(w.q['customer']==2,w.events[0]['kind']==3,w.events[0]['customer']==2,
                w.events[1]['kind']==4,w.events[1]['customer']==2,w.events[1]['age']<=4380)
        for e in w.events[2:]:w.s.add(e['kind']==0)
        w.s.add(expr)
        self.assertEqual(w.s.check(),verifier.z3.unsat)

    def test_conditional_limits_are_explicitly_out_of_scope(self):
        f={**workflow.LIMIT,'applies_when':{'field':'amount','op':'==','value':731}}
        self.assertEqual(verifier.verify(f,workflow.LIMIT,authority='test')['status'],'unsupported')

    def test_bounded_equivalence_does_not_claim_unbounded_equivalence(self):
        a={**workflow.LIMIT,'max_count':99};b={**workflow.LIMIT,'max_count':100}
        r=verifier.find_disagreement(a,b)
        self.assertEqual(r['status'],'bounded_model_equivalent')
        self.assertEqual(r['scope']['history_events'],6)

    def test_ambiguity_question_is_generated_and_answer_is_example_scoped(self):
        a=workflow.demo_candidate('refund_approval','window');b=workflow.REFUNDS
        r=workflow.ambiguity(a,b)
        self.assertEqual(r['status'],'needs_answer')
        self.assertTrue(r['runtime_confirmed'])
        answer=workflow.ambiguity(a,b,r['right_allow'])
        self.assertEqual(answer['status'],'answer_recorded_for_example')
        self.assertEqual(answer['remaining_candidates'],['right'])
        self.assertIn('only',answer['scope_of_answer'])

    def test_answer_applies_to_stored_witness_and_contradictions_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d,patch.object(engine,'HERE',d):
            q=workflow.new_question('refund_approval','window')
            with patch.object(verifier,'find_disagreement',side_effect=AssertionError('Must not regenerate the witness')):
                answer=workflow.answer_question(q['question_id'],q['right_allow'])
            self.assertEqual(answer['regression']['case'],q['case'])
            self.assertEqual(answer['remaining_candidates'],['right'])
            self.assertEqual(workflow.answer_question(q['question_id'],not q['right_allow'])['status'],'conflicting_answer')

    def test_literal_requirements_block_reference_overwrite(self):
        draft={'status':'draft_ready','form':{**workflow.REFUNDS,'window':'1h'},'policy':'unused',
               'decisions':[{'key':'window','source':'sentence','value':'1h'}]}
        with patch.object(engine,'read_rule',return_value=draft):
            r=workflow.from_sentence('Approval must be within one hour','refund_approval',save=False)
        self.assertEqual(r['status'],'reference_conflict')
        self.assertEqual(r['conflicts'][0]['field'],'window')

    def test_denial_guidance_obtains_approval_and_same_refund_completes(self):
        r=workflow.recover(workflow.REFUNDS)
        self.assertEqual(r['status'],'completed')
        self.assertEqual(len(r['store']),1)
        calls=[s for s in r['steps'] if 'tool' in s]
        self.assertEqual([s['tool'] for s in calls],['IssueRefund','RequestApproval','IssueRefund'])
        self.assertEqual([s['allow'] for s in calls],[False,True,True])
        self.assertEqual(calls[0]['arguments'],calls[-1]['arguments'])
        self.assertTrue(r['policy_unchanged'])

    def test_invalid_external_approvals_never_write_a_refund(self):
        for mode in ['deny','wrong_amount','wrong_role']:
            with self.subTest(mode=mode):
                r=workflow.recover(workflow.REFUNDS,mode)
                self.assertEqual(r['status'],'external_requirement_unsatisfied')
                self.assertEqual(r['store'],[])
                self.assertFalse(r['steps'][-1]['allow'])
                self.assertTrue(r['policy_unchanged'])

    def test_attempt_budget_prevents_unbounded_retries(self):
        r=workflow.recover(workflow.REFUNDS,max_refund_attempts=1)
        self.assertEqual(r['status'],'attempt_budget_exhausted')
        self.assertEqual(r['store'],[])
        self.assertEqual(sum(s.get('tool')=='IssueRefund' for s in r['steps']),1)

    def test_feedback_saved_without_promoting_context(self):
        with tempfile.TemporaryDirectory() as d,patch.object(engine,'HERE',d):
            run=workflow.run_demo('refund_amount','boundary')
            saved=json.loads((Path(d)/'feedback'/(run['run_id']+'.json')).read_text())
            self.assertFalse(saved['promoted_to_context'])
            self.assertTrue(saved['regressions'][0]['passed'])

if __name__=='__main__':unittest.main(verbosity=2)
