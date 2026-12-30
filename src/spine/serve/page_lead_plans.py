"""Plans to approve on Home: each lead plan still in draft, with what it asks of Chris."""

from __future__ import annotations

from .page_part import PagePart

_STYLE = """
.lplan .meta{color:var(--muted);font-size:12px}
.lplan code{font:11.5px var(--mono);color:var(--muted);overflow-wrap:anywhere}
"""

_SCRIPT = """
// ---- Home: lead plans waiting for approval --------------------------------------------------
let leadPlans=[],leadPlansError='',leadPlansLoad=0;
async function loadLeadPlans(){
  const load=++leadPlansLoad;
  try{
    const j=await readJson('/api/lead/plans');
    if(load!==leadPlansLoad)return;
    leadPlans=j.plans||[];leadPlansError=j.error||'';
  }catch(e){if(load===leadPlansLoad){leadPlans=[];leadPlansError='Could not read the plans: '+e}}
  if(load===leadPlansLoad&&shownView==='home'&&typeof renderHome==='function')renderHome();
}
pageHooks.reload.push(loadLeadPlans);
document.getElementById('taskform').addEventListener('submit',()=>loadLeadPlans());
loadLeadPlans();

function leadPlanItem(p){
  const item=el('div','hitem lplan');
  const line=el('div','htitle');
  line.append(el('span','meta',p.project+' · '+p.milestone),el('b',null,p.title));
  const asks=p.tasks+' tasks · '+p.decisions+' need your decision';
  item.append(line,el('span','meta',p.problem||asks),el('code',null,p.path));
  return item;
}

function homeLeadPlans(){
  const shown=leadPlans.filter(p=>p.waits_for_approval||p.problem);
  if(!shown.length&&!leadPlansError)return null;
  const ready=shown.filter(p=>p.waits_for_approval).length;
  const box=el('section','hsec');
  const head=el('h2',null,'Plans to approve');head.append(el('span','meta',String(ready)));
  box.append(head);
  if(leadPlansError)box.append(el('p','err',leadPlansError));
  box.append(...shown.map(leadPlanItem));
  return box;
}
if(typeof homeTop!=='undefined')homeTop.push(homeLeadPlans);
"""

LEAD_PLANS = PagePart(name="lead-plans", style=_STYLE, script=_SCRIPT)
