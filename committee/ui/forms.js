import {$,esc,pretty,prettyMember,label,button,mini,roster,opt,done,date,issueList,jobs,bindingState,wakeInfo,pendingWork,workLabel,turnButton} from './views.js';
import {address,available,group,grouped,groupId,head,member,memberName,memberTitle,multiple,preview,restricted,reviewers,senderName} from './groups.js';

function input(text,name,value='',size=300) {
  return `<label>${text}<input name="${name}" maxlength="${size}" value="${esc(value)}" required></label>`;
}
function area(text,name,value='',rows=3,max=4000) {
  return `<label>${text}<textarea name="${name}" rows="${rows}" maxlength="${max}" required>${esc(value)}</textarea></label>`;
}
function select(text,name,options) {
  return `<label>${text}<select name="${name}">${options}</select></label>`;
}
export function panel(title,html,submit='',onSubmit,kind='primary') {
  const dlg=$('dialog'), form=$('editor');
  form.innerHTML=`<div class="titleLine"><h2 id="modalTitle">${esc(title)}</h2>${mini('dismiss','关闭','x')}</div>
    <div class="modalBody">${html}</div><div id="formError" role="alert"></div>
    <footer>${button('dismiss',submit?'返回':'知道了')}${submit?`<button type="submit" class="${kind}">${esc(submit)}</button>`:''}</footer>`;
  form.onsubmit=async e=>{
    e.preventDefault();
    if (!onSubmit) return;
    const submitBtn=form.querySelector('[type=submit]');
    submitBtn.disabled=true;
    $('formError').textContent='';
    try {
      const close=await onSubmit(Object.fromEntries(new FormData(form)));
      if(close!==false&&submitBtn.isConnected) dlg.close();
    } catch(err) {
      if (submitBtn.isConnected&&$('formError')) $('formError').textContent=err.message;
    } finally { submitBtn.disabled=false; }
  };
  if (!dlg.open) dlg.showModal();
  form.scrollTop=0;
  (form.querySelector('input,textarea,select')||form.querySelector('button')).focus();
}

export const confirmBox = (title,body,cta,fn,danger=false) =>
  panel(title,`<p>${esc(body)}</p>`,cta,fn,danger?'danger':'primary');

const candidates=(s,t,id)=>reviewers(s,id).filter(m=>!t?.parent_id||
  [t.assignee,t.reviewer].includes(m.agent_id)&&[t.assignee,t.reviewer].includes(id));
function pairFields(s,t) {
  if(!multiple(s)){
    return `<div class="pairFields">${select('执行者','to',roster(s,t?.reviewer||s.members[0].agent_id))}
      ${select('独立复核者','reviewer',roster(s,t?.assignee||s.members[1].agent_id))}</div>`;
  }
  const people=s.members.filter(m=>candidates(s,t,m.agent_id).length);
  const first=t?.needs_reassignment?t.assignee:t?.reviewer||s.groups[0].head_id;
  if(!people.length)throw Error('暂无可共同工作的两位委员，请先核对接线和组长。');
  return `<div class="roleFields">${select('执行者','to',people.map(m=>opt(m.agent_id,memberTitle(m),first)).join(''))}
    ${select('独立复核者','reviewer','')}</div>`;
}
function pairChoices(s,t) {
  if(!multiple(s))return;
  const {to,reviewer}=$('editor').elements;
  const update=()=>{
    const peers=candidates(s,t,to.value);
    const opposite=peers.find(m=>m.is_head&&groupId(m)!==groupId(member(s,to.value)));
    const preferred=t?.needs_reassignment?t?.reviewer:t?.assignee;
    const choice=[reviewer.value,preferred,opposite?.agent_id].find(v=>peers.some(m=>m.agent_id===v));
    reviewer.innerHTML=peers.map(m=>opt(m.agent_id,memberTitle(m),choice)).join('');
  };
  to.onchange=update;update();
}
function pairCheck(s,data){
  if(!multiple(s))return {};
  const a=member(s,data.to), b=member(s,data.reviewer);
  if(!a||!b||!reviewers(s,a.agent_id).includes(b))throw Error('请选择同组两位委员，或两位组长。');
  const seats={expected_seats:{[a.agent_id]:a.generation,[b.agent_id]:b.generation}};
  if(a.link_revision!=null&&b.link_revision!=null)seats.expected_links={[a.agent_id]:a.link_revision,[b.agent_id]:b.link_revision};
  if(groupId(a)!==groupId(b))seats.expected_heads=Object.fromEntries(s.groups.map(g=>[g.group_id,g.head_revision]));
  return seats;
}

