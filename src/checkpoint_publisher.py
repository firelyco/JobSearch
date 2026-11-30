"""Publish public checkpoints from an isolated checkout, retrying competing pushes.

The assessment worker and its runtime/private configuration are never rebased.
Only changes relative to its initial snapshot are merged into current main.
"""
from __future__ import annotations
import argparse, json, subprocess, tempfile, time, sys
from pathlib import Path

FILES=('docs/remote_jobs.json','docs/remote_jobs_view.json','docs/remote_archived_jds.json','docs/remote_workplace_checks.json','docs/remote_fit_scores.json','docs/remote_fit_state.json','docs/remote_fit_policy.json','docs/remote_skill_fit_scores.json','docs/remote_skill_fit_state.json','docs/remote_fit_validation.json','docs/daily_batch.json','docs/email_alerts.json','docs/fit_scores.json','docs/fit_policy.json','docs/fit_backfill.json','docs/fit_benchmark.json')
FINAL={'strong','medium','not'}

def read(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}

def score_time(score):
    # Source checks must not supersede a newer completed review.
    return score.get('scored_at') or score.get('metrics_completed_at') or ''

def merge_scores(base, local, remote):
    result=dict(remote)
    for key,value in local.items():
        if value==base.get(key):continue
        other=remote.get(key,{})
        if other!=base.get(key):
            completed=lambda s:s.get('validated') is True and s.get('recommendation') in FINAL
            if completed(other) and (not completed(value) or score_time(other)>score_time(value)):continue
        result[key]=value
    return result

def merge_state(base,local,remote):
    result=dict(remote)
    for name,value in local.items():
        if value!=base.get(name) and name not in ('attempts','recovery_checks'):result[name]=value
    # Clearing a resolved pause is a real state change, not an omitted update.
    # Retain a concurrent newer failure; never alter the reservation/attempt ledger.
    for name in ('provider_pause','provider_pause_collection'):
        if name in base and name not in local and remote.get(name)==base[name]:result.pop(name,None)
    for field in ('attempts','recovery_checks'):
        rows=dict(remote.get(field,{}))
        for key,value in local.get(field,{}).items():
            if value==base.get(field,{}).get(key):continue
            other=rows.get(key,{})
            if field=='attempts':
                same=all(value.get(k)==other.get(k) for k in ('context_hash','job_snapshot_hash','pipeline_version'))
                newer=value if value.get('last_attempt_at','')>=other.get('last_attempt_at','') else other
                rows[key]={**newer,'count':max(value.get('count',0),other.get('count',0))} if same else newer
            else:rows[key]=max((other,value),key=lambda v:v.get('checked_at',''))
        if rows:result[field]=rows
    return result


def merge_remote_report(base,local,latest):
    """A concurrent poll must retain checks on unchanged jobs without replacing fresh employer facts."""
    from src.remote_processing import identity
    from src.evidence_batch import key,snapshot_hash
    if latest.get('checked_at','')<=local.get('checked_at',''):return local
    originals={key(j):j for j in base.get('jobs',[])}
    updates={key(j):j for j in local.get('jobs',[])}
    result={**latest,'jobs':[]}
    for job in latest.get('jobs',[]):
        old=originals.get(key(job));update=updates.get(key(job))
        if old and update and identity(job)==identity(old) and snapshot_hash(job)==snapshot_hash(update):
            job=dict(job)
            for field in ('remote_verification','remote_verification_error','remote_jd','open_status','remote_source_unverified'):
                if field in update:job[field]=update[field]
        result['jobs'].append(job)
    return result

