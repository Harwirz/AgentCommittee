import {$,esc,pretty,date} from './views.js';
import {memberTitle,multiple,rosterFor} from './groups.js';
import {panel} from './forms.js';

const drafts=new Map();
let active=null, timer;
const pane=$('rulesPane');
const op=(id,text,css='')=>`<button type="button" class="small ${css}" data-policy="${id}">${text}</button>`;

// Deliberately small Markdown subset. No raw HTML, executable links, remote images or third-party renderer.
function inline(text){
  return esc(text).replace(/`([^`]+)`/g,'<code>$1</code>').replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>');
}
function renderText(markdown){
  const out=[];
  let code=false, list='';
  const finish=()=>{if(list)out.push('</'+list+'>');list='';};
  for(const raw of markdown.split('\n')){
    const line=raw.trim();
    if(line.startsWith('```')){
      finish();out.push(code?'</code></pre>':'<pre><code>');code=!code;continue;
    }
    if(code){out.push(esc(raw)+'\n');continue;}
    const bullet=line.match(/^([-*+]|\d+\.)\s+(.+)$/);
    if(bullet){
      const type=bullet[1].endsWith('.')?'ol':'ul';
      if(list!==type){finish();list=type;out.push('<'+type+'>');}
      out.push('<li>'+inline(bullet[2])+'</li>');continue;
    }
    finish();
    const heading=line.match(/^(#{1,6})\s+(.+)$/);
    if(heading){
      const tag='h'+Math.min(heading[1].length+1,6);
      out.push('<'+tag+'>'+inline(heading[2])+'</'+tag+'>');
    }else if(/^(-{3,}|\*{3,})$/.test(line))out.push('<hr>');
    else if(line.startsWith('> '))out.push('<blockquote>'+inline(line.slice(2))+'</blockquote>');
    else if(line)out.push('<p>'+inline(line)+'</p>');
  }
  finish();if(code)out.push('</code></pre>');
  return out.join('');
}
function difference(before,after){
  const a=before.split('\n'), b=after.split('\n');
  let from=0, tail=0;
  while(from<a.length&&a[from]===b[from])from++;
  while(a.length-tail>from&&b.length-tail>from&&a.at(-1-tail)===b.at(-1-tail))tail++;
  const rows=(lines,tag,prefix)=>lines.map(s=>`<${tag}>${prefix} ${esc(s)}</${tag}>`).join('');
  const block=rows(a.slice(from,a.length-tail),'del','−')+rows(b.slice(from,b.length-tail),'ins','+');
  return block?`<div class="ruleDiff"><small>变更范围从第 ${from+1} 行开始</small>${block}</div>`:'<p class="note">与已发布内容一致</p>';
}
function syncStatus(c){
  const s=c.state, summary=s.rules;
  if(!summary||s.line.ended!=null)return '';
  const details=`<div class="ruleStatus" title="取得仅表示服务已向原聊天返回准则，实际执行仍需复核。">${s.members.map(m=>{
    const received=summary.received[m.agent_id];
    const now=received?.version===summary.version;
    const text=m.link_paused?'已暂停':!m.native?'未连接':m.control!=='team'?'已接管':now?'已取得 v'+summary.version:'待同步';
    return `<span class="${now?'obtained':''}" title="${now?'已返回准则 · '+date(received.at):'下次协作时核对'}">${esc(memberTitle(m))} · ${text}</span>`;
  }).join('')}</div>`;
  if(!multiple(s))return details;
  const counts=s.groups.map(g=>{
    const people=rosterFor(s,g.group_id);
    const seen=people.filter(m=>summary.received[m.agent_id]?.version===summary.version);
    return pretty(g.group_id)+' '+seen.length+'/'+people.length;
  });
  const open=$('currentRecipients')?.querySelector('details')?.open;
  return `<details class="ruleMembers" ${open?'open':''}><summary>已取得准则 · ${counts.join('　')}</summary>${details}</details>`;
}

