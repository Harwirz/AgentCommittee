import {$,esc,pretty,label,button,mini,icon,date,opt,receiptLabel} from './views.js';
import {panel,confirmBox} from './forms.js';
import {audienceName,initialSeats,memberName,memberTitle,recipientName,senderName} from './groups.js';

const when=at=>new Date(at*1000).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
const tally=line=>`${line.message_count} 条消息 · ${line.task_count} 个任务`;
const lastRead=new Map();
let lastGroups;
const selected=id=>document.querySelector('[data-act=line][data-id="'+id+'"]');
function status(line) {
  if(line.archived) return '已归档';
  if(line.ended!=null) return '已解绑';
  if(line.detached) return '待解绑';
  if(line.vacant?.length) return '等待接任';
  if((line.connected_groups||line.linked).length===2) return '已连接';
  if((line.bound_groups||line.bound).length===2) return '已配对';
  return line.bound.length?'待接入另一端':'待配对';
}
function item(line,id,duplicate){
  const active=line.id===id;
  const count=line.message_count;
  if(active||!lastRead.has(line.id)) lastRead.set(line.id,count);
  const unread=count-lastRead.get(line.id);
  return `<div class="lineItem ${active?'active':''}">
    <button type="button" class="chooseLine" data-act="line" data-id="${line.id}" ${active?'aria-current="page"':''} title="${esc(line.name)}">
      <span class="titleLine">${icon(line.archived?'archive':line.ended!=null?'chat':'link')}<b>${esc(line.name)}</b>
      ${line.pending_approvals?`<em class="num attention">待审 ${line.pending_approvals}</em>`:''}
      ${unread>0?`<em class="unread">+${unread}</em>`:''}</span>
      <span class="lineMeta">${duplicate?'…'+esc(line.id.slice(-6))+' · ':''}${line.ended!=null?when(line.last):status(line)} · ${count} 条消息</span>
    </button>
    ${mini('lineMenu','管理 '+line.name,'more',line.id)}
  </div>`;
}

export function renderList(s){
  const q=$('findLine').value.toLowerCase().trim();
  const rows=s.lines.filter(t=>t.name.toLowerCase().includes(q));
  const sections=[
    ['当前连线',rows.filter(l=>l.ended==null)],
    ['已解绑',rows.filter(l=>l.ended!=null&&!l.archived)],
    ['已归档',rows.filter(l=>l.archived)]
  ];
  const open=$('archiveGroup')?.open || s.line.archived || q;
  const groups=sections.map(([title,items],i)=>{
    if(!items.length) return '';
    const label=`${title} <span>${items.length}</span>`;
    const counts=new Map();
    for(const line of items) counts.set(line.name,(counts.get(line.name)||0)+1);
    const list=items.map(l=>item(l,s.line.id,counts.get(l.name)>1)).join('');
    return i===2?`<details id="archiveGroup" ${open?'open':''}><summary>${label}</summary>${list}</details>`:
      `<section class="lineGroup"><h3>${label}</h3>${list}</section>`;
  }).join('');
  const container=$('lines'), focus=document.activeElement?.dataset;
  if(lastGroups!==groups){
    container.innerHTML=groups||`<p class="muted hint">${q?'没有匹配的连线':'配对后，每条连线都会出现在这里。'}</p>`;
    lastGroups=groups;
    if(focus?.act==='line') selected(focus.id)?.focus({preventScroll:true});
  }
}

