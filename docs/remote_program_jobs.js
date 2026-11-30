/* Remote results use verified facts; unassessed roles never become matches. */
(function(root){
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const jobKey=j=>[j.source,j.company,j.id].join(':');
  const safeURL=s=>{try{const u=new URL(s);return u.protocol==='https:'?u.href:'';}catch{return '';}};
  const excludedEmployer=j=>j.source==='amazon_jobs'||/^amazon(?:\.com)?(?:\b|_)/i.test(String(j.company||'').trim())||String(j.company||'').toLowerCase().trim()==='aws'||/^https:\/\/(?:[^/]+\.)?amazon\.jobs(?:\/|$)/i.test(safeURL(j.url));
  const isApplied=(job,statuses={},history={})=>[jobKey(job),...(job.aliases||[])].some(k=>history[k]||['applied','interviewing','rejected'].includes(statuses[k]));
  const unfinished=['assessment_pending','processing','blocked','location_pending','pay_pending','posting_pending'];
  const views={matches:['qualified'],pending:unfinished,blocked:unfinished,unassessed:['unassessed'],excluded:['excluded','closed']};
  function select(report,filters={},statuses={}){
    const now=Date.now();return (report.jobs||[]).filter(j=>{
      if(excludedEmployer(j))return false;
      const r=j.remote||{},aliases=[jobKey(j),...(j.aliases||[])],status=aliases.map(k=>statuses[k]).find(s=>s&&s!=='new')||'new';
      if(!views[filters.view||'matches'].includes(r.status))return false;
      const blocked=r.processing_stage==='blocked'||r.status==='blocked';
      if(filters.view==='pending'&&(blocked||r.processing_stage==='outside_scope'))return false;
      if(filters.view==='blocked'&&!blocked)return false;
      if(filters.status==='ignored'?status!=='not-interested':status==='not-interested')return false;
      if(filters.status&&filters.status!=='ignored'&&status!==filters.status)return false;
      if(filters.fit&&r.fit!==filters.fit)return false;
      if(filters.level&&r.seniority!==filters.level)return false;
      if(filters.source&&j.source!==filters.source&&!r.startup_sources?.includes(filters.source))return false;
      if(filters.stage==='startup_sourced'?!r.startup_sources?.length:filters.stage&&r.company_stage!==filters.stage)return false;
      if(filters.state&&((r.remote?.excluded_states||[]).includes(filters.state)||((r.remote?.allowed_states||[]).length&& !r.remote.allowed_states.includes(filters.state))))return false;
      if(filters.employment&&!String(j.employment_type||'unknown').toLowerCase().includes(filters.employment))return false;
      if(filters.days){
        const posted=Date.parse(j.posted_at),date=Number.isFinite(posted)?posted:Date.parse(j.first_seen_at);
        if(!Number.isFinite(date)||date>now||now-date>Number(filters.days)*86400000)return false;
      }
      if(filters.salary&&r.status==='qualified'&&r.salary?.maximum!=null&&r.salary.maximum<Number(filters.salary))return false;
      if(filters.search&&!`${j.title} ${j.company} ${j.location||''}`.toLowerCase().includes(filters.search.toLowerCase()))return false;
      return true;
    }).sort((a,b)=>Number(b.remote?.remote?.status==='eligible')-Number(a.remote?.remote?.status==='eligible')||(Date.parse(b.posted_at||b.first_seen_at)||0)-(Date.parse(a.posted_at||a.first_seen_at)||0));
  }
  root.RemoteProgramJobs={select,safeURL,isApplied};
  if(typeof document==='undefined')return;
  const $=id=>document.getElementById(id);let report={jobs:[]},page=1,loaded=false,loading=false,error='',pendingAction=null;const size=25;
  function filters(){return Object.fromEntries(['view','fit','level','source','stage','state','employment','days','salary','status','search'].map(n=>[n,$(n==='view'?'remote-view-filter':'remote-'+n)?.value||'']));}
  function statuses(){return typeof loadStatuses==='function'?loadStatuses():{};}
  function statusOf(j){const all=statuses();return [jobKey(j),...(j.aliases||[])].map(k=>all[k]).find(s=>s&&s!=='new')||'new';}
  function setJobStatus(j,value){
    if(typeof getHistorySession==='function'&&!getHistorySession()){pendingAction={j,value};openHistoryLogin();draw();return;}
    const keys=[jobKey(j),...(j.aliases||[])];
    if(value==='not-interested'){for(const k of keys)setJobIgnored(k,true);}
    else {for(const k of keys)changeStatus(k,value);}
    if(typeof render==='function')render();draw();
  }
  function draw(){
    if(!$('remote-tbody'))return;
    if(pendingAction&&typeof getHistorySession==='function'&&getHistorySession()){const action=pendingAction;pendingAction=null;setJobStatus(action.j,action.value);return;}
    const savedStatuses=statuses(),history=typeof loadApplied==='function'?loadApplied():{};
    const f=filters(),rows=select(report,f,savedStatuses),pages=Math.max(1,Math.ceil(rows.length/size));page=Math.min(page,pages);
    $('remote-count').textContent=error||`${rows.length} ${f.view==='pending'?'candidates awaiting assessment or verification':f.view==='unassessed'?'unassessed jobs requiring manual review':f.view==='blocked'?'candidates blocked by missing evidence':f.view==='excluded'?'excluded / closed jobs':'reviewed US roles'} · Page ${page} of ${pages}`;
    $('remote-updated').textContent=report.checked_at?`Collected ${new Date(report.checked_at).toLocaleString()} · Showing the selected posting window (first found when posting date is unavailable). Verified US-remote roles first, then newest within each group · annual base maximum $100K+ or not published.${report.fitment_policy?.source_name?' · Fit rubric: '+report.fitment_policy.source_name:''}`:'Remote collection has not published yet.';
    const c=report.counts||{};
    const anyFit=$('remote-fit').querySelector('option[value=""]');if(anyFit)anyFit.textContent=f.view==='matches'?'Strong + Middle':'Any assessment';
    const p=report.processing;
    $('remote-summary').textContent=`${c.qualified||0} matches · ${p?(p.waiting||0)+(p.processing||0):Object.entries(c).filter(([k])=>views.pending.includes(k)).reduce((n,[,v])=>n+v,0)} queued / processing · ${p?.blocked||0} blocked | ${p?.unassessed||0} unassessed / manual review · ${c.excluded||0} excluded · ${c.closed||0} closed`;
    if($('remote-processing-status')){
      $('remote-processing-status').textContent=p?`${p.status==='complete'?'Processing finished':p.status==='blocked'?'Batch blocked — unresolved evidence':'Refresh incomplete'}: ${p.finished} / ${p.total} jobs finalized · ${p.waiting} waiting · ${p.processing} processing · ${p.blocked} blocked | ${p.unassessed||0} unassessed / manual review`:'Refresh incomplete: batch processing has not published yet.';
      $('remote-progress').value=p?.percent||0;
      const rate=p?.assessment?.completed_per_minute;
      $('remote-processing-detail').textContent=p?`${p.new_arrivals||0} new arrivals outside this fixed batch. ${rate?rate+' assessments/min in the latest worker run. ':''}${p.pause_reason||''} Missing pay or remote-work wording is a note, not a processing hold. Career fit requires a completed review. Unassessed/manual-review cases have no fit verdict and remain accessible in their own view.`:'';
    }
    $('remote-coverage').textContent=(report.coverage?.partial?'Some sources are incomplete. ':'')+(report.coverage?.note||'Coverage is not yet available.');
    $('remote-source-detail').textContent=JSON.stringify({sources:report.coverage?.sources||{},description_checked:report.coverage?.description_checked,description_deferred:report.coverage?.description_deferred,email_unmatched:report.coverage?.email_unmatched,publication_changes:report.publication_changes},null,2);
    $('remote-prev').disabled=page<=1;$('remote-next').disabled=page>=pages;
    $('remote-tbody').innerHTML=rows.slice((page-1)*size,page*size).map(j=>{
      const r=j.remote||{},s=r.salary||{},st=statusOf(j),money=s.maximum!=null?`${s.minimum===s.maximum?'$'+Number(s.maximum).toLocaleString():'$'+Number(s.minimum).toLocaleString()+' – $'+Number(s.maximum).toLocaleString()} USD base`:'Pay not published in captured posting';
      const url=safeURL(j.url),date=j.posted_at||j.first_seen_at;
      const annualized=(s.bands||[]).some(b=>b.annualized)?'<div class="role-meta">Annualized from stated paid hours</div>':'';
      return `<tr data-key="${esc(jobKey(j))}"><td class="remote-applied-cell"><input type="checkbox" class="remote-applied" aria-label="Applied to ${esc(j.title)} at ${esc(j.company)}" title="Saved application flag; sign in to sync across devices" ${isApplied(j,savedStatuses,history)?'checked':''}></td><td><a href="${esc(url)}" target="_blank" rel="noopener">${esc(j.title)}</a><div class="role-meta">${esc(j.source)}${r.startup_sources?.length?' · startup discovery: '+esc(r.startup_sources.join(', ')):''}</div></td><td class="remote-company">${esc(j.company)}<div class="role-meta">Stage: ${esc(r.company_stage||'unknown')}</div></td><td>${esc(r.remote?.status==='eligible'?'Verified US remote':r.remote?.status==='pending'?'Remote work not confirmed':r.remote?.label)}<div class="role-meta">${esc(j.resolved_locations||j.location||'')}</div><div class="role-meta">${esc((r.remote?.restrictions||[]).join(' · '))}</div></td><td>${esc(money)}${annualized}<details><summary>Pay evidence</summary>${(s.bands||[]).map(b=>`<p>${esc(b.quote)}</p>`).join('')||'No verified annual USD base band.'}</details></td><td><span class="badge ${r.fit==='strong'?'badge-success':'badge-neutral'}">${esc(r.status==='unassessed'?'Not assessed':r.fit||'pending')}</span><div class="role-meta">${esc(r.status==='qualified'?'Assessment complete':r.status.replaceAll('_',' '))}</div>${(r.notes||[]).map(note=>`<div class="remote-note">${esc(note)}</div>`).join('')}<details><summary>Why?</summary><p>${esc((r.reasons||[]).join(' '))}</p><p>${esc(r.fit_reason||'No current completed fit assessment.')}</p></details></td><td class="remote-date">${esc(date?new Date(date).toLocaleDateString():'Unknown')}<div class="role-meta">${j.posted_at?'Posted':'First found'}</div></td><td><select class="remote-status" aria-label="Application status for ${esc(j.title)}">${[['new','New'],['reviewing','Reviewing'],['applied','Applied'],['interviewing','Interviewing'],['rejected','Rejected']].map(([v,label])=>`<option value="${v}" ${st===v?'selected':''}>${label}</option>`).join('')}</select><button class="remote-ignore btn-ghost-sm" type="button">${st==='not-interested'?'Restore':'Ignore'}</button></td></tr>`;
    }).join('')||`<tr><td colspan="8" class="empty">${esc(loading?'Loading remote jobs…':f.view==='matches'?'No verified matches under these filters. Check Pending verification for candidates still being processed.':'No jobs in this view under these filters.')}</td></tr>`;
    const byKey=Object.fromEntries(report.jobs.map(j=>[jobKey(j),j]));
    document.querySelectorAll('#remote-tbody .remote-applied').forEach(el=>el.addEventListener('change',()=>setJobStatus(byKey[el.closest('tr').dataset.key],el.checked?'applied':'new')));
    document.querySelectorAll('#remote-tbody .remote-status').forEach(el=>el.addEventListener('change',()=>setJobStatus(byKey[el.closest('tr').dataset.key],el.value)));
    document.querySelectorAll('#remote-tbody .remote-ignore').forEach(el=>el.addEventListener('click',()=>{const j=byKey[el.closest('tr').dataset.key];if(statusOf(j)==='not-interested'){for(const k of [jobKey(j),...(j.aliases||[])])setJobIgnored(k,false);draw();}else setJobStatus(j,'not-interested');}));
  }
  async function load(){
    if(loading)return;loading=true;error='';draw();
    try{let response=await fetch('remote_jobs_view.json',{cache:'no-cache'});if(response.status===404)response=await fetch('remote_jobs.json',{cache:'no-cache'});if(!response.ok)throw Error('Remote data HTTP '+response.status);report=await response.json();loaded=true;
      if(typeof registerRemoteJobs==='function')registerRemoteJobs(report.jobs);
      const options=[...new Set(report.jobs.flatMap(j=>[j.source,...(j.remote?.startup_sources||[])]))].sort(),previous=$('remote-source').value;
      $('remote-source').innerHTML='<option value="">All sources</option>'+options.map(x=>`<option value="${esc(x)}">${esc(x)}</option>`).join('');$('remote-source').value=previous;
    }catch(e){error='Could not load remote jobs. Retry Refresh results; other dashboard views remain available.';}
    finally{loading=false;draw();}
  }
  root.RemoteProgramJobs.render=draw;
  document.querySelectorAll('[data-close-history]').forEach(el=>el.addEventListener('click',()=>{pendingAction=null;}));
  for(const n of ['view','fit','level','source','stage','state','employment','days','salary','status','search'])$(n==='view'?'remote-view-filter':'remote-'+n)?.addEventListener(n==='search'?'input':'change',()=>{page=1;draw();});
  $('remote-refresh')?.addEventListener('click',load);$('remote-prev')?.addEventListener('click',()=>{page--;draw();});$('remote-next')?.addEventListener('click',()=>{page++;draw();});
  document.addEventListener('dashboard-view-changed',e=>{if(e.detail==='remote'){if(!loaded)load();else draw();}});
  setInterval(()=>{if(!document.hidden&&!$('remote-view').classList.contains('hidden'))load();},60000);
})(globalThis);