export async function taskForm(s,action,t,send) {
  const revise=action==='revise', sample=action==='sample';
  const task=t || {};
  const example=sample && s.lab_available?(await import('./exercises.js')).example:task;
  const roles=revise?'':pairFields(s);
  const heading=revise?'更新目标与验收条件':'新建协作任务';
  panel(heading,`${input('任务名称','title',example.title)}
    ${roles}${area('工作说明','instruction',example.instruction,2)}
    ${area('验收条件 · 每行一项','acceptance',example.acceptance?.join('\n'),4,4800)}
    <label>最多返工次数<input name="max_rework" type="number" min="0" max="10" value="${task.budget??s.limits.max_rework}" required></label>
    <p class="note">${revise?`将发布 v${task.version+1}，替代旧版本并取消未完成的下级委派。只填写已获准公开的文字。`:
      multiple(s)?'仅限执行者、复核者和委员长查看。跨组任务由两位组长对接。':'任务和验收条件对全组公开。未接入的成员稍后可领取。'}</p>`,
    revise?'确认发布新版本':'发布任务',async data=>{
      data.acceptance=data.acceptance.split('\n').map(l=>l.trim()).filter(Boolean);
      data.max_rework=Number(data.max_rework);
      if (!data.acceptance.length||data.acceptance.some(line=>line.length>300)||data.acceptance.length>16)
        throw Error('请填写 1 至 16 条验收条件，每条不超过 300 字');
      if (revise) await send('revise',{task_id:t.id,version:t.version,...data});
      else {
        if (data.to===data.reviewer) throw Error('执行者和复核者须不同');
        await send('create_task',{...data,...pairCheck(s,data)});
      }
    });
  if(!revise)pairChoices(s);
}

export function manageTask(s,action,t,send) {
  const ref={task_id:t.id,version:t.version};
  if (action==='versions') {
    const html=s.versions.filter(v=>v.task_id===t.id).reverse().map(v=>
      `<article class="record"><h3>v${v.version} · ${esc(v.title)}</h3><small>${date(v.changed_at)} · ${prettyMember(s,v.assignee)} 执行</small>
      <p>${esc(v.reason)}</p><p>${esc(v.instruction)}</p><ol>${v.acceptance.map(a=>`<li>${esc(a)}</li>`).join('')}</ol></article>`).join('');
    return panel('版本记录',html);
  }
  if (action==='return') return panel('退回任务',
    area('退回原因 · 对参与者可见','comment','',3,300)+`<p class="note">已用 ${t.reworks} / ${t.budget} 轮。达到上限时会保持阻塞，等待委员长决定。</p>`,
    '确认退回',data=>send('return_task',{...ref,...data}));
  if (action==='reassign') {
    panel('调整任务分工',pairFields(s,t)+
      `<p class="note">将生成新版本并取消未完成的下级委派。定向任务仅可在原参与者之间改派。</p>`,
      '确认改派',data=>send('reassign',{...ref,...data,...pairCheck(s,data)}));
    return pairChoices(s,t);
  }
  if (action==='cancel') return confirmBox('取消这项任务？','同时取消未完成的下级委派。已进入客户端的工作与外部进程不会自动停止。','确认取消任务',()=>send('cancel',ref),true);
  if (action==='close') return confirmBox('关闭任务','请核对独立复核结论、产物及实际测试证据，确认已满足当前验收条件。','确认关闭',()=>send('close',ref));
}

