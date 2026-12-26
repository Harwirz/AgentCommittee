import {$,esc,label,pretty,button,date,done,termName} from './views.js';
import {available,groupId,member,memberName,memberTitle,multiple,rosterFor,senderName} from './groups.js';
import {panel} from './forms.js';

const role = (s,id) => s.seat_terms?.find(t=>t.member===id);
const route = (s,m) => ({
  line_id:s.line.id, version:s.line.version, agent_id:m.agent_id,
  binding_id:m.binding_id, generation:m.generation, epoch:m.epoch
});
const short = text => text.length>76?text.slice(0,76)+'…':text;
const suffix = value => value?'…'+esc(value):'尾号未记录';

export function instructions(s,id,accept=false){
  const member=s.members.find(m=>m.agent_id===id);
  const handoff=role(s,id);
  if(accept&&(!member?.native||member.control!=='team'||handoff?.status!=='waiting'))
    throw Error('交接状态已变化，请核对当前席位。');
  const where=member?.adapter==='antigravity'?'Antigravity 顶层对话':'Codex 对话';
  const text=accept
    ? '用 committee 同步『'+s.line.name+'』的 '+memberTitle(member)+' 席位。仅当待确认的交接编号尾号为 '+
      handoff.handoff_id.slice(-8)+' 时，核对准则和交接后确认。只汇报接手情况，不执行旧任务。'
    : '用 committee 申请接替『'+s.line.name+'』的 '+memberTitle(member)+' 席位。'+
      (multiple(s)?'调用 connect 时指定 line_name='+JSON.stringify(s.line.name)+'、replace=true、member_id='+id+'。':'')+'等待委员长确认。';
  panel(accept?'手动确认交接':'更换 '+memberTitle(member)+' 对话',
    `<p>把这句话发给新的 ${where}${accept?'（'+suffix(member.suffix)+'）':''}。</p>
    <code class="seatPrompt">${esc(text)}</code>
    <p class="note">${accept?'无须重新申请。交接确认后才会派发新工作。':'在左侧「接替申请」核对新旧尾号。确认前原对话照常工作，另一侧无需重连。'}</p>`,
    '复制指令',async()=>{await navigator.clipboard.writeText(text);});
}

// The chair selects individual messages. No raw transcript is included by default.
function referencePicker(s,id){
  const chosen=new Set();
  const generation=member(s,id).generation;
  const acked=new Set(s.deliveries.filter(d=>d.recipient===id&&d.generation===generation&&d.state==='acked').map(d=>d.message_id));
  const allowed=s.messages.filter(m=>((m.sender===id&&m.sender_generation===generation)||acked.has(m.id)) && !['probe','handoff'].includes(m.kind)
      && (!m.expires||m.expires>s.now) && (!m.approval||m.approval==='approved')).reverse();
  const box=$('seatRefs'), search=$('seatFind');
  const render=()=>{
    const query=search.value.trim().toLowerCase();
    const list=allowed.filter(m=>chosen.has(m.id)||[m.body,m.id,'#'+m.seq].some(v=>v.toLowerCase().includes(query)));
    const visible=[...list.filter(m=>chosen.has(m.id)), ...list.filter(m=>!chosen.has(m.id)).slice(0,8)];
    $('seatRefCount').textContent=chosen.size+' / 8';
    box.innerHTML=visible.map(m=>`<div class="seatRef">
      <label><input type="checkbox" value="${esc(m.id)}" ${chosen.has(m.id)?'checked':chosen.size>=8?'disabled':''}>
      <span>#${m.seq} · ${esc(senderName(m))} · ${date(m.sent_at)}</span></label>
      <details><summary>${esc(short(m.body))}</summary><p>${esc(m.body)}</p></details></div>`).join('')||
      '<small>没有符合范围的消息</small>';
  };
  search.oninput=render;
  search.onkeydown=e=>{if(e.key==='Enter') e.preventDefault();};
  box.onchange=e=>{
    if(!e.target.matches('input[type=checkbox]')) return;
    if(e.target.checked) chosen.add(e.target.value); else chosen.delete(e.target.value);
    render();
    const current=[...box.querySelectorAll('input')].find(b=>b.value===e.target.value);
    current?.focus({preventScroll:true});
  };
  render();
  return chosen;
}

