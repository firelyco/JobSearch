"""Independent US-remote program-job lane. Career fit and pay remain separate.

Public posting facts only. Collection/reconciliation never makes model calls.
"""
from __future__ import annotations
import argparse,html,json,re
import requests
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import urlparse
from src import compensation,discovery,jd_fetch
from src.evidence_batch import key,snapshot_hash
from src.evidence_fit import digest
from src.assessment_cache import content_hash

ROOT=Path(__file__).resolve().parents[1]
FLOOR=100000
LISTING_POLICY='us-only-missing-details-notes-v2'
PORTFOLIOS={'harmonic','a16z','sequoia','greylock','yc','techstars'}
ROLE=re.compile(r'\btpm\b|\b(?:technical|engineering)\s+program|\bprogram\s+manag|\b(?:portfolio|project|program)\s+management\s+office\b|\bpmo\b|\b(?:head|director|vp|vice president)\b.*\bportfolio\b',re.I)
US_STATES={'AL':'Alabama','AK':'Alaska','AZ':'Arizona','AR':'Arkansas','CA':'California','CO':'Colorado','CT':'Connecticut','DE':'Delaware','DC':'District of Columbia','FL':'Florida','GA':'Georgia','HI':'Hawaii','ID':'Idaho','IL':'Illinois','IN':'Indiana','IA':'Iowa','KS':'Kansas','KY':'Kentucky','LA':'Louisiana','ME':'Maine','MD':'Maryland','MA':'Massachusetts','MI':'Michigan','MN':'Minnesota','MS':'Mississippi','MO':'Missouri','MT':'Montana','NE':'Nebraska','NV':'Nevada','NH':'New Hampshire','NJ':'New Jersey','NM':'New Mexico','NY':'New York','NC':'North Carolina','ND':'North Dakota','OH':'Ohio','OK':'Oklahoma','OR':'Oregon','PA':'Pennsylvania','RI':'Rhode Island','SC':'South Carolina','SD':'South Dakota','TN':'Tennessee','TX':'Texas','UT':'Utah','VT':'Vermont','VA':'Virginia','WA':'Washington','WV':'West Virginia','WI':'Wisconsin','WY':'Wyoming'}
US_WORD=r'(?:united states|(?-i:USA?|U\.S\.(?:A\.)?))'
US=re.compile(r'\bunited states\b|\b(?-i:USA?|U\.S\.(?:A\.)?)\b|,\s*(?:'+ '|'.join(US_STATES)+r')\b|\b(?:'+'|'.join(US_STATES.values())+r')\b',re.I)
FOREIGN=re.compile(r'\bcanada|\bcanadian|\bUK\b|\bunited kingdom|\bindia|\baustralia|\bgermany|\bfrance|\beurope|\bEMEA\b|\bAPAC\b|\bsingapore',re.I)

def read(path,default):
    try:return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError,ValueError):return default

