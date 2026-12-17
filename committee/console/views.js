export const $ = id => document.getElementById(id);
export const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
export const icon = name => `<svg class="i" aria-hidden="true"><use href="/assets/icons.svg#${name}"/></svg>`;
const names = new Map([['leader','组长'],['all','全组'],['codex','Codex'],['antigravity','Antigravity']]);
export const label = id => names.get(id) || id;
export const pretty = id => esc(label(id));
export const date = ts => ts ? new Date(ts*1000).toLocaleString('zh-CN',{hour12:false}) : '暂无记录';
const time = ts => new Date(ts*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false});
export const status = {pending:'待接受',running:'执行中',blocked:'阻塞',review:'待复核',completed:'已完成',cancelled:'已取消'};
export const receipts = {queued:'已入队',delivering:'投递中',claimed:'已领取',acked:'已确认',uncertain:'待核实',invalid:'已失效'};
export const verdicts = {pass:'通过',return:'退回',dispute:'有分歧'};
export const jobs = {new:'未启动',running:'运行中',ended:'已结束',unknown:'状态未知'};
export const done = task => ['cancelled','completed'].includes(task?.state);
const awaitingLeader=t=>t.state==='review' && t.reason==='复核通过，等待组长关闭';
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
export const badge = task => `<span class="badge ${task.state}">${awaitingLeader(task)?'待组长关闭':status[task.state]}</span>`;
export const button = (action,text,symbol='',id='',className='') =>
  `<button type="button" data-act="${action}" data-id="${esc(id)}" class="${className}">${symbol?icon(symbol):''}${esc(text)}</button>`;
export const mini = (action,text,symbol,id='') =>
  `<button type="button" class="iconOnly" data-act="${action}" data-id="${esc(id)}" aria-label="${esc(text)}" title="${esc(text)}">${icon(symbol)}</button>`;
export const opt = (value,text,selected) =>
  `<option value="${esc(value)}" ${selected===value?'selected':''}>${esc(text)}</option>`;
export const roster = (s,selected,all=false) => (all ? opt('all','全组广播',selected) : '') +
  s.members.map(m=>opt(m.agent_id,label(m.agent_id),selected)).join('');
export const issueList = s => ({
  tasks:s.tasks.filter(t=>t.state==='blocked' || t.state==='review'),
  held:s.members.filter(m=>m.resume_requested),
  receipts:s.deliveries.filter(d=>d.state==='uncertain'),
  jobs:s.jobs.filter(j=>j.state==='unknown' || j.state==='running'),
  disputes:s.messages.filter(m=>m.kind==='disagreement' && !m.task_id)
});

function avatar(id, small=false) {
  return `<span class="avatar user-${esc(id)} ${small?'tiny':''}">${esc(label(id).slice(0,1).toUpperCase())}</span>`;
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
  if (!n?.auto) return {title:'未开启',note:''};
  switch(n.route) {
    case 'local': return {title:'本机已定位原聊天',ready:true};
    case 'ready': return {title:'通知组件在线',ready:true};
    case 'checking': return {title:'正在核对原聊天',checking:true};
    case 'not_local': return {title:'本机找不到目标聊天',note:'Codex 本机队列找不到这段聊天，无法自动通知。新消息可在原聊天主动领取。'};
    case 'address': return {title:'地址不可用',note:'无法核实聊天地址，请检查连线。'};
    case 'offline': return {title:'通知组件离线',note:m.adapter==='codex'?'请打开 Codex 桌面端。':'请启用 Antigravity 的通知组件。'};
    case 'check_failed': return {title:'未能核实原聊天',note:'本机检查失败，未发通知。新消息可在原聊天主动领取。'};
    default: return {title:'目标未核实',note:'当前服务未提供目标检查结果。'};
  }
}
export function bindingState(m,now) {
  if (m.native) {
    if (m.native.status==='limit') return '已达到唤醒上限';
    if (m.native.status==='address') return '请重新核对会话';
    if (m.counts.uncertain) return '已绑定 · 投递待核实';
    if (m.native.auto && !wakeInfo(m).ready) return wakeInfo(m).checking?'已绑定 · 检查中':'已绑定 · 通知不可用';
    if (!m.native.verified_at) return '已登记 · 待首次收发';
    return m.native.auto?'已连线 · 自动通知':'已连线 · 主动收件';
  }
  if (!m.binding_id) return m.code_until>now?'等待配对':'未接入';
  if (m.ticket_until<=now) return '已绑定 · 需新票';
  return m.capabilities.simulation?'模拟演示':'已配对 · 手动收件';
}
export function renderBar(s) {
  const sim=s.members.every(m=>m.capabilities.simulation);
  $('project').innerHTML=`${icon('folder')}<span title="${esc(s.id)}">${esc(s.title)}</span>${sim?'<em>模拟</em>':''}`;
  const total=Object.values(issueList(s)).reduce((sum,items)=>sum+items.length,0);
  $('toolbar').innerHTML=`<span id="live"><span class="light"></span>服务在线</span>
    ${location.hash==='#monitor'?button('workgroup','工作组','chat'):button('monitor','团队监视','history')}
    ${button('pause',s.paused?'恢复派发':'暂停派发',s.paused?'play':'pause','',s.paused?'warn':'')}
    <button data-act="issues">${icon('inbox')}未决事项<span class="num ${total?'attention':''}">${total}</span></button>
    ${button('diagnose','连接诊断','signal')}
    <span class="leader">${avatar('leader',true)}组长</span>${mini('logout','退出控制台','logout')}`;
}

