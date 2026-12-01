"""Bounded structured-policy comparison + real Dogwood witness replay.

Scope: one principal, refund approvals/limits/amount conditions; six past events,
48h look-back, nonnegative whole-unit amounts <= 1,000,000. This is not a
compiler proof or inference of intent. References must come from outside a draft.
"""
import copy, hashlib, json, re, tempfile
from pathlib import Path
import engine
import z3

ROLES = ['manager', 'director', 'support']
SCOPE = dict(history_events=6, max_age_seconds=172800, max_amount=1000000,
             max_policy_window_seconds=86400, principal_count=1, orders=5, customers=4,
             event_types=['approval_request','approval_response','refund_request','refund_response'],
             assurance='bounded structured-model comparison plus sampled Dogwood consistency; not a full Dogwood equivalence proof')


def seconds(window):
    m=re.fullmatch(r'([1-9][0-9]*)([mhd])',str(window))
    if not m: raise ValueError('Use a positive minute, hour or day duration')
    value=int(m[1])*{'m':60,'h':3600,'d':86400}[m[2]]
    if value>SCOPE['max_policy_window_seconds']:raise ValueError('Duration exceeds the installed Dogwood schema maximum of 24h')
    return value


def validate_form(f):
    if not isinstance(f,dict):raise ValueError('Structured intent must be an object')
    t=f.get('rule_type')
    if f.get('action')!='IssueRefund' or t not in ('prerequisite','limit','single_condition'):
        raise ValueError('Part 2 currently supports refund prerequisites, limits and amount conditions')
    for key in ('applies_when','condition'):
        c=f.get(key)
        if c is not None:
            if c.get('field')!='amount' or c.get('op') not in ('>','>=','<','<=','==','!=') or type(c.get('value')) is not int or not 0<=c['value']<=SCOPE['max_amount']:
                raise ValueError('Only whole-unit refund amount conditions are encoded')
    if t=='prerequisite':
        required={'evidence_action','evidence_outcome','evidence_role','same_item','window','unrestricted','evidence_min'}
        if not required<=f.keys():raise ValueError('Prerequisite decisions must all be represented')
        if f['evidence_action']!='RequestApproval' or f['evidence_outcome'] not in ('attempt','outcome') or f['evidence_role'] not in [None,*ROLES]:
            raise ValueError('Unsupported approval semantics')
        if not isinstance(f['same_item'],list) or not set(f['same_item'])<={'amount','order_id'}:
            raise ValueError('Unsupported matching fields')
        if f['evidence_min'] is not None or f['unrestricted'] not in ('allowed','blocked'):
            raise ValueError('Unsupported evidence condition or uncovered-request semantics')
        if f['evidence_outcome']=='attempt' and f['evidence_role'] is not None:
            raise ValueError('An approval request cannot establish a response role')
        bindings = f.get('evidence_bindings', {})
        if not isinstance(bindings, dict) or bindings not in ({}, {'approved_amount': 'amount'}):
            raise ValueError('Unsupported result-to-request binding')
        if bindings and f['evidence_outcome'] != 'outcome':
            raise ValueError('An approval request cannot establish approved_amount')
        seconds(f['window'])
    elif t=='limit':
        if f.get('applies_when') is not None:raise ValueError('Conditional count filters are outside this verification slice')
        if type(f.get('max_count')) is not int or not 1<=f['max_count']<=100:
            raise ValueError('Use a count from 1 to 100; equivalence remains history-bounded')
        if f.get('count_what') not in ('attempts','completed') or f.get('per') not in ('agent','customer'):
            raise ValueError('Count type and scope must be explicit')
        seconds(f['window'])
    elif f.get('condition') is None or f.get('effect') not in ('block','allow_only'):
        raise ValueError('An explicit condition and effect are required')
    allowed={k for k,_,_ in engine.TYPES[t]['decisions']}|{'rule_type'}
    if set(f)-allowed:raise ValueError('Unknown intent fields: '+', '.join(sorted(set(f)-allowed)))
    return f


def cmp(op,a,b):
    return {'>':lambda:a>b,'>=':lambda:a>=b,'<':lambda:a<b,'<=':lambda:a<=b,'==':lambda:a==b,'!=':lambda:a!=b}[op]()


