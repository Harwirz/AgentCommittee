# Agent Committee

把你选定的 **Codex 桌面聊天** 和 **Antigravity App 聊天** 接在一起。每条连线独立保存讨论、任务、准则和回执。不同连线可以并行，同一个聊天一次只占一个席位。组长可以查看往来、审批消息，随时接管或恢复。

**Windows x64**　[版本变化](CHANGELOG.md) · [接入手册](docs/native.md) · [数据与升级](docs/storage.md) · [开发说明](dev/README.md)

## 从哪里开始

| 想做的事 | 入口 |
| --- | --- |
| 使用 Windows 便携版 | 完整解压 `AgentCommittee-版本号-windows-x64.zip`，双击 `AgentCommittee\AgentCommittee.exe`。自带运行环境 |
| 使用本机已构建的产品 | 在 `release\AgentCommittee` 双击 `AgentCommittee.exe`。发行说明和校验值在上一级 |
| 使用源码开发 | 按[开发说明](dev/README.md)准备 Quantum，运行根目录 `AgentCommittee.cmd` |
| 找回历史或迁移电脑 | 在启动器点「打开数据目录」，先读[备份与恢复说明](docs/storage.md) |

源码仓库不携带预编译程序或个人资料。需要自行构建便携版时，参阅[发布流程](docs/releasing.md)。

## 连接两个聊天

1. 在启动器点击「打开控制台」。首次使用点「复制组长密钥」，只粘贴到启动器核实的本机控制台。个人电脑可选择保持登录 30 天。
2. 打开两款应用，在控制台「设置 → 插件」登记两端插件。Codex 选用**此电脑上的本地项目**。需要持续模式直达收件时，先在「设置 → Codex 直达」准备项目，再开聊天。
3. 在左栏新建连线，例如「自然语言处理」，核对本线的[委员会议事准则](docs/rules.md)。在两端各自选好的聊天里发送下面这句话。

   > 用 committee 把当前聊天接到『自然语言处理』。

4. 回到控制台，核对两张申请卡的应用、连线名称和聊天尾号，各确认一次。同名时手动选择。以后在原聊天直接交流，需要换聊天时先处理未决消息，再解绑整条连线。

## 日常使用

- **外观**　默认使用暖色深色主题。点击登录页右上角或控制台顶部的太阳、月亮图标切换明暗。浏览器会在本机记住选择。

- **收件**　新连线默认直达优先。成员卡显示「本轮已接入」才表示已有有效订阅。未接入时会走原聊天队列，实际送达以收件回执为准。[查看通知与重测方法](docs/native.md#如何安全重测)
- **审批**　讨论区默认自动放行。切到「逐条审批」后，委员互发的消息、回复和群发先交给组长。任务、回执和组长指令照常处理。切回自动时保留未决项。
- **数据**　团队可见内容保存在当前账户的 `%LOCALAPPDATA%\AgentCommittee`。可在连线旁的「更多」打开该线目录或单独导出。导出内容可能含定向讨论，请妥善保存。
- **升级**　同一账户的新旧入口共用已启动的服务。等收发完成，在原控制台「设置 → 服务」停服并备份，保留原登记位置。换目录前先查[登记与撤销](docs/native.md#登记范围与撤销)。关闭浏览器或启动器不会停止服务。

## 工程入口

[项目结构](dev/README.md) · [运行边界](docs/operations.md) · [设计大纲](docs/design/AGENT_TEAM_SPEC.md) · [实施计划](docs/design/roadmap.md) · [验证记录](dev/records/README.md) · [反馈与贡献](CONTRIBUTING.md) · [安全说明](SECURITY.md)

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)
