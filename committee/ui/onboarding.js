import {$,esc,pretty} from './views.js';
import {panel} from './forms.js';
import {projectPicker} from './settings.js';

const pathValue=()=>$('localProject')?.value.trim().replace(/^"|"$/g,'').replace(/[\\/]+$/,'')||'';
const same=(a,b)=>a.replaceAll('/','\\').toLowerCase()===b.replaceAll('/','\\').toLowerCase();

export async function create(s,api,send,openPolicy){
  const config=await api('settings?compact=true');
  let number=s.lines.length+1;
  while(s.lines.some(l=>l.name==='连线 '+number))number++;
  const both=s.members.length===2&&s.members.every(m=>['codex','antigravity'].includes(m.adapter));
  const manual=both?`<details class="directPair"><summary>已有两段聊天的 ID？直接配对</summary>
    ${s.members.map(m=>`<label>${pretty(m.agent_id)} 会话 ID<input name="endpoint_${m.agent_id}" autocomplete="off" spellcheck="false" maxlength="36" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"></label>`).join('')}
    <label class="labConsent"><input type="checkbox" name="auto" checked><span>新消息到达时，自动通知这两段原聊天。</span></label></details>`:'';
  const choice=config.personal?`<div class="prep"><label for="localProject">Codex 本地项目 <small>选填</small></label>
    ${projectPicker(config,true)}
    ${config.projects.length?`<select id="knownProject" aria-label="复用直达项目"><option value="">复用已登记的项目…</option>${config.projects.map(({project,ready},i)=>`<option value="${i}">${esc(project)}${ready?'':' · 需核对'}</option>`).join('')}</select>`:''}
    </div>`:'';
  let pending=null;
  panel('新建连线',`<label>连线名称<input name="name" required maxlength="100" value="连线 ${number}" placeholder="例如，自然语言处理"></label>
    ${choice}
    <label>Codex 收件方式<select id="preference"><option value="direct">直达优先</option><option value="queue">仅排队</option></select></label>
    <div class="ruleGuide" id="readyNote" role="status"></div>
    <div class="prefConfirm" id="prepareConfirm" hidden><p></p><button type="button" class="small">取消配置</button></div>
    <p class="note">创建后可编辑本线准则，再让两端原聊天按名称申请。核对会话尾号后确认，全程无需互换 ID。</p>${manual}`,
    '创建连线',async data=>{
      const folder=pathValue();
      const direct=$('preference').value==='direct';
      const fields={name:data.name.trim(),line_id:'new',prefer_direct:direct};
      if(!fields.name)throw Error('请填写连线名称');
      const pairs=s.members.map(m=>[m.agent_id,data['endpoint_'+m.agent_id]?.trim()]).filter(([,value])=>value);
      if(pairs.length&&$('editor').querySelector('.directPair')?.open){
        if(pairs.length!==2)throw Error('请填写两端的会话 ID，或收起直接配对后再创建。');
        fields.endpoints=Object.fromEntries(pairs);
        fields.auto=data.auto==='on';
      }
      if(folder){
        const known=config.projects.find(p=>same(folder,p.project)&&p.ready);
        fields.workspace=known?.project||folder;
        if(direct&&!known){
          if(!pending||pending.folder!==folder){
            const check=await api('settings/preview',{operation:'enable',project:folder});
            if(!submit.isConnected||!$('dialog').open||pathValue()!==folder||$('preference').value!=='direct')return false;
            pending={folder,id:check.request_id};
            const block=$('prepareConfirm');
            block.hidden=false;
            block.querySelector('p').textContent=check.summary;
            block.scrollIntoView({block:'nearest'});
            submit.textContent='确认启用并创建';
            return false;
          }
          const check=pending;
          if(!submit.isConnected||!$('dialog').open)return false;
          refresh();
          await api('settings/apply',{request_id:check.id});
          config.projects.push({project:folder,ready:true});
          if(!submit.isConnected||!$('dialog').open||pathValue()!==folder||$('preference').value!=='direct')return false;
          refresh();
        }
      }
      await send('create_line',fields);
      await openPolicy();
    });
  const form=$('editor'), submit=form.querySelector('[type=submit]');
  function refresh(){
    pending=null;
    $('prepareConfirm').hidden=true;
    const value=pathValue();
    const known=config.projects.find(p=>same(p.project,value)&&p.ready);
    const queue=$('preference').value==='queue';
    submit.textContent=queue||!value||known?'创建连线':'检查直达设置';
    $('readyNote').textContent=queue?'按原生队列投递。无需开启实验功能。':
      !value?'可以先建空线。建议在打开新聊天前选择项目，提前准备直达。':
      known?'项目已准备，直接复用。接入后会核实原聊天本轮状态。':
      '下一步先检查此项目。你确认前不会修改 Codex 设置。';
  }
  $('preference').onchange=refresh;
  $('prepareConfirm').querySelector('button').onclick=refresh;
  if(config.personal){
    $('localProject').oninput=refresh;
    if($('knownProject')) $('knownProject').onchange=e=>{
      if(e.target.value!=='')$('localProject').value=config.projects[Number(e.target.value)].project;
      refresh();
    };
    form.querySelector('[data-op=choose]').onclick=async e=>{
      const btn=e.currentTarget;btn.disabled=true;
      try {
        const result=await api('settings/choose',{});
        if(btn.isConnected&&result.project){$('localProject').value=result.project;refresh();}
      }catch(err){if(btn.isConnected)$('formError').textContent=err.message;}
      finally{btn.disabled=false;}
    };
  }
  form.querySelector('[name=name]').select();
  refresh();
}
