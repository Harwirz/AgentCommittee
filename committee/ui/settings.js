import {$,esc} from './views.js';
import {panel} from './forms.js';

const op=(id,text,cls='')=>`<button type="button" class="small ${cls}" data-op="${id}">${text}</button>`;
const nav={service:'服务',plugins:'插件',codex:'Codex 直达'};
const names={install:'登记两端插件',upgrade:'更新两端插件',remove:'撤销插件登记',enable:'开启直达',disable:'撤销项目直达',stop:'停止本机服务',port:'应用端口',revoke:'撤销全部登录'};

function service(s){
  return `${s.warning?`<p class="warning">${esc(s.warning)}</p>`:''}
    <section class="pref"><h3>本机服务 <small>v${esc(s.version)}</small></h3>
      <label for="webPort">控制台端口</label>
      <div class="prefActions"><input id="webPort" type="number" min="1024" max="65535" value="${s.port}">${op('port','检查并修改')}</div>
      <small>插件通信端口 ${s.base} · 两端使用同一个本机服务</small>
    </section>
    <section class="pref"><h3>委员长登录</h3>
      <p>用启动器复制委员长密钥。退出控制台会撤销当前浏览器的授权。</p>
      <div class="prefActions">${op('logout','退出当前浏览器')}${op('revoke','撤销全部登录')}</div>
    </section>
    <section class="pref"><h3>运行状态</h3><p>${s.inflight?`有 ${s.inflight} 条在途或已领取未确认的消息。`:'没有在途或已领取未确认的消息。'}关闭网页后仍可协作。</p>
    <div class="prefActions">${op('stop','停止本机服务','danger')}</div></section>`;
}
function plugins(s) {
  const p=s.plugins;
  if(!p) return '<p>此服务不管理本机插件。</p>';
  return `<section class="pref"><h3>Codex</h3>
    <p>${p.codex?'已登记 · v'+esc(p.codex):'未核实安装'} · 包内 v${esc(p.available)}</p>
    <small>${s.codex?'检测到桌面客户端':'未检测到桌面客户端'}</small>
    ${p.note?`<p class="warning">${esc(p.note)}</p>`:''}
    </section><section class="pref"><h3>Antigravity</h3>
    <p>${p.antigravity?'已安装 · v'+esc(p.antigravity):'未核实安装'}${p.available_ag?' · 包内 v'+esc(p.available_ag):''}</p>
    <small>${s.antigravity?'通知组件已连接':'通知组件尚未连接'}</small></section>
    <section class="pref"><p>${p.verified?'两端插件文件已核对。原聊天可能需要重新载入工具。':p.registered?'两端插件与当前程序尚未核对一致。更新后可在原聊天使用本线准则。':'登记后在原聊天用 committee 申请接入。'}</p>
    <div class="prefActions">${p.registered?op('upgrade','更新两端插件','primary')+op('remove','撤销登记'):op('install','登记两端插件','primary')}
    <button type="button" data-act="diagnose" class="small">连接诊断</button></div></section>`;
}
export function projectPicker(s,optional=false){
  return `<div class="prefActions"><input id="localProject" aria-label="Codex 本地项目" autocomplete="off" maxlength="2048" placeholder="${optional?'可以稍后设置':'选择或粘贴项目目录'}" list="knownProjects">
    <datalist id="knownProjects">${s.projects.map(item=>`<option value="${esc(item.project)}"></option>`).join('')}</datalist>
    ${op('choose','浏览…')}</div>`;
}
function direct(s, state){
  if(!s.personal) return '<p>请选择默认本机服务来登记直达。</p>';
  const n=state.members.find(m=>m.adapter==='codex')?.native;
  const editable=state.library&&!state.line.empty&&state.line.ended==null;
  return `<section class="pref"><h3>当前连线</h3>
    ${editable?`<small>${esc(state.line.name)} · ${esc(state.line.workspace||'未指定本地项目')}</small>`:''}
    <p>${!n?'Codex 尚未连接，可提前准备项目。':!n.auto?'自动唤醒已暂停':n.turn_mode==='queue'?'仅排队':n.turn_active?'直达优先 · 本轮已接入':'直达优先 · 本轮未接入，当前走队列'}</p>
    </section>
    <section class="pref"><h3>已登记的本地项目</h3>
      ${s.projects.map(({project,ready},i)=>`<div class="projectEntry"><span>${esc(project)}<small>${ready?'配置已核实':'需要检查配置'}</small></span>
      ${editable&&ready&&project!==state.line.workspace?`<button type="button" class="small" data-op="use" data-project="${i}">关联本线</button>`:''}
      <button type="button" class="small" data-op="disable" data-project="${i}">撤销</button></div>`).join('')||'<small>尚未登记</small>'}</section>
    <section class="pref"><h3>准备 Codex 项目</h3>
      <p>建议开聊前设置一次，同项目的其他连线可以复用。只对你确认的原聊天推送消息编号。</p>
      ${projectPicker(s)}
      <div class="prefActions">${op('enable','检查并启用','primary')}</div>
      <small>首次设置前已打开的聊天可能沿用旧配置。请先保存工作，完全退出并重开 Codex 后回到原聊天，无需重新配对。也可保留排队或主动收件。</small></section>`;
}