function routeHint(s,m,p,enabled){
  if(!enabled) return '自动通知已关闭。换好后请复制交接指令，发给新对话。';
  if(s.paused) return '当前已暂停。恢复派发后再提醒新对话。';
  if(m.adapter==='antigravity') return s.wake_channels?.antigravity
    ? '通知组件在线，将向新对话发送交接编号。'
    : '通知组件尚未连接。提醒会排队，也可复制指令手动确认。';
  if((m.native?.turn_mode||(m.prefer_direct??s.line.prefer_direct?'direct':'queue'))==='queue') return '沿用「仅排队」，交接提醒将在下一轮送达。';
  return p.turn_waiting?'新对话本轮在线，优先在本轮提醒它确认交接。':
    '新对话暂未接入本轮，提醒将进入它的队列。';
}

export function changeSeat(s,id,request,send){
  const m=s.members.find(m=>m.agent_id===id);
  if(!m?.binding_id||s.line.ended!=null) throw Error('原席位已变化，请重新核对');
  const next=request?.targets[0];
  const tasks=s.tasks.filter(t=>!done(t)&&[t.reviewer,t.assignee].includes(id));
  const queued=s.deliveries.filter(d=>d.recipient===id&&d.state==='queued').length;
  const approvals=s.messages.filter(m=>m.approval==='pending'&&(m.sender===id||
    (m.recipient_labels?Object.hasOwn(m.recipient_labels,id):m.audience===id||m.audience==='all'))).length;
  const unverified=['claimed','delivering','uncertain'].reduce((n,key)=>n+(m.counts[key]||0),0);
  const jobs=s.jobs.filter(j=>j.owner===id&&['running','unknown'].includes(j.state));
  const handOver=m.is_head&&rosterFor(s,groupId(m)).some(n=>n!==m&&available(s,n));
  const block=handOver?'请先在本组委任另一位组长，再解绑或更换当前组长。':
    m.busy||m.control!=='team'?'请先结束接管或忙碌状态。':unverified?'请先核实 '+unverified+' 条在途投递。':
    jobs.length?'请先核实 '+jobs.length+' 项运行中或状态未知的作业。':'';
  const remind=!!(next&&m.native?.auto);
  const warn=!next||approvals||tasks.length;
  const peer=s.members.find(other=>other.agent_id!==id);
  const stays=!multiple(s)&&peer?.native?pretty(peer.agent_id)+' 保持连接':'其他委员保持不变';
  let chosen;
  panel((next?'更换对话':multiple(s)?'解除绑定':'单端解绑')+' · '+memberTitle(m),
    `<div class="seatChange">
      <small>${esc(s.line.name)} · ${stays}</small>
      <div><code>${suffix(m.suffix)}</code><span>→</span><b>${next?suffix(next.suffix):'空席'}</b></div>
      <small>${next?routeHint(s,m,request,remind):'以后可在此空席复制接入指令，交给新对话。'}</small>
    </div>
    ${block?`<p class="warning">${esc(block)}</p>`:''}
    <p class="note">确认后原对话立即退出，已有记录和准则保留。外部程序不会自动停止。</p>
    ${queued||tasks.length||approvals?`<div class="seatImpact">
      ${queued?`<b>${queued} 条旧消息，稍后由你选择是否转交</b>`:''}
      ${tasks.length?`<b>${tasks.length} 项任务由接任者核对</b><ul>${tasks.map(t=>`<li>${esc(t.title)} · v${t.version} · ${t.assignee===id?'执行':'复核'}</li>`).join('')}</ul>`:''}
      ${approvals?`<p class="warning">${approvals} 条待审批消息将失效。</p>`:''}
    </div>`:''}
    ${block?'':`<label>给接任者的交接摘要（选填）<textarea name="summary" rows="2" maxlength="4000" placeholder="做到哪里、下一步、哪些事先别做"></textarea></label>
    <details class="seatPicker"><summary>更多选项 · 引用消息与变更原因 <span id="seatRefCount"></span></summary>
      <div class="row wrap">${button('outline','填入交接提纲','','','small')}</div>
      <label>变更原因 · 仅记入日志<input name="reason" maxlength="240" placeholder="例如，原对话过长"></label>
      <p>接任者可以查看席位任务和成果。历史消息只共享你勾选的原文。</p>
      <input id="seatFind" type="search" aria-label="查找交接引用" placeholder="搜索正文、编号或 #序号">
      <div id="seatRefs"></div></details>
      ${warn?`<label class="labConsent"><input type="checkbox" name="confirm" required><span>${next?'我已核对以上变更和未完工作。':'确认只释放 '+esc(memberTitle(m))+' 席位。'}</span></label>`:
        '<small>接任者可查席位任务和成果。历史消息默认不转交。</small>'}`}`,
    block?'':next?(remind?'确认更换并提醒':'确认更换'):multiple(s)?'确认解除绑定':'确认单端解绑',data=>send(next?'replace_seat':'release_seat',{
      ...route(s,m),reason:data.reason,summary:data.summary,references:[...chosen],
      ...(next?{proposal:request.id,remind,auto:remind}:{})
    }),next?'primary':'danger');
  if(!block) {
    $('editor').querySelector('[data-act=dismiss]').focus({preventScroll:true});
    chosen=referencePicker(s,id);
    const outline=$('editor').querySelector('[data-act=outline]');
    const text=$('editor').querySelector('[name=summary]');
    text.oninput=()=>{outline.disabled=!!text.value;};
    outline.onclick=event=>{
      event.stopPropagation();
      if(text.value) return;
      text.value=['当前目标与范围','已确定的结论和证据','已排除的方案与原因',
        '未决事项'+(tasks.length?' · '+tasks.length+' 项任务需核对':''),
        '下一步及执行边界','关键文件与版本'].map(title=>'【'+title+'】').join('\n');
      outline.disabled=true; text.focus(); text.setSelectionRange(9,9);
    };
  }
}