function memberCard(m,s) {
  const id=m.agent_id, held=m.control!=='team', canRead=!!m.native?.verified_at || m.binding_id&&m.ticket_until>s.now;
  const wake=wakeInfo(m);
  const warn=m.native && (m.counts.uncertain || wake.note);
  const direct=m.native, canLink=m.capabilities.native_link;
  const pending=!held && !m.capabilities.simulation && !m.counts.queued ? pendingWork(s,id) : [];
  const timing=m.timing || (s.paused?'paused':m.busy?'next_turn':'manual');
  const dispatch={manual:'等待原会话领取',next_turn:'忙碌中，等待下一轮领取',paused:'全组已暂停派发',expired:'等待原会话领取新票',unbound:'等待接入'};
  return `<article class="member ${held?'locked':''}">
    <div class="row">${avatar(id)}
      <div class="grow"><h3>${pretty(id)} ${m.busy?'<em>忙碌</em>':''}</h3>
        <small>${esc(m.capabilities.label)}</small>
      </div>
      <span class="count" title="待收件数">${icon('inbox')} ${m.counts.queued||0}</span>
    </div>
    <div class="model">${m.target_model?'目标 '+esc(m.target_model)+' · ':''}实际模型 <span>${esc(m.actual_model)}</span></div>
    <div class="availability">
      <span class="light ${held||warn?'amber':canRead?'':'gray'}"></span>
      <span>${held?'已接管':bindingState(m,s.now)}</span><small data-seen="${m.last_seen||''}" title="${date(m.last_seen)}">${relative(s.now,m.last_seen)}</small>
    </div>
    ${held?`<p class="warning">已停止新派发，原有工作需另行核实。${m.resume_requested?'已申请恢复。':''}</p>`:''}
    ${!held&&wake.note?`<p class="warning">${esc(wake.note)}</p>`:''}
    ${!held&&direct&&m.counts.uncertain?'<p class="warning">上次投递待核实，后续通知暂停。不会自动重发。</p>':''}
    ${!held&&direct&&m.counts.delivering?'<p class="note">正在投递，等原聊天确认收件。</p>':''}
    ${m.entry_pending?`<p class="note">${m.review_entry?'已生成复核指令，等待原聊天提交结论':'已生成指令，原聊天尚未同步'}。${time(m.ticket_until)} 前有效。若正在处理，请勿重复生成。</p>`:
       !held && !warn && !wake.checking && m.counts.queued && dispatch[timing]?`<p class="note">${dispatch[timing]}</p>`:''}
    ${pending.length ? button('task',`${pending.length} 项待办 · ${status[pending[0].state]}`,'list',pending[0].id,'linkRow workPending'):''}
    <div class="memberButtons">
      ${button(held?'resume':'hold',held?'恢复':'接管',held?'play':'pause',id,'small')}
      ${held?'':direct?button('toggleWake',direct.auto?'暂停唤醒':'开启唤醒',direct.auto?'pause':'play',id,'small'):
        m.binding_id && !m.capabilities.simulation?button('entry','本轮收件','copy',id,'small'):
        m.binding_id?button('prompt','收件提示','copy',id,'small'):button('pair','配对','link',id,'small')}
      ${mini('member',label(id)+' 接入管理','more',id)}
    </div>
    ${!held&&!direct&&canLink?button('linkNative','连接原聊天','link',id,'linkRow offerLink'):''}
  </article>`;
}

