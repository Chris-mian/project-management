"""Plans to approve on Home: each lead plan still in draft, with what it asks of Chris."""

from __future__ import annotations

from .page_part import PagePart

_STYLE = """
.lplan .meta{color:var(--muted);font-size:12px}
.lplan code{font:11.5px var(--mono);color:var(--muted);overflow-wrap:anywhere}
.lplan pre{margin:6px 0;padding:8px 10px;background:var(--sunk);border-radius:6px;
  font:12px/1.5 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;max-height:420px;overflow:auto}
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
loadLeadPlans();

// The whole plan, as it is approved: its digest goes with the approval, so a plan that changed
// since it was shown is refused and shown again.
// What Review opened is kept as it was: a plan rewritten meanwhile closes the review rather
// than swapping its text under the Approve button.
const leadPlanOpen=new Map();
function leadPlanReview(p,shown){
  const box=el('div');
  if(shown.digest!==p.digest){
    leadPlanOpen.delete(p.path);
    box.append(el('p','err','This plan changed since you opened it. Review it again.'));
    return box;
  }
  const approve=el('button','main','Approve and hand out');approve.type='button';
  approve.addEventListener('click',async()=>{
    approve.disabled=true;
    const ok=await taskAct('/api/lead/approve',
      {project:p.project,milestone:p.milestone,digest:shown.digest});
    if(!ok)approve.disabled=false;
    leadPlanOpen.delete(p.path);loadLeadPlans();
  });
  box.append(el('pre',null,shown.body),approve);
  return box;
}

function leadPlanItem(p){
  const item=el('div','hitem lplan');
  const line=el('div','htitle');
  line.append(el('span','meta',p.project+' · '+p.milestone),el('b',null,p.title));
  const asks=p.status==='approved'?'approved · '+p.handed_out+' of '+p.tasks+' tasks handed out':
    p.tasks+' tasks · '+p.decisions+' need your decision';
  item.append(line,el('span','meta',p.problem||asks),el('code',null,p.path));
  if(p.waits_for_approval&&p.digest){
    const shown=leadPlanOpen.get(p.path);
    const toggle=el('button','link',shown?'Hide plan':'Review');toggle.type='button';
    toggle.addEventListener('click',()=>{
      shown?leadPlanOpen.delete(p.path):leadPlanOpen.set(p.path,{body:p.body,digest:p.digest});
      renderHome()});
    item.append(toggle);
    if(shown)item.append(leadPlanReview(p,shown));
  }
  return item;
}

function homeLeadPlans(){
  const shown=leadPlans.filter(p=>p.waits_for_approval||p.problem||p.status==='approved');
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