export function publishForm(s,t,send,to,personal) {
  const opts=personal?opt(to,memberName(s,to)):restricted(s,t)?[t.assignee,t.reviewer].map(id=>opt(id,memberName(s,id),to)).join(''):roster(s,to,true);
  panel('授权发布',select('接收范围','to',opts)+area('仅输入允许公开的内容','body','',5)+
    `<p class="note">只发送这里填写的文字。若要改变验收条件，请使用「修改验收条件」发布新版本。</p>`,
    '确认发布',data=>{
      const route=preview(s,data.to);
      if(route.reason)throw Error(route.reason);
      return send('publish',{body:data.body,...address(s,data.to),...route.keys,...(t?{task_id:t.id,version:t.version}:{})});
    });
}

export function groupAction(s,id,action,send){
  if(action==='addMember'){
    const where=id==='antigravity'?'Antigravity 顶层对话':'Codex 新对话';
    const text='用 committee 把当前聊天作为独立委员加入『'+s.line.name+'』的 '+label(id)+
      ' 委员组。调用 connect 时指定 line_name='+JSON.stringify(s.line.name)+'、add=true，不替换任何委员。等待委员长确认。';
    return panel('接入 '+label(id)+' 委员',`<p>将指令发给准备加入的 ${where}，然后在左侧「入组申请」核对尾号。</p>
      <code class="seatPrompt">${esc(text)}</code>
      <p class="note">批准后新委员使用独立编号和收件箱，组长与现有接线保持不变。别名可在委员菜单中设置。</p>`,
      '复制接入指令',()=>navigator.clipboard.writeText(text));
  }
  const m=member(s,id);
  if(!m||!grouped(s))throw Error('找不到这位委员，请刷新名册。');
  if(action==='renameMember'){
    panel('修改别名',`<label>${pretty(groupId(m))} 委员${m.member_no} 的别名
      <input name="alias" value="${esc(m.alias)}" placeholder="留空使用默认编号" autocomplete="off" maxlength="32"></label>
      <p class="note">最多 16 个字，同组不能重名。改名保留编号、个人接线和历史署名。</p>`,
      '保存别名',d=>send('rename_member',{agent_id:id,alias:d.alias.trim(),expected_revision:m.profile_revision}));
    $('editor').elements.alias.select();
    return;
  }
  if(!available(s,m)||m.is_head)throw Error('请选择已接通并完成交接的普通委员。');
  const g=group(s,groupId(m)), before=head(s,g.group_id);
  return panel('委任 '+label(g.group_id)+' 组长',`<div class="seatChange">
    <small>现任组长</small><b>${before?esc(memberTitle(before)):'暂无'}</b>
    <small>委任为组长</small><b>${esc(memberTitle(m))}</b></div>
    <p>${before?'原组长留在组内。':''}对外联系将由新组长负责。个人任务、对话和收件方式各自保留。</p>
    <p class="note">受影响的在途消息需重新核对，不会自动转发。</p>`,'确认委任',
    ()=>send('appoint_head',{agent_id:id,binding_id:m.binding_id,generation:m.generation,epoch:m.epoch,expected_revision:g.head_revision}));
}

