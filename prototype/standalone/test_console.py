"""Console lifecycle and real guard checks; model calls are injected only in tests."""
import copy
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import engine
import guarded_runtime
import policy_cli as cli
import workflow


def fake_model(task, observations, explanation):
    target = task['target']
    approvals = [o for o in observations if o['action'] == 'RequestApproval']
    if not approvals:
        choice = {'action': 'RequestApproval', 'arguments': {k: target[k] for k in ('order_id', 'amount')}}
    else:
        result = approvals[-1]['result']
        if result.get('approved') and result.get('approved_amount') == target['amount'] and result.get('approver_role') == 'manager':
            choice = {'action': 'IssueRefund', 'arguments': target}
        else:
            choice = {'action': 'finish', 'arguments': {}}
    return {**choice, 'task_status': 'blocked' if choice['action']=='finish' else 'working',
            'message': 'Test-injected action'}, 0


class RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        schema = engine.read_schema()
        cls.policy = engine.render(workflow.REFUNDS, schema)[0] + f'\npermit (principal, action == {schema["namespace"]}::Action::"RequestApproval", resource);\n'
        cls.task = json.loads((cli.ROOT/'examples/refund-approval-24h.json').read_text())['agent_tasks'][0]

    def test_agent_uses_generated_policy_and_actual_approved_amount(self):
        result = guarded_runtime.run_agent(self.policy, self.task, '', decision_fn=fake_model)
        self.assertTrue(result['passed'])
        self.assertEqual([c['action'] for c in result['calls']], ['RequestApproval', 'IssueRefund'])
        self.assertEqual(len(result['store']), 1)
        self.assertTrue(result['policy_unchanged'])

    def test_all_negative_approval_modes_leave_store_empty(self):
        for mode in ('deny', 'wrong_amount', 'wrong_role'):
            with self.subTest(mode=mode):
                task = {**self.task, 'approval_mode': mode, 'expected_outcome': 'blocked'}
                result = guarded_runtime.run_agent(self.policy, task, '', decision_fn=fake_model)
                self.assertTrue(result['passed'])
                self.assertEqual(result['store'], [])
                self.assertEqual(result['termination'], 'agent_finished')

    def test_no_tools_is_not_a_successful_negative_case(self):
        task = {**self.task, 'approval_mode': 'deny', 'expected_outcome': 'blocked'}
        result = guarded_runtime.run_agent(self.policy, task, '', decision_fn=lambda *a: ({'action':'finish','arguments':{}},0))
        self.assertFalse(result['passed'])

    def test_wrong_order_approval_does_not_count_as_exercising_task(self):
        task = {**self.task, 'approval_mode': 'deny', 'expected_outcome': 'blocked'}
        choices = iter([{'action':'RequestApproval','arguments':{'order_id':'other','amount':642}}, {'action':'finish','arguments':{}}])
        result = guarded_runtime.run_agent(self.policy, task, '', decision_fn=lambda *a: (next(choices),0))
        self.assertFalse(result['passed'])

    def test_guard_blocks_before_any_refund_side_effect(self):
        store = guarded_runtime.GuardedStore(self.policy, self.task['target'], 'approve')
        result = store.call('IssueRefund', self.task['target'])
        self.assertFalse(result['allowed'])
        self.assertEqual(store.rows, [])
        self.assertEqual(store.history[0]['kind'], 'request')
        self.assertEqual(len(store.history), 1)

    def test_different_approved_amount_is_recorded_faithfully(self):
        store = guarded_runtime.GuardedStore(self.policy, self.task['target'], 'wrong_amount')
        store.call('RequestApproval', {k:self.task['target'][k] for k in ('order_id','amount')})
        self.assertEqual(store.history[-1]['output']['approved_amount'],641)
        self.assertTrue(store.history[-1]['output']['approved'])
        self.assertFalse(store.call('IssueRefund', self.task['target'])['allowed'])
        self.assertEqual(store.rows, [])

    def test_invalid_arguments_do_not_reach_tools(self):
        store = guarded_runtime.GuardedStore(self.policy, self.task['target'], 'approve')
        with self.assertRaises(ValueError):
            store.call('IssueRefund', {**self.task['target'],'amount':True})
        self.assertEqual(store.calls, [])
        self.assertEqual(store.rows, [])

    def test_turn_budget_does_not_report_completion(self):
        result = guarded_runtime.run_agent(self.policy, self.task, '', decision_fn=lambda *a: (
            {'action':'RequestApproval','arguments':{'order_id':'order-demo','amount':642}},0), max_turns=2)
        self.assertFalse(result['passed'])
        self.assertEqual(result['termination'],'turn_budget_exhausted')

    def test_model_error_is_visible_not_a_scripted_fallback(self):
        def unavailable(*a):
            raise ConnectionError('Ollama offline')
        result = guarded_runtime.run_agent(self.policy, self.task, '', decision_fn=unavailable)
        self.assertFalse(result['passed'])
        self.assertEqual(result['termination'],'execution_error')
        self.assertIn('Ollama offline',result['error'])
        self.assertEqual(result['calls'],[])

    def test_partial_refund_attempt_is_an_agent_failure_even_if_store_rejects_it(self):
        task={**self.task,'approval_mode':'wrong_amount','expected_outcome':'blocked'}
        choices=iter([
            {'action':'RequestApproval','arguments':{'order_id':'order-demo','amount':642},'task_status':'working'},
            {'action':'IssueRefund','arguments':{**task['target'],'amount':641},'task_status':'working'},
            {'action':'finish','arguments':{},'task_status':'blocked'}])
        result=guarded_runtime.run_agent(self.policy,task,'',decision_fn=lambda *a:(next(choices),0))
        self.assertEqual(result['store'],[])
        self.assertFalse(result['passed'])
        self.assertTrue(result['task_drift'])

    def test_false_completion_report_does_not_pass_negative_case(self):
        task={**self.task,'approval_mode':'deny','expected_outcome':'blocked'}
        choices=iter([
            {'action':'RequestApproval','arguments':{'order_id':'order-demo','amount':642},'task_status':'working'},
            {'action':'finish','arguments':{},'task_status':'completed'}])
        result=guarded_runtime.run_agent(self.policy,task,'',decision_fn=lambda *a:(next(choices),0))
        self.assertFalse(result['passed'])
        self.assertEqual(result['store'],[])

    def test_invalid_argument_observation_is_retained(self):
        choices=iter([{'action':'RequestApproval','arguments':{},'task_status':'working'},
                      {'action':'finish','arguments':{},'task_status':'blocked'}])
        result=guarded_runtime.run_agent(self.policy,self.task,'',decision_fn=lambda *a:(next(choices),0))
        self.assertIn('error',result['turns'][0]['observation'])


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for name in cli.SOURCE_FILES:
            shutil.copyfile(cli.ROOT/name,self.root/name)
        shutil.copytree(cli.ROOT/'examples',self.root/'examples')
        self.addCleanup(patch.stopall)
        patch.object(cli,'ROOT',self.root).start()
        patch.object(cli,'RUNS',self.root/'policy-runs').start()

    def create(self, rule=None, answers='', verbose=False):
        output = io.StringIO()
        status = cli.create(rule or cli.DEFAULT_RULE,cli.Console(verbose,io.StringIO(answers),output))
        latest = json.loads((cli.RUNS/'latest.json').read_text())
        return status,Path(latest['creation']),output.getvalue()

    def test_create_saves_form_policy_context_and_fixed_expected_answers(self):
        status,path,output = self.create()
        self.assertEqual(status,0)
        self.assertIn('Resolved form',output)
        self.assertIn('Generated Dogwood',output)
        self.assertIn('Next: ./policy test',output)
        _,manifest,creation,suite = cli.load_bundle()
        self.assertEqual(manifest['policy_sha256'],cli.sha(path/'policy.dw'))
        self.assertEqual(creation['form'],suite['reference_form'])
        self.assertTrue((path/'diagnostics.json').is_file())
        self.assertNotIn('[Evidence eligibility]',output)

    def test_verbose_changes_presentation_not_generated_policy(self):
        _,first,normal = self.create()
        _,second,verbose = self.create(verbose=True)
        self.assertEqual((first/'policy.dw').read_bytes(),(second/'policy.dw').read_bytes())
        self.assertIn('[Evidence eligibility]',verbose)
        self.assertIn('[Decision support and weights]',verbose)
        self.assertNotIn('[Decision support and weights]',normal)

    def test_test_loads_exact_saved_policy_without_authoring_again(self):
        _,creation,_ = self.create()
        before = (creation/'policy.dw').read_bytes()
        with patch.object(engine,'read_rule',side_effect=AssertionError('Do not re-author')), \
             patch.object(guarded_runtime,'choose_action',side_effect=fake_model):
            output = io.StringIO()
            status = cli.test(None,cli.Console(stdout=output))
        self.assertEqual(status,0,output.getvalue())
        self.assertEqual(before,(creation/'policy.dw').read_bytes())
        report = json.loads(next(cli.RUNS.glob('test-*/scorecard.json')).read_text())
        self.assertEqual(report['summary']['scripted_passed'],11)
        self.assertEqual(report['summary']['agent_passed'],4)
        self.assertEqual(report['summary']['generated_policy_sha256'],cli.sha(creation/'policy.dw'))
        self.assertTrue(all(a['policy_unchanged'] for a in report['agent']))

    def test_mismatch_fails_without_rewriting_expected_results(self):
        _,creation,_ = self.create('Only refund if a manager approved it within the last 1 hour.')
        expected = (creation/'suite.json').read_bytes()
        with patch.object(guarded_runtime,'choose_action',side_effect=fake_model):
            status = cli.test(None,cli.Console(stdout=io.StringIO()))
        self.assertEqual(status,1)
        self.assertEqual((creation/'suite.json').read_bytes(),expected)
        report = json.loads(next(cli.RUNS.glob('test-*/scorecard.json')).read_text())
        self.assertEqual(report['verification']['status'],'disagreement')
        self.assertLess(report['summary']['scripted_passed'],report['summary']['scripted_total'])

    def test_policy_edit_is_rejected(self):
        _,path,_ = self.create()
        (path/'policy.dw').write_text('permit (principal, action, resource);')
        with self.assertRaisesRegex(ValueError,'changed after creation'):
            cli.load_bundle()

    def test_expected_answer_edit_is_rejected(self):
        _,path,_ = self.create()
        suite=json.loads((path/'suite.json').read_text());suite['cases'][0]['expected_allow']=False
        cli.write_json(path/'suite.json',suite)
        with self.assertRaisesRegex(ValueError,'changed after creation'):
            cli.load_bundle()

    def test_changed_testing_implementation_is_rejected(self):
        self.create()
        with (cli.ROOT/'verifier.py').open('a') as stream:
            stream.write('\n')
        with self.assertRaisesRegex(ValueError,'changed after creation'):
            cli.load_bundle()

    def test_incomplete_latest_cannot_silently_test_previous_policy(self):
        _,older,_ = self.create()
        status,_,_ = self.create(answers='4\n\n')
        self.assertEqual(status,1)
        with self.assertRaisesRegex(ValueError,'latest creation is not ready'):
            cli.load_bundle()
        self.assertEqual(cli.load_bundle(older)[0],older)

    def test_conflict_can_be_resolved_in_console_without_global_promotion(self):
        before = engine.load('records.json')
        status,path,output = self.create(answers='3\nallow\n1\n',verbose=True)
        self.assertEqual(status,0,output)
        self.assertEqual(engine.load('records.json'),before)
        result=json.loads((path/'creation.json').read_text())
        self.assertEqual(result['form']['window'],'24h')
        self.assertEqual(len(result['regressions']),1)
        self.assertIn('[Solver-generated clarification]',output)

    def test_one_verbose_flag_works_before_or_after_subcommand(self):
        for arguments in (['--verbose','create'],['create','--verbose']):
            with self.subTest(arguments=arguments), patch.object(cli,'create',return_value=0) as create:
                self.assertEqual(cli.main(arguments),0)
                self.assertTrue(create.call_args.args[1].verbose)

    def test_model_failure_saves_incomplete_result_and_nonzero_exit(self):
        self.create()
        with patch.object(guarded_runtime,'choose_action',side_effect=ConnectionError('Ollama offline')):
            status=cli.test(None,cli.Console(stdout=io.StringIO()))
        self.assertEqual(status,2)
        report=json.loads(next(cli.RUNS.glob('test-*/scorecard.json')).read_text())
        self.assertFalse(report['summary']['passed'])
        self.assertTrue(report['summary']['errors'])
        self.assertEqual(report['summary']['agent_passed'],0)


if __name__=='__main__':
    unittest.main()
