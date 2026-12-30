"""The dashboard's single self-contained HTML document."""

from __future__ import annotations

from . import page_parts

PAGE_TITLE = "spine"

_STYLE = """
:root{
  --ground:#FBFBFA; --surface:#FFF; --rail:#F4F4F2; --sunk:#F4F4F2; --hover:#EEF3FE;
  --ink:#1D1D1B; --muted:#6B6A66; --faint:#9A9893; --rule:#E7E6E3; --rowrule:#F0EFEC;
  --accent:#2F6FDE; --ok:#1B7F45; --warn:#B86B00; --problem:#D6372B;
  --ok-soft:#E4F2EA; --warn-soft:#FFF4E0; --problem-soft:#FDECEA;
  --platform:#2F6FDE; --platform-bg:#E9F0FD; --workflow:#7A4FD6; --workflow-bg:#F1EBFC;
  --personal:#1F8A5B; --personal-bg:#E6F4EC;
  --urgent:#D6372B; --high:#E07A10; --normal:#8A8984; --low:#B9B8B3;
  --linear:#5E5AD8; --linear-bg:#EFEEFE;
  --mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace;
  --sans:-apple-system,BlinkMacSystemFont,"Inter","Segoe UI",Roboto,sans-serif;
  color-scheme:light;
}
:root[data-theme="dark"]{
  --ground:#111214; --surface:#17181B; --rail:#141518; --sunk:#1C1D21; --hover:#1F2740;
  --ink:#E6E8EB; --muted:#A0A6AE; --faint:#6D737B; --rule:#26282D; --rowrule:#202227;
  --accent:#7B93FF; --ok:#4CC27E; --warn:#E0A445; --problem:#EE6B61;
  --ok-soft:#12291D; --warn-soft:#2C2413; --problem-soft:#2E1719;
  --platform:#7BA2F0; --platform-bg:#1A2540; --workflow:#A88BF0; --workflow-bg:#251C3A;
  --personal:#5CC28E; --personal-bg:#14291E;
  --urgent:#EE6B61; --high:#F0A04B; --normal:#9A9893; --low:#5E5D59;
  --linear:#A3A0F5; --linear-bg:#23224A;
  color-scheme:dark;
}
*{box-sizing:border-box}
body{background:var(--ground);color:var(--ink);font:14px/1.45 var(--sans);margin:0;
  -webkit-font-smoothing:antialiased;display:grid;grid-template-columns:224px minmax(0,1fr)}
button,input,select{font:inherit;color:inherit}
:focus-visible{outline:2px solid var(--accent);outline-offset:1px;border-radius:4px}
[hidden]{display:none !important}
code{font-family:var(--mono);font-size:.85em;background:var(--sunk);padding:.1em .35em;border-radius:3px}

/* rail */
.rail{position:sticky;top:0;height:100vh;overflow-y:auto;background:var(--rail);
  border-right:1px solid var(--rule);padding:14px 10px;display:flex;flex-direction:column;gap:2px}
.brand{display:flex;align-items:center;justify-content:space-between;padding:0 8px 12px;font-weight:700}
.theme{font-size:12px;font-weight:500;color:var(--muted);background:none;
  border:1px solid var(--rule);border-radius:6px;padding:2px 8px;cursor:pointer}
.nav{display:flex;align-items:center;gap:8px;padding:6px 8px;border-radius:6px;border:0;
  background:none;color:var(--ink);font-size:13.5px;text-align:left;width:100%;cursor:pointer}
.nav:hover{background:var(--hover)}
.nav[aria-current="page"]{background:var(--hover);font-weight:600}
.nav .n{margin-left:auto;color:var(--faint);font-size:12px;font-variant-numeric:tabular-nums}
.nav .n.hot{background:var(--urgent);color:#fff;border-radius:9px;padding:0 7px;font-weight:600}
.railhead{font-size:11px;letter-spacing:.06em;color:var(--faint);text-transform:uppercase;
  padding:14px 8px 4px}
.pending{margin:4px 8px 6px;padding:.25rem .6rem;border-radius:999px;font-size:12px;
  background:var(--warn-soft);color:var(--warn);border:1px solid var(--warn);text-decoration:none}
.pending:hover{filter:brightness(1.08)}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;flex:none}
.dot.platform{background:var(--platform)} .dot.workflow{background:var(--workflow)}
.dot.personal{background:var(--personal)} .dot.none{background:var(--low)}

/* main and views */
.main{min-width:0;padding:0 0 80px}
.main.has-detail{margin-right:460px}
.top{position:sticky;top:0;z-index:2;background:var(--ground);border-bottom:1px solid var(--rule);
  padding:14px 24px 10px}
.title{display:flex;align-items:baseline;gap:10px}
.title h1{font-size:18px;margin:0}
.title .sub{color:var(--muted);font-size:13px}
.bar{display:flex;gap:8px;align-items:center;margin-top:10px;flex-wrap:wrap}
.seg{display:inline-flex;border:1px solid var(--rule);border-radius:7px;overflow:hidden;background:var(--surface)}
.seg button{border:0;background:none;padding:5px 10px;font-size:12.5px;color:var(--muted);cursor:pointer}
.seg button[aria-pressed="true"]{background:var(--ink);color:var(--ground)}
.lbl{font-size:12px;color:var(--faint)}
.content{padding:6px 24px 0}
form{display:flex;gap:6px;flex-wrap:wrap;align-items:stretch}
input,select{padding:6px 10px;border:1px solid var(--rule);border-radius:7px;background:var(--surface);
  font-size:13px}
input{flex:1;min-width:14rem}
button{padding:6px 12px;border-radius:7px;border:1px solid var(--accent);background:var(--accent);
  color:#fff;font-size:13px;font-weight:600;cursor:pointer}
button:hover{opacity:.92}
.bar form{margin-left:auto}
.bar form input{min-width:20rem}
.card{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:14px;
  display:flex;flex-direction:column;gap:10px;margin-top:14px}
.card h2{font-size:15px;margin:0}
.eyebrow{font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--faint);margin:0 0 4px}
.quiet{color:var(--faint);font-size:13px}
.err{color:var(--problem);font-size:13px}
.note{margin:22px 0 0;font-size:12px;color:var(--muted);border-left:3px solid var(--rule);padding:4px 10px}

/* task rows */
.group{margin-top:18px}
.gh{display:flex;align-items:center;gap:8px;font-weight:650;font-size:13.5px;padding:4px 0}
.gh .meta{font-weight:400;color:var(--muted);font-size:12.5px}
.gh .late{color:var(--problem)}
.subgh{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12.5px;color:var(--muted);
  padding:10px 0 3px 4px}
.subgh b{color:var(--ink);font-weight:600}
.row{display:grid;grid-template-columns:84px 44px minmax(0,1fr) auto auto auto 112px 130px minmax(72px,auto);
  align-items:center;gap:10px;padding:7px 8px;border-bottom:1px solid var(--rowrule);
  background:var(--surface);font-size:13.5px;cursor:pointer}
.row:hover{background:var(--hover)}
.row.sel{background:var(--hover);box-shadow:inset 3px 0 0 var(--accent)}
.row.stale .st{color:var(--warn)}
.kid{color:var(--faint);font-size:12px;font-variant-numeric:tabular-nums}
.ktitle{min-width:0}
.ktitle .t{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ktitle .said{display:block;color:var(--muted);font-size:12px;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.pri{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);white-space:nowrap}
.bars{display:inline-flex;gap:1.5px;align-items:flex-end;height:11px}
.bars i{width:3px;background:var(--rule);border-radius:1px}
.bars i:nth-child(1){height:5px}.bars i:nth-child(2){height:8px}.bars i:nth-child(3){height:11px}
.p-urgent{color:var(--urgent);font-weight:600}.p-urgent .bars i{background:var(--urgent)}
.p-high{color:var(--high)}.p-high .bars i{background:var(--high)}
.p-normal .bars i:nth-child(-n+2){background:var(--normal)}
.p-low .bars i:nth-child(1){background:var(--low)}
.chip{font-size:11.5px;border-radius:5px;padding:1px 7px;white-space:nowrap;text-decoration:none;
  display:inline-flex;gap:4px;align-items:center}
.a-platform{background:var(--platform-bg);color:var(--platform)}
.a-workflow{background:var(--workflow-bg);color:var(--workflow)}
.a-personal{background:var(--personal-bg);color:var(--personal)}
.a-none{border:1px dashed var(--rule);color:var(--faint)}
.proj{border:1px solid var(--rule);color:var(--muted)}
.adhoc{border:1px dashed var(--rule);color:var(--faint)}
.pcell{display:inline-flex;gap:5px;align-items:center}
[data-project]{cursor:pointer}
[data-project]:hover{color:var(--accent)}
.links{display:flex;gap:5px;overflow:hidden}
.lin{background:var(--linear-bg);color:var(--linear)}
.prc{background:var(--sunk);color:var(--ink)}
.missing{color:var(--faint);border:1px dashed var(--rule)}
.due{font-size:12px;white-space:nowrap;color:var(--muted);text-align:right}
.due.over{color:var(--problem);font-weight:600}.due.soon{color:var(--warn);font-weight:600}
.due.none{color:var(--faint)}
.st{font-size:12px;white-space:nowrap;display:flex;align-items:center;gap:5px}
.st.you{color:var(--urgent);font-weight:600}
.st .dot{background:var(--low)} .st.you .dot{background:var(--urgent)}
.st.work .dot{background:var(--ok)} .st.idea .dot{background:var(--rule)}
.acts{display:flex;gap:4px}
.acts button{padding:2px 8px;font-size:12px;font-weight:500;background:var(--surface);
  color:var(--muted);border:1px solid var(--rule)}
/* On a row a miss opens the task instead, so the button is a full-size target. */
.row .acts{justify-content:flex-end}
.row .acts button{padding:6px 14px;font-size:12.5px}
.acts button:hover{color:var(--ink);border-color:var(--accent)}
.acts button.main{color:var(--ink);border-color:var(--accent);font-weight:600}
.sev{font-size:10.5px;text-transform:uppercase;letter-spacing:.06em;padding:.1em .45em;border-radius:3px}
.sev.ok{background:var(--ok-soft);color:var(--ok)}
.sev.warn{background:var(--warn-soft);color:var(--warn)}
.sev.problem{background:var(--problem-soft);color:var(--problem)}
.stats{font-size:12px;color:var(--muted);margin-top:14px}

/* task detail panel */
.detail{position:fixed;top:0;right:0;bottom:0;width:460px;background:var(--surface);
  border-left:1px solid var(--rule);overflow-y:auto;z-index:3}
.dhead{position:sticky;top:0;background:var(--surface);border-bottom:1px solid var(--rule);
  padding:14px 18px;display:flex;flex-direction:column;gap:8px;z-index:1}
.dline{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;color:var(--faint)}
.dclose{margin-left:auto;background:none;border:0;color:var(--faint);font-size:18px;padding:0 4px}
.dhead h2{font-size:17px;line-height:1.35;margin:0}
.dstatus{font-size:13px;color:var(--muted)}
.kbody{padding:8px 18px 40px;display:flex;flex-direction:column;gap:12px}
.kbody pre{margin:0;padding:8px 10px;background:var(--sunk);border-radius:6px;
  font:12px/1.5 var(--mono);white-space:pre-wrap;overflow-x:auto}
.kfold>summary{font-size:12px;font-weight:600;color:var(--muted);cursor:pointer}
.kfold[open]>summary{margin-bottom:6px}
.kfacts{font-size:12px;color:var(--muted);display:flex;gap:12px;flex-wrap:wrap;word-break:break-all}
.kfacts a{color:var(--accent)}
.kreply input{min-width:0}
.brief{border-left:3px solid var(--rule);padding:4px 0 4px 10px;display:flex;flex-direction:column;
  gap:6px;margin-top:8px}
.brief.req{border-left-color:var(--urgent)}
.brief .acts{display:flex;gap:6px;flex-wrap:wrap}

/* projects */
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px;margin-top:14px}
.pcard{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:14px;
  display:flex;flex-direction:column;gap:6px}
.pcard h3{margin:0;font-size:15px;display:flex;align-items:center;gap:8px}
.pcard h3 .chip{margin-left:auto}
.pline{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:12.5px;color:var(--muted)}
.prog{height:6px;background:var(--rule);border-radius:3px;overflow:hidden;margin:4px 0}
.prog i{display:block;height:100%;background:var(--ok)}
.pnext{font-size:12.5px;border-top:1px solid var(--rowrule);padding-top:6px}
.pnext div{display:flex;justify-content:space-between;gap:8px;padding:2px 0;cursor:pointer}
.pnext div:hover{color:var(--accent)}
.pnext span:first-child{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.chips{display:flex;gap:6px;flex-wrap:wrap}
.needs{color:var(--warn);font-weight:600}
.plan{background:var(--sunk);border-radius:6px;padding:10px 12px;display:flex;flex-direction:column;gap:6px}
.pheadline{font-weight:600}
.pbar{height:6px;background:var(--rule);border-radius:999px;overflow:hidden}
.pfill{height:100%;background:var(--ok)}
.pcount{font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}
.pblocked{font-size:12.5px;color:var(--problem)}
.decisions{display:flex;flex-direction:column;gap:3px}
.decision{display:flex;gap:6px;font-size:13px;cursor:help}
.dbullet{color:var(--faint)} .dmore{font-size:12px;color:var(--faint)}
.corpus>summary{font-size:12px;color:var(--muted);cursor:pointer}
.corpus>*+*{margin-top:8px}
.metrics{display:flex;flex-wrap:wrap;gap:18px}
.metric{display:flex;flex-direction:column}
.metric .v{font-size:16px;font-weight:600;font-variant-numeric:tabular-nums}
.metric .k{font-size:11px;color:var(--faint);text-transform:uppercase;letter-spacing:.06em}
.tallies{display:flex;flex-wrap:wrap;gap:5px}
.tally{font-size:11.5px;background:var(--sunk);color:var(--muted);padding:1px 6px;border-radius:4px}
.findings{display:flex;flex-direction:column;gap:6px;margin:0;padding:0;list-style:none}
.finding{display:flex;gap:8px;font-size:13px}
.finding .detail-text{color:var(--muted);font-size:12.5px}
.ids{font-family:var(--mono);font-size:11px;color:var(--faint);word-break:break-all}
.spark{display:flex;align-items:center;gap:8px;color:var(--accent)}
.spark svg{width:200px;height:28px}
.sparklabel{font-size:12px;color:var(--muted)}

/* todos */
.tviews{display:flex;border-bottom:1px solid var(--rule)}
.tviews button{background:none;color:var(--muted);border:0;border-bottom:2px solid transparent;
  border-radius:0;padding:6px 12px;font-size:12.5px;font-weight:500}
.tviews button[aria-selected="true"]{color:var(--ink);border-bottom-color:var(--accent)}
.days{display:flex;flex-direction:column;gap:12px}
.daygroup{display:flex;flex-direction:column;gap:3px}
.dayhead{display:flex;gap:8px;align-items:baseline;border-bottom:1px solid var(--rule);padding-bottom:3px}
.dayname{font-size:13px;font-weight:600}
.daygroup.is-overdue .dayname,.daygroup.is-p0 .dayname{color:var(--problem)}
.daygroup.is-today .dayname{color:var(--accent)}
.daygroup.is-p1 .dayname{color:var(--warn)}
.daycount{font-size:12px;color:var(--faint)}
.dayempty{font-size:12px;color:var(--faint)}
.trow{display:flex;gap:8px;align-items:center;padding:5px 6px;border-radius:6px}
.trow:hover{background:var(--hover)}
.trow.is-done{opacity:.5}.trow.is-done .ttitle{text-decoration:line-through}
.tbox{width:1rem;height:1rem;margin:0;flex:none;min-width:0;accent-color:var(--accent)}
.ttitle{flex:1;font-size:13.5px}
.tproj{font-size:11.5px;border:1px solid var(--rule);border-radius:5px;padding:0 6px;color:var(--muted)}
.tpri{padding:1px 4px;font-size:11.5px;font-weight:600;flex:none}
.tpri.P0{color:var(--problem)} .tpri.P1{color:var(--warn)}
.tdue{font-size:12px;color:var(--faint)} .tdue.late{color:var(--problem)}
.tmove{padding:2px 6px;font-size:12px;font-weight:500;background:none;color:var(--faint);border:1px solid transparent}
.tmove:hover{color:var(--ink);border-color:var(--rule)}
.daytotals{font-size:12px;color:var(--muted)} .daytotals .late{color:var(--problem);font-weight:600}
.todoform input#todo-due{flex:0 0 9rem;min-width:0}
.todoform select{flex:0 0 auto}

/* review, sessions, preview */
.prop{border:1px solid var(--rule);border-left:3px solid var(--accent);border-radius:6px;
  padding:10px 12px;display:flex;flex-direction:column;gap:6px}
.prop h3{font-size:14px;margin:0}
.prop .why{font-size:13px;color:var(--muted)}
.prop .where{font-family:var(--mono);font-size:11px;color:var(--faint);word-break:break-all}
.prop pre{margin:0;padding:8px 10px;background:var(--sunk);border-radius:6px;font:12px/1.5 var(--mono);
  white-space:pre-wrap;overflow-x:auto}
.prop details>summary{font-size:12px;color:var(--muted);cursor:pointer}
.decide{display:flex;gap:6px}
.decide .no{background:var(--surface);color:var(--muted);border-color:var(--rule)}
.drow,.srow{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:7px 8px;
  border-bottom:1px solid var(--rowrule)}
.dtitle,.sintent{flex:1;font-size:13.5px;min-width:12rem}
.dproj,.sproj,.sid{font-size:12px;color:var(--faint)}
.ackbtn{padding:2px 8px;font-size:12px;font-weight:500;background:var(--surface);color:var(--muted);border-color:var(--rule)}
.srow.paused .sid{color:var(--warn)} .srow.stopped .sid{color:var(--problem)}
.crow{padding:6px 8px;background:var(--problem-soft);border-radius:6px;border-left:3px solid var(--problem)}
.cpath{font-family:var(--mono);font-size:12px;font-weight:600}
.cwho{font-size:12px;color:var(--muted)}
.picklist{display:flex;flex-direction:column;gap:3px;margin:0;padding:0;list-style:none}
.pickrow{display:flex;gap:10px;align-items:baseline;font-size:12.5px;padding:4px 6px;background:var(--sunk);border-radius:4px}
.pickrow.cut{opacity:.55;background:none;border:1px dashed var(--rule)}
.pickrow .doc{font-family:var(--mono);flex:1;word-break:break-all}
.pickrow .grp,.pickrow .ln{font-size:11px;color:var(--faint)}
.reason{font-size:12px;color:var(--muted)}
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

// A read the server never answers gives up after this long, so the next read can go out.
const READ_TIMEOUT_MS=15*1000;
const readJson=path=>fetch(path,{signal:AbortSignal.timeout(READ_TIMEOUT_MS)}).then(r=>r.json());

function postForm(path,fields){
  return fetch(path,{method:'POST',
    headers:{'Content-Type':'application/x-www-form-urlencoded'},
    body:new URLSearchParams(fields).toString()});
}

// ---- shell: theme, one view at a time, the shared counts ------------------------------------
const THEME_KEY='spine.theme',VIEW_STATE_KEY='spine.view';
const themeButton=document.getElementById('theme');
function setTheme(theme){
  document.documentElement.dataset.theme=theme;
  themeButton.textContent=theme==='dark'?'Light':'Dark';
}
themeButton.addEventListener('click',()=>{
  const next=document.documentElement.dataset.theme==='dark'?'light':'dark';
  setTheme(next);try{localStorage.setItem(THEME_KEY,next)}catch(e){}
});
let savedTheme=null;try{savedTheme=localStorage.getItem(THEME_KEY)}catch(e){}
setTheme(savedTheme||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'));

// Task filters live on the tasks view; every other rail entry names a view.
let shownView='tasks',taskFilter='all';
function showView(name,filter){
  shownView=name;if(filter)taskFilter=filter;
  document.querySelectorAll('.view').forEach(v=>v.hidden=v.id!=='view-'+name);
  document.querySelectorAll('.nav').forEach(b=>b.setAttribute('aria-current',
    b.dataset.show===name&&(name!=='tasks'||b.dataset.filter===taskFilter)?'page':'false'));
  try{localStorage.setItem(VIEW_STATE_KEY,JSON.stringify([shownView,taskFilter]))}catch(e){}
  // An open panel is read again from the rows this view has, so a row only another view had
  // closes it rather than staying on screen.
  if(name==='tasks'){renderTasks();if(selectedTask)renderTaskPanel()}else closeTask();
}
document.getElementById('rail').addEventListener('click',ev=>{
  const b=ev.target.closest('[data-show]');if(b)showView(b.dataset.show,b.dataset.filter);
});
// A link to a section anywhere (the pending badge) opens the view that holds it.
function showViewHolding(id){
  const target=id&&document.getElementById(id);const holder=target&&target.closest('.view');
  holder?showView(holder.id.replace('view-','')):showView('tasks','all');
}
window.addEventListener('hashchange',()=>showViewHolding(location.hash.slice(1)));

function setCount(id,n,hot){
  const node=document.getElementById(id);if(!node)return;
  node.textContent=n?String(n):'';node.classList.toggle('hot',!!(hot&&n));
}

// The page title and the menu-bar badge show the same number: attention_count from
// /api/todos, which is todos due or late plus tasks waiting on you.
let attentionCount=0,decisionsPending=0;
function updateTitle(){
  document.title=attentionCount?'('+attentionCount+') spine':'spine';
}

// ---- dates and labels -----------------------------------------------------------------------
const DAY_MS=86400000,SOON_DAYS=3,WEEK_DAYS=6;
function todayIso(){const d=new Date();d.setMinutes(d.getMinutes()-d.getTimezoneOffset());
  return d.toISOString().slice(0,10)}
function daysUntil(iso){
  if(!iso)return null;
  const [y,m,d]=iso.split('-').map(Number),[ty,tm,td]=todayIso().split('-').map(Number);
  return Math.round((Date.UTC(y,m-1,d)-Date.UTC(ty,tm-1,td))/DAY_MS);
}
function shortDate(iso,withDay){const [y,m,d]=iso.split('-').map(Number);
  return new Date(y,m-1,d).toLocaleDateString([],withDay?{weekday:'short',month:'short',day:'numeric'}:{month:'short',day:'numeric'})}
function dueLabel(iso){
  const n=daysUntil(iso);
  if(n===null)return ['no date','none'];
  if(n<0)return [(-n)+'d overdue','over'];
  if(n===0)return ['due today','over'];
  if(n===1)return ['due tomorrow','soon'];
  if(n<=SOON_DAYS)return ['due '+shortDate(iso,true),'soon'];
  return ['due '+shortDate(iso,true),''];
}
const AREAS=['platform','workflow','personal'];
const AREA_NAMES={platform:'Platform work',workflow:'My workflow',personal:'Personal','':'No area'};
const TASK_PRIORITIES=['urgent','high','normal','low'];
const PRIORITY_NAMES={urgent:'Urgent',high:'High',normal:'Normal',low:'Low','':'No priority'};
const priorityRank=p=>{const i=TASK_PRIORITIES.indexOf(p);return i<0?TASK_PRIORITIES.length:i};
const dueRank=t=>{const n=daysUntil(t.due);return n===null?Infinity:n};

function priorityCell(p){
  const box=el('span','pri p-'+(p||'none'));const bars=el('span','bars');
  bars.append(el('i'),el('i'),el('i'));box.append(bars,el('span',null,PRIORITY_NAMES[p||'']));
  return box;
}
function areaChip(a){return el('span','chip a-'+(a||'none'),AREA_NAMES[a||''])}
function dueCell(iso){const [text,tone]=dueLabel(iso);return el('span','due '+tone,text)}

// ---- the task board -------------------------------------------------------------------------
// Rows come from /api/tasks, the same data as `spine taskboard --json`.
let boardData={groups:[],projects:[]},selectedTask=null;
// What a page part adds: rows the task panel can open, chips beside a row's project,
// blocks in the task panel, what to redraw when the selection changes, what to refetch
// after a task write.
const pageHooks={rows:[],chips:[],where:[],panel:[],redraw:[],reload:[]};
let groupBy='area',sortBy='due';
const TASK_GO_STEPS=['saved','card_ready'];
const TASK_CLOSED_STEPS=['done','dropped'];
// A run has stopped and the task waits on Chris.
const TASK_RESTING_STEPS=['needs_you','in_review'];
const TASK_WORKING_STEPS=['go','working'];
// Lines of a long section shown before the rest folds away.
const TASK_SHOWN_LINES=8;
const NO_TICKET='no ticket',NO_PR='no PR',AD_HOC='ad hoc';
const TASK_REPLY_HINT='send more to this task: a correction, an answer, extra context';
// Typed into a task's reply box and not sent yet, by task id, so a board reload keeps it.
const taskDrafts=new Map();

function taskButton(label,run){
  const b=document.createElement('button');b.type='button';b.textContent=label;
  b.addEventListener('click',ev=>{ev.preventDefault();ev.stopPropagation();run()});
  return b;
}

async function taskAct(path,fields){
  try{
    const j=await postForm(path,fields).then(r=>r.json());
    if(j.error){alert(j.error);return false}
    await keepingScroll(()=>Promise.all([loadTasks(),loadTodos(),...pageHooks.reload.map(f=>f())]));
    return true;
  }catch(e){alert(e.message);return false}
}

const taskSetState=(t,action)=>()=>taskAct('/api/task/state',{id:t.id,action:action});

// The buttons that move a task on, shown on its row and atop its panel so nothing has to be
// opened to find them. The first one is the step the task is waiting for.
function taskMainActions(t){
  const acts=el('span','acts'),add=(label,run)=>acts.append(taskButton(label,run));
  // updated_at and card_mark let the server refuse a Go when the card is not the one shown.
  if(t.step==='card_ready'||(t.step==='saved'&&t.card)){
    add('Go',()=>taskAct('/api/task/go',{id:t.id,updated_at:t.updated_at,card_mark:t.card_mark}));
    // A required question is answered before go; the server refuses it too.
    if((t.briefs||[]).some(b=>b.required)){
      acts.lastChild.disabled=true;acts.lastChild.title='answer the required question first'}
  }
  // Work the rule started, with a reply the rule no longer covers: Go resumes it.
  if(t.decided&&t.decided.go_to_resume)
    add('Go',()=>taskAct('/api/task/go',{id:t.id,updated_at:t.updated_at,card_mark:t.card_mark}));
  if(t.step==='suggested'){add('Keep',taskSetState(t,'keep'));add('Discard',taskSetState(t,'discard'))}
  if(t.held_commit&&TASK_RESTING_STEPS.includes(t.step)){
    add('Push',()=>taskAct('/api/task/say',{id:t.id,text:'push'}));
    acts.lastChild.title='push commit '+t.held_commit+' and open the draft pull request';
  }
  if(TASK_RESTING_STEPS.includes(t.step))add('Done',taskSetState(t,'done'));
  if(acts.firstChild)acts.firstChild.className='main';
  return acts.firstChild?acts:null;
}

// The rest, at the foot of the panel.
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

// Waiting on you with no question on file: say so, and show what the agent left as missing.
function taskAskless(missing){
  const box=el('div');
  box.append(el('p','eyebrow',''),el('pre',null,missing||'Nothing recorded as missing either.'));
  box.firstChild.append(el('span','sev problem','no question asked'),
    document.createTextNode(' what the agent says is missing'));
  return box;
}

// A section shut until asked for: background, not what the task is waiting on.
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

// Where a task stands, in words Chris reads at a glance. Steps that run use the status clause,
// which names the run; the rest say plainly what has and has not happened.
const TASK_STEP_PHRASES={suggested:'Suggested, not kept yet.',saved:'Saved, no plan yet.',
  card_ready:'Plan written, not started.',needs_you:'Stopped, waiting on you.',
  in_review:'Finished, waiting on your review.',done:'Done.',dropped:'Dropped.'};
const TASK_RUNNING_STEPS=['go','working'];

function taskWhere(t){
  let head=TASK_STEP_PHRASES[t.step]||t.status;
  if(t.step==='saved'&&t.card)head=TASK_STEP_PHRASES.card_ready;
  if(TASK_RUNNING_STEPS.includes(t.step))head=t.status;
  return taskClipped("where it's at",[head,t.result].filter(Boolean).join('\\n\\n'));
}

// What the next move needs from Chris: the action, then every question, numbered so he can
// answer by number. Before go, the card's open questions count: Go takes their defaults.
function taskNeeds(t){
  const asks=(t.questions||[]).slice();
  const beforeGo=TASK_GO_STEPS.includes(t.step);
  const cardAsks=beforeGo?(t.card_questions||[]):[];
  let action='';
  if(t.step==='card_ready'||(t.step==='saved'&&t.card))
    action=cardAsks.length?'Say Go to start. Go takes the default in each answer below; '+
      'send a correction to change one.':'Say Go to start, or send a correction first.';
  else if(t.step==='saved')action=t.preparing?'Nothing: the card is being written now.':
    'Nothing yet: the card gets written in the background.';
  else if(t.step==='suggested')action='Keep or discard.';
  else if(t.held_commit&&TASK_RESTING_STEPS.includes(t.step))
    action='Say Push to push commit '+t.held_commit+' and open the draft pull request.';
  else if(t.step==='in_review')
    action=t.pr?'Review the pull request, then Done.':'Read the result, then Done.';
  else if(t.step==='needs_you'&&!asks.length)return taskAskless(t.missing);
  else if(asks.length)action='Answer below.';
  const briefs=t.briefs||[];
  const listed=cardAsks.map((q,i)=>(i+1)+'. '+q).join('\\n\\n');
  const text=[action,listed].filter(Boolean).join('\\n\\n');
  const box=taskSection('needs you',text||(briefs.length?'Answer below.':'Nothing right now.'));
  briefs.forEach(b=>box.append(taskBrief(t,b)));
  return box;
}

// One question as a brief of at most seven lines, then one click per answer it offers, or a
// typed answer. The revision lets the server refuse an answer to a question that changed.
const briefDrafts=new Map();
function taskBrief(t,b){
  const box=el('div','brief'+(b.required?' req':''));
  box.append(el('pre',null,(b.lines||[b.question]).join('\\n')));
  const send=text=>taskAct('/api/task/answer',{id:t.id,brief:b.id,rev:b.rev,text:text});
  const acts=el('div','acts');
  const picks=[...new Set([b.recommendation,...(b.options||[])].filter(Boolean))];
  picks.forEach(p=>acts.append(taskButton((p===b.recommendation?'Accept: ':'')+p,()=>send(p))));
  const form=el('form','kreply');form.dataset.briefFor=t.id+' '+b.id;
  const answerBox=document.createElement('input');answerBox.placeholder='or type an answer';
  answerBox.setAttribute('aria-label','Answer to '+b.question);
  // A draft belongs to the version typed against: a changed question starts empty.
  const key=t.id+' '+b.id+' '+b.rev;answerBox.value=briefDrafts.get(key)||'';
  answerBox.addEventListener('input',()=>{
    answerBox.value?briefDrafts.set(key,answerBox.value):briefDrafts.delete(key)});
  const answer=document.createElement('button');answer.type='submit';answer.textContent='Answer';
  form.append(answerBox,answer);
  form.addEventListener('submit',async ev=>{
    ev.preventDefault();const text=answerBox.value.trim();
    if(text&&await send(text))briefDrafts.delete(key)});
  box.append(acts,form);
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
  return taskFold('messages ('+lines.length+')',lines.join('\\n'));
}

// One line to send the task more: Enter or Send posts it, and the draft survives a reload.
function taskReply(t){
  // A task the rule closed takes a reply, which reopens it.
  if(TASK_CLOSED_STEPS.includes(t.step)&&!(t.decided&&t.decided.closed))return null;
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
  [['pr',t.pr&&!(t.links||[]).length?t.pr:''],['ticket',t.ticket],['branch',t.branch],
   ['worktree',t.worktree],['kind',t.kind],['size',t.size],['machine',t.machine]]
    .filter(([,v])=>v).forEach(([k,v])=>facts.append(el('span',null,k+' '+v)));
  return facts;
}

// Whose move it is, in two or three words; the full status sentence is the tooltip.
function taskState(t){
  if(t.preparing)return ['Preparing card','work'];
  if(t.waiting_on_you)return [t.step==='in_review'?'Ready to accept':'Waiting on you','you'];
  if(TASK_WORKING_STEPS.includes(t.step))return ['Agent working','work'];
  if(TASK_RESTING_STEPS.includes(t.step))return ['You replied','work'];
  if(t.step==='suggested')return ['Suggested','idea'];
  if(t.step==='done')return ['Done','work'];
  return [t.card?'Ready to start':'Not started',''];
}

function linkChips(t){
  const box=el('span','links');
  if(t.ticket)box.append(el('span','chip lin','◆ '+t.ticket));
  const prs=(t.links||[]);
  prs.forEach(l=>{const a=document.createElement('a');a.className='chip prc';a.href=l.url;
    a.target='_blank';a.rel='noopener';a.textContent='⎇ '+(l.url.split('/').pop()||l.label);
    a.addEventListener('click',ev=>ev.stopPropagation());box.append(a)});
  if(!prs.length&&t.pr)box.append(el('span','chip prc','⎇ '+t.pr));
  if(!t.ticket)box.append(el('span','chip missing',NO_TICKET));
  if(!prs.length&&!t.pr)box.append(el('span','chip missing',NO_PR));
  return box;
}

function projectNamed(slug){return (boardData.projects||[]).find(p=>p.slug===slug)}

function taskRow(t){
  const row=el('div','row'+(t.stale?' stale':'')+(selectedTask===t.id?' sel':''));
  row.tabIndex=0;row.setAttribute('role','button');row.dataset.task=t.id;
  // A suggestion shows the sentence it came from: its title is a guess.
  const startsOpen=t.step==='suggested';
  const title=el('span','ktitle');title.append(el('span','t',t.title));
  if(startsOpen&&t.request)title.append(el('span','said',t.request));
  const project=projectNamed(t.goal);
  const projectChip=t.goal?el('span','chip proj',project?project.name:t.goal):el('span','chip adhoc',AD_HOC);
  if(t.goal)projectChip.dataset.project=t.goal;
  const projectCell=el('span','pcell');
  projectCell.append(projectChip,...pageHooks.chips.map(f=>f(t)).filter(Boolean));
  const [stateText,stateTone]=taskState(t);
  const state=el('span','st '+stateTone);state.title=t.status;
  state.append(el('span','dot'),el('span',null,stateText));
  row.append(priorityCell(t.priority),el('span','kid',t.id),title,areaChip(t.area),projectCell,
    linkChips(t),dueCell(t.due),state,taskMainActions(t)||el('span'));
  row.addEventListener('click',()=>openTask(t.id));
  row.addEventListener('keydown',ev=>{if(ev.key==='Enter')openTask(t.id)});
  return row;
}

// ---- which rows a rail entry shows, and how they are grouped -----------------------------
const DONE_GROUP='done_this_week';
const openRows=()=>(boardData.groups||[]).filter(g=>g.key!==DONE_GROUP).flatMap(g=>g.tasks);
const doneRows=()=>((boardData.groups||[]).find(g=>g.key===DONE_GROUP)||{tasks:[]}).tasks;
const TASK_FILTERS={
  all:{title:'All open',rows:()=>openRows()},
  you:{title:'Waiting on me',rows:()=>openRows().filter(t=>t.waiting_on_you)},
  week:{title:'Due this week',rows:()=>openRows().filter(t=>t.due&&daysUntil(t.due)<=WEEK_DAYS)},
  platform:{title:'Platform work',rows:()=>openRows().filter(t=>t.area==='platform')},
  workflow:{title:'My workflow',rows:()=>openRows().filter(t=>t.area==='workflow')},
  personal:{title:'Personal',rows:()=>openRows().filter(t=>t.area==='personal')},
  none:{title:'No area',rows:()=>openRows().filter(t=>!t.area)},
  done:{title:'Done this week',rows:()=>doneRows()},
};
const SORTERS={
  due:(a,b)=>dueRank(a)-dueRank(b)||priorityRank(a.priority)-priorityRank(b.priority),
  priority:(a,b)=>priorityRank(a.priority)-priorityRank(b.priority)||dueRank(a)-dueRank(b),
};
const DUE_BUCKETS=[['Overdue',n=>n!==null&&n<0],['Today',n=>n===0],
  ['This week',n=>n!==null&&n>0&&n<=WEEK_DAYS],['Later',n=>n!==null&&n>WEEK_DAYS],['No date',n=>n===null]];

function groupBox(head,rows){const box=el('div','group');box.append(head,...rows.map(taskRow));return box}
function groupHead(label,count,extra){
  const head=el('div','gh');head.append(...(extra||[]),el('span',null,label),el('span','meta',String(count)));
  return head;
}

function projectHead(slug,rows){
  const line=el('div','subgh');
  if(!slug){line.append(el('b',null,'Ad hoc'),el('span',null,'· not part of a project'));return line}
  const p=projectNamed(slug);
  const name=el('b',null,p?p.name:slug);name.dataset.project=slug;
  line.append(name,el('span',null,'· project'));
  if(p&&p.priority)line.append(priorityCell(p.priority));
  if(p&&p.target){const [text,tone]=dueLabel(p.target);
    line.append(el('span','due '+tone,'target '+shortDate(p.target)+' ('+text.replace('due ','')+')'))}
  if(p)line.append(el('span',null,p.done+' of '+(p.open+p.done)+' done'));
  if(p&&p.linear_project)line.append(el('span','chip lin','◆ '+p.linear_project));
  return line;
}

function areaGroups(rows){
  return [...AREAS,''].map(area=>{
    const inArea=rows.filter(t=>(t.area||'')===area);if(!inArea.length)return null;
    const waiting=inArea.filter(t=>t.waiting_on_you).length;
    const late=inArea.filter(t=>t.due&&daysUntil(t.due)<=0).length;
    const head=el('div','gh');head.append(el('span','dot '+(area||'none')),el('span',null,AREA_NAMES[area]));
    const meta=el('span','meta',inArea.length+(shownFilterIsDone()?' done':' open')+
      (waiting?' · '+waiting+' waiting on you':''));
    if(late&&!shownFilterIsDone())meta.append(el('span','late',' · '+late+' due today or overdue'));
    head.append(meta);
    const box=el('div','group');box.append(head);
    const slugs=[...new Set(inArea.map(t=>t.goal||''))].sort((x,y)=>(x==='')-(y===''));
    slugs.forEach(slug=>{const own=inArea.filter(t=>(t.goal||'')===slug);
      box.append(projectHead(slug,own),...own.map(taskRow))});
    return box;
  }).filter(Boolean);
}
const shownFilterIsDone=()=>taskFilter==='done';

function renderTasks(){
  const spec=TASK_FILTERS[taskFilter]||TASK_FILTERS.all;
  const rows=spec.rows().slice().sort(SORTERS[sortBy]);
  document.getElementById('task-heading').textContent=spec.title;
  document.getElementById('task-sub').textContent=rows.length+' tasks';
  let groups;
  if(groupBy==='due')groups=DUE_BUCKETS.map(([label,test])=>{
    const r=rows.filter(t=>test(daysUntil(t.due)));return r.length?groupBox(groupHead(label,r.length),r):null});
  else if(groupBy==='priority')groups=[...TASK_PRIORITIES,''].map(p=>{
    const r=rows.filter(t=>(t.priority||'')===p);
    return r.length?groupBox(groupHead(PRIORITY_NAMES[p],r.length,[priorityCell(p).firstChild]),r):null});
  else groups=areaGroups(rows);
  groups=(groups||[]).filter(Boolean);
  swapIn(document.getElementById('taskgroups'),
    groups.length?groups:el('p','quiet',taskFilter==='you'?'Nothing is waiting on you.':'Nothing here.'));
}

function bindSegments(id,apply){
  document.getElementById(id).addEventListener('click',ev=>{
    const b=ev.target.closest('button');if(!b)return;
    document.querySelectorAll('#'+id+' button').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));
    apply(b.dataset.value);renderTasks();
  });
}
bindSegments('groupby',v=>groupBy=v);
bindSegments('sortby',v=>sortBy=v);

function taskCounts(){
  Object.keys(TASK_FILTERS).forEach(k=>setCount('n-'+k,TASK_FILTERS[k].rows().length,k==='you'));
  setCount('n-projects',(boardData.projects||[]).length);
  document.getElementById('nav-none').hidden=!TASK_FILTERS.none.rows().length;
}

function taskStats(j){
  const shares=(j.feedback_by_kind||[]).map(k=>k.kind+' '+k.unchanged+'/'+k.accepted);
  const parts=['cards accepted without changes: '+(shares.join(', ')||'none yet'),
    'tiny '+(j.tiny_count||0),'no card '+(j.waived_count||0)];
  if((j.problems||[]).length)parts.push(j.problems.length+' unreadable task or registry files');
  return parts.join('  ·  ');
}

// ---- the task panel -------------------------------------------------------------------------
// A view's own rows come first: they are the ones on screen, and the ones the click was on.
function findTask(id){
  return [...pageHooks.rows.flatMap(f=>f()),...openRows(),...doneRows()].find(t=>t.id===id);
}

function openTask(id){
  selectedTask=id;renderTaskPanel();renderTasks();pageHooks.redraw.forEach(f=>f());
}
function closeTask(){
  selectedTask=null;document.getElementById('detail').hidden=true;
  document.getElementById('main').classList.remove('has-detail');
  if(shownView==='tasks')renderTasks();
  pageHooks.redraw.forEach(f=>f());
}
document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&selectedTask)closeTask()});

function renderTaskPanel(){
  const panel=document.getElementById('detail');
  const t=selectedTask&&findTask(selectedTask);
  if(!t){if(selectedTask)closeTask();return}
  const head=el('div','dhead');
  const line=el('div','dline');
  line.append(el('span',null,t.id),priorityCell(t.priority),areaChip(t.area),dueCell(t.due));
  if(t.goal)line.append(el('span','chip proj',(projectNamed(t.goal)||{}).name||t.goal));
  if(t.stale)line.append(el('span','sev warn','stale'));
  const close=taskButton('×',closeTask);close.className='dclose';close.title='Close (Esc)';
  line.append(close);
  head.append(line,el('h2',null,t.title),el('div','dstatus',t.status+(t.age?' · updated '+t.age:'')));
  const main=taskMainActions(t);
  if(main)head.append(main);
  const body=el('div','kbody');
  // Three things first, always open: the problem, where it is at, what it needs from Chris.
  // The reply box sits under them, since that is where an answer goes. The rest folds away.
  [taskSection('problem',t.problem),
   taskWhere(t),
   ...pageHooks.where.map(f=>f(t)),
   taskNeeds(t),
   taskReply(t),
   taskMessages(t),
   taskFold('card',t.card),
   // With no card yet, what was typed is the task, so it stays open.
   (t.card?taskFold:taskSection)(taskSaidLabel(t),t.request),
   ...(t.result_files||[]).map(f=>taskFold('file · '+f.name,f.text||f.path)),
   t.step==='needs_you'&&!(t.questions||[]).length?null:taskFold('what is missing',t.missing),
   ...pageHooks.panel.map(f=>f(t))]
    .filter(Boolean).forEach(n=>body.append(n));
  body.append(taskFacts(t),taskActions(t));
  swapIn(panel,[head,body]);
  panel.hidden=false;
  document.getElementById('main').classList.add('has-detail');
}

// An answer is drawn unless a newer one already was, so an older board never replaces a newer
// one; an error is shown only for the latest request, and never hides a board that arrives.
let tasksLoad=0,tasksShown=0;
async function loadTasks(){
  const host=document.getElementById('taskgroups');
  const stats=document.getElementById('taskstats');
  const load=++tasksLoad;
  try{
    const j=await readJson('/api/tasks');
    if(j.error){if(load===tasksLoad&&load>tasksShown)boardFailed(host,j.error);return}
    if(load<tasksShown)return;
    tasksShown=load;
    boardData=j;boardError='';
    // Rebuilding the panel drops the focus; put it back in the reply box being typed in.
    const typing=document.activeElement&&document.activeElement.closest?
      document.activeElement.closest('[data-reply-for],[data-brief-for]'):null;
    renderTasks();
    if(selectedTask)renderTaskPanel();
    const again=typing&&document.querySelector(typing.dataset.replyFor?
      '#detail [data-reply-for="'+CSS.escape(typing.dataset.replyFor)+'"] input':
      '#detail [data-brief-for="'+CSS.escape(typing.dataset.briefFor||'')+'"] input');
    if(again)again.focus({preventScroll:true});
    stats.textContent=taskStats(j);
    taskCounts();
    renderProjects();
    pageHooks.redraw.forEach(f=>f());
  }catch(e){
    if(load===tasksLoad&&load>tasksShown)boardFailed(host,'Could not reach the server: '+e.message);
  }
}

// The latest read failed: the task list says so, and so does every view drawn from the board.
let boardError='';
function boardFailed(host,message){
  boardError=message;swapIn(host,el('p','err',message));pageHooks.redraw.forEach(f=>f());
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

// ---- todos ----------------------------------------------------------------------------------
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
const PRIORITY_LABELS={P0:'P0 · now',P1:'P1 · this week',P2:'P2 · normal',P3:'P3 · someday'};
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
    return PRIORITIES.map(p=>({key:p,label:PRIORITY_LABELS[p],extra:'is-'+p.toLowerCase(),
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
    setCount('n-todos',j.todo_attention_count||0,true);
    attentionCount=j.attention_count||0;
    updateTitle();
    renderProjects();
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

// ---- projects -------------------------------------------------------------------------------
function metric(k,v){const m=el('div','metric');m.append(el('span','v',String(v)),
  el('span','k',k));return m}

function findingRow(f){
  const li=el('li','finding');
  li.append(el('span','sev '+f.severity,f.severity));
  const body=el('div');
  body.append(el('div',null,f.headline),el('div','detail-text',f.detail));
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
  wrap.append(svg,el('span','sparklabel',first.remaining+' \\u2192 '+last.remaining+' left'));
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
  box.append(el('p','eyebrow','what the plan document says'));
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

// One card per project: how it is filed (area, priority, target, Linear), its progress, the
// next three open tasks; the plan and corpus fold away under the card.
function projectCard(p,todoCount){
  const b=projectNamed(p.slug)||{open:0,done:0,waiting_on_you:0};
  const card=el('section','pcard');
  const name=el('span',null,p.name);name.dataset.project=p.slug;
  const head=el('h3');head.append(el('span','dot '+(b.area||'none')),name);
  head.append(b.linear_project?el('span','chip lin','◆ '+b.linear_project):el('span','chip missing','no Linear project'));
  card.append(head);
  const line=el('div','pline');
  line.append(areaChip(b.area));
  if(b.priority)line.append(priorityCell(b.priority));
  if(b.target){const [text,tone]=dueLabel(b.target);
    line.append(el('span','due '+tone,'target '+shortDate(b.target)+' ('+text.replace('due ','')+')'))}
  else line.append(el('span','due none','no target date'));
  card.append(line);
  const total=b.open+b.done;
  if(total){const bar=el('div','prog'),fill=el('i');fill.style.width=Math.round(100*b.done/total)+'%';
    bar.append(fill);card.append(bar)}
  const counts=el('div','pline');
  counts.append(el('span',null,b.done+' of '+total+' tasks done · '+b.open+' open'));
  const s=(p.plan&&p.plan.summary)||{};
  const needsYou=s.needs_you||0;
  if(b.waiting_on_you)counts.append(el('span','needs',b.waiting_on_you+' waiting on you'));
  if(needsYou)counts.append(el('span','needs',needsYou+(s.at_question_cap?'+':'')+' open questions'));
  if(todoCount)counts.append(el('span',null,todoCount+' of my todos'));
  card.append(counts);
  const next=el('div','pnext');
  const open=openRows().filter(t=>t.goal===p.slug).sort(SORTERS.due).slice(0,3);
  if(!open.length)next.append(el('div','quiet','Nothing open'));
  open.forEach(t=>{const r=el('div');r.append(el('span',null,t.id+' '+t.title),dueCell(t.due));
    r.addEventListener('click',()=>{showView('tasks','all');openTask(t.id)});next.append(r)});
  card.append(next);
  const more=document.createElement('details');more.className='corpus';
  const summary=document.createElement('summary');summary.textContent='Plan and corpus';more.append(summary);
  if(p.plan&&(p.plan.current_milestone||p.plan.item_count))more.append(planBlock(p.plan));
  more.append(corpusDetails(p));
  card.append(more);
  return card;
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

let projectData=null,projectsLoad=0;
function renderProjects(){
  if(!projectData)return;
  const counts=todoData.project_counts||{};
  swapIn(document.getElementById('projects'),projectData.map(p=>projectCard(p,counts[p.slug]||0)));
}

async function loadProjects(){
  const host=document.getElementById('projects');
  const load=++projectsLoad;
  try{
    const r=await fetch('/api/projects');
    const j=await r.json();
    // A later call has started: its answer is the newer one, so this one is dropped.
    if(load!==projectsLoad)return;
    if(j.error){swapIn(host,el('p','err',j.error));return}
    if(!j.projects.length){swapIn(host,el('p','err',
      'No projects registered. Run: spine registry add <slug> --docs-dir <path>'));return}
    const sel=document.getElementById('project');
    const todoSel=document.getElementById('todo-project');
    const keptProject=sel.value,keptTodoProject=todoSel.value;
    const slugs=j.projects.map(p=>p.slug);
    swapIn(sel,slugs.map(projectOption));
    swapIn(todoSel,[projectOption(''),...slugs.map(projectOption)]);
    projectData=j.projects;
    renderProjects();
    if(keptProject)sel.value=keptProject;
    if(keptTodoProject)todoSel.value=keptTodoProject;
  }catch(e){
    if(load===projectsLoad)swapIn(host,el('p','err','Could not reach the server: '+e.message));
  }
}

// ---- proposals, decisions, collisions -------------------------------------------------------
async function decide(id,accept){
  try{
    const r=await fetch('/api/decide',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'id='+encodeURIComponent(id)+'&accept='+(accept?'true':'false')});
    const j=await r.json();
    if(j.error){alert(j.error);return}
    await keepingScroll(()=>Promise.all([loadProposals(),loadProjects()]));
  }catch(e){alert('Could not decide: '+e.message)}
}

// The change itself folds away; the headline and why are enough to decide most of them.
function proposalCard(p){
  const card=el('div','prop');
  card.append(el('h3',null,p.headline),el('div','why',p.rationale),
    el('div','where','appends to '+p.doc_path));
  const lines=(p.body||'').split('\\n').length;
  const fold=document.createElement('details');
  const head=document.createElement('summary');head.textContent='Show change ('+lines+' lines)';
  const pre=document.createElement('pre');pre.textContent=p.body;fold.append(head,pre);card.append(fold);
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

function setPendingCount(n){
  decisionsPending=n;
  setCount('n-review',n,true);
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

// ---- sessions and the selection preview -----------------------------------------------------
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
    setCount('n-sessions',j.sessions.length);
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

// ---- start ----------------------------------------------------------------------------------
document.getElementById('pickform').addEventListener('submit',runPick);
document.getElementById('todoform').addEventListener('submit',addTodo);
document.getElementById('taskform').addEventListener('submit',addTask);
document.getElementById('tviews').addEventListener('click',ev=>{
  const b=ev.target.closest('[data-view]');if(b)setTodoView(b.dataset.view);
});
let savedView=null;try{savedView=JSON.parse(localStorage.getItem(VIEW_STATE_KEY)||'null')}catch(e){}
if(location.hash)showViewHolding(location.hash.slice(1));
else if(Array.isArray(savedView)&&document.getElementById('view-'+savedView[0]))showView(savedView[0],savedView[1]);
else showView(document.getElementById('view-home')?'home':'tasks','all');
loadTasks();
loadTodos();
loadProjects();
loadSessions();
loadProposals();
loadDecisions();
loadCollisions();
fetch('/api/reviews').then(r=>r.json()).then(j=>setCount('n-prreviews',j.ready_count||0,true)).catch(()=>{});
"""


