"""Independent remote rubric: private source text, explicit validation and activation."""
from pathlib import Path
import hashlib,os,re
from src import fitment_skill
from src.evidence_batch import context_hash
from src.evidence_fit import scorer_revision

SKILL_FILE=Path(__file__).resolve().parent.parent/'config/remote_fitment_skill.md'
POLICY_FILE='remote_fit_policy.json'
SCORES_FILE='remote_skill_fit_scores.json'
STATE_FILE='remote_skill_fit_state.json'
VALIDATION_FILE='remote_fit_validation.json'


def effective_text(text,threshold):
    """Apply the user's remote-only $100K maximum rule; keep the source file intact."""
    result=text.replace('$'+threshold[1]+threshold[2],'$100K')
    pattern=r'(?ms)^## STEP 5[^\n]*\n(.*?)(?=^## STEP 6)'
    def compensation(match):
        level=re.search(r'(?ms)^- Level:.*?(?=^- COMP RULE:)',match[1])
        return ('## STEP 5 — LEVEL & COMP CALIBRATION (remote $100K maximum rule)\n\n'
            +(level[0] if level else '')
            +'- COMP RULE: the published annual USD BASE MAXIMUM must be $100,000 or more, inclusive.\n'
            +'  - A maximum at or above $100,000 clears compensation, even if the floor or midpoint is lower. Do not downgrade Strong for that reason.\n'
            +'  - A published maximum below $100,000 is outside this remote lane.\n'
            +'  - Unposted pay does not exclude or lower career fit. Note "pay not published; confirm $100K+ maximum with recruiter."\n\n')
    result=re.sub(pattern,compensation,result)
    result=result.replace(', OR comp is softer (below $100K / only the ceiling clears)','')
    return result+('\n\n## REMOTE-TAB USER OVERRIDE (takes precedence over generic compensation wording)\n'
        'Use $100,000 annual USD base MAXIMUM for this remote assessment, inclusive. '
        'A posted maximum of exactly $100,000 clears; the lower bound and midpoint do not gate or downgrade the rating. '
        'Do not apply a $250K target to remote roles. Unposted pay is informational and does not lower career fit. '
        'All discipline, honesty, domain and level checks still apply. Main Jobs policy is unchanged.\n')


def load_rules(rules,text=None):
    if text is None:
        text=os.environ.get('REMOTE_FITMENT_SKILL_TEXT')
        path=Path(os.environ.get('REMOTE_FITMENT_SKILL_FILE') or SKILL_FILE)
        if text is None and path.is_file():text=path.read_bytes().decode('utf-8')
    if text is None:return fitment_skill.attach(rules)
    if not re.search(r'three verdicts only',text,re.I) or not all(v in text for v in ('Strong','Middle','Pass')):
        raise RuntimeError('Remote skill must define Strong, Middle and Pass.')
    threshold=re.search(r'(?:Target annual USD base salary is|target base comp should be)\s*\$([\d,]+)([kK]?)',text,re.I)
    if not threshold:raise RuntimeError('Remote skill must state its base-compensation target.')
    original=int(threshold[1].replace(',',''))*(1000 if threshold[2] else 1)
    if not 10000<=original<=3000000:raise RuntimeError('Invalid remote skill compensation target.')
    effective=effective_text(text,threshold)
    return {**rules,'_fitment_skill':effective,'fitment_skill_hash':hashlib.sha256(effective.encode('utf-8')).hexdigest(),
        '_remote_source_hash':hashlib.sha256(text.encode('utf-8')).hexdigest(),
        'evidence_required':True,'fit_policy_version':'remote-skill-three-v1','comp_floor_usd':100000}


def policy(profile,rules,model):
    result={'context_hash':context_hash(profile,rules,model),'fitment_skill_hash':rules['fitment_skill_hash'],'scorer_revision':scorer_revision()}
    if rules.get('fit_policy_version')=='remote-skill-three-v1':
        result.update(lane='remote-job-fitment-check',source_name='job-fitment-check.md',
            source_skill_hash=rules['_remote_source_hash'],career_comp_target_usd=100000,listing_base_maximum_floor_usd=100000)
    return result


