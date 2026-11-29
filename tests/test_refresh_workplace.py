import tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from src import remote_program_jobs as r,refresh_workplace as w
from src.evidence_batch import key,snapshot_hash
from tests.test_remote_program_jobs import job,score,POLICY,NOW


class WorkplaceRefresh(unittest.TestCase):
    def test_one_board_lookup_repairs_conflicting_flags_without_ai_or_rescoring(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);docs=root/'docs'
            jobs=[job(id=str(i),source='ashby',company='cogent-security',url='https://jobs.ashbyhq.com/cogent-security/'+str(i)) for i in range(2)]
            scores={key(j):score(j) for j in jobs}
            r.write(docs/'fit_scores.json',scores);r.write(docs/'fit_policy.json',POLICY)
            r.write(docs/'remote_jobs.json',r.build(jobs,scores,POLICY,now=NOW))
            fetch=Mock(return_value=[{'id':str(i),'isRemote':True,'workplaceType':'Hybrid'} for i in range(2)])
            with patch('src.llm_client.build_client',side_effect=AssertionError('No AI')):stats=w.refresh(root,fetcher=fetch)
            fetch.assert_called_once_with('cogent-security')
            self.assertEqual(stats['hybrid_or_onsite'],2)
            report=r.read(docs/'remote_jobs.json',{})
            self.assertEqual(report['counts']['excluded'],2)
            self.assertEqual(r.read(docs/'fit_scores.json',{}),scores)
            self.assertEqual({key(j):snapshot_hash(j) for j in report['jobs']},{key(j):snapshot_hash(j) for j in jobs})
            # An older in-flight assessment can rewrite its legacy snapshot. Reconciliation
            # must restore independently persisted source facts before publishing it.
            r.write(docs/'remote_jobs.json',r.build(jobs,scores,POLICY,now=NOW))
            repaired=r.reconcile(root)
            self.assertEqual(repaired['counts']['excluded'],2)
            self.assertEqual(repaired['jobs'][0]['workplace_type'],'Hybrid')
            self.assertEqual(r.read(docs/'fit_scores.json',{}),scores)
    def test_failed_board_lookup_preserves_known_workplace_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);docs=root/'docs'
            j=job(source='ashby',company='cogent-security',url='https://jobs.ashbyhq.com/cogent-security/1',workplace_type='Hybrid')
            r.write(docs/'remote_jobs.json',r.build([j],{},POLICY,now=NOW))
            stats=w.refresh(root,fetcher=Mock(side_effect=TimeoutError()))
            self.assertEqual(stats['failed_boards'],['cogent-security'])
            self.assertEqual(r.read(docs/'remote_jobs.json',{})['jobs'][0]['workplace_type'],'Hybrid')


if __name__=='__main__':unittest.main()
