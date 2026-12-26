import {active,brief,broadcast,code,directedTo,expanded,grouped,groupId,head,label,member,
  memberName,memberTitle,multiple,replyTo,rosterFor,senderName,recipientName,audienceName} from './groups.js';

export const $ = id => document.getElementById(id);
export const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
export const icon = name => `<svg class="i" aria-hidden="true"><use href="/assets/icons.svg#${name}"/></svg>`;
export {label};
export const pretty = id => esc(label(id));
export const prettyMember = (s,id) => esc(memberName(s,id));
export const date = ts => ts ? new Date(ts*1000).toLocaleString('zh-CN',{hour12:false}) : '暂无记录';
const time = ts => new Date(ts*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false});
export const status = {pending:'待接受',running:'执行中',blocked:'阻塞',review:'待复核',completed:'已完成',cancelled:'已取消'};
export const receipts = {queued:'已入队',delivering:'投递中',claimed:'已领取',acked:'已确认',uncertain:'待核实',invalid:'已失效'};
const heldForChair=(s,d)=>s.seat_mail?.some(x=>x.message_id===d.message_id&&x.recipient===d.recipient);
export function receiptLabel(s,d){
  if(heldForChair(s,d)) return '待交接';
  if(d.state==='queued' && s.seat_terms?.some(t=>t.member===d.recipient&&t.status==='waiting'&&t.reminder!==d.message_id)) return '待接任者确认';
  if(s.line.ended!=null&&d.state==='queued') return '未送达';
  if(d.state==='delivering'&&d.wake_status==='pushed') return '已推送当前轮';
  if(d.state==='delivering'&&d.wake_status==='in_turn') return '已通知当前轮';
  if(d.state==='delivering'&&d.wake_status==='sent') {
    const adapter=s.members.find(m=>m.agent_id===d.recipient)?.adapter;
    if(adapter==='codex') return '已进入 Codex 提示队列';
    if(adapter==='antigravity') return '编号已提交，待领取';
  }
  if(d.state==='acked'&&s.seat_terms?.some(t=>t.member===d.recipient&&t.reminder===d.message_id)) return '已确认收件';
  if(d.state==='uncertain'&&['awaiting_read','turn_late','push_late'].includes(d.wake_status)) return '原聊天尚未领取';
  return receipts[d.state];
}
export const verdicts = {pass:'通过',return:'退回',dispute:'有分歧'};
export const jobs = {new:'未启动',running:'运行中',ended:'已结束',unknown:'状态未知'};
export const done = task => ['cancelled','completed'].includes(task?.state);
const awaitingLeader=t=>t.state==='review' && ['复核通过，等待组长关闭','复核通过，等待委员长关闭'].includes(t.reason);
// Pending actions can outlive the last inbox receipt. Never infer a stalled
// client, or a completed task, from an empty queue.
export function pendingWork(s,id) {
  return s.tasks.filter(t=>(t.state==='pending' && t.assignee===id) ||
    (t.state==='review' && t.reviewer===id && !awaitingLeader(t)))
    .sort((a,b)=>b.depth-a.depth || b.updated_at-a.updated_at);
}
export const workLabel=t=>`${t.id} v${t.version} · ${status[t.state]}`;
export function taskFamily(tasks,root) {
  const ids=new Set([root]);
  for (const t of tasks) if (ids.has(t.parent_id)) ids.add(t.id);
  return ids;
}
export const badge = task => `<span class="badge ${task.state}">${awaitingLeader(task)?'待委员长关闭':status[task.state]}</span>`;
export const button = (action,text,symbol='',id='',className='') =>
  `<button type="button" data-act="${action}" data-id="${esc(id)}" class="${className}">${symbol?icon(symbol):''}${esc(text)}</button>`;
export const mini = (action,text,symbol,id='') =>
  `<button type="button" class="iconOnly" data-act="${action}" data-id="${esc(id)}" aria-label="${esc(text)}" title="${esc(text)}">${icon(symbol)}</button>`;
export const opt = (value,text,selected) =>
  `<option value="${esc(value)}" ${selected===value?'selected':''}>${esc(text)}</option>`;
export function roster(s,selected,all=false){
  if(!multiple(s))return (all?opt('all','全组广播',selected):'')+
    s.members.map(m=>opt(m.agent_id,memberTitle(m),selected)).join('');
  const roles=all?'<optgroup label="按职务">'+
    opt('heads','两位组长 · '+s.groups.map(g=>head(s,g.group_id)?code(head(s,g.group_id)):'空缺').join('、'),selected)+
    s.groups.map(g=>opt(g.group_id+'_head',label(g.group_id)+' 组长 · '+brief(head(s,g.group_id)),selected)).join('')+
    '</optgroup>':'';
  return roles+s.groups.map(g=>`<optgroup label="${pretty(g.group_id)} 委员组">${rosterFor(s,g.group_id)
    .map(m=>opt(m.agent_id,memberTitle(m)+(m.is_head?' · 组长':''),selected)).join('')}</optgroup>`).join('');
}
const released=m=>!m.approval||m.approval==='approved';
export const issueList = s => ({
  transfers:s.seat_mail||[],
  approvals:s.messages.filter(m=>m.approval==='pending'),
  tasks:s.tasks.filter(t=>t.state==='blocked' || t.state==='review'||t.needs_reassignment),
  held:s.members.filter(m=>m.resume_requested),
  receipts:s.deliveries.filter(d=>d.state==='uncertain'),
  jobs:s.jobs.filter(j=>j.state==='unknown' || j.state==='running'),
  disputes:s.messages.filter(m=>m.kind==='disagreement' && !m.task_id && released(m))
});

