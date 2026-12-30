"""The Stalled section at the top of Home: approved work that stopped moving, one action each."""

from __future__ import annotations

from .page_part import PagePart

_STYLE = """
#view-home .hstall .acts{display:flex;gap:6px;flex-wrap:wrap}
"""

_SCRIPT = """
// ---- Home: stalled work, above "Needs you" ---------------------------------------------------
const stalledRows=()=>openRows().filter(t=>t.stalled);
homeTop.push(homeStalled);

function stalledWhy(t){
  const quiet=t.stall_reason==='session_ended'?'its session ended with work left':
    'quiet '+(t.age||'').replace(/ ago$/,'');
  return quiet+(t.last_line?' · last: '+t.last_line:'');
}

// An open question is the one thing to answer; otherwise resume it (or open it, when the runner
// cannot take it as it stands) or close it.
function stalledItem(t){
  const item=el('div','hitem hstall');item.append(homeTitle(t),el('span','meta',stalledWhy(t)));
  const briefs=t.briefs||[];
  if(briefs.length){item.append(taskBrief(t,briefs[0]));return item}
  const acts=el('span','acts');
  const resume=t.resumable?
    taskButton('Resume',()=>taskAct('/api/task/resume',{id:t.id,updated_at:t.updated_at})):
    taskButton('Open',()=>{showView('tasks','all');openTask(t.id)});
  acts.append(resume,taskButton('Close',taskSetState(t,'done')));
  acts.firstChild.className='main';
  item.append(acts);
  return item;
}

function stalledNotes(){
  const notes=[],sent=boardData.notify||{};
  if(sent.last_failed_at)notes.push(el('p','err','The last message to you failed at '+
    sent.last_failed_at+': '+(sent.last_error||'no reason given')));
  if(boardData.untimed_count)notes.push(el('p','meta',boardData.untimed_count+
    ' approved tasks have no readable time: cannot tell whether they stalled.'));
  return notes;
}

function homeStalled(){
  const box=homeSection('Stalled',stalledRows(),stalledItem);
  box.append(...stalledNotes());
  return box;
}
"""

STALLED_WORK = PagePart(name="stalled", style=_STYLE, script=_SCRIPT)
