const $ = id => document.getElementById(id);
let active = null, reviewer = '', draftKey = null, selectionSequence = 0;
function status(message) { $('status').textContent = message; }
function element(tag, content, className) { const node = document.createElement(tag); node.textContent = content; if(className)node.className=className; return node; }
async function api(path, payload, review=false) {
  const headers = {Accept:'application/json'};
  if(payload !== undefined)headers['Content-Type']='application/json';
  if(review)headers['X-Reviewer-Token']=reviewer;
  const response = await fetch(path, {method:payload===undefined?'GET':'POST',headers,body:payload===undefined?undefined:JSON.stringify(payload)});
  const data = await response.json(); if(!response.ok)throw new Error(data.error||`HTTP ${response.status}`); return data;
}
async function guarded(button, work) { button.disabled=true; try { await work(); } catch(error){status(error.message);} finally{button.disabled=false;} }
async function tickets() {
  const data = await api('/api/tickets'); $('tickets').replaceChildren();
  for(const ticket of data.tickets){const button=element('button',ticket.title,'ticket'+(active===ticket.id?' active':'')); button.onclick=()=>guarded(button,()=>select(ticket.id));$('tickets').append(button);}
}
async function select(id) {
  const sequence=++selectionSequence;active=id;draftKey=null;$('analyze').disabled=true;$('draft-label').hidden=true;$('propose').hidden=true;
  const ticket=await api('/api/tickets/'+encodeURIComponent(id));if(sequence!==selectionSequence)return;
  $('active-title').textContent=ticket.title;$('ticket-detail').replaceChildren(element('p',ticket.body));$('answer').replaceChildren();$('draft-label').hidden=true;$('propose').hidden=true;$('analyze').disabled=false;
  $('notes').replaceChildren(...ticket.notes.map(n=>element('p',n.content,'card')));await tickets();
}
$('ticket-form').onsubmit=event=>{event.preventDefault();guarded(event.submitter,async()=>{const ticket=await api('/api/tickets',{title:$('title').value,body:$('body').value});event.target.reset();await select(ticket.id);status('Ticket created.');});};
$('analyze').onclick=()=>guarded($('analyze'),async()=>{
  const selected=active;status('Retrieving guidance…');const result=await api('/api/analyze',{ticket_id:selected});if(active!==selected)return;
  $('answer').replaceChildren(element('p',`Category: ${result.classification.category} · Priority: ${result.classification.priority}`,'muted'),element('p',result.answer,result.abstained?'card warning':'card'),element('p',`Sources: ${result.citations.join(', ')||'none'} · Provider: ${result.provider}`,'muted'));
  $('draft').value=result.answer+(result.citations.length?'\nSources: '+result.citations.join(', '):'');$('draft-label').hidden=false;$('propose').hidden=false;draftKey=crypto.randomUUID();status('Draft prepared. No note has been added.');
});
$('draft').oninput=()=>{draftKey=crypto.randomUUID();};
$('propose').onclick=()=>guarded($('propose'),async()=>{const action=await api('/api/propose',{ticket_id:active,content:$('draft').value,idempotency_key:draftKey||crypto.randomUUID()});status(`Action ${action.id.slice(0,8)} is ${action.state}. A separate reviewer must approve it.`);if(reviewer)await queue();});
async function queue(){const data=await api('/api/review/pending',undefined,true);$('queue').replaceChildren();if(!data.actions.length)$('queue').append(element('p','No pending actions.','muted'));for(const action of data.actions){const card=element('div','','card');card.append(element('p',`Request ${action.id.slice(0,8)} · ${action.project} · ${action.client}`,'muted'),element('p',action.arguments.content));for(const [name,approve] of [['Approve and record',true],['Reject',false]]){const button=element('button',name,approve?'':'secondary');button.onclick=()=>guarded(button,async()=>{const result=await api('/api/review/decide',{id:action.id,approve},true);status(`Review result: ${result.state}`);await queue();if(active)await select(active);});card.append(button);}$('queue').append(card);}$('audit-button').hidden=false;}
$('review-form').onsubmit=event=>{event.preventDefault();reviewer=$('review-token').value;$('review-token').value='';guarded(event.submitter,async()=>{await queue();status('Review queue loaded. Credential stays in this page memory.');});};
$('audit-button').onclick=()=>guarded($('audit-button'),async()=>{$('audit').textContent=JSON.stringify((await api('/api/review/audit',undefined,true)).events,null,2);});
Promise.all([api('/health'),tickets()]).then(([health])=>{$('provider').textContent=health.provider==='extractive'?'Offline extractive baseline':'Hosted model';}).catch(error=>status(error.message));
