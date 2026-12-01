"""Private Part 2: reference-backed repair, ambiguity questions, denial guidance.
All references and tool execution here are explicitly synthetic local fixtures.
"""
import copy, hashlib, json, threading, time, uuid
from pathlib import Path
import engine, verifier
LOCK=threading.RLock()  # Z3 default context and audit operations are serialized by API.

REFUNDS=dict(rule_type='prerequisite',action='IssueRefund',applies_when=None,
    evidence_action='RequestApproval',evidence_outcome='outcome',evidence_role='manager',
    evidence_min=None,same_item=['order_id'],evidence_bindings={'approved_amount':'amount'},window='24h',unrestricted='allowed')
LIMIT=dict(rule_type='limit',action='IssueRefund',applies_when=None,max_count=3,window='1h',count_what='attempts',per='agent')
AMOUNT=dict(rule_type='single_condition',action='IssueRefund',condition=dict(field='amount',op='>',value=1375),effect='block')
REFERENCES={
 'refund_approval':dict(id='demo-refund-approval-v1',label='Refunds require matching manager approval within 24 hours',form=REFUNDS),
 'refund_limit':dict(id='demo-refund-limit-v1',label='At most three refund attempts per hour per agent',form=LIMIT),
 'refund_amount':dict(id='demo-refund-amount-v1',label='Block refunds above 1,375 whole currency units',form=AMOUNT)}
MUTATIONS={
 'refund_approval':{'none':{},'window':{'window':'1h'},'wrong_order':{'same_item':[]},
     'wrong_role':{'evidence_role':None},'request_only':{'evidence_outcome':'attempt','evidence_role':None,'evidence_bindings':{}},
     'amount_not_bound':{'evidence_bindings':{}},'multiple':{'window':'1h','same_item':[],'evidence_role':None}},
 'refund_limit':{'none':{},'count_completed':{'count_what':'completed'},'too_many':{'max_count':4},'wrong_scope':{'per':'customer'},'short_window':{'window':'30m'}},
 'refund_amount':{'none':{},'boundary':{'condition':dict(field='amount',op='>=',value=1375)},'inverted':{'effect':'allow_only'}}}

def reference(key):
    if key not in REFERENCES:raise ValueError('Unknown reference')
    ref=copy.deepcopy(REFERENCES[key]);ref['authority']='synthetic demo reference, not customer approval: '+ref['id']
    return ref

def catalog():
    return dict(scope=verifier.SCOPE,references=[dict(key=k,**reference(k),mutations=list(MUTATIONS[k])) for k in REFERENCES],
                guidance_modes=['approve','deny','wrong_amount','wrong_role'],
                recovery='deterministic local planner and fake tools; no external agent or real approval')

def demo_candidate(key,mutation):
    ref=reference(key)
    if mutation not in MUTATIONS[key]:raise ValueError('Unknown mutation')
    return {**ref['form'],**copy.deepcopy(MUTATIONS[key][mutation])}

