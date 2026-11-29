const STORAGE_KEY = 'jobsearch.status.v1';
const PASS_KEY = 'jobsearch.gate.v1';
const PAT_KEY = 'jobsearch.pat.v1';
const TAILORING_KEY = 'jobsearch.tailoring.v1';
const PASSPHRASE_HASH = null;

const REPO_OWNER = 'firelyco';
const REPO_NAME = 'JobSearch';
const DISCOVERY_LABELS = {harmonic:'Harmonic',a16z:'a16z',sequoia:'Sequoia',greylock:'Greylock',yc:'Y Combinator',techstars:'Techstars'};
const POLL_INTERVAL_MS = 10000;
const TAILORING_TIMEOUT_MS = 5 * 60 * 1000;

const $ = (id) => document.getElementById(id);

async function sha256Hex(s) {
  const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s));
  return Array.from(new Uint8Array(buf)).map(b => b.toString(16).padStart(2, '0')).join('');
}

// A model/context refresh must not erase a reviewed shortlist while its replacements run.
function applyFitFreshness(verdict, policy, hash) {
  verdict.inputs_stale = verdict.job_snapshot_hash !== hash || verdict.context_hash !== policy.context_hash || verdict.scorer_revision !== policy.scorer_revision || verdict.fitment_skill_hash !== policy.fitment_skill_hash;
  verdict.refresh_pending = policy.calibration_pending === true || verdict.policy_version !== policy.version || verdict.inputs_stale;
  if (policy.evidence_required && (verdict.refresh_pending || verdict.engine_version !== 'evidence-v1')) {
    verdict.previous_rating = verdict.recommendation;
    const retained = verdict.recommendation === 'strong' && verdict.validated === true &&
      verdict.engine_version === 'evidence-v1' && verdict.policy_version === policy.version &&
      !!policy.fitment_skill_hash && verdict.fitment_skill_hash === policy.fitment_skill_hash &&
      verdict.scorer_revision === policy.scorer_revision && verdict.job_snapshot_hash === hash;
    verdict.recommendation = retained ? 'strong' : 'review';
    verdict.reason = retained ? 'Previously reviewed Strong under the same skill; reassessment is pending. ' + (verdict.reason || '')
      : 'Awaiting the current requirement-to-evidence assessment.';
  }
  return verdict;
}

function loadStatuses() {
  try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}'); }
  catch { return {}; }
}
function saveStatuses(s) { localStorage.setItem(STORAGE_KEY, JSON.stringify(s)); }
function setStatus(jobKey, status) {
  const s = loadStatuses();
  if (!status) delete s[jobKey];
  else s[jobKey] = status;
  saveStatuses(s);
  recordCloudHistoryChange(jobKey);
}

function jobKey(j) { return `${j.source}:${j.company}:${j.id}`; }

// ---------- Applied history ----------
// A status alone is just a job key; once the posting leaves jobs.json (14-day
// window, or it closes) the title, company and link are gone. So applying
// also stores a snapshot of the job, kept until the user removes it.
const APPLIED_KEY = 'jobsearch.applied.v1';
const HIDE_APPLIED_KEY = 'jobsearch.hideApplied.v1';
const APPLIED_STATES = new Set(['applied', 'interviewing', 'rejected']);
const isAppliedStatus = (s) => APPLIED_STATES.has(s);

function loadApplied() {
  try { return JSON.parse(localStorage.getItem(APPLIED_KEY) || '{}'); }
  catch { return {}; }
}
function saveApplied(a) { localStorage.setItem(APPLIED_KEY, JSON.stringify(a)); }
function recordApplied(key, job, { estimated = false } = {}) {
  const a = loadApplied();
  if (a[key] || !job) return;
  a[key] = {
    title: job.title || '',
    company: job.company || '',
    location: job.location || '',
    url: job.url || '',
    source: job.source || '',
    posted_at: job.posted_at || '',
    fit: (fitScores[key] || {}).recommendation || '',
    applied_at: new Date().toISOString(),
    applied_at_estimated: estimated,
  };
  saveApplied(a);
  recordCloudHistoryChange(key);
}
function forgetApplied(key) {
  const a = loadApplied();
  if (a[key]) { delete a[key]; saveApplied(a); recordCloudHistoryChange(key); }
}
// One place for status changes so the snapshot always follows the status.
function changeStatus(key, status) {
  const previous = loadStatuses()[key] || 'new';
  const applications = loadApplied();
  if (applications[key]) {
    if (status === 'not-interested' && isAppliedStatus(previous)) applications[key].ignored_previous_status = previous;
    else if (status !== 'not-interested') delete applications[key].ignored_previous_status;
    saveApplied(applications);
  }
  setStatus(key, status === 'new' ? null : status);
  if (isAppliedStatus(status)) recordApplied(key, jobsByKey[key]);
  else if (status !== 'not-interested') forgetApplied(key);
}
// Reuse the database-backed dismissal status; no browser-only ignore list.
let pendingJobVisibilityAction = null;
function isIgnoredStatus(status) { return status === 'not-interested'; }
function setJobIgnored(key, ignored) {
  if (!getHistorySession()) {
    pendingJobVisibilityAction = { key, ignored };
    render();
    openHistoryLogin();
    return;
  }
  const application = loadApplied()[key];
  const restoredStatus = application?.ignored_previous_status || (application ? 'applied' : 'new');
  changeStatus(key, ignored ? 'not-interested' : restoredStatus);
  render();
  toast(ignored ? 'Job ignored. Saving to your account.' : 'Job restored. Saving to your account.', 'success');
}

function hideApplied() { return $('hide-applied') ? $('hide-applied').checked : true; }

function relativeTime(iso) {
  if (!iso) return '—';
  const then = new Date(iso);
  if (isNaN(then)) return '—';
  const secs = Math.floor((Date.now() - then.getTime()) / 1000);
  if (secs < 60) return 'just now';
  if (secs < 3600) return `${Math.floor(secs / 60)}m`;
  if (secs < 86400) return `${Math.floor(secs / 3600)}h`;
  const days = Math.floor(secs / 86400);
  if (days < 30) return `${days}d`;
  return `${Math.floor(days / 30)}mo`;
}

// The poller classifies each job against role_config.yml thresholds; use its
// bucket rather than duplicating the cutoffs here.
function scoreBucket(j) {
  return j.bucket || 'low';
}
// Hot = the title matches strongly AND the fit check (which reads the JD)
// didn't pass on it. A great-looking title on the wrong job isn't hot.
function isHot(j) {
  return scoreBucket(j) === 'hot' && (fitScores[jobKey(j)] || {}).recommendation !== 'not';
}

function postedTooltip(j) {
  const parts = [];
  if (j.posted_at) parts.push(`Opened by employer: ${j.posted_at}`);
  if (j.first_seen_at) parts.push(`First seen by poller: ${j.first_seen_at}`);
  if (!j.posted_at) parts.push('(ATS did not report a posting date)');
  return parts.join('\n');
}