class World:
    def __init__(self):
        self.s=z3.Solver();self.s.set(timeout=5000,random_seed=7)
        self.q={k:z3.Int('query_'+k) for k in ('amount','order_id','customer')}
        for k,hi in [('amount',SCOPE['max_amount']),('order_id',4),('customer',3)]:
            self.s.add(self.q[k]>=0,self.q[k]<=hi)
        self.events=[]
        for i in range(SCOPE['history_events']):
            e={k:z3.Int(f'{k}_{i}') for k in ['kind','age','amount','approved_amount','order_id','customer','role','link']}
            e['approved']=z3.Bool(f'approved_{i}');self.events.append(e)
            for k,lo,hi in [('kind',0,4),('age',1,SCOPE['max_age_seconds']),('amount',0,SCOPE['max_amount']),('order_id',0,4),('customer',0,3),('role',0,2),('link',-1,i-1)]:
                self.s.add(e[k]>=lo,e[k]<=hi)
            self.s.add(e['approved_amount'] >= 0, e['approved_amount'] <= SCOPE['max_amount'])
            if i:self.s.add(self.events[i-1]['age']>e['age'])
            response=z3.Or(e['kind']==2,e['kind']==4)
            matches=[]
            for j,p in enumerate(self.events[:i]):
                matches.append(z3.And(e['link']==j,p['kind']==e['kind']-1,
                    *[p[k]==e[k] for k in ('amount','order_id','customer')]))
            self.s.add(z3.Implies(response,z3.Or(matches)),z3.Implies(z3.Not(response),e['link']==-1))
            for p in self.events[:i]:
                self.s.add(z3.Implies(z3.And(response,z3.Or(p['kind']==2,p['kind']==4)),e['link']!=p['link']))

    def condition(self,c):
        return z3.BoolVal(True) if not c else cmp(c['op'],self.q['amount'],c['value'])

    def allows(self,f):
        validate_form(f);t=f['rule_type']
        if t=='single_condition':
            c=self.condition(f['condition']);return z3.Not(c) if f['effect']=='block' else c
        applies=self.condition(f.get('applies_when'))
        if t=='prerequisite':
            kind=2 if f['evidence_outcome']=='outcome' else 1
            ev=[]
            for e in self.events:
                parts=[e['kind']==kind,e['age']<=seconds(f['window'])]
                parts += [e[k]==self.q[k] for k in f['same_item']]
                if kind==2:
                    parts.append(e['approved'])
                    parts += [e[source] == self.q[target] for source, target in f.get('evidence_bindings', {}).items()]
                    if f['evidence_role'] is not None:parts.append(e['role']==ROLES.index(f['evidence_role']))
                ev.append(z3.And(parts))
            return z3.Or(z3.And(z3.Not(applies),z3.BoolVal(f['unrestricted']=='allowed')),z3.And(applies,z3.Or(ev)))
        kind=3 if f['count_what']=='attempts' else 4
        count=z3.Sum([z3.If(z3.And(e['kind']==kind,e['age']<=seconds(f['window']),
            e['customer']==self.q['customer'] if f['per']=='customer' else z3.BoolVal(True)),1,0) for e in self.events])
        if kind==3:count=count+1
        return z3.Or(z3.Not(applies),count<=f['max_count'] if kind==3 else count<f['max_count'])

    def materialize(self,m):
        val=lambda x:m.eval(x,model_completion=True).as_long()
        q={k:val(v) for k,v in self.q.items()}
        events=[]
        for i,e in enumerate(self.events):
            kind=val(e['kind'])
            if kind==0:continue
            inp={'order_id':'order-'+str(val(e['order_id'])),'amount':val(e['amount'])}
            if kind in (3,4):inp['customer']='customer-'+str(val(e['customer']))
            out=None
            if kind==2:out={'approved':z3.is_true(m.eval(e['approved'],model_completion=True)),
                           'approver_role':ROLES[val(e['role'])], 'approved_amount': val(e['approved_amount'])}
            if kind==4:out={'refund_id':'refund-'+str(i)}
            events.append(dict(time=2000000-val(e['age']),action='RequestApproval' if kind<=2 else 'IssueRefund',
                kind='response' if kind in (2,4) else 'request',input=inp,output=out,
                request_id='r'+str(val(e['link']) if kind in (2,4) else i)))
        inp={'order_id':'order-'+str(q['order_id']),'customer':'customer-'+str(q['customer']),'amount':q['amount']}
        return dict(history=events,request={'time':2000000,'action':'IssueRefund','kind':'request','input':inp,'output':None,'request_id':'current'})


def trace_text(case):
    ns=engine.read_schema()['namespace'];p=f'{ns}::User::"demo-agent"';g=f'{ns}::Gateway::"demo-store"'
    rec=lambda d:'{ '+', '.join(f'{k}: {json.dumps(v)}' for k,v in d.items())+' }'
    lines=[]
    for e in [*case['history'],case['request']]:
        extra=', output: '+rec(e['output']) if e.get('output') is not None else ''
        lines.append(f'@{e["time"]} scope(principal: {p}, resource: {g}) request_context(input: {rec(e["input"])}) '
                     f'{ns}::Action::"{e["action"]}"::{e["kind"]}(input: {rec(e["input"])}{extra}, '
                     f'callerPrincipal: {p}, callerResource: {g}, requestId: "{e["request_id"]}")')
    return '\n'.join(lines)+'\n'


def replay(policy,case):
    schema=engine.read_schema()
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/'policy.dw';t=Path(d)/'trace.log';p.write_text(policy);t.write_text(trace_text(case))
        code,out=engine.dogwood('replay',str(p),'--policy-schema',schema['path'],'--trace',str(t),'--format','json')
    if code:raise RuntimeError('Dogwood replay failed: '+out)
    vs=json.loads(out)['verdicts']
    if not vs:raise RuntimeError('Dogwood returned no request verdict')
    return vs[-1]['verdict']=='allow'