function avatar(id, small=false) {
  return `<span class="avatar user-${esc(id)} ${small?'tiny':''}" aria-hidden="true">${esc(label(id).slice(0,1).toUpperCase())}</span>`;
}
function relative(now,ts) {
  if (!ts) return '从未在线';
  const seconds=Math.max(0,now-ts);
  if (seconds<60) return '刚刚活跃';
  if (seconds<3600) return Math.floor(seconds/60)+' 分钟前';
  return date(ts);
}
// The executable, the selected chat and the receipt are independent checks.
export function wakeInfo(m) {
  const n=m?.native;
  if(m?.link_paused)return {title:'接线已暂停',note:''};
  if (!n?.auto) return {title:'未开启',note:''};
  if (n.status==='line_limit') return {title:'通知暂缓',note:'本线通知已达限额，可等待恢复或主动收件。'};
  if (n.awaiting_handoff) return {title:'等待交接确认',note:''};
  if (n.turn_active) return {title:'本轮已接入直达',ready:true};
  switch(n.route) {
    case 'local': return {title:'本机已定位原聊天',ready:true};
    case 'ready': return {title:'通知组件在线',ready:true};
    case 'checking': return {title:'正在核对原聊天',checking:true};
    case 'not_local': return {title:'本机找不到目标聊天',note:'Codex 本机队列找不到这段聊天，无法自动通知。新消息可在原聊天主动领取。'};
    case 'address': return {title:'地址不可用',note:'无法核实聊天地址，请检查连线。'};
    case 'offline': return {title:'通知组件离线',note:m.adapter==='codex'?'请打开 Codex 桌面端。':'请启用 Antigravity 的通知组件。'};
    case 'check_failed': return {title:'未能核实原聊天',checking:true,note:'本机检查暂未完成。有待收消息时会自动重查，尚未发出通知。'};
    default: return {title:'目标未核实',note:'当前服务未提供目标检查结果。'};
  }
}
export function bindingState(m,now) {
  if(m.link_paused)return '接线已暂停';
  if (m.native) {
    if (m.native.status==='line_limit') return '已接通 · 通知暂缓';
    if (m.native.status==='limit') return '已达到唤醒上限';
    if (m.native.status==='address') return '请重新核对会话';
    if (m.counts.uncertain) return '已绑定 · 投递待核实';
    if (m.native.awaiting_handoff) return '已接入 · 待确认交接';
    if (m.native.auto && !wakeInfo(m).ready) return wakeInfo(m).checking?'已绑定 · 检查中':'已绑定 · 通知不可用';
    if (!m.native.verified_at) return '已登记 · 待首次收发';
    return m.native.auto?'已连线 · 自动通知':'已连线 · 主动收件';
  }
  if (!m.binding_id) return m.code_until>now?'等待配对':'未接入';
  if (m.ticket_until<=now) return '已绑定 · 需新票';
  return m.capabilities.simulation?'模拟演示':'已配对 · 手动收件';
}
export function renderBar(s) {
  const sim=s.members.every(m=>m.capabilities?.simulation);
  $('project').innerHTML=`${icon('folder')}<span title="${esc(s.id)}">${esc(s.id==='demo'&&!sim?'委员长控制台':s.title)}</span>${sim?'<em>模拟</em>':''}`;
  const total=Object.values(issueList(s)).reduce((sum,items)=>sum+items.length,0);
  $('toolbar').innerHTML=`<span id="live"><span class="light"></span>服务在线</span>
    ${s.line.ended==null?`${s.line.empty?'':button('pause',s.paused?'恢复派发':'暂停派发',s.paused?'play':'pause','',s.paused?'warn':'')}
    ${s.line.empty?'':`<button data-act="issues">${icon('inbox')}未决事项<span class="num ${total?'attention':''}">${total}</span></button>`}
    ${button('diagnose','连接诊断','signal')}`:''}
    ${s.management?button('settings','设置','settings'):''}
    <span class="leader">${avatar('leader',true)}委员长</span>${mini('logout','退出控制台','logout')}`;
}