const ROLE_CATEGORIES = [
  { id: 'adjacent', match: (j) => (j.score_reasons || []).some(r => r.startsWith('broader responsibility match')) },
  { id: 'vp',         pattern: /\b(vp|vice\s+president|head\s+of)\b.*\b(?:program|pmo)/i },
  { id: 'director',   pattern: /\bdirector\b.*(\btpm\b|\bpmo\b|technical\s+program|(?:program|project|portfolio)\s+management)/i },
  { id: 'sr_manager', pattern: /(sr\.?\s*manager|senior\s+manager).*(\btpm\b|\bpmo\b|technical\s+program|(?:program|project|portfolio)\s+management)/i },
  { id: 'manager',    pattern: /\bmanager\b.*(\btpm\b|\bpmo\b|technical\s+program|(?:program|project|portfolio)\s+management)|\b(?:tpm|pmo|(?:technical\s+)?program\s+management\s+office)\s+manager\b/i },
  { id: 'principal',  pattern: /\b(principal|staff|distinguished)\b.*\b(technical\s+program\s+manager|tpm)\b/i },
  { id: 'senior_ic', pattern: /\b(?:senior|sr\.?|lead|leadership)\b.*\b(?:technical\s+program\s+manager|tpm)\b/i },
  { id: 'epm',        pattern: /engineering\s+program\s+manage/i },
  // Adjacent disciplines kept by role_config.yml: eng ops and AI program/delivery leadership
  { id: 'eng_ops_ai', pattern: /\b(head\s+of|director|vp|vice\s+president)\b.*(engineering\s+operations|\bai\b.*(program|delivery))/i },
  // Companies that don't level titles (Anthropic, Netflix, Apple): the poller
  // flags these in score_reasons, since the title alone can't place them.
  { id: 'unleveled',  match: (j) => (j.score_reasons || []).some(r => r.startsWith('level not in title')) },
];

let backfillIsActive = false;
let allJobs = [];
const remoteJobsByKey = {};
function registerRemoteJobs(rows) { for(const j of rows) for(const k of [jobKey(j),...(j.aliases||[])])remoteJobsByKey[k]=j; Object.assign(jobsByKey,remoteJobsByKey); }
let jobsByKey = {};          // jobKey -> job, for snapshotting on apply
let metaData = {};
let tailoredJobs = {};       // { jobKey: { tailored_at, run_id, ... } } from docs/tailored_jobs.json
let fitScores = {};          // { jobKey: { recommendation, reason, scored_at } } from docs/fit_scores.json
let pollTimer = null;
let quickFilter = null;      // 'new-today' | 'this-week' | 'applied' | 'interviewing' | 'hot' | null

// Region matchers — word-boundary regexes so "us" doesn't match "Austin" etc.
const LOCATION_MATCHERS = {
  us: (loc) =>
    /\b(u\.?s\.?a?|united states|north america|washington dc|bay area)\b/i.test(loc)
    || /,\s*(ca|ny|tx|wa|ma|il|ga|co|fl|or|az|nc|va|pa|nj|nh|me|vt|md|oh|nv|mn|wi|mi)\b/i.test(loc)
    || /\b(california|texas|washington|massachusetts|new york|florida|georgia|colorado|oregon|arizona|illinois|virginia|pennsylvania|new jersey|new hampshire|maine|vermont|maryland|ohio|nevada|north carolina)\b/i.test(loc)
    || /\b(san francisco|new york city|boston|seattle|austin|chicago|denver|atlanta|los angeles|miami|dallas|houston|raleigh|charlotte|philadelphia|san jose|san diego|phoenix|nashville|columbus|baltimore|pittsburgh|bellevue|mountain view|hayward|foster city|fort collins|santa clara|tysons)\b/i.test(loc),
  canada: (loc) => /\b(canada|toronto|vancouver|montreal|ottawa|ontario|quebec|calgary|waterloo)\b/i.test(loc),
  europe: (loc) => /\b(europe|eu|united kingdom|uk|england|london|ireland|dublin|cork|germany|berlin|munich|france|paris|netherlands|amsterdam|spain|barcelona|madrid|poland|warsaw|serbia|belgrade|banbury|sweden|stockholm|switzerland|zurich|italy|portugal|lisbon)\b/i.test(loc),
  india: (loc) => /\b(india|bangalore|bengaluru|hyderabad|mumbai|delhi|gurugram|gurgaon|noida|chennai|pune|kolkata)\b/i.test(loc),
  uae: (loc) => /\b(uae|united arab emirates|dubai|abu dhabi)\b/i.test(loc),
};

function matchesLocation(loc, region, job = null) {
  loc = job?.resolved_locations || loc;
  if (region === 'remote_outside_us') return isRemoteJob(job || {location: loc}) && !matchesLocation(loc, 'us', job);
  const m = LOCATION_MATCHERS[region];
  if (!m || m(loc || '')) return true;
  // Workday sometimes supplies only "2 Locations". Its employer posting URL
  // still identifies the primary location; use that evidence for the US filter.
  // Never override an explicit foreign location or infer US from "Remote".
  if (region !== 'us' || job?.source !== 'workday' || !/^(?:\d+\s+locations?)?$/i.test((loc || '').trim())) return false;
  try {
    const url = new URL(job.url);
    if (url.protocol !== 'https:' || !/\.myworkdayjobs\.com$/i.test(url.hostname)) return false;
    if (/\/job\/US-[A-Z]{2}(?:-|\/|$)/i.test(url.pathname)) return true;
    const primary = decodeURIComponent(url.pathname.match(/\/job\/([^/]+)/i)?.[1] || '');
    // Some US tenants use city-state paths such as McLean-VA, without US-.
    // A locale such as en-US and ambiguous Remote-CA are not country evidence.
    if (!primary || /^remote(?:-|$)/i.test(primary)
        || /(?:^|-)(?:canada|uk|united-kingdom|england|australia|india|germany|france|singapore)(?:-|$)/i.test(primary)) return false;
    const label = primary.replace(/-/g, ', ');
    if (LOCATION_MATCHERS.canada(label)) return false;
    return /-[A-Z]{2}$/i.test(primary) && m(label);
  } catch { return false; }
}

// Salary eligibility is separate from role fit; stale or absent evidence is unknown.
function baseSalaryStatus(fit) {
  return fit && fit.engine_version === 'evidence-v1' && !fit.refresh_pending && !fit.inputs_stale
    ? (fit.comp_status || 'unknown') : 'unknown';
}
function matchesBaseSalary(fit, filter) {
  const status = baseSalaryStatus(fit);
  if (filter === 'eligible') return status !== 'below_floor';
  if (filter === 'confirmed') return status === 'meets_floor';
  if (filter === 'possible') return ['meets_floor', 'potentially_meets_floor'].includes(status);
  if (filter === 'unknown') return status === 'unknown';
  if (filter === 'below') return status === 'below_floor';
  return true;
}
function matchesPostingWindow(job, days, now = Date.now()) {
  if (!days) return true;
  const posted = Date.parse(job.posted_at || '');
  const timestamp = Number.isFinite(posted) ? posted : Date.parse(job.first_seen_at || '');
  return Number.isFinite(timestamp) && timestamp <= now && timestamp >= now - Number(days) * 86400000;
}
function baseSalaryLabel(fit) {
  const status=baseSalaryStatus(fit),check=fit?.salary_check;
  if (status!=='unknown' && check?.bands?.length && check.status===status) {
    const min=Math.min(...check.bands.map(b=>b.min)),max=Math.max(...check.bands.map(b=>b.max));
    const money=n=>'$'+n.toLocaleString('en-US',{maximumFractionDigits:0});
    return `${money(min)}${min===max?'':'?'+money(max)} USD base`;
  }
  if (status==='unknown' && check) {
    if (check.verification==='not_found_in_capture') return 'Pay not found in captured posting';
    if (check.verification==='base_and_variable_combined') return 'Base / variable pay not separated';
    if (check.verification==='ambiguous_salary') return 'Pay details need verification';
  }
  return {meets_floor: 'Base above $250K', potentially_meets_floor: 'Base range reaches $250K',
    below_floor: 'Base maximum below $250K', unknown: 'Base pay unverified'}[baseSalaryStatus(fit)] || 'Base pay unverified';
}

