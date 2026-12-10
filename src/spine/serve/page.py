"""The dashboard's single self-contained HTML document."""

from __future__ import annotations

PAGE_TITLE = "spine"

_STYLE = """
:root {
  --ground:#FAFBFC; --surface:#FFF; --sunk:#F1F4F6; --ink:#141C22;
  --muted:#5A6873; --faint:#8695A1; --rule:#DCE3E8; --accent:#0F7A85;
  --ok:#1B7F45; --warn:#96690F; --problem:#AE2A32;
  --ok-soft:#E4F2EA; --warn-soft:#F7EEDC; --problem-soft:#F8E7E8;
  --mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace;
  --sans:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
}
@media (prefers-color-scheme:dark){:root{
  --ground:#0D1317; --surface:#141C21; --sunk:#1A2429; --ink:#E4EBEF;
  --muted:#9CADB8; --faint:#6E818D; --rule:#243138; --accent:#45BAC4;
  --ok:#5DC186; --warn:#D6A63F; --problem:#E8747C;
  --ok-soft:#12291D; --warn-soft:#2C2413; --problem-soft:#2E1719;
}}
*{box-sizing:border-box}
body{background:var(--ground);color:var(--ink);font-family:var(--sans);
  font-size:15px;line-height:1.6;margin:0;padding:2.5rem 1.5rem 5rem}
.wrap{max-width:64rem;margin:0 auto;display:flex;flex-direction:column;gap:2.5rem}
h1{font-family:var(--mono);font-size:1.75rem;font-weight:600;letter-spacing:-.02em;margin:0}
h2{font-family:var(--mono);font-size:1.15rem;font-weight:600;margin:0}
.eyebrow{font-family:var(--mono);font-size:.75rem;text-transform:uppercase;
  letter-spacing:.11em;color:var(--faint);margin:0 0 .5rem}
.sub{color:var(--muted);margin:.35rem 0 0}
.pending{display:inline-block;margin-top:.7rem;padding:.3rem .6rem;border-radius:999px;
  background:var(--warn-soft);color:var(--warn);border:1px solid var(--warn);
  font-family:var(--mono);font-size:.78rem;text-decoration:none}
.pending:hover{filter:brightness(1.08)}
.pending[hidden]{display:none}
.card{background:var(--surface);border:1px solid var(--rule);border-radius:2px;
  border-left:3px solid var(--edge,var(--rule));padding:1.25rem 1.4rem;
  display:flex;flex-direction:column;gap:1rem}
.card.ok{--edge:var(--ok)} .card.warn{--edge:var(--warn)} .card.problem{--edge:var(--problem)}
.cardhead{display:flex;justify-content:space-between;align-items:baseline;gap:1rem;flex-wrap:wrap}
.slug{font-family:var(--mono);font-size:.8rem;color:var(--faint)}
.metrics{display:flex;flex-wrap:wrap;gap:1.5rem}
.metric{display:flex;flex-direction:column}
.metric .v{font-family:var(--mono);font-variant-numeric:tabular-nums;font-size:1.2rem;font-weight:600}
.metric .k{font-size:.75rem;color:var(--faint);text-transform:uppercase;letter-spacing:.07em}
.tallies{display:flex;flex-wrap:wrap;gap:.4rem}
.tally{font-family:var(--mono);font-size:.72rem;background:var(--sunk);
  color:var(--muted);padding:.15em .5em;border-radius:2px;white-space:nowrap}
.findings{display:flex;flex-direction:column;gap:.5rem;margin:0;padding:0;list-style:none}
.finding{display:flex;gap:.7rem;align-items:flex-start;font-size:.875rem}
.sev{font-family:var(--mono);font-size:.68rem;text-transform:uppercase;letter-spacing:.07em;
  padding:.2em .5em;border-radius:2px;white-space:nowrap;flex-shrink:0;margin-top:.1rem}
.sev.ok{background:var(--ok-soft);color:var(--ok)}
.sev.warn{background:var(--warn-soft);color:var(--warn)}
.sev.problem{background:var(--problem-soft);color:var(--problem)}
.finding .detail{color:var(--muted);font-size:.82rem}
.ids{font-family:var(--mono);font-size:.72rem;color:var(--faint);
  margin-top:.2rem;word-break:break-all}
form{display:flex;gap:.6rem;flex-wrap:wrap;align-items:stretch}
input,select,button{font-family:inherit;font-size:.9rem;padding:.55rem .7rem;
  border:1px solid var(--rule);border-radius:2px;background:var(--surface);color:var(--ink)}
input{flex:1;min-width:16rem}
button{background:var(--accent);color:#fff;border-color:var(--accent);cursor:pointer;font-weight:600}
button:hover{opacity:.9}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.picklist{display:flex;flex-direction:column;gap:.3rem;margin:0;padding:0;list-style:none}
.pickrow{display:flex;gap:.7rem;align-items:baseline;font-size:.85rem;
  padding:.35rem .5rem;background:var(--sunk);border-radius:2px}
.pickrow.cut{opacity:.55;background:transparent;border:1px dashed var(--rule)}
.pickrow .doc{font-family:var(--mono);font-size:.78rem;flex:1;word-break:break-all}
.pickrow .grp{font-family:var(--mono);font-size:.68rem;color:var(--faint);white-space:nowrap}
.pickrow .ln{font-family:var(--mono);font-variant-numeric:tabular-nums;
  font-size:.72rem;color:var(--faint);white-space:nowrap}
.reason{font-family:var(--mono);font-size:.78rem;color:var(--muted)}
.err{color:var(--problem);font-size:.875rem}
.sessions{display:flex;flex-direction:column;gap:.5rem}
.srow{display:flex;gap:.7rem;align-items:center;flex-wrap:wrap;
  padding:.6rem .75rem;background:var(--sunk);border-radius:2px;
  border-left:3px solid var(--edge,var(--ok))}
.srow.paused{--edge:var(--warn)} .srow.stopped{--edge:var(--problem)}
.srow .sid{font-family:var(--mono);font-size:.75rem;color:var(--faint);white-space:nowrap}
.srow .sintent{flex:1;font-size:.88rem;min-width:12rem}
.srow .sproj{font-family:var(--mono);font-size:.7rem;color:var(--faint);white-space:nowrap}
.srow .acts{display:flex;gap:.3rem}
.acts button{padding:.25rem .55rem;font-size:.72rem;font-weight:500;
  background:var(--surface);color:var(--muted);border:1px solid var(--rule)}
.acts button:hover{color:var(--ink);border-color:var(--accent)}
.quiet{color:var(--faint);font-size:.875rem}
.drow{display:flex;gap:.7rem;align-items:center;flex-wrap:wrap;padding:.5rem .7rem;
  background:var(--sunk);border-radius:2px}
.dtitle{flex:1;font-size:.875rem;min-width:14rem}
.dproj{font-family:var(--mono);font-size:.7rem;color:var(--faint)}
.ackbtn{padding:.25rem .6rem;font-size:.72rem;font-weight:500;
  background:var(--surface);color:var(--muted);border:1px solid var(--rule)}
.ackbtn:hover{color:var(--ink);border-color:var(--accent)}
.crow{padding:.5rem .7rem;background:var(--problem-soft);border-radius:2px;
  border-left:3px solid var(--problem);margin-bottom:.4rem}
.cpath{font-family:var(--mono);font-size:.8rem;font-weight:600}
.cwho{font-size:.75rem;color:var(--muted)}
.plan{background:var(--sunk);border-radius:2px;padding:.9rem 1rem;
  display:flex;flex-direction:column;gap:.5rem}
.plan .eyebrow{margin:0}
.pheadline{font-size:1.05rem;font-weight:600;letter-spacing:-.01em;line-height:1.35}
.pbar{height:6px;background:var(--rule);border-radius:999px;overflow:hidden}
.pfill{height:100%;background:var(--ok)}
.pcount{font-family:var(--mono);font-size:.72rem;color:var(--muted);
  font-variant-numeric:tabular-nums}
.pblocked{font-size:.82rem;color:var(--problem);font-weight:500}
.chips{display:flex;gap:.4rem;flex-wrap:wrap;align-items:center}
.chip{font-family:var(--mono);font-size:.7rem;color:var(--muted);
  border:1px solid var(--rule);border-radius:999px;padding:.15em .6em;white-space:nowrap}
.chip.needs{color:var(--warn);border-color:var(--warn);background:var(--warn-soft);
  font-weight:600}
.decisions{display:flex;flex-direction:column;gap:.25rem;margin-top:.25rem}
.decision{display:flex;gap:.5rem;align-items:baseline;font-size:.85rem;cursor:help}
.dbullet{color:var(--faint);flex-shrink:0}
.dhead{line-height:1.4}
.dmore{font-size:.75rem;color:var(--faint);padding-left:1rem}
.corpus{border-top:1px solid var(--rule);padding-top:.7rem}
.corpus>summary{font-family:var(--mono);font-size:.72rem;text-transform:uppercase;
  letter-spacing:.09em;color:var(--faint);cursor:pointer;list-style:none}
.corpus>summary::-webkit-details-marker{display:none}
.corpus>summary::before{content:'▸ ';color:var(--faint)}
.corpus[open]>summary::before{content:'▾ '}
.corpus>summary:hover{color:var(--ink)}
.corpus>*+*{margin-top:.9rem}
.spark{display:flex;align-items:center;gap:.6rem;color:var(--accent)}
.spark svg{width:200px;height:28px;flex-shrink:0}
.sparklabel{font-family:var(--mono);font-size:.7rem;color:var(--muted);
  font-variant-numeric:tabular-nums}
.prop{border:1px solid var(--rule);border-left:3px solid var(--accent);
  border-radius:2px;padding:.9rem 1rem;display:flex;flex-direction:column;gap:.5rem}
.prop h3{font-size:.95rem;margin:0}
.prop .why{font-size:.82rem;color:var(--muted)}
.prop pre{margin:0;padding:.6rem .7rem;background:var(--sunk);border-radius:2px;
  font-family:var(--mono);font-size:.75rem;overflow-x:auto;white-space:pre-wrap}
.prop .where{font-family:var(--mono);font-size:.7rem;color:var(--faint);word-break:break-all}
.prop .decide{display:flex;gap:.4rem}
.prop .decide .yes{background:var(--ok);border-color:var(--ok);color:#fff}
.prop .decide .no{background:var(--surface);color:var(--muted);border:1px solid var(--rule)}
.days{display:flex;flex-direction:column;gap:.9rem}
.daygroup{display:flex;flex-direction:column;gap:.35rem}
.dayhead{display:flex;gap:.6rem;align-items:baseline;
  border-bottom:1px solid var(--rule);padding-bottom:.25rem}
.dayname{font-family:var(--mono);font-size:.82rem;font-weight:600;letter-spacing:-.01em}
.daygroup.is-overdue .dayname{color:var(--problem)}
.daygroup.is-today .dayname{color:var(--accent)}
.daycount{font-family:var(--mono);font-size:.7rem;color:var(--faint);
  font-variant-numeric:tabular-nums}
.dayempty{font-size:.78rem;color:var(--faint);padding-left:.2rem}
.trow{display:flex;gap:.6rem;align-items:center;padding:.4rem .5rem;
  background:var(--sunk);border-radius:2px}
.trow.is-done{opacity:.5}
.trow.is-done .ttitle{text-decoration:line-through}
.tbox{width:1rem;height:1rem;flex-shrink:0;margin:0;accent-color:var(--accent);cursor:pointer}
.ttitle{flex:1;font-size:.875rem;min-width:10rem}
.tproj{font-family:var(--mono);font-size:.68rem;color:var(--accent);
  border:1px solid var(--rule);border-radius:999px;padding:.05em .5em;white-space:nowrap}
.tmove{padding:.15rem .45rem;font-size:.68rem;font-weight:500;
  background:transparent;color:var(--faint);border:1px solid transparent}
.tmove:hover{color:var(--ink);border-color:var(--rule)}
.todoform input#todo-title{min-width:18rem}
.todoform input#todo-due{flex:0 0 9rem;min-width:0}
.todoform select#todo-project{flex:0 0 11rem}
.todoform select#todo-priority{flex:0 0 5rem}
.tviews{display:flex;gap:0;border-bottom:1px solid var(--rule);flex-wrap:wrap}
.tviews button{background:transparent;color:var(--muted);border:0;border-bottom:2px solid transparent;
  border-radius:0;padding:.35rem .8rem;font-family:var(--mono);font-size:.75rem;font-weight:500}
.tviews button[aria-selected="true"]{color:var(--ink);border-bottom-color:var(--accent)}
.tpri{font-family:var(--mono);font-size:.68rem;font-weight:600;padding:.05rem .2rem;
  border:1px solid var(--rule);border-radius:2px;background:var(--surface);color:var(--muted)}
.tpri.P0{color:var(--problem);border-color:var(--problem)}
.tpri.P1{color:var(--warn);border-color:var(--warn)}
.tdue{font-family:var(--mono);font-size:.68rem;color:var(--faint);white-space:nowrap}
.tdue.late{color:var(--problem)}
.daygroup.is-p0 .dayname{color:var(--problem)}
.daygroup.is-p1 .dayname{color:var(--warn)}
.daytotals{font-family:var(--mono);font-size:.75rem;color:var(--muted)}
.daytotals .late{color:var(--problem);font-weight:600}
.kgroups{display:flex;flex-direction:column;gap:.9rem}
.kgroup{display:flex;flex-direction:column;gap:.35rem}
.kgroup>summary{cursor:pointer;list-style:none}
.kgroup>summary::-webkit-details-marker{display:none}
.kgroup.is-needs_you .dayname{color:var(--warn)}
.krow{background:var(--sunk);border-radius:2px;border-left:3px solid var(--edge,var(--rule));margin-top:.35rem}
.krow.is-stale{--edge:var(--warn)}
.krow>summary{display:flex;gap:.6rem;align-items:baseline;flex-wrap:wrap;
  padding:.4rem .5rem;cursor:pointer;list-style:none}
.krow>summary::-webkit-details-marker{display:none}
.kid{font-family:var(--mono);font-size:.72rem;color:var(--faint);white-space:nowrap}
.ktitle{flex:1;font-size:.875rem;min-width:10rem}
.kgoal,.kticket{font-family:var(--mono);font-size:.68rem;color:var(--accent);
  border:1px solid var(--rule);border-radius:999px;padding:.05em .5em;white-space:nowrap}
.kstatus{font-size:.8rem;color:var(--muted)}
.krow>summary .acts{display:flex;gap:.3rem;margin-left:auto}
.krow>summary .acts button.main{color:var(--ink);border-color:var(--accent);font-weight:600}
.kfold>summary{font-family:var(--mono);font-size:.68rem;color:var(--muted);cursor:pointer;
  text-transform:uppercase;letter-spacing:.04em}
.kfold[open]>summary{margin-bottom:.2rem}
.kwhen{font-family:var(--mono);font-size:.68rem;color:var(--faint);white-space:nowrap}
.kbody{padding:.2rem .7rem .7rem;display:flex;flex-direction:column;gap:.6rem}
.kbody .eyebrow{margin:0 0 .2rem}
.kbody pre{margin:0;padding:.5rem .6rem;background:var(--surface);border-radius:2px;
  font-family:var(--mono);font-size:.75rem;white-space:pre-wrap;overflow-x:auto}
.kfacts{font-family:var(--mono);font-size:.72rem;color:var(--muted);
  display:flex;gap:.9rem;flex-wrap:wrap;word-break:break-all}
.kfacts a{color:var(--accent)}
.taskform input#task-title{min-width:18rem}
footer{border-top:1px solid var(--rule);padding-top:1.2rem;font-size:.8rem;color:var(--faint)}
code{font-family:var(--mono);font-size:.85em;background:var(--sunk);padding:.1em .35em;border-radius:2px}
"""

