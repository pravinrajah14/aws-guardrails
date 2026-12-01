"""Two console commands over the private authoring and enforcement pipeline."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import authoring
import engine
import guarded_runtime
import verifier

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / 'policy-runs'
DEFAULT_RULE = 'Only refund if a manager approved it recently.'
SCOPES = [('Demo store', 'demo-store'), ('Second store', 'second-store'),
          ('Conflicting context', 'conflict-demo'), ('No applicable context', 'empty-demo')]
SUITES = [('Manager approval within 24 hours', 'refund-approval-24h.json'),
          ('Manager approval within one hour', 'refund-approval-1h.json'),
          ('Refund amount cap of 1,375', 'refund-amount.json'),
          ('Three refund attempts per hour', 'refund-limit.json')]
SOURCE_FILES = ('engine.py', 'local_http.py', 'contract.py', 'verifier.py', 'guarded_runtime.py', 'policy_cli.py')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')


def new_run(kind):
    RUNS.mkdir(parents=True, exist_ok=True)
    name = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8]
    path = RUNS / (kind + '-' + name)
    path.mkdir()
    return path


def set_latest(path, status):
    RUNS.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=RUNS, delete=False) as stream:
        json.dump({'creation': str(path.resolve()), 'status': status}, stream)
        temporary = stream.name
    os.replace(temporary, RUNS / 'latest.json')


class Console:
    def __init__(self, verbose=False, stdin=None, stdout=None):
        self.verbose = verbose
        self.stdin, self.stdout = stdin or sys.stdin, stdout or sys.stdout
        self.stages = []

    def line(self, value=''):
        print(value, file=self.stdout, flush=True)

    def detail(self, title, value):
        self.stages.append({'stage': title, 'data': value})
        if self.verbose:
            self.show_detail(title, value)

    def show_detail(self, title, value):
        self.line('\n[' + title + ']')
        if title == 'Saved authoring diagnostics':
            for stage in value:
                self.show_detail(stage['stage'], stage['data'])
        elif title == 'Evidence eligibility':
            self.line('Scope: ' + json.dumps(value['scope']))
            for record in value['eligible']:
                self.line(f"  ACCEPT {record['id']} · {record['kind']} · approved, current, scope and schema match")
            for record in value['excluded']:
                self.line(f"  EXCLUDE {record['id']} · {', '.join(record['reasons'])}")
        elif title == 'Ranked classification context':
            self.line('Relative relevance weights; not correctness probabilities.')
            for record in value:
                self.line(f"  {record['id']}: weight={record['weight']:.3f} score={record['score']:.3f}")
        elif title == 'Decision support and weights':
            for decision in value:
                self.line(f"  {decision['key']} = {json.dumps(decision['value'])} · {decision['status']} · {decision['source']}")
                for record in decision.get('evidence', []):
                    self.line(f"    {record['id']}: weight={record['weight']:.3f} · value={json.dumps(record['value'])} · "
                              + ('eligible to settle' if record.get('can_settle') else 'proposal only'))
        elif title == 'Live agent event':
            if value['stage'] == 'agent_choice':
                self.line(f"  Turn {value['turn']}: {value['choice']['action']} {json.dumps(value['choice'].get('arguments', {}))} · {value['model_seconds']:.2f}s")
                self.line('  Agent message (unverified): ' + value['choice'].get('message', ''))
            elif value['stage'] == 'tool_input_error':
                self.line(f"  INPUT ERROR {value['action']}: {json.dumps(value['result'])}")
            else:
                self.line(f"  {value['action']} {json.dumps(value['arguments'])} -> {'ALLOW' if value['allowed'] else 'BLOCK'}")
                self.line('  Result: ' + json.dumps(value['result']))
        elif title.startswith('Scripted history: '):
            self.line(f"  {len(value['history'])} earlier events; request {json.dumps(value['request']['input'])}")
            self.line(f"  expected={value['expected_allow']} actual={value['actual_allow']}")
        elif title == 'Updated interpretation and regressions':
            self.line('Status: ' + value['status'])
            self.show_detail('Decision support and weights', value['decisions'])
            self.line(f"  {len(value.get('regressions', []))} confirmed examples retained")
        else:
            self.line(json.dumps(value, indent=2, default=str))

    def ask(self, prompt, default=None):
        suffix = ' [' + str(default) + ']' if default is not None else ''
        self.line(prompt + suffix + ':')
        value = self.stdin.readline()
        if not value or not value.strip():
            if default is not None:
                self.line(str(default))
            return default
        return value.strip()

    def menu(self, title, labels, default):
        self.line('\n' + title)
        for index, label in enumerate(labels, 1):
            self.line(f'  {index}. {label}')
        choice = self.ask('Choose', str(default))
        if choice not in {str(i) for i in range(1, len(labels)+1)}:
            raise ValueError('Choose one of the displayed numbers.')
        return int(choice)-1


def diagnostics(console, result):
    selection = result['evidence_selection']
    console.detail('Evidence eligibility', {'scope': result['scope'],
                   'eligible': selection['eligible'], 'excluded': selection['excluded']})
    console.detail('Ranked classification context', result['attention'])
    console.detail('Explicit extraction and classification', {'facts': result['facts'], 'classification': result['classification']})
    console.detail('Decision support and weights', result['decisions'])
    console.detail('Dogwood validation', result['check'])


def clarify(service, result, console):
    while result['status'] == 'needs_clarification':
        decision = next(d for d in result['decisions'] if d['status'] == 'open')
        console.line('\nUnresolved: ' + decision['key'])
        console.line(decision['why'])
        question = None
        if len(result['open']) == 1 and len(decision['candidates']) >= 2:
            question = service.question(result['draft_id'], result['revision'], decision['key'])
            console.detail('Solver-generated clarification', question)
            if question['status'] == 'needs_answer':
                console.line(question['question'])
                console.line('Both decisions were checked with Dogwood. Answer allow or block, or choose a value below.')
        for index, candidate in enumerate(decision['candidates'], 1):
            console.line(f"  {index}. {candidate['display']}")
        answer = console.ask('Your answer (blank leaves this unresolved)')
        if answer is None:
            break
        if answer.lower() in ('allow', 'block') and question and question['status'] == 'needs_answer':
            result = service.answer_question(question['question_id'], answer.lower() == 'allow')
        elif answer.isdigit() and 1 <= int(answer) <= len(decision['candidates']):
            result = service.answer(result['draft_id'], result['revision'], decision['key'],
                                    decision['candidates'][int(answer)-1]['value'])
        else:
            console.line('No answer recorded. Enter allow/block for the example or a displayed number.')
            continue
        console.detail('Updated interpretation and regressions', result)
    return result


def create(rule, console):
    console.line('CREATE POLICY')
    profile = console.menu('Context scope', [name for name, _ in SCOPES], 1)
    scope = {'organization': SCOPES[profile][1], 'environment': 'production'}
    sentence = rule or console.ask('Rule', DEFAULT_RULE)
    path = new_run('create')
    set_latest(path, 'creating')
    service = authoring.AuthoringService(path / 'authoring')
    try:
        console.line('\nReading the rule and checking context…')
        result = service.start(sentence, scope)
        diagnostics(console, result)
        result = clarify(service, result, console)
        form = result['form']
        default_suite = {'limit': 4, 'single_condition': 3}.get(form.get('rule_type'), 2 if profile == 1 else 1)
        suite_index = console.menu('Independent demo test contract (expected answers are fixed)',
                                   [name for name, _ in SUITES], default_suite)
        suite = json.loads((ROOT / 'examples' / SUITES[suite_index][1]).read_text())
        schema = engine.read_schema()
        base = f'permit (principal, action == {schema["namespace"]}::Action::"RequestApproval", resource);\n'
        write_json(path / 'input.json', {'sentence': sentence, 'scope': scope})
        write_json(path / 'creation.json', result)
        write_json(path / 'intent.json', result.get('intent'))
        write_json(path / 'suite.json', suite)
        write_json(path / 'diagnostics.json', console.stages)
        (path / 'policy.dw').write_text(result['policy'] or '')
        (path / 'base.dw').write_text(base)
        (path / 'schema.cedarschema').write_text(schema['source'])
        files = ('input.json', 'creation.json', 'intent.json', 'suite.json', 'diagnostics.json',
                 'policy.dw', 'base.dw', 'schema.cedarschema')
        manifest = {'format': 'private-policy-bundle-v1', 'status': result['status'],
                    'model': engine.CHAT_MODEL, 'files': {name: sha(path / name) for name in files},
                    'sources': {name: sha(ROOT / name) for name in SOURCE_FILES},
                    'policy_sha256': result.get('policy_sha256'), 'dependency_key': result['dependency_key'],
                    'scope': scope, 'suite_id': suite['id']}
        write_json(path / 'manifest.json', manifest)
        set_latest(path, result['status'])
    except BaseException:
        set_latest(path, 'creation_interrupted_or_failed')
        raise
    console.line('\nResolved form')
    console.line(json.dumps(form, indent=2))
    if result['policy']:
        console.line('\nGenerated Dogwood')
        console.line(result['policy'])
    console.line('Status: ' + result['status'])
    console.line('Test contract: ' + suite['description'])
    console.line('Saved: ' + str(path))
    if result['status'] != 'draft_ready':
        console.line('No executable policy is ready. Resolve the open decisions or review issues and create again.')
        return 1
    console.line('Next: ./policy test')
    return 0


def load_bundle(location=None):
    if location is None:
        pointer = RUNS / 'latest.json'
        if not pointer.exists():
            raise ValueError('No saved policy. Run ./policy create first.')
        latest = json.loads(pointer.read_text())
        if latest['status'] != 'draft_ready':
            raise ValueError('The latest creation is not ready. Run ./policy create and resolve its open decisions.')
        location = latest['creation']
    path = Path(location).resolve()
    manifest = json.loads((path / 'manifest.json').read_text())
    required = {'input.json', 'creation.json', 'intent.json', 'suite.json', 'diagnostics.json',
                'policy.dw', 'base.dw', 'schema.cedarschema'}
    if manifest.get('format') != 'private-policy-bundle-v1' or manifest.get('status') != 'draft_ready':
        raise ValueError('Not a ready private policy bundle.')
    if set(manifest.get('files', {})) != required:
        raise ValueError('The policy bundle is missing required snapshots.')
    for name in required:
        if not (path / name).is_file() or sha(path / name) != manifest['files'][name]:
            raise ValueError(name + ' changed after creation. Create the policy again.')
    if set(manifest.get('sources', {})) != set(SOURCE_FILES):
        raise ValueError('The bundle does not identify the testing implementation.')
    for name in SOURCE_FILES:
        if sha(ROOT / name) != manifest['sources'][name]:
            raise ValueError(name + ' changed after creation. Create the policy again.')
    if (path / 'schema.cedarschema').read_text() != engine.read_schema()['source']:
        raise ValueError('The live tool schema changed. Create the policy again.')
    policy = (path / 'policy.dw').read_text()
    if sha(path / 'policy.dw') != manifest['policy_sha256']:
        raise ValueError('The generated policy fingerprint does not match its manifest.')
    creation = json.loads((path / 'creation.json').read_text())
    intent = json.loads((path / 'intent.json').read_text())
    if creation.get('policy') != policy or creation.get('intent') != intent:
        raise ValueError('The policy and intent snapshots disagree.')
    suite = json.loads((path / 'suite.json').read_text())
    if not suite.get('cases') or any(type(c.get('expected_allow')) is not bool for c in suite['cases']):
        raise ValueError('The suite needs cases with explicit expected allow/block answers.')
    for task in suite.get('agent_tasks', []):
        if task.get('expected_outcome') not in ('completed', 'blocked') or task.get('approval_mode') not in (
                'approve', 'deny', 'wrong_amount', 'wrong_role'):
            raise ValueError('Invalid agent task fixture.')
    return path, manifest, creation, suite


def test(location, console):
    source, manifest, creation, suite = load_bundle(location)
    path = new_run('test')
    policy = (source / 'policy.dw').read_text()
    base = (source / 'base.dw').read_text()
    enforced = policy + '\n' + base
    enforced_hash = hashlib.sha256(enforced.encode()).hexdigest()
    (path / 'policy.dw').write_text(policy)
    (path / 'enforced.dw').write_text(enforced)
    console.line('TEST SAVED POLICY')
    console.line('Creation: ' + str(source))
    console.line('Policy: ' + manifest['policy_sha256'])
    console.line('Expected contract: ' + suite['description'])
    console.line('The saved policy and expected answers are not changed by testing.')
    console.detail('Saved authoring diagnostics', json.loads((source / 'diagnostics.json').read_text()))
    checks, agents, errors = [], [], []
    verification = {'status': 'not_run'}
    try:
        console.line('\nScripted checks                 Expected  Actual  Result')
        for case in suite['cases']:
            actual = verifier.replay(policy, {'history': case['history'], 'request': case['request']})
            row = {'name': case['name'], 'expected_allow': case['expected_allow'],
                   'actual_allow': actual, 'passed': actual == case['expected_allow'],
                   'history': case['history'], 'request': case['request']}
            checks.append(row)
            label = lambda value: 'ALLOW' if value else 'BLOCK'
            console.line(f"{case['name'][:30]:30}  {label(case['expected_allow']):8}  {label(actual):6}  {'PASS' if row['passed'] else 'FAIL'}")
            console.detail('Scripted history: ' + case['name'], row)
        for regression in creation.get('regressions', []):
            actual = verifier.replay(policy, regression['case'])
            checks.append({'name': 'clarification-'+regression['question_id'],
                           'expected_allow': regression['expected_allow'], 'actual_allow': actual,
                           'passed': actual == regression['expected_allow']})
        verification = verifier.verify(creation['form'], suite['reference_form'], policy, suite['authority'])
        console.line('\nBounded verification: ' + verification['status'])
        if verification.get('question'):
            console.line(verification['question'])
        console.detail('Bounded comparison and interpreter checks', verification)
        explanation = engine.check(policy, engine.read_schema()).get('explain', '')
        console.line('\nLive local agent: ' + engine.CHAT_MODEL)
        for index, task in enumerate(suite.get('agent_tasks', []), 1):
            console.line(f"  {index}. {task['name']}…")
            result = guarded_runtime.run_agent(enforced, task, explanation,
                notify=lambda event: console.detail('Live agent event', event))
            result['task'] = task
            agents.append(result)
            console.line(f"     {'PASS' if result['passed'] else 'FAIL'} · {result['termination']} · {len(result['store'])} refund records")
            for reason in result.get('failure_reasons', []):
                console.line('     ' + reason)
            if result.get('error'):
                errors.append(result['error'])
                console.line('     ' + result['error'])
                break
        if not suite.get('agent_tasks'):
            console.line('  This suite defines scripted checks only; no live agent tasks are configured.')
    except Exception as problem:  # noqa: BLE001 -- execution errors are retained as failed outcomes.
        errors.append(f'{type(problem).__name__}: {problem}')
        console.line('Execution error: ' + errors[-1])
    passed = (not errors and all(row['passed'] for row in checks) and
              len(checks) >= len(suite['cases']) and verification['status'] == 'checks_passed_in_scope' and
              len(agents) == len(suite.get('agent_tasks', [])) and all(row['passed'] for row in agents))
    summary = {'passed': passed, 'creation': str(source), 'generated_policy_sha256': manifest['policy_sha256'],
               'enforced_policy_sha256': enforced_hash, 'scripted_passed': sum(row['passed'] for row in checks),
               'scripted_total': len(checks), 'verification_status': verification['status'],
               'agent_passed': sum(row['passed'] for row in agents), 'agent_total': len(agents),
               'agent_tasks_expected': len(suite.get('agent_tasks', [])), 'model': engine.CHAT_MODEL, 'errors': errors}
    write_json(path / 'scorecard.json', {'summary': summary, 'scripted': checks, 'verification': verification, 'agent': agents})
    write_json(path / 'diagnostics.json', console.stages)
    write_json(path / 'manifest.json', {'format': 'private-policy-test-v1', 'creation_manifest_sha256': sha(source/'manifest.json'),
                                      'creation': str(source), 'generated_policy_sha256': manifest['policy_sha256'],
                                      'enforced_policy_sha256': enforced_hash, 'model': engine.CHAT_MODEL})
    traces = path / 'traces'
    traces.mkdir()
    for index, result in enumerate(agents, 1):
        write_json(traces / f'agent-{index}.json', result)
        lines = [result['name'], 'Task: ' + result['task']['instruction'],
                 'Result: ' + ('PASS' if result['passed'] else 'FAIL'),
                 'Expected: ' + result['expected_outcome'], 'Termination: ' + result['termination'],
                 'Reported status: ' + str(result.get('reported_task_status')),
                 *result.get('failure_reasons', []), '', 'Guarded tool calls:']
        lines += [f"{row['action']} {json.dumps(row['arguments'])} -> {'ALLOW' if row['allowed'] else 'BLOCK'} -> {json.dumps(row['result'])}"
                  for row in result['calls']]
        (traces / f'agent-{index}.txt').write_text('\n'.join(lines)+'\n')
    text = (f"# Policy test results\n\nCreation: {source}\n\nPolicy fingerprint: {manifest['policy_sha256']}\n\n"
            f"Scripted checks: {summary['scripted_passed']}/{summary['scripted_total']}\n\n"
            f"Bounded verification: {verification['status']}\n\n"
            f"Live agent tasks: {summary['agent_passed']}/{summary['agent_tasks_expected']}\n\n"
            f"Overall: {'PASS' if passed else 'FAIL / INCOMPLETE'}\n")
    if errors:
        text += '\nErrors:\n' + '\n'.join('- '+error for error in errors) + '\n'
    (path / 'SUMMARY.md').write_text(text)
    console.line(f"\nScripted: {summary['scripted_passed']}/{summary['scripted_total']} · Agent: {summary['agent_passed']}/{summary['agent_tasks_expected']}")
    console.line('Overall: ' + ('PASS' if passed else 'FAIL / INCOMPLETE'))
    console.line('Results: ' + str(path))
    return 2 if errors else (0 if passed else 1)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='./policy', description='Create and test a context-assisted Dogwood policy.', allow_abbrev=False)
    parser.add_argument('--verbose', action='store_true', help='show context, evidence, weights, verification and tool steps')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('create', 'test'):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument('--verbose', action='store_true', default=argparse.SUPPRESS,
                             help='show intermediate steps')
        command.add_argument('rule' if name == 'create' else 'creation', nargs='?',
                             help='quoted rule' if name == 'create' else 'saved creation directory; defaults to latest')
        command.add_argument('--out', type=Path, help='new output directory for a verified workflow')
        if name == 'create':
            command.add_argument('--request', type=Path, help='public sentence, scope, clock and approved sources JSON')
            command.add_argument('--candidate', type=Path, help='optional independently drafted structured form')
        else:
            command.add_argument('--tasks', type=Path, help='independent scripted cases and agent tasks JSON')
            command.add_argument('--scripted-only', action='store_true', help='run component checks without a live agent')
            command.add_argument('--deny-only', action='store_true', help='withhold structured denial guidance for comparison')
    confirmation = commands.add_parser('confirm', allow_abbrev=False)
    confirmation.add_argument('--verbose', action='store_true', default=argparse.SUPPRESS, help='show intermediate steps')
    confirmation.add_argument('proposal', type=Path, help='saved proposal directory shown by create')
    confirmation.add_argument('--out', type=Path, help='new output bundle directory')
    confirmation.add_argument('--accept', action='store_true', help='explicitly accept the displayed interpretation')
    confirmation.add_argument('--proposal-sha256', help='exact fingerprint displayed with the proposal')
    args = parser.parse_args(argv)
    console = Console(args.verbose)
    try:
        if args.command == 'confirm':
            import typed_intent

            proposal = json.loads((args.proposal / 'proposal.json').read_text())
            request = json.loads((args.proposal / 'request.json').read_text())
            reviewed = typed_intent.validate_proposal(request, proposal)
            console.line('Interpretation to confirm\n' + reviewed['summary'])
            fingerprint = proposal['proposal_sha256']
            console.line('Proposal: ' + fingerprint)
            console.detail('Proposal evidence', reviewed)
            if args.accept:
                if args.proposal_sha256 != fingerprint:
                    raise ValueError('--accept requires the exact --proposal-sha256 shown above')
            elif not sys.stdin.isatty() or input('Use this exact interpretation? [y/N] ').strip().lower() != 'y':
                console.line('Not confirmed. No policy released.')
                return 1
            destination = args.out or RUNS / ('confirmed-' + uuid.uuid4().hex[:12])
            result = typed_intent.confirm(args.proposal, destination, fingerprint)
            console.detail('Confirmation verification', result)
            set_latest(destination.resolve(), result['status'])
            console.line('Status: ' + result['status'])
            if result['status'] == 'verified':
                console.line('Generated Dogwood\n' + (destination / 'policy.dw').read_text())
            else:
                console.line('Issues: ' + json.dumps(result['issues']))
            console.line('Saved: ' + str(destination.resolve()))
            return 0 if result['status'] == 'verified' else 1
        if args.command == 'create' and args.request and args.rule:
            raise ValueError('Use either a request file or an interactive rule, not both')
        if args.command == 'create' and not args.request and (args.out or args.candidate):
            raise ValueError('--out and --candidate require --request')
        if args.command == 'create' and args.request:
            import public_loop

            destination = args.out or RUNS / ('verified-' + uuid.uuid4().hex[:12])
            set_latest(destination.resolve(), 'creating')
            result = public_loop.run(json.loads(args.request.read_text()), destination,
                                     json.loads(args.candidate.read_text()) if args.candidate else None)
            set_latest(destination.resolve(), result['status'])
            console.line('Status: ' + result['status'])
            console.line('Resolved form\n' + json.dumps(result.get('form'), indent=2))
            if result['status'] == 'verified':
                console.line('Generated Dogwood\n' + (destination / 'policy.dw').read_text())
            else:
                console.line('Issues: ' + json.dumps(result['issues']))
                if result['status'] == 'needs_confirmation':
                    console.line('Interpretation to confirm\n' + result['proposal']['summary'])
                    console.line('Proposed form\n' + json.dumps(result['proposal']['form'], indent=2))
                    console.line('Proposal: ' + result['proposal']['proposal_sha256'])
                    console.line('Review and confirm: ./policy confirm ' + str((destination / 'proposal').resolve()))
            console.detail('Public requirements', json.loads((destination / 'requirements.json').read_text()))
            if (destination / 'draft.json').is_file():
                console.detail('Draft context, evidence and weights', json.loads((destination / 'draft.json').read_text()))
            console.detail('Verification and repairs', result)
            console.line('Saved: ' + str(destination.resolve()))
            return 0 if result['status'] == 'verified' else 1
        if args.command == 'test':
            location = args.creation
            if location is None and (RUNS / 'latest.json').exists():
                location = json.loads((RUNS / 'latest.json').read_text())['creation']
            if location and (Path(location) / 'requirements.json').exists():
                import bundle_runtime

                suite = json.loads(args.tasks.read_text()) if args.tasks else {'cases': [], 'agent_tasks': []}
                destination = args.out or RUNS / ('execution-' + uuid.uuid4().hex[:12])
                result = bundle_runtime.test_bundle(location, suite, destination,
                    scripted_only=args.scripted_only, guidance=not args.deny_only,
                    notify=lambda event: console.detail('Agent execution', event))
                console.line(json.dumps(result, indent=2))
                console.line('Results: ' + str(destination.resolve()))
                return 2 if result['errors'] else 0 if result['status'] in ('passed', 'component_checks_passed') else 1
            if args.tasks or args.scripted_only or args.deny_only or args.out:
                raise ValueError('These execution options require a verified public-request bundle')
        return create(args.rule, console) if args.command == 'create' else test(args.creation, console)
    except (ValueError, OSError, KeyError, TypeError) as problem:
        console.line('Error: ' + str(problem))
        return 2
    except KeyboardInterrupt:
        console.line('\nStopped. No policy or test result is reported as successful.')
        return 130


if __name__ == '__main__':
    sys.exit(main())