function isRemoteJob(job) {
  if (typeof job?.is_remote === 'boolean') return job.is_remote;
  if (job?.workplace_type) return job.workplace_type.toLowerCase() === 'remote';
  const location = job?.resolved_locations || job?.location || '';
  if (/\b(?:not\s+remote|non[- ]remote|hybrid|on[- ]?site)\b/i.test(location)) return false;
  return /\bremote\b/i.test(location) || job?.source === 'remotive';
}
function remotePriority(job, fit) {
  if (!isRemoteJob(job)) return 0;
  if (!fit?.validated || fit.refresh_pending || fit.inputs_stale) return 1;
  return {strong: 4, medium: 3, review: 1, not: 0}[fit.recommendation] ?? 1;
}
function matchesWorkmode(loc, mode, job = null) {
  const isRemote = isRemoteJob(job || {location: loc});
  if (mode === 'remote') return isRemote;
  if (mode === 'onsite') return !isRemote;
  return true;
}

// ---------- PAT management ----------
function getPAT() { return localStorage.getItem(PAT_KEY) || ''; }
function setStoredPAT(value) { localStorage.setItem(PAT_KEY, value); }
function clearStoredPAT() { localStorage.removeItem(PAT_KEY); }

// ---------- In-flight tailoring tracking ----------
function loadInFlight() {
  try { return JSON.parse(localStorage.getItem(TAILORING_KEY) || '{}'); }
  catch { return {}; }
}
function saveInFlight(state) { localStorage.setItem(TAILORING_KEY, JSON.stringify(state)); }
function markTailoringStarted(jobKey) {
  const s = loadInFlight();
  s[jobKey] = { dispatchedAt: Date.now() };
  saveInFlight(s);
}
function markTailoringFinished(jobKey) {
  const s = loadInFlight();
  delete s[jobKey];
  saveInFlight(s);
}

async function loadData() {
  let calibrationPending=false,providerUnavailable=false;
  try {
    const [jobsResp, metaResp, tailoredResp, fitResp, policyResp, backfillResp] = await Promise.all([
      fetch(`jobs.json?t=${Date.now()}`),
      fetch(`meta.json?t=${Date.now()}`).catch(() => null),
      fetch(`tailored_jobs.json?t=${Date.now()}`).catch(() => null),
      fetch(`fit_scores.json?t=${Date.now()}`).catch(() => null),
      fetch(`fit_policy.json?t=${Date.now()}`).catch(() => null),
      fetch(`fit_backfill.json?t=${Date.now()}`).catch(() => null),
    ]);
    if (!jobsResp.ok) throw new Error(`jobs.json HTTP ${jobsResp.status}`);
    allJobs = await jobsResp.json();
    if (metaResp && metaResp.ok) metaData = await metaResp.json();
    if (tailoredResp && tailoredResp.ok) {
      try { tailoredJobs = await tailoredResp.json(); } catch { tailoredJobs = {}; }
    }
    if (fitResp && fitResp.ok) {
      try { fitScores = await fitResp.json(); } catch { fitScores = {}; }
      for (const fit of Object.values(fitScores)) {
        if (fit.recommendation==='reach') fit.recommendation='medium'; // historical data only
        if (fit.career_fit==='reach') fit.career_fit='medium';
        if (fit.tier==='top_tier') fit.tier='strong';
      }
      if (policyResp && policyResp.ok) {
        const policy = await policyResp.json();
        calibrationPending=policy.calibration_pending===true;providerUnavailable=policy.provider_status==='insufficient_credits';
        if (policy.evidence_required) {
          await Promise.all(allJobs.map(async job=>{
            const verdict=fitScores[jobKey(job)];if(!verdict)return;
            const snapshot={company:job.company??null,description:job.description??null,location:job.location??null,title:job.title??null,updated_at:job.updated_at??null,url:job.url??null};
            const hash=await sha256Hex(JSON.stringify(snapshot));
            applyFitFreshness(verdict, policy, hash);
          }));
        }

      }
    }
    backfillIsActive = false;
    const backfillNotice = $('fit-backfill-status');
    if (backfillNotice) {
      backfillNotice.textContent = '';
      try {
        const progress = backfillResp?.ok ? await backfillResp.json() : null;
        if (progress?.enabled && progress.counts) {
          backfillIsActive = ['running','waiting_for_provider'].includes(progress.status);
          const c = progress.counts;
          const phase = progress.status === 'waiting_for_provider' ? 'Waiting for provider availability.'
            : progress.status === 'completed' ? 'All jobs in the selected assessment period assessed.'
            : progress.status === 'completed_with_issues' ? 'Assessment period processed; unresolved roles still need review.'
            : progress.phase === 'strong_reassessment' ? `Prioritizing ${(progress.strong_refresh_pending || 0)+(progress.strong_refresh_in_progress || 0)} previously Strong roles before new jobs.`
            : progress.phase === 'original_cohort' ? 'Finishing the original cohort.'
            : `Processing 12-hour window ${(progress.current_window ?? 0)+1} of ${progress.window_count || 14}, newest first.`;
          const updated = progress.updated_at ? ` Updated ${new Date(progress.updated_at).toLocaleString()}.` : '';
          backfillNotice.textContent = `Assessments since ${(progress.cutoff || "").slice(0,10)}: ${c.assessed}/${c.total} assessed; ${c.pending} pending; ${c.in_progress} in progress; ${c.unresolved} unresolved. ${phase}${updated}`;
        }
      } catch { /* Progress availability must not hide the jobs. */ }
    }
    const priorStrongCount = allJobs.filter(job=>fitScores[jobKey(job)]?.recommendation==='strong' && fitScores[jobKey(job)].refresh_pending).length;
    const refreshCount = allJobs.filter(job=>!fitScores[jobKey(job)] || fitScores[jobKey(job)].refresh_pending).length;
    const fitNotice = $('fit-status');
    if (fitNotice) fitNotice.textContent = providerUnavailable
      ? 'Updated fit scoring is waiting for Anthropic API credits. Displayed ratings are previous assessments.'
      : calibrationPending ? 'The revised rubric is still being validated. Displayed ratings are previous assessments.'
      : refreshCount
      ? `${allJobs.length-refreshCount} of ${allJobs.length} roles have current assessments; ${refreshCount} await assessment or reassessment. ${priorStrongCount} previously Strong roles remain visible with reassessment labels; they are not current confirmations. Only a published base maximum below $250K is excluded; undisclosed pay remains unverified.`
      : 'Fit ratings use the current criteria. Posted pay is not a confirmed offer; verify salary and benefits before applying.';
    jobsByKey = {...(typeof remoteJobsByKey==='undefined'?{}:remoteJobsByKey),...Object.fromEntries(allJobs.map(j => [jobKey(j), j]))};
    // Backfill: jobs marked applied before snapshots existed get one now,
    // while they're still listed. The real apply date is unknown.
    for (const [key, st] of Object.entries(loadStatuses())) {
      if (isAppliedStatus(st)) recordApplied(key, jobsByKey[key], { estimated: true });
    }
  } catch (e) {
    console.error('load failed', e);
    $('jobs-tbody').innerHTML = `<tr><td colspan="7" class="empty">Could not load jobs.json. The poller may not have run yet.</td></tr>`;
    return;
  }
  render();
  if (typeof window !== 'undefined' && window.EmailAlerts) window.EmailAlerts.load(fitScores);
  syncPrivateHistory();
  if (Object.keys(loadInFlight()).length > 0) startPolling();
}

async function refreshTailoredJobs() {
  try {
    const r = await fetch(`tailored_jobs.json?t=${Date.now()}`);
    if (r.ok) {
      tailoredJobs = await r.json();
      return true;
    }
  } catch (e) {
    console.warn('tailored_jobs.json fetch failed', e);
  }
  return false;
}

function render() {
  globalThis.RemoteProgramJobs?.render?.();
  renderMeta();
  renderMetrics();
  renderTable();
  renderAppliedHistory();
}

