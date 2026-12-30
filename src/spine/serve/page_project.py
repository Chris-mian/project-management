"""The project page: one project's milestones, with its tasks under each."""

from __future__ import annotations

from .page_part import PagePart

_STYLE = """
.chip.ms{background:var(--sunk);color:var(--muted)}
/* Every row on a project page has the same area and project, so the title gets their room. */
#view-project .row{grid-template-columns:84px 44px minmax(0,1fr) auto auto 112px 130px
  minmax(72px,auto)}
#view-project .row>.chip,#view-project .row .pcell>.chip{display:none}
.backlink{background:none;border:0;color:var(--muted);padding:0;font-size:12.5px;cursor:pointer}
.backlink:hover{color:var(--accent);opacity:1}
.phead{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:12.5px;color:var(--muted);
  margin-top:8px}
.phead .prog{flex:0 0 160px;margin:0}
.ptrack{display:flex;gap:6px;margin:16px 0 2px}
.pstep{flex:1;min-width:0;border:1px solid var(--rule);border-radius:8px;padding:8px 10px;
  background:var(--surface);cursor:pointer;text-align:left;color:inherit}
.pstep:hover{border-color:var(--accent);opacity:1}
.pstep.cur{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}
.pstep .k{display:block;font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--faint)}
.pstep .n{display:block;font-weight:600;font-size:13px;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.pstep .prog{margin:6px 0 4px}
.pstep .d{display:block;font-size:12px;color:var(--muted);white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.pstep .due{display:block;text-align:left}
.pnote{margin:14px 0 0;font-size:12.5px;color:var(--muted);border-left:3px solid var(--rule);
  padding:6px 10px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.pnote.warn{border-left-color:var(--warn)}
.pnote button{padding:3px 10px;font-size:12px}
.pitems{font-size:12.5px;color:var(--muted);margin:2px 0 0 12px}
.pitems>summary{cursor:pointer}
.pitems ul{margin:4px 0 0;padding-left:18px}
.gh .cur{color:var(--accent);font-weight:600;font-size:11.5px}
.mpick{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:12.5px;color:var(--muted);
  margin-top:10px}
"""

_VIEW = """
  <section class="view" id="view-project" hidden>
    <div class="top">
      <button type="button" class="backlink" id="project-back">&larr; Projects</button>
      <div class="title"><h1 id="project-title">Project</h1>
        <span class="sub" id="project-sub"></span></div>
      <div class="phead" id="project-head"></div>
    </div>
    <div class="content" id="project-body"></div>
  </section>
"""

