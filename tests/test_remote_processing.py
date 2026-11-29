import copy
import unittest
import threading,time
from unittest.mock import patch
from src import remote_processing as p, remote_assess as a, remote_program_jobs as r
from src.checkpoint_publisher import merge_remote_report
from src.evidence_batch import key
from tests.test_remote_program_jobs import job,score,POLICY,NOW


class RemoteProcessing(unittest.TestCase):
    def test_listing_policy_unblocks_new_queue_without_resetting_paid_attempts(self):
        state={'provider_pause':'Old queue failed','provider_pause_collection':'old','attempts':{'existing':{'count':2,'status':'failed'}}}
        a.migrate_listing_policy(state)
        self.assertNotIn('provider_pause',state)
        self.assertEqual(state['attempts']['existing']['count'],2)
        state['provider_pause']='New queue failure'
        a.migrate_listing_policy(state)
        self.assertEqual(state['provider_pause'],'New queue failure')
    def report(self,n=25):
        return r.build([job(id=str(i),url='https://example.com/jobs/'+str(i)) for i in range(n)],{},POLICY,now=NOW)

    def scorer(self,**kw):
        result=dict(kw['existing'])
        self.assertFalse(kw['rescore'])
        self.assertLessEqual(len(kw['jobs']),6)
        for j in kw['jobs']:
            result[key(j)]=score(j)
            kw['on_scored'](result)
        return result

    def test_drains_more_than_twelve_without_restart_and_does_not_rescore(self):
        report=self.report();state={};scores={}
        scores=a.drain(report,state,POLICY,scores,{}, {},scorer=self.scorer)
        self.assertEqual(state['throughput']['completed'],25)
        self.assertEqual(state['throughput']['waves'],5)
        self.assertEqual(report['processing']['status'],'complete')
        self.assertEqual(report['processing']['percent'],100)
        counts=copy.deepcopy(state['attempts'])
        with patch('src.llm_client.build_client',side_effect=AssertionError('No new model calls')):
            a.drain(report,state,POLICY,scores,{}, {},scorer=lambda **kw:self.fail('Completed jobs must be reused'))
        self.assertEqual(state['attempts'],counts)

    def test_remote_pool_ramps_up_and_backs_off_without_changing_retry_policy(self):
        report=self.report(50);state={};sizes=[]
        def scorer(**kw):
            sizes.append(len(kw['jobs']));result=dict(kw['existing'])
            for j in kw['jobs']:
                result[key(j)]=score(j);kw['on_scored'](result)
            return result
        a.drain(report,state,POLICY,{}, {},{},workers=24,scorer=scorer)
        self.assertEqual(sizes[:3],[6,10,14])
        self.assertLessEqual(max(sizes),24)
        self.assertEqual(report['processing']['finished'],50)

    def test_continuation_reuses_24_workers_from_its_first_wave(self):
        import os
        report=self.report(24);state={'throughput':{'workers':24}}
        def scorer(**kw):
            self.assertEqual(os.environ['FIT_WORKERS'],'24')
            return {key(j):score(j) for j in kw['jobs']}
        a.drain(report,state,POLICY,{}, {},{},workers=24,scorer=scorer)
        self.assertEqual(report['processing']['finished'],24)

    def test_exhausted_private_budgets_finalize_without_pausing_unrelated_jobs(self):
        report=self.report(7);state={}
        def scorer(**kw):
            result=dict(kw['existing'])
            for j in kw['jobs']:result[key(j)]={'recommendation':'review','validated':False,'failure_category':'attempt_budget_exhausted','reason':'Private attempt limit reached'}
            kw['on_scored'](result);return result
        a.drain(report,state,POLICY,{}, {},{},workers=24,scorer=scorer)
        self.assertEqual(report['processing']['waiting'],0)
        self.assertEqual(report['processing']['blocked'],0)
        self.assertEqual(report['processing']['unassessed'],7)
        self.assertNotIn('provider_pause',state)
        self.assertTrue(all(v['count']==1 and v['status']=='exhausted' for v in state['attempts'].values()))

    def test_rolling_admission_does_not_reserve_future_jobs_and_reuses_completed(self):
        report=self.report(25);state={};ticks=[0]
        def scorer(**kw):
            self.assertEqual(len(kw['jobs']),25);self.assertFalse(kw['rescore'])
            result=dict(kw['existing'])
            for j in kw['jobs']:
                if ticks[0]>=kw['admission_deadline']:break
                kw['on_started'](j);result[key(j)]=score(j);kw['on_scored'](result);ticks[0]+=30
            return result
        scores=a.drain_stream(report,state,POLICY,{}, {},{},minutes=1,scorer=scorer,clock=lambda:ticks[0])
        self.assertEqual(len(state['attempts']),2)
        self.assertEqual(report['processing']['waiting'],23)
        self.assertEqual(state['throughput']['scheduling'],'rolling')
        def rest(**kw):
            result=dict(kw['existing'])
            for j in kw['jobs']:
                self.assertNotIn(key(j),scores);kw['on_started'](j);result[key(j)]=score(j);kw['on_scored'](result)
            return result
        scores=a.drain_stream(report,state,POLICY,scores,{}, {},scorer=rest)
        self.assertEqual(report['processing']['waiting'],0)
        self.assertEqual(report['processing']['blocked'],0)
        a.drain_stream(report,state,POLICY,scores,{}, {},scorer=lambda **kw:self.fail('Completed jobs are cached'))

    def test_rolling_provider_stop_retains_unstarted_queue_and_budget(self):
        report=self.report(25);state={}
        def scorer(**kw):
            result=dict(kw['existing'])
            for j in kw['jobs'][:6]:
                kw['on_started'](j);result[key(j)]={'recommendation':'review','validated':False,'failure_category':'provider_unavailable'}
            kw['on_scored'](result);kw['on_admission_stopped']('Provider unavailable');return result
        a.drain_stream(report,state,POLICY,{}, {},{},scorer=scorer)
        self.assertEqual(len(state['attempts']),6)
        self.assertEqual(report['processing']['waiting'],25)
        self.assertEqual(state['provider_pause'],'Provider unavailable')

    def test_failed_wave_pauses_without_retrying_or_reserving_rest(self):
        report=self.report();state={}
        a.drain(report,state,POLICY,{}, {},{},scorer=lambda **kw:kw['existing'])
        self.assertEqual(len(state['attempts']),6)
        self.assertTrue(all(v['count']==1 for v in state['attempts'].values()))
        self.assertIn('provider_pause',state)
        self.assertEqual(report['processing']['waiting'],25)
        self.assertNotEqual(report['processing']['status'],'complete')

    def test_content_validation_failure_does_not_pause_other_jobs_or_collapse_pool(self):
        report=self.report(15);state={'throughput':{'workers':1}};sizes=[]
        def scorer(**kw):
            sizes.append(len(kw['jobs']));result=dict(kw['existing'])
            for j in kw['jobs']:
                result[key(j)]={'recommendation':'review','validated':False}
            kw['on_scored'](result);return result
        a.drain(report,state,POLICY,{}, {},{},workers=24,scorer=scorer)
        self.assertEqual(len(state['attempts']),15)
        self.assertNotIn('provider_pause',state)
        self.assertEqual(sizes,[6,9])
        self.assertEqual(report['processing']['waiting'],15)

    def test_readable_stale_source_is_assessed_with_unverified_open_status_note(self):
        j=job(remote_source_unverified=True,description=job()['description']*5)
        report=r.build([j],{},POLICY,now=NOW);state={}
        self.assertEqual(report['jobs'][0]['remote']['status'],'assessment_pending')
        a.drain(report,state,POLICY,{}, {},{},scorer=self.scorer)
        self.assertEqual(report['processing']['waiting'],0)
        self.assertEqual(report['processing']['blocked'],0)
        self.assertEqual(report['jobs'][0]['remote']['status'],'qualified')
        self.assertIn('open status needs verification',' '.join(report['jobs'][0]['remote']['reasons']))

    def test_exhausted_recovery_is_cache_only_and_preserves_attempt_count(self):
        report=self.report(1);j=report['jobs'][0]
        state={'attempts':{key(j):{'snapshot':r.snapshot_hash(j),'context_hash':POLICY['context_hash'],'count':2,'status':'failed'}}}
        def scorer(**kw):
            import os
            self.assertEqual(os.environ['FIT_CACHE_ONLY'],'true');self.assertFalse(kw['rescore'])
            return {key(j):score(j)}
        result=a.recover_exhausted(report,state,POLICY,{}, {},{},scorer=scorer)
        self.assertEqual(state['attempts'][key(j)]['count'],2)
        self.assertEqual(state['attempts'][key(j)]['status'],'complete')
        self.assertIn(key(j),result)

    def test_retry_limit_survives_continuation(self):
        report=self.report(1);j=report['jobs'][0]
        state={'attempts':{key(j):{'snapshot':r.snapshot_hash(j),'context_hash':POLICY['context_hash'],'count':2,'status':'failed'}}}
        a.drain(report,state,POLICY,{}, {},{},scorer=lambda **kw:self.fail('Exhausted attempts'))
        self.assertEqual(report['processing']['blocked'],0)
        self.assertEqual(report['processing']['unassessed'],1)
        self.assertEqual(report['jobs'][0]['remote']['status'],'unassessed')
        self.assertEqual(state['attempts'][key(j)]['count'],2)

    def test_unpublished_salary_is_assessed_and_completes_with_note(self):
        j=job(description=('Lead technical program delivery across teams. '*12))
        report=r.build([j],{},POLICY,now=NOW);state={}
        a.drain(report,state,POLICY,{}, {},{},scorer=self.scorer,fetcher=lambda j:self.fail('Full employer body already saved'))
        self.assertEqual(report['processing']['waiting'],0)
        self.assertEqual(report['processing']['blocked'],0)
        self.assertEqual(report['processing']['finished'],1)
        self.assertEqual(report['processing']['status'],'complete')
        self.assertEqual(report['jobs'][0]['remote']['status'],'qualified')
        self.assertIn('Pay not published in captured posting',report['jobs'][0]['remote']['notes'])
        self.assertEqual(len(a.facts_pending(report,state)),0)

    def test_failed_source_remains_blocked_and_spends_no_ai(self):
        j=job(description='',location='Remote - United States')
        report=r.build([j],{},POLICY,now=NOW);state={}
        a.drain(report,state,POLICY,{}, {},{},scorer=lambda **kw:self.fail('No employer text'),fetcher=lambda j:(_ for _ in ()).throw(TimeoutError()))
        self.assertEqual(report['processing']['blocked'],0)
        self.assertEqual(report['processing']['unassessed'],1)
        self.assertEqual(report['jobs'][0]['remote']['status'],'unassessed')
        self.assertEqual(report['jobs'][0]['remote_verification']['outcome'],'source_unavailable')

    def test_explicit_source_retry_is_consumed_once_without_touching_paid_history(self):
        j=job(description='',location='Remote - United States')
        j['remote_verification']={'identity':p.identity(j),'outcome':'source_unavailable'}
        report=r.build([j],{},POLICY,now=NOW);state={'source_retry_keys':[key(j)]};calls=[]
        def fetcher(j):calls.append(key(j));raise TimeoutError()
        a.drain(report,state,POLICY,{}, {},{},scorer=lambda **kw:self.fail('No JD'),fetcher=fetcher)
        self.assertEqual(calls,[key(j)]);self.assertEqual(state['source_retry_keys'],[])
        a.drain(report,state,POLICY,{}, {},{},scorer=lambda **kw:self.fail('No JD'),fetcher=fetcher)
        self.assertEqual(len(calls),1)

    def test_archive_recovery_requires_exact_role_and_keeps_source_warning(self):
        j=job(description='',location='Remote - United States')
        prior={'job':{k:j.get(k) for k in ('title','company','location','url')},'job_text':'Original employer program duties. '*20}
        with patch.dict('os.environ',{'JOBSEARCH_ARCHIVE_JD_EXPORT_APPROVED':'true'}),patch.object(p,'fetch',side_effect=TimeoutError()),patch('src.private_fit_store.load_private',return_value=prior):
            recovered=p.verify(j,p.fetch_with_archive)
        self.assertEqual(recovered['remote_jd'],prior['job_text'])
        self.assertTrue(recovered['remote_source_unverified'])
        self.assertEqual(recovered['open_status'],'unverified_source_failure')
        with patch.object(p,'fetch',side_effect=TimeoutError()),patch('src.private_fit_store.load_private',return_value={**prior,'job':{}}):
            self.assertEqual(p.verify(j,p.fetch_with_archive)['remote_verification']['outcome'],'source_unavailable')
        with patch.object(p,'fetch',return_value={'closed':True}),patch('src.private_fit_store.load_private') as load:
            self.assertEqual(p.fetch_with_archive(j),{'closed':True});load.assert_not_called()

    def test_private_archive_export_is_disabled_without_explicit_approval(self):
        j=job(description='');j['remote_verification']={'identity':p.identity(j),'outcome':'source_unavailable'}
        with patch.dict('os.environ',{'JOBSEARCH_ARCHIVE_JD_EXPORT_APPROVED':''}),patch('src.private_fit_store.load_private') as load:
            self.assertEqual(p.verify(j,p.fetch_with_archive)['remote_verification']['outcome'],'source_unavailable')
            load.assert_not_called()

    def test_freeze_excludes_new_arrivals_until_batch_finishes(self):
        report=self.report(1);state={};p.freeze(report,state)
        other=job(id='new',url='https://example.com/jobs/new')
        other['remote']=r.classify(other,{},POLICY)
        report['jobs'].append(other)
        self.assertEqual(len(a.pending(report,state,POLICY)),1)
        self.assertEqual(p.summary(report,state)['new_arrivals'],1)
        self.assertEqual(p.summary(report,state)['total'],1)

    def test_old_cutoff_not_queued_or_paid(self):
        report=r.build([job(posted_at='2026-09-01T00:00:00Z')],{},POLICY,now=NOW);state={}
        a.drain(report,state,POLICY,{}, {},{},scorer=lambda **kw:self.fail('Before cutoff'))
        self.assertEqual(report['processing']['outside_scope'],1)
        self.assertEqual(report['processing']['waiting'],0)

    def test_time_budget_stops_admission_without_reserving_all_jobs(self):
        report=self.report(25);state={};ticks=[0]
        def scorer(**kw):
            result=self.scorer(**kw);ticks[0]+=60;return result
        a.drain(report,state,POLICY,{}, {},{},minutes=1,scorer=scorer,clock=lambda:ticks[0])
        self.assertEqual(len(state['attempts']),6)
        self.assertEqual(report['processing']['waiting'],19)

    def test_verification_budget_stops_new_requests(self):
        ticks=[0]
        def fetch(j):ticks[0]+=2;return {'text':'description '*40}
        result=p.verify_batch([job(source='unknown',description='',id=str(i)) for i in range(20)],workers=1,seconds=1,clock=lambda:ticks[0],fetcher=fetch)
        self.assertEqual(len(result),1)

    def test_verification_uses_bounded_parallel_requests(self):
        counts={'active':0,'peak':0};lock=threading.Lock()
        def fetch(j):
            with lock:
                counts['active']+=1;counts['peak']=max(counts['peak'],counts['active'])
            time.sleep(.01)
            with lock:counts['active']-=1
            return {'text':'Full employer posting '*30}
        result=p.verify_batch([job(source='unknown',description='',id=str(i)) for i in range(12)],workers=4,fetcher=fetch)
        self.assertEqual(len(result),12)
        self.assertGreater(counts['peak'],1);self.assertLessEqual(counts['peak'],4)

    def test_new_employer_facts_unlock_assessment_with_same_semantic_identity(self):
        j=job(description='',salary_text='Annual USD base salary: $80,000 - $120,000.')
        report=r.build([j],{},POLICY,now=NOW);state={}
        body='Lead programs. Annual USD base salary: $80,000 - $120,000. '+('Cross-functional technical program leadership. '*10)
        def scorer(**kw):
            result=dict(kw['existing'])
            for item in kw['jobs']:
                self.assertEqual(kw['jd_text_for'][key(item)],body.strip())
                result[key(item)]=score(item,assessment_cache_key=r.digest({'context':POLICY['context_hash'],'jd':r.content_hash(body),'job':{k:item.get(k) for k in ('title','company','location','url')}}))
            kw['on_scored'](result);return result
        a.drain(report,state,POLICY,{}, {},{},scorer=scorer,fetcher=lambda j:{'text':body})
        self.assertEqual(report['processing']['status'],'complete')
        self.assertEqual(report['jobs'][0]['remote']['status'],'qualified')

    def test_poll_publish_preserves_checks_only_for_unchanged_content(self):
        base=self.report(1);local=copy.deepcopy(base);latest=copy.deepcopy(base)
        latest['checked_at']='2026-11-30T00:00:00Z'
        local['jobs'][0]['remote_verification']={'identity':p.identity(local['jobs'][0]),'outcome':'checked'}
        merged=merge_remote_report(base,local,latest)
        self.assertIn('remote_verification',merged['jobs'][0])
        latest['jobs'][0]['remote_jd']='Changed required qualifications'
        merged=merge_remote_report(base,local,latest)
        self.assertNotIn('remote_verification',merged['jobs'][0])


if __name__=='__main__':unittest.main()