function renderMeta() {
  const ts = metaData.polled_at;
  if (ts) {
    $('meta-line').textContent = `last poll · ${relativeTime(ts)} ago · ${metaData.tracked_total || 0} jobs tracked`;
  } else {
    $('meta-line').textContent = '';
  }
  const coverage = [...Object.values(metaData.stats || {}).flatMap(s => s.sources || []), ...(metaData.discovery || [])];
  if ($('coverage-status')) {
    $('coverage-status').innerHTML = coverage.length ? coverage.map(s => `<div>${escapeHtml(s.label || s.query || s.url || s.source)}: <strong>${escapeHtml(s.status)}</strong> (${s.jobs ?? s.leads ?? 0}${s.reported_total != null ? "/" + s.reported_total + " collected" : ""})</div>`).join('') : 'Detailed source coverage becomes available after the next poll.';
  }
  if ($('coverage-status') && metaData.coverage_watchlist) {
    const counts=metaData.coverage_watchlist;
    $('coverage-status').innerHTML += `<div>Observed-listing audit: ${counts.collected || 0} exact postings collected; ${counts.candidate_match_needs_exact_link || 0} possible matches need an exact link; ${counts.discovery_gap || 0} missing; ${counts.retained_source_unverified || 0} retained with source unverified; ${counts.screened_out || 0} screened out. <a href="coverage_audit.json" target="_blank" rel="noopener">View audit</a></div><div>Collection does not mean fit assessment is complete. Internet-wide coverage is unknown.</div>`;
  }
  const unavailable = coverage.filter(s => ['failed', 'partial', 'limit_reached', 'not_configured', 'deferred'].includes(s.status));
  if (unavailable.length) $('meta-line').textContent += ` ? coverage incomplete (${unavailable.length} sources/queries)`;
  const observed=metaData.coverage_watchlist || {};
  const gaps=(observed.discovery_gap || 0)+(observed.screened_out || 0)+(observed.retained_source_unverified || 0);
  if (gaps) $('meta-line').textContent += ` | observed-listing issues: ${gaps} (see Source coverage)`;
  const hot = allJobs.filter(isHot).length;
  $('badge-hot').textContent = `${hot} hot`;
  $('badge-total').textContent = `${allJobs.length} total`;
}

function matchesQuickFilter(j, curStatus) {
  const ts = j.first_seen_at ? new Date(j.first_seen_at).getTime() : 0;
  const now = Date.now();
  switch (quickFilter) {
    case 'new-today':    return ts >= now - 86400 * 1000;
    case 'this-week':    return ts >= now - 7 * 86400 * 1000;
    case 'applied':      return curStatus === 'applied';
    case 'interviewing': return curStatus === 'interviewing';
    case 'hot':          return isHot(j);
    default:             return true;
  }
}

function setQuickFilter(key) {
  // toggle: clicking the active one (or the empty "total") clears it
  quickFilter = (key && key !== quickFilter) ? key : null;
  document.querySelectorAll('.quick').forEach(el => {
    el.classList.toggle('quick-active', !!quickFilter && el.getAttribute('data-quick') === quickFilter);
  });
  renderTable();
}

function bindQuickFilters() {
  document.querySelectorAll('.quick').forEach(el => {
    el.addEventListener('click', () => setQuickFilter(el.getAttribute('data-quick')));
  });
}

function renderMetrics() {
  const statuses = loadStatuses();
  const dayAgo = Date.now() - 86400 * 1000;
  const weekAgo = Date.now() - 7 * 86400 * 1000;

  const newToday = allJobs.filter(j => {
    const ts = j.first_seen_at;
    return ts && new Date(ts).getTime() >= dayAgo;
  }).length;
  const newWeek = allJobs.filter(j => {
    const ts = j.first_seen_at;
    return ts && new Date(ts).getTime() >= weekAgo;
  }).length;
  const applied = Object.values(statuses).filter(s => s === 'applied').length;
  const interviewing = Object.values(statuses).filter(s => s === 'interviewing').length;

  $('m-today').textContent = newToday;
  $('m-week').textContent = newWeek;
  $('m-applied').textContent = applied || historyLoaded ? applied : '—';
  $('m-interviewing').textContent = interviewing || historyLoaded ? interviewing : '—';
}

function getSelectedRoles() {
  return ROLE_CATEGORIES.filter(r => {
    const cb = document.querySelector(`#role-panel input[data-role="${r.id}"]`);
    return cb && cb.checked;
  });
}

function renderTable() {
  const search = ($('role-search-text')?.value || '').toLowerCase().trim();
  const source = $('filter-source').value;
  const status = $('filter-status').value;
  const scoreFilter = $('filter-score').value;
  const fitFilter = $('filter-fit').value;
  const locationFilter = $('filter-location').value;
  const workmodeFilter = $('filter-workmode').value;
  const salaryFilter = $('filter-salary')?.value || '';
  const postingDays = $('filter-posted')?.value || '';
  const statuses = loadStatuses();
  const selectedRoles = getSelectedRoles();

  const sortedJobs = [...allJobs].sort((a, b) => {
    if (locationFilter && locationFilter !== 'us') {
      const priority = remotePriority(b, fitScores[jobKey(b)]) - remotePriority(a, fitScores[jobKey(a)]);
      if (priority) return priority;
    }
    const aDate = a.posted_at || a.first_seen_at || '';
    const bDate = b.posted_at || b.first_seen_at || '';
    return bDate.localeCompare(aDate);  // newest opened first
  });

  let filtered = sortedJobs.filter(j => {
    if (!matchesPostingWindow(j, postingDays)) return false;
    if (!matchesBaseSalary(fitScores[jobKey(j)], salaryFilter)) return false;
    if (source in DISCOVERY_LABELS ? !(j.discovery_sources || []).includes(source) : source && j.source !== source) return false;
    if (scoreFilter === 'hot' && !isHot(j)) return false;
    if (scoreFilter === 'standard' && scoreBucket(j) === 'low') return false;
    if (fitFilter) {
      const rec = (fitScores[jobKey(j)] || {}).recommendation || '';
      if (rec !== fitFilter) return false;
    }
    const curStatus = statuses[jobKey(j)] || 'new';
    if (isIgnoredStatus(curStatus) && status !== 'not-interested') return false;
    if (status && curStatus !== status) return false;
    const viewingApplied = isAppliedStatus(status) || quickFilter === 'applied' || quickFilter === 'interviewing';
    if (hideApplied() && isAppliedStatus(curStatus) && !viewingApplied) return false;
    if (quickFilter && !matchesQuickFilter(j, curStatus)) return false;
    if (locationFilter && !matchesLocation(j.location, locationFilter, j)) return false;
    if (workmodeFilter && !matchesWorkmode(j.location, workmodeFilter, j)) return false;
    const title = (j.title || '').toLowerCase();
    if (!selectedRoles.some(r => r.match ? r.match(j) : r.pattern.test(title))) return false;
    if (search) {
      const blob = `${j.title} ${j.company} ${j.location}`.toLowerCase();
      if (!blob.includes(search)) return false;
    }
    return true;
  });

  const tbody = $('jobs-tbody');
  const previousCount = filtered.filter(j=>fitScores[jobKey(j)]?.recommendation==='strong' && fitScores[jobKey(j)].refresh_pending).length;
  if ($('results-count')) $('results-count').textContent = `${filtered.length} matching roles${postingDays ? ` in the last ${postingDays} days` : ''}.${previousCount ? ` Includes ${previousCount} previously Strong roles awaiting reassessment.` : ''} Dates use employer posting dates; first discovery is used when missing. Salary excludes bonus, equity and benefits.`;
  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty">No jobs match these filters. Select all fit or broaden the base-salary or posting-date filter to see more roles.</td></tr>`;
    return;
  }

  const inFlight = loadInFlight();
  tbody.innerHTML = filtered.map(j => {
    const key = jobKey(j);
    const curStatus = statuses[key] || 'new';
    const meta = [j.resolved_locations || j.location, isRemoteJob(j) && !matchesLocation(j.location, 'us', j) ? 'Remote outside US / geography unverified: confirm permitted work country' : '', j.source, (j.discovery_sources || []).map(s=>DISCOVERY_LABELS[s]).filter(Boolean).map(s=>'via '+s).join(', '), j.open_status === 'unverified_source_failure' ? 'open status unverified: source unavailable' : ''].filter(Boolean).join(' · ');
    return `
      <tr data-key="${escapeAttr(key)}">
        <td class="col-applied"><input type="checkbox" class="applied-cb" title="Mark as applied" ${isAppliedStatus(curStatus) ? 'checked' : ''}></td>
        <td>${fitCellHtml(fitScores[key],key)}<div class="role-meta">${escapeHtml(baseSalaryLabel(fitScores[key]))}</div></td>
        <td>
          <div class="role-title"><a href="${escapeAttr(j.url)}" target="_blank" rel="noopener">${escapeHtml(j.title)}</a></div>
          <div class="role-meta">${escapeHtml(meta)}</div>
        </td>
        <td>${escapeHtml(j.company)}</td>
        <td title="${escapeAttr(postedTooltip(j))}">${relativeTime(j.posted_at || j.first_seen_at)}${j.posted_at ? '' : '<span class="posted-fallback" title="ATS did not report a posting date — showing when our poller first saw this job"> ?</span>'}</td>
        <td>
          <select class="status-select">
            <option value="new" ${curStatus==='new'?'selected':''}>New</option>
            <option value="reviewing" ${curStatus==='reviewing'?'selected':''}>Reviewing</option>
            <option value="applied" ${curStatus==='applied'?'selected':''}>Applied</option>
            <option value="interviewing" ${curStatus==='interviewing'?'selected':''}>Interviewing</option>
            <option value="rejected" ${curStatus==='rejected'?'selected':''}>Rejected</option>
            <option value="not-interested" ${curStatus==='not-interested'?'selected':''}>Ignored</option>
          </select>
          <button type="button" class="btn-ghost-sm ignore-job-btn" aria-label="${isIgnoredStatus(curStatus) ? 'Restore' : 'Ignore'} ${escapeAttr(j.title)}">${isIgnoredStatus(curStatus) ? 'Restore' : 'Ignore'}</button>
        </td>
        <td>${tailorCellHtml(key, tailoredJobs[key], inFlight[key])}</td>
      </tr>
    `;
  }).join('');

  tbody.querySelectorAll('.ignore-job-btn').forEach(button => button.addEventListener('click', () => {
    const key = button.closest('tr').getAttribute('data-key');
    setJobIgnored(key, !isIgnoredStatus(loadStatuses()[key]));
  }));
  tbody.querySelectorAll('.fit-evidence-btn').forEach(button=>button.addEventListener('click',()=>showFitEvidence(button.dataset.jobKey)));
  tbody.querySelectorAll('.status-select').forEach(sel => {
    sel.addEventListener('change', (e) => {
      const row = e.target.closest('tr');
      const key = row.getAttribute('data-key');
      if (isIgnoredStatus(e.target.value)) { setJobIgnored(key, true); return; }
      changeStatus(key, e.target.value);
      renderMetrics();
      renderAppliedHistory();
      renderTable();
    });
  });

  tbody.querySelectorAll('.applied-cb').forEach(cb => {
    cb.addEventListener('change', (e) => {
      const key = e.target.closest('tr').getAttribute('data-key');
      changeStatus(key, e.target.checked ? 'applied' : 'new');
      if (e.target.checked && hideApplied()) toast('Marked applied. It is now in Applied history below.', 'success');
      render();
    });
  });

  tbody.querySelectorAll('.tailor-btn, .retailor-btn').forEach(btn => {
    btn.addEventListener('click', (e) => {
      const row = e.target.closest('tr');
      onTailorClick(row.getAttribute('data-key'));
    });
  });
}