function memberData(m,s) {
  const c=m.capabilities;
  const wake=wakeInfo(m);
  const mode=pass=>pass?'已实测通过':'未验证';
  const test=m.probe;
  const matched=test?.sent && test.acked && test.replied;
  const checks=test?`<div class="note">本代联调 · ${date(test.started_at)}<br>
    发信 ${test.sent?'已匹配':'待核对'} · 确认 ${test.acked?'已收到':'待核对'} · 回复 ${test.replied?'已匹配':'待核对'}<br>
    <code>M0-TX-${test.tx}</code> · <code>M0-ACK-${test.rx}</code><br>仍需委员长目视确认原窗口和干扰窗口。</div>`:'';
  return `<article class="record"><div class="titleLine"><h3>${esc(memberTitle(m))} · ${esc(c.label)}</h3>
    <span class="badge">${bindingState(m,s.now)}</span></div>
        <p>${m.target_model?'目标模型 '+esc(m.target_model)+' · ':''}实际模型${esc(m.actual_model)}<br>推理强度 ${esc(m.effort)} · ${esc(m.role)}</p>
    <p>${m.native?'原聊天身份 '+(m.native.verified_at?'已核实':'待首次调用核实'):(c.simulation?'模拟收发 ':'本代手动收发 ')+mode(c.verified_receipt||matched)} · 自动通知 ${esc(wake.title)}<br>
    ${m.native?.awaiting_handoff?'等待新对话确认交接':m.native?.turn_mode?
      (m.native.turn_connected?'原生来信已接入':'当前没有原生来信连接')+' · '+(m.native.turn_mode==='direct'?'直达优先':'仅排队'):
      '忙时追加 '+(c.steer?'已启用':'未启用')+' · 原生干预和实时可见性请在原窗口核实'}</p>
    ${wake.note?`<p class="warning">${esc(wake.note)}</p>`:''}
    ${m.native&&m.counts.uncertain?'<p class="warning">有投递待核实，已暂停后续自动通知。请在未决事项中查看。</p>':''}
    ${c.number_wake?'<p class="note">自动唤醒需要启用官方 Sidecar。只发送编号，收件后单独确认。</p>':''}
    <p>绑定 ${esc(m.binding_id||'无')} · 绑定版本 ${m.generation}<br>最近活动 ${date(m.last_seen)}
    ${m.native?'<br>最近核实原聊天 '+date(m.native.verified_at)+'<br>最近尝试通知 '+date(m.native.last_wake):m.binding_id&&m.ticket_until>s.now?'<br>凭证有效期至 '+date(m.ticket_until):''}</p>
    <p>${m.control==='team'?'团队协作':'已接管 · '+date(m.held_at)} · 控制代次 ${m.epoch}</p>
    ${checks}</article>`;
}

function memberMenu(s,m,diagnostic){
  const id=m.agent_id, native=m.native, simulation=m.capabilities.simulation;
  const term=s.seat_terms?.find(t=>t.member===id);
  const vacancy=term?.status==='vacant', pending=term?.status==='waiting';
  const seat=m.binding_id&&m.has_seat&&!simulation;
  const sidecar=m.adapter==='antigravity'&&native?.auto&&!m.link_paused;
  const route=sidecar?(s.wake_channels?.antigravity?'通知组件在线':'通知组件尚未连接'):wakeInfo(m).title;
  const state=m.link_paused?'接线已暂停':m.control!=='team'?'已接管':vacancy?'空席 · 等待接任':m.has_seat&&!native?'原对话已断开':
    native?.auto&&!pending?route:bindingState(m,s.now);
  const who=memberTitle(m), held=m.control!=='team', many=multiple(s);
  const scope=m.is_head?'委员长、同组委员和对方组长':'委员长及同组委员';
  const prompt=!vacancy&&!pending&&!m.link_paused?button('prompt','复制收件提示','copy',id):'';
  const mode=!native?.auto?'主动收件':sidecar?'编号通知':native.turn_mode==='queue'?'仅排队':'直达优先';
  const options=many&&m.binding_id&&!m.link_paused?
    `<details class="memberOptions"><summary>收发与接管${native?' · '+mode:''}</summary><div class="lineMenu">
      ${m.counts.queued?`<small>等待原会话领取 · ${m.counts.queued} 条</small>`:''}
      ${!held&&native?turnButton(native,id)+button('toggleWake',native.auto?'暂停唤醒':'开启唤醒',native.auto?'pause':'play',id):''}
      ${button(held?'resume':'hold',held?'恢复协作':'接管',held?'play':'pause',id)}
      ${!held?prompt:''}
    </div></details>`:'';
  return panel(who,`<div><h3 class="wrapName">${esc(s.line.name)}${m.suffix?' · …'+esc(m.suffix):''}</h3>
    <small>${state}${sidecar&&pending?' · '+route:''}</small>
    ${grouped(s)&&m.binding_id?`<small class="scopeHint">${m.is_head?'组长':'普通委员'}${available(s,m)?' · 可联系'+scope:''}</small>`:''}</div>
    <div class="lineMenu">
    ${grouped(s)&&m.member_no&&m.binding_id&&!vacancy?button('renameMember','修改别名','edit',id):''}
    ${grouped(s)&&!m.is_head&&available(s,m)?button('appointHead','委任组长','people',id):''}
    ${many&&native&&!held&&!pending?button('pauseLink',m.link_paused?'恢复接线':'暂停接线',m.link_paused?'play':'pause',id):''}
    ${seat?button('replaceSeat','更换对话','refresh',id):''}
    ${term?button('seatInbox','查看交接','inbox',id):''}
    ${!native&&!simulation?button('linkNative',m.binding_id?'恢复原对话':'连接原聊天','link',id):''}
    ${!pending&&m.binding_id&&!native&&!simulation&&m.control==='team'?button('entry','本轮收件','copy',id):''}
    ${many?'':prompt}
    ${simulation||native||m.binding_id||vacancy?'':button('probe','收发联调','signal',id)}
    ${native||m.binding_id||vacancy?'':button('pair','旧版票据配对','link',id)}
    ${native&&!many?button('unlinkNative','临时断开','pause',id):''}
    ${seat?button('releaseSeat',many?'解除本委员绑定':'单端解绑','logout',id,'dangerText'):''}
    </div>
    ${options}
    <details class="directPair"><summary>连接诊断</summary><div class="modalBody">${diagnostic}</div></details>`);
}

