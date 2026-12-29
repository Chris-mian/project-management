"""The start receipt on the page: after a go, whether the runner picked the task up.

The receipt is what the runner wrote on the task, and nothing else. The page never says a run
stalled: it says how long the go has gone unanswered and offers to wake the runner. While an
answer is awaited the board reloads by itself, so Chris does not have to ask.
"""

from __future__ import annotations

from .page_part import PagePart

_STYLE = """
.rcpt{font-size:12.5px;color:var(--muted);margin:6px 0 0;display:flex;gap:8px;
  align-items:center;flex-wrap:wrap}
.rcpt.warn{color:var(--warn)}
.rcpt button{padding:3px 10px;font-size:12px}
.chip.rc{background:var(--sunk);color:var(--muted)}
.chip.rc.warn{background:var(--warn-soft);color:var(--warn)}
"""

_SCRIPT = """
// ---- the start receipt: did the runner pick the go up? --------------------------------------
// A chip turns to a warning once a go has gone this long without the runner answering.
const RECEIPT_WARN_MS=2*60*1000;
// Reload often just after a go, then calmly; the sync the page asks for runs detached.
const RECEIPT_FAST_MS=20*1000,RECEIPT_SLOW_MS=2*60*1000,RECEIPT_FAST_FOR_MS=5*60*1000;
const RECEIPT_SYNC_WAIT_MS=8*1000;
let receiptTimer=null;

const receiptSince=iso=>{const at=Date.parse(iso||'');return isNaN(at)?null:Date.now()-at};
const receiptMinutes=ms=>Math.max(0,Math.round(ms/60000));
// How long after the go something happened, in seconds under two minutes, else minutes.
function receiptGap(fromIso,toIso){
  const from=Date.parse(fromIso||''),to=Date.parse(toIso||'');
  if(isNaN(from)||isNaN(to))return '';
  const s=Math.max(0,Math.round((to-from)/1000));
  return s<120?s+' s':Math.round(s/60)+' min';
}
const machineName=r=>r.machine||'its machine';

function receiptLine(t){
  const r=t.receipt;if(!r)return null;
  if(r.state==='not_seen'){
    const ago=receiptSince(r.go_at);
    const line=el('div','rcpt'+(ago!==null&&ago>=RECEIPT_WARN_MS?' warn':''),
      'Go given '+(ago===null?'a while':receiptMinutes(ago)+' min')+
      ' ago. The runner has not picked it up yet.');
    line.append(taskButton('Wake the runner',()=>taskAct('/api/task/kick',{id:t.id})));
    return line;
  }
  if(r.state==='waiting'){
    const gap=receiptGap(r.go_at,r.seen_at);
    return el('div','rcpt','The runner on '+machineName(r)+' saw the go'+
      (gap?' '+gap+' after it was given':'')+'. Not started yet: '+(r.wait||'no reason given')+'.');
  }
  if(r.state==='started'){
    const gap=receiptGap(r.go_at,r.started_at);
    return el('div','rcpt','Started on '+machineName(r)+(gap?' '+gap+' after go':'')+'.');
  }
  return null;
}

function receiptChip(t){
  const r=t.receipt;if(!r)return null;
  if(r.state==='not_seen'){
    const ago=receiptSince(r.go_at);
    const late=ago!==null&&ago>=RECEIPT_WARN_MS;
    const chip=el('span','chip rc'+(late?' warn':''),
      'not picked up'+(ago===null?'':' · '+receiptMinutes(ago)+'m'));
    chip.title='The runner has not answered this go yet';
    return chip;
  }
  if(r.state==='waiting'){
    const chip=el('span','chip rc','seen, waiting');
    chip.title=r.wait||'';
    return chip;
  }
  return null;
}

// The open rows that still owe or await something from the runner.
const receiptAwaited=()=>openRows().filter(t=>t.receipt&&t.receipt.state!=='started');
const receiptWatched=()=>openRows().filter(t=>
  (t.receipt&&t.receipt.state!=='started')||TASK_RUNNING_STEPS.includes(t.step));

function receiptDelay(){
  const fresh=receiptWatched().some(t=>{
    const ago=t.receipt?receiptSince(t.receipt.go_at):null;
    return ago!==null&&ago<RECEIPT_FAST_FOR_MS;
  });
  return fresh?RECEIPT_FAST_MS:RECEIPT_SLOW_MS;
}

const receiptReload=()=>keepingScroll(()=>
  Promise.all([loadTasks(),...pageHooks.reload.map(f=>f())]));

async function receiptPass(){
  receiptTimer=null;
  try{
    if(!document.hidden&&receiptWatched().length){
      if(receiptAwaited().length){
        // The runner's answer travels by the task repo's sync; ask for it now, read it soon.
        await postForm('/api/task/sync',{}).catch(()=>null);
        await new Promise(done=>setTimeout(done,RECEIPT_SYNC_WAIT_MS));
      }
      await receiptReload();
    }
  }catch(e){}
  receiptSchedule();
}

// One timer at a time, and only while something is in flight.
function receiptSchedule(){
  if(receiptTimer!==null)return;
  // Nothing in flight: look again soon without a request, so a new go is watched at once.
  if(!receiptWatched().length){setTimeout(receiptSchedule,RECEIPT_FAST_MS);return}
  receiptTimer=setTimeout(receiptPass,receiptDelay());
}

pageHooks.where.push(receiptLine);
pageHooks.chips.push(receiptChip);
receiptSchedule();
"""

START_RECEIPT = PagePart(name="receipt", style=_STYLE, script=_SCRIPT)