function renderAppliedHistory() {
  const tbody = $('applied-tbody');
  if (!tbody) return;
  const applied = loadApplied();
  const statuses = loadStatuses();
  const period = $('history-range')?.value || '30';
  const now = Date.now();
  const cutoff = now - 30 * 86400 * 1000;
  const rows = Object.entries(applied).filter(([, entry]) => {
    if (period === 'all') return true;
    const timestamp = Date.parse(entry.applied_at || '');
    return Number.isFinite(timestamp) && timestamp >= cutoff && timestamp <= now;
  }).sort((a, b) => (b[1].applied_at || '').localeCompare(a[1].applied_at || ''));
  $('applied-count').textContent = rows.length || historyLoaded ? rows.length : 'not loaded';
  if (!historyLoaded && !Object.keys(applied).length) {
    tbody.innerHTML = '<tr><td colspan="6" class="empty">History has not loaded. Sign in / refresh history to read your private database.</td></tr>';
    return;
  }
  if (rows.length === 0) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty">${period === 'all' ? 'No saved applications yet.' : 'No applications in the last 30 days. Select All history to see older records.'}</td></tr>`;
    return;
  }
  tbody.innerHTML = rows.map(([key, a]) => {
    const st = statuses[key] || 'applied';
    const open = !!jobsByKey[key];
    const date = a.applied_at ? new Date(a.applied_at).toLocaleDateString() : '—';
    const fit = FIT_LABELS[a.fit] ? FIT_LABELS[a.fit].label : '—';
    return `
      <tr data-key="${escapeAttr(key)}">
        <td title="${a.applied_at_estimated ? 'Marked applied before history existed; date is when it was first recorded' : ''}">${date}${a.applied_at_estimated ? ' ≈' : ''}</td>
        <td>
          <div class="role-title">${a.url ? `<a href="${escapeAttr(a.url)}" target="_blank" rel="noopener">${escapeHtml(a.title)}</a>` : escapeHtml(a.title)}</div>
          <div class="role-meta">${escapeHtml([a.location, a.source].filter(Boolean).join(' · '))}</div>
        </td>
        <td>${escapeHtml(a.company)}</td>
        <td>${escapeHtml(fit)}</td>
        <td>
          <select class="status-select applied-status">
            ${['applied', 'interviewing', 'rejected', ...(isIgnoredStatus(st) ? ['not-interested'] : [])].map(v =>
              `<option value="${v}" ${st === v ? 'selected' : ''}>${isIgnoredStatus(v) ? 'Ignored' : v[0].toUpperCase() + v.slice(1)}</option>`).join('')}
          </select>
        </td>
        <td>
          <span class="listing ${open ? 'listing-open' : 'listing-closed'}">${open ? 'Listed' : 'No longer listed'}</span>
          <button class="btn-ghost-sm applied-remove" type="button" title="Remove from history and set back to New">Remove</button>
        </td>
      </tr>`;
  }).join('');

  tbody.querySelectorAll('.applied-status').forEach(sel => {
    sel.addEventListener('change', (e) => {
      changeStatus(e.target.closest('tr').getAttribute('data-key'), e.target.value);
      renderMetrics();
    });
  });
  tbody.querySelectorAll('.applied-remove').forEach(btn => {
    btn.addEventListener('click', (e) => {
      changeStatus(e.target.closest('tr').getAttribute('data-key'), 'new');
      render();
    });
  });
}

const FIT_LABELS = {
  strong: { label: 'Strong', cls: 'fit-strong' },
  review: { label: 'Pending', cls: 'fit-pending' },
  medium: { label: 'Middle', cls: 'fit-medium' },
  not:    { label: 'Pass', cls: 'fit-not' },
};

function fitCellHtml(fit, key) {
  if (!fit || !fit.recommendation) {
    return `<span class="fit-pill fit-pending" title="Not scored yet — the fit workflow runs after each poll">Pending</span>`;
  }
  const meta = FIT_LABELS[fit.recommendation] || FIT_LABELS.medium;
  const pending = !!fit.refresh_pending;
  const reason = escapeAttr((pending ? 'Previous rating: reassessment under the current rubric is pending. ' : '') + (fit.reason || ''));
  const label=pending && fit.recommendation==='strong' ? 'Strong — reassessment pending' : meta.label;
  const why=fit.engine_version==='evidence-v1' && key ? `<button type="button" class="btn-ghost-sm fit-evidence-btn" data-job-key="${escapeAttr(key)}">Why?</button>` : '';
  return `<span class="fit-pill ${meta.cls}" title="${reason}">${label}${pending && fit.recommendation!=='strong' ? ' (previous)' : ''}</span>${why}`;
}

