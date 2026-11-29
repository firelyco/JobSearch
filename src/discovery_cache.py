"""Bound regenerable public discovery caches without removing job identities."""
import json,logging
from pathlib import Path
from src.remote_program_jobs import role_candidate

MAX_BYTES=75*1024*1024
log=logging.getLogger(__name__)

def compact(cache,max_bytes=MAX_BYTES):
    removed=0
    def trim(value,all_descriptions=False):
        nonlocal removed
        if isinstance(value,list):return [trim(v,all_descriptions) for v in value]
        if not isinstance(value,dict):return value
        job=all(k in value for k in ('source','company','id','title','url'))
        keep_body=job and role_candidate(value) and not all_descriptions
        result={}
        for k,v in value.items():
            if job and k in {'description','remote_description','remote_jd'} and not keep_body:
                removed+=len(str(v));continue
            result[k]=trim(v,all_descriptions)
        return result
    result=trim(cache)
    def encoded():return json.dumps(result,ensure_ascii=False,separators=(',',':')).encode('utf-8')
    data=encoded()
    if len(data)>max_bytes:
        result=trim(result,True);data=encoded()
    # These entries only avoid public HTTP fetches. Employer registry, listing
    # metadata, learned source provenance and private assessment caches survive.
    evictable=sorted((k for k,v in result.items() if isinstance(v,dict) and k.startswith(('remote-jd:','remote-open:','jd:','search:','page:'))),key=lambda k:result[k].get('checked_at',''))
    evicted=0
    while len(data)>max_bytes and evictable:
        for k in evictable[:20]:result.pop(k,None);evicted+=1
        evictable=evictable[20:];data=encoded()
    if len(data)>max_bytes:raise RuntimeError('Discovery metadata exceeds the cache budget; publication stopped without deleting listing records.')
    return data,{'bytes':len(data),'description_characters_removed':removed,'regenerable_entries_evicted':evicted}

def save(path,cache,max_bytes=MAX_BYTES):
    data,stats=compact(cache,max_bytes)
    Path(path).write_bytes(data)
    log.info('Public discovery cache: %s',stats)
    return stats