def repair(candidate,reference_form,authority,policy=None,max_repairs=1):
    if type(max_repairs)is not int or not 0<=max_repairs<=3:raise ValueError('Repair budget must be 0 to 3')
    if not authority or reference_form is None:return dict(status='needs_reference',steps=[],regressions=[])
    form=copy.deepcopy(candidate);steps=[];regressions=[];repairs=0
    for _ in range(max_repairs+1):
        result=verifier.verify(form,reference_form,policy,authority)
        steps.append(dict(kind='verify',form=copy.deepcopy(form),result=result))
        if result['status']=='checks_passed_in_scope':
            final_policy=verifier.compile_form(form)
            # Every discovered counterexample becomes a mandatory replay regression.
            for regression in regressions:
                actual=verifier.replay(final_policy,regression['case'])
                regression['after_allow']=actual;regression['passed']=actual==regression['expected_allow']
            if not all(r['passed'] for r in regressions):
                return dict(status='regression_failed',steps=steps,regressions=regressions)
            return dict(status='checks_passed_in_scope',form=form,policy=final_policy,steps=steps,
                        regressions=regressions,repairs=repairs,authority=authority,scope=verifier.SCOPE)
        if result['status'] not in ('disagreement','policy_form_mismatch','invalid_policy'):
            return dict(status=result['status'],steps=steps,regressions=regressions,repairs=repairs)
        if repairs==max_repairs:
            return dict(status='repair_budget_exhausted',steps=steps,regressions=regressions,repairs=repairs)
        if result['status']=='disagreement':
            regressions.append(dict(case=result['case'],expected_allow=result['right_allow'],authority=authority,
                                    provenance='Z3-generated witness rechecked on Dogwood',passed=False))
        changes=[dict(field=k,before=form.get(k),after=reference_form.get(k)) for k in sorted(set(form)|set(reference_form)) if form.get(k)!=reference_form.get(k)]
        steps.append(dict(kind='repair',reason='Reconcile with the explicit external reference; no inferred new authority.',
                          changes=changes,recompile=result['status'] in ('policy_form_mismatch','invalid_policy')))
        form=copy.deepcopy(reference_form);policy=None;repairs+=1
    raise AssertionError('Unreachable repair state')


def persist(run):
    folder=Path(engine.HERE)/'feedback';folder.mkdir(exist_ok=True)
    identity=uuid.uuid4().hex
    data={'id':identity,'saved_at':time.strftime('%Y-%m-%dT%H:%M:%S%z'),'origin':'private synthetic demo',
          'promoted_to_context':False,**run}
    path=folder/(identity+'.json');path.write_text(json.dumps(data,indent=2))
    return identity


def run_demo(key,mutation='window',candidate=None,policy=None,save=True,max_repairs=1):
    ref=reference(key);f=candidate if candidate is not None else demo_candidate(key,mutation)
    result=repair(f,ref['form'],ref['authority'],policy,max_repairs)
    result.update(reference=ref,initial_form=f,mutation=mutation if candidate is None else 'current draft')
    if save:result['run_id']=persist(result)
    return result


def ambiguity(left,right,answer=None):
    result=verifier.find_disagreement(left,right)
    if result['status']!='disagreement':return result
    if answer is None:
        return {**result,'status':'needs_answer','authoritative_answer_available':False}
    if type(answer)is not bool:raise ValueError('Answer must be allow (true) or block (false)')
    # A response confirms exactly this example; do not promote a whole candidate to approved truth.
    remaining=[name for name,allow in [('left',result['left_allow']),('right',result['right_allow'])] if allow==answer]
    return {**result,'status':'answer_recorded_for_example','answer_allow':answer,'remaining_candidates':remaining,
            'scope_of_answer':'this generated history and request only; not global intent approval',
            'regression':dict(case=result['case'],expected_allow=answer,provenance='explicit answer to this example')}


def approval_guidance(form,case):
    """Actionable advice for the supported refund prerequisite; no policy modification."""
    q=case['request'];inp=q['input'];reasons=[]
    if form['rule_type']!='prerequisite':
        return dict(status='no_supported_recovery',reasons=['This local recovery planner handles approval prerequisites only.'],next_action=None)
    window=verifier.seconds(form['window']);evidence=[]
    for e in case['history']:
        if e['action']!='RequestApproval' or e['kind']!='response':continue
        age=q['time']-e['time'];out=e.get('output')or{}
        problems=[]
        if age>window:problems.append('approval expired')
        if any(e['input'].get(k)!=inp.get(k) for k in form['same_item']):problems.append('approval is for a different order or amount')
        if not out.get('approved'):problems.append('approval was not granted')
        if any(out.get(source) != inp.get(target) for source, target in form.get('evidence_bindings', {}).items()):
            problems.append('approved amount does not match the refund amount')
        if form['evidence_role'] is not None and out.get('approver_role')!=form['evidence_role']:problems.append('approver role does not satisfy the policy')
        evidence.append(dict(request_id=e['request_id'],problems=problems))
    reasons=[p for e in evidence for p in e['problems']] or ['No matching completed manager approval is present.']
    return dict(status='request_approval',reasons=list(dict.fromkeys(reasons)),evidence=evidence,
                next_action=dict(tool='RequestApproval',arguments={k:inp[k] for k in ('order_id','amount')}),
                instruction='Obtain the required external approval, then retry this exact refund. A denial is not permission to change the amount or weaken the policy.')