def compile_form(f):
    validate_form(f);p,why=engine.render(f,engine.read_schema())
    if not p:raise ValueError(why)
    checked=engine.check(p,engine.read_schema())
    if not checked['valid']:raise ValueError(checked['validate_output'])
    return p


def find_disagreement(left,right):
    w=World();a,b=w.allows(left),w.allows(right);w.s.add(z3.Xor(a,b))
    result=w.s.check()
    if result==z3.unknown:return dict(status='unknown',reason=w.s.reason_unknown(),scope=SCOPE)
    if result==z3.unsat:return dict(status='bounded_model_equivalent',scope=SCOPE)
    # Prefer short histories; keep the existing satisfying model if simplification times out.
    model=w.s.model()
    for count in range(SCOPE['history_events']+1):
        w.s.push();w.s.add(z3.Sum([z3.If(e['kind']!=0,1,0) for e in w.events])<=count)
        r=w.s.check()
        if r==z3.sat:model=w.s.model();w.s.pop();break
        w.s.pop()
        if r==z3.unknown:break
    case=w.materialize(model)
    expected=[z3.is_true(model.eval(x,model_completion=True)) for x in (a,b)]
    actual=[replay(compile_form(f),case) for f in (left,right)]
    if actual!=expected:
        return dict(status='encoding_mismatch',scope=SCOPE,case=case,model_decisions=expected,dogwood_decisions=actual)
    return dict(status='disagreement',scope=SCOPE,case=case,left_allow=actual[0],right_allow=actual[1],runtime_confirmed=True,
                question=describe(case)+' Allow or block the refund?')


def describe(case):
    q=case['request'];parts=[f"Refund {q['input']['order_id']} for {q['input']['amount']} whole currency units."]
    for e in case['history']:
        age=q['time']-e['time']
        result=''
        if e.get('output') is not None:result='; result '+json.dumps(e['output'])
        parts.append(f"{e['action']} {e['kind']} {age} seconds earlier for {json.dumps(e['input'])}{result}.")
    if not case['history']:parts.append('No earlier tool events.')
    return ' '.join(parts)


def sample_consistency(form,policy,count=16):
    """Enumerate protocol-valid symbolic worlds and check model vs interpreter.
    Limited conformance samples; UNSAT over these does not prove compilation.
    """
    w=World();expr=w.allows(form);checked=0
    for _ in range(count):
        r=w.s.check()
        if r==z3.unknown:return dict(status='unknown',checked=checked,reason=w.s.reason_unknown())
        if r==z3.unsat:break
        m=w.s.model();case=w.materialize(m);expected=z3.is_true(m.eval(expr,model_completion=True))
        actual=replay(policy,case)
        if expected!=actual:return dict(status='encoding_mismatch',checked=checked+1,case=case,expected=expected,actual=actual)
        checked+=1
        variables=[*w.q.values(),*[v for e in w.events for v in e.values()]]
        w.s.add(z3.Or([v!=m.eval(v,model_completion=True) for v in variables]))
    # Ask separately for both outcomes to reduce trivial all-allow/all-deny sampling.
    for allowed in (True,False):
        w.s.push();w.s.add(expr==allowed);r=w.s.check()
        if r==z3.sat:
            case=w.materialize(w.s.model());actual=replay(policy,case);checked+=1
            if actual!=allowed:return dict(status='encoding_mismatch',checked=checked,case=case,expected=allowed,actual=actual)
        elif r==z3.unknown:return dict(status='unknown',checked=checked,reason=w.s.reason_unknown())
        w.s.pop()
    return dict(status='sampled_consistent',checked=checked)


def verify(candidate,reference=None,policy=None,authority=None):
    if reference is None or not authority:
        return dict(status='needs_reference',reason='A draft cannot establish its own intended meaning.',scope=SCOPE)
    try:
        canonical=compile_form(candidate);ref_policy=compile_form(reference)
        actual=policy if policy is not None else canonical
        checked=engine.check(actual,engine.read_schema())
        if not checked['valid']:return dict(status='invalid_policy',validation=checked,scope=SCOPE)
        if actual.strip()!=canonical.strip():
            return dict(status='policy_form_mismatch',reason='Policy is not the canonical rendering of its declared form.',scope=SCOPE)
        comparison=find_disagreement(candidate,reference)
        if comparison['status']!='bounded_model_equivalent':return {**comparison,'authority':authority}
        conformance=sample_consistency(candidate,actual)
        return dict(status='checks_passed_in_scope' if conformance['status']=='sampled_consistent' else conformance['status'],
                    comparison=comparison,conformance=conformance,authority=authority,scope=SCOPE,
                    policy_sha256=hashlib.sha256(actual.encode()).hexdigest())
    except (ValueError,KeyError,TypeError) as e:
        return dict(status='unsupported',reason=str(e),scope=SCOPE)