_SCRIPT = """
const el=(t,c,x)=>{const n=document.createElement(t);if(c)n.className=c;
  if(x!==undefined)n.textContent=x;return n};

// Swap a container's contents in one operation. Emptying it first and filling it
// after an await collapses the page to zero height, which pins the scroll to the
// top and drops the reader back up the page after every click.
function swapIn(host,nodes){
  const holder=document.createDocumentFragment();
  (Array.isArray(nodes)?nodes:[nodes]).filter(Boolean).forEach(n=>holder.append(n));
  host.replaceChildren(holder);
}

// Re-rendering still changes heights, so hold the scroll offset across a reload.
async function keepingScroll(reload){
  const before=window.scrollY;
  await reload();
  if(window.scrollY===before)return;
  requestAnimationFrame(()=>window.scrollTo(0,before));
}

function metric(k,v){const m=el('div','metric');m.append(el('span','v',String(v)),
  el('span','k',k));return m}

function findingRow(f){
  const li=el('li','finding');
  li.append(el('span','sev '+f.severity,f.severity));
  const body=el('div');
  body.append(el('div',null,f.headline),el('div','detail',f.detail));
  if(f.doc_ids&&f.doc_ids.length)body.append(el('div','ids',f.doc_ids.join('  ')));
  li.append(body);return li;
}

function burndown(points){
  const wrap=el('div','spark');
  const w=200,h=28,n=points.length;
  const most=Math.max(...points.map(p=>p.item_count),1);
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 '+w+' '+h);
  svg.setAttribute('role','img');
  const first=points[0],last=points[points.length-1];
  svg.setAttribute('aria-label','remaining went from '+first.remaining+' to '+last.remaining+
    ' across '+n+' readings');
  const xy=points.map((p,i)=>[(n<2?0:i/(n-1))*w, h-(p.remaining/most)*h]);
  const line=document.createElementNS('http://www.w3.org/2000/svg','polyline');
  line.setAttribute('points',xy.map(([x,y])=>x.toFixed(1)+','+y.toFixed(1)).join(' '));
  line.setAttribute('fill','none');line.setAttribute('stroke','currentColor');
  line.setAttribute('stroke-width','1.5');
  svg.append(line);
  wrap.append(svg,el('span','sparklabel',first.remaining+' \u2192 '+last.remaining+' left'));
  return wrap;
}

function decisionRows(decisions,total,capped){
  const box=el('div','decisions');
  box.append(el('p','eyebrow','needs a decision from you ('+total+(capped?'+':'')+')'));
  decisions.forEach(d=>{
    const row=el('div','decision');
    row.append(el('span','dbullet','·'),el('span','dhead',d.headline));
    row.title=d.detail;
    box.append(row);
  });
  if(total>decisions.length){
    box.append(el('div','dmore','+ '+(total-decisions.length)+' more'));
  }
  return box;
}

function planBlock(plan){
  const s=plan.summary||{};
  const box=el('div','plan');
  box.append(el('p','eyebrow','where this sits'));
  box.append(el('div','pheadline',s.headline||''));
  if(plan.item_count){
    const bar=el('div','pbar');
    const fill=el('div','pfill');fill.style.width=(s.percent||0)+'%';
    bar.append(fill);
    box.append(bar);
  }
  const facts=[s.progress_text,s.stage].filter(Boolean);
  if(s.trend)facts.push(s.trend);
  box.append(el('div','pcount',facts.join('  ·  ')));
  (s.blocked_titles||[]).slice(0,2).forEach(t=>box.append(el('div','pblocked','Blocked: '+t)));
  const decisions=s.decisions||[];
  const openCount=(plan.open_questions||[]).length;
  if(decisions.length)box.append(decisionRows(decisions,openCount,s.at_question_cap));
  if((plan.history||[]).length>1)box.append(burndown(plan.history));
  return box;
}

function corpusDetails(p){
  const wrap=document.createElement('details');
  wrap.className='corpus';
  const head=document.createElement('summary');
  head.textContent='Corpus health';
  wrap.append(head);
  const m=el('div','metrics');
  m.append(metric('docs',p.doc_count),metric('entries',p.entry_count),
    metric('links',p.link_count),metric('lines',p.total_lines));
  wrap.append(m);
  const t=el('div','tallies');
  Object.entries(p.read_when_counts).forEach(([k,v])=>t.append(el('span','tally',k+' '+v)));
  Object.entries(p.kind_counts).forEach(([k,v])=>t.append(el('span','tally',k+' '+v)));
  wrap.append(t);
  if(p.findings.length){const ul=el('ul','findings');
    p.findings.forEach(f=>ul.append(findingRow(f)));wrap.append(ul)}
  return wrap;
}

function projectCard(p,todoCount){
  const card=el('section','card '+p.worst_severity);
  const head=el('div','cardhead');
  const left=el('div');
  left.append(el('h2',null,p.name),el('div','slug',p.slug));
  head.append(left);
  const chips=el('div','chips');
  const s=(p.plan&&p.plan.summary)||{};
  const needsYou=s.needs_you||0;
  if(needsYou)chips.append(el('span','chip needs',
    needsYou+(s.at_question_cap?'+':'')+' need you'));
  if(todoCount)chips.append(el('span','chip',todoCount+' of my todos'));
  head.append(chips);
  card.append(head);
  if(p.plan&&(p.plan.current_milestone||p.plan.item_count))card.append(planBlock(p.plan));
  card.append(corpusDetails(p));
  return card;
}

const EMPTY_DAY_TEXT='clear';

function todoRow(t){
  const row=el('div','trow'+(t.completed_at?' is-done':''));
  const box=document.createElement('input');
  box.type='checkbox';box.className='tbox';box.checked=!!t.completed_at;
  box.setAttribute('aria-label',(t.completed_at?'Reopen ':'Complete ')+t.title);
  box.addEventListener('change',()=>keepingScroll(async()=>{
    await postForm('/api/todo/state',{id:t.todo_id,action:t.completed_at?'reopen':'done'});
    await loadTodos();
  }).catch(e=>alert(e.message)));
  const pri=document.createElement('select');
  pri.className='tpri '+(t.priority||'P2');
  pri.setAttribute('aria-label','Priority of '+t.title);
  (todoData.priorities||PRIORITIES).forEach(p=>{const o=el('option',null,p);o.value=p;pri.append(o)});
  pri.value=t.priority||'P2';
  pri.addEventListener('change',()=>keepingScroll(async()=>{
    const j=await postForm('/api/todo/priority',{id:t.todo_id,priority:pri.value}).then(r=>r.json());
    if(j.error){alert(j.error);return}
    await loadTodos();
  }).catch(e=>alert(e.message)));
  row.append(box,pri,el('span','ttitle',t.title));
  if(todoView!=='date'&&t.due){
    const late=!t.completed_at&&t.due<todoData.today;
    row.append(el('span','tdue'+(late?' late':''),(late?'late · ':'')+t.due));
  }
  if(t.project_slug&&todoView!=='project')row.append(el('span','tproj',t.project_slug));
  const move=document.createElement('button');
  move.type='button';move.className='tmove';move.textContent='move';
  move.setAttribute('aria-label','Move '+t.title+' to another day');
  move.addEventListener('click',()=>{
    const when=prompt('Move "'+t.title+'" to (date, today, tomorrow, fri, none):',t.due||'');
    if(when===null)return;
    keepingScroll(async()=>{
      const j=await postForm('/api/todo/defer',{id:t.todo_id,due:when}).then(r=>r.json());
      if(j.error){alert(j.error);return}
      await loadTodos();
    }).catch(e=>alert(e.message));
  });
  row.append(move);
  return row;
}

function dayGroup(g,today){
  const box=el('div','daygroup'+(g.key==='overdue'?' is-overdue':'')+
    (g.day&&g.day===today?' is-today':'')+(g.extra?' '+g.extra:''));
  const head=el('div','dayhead');
  head.append(el('span','dayname',g.label));
  if(g.todos.length)head.append(el('span','daycount',g.todos.length+''));
  box.append(head);
  if(!g.todos.length){box.append(el('div','dayempty',EMPTY_DAY_TEXT));return box}
  g.todos.forEach(t=>box.append(todoRow(t)));
  return box;
}

function shouldShowGroup(g){
  return g.todos.length>0||g.show_when_empty;
}

// The same open todos, arranged four ways. 'date' is the server's day view as-is;
// the other three regroup open_todos in the page, so switching costs no request.
const PRIORITIES=['P0','P1','P2','P3'];
const PRIORITY_NAMES={P0:'P0 · now',P1:'P1 · this week',P2:'P2 · normal',P3:'P3 · someday'};
const TODO_VIEWS=['all','project','date','priority'];
const NO_PROJECT='no project';
const VIEW_KEY='spine.todoView';
let todoData={},todoView='date';
try{const v=localStorage.getItem(VIEW_KEY);if(TODO_VIEWS.includes(v))todoView=v}catch(e){}

const priRank=t=>{const i=PRIORITIES.indexOf(t.priority);return i<0?2:i};
function byUrgency(a,b){
  return priRank(a)-priRank(b)||(a.due||'9999').localeCompare(b.due||'9999')||
    Number(a.todo_id)-Number(b.todo_id);
}

function viewGroups(j){
  const open=(j.open_todos||[]).slice().sort(byUrgency);
  if(todoView==='date')return (j.groups||[]).filter(shouldShowGroup);
  if(todoView==='all')return [{key:'all',label:'Everything open',todos:open,show_when_empty:true}];
  if(todoView==='priority'){
    return PRIORITIES.map(p=>({key:p,label:PRIORITY_NAMES[p],extra:'is-'+p.toLowerCase(),
      todos:open.filter(t=>(t.priority||'P2')===p),show_when_empty:p==='P0'}))
      .filter(shouldShowGroup);
  }
  const byProject=new Map();
  open.forEach(t=>{const k=t.project_slug||NO_PROJECT;
    if(!byProject.has(k))byProject.set(k,[]);byProject.get(k).push(t)});
  return [...byProject.entries()]
    .sort(([a,x],[b,y])=>(a===NO_PROJECT)-(b===NO_PROJECT)||byUrgency(x[0],y[0]))
    .map(([k,todos])=>({key:k,label:k,todos,
      extra:'is-'+(todos[0].priority||'P2').toLowerCase()}));
}

function renderTodos(){
  const host=document.getElementById('days');
  document.querySelectorAll('#tviews [data-view]').forEach(b=>
    b.setAttribute('aria-selected',String(b.dataset.view===todoView)));
  const groups=viewGroups(todoData);
  if(!groups.length){swapIn(host,el('p','quiet','Nothing open.'));return}
  swapIn(host,groups.map(g=>dayGroup(g,todoData.today)));
}

function setTodoView(v){
  if(!TODO_VIEWS.includes(v))return;
  todoView=v;
  try{localStorage.setItem(VIEW_KEY,v)}catch(e){}
  renderTodos();
}

async function loadTodos(){
  const host=document.getElementById('days');
  const totals=document.getElementById('daytotals');
  try{
    const r=await fetch('/api/todos');const j=await r.json();
    if(j.error){swapIn(host,el('p','err',j.error));return}
    todoData=j;
    renderTodos();
    const late=el('span','late',j.overdue_count+' overdue');
    swapIn(totals,[late,el('span',null,'  ·  '+j.due_today_count+' due today')]);
    todoAttention=j.attention_count||0;
    updateTitle();
  }catch(e){swapIn(host,el('p','err','Could not reach the server: '+e.message))}
}

async function addTodo(ev){
  ev.preventDefault();
  const title=document.getElementById('todo-title');
  const due=document.getElementById('todo-due');
  const project=document.getElementById('todo-project');
  const priority=document.getElementById('todo-priority');
  try{
    const r=await postForm('/api/todo/add',
      {title:title.value,due:due.value,project:project.value,priority:priority.value});
    const j=await r.json();
    if(j.error){alert(j.error);return}
    title.value='';due.value='';priority.value='P2';
    await keepingScroll(()=>loadTodos());
    title.focus();
  }catch(e){alert('Could not add: '+e.message)}
}

// The task board. Groups and rows come from /api/tasks, the same data as
// `spine taskboard --json`; which rows are open survives a reload.
let taskNeedsYou=0;
const openTaskRows=new Set(),openTaskGroups=new Set();
const TASK_GO_STEPS=['saved','card_ready'];
const TASK_CLOSED_STEPS=['done','dropped'];
// A run has stopped and the task waits on Chris.
const TASK_RESTING_STEPS=['needs_you','in_review'];
// Lines of a long section shown before the rest folds away.
const TASK_SHOWN_LINES=8;
const NO_GOAL='no goal yet',NO_TICKET='none';
const TASK_REPLY_HINT='send more to this task: a correction, an answer, extra context';
// Typed into a task's reply box and not sent yet, by task id, so a board reload keeps it.
const taskDrafts=new Map();

function taskButton(label,run){
  const b=document.createElement('button');b.type='button';b.textContent=label;
  b.addEventListener('click',ev=>{ev.preventDefault();run()});
  return b;
}

async function taskAct(path,fields){
  try{
    const j=await postForm(path,fields).then(r=>r.json());
    if(j.error){alert(j.error);return false}
    await keepingScroll(()=>loadTasks());
    return true;
  }catch(e){alert(e.message);return false}
}

const taskSetState=(t,action)=>()=>taskAct('/api/task/state',{id:t.id,action:action});

// The buttons that move a task on, shown on its top line so no row has to be opened to
// find them. The first one is the step the task is waiting for.
function taskMainActions(t){
  const acts=el('span','acts'),add=(label,run)=>acts.append(taskButton(label,run));
  // updated_at lets the server refuse a Go when the card changed after this page loaded.
  if(t.step==='card_ready'||(t.step==='saved'&&t.card))
    add('Go',()=>taskAct('/api/task/go',{id:t.id,updated_at:t.updated_at}));
  if(t.step==='saved'&&!t.card)add('Prepare card',()=>taskAct('/api/task/prepare',{id:t.id}));
  if(t.step==='suggested'){add('Keep',taskSetState(t,'keep'));add('Discard',taskSetState(t,'discard'))}
  if(t.held_commit&&TASK_RESTING_STEPS.includes(t.step)){
    add('Push',()=>taskAct('/api/task/say',{id:t.id,text:'push'}));
    acts.lastChild.title='push commit '+t.held_commit+' and open the draft pull request';
  }
  if(TASK_RESTING_STEPS.includes(t.step))add('Done',taskSetState(t,'done'));
  if(acts.firstChild)acts.firstChild.className='main';
  return acts.firstChild?acts:null;
}

// The rest, inside the opened row.
function taskActions(t){
  const acts=el('div','acts');
  if(TASK_CLOSED_STEPS.includes(t.step))return acts;
  if(!TASK_RESTING_STEPS.includes(t.step))acts.append(taskButton('Done',taskSetState(t,'done')));
  acts.append(taskButton('Drop',
    ()=>{if(confirm('Drop '+t.id+' without doing it?'))taskSetState(t,'drop')()}));
  return acts;
}

function taskSection(label,text){
  if(!text)return null;
  const box=el('div');
  box.append(el('p','eyebrow',label),el('pre',null,text));
  return box;
}

// A section shut until asked for: background, not what the row is waiting on.
function taskFold(label,text){
  if(!text)return null;
  const box=document.createElement('details');box.className='kfold';
  const head=document.createElement('summary');head.textContent=label;
  box.append(head,el('pre',null,text));
  return box;
}

// A section whose first lines show and whose rest folds away.
function taskClipped(label,text){
  if(!text)return null;
  const lines=text.split('\\n');
  if(lines.length<=TASK_SHOWN_LINES)return taskSection(label,text);
  const box=taskSection(label,lines.slice(0,TASK_SHOWN_LINES).join('\\n'));
  box.append(taskFold('the rest ('+(lines.length-TASK_SHOWN_LINES)+' more lines)',
    lines.slice(TASK_SHOWN_LINES).join('\\n')));
  return box;
}

// "you said · Dec 7, 5:12 PM · in widgets": when and where the request was typed.
function taskSaidLabel(t){
  const parts=['you said'];
  const at=t.said_at?new Date(t.said_at):null;
  if(at&&!isNaN(at))parts.push(at.toLocaleString([],
    {month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}));
  const folder=(t.said_in||'').split('/').filter(Boolean).pop();
  if(folder)parts.push('in '+folder);
  return parts.join(' · ');
}

function taskShortTime(stamp){
  const at=stamp?new Date(stamp):null;
  if(!at||isNaN(at))return stamp||'';
  return at.toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
}

function taskMessages(t){
  const lines=(t.messages||[]).map(m=>taskShortTime(m.at)+' · '+m.by+': '+m.text);
  return taskSection('messages',lines.join('\\n'));
}

// One line to send the task more: Enter or Send posts it, and the draft survives a reload.
function taskReply(t){
  if(TASK_CLOSED_STEPS.includes(t.step))return null;
  const form=el('form','kreply');form.dataset.replyFor=t.id;
  const box=document.createElement('input');
  box.placeholder=TASK_REPLY_HINT;box.setAttribute('aria-label','Message to '+t.id);
  box.value=taskDrafts.get(t.id)||'';
  box.addEventListener('input',()=>{
    box.value?taskDrafts.set(t.id,box.value):taskDrafts.delete(t.id)});
  const send=document.createElement('button');send.type='submit';send.textContent='Send';
  form.append(box,send);
  form.addEventListener('submit',async ev=>{
    ev.preventDefault();
    const text=box.value.trim();
    if(!text)return;
    // Focus the box so the reload puts the cursor back in it, then clear the draft it restores.
    box.focus({preventScroll:true});
    taskDrafts.delete(t.id);
    if(!await taskAct('/api/task/say',{id:t.id,text:text}))taskDrafts.set(t.id,box.value);
  });
  return form;
}

function taskFacts(t){
  const facts=el('div','kfacts');
  (t.links||[]).forEach(l=>{const a=document.createElement('a');a.href=l.url;
    a.textContent=l.label;a.target='_blank';a.rel='noopener';facts.append(a)});
  [['pr',t.pr&&!(t.links||[]).length?t.pr:''],['branch',t.branch],['worktree',t.worktree],
   ['kind',t.kind],['size',t.size]].filter(([,v])=>v).forEach(([k,v])=>facts.append(el('span',null,k+' '+v)));
  return facts;
}

function taskRow(t){
  const row=document.createElement('details');
  row.className='krow'+(t.stale?' is-stale':'');
  // A suggestion starts open: its title is a guess, and the sentence under it is what was said.
  const startsOpen=t.step==='suggested',flipKey=startsOpen?'-'+t.id:t.id;
  row.open=startsOpen?!openTaskRows.has(flipKey):openTaskRows.has(flipKey);
  row.addEventListener('toggle',()=>{
    (row.open!==startsOpen)?openTaskRows.add(flipKey):openTaskRows.delete(flipKey)});
  const head=document.createElement('summary');
  head.append(el('span','kid',t.id),el('span','ktitle',t.title),
    el('span','kgoal',t.goal||NO_GOAL),el('span','kticket',t.ticket||NO_TICKET),
    el('span','kstatus',t.status));
  const when=[t.machine,t.age?'updated '+t.age:''].filter(Boolean).join(' · ');
  if(when)head.append(el('span','kwhen',when));
  if(t.stale)head.append(el('span','sev warn','stale'));
  const main=taskMainActions(t);
  if(main)head.append(main);
  const body=el('div','kbody');
  // What the row waits on comes first and stays open; the background folds away.
  const isBeforeGo=TASK_GO_STEPS.includes(t.step)||t.step==='suggested';
  const card=isBeforeGo?taskClipped('card',t.card):taskFold('card',t.card);
  [taskSection('needs your answer',(t.questions||[]).map(q=>'- '+q).join('\\n')),
   isBeforeGo?taskSection(taskSaidLabel(t),t.request):null,
   isBeforeGo?card:null,
   taskClipped('result',t.result),
   taskMessages(t),taskReply(t),
   isBeforeGo?null:card,
   isBeforeGo?null:taskFold(taskSaidLabel(t),t.request),
   ...(t.result_files||[]).map(f=>taskFold('file · '+f.name,f.text||f.path)),
   taskFold('what is missing',t.missing)]
    .filter(Boolean).forEach(n=>body.append(n));
  body.append(taskFacts(t),taskActions(t));
  row.append(head,body);
  return row;
}

function taskGroup(g){
  const box=document.createElement('details');
  box.className='kgroup is-'+g.key;
  box.open=g.expanded?!openTaskGroups.has('-'+g.key):openTaskGroups.has(g.key);
  box.addEventListener('toggle',()=>{
    const k=g.expanded?'-'+g.key:g.key;
    (box.open!==g.expanded)?openTaskGroups.add(k):openTaskGroups.delete(k);
  });
  const head=document.createElement('summary');head.className='dayhead';
  head.append(el('span','dayname',g.label),el('span','daycount',String(g.count)));
  box.append(head);
  if(!g.tasks.length){box.append(el('div','dayempty',EMPTY_DAY_TEXT));return box}
  g.tasks.forEach(t=>box.append(taskRow(t)));
  return box;
}

function taskStats(j){
  const shares=(j.feedback_by_kind||[]).map(k=>k.kind+' '+k.unchanged+'/'+k.accepted);
  const parts=['cards accepted without changes: '+(shares.join(', ')||'none yet'),
    'tiny '+(j.tiny_count||0),'no card '+(j.waived_count||0)];
  if((j.problems||[]).length)parts.push(j.problems.length+' unreadable task files');
  return parts.join('  ·  ');
}

async function loadTasks(){
  const host=document.getElementById('taskgroups');
  const stats=document.getElementById('taskstats');
  try{
    const j=await fetch('/api/tasks').then(r=>r.json());
    if(j.error){swapIn(host,el('p','err',j.error));return}
    const shown=(j.groups||[]).filter(g=>g.count||g.key==='needs_you');
    // Rebuilding the rows drops the focus; put it back in the reply box being typed in.
    const typing=document.activeElement&&document.activeElement.closest?
      document.activeElement.closest('[data-reply-for]'):null;
    swapIn(host,shown.map(taskGroup));
    const again=typing&&host.querySelector(
      '[data-reply-for="'+CSS.escape(typing.dataset.replyFor)+'"] input');
    if(again)again.focus({preventScroll:true});
    stats.textContent=taskStats(j);
    taskNeedsYou=j.needs_you_count||0;
    updateTitle();
  }catch(e){swapIn(host,el('p','err','Could not reach the server: '+e.message))}
}

async function addTask(ev){
  ev.preventDefault();
  const title=document.getElementById('task-title');
  try{
    const j=await postForm('/api/task/add',{title:title.value}).then(r=>r.json());
    if(j.error){alert(j.error);return}
    title.value='';
    await keepingScroll(()=>loadTasks());
    title.focus();
  }catch(e){alert('Could not add: '+e.message)}
}

function pickRow(d,isCut){
  const li=el('li','pickrow'+(isCut?' cut':''));
  li.append(el('span','doc',d.doc_id),el('span','grp',d.read_when),
    el('span','ln',d.line_count+'L'));
  return li;
}

function projectOption(slug){
  const option=document.createElement('option');
  option.value=slug;option.textContent=slug;return option;
}

async function loadProjects(){
  const host=document.getElementById('projects');
  try{
    const [r,t]=await Promise.all([fetch('/api/projects'),
                                   fetch('/api/todos').then(x=>x.json()).catch(()=>({}))]);
    const j=await r.json();
    if(j.error){swapIn(host,el('p','err',j.error));return}
    if(!j.projects.length){swapIn(host,el('p','err',
      'No projects registered. Run: spine registry add <slug> --docs-dir <path>'));return}
    const counts=t.project_counts||{};
    const sel=document.getElementById('project');
    const todoSel=document.getElementById('todo-project');
    const keptProject=sel.value,keptTodoProject=todoSel.value;
    const slugs=j.projects.map(p=>p.slug);
    swapIn(sel,slugs.map(projectOption));
    swapIn(todoSel,[projectOption(''),...slugs.map(projectOption)]);
    swapIn(host,j.projects.map(p=>projectCard(p,counts[p.slug]||0)));
    if(keptProject)sel.value=keptProject;
    if(keptTodoProject)todoSel.value=keptTodoProject;
  }catch(e){swapIn(host,el('p','err','Could not reach the server: '+e.message))}
}

async function decide(id,accept){
  try{
    const r=await fetch('/api/decide',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'id='+encodeURIComponent(id)+'&accept='+(accept?'true':'false')});
    const j=await r.json();
    if(j.error){alert(j.error);return}
    await keepingScroll(()=>Promise.all([loadProposals(),loadProjects()]));
  }catch(e){alert('Could not decide: '+e.message)}
}

function proposalCard(p){
  const card=el('div','prop');
  card.append(el('h3',null,p.headline),el('div','why',p.rationale),
    el('div','where','appends to '+p.doc_path));
  const pre=document.createElement('pre');pre.textContent=p.body;card.append(pre);
  const row=el('div','decide');
  const yes=document.createElement('button');yes.type='button';yes.className='yes';
  yes.textContent='Accept';yes.addEventListener('click',()=>decide(p.proposal_id,true));
  const no=document.createElement('button');no.type='button';no.className='no';
  no.textContent='Reject';no.addEventListener('click',()=>decide(p.proposal_id,false));
  row.append(yes,no);card.append(row);
  return card;
}

async function refreshPendingTotal(){
  try{
    const [p,d]=await Promise.all([fetch('/api/proposals').then(r=>r.json()),
                                   fetch('/api/decisions').then(r=>r.json())]);
    setPendingCount((p.proposals||[]).length+(d.decisions||[]).length);
  }catch(e){}
}

let todoAttention=0,decisionsPending=0;

function updateTitle(){
  const total=todoAttention+decisionsPending+taskNeedsYou;
  document.title=total?'('+total+') spine':'spine';
}

function setPendingCount(n){
  decisionsPending=n;
  updateTitle();
  const badge=document.getElementById('pending');
  if(!badge)return;
  badge.textContent=n===1?'1 decision waiting on you':n+' decisions waiting on you';
  badge.hidden=n===0;
}

function decisionRow(d){
  const row=el('div','drow');
  row.append(el('span','dtitle',d.title),el('span','dproj',d.project_slug));
  const b=document.createElement('button');b.type='button';b.className='ackbtn';
  b.textContent='Got it';
  b.addEventListener('click',()=>keepingScroll(async()=>{
    await postForm('/api/ack',{id:d.entry_id});
    await loadDecisions();
    refreshPendingTotal();
  }));
  row.append(b);
  return row;
}

async function loadDecisions(){
  const host=document.getElementById('decisions');
  try{
    const r=await fetch('/api/decisions');const j=await r.json();
    if(j.error){swapIn(host,el('p','err',j.error));return}
    if(!j.decisions.length){
      swapIn(host,el('p','quiet','Nothing logged since you last looked.'));return}
    swapIn(host,j.decisions.map(decisionRow));
  }catch(e){swapIn(host,el('p','err','Could not reach the server: '+e.message))}
}

async function loadCollisions(){
  const host=document.getElementById('collisions');
  const card=document.getElementById('collisions-card');
  try{
    const r=await fetch('/api/collisions');const j=await r.json();
    const rows=j.collisions||[];
    card.hidden=!rows.length;
    swapIn(host,rows.map(c=>{
      const row=el('div','crow');
      row.append(el('div','cpath',c.path),
        el('div','cwho',c.left_session_id+' and '+c.right_session_id+' · '+c.project_slug));
      return row;
    }));
  }catch(e){card.hidden=false;swapIn(host,el('p','err',e.message))}
}

async function loadProposals(){
  const host=document.getElementById('proposals');
  try{
    const r=await fetch('/api/proposals');const j=await r.json();
    if(j.error){swapIn(host,el('p','err',j.error));return}
    refreshPendingTotal();
    if(!j.proposals.length){
      swapIn(host,el('p','quiet','Nothing waiting. Proposals appear after: spine facts observe, then spine propose generate.'));
      return;
    }
    swapIn(host,j.proposals.map(proposalCard));
  }catch(e){
    setPendingCount(0);
    swapIn(host,el('p','err','Could not reach the server: '+e.message));
  }
}

function postForm(path,fields){
  return fetch(path,{method:'POST',
    headers:{'Content-Type':'application/x-www-form-urlencoded'},
    body:new URLSearchParams(fields).toString()});
}

async function steer(id,action){
  try{
    const r=await postForm('/api/steer',{session:id,action:action});
    const j=await r.json();
    if(j.error){alert(j.error);return}
    await keepingScroll(()=>loadSessions());
  }catch(e){alert('Could not steer: '+e.message)}
}

function sessionRow(s){
  const row=el('div','srow '+s.state);
  row.append(el('span','sid',s.session_id),el('span','sintent',s.intent||'(no intent declared)'),
    el('span','sproj',(s.project_slugs||[]).join(',')||'—'));
  const acts=el('div','acts');
  [['redirect','Redirect'],['pause','Pause'],['resume','Resume'],['stop','Stop']]
    .forEach(([action,label])=>{
      const b=document.createElement('button');b.type='button';b.textContent=label;
      b.addEventListener('click',()=>{
        if(action==='redirect'){
          const body=prompt('Redirect '+s.session_id+' to:');
          if(!body)return;
          keepingScroll(async()=>{
            await postForm('/api/steer',{session:s.session_id,action:'redirect',body:body});
            await loadSessions();
          }).catch(e=>alert(e.message));
          return;
        }
        steer(s.session_id,action);
      });
      acts.append(b);
    });
  row.append(acts);
  return row;
}

async function loadSessions(){
  const host=document.getElementById('sessions');
  try{
    const r=await fetch('/api/sessions');const j=await r.json();
    if(j.error){swapIn(host,el('p','err',j.error));return}
    if(!j.sessions.length){
      swapIn(host,el('p','quiet','No sessions have reported. A session declares itself with: spine live declare --intent "..."'));
      return;
    }
    swapIn(host,j.sessions.map(sessionRow));
  }catch(e){swapIn(host,el('p','err','Could not reach the server: '+e.message))}
}

async function runPick(ev){
  ev.preventDefault();
  const out=document.getElementById('pickout');
  const slug=document.getElementById('project').value;
  const task=document.getElementById('task').value;
  try{
    const r=await fetch('/api/pick?project='+encodeURIComponent(slug)+
      '&task='+encodeURIComponent(task));
    const j=await r.json();
    if(j.error){swapIn(out,el('p','err',j.error));return}
    const ul=el('ul','picklist');
    j.chosen.forEach(d=>ul.append(pickRow(d,false)));
    j.dropped.forEach(d=>ul.append(pickRow(d,true)));
    swapIn(out,[el('p','reason',j.chosen.length+' selected · '+j.total_lines+
      ' lines · '+j.reason),ul]);
  }catch(e){swapIn(out,el('p','err','Selection failed: '+e.message))}
}

document.getElementById('pickform').addEventListener('submit',runPick);
document.getElementById('todoform').addEventListener('submit',addTodo);
document.getElementById('taskform').addEventListener('submit',addTask);
document.getElementById('tviews').addEventListener('click',ev=>{
  const b=ev.target.closest('[data-view]');if(b)setTodoView(b.dataset.view);
});
loadTasks();
loadTodos();
loadProjects();
loadSessions();
loadProposals();
loadDecisions();
loadCollisions();
"""