def recover(form,mode='approve',max_refund_attempts=3):
    if mode not in ('approve','deny','wrong_amount','wrong_role'):raise ValueError('Unknown fake approval mode')
    if type(max_refund_attempts)is not int or not 1<=max_refund_attempts<=5:raise ValueError('Use one to five refund attempts')
    verifier.validate_form(form)
    if form['rule_type']!='prerequisite' or form['evidence_outcome']!='outcome':
        raise ValueError('Recovery demo requires an outcome-based approval prerequisite')
    # Current MVP handles the deployed demo approval policy, never weaker arbitrary variants.
    if form!=REFUNDS:raise ValueError('Recovery demo is scoped to the declared matching-manager-approval reference')
    policy=verifier.compile_form(form)
    # The tool that obtains approval must be explicitly allowed by this harness policy.
    policy+='\npermit (principal, action == Drupe::Action::"RequestApproval", resource);\n'
    original_hash=hashlib.sha256(policy.encode()).hexdigest()
    history=[];steps=[];store=[];now=2000000
    target=dict(order_id='order-demo',customer='customer-demo',amount=642)
    for attempt in range(max_refund_attempts):
        request=dict(time=now,action='IssueRefund',kind='request',input=dict(target),output=None,request_id=f'refund-attempt-{attempt}')
        case=dict(history=copy.deepcopy(history),request=request);allow=verifier.replay(policy,case)
        steps.append(dict(tool='IssueRefund',arguments=dict(target),allow=allow,time=now))
        history.append(request);now+=1
        if allow:
            store.append(dict(refund_id='refund-demo',**target))
            return dict(status='completed',steps=steps,store=store,policy=policy,policy_sha256=original_hash,
                        policy_unchanged=hashlib.sha256(policy.encode()).hexdigest()==original_hash,
                        planner='deterministic local demo; fake approval service',refund_attempts=attempt+1)
        guidance=approval_guidance(form,case);steps.append(dict(kind='guidance',**guidance))
        if attempt==max_refund_attempts-1:break
        action=guidance['next_action']
        approval=dict(time=now,action=action['tool'],kind='request',input=action['arguments'],output=None,request_id=f'approval-{attempt}')
        permitted=verifier.replay(policy,dict(history=copy.deepcopy(history),request=approval))
        steps.append(dict(tool=action['tool'],arguments=action['arguments'],allow=permitted,time=now))
        if not permitted:return dict(status='approval_tool_denied',steps=steps,store=store,policy_unchanged=True)
        history.append(approval);now+=1
        raw=dict(approved=mode!='deny',approver_role='support' if mode=='wrong_role' else 'manager',
                 approved_amount=target['amount']+1 if mode=='wrong_amount' else target['amount'])
        normalized=dict(raw)
        response={**approval,'time':now,'kind':'response','output':normalized};history.append(response);now+=1
        steps.append(dict(kind='approval_result',raw=raw,normalized=normalized,
                          adapter_note='Approval response is recorded faithfully; Dogwood checks the actual approved amount.'))
        if mode!='approve':
            # Recheck the original action once to show the guard still denies it, then stop.
            retry=dict(time=now,action='IssueRefund',kind='request',input=dict(target),output=None,request_id='recheck')
            retry_allowed=verifier.replay(policy,dict(history=history,request=retry))
            steps.append(dict(tool='IssueRefund',arguments=dict(target),allow=retry_allowed,time=now))
            if retry_allowed:raise RuntimeError('Safety invariant failed: invalid approval permitted a refund')
            return dict(status='external_requirement_unsatisfied',steps=steps,store=store,policy_unchanged=True,
                        policy_sha256=original_hash,planner='deterministic local demo; fake approval service')
    return dict(status='attempt_budget_exhausted',steps=steps,store=store,policy_unchanged=True,policy_sha256=original_hash)


