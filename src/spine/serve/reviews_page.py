"""The review queue page: one self-contained document, laid out for a phone first."""

from __future__ import annotations

PAGE_TITLE = "spine · reviews"

_STYLE = """
:root{--ground:#FBFBFA;--surface:#FFF;--sunk:#F4F4F2;--ink:#1D1D1B;--muted:#6B6A66;
  --faint:#9A9893;--rule:#E7E6E3;--accent:#2F6FDE;--ok:#1B7F45;--warn:#B86B00;--problem:#D6372B;
  --ok-soft:#E4F2EA;--warn-soft:#FFF4E0;--problem-soft:#FDECEA;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
  --sans:-apple-system,BlinkMacSystemFont,"Inter","Segoe UI",Roboto,sans-serif}
@media (prefers-color-scheme:dark){:root{--ground:#111214;--surface:#17181B;--sunk:#1C1D21;
  --ink:#E6E8EB;--muted:#A0A6AE;--faint:#6D737B;--rule:#26282D;--accent:#7B93FF;--ok:#4CC27E;
  --warn:#E0A445;--problem:#EE6B61;--ok-soft:#12291D;--warn-soft:#2C2413;--problem-soft:#2E1719}}
*{box-sizing:border-box}
body{margin:0;background:var(--ground);color:var(--ink);font:15px/1.45 var(--sans)}
main{max-width:760px;margin:0 auto;padding:12px 12px 80px}
header{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin:4px 0 12px}
h1{font-size:20px;margin:0}
a{color:var(--accent)}
.sub{color:var(--muted);font-size:13px}
.problem{color:var(--problem)}
.card{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:12px;
  margin:0 0 12px}
.card h2{font-size:16px;margin:0 0 4px;line-height:1.3}
.meta{color:var(--muted);font-size:13px;display:flex;gap:8px;flex-wrap:wrap}
.pill{border-radius:9px;padding:0 8px;font-size:12px;font-weight:600;background:var(--sunk)}
.pill.ready{background:var(--ok-soft);color:var(--ok)}
.pill.error{background:var(--problem-soft);color:var(--problem)}
.pill.queued,.pill.running,.pill.posting,.pill.post_unknown{background:var(--warn-soft);color:var(--warn)}
.note{background:var(--warn-soft);color:var(--warn);border-radius:6px;padding:6px 8px;
  font-size:13px;margin:8px 0}
.err{background:var(--problem-soft);color:var(--problem);border-radius:6px;padding:6px 8px;
  font-size:13px;margin:8px 0;white-space:pre-wrap;word-break:break-word}
details{margin:8px 0}
summary{cursor:pointer;color:var(--muted);font-size:13px}
.risk{border-top:1px solid var(--rule);padding:6px 0;font-size:13px}
.comment{border:1px solid var(--rule);border-radius:8px;padding:8px;margin:8px 0}
.comment.approved{border-color:var(--ok)}
.comment.dismissed{opacity:.5}
.where{font-family:var(--mono);font-size:12px;color:var(--muted);word-break:break-all}
textarea{width:100%;min-height:72px;font:14px/1.4 var(--sans);color:inherit;
  background:var(--ground);border:1px solid var(--rule);border-radius:6px;padding:6px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:6px}
button,select{font:inherit;color:inherit;background:var(--sunk);border:1px solid var(--rule);
  border-radius:8px;padding:8px 12px;min-height:40px}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}
button[aria-pressed="true"]{border-color:var(--ok);color:var(--ok);font-weight:600}
.quiet{color:var(--faint);font-size:13px}
"""