def render_page() -> str:
    """The whole dashboard: no external stylesheet, script, font, or image."""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{PAGE_TITLE}</title>
<style>{_STYLE}</style>
</head>
<body>
<div class="wrap">
  <header>
    <p class="eyebrow">project context</p>
    <h1>spine</h1>
    <p class="sub">What is due today, where each project stands, and what spine would load.</p>
    <a id="pending" class="pending" href="#proposals-card" hidden></a>
  </header>

  <section class="card" id="tasks-card">
    <div>
      <p class="eyebrow">what you asked for</p>
      <h2>Tasks</h2>
    </div>
    <form id="taskform" class="taskform">
      <input id="task-title" placeholder="what do you want done" aria-label="New task">
      <button type="submit">Add</button>
    </form>
    <div class="kgroups" id="taskgroups"><p class="quiet">Loading...</p></div>
    <p class="daytotals" id="taskstats"></p>
  </section>

  <section class="card" id="todos-card">
    <div>
      <p class="eyebrow">my days</p>
      <h2>Todo</h2>
    </div>
    <form id="todoform" class="todoform">
      <input id="todo-title" placeholder="what needs doing" aria-label="Todo">
      <input id="todo-due" placeholder="today / fri / 9/25" aria-label="Due">
      <select id="todo-project" aria-label="Project"></select>
      <select id="todo-priority" aria-label="Priority">
        <option>P0</option><option>P1</option><option selected>P2</option><option>P3</option>
      </select>
      <button type="submit">Add</button>
    </form>
    <div class="tviews" id="tviews" role="tablist" aria-label="Arrange todos">
      <button type="button" role="tab" data-view="all" aria-selected="false">All</button>
      <button type="button" role="tab" data-view="project" aria-selected="false">By project</button>
      <button type="button" role="tab" data-view="date" aria-selected="true">By date</button>
      <button type="button" role="tab" data-view="priority" aria-selected="false">By priority</button>
    </div>
    <div class="days" id="days"><p class="quiet">Loading...</p></div>
    <p class="daytotals" id="daytotals"></p>
  </section>

  <div id="projects"></div>

  <section class="card" id="proposals-card">
    <div>
      <p class="eyebrow">needs you</p>
      <h2>Proposed edits</h2>
    </div>
    <div id="proposals"><p class="quiet">Loading...</p></div>
  </section>

  <section class="card" id="decisions-card">
    <div>
      <p class="eyebrow">needs you</p>
      <h2>Decisions logged</h2>
    </div>
    <div id="decisions"><p class="quiet">Loading...</p></div>
  </section>

  <section class="card" id="collisions-card" hidden>
    <div>
      <p class="eyebrow">needs you</p>
      <h2>Sessions colliding</h2>
    </div>
    <div id="collisions"></div>
  </section>

  <section class="card">
    <div>
      <p class="eyebrow">running now</p>
      <h2>Sessions</h2>
    </div>
    <div id="sessions"><p class="quiet">Loading...</p></div>
  </section>

  <section class="card">
    <div>
      <p class="eyebrow">what would spine load</p>
      <h2>Selection preview</h2>
    </div>
    <form id="pickform">
      <select id="project" aria-label="Project"></select>
      <input id="task" placeholder="describe a task, e.g. fix the slow search page"
             aria-label="Task">
      <button type="submit">Preview</button>
    </form>
    <div id="pickout"></div>
  </section>

  <footer>
    Read-only. Refresh to re-read the corpora.
    Populate with <code>spine classify run</code> then <code>spine index build</code>.
  </footer>
</div>
<script>{_SCRIPT}</script>
</body>
</html>
"""