export function updateSeen(now) {
  for(const el of document.querySelectorAll('[data-seen]')) el.textContent=relative(now,Number(el.dataset.seen));
}

export function renderSide(s,selected) {
  const proposals=s.link_requests||[];
  $('proposals').hidden=!proposals.length;
  $('proposals').innerHTML=proposals.map(p=>`<article class="invitation">
    <strong>确认原聊天</strong>
    <p>核对会话 ID 尾号后再连线。确认后会单独检查自动通知能力。</p>
    ${p.targets.map(t=>`<div class="titleLine"><span>${pretty(t.agent_id)}</span><code>…${esc(t.suffix)}</code></div>`).join('')}
    <div class="row">${button('approveLink','确认连线','link',p.id,'primary small')}${button('declineLink','忽略','',p.id,'small')}</div>
    </article>`).join('');
  $('teamCount').textContent=s.members.length;
  $('members').innerHTML=s.members.map(m=>memberCard(m,s)).join('');
  const entries=[];
  function addTasks(parent) {
    s.tasks.filter(t=>t.parent_id===parent).reverse().forEach(t=>{
      const role=awaitingLeader(t)?'组长':t.state==='review'?pretty(t.reviewer)+' 复核':pretty(t.assignee);
      entries.push(`<button data-act="task" data-id="${t.id}" class="taskItem ${t.id===selected?'current':''} ${parent?'child':''}">
        <span class="row">${icon(parent?'branch':'list')}<b>${esc(t.title)}</b></span>
        <span class="taskMeta">${badge(t)}<span>${role} · v${t.version}</span></span>
      </button>`);
      addTasks(t.id);
    });
  }
  addTasks(null);
  $('tasks').innerHTML=`<button class="allItem ${selected?'':'current'}" data-act="task" data-id="">
    ${icon('chat')} 全部讨论 <span class="grow"></span>${s.messages.length}</button>`+
    (entries.join('')||'<p class="muted hint">暂无任务。新建任务后，可按任务查看讨论和验证结果。</p>')+
    (s.messages.length?button('sample','用均值函数示例开始','plus','','linkRow'):'');
}

const types={task:'任务',revision:'新版本',response:'任务回应',result:'提交成果',review:'复核',
  cancel:'取消',close:'关闭',finding:'发现',decision:'已授权',disagreement:'分歧'};
function message(s,m,map) {
  const quote = m.reply_to ? s.messages.find(q=>q.id===m.reply_to) : null;
  const records=map.get(m.id)||[];
  const task = s.tasks.find(t=>t.id===m.task_id);
  const canReply=(!task || (!done(task)&&task.version===m.version)) && (!m.expires||m.expires>s.now);
  const audience=m.audience==='all'?'':`<span class="audience">${icon('arrow')} ${pretty(m.audience)} · 组长可见</span>`;
  const states=records.map(d=>`<span class="receipt ${d.state}" title="${esc(d.note||date(d.acked_at||d.claimed_at||m.sent_at))}">
    ${d.state==='acked'?icon('check2'):d.state==='claimed'?icon('check'):icon('clock')}
    ${records.length>1?pretty(d.recipient)+' ':''}${receipts[d.state]}</span>`).join('');
  return `<article class="message ${m.kind}" data-message="${m.id}">${avatar(m.sender)}
    <div class="grow"><div class="msgHead"><b>${pretty(m.sender)}</b>${audience}
      ${types[m.kind]?`<em>${types[m.kind]}</em>`:''}${m.version?`<small>v${m.version}</small>`:''}
      <time title="${date(m.sent_at)} · ${m.id}">${time(m.sent_at)}</time></div>
      ${quote?`<blockquote>${pretty(quote.sender)} · ${esc(quote.body)}</blockquote>`:''}
      <p>${esc(m.body)}</p>
      <div class="receipts">${states||'<small>组长可见</small>'}
        ${canReply?button('reply','回复','reply',m.id,'replyBtn'):''}</div>
    </div>
  </article>`;
}

