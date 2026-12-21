// Only the source checkout serves this module. No practice data in the Windows product.
import {esc,done,opt,workLabel,taskFamily} from './views.js';

export const example={title:'检查一个均值函数的边界条件',instruction:'在 lab 按 EXERCISE.md 分工。执行者实现 mean，复核者独立设计边界测试。先验证原行为，等组长确认新条件后再修改。只用本任务号对应的输出目录。',
    acceptance:['普通输入计算算术平均数','给出空数组的实际异常类型和测试证据']};

export function authorization(s,id,work,select) {
    const labs=s.tasks.filter(t=>s.lab_available && s.id==='demo' && !t.parent_id && !done(t) && t.instruction.includes('EXERCISE.md') && [t.assignee,t.reviewer].includes(id));
    const choice=labs.length>1?select('勾选练习时只授权所选任务','root',labs.map(t=>opt(t.id,`${t.id} v${t.version} · ${t.title}`)).join('')):'';
    return {
      html:`${choice}${labs.length?`<label class="labConsent"><input name="lab" type="checkbox"><span>本轮做 lab 均值练习${labs.length===1?' · '+esc(labs[0].id):''}。允许读取演练卡和基线，只编辑本轮分工文件，用 Check.ps1 激活 Quantum，运行已检查的本地测试。保留原生审批。</span></label>`:''}`,
      prompt(data) {
        const root=labs.length===1?labs[0]:labs.find(t=>t.id===data.root);
        return root && data.lab==='on'?exercisePrompt(s,root,work):'';
      }
    };
}

function exercisePrompt(s,root,work) {
  // Copy only generated identifiers and versions. Never promote a peer message
  // or the text of a task into the leader's instructions.
  const family=taskFamily(s.tasks,root.id);
  const actions=work.filter(t=>family.has(t.id)).map(workLabel).join('，');
  return `本轮由我授权在 lab 仅处理根任务 ${root.id} v${root.version} 的均值练习。`+
    (actions?`即使没有新消息，也请核对这些待办（先处理下级委派）${actions}。`:'')+
    '用 sync、get_task 复查当前版本与分工，换版或已完成时不按旧指令工作。'+
    '允许阅读 lab 根目录 README.md、EXERCISE.md、mean.py、Check.ps1 及本次任务目录。按操作卡处理，只编辑本任务分工给你的文件。'+
    `需要测试时先检查本轮文件，在 lab 根目录用 PowerShell 7 运行 .\\Check.ps1 -TaskId ${root.id} 。`+
    '该脚本会激活并核对 Quantum，即使 PowerShell 找不到 conda 命令也可使用。按实测提交成果和证据。'+
    '保留原生审批，禁止访问其他项目或外部资源。遇阻时仅在凭证有效且未接管时用 respond_task 报告可公开的阻塞原因，需要同伴时交代进度后停止。';
}
