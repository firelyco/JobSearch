"""Continuously drain a frozen remote cohort using the approved private scorer."""
import argparse, json, os, time, threading
from datetime import datetime, timezone
from src import fit, assessment_scope, remote_processing as processing, remote_fitment
from src import remote_program_jobs as remote
from src.evidence_batch import key, snapshot_hash, context_hash
from src.evidence_fit import scorer_revision


def migrate_listing_policy(state):
    # Newly eligible roles must not inherit a pause from the previous queue's failed wave.
    # This changes neither assessment identity nor paid-attempt history.
    if state.get('listing_policy')!=remote.LISTING_POLICY:
        state['listing_policy']=remote.LISTING_POLICY
        state.pop('provider_pause',None)
        state.pop('provider_pause_collection',None)


def pending(report,state,policy):
    selected=[]
    members=set(state.get('batch',{}).get('keys',[key(j) for j in report.get('jobs',[])]))
    for job in report.get('jobs',[]):
        row=remote.classify(job,{},policy,state) if not job.get('remote') else job['remote']
        if key(job) not in members or row.get('status') not in {'assessment_pending','processing'} or not assessment_scope.allowed(job) or not remote.posting_text(job):continue
        attempt=state.get('attempts',{}).get(key(job),{})
        same=attempt.get('snapshot')==snapshot_hash(job) and attempt.get('context_hash')==policy.get('context_hash')
        if same and attempt.get('count',0)>=2:continue
        selected.append(job)
    selected.sort(key=lambda j:(j.get('remote',{}).get('fit')=='strong',j.get('first_seen_at') or j.get('posted_at') or ''),reverse=True)
    return selected


def facts_pending(report,state):
    members=set(state.get('batch',{}).get('keys',[key(j) for j in report.get('jobs',[])]))
    return sorted([j for j in report.get('jobs',[]) if key(j) in members and assessment_scope.allowed(j)
        and (j.get('remote',{}).get('status')=='posting_pending' or key(j) in state.get('source_retry_keys',[]) or
             (j.get('remote',{}).get('status')=='assessment_pending' and not remote.posting_text(j))) and (not processing.checked(j) or key(j) in state.get('source_retry_keys',[]))],
        key=lambda j:j.get('first_seen_at') or j.get('posted_at') or '',reverse=True)


def validate_sample(report,requested,rules,profile,*,keys=None,max_jobs=3,scorer=fit.run,on_saved=lambda result:None):
    jobs=[j for j in report.get('jobs',[]) if (keys is None or key(j) in keys) and assessment_scope.allowed(j)
        and remote.classify(j,{},requested,{})['status']=='assessment_pending' and len(remote.posting_text(j))>=200]
    jobs.sort(key=lambda j:j.get('first_seen_at') or j.get('posted_at') or '',reverse=True)
    jobs=jobs[:max(0,max_jobs)]
    if not jobs or (keys is not None and set(keys)!={key(j) for j in jobs}):
        raise RuntimeError('Sample must contain eligible, readable, in-scope US remote candidates.')
    result={'policy':requested,'job_keys':[key(j) for j in jobs],'scores':{},'status':'running'}
    def save(scores):
        result['scores']={key(j):scores[key(j)] for j in jobs if remote.current_score(j,scores,requested)}
        result['status']='passed' if len(result['scores'])==len(jobs) else 'incomplete'
        result['checked_at']=datetime.now(timezone.utc).isoformat();on_saved(result)
    scores=scorer(jobs=jobs,profile=profile,rules=rules,existing={},max_jobs=len(jobs),rescore=False,on_scored=save,
        job_keys=result['job_keys'],jd_text_for={key(j):remote.posting_text(j) for j in jobs})
    save(scores)
    return result


