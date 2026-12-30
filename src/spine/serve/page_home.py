"""The Home view: what needs Chris, what is running, and how each project stands, on one page."""

from __future__ import annotations

from .page_part import PagePart

_STYLE = """
.hsec{margin-top:18px}
/* A brief wraps here as it does in the task panel, so the whole question shows. */
#view-home .brief pre{margin:0;padding:8px 10px;background:var(--sunk);border-radius:6px;
  font:12px/1.5 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere}
.hsec>h2{font-size:13.5px;font-weight:650;margin:0 0 6px;display:flex;gap:8px;align-items:baseline}
.hsec>h2 .meta{font-weight:400;color:var(--muted);font-size:12.5px}
.hitem{border:1px solid var(--rule);border-radius:8px;padding:8px 10px;margin-top:8px;
  background:var(--surface);display:flex;flex-direction:column;gap:6px}
.hitem .htitle{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:13px}
.hitem .htitle button.link{background:none;border:0;padding:0;color:var(--ink);font-weight:600;
  cursor:pointer;text-align:left}
.hitem .htitle button.link:hover{color:var(--accent)}
.hitem .htitle .meta{color:var(--muted);font-size:12px}
.hmore{background:none;border:0;padding:0;margin-top:8px;color:var(--accent);font-size:12.5px;
  cursor:pointer}
.hproj{display:flex;gap:10px;align-items:center;flex-wrap:wrap;font-size:12.5px;color:var(--muted);
  padding:4px 0}
.hproj b{color:var(--ink);font-weight:600;cursor:pointer}
.hproj .prog{flex:0 0 120px;margin:0}
"""

_VIEW = """
  <section class="view" id="view-home" hidden>
    <div class="top">
      <div class="title"><h1>Home</h1><span class="sub" id="home-sub"></span></div>
    </div>
    <div class="content" id="home-body"></div>
  </section>
"""

_NAV = (
    '<button type="button" class="nav" data-show="home">Home'
    + '<span class="n" id="n-home"></span></button>'
)