export function turnButton(n,id) {
  if (!n?.auto || !n.turn_mode) return '';
  const mode=n.turn_mode==='direct'?'直达优先':'仅排队';
  const phase=n.turn_mode==='queue'?'':n.awaiting_handoff?
    (n.turn_connected?' · 本轮已接入，待交接':' · 待交接'):n.turn_active?' · 本轮已接入':' · 当前走队列';
  return button('turnMode',`收件方式 · ${mode}${phase}`,'',id,'linkRow offerLink');
}
function noticeState(status,adapter) {
  if(status==='pushed') return '已推送当前轮，等待原聊天领取。';
  if(status==='in_turn') return '已向当前轮提示编号，等原聊天领取。';
  if(status==='sent'&&adapter==='antigravity') return '编号已提交，等待原对话领取。';
  if(status==='sent'&&adapter==='codex') return '提示已进入 Codex 队列。等当前轮结束后自动查收，通常无需点「引导」。';
  return '正在投递，等原聊天确认收件。';
}
function handoffState(s,m,reminder){
  if(!m.native) return '待恢复原对话';
  if(!reminder||reminder.state==='invalid') return '待手动确认交接';
  if(reminder.state==='acked') return '已收件 · 待确认交接';
  if(reminder.state==='claimed') return '提醒已领取 · 待确认交接';
  if(reminder.state==='uncertain') return '交接提醒待核实';
  if(reminder.state==='delivering') return receiptLabel(s,reminder);
  if(!m.native.auto) return '待手动确认交接';
  if(s.paused) return '派发暂停 · 待交接';
  if(m.adapter==='antigravity'&&!s.wake_channels?.antigravity) return '通知未连接 · 提醒排队中';
  return '交接提醒已入队';
}
export function termName(s,id,generation){
  if(generation==null) return '';
  const occupant=member(s,id);
  if(occupant?.generation===generation&&occupant.member_no) return '委员'+occupant.member_no;
  const recorded=s.member_terms?.find(e=>e.member===id&&e.generation===generation&&e.member_no);
  if(recorded)return '委员'+recorded.member_no;
  // Only pre-group records can infer numbering independently per legacy seat.
  if(multiple(s))return '';
  const numbers=new Set();
  for(const e of s.seat_events||[]) if(e.member===id &&
    ['connect','reconnect','disconnect','join','release','replace','end'].includes(e.action)) {
    if(e.previous_generation!=null) numbers.add(e.previous_generation);
    if(e.generation!=null) numbers.add(e.generation);
  }
  const ordered=[...numbers].sort((x,y)=>x-y);
  const n=ordered.indexOf(generation);
  return n<0||ordered.length<2?'':'委员'+(n+1);
}