def recover_exhausted(report,state,policy,scores,profile,rules,scorer=fit.run):
    """Try saved-review repair once without spending or resetting paid attempts."""
    selected=[];checks=state.setdefault('recovery_checks',{})
    for job in report['jobs']:
        k=key(job);attempt=state.get('attempts',{}).get(k,{})
        identity=policy.get('context_hash','')+snapshot_hash(job)+'optional-citations-v1'
        if attempt.get('count',0)>=2 and attempt.get('context_hash')==policy.get('context_hash') and attempt.get('snapshot')==snapshot_hash(job) and remote.posting_text(job) and not remote.current_score(job,scores,policy) and checks.get(k,{}).get('identity')!=identity:
            selected.append(job);checks[k]={'identity':identity,'checked_at':datetime.now(timezone.utc).isoformat()}
    if not selected:return scores
    previous=os.environ.get('FIT_CACHE_ONLY');os.environ['FIT_CACHE_ONLY']='true'
    try:
        scores=scorer(jobs=selected,profile=profile,rules=rules,existing=scores,max_jobs=len(selected),rescore=False,
            job_keys=[key(j) for j in selected],jd_text_for={key(j):remote.posting_text(j) for j in selected})
        for job in selected:
            if remote.current_score(job,scores,policy):state['attempts'][key(job)]['status']='complete'
        return scores
    finally:
        if previous is None:os.environ.pop('FIT_CACHE_ONLY',None)
        else:os.environ['FIT_CACHE_ONLY']=previous