function draw(c){
  if(c!==active)return;
  const {doc,mode}=c, current=doc.current;
  const changed=draftText(c)!==current?.markdown;
  const canEdit=!doc.read_only&&c.state.line.ended==null;
  const edit=mode==='edit';
  const selected=mode==='history'?doc.selected:current;
  const missing=doc.draft_hash==='missing';
  const available=!!drafts.get(c.id);
  const other=available&&(drafts.get(c.id).hash!==doc.draft_hash||drafts.get(c.id).base!==current?.version);
  const label=other?'本页有未保存的编辑，文件或版本也已改动。':available?'本页有未保存的编辑':missing?'文件缺失，可从已发布内容重新保存。':'文件中有一份未发布的草稿';
  const guide=canEdit&&!multiple(c.state)&&c.state.line.bound.length<c.state.members.length?
    `<div class="ruleGuide"><span>先核对准则，再把接入指令发给两端原聊天。回左侧确认尾号即可。</span><button type="button" data-act="copyJoin" class="small">复制接入指令</button></div>`:'';
  pane.innerHTML=`<div class="ruleInner">
    <div class="ruleTop"><div><h2>委员会议事准则</h2>
    <div class="ruleMeta">${current?`${c.state.line.ended==null?'已发布':'历史版本'} v${current.version} · ${date(current.published_at)}`:'未记录版本'}</div></div>
    <div class="prefActions">${canEdit||doc.file_error?`<button type="button" data-act="folder" data-id="${esc(c.id)}" class="small">打开文件夹</button>`:''}${op('refresh','刷新')}</div></div>
    <div id="currentRecipients">${syncStatus(c)}</div>
    ${canEdit?'<p class="ruleNote">仅用于本线协作。取得表示已向原聊天返回准则，执行情况仍需复核。</p>':''}
    ${doc.file_error?`<p class="warning">${esc(doc.file_error)}</p>`:''}
    ${guide}
    ${canEdit&&(changed||missing||available)?`<div class="ruleNotice"><span>${label}</span>${other?op('compare','对照外部草稿'):!edit?op('changes','查看差异'):''}</div>`:''}
    ${current?`<div class="ruleControls">
        ${op('published','已发布',mode==='published'?'chosen':'')}
        ${canEdit?op('edit','编辑草稿',edit?'chosen':'')+op('preview','预览',mode==='preview'?'chosen':''):''}
        ${op('history','版本历史',mode==='history'?'chosen':'')}
      </div>`:''}
    <div role="alert" id="ruleError"></div>
    ${!current?'<div class="rulePaper">这条历史连线没有已发布的准则。</div>':
      edit?`<textarea id="ruleText" aria-label="准则 Markdown" maxlength="12000" spellcheck="false"></textarea>`:
      mode==='changes'?difference(current.markdown,draftText(c)):
      mode==='compare'?`<p class="ruleNote">红色为本页编辑，绿色为外部文件。先复制要保留的内容，再选择采用哪份草稿。</p>${difference(draftText(c),doc.draft??'')}
        <div class="prefActions">${op('external','采用文件草稿')}${op('local','保留本页编辑')}</div>`:
      `${mode==='history'?`<select id="ruleHistory" aria-label="准则版本">${doc.versions.map(v=>
        `<option value="${v.version}" ${v.version===selected.version?'selected':''}>v${v.version} · ${date(v.published_at)} · ${v.source==='initial'?'初始准则':v.source==='restore'?'恢复自 v'+v.restored_from:'委员长发布'}</option>`).join('')}</select>`:''}
        <article class="rulePaper">${renderText(mode==='preview'?draftText(c):selected.markdown)}</article>`}
    ${canEdit&&current?`<div class="ruleActions">
      ${mode==='history'&&selected.version!==current.version?op('restore','恢复为新版本','primary'):
        ['edit','preview','changes'].includes(mode)?
        op('changes','差异')+op('save','保存草稿')+op('publish','发布 v'+(current.version+1),'primary'):
        mode==='published'?op('edit','编辑准则','primary'):''}
    </div>`:''}
    </div>`;
  if(edit){
    const field=$('ruleText');
    field.value=draftText(c);
    field.oninput=()=>{
      const previous=drafts.get(c.id);
      drafts.set(c.id,{text:field.value,hash:previous?.hash??c.doc.draft_hash,base:previous?.base??c.doc.current.version});
    };
  }
  if($('ruleHistory')) $('ruleHistory').onchange=e=>load(c,Number(e.target.value)).catch(err=>showError(c,err));
}
function draftText(c){return drafts.get(c.id)?.text??c.doc.draft??c.doc.current?.markdown??'';}
function showError(c,err){
  if(c!==active)return;
  if($('ruleError')) $('ruleError').textContent=err.message;
  else pane.textContent=err.message;
}
async function load(c,version=0,silent=false){
  const seq=++c.seq;
  const doc=await c.api('lines/'+c.id+'/rules'+(version?'?version='+version:''));
  if(active!==c||c.seq!==seq)return;
  const old=c.doc;
  if(silent&&old&&old.draft_hash===doc.draft_hash&&old.current?.version===doc.current?.version&&old.file_error===doc.file_error)return;
  c.doc=doc;
  if(doc.read_only&&c.mode!=='history')c.mode='published';
  if(!doc.current)c.mode='published';
  draw(c);
}
async function persist(c,action){
  if(c!==active||c.state.line.id!==c.id||c.doc.read_only)throw Error('请重新核对活动连线。');
  const saved=drafts.get(c.id), current=c.doc.current;
  const params={line_id:c.id,version:c.state.line.version,base_version:current.version,draft_hash:c.doc.draft_hash};
  if(saved&&(saved.hash!==params.draft_hash||saved.base!==current.version)) {
    c.mode='compare';draw(c);throw Error('外部文件或已发布版本发生变化。请先核对两份内容。');
  }
  const restoring=action==='restore';
  const text=restoring?c.doc.selected.markdown:draftText(c);
  if(!text.trim())throw Error('准则不可为空。');
  if(restoring)params.restore_version=c.doc.selected.version;
  else params.markdown=text;
  const apply=async()=>{
    if(active!==c||c.state.line.id!==c.id)throw Error('连线已变化。');
    c.saving=true;
    try{
      await c.send(restoring?'restore_rules':action==='save'?'save_rules':'publish_rules',params);
      drafts.delete(c.id);
      c.mode=action==='save'?'preview':'published';
      await load(c);
      if(active===c){pane.scrollTop=0;c.toast(action==='save'?'已保存草稿，当前准则不变。':'已发布新版本。两端下次参与时同步。');}
    } finally{c.saving=false;}
  };
  if(action==='save')return apply();
  if(text===current.markdown)throw Error('与已发布内容一致。');
  panel(restoring?'恢复为新版本':'发布委员会议事准则',
    `<p>「${esc(c.state.line.name)}」将启用 v${current.version+1}。${restoring?'当前草稿将被替换。':''}不改变既有任务验收条件。</p>${difference(current.markdown,text)}`,
    '确认发布',apply);
}