_SCRIPT = """
// ---- the project page: milestones in plan order, each with its tasks -----------------------
const PROJECT_KEY='spine.project';
// What the milestone picker sends: keep the task out of every milestone, or let its ticket place it.
const NO_MILESTONE='none',BY_TICKET='auto';
let projectPage=null,projectSlug=null,taskMilestones={},projectLoad=0;
try{projectSlug=localStorage.getItem(PROJECT_KEY)}catch(e){}

// Only while the project page is the one shown: elsewhere its rows may be older than the board's.
const projectRows=()=>shownView==='project'&&projectPage?
  [...projectPage.milestones.flatMap(m=>m.tasks),...projectPage.unplaced]:[];
pageHooks.rows.push(projectRows);
pageHooks.chips.push(t=>{
  const placed=taskMilestones[t.id];if(!placed)return null;
  const chip=el('span','chip ms',placed.key);
  chip.title=placed.title+(placed.how==='ticket'?' · placed by its ticket':'');
  return chip;
});
pageHooks.redraw.push(()=>{if(shownView==='project')renderProjectPage()});
pageHooks.reload.push(()=>Promise.all([
  shownView==='project'?loadProjectPage():null,loadTaskMilestones()]));
pageHooks.panel.push(t=>shownView==='project'&&projectPage&&t.goal===projectPage.slug&&
  projectPage.milestones.length?milestonePicker(t):null);

// Only the latest answer is applied, so an older one cannot put back a milestone just changed.
let taskMilestonesLoad=0;
async function loadTaskMilestones(){
  const load=++taskMilestonesLoad;
  try{
    const j=await fetch('/api/task-milestones').then(r=>r.json());
    if(load!==taskMilestonesLoad)return;
    taskMilestones=j.task_milestones||{};
    if(shownView==='tasks')renderTasks();
  }catch(e){}
}

// The page of another project is cleared at once: its buttons must not act on this one.
// Opening the project already shown only reloads it in place, as every other loader does.
function openProject(slug){
  if(slug!==projectSlug||!projectPage)showProjectLoading(slug);
  projectSlug=slug;try{localStorage.setItem(PROJECT_KEY,slug)}catch(e){}
  showView('project');loadProjectPage();
}
function showProjectLoading(slug){
  projectPage=null;
  document.getElementById('project-title').textContent=slug;
  document.getElementById('project-sub').textContent='loading';
  swapIn(document.getElementById('project-head'),[]);
  swapIn(document.getElementById('project-body'),[]);
}
// Capture, so a project name inside a task row opens the project and not the task.
document.addEventListener('click',ev=>{
  const named=ev.target.closest('[data-project]');
  if(!named)return;
  ev.stopPropagation();openProject(named.dataset.project);
},true);
document.getElementById('project-back').addEventListener('click',()=>showView('projects'));

// An answer for a project that is no longer the one open, or that a later load overtook, is
// dropped: it would put one project's page under another's name.
async function loadProjectPage(){
  if(!projectSlug)return;
  const slug=projectSlug,load=++projectLoad;
  const isCurrent=()=>load===projectLoad&&slug===projectSlug;
  const host=document.getElementById('project-body');
  try{
    const j=await fetch('/api/project?slug='+encodeURIComponent(slug)).then(r=>r.json());
    if(!isCurrent())return;
    if(j.error){projectFailed(host,j.error);return}
    projectPage=j;renderProjectPage();
    if(selectedTask)renderTaskPanel();
  }catch(e){if(isCurrent())projectFailed(host,'Could not reach the server: '+e.message)}
}

// A failed reload drops the old rows, so the task panel cannot show a state the board has left.
// The panel reads those rows only on the project page, so elsewhere it is left alone.
function projectFailed(host,message){
  projectPage=null;swapIn(host,el('p','err',message));
  if(selectedTask&&shownView==='project')renderTaskPanel();
}

// `slug` is the project the button was drawn for, not whichever one is open when it is clicked.
async function pinPlanDoc(slug,planDoc){
  try{
    const j=await postForm('/api/project/plan-doc',{slug:slug,plan_doc:planDoc})
      .then(r=>r.json());
    if(j.error){alert(j.error);return}
    await keepingScroll(()=>Promise.all([loadProjectPage(),loadTaskMilestones(),loadProjects()]));
  }catch(e){alert(e.message)}
}

function progressBar(done,total){
  const bar=el('div','prog'),fill=el('i');
  fill.style.width=(total?Math.round(100*done/total):0)+'%';bar.append(fill);return bar;
}

function milestoneDate(m){
  if(m.target_date){const [text,tone]=dueLabel(m.target_date);
    return el('span','due '+tone,shortDate(m.target_date)+' ('+text.replace('due ','')+')')}
  return el('span','due none',m.target?'target '+m.target:'no target date');
}

function projectHeadLine(p){
  const total=p.open+p.done;
  const nodes=[progressBar(p.done,total),el('span',null,p.done+' of '+total+' tasks done'),
    areaChip(p.area)];
  if(p.priority)nodes.push(priorityCell(p.priority));
  if(p.target){const [text,tone]=dueLabel(p.target);
    nodes.push(el('span','due '+tone,'target '+shortDate(p.target)+' ('+text.replace('due ','')+')'))}
  if(p.waiting_on_you)nodes.push(el('span','needs',p.waiting_on_you+' waiting on you'));
  if(p.linear_project)nodes.push(el('span','chip lin','◆ '+p.linear_project));
  return nodes;
}

// Where the milestones come from, and a way to fix that when it is unset or wrong.
function planSourceNotes(p){
  const notes=(p.problems||[]).map(text=>{
    const note=el('div','pnote warn');note.append(el('span',null,text));return note});
  const others=(p.candidates||[]).filter(c=>c.plan_doc!==p.plan_doc);
  if(p.plan_doc&&!others.length&&!notes.length)return notes;
  const note=el('div','pnote');
  if(p.plan_doc)note.append(el('span',null,'Milestones are read from '+p.plan_doc+'.'));
  else if(p.milestones.length)note.append(el('span',null,
    'Milestones are read from the document with the most finished work, which can change.'));
  others.forEach(c=>{
    const use=taskButton('Use '+c.plan_doc+' ('+c.milestones+' milestones)',
      ()=>pinPlanDoc(p.slug,c.plan_doc));
    note.append(use)});
  if(!note.childNodes.length)return notes;
  return [...notes,note];
}

// The title without the key it starts with, which the step already shows above it.
const milestoneName=m=>m.title.split('—').slice(1).join('—').trim()||m.title;
// Tasks are the one measure of a milestone; the plan's open items are listed, not counted.
function milestoneCounts(m){
  return m.total?m.done+' of '+m.total+' tasks done':'no tasks filed';
}

function milestoneTrack(p){
  const track=el('div','ptrack');
  p.milestones.forEach(m=>{
    const step=el('button','pstep'+(m.is_current?' cur':''));step.type='button';
    step.append(el('span','k',m.key),el('span','n',milestoneName(m)),
      progressBar(m.done,m.total),el('span','d',milestoneCounts(m)),milestoneDate(m));
    step.addEventListener('click',()=>{
      const section=document.getElementById('ms-'+m.key);
      if(section)section.scrollIntoView({behavior:'smooth',block:'start'})});
    track.append(step)});
  return track;
}

function openPlanItems(m){
  if(!(m.open_items||[]).length)return null;
  const fold=document.createElement('details');fold.className='pitems';
  const summary=document.createElement('summary');
  summary.textContent=m.open_items.length+' open in the plan with no task';
  const list=document.createElement('ul');
  m.open_items.forEach(item=>list.append(el('li',null,item.title)));
  fold.append(summary,list);return fold;
}

function milestoneSection(m){
  const head=groupHead(m.title,milestoneCounts(m));
  if(m.is_current)head.append(el('span','cur','current'));
  head.append(milestoneDate(m));
  const box=groupBox(head,m.tasks);box.id='ms-'+m.key;
  if(!m.tasks.length)box.append(el('div','quiet','No task is filed under this milestone.'));
  const items=openPlanItems(m);if(items)box.append(items);
  return box;
}

function unplacedSection(p){
  if(!p.unplaced.length)return null;
  const done=p.unplaced.filter(t=>t.step==='done').length;
  const head=groupHead('Not under a milestone',done+' of '+p.unplaced.length+' done');
  const box=groupBox(head,p.unplaced);
  if(p.milestones.length)box.insertBefore(
    el('div','quiet','Open a task to file it under a milestone.'),box.children[1]||null);
  return box;
}

function milestonePicker(t){
  const placed=(projectPage.placements||{})[t.id]||{};
  const line=el('div','mpick');
  const pick=document.createElement('select');pick.setAttribute('aria-label','Milestone');
  const auto=el('option',null,'by its ticket');auto.value=BY_TICKET;
  const none=el('option',null,'no milestone');none.value=NO_MILESTONE;pick.append(auto,none);
  projectPage.milestones.forEach(m=>{
    const option=el('option',null,m.key+' — '+m.title);option.value=m.key;pick.append(option)});
  pick.value=placed.how==='explicit'?placed.key:placed.how==='kept_out'?NO_MILESTONE:BY_TICKET;
  pick.addEventListener('change',()=>taskAct('/api/task/milestone',{id:t.id,milestone:pick.value}));
  line.append(el('span',null,'milestone'),pick);
  if(placed.how==='ticket')line.append(el('span',null,'placed by its ticket'));
  if(placed.problem)line.append(el('span','needs',placed.problem));
  return line;
}

function renderProjectPage(){
  const p=projectPage;if(!p)return;
  document.getElementById('project-title').textContent=p.name;
  document.getElementById('project-sub').textContent=
    p.milestones.length?p.milestones.length+' milestones':'no milestones';
  swapIn(document.getElementById('project-head'),projectHeadLine(p));
  swapIn(document.getElementById('project-body'),[
    ...planSourceNotes(p),
    p.milestones.length?milestoneTrack(p):null,
    ...p.milestones.map(milestoneSection),
    unplacedSection(p)]);
}

// `#project=<slug>` opens a project directly, so a page can be linked to.
const PROJECT_HASH='#project=';
function openProjectFromHash(){
  if(!location.hash.startsWith(PROJECT_HASH))return false;
  openProject(decodeURIComponent(location.hash.slice(PROJECT_HASH.length)));return true;
}
window.addEventListener('hashchange',openProjectFromHash);
loadTaskMilestones();
if(!openProjectFromHash()&&shownView==='project')loadProjectPage();
"""

PROJECT_PAGE = PagePart(name="project", style=_STYLE, script=_SCRIPT, view=_VIEW)
