/* Shared navigation prevents one view leaving another panel visible. */
(function(root){
  const names=['jobs','remote','metrics'];
  function show(name){
    if(!names.includes(name))return;
    for(const n of names){
      const button=document.getElementById(n+'-tab');const panel=document.getElementById(n==='metrics'?'metrics-view-panel':n+'-view');
      if(button){button.setAttribute('aria-selected',String(n===name));button.tabIndex=n===name?0:-1;}
      if(panel)panel.classList.toggle('hidden',n!==name);
    }
    document.dispatchEvent(new CustomEvent('dashboard-view-changed',{detail:name}));
  }
  root.JobSearchViews={show};
  for(const n of names)document.getElementById(n+'-tab')?.addEventListener('click',()=>show(n));
  document.querySelector('.dashboard-tabs')?.addEventListener('keydown',event=>{
    if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
    event.preventDefault();let index=names.findIndex(n=>document.getElementById(n+'-tab')?.getAttribute('aria-selected')==='true');
    index=event.key==='Home'?0:event.key==='End'?names.length-1:(index+(event.key==='ArrowRight'?1:-1)+names.length)%names.length;
    show(names[index]);document.getElementById(names[index]+'-tab').focus();
  });
})(globalThis);
