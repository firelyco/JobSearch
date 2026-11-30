import copy,hashlib,tempfile,unittest
from pathlib import Path
from src import remote_fitment as f,remote_program_jobs as r,remote_assess as a
from src.evidence_batch import key
from tests.test_remote_program_jobs import job,score,POLICY,NOW

TEXT='# Job Fitment Check\n## OVERALL RATING (three verdicts only)\nStrong / Middle / Pass\nCOMP RULE: target base comp should be $250K or more.\n'


class RemoteFitment(unittest.TestCase):
    def test_source_is_preserved_but_remote_override_uses_100k_maximum(self):
        rules=f.load_rules({},text=TEXT)
        self.assertEqual(rules['_remote_source_hash'],hashlib.sha256(TEXT.encode()).hexdigest())
        self.assertEqual(rules['fitment_skill_hash'],hashlib.sha256(rules['_fitment_skill'].encode()).hexdigest())
        self.assertEqual(rules['comp_floor_usd'],100000)
        self.assertIn('exactly $100,000 clears',rules['_fitment_skill'])
        policy=f.policy({},rules,'model')
        self.assertEqual(policy['career_comp_target_usd'],100000)
        self.assertEqual(policy['listing_base_maximum_floor_usd'],100000)
        self.assertNotIn(TEXT,str(policy))

    def test_bad_private_skill_fails_closed(self):
        for text in ['Strong Middle Pass',TEXT.replace('$250K','unlimited')]:
            with self.assertRaises(RuntimeError):f.load_rules({},text=text)

    def test_active_remote_policy_survives_old_main_and_remote_worker_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            docs=Path(folder)/'docs';j=job();new={**POLICY,'lane':'remote-job-fitment-check','context_hash':'new','fitment_skill_hash':'new-skill'}
            oldscore=score(j,scored_at='2099-01-01T00:00:00Z')
            newscore=score(j,context_hash='new',fitment_skill_hash='new-skill')
            r.write(docs/'fit_policy.json',POLICY);r.write(docs/'fit_scores.json',{key(j):oldscore})
            r.write(docs/'remote_fit_scores.json',{key(j):oldscore});r.write(docs/f.POLICY_FILE,new)
            r.write(docs/f.SCORES_FILE,{key(j):newscore})
            r.write(docs/'remote_jobs.json',r.build([j],{},POLICY,now=NOW))
            main=(docs/'fit_scores.json').read_bytes();mainpolicy=(docs/'fit_policy.json').read_bytes()
            report=r.reconcile(Path(folder))
            self.assertEqual(report['jobs'][0]['remote']['status'],'qualified')
            self.assertEqual(r.saved_scores(docs,new)[key(j)]['context_hash'],'new')
            self.assertEqual((docs/'fit_scores.json').read_bytes(),main)
            self.assertEqual((docs/'fit_policy.json').read_bytes(),mainpolicy)
            self.assertEqual(r.state_file(new),f.STATE_FILE)

    def test_changed_skill_moves_old_rating_to_pending_with_reason(self):
        j=job();new={**POLICY,'context_hash':'new','fitment_skill_hash':'new'}
        result=r.classify(j,{key(j):score(j)},new)
        self.assertEqual(result['status'],'assessment_pending')
        self.assertIn('different rubric',' '.join(result['reasons']))

    def test_activation_requires_validated_current_profile_skill_and_job(self):
        j=job();sample={'policy':POLICY,'status':'passed','job_keys':[key(j)],'scores':{key(j):score(j)}}
        self.assertIn(key(j),f.activate(sample,POLICY,[j],{}))
        for invalid in [{**sample,'status':'incomplete'},{**sample,'policy':{}},{**sample,'scores':{}}]:
            with self.assertRaises(RuntimeError):f.activate(invalid,POLICY,[j],{})
        with self.assertRaises(RuntimeError):f.activate(sample,POLICY,[{**j,'title':'Changed title'}],{})

    def test_sample_is_staged_without_touching_existing_report_or_forcing_rescore(self):
        j=job(description=job()['description']*4);report=r.build([j],{},POLICY,now=NOW);before=copy.deepcopy(report)
        def scorer(**kw):
            self.assertFalse(kw['rescore'])
            value={key(j):score(j)};kw['on_scored'](value);return value
        result=a.validate_sample(report,POLICY,{}, {},keys=[key(j)],scorer=scorer)
        self.assertEqual(result['status'],'passed');self.assertEqual(report,before)
        amazon=job(company='amazon');invalid=r.build([amazon],{},POLICY,now=NOW)
        with self.assertRaises(RuntimeError):a.validate_sample(invalid,POLICY,{}, {},keys=[key(amazon)],scorer=lambda **kw:self.fail('No paid inference for excluded roles'))


if __name__=='__main__':unittest.main()