export async function confirmChange(api,params,done){
  const check=await api('settings/preview',params);
  if(!$('dialog').open) return;
  panel(names[params.operation],`<p>${esc(check.summary)}</p>`,'确认'+names[params.operation],async()=>{
    const result=await api('settings/apply',{request_id:check.request_id});
    if(result.url) location.assign(result.url);
    else if(result.done==='revoke') location.reload();
    else if(result.done==='stop') done('服务正在停止，重新运行启动器即可打开。');
    else done('已完成'+names[params.operation]+'。');
  },['remove','disable','stop','revoke'].includes(params.operation)?'danger':'primary');
}

export async function openSettings(api,state,tab,toast,send) {
  tab=tab||'service';
  const id=crypto.randomUUID();
  panel('设置',`<p id="loadingSettings" data-load="${id}">正在检查本机设置…</p>`);
  const s=await api('settings'+(tab==='plugins'?'':'?compact=true'));
  if(!$('dialog').open||$('loadingSettings')?.dataset.load!==id) return;
  const controls=Object.keys(nav).map(key=>op(key,nav[key],tab===key?'chosen':'')).join('');
  panel('设置',`<div id="preferences"><div class="prefTabs">${controls}</div>
    ${{service,plugins,codex:direct}[tab](s,state)}</div>`);
  const area=$('preferences');
  area.onclick=async e=>{
    const btn=e.target.closest('[data-op]');
    if(!btn||btn.disabled) return;
    btn.disabled=true;
    $('formError').textContent='';
    try{
      const operation=btn.dataset.op;
      if(operation in nav) return await openSettings(api,state,operation,toast,send);
      if(operation==='use') {
        await send('set_workspace',{line_id:state.line.id,version:state.line.version,
          workspace:s.projects[Number(btn.dataset.project)].project});
        $('dialog').close();
        return;
      }
      if(operation==='logout'){document.querySelector('#toolbar [data-act=logout]').click();return;}
      if(operation==='choose') {
        const res=await api('settings/choose',{});
        if(res.project&&area.isConnected) $('localProject').value=res.project;
        return;
      }
      const params={operation};
      if(operation==='port') params.port=Number($('webPort').value);
      if(operation==='enable') params.project=$('localProject').value.trim().replace(/^"|"$/g,'');
      if(operation==='disable') params.project=s.projects[Number(btn.dataset.project)].project;
      await confirmChange(api,params,toast);
    }catch(err){if($('formError')) $('formError').textContent=err.message;}
    finally{btn.disabled=false;}
  };
}