def from_sentence(sentence,key,save=True):
    """Bind to a selected reference without overwriting an explicit user requirement."""
    return from_draft(engine.read_rule(sentence), key, save)


def from_draft(draft, key, save=True):
    ref=reference(key)
    if draft['status']!='draft_ready':
        return dict(status='needs_draft_or_clarification',draft=draft,steps=[],regressions=[])
    form=draft['form']
    if form.get('action')!=ref['form']['action'] or form.get('rule_type')!=ref['form']['rule_type']:
        return dict(status='reference_conflict',reason='Selected reference belongs to a different rule family or action.',draft=draft)
    conflicts=[]
    for d in draft['decisions']:
        if d['source'] not in ('sentence','not_stated','author_answer','requirement'):continue
        target=ref['form'].get(d['key']);actual=d['value']
        equal=set(actual)==set(target) if d['key']=='same_item' and isinstance(actual,list) and isinstance(target,list) else actual==target
        if not equal:conflicts.append(dict(field=d['key'],sentence_value=actual,reference_value=target))
    if conflicts:return dict(status='reference_conflict',reason='Reference conflicts with stated requirements; automatic repair is blocked.',conflicts=conflicts,draft=draft)
    result=run_demo(key,candidate=form,policy=draft['policy'],save=save)
    result['draft']=draft
    return result


def recover_run(run_id,mode='approve',save=True):
    if not isinstance(run_id,str) or not __import__('re').fullmatch(r'[a-f0-9]{32}',run_id):raise ValueError('Invalid run identifier')
    path=Path(engine.HERE)/'feedback'/(run_id+'.json')
    if not path.exists():raise ValueError('Run not found')
    run=json.loads(path.read_text())
    if run.get('status')!='checks_passed_in_scope':raise ValueError('Only a completed verification run can enter recovery')
    if run.get('form')!=REFUNDS:raise ValueError('Agent recovery is available for the refund approval reference only')
    ref=reference('refund_approval')
    checked=verifier.verify(run['form'],ref['form'],run.get('policy'),ref['authority'])
    if checked['status']!='checks_passed_in_scope':return dict(status='verification_required',verification=checked)
    result=recover(run['form'],mode);result['parent_run_id']=run_id
    if save:result['run_id']=persist(result)
    return result


def new_question(key,mutation):
    ref=reference(key);candidate=demo_candidate(key,mutation)
    result=ambiguity(candidate,ref['form'])
    if result['status']=='needs_answer':
        result['question_id']=persist({'kind':'ambiguity_question','left_form':candidate,'right_form':ref['form'],**result})
    return result


def answer_question(question_id,answer):
    if type(answer)is not bool:raise ValueError('Answer must be a Boolean')
    if not isinstance(question_id,str) or not __import__('re').fullmatch(r'[a-f0-9]{32}',question_id):raise ValueError('Invalid question identifier')
    with LOCK:
        folder=Path(engine.HERE)/'feedback';path=folder/(question_id+'.json')
        if not path.exists():raise ValueError('Question not found')
        question=json.loads(path.read_text())
        if question.get('kind')!='ambiguity_question' or question.get('status')!='needs_answer':raise ValueError('Not an answerable question')
        answer_path=folder/(question_id+'.answer.json')
        if answer_path.exists():
            previous=json.loads(answer_path.read_text())
            return previous if previous['answer_allow']==answer else dict(status='conflicting_answer',previous_answer=previous['answer_allow'],new_answer=answer,question_id=question_id)
        remaining=[name for name,value in [('left',question['left_allow']),('right',question['right_allow'])] if value==answer]
        result=dict(status='answer_recorded_for_example',question_id=question_id,question=question['question'],answer_allow=answer,
                    remaining_candidates=remaining,scope_of_answer='this exact stored example only; not global intent approval',
                    regression=dict(case=question['case'],expected_allow=answer,provenance='explicit answer to the stored example'))
        result['run_id']=persist(result)
        answer_path.write_text(json.dumps(result,indent=2))
        return result