export function renderLines(s){
  renderList(s);
  const proposals=s.link_requests;
  $('proposals').hidden=!proposals.length;
  $('proposals').innerHTML=proposals.map(p=>{
    const {note,blocked,choose}=destination(s,p);
    return `<article class="invitation"><strong>${p.add?'入组申请':p.replace?'接替申请':'连线申请'}</strong>
      <p>${esc(note)}</p>
      ${p.targets.map(t=>`<div class="titleLine"><span>${p.add?pretty(t.agent_id)+' 委员组':p.replace&&p.candidates?.[s.line.id]!=null?esc(memberName(s,t.agent_id)):pretty(t.agent_id)}</span><code>…${esc(t.suffix)}</code></div>`).join('')}
      <div class="row">${blocked?'':button('approveLink',choose?'选择连线':p.add?'确认入组':p.replace?'核对接替':'确认连线','link',p.id,'primary small')}${button('declineLink','忽略','',p.id,'small')}</div>
    </article>`;
  }).join('');
  const line=s.line, closed=line.ended!=null;
  const mode=$('approvalMode');
  mode.hidden=closed||line.empty||!s.approval_mode;
  if(!mode.hidden) {
    mode.value=s.approval_mode;
    mode.classList.toggle('moderated',mode.value==='manual');
  }
  const info=$('lineInfo');
  $('left').classList.toggle('pending',!!proposals.length);
  $('mobile').querySelector('[data-panel=left]').textContent=proposals.length?`连线 (待确认 ${proposals.length})`:'连线';
  $('roomState').textContent=line.empty?'':status(line);
  $('roomState').classList.toggle('connected', !closed && !line.detached && (line.connected_groups||line.linked).length===2);
  $('roomState').hidden=line.empty;
  $('workspace').classList.toggle('historical',closed);
  $('readOnly').hidden=!closed;
  $('readOnly').innerHTML=closed?`${icon('lock')}<span>${line.archived?'已归档':'已解绑'}，仅供回看。${line.source!=='line'?'旧记录按发送和引用关系整理。':''}</span>${button('newLine','新建连线','plus','','small')}`:'';
  $('composerArea').hidden=closed||line.empty;
  for(const el of $('discuss').querySelectorAll('.tabs,.iconOnly[data-act]')) el.hidden=line.empty;
  info.hidden=!!line.empty;
  info.innerHTML=line.empty?'':`<div class="sideHeading"><h2>连线信息</h2>${mini('lineMenu','管理当前连线','more',line.id)}</div>
    <div class="lineTitle">${esc(line.name)}${mini('renameLine','重命名','edit',line.id)}</div>
    <small>${tally(line)}</small>
    ${s.library&&!closed&&line.bound.length+(line.vacant?.length||0)<s.members.length?button('copyJoin','复制接入指令','copy','','small copyJoin'):''}
    ${closed?`<div class="pastMembers">${s.members.map(m=>esc(memberTitle(m))).join('  /  ')}</div>
    <div class="datePair"><span>${line.source==='line'?'创建时间':'首条记录'}</span>${date(line.created)}</div>
    <div class="datePair"><span>${line.source==='line'?'解绑时间':'末条记录'}</span>${date(line.ended)}</div>
    <div class="row wrap">${button('archiveLine',line.archived?'取消归档':'归档','archive',line.id,'small')}
    ${button('export','导出','download',line.id,'small')}${button('deleteLine','删除','trash',line.id,'small dangerText')}</div>`:''}`;
}

function destination(s,p){
  const live=s.lines.filter(l=>l.ended==null&&!l.detached);
  const available=l=>p.targets.every(t=>!l.bound.includes(t.agent_id));
  if(p.line_name){
    const matching=live.filter(l=>l.name===p.line_name);
    const options=matching.filter(l=>Object.hasOwn(p.candidates,l.id)&&
      (p.add?p.candidates[l.id]===l.join_revision:p.candidates[l.id]===l.version&&
        (p.replace?l.bound.includes(p.targets[0].agent_id):(p.line_id===l.id||available(l)))));
    const title='「'+p.line_name+'」';
    if(!options.length&&p.needs_member)return {blocked:true,note:title+'有多位委员，请在对应委员菜单复制接替指令，或另行申请入组。'};
    if(!options.length) return {blocked:true,note:title+'没有可用的匹配席位。请核对名称和占用情况后重新申请。'};
    if(matching.length!==1||Object.keys(p.candidates).length!==1)
      return {choose:true,options,note:title+'有同名连线，请手动选择。'};
    return {id:options[0].id,note:p.add?'加入'+title+'，请核对尾号。现有接线不变。':(p.replace?'申请接替':'申请接入')+title+'，请核对聊天尾号。'};
  }
  if(p.line_id) {
    const match=live.find(l=>l.id===p.line_id);
    return match?{id:match.id,note:'接入「'+match.name+'」'}:{blocked:true,note:'原连线已结束，请重新发起。'};
  }
  const options=live.filter(available);
  return options.length?{choose:true,options,note:'选择连线或新建，核对聊天尾号。'}:
    {id:'new',note:'核对会话尾号后新建连线。'};
}