export function renderFeed(s,selected,filter,scroll=false) {
  const task=s.tasks.find(t=>t.id===selected);
  $('room').textContent=task?.title || '团队讨论';
  // The parent view must still alert the leader to requests made in a child task.
  const family=taskFamily(s.tasks,selected);
  const finished=new Set(s.tasks.filter(done).map(t=>t.id));
  const queued=new Set(s.messages.filter(m=>(!selected||family.has(m.task_id))&&!finished.has(m.task_id)).map(m=>m.id));
  const cutoff=new Map(s.members.map(m=>[m.agent_id,m.native?.after_position??0]));
  const recipients=new Set(s.deliveries.filter(d=>d.state==='queued'&&queued.has(d.message_id)&&d.position>cutoff.get(d.recipient)).map(d=>d.recipient));
  const manual=s.members.filter(m=>recipients.has(m.agent_id) && !m.capabilities.simulation &&
    !wakeInfo(m).ready && !wakeInfo(m).checking && !m.counts.uncertain &&
    !m.entry_pending && !m.busy && m.control==='team');
  const hint=$('manual');
  hint.hidden=!manual.length||!!s.paused;
  if (!hint.hidden) {
    const buttons=manual.map(m=>button(m.native?'prompt':m.binding_id?'entry':'pair',label(m.agent_id)+(m.native?' · 收件提示':m.binding_id?' · 本轮收件':' · 先配对'),m.binding_id?'copy':'link',m.agent_id,'small')).join('');
    hint.innerHTML=`<strong>已入队 · 原聊天不会自动开始</strong>
      <p>${selected && family.size>1?'含下级委派。':''}等上一轮结束，分别复制下方指令，粘到对应的原聊天并发送。</p><div class="row">${buttons}</div>`;
  }
  const feed=$('feed'), atBottom=feed.scrollHeight-feed.scrollTop-feed.clientHeight < 40;
  const groups=new Map(), delivery=new Map();
  for (const d of s.deliveries) {
    if (!delivery.has(d.message_id)) delivery.set(d.message_id,[]);
    delivery.get(d.message_id).push(d);
  }
  for (const m of s.messages) {
    if (selected && selected!==m.task_id) continue;
    if (filter==='public' && m.audience!=='all') continue;
    if (filter==='direct' && m.audience==='all') continue;
    if (filter==='knowledge' && (m.audience!=='all' || !['decision','finding','disagreement','revision','result','review'].includes(m.kind))) continue;
    if (!groups.has(m.task_id)) groups.set(m.task_id,[]);
    groups.get(m.task_id).push(m);
  }
  feed.innerHTML=Array.from(groups).sort((a,b)=>a[1].at(-1).seq-b[1].at(-1).seq).map(([key,items])=>{
    const linked=s.tasks.find(t=>t.id===key);
    const heading=!selected?`<button class="thread" data-act="task" data-id="${key||''}">
      ${icon(key?'list':'chat')}<b>${esc(linked?.title||'自由讨论')}</b>${key?badge(linked):''}${icon('chevron')}</button>`:'';
    return heading+items.map(m=>message(s,m,delivery)).join('');
  }).join('');
  if (!groups.size) {
    const fresh=!s.tasks.length && filter==='all';
    feed.innerHTML=`<section class="empty"><div class="diagram"><span>C</span>${icon('chat')}<span>A</span></div>
      <h2>${fresh?'发布第一个协作任务':'这里还没有消息'}</h2>
      <p>${fresh?'指定执行者和复核者，写下可验证的验收条件。<br>未接入时任务会留在队列，等待目标窗口领取。':'可切换筛选条件，或在下方发起讨论。'}</p>
      ${fresh?button('sample','用均值函数示例开始','plus','','primary'):''}</section>`;
  }
  if (scroll||atBottom) feed.scrollTop=feed.scrollHeight;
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
  return `<p class="note">${pretty(t.reviewer)} 已确认收件，尚未提交复核结论。</p>`+
    (waiting?'':button('reviewEntry','缺票时仅补交复核','copy',r.id,'small'));
}

export function evidence(s,t) {
  const results=s.results.filter(r=>r.task_id===t.id).reverse();
  if (!results.length) return '<p class="muted">尚未提交成果和验证记录。</p>';
  return results.map(r=>{
    const review=s.reviews.find(v=>v.result_id===r.id);
    return `<div class="proof"><div class="row"><b>${pretty(r.author)} · v${r.version}</b>
      <span class="grow"></span><small>${date(r.submitted)}</small></div>
      <p>${esc(r.summary)}</p>
      ${r.artifacts.map(ref=>`<code>${icon('file')}${esc(ref)}</code>`).join('')}
      ${r.evidence.map(ev=>`<p class="test">${esc(ev)}</p>`).join('')}
      ${r.artifacts.length&&r.evidence.length?'':'<p class="warning">缺少产物或验证证据，无法通过复核。</p>'}
      ${review?`<div class="reviewNote ${review.verdict}"><b>${pretty(review.author)} · ${verdicts[review.verdict]}</b>
        <p>${esc(review.comment)}</p></div>`:missingReview(s,t,r)}
    </div>`;
  }).join('');
}

