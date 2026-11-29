"""Refresh public Ashby workplace facts once per board, without AI or changed fit identities."""
from concurrent.futures import ThreadPoolExecutor,as_completed
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import urlparse
import json,requests
from src import remote_program_jobs as remote
from src.adapters import ashby


def refresh(root=remote.ROOT,fetcher=None):
    docs=Path(root)/'docs';report=remote.read(docs/'remote_jobs.json',{});boards={}
    for job in report.get('jobs',[]):
        url=urlparse(job.get('url',''))
        if url.hostname!='jobs.ashbyhq.com' or not remote.us_based(job):continue
        parts=url.path.strip('/').split('/')
        if len(parts)>=2:boards.setdefault(parts[0],[]).append((parts[1],job))
    def fetch(tenant):
        response=requests.get(ashby.BASE+'/'+tenant,params={'includeCompensation':'true'},timeout=15)
        response.raise_for_status()
        return response.json().get('jobs',[])
    stats={'boards':len(boards),'checked':0,'hybrid_or_onsite':0,'failed_boards':[]}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures={pool.submit(fetcher or fetch,tenant):tenant for tenant in boards}
        for future in as_completed(futures):
            tenant=futures[future]
            try:rows={str(j.get('id')):j for j in future.result()}
            except Exception:stats['failed_boards'].append(tenant);continue
            for identifier,job in boards[tenant]:
                raw=rows.get(identifier)
                if raw is None:continue  # Absence alone does not establish closure.
                mode=str(raw.get('workplaceType') or '')
                if not mode:continue  # Never erase a known workplace type with absent data.
                job.update(workplace_type=mode,is_remote=raw.get('isRemote') if isinstance(raw.get('isRemote'),bool) else None,
                    workplace_check={'checked_at':datetime.now(timezone.utc).isoformat(),'source_url':ashby.BASE+'/'+tenant,'workplace_type':mode})
                stats['checked']+=1
                if mode.lower().replace('-','') in {'hybrid','onsite'}:stats['hybrid_or_onsite']+=1
    checks=remote.remember_workplaces(report.get('jobs',[]),remote.read(docs/'remote_workplace_checks.json',{}))
    remote.write(docs/'remote_workplace_checks.json',checks)
    remote.write(docs/'remote_jobs.json',report)
    remote.reconcile(root)
    return stats


if __name__=='__main__':print(json.dumps(refresh()))