_SCRIPT = """
// ---- Home: needs you, running, projects, done this week -------------------------------------
const HOME_SHOWN_PER_SECTION=12;
const HOME_RUNNING_STEPS=['go','working'];
const homeNeeds=()=>openRows().filter(t=>t.waiting_on_you||(t.briefs||[]).length||
  (t.decided&&t.decided.held));
// Work the autonomy rule started that Chris has not looked at yet, and work it held back.
const homeDecided=()=>openRows().concat(doneRows()).filter(t=>t.decided&&
  ((t.decided.by&&!t.decided.seen)||(t.decided.closed&&!t.decided.closed_seen)||
   (!t.decided.current&&t.decided.wait&&t.step==='card_ready')));
// Sections other parts put above "Needs you": each entry returns one element, or null.
const homeTop=[];
pageHooks.redraw.push(()=>{
  setCount('n-home',homeNeeds().length,homeNeeds().some(t=>(t.briefs||[]).some(b=>b.required)));
  if(shownView==='home')renderHome();
});

function homeTitle(t){
  const line=el('div','htitle');
  const open=el('button','link',t.title);open.type='button';
  open.addEventListener('click',()=>{showView('tasks','all');openTask(t.id)});
  line.append(el('span','meta',t.id),open);
  if(t.goal){const p=projectNamed(t.goal);
    const chip=el('span','meta',p?p.name:t.goal);chip.dataset.project=t.goal;line.append(chip)}
  return line;
}

// A task that needs Chris: its open briefs with their one-click answers, else the move it waits on.
function homeNeedItem(t){
  const item=el('div','hitem');item.append(homeTitle(t));
  const briefs=t.briefs||[];
  if(briefs.length)briefs.forEach(b=>item.append(taskBrief(t,b)));
  else{const acts=taskMainActions(t);item.append(acts||el('span','meta',t.status||''))}
  return item;
}

function homeDecidedItem(t){
  const item=el('div','hitem');item.append(homeTitle(t));
  const d=t.decided;
  if(!d.by){item.append(el('span','meta','Not started by rule: '+d.wait));return item}
  item.append(el('span','meta',d.closed?'Closed by rule after quiet days; reply on it to reopen':
    'Started by rule with no go ('+d.by+') · '+(t.status||t.step)));
  const acts=el('span','acts');
  acts.append(taskButton('OK',()=>taskAct('/api/task/decided',{id:t.id})));
  if(TASK_CLOSED_STEPS.includes(t.step)){item.append(acts);return item}
  acts.append(taskButton('Ask to reverse',()=>{
    if(confirm('Ask '+t.id+' to undo what it did?'))
      taskAct('/api/task/decided',{id:t.id,reverse:'true'})}));
  item.append(acts);
  return item;
}

function homeDecidedSection(){
  const box=homeSection('Decided for you',homeDecided(),homeDecidedItem);
  box.insertBefore(el('p','meta',boardData.autonomy||''),box.children[1]||null);
  return box;
}

function homeRunningItem(t){
  const item=el('div','hitem');item.append(homeTitle(t));
  const receipt=typeof receiptLine==='function'?receiptLine(t):null;
  item.append(receipt||el('span','meta',t.status||''));
  return item;
}

// A long section shows its first rows; "Show all" opens the rest here and stays open.
const homeExpanded=new Set();
function homeSection(title,rows,render){
  const box=el('section','hsec');
  const head=el('h2',null,title);head.append(el('span','meta',String(rows.length)));
  const isOpen=homeExpanded.has(title);
  box.append(head,...(isOpen?rows:rows.slice(0,HOME_SHOWN_PER_SECTION)).map(render));
  if(!rows.length)box.append(el('p','meta','Nothing here.'));
  if(rows.length>HOME_SHOWN_PER_SECTION&&!isOpen){
    const more=el('button','hmore','Show all '+rows.length);more.type='button';
    more.addEventListener('click',()=>{homeExpanded.add(title);renderHome()});box.append(more);
  }
  return box;
}

function homeProject(p){
  const line=el('div','hproj');
  const name=el('b',null,p.name);name.dataset.project=p.slug;
  const total=p.open+p.done;
  line.append(name,progressBar(p.done,total),el('span',null,p.done+' of '+total+' done'));
  if(p.waiting_on_you)line.append(el('span',null,p.waiting_on_you+' waiting on you'));
  return line;
}

function homeProjects(){
  const projects=(boardData.projects||[]).filter(p=>p.open+p.done);
  const box=el('section','hsec');
  box.append(el('h2',null,'Projects'),...projects.map(homeProject));
  if(!projects.length)box.append(el('p','meta','No project has tasks yet.'));
  return box;
}

// Drawn from the board already loaded, so it is redrawn each time the board is read again. The
// answer box being typed in keeps its focus and its draft.
function renderHome(){
  const typing=document.activeElement&&document.activeElement.closest?
    document.activeElement.closest('[data-brief-for]'):null;
  const running=openRows().filter(t=>HOME_RUNNING_STEPS.includes(t.step));
  const parts=[...homeTop.map(f=>f()).filter(Boolean),
    homeSection('Needs you',homeNeeds(),homeNeedItem),
    homeDecidedSection(),homeSection('Running',running,homeRunningItem),homeProjects()];
  const done=doneRows().length;
  const doneLink=el('button','hmore',done+' done this week');doneLink.type='button';
  doneLink.addEventListener('click',()=>showView('tasks','done'));
  parts.push(doneLink);
  // Like the task list, a failed read shows only the error: no stale buttons to press.
  if(!tasksShown||boardError){
    swapIn(document.getElementById('home-body'),
      [el('p',boardError?'err':'meta',boardError||'Reading the board…')]);
    return;
  }
  if((boardData.problems||[]).length)
    parts.unshift(el('p','err',boardData.problems.length+' task files could not be read; '+
      'the lists below leave them out.'));
  swapIn(document.getElementById('home-body'),parts);
  document.getElementById('home-sub').textContent=homeNeeds().length+' need you · '+
    running.length+' running';
  const again=typing&&document.querySelector(
    '#view-home [data-brief-for="'+CSS.escape(typing.dataset.briefFor)+'"] input');
  if(again)again.focus({preventScroll:true});
}
"""

HOME_VIEW = PagePart(
    name="home", style=_STYLE, script=_SCRIPT, view=_VIEW, nav=_NAV, nav_first=True
)