class Publisher:
    def __init__(self,root):
        self.root=Path(root)
        self.baseline={p:read(self.root/p) for p in FILES}
        self.metrics_baseline={str(p.relative_to(self.root)).replace('\\','/'):p.read_bytes() for p in (self.root/'docs/metrics').glob('????-??/*.json')}

    def git(self,*args,cwd=None,check=True):
        return subprocess.run(['git',*args],cwd=cwd or self.root,check=check,capture_output=True,text=True,encoding='utf-8')

    def publish(self,attempts=4,delay=2):
        local={p:read(self.root/p) for p in FILES}
        changed={p:v for p,v in local.items() if v!=self.baseline[p]}
        metrics={str(p.relative_to(self.root)).replace('\\','/'):p.read_bytes() for p in (self.root/'docs/metrics').glob('????-??/*.json')}
        metrics={p:v for p,v in metrics.items() if v!=self.metrics_baseline.get(p)}
        if not changed and not metrics:return False
        for attempt in range(attempts):
            try:
                self.git('fetch','origin','main')
                with tempfile.TemporaryDirectory(prefix='jobsearch-publish-') as directory:
                    scratch=Path(directory)/'checkout'
                    self.git('worktree','add','--detach',str(scratch),'origin/main')
                    try:
                        for path,value in changed.items():
                            target=scratch/path; remote=read(target);base=self.baseline[path]
                            if path.endswith('fit_scores.json'):value=merge_scores(base,value,remote)
                            elif path.endswith('remote_workplace_checks.json'):
                                combined=dict(remote)
                                for k,v in value.items():
                                    if v.get('workplace_check',{}).get('checked_at','')>=combined.get(k,{}).get('workplace_check',{}).get('checked_at',''):combined[k]=v
                                value=combined
                            elif path.endswith(('fit_backfill.json','remote_fit_state.json','remote_skill_fit_state.json')):value=merge_state(base,value,remote)
                            elif path.endswith('remote_jobs_view.json'):
                                continue  # Regenerate from the merged full report below.
                            elif path.endswith('remote_jobs.json'):
                                value=merge_remote_report(base,value,remote)
                            elif path.endswith('daily_batch.json'):
                                if remote.get('checked_at','')>value.get('checked_at',''):value=remote
                            elif remote!=base and remote!=value:
                                raise RuntimeError('Concurrent assessment policy/benchmark changed; retain checkpoint for recovery')
                            target.parent.mkdir(parents=True,exist_ok=True)
                            target.write_text(json.dumps(value,indent=2)+'\n',encoding='utf-8')
                        for path,data in metrics.items():
                            target=scratch/path;old=read(target)
                            incoming=json.loads(data);rows={e['id']:e for e in old.get('events',[])}
                            rows.update({e['id']:e for e in incoming.get('events',[])})
                            incoming['events']=sorted(rows.values(),key=lambda e:(e['at'],e['id']))
                            target.parent.mkdir(parents=True,exist_ok=True)
                            target.write_text(json.dumps(incoming,separators=(',',':')),encoding='utf-8')
                        if any(p in changed for p in ('docs/fit_backfill.json','docs/remote_jobs.json','docs/remote_jobs_view.json','docs/remote_archived_jds.json','docs/remote_workplace_checks.json','docs/remote_fit_scores.json','docs/remote_fit_state.json','docs/remote_fit_policy.json','docs/remote_skill_fit_scores.json','docs/remote_skill_fit_state.json')):

                            # Counters describe the merged results and latest employer snapshot.
                            subprocess.run([sys.executable,'-m','src.checkpoint_publisher','--reconcile'],cwd=scratch,check=True,capture_output=True,text=True)
                        folder=scratch/'docs/metrics'
                        if folder.exists():
                            (folder/'index.txt').write_text(''.join(str(p.relative_to(folder)).replace('\\','/')+'\n' for p in sorted(folder.glob('????-??/*.json'))),encoding='utf-8')
                        subprocess.run(['node','src/validate_shortlist.cjs'],cwd=scratch,check=True,capture_output=True,text=True)
                        paths=[p for p in (*FILES,'docs/shortlist_validation.json','docs/metrics') if (scratch/p).exists()]
                        self.git('add','--',*paths,cwd=scratch)
                        if self.git('diff','--cached','--quiet',cwd=scratch,check=False).returncode==0:return False
                        self.git('-c','user.name=github-actions[bot]','-c','user.email=41898282+github-actions[bot]@users.noreply.github.com','commit','-m','fit: publish durable assessment checkpoint',cwd=scratch)
                        subprocess.run(['node','src/validate_shortlist.cjs','--check-only'],cwd=scratch,check=True,capture_output=True,text=True)
                        self.git('push','origin','HEAD:main',cwd=scratch)
                        self.baseline=local
                        self.metrics_baseline.update(metrics)
                        return True
                    finally:
                        # Only remove the checkout created inside this temporary directory.
                        if scratch.resolve().parent!=Path(directory).resolve():raise RuntimeError('Unsafe scratch path')
                        self.git('worktree','remove','--force',str(scratch),check=False)
            except subprocess.CalledProcessError as error:
                # Retry fetch/setup/competing pushes; the guard is rerun each time.
                if attempt+1==attempts:raise RuntimeError('Public checkpoint publication failed; private completed reviews are retained') from error
                time.sleep(delay*(attempt+1))
        return False

def reconcile():
    import yaml
    from datetime import datetime,timezone
    from src import fit_backfill as b
    root=Path(__file__).resolve().parents[1]
    state=read(root/'docs/fit_backfill.json');policy=read(root/'docs/fit_policy.json')
    if state.get('enabled') and policy.get('context_hash'):
        role=yaml.safe_load((root/'config/role_config.yml').read_text(encoding='utf-8'))
        paused=state.get('status')=='waiting_for_provider'
        paused_at=state.get('updated_at')
        b.refresh(state,read(root/'docs/jobs.json'),read(root/'docs/fit_scores.json'),policy['context_hash'],role,datetime.now(timezone.utc))
        if paused and state.get('status')=='running':state.update(status='waiting_for_provider',updated_at=paused_at)
        (root/'docs/fit_backfill.json').write_text(json.dumps(state,indent=2)+'\n',encoding='utf-8')
    from src.remote_program_jobs import reconcile as reconcile_remote
    reconcile_remote(root)
    from src.daily_batch import safe_update as update_daily_batch
    update_daily_batch(root=root)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--reconcile',action='store_true');args=parser.parse_args()
    if args.reconcile:return reconcile()
    root=Path(__file__).resolve().parents[1]
    publisher=Publisher(root)
    # CLI finalization compares the worker's outputs with its original Git snapshot.
    for path in FILES:
        result=publisher.git('show','HEAD:'+path,check=False)
        publisher.baseline[path]=json.loads(result.stdout) if result.returncode==0 else {}
    publisher.metrics_baseline={}
    publisher.publish()

if __name__=='__main__':main()
