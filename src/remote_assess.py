"""Resume remote-lane assessments with the existing private skill/cache/ledger.

Never changes the main shortlist's scoring policy or resets paid attempts.
"""
import argparse,json,os
from datetime import datetime,timezone
from src import fit,assessment_scope
from src import remote_program_jobs as remote
from src.evidence_batch import key,snapshot_hash,context_hash
from src.evidence_fit import scorer_revision

def pending(report,state,policy):
    selected=[]
    for job in report.get('jobs',[]):
        row=remote.classify(job,{},policy,state) if not job.get('remote') else job['remote']
        if row.get('status') not in {'assessment_pending','processing'} or not assessment_scope.allowed(job):continue
        attempt=state.get('attempts',{}).get(key(job),{})
        same=attempt.get('snapshot')==snapshot_hash(job) and attempt.get('context_hash')==policy.get('context_hash')
        if same and attempt.get('count',0)>=2:continue
        selected.append(job)
    selected.sort(key=lambda j:j.get('first_seen_at') or j.get('posted_at') or '',reverse=True)
    return selected

def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--should-continue',action='store_true');parser.add_argument('--max',type=int,default=12);args=parser.parse_args(argv)
    docs=fit.DOCS_DIR;report=remote.read(docs/'remote_jobs.json',{});state=remote.read(docs/'remote_fit_state.json',{'attempts':{}});policy=remote.read(docs/'fit_policy.json',{})
    if args.should_continue:
        report=remote.reconcile(docs.parent) or report
        return 0 if pending(report,state,policy) else 1
    if not report:return 0
    from src.fitment_skill import attach
    rules=attach(fit.load_json(fit.FIT_RULES_FILE,{}));profile=fit.load_json(fit.PROFILE_FILE,{})
    if not profile or not rules.get('evidence_required'):raise RuntimeError('Approved private evidence and skill are required.')
    actual={'context_hash':context_hash(profile,rules,fit._fit_model()),'fitment_skill_hash':rules['fitment_skill_hash'],'scorer_revision':scorer_revision()}
    if any(policy.get(k)!=v for k,v in actual.items()):raise RuntimeError('Main assessment policy changed; remote assessments await policy reconciliation.')
    scores=remote.combined_scores(fit.load_json(fit.FIT_FILE,{}),remote.read(docs/'remote_fit_scores.json',{}))
    # Re-evaluate availability with the latest main scores before reserving work.
    for job in report['jobs']:job['remote']=remote.classify(job,scores,policy,state)
    selected=pending(report,state,policy)[:min(max(0,args.max),12)]
    stamp=datetime.now(timezone.utc).isoformat()
    for job in selected:
        k=key(job);a=state.setdefault('attempts',{}).get(k,{})
        same=a.get('snapshot')==snapshot_hash(job) and a.get('context_hash')==policy['context_hash']
        state['attempts'][k]={'snapshot':snapshot_hash(job),'job_snapshot_hash':snapshot_hash(job),'context_hash':policy['context_hash'],'count':(a.get('count',0) if same else 0)+1,'status':'processing','last_attempt_at':stamp,'pipeline_version':'remote-v1'}
    keys={key(j) for j in report['jobs']}
    def save(updated):
        nonlocal scores
        scores=updated
        for j in selected:
            if remote.current_score(j,updated,policy):state['attempts'][key(j)]['status']='complete'
        remote.write(docs/'remote_fit_scores.json',{k:v for k,v in updated.items() if k in keys})
        state['updated_at']=datetime.now(timezone.utc).isoformat();remote.write(docs/'remote_fit_state.json',state)
        remote.reconcile(docs.parent)
    save(scores)
    if selected:
        try:scores=fit.run(jobs=selected,profile=profile,rules=rules,existing=scores,max_jobs=len(selected),rescore=False,on_scored=save,job_keys=[key(j) for j in selected],jd_text_for={key(j):j.get('remote_jd') or fit.jd_fetch.get_jd_text(j) for j in selected})
        finally:
            for j in selected:
                a=state['attempts'][key(j)]
                if a['status']=='processing':a.update(status='failed',reason='No validated result returned; source, evidence or private retry ledger needs review.')
            save(scores)
    print(json.dumps({'attempted':len(selected),'counts':remote.read(docs/'remote_jobs.json',{}).get('counts',{})}))
    return 0

if __name__=='__main__':raise SystemExit(main())