function memberCard(m,s,personal='') {
  const id=m.agent_id, held=m.control!=='team', canRead=!!m.native?.verified_at || m.binding_id&&m.ticket_until>s.now;
  const compact=multiple(s);
  const inflight=s.deliveries.find(d=>d.recipient===id&&['delivering','uncertain'].includes(d.state));
  const wake=wakeInfo(m);
  const term=s.seat_terms?.find(t=>t.member===id);
  const waiting=term?.status==='waiting';
  const reminder=term?.reminder && s.deliveries.find(d=>d.message_id===term.reminder&&d.recipient===id);
  const heldMail=(s.seat_mail||[]).filter(x=>x.recipient===id).length;
  const warn=m.native && (m.counts.uncertain || wake.note);
  const direct=m.native, canLink=m.capabilities.native_link;
  const pending=!held && !m.link_paused && !m.capabilities.simulation && !m.counts.queued ? pendingWork(s,id) : [];
  const timing=direct?.turn_active&&!s.paused&&!m.busy?'active':m.timing || (s.paused?'paused':m.busy?'next_turn':'manual');
  const dispatch={active:'待推送当前轮',manual:'等待原会话领取',next_turn:'忙碌中，等待下一轮领取',paused:'全组已暂停派发',expired:'等待原会话领取新票',unbound:'等待接入'};
  const name=memberTitle(m,compact), alias=memberTitle(m);
  const isDirect=personal===id;
  const details=mini('member',alias+' 接入管理','more',id);
  const current=m.link_paused?'接线已暂停':held?'已接管':waiting?handoffState(s,m,reminder):term?.status==='vacant'?'空席 · 等待接任':
    m.has_seat&&!m.native?'原对话已断开':bindingState(m,s.now);
  const mode=!direct?.auto?'主动收件':m.adapter==='antigravity'?'编号通知':
    direct.turn_mode==='queue'?'仅排队':direct.turn_active?'本轮已接入':'直达优先';
  const timingLabel=compact&&direct&&!m.link_paused&&!held&&!waiting&&!warn&&!wake.checking?mode:'';
  return `<article class="member${held?' locked':''}${compact?' compact':''}" data-member="${esc(id)}">
    <div class="row memberTitle">${grouped(s)?'':avatar(id)}
      <button type="button" data-act="direct" data-id="${esc(id)}" aria-label="${esc('与'+alias+'定向对话')}" title="${esc('与'+alias+'定向对话')}" class="contact grow"${isDirect?' aria-current="true"':''}>
        <b>${esc(name)}</b>${m.is_head?'<em class="headBadge">组长</em>':''}${m.busy?'<em>忙碌</em>':''}
      </button>
      ${m.counts.queued?`<span class="count" title="待收件数">${icon('inbox')} ${m.counts.queued}</span>`:''}
      ${compact?details:''}
    </div>
    <div class="availability">
      <span class="light ${m.link_paused?'gray':held||warn||waiting?'amber':canRead||m.native?'':'gray'}"></span>
      <span>${timingLabel&&direct?.verified_at?'已接通':current}</span>
      ${timingLabel?`<small>${timingLabel}</small>`:compact?'':`<small data-seen="${m.last_seen||''}" title="${date(m.last_seen)}">${relative(s.now,m.last_seen)}</small>`}
    </div>
    ${held?`<p class="warning">已停止新派发，原有工作需另行核实。${m.resume_requested?'已申请恢复。':''}</p>`:''}
    ${!compact&&!held&&wake.note?`<p class="warning">${esc(wake.note)}</p>`:''}
    ${!held&&!waiting&&direct&&m.counts.uncertain?`<p class="warning">${inflight?.wake_status==='awaiting_read'?'提示已排队较久，后续通知暂停。请检查原聊天状态，勿重复发送。':'上次投递待核实，后续通知暂停。不会自动重发。'}</p>`:''}
    ${!compact&&!held&&!waiting&&direct&&m.counts.delivering?`<p class="note">${noticeState(inflight?.wake_status,m.adapter)}</p>`:''}
    ${m.entry_pending?`<p class="note">${m.review_entry?'已生成复核指令，等待原聊天提交结论':'已生成指令，原聊天尚未同步'}。${time(m.ticket_until)} 前有效。若正在处理，请勿重复生成。</p>`:
       !compact && !held && !warn && !wake.checking && !waiting && m.counts.queued && dispatch[timing]?`<p class="note">${dispatch[timing]}</p>`:''}
    ${pending.length && (!term||term.status==='active') ? button('task',`${pending.length} 项待办 · ${status[pending[0].state]}`,'list',pending[0].id,'linkRow workPending'):''}
    ${!m.link_paused&&!held&&direct&&waiting?button('acceptInfo','查看交接确认指令','copy',id,'linkRow workPending'):''}
    ${term?.status==='vacant'?button('copyJoin','复制接入指令','copy',id,'linkRow workPending'):''}
    ${heldMail?button('seatInbox','交接 · '+heldMail+' 条待处理','inbox',id,'linkRow'):''}
    ${compact?'':`<div class="memberButtons">
      ${button(held?'resume':'hold',held?'恢复':'接管',held?'play':'pause',id,'small')}
      ${held?'':direct?button('toggleWake',direct.auto?'暂停唤醒':'开启唤醒',direct.auto?'pause':'play',id,'small'):
        waiting?button('linkNative','恢复原对话','link',id,'small'):
        m.binding_id && !m.capabilities.simulation?button('entry','本轮收件','copy',id,'small'):
        m.binding_id?button('prompt','收件提示','copy',id,'small'):canLink?button('linkNative','连接原聊天','link',id,'small'):button('pair','配对','link',id,'small')}
      ${details}
    </div>
    ${held?'':turnButton(direct,id)}
    ${s.management&&m.adapter==='codex'?button('settings','项目直达设置','','codex','linkRow'):''}
    ${!held&&!waiting&&!direct&&canLink&&m.binding_id?button('linkNative','连接原聊天','link',id,'linkRow offerLink'):''}`}
  </article>`;
}

function teamCard(s,g,personal) {
  const id=g.group_id, list=rosterFor(s,id), current=head(s,id);
  const open=expanded(s,id), contacts=list.filter(active).length;
  const pending=list.reduce((n,m)=>n+(m.counts?.queued||0),0);
  const alert=list.some(m=>m.resume_requested||m.counts?.uncertain||
    s.seat_terms?.some(t=>t.member===m.agent_id&&t.status!=='active'));
  const summary=current?'组长 '+memberTitle(current,true)+(current.link_paused?' · 已暂停':active(current)?'':' · 未连接'):'组长空缺';
  return `<div class="committeeGroup" data-group="${esc(id)}">
    <button type="button" class="groupTitle" data-act="toggleGroup" data-id="${esc(id)}" aria-expanded="${open}" aria-controls="group-${esc(id)}">
      ${avatar(id,true)}
      <span class="grow"><strong>${pretty(id)} 委员组</strong>${open&&(current||!contacts)?'':`<small>${esc(summary)}</small>`}</span>
      ${!open&&(alert||pending)?`<span class="num attention">${alert?'待处理':pending+' 待收'}</span>`:`<small>${contacts}/${list.length} 接通</small>`}
      ${icon(open?'down':'chevron')}
    </button>
    <div id="group-${esc(id)}" class="groupList"${open?'':' hidden'}>
      ${list.map(m=>memberCard(m,s,personal)).join('')}
      ${button('addMember','接入委员','plus',id,'addMember small')}
    </div>
  </div>`;
}

export function updateSeen(now) {
  for(const el of document.querySelectorAll('[data-seen]')) el.textContent=relative(now,Number(el.dataset.seen));
}