function tailorCellHtml(key, tailored, inflight) {
  if (inflight) {
    return `<span class="tailor-spinner" title="Dispatched ${relativeTime(new Date(inflight.dispatchedAt).toISOString())} ago">⟳ Tailoring…</span>`;
  }
  if (tailored && tailored.run_id) {
    const url = `https://github.com/${REPO_OWNER}/${REPO_NAME}/actions/runs/${escapeAttr(String(tailored.run_id))}#artifacts`;
    const bullets = tailored.bullets_count ?? '?';
    const dropped = tailored.dropped_count ?? 0;
    const meta = dropped > 0 ? `${bullets} bullets · ${dropped} dropped` : `${bullets} bullets`;
    return `
      <div class="tailor-cell">
        <a class="download-link" href="${url}" target="_blank" rel="noopener">↓ Download</a>
        <button class="retailor-btn btn-ghost-sm" type="button">Re-tailor</button>
        <div class="tailor-meta">${escapeHtml(meta)}</div>
      </div>
    `;
  }
  return `<button class="tailor-btn btn-primary-sm" type="button">Tailor →</button>`;
}

// ---------- Dispatch ----------
async function onTailorClick(key) {
  const pat = getPAT();
  if (!pat) {
    openPatModal({ pendingTailor: key });
    return;
  }
  try {
    await dispatchTailor(key, pat);
    markTailoringStarted(key);
    toast(`Tailoring ${key.split(':').slice(1).join(':')} — this takes ~60-90s`, 'info');
    renderTable();
    startPolling();
  } catch (e) {
    console.error('dispatch failed', e);
    if (String(e.message).includes('401') || String(e.message).includes('403')) {
      toast('PAT invalid or missing scope. Click PAT to update.', 'error');
    } else {
      toast(`Tailor dispatch failed: ${e.message}`, 'error');
    }
  }
}

async function dispatchTailor(key, pat) {
  const r = await fetch(`https://api.github.com/repos/${REPO_OWNER}/${REPO_NAME}/dispatches`, {
    method: 'POST',
    headers: {
      'Accept': 'application/vnd.github+json',
      'Authorization': `Bearer ${pat}`,
      'X-GitHub-Api-Version': '2022-11-28',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      event_type: 'tailor_job',
      client_payload: { job_key: key },
    }),
  });
  if (r.status !== 204) {
    const body = await r.text().catch(() => '');
    throw new Error(`HTTP ${r.status} ${body.slice(0, 200)}`);
  }
}

// ---------- Polling ----------
function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(pollTailoringStatus, POLL_INTERVAL_MS);
  pollTailoringStatus();
}
function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}

async function pollTailoringStatus() {
  const inFlight = loadInFlight();
  const keys = Object.keys(inFlight);
  if (keys.length === 0) { stopPolling(); return; }

  // Time-out stale dispatches so the UI doesn't spin forever
  const now = Date.now();
  let dirty = false;
  for (const k of keys) {
    if (now - (inFlight[k].dispatchedAt || 0) > TAILORING_TIMEOUT_MS) {
      markTailoringFinished(k);
      toast(`Tailoring for ${k} timed out — check Actions tab`, 'error');
      dirty = true;
    }
  }
  if (dirty) { renderTable(); }
  if (Object.keys(loadInFlight()).length === 0) { stopPolling(); return; }

  // Refresh server-side state. If our in-flight job has a tailored_at timestamp
  // newer than the dispatch time, the workflow finished.
  const updated = await refreshTailoredJobs();
  if (!updated) return;
  const current = loadInFlight();
  let changed = false;
  for (const k of Object.keys(current)) {
    const entry = tailoredJobs[k];
    if (!entry) continue;
    const tailoredAtMs = Date.parse(entry.tailored_at || '');
    if (tailoredAtMs && tailoredAtMs >= current[k].dispatchedAt) {
      markTailoringFinished(k);
      toast(`Tailored ${k.split(':').slice(1).join(':')} ready to download`, 'success');
      changed = true;
    }
  }
  if (changed) renderTable();
  if (Object.keys(loadInFlight()).length === 0) stopPolling();
}

// ---------- PAT modal ----------
let _patModalContext = {};
function openPatModal(ctx = {}) {
  _patModalContext = ctx;
  $('pat-modal').classList.remove('hidden');
  const existing = getPAT();
  $('pat-input').value = '';
  $('pat-input').placeholder = existing ? '(token already saved — paste a new one to replace)' : 'github_pat_…';
  $('pat-modal-error').classList.add('hidden');
  setTimeout(() => $('pat-input').focus(), 0);
}
function closePatModal() {
  $('pat-modal').classList.add('hidden');
  _patModalContext = {};
}
function savePatFromModal() {
  const val = $('pat-input').value.trim();
  if (!val) {
    showPatError('Paste a token first.');
    return;
  }
  if (!/^(github_pat_|ghp_)/.test(val)) {
    showPatError('Looks invalid — expected to start with github_pat_ or ghp_.');
    return;
  }
  const savedContext = _patModalContext;
  setStoredPAT(val);
  syncPrivateHistory();
  updatePatButtonLabel();
  closePatModal();
  toast('PAT saved', 'success');
  if (savedContext.pendingTailor) {
    onTailorClick(savedContext.pendingTailor);
  }
}
function showPatError(msg) {
  const el = $('pat-modal-error');
  el.textContent = msg;
  el.classList.remove('hidden');
}
function updatePatButtonLabel() {
  $('pat-btn').textContent = getPAT() ? 'PAT ✓' : 'PAT';
}

