import {$,esc,pretty,label,opt,button,date,taskFamily,status,receipts,verdicts,jobs,wakeInfo} from './views.js';

const kinds={message:'消息',reply:'回复',decision:'决定',finding:'发现',disagreement:'分歧',
  task:'派工',revision:'更新分工',response:'任务回应',result:'提交成果',review:'复核',cancel:'取消',close:'关闭'};
const actions={hold:'接管',resume_continue:'恢复协作',resume_reassign:'恢复并改派',resume_terminate:'恢复并终止',
  request:'请求恢复',pause:'暂停派发',resume:'恢复派发'};
const taskKinds=['task','revision','response','result','review','cancel','close'];
const clock=new Intl.DateTimeFormat('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const day=new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit'});
const index=(rows,key=r=>r.id)=>new Map(rows.map(row=>[key(row),row]));
const versionKey=r=>r.task_id+'/'+r.version;
const short=text=>String(text||'').replace(/\s+/g,' ').trim().slice(0,130);
const names=ids=>ids.map(label).join('、');

// Project real records into lanes. Never parse a person's text to guess a task,
// a destination, a result or a reviewer. Versioned data stays pinned to its event.
function project(s) {
  const people=['leader',...s.members.map(m=>m.agent_id)];
  const mail=index(s.messages), tasks=index(s.tasks), versions=index(s.versions,versionKey);
  const jobsById=index(s.jobs), results=index(s.results), byVersion=index(s.results,versionKey);
  const reviews=index(s.reviews), byResult=index(s.reviews,r=>r.result_id);
  const controls=index(s.controls,c=>c.agent_id+'/'+c.epoch);
  const targets=new Map(), received=new Map(), originals=new Map(), replies=new Map();
  const announced=new Set(s.messages.filter(m=>['response','disagreement'].includes(m.kind))
    .map(m=>versionKey(m)+'/'+m.sent_at));
  for (const d of s.deliveries) {
    if (!targets.has(d.message_id)) targets.set(d.message_id,[]);
    targets.get(d.message_id).push(d.recipient);
  }
  function dest(m) {
    if (m.audience!=='all') return [m.audience];
    // A leader sees public messages without an inbox receipt. Use recorded
    // recipients so joining a team never expands a historical broadcast.
    const original=targets.get(m.id)||[];
    return people.filter(p=>p!==m.sender && (p==='leader'||original.includes(p)));
  }
  const rows=s.timeline.map(e=>{
    const cat=e.category, isMail=cat==='message', receipt=cat==='receipt', job=cat==='job';
    const m=(isMail||receipt)?mail.get(e.ref):null;
    const review=cat==='review'?reviews.get(e.ref):null;
    const subject=review?results.get(review.result_id):null;
    const tid=m?.task_id||subject?.task_id||(job?jobsById.get(e.ref)?.task_id:cat==='task'?e.ref:null);
    const task=tasks.get(tid), v=versions.get(tid+'/'+(m?.version||subject?.version||e.version));
    const candidate=isMail?byVersion.get(versionKey(m)):null;
    const decision=byResult.get(candidate?.id);
    const evaluation=review||(isMail && m.kind==='review' && decision?.verdict==='pass'
        && decision.reviewed===m.sent_at && decision.author===m.sender?decision:null);
    // Participants can flag a disagreement at any time. Disputed reviews get
    // their own dated row, with no heuristic link to a participant's message.
    const result=subject||(isMail&&(m.kind==='result'||evaluation)?candidate:null);
    let from, to, type, body='', title='', tone='note', main=true;
    if (isMail) {
      originals.set(m.id,e.n);
      if(m.reply_to) {
        if(!replies.has(m.reply_to))replies.set(m.reply_to,[]);
        replies.get(m.reply_to).push({n:e.n,from:m.sender});
      }
      from=m.sender; to=dest(m); type=kinds[m.kind]||m.kind; body=m.body;
      if (m.kind==='task') type=task.parent_id?'委派':'派工';
      if (m.kind==='revision') type='发布新版本';
      if (evaluation) type='复核'+verdicts[evaluation.verdict];
      if (v && ['task','revision'].includes(m.kind)) {
        title=`${label(v.assignee)} 执行 · ${label(v.reviewer)} 复核 · ${v.title}`;
      } else if (evaluation) title=evaluation.comment;
      else if (m.kind==='result') title=result?.summary;
      if (taskKinds.includes(m.kind)) tone='work';
      if (['disagreement','cancel'].includes(m.kind)) tone='alert';
      if (['review','close'].includes(m.kind)) tone='done';
    } else if (receipt) {
      main=false; tone='receipt'; type=receipts[e.state];
      if (!received.has(m.id)) received.set(m.id,[]);
      received.get(m.id).push(e);
      // A claim/ack is a return signal. Queue changes are delivery status only.
      if (e.state==='claimed'||e.state==='acked') {from=e.member;to=[m.sender];}
      else if (e.state==='delivering') {from=m.sender;to=[e.member];}
      else {from=e.member;to=[];}
      body=e.note||''; title=(body?body+' · ':'')+m.body;
    } else if (review) {
      main=review.verdict!=='pass';
      from=review.author; to=[v.assignee]; type='复核'+verdicts[review.verdict];
      body=review.comment; tone=review.verdict==='pass'?'done':'alert';
    } else if (cat==='task'||job) {
      from=job?e.member:v.assignee; to=[]; type=job?'作业'+jobs[e.state]:'任务'+status[e.state];
      tone=e.state==='blocked'||e.state==='unknown'?'alert':'receipt'; body=e.note||'';
      title=v.title+(body?' · '+body:'');
      main=job||e.state==='blocked'&&!announced.has(versionKey(v)+'/'+e.at);
    } else {
      const owner=controls.get(e.member+'/'+e.version);
      tone='control'; type=actions[e.state];
      from=cat==='request'?e.member:owner?.actor||'leader';
      to=cat==='dispatch'?[]:cat==='request'?['leader']:from===e.member?[]:[e.member];
      title=cat==='dispatch'?'全组':label(e.member);
      if(owner?.actor===e.member) type='自行接管';
    }
    const route=label(from)+(to.length?' → '+names(to):'');
    const summary=short(title||body||route);
    return {e,n:e.n,cat,m,from,to,type,route,body,tone,main,summary,tid,task,v,result,evaluation};
  });
  return {people,rows,targets,received,originals,replies};
}