let lastMembers;
export function renderSide(s,selected,personal='') {
  const closed=s.line.ended!=null;
  $('members').hidden=closed||s.line.empty;
  const menu=$('members'), focus=menu.contains(document.activeElement)?document.activeElement.dataset:null;
  const content=closed||s.line.empty?'':grouped(s)?s.groups.map(g=>teamCard(s,g,personal)).join(''):
    s.members.map(m=>memberCard(m,s,personal)).join('');
  if(lastMembers!==content){
    lastMembers=content;
    menu.innerHTML=content;
    if(focus?.act) Array.from(menu.querySelectorAll('button')).find(b=>
      b.dataset.act===focus.act&&b.dataset.id===focus.id)?.focus({preventScroll:true});
  }
  $('taskHeading').hidden=s.line.empty || (closed&&!s.tasks.length);
  $('tasks').hidden=$('taskHeading').hidden;
  $('newTask').hidden=closed;
  const entries=[];
  function addTasks(parent) {
    s.tasks.filter(t=>t.parent_id===parent).reverse().forEach(t=>{
      const role=t.needs_reassignment?'需重新指派':awaitingLeader(t)?'委员长':t.state==='review'?prettyMember(s,t.reviewer)+' 复核':prettyMember(s,t.assignee);
      entries.push(`<button data-act="task" data-id="${t.id}" class="taskItem ${t.id===selected?'current':''} ${parent?'child':''}">
        <span class="row">${icon(parent?'branch':'list')}<b>${esc(t.title)}</b></span>
        <span class="taskMeta">${badge(t)}<span>${role} · v${t.version}</span></span>
      </button>`);
      addTasks(t.id);
    });
  }
  addTasks(null);
  $('tasks').innerHTML=`<button class="allItem ${selected||personal?'':'current'}" data-act="task" data-id="">
    ${icon('chat')} 全部讨论 <span class="grow"></span>${s.messages.length}</button>`+
    (entries.join('')||'<p class="muted hint">暂无任务。新建任务后，可按任务查看讨论和验证结果。</p>')+
    (s.lab_available && !s.line.empty && !closed && !s.line.linked.length && (!s.tasks.length || s.members.some(m=>m.capabilities.simulation))?button('sample','用均值函数示例开始','plus','','linkRow'):'');
}

const types={handoff:'交接提醒',task:'任务',revision:'新版本',response:'任务回应',result:'提交成果',review:'复核',
  cancel:'取消',close:'关闭',finding:'发现',decision:'已授权',disagreement:'分歧'};
function approvalStatus(s,m){
  if(!m.approval) return '';
  if(m.approval==='pending' && s.line.ended==null) {
    const held=s.members.some(a=>a.agent_id===m.sender&&a.control!=='team');
    return `<span class="pendingLabel">待审批 · 尚未投递</span>
      ${held?'<small>发件人已接管，恢复后可通过</small>':button('approveMessage','通过','check',m.id,'small primary')}
      ${button('rejectMessage','驳回','',m.id,'small dangerText')}`;
  }
  const text={approved:'已通过',rejected:'已驳回 · 未投递',invalid:'已失效 · '+(m.approval_reason||'未投递')};
  return `<span class="decision ${esc(m.approval)}" title="${date(m.approval_at)}">${esc(text[m.approval])}</span>`;
}
function message(s,m,records,all,task,selected) {
  const quote=all.get(m.reply_to);
  const closed=s.line.ended!=null;
  const target=replyTo(m);
  const samePerson=m.sender==='leader'?m.recipient_numbers?.[target]!=null&&m.recipient_numbers[target]===member(s,target)?.member_no:
    m.sender_generation===member(s,target)?.generation;
  const canReply=!closed&&m.kind!=='handoff'&&released(m)&&(!task||(!done(task)&&!task.needs_reassignment&&task.version===m.version))&&
    (!m.expires||m.expires>s.now)&&(!multiple(s)||!broadcast(m)&&samePerson)&&!(m.sender==='leader'&&records.some(d=>d.route_stale));
  const audience=`<span class="audience">${icon('arrow')} ${esc(audienceName(m))}</span>`;
  const author=member(s,m.sender);
  const signature=m.sender_label||[label(m.sender),termName(s,m.sender,m.sender_generation)].filter(Boolean).join(' ');
  const states=records.map(d=>`<span class="receipt ${d.state}" title="${esc(d.note||date(d.acked_at||d.claimed_at||m.sent_at))}">
    ${d.state==='acked'?icon('check2'):d.state==='claimed'?icon('check'):icon('clock')}
    ${records.length>1?esc(recipientName(m,d.recipient))+' ':''}${receiptLabel(s,d)}</span>`).join('');
  return `<article class="message ${m.kind}${m.approval==='pending'?' awaitingApproval':''}" data-message="${m.id}" tabindex="-1">${avatar(author&&grouped(s)?groupId(author):m.sender)}
    <div class="grow"><div class="msgHead"><b${m.sender_head?' title="发信时为组长"':''}>${esc(signature)}</b>${audience}
      ${types[m.kind]?`<em>${types[m.kind]}</em>`:''}${m.version?`<small>v${m.version}</small>`:''}
      <time title="${date(m.sent_at)} · ${m.id}${m.rules_version?` · 发送时准则 v${m.rules_version}`:''}">${time(m.sent_at)}</time></div>
      ${task&&!selected?button('task',task.title,'list',task.id,'contextTask'):''}
      ${quote?`<button type="button" class="quoted" data-act="jump" data-id="${quote.id}" title="跳到原消息">${icon('reply')} <span>${esc(senderName(quote))} · ${esc(quote.body)}</span></button>`:''}
      ${m.kind==='handoff'?`<details class="seatInstruction"><summary>请新对话确认交接</summary><p>${esc(m.body)}</p></details>`:`<p>${esc(m.body)}</p>`}
      <div class="receipts">${approvalStatus(s,m)}
        ${states?`<button class="details" data-act="delivery" data-id="${m.id}" title="查看投递详情">${states}</button>`:m.approval?'':'<small>委员长可见</small>'}
        ${canReply?button('reply','回复','reply',m.id,'replyBtn'):''}</div>
    </div>
  </article>`;
}