export function approve(s,id,send,review){
  const p=s.link_requests.find(p=>p.id===id);
  if(!p) throw Error('申请已处理或过期');
  const target=destination(s,p);
  if(target.blocked) throw Error(target.note);
  const connect=line_id=>{
    const submit=(remind=false)=>send('decide_link',{line_id,proposal:id,approve:true,remind});
    const line=s.lines.find(l=>l.id===line_id);
    return !p.add&&(p.replace||line?.vacant?.includes(p.targets[0].agent_id))?review(line_id,p,submit):submit();
  };
  if(!target.choose) return connect(target.id);
  const first=p.line_name?'<option value="" selected disabled>选择同名连线</option>':opt('new','＋ 新建连线','new');
  panel('选择连线',`<p>核对原聊天的会话尾号</p>
    ${p.targets.map(t=>`<div class="titleLine">${pretty(t.agent_id)} <code>…${esc(t.suffix)}</code></div>`).join('')}
    <label>接入位置<select name="target" required>
      ${first}${target.options.map(l=>opt(l.id,l.name+' · '+status(l)+' · '+when(l.created)+' · '+l.id.slice(-6))).join('')}
    </select></label><p class="note">${p.add?'新增一位独立委员，现有接线保持不变。':'接入现有连线时，该聊天可以领取分配给它的待收消息。'}</p>`,
    p.add?'确认入组':'确认连线',form=>connect(form.target));
}

function management(line,s){
  const closed=line.ended!=null;
  return panel('管理连线',`<div><h3 class="wrapName">${esc(line.name)}</h3><small>${status(line)} · ${tally(line)}</small></div>
    <div class="lineMenu">
    ${button('renameLine','重命名','edit',line.id)}
    ${button('seatLog','成员变更日志','history',line.id)}
    ${s.library?button('folder','打开连线目录','folder',line.id):''}
    ${button('export','导出这条连线','download',line.id)}
    ${closed?button('archiveLine',line.archived?'取消归档':'归档','archive',line.id)+
      button('deleteLine','删除整条历史','trash',line.id,'dangerText'):
      button('endLine',line.bound.length?'解绑整条连线':'结束连线','link',line.id,'dangerText')}
    </div>`);
}