pane.onclick=async e=>{
  const btn=e.target.closest('[data-policy]'), c=active;
  if(!btn||!c||c.saving)return;
  const cmd=btn.dataset.policy;
  try{
    if(cmd==='refresh')return await load(c);
    if(['save','publish','restore'].includes(cmd))return await persist(c,cmd);
    if(cmd==='external')drafts.delete(c.id);
    if(cmd==='local')drafts.set(c.id,{text:draftText(c),hash:c.doc.draft_hash,base:c.doc.current.version});
    c.mode=['local','external'].includes(cmd)?'edit':cmd;
    if(cmd==='history')return await load(c);
    draw(c);
  }catch(err){showError(c,err);}
};
export function sync(state){
  const c=active;
  if(c?.id!==state.line.id)return;
  c.state=state;
  if(!c.saving&&c.doc&&(state.rules?.version!==c.doc.current?.version||state.line.ended!=null&&!c.doc.read_only)) {
    load(c).catch(err=>showError(c,err));
  }else if($('currentRecipients'))$('currentRecipients').innerHTML=syncStatus(c);
}
export function forget(id){drafts.delete(id);}
export function close(){clearInterval(timer);active=null;pane.replaceChildren();}
export async function open(state,api,send,toast){
  close();pane.scrollTop=0;pane.textContent='正在核对本线准则…';
  const c=active={id:state.line.id,state,api,send,toast,mode:'published',seq:0};
  await load(c);
  if(active!==c||!c.doc||c.state.line.ended!=null)return;
  timer=setInterval(()=>{
    if(c!==active||document.hidden||$('dialog').open||c.saving||c.mode==='history')return;
    load(c,0,true).catch(err=>showError(c,err));
  },5000);
}
window.addEventListener('beforeunload',e=>{
  if(drafts.size){e.preventDefault();e.returnValue='';}
});