function empty(s,filter,query,person) {
  if(person&&!query)return '<div class="empty"><h2>暂无定向消息</h2><p>这里只显示你与 '+esc(memberTitle(person))+' 在本线的定向交流。</p></div>';
  if(!query&&filter==='approval') return '<div class="empty"><h2>没有待审批的消息</h2><p>通过和驳回记录可在「团队讨论」中查看。</p></div>';
  if(query||filter!=='all') return '<div class="empty"><h2>没有匹配的消息</h2><p>试试其他关键词或筛选条件。</p></div>';
  const fresh=s.line.empty;
  const connected=(s.line.connected_groups||s.line.linked).length===2;
  const title=fresh?'新建一条连线':s.line.ended!=null?'这条连线没有消息':connected?'两端已连接':'等待聊天接入';
  const note=fresh?'先为连线取个名字，再从两个聊天分别申请接入，无需交换会话 ID。':
    s.line.ended!=null?'这条记录已解绑。':connected?'可以在这里发送消息，或从任一原聊天开始交流。':
    '在待接入的聊天里说「用 committee 把当前聊天接到『'+esc(s.line.name)+'』」，再回这里核对尾号。无需对方 ID。';
  return `<section class="empty"><div class="diagram"><span>C</span>${icon('chat')}<span>A</span></div>
    <h2>${title}</h2><p>${note}</p>
    ${fresh?button('newLine','新建连线','plus','','primary'):''}
    ${s.link_requests.length?button('connections','查看连线申请','inbox','','small'):''}
    ${fresh&&s.lab_available&&!s.lines.length?button('sample','用均值函数示例开始','','','linkRow'):''}</section>`;
}