export function lineAction(s,action,id,send,download){
  const line=id?s.lines.find(item=>item.id===id):s.line;
  if(action==='newLine') {
    let number=s.lines.length+1;
    while(s.lines.some(l=>l.name==='连线 '+number)) number++;
    const seats=initialSeats(s);
    const manual=seats.length?`<details class="directPair"><summary>已有两段聊天的 ID？直接配对</summary>
      ${seats.map(m=>`<label>${pretty(m.agent_id)} 会话 ID<input name="endpoint_${m.agent_id}" autocomplete="off" spellcheck="false" maxlength="36" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"></label>`).join('')}
      <label class="labConsent"><input type="checkbox" name="auto" checked><span>新消息到达时，自动通知这两段原聊天。</span></label></details>`:'';
    panel('新建连线',`<label>连线名称<input name="name" required maxlength="100" placeholder="例如，自然语言处理" value="连线 ${number}"></label>
      <p class="note">先建连线，再分别在两个新聊天里说「用 committee 把当前聊天接到『连线名称』」。回这里核对两端尾号即可，无需交换 ID。</p>${manual}`,
      '创建连线',d=>{
        const fields={name:d.name.trim(),line_id:'new'};
        const pairs=seats.map(m=>[m.agent_id,d['endpoint_'+m.agent_id]?.trim()]).filter(([,value])=>value);
        if(pairs.length && $('editor').querySelector('.directPair')?.open){
          if(pairs.length!==2) throw Error('请填写两端的会话 ID，或收起直接配对后再创建。');
          fields.endpoints=Object.fromEntries(pairs);
          fields.auto=d.auto==='on';
        }
        return send('create_line',fields);
      });
    $('editor').querySelector('input').select();
    return;
  }
  if(!line||line.empty) throw Error('这条连线已不存在，请重新选择');
  const key={line_id:line.id,version:line.version};
  switch(action){
    case 'lineMenu': return management(line,s);
    case 'renameLine':
      panel('重命名连线',`<label>连线名称<input name="name" maxlength="100" required value="${esc(line.name)}"></label>`,
        '保存',d=>send('rename_line',{...key,name:d.name.trim()}));
      $('editor').querySelector('input').select();
      break;
    case 'endLine': return confirmBox(line.bound.length?'解绑整条连线':'结束连线',
      `「${line.name}」的两端都将停止收发，未送达的消息不再派发。${tally(line)}将保留为只读历史。再次配对会新建连线。`,
      line.bound.length?'确认解绑':'确认结束',()=>send('end_line',{...key,confirm:line.id}),true);
    case 'archiveLine': return send('archive_line',{...key,archived:!line.archived}).then(()=>$('dialog').close());
    case 'deleteLine': return confirmBox('删除整条连线历史？',
      `「${line.name}」\n${tally(line)}，以及对应的回执、版本和复核记录将从控制台永久删除。此操作无法撤销。两端的原生聊天和已导出的文件不受影响。`,
      '确认删除',()=>send('delete_line',{...key,confirm:line.id}),true);
    case 'export': return confirmBox('导出这条连线',
      `「${line.name}」\n${tally(line)}。文件包含定向消息和相关回执，请妥善保管。`,
      '导出 JSON',()=>download(line));
  }
}

export function deliveryDetails(s,id){
  const msg=s.messages.find(m=>m.id===id);
  if(!msg) return;
  panel('投递详情',`<p>${esc(senderName(msg))} → ${esc(audienceName(msg))}<br><small>${date(msg.sent_at)} · ${esc(msg.id)}</small></p>
    ${msg.approval==='approved'?`<p>委员长通过 · ${date(msg.approval_at)}</p>`:''}
    <div class="modalBody" data-live-receipt="${esc(id)}" aria-live="polite"></div>`);
  refreshDelivery(s);
}

function deliveryHint(s,d) {
  if(receiptLabel(s,d)==='待交接') return '旧积压或对前任的回复。委员长可在成员栏的「交接」中选择是否交给接任对话。';
  if(s.line.ended!=null) return '';
  const adapter=s.members.find(m=>m.agent_id===d.recipient)?.adapter;
  const pending=s.seat_terms?.some(t=>t.member===d.recipient&&t.status==='waiting'&&t.reminder===d.message_id);
  if(pending&&d.state==='acked') return '新对话已确认收件，仍需核对并确认交接。';
  if(adapter==='antigravity'){
    if(d.state==='delivering'&&d.wake_status==='sent') return '通知组件已提交编号，原对话尚未领取。请勿重复发送。';
    if(pending&&d.state==='queued'&&!s.wake_channels?.antigravity) return '通知组件尚未连接。可在成员卡查看交接确认指令，发给新的顶层对话。';
    if(pending&&d.state==='uncertain'&&d.wake_status==='awaiting_read')
      return '新对话尚未领取。绑定和控制状态未变时仍能按原编号领取一次，也可手动确认交接。';
    return '';
  }
  if(adapter!=='codex') return '';
  if(d.state==='delivering'&&d.wake_status==='pushed')
    return '已向原聊天的当前轮推送编号。领取和确认以后续回执为准。';
  if(d.state==='delivering'&&d.wake_status==='in_turn')
    return '插件已向当前轮提示编号，正在等待原聊天领取和确认。无需点「引导」。';
  if(d.state==='delivering'&&d.wake_status==='sent')
    return '通常无需点「引导」。长时间未领取时，检查原聊天是否已停止或正等待工具许可。';
  if(d.state==='uncertain'&&['awaiting_read','turn_late','push_late'].includes(d.wake_status))
    return '只要原聊天、控制状态和消息仍有效，就能按原编号首次领取。请勿重复发送。';
  return '';
}

export function refreshDelivery(s){
  const box=$('dialog').querySelector('[data-live-receipt]');
  if(!box) return;
  const msg=s.messages.find(m=>m.id===box.dataset.liveReceipt);
  if(!msg) return;
  const stages=[['notified_at','开始通知'],['claimed_at','领取'],['acked_at','确认']];
  const since=msg.approval_at??msg.sent_at;
  const html=s.deliveries.filter(d=>d.message_id===msg.id).map(d=>{
    const hint=deliveryHint(s,d);
    return `<div class="record"><div class="titleLine"><strong>${esc(recipientName(msg,d.recipient))}</strong>${receiptLabel(s,d)}</div>
      ${hint?`<p>${hint}</p>`:''}
      ${d.note?`<p class="warning">${esc(d.note)}</p>`:''}
      ${stages.map(([key,name])=>d[key]?`<p>${name} · ${date(d[key])}</p>`:'').join('')}
      ${d.acked_at>=since&&d.acked_at!=null?`<p>${msg.approval_at?'放行':'发出'}至确认 · ${(d.acked_at-since).toFixed(1)} 秒</p>`:''}
      ${d.state==='uncertain'&&s.line.ended==null?button('receipt','核实投递','',d.message_id+'|'+d.recipient):''}</div>`;
  }).join('');
  if(box.innerHTML!==html) box.innerHTML=html;
}