function matches(r,f) {
  if (f.kind==='assign' && !(r.cat==='review'||r.cat==='message'&&taskKinds.includes(r.m.kind))) return false;
  if (f.kind==='control' && !['control','request','dispatch'].includes(r.cat)) return false;
  if (['message','receipt'].includes(f.kind) && r.cat!==f.kind) return false;
  if (!f.kind && !r.main) return false;
  if (f.from && r.from!==f.from || f.to && !r.to.includes(f.to) || f.tasks && !f.tasks.has(r.tid)) return false;
  if (!f.q) return true;
  return [r.type,r.route,r.body,r.e.ref,r.tid,r.m?.body,r.v?.title,r.v?.instruction,
    r.v?.acceptance,r.result?.summary,r.result?.evidence,r.result?.artifacts,r.evaluation?.comment]
    .some(value=>value && String(value).toLowerCase().includes(f.q));
}

const height=82, head=48;
let state=null, data, rows=[], pinned=null, first=0, last=0, scrollPending=false, stamp=0, detailHTML='';
const position=()=>pinned===null?rows.length-1:rows.findIndex(r=>r.n===pinned);
const lane=id=>(data.people.indexOf(id)+0.5)*100/data.people.length;
const isLive=()=>pinned===null;

function drawLanes() {
  const count=data.people.length;
  $('sequence').style.setProperty('--laneCount',String(count));
  $('lanes').innerHTML=`<div>时间 ↓</div>${data.people.map(id=>`<div title="${pretty(id)}">${pretty(id)}</div>`).join('')}
    <svg width="0" height="0" aria-hidden="true"><defs>
    <path id="towardRight" d="M-11,-6 L0,0 L-11,6 L-9,0 Z"/>
    <path id="towardLeft" d="M11,-6 L0,0 L11,6 L9,0 Z"/>
    </defs></svg>`;
}
function direction(r) {
  const a=lane(r.from), ends=r.to.map(lane);
  const lines=data.people.map(id=>`<line x1="${lane(id)}%" x2="${lane(id)}%" y1="0" y2="${height}" class="lifeline"/>`);
  if (ends.length) {
    lines.push(`<line x1="${Math.min(a,...ends)}%" x2="${Math.max(a,...ends)}%" y1="43" y2="43" stroke="currentColor" stroke-width="2"/>`);
    for (const b of ends) lines.push(`<use href="#${b>a?'towardRight':'towardLeft'}" x="${b}%" y="43"/>`);
  }
  lines.push(`<circle cx="${a}%" cy="43" r="${ends.length?4:6}" stroke="white" stroke-width="1.5"/>`);
  return `<svg aria-hidden="true" width="100%" height="${height}" fill="currentColor">${lines.join('')}</svg>`;
}
function rowMarkup(r,i) {
  const time=r.e.at*1000;
  const selected=i===positionIndex;
  const reach=r.cat==='message'&&r.m.audience==='all'?'全组 · ':'';
  const v=r.v?' v'+r.v.version:'';
  const caption=reach+r.route+(r.v&&!['task','revision'].includes(r.m?.kind)?' · '+r.v.title:'');
  const text=`${r.type}${v} · ${caption} · ${r.summary}`;
  return `<div role="listitem" aria-posinset="${i+1}" aria-setsize="${rows.length}">
    <button class="eventRow ${r.tone}" data-n="${r.n}" data-from="${esc(r.from)}" data-to="${esc(r.to.join(' '))}"
      aria-current="${selected}" title="${esc(text)}" aria-label="${esc(date(r.e.at)+' '+text)}">
      <time datetime="${new Date(time).toISOString()}">${day.format(time)}<b>${clock.format(time)}</b></time>
      <span class="eventLine">${direction(r)}
        <span class="eventTitle"><b>${esc(r.type+v)}</b><span>${esc(r.summary)}</span></span>
        <span class="eventPath">${esc(caption)}</span>
      </span>
    </button></div>`;
}
let positionIndex=-1;
// Keep a bounded number of full-size rows in the DOM, even with years of messages.
function drawSteps(force=false) {
  const view=$('sequence'), body=$('steps');
  const start=Math.max(0,Math.floor(view.scrollTop/height)-14);
  const end=Math.min(rows.length,start+Math.ceil(view.clientHeight/height)+30);
  if (!force && start>=first && end<=last && start-first<9 && last-end<9) return;
  const focused=body.contains(document.activeElement)?document.activeElement.dataset.n:null;
  first=start; last=end;
  body.style.paddingTop=(height*first)+'px';
  body.style.paddingBottom=(height*(rows.length-last))+'px';
  body.innerHTML=rows.slice(first,last).map((r,i)=>rowMarkup(r,first+i)).join('');
  if (focused) body.querySelector(`[data-n="${Number(focused)}"]`)?.focus({preventScroll:true});
}
function drawOverview() {
  const el=$('overviewTrack'), total=rows.length;
  el.setAttribute('aria-valuemax',String(total||1));
  el.setAttribute('aria-valuenow',String(positionIndex+1||1));
  const selected=rows[positionIndex];
  el.setAttribute('aria-valuetext',selected?date(selected.e.at)+' '+selected.route:'暂无记录');
  if(!total){el.innerHTML='';return;}
  // Downsample only the miniature when more events than vertical pixels fit.
  const h=Math.max(80,el.clientHeight), cap=Math.floor(h/4);
  const stride=Math.max(1,Math.ceil(total/cap));
  const x=id=>8+lane(id)*.84;
  const y=i=>Math.round((i+.5)*h/total);
  const out=data.people.map(p=>`<line x1="${x(p)}" x2="${x(p)}" y1="0" y2="${h}" class="lifeline"/>`);
  function mark(i,focus) {
    const r=rows[i], a=x(r.from), ends=r.to.map(x), py=y(i);
    out.push(`<g class="${r.tone}" fill="currentColor">`);
    if (focus) out.push(`<rect x="0" width="100" height="16" y="${py-8}" fill="#d9eee6"/>`);
    out.push(`<path d="M${Math.min(a,...ends)} ${py} H${Math.max(a,...ends)}" stroke="currentColor" stroke-width="${focus?2:1.2}"/><circle cx="${a}" cy="${py}" r="2.2"/>`);
    for(const b of ends) out.push(`<path d="M${b} ${py} l${b>a?-5:5} -2.8 v5.6 Z"/>`);
    out.push('</g>');
  }
  for(let i=0;i<total;i+=stride) if(i!==positionIndex) mark(i,false);
  if (selected) mark(positionIndex,true);
  el.innerHTML=`<svg width="100%" height="100%" viewBox="0 0 100 ${h}" preserveAspectRatio="none" aria-hidden="true">${out.join('')}</svg>`;
}

