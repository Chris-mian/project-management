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
/* The project page hides a row's other chips; the receipt chip stays, it is the row's status. */
#view-project .row .pcell>.chip.rc{display:inline-block}
"""

_SCRIPT = """
// ---- the start receipt: did the runner pick the go up? --------------------------------------
// A chip turns to a warning once a go has gone this long without the runner answering.
const RECEIPT_WARN_MS=2*60*1000;
// Reload often just after a go, then calmly; the sync the page asks for runs detached.
const RECEIPT_FAST_MS=20*1000,RECEIPT_SLOW_MS=2*60*1000,RECEIPT_FAST_FOR_MS=5*60*1000;
const RECEIPT_SYNC_WAIT_MS=8*1000,RECEIPT_CHECK_MS=2*1000;
// The longest the timer waits on one step, so a request that never answers cannot stop it.
const RECEIPT_STEP_DEADLINE_MS=15*1000;
const receiptWithin=work=>Promise.race([work,
  new Promise(done=>setTimeout(done,RECEIPT_STEP_DEADLINE_MS))]);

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
// Every open row on screen: the board's, and any a page part shows (the project page).
const receiptRows=()=>[...pageHooks.rows.flatMap(f=>f()),...openRows()]
  .filter(t=>!TASK_CLOSED_STEPS.includes(t.step));
const receiptAwaited=()=>receiptRows().filter(t=>t.receipt&&t.receipt.state!=='started');
// After a task write the board is watched for a while even if what it shows has nothing in
// flight: an answer read before the write may have arrived after it.
let receiptWatchUntil=0;
const receiptWatched=()=>{
  const rows=receiptRows().filter(t=>
    (t.receipt&&t.receipt.state!=='started')||TASK_RUNNING_STEPS.includes(t.step));
  return rows.length||Date.now()>=receiptWatchUntil?rows:[null];
};

function receiptDelay(){
  if(Date.now()<receiptWatchUntil)return RECEIPT_FAST_MS;
  const fresh=receiptWatched().some(t=>{
    const ago=t&&t.receipt?receiptSince(t.receipt.go_at):null;
    return ago!==null&&ago<RECEIPT_FAST_FOR_MS;
  });
  return fresh?RECEIPT_FAST_MS:RECEIPT_SLOW_MS;
}

// Each other view's reader runs on its own, at most one at a time, and is not waited on: one
// that hangs neither holds the board read nor gets a second copy stacked on it.
const receiptHooksOpen=new Set();
function receiptOtherViews(){
  pageHooks.reload.forEach((reader,index)=>{
    if(receiptHooksOpen.has(index))return;
    const pending=reader();
    if(!pending||!pending.finally)return;
    receiptHooksOpen.add(index);
    pending.catch(()=>null).finally(()=>receiptHooksOpen.delete(index));
  });
}
const receiptReload=()=>{receiptOtherViews();return keepingScroll(()=>loadTasks())};

// A cheap local check runs every few seconds and decides from the board on screen whether a
// read is due, so a fresh go is watched at once. While a receipt is awaited the task repo's
// sync is asked for RECEIPT_SYNC_WAIT_MS before the read, so the read finds the answer.
let receiptReadAt=Date.now(),receiptSyncedAt=0,receiptBusy=false,receiptReloadOpen=false;
// Ask for the sync, giving up at the deadline: the request is aborted, so a hung one neither
// holds a connection nor stops the next cycle from asking again.
async function receiptSync(){
  const stop=new AbortController();
  const timer=setTimeout(()=>stop.abort(),RECEIPT_STEP_DEADLINE_MS);
  try{
    await fetch('/api/task/sync',{method:'POST',signal:stop.signal,
      headers:{'Content-Type':'application/x-www-form-urlencoded'},body:''});
  }catch(e){}finally{clearTimeout(timer)}
}

async function receiptCheck(){
  // With nothing in flight the board is still read at the slow cadence, so a go given
  // elsewhere (the command line, another tab) is seen without a click.
  if(receiptBusy||document.hidden)return;
  const now=Date.now(),due=receiptReadAt+receiptDelay();
  const isAwaited=receiptAwaited().length>0;
  receiptBusy=true;
  try{
    // A sync asked for since the last read keeps its read, RECEIPT_SYNC_WAIT_MS after the
    // request came back, whatever the cadence has become meanwhile.
    const hasSynced=receiptSyncedAt>receiptReadAt;
    if(!hasSynced&&isAwaited&&now>=due-RECEIPT_SYNC_WAIT_MS){
      await receiptSync();
      receiptSyncedAt=Date.now();
    }else if(hasSynced?now>=receiptSyncedAt+RECEIPT_SYNC_WAIT_MS:now>=due){
      receiptReadAt=now;
      // A read still out from an earlier cycle is not stacked on: no second one is started.
      if(!receiptReloadOpen){
        receiptReloadOpen=true;
        await receiptWithin(receiptReload().finally(()=>{receiptReloadOpen=false}));
      }
    }
  }catch(e){}finally{receiptBusy=false}
}

// A write from the page (Go, Wake, a reply) starts the watch window; the page's own reads do not.
pageHooks.reload.push(()=>{
  if(!receiptBusy)receiptWatchUntil=Date.now()+RECEIPT_FAST_FOR_MS;
  return null;
});
pageHooks.where.push(receiptLine);
pageHooks.chips.push(receiptChip);
setInterval(receiptCheck,RECEIPT_CHECK_MS);
"""

START_RECEIPT = PagePart(name="receipt", style=_STYLE, script=_SCRIPT)