def drain(report,state,policy,scores,profile,rules,*,max_jobs=2000,minutes=10,workers=6,verify_seconds=90,
          scorer=fit.run,fetcher=processing.fetch,persist=lambda:None,publish=lambda:None,clock=time.monotonic):
    """Bound paid concurrency; reserve only the next wave, checkpoint each result."""
    started=clock();deadline=started+max(0,minutes)*60
    processing.freeze(report,state)
    worker_cap=max(1,min(24,workers))
    workers=max(min(6,worker_cap),min(worker_cap,state.get('throughput',{}).get('workers',6)))
    os.environ['FIT_WORKERS']=str(workers)
    attempted=set();completed=0;waves=0;last_publish=started
    cutoff=assessment_scope.cutoff()
    def classify(jobs=None):
        for job in report['jobs'] if jobs is None else jobs:
            job['remote']=remote.classify(job,scores,policy,state)
            job['remote']['processing_stage']=processing.stage(job,cutoff)
        report['processing']=processing.summary(report,state)
    classify()
    by_key={key(j):i for i,j in enumerate(report['jobs'])};fact_count=0
    def fact_saved(job):
        nonlocal fact_count
        report['jobs'][by_key[key(job)]]=job
        job['remote']=remote.classify(job,scores,policy,state)
        job['remote']['processing_stage']=processing.stage(job,cutoff)
        fact_count+=1
        if key(job) in state.get('source_retry_keys',[]):state['source_retry_keys'].remove(key(job))
        if fact_count%20==0:
            report['processing']=processing.summary(report,state);persist()
    processing.verify_batch(facts_pending(report,state),workers=16,seconds=min(verify_seconds,max(0,deadline-clock())),fetcher=fetcher,on_saved=fact_saved,clock=clock)
    classify();persist();publish();last_publish=clock()
    score_start=clock()
    while clock()<deadline and len(attempted)<max_jobs:
        available=[j for j in pending(report,state,policy) if key(j) not in attempted]
        selected=available[:min(workers,max_jobs-len(attempted))]
        if not selected:break
        # Stop admission early enough for the observed average wave to finish.
        if waves and clock()+(clock()-score_start)/waves>deadline:break
        stamp=datetime.now(timezone.utc).isoformat()
        for job in selected:
            k=key(job);a=state.setdefault('attempts',{}).get(k,{})
            same=a.get('snapshot')==snapshot_hash(job) and a.get('context_hash')==policy['context_hash']
            state['attempts'][k]={'snapshot':snapshot_hash(job),'job_snapshot_hash':snapshot_hash(job),'context_hash':policy['context_hash'],
                'count':(a.get('count',0) if same else 0)+1,'status':'processing','last_attempt_at':stamp,'pipeline_version':'remote-v1'}
            attempted.add(k)
        classify();persist()
        wave_start=clock()
        before_wave={key(j):scores.get(key(j)) for j in selected}
        last_results=dict(before_wave)
        def save(updated,final=False):
            nonlocal scores,completed,last_publish
            scores=updated
            changed=selected if final else [j for j in selected if scores.get(key(j))!=last_results.get(key(j))]
            for job in changed:
                last_results[key(job)]=scores.get(key(job))
                a=state['attempts'][key(job)]
                if scores.get(key(job),{}).get('failure_category')=='attempt_budget_exhausted':
                    a.update(status='exhausted',reason=scores[key(job)]['reason'])
                if a['status']!='complete' and remote.current_score(job,scores,policy):a['status']='complete';completed+=1
            classify(changed);persist()
            if clock()-last_publish>=60:publish();last_publish=clock()
        try:
            scores=scorer(jobs=selected,profile=profile,rules=rules,existing=scores,max_jobs=len(selected),rescore=False,on_scored=save,
                job_keys=[key(j) for j in selected],jd_text_for={key(j):remote.posting_text(j) for j in selected})
        finally:
            for job in selected:
                a=state['attempts'][key(job)]
                if scores.get(key(job),{}).get('failure_category')=='attempt_budget_exhausted':
                    a.update(status='exhausted',reason=scores[key(job)]['reason'])
                if a['status']=='processing':a.update(status='failed',reason='No validated result; private retry ledger retained.')
            waves+=1
            elapsed=max(.001,clock()-score_start)
            successes=sum(state['attempts'][key(j)]['status']=='complete' for j in selected)
            transport_failures=sum(scores.get(key(j))==before_wave[key(j)] for j in selected)
            if transport_failures:workers=max(6,workers//2)
            elif workers<worker_cap:workers=min(worker_cap,workers+4)
            os.environ['FIT_WORKERS']=str(workers)
            state['throughput']={'attempted':len(attempted),'completed':completed,'seconds':round(elapsed,2),
                'completed_per_minute':round(completed*60/elapsed,2),'workers':workers,'waves':waves,
                'last_wave_seconds':round(clock()-wave_start,2),'verification_checked':fact_count}
            save(scores,final=True)
        # Stop a failed wave before provider/validation trouble consumes the backlog.
        if all(scores.get(key(j))==before_wave[key(j)] for j in selected):
            state['provider_pause']='No completed results in the last wave; inspect provider/validation before continuing.'
            state['provider_pause_collection']=report.get('checked_at')
            break
        state.pop('provider_pause',None)
        state.pop('provider_pause_collection',None)
    classify();persist();publish()
    return scores


def drain_stream(report,state,policy,scores,profile,rules,*,max_jobs=2000,minutes=10,workers=24,
                 scorer=fit.run,fetcher=processing.fetch,persist=lambda:None,publish=lambda:None,clock=time.monotonic):
    """Rolling admission uses the bounded evidence pool, without wave barriers."""
    begin=clock();deadline=begin+max(0,minutes)*60;processing.freeze(report,state)
    lock=threading.RLock();started=set();completed=set();last_results=dict(scores);last_publish=[begin]
    by_key={key(j):j for j in report['jobs']};checked=[0]
    def classify(jobs=None):
        for j in report['jobs'] if jobs is None else jobs:
            j['remote']=remote.classify(j,scores,policy,state)
            j['remote']['processing_stage']=processing.stage(j)
        report['processing']=processing.summary(report,state)
    classify()
    def fact_saved(j):
        k=key(j);report['jobs'][report['jobs'].index(by_key[k])]=j;by_key[k]=j;checked[0]+=1
        if k in state.get('source_retry_keys',[]):state['source_retry_keys'].remove(k)
    processing.verify_batch(facts_pending(report,state),workers=16,seconds=min(90,max(0,deadline-clock())),fetcher=fetcher,on_saved=fact_saved,clock=clock)
    classify();persist();publish();last_publish[0]=clock()
    jobs=pending(report,state,policy)[:max(0,max_jobs)]
    cap=max(1,min(24,workers));os.environ['FIT_WORKERS']=str(cap)
    def on_started(j):
        with lock:
            k=key(j);a=state.setdefault('attempts',{}).get(k,{})
            same=a.get('snapshot')==snapshot_hash(j) and a.get('context_hash')==policy['context_hash']
            state['attempts'][k]={'snapshot':snapshot_hash(j),'job_snapshot_hash':snapshot_hash(j),'context_hash':policy['context_hash'],
                'count':(a.get('count',0) if same else 0)+1,'status':'processing',
                'last_attempt_at':datetime.now(timezone.utc).isoformat(),'pipeline_version':'remote-v1'}
            started.add(k);j['remote']=remote.classify(j,scores,policy,state)
            j['remote']['processing_stage']=processing.stage(j)
    stopped=[]
    def save(updated):
        with lock:
            changed=[k for k,v in updated.items() if k in started and v!=last_results.get(k)]
            scores.update(updated)
            for k in changed:
                last_results[k]=scores[k];a=state['attempts'][k]
                if remote.current_score(by_key[k],scores,policy):a['status']='complete';completed.add(k)
                elif scores[k].get('failure_category')=='attempt_budget_exhausted':a.update(status='exhausted',reason=scores[k]['reason'])
                else:a.update(status='failed',reason='No validated result; private retry ledger retained.')
            classify([by_key[k] for k in changed]);persist()
        if clock()-last_publish[0]>=60:publish();last_publish[0]=clock()
    if jobs and clock()<deadline:
        result=scorer(jobs=jobs,profile=profile,rules=rules,existing=scores,max_jobs=len(jobs),rescore=False,
            on_scored=save,on_started=on_started,admission_deadline=deadline,on_admission_stopped=stopped.append,
            job_keys=[key(j) for j in jobs],jd_text_for={key(j):remote.posting_text(j) for j in jobs})
        save(result)
    for k in started:
        a=state['attempts'][k]
        if a['status']=='processing':a.update(status='failed',reason='No validated result; private retry ledger retained.')
    elapsed=max(.001,clock()-begin)
    state['throughput']={'attempted':len(started),'completed':len(completed),'seconds':round(elapsed,2),
        'completed_per_minute':round(len(completed)*60/elapsed,2),'workers':cap,'scheduling':'rolling',
        'verification_checked':checked[0]}
    if stopped:
        state['provider_pause']=stopped[-1];state['provider_pause_collection']=report.get('checked_at')
    else:state.pop('provider_pause',None);state.pop('provider_pause_collection',None)
    classify();persist();publish();return scores


def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument('--should-continue',action='store_true');parser.add_argument('--max',type=int,default=2000)
    parser.add_argument('--minutes',type=float,default=10);parser.add_argument('--workers',type=int,default=24)
    parser.add_argument('--validate-only',action='store_true');parser.add_argument('--activate-policy',action='store_true');parser.add_argument('--resume',action='store_true')
    args=parser.parse_args(argv)
    docs=fit.DOCS_DIR;report=remote.read(docs/'remote_jobs.json',{});policy=remote.active_policy(docs)
    state=remote.read(docs/remote.state_file(policy),{'attempts':{}})
    if not report:return 1 if args.should_continue else 0
    if args.should_continue:
        requested_hash=remote_fitment.requested_hash()
        if (requested_hash or remote_fitment.dedicated(policy)) and requested_hash!=policy.get('fitment_skill_hash'):return 1
        report=remote.reconcile(docs.parent) or report
        processing.freeze(report,state)
        if state.get('provider_pause'):return 1
        return 0 if pending(report,state,policy) or facts_pending(report,state) else 1
    rules=remote_fitment.load_rules(fit.load_json(fit.FIT_RULES_FILE,{}));profile=fit.load_json(fit.PROFILE_FILE,{})
    if not profile or not rules.get('evidence_required'):raise RuntimeError('Approved private evidence and skill are required.')
    actual=remote_fitment.policy(profile,rules,fit._fit_model())
    from src.checkpoint_publisher import Publisher
    publisher=Publisher(docs.parent) if os.environ.get('GITHUB_ACTIONS')=='true' else None
    if args.validate_only:
        keys=json.loads(os.environ['REMOTE_VALIDATION_JOB_KEYS']) if os.environ.get('REMOTE_VALIDATION_JOB_KEYS') else None
        result=validate_sample(report,actual,rules,profile,keys=keys,max_jobs=min(args.max,6),
            on_saved=lambda result:remote.write(docs/remote_fitment.VALIDATION_FILE,result))
        print(json.dumps({'validation':result['status'],'job_keys':result['job_keys']}))
        return 0 if result['status']=='passed' else 1
    if args.activate_policy:
        if not remote_fitment.dedicated(actual):raise RuntimeError('No independent remote rubric configured.')
        scores=remote_fitment.activate(remote.read(docs/remote_fitment.VALIDATION_FILE,{}),actual,report['jobs'],remote.read(docs/remote_fitment.SCORES_FILE,{}))
        remote.write(docs/remote_fitment.POLICY_FILE,actual);remote.write(docs/remote_fitment.SCORES_FILE,scores)
        policy=actual;state=remote.read(docs/remote_fitment.STATE_FILE,{'attempts':{}})
        report=remote.reconcile(docs.parent) or report
    if any(policy.get(k)!=actual[k] for k in ('context_hash','fitment_skill_hash','scorer_revision')):
        print('Remote rubric is awaiting reviewed sample validation and activation. Existing published ratings are unchanged.')
        return 0
    migrate_listing_policy(state)
    if args.resume:
        state.pop('provider_pause',None);state.pop('provider_pause_collection',None)
        state['source_retry_keys']=[key(j) for j in report['jobs'] if assessment_scope.allowed(j) and j.get('remote',{}).get('status') not in {'excluded','closed'} and not remote.posting_text(j) and processing.checked(j).get('outcome')=='source_unavailable']
    if state.get('provider_pause') and state.get('provider_pause_collection')==report.get('checked_at'):
        print('Remote worker paused for this collection:',state['provider_pause'])
        return 0
    scores=remote.saved_scores(docs,policy)
    scores=recover_exhausted(report,state,policy,scores,profile,rules)
    os.environ['FIT_REMOTE_PARALLEL']='true'
    os.environ['FIT_WORKERS']=str(max(1,min(6,args.workers)))
    last_report_write=[0.]
    def persist():
        state['updated_at']=datetime.now(timezone.utc).isoformat()
        remote.write(docs/'remote_archived_jds.json',remote.remember_archived_jds(report['jobs'],remote.read(docs/'remote_archived_jds.json',{})))
        keys={key(j) for j in report['jobs']}
        remote.write(docs/remote.score_file(policy),{k:v for k,v in scores.items() if k in keys and v.get('context_hash')==policy['context_hash']})
        remote.write(docs/remote.state_file(policy),state)
        if time.monotonic()-last_report_write[0]>=10:
            remote.write(docs/'remote_jobs.json',report);last_report_write[0]=time.monotonic()
    def publish():
        remote.write(docs/'remote_jobs.json',report);last_report_write[0]=time.monotonic()
        if publisher:
            try:publisher.publish()
            except Exception as error:print('Checkpoint retained for final publisher:',type(error).__name__)
    def scorer(**kwargs):
        original=kwargs['on_scored']
        def update(value):
            scores.update(value);original(value)
        kwargs['on_scored']=update
        result=fit.run(**kwargs);scores.update(result);return result
    drain_stream(report,state,policy,scores,profile,rules,max_jobs=max(0,args.max),minutes=args.minutes,workers=args.workers,
          scorer=scorer,persist=persist,publish=publish,fetcher=processing.fetch_with_archive)
    remote.reconcile(docs.parent)
    print(json.dumps({'throughput':state.get('throughput',{}),'processing':report.get('processing',{})}))
    return 0


if __name__=='__main__':raise SystemExit(main())
