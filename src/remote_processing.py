"""Public-fact verification and honest, frozen refresh-batch accounting. No AI."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
import time
import requests
from src import assessment_scope, jd_fetch, compensation
from src import remote_program_jobs as remote
from src.evidence_batch import key, snapshot_hash


def identity(job):
    return remote.digest({'snapshot': snapshot_hash(job), 'body': remote.posting_text(job)})


def checked(job):
    record = job.get('remote_verification', {})
    return record if record.get('identity') == identity(job) else {}


def fetch(job):
    """Prefer employer adapters; never treat an error page as a verified posting."""
    text = jd_fetch.get_jd_text({**job, 'description': ''})
    if len(text or '') >= 200:
        return {'text': text, 'method': 'employer_adapter'}
    response = requests.get(job['url'], timeout=12, headers={'User-Agent': 'JobSearch-PostingVerification'})
    if response.status_code in (404, 410):
        return {'closed': True}
    response.raise_for_status()
    text = jd_fetch.strip_html(response.text)
    # Generic HTML shells, login screens and unrelated pages cannot prove missing facts.
    if len(text) < 200 or job.get('title', '').lower() not in text.lower():
        raise ValueError('Employer detail unavailable or title not confirmed')
    return {'text': text + '\n' + compensation.page_salary_metadata(response.text, job), 'method': 'employer_page'}


def fetch_with_archive(job):
    """Recover a saved public employer JD; never call an archived page current."""
    def archived():
        import os
        if os.environ.get('JOBSEARCH_ARCHIVE_JD_EXPORT_APPROVED')!='true':
            raise RuntimeError('Private archive-to-public JD export requires explicit approval')
        from src.private_fit_store import load_private
        prior=load_private(key(job)) or {}
        facts={k:job.get(k) for k in ('title','company','location','url')}
        if prior.get('job')!=facts or len(prior.get('job_text') or '')<200:
            raise ValueError('No matching archived employer description')
        return {'text':prior['job_text'],'method':'archived_employer_jd','source_unverified':True}
    # A just-failed public source does not need another identical HTTP retry.
    if checked(job).get('outcome')=='source_unavailable':return archived()
    try:return fetch(job)
    except Exception as original:
        try:return archived()
        except Exception:raise original


def verify(job, fetcher=fetch):
    updated = dict(job)
    try:
        # Adapter-provided full descriptions are already employer evidence.
        text = remote.posting_text(job)
        trusted = job.get('source') in jd_fetch._ADAPTER_MODULES
        if not (trusted and len(text) >= 200 and not job.get('remote_source_unverified')
                and job.get('open_status') != 'unverified_source_failure'):
            result = fetcher(job)
            if result.get('closed'):
                updated['open_status'] = 'closed'
            else:
                archived=result.get('source_unverified',False)
                updated.update(remote_jd=result['text'], remote_source_unverified=archived,
                    open_status='unverified_source_failure' if archived else 'verified_detail')
                if archived:updated['remote_jd_provenance']='Archived employer description; current posting availability unverified.'
        outcome = 'checked'
    except Exception as error:
        outcome = 'source_unavailable'
        updated['remote_verification_error'] = type(error).__name__
    updated['remote_verification'] = {'identity': identity(updated), 'outcome': outcome,
        'checked_at': datetime.now(timezone.utc).isoformat(), 'source_url': job.get('url', '')}
    return updated


def verify_batch(jobs, *, workers=16, seconds=90, fetcher=fetch, on_saved=None, clock=time.monotonic):
    """Bound in-flight requests; stop starting new checks when the time budget expires."""
    start = clock()
    work = iter(jobs)
    completed = []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 24))) as pool:
        active = {}
        def fill():
            while len(active) < max(1, min(workers, 24)) and clock()-start < seconds:
                job = next(work, None)
                if job is None: break
                active[pool.submit(verify, job, fetcher)] = job
        fill()
        while active:
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                active.pop(future)
                updated = future.result()
                completed.append(updated)
                if on_saved: on_saved(updated)
            fill()
    return completed


def stage(job, cutoff=None):
    row = job.get('remote', {})
    status = row.get('status')
    if status in {'qualified', 'excluded', 'closed'}: return 'complete'
    date=assessment_scope.posting_date(job)
    if date is not None and date < (cutoff or assessment_scope.cutoff()): return 'outside_scope'
    if row.get('recovery_pending'):return 'waiting'
    if status == 'unassessed':return 'unassessed'
    if status == 'blocked': return 'blocked'
    if status == 'processing': return 'processing'
    if status == 'assessment_pending':
        return 'blocked' if checked(job).get('outcome')=='source_unavailable' and not remote.posting_text(job) else 'waiting'
    if checked(job): return 'blocked'
    return 'waiting'


def summary(report, state):
    jobs = {key(j): j for j in report.get('jobs', [])}
    batch = state.get('batch') or {}
    members = batch.get('keys', list(jobs))
    counts = dict.fromkeys(('complete', 'waiting', 'processing', 'blocked', 'outside_scope', 'unassessed'), 0)
    cutoff=assessment_scope.cutoff()
    for k in members:
        # Missing members must not silently become complete.
        counts[stage(jobs[k],cutoff) if k in jobs else 'blocked'] += 1
    total = len(members)
    finished = counts['complete'] + counts['outside_scope'] + counts['unassessed']
    return {**counts, 'total': total, 'finished': finished,
        'percent': round(100*finished/total, 1) if total else 100,
        'new_arrivals': len(set(jobs)-set(members)), 'started_at': batch.get('started_at'),
        'status': 'complete' if finished == total else 'blocked' if not counts['waiting'] and not counts['processing'] else 'processing',
        'assessment': state.get('throughput', {}), 'pause_reason': state.get('provider_pause')}


def freeze(report, state):
    batch = state.get('batch')
    # Keep an unfinished cohort fixed across continuations. New arrivals wait for the next batch.
    current = summary(report, state)
    if not batch or (not current['waiting'] and not current['processing'] and batch.get('collection') != report.get('checked_at')):
        state['batch'] = {'collection': report.get('checked_at'), 'keys': [key(j) for j in report.get('jobs', [])],
            'started_at': datetime.now(timezone.utc).isoformat()}
    return state['batch']