export function confirmSuccessor(s,id,submit){
  const p=s.link_requests.find(p=>p.id===id);
  if(!p) throw Error('申请已处理或过期');
  const t=p.targets[0];
  const draft=role(s,t.agent_id);
  if(draft?.status!=='vacant') throw Error('空席已发生变化，请重新核对');
  panel('接任空席 · '+memberName(s,t.agent_id),`<div class="seatChange"><small>${esc(s.line.name)}</small>
    <div>空席 <span>→</span><b>${suffix(t.suffix)}</b></div><small>${routeHint(s,s.members.find(m=>m.agent_id===t.agent_id),p,draft.wake_enabled)}</small></div>
    <p>接入后可以查看该席位的任务、以下交接摘要和 ${JSON.parse(draft.refs).length} 条已选原文。积压仍需逐条核对。</p>
    <p class="seatPrompt">${esc(draft.summary||'未填写交接摘要')}</p>
    ${referenceDetails(s,draft)}`,draft.wake_enabled?'确认接任并提醒':'确认接任',()=>submit(!!draft.wake_enabled));
}

function referenceDetails(s,t){
  return JSON.parse(t.refs).map(id=>s.messages.find(m=>m.id===id)).filter(Boolean)
      .map(m=>`<details class="seatPicker"><summary>#${m.seq} · ${esc(senderName(m))} · ${date(m.sent_at)}</summary><p>${esc(m.body)}</p></details>`).join('');
}

