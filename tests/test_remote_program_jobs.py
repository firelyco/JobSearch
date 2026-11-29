import copy,json,tempfile,unittest
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
from src import remote_program_jobs as r,remote_assess
from src.evidence_batch import key,snapshot_hash

NOW=datetime(2026,11,29,tzinfo=timezone.utc)
POLICY={'context_hash':'evidence','fitment_skill_hash':'skill','scorer_revision':'revision'}

def job(**overrides):
    return {'source':'greenhouse','company':'newstartup','id':'1','title':'Program Manager','location':'Remote - United States','url':'https://job-boards.greenhouse.io/newstartup/jobs/1','description':'Lead technical cross-functional programs. Annual USD base salary: $80,000 - $120,000.','posted_at':'2026-11-20T00:00:00Z',**overrides}

def score(j,career='strong',**overrides):
    return {**POLICY,'validated':True,'career_fit':career,'recommendation':'medium','comp_status':'below_floor','job_snapshot_hash':snapshot_hash(j),'scored_at':'2026-11-29T00:00:00Z','reason':'Career evidence supports this role. Posted base salary is below the minimum or location requires confirmation.',**overrides}

class RemoteEligibility(unittest.TestCase):
    def test_explicit_workplace_type_overrides_legacy_remote_label_and_flag(self):
        for mode in ['Hybrid','OnSite','On-site','On Site']:
            j=job(is_remote=True,workplace_type=mode)
            row=r.classify(j,{key(j):score(j)},POLICY)
            self.assertEqual(row['status'],'excluded',mode)
            self.assertIn(mode,row['remote']['quote'])
    def test_duplicate_discovery_listing_cannot_drop_native_hybrid_evidence(self):
        j=job(source='web_discovery');native={**j,'source':'ashby','workplace_type':'Hybrid','is_remote':True}
        report=r.build([j,native],{},POLICY,now=NOW)
        self.assertEqual(len(report['jobs']),1)
        self.assertEqual(report['jobs'][0]['remote']['status'],'excluded')
        self.assertEqual(report['jobs'][0]['workplace_type'],'Hybrid')
    def test_verified_workplace_metadata_survives_legacy_collection_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);docs=root/'docs';j=job();typed={**j,'workplace_type':'Hybrid','is_remote':True}
            r.write(docs/'remote_jobs.json',r.build([typed],{},POLICY,now=NOW))
            report=r.collect([j],{}, {},POLICY,root=root,now=NOW,limit=0)
            self.assertEqual(report['jobs'][0]['workplace_type'],'Hybrid')
            self.assertEqual(report['jobs'][0]['remote']['status'],'excluded')
            self.assertEqual(snapshot_hash(report['jobs'][0]),snapshot_hash(j))
    def test_amazon_excluded_without_affecting_other_employers(self):
        for changes in [dict(company='amazon'),dict(company='Amazon.com Services LLC'),dict(company='Amazon Web Services'),dict(company='AWS'),dict(source='amazon_jobs'),dict(url='https://www.amazon.jobs/en/jobs/123')]:
            j=job(**changes)
            self.assertTrue(r.excluded_employer(j))
            self.assertEqual(r.classify(j,{key(j):score(j)},POLICY)['status'],'excluded')
            self.assertEqual(remote_assess.pending(r.build([j],{},POLICY,now=NOW),{},POLICY),[])
        self.assertFalse(r.excluded_employer(job(company='Other startup')))
    def test_broad_titles_not_just_senior_tpm(self):
        for title in ['TPM','Technical Program Manager','Manager TPM','Director TPM','VP Technical Program Management','Program Manager','Head of Program Management','Engineering Program Manager','VP Enterprise PMO']:
            self.assertTrue(r.role_candidate(job(title=title)),title)
        self.assertFalse(r.role_candidate(job(title='Account Executive')))
    def test_100k_upper_bound_and_career_fit_independent_of_main_250k_gate(self):
        j=job();row=r.classify(j,{key(j):score(j)},POLICY)
        self.assertEqual(row['status'],'qualified');self.assertEqual(row['fit'],'strong');self.assertEqual(row['salary']['maximum'],120000)
        self.assertNotIn('below the minimum',row['fit_reason'])
    def test_exact_100k_and_below_100k(self):
        for high,status in [(100000,'qualified'),(99999,'excluded')]:
            j=job(description=f'Annual USD base salary: $80,000 - ${high:,}.')
            self.assertEqual(r.classify(j,{key(j):score(j)},POLICY)['status'],status)
    def test_missing_pay_is_informational_not_invented(self):
        j=job(description='Deliver programs. Competitive pay plus equity and benefits.')
        row=r.classify(j,{key(j):score(j)},POLICY)
        self.assertEqual(row['status'],'qualified');self.assertIsNone(row['salary']['maximum'])
        self.assertIn('Pay not published in captured posting',row['notes'])
        self.assertEqual(r.classify(j,{},POLICY)['status'],'assessment_pending')
    def test_us_missing_remote_wording_is_listed_with_note_after_review(self):
        j=job(location='Cupertino, United States')
        row=r.classify(j,{key(j):score(j)},POLICY)
        self.assertEqual(row['status'],'qualified')
        self.assertIn('Remote work not confirmed',row['notes'])
        self.assertFalse(row['details_verified'])
    def test_foreign_locations_do_not_enter_us_lane_or_spend_inference(self):
        for location in ['China, Shenzhen','IN KA BANGALORE Home Office PTPP1','Remote - Canada','London, UK','Singapore','Worldwide Remote','Remote','San Jose, Costa Rica']:
            j=job(location=location)
            self.assertEqual(r.classify(j,{},POLICY)['status'],'excluded',location)
            self.assertEqual(remote_assess.pending(r.build([j],{},POLICY,now=NOW),{},POLICY),[],location)
    def test_total_compensation_does_not_qualify(self):
        j=job(description='Total compensation: USD $100,000 - $200,000 including equity and bonus.')
        self.assertEqual(r.salary_evidence(j)['status'],'pending')
    def test_foreign_currency_never_becomes_us_base(self):
        j=job(description='Base salary range: CAD $150,000 - $200,000.')
        self.assertEqual(r.salary_evidence(j)['status'],'pending')
    def test_hourly_requires_explicit_paid_hours_and_is_labelled(self):
        j=job(description='Base pay range: USD 60 - 80 per hour. Contract provides 2,000 paid hours per year.')
        pay=r.salary_evidence(j);self.assertEqual(pay['maximum'],160000);self.assertTrue(pay['bands'][0]['annualized'])
        self.assertEqual(r.salary_evidence(job(description='Base pay range: USD 60 - 80 per hour.'))['status'],'pending')
    def test_hybrid_requirement_in_body_overrides_remote_tag(self):
        j=job(description='This role uses a hybrid schedule in our office 3 days weekly.',is_remote=True)
        self.assertEqual(r.remote_evidence(j)['status'],'excluded')
        j=job(description='This role requires flexibility to come into the office on short notice.',is_remote=True)
        self.assertEqual(r.remote_evidence(j)['status'],'excluded')
        j=job(description='Location / work model: San Francisco, CA; work model to confirm.',is_remote=True)
        self.assertEqual(r.remote_evidence(j)['status'],'pending')
    def test_verified_jd_reuses_exact_semantic_identity_without_changing_job_snapshot(self):
        j=job();j['remote_jd']=j['description'];s=score(j)
        s['assessment_cache_key']=r.digest({'context':POLICY['context_hash'],'jd':r.content_hash(j['remote_jd']),'job':{k:j.get(k) for k in ('title','company','location','url')}})
        self.assertEqual(r.classify(j,{key(j):s},POLICY)['status'],'qualified')
        changed={**j,'remote_jd':j['remote_jd']+' Required automotive experience.'}
        self.assertEqual(r.classify(changed,{key(j):s},POLICY)['status'],'assessment_pending')
    def test_same_employer_requisition_across_urls_is_one_job(self):
        identifier='34f83a57-280d-4ee6-9f99-bcc06d8ab4ea'
        a=job(id=identifier,url='https://jobs.ashbyhq.com/newstartup/'+identifier)
        b=job(source='web_discovery',id='web',url='https://careers.example.com/job/'+identifier.replace('-','')+'/program-manager')
        self.assertEqual(len(r.build([a,b],{},POLICY,now=NOW)['jobs']),1)
    def test_remote_geographies(self):
        for loc,status in [('Remote - USA','eligible'),('Remote; United States','eligible'),('Worldwide Remote','eligible'),('Remote - Canada only','excluded'),('Remote - London, UK','excluded'),('Hybrid - New York, NY','excluded'),('Remote','pending')]:
            self.assertEqual(r.remote_evidence(job(location=loc))['status'],status,loc)
    def test_remote_pronoun_us_and_company_worldwide_not_location_evidence(self):
        j=job(location='Remote',description='This is a fully remote role. Work remotely with us. We serve customers worldwide.')
        self.assertEqual(r.remote_evidence(j)['status'],'pending')
    def test_explicit_us_remote_body(self):
        j=job(location='',description='This is a fully remote position based in the United States.')
        self.assertEqual(r.remote_evidence(j)['status'],'eligible')
    def test_global_remote_us_exclusion(self):
        j=job(location='Worldwide remote',description='Work remotely anywhere except the United States.')
        self.assertEqual(r.remote_evidence(j)['status'],'excluded')
    def test_unassessed_and_pass_do_not_become_matches(self):
        j=job();self.assertEqual(r.classify(j,{},POLICY)['status'],'assessment_pending')
        self.assertEqual(r.classify(j,{key(j):score(j,'not')},POLICY)['status'],'excluded')
    def test_stale_review_cannot_qualify(self):
        j=job();self.assertEqual(r.classify(j,{key(j):score(j,context_hash='old')},POLICY)['status'],'assessment_pending')
        self.assertEqual(r.classify(j,{key(j):score(j,job_snapshot_hash='old')},POLICY)['status'],'assessment_pending')
    def test_sources_do_not_prove_startup_stage(self):
        j=job(discovery_sources=['yc','a16z']);row=r.classify(j,{},POLICY)
        self.assertEqual(row['company_stage'],'unknown');self.assertEqual(row['startup_sources'],['a16z','yc'])
    def test_state_restrictions_are_preserved(self):
        j=job(description='Fully remote in the United States. Must reside in Massachusetts or New York only. Not available in California.')
        row=r.remote_evidence(j);self.assertIn('MA',row['allowed_states']);self.assertIn('CA',row['excluded_states'])
    def test_source_outage_keeps_job_pending_not_closed(self):
        j=job();old=r.build([j],{key(j):score(j)},POLICY,now=NOW)
        report=r.build([],{},POLICY,previous=old,now=NOW)
        self.assertEqual(len(report['jobs']),1);self.assertEqual(report['jobs'][0]['remote']['status'],'posting_pending')
    def test_listing_failure_cannot_be_verified_active(self):
        j=job(open_status='unverified_source_failure');row=r.classify(j,{key(j):score(j)},POLICY)
        self.assertEqual(row['status'],'posting_pending')
    def test_duplicate_url_keeps_aliases_for_shared_application_history(self):
        j=job();other={**j,'source':'web_discovery','id':'other'};report=r.build([j,other],{},POLICY,now=NOW)
        self.assertEqual(len(report['jobs']),1);self.assertIn(key(other),report['jobs'][0]['aliases'])
    def test_collect_reconcile_reuses_scores_and_never_calls_ai(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);docs=root/'docs';j=job();scores={key(j):score(j)}
            r.write(docs/'fit_scores.json',scores);r.write(docs/'fit_policy.json',POLICY)
            with patch('src.llm_client.build_client',side_effect=AssertionError('No AI')):
                result=r.collect([j],{},scores,POLICY,root=root,now=NOW,limit=0)
                self.assertEqual(result['counts']['qualified'],1)
                result=r.reconcile(root);self.assertEqual(result['counts']['qualified'],1)
                self.assertEqual(r.read(docs/'fit_scores.json',{}),scores)
    def test_retry_budget_and_newest_discovery_order(self):
        a=job(first_seen_at='2026-11-29T00:00:00Z');b=job(id='2',url='https://job-boards.greenhouse.io/newstartup/jobs/2',first_seen_at='2026-11-25T00:00:00Z');report=r.build([b,a],{},POLICY,now=NOW)
        self.assertEqual([key(j) for j in remote_assess.pending(report,{},POLICY)],[key(a),key(b)])
        state={'attempts':{key(a):{'snapshot':snapshot_hash(a),'context_hash':POLICY['context_hash'],'count':2,'status':'failed'}}}
        self.assertEqual([key(j) for j in remote_assess.pending(report,state,POLICY)],[key(b)])
    def test_publication_loss_has_explicit_reason(self):
        j=job();scores={key(j):score(j)};prior=r.build([j],scores,POLICY,now=NOW)
        report=r.build([j],{key(j):score(j,'not')},POLICY,previous=prior,now=NOW)
        self.assertEqual(report['publication_changes']['previous_qualified'],1);self.assertEqual(len(report['publication_changes']['removed']),1)

if __name__=='__main__':unittest.main()
