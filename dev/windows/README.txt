Agent Committee  v{version}  ·  Windows x64

首次使用
1. 将整个 AgentCommittee 文件夹解压到固定位置。无需安装 Python 或 Conda。
2. 双击 AgentCommittee.exe，在启动器点击「打开控制台」。首次登录时，在启动器复制组长密钥，只粘贴到它打开的本机控制台。
3. 在控制台「设置」中按需登记 Codex 和 Antigravity 插件。如需直达，先准备 Codex 本地项目。
4. 新建连线。在两端选定的聊天分别说「用 committee 把当前聊天接到『连线名称』」，在控制台核对尾号并确认。
5. 点击登录页或顶部工具栏的太阳、月亮图标可切换「辉环」深色和「远波」浅色外观。

已有安装
如有旧服务在运行，启动器会复用现有服务。要切换版本，请等收发结束，在原控制台「设置」里停止服务，再打开新版。
已登记的插件和快捷方式可能引用旧位置。请保留旧目录，在「设置」核对插件状态后再决定是否迁移。
关闭浏览器或启动器不会停止服务。

数据与维护
在启动器点「打开数据目录」。个人数据位于 %LOCALAPPDATA%\AgentCommittee，升级时保留整个目录。
projects\main\lines 存放连线记录、议事准则和成果。main 保存运行入口与通知。config 保存设置，credentials 保存本机凭据，backups 保存升级备份，logs 保存运行记录。
共享时只发送原始压缩包和校验文件。请勿分享个人数据、聊天记录或密钥。

plugins 和 runtime 均为运行必需，请保留相对位置。
本项目采用 MIT + NO CLAUDE License（MITNC-1.0），完整条款见本目录的 LICENSE。第三方许可见 runtime\licenses。
来源提交 {revision}