export function renderDetail(s,selected) {
  const t=s.tasks.find(t=>t.id===selected);
  const open=s.tasks.filter(t=>!done(t));
  if (!t) {
    const count=x=>s.deliveries.filter(d=>d.state===x).length;
    const total=s.tasks.filter(t=>t.state==='completed').length;
    $('right').innerHTML=`<h2>工作组概况</h2>
      <div class="stats"><div><strong>${count('queued')}</strong>已入队</div><div><strong>${count('claimed')}</strong>已领取</div>
      <div><strong>${total}</strong>已完成任务</div></div>
      <section><h3>待处理任务 <span class="num">${open.length}</span></h3>
      ${open.slice(-5).map(x=>button('task',x.title,'list',x.id,'linkRow')).join('')||'<p class="muted">暂无待处理任务</p>'}</section>
      <section><h3>成员如何收件</h3><p class="muted">默认等待原会话主动领取。只把配对和收件指令粘贴到指定窗口。没有回执时，不会自动重发。</p>
      ${s.members.map(m=>button('prompt',label(m.agent_id)+' · 复制收件提示','copy',m.agent_id,'linkRow')).join('')}</section>
      <section><h3>可见范围</h3><p class="muted">全组讨论对项目成员公开。定向消息仅发送者、接收者和组长可见。原生私聊由你决定是否公开。</p>
      ${button('diagnose','查看接入能力','signal','','linkRow')}</section>`;
    return;
  }
  const passed=s.results.some(r=>r.task_id===t.id&&r.version===t.version&&s.reviews.some(v=>v.result_id===r.id&&v.verdict==='pass'));
  const actor=s.members.find(m=>m.agent_id===t.assignee);
  const held=actor.control!=='team';
  const anyJobs=s.jobs.filter(j=>j.task_id===t.id);
  $('right').innerHTML=`<div class="titleLine"><h2>任务详情</h2>${mini('task','回到概况','x')}</div>
    <div class="taskHeading">${badge(t)}<code>${t.id}</code>${button('versions','v'+t.version,'history',t.id,'small')}</div>
    <h2 class="bigTitle">${esc(t.title)}</h2><p class="description">${esc(t.instruction)}</p>
    ${t.parent_id?button('task','父任务 '+t.parent_id,'branch',t.parent_id,'linkRow'):''}
    <div class="personLine"><span>执行</span>${avatar(t.assignee,true)}${pretty(t.assignee)}
      <span class="grow"></span>${button(held?'resume':'hold',held?'恢复':'接管',held?'play':'pause',t.assignee,'small')}</div>
    <div class="personLine"><span>复核</span>${avatar(t.reviewer,true)}${pretty(t.reviewer)}</div>
    ${t.reason?`<p class="${t.state==='blocked'?'warning':'note'}">${esc(t.reason)}</p>`:''}
    <section><div class="titleLine"><h3>验收条件</h3>${done(t)?'':mini('revise','修改验收条件','edit',t.id)}</div>
      <ol>${t.acceptance.map(c=>`<li>${esc(c)}</li>`).join('')}</ol>
      <small>返工 ${t.reworks} / ${t.budget}${t.deadline?' · 截止 '+date(t.deadline):''}</small></section>
    <section><h3>成果与复核</h3>${evidence(s,t)}</section>
    ${anyJobs.length?`<section><h3>外部作业</h3>${anyJobs.map(j=>`<p>${esc(j.id)} · ${jobs[j.state]}<br>${esc(j.ref)}</p>`).join('')}</section>`:''}
    ${done(t)?'':`<div class="taskActions">
       ${button('reassign','改派','',t.id)}${button('cancel','取消任务','',t.id,'dangerText')}
       ${['blocked','review'].includes(t.state)?button('return','退回','',t.id):''}
       ${passed&&t.state==='review'?button('close','关闭任务','check',t.id,'primary'):''}</div>`}`;
}