def _nav(*, label: str, show: str, filter_key: str = "", counter: str = "", dot: str = "") -> str:
    """One rail entry: the view it shows, an optional task filter, count and area dot."""
    filter_attr = f' data-filter="{filter_key}"' if filter_key else ""
    dot_html = f'<span class="dot {dot}"></span>' if dot else ""
    count_html = f'<span class="n" id="{counter}"></span>' if counter else ""
    return (
        f'<button type="button" class="nav" data-show="{show}"{filter_attr}>'
        + f"{dot_html}{label}{count_html}</button>"
    )


def _task_navs() -> tuple[str, ...]:
    """The task filters and the areas."""
    return (
        _nav(label="All open", show="tasks", filter_key="all", counter="n-all"),
        _nav(label="Waiting on me", show="tasks", filter_key="you", counter="n-you"),
        _nav(label="Due this week", show="tasks", filter_key="week", counter="n-week"),
        '  <div class="railhead">Area</div>',
        _nav(
            label="Platform work",
            show="tasks",
            filter_key="platform",
            counter="n-platform",
            dot="platform",
        ),
        _nav(
            label="My workflow",
            show="tasks",
            filter_key="workflow",
            counter="n-workflow",
            dot="workflow",
        ),
        _nav(
            label="Personal",
            show="tasks",
            filter_key="personal",
            counter="n-personal",
            dot="personal",
        ),
        _nav(
            label="No area", show="tasks", filter_key="none", counter="n-none", dot="none"
        ).replace('class="nav"', 'class="nav" id="nav-none" hidden'),
    )