def write(path,value):
    Path(path).parent.mkdir(parents=True,exist_ok=True)
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    if Path(path).name=='remote_jobs.json' and isinstance(value,dict) and isinstance(value.get('jobs'),list):
        Path(path).with_name('remote_jobs_view.json').write_text(json.dumps(browser_report(value),ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')


def browser_report(report):
    """Table/filter/history metadata only; full JDs remain in the backend report."""
    fields={'id','source','company','title','location','resolved_locations','url','posted_at','first_seen_at',
        'last_seen_at','updated_at','employment_type','aliases','remote','open_status','discovery_sources',
        'is_remote','workplace_type','company_stage'}
    return {**report,'view_schema':1,'jobs':[{k:v for k,v in j.items() if k in fields} for j in report.get('jobs',[])]}


def remember_workplaces(jobs,checks):
    result=dict(checks)
    for j in jobs:
        check=j.get('workplace_check',{})
        if j.get('workplace_type') and check.get('checked_at') and check['checked_at']>=result.get(key(j),{}).get('workplace_check',{}).get('checked_at',''):
            result[key(j)]={'snapshot':snapshot_hash(j),'workplace_type':j['workplace_type'],'is_remote':j.get('is_remote'),'workplace_check':check}
    return result


def apply_workplaces(jobs,checks):
    result=[]
    for j in jobs:
        record=checks.get(key(j),{})
        if record.get('snapshot')==snapshot_hash(j) and record.get('workplace_check',{}).get('checked_at','')>=j.get('workplace_check',{}).get('checked_at',''):
            j={**j,**{field:record[field] for field in ('workplace_type','is_remote','workplace_check') if field in record}}
        result.append(j)
    return result

def remember_archived_jds(jobs,records):
    result=dict(records)
    for j in jobs:
        if j.get('remote_jd_provenance') and len(posting_text(j))>=200:
            result[key(j)]={'snapshot':snapshot_hash(j),'job':{k:j.get(k) for k in ('title','company','location','url')},
                'text':posting_text(j),'provenance':j['remote_jd_provenance']}
    return result


def apply_archived_jds(jobs,records):
    result=[]
    for j in jobs:
        record=records.get(key(j),{})
        if (j.get('open_status') not in {'closed','expired','removed'} and len(posting_text(j))<200 and record.get('snapshot')==snapshot_hash(j)
            and record.get('job')=={k:j.get(k) for k in ('title','company','location','url')}
            and len(record.get('text',''))>=200):
            j={**j,'remote_jd':record['text'],'remote_jd_provenance':record['provenance'],
                'remote_source_unverified':True,'open_status':'unverified_source_failure'}
        result.append(j)
    return result


def plain(text):return jd_fetch.strip_html(html.unescape(str(text or '')))

def posting_text(job):return plain(job.get('remote_jd') or job.get('description') or job.get('remote_description'))

def role_candidate(job):
    if ROLE.search(job.get('title','')):return True
    # Adjacent titles need responsibility evidence; no fit verdict is inferred.
    text=posting_text(job)
    return bool(re.search(r'\b(?:portfolio|delivery|operations)\b',job.get('title',''),re.I) and
                len(re.findall(r'cross.functional|program delivery|dependency management|program governance|program roadmap',text,re.I))>=2)

def seniority(title):
    for name,pattern in [('executive',r'\bvp\b|vice president|head of'),('director',r'\bdirector\b'),('manager',r'\bmanager(?:s)?\b.*\b(?:tpm|technical program management|program managers|program management)\b|manager,?\s+(?:engineering|technical)\s+program management'),('staff_principal',r'\bstaff\b|\bprincipal\b|\bdistinguished\b'),('senior',r'\bsenior\b|\bsr\.?\b|\blead\b')]:
        if re.search(pattern,title,re.I):return name
    return 'individual_contributor'

def remote_evidence(job):
    location=str(job.get('resolved_locations') or job.get('location') or '')
    body=posting_text(job)
    sentences=re.split(r'[\n.!?]+',body)
    evidence=[s.strip() for s in sentences if re.search(r'\bremote\b|\bremotely\b|\bworldwide\b|\banywhere\b',s,re.I)]
    proof=' '.join(evidence)
    mode=re.sub(r'[\s_-]+','',str(job.get('workplace_type') or job.get('workplaceType') or '').lower())
    deny=re.search(r'\bhybrid\b|\bon[- ]site\b|\bnot remote\b|\bnon[- ]remote\b',location,re.I) or mode in {'hybrid','onsite','on-site'}
    hybrid_role=re.search(r'(?:this (?:role|position)|you (?:will|must)|we (?:use|require)).{0,100}(?:hybrid|in[- ]office|office.{0,20}[2-5] days)|(?:required|expected).{0,50}office.{0,25}[2-5] days',body,re.I)
    if not hybrid_role:hybrid_role=re.search(r'requires.{0,60}come into the office on short notice|must.{0,40}(?:commut|attend the office)',body,re.I)
    if deny or hybrid_role or (job.get('is_remote') is False and mode!='remote'):return {'status':'excluded','label':'On-site / hybrid','quote':('Employer workplace type: '+str(job.get('workplace_type') or job.get('workplaceType'))) if mode in {'hybrid','onsite'} else location if not hybrid_role else hybrid_role.group(),'reason':'The posting is not fully remote.'}
    if re.search(r'work (?:model|arrangement).{0,20}(?:to confirm|unconfirmed|to be determined)',body,re.I):return {'status':'pending','label':'Work arrangement unconfirmed','quote':location,'reason':'The employer explicitly leaves the work arrangement unconfirmed.'}
    explicit=bool(job.get('is_remote') is True or mode=='remote' or re.search(r'\bremote\b',location,re.I) or re.search(r'fully remote|100% remote|remote (?:role|position|job)|work remotely|remote[- ]first|work from anywhere',proof,re.I))
    if not explicit:return {'status':'pending','label':'Remote arrangement unverified','quote':location,'reason':'Fully remote work is not established.'}
    if re.search(r'(?:not (?:available|open)|cannot|can not|excluding|except|outside).{0,35}(?:united states|\bUSA?\b)',proof,re.I):return {'status':'excluded','label':'US excluded','quote':proof[:650],'reason':'The remote posting excludes US-based workers.'}
    if re.search(r'only.{0,35}(?:canada|UK|united kingdom|india|EMEA|APAC)|(?:canada|UK|united kingdom|india|EMEA|APAC).{0,20}only',location+' '+proof,re.I) and not US.search(location):return {'status':'excluded','label':'Outside US only','quote':(location+' '+proof)[:650],'reason':'Remote work is restricted outside the US.'}
    global_ok=bool(re.search(r'worldwide|anywhere in the world|globally remote|remote globally',location,re.I) or re.search(r'remote worldwide|worldwide remote|work from anywhere in the world|globally remote|remote globally',proof,re.I))
    us_ok=bool(US.search(location) or any(US.search(s) and re.search(r'(?:remote|remotely).{0,70}'+US_WORD+'|'+US_WORD+r'.{0,70}(?:remote|remotely)|based in the united states',s,re.I) for s in evidence))
    if not us_ok and not global_ok:
        foreign_only=bool(FOREIGN.search(location))
        return {'status':'excluded' if foreign_only else 'pending','label':'Outside US remote' if foreign_only else 'US eligibility unverified','quote':(location+' '+proof)[:650],'reason':'US-based remote work is not permitted by the listed geography.' if foreign_only else 'The posting does not establish US-based employment.'}
    restrictions=[s.strip() for s in sentences if re.search(r'eligible states|approved states|reside in|based in|time zone|timezone|travel|excluding|except|not available in',s,re.I)]
    excluded=[];allowed=[]
    for s in restrictions:
        states=[code for code,name in US_STATES.items() if re.search(r'\b'+re.escape(name)+r'\b',s,re.I) or re.search(r'\b'+code+r'\b',s)]
        if re.search(r'exclud|except|not (?:available|eligible|open)|cannot',s,re.I):excluded.extend(states)
        elif re.search(r'only|must reside|must be based|eligible states|approved states',s,re.I):allowed.extend(states)
    return {'status':'eligible','label':'Worldwide - US eligible' if global_ok else 'US remote','quote':(location+' '+proof)[:650],'restrictions':restrictions[:8],'excluded_states':sorted(set(excluded)),'allowed_states':sorted(set(allowed))}

def salary_evidence(job,score=None):
    score=score or {};check=job.get('remote_salary_check') or {}
    parsed=compensation.parse_salary(posting_text(job)+'\n'+str(job.get('salary_text') or ''),job,FLOOR)
    bands=parsed['bands']
    # Annualize contracts only when the posting states annual paid hours.
    text=posting_text(job)
    hours=re.search(r'([1-3],?\d{3})\s+(?:paid\s+)?hours\s*(?:per\s+year|annually|/year)',text,re.I)
    hourly=re.search(r'base\s+(?:pay|salary|rate)\s*(?:range)?\s*[:=]?\s*(?:USD|US\$)\s*\$?([\d.]+)\s*(?:-|–|to)\s*\$?([\d.]+)\s*(?:per\s+hour|/hour|/hr)',text,re.I)
    if not bands and hours and hourly:
        annual_hours=int(hours.group(1).replace(',',''));low=float(hourly.group(1))*annual_hours;high=float(hourly.group(2))*annual_hours
        if 10000<=low<=high<=3000000:bands=[{'min':low,'max':high,'currency':'USD','period':'YEAR','quote':hourly.group()+'; '+hours.group(),'annualized':True,'annual_paid_hours':annual_hours}]
    # Existing source-verified salary evidence can be reused at a different UI threshold.
    prior=score.get('salary_check') or {}
    if not bands and prior.get('job_snapshot_hash')==snapshot_hash(job) and prior.get('verification')=='verified':bands=prior.get('bands',[])
    if not bands and check.get('job_snapshot_hash')==snapshot_hash(job) and check.get('verification')=='verified':bands=check.get('bands',[])
    valid=[b for b in bands if b.get('currency')=='USD' and b.get('period')=='YEAR' and isinstance(b.get('max'),(int,float))]
    valid=[b for b in valid if not FOREIGN.search(b.get('quote','')) or US.search(b.get('quote',''))]
    maximum=max((b['max'] for b in valid),default=None)
    return {'status':'eligible' if maximum is not None and maximum>=FLOOR else 'excluded' if maximum is not None else 'pending','maximum':maximum,'minimum':min((b['min'] for b in valid),default=None),'bands':valid,'source_url':job.get('url',''),'reason':'Published applicable USD annual base maximum is below $100K.' if maximum is not None and maximum<FLOOR else 'Applicable published annual USD base salary is unverified.' if maximum is None else 'Published annual base maximum meets $100K.'}

def current_score(job,scores,policy):
    score=scores.get(key(job),{})
    current=(score.get('validated') is True and score.get('job_snapshot_hash')==snapshot_hash(job) and
             bool(policy.get('context_hash')) and score.get('context_hash')==policy['context_hash'] and
             score.get('fitment_skill_hash')==policy.get('fitment_skill_hash') and score.get('scorer_revision')==policy.get('scorer_revision'))
    if current and job.get('remote_jd'):
        semantic=digest({'context':policy['context_hash'],'jd':content_hash(posting_text(job)),'job':{k:job.get(k) for k in ('title','company','location','url')}})
        current=score.get('assessment_cache_key')==semantic
    return score if current else {}


def us_based(job, arrangement=None):
    """Require a US work location; 'remote' or a US employer alone is insufficient."""
    location=str(job.get('resolved_locations') or job.get('location') or '')
    if US.search(location):return True
    foreign=re.search(r'\b(?:china|shenzhen|beijing|shanghai|india|bengaluru|bangalore|hyderabad|pune|canada|toronto|vancouver|united kingdom|UK|london|germany|france|australia|singapore|japan|brazil|mexico|costa rica|ireland|netherlands|poland|spain|EMEA|APAC)\b',location,re.I)
    if foreign:return False
    cities=r'san francisco|bay area|boston|waltham|seattle|austin|chicago|denver|atlanta|los angeles|portland|miami|dallas|houston|raleigh|charlotte|philadelphia|san jose|san diego|phoenix|minneapolis|pittsburgh|detroit|nashville|sunnyvale|mountain view|santa clara|bellevue|redmond|palo alto|menlo park|cupertino|bentonville'
    if re.search(r'\b(?:'+cities+r')\b',location,re.I):return True
    arrangement=arrangement or remote_evidence(job)
    return arrangement.get('status')=='eligible' and bool(US.search(arrangement.get('quote','')))


def excluded_employer(job):
    company=str(job.get('company') or '').strip()
    host=(urlparse(str(job.get('url') or '')).hostname or '').lower()
    return (job.get('source')=='amazon_jobs' or bool(re.match(r'^amazon(?:\.com)?(?:\b|_)',company,re.I))
        or company.lower()=='aws' or host=='amazon.jobs' or host.endswith('.amazon.jobs'))

def classify(job,scores,policy,state=None):
    score=current_score(job,scores,policy);remote=remote_evidence(job);salary=salary_evidence(job,score)
    verdict={'medium':'middle','not':'pass','reach':'middle'}.get(score.get('career_fit'),score.get('career_fit'))
    if not verdict and score:verdict={'medium':'middle','not':'pass'}.get(score.get('recommendation'),score.get('recommendation'))
    reasons=[];status='qualified'
    if job.get('open_status') in {'closed','expired','removed'}:status='closed';reasons.append('Employer posting confirmed closed.')
    elif excluded_employer(job):status='excluded';reasons.append('User preference: Amazon jobs are excluded from the Remote Jobs tab.')
    elif not us_based(job,remote) or remote['status']=='excluded' or salary['status']=='excluded' or verdict=='pass':
        status='excluded'
        if not us_based(job,remote):reasons.append('Outside this US-only board: a US-based work location is not established.')
        if remote['status']=='excluded':reasons.append(remote['reason'])
        if salary['status']=='excluded':reasons.append(salary['reason'])
        if verdict=='pass':reasons.append(score.get('reason') or 'Approved fitment skill found a central mismatch.')
    else:
        if job.get('remote_source_unverified') or job.get('open_status')=='unverified_source_failure':reasons.append('Posting is absent from the current collection or its source is unavailable; open status needs verification.');status='posting_pending' if len(posting_text(job))<200 else status
        if str(job.get('company','')).lower() in {'jobgether','ladders'}:reasons.append('Aggregator posting: the original employer and employment terms need verification.');status='posting_pending' if len(posting_text(job))<200 else status
        if remote['status']=='pending':reasons.append('Remote work not confirmed; confirm with the employer.')
        if salary['status']=='pending':reasons.append('Pay not published in the captured posting; confirm with the employer.')
        if verdict not in {'strong','middle'}:
            prior=scores.get(key(job),{})
            if prior.get('validated') and prior.get('fitment_skill_hash')!=policy.get('fitment_skill_hash'):
                reasons.append('The saved rating used a different rubric; reassessment under job-fitment-check is pending.')
            reasons.append('Awaiting the current approved career-fit assessment.')
            if status=='qualified':status='assessment_pending'
    attempt=(state or {}).get('attempts',{}).get(key(job),{})
    if status=='assessment_pending' and attempt.get('snapshot')==snapshot_hash(job) and attempt.get('context_hash')==policy.get('context_hash'):
        if attempt.get('status')=='processing':status='processing'
        elif attempt.get('count',0)>=2 or attempt.get('status')=='exhausted':status='unassessed';reasons.append(attempt.get('reason') or 'Automatic assessment attempts exhausted; review required.')
    from src.remote_processing import checked
    recovery_pending=key(job) in (state or {}).get('source_retry_keys',[])
    if status in {'assessment_pending','posting_pending'} and not posting_text(job) and checked(job).get('outcome')=='source_unavailable' and not recovery_pending:
        status='unassessed';reasons.append('Employer description unavailable after source recovery; no fit verdict issued. Manual review required.')
    stage=str(job.get('company_stage') or 'unknown').lower()
    if stage not in {'startup','growth','established'}:stage='unknown'
    fit_reason=score.get('reason','').split(' Posted base salary is below')[0]
    notes=[]
    if job.get('remote_jd_provenance'):notes.append(job['remote_jd_provenance'])
    if salary['status']=='pending':notes.append('Pay not published in captured posting')
    if remote['status']=='pending':notes.append('Remote work not confirmed')
    return {'status':status,'recovery_pending':recovery_pending,'reasons':reasons,'notes':notes,'details_verified':remote['status']=='eligible' and salary['status']=='eligible','remote':remote,'salary':salary,'fit':verdict if verdict in {'strong','middle','pass'} else 'pending','fit_reason':fit_reason,'assessment_date':score.get('scored_at'),'company_stage':stage,'startup_sources':sorted(PORTFOLIOS.intersection(job.get('discovery_sources',[]))),'seniority':seniority(job.get('title',''))}

def combined_scores(main,remote,policy=None):
    result=dict(main)
    for k,v in remote.items():
        previous=result.get(k,{})
        matches=lambda s:bool(policy) and s.get('context_hash')==policy.get('context_hash') and s.get('fitment_skill_hash')==policy.get('fitment_skill_hash')
        if (matches(v) and not matches(previous)) or (matches(v)==matches(previous) and v.get('scored_at','')>=previous.get('scored_at','')):result[k]=v
    return result


def active_policy(docs):
    from src.remote_fitment import POLICY_FILE
    return read(Path(docs)/POLICY_FILE,{}) or read(Path(docs)/'fit_policy.json',{})


def score_file(policy):
    from src.remote_fitment import dedicated,SCORES_FILE
    return SCORES_FILE if dedicated(policy) else 'remote_fit_scores.json'


def state_file(policy):
    from src.remote_fitment import dedicated,STATE_FILE
    return STATE_FILE if dedicated(policy) else 'remote_fit_state.json'


def saved_scores(docs,policy):
    docs=Path(docs)
    scores=combined_scores(read(docs/'fit_scores.json',{}),read(docs/'remote_fit_scores.json',{}),policy)
    return combined_scores(scores,read(docs/score_file(policy),{}),policy)

def build(jobs,scores,policy,*,state=None,previous=None,now=None,health=(),email=None):
    now=now or datetime.now(timezone.utc);stamp=now.isoformat();previous=previous or {};prior={key(j):j for j in previous.get('jobs',[])}
    aliases={};by_url={};by_requisition={};rows=[]
    for raw in jobs:
        if not role_candidate(raw):continue
        j=dict(raw);j.pop('remote',None);k=key(j);url=discovery.canonical_url(j.get('url',''))
        if k in aliases:continue
        company=re.sub(r'[^a-z0-9]','',j.get('company','').lower())
        requisitions=set(re.findall(r'[a-f0-9]{32}',(str(j.get('id',''))+' '+url).lower().replace('-','')))
        existing=by_url.get(url) if url else None
        if existing is None:existing=next((by_requisition[(company,x)] for x in requisitions if (company,x) in by_requisition),None)
        if existing is not None:
            # A discovery-feed alias must not discard a native employer's workplace facts.
            if j.get('workplace_type') and j.get('workplace_check',{}).get('checked_at','')>=existing.get('workplace_check',{}).get('checked_at',''):
                for field in ('workplace_type','is_remote','workplace_check'):
                    if field in j:existing[field]=j[field]
                existing['remote']=classify(existing,scores,policy,state)
            existing['aliases']=sorted(set(existing.get('aliases',[])+[k]));aliases[k]=existing;continue
        old=prior.get(k,{})
        j['first_seen_at']=old.get('first_seen_at') or j.get('first_seen_at') or stamp
        j['last_seen_at']=stamp
        j.setdefault('aliases',old.get('aliases',[]))
        j['remote']=classify(j,scores,policy,state)
        rows.append(j);aliases[k]=j
        if url:by_url[url]=j
        for x in requisitions:by_requisition[(company,x)]=j
    # Retrieval failure or board rotation never proves closure.
    for k,j in prior.items():
        if k in aliases or discovery.canonical_url(j.get('url','')) in by_url:continue
        old={**j,'remote_source_unverified':True};old['remote']=classify(old,scores,policy,state);rows.append(old)
    rows.sort(key=lambda j:j.get('posted_at') or j.get('first_seen_at') or '',reverse=True)
    counts=Counter(j['remote']['status'] for j in rows)
    source_counts=Counter(h.get('status','unknown') for h in health)
    before={key(j) for j in previous.get('jobs',[]) if j.get('remote',{}).get('status')=='qualified'}
    after={key(j) for j in rows if j['remote']['status']=='qualified'}
    losses=[{'key':k,'reasons':next((j['remote']['reasons'] for j in rows if key(j)==k),['Posting needs verification.'])} for k in sorted(before-after)]
    result={'version':1,'checked_at':stamp,'salary_floor_usd':FLOOR,'jobs':rows,'counts':dict(counts),'coverage':{'sources':dict(source_counts),'partial':any(h.get('status') in {'failed','partial','limit_reached','not_configured','deferred'} for h in health),'email_unmatched':(email or {}).get('counts',{}),'note':'Internet-wide completeness is unknown. Pending candidates and partial sources remain visible.'},'publication_changes':{'previous_qualified':len(before),'current_qualified':len(after),'removed':losses}}
    from src.remote_processing import summary,stage
    from src.assessment_scope import cutoff
    floor=cutoff()
    for j in rows:j['remote']['processing_stage']=stage(j,floor)
    result['processing']=summary(result,state or {})
    return result

def reconcile(root=ROOT):
    docs=Path(root)/'docs';previous=read(docs/'remote_jobs.json',{})
    if not previous:return None
    previous['jobs']=apply_archived_jds(apply_workplaces(previous['jobs'],read(docs/'remote_workplace_checks.json',{})),read(docs/'remote_archived_jds.json',{}))
    policy=active_policy(docs);scores=saved_scores(docs,policy)
    result=build(previous['jobs'],scores,policy,state=read(docs/state_file(policy),{}),previous=previous,health=[])
    result['checked_at']=previous['checked_at'];result['coverage']=previous.get('coverage',{})
    prior_seen={key(j):j.get('last_seen_at') for j in previous['jobs']}
    for j in result['jobs']:
        if key(j) in prior_seen:j['last_seen_at']=prior_seen[key(j)]
    result['assessment_updated_at']=read(docs/state_file(policy),{}).get('updated_at')
    result['fitment_policy']={k:policy[k] for k in ('source_name','fitment_skill_hash','career_comp_target_usd') if k in policy}
    write(docs/'remote_jobs.json',result);return result

def collect(jobs,cache,scores,policy,*,root=ROOT,now=None,health=(),email=None,limit=60):
    now=now or datetime.now(timezone.utc);docs=Path(root)/'docs';previous=read(docs/'remote_jobs.json',{})
    independent=active_policy(docs)
    if independent:policy=independent
    candidates=[dict(j) for j in jobs if role_candidate(j) and us_based(j) and not excluded_employer(j)]
    checks=remember_workplaces(candidates,read(docs/'remote_workplace_checks.json',{}))
    write(docs/'remote_workplace_checks.json',checks)
    candidates=apply_archived_jds(apply_workplaces(candidates,checks),read(docs/'remote_archived_jds.json',{}))
    previous['jobs']=apply_archived_jds(apply_workplaces(previous.get('jobs',[]),checks),read(docs/'remote_archived_jds.json',{}))
    prior_jobs={key(j):j for j in previous.get('jobs',[])}
    for j in candidates:
        previous_job=prior_jobs.get(key(j),{})
        if previous_job.get('remote_jd') and snapshot_hash(previous_job)==snapshot_hash(j):j['remote_jd']=previous_job['remote_jd']
        if snapshot_hash(previous_job)==snapshot_hash(j) and not j.get('workplace_type'):
            for field in ('workplace_type','is_remote','workplace_check'):
                if field in previous_job:j[field]=previous_job[field]
    for j in candidates:
        if j.get('remote_description'):j['remote_jd']=plain(j['remote_description'])
        cached=cache.get('remote-jd:'+j.get('url','')+':'+snapshot_hash(j),{})
        try:recent=(now-datetime.fromisoformat(cached['checked_at'])).total_seconds()<86400
        except (KeyError,TypeError,ValueError):recent=False
        if recent and cached.get('data') and not j.get('remote_jd'):j['remote_jd']=cached['data']
    missing=[j for j in candidates if not j.get('remote_jd') and not j.get('description')]
    # Obvious remote candidates first; rotate the rest to expose remote roles hidden in JDs.
    missing.sort(key=lambda j:(bool(re.search('remote',j.get('location',''),re.I) or j.get('is_remote')),j.get('posted_at','')),reverse=True)
    cursor=int(cache.get('remote_description_cursor',0));remote=[j for j in missing if re.search('remote',j.get('location',''),re.I) or j.get('is_remote')];others=[j for j in missing if j not in remote]
    if others:others=others[cursor%len(others):]+others[:cursor%len(others)]
    def due(j):
        entry=cache.get('remote-jd:'+j['url']+':'+snapshot_hash(j),{})
        try:return (now-datetime.fromisoformat(entry['checked_at'])).total_seconds()>=86400
        except (KeyError,TypeError,ValueError):return True
    remote=[j for j in remote if due(j)];others=[j for j in others if due(j)]
    # Reserve a portion for roles whose remote arrangement is only in the JD.
    quota=max(1,int(limit*.75)) if limit else 0
    selected=remote[:quota]+others[:max(0,limit-min(quota,len(remote)))]
    selected += [j for j in remote[quota:] if j not in selected][:max(0,limit-len(selected))]
    def enrich(j):
        try:
            text,_=discovery.cached_call(cache,'remote-jd:'+j['url']+':'+snapshot_hash(j),24,lambda:jd_fetch.get_jd_text(j))
            if text:j['remote_jd']=text
        except Exception:pass
    with ThreadPoolExecutor(max_workers=8) as pool:list(pool.map(enrich,selected))
    for j in missing:
        stored=cache.get('remote-jd:'+j.get('url','')+':'+snapshot_hash(j),{}).get('data')
        if stored and not j.get('remote_jd'):j['remote_jd']=stored
    cache['remote_description_cursor']=cursor+max(1,len(selected)-len(remote))
    present={key(j) for j in candidates};open_checks=[]
    absent=[dict(j) for j in previous.get('jobs',[]) if key(j) not in present and us_based(j) and not excluded_employer(j) and j.get('remote',{}).get('status') not in {'closed','excluded'}]
    absent.sort(key=lambda j:cache.get('remote-open:'+j.get('url',''),{}).get('checked_at',''))
    def check_open(j):
        try:
            def fetch():
                response=requests.get(j['url'],timeout=15,allow_redirects=False,headers={'User-Agent':'JobSearch-PostingVerification'})
                if response.status_code in {404,410}:return {'status':'closed'}
                if response.status_code!=200:return {'status':'unknown'}
                text=jd_fetch.get_jd_text({**j,'description':''})
                if len(text)>200 and not re.search(r'this (?:job|position) is no longer (?:available|accepting)|this posting has expired',text,re.I):return {'status':'active','text':text}
                return {'status':'unknown'}
            result,_=discovery.cached_call(cache,'remote-open:'+j['url'],24,fetch)
            if result['status']=='closed':j['open_status']='closed';candidates.append(j)
            elif result['status']=='active':
                j.update(remote_source_unverified=False,open_status='verified_detail',remote_jd=result['text']);candidates.append(j)
            open_checks.append({'key':key(j),'status':result['status']})
        except Exception:open_checks.append({'key':key(j),'status':'unknown'})
    if limit:
        with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(check_open,absent[:8]))
    result=build(candidates,combined_scores(scores,saved_scores(docs,policy),policy),policy,state=read(docs/state_file(policy),{}),previous=previous,now=now,health=health,email=email)
    result['fitment_policy']={k:policy[k] for k in ('source_name','fitment_skill_hash','career_comp_target_usd') if k in policy}
    result['coverage'].update(description_candidates=len(missing),description_checked=len(selected),description_deferred=max(0,len(missing)-len(selected)),posting_checks=open_checks,posting_checks_deferred=max(0,len(absent)-len(open_checks)))
    write(docs/'remote_jobs.json',result);return result

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--reconcile',action='store_true');args=parser.parse_args()
    if args.reconcile:result=reconcile()
    else:
        docs=ROOT/'docs';meta=read(docs/'meta.json',{});cache=read(ROOT/'state/discovery_cache.json',{})
        jobs=list(read(docs/'jobs.json',[]))
        for value in cache.values():
            if isinstance(value,dict):
                if isinstance(value.get('jobs'),list):jobs+=value['jobs']
                data=value.get('data')
                if isinstance(data,list):jobs += [j for j in data if isinstance(j,dict) and all(k in j for k in ('source','company','id','title','url'))]
                elif isinstance(data,dict) and isinstance(data.get('jobs'),list):jobs+=data['jobs']
        try:collected=datetime.fromisoformat(meta['polled_at'])
        except (KeyError,ValueError,TypeError):collected=None
        result=collect(jobs,cache,read(docs/'fit_scores.json',{}),read(docs/'fit_policy.json',{}),now=collected,health=meta.get('discovery',[]),email=read(docs/'email_alerts.json',{}),limit=0)
    print(json.dumps({'counts':(result or {}).get('counts',{})}))

if __name__=='__main__':main()