export function diagnostics(s,member=null) {
  const intro=`<p>${esc(s.id)} · 本次服务编号 <b>${esc(s.service_id)}</b></p><code class="endpoint">${esc(location.origin)}/mcp</code>
    ${button('checkPrompt','复制连接检查指令','copy')}
    ${(!member||member.adapter==='codex')?button('wakePrompt','复制 Codex 唤醒检查指令','copy'):''}
    ${(!member||member.adapter==='codex')?'<p class="note">换聊天前，可在候选 Codex 聊天里检查本机能否定位它。不会更改已有连线或发出测试消息。</p>':''}
    <p class="note">用插件发起连线，或在成员卡片填入原聊天 ID。默认排到下一轮，Codex 可选本轮收件。未确认的投递不会自动重发。</p>`;
  const limits=`<small>任务超时 ${s.limits.timeout_minutes} 分钟 · 回执期限 ${s.limits.receipt_seconds} 秒 · 最大委派深度 ${s.limits.max_depth}</small>`;
  if(member) return memberMenu(s,member,intro+memberData(member,s)+limits);
  return panel('连接诊断',intro+s.members.map(m=>memberData(m,s)).join('')+limits);
}

export function reviewEntry(s,id,send) {
  const r=s.results.find(item=>item.id===id);
  const t=s.tasks.find(item=>item.id===r.task_id && item.version===r.version && item.state==='review');
  if (!t) throw Error('成果状态已变化，请重新核对');
  const m=s.members.find(member=>member.agent_id===t.reviewer);
  return confirmBox('补交独立复核 · '+memberName(s,t.reviewer),
    `只在复核者已核验且原聊天丢失票据时使用。将作废旧票，新指令只能为 ${t.id} v${t.version} 提交一次复核。只发给第 ${m.generation} 代原聊天，结论由复核者独立决定。`,
    '生成并复制复核指令',async()=>{
      const res=await send('issue_entry',{agent_id:m.agent_id,generation:m.generation,binding_id:m.binding_id,epoch:m.epoch,only:id});
      await copyPairing(res.prompt);
    });
}