def _workspace_navs() -> tuple[str, ...]:
    """The other views, under their heading."""
    return (
        '  <div class="railhead">Workspace</div>',
        _nav(label="Projects", show="projects", counter="n-projects"),
        _nav(label="Todos", show="todos", counter="n-todos"),
        _nav(label="Done this week", show="tasks", filter_key="done", counter="n-done"),
        _nav(label="Decisions", show="review", counter="n-review"),
        '<a class="nav" href="/reviews">PR reviews<span class="n" id="n-prreviews"></span></a>',
        _nav(label="Sessions", show="sessions", counter="n-sessions"),
        _nav(label="Selection preview", show="preview"),
    )


def _rail() -> str:
    """The left rail: task filters, areas, then the other views; parts add their own entries."""
    return "\n".join(
        (
            '<nav class="rail" id="rail" aria-label="Views">',
            '  <div class="brand">spine <button type="button" class="theme" id="theme">'
            + "Dark</button></div>",
            '  <a id="pending" class="pending" href="#proposals-card" hidden></a>',
            *page_parts.nav_entries(first=True),
            *_task_navs(),
            *_workspace_navs(),
            *page_parts.nav_entries(first=False),
            "</nav>",
        )
    )


def page_script() -> str:
    """The base script followed by every part's script, as the page carries it."""
    return _SCRIPT + page_parts.scripts()


