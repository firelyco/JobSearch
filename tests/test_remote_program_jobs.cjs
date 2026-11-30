const fs=require('fs'),vm=require('vm'),assert=require('assert');
const ctx={URL,Date,Set};vm.createContext(ctx);vm.runInContext(fs.readFileSync('docs/remote_program_jobs.js','utf8'),ctx);const r=ctx.RemoteProgramJobs;
const job=(id,extra={})=>({source:'ashby',company:'Startup',id,title:'Program Manager',url:'https://jobs.ashbyhq.com/startup/'+id,first_seen_at:'2026-11-29T00:00:00Z',remote:{status:'qualified',fit:'strong',company_stage:'unknown',startup_sources:['yc'],seniority:'individual_contributor',salary:{maximum:120000},remote:{excluded_states:['CA'],allowed_states:[]}},...extra});
const a=job('1'),pending=job('2',{remote:{status:'pay_pending',fit:'pending',startup_sources:[]}}),pass=job('3',{remote:{status:'excluded',fit:'pass'}}),report={jobs:[a,pending,pass]};
assert.equal(r.select(report).length,1);assert.equal(r.select(report,{view:'pending'}).length,1);assert.equal(r.select(report,{view:'excluded'}).length,1);
assert.equal(r.select(report,{stage:'startup_sourced'}).length,1);assert.equal(r.select(report,{stage:'startup'}).length,0);assert.equal(r.select(report,{state:'CA'}).length,0);assert.equal(r.select(report,{state:'MA'}).length,1);
assert.equal(r.select(report,{}, {'ashby:Startup:1':'not-interested'}).length,0);
assert.equal(r.select(report,{status:'ignored'}, {'ashby:Startup:1':'not-interested'}).length,1);
assert.equal(r.select({jobs:[{...a,aliases:['web:Startup:same']}]},{},{'web:Startup:same':'not-interested'}).length,0);
assert.equal(r.select(report,{salary:150000}).length,0);assert.equal(r.safeURL('javascript:alert(1)'),'');assert.equal(r.safeURL('https://example.com/job'),'https://example.com/job');
const html=fs.readFileSync('docs/index.html','utf8');assert(html.includes('id="remote-tab"'));assert(html.includes('value="100000"'));assert(html.includes('<option value="2" selected>Last 48 hours</option>'));
const dateOptions=html.match(/id="remote-days"[^>]*>(.*?)<\/select>/s)[1];
assert.deepEqual([...dateOptions.matchAll(/value="([^"]*)"/g)].map(m=>m[1]),['2','14','30']);assert(html.includes('id="remote-next"'));assert(html.includes('id="remote-prev"'));
assert.equal(r.select({jobs:Array.from({length:63},(_,i)=>job(String(i)))}).length,63);
const blocked=job('blocked',{remote:{status:'pay_pending',processing_stage:'blocked',fit:'pending'}});
assert.equal(r.select({jobs:[blocked,pending]},{view:'pending'}).length,1);
assert.equal(r.select({jobs:[blocked,pending]},{view:'blocked'}).length,1);
assert(html.includes('id="remote-progress"'));assert(html.includes('value="blocked"'));
const noPay=job('no-pay',{remote:{status:'qualified',fit:'strong',salary:{maximum:null},notes:['Pay not published in captured posting']}});
assert.equal(r.select({jobs:[noPay]},{salary:100000}).length,1);
assert(fs.readFileSync('docs/remote_program_jobs.js','utf8').includes('Remote work not confirmed'));
const verified=job('verified',{posted_at:'2026-10-01T00:00:00Z',remote:{...a.remote,remote:{status:'eligible'},salary:{maximum:null}}});
const unconfirmed=job('unconfirmed',{posted_at:'2026-11-29T00:00:00Z',remote:{...a.remote,remote:{status:'pending'}}});
const verifiedNew=job('verified-new',{posted_at:'2026-11-28T00:00:00Z',remote:verified.remote});
assert.equal(r.select({jobs:[unconfirmed,verified,verifiedNew]}).map(j=>j.id).join(','),'verified-new,verified,unconfirmed');
assert(r.isApplied(a,{'ashby:Startup:1':'applied'}));
assert(r.isApplied(a,{'ashby:Startup:1':'interviewing'}));
assert(r.isApplied(a,{'ashby:Startup:1':'rejected'}));
assert(!r.isApplied(a,{'ashby:Startup:1':'reviewing'}));
assert(r.isApplied({...a,aliases:['other:key']},{'other:key':'applied'}));
assert(r.isApplied(a,{}, {'ashby:Startup:1':{applied_at:'2026-11-29'}}));
assert(html.includes('<th>Applied</th><th>Role</th><th>Company</th>'));
for(const extra of [{company:'amazon'},{company:'Amazon.com Services LLC'},{company:'Amazon Web Services'},{company:'AWS'},{source:'amazon_jobs'},{url:'https://www.amazon.jobs/en/jobs/123'}]){
  const amazon=job('amazon',extra);
  assert.equal(r.select({jobs:[amazon,a]}).length,1);
  assert.equal(r.select({jobs:[{...amazon,remote:{status:'excluded'}}]},{view:'excluded'}).length,0);
}
console.log('Remote lane: salary boundary, views, startup provenance, state restrictions, cross-source ignore, URL safety and full result accessibility passed.');

const unavailable=job("unassessed",{remote:{status:"unassessed",processing_stage:"unassessed",fit:"pending"}});
assert.equal(r.select({jobs:[unavailable]},{view:"matches"}).length,0);
assert.equal(r.select({jobs:[unavailable]},{view:"unassessed"}).length,1);
assert.equal(r.select({jobs:[unavailable]},{view:"pending"}).length,0);

if(fs.existsSync('docs/remote_jobs_view.json')){
 const full=JSON.parse(fs.readFileSync('docs/remote_jobs.json','utf8')),view=JSON.parse(fs.readFileSync('docs/remote_jobs_view.json','utf8'));
 const keys=rows=>rows.map(j=>[j.source,j.company,j.id].join(':'));
 const filters=[{},...['pending','blocked','unassessed','excluded'].map(view=>({view})),{fit:'strong'},{fit:'middle'},
   {salary:150000},{state:'MA'},{level:'senior'},{stage:'startup_sourced'},{source:'ashby'},{search:'program'},{days:'7'}];
 for(const f of filters)assert.deepEqual(keys(r.select(view,f)),keys(r.select(full,f)),JSON.stringify(f));
 console.log('Compact browser view preserves every tested live-snapshot filter and result order.');
}

// Fixed clock: date windows are exact rolling durations, independent of timezone/DST.
const clock=Date.parse('2026-11-30T12:00:00Z');
class FixedDate extends Date { static now(){ return clock; } }
const dateCtx={URL,Date:FixedDate,Set};vm.createContext(dateCtx);
vm.runInContext(fs.readFileSync('docs/remote_program_jobs.js','utf8'),dateCtx);
const dated=(id,age,extra={})=>job(id,{posted_at:new Date(clock-age).toISOString(),...extra});
const day=86400000;
const dates={jobs:[dated('recent',day),dated('48h-boundary',2*day),dated('over48h',2*day+1),dated('2week-boundary',14*day),dated('over2week',14*day+1),dated('month-boundary',30*day),dated('old',30*day+1),dated('future',-day),job('missing',{first_seen_at:null}),job('fallback',{posted_at:'invalid',first_seen_at:new Date(clock-day).toISOString()}),dated('old-post-new-discovery',40*day,{first_seen_at:new Date(clock-day).toISOString()})]};
const selected=days=>Array.from(dateCtx.RemoteProgramJobs.select(dates,{days:String(days)}),j=>j.id).sort();
assert.deepEqual(selected(2),['48h-boundary','fallback','recent'].sort());
assert.deepEqual(selected(14),['recent','48h-boundary','over48h','2week-boundary','fallback'].sort());
assert.deepEqual(selected(30),['recent','48h-boundary','over48h','2week-boundary','over2week','month-boundary','fallback'].sort());
console.log('Remote date windows: default/options, exact boundaries, old/future/missing dates and discovery fallback passed.');