// ---------- Toast ----------
function toast(msg, kind = 'info') {
  const container = $('toasts');
  if (!container) return;
  const el = document.createElement('div');
  el.className = `toast toast-${kind}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => el.classList.add('toast-fade'), 4500);
  setTimeout(() => el.remove(), 5000);
}

function escapeHtml(s) {
  if (s == null) return '';
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function escapeAttr(s) { return escapeHtml(s); }

function exportStatus() {
  // v2 carries the applied snapshots too: this browser's localStorage is the
  // only copy, so the export is the backup.
  const data = { version: 2, statuses: loadStatuses(), applied: loadApplied() };
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `jobsearch-status-${new Date().toISOString().slice(0,10)}.json`;
  a.click();
  URL.revokeObjectURL(url);
}

function importStatus(file) {
  const reader = new FileReader();
  reader.onload = (e) => {
    try {
      const imported = JSON.parse(e.target.result);
      if (typeof imported !== 'object' || imported === null) throw new Error('not an object');
      // v1 exports were a flat {jobKey: status} map.
      const statuses = imported.version === 2 ? (imported.statuses || {}) : imported;
      const applied = imported.version === 2 ? (imported.applied || {}) : {};
      saveStatuses({ ...loadStatuses(), ...statuses });
      saveApplied({ ...loadApplied(), ...applied });
      for (const key of new Set([...Object.keys(statuses), ...Object.keys(applied)])) recordCloudHistoryChange(key);
      render();
      alert(`Imported ${Object.keys(statuses).length} statuses and ${Object.keys(applied).length} applied records.`);
    } catch (err) {
      alert(`Import failed: ${err.message}`);
    }
  };
  reader.readAsText(file);
}

async function gateCheck() {
  if (!PASSPHRASE_HASH) {
    $('gate').classList.add('hidden');
    $('app').classList.remove('hidden');
    return true;
  }
  const stored = sessionStorage.getItem(PASS_KEY);
  if (stored === PASSPHRASE_HASH) {
    $('gate').classList.add('hidden');
    $('app').classList.remove('hidden');
    return true;
  }
  $('gate').classList.remove('hidden');
  $('app').classList.add('hidden');
  return false;
}

function bindGate() {
  const tryUnlock = async () => {
    const v = $('gate-input').value;
    const h = await sha256Hex(v);
    if (h === PASSPHRASE_HASH) {
      sessionStorage.setItem(PASS_KEY, h);
      $('gate-error').classList.add('hidden');
      $('gate').classList.add('hidden');
      $('app').classList.remove('hidden');
      loadData();
    } else {
      $('gate-error').classList.remove('hidden');
    }
  };
  $('gate-button').addEventListener('click', tryUnlock);
  $('gate-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') tryUnlock(); });
}

function updateRoleTriggerLabel() {
  const total = ROLE_CATEGORIES.length;
  const selected = getSelectedRoles().length;
  const label = selected === 0 ? 'Roles: none' : `Roles: ${selected} of ${total}`;
  $('role-trigger-label').textContent = label;
}

function bindRoleDropdown() {
  const trigger = $('role-trigger');
  const panel = $('role-panel');
  trigger.addEventListener('click', (e) => {
    e.stopPropagation();
    const isHidden = panel.classList.toggle('hidden');
    trigger.setAttribute('aria-expanded', String(!isHidden));
  });
  panel.addEventListener('click', (e) => e.stopPropagation());
  document.addEventListener('click', () => {
    panel.classList.add('hidden');
    trigger.setAttribute('aria-expanded', 'false');
  });
  panel.querySelectorAll('input[data-role]').forEach(cb => {
    cb.addEventListener('change', () => {
      updateRoleTriggerLabel();
      renderTable();
    });
  });
  $('role-search-text').addEventListener('input', renderTable);
  updateRoleTriggerLabel();
}

function bindControls() {
  $('check-missing-posting')?.addEventListener('click', () => {
    const input = $('missing-posting-url').value.trim();
    const normalize = value => {
      try {
        const url = new URL(value);
        if (url.protocol !== 'https:') return '';
        for (const key of [...url.searchParams.keys()]) if (key.startsWith('utm_') || ['source', 'ref', 'referrer'].includes(key)) url.searchParams.delete(key);
        url.hash = ''; return url.href.replace(/\/$/, '');
      } catch { return ''; }
    };
    const url = normalize(input);
    const matches = url && allJobs.filter(j => normalize(j.url) === url);
    $('missing-posting-result').textContent = !url ? 'Enter a valid HTTPS posting URL.' : matches.length ? `Found in this snapshot: ${matches.map(j => j.title).join('; ')}. Clear role, fit, location, source and applied filters to see it.` : 'Not in the published snapshot. Check Source coverage for disabled or failed discovery. The repository command python -m src.explain_missing --url YOUR_URL --learn can inspect and monitor its employer board.';
  });
  ['filter-source', 'filter-status', 'filter-score', 'filter-fit', 'filter-location', 'filter-workmode', 'filter-salary', 'filter-posted'].forEach(id => {
    $(id).addEventListener('input', renderTable);
    $(id).addEventListener('change', renderTable);
  });
  bindRoleDropdown();
  bindQuickFilters();
  try { $('hide-applied').checked = localStorage.getItem(HIDE_APPLIED_KEY) !== 'false'; } catch {}
  $('hide-applied').addEventListener('change', (e) => {
    try { localStorage.setItem(HIDE_APPLIED_KEY, String(e.target.checked)); } catch {}
    renderTable();
  });
  $('export-btn').addEventListener('click', exportStatus);
  $('import-btn').addEventListener('click', () => $('import-file').click());
  $('import-file').addEventListener('change', (e) => {
    if (e.target.files[0]) importStatus(e.target.files[0]);
  });

  // PAT modal
  $('pat-btn').addEventListener('click', () => openPatModal());
  $('pat-save-btn').addEventListener('click', savePatFromModal);
  $('pat-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') savePatFromModal(); });
  $('pat-clear-btn').addEventListener('click', () => {
    clearStoredPAT();
    updatePatButtonLabel();
    toast('PAT cleared from this browser', 'info');
    closePatModal();
  });
  document.querySelectorAll('[data-close-modal]').forEach(el => {
    el.addEventListener('click', closePatModal);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !$('pat-modal').classList.contains('hidden')) closePatModal();
  });
  $('history-sync-btn')?.addEventListener('click', () => getHistorySession() ? syncPrivateHistory() : openHistoryLogin());
  document.querySelectorAll('[data-close-fit-evidence]').forEach(node=>node.addEventListener('click',()=>$('fit-evidence-modal').classList.add('hidden')));
  $('history-login-submit')?.addEventListener('click',loginHistory);
  $('history-password')?.addEventListener('keydown',event=>{if(event.key==='Enter')loginHistory();});
  document.querySelectorAll('[data-close-history]').forEach(node=>node.addEventListener('click',()=>{ pendingJobVisibilityAction = null; $('history-login-modal').classList.add('hidden'); }));
  $('history-range')?.addEventListener('change', renderAppliedHistory);
  updatePatButtonLabel();
}

// Application history is stored in PostgreSQL through a private API.
// Browser storage is only an offline cache and migration source.
const CLOUD_HISTORY_KEY = 'jobsearch.cloudHistory.v1';
let historyLoaded = false;
let historySyncRunning = false;
let historySyncTimer = null;
let historyMutationClock = 0;

function loadCloudHistory() {
  try { return JSON.parse(localStorage.getItem(CLOUD_HISTORY_KEY) || '{}'); }
  catch { return {}; }
}

function mergeHistoryRecords(remote, local) {
  const merged = { ...remote };
  for (const [key, entry] of Object.entries(local)) {
    const current = merged[key];
    if (!current || Number(entry.updated_at || 0) > Number(current.updated_at || 0)
      || (Number(entry.updated_at || 0) === Number(current.updated_at || 0)
        && String(entry.mutation_id || '') > String(current.mutation_id || ''))) merged[key] = entry;
  }
  return merged;
}

function setHistorySyncStatus(message) {
  const node = $('history-sync-status');
  if (node) node.textContent = message;
}

function recordCloudHistoryChange(key) {
  const records = loadCloudHistory();
  const application = loadApplied()[key] || null;
  const status = loadStatuses()[key] || 'new';
  historyMutationClock = Math.max(Date.now(), historyMutationClock + 1, Number(records[key]?.updated_at || 0) + 1);
  records[key] = {
    status, application, updated_at: historyMutationClock,
    mutation_id: crypto.randomUUID(), deleted: status === 'new' && !application,
  };
  localStorage.setItem(CLOUD_HISTORY_KEY, JSON.stringify(records));
  setHistorySyncStatus(getHistorySession() ? 'Saved locally; saving to your database…' : 'Saved locally. Sign in to save this change to your database.');
  scheduleHistorySync();
}

function scheduleHistorySync() {
  clearTimeout(historySyncTimer);
  historySyncTimer = setTimeout(syncPrivateHistory, 600);
}

function seedLegacyHistory(remote) {
  const records = loadCloudHistory();
  const statuses = loadStatuses();
  const applied = loadApplied();
  for (const key of new Set([...Object.keys(statuses), ...Object.keys(applied)])) {
    // A fresh browser's old local copy must not overwrite an existing cloud
    // record or resurrect a removal. Only seed keys absent from both stores.
    if (remote[key] || records[key]) continue;
    records[key] = { status: statuses[key] || 'applied', application: applied[key] || null,
      updated_at: 0, mutation_id: 'legacy-import', deleted: false };
  }
  return records;
}

function applySharedHistory(records) {
  const statuses = loadStatuses();
  const applied = loadApplied();
  for (const [key, entry] of Object.entries(records)) {
    if (entry.deleted) { delete statuses[key]; delete applied[key]; continue; }
    if (entry.status && entry.status !== 'new') statuses[key] = entry.status;
    else delete statuses[key];
    if (entry.application) applied[key] = entry.application;
    else delete applied[key];
  }
  // Direct writes avoid re-enqueuing downloaded changes as new mutations.
  localStorage.setItem(STORAGE_KEY, JSON.stringify(statuses));
  localStorage.setItem(APPLIED_KEY, JSON.stringify(applied));
  localStorage.setItem(CLOUD_HISTORY_KEY, JSON.stringify(records));
}

const HISTORY_API = 'https://jobsearch-history.vercel.app/api/history';
const HISTORY_SESSION_KEY = 'jobsearch.historySession.v1';

function getHistorySession() {
  try {
    const session = JSON.parse(sessionStorage.getItem(HISTORY_SESSION_KEY) || 'null');
    if (session && session.expires_at > Date.now()) return session.token;
    sessionStorage.removeItem(HISTORY_SESSION_KEY);
  } catch {}
  return '';
}

function openHistoryLogin() {
  $('history-login-modal').classList.remove('hidden');
  $('history-password').value = '';
  $('history-login-error').textContent = '';
  $('history-password').focus();
}

async function loginHistory() {
  const button = $('history-login-submit');
  const password = $('history-password').value;
  button.disabled = true;
  $('history-login-error').textContent = '';
  try {
    const response = await fetch(HISTORY_API, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'login',password})});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Could not sign in');
    sessionStorage.setItem(HISTORY_SESSION_KEY,JSON.stringify({token:result.token,expires_at:Date.now()+result.expires_in*1000}));
    $('history-password').value = '';
    $('history-login-modal').classList.add('hidden');
    await syncPrivateHistory();
    if (pendingJobVisibilityAction && getHistorySession()) {
      const action = pendingJobVisibilityAction;
      pendingJobVisibilityAction = null;
      setJobIgnored(action.key, action.ignored);
    }
    if(pendingFitEvidence){const key=pendingFitEvidence;pendingFitEvidence=null;await showFitEvidence(key);}
  } catch (error) {
    $('history-login-error').textContent = error.message;
  } finally {button.disabled = false;}
}

async function syncPrivateHistory() {
  if (historySyncRunning) { scheduleHistorySync(); return; }
  const token = getHistorySession();
  if (!token) { setHistorySyncStatus('Sign in to application history. Records are stored in your private database.'); return; }
  historySyncRunning = true;
  const headers = {Authorization:`Bearer ${token}`,'Content-Type':'application/json'};
  try {
    setHistorySyncStatus('Saving application history…');
    const response = await fetch(HISTORY_API,{headers,cache:'no-store'});
    const document = await response.json();
    if (response.status === 401) {
      sessionStorage.removeItem(HISTORY_SESSION_KEY);
      throw new Error('Your sign-in expired. Sign in again; local changes are retained.');
    }
    if (!response.ok) throw new Error(document.error || 'Could not read application history.');
    if (document.version !== 1 || !document.records || typeof document.records !== 'object') throw new Error('Unsupported history format.');
    const merged = mergeHistoryRecords(document.records,seedLegacyHistory(document.records));
    const pending = Object.fromEntries(Object.entries(merged).filter(([key,entry]) => JSON.stringify(entry)!==JSON.stringify(document.records[key])));
    let written = document.records;
    if (Object.keys(pending).length) {
      const update = await fetch(HISTORY_API,{method:'POST',headers,body:JSON.stringify({records:pending})});
      const saved = await update.json();
      if (!update.ok) throw new Error(saved.error || 'Application history was not saved.');
      written = saved.records;
    }
    const finalRecords = mergeHistoryRecords(written,loadCloudHistory());
    applySharedHistory(finalRecords);
    historyLoaded = true;
    if (JSON.stringify(finalRecords)!==JSON.stringify(written)) {
      setHistorySyncStatus('New changes pending save…');scheduleHistorySync();
    } else setHistorySyncStatus('Saved to your private database. Available on any device after sign-in.');
    render();
  } catch (error) {
    setHistorySyncStatus(`History not saved to database: ${error.message}`);
  } finally {historySyncRunning = false;}
}

let pendingFitEvidence=null;
async function showFitEvidence(key) {
  if(!getHistorySession()){pendingFitEvidence=key;openHistoryLogin();return;}
  $('fit-evidence-modal').classList.remove('hidden');
  const content=$('fit-evidence-content');content.textContent='Loading private assessment…';
  try {
    const fit=fitScores[key] || {};
    const query=new URLSearchParams({action:'assessment',job_key:key,input_hash:fit.input_hash || ''});
    const response=await fetch(`${HISTORY_API}?${query}`,{headers:{Authorization:`Bearer ${getHistorySession()}`},cache:'no-store'});
    const body=await response.json();if(!response.ok)throw new Error(body.error || 'Could not load assessment');
    const data=body.assessment;const facts=Object.fromEntries(data.inventory.map(fact=>[fact.id,fact]));
    content.innerHTML=`<h3>${escapeHtml(data.job.title)}</h3>${data.decisive_reason ? `<p>${escapeHtml(data.decisive_reason)}</p>` : ''}${data.reviewer ? `<p>Independent skill review: ${escapeHtml(data.reviewer)}</p>` : ''}${data.stopped_after_skill_exclusion ? '<p>Stopped after a confirmed skill exclusion; later checks are unnecessary.</p>' : ''}${data.policy_steps?.length ? `<details><summary>Fitment skill checks</summary><ol>${data.policy_steps.map(check=>`<li><strong>Step ${escapeHtml(check.step)}: ${escapeHtml(check.finding)}</strong><p>${escapeHtml(check.explanation)}</p><blockquote>${escapeHtml(check.policy_quote)}</blockquote></li>`).join('')}</ol></details>` : ''}<p>Career fit: ${escapeHtml((FIT_LABELS[data.public.career_fit==='reach'?'medium':data.public.career_fit]||FIT_LABELS.review).label)} · Posted pay: ${escapeHtml(fit.comp_status || data.public.comp_status)} · Location: ${escapeHtml(data.public.location_status)}</p>`+
      (fit.salary_check ? `<p>Salary checked: ${escapeHtml(new Date(fit.salary_check.checked_at).toLocaleString())}. ${escapeHtml(baseSalaryLabel(fit))}. <a href="${escapeAttr(fit.salary_check.source_url)}" target="_blank" rel="noopener">Employer posting</a></p>`+
       (fit.salary_check.bands || []).map(b=>`<blockquote>${escapeHtml(b.quote)}</blockquote>`).join('') : '')+
      data.requirements.map(requirement=>`<details><summary>${escapeHtml(requirement.match)} — ${escapeHtml(requirement.quote)}</summary><p>${escapeHtml(requirement.explanation)}</p><ul>${requirement.evidence_ids.map(id=>{const fact=facts[id];return fact?`<li>${escapeHtml(fact.text)}<br><small>${escapeHtml(fact.company)} · ${escapeHtml(fact.period)} · ${escapeHtml(fact.source)}</small></li>`:'';}).join('')}</ul></details>`).join('')+
      `<p>Validation notes: ${escapeHtml((data.validation_errors || []).join('; ') || 'Requirement citations checked and matches independently reviewed.')}</p>`;
  }catch(error){content.textContent=error.message;}
}

window.addEventListener('focus', () => syncPrivateHistory());
setInterval(() => { if (document.visibilityState === 'visible') syncPrivateHistory(); }, 60000);

(async function init() {
  bindGate();
  bindControls();
  const passed = await gateCheck();
  if (passed) loadData();
})();

// Refresh saved backfill progress and new verdicts while the dashboard is open.
setInterval(() => { if (backfillIsActive && document.visibilityState === 'visible') loadData(); }, 60000);