_TASKS_VIEW = """
  <section class="view" id="view-tasks">
    <div id="tasks-card">
      <div class="top">
        <div class="title"><h1 id="task-heading">All open</h1><span class="sub" id="task-sub"></span></div>
        <div class="bar">
          <span class="lbl">Group by</span>
          <div class="seg" id="groupby">
            <button type="button" data-value="area" aria-pressed="true">Area → project</button>
            <button type="button" data-value="due" aria-pressed="false">Due date</button>
            <button type="button" data-value="priority" aria-pressed="false">Priority</button>
          </div>
          <span class="lbl">Sort</span>
          <div class="seg" id="sortby">
            <button type="button" data-value="due" aria-pressed="true">Due</button>
            <button type="button" data-value="priority" aria-pressed="false">Priority</button>
          </div>
          <form id="taskform" class="taskform">
            <input id="task-title" placeholder="what do you want done" aria-label="New task">
            <button type="submit">Add</button>
          </form>
        </div>
      </div>
      <div class="content">
        <div id="taskgroups"><p class="quiet">Loading...</p></div>
        <p class="stats" id="taskstats"></p>
      </div>
    </div>
  </section>
"""

_TODOS_VIEW = """
  <section class="view" id="view-todos" hidden>
    <div class="top"><div class="title"><h1>Todos</h1><span class="sub">my days</span></div></div>
    <div class="content">
    <section class="card" id="todos-card">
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
    </div>
  </section>
"""