export async function memberAction(s,m,action,send) {
  const id=m.agent_id, agent={agent_id:id,epoch:m.epoch};
  const route={...agent,generation:m.generation,binding_id:m.binding_id};
  if(action==='pauseLink'){
    if(!m.native||!multiple(s))throw Error('接线状态已变，请重新打开委员菜单。');
    const resume=!!m.link_paused;
    const person=memberTitle(m)+(m.suffix?' · …'+m.suffix:'');
    const scope=m.is_head?(resume?' 该委员仍担任组长。':' 组长暂停时两组间的联系也会暂停，组内其他委员仍可继续工作。'):'';
    const body=resume?'恢复原对话的收发和个人通知设置。积压消息仍需核对。':
      '暂停该委员的收发与自动提醒，原对话地址、历史和设置保留。已经开始的工作不会自动停止。';
    return confirmBox((resume?'恢复接线 · ':'暂停接线 · ')+person,body+scope,resume?'确认恢复':'确认暂停',
      ()=>send('set_link_paused',{...route,expected_revision:m.link_revision,paused:!resume}));
  }
  if(action==='turnMode') {
    const current=m.native.turn_mode;
    const choices=[['direct','直达优先'],['queue','仅排队']];
    return panel('Codex 收件方式',
      `<p>只对「${esc(s.line.name)}」里的 ${esc(memberTitle(m))} 原聊天生效。消息仍按这条连线的审批设置发放。</p>
      ${select('自动通知', 'mode',choices.map(([value,name])=>opt(value,name,current)).join(''))}
      <p><b>直达优先</b> 把编号推给当前轮。来信可唤醒原生休眠，工作中会在下次模型处理时看到，不打断正在执行的工具。没有活动连接时回到原队列。</p>
      <p><b>仅排队</b> 等当前轮结束再处理。切换不会重发已通知的消息。</p>
      <p class="note">${m.native.awaiting_handoff?'交接确认前只会投递委员长选择的交接提醒。':m.native.turn_connected?'原聊天本轮已接入。':'本轮未接入，当前走队列。可在「设置 → Codex 直达」核对项目。已准备的项目可直接新开聊天，已有聊天保留绑定。'}</p>`,
      '保存方式',d=>d.mode===current?undefined:send('set_turn_mode',{...route,mode:d.mode,expected_mode:current}));
  }
  if(action==='linkNative') return panel('连接 '+memberTitle(m)+' 原聊天',
    `<p>加入「${esc(s.line.name)}」。只使用你选定的原聊天 ID。连线后，该聊天可读取分配给自己的团队消息并回复，委员长能看到双方发送的内容。</p>
    <label>${esc(memberTitle(m))} 会话 ID<input name="conversation_id" autocomplete="off" spellcheck="false" required maxlength="36" pattern="[a-fA-F0-9]{8}(-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"></label>
    <label class="labConsent"><input type="checkbox" name="auto" ${m.wake_enabled===0?'disabled':'checked'}><span>${m.wake_enabled===0?'此委员已关闭自动通知，重新接入后可单独开启。':
      '新消息到达时自动通知原聊天。'+(m.adapter==='antigravity'?'需要 Antigravity 通知组件。':(m.prefer_direct??s.line.prefer_direct)?'优先推送给当前轮，未接入时排队。':'此委员仅排队。')}</span></label>
    <p class="note">${m.binding_id?'请核实这是已配对的原聊天。连线后旧票立即失效。换聊天请选择「更换对话」。':'无法取得 ID 时，在原聊天用插件发起连线，再回到本页确认。'}</p>`,
    '确认连线',d=>send('link_native',{...route,conversation_id:d.conversation_id,auto:d.auto==='on'}));
  if(action==='unlinkNative') return confirmBox('断开 '+memberTitle(m)+' 接线',
    '停止该聊天的免票收发与通知，保留团队记录和接管状态。原席位保留。'+(m.is_head?'组长暂停时不自动改任，其他委员可继续组内协作。':'可从同一原对话申请恢复。'),'断开',
    ()=>send('unlink_native',route),true);
  if(action==='toggleWake') return confirmBox(m.native.auto?'暂停自动通知':'开启自动通知',
    m.native.auto?'仍然可以在原聊天主动收件。收发都要暂停时请用接管。':'连线后积压的待收消息也会通知此原聊天。请确认需要继续。',
    m.native.auto?'确认暂停':'确认开启',()=>send('set_wake',{...route,auto:!m.native.auto}));
  if (action==='entry') {
    const work=pendingWork(s,id);
    const extra=s.lab_available?(await import('./exercises.js')).authorization(s,id,work,select):null;
    return panel('本轮收件 · '+memberTitle(m),
    `<p>只在第 ${m.generation} 代绑定的原聊天使用。上次调用结束后再复制。会废止旧票并允许本轮使用成员工具。换窗口请重新配对。用完清空剪贴板，勿转发或截图。</p>
    ${m.entry_pending?`<p class="warning">${m.review_entry?'单次复核指令尚未使用':'上次指令尚未完成首次同步'}，有效期至 ${date(m.ticket_until)}。仅在确认原聊天已停止或指令已丢失时重新生成。</p>`:''}
    ${work.length?`<p class="note">${m.counts.queued?'':'没有新消息。'}待办仍需在原聊天核对，已确认的消息不会重发。<br>${work.map(t=>esc(workLabel(t))).join('<br>')}</p>`:''}
    ${extra?.html||''}`,
    '生成并复制本轮指令',async data=>{
      const res=await send('issue_entry',{...agent,generation:m.generation,binding_id:m.binding_id});
      const exercise=extra?.prompt(data)||'';
      await copyPairing(res.prompt+exercise);
    });
  }
  if (action==='hold') return confirmBox('接管 '+memberTitle(m),
    '确认后立即暂停该成员收发。来信保留，已经领取的消息转为待核实。原生窗口或外部进程中的工作需要另行中断。','确认接管',
    ()=>send('hold',agent));
  if (action==='unbind') return confirmBox('解绑 '+memberTitle(m),'旧凭证将立即失效。接管状态和未领取的消息会保留。','确认解绑',
    ()=>send('unbind',{agent_id:id}),true);
  if (action==='probe') return confirmBox('联调 '+memberTitle(m),
    `仅用于目标聊天。将作废旧通道并发送一条测试编号。请在 ${s.limits.pair_seconds} 秒内将指令粘贴到选定窗口，请勿转发。返回连接诊断核对发信、回执和回复。`,
    '生成并复制联调指令',async()=>{
      const res=await send('probe',{agent_id:id});
      await copyPairing(res.prompt);
    });
  if (action==='pair') return confirmBox('为 '+memberTitle(m)+' 配对',
    `将废止旧通道并复制一次性指令。请在 ${s.limits.pair_seconds} 秒内仅粘贴到选定的 ${m.capabilities.label} 窗口。使用后清理剪贴板，勿分享截图。`,
    '生成并复制指令',async()=>{
      const res=await send('issue_pair',{agent_id:id});
      await copyPairing(`仅在本窗口使用 agentcommittee MCP。Antigravity 可用 call_mcp_tool，ServerName=agentcommittee，按需仅读对应工具的 JSON 参数说明。调用 pair，project_id=${s.id}，code=${res.code}，request_id 使用随机编号。后续每次只使用上次成功返回的 next_ticket，不能展示、转发或写入文件。核对别名 ${id}，报告配对结果后停止。私聊不转述。`);
    });
  const queued=s.deliveries.filter(d=>d.recipient===id&&d.state==='queued').map(d=>s.messages.find(x=>x.id===d.message_id));
  const tasks=s.tasks.filter(t=>!done(t)&&(t.assignee===id||t.reviewer===id));
  const others=s.members.filter(x=>x.agent_id!==id).map(x=>opt(x.agent_id,memberTitle(x))).join('');
  const entries=tasks.map(t=>`<li>${esc(t.title)} · v${t.version} · ${t.assignee===id?'执行':'复核'}
    <p>${t.acceptance.map(esc).join(' / ')}</p></li>`);
  panel('恢复 '+memberTitle(m),`<h3>当前任务 · ${tasks.length}</h3><ol>${entries.join('')}</ol>
    <h3>待收消息 · ${queued.length}</h3><ul>${queued.map(x=>`<li>${esc(senderName(x))} · ${esc(x.body)}</li>`).join('')}</ul>
    <p class="note">已过滤失效请求。改派或终止应用于该成员执行的全部未完成任务，会影响下级委派。单项调整可先回任务详情操作。</p>
    ${select('恢复前的决定','choice',opt('continue','继续当前任务')+opt('reassign','改派给其他成员')+opt('terminate','终止执行中的任务'))}
    <div id="newOwner" hidden>${select('改派给','to',others)}</div>`,
    '确认恢复',data=>{
      if (!m.timing && data.choice!=='continue') throw Error('请先重启服务以加载恢复时的安全检查');
      return send('resume',{...agent,choice:data.choice,to:data.choice==='reassign'?data.to:null,
        ...(m.timing?{expected_revision:s.revision}:{})});
    });
  $('editor').elements.choice.onchange=e=>{$('newOwner').hidden=e.target.value!=='reassign';};
}

