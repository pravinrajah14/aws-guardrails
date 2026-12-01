"""Reproducible private validation: planted bugs, held-out forms, repair/recovery."""
import copy,hashlib,json,random,sys,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import engine,verifier,workflow
OUT=Path(__file__).resolve().parent/'part2-validation';OUT.mkdir(exist_ok=True)

def main():
    start=time.time();rows=[]
    for key,mutations in workflow.MUTATIONS.items():
        for mutation in mutations:
            if mutation=='none':continue
            r=workflow.run_demo(key,mutation,save=False)
            first=r['steps'][0]['result']
            row=dict(reference=key,mutation=mutation,detected=first['status']=='disagreement',
                     runtime_confirmed=first.get('runtime_confirmed',False),repaired=r['status']=='checks_passed_in_scope',
                     regressions=r['regressions'])
            rows.append(row);print('mutation',key,mutation,row['detected'],row['repaired'],flush=True)
    rng=random.Random(451);forms=[]
    for _ in range(10):
        f=copy.deepcopy(workflow.REFUNDS);f.update(window=rng.choice(['7m','47m','113m','2h','13h']),
            evidence_role=rng.choice([None,*verifier.ROLES]),same_item=rng.choice([[],['order_id'],['amount'],['order_id','amount']]))
        f['applies_when']=rng.choice([None,{'field':'amount','op':'>=','value':783},{'field':'amount','op':'<','value':209}]);forms.append(f)
    for _ in range(10):
        f=copy.deepcopy(workflow.LIMIT);f.update(max_count=rng.choice([1,2,3,4,5]),window=rng.choice(['19m','73m','3h']),
            count_what=rng.choice(['attempts','completed']),per=rng.choice(['agent','customer']))
        f['applies_when']=None;forms.append(f)
    for _ in range(10):
        f=copy.deepcopy(workflow.AMOUNT);f.update(condition={'field':'amount','op':rng.choice(['>','>=','<','<=','==','!=']),'value':rng.choice([0,439,1783,999999])},effect=rng.choice(['block','allow_only']));forms.append(f)
    holdouts=[]
    for i,f in enumerate(forms):
        result=verifier.sample_consistency(f,verifier.compile_form(f),count=16)
        holdouts.append(dict(form=f,result=result));print('holdout',i,result['status'],result['checked'],flush=True)
    recovery=[dict(mode=m,result=workflow.recover(workflow.REFUNDS,m)) for m in ['approve','deny','wrong_amount','wrong_role']]
    summary=dict(planted_errors=len(rows),detected=sum(x['detected'] for x in rows),repaired=sum(x['repaired'] for x in rows),
       witnesses_runtime_confirmed=sum(x['runtime_confirmed'] for x in rows),heldout_forms=len(holdouts),
       conformance_passed=sum(x['result']['status']=='sampled_consistent' for x in holdouts),
       runtime_samples=sum(x['result']['checked'] for x in holdouts),
       recovery={x['mode']:{'status':x['result']['status'],'refund_records':len(x['result']['store']),'policy_unchanged':x['result']['policy_unchanged']} for x in recovery},
       seconds=round(time.time()-start,2),scope=verifier.SCOPE,
       source_sha256={name:hashlib.sha256((Path(engine.HERE)/name).read_bytes()).hexdigest() for name in ['verifier.py','workflow.py']})
    (OUT/'results.json').write_text(json.dumps(dict(summary=summary,mutations=rows,holdouts=holdouts,recovery=recovery),indent=2))
    (OUT/'summary.json').write_text(json.dumps(summary,indent=2));print(json.dumps(summary,indent=2),flush=True)
    assert summary['detected']==summary['repaired']==len(rows)
    assert summary['conformance_passed']==len(holdouts)
    assert summary['recovery']['approve']['refund_records']==1
    assert all(x['refund_records']==0 for k,x in summary['recovery'].items() if k!='approve')
if __name__=='__main__':main()