let firstId, queueKey;
export function rememberFeed(){
  const feed=$('feed');
  return {firstId,queueKey,top:feed.scrollTop,bottom:feed.scrollHeight-feed.scrollTop-feed.clientHeight<45};
}
export function restoreFeed(saved){
  firstId=saved.firstId;queueKey=saved.queueKey;
}
export function renderFeed(s,selected,filter,scroll=false,focus='',personal='') {
  const task=s.tasks.find(t=>t.id===selected);
  const person=personal?member(s,personal):null;
  const reviewing=filter==='approval';
  const count=s.messages.filter(m=>m.approval==='pending').length;
  $('approvalTab').hidden=s.line.ended!=null||(!s.library&&!reviewing&&!count&&s.approval_mode!=='manual');
  $('rulesTab').hidden=!s.library;
  $('approvalCount').textContent=count;
  $('approvalCount').classList.toggle('attention',count>0);
  $('center').classList.toggle('reviewing',reviewing);
  $('room').textContent=person?memberTitle(person):task?.title || (s.line.empty?'团队讨论':s.line.name);
  $('room').title=$('room').textContent;
  $('backToLine').hidden=!selected&&!person;
  const query=$('findMessage').value.trim().toLowerCase();
  // The parent view must still alert the leader to requests made in a child task.
  const family=taskFamily(s.tasks,selected);
  const finished=new Set(s.tasks.filter(done).map(t=>t.id));
  const scoped=['codex','antigravity','cross'].includes(filter);
  const inScope=m=>(!person||directedTo(m,person))&&(!scoped||m.scope===filter);
  const queued=new Set(s.messages.filter(m=>inScope(m)&&(!selected||family.has(m.task_id))&&!finished.has(m.task_id)).map(m=>m.id));
  const cutoff=new Map(s.members.map(m=>[m.agent_id,m.native?.after_position??0]));
  const pendingSeats=new Set((s.seat_terms||[]).filter(t=>t.status!=='active').map(t=>t.member));
  const recipients=new Set(s.deliveries.filter(d=>d.state==='queued'&&queued.has(d.message_id)
    &&d.position>cutoff.get(d.recipient)&&!pendingSeats.has(d.recipient)&&!heldForChair(s,d)).map(d=>d.recipient));
  const manual=s.line.ended!=null?[]:s.members.filter(m=>!m.link_paused&&(!person||m.agent_id===personal)&&recipients.has(m.agent_id) && !m.capabilities.simulation &&
    !wakeInfo(m).ready && !wakeInfo(m).checking && !m.counts.uncertain &&
    !m.entry_pending && !m.busy && m.control==='team');
  const hint=$('manual');
  hint.hidden=reviewing||!manual.length||!!s.paused;
  if (hint.hidden) hint.replaceChildren();
  if (!hint.hidden) {
    const buttons=manual.map(m=>button(m.native?'prompt':m.binding_id?'entry':'linkNative',memberTitle(m)+(m.native?' · 收件提示':m.binding_id?' · 本轮收件':' · 先配对'),m.binding_id?'copy':'link',m.agent_id,'small')).join('');
    const body=`<p>${selected && family.size>1?'含下级委派。':''}等上一轮结束，分别复制下方指令，粘到对应的原聊天并发送。</p><div class="row">${buttons}</div>`;
    const open=hint.querySelector('details')?.open&&hint.dataset.line===s.line.id;
    hint.dataset.line=s.line.id;
    hint.innerHTML=multiple(s)?`<details${open?' open':''}><summary>已入队 · ${manual.length} 位委员需主动收件</summary>${body}</details>`:
      '<strong>已入队 · 原聊天不会自动开始</strong>'+body;
  }

  const feed=$('feed'), atBottom=feed.scrollHeight-feed.scrollTop-feed.clientHeight<45;
  const list=s.messages.filter(m=>{
    if(!inScope(m))return false;
    if(selected && selected!==m.task_id) return false;
    if(reviewing && m.approval!=='pending') return false;
    if(filter==='knowledge' && !released(m)) return false;
    if(filter==='public' && !broadcast(m)) return false;
    if(filter==='direct' && broadcast(m)) return false;
    if(filter==='knowledge' && (!broadcast(m) || !['decision','finding','disagreement','revision','result','review'].includes(m.kind))) return false;
    return !query||[m.body,senderName(m),audienceName(m),m.id,...Object.values(m.recipient_labels||{})].some(t=>t?.toLowerCase().includes(query));
  });
  $('matches').textContent=list.length+' 条';
  const key=JSON.stringify([s.line.id,selected,personal,filter,query]);
  const previous=feed.scrollHeight-feed.scrollTop;
  let from=reviewing?0:Math.max(list.length-80,0);
  if(!reviewing && queueKey===key && !scroll && firstId) from=Math.max(list.findIndex(m=>m.id===firstId),0);
  if(focus==='more') from=Math.max(from-80,0);
  else if(focus) from=Math.max(list.findIndex(m=>m.id===focus)-12,0);
  firstId=list[from]?.id;
  queueKey=key;
  const all=new Map(s.messages.map(m=>[m.id,m])), delivery=new Map();
  const tasks=new Map(s.tasks.map(t=>[t.id,t]));
  for (const d of s.deliveries) {
    if (!delivery.has(d.message_id)) delivery.set(d.message_id,[]);
    delivery.get(d.message_id).push(d);
  }
  let day='';
  const switches=(filter==='all'&&!selected&&!query&&!person?s.seat_events||[]:[])
      .filter(e=>['release','replace','join','accept'].includes(e.action));
  const change={release:'单端解绑，等待接任',replace:'已更换对话',join:'新对话已接入',accept:'已确认交接'};
  const milestones=(low,high)=>switches.filter(e=>e.after_seq>=low&&e.after_seq<high).map(e=>
    `<div class="seatNotice">${time(e.at)} · ${pretty(member(s,e.member)?.group_id||e.member)} ${termName(s,e.member,e.generation??e.previous_generation)} ${change[e.action]}</div>`).join('');
  const items=list.slice(from).map((m,i)=>{
    const now=new Date(m.sent_at*1000).toLocaleDateString('zh-CN',{year:'numeric',month:'long',day:'numeric'});
    const heading=day!==now?`<div class="day">${now}</div>`:'';
    day=now;
    const after=milestones(m.seq,list[from+i+1]?.seq??Infinity);
    return heading+(!i&&!from?milestones(0,m.seq):'')+message(s,m,delivery.get(m.id)||[],all,tasks.get(m.task_id),selected)+after;
  });
  const html=(from?button('more','查看更早的消息（'+from+'）','history','','older small'):'')+items.join('');
  if(!list.length) feed.innerHTML=milestones(0,Infinity)+empty(s,filter,query,person);
  else feed.innerHTML=html;
  if(reviewing){
    const note=document.createElement('p');
    note.className='approvalGuide';
    note.textContent=s.approval_mode==='manual'?'本连线的智能体消息、回复和群发通过后才会投递。委员长指令、任务流程和回执照常运行。':'新消息自动放行。此前进入队列的消息仍须逐条审批。';
    feed.prepend(note);
    if(scroll) feed.scrollTop=0;
  } else if(focus==='more') feed.scrollTop=feed.scrollHeight-previous;
  else if(focus){
    const match=feed.querySelector('[data-message="'+focus+'"]');
    match?.scrollIntoView({block:'center'});
    match?.classList.add('highlight');
    match?.focus({preventScroll:true});
  } else if(scroll||atBottom) feed.scrollTop=feed.scrollHeight;
  $('jumpLatest').hidden=feed.scrollHeight-feed.scrollTop-feed.clientHeight<95;
}