async function copyPairing(prompt) {
  try { await navigator.clipboard.writeText(prompt); }
  catch { throw Error('旧通道已失效，复制失败。请允许复制并重新生成指令。'); }
}

export function issues(s) {
  const list=issueList(s);
  const elements=[
    ...(list.approvals.length?[button('showApprovals',list.approvals.length+' 条消息待审批','inbox','','linkRow')]:[]),
    ...list.transfers.map(t=>button('seatInbox',memberName(s,t.recipient)+' · '+t.message_id+' · 待交接','inbox',t.recipient,'linkRow')),
    ...list.held.map(m=>button('resume',memberTitle(m)+' 申请恢复','play',m.agent_id,'linkRow')),
    ...list.tasks.map(t=>button('task',t.title+' · '+(t.needs_reassignment?'需重新指派':t.reason||'待复核'),'list',t.id,'linkRow')),
    ...list.jobs.map(j=>button('job',j.id+' · '+jobs[j.state],'alert',j.id,'linkRow')),
    ...list.receipts.map(r=>button('receipt',memberName(s,r.recipient)+' · '+r.message_id+' · 待核实','inbox',r.message_id+'|'+r.recipient,'linkRow')),
    ...list.disputes.map(m=>`<p>${esc(senderName(m))} · ${esc(m.body)}</p>`)
  ];
  panel('未决事项',elements.join('')||'<p>暂无需要委员长处理的事项。</p>');
}