class RequiredRemoteGuardrails(unittest.TestCase):
    def test_deep_required_build_expertise_cannot_be_replaced_by_program_alignment(self):
        from src.evidence_fit import EvidenceVerdict
        rules={'_fitment_skill':'- Deep hardware bring-up / EVT-DVT-PVT ownership (he has program-level hardware alignment only).'}
        jd='Minimum requirements for the role: Deep expertise in the NPI lifecycle and builds (EVT, DVT, PVT), BOM and ECO management. An ideal candidate also has: IoT.'
        v=EvidenceVerdict('strong','Reviewed','none',{'validated':True},{})
        result=f.enforce_required_guardrails(v,jd,rules)
        self.assertEqual(result.recommendation,'not')
        self.assertEqual(result.public['verdict'],'pass')
        self.assertIn('EVT',result.private['remote_guardrail_audit']['job_quote'])
        for text in ['Minimum requirements: Program-level hardware NPI alignment. Preferred qualifications: Deep expertise in EVT, DVT, PVT.',
                     'Deep expertise in EVT, DVT, PVT is preferred.']:
            v=EvidenceVerdict('strong','Reviewed','none',{'validated':True},{})
            self.assertEqual(f.enforce_required_guardrails(v,text,rules).recommendation,'strong')


class OptionalCitationRecovery(unittest.TestCase):
    def test_only_unrequired_noncritical_invented_job_criteria_are_removed(self):
        prior={'extraction':{'requirements':[{'id':'R1','quote':'20+ years TPM leadership','required':False,'critical':False},
            {'id':'R2','quote':'Mandatory specialized work','required':True,'critical':True}]},
            'independent_review':{'requirements':[{'id':'R1','required':False,'critical':False},{'id':'R2','required':True,'critical':True}],
                'policy_steps':[{'requirement_ids':['R1','R2']}], 'accepted_differentiator_evidence':[]}}
        result=f.recover_optional_citations(prior,'Actual employer description here')
        self.assertEqual([q['id'] for q in result['extraction']['requirements']],['R2'])
        self.assertEqual(result['independent_review']['policy_steps'][0]['requirement_ids'],['R2'])
        self.assertEqual(len(prior['extraction']['requirements']),2)


class ArchivedPostingDurability(unittest.TestCase):
    def test_inflight_older_snapshot_cannot_erase_recovered_jd_and_fresh_body_wins(self):
        old=job(description='');recovered={**old,'remote_jd':'Original employer program leadership duties. '*20,
            'remote_jd_provenance':'Archived employer description; current availability unverified.'}
        records=r.remember_archived_jds([recovered],{})
        restored=r.apply_archived_jds([old],records)[0]
        self.assertEqual(restored['remote_jd'],recovered['remote_jd'].strip())
        self.assertTrue(restored['remote_source_unverified'])
        self.assertEqual(restored['open_status'],'unverified_source_failure')
        fresh={**old,'description':'New official employer duties. '*20}
        self.assertEqual(r.apply_archived_jds([fresh],records)[0],fresh)
        closed={**old,'open_status':'closed'}
        self.assertEqual(r.apply_archived_jds([closed],records)[0],closed)
        changed={**old,'title':'Different job'}
        self.assertNotIn('remote_jd',r.apply_archived_jds([changed],records)[0])


class CanonicalRemoteJDIdentity(unittest.TestCase):
    def test_html_entities_use_the_same_input_as_the_scorer_without_reassessment(self):
        j=job(remote_jd='Lead R&amp;D technical programs. '+('Cross-functional delivery ownership. '*10))
        result=score(j,assessment_cache_key=r.digest({'context':POLICY['context_hash'],'jd':r.content_hash(r.posting_text(j)),
            'job':{k:j.get(k) for k in ('title','company','location','url')}}))
        self.assertTrue(r.current_score(j,{key(j):result},POLICY))
        self.assertEqual(r.classify(j,{key(j):result},POLICY)['status'],'qualified')
        changed={**j,'remote_jd':j['remote_jd']+' New required specialist capabilities.'}
        self.assertFalse(r.current_score(changed,{key(j):result},POLICY))


class BrowserPayload(unittest.TestCase):
    def test_projection_preserves_table_history_filters_and_all_processing_outcomes(self):
        import json
        j=job(description='Large employer description. '*3000,remote_jd='Duplicate full employer description. '*3000,
            aliases=['web:employer:123'],employment_type='Full time',updated_at='2026-11-30T00:00:00Z')
        report=r.build([j],{key(j):score(j)},POLICY,now=NOW);original=copy.deepcopy(report)
        view=r.browser_report(report)
        self.assertEqual(view['counts'],report['counts']);self.assertEqual(view['processing'],report['processing'])
        self.assertEqual(view['jobs'][0]['remote'],report['jobs'][0]['remote'])
        for field in ['source','company','id','title','url','location','aliases','employment_type','updated_at']:
            self.assertEqual(view['jobs'][0][field],report['jobs'][0][field])
        self.assertNotIn('description',view['jobs'][0]);self.assertNotIn('remote_jd',view['jobs'][0])
        self.assertLess(len(json.dumps(view)),len(json.dumps(report))/10)
        self.assertEqual(report,original)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'remote_jobs.json';r.write(path,report)
            self.assertEqual(r.read(path,{}),report)
            self.assertEqual(r.read(path.with_name('remote_jobs_view.json'),{}),view)