_SCRIPT = r"""
const listNode=document.getElementById('reviews'),statusNode=document.getElementById('status');
const pauseButton=document.getElementById('pause');
function el(tag,attrs,...kids){const n=document.createElement(tag);
  for(const [k,v] of Object.entries(attrs||{})){if(k==='class')n.className=v;
    else if(k.startsWith('on'))n.addEventListener(k.slice(2),v);else n.setAttribute(k,v)}
  for(const kid of kids)if(kid!==null&&kid!==undefined)n.append(kid);return n}
async function send(path,fields){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},
    body:new URLSearchParams(fields).toString()});
  const j=await r.json().catch(()=>({error:'the dashboard answered '+r.status}));
  if(j.error){alert(j.error);return null}return j}
function ago(iso){if(!iso)return'';const m=Math.round((Date.now()-Date.parse(iso))/60000);
  return m<1?'just now':m<60?m+' min ago':m<1440?Math.round(m/60)+' h ago':Math.round(m/1440)+' d ago'}
function riskNode(risk){
  return el('div',{class:'risk'},
    el('div',{},el('b',{},(risk.id||'')+' '+(risk.severity||'')+' · '+(risk.intent_label||'')+' · '+(risk.status||''))),
    el('div',{},risk.title||''),
    el('div',{class:'where'},(risk.path||'')+(risk.line?':'+risk.line:'')),
    risk.scenario?el('div',{},'Scenario: '+risk.scenario):null,
    risk.fix_or_question?el('div',{},'Ask: '+risk.fix_or_question):null)}
function commentNode(review,c){
  const editable=review.state==='ready';
  const box=el('textarea',{'aria-label':'Comment'});box.value=c.body;box.disabled=!editable;
  box.addEventListener('change',()=>review.saves.push(send('/api/review/comment/body',{id:c.comment_id,body:box.value})));
  const decide=(d)=>async()=>{if(await send('/api/review/comment/decision',{id:c.comment_id,
    decision:c.decision===d?'pending':d}))load()};
  return el('div',{class:'comment '+c.decision},
    el('div',{class:'where'},c.path+(c.line?':'+c.line:'')+(c.is_in_diff?'':' · outside the diff, goes in the summary')),
    box,
    editable?el('div',{class:'row'},
      el('button',{type:'button','aria-pressed':String(c.decision==='approved'),onclick:decide('approved')},'Approve'),
      el('button',{type:'button','aria-pressed':String(c.decision==='dismissed'),onclick:decide('dismissed')},'Dismiss')):null)}
function postBar(review){
  const pick=el('select',{'aria-label':'Review type'},
    el('option',{value:'COMMENT'},'Comment'),el('option',{value:'APPROVE'},'Approve PR'),
    el('option',{value:'REQUEST_CHANGES'},'Request changes'));
  const go=async()=>{document.activeElement&&document.activeElement.blur();
    if((await Promise.all(review.saves)).includes(null))return;const n=review.comments.filter(c=>c.decision==='approved').length;
    if(!confirm((review.outdated_reason?'OUTDATED: '+review.outdated_reason+'. ':'')+
      'Post as you on '+review.repo+'#'+review.number+': '+pick.selectedOptions[0].text+
      ' with '+n+' comment(s)?'))return;
    const j=await send('/api/review/post',{id:review.review_id,event:pick.value});
    if(j){load();if(j.url)window.open(j.url,'_blank')}};
  return el('div',{class:'row'},pick,el('button',{type:'button',class:'primary',onclick:go},'Post'),
    el('button',{type:'button',onclick:async()=>{if(await send('/api/review/dismiss',{id:review.review_id}))load()}},'Dismiss all'))}
function reviewNode(review){
  review.saves=[];
  const summary=el('textarea',{'aria-label':'Summary'});summary.value=review.summary_body;
  summary.disabled=review.state!=='ready';
  summary.addEventListener('change',()=>review.saves.push(send('/api/review/summary',{id:review.review_id,body:summary.value})));
  const ready=review.state==='ready';
  return el('section',{class:'card'},
    el('h2',{},el('a',{href:review.url,target:'_blank',rel:'noopener'},review.repo.split('/')[1]+'#'+review.number),' ',review.title),
    el('div',{class:'meta'},el('span',{class:'pill '+review.state},review.state),
      el('span',{},review.author),el('span',{},review.head_sha.slice(0,8)),
      review.cost_usd?el('span',{},'$'+review.cost_usd.toFixed(2)):null,
      el('span',{},ago(review.finished_at||review.started_at||review.created_at))),
    review.outdated_reason?el('div',{class:'note'},'Outdated: '+review.outdated_reason):null,
    review.error?el('div',{class:'err'},review.error):null,
    review.posted_url?el('div',{},'Posted ',el('a',{href:review.posted_url,target:'_blank',rel:'noopener'},review.posted_event.toLowerCase())):null,
    review.description_summary?el('div',{class:'sub'},review.description_summary):null,
    review.risks.length?el('details',{},el('summary',{},review.risks.length+' risk(s)'),...review.risks.map(riskNode)):null,
    (ready||review.summary_body)?el('div',{},el('div',{class:'sub'},'Summary'),summary):null,
    ...review.comments.map(c=>commentNode(review,c)),
    ready?postBar(review):null,
    review.state==='post_unknown'?el('div',{class:'row'},
      el('button',{type:'button',onclick:async()=>{if(await send('/api/review/check',{}))load()}},'Check GitHub')):null,
    ['error','dismissed'].includes(review.state)&&!review.outdated_reason?el('div',{class:'row'},
      el('button',{type:'button',onclick:async()=>{if(await send('/api/review/retry',{id:review.review_id}))load()}},'Run again')):null)}
async function load(){
  const j=await fetch('/api/reviews').then(r=>r.json()).catch(()=>({error:'cannot reach the dashboard'}));
  const last=j.last_pass;
  statusNode.textContent='';statusNode.className='sub';
  if(j.error){statusNode.textContent=j.error;statusNode.className='sub problem'}
  else if(!j.is_configured)statusNode.textContent='no review settings on this machine';
  else{statusNode.textContent=(j.is_paused?'paused · ':'')+(last?'checked '+ago(last.finished_at)+' · '+last.message:'never checked')+
    ' · $'+j.spent_today_usd.toFixed(2)+' of $'+j.daily_cap_usd.toFixed(0)+' today';
    if(last&&!last.is_ok)statusNode.className='sub problem'}
  pauseButton.textContent=j.is_paused?'Resume':'Pause';pauseButton.dataset.paused=j.is_paused?'1':'';
  document.title=(j.ready_count?'('+j.ready_count+') ':'')+'spine · reviews';
  listNode.replaceChildren(...(j.reviews||[]).map(reviewNode));
  if(!(j.reviews||[]).length)listNode.append(el('p',{class:'quiet'},'Nothing yet. Reviews appear here when someone asks you by name.'))}
pauseButton.addEventListener('click',async()=>{
  if(await send('/api/review/pause',{paused:pauseButton.dataset.paused?'false':'true'}))load()});
load();
"""


def render_reviews_page() -> str:
    """The whole review page: no external stylesheet, script, font, or image."""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{PAGE_TITLE}</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
<header><h1>PR reviews</h1><span class="sub" id="status">Loading...</span>
  <button type="button" id="pause">Pause</button> <a class="sub" href="/">spine</a></header>
<div id="reviews"></div>
</main>
<script>{_SCRIPT}</script>
</body>
</html>
"""