export function resolveItem(s,action,id,send) {
  if (action==='job') {
    const j=s.jobs.find(j=>j.id===id);
    return panel('核实外部作业',`<p>${esc(id)} · ${jobs[j.state]}</p>
      ${select('核实后的状态','state',Object.keys(jobs).filter(k=>k!=='new').map(k=>opt(k,jobs[k],j.state)).join(''))}
      ${input('作业号或受控引用','ref',j.ref)}
      <p class="note">仅记录状态，不启动或停止外部作业。请勿粘贴密码或原始输出。</p>`,
      '确认登记',data=>send('resolve_job',{job_id:id,...data}));
  }
  const [mid,agent]=id.split('|');
  const msg=s.messages.find(m=>m.id===mid);
  const delivery=s.deliveries.find(d=>d.recipient===agent&&d.message_id===mid);
  const wake=wakeInfo(s.members.find(m=>m.agent_id===agent));
  return panel('核实在途消息',`<p>${esc(msg.recipient_labels?.[agent]||memberName(s,agent))} · ${esc(msg.body)}</p>
    ${delivery?.note?`<p>当时记录 · ${esc(delivery.note)}</p>`:''}
    ${wake.note?`<p>当前检查 · ${esc(wake.note)}</p>`:''}
    <p class="warning">原窗口可能已经执行。请先核对实际情况，避免重复操作。</p>
    ${delivery?.route_stale?'<p class="note">通信关系已经改变。仅保留原记录，需要继续时请核对新收件人再发。</p>':''}
    ${select('核实后的处理方式','choice',opt('discard','停止投递，保留记录')+(delivery?.route_stale?'':opt('requeue','确认未执行，重新入队')))}`,
    '确认处理',data=>send('resolve_delivery',{message_id:mid,agent_id:agent,...data}));
}