export function inbox(s,id,send){
  const m=s.members.find(m=>m.agent_id===id);
  const entry=role(s,id);
  const items=(s.seat_mail||[]).filter(x=>x.recipient===id).map(x=>s.messages.find(msg=>msg.id===x.message_id)).filter(Boolean);
  const status={vacant:'等待接任',waiting:'待确认交接',active:'已确认交接'};
  panel('交接 · '+memberTitle(m),`<div class="titleLine"><b>${status[entry?.status]||'交接记录'}</b>
    ${entry?.status==='waiting'&&m.native&&m.control==='team'&&s.line.ended==null?button('acceptInfo','查看确认指令','copy',id,'small'):''}</div>
    ${entry?`<p class="seatPrompt">${esc(entry.summary||'未填写交接摘要')}</p>${referenceDetails(s,entry)}`:''}
    <h3>待处理消息 · ${items.length}</h3>
    ${items.map(msg=>`<article class="record"><div class="titleLine"><b>#${msg.seq} · ${esc(senderName(msg))}</b><small>${date(msg.sent_at)}</small></div>
      ${msg.reply_to?`<small>回复 #${s.messages.find(r=>r.id===msg.reply_to)?.seq||'—'} · 前任议题</small>`:''}
      <p class="seatText">${esc(msg.body)}</p>
      <div class="row wrap">${m.binding_id?button('forwardSeatMail','交给接任者','',msg.id+'|'+id,'small'):''}
      ${button('discardSeatMail','仅留记录','',msg.id+'|'+id,'small')}</div></article>`).join('')}`);
  $('editor').querySelectorAll('[data-act=forwardSeatMail],[data-act=discardSeatMail]').forEach(el=>{
    el.onclick=e=>{
      e.stopPropagation();
      const mid=el.dataset.id.split('|')[0], forward=el.dataset.act==='forwardSeatMail';
      const msg=items.find(msg=>msg.id===mid);
      panel(forward?'交给接任者':'仅留记录',`<p>${forward?'将该消息全文交给 '+esc(memberTitle(m))+' '+suffix(m.suffix)+'。请核实无需重复执行。':'该消息保留在讨论中，不再投递。'}</p>
        <p class="seatPrompt">${esc(msg.body)}</p>`,'确认处理',()=>send('transfer_mail',{...route(s,m),message_id:mid,forward}));
    };
  });
}

const eventNames={
  add_member:'接入委员',rename_member:'修改别名',appoint_head:'委任组长',
  pause_link:'暂停接线',resume_link:'恢复接线',
  connect:'接入',reconnect:'恢复原对话',disconnect:'临时断开',release:'单端解绑',replace:'更换对话',
  accept:'确认交接',join:'接任空席',end:'整线解绑',unbind:'旧版解绑',failed:'操作未完成',
  forward:'交给接任者',discard:'仅留记录',requested:'申请',declined:'申请已忽略',approved:'申请获批',expired:'申请过期',superseded:'已被新申请替代',closed:'连线结束，申请已取消'
};
export function seatLog(s){
  const events=[...(s.seat_events||[]),...(s.seat_applications||[])].sort((a,b)=>b.at-a.at||b.n-a.n);
  panel('成员变更日志',`<h3 class="wrapName">${esc(s.line.name)}</h3><div class="seatHistory">${events.map(e=>{
    const group=member(s,e.member)?.group_id||e.member;
    const person=e.actor==='leader'||['declined','approved'].includes(e.action)?'委员长':['expired','closed','superseded'].includes(e.action)?'系统':label(group);
    const text=e.action==='replace'?suffix(e.old_suffix)+' → '+suffix(e.suffix):e.old_suffix||e.suffix?suffix(e.old_suffix||e.suffix):'';
    return `<section><div class="titleLine"><b>${pretty(group)} · ${e.replacing?'接替':''}${eventNames[e.action]||esc(e.action)}</b>
       <small>${termName(s,e.member,e.generation||e.previous_generation)} ${text}</small></div>
       <small>${date(e.at)} · ${esc(person)}${e.message_id?' · '+esc(e.message_id):''}</small>
       ${e.reason?`<p>${esc(e.reason)}</p>`:''}</section>`;
  }).join('')||'<p>本线暂无成员变更记录。</p>'}</div>`);
}