function jumpButton(n,text) {
  return n?`<button class="small" data-jump="${Number(n)}">${esc(text)}</button>`:'';
}
function detail(r) {
  const {e,m,task,v,result,evaluation}=r;
  const out=[`<div class="eventMeta"><span>第 ${r.n} 号事件</span><time>${esc(date(e.at))}</time></div>
    <h2>${esc(r.type)}${v?' · v'+v.version:''}</h2><b class="eventRoute">${esc(r.route)}</b>`];
  if (e.legacy===2) out.push('<p class="warning">这是升级时观察到的状态。原变化时间没有留存。</p>');
  if (m) {
    const links=[];
    if (r.cat==='receipt') links.push(jumpButton(data.originals.get(m.id),'查看发出时刻'));
    if (m.reply_to) links.push(jumpButton(data.originals.get(m.reply_to),'跳到被回复的消息'));
    for (const reply of data.replies.get(m.id)||[]) links.push(jumpButton(reply.n,`查看 ${label(reply.from)} 的回复 ↓`));
    out.push(`<section><h3>${m.audience==='all'?'全组消息':'定向消息'} <code>${esc(m.id)}</code></h3>
      <p class="originalText">${esc(m.body)}</p>${links.join(' ')}</section>`);
  }
  if (r.body && r.cat!=='message'&&!evaluation) out.push(`<p>${esc(r.body)}</p>`);
  if (e.category==='job') out.push(`<code>${esc(e.ref)}</code>`);
  if (e.category==='control') out.push(`<p>控制代次 ${e.version} · 仅记录操作和生效时间</p>`);
  if (v) {
    const parent=task.parent_id?`<small>来自 ${esc(task.parent_id)} v${task.parent_version}</small>`:'';
    out.push(`<section class="eventAssignment">
      <h3>${esc(v.title)}</h3><code>${esc(task.id)} v${v.version}</code>${parent}
      <p>${pretty(task.creator)} 发起 · ${pretty(v.assignee)} 执行 · ${pretty(v.reviewer)} 复核</p>
      <h3>该版本的要求</h3><p>${esc(v.instruction)}</p>
      <h3>验收条件</h3><ol>${v.acceptance.map(c=>`<li>${esc(c)}</li>`).join('')}</ol>
      <div class="row wrap"><button data-family="${esc(task.id)}" class="small">只看此任务及下级</button>
      ${button('task','查看当前任务','arrow',task.id,'small')}</div></section>`);
  }
  if (result) {
    out.push(`<section><h3>${pretty(result.author)} 提交的成果</h3><p>${esc(result.summary)}</p>
      ${result.artifacts.map(ref=>`<code>${esc(ref)}</code>`).join('')}
      ${result.evidence.map(ev=>`<p>${esc(ev)}</p>`).join('')}</section>`);
  }
  if(evaluation) out.push(`<section><h3>${pretty(evaluation.author)} 复核 · ${esc(verdicts[evaluation.verdict])}</h3><p>${esc(evaluation.comment)}</p></section>`);
  if(m) {
    const history=data.received.get(m.id)||[];
    const members=data.targets.get(m.id)||[];
    const changes=history.filter(h=>isLive()||h.n<=r.n);
    if (members.length) {
      const current=members.map(id=>{
        const event=changes.filter(h=>h.member===id).at(-1);
        const caption=event?receipts[event.state]:e.legacy?'没有更早的回执':'已入队';
        const pending=event?.state==='uncertain';
        const info=isLive()&&(pending||!event||event.state==='queued') ?
          wakeInfo(state.members.find(member=>member.agent_id===id)).note : '';
        return `<span>${pretty(id)} · ${esc(caption)}</span>`+
          (pending&&event.note?`<p>当时记录 · ${esc(event.note)}</p>`:'')+
          (info?`<p class="warning">当前检查 · ${esc(info)}</p>`:'');
      }).join('');
      out.push(`<section class="eventDelivery"><h3>${isLive()?'最新收件状态':'截至所选时刻'}</h3>${current}
        ${changes.map(h=>jumpButton(h.n,clock.format(h.at*1000)+' '+label(h.member)+' · '+receipts[h.state])).join('')}
        ${!isLive()&&history.length>changes.length?jumpButton(history[changes.length].n,'下一次收件变化 ↓'):''}
        ${e.legacy?'<small>旧记录按留存的时间回填，部分中间状态可能缺失。</small>':''}</section>`);
    } else out.push('<p>组长可在控制台直接查看，无成员收件回执。</p>');
  }
  return out.join('');
}

