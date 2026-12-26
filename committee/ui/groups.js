// The line snapshot owns names, contacts and mandates. Never resolve a sender
// from the name of an adapter or the text of an editable alias.
const labels=new Map([
  ['leader','委员长'],['all','全组'],['codex','Codex'],['antigravity','Antigravity'],
  ['heads','两位组长'],['codex_head','Codex 组长'],['antigravity_head','Antigravity 组长']
]);
export const label=id=>labels.get(id)||id;
export const member=(s,id)=>s.members.find(m=>m.agent_id===id);
export const groupId=m=>m.group_id||m.adapter;
export const group=(s,id)=>s.groups?.find(g=>g.group_id===id);
export const grouped=s=>!!s.groups?.length&&s.members.every(m=>group(s,groupId(m)));
export const multiple=s=>grouped(s)&&(s.expanded??s.members.length>2);
export const rosterFor=(s,id)=>s.members.filter(m=>groupId(m)===id).sort((a,b)=>
  Number(b.is_head)-Number(a.is_head)||a.member_no-b.member_no);
export const memberTitle=(m,short=false)=>{
  if(!m.member_no) return label(m.agent_id);
  return (short?'':label(groupId(m))+' ')+'委员'+m.member_no+(m.alias?' · '+m.alias:'');
};
export function memberName(s,id){
  const m=member(s,id);
  return m?memberTitle(m):label(id);
}
export const head=(s,id)=>member(s,group(s,id)?.head_id);
export const code=m=>(groupId(m)==='codex'?'C':'A')+m.member_no;
export const brief=m=>m?code(m)+(m.alias?' '+m.alias:''):'空缺';
export const active=m=>!!m&&!m.link_paused&&!!(m.native||m.binding_id&&!m.has_seat);
export const available=(s,m)=>active(m)&&m.control==='team'&&
  !s.seat_terms?.some(t=>t.member===m.agent_id&&t.status!=='active');
export function reviewers(s,id){
  const a=member(s,id);
  return s.members.filter(b=>b.agent_id!==id&&(!multiple(s)||
    (a&&available(s,a)&&available(s,b)&&(groupId(a)===groupId(b)||a.is_head&&b.is_head))));
}
export const restricted=(s,t)=>!!(t&&(t.parent_id||multiple(s)));
export const isGroupTarget=to=>['heads','codex_head','antigravity_head'].includes(to);
const groupTargets=(s,to)=>isGroupTarget(to)?
  (s.groups||[]).filter(g=>to==='heads'||to===g.group_id+'_head'):[];
export const targetPeople=(s,to)=>{
  if(to==='all')return s.members;
  if(isGroupTarget(to))return groupTargets(s,to).map(g=>member(s,g.head_id)).filter(Boolean);
  return s.members.filter(m=>m.agent_id===to);
};
export function address(s,to) {
  if(!grouped(s)||to==='all'||isGroupTarget(to))return {to};
  return {to,to_type:'member'};
}

// Capture the resolution, not the label. A rename doesn't invalidate a draft.
// Storing revisions as well as the IDs detects a head changing and returning.
export function preview(s,to) {
  const roles=groupTargets(s,to);
  const people=targetPeople(s,to);
  const heads=Object.fromEntries(roles.map(g=>[g.group_id,g.head_revision]));
  const seats=Object.fromEntries(people.filter(m=>m.binding_id||s.seat_terms?.some(t=>t.member===m.agent_id))
    .map(m=>[m.agent_id,m.generation]));
  const links=Object.fromEntries(people.filter(m=>m.link_revision!=null).map(m=>[m.agent_id,m.link_revision]));
  const stamps=people.map(m=>[m.agent_id,m.generation,m.epoch,m.link_revision,m.native?.linked_at]).sort();
  const intent=roles.length?label(to)+' · ':'';
  const names=intent+(people.map(m=>memberTitle(m)+(m.suffix?' · …'+m.suffix:'')).join('、')||label(to));
  const keys={expected_seats:seats,...(roles.length?{expected_heads:heads}:{}),
    ...(multiple(s)&&Object.keys(links).length?{expected_links:links}:{})};
  const missing=roles.length&&people.length!==roles.length;
  const unavailable=multiple(s)||roles.length?people.filter(m=>!available(s,m)):[];
  const reason=missing?'组长空缺，请先委任或另选收件人。':
    unavailable.length?unavailable.map(m=>memberTitle(m)).join('、')+' 暂不可收件，请核对接线。':'';
  return {keys,names,reason,signature:JSON.stringify([to,heads,stamps])};
}

export const broadcast=m=>m.audience==='all'||m.audience==='heads';
export function replyTo(m){
  if(broadcast(m))return m.audience;
  if(m.sender!=='leader')return m.sender;
  // A reply always addresses the known correspondent, even for an original
  // message explicitly sent to one office. Never show today's office holder.
  return Object.keys(m.recipient_numbers||{})[0]||m.audience;
}
export const senderName=m=>m.sender_label||label(m.sender);
export const recipientName=(m,id)=>m.recipient_labels?.[id]||label(id);
export function audienceName(m) {
  if(broadcast(m)) return label(m.audience);
  const names=Object.values(m.recipient_labels||{});
  return names.length===1&&names[0]?names[0]:label(m.audience);
}

// Closed records and historical drafts must never use a live line's roster.
export function directedTo(m,person){
  if(!m||!person)return false;
  const id=person.agent_id;
  if(broadcast(m))return false;
  if(m.sender==='leader'){
    if(m.audience!==id&&!Object.hasOwn(m.recipient_labels||{},id))return false;
    // Ambiguous historical recipients stay on the main timeline. A reused
    // seat or a matching alias alone is not evidence of who received it.
    return person.member_no!=null?m.recipient_numbers?.[id]===person.member_no:!m.recipient_numbers;
  }
  if(m.audience!=='leader'||m.sender!==id)return false;
  return person.member_no!=null?m.sender_no===person.member_no:m.sender_generation===person.generation;
}

// Only disclosure preferences are remembered by the browser. Names, messages
// and drafts never go into persistent UI storage.
const key=(s,id)=>'committee.expanded.'+s.line.id+'.'+id;
const local=new Map();
export function expanded(s,id){
  if(local.has(key(s,id)))return local.get(key(s,id));
  try {
    const saved=sessionStorage.getItem(key(s,id));
    if(saved!==null)return saved==='1';
  }catch{}
  return !multiple(s);
}
export function setExpanded(s,id,value){
  local.set(key(s,id),value);
  try {sessionStorage.setItem(key(s,id),value?'1':'0');}catch{}
}

// The new-line form always starts from the two configured adapters, even if
// the current line now has additional members of those products.
export function initialSeats(s){
  const pair=['codex','antigravity'].map(id=>s.members.find(m=>m.adapter===id));
  return pair.every(Boolean)?pair:[];
}