function missingReview(s,t,r) {
  if (t.state!=='review'||t.version!==r.version) return '<small>此成果不再等待复核</small>';
  const member=s.members.find(m=>m.agent_id===t.reviewer);
  const letter=s.messages.find(m=>m.kind==='result'&&m.task_id===t.id&&m.version===t.version);
  const received=letter && s.deliveries.some(d=>d.message_id===letter.id&&d.recipient===t.reviewer&&
    d.state==='acked'&&d.generation===member.generation&&d.epoch===member.epoch);
  if (!received||!member.binding_id||member.capabilities.simulation||member.native) return '<small>待复核</small>';
  const waiting=s.paused||member.busy||member.entry_pending||member.control!=='team'||
    ['queued','claimed','delivering','uncertain'].some(k=>member.counts[k]);
  return `<p class="note">${prettyMember(s,t.reviewer)} 已确认收件，尚未提交复核结论。</p>`+
    (waiting?'':button('reviewEntry','缺票时仅补交复核','copy',r.id,'small'));
}

export function evidence(s,t) {
  const results=s.results.filter(r=>r.task_id===t.id).reverse();
  if (!results.length) return '<p class="muted">尚未提交成果和验证记录。</p>';
  return results.map(r=>{
    const review=s.reviews.find(v=>v.result_id===r.id);
    return `<div class="proof"><div class="row"><b>${prettyMember(s,r.author)} · v${r.version}</b>
      <span class="grow"></span><small>${date(r.submitted)}</small></div>
      <p>${esc(r.summary)}</p>
      ${r.artifacts.map(ref=>`<code>${icon('file')}${esc(ref)}</code>`).join('')}
      ${r.evidence.map(ev=>`<p class="test">${esc(ev)}</p>`).join('')}
      ${r.artifacts.length&&r.evidence.length?'':'<p class="warning">缺少产物或验证证据，无法通过复核。</p>'}
      ${review?`<div class="reviewNote ${review.verdict}"><b>${prettyMember(s,review.author)} · ${verdicts[review.verdict]}</b>
        <p>${esc(review.comment)}</p></div>`:missingReview(s,t,r)}
    </div>`;
  }).join('');
}

export function renderDetail(s,selected) {
  const t=s.tasks.find(t=>t.id===selected);
  if (!t) {
    $('detail').innerHTML='';
    $('detail').hidden=true;
    return;
  }
  $('detail').hidden=false;
  const passed=s.results.some(r=>r.task_id===t.id&&r.version===t.version&&s.reviews.some(v=>v.result_id===r.id&&v.verdict==='pass'));
  const actor=s.members.find(m=>m.agent_id===t.assignee);
  const held=actor.control!=='team';
  const readonly=s.line.ended!=null;
  const anyJobs=s.jobs.filter(j=>j.task_id===t.id);
  $('detail').innerHTML=`<div class="titleLine"><h2>任务详情</h2>${mini('task','回到概况','x')}</div>
    <div class="taskHeading">${badge(t)}<code>${t.id}</code>${button('versions','v'+t.version,'history',t.id,'small')}</div>
    <h2 class="bigTitle">${esc(t.title)}</h2><p class="description">${esc(t.instruction)}</p>
    ${t.parent_id?button('task','父任务 '+t.parent_id,'branch',t.parent_id,'linkRow'):''}
    <div class="personLine"><span>执行</span>${avatar(actor?.group_id||t.assignee,true)}${prettyMember(s,t.assignee)}
      <span class="grow"></span>${readonly?'':button(held?'resume':'hold',held?'恢复':'接管',held?'play':'pause',t.assignee,'small')}</div>
    <div class="personLine"><span>复核</span>${avatar(member(s,t.reviewer)?.group_id||t.reviewer,true)}${prettyMember(s,t.reviewer)}</div>
    ${t.needs_reassignment?'<p class="warning">组长或接线已变化，请核对执行与复核人，重新指派或取消此任务。</p>':''}
    ${t.reason?`<p class="${t.state==='blocked'?'warning':'note'}">${esc(t.reason)}</p>`:''}
    <section><div class="titleLine"><h3>验收条件</h3>${readonly||done(t)?'':mini('revise','修改验收条件','edit',t.id)}</div>
      <ol>${t.acceptance.map(c=>`<li>${esc(c)}</li>`).join('')}</ol>
      <small>返工 ${t.reworks} / ${t.budget}${t.deadline?' · 截止 '+date(t.deadline):''}</small></section>
    <section><h3>成果与复核</h3>${evidence(s,t)}</section>
    ${anyJobs.length?`<section><h3>外部作业</h3>${anyJobs.map(j=>`<p>${esc(j.id)} · ${jobs[j.state]}<br>${esc(j.ref)}</p>`).join('')}</section>`:''}
    ${readonly||done(t)?'':`<div class="taskActions">
       ${button('reassign','改派','',t.id)}${button('cancel','取消任务','',t.id,'dangerText')}
       ${['blocked','review'].includes(t.state)?button('return','退回','',t.id):''}
       ${passed&&t.state==='review'?button('close','关闭任务','check',t.id,'primary'):''}</div>`}`;
}