function update(move=true,force=false) {
  const old=positionIndex;
  positionIndex=position();
  const r=rows[positionIndex], view=$('sequence'), detailEl=$('historyDetail');
  const extra=pinned===null?0:rows.filter(row=>row.n>stamp).length;
  $('historyPosition').textContent=`${positionIndex+1} / ${rows.length}`;
  $('historyStats').textContent=`${state.messages.length} 条团队消息 · ${state.tasks.length} 项任务`;
  $('follow').textContent=isLive()?'跟随最新':extra?`新增 ${extra} · 回到最新`:'回到最新';
  $('follow').setAttribute('aria-pressed',String(isLive()));
  for(const b of document.querySelectorAll('#historyHeading [data-step]')) {
    if (b.id!=='follow') b.disabled=!r||(b.dataset.step==='next'?positionIndex===rows.length-1:positionIndex<=0);
  }
  $('noHistory').hidden=!!r;
  $('noHistory').textContent=state.timeline.length?'没有匹配记录，请调整筛选。':'等待第一条团队消息。';
  drawSteps(true);
  // New rows can extend the scroll range after the first render.
  if (move && r) {
    const available=Math.max(0,view.clientHeight-head);
    view.scrollTop=isLive()?height*rows.length:Math.max(0,positionIndex*height-(available-height)/2);
    drawSteps();
  }
  drawOverview();
  const html=r?detail(r):'<h2>事件详情</h2><p>在时序图中选择一行，查看原文、任务版本和投递情况。</p>';
  if (force || html!==detailHTML) {
    if(detailEl.dataset.n!==String(r?.n)||old!==positionIndex) detailEl.scrollTop=0;
    detailEl.dataset.n=String(r?.n);
    detailEl.innerHTML=html;
    detailHTML=html;
  }
}
function choose(i,move=true) {
  if(!rows.length)return;
  if (isLive()) stamp=state.timeline.at(-1)?.n||0;
  pinned=rows[Math.max(0,Math.min(rows.length-1,i))].n;
  update(move,true);
}
function filter(reset=false) {
  const task=$('historyTask').value;
  const f={kind:$('historyKind').value,from:$('historyFrom').value,to:$('historyTo').value,
    tasks:task?taskFamily(state.tasks,task):null,q:$('historySearch').value.toLowerCase().trim()};
  rows=data.rows.filter(r=>matches(r,f));
  if(reset || position()<0) pinned=null;
}
function reset() {
  for (const input of document.querySelectorAll('#historyFilters select,#historySearch'))input.value='';
}
function move(where) {
  if (where==='back') return choose(positionIndex-1);
  if (where==='next') return choose(positionIndex+1);
  if (where==='first') return choose(0);
  if (where==='reset') {reset();filter(true);}
  pinned=null;update(true,true);
}
function jump(n) {
  let i=rows.findIndex(r=>r.n===n);
  if (i===-1) {
    reset();$('historyKind').value='all';filter(true);
    i=rows.findIndex(r=>r.n===n);
  }
  if (i!==-1) choose(i);
}
$('monitor').addEventListener('click',event=>{
  const b=event.target.closest('button');
  if(!b)return;
  if(b.dataset.step) move(b.dataset.step);
  if(b.dataset.jump) jump(Number(b.dataset.jump));
  if(b.dataset.n) choose(rows.findIndex(r=>r.n===Number(b.dataset.n)),false);
  if(b.dataset.family) {
    reset();$('historyTask').value=b.dataset.family;filter(true);update(true,true);
  }
});
$('historyFilters').oninput=()=>{filter(true);update(true,true);};
const track=$('overviewTrack');
function locate(event) {
  const rect=track.getBoundingClientRect();
  choose(Math.floor((event.clientY-rect.top)*rows.length/rect.height));
}
track.onpointerdown=event=>{track.setPointerCapture(event.pointerId);locate(event);};
track.onpointermove=event=>{if(track.hasPointerCapture(event.pointerId))locate(event);};
track.onkeydown=event=>{
  const step={ArrowUp:'back',ArrowDown:'next',Home:'first',End:'follow'}[event.key];
  if(step){event.preventDefault();move(step);}
};
$('sequence').onscroll=()=>{
  if(scrollPending||!data)return;
  scrollPending=true;
  requestAnimationFrame(()=>{
    scrollPending=false;
    const el=$('sequence');
    if($('monitor').hidden||!rows.length)return;
    if(isLive() && el.scrollHeight-el.scrollTop-el.clientHeight>height/2)
      choose(Math.floor((el.scrollTop+(el.clientHeight-head)/2)/height),false);
    else drawSteps();
  });
};
new ResizeObserver(()=>{
  if(data&&!$('monitor').hidden)update(isLive());
}).observe($('sequence'));

export function showTimeline(s,force=false) {
  if(state?.id!==s.id) {pinned=null;reset();}
  const same=state?.timeline?.at(-1)?.n===s.timeline.at(-1)?.n && state?.service_id===s.service_id;
  state=s;
  if(same && !force && data && $('lanes').clientHeight) {
    // A live route may change without appending a historical receipt.
    if (isLive()) update(false);
    return;
  }
  data=project(s);
  for (const key of ['historyFrom','historyTo']) {
    const input=$(key);
    input.innerHTML=opt('',key==='historyFrom'?'所有发起者':'所有接收者',input.value)+
      data.people.map(id=>opt(id,label(id),input.value)).join('');
  }
  const selected=$('historyTask').value;
  $('historyTask').innerHTML=opt('','全部任务与消息',selected)+s.tasks.map(t=>opt(t.id,t.title+' · '+t.id,selected)).join('');
  drawLanes();
  filter();
  update(isLive()||force,force);
}
