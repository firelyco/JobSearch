import copy,json,unittest
from src.discovery_cache import compact

def job(title,id='1'):
    return {'source':'ashby','company':'example','id':id,'title':title,'url':'https://jobs.example.com/'+id,'remote_description':'x'*15000,'location':'Remote - US'}

class CacheBudget(unittest.TestCase):
    def test_irrelevant_descriptions_are_removed_without_mutating_live_collection(self):
        cache={'board:test':{'jobs':[job('Account Executive'),job('Technical Program Manager','2')],'health':{'status':'ok'}}}
        original=copy.deepcopy(cache);data,stats=compact(cache);saved=json.loads(data)
        self.assertEqual(cache,original)
        self.assertNotIn('remote_description',saved['board:test']['jobs'][0])
        self.assertIn('remote_description',saved['board:test']['jobs'][1])
        self.assertEqual([j['id'] for j in saved['board:test']['jobs']],['1','2'])
        self.assertGreater(stats['description_characters_removed'],0)
    def test_hard_budget_preserves_job_identity_and_source_registry(self):
        cache={'board:test':{'jobs':[job('Technical Program Manager')]},'portfolio:board_origins':{'tenant':{'yc':'https://example.com'}},'remote-jd:old':{'data':'x'*15000,'checked_at':'2020-01-01'}}
        data,stats=compact(cache,max_bytes=1000);saved=json.loads(data)
        self.assertLessEqual(len(data),1000);self.assertEqual(saved['board:test']['jobs'][0]['url'],'https://jobs.example.com/1')
        self.assertEqual(saved['portfolio:board_origins'],cache['portfolio:board_origins']);self.assertNotIn('remote-jd:old',saved)
    def test_metadata_is_not_silently_deleted_to_fit_budget(self):
        with self.assertRaises(RuntimeError):compact({'source_registry':{'identifier':'x'*5000}},max_bytes=100)

if __name__=='__main__':unittest.main()