_OTHER_VIEWS = """
  <section class="view" id="view-projects" hidden>
    <div class="top"><div class="title"><h1>Projects</h1>
      <span class="sub">ad hoc tasks are listed under their area in All open</span></div></div>
    <div class="content"><div class="cards" id="projects"></div></div>
  </section>

  <section class="view" id="view-review" hidden>
    <div class="top"><div class="title"><h1>Decisions</h1>
      <span class="sub">proposed edits and logged decisions waiting on you</span></div></div>
    <div class="content">
    <section class="card" id="proposals-card">
      <h2>Proposed edits</h2>
      <div id="proposals"><p class="quiet">Loading...</p></div>
    </section>
    <section class="card" id="decisions-card">
      <h2>Decisions logged</h2>
      <div id="decisions"><p class="quiet">Loading...</p></div>
    </section>
    <section class="card" id="collisions-card" hidden>
      <h2>Sessions colliding</h2>
      <div id="collisions"></div>
    </section>
    </div>
  </section>

  <section class="view" id="view-sessions" hidden>
    <div class="top"><div class="title"><h1>Sessions</h1><span class="sub">running now</span></div></div>
    <div class="content"><div id="sessions"><p class="quiet">Loading...</p></div></div>
  </section>

  <section class="view" id="view-preview" hidden>
    <div class="top"><div class="title"><h1>Selection preview</h1>
      <span class="sub">what would spine load</span></div></div>
    <div class="content">
    <section class="card">
      <form id="pickform">
        <select id="project" aria-label="Project"></select>
        <input id="task" placeholder="describe a task, e.g. fix the slow search page"
               aria-label="Task">
        <button type="submit">Preview</button>
      </form>
      <div id="pickout"></div>
    </section>
    <p class="note">Populate with <code>spine classify run</code> then <code>spine index build</code>.</p>
    </div>
  </section>
"""


def render_page() -> str:
    """The whole dashboard: no external stylesheet, script, font, or image."""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{PAGE_TITLE}</title>
<style>{_STYLE}{page_parts.styles()}</style>
</head>
<body>
{_rail()}
<main class="main" id="main">
{_TASKS_VIEW}
{_TODOS_VIEW}
{_OTHER_VIEWS}{page_parts.views()}
</main>
<aside class="detail" id="detail" aria-label="Task" hidden></aside>
<script>{page_script()}</script>
</body>
</html>
"""