def requested_hash():
    text=os.environ.get('REMOTE_FITMENT_SKILL_TEXT')
    path=Path(os.environ.get('REMOTE_FITMENT_SKILL_FILE') or SKILL_FILE)
    if text is None and path.is_file():text=path.read_bytes().decode('utf-8')
    return load_rules({},text=text)['fitment_skill_hash'] if text is not None else None


def dedicated(policy):return policy.get('lane')=='remote-job-fitment-check'


def activate(validation,requested,jobs,scores):
    """Fail closed on changed evidence, skill, profile or incomplete sample results."""
    from src.remote_program_jobs import current_score,key,classify
    from src.assessment_scope import allowed
    if validation.get('policy')!=requested or validation.get('status')!='passed':
        raise RuntimeError('Validate the current private remote skill and evidence before activation.')
    selected=validation.get('job_keys',[]);by_key={key(j):j for j in jobs}
    if not selected or any(k not in by_key or not allowed(by_key[k]) or classify(by_key[k],{},requested)['status']!='assessment_pending'
        or not current_score(by_key[k],validation.get('scores',{}),requested) for k in selected):
        raise RuntimeError('Validated sample inputs changed or lack completed verdicts.')
    return {**scores,**validation['scores']}


def enforce_required_guardrails(verdict,jd,rules):
    """Enforce the source skill's explicit deep-hardware exclusion on required work.

    Program-level NPI, product context and preferred experience do not qualify.
    Keep literal source and job quotes in the private audit record.
    """
    from src.fit_scorer import salary_text
    text=salary_text(jd)
    guard=next((line for line in rules.get('_fitment_skill','').splitlines()
        if re.search(r'^- Deep hardware bring-up / EVT-DVT-PVT ownership',line)),None)
    if not guard:return verdict
    section=re.search(r'(?is)(?:minimum requirements|minimum qualifications|required qualifications|what you (?:bring|need))[^:]*:\s*(.*?)(?=an ideal candidate|preferred qualifications|nice to have|$)',text)
    if not section:return verdict
    requirement=re.search(r'(?i)Deep (?:expertise|experience|ownership)[^.]{0,220}\bEVT\b[^.]{0,100}\bDVT\b[^.]{0,100}\bPVT\b[^.]{0,180}',section[1])
    if not requirement:return verdict
    verdict.recommendation='not';verdict.step='domain'
    verdict.reason='Confirmed exclusion in a central required qualification.'
    verdict.public.update(career_fit='not',tier='pass',verdict='pass',eligible=False,
        validated=True,evidence_complete=True,assessment_status='complete')
    verdict.private.update(remote_guardrail_audit={'policy_quote':guard,'job_quote':requirement[0],
        'finding':'excluded','reason':'Required deep EVT/DVT/PVT expertise exceeds the program-level hardware experience permitted by the source skill.'},
        public=dict(verdict.public))
    return verdict


def recover_optional_citations(prior,jd):
    """Discard invented optional job criteria; required evidence still fails closed."""
    import copy,unicodedata
    def norm(text):
        return ' '.join(re.sub(r"['\u2019\u2018\ufffd\u2013\u2014-]",' ',unicodedata.normalize('NFKC',str(text)).casefold()).split())
    result=copy.deepcopy(prior);review=result.get('independent_review') or {}
    checks={q.get('id'):q for q in review.get('requirements',[])};removed=[]
    for q in result.get('extraction',{}).get('requirements',[]):
        c=checks.get(q.get('id'),{})
        if q.get('required') is False and q.get('critical') is False and c.get('required') is False and c.get('critical') is False:
            quote=q.get('quote','')
            if len(quote.strip())<8 or norm(quote) not in norm(jd):removed.append(q['id'])
    if not removed:return prior
    result['extraction']['requirements']=[q for q in result['extraction']['requirements'] if q['id'] not in removed]
    review['requirements']=[q for q in review.get('requirements',[]) if q.get('id') not in removed]
    for step in review.get('policy_steps',[]):step['requirement_ids']=[i for i in step.get('requirement_ids',[]) if i not in removed]
    for edge in review.get('accepted_differentiator_evidence',[]):edge['requirement_ids']=[i for i in edge.get('requirement_ids',[]) if i not in removed]
    result['remote_optional_citation_audit']={'removed_ids':removed,'reason':'Not present in employer JD; both extraction and independent review marked optional/noncritical.'}
    return result
