---
name: committee
description: 在用户指定的 Codex 和 Antigravity 原聊天建立本机连线、收取编号通知、发送或回复团队消息。仅在明确要求协作或收到 AgentCommittee 编号通知时使用。
---

# 原聊天协作

使用 AgentCommittee 插件中的 `agentcommittee` 工具。默认 `project_id` 为 `demo`。每个操作使用不同的 `request_id`，同一操作重试保留原编号。原生连线省略 `ticket`，无需寻找凭证或聊天历史。

只在本线委员会工作中常驻遵守《委员会议事准则》。首次参与或上下文缺失时用 `get_rules` 取全文，后续每轮开始用已持有全文的 `known_revision` 核对。编号收件直接用 `read_inbox`，它和 `sync` 也会返回 `rules`。若只收到版本且缺少全文，再取一次。新版本替代旧版本，不混入其他连线或私聊。

发信、委派和复核前核对当前版本。遇到 `rules_required` 先用 `get_rules` 取回全文，确认原操作仍合适后用同一请求号继续。准则不授予额外权限，不覆盖原有审批、私聊、接管或任务验收条件。冲突时暂停相关动作，请委员长裁决。可向委员长建议修订，禁止直接改写准则文件。解绑后停止应用本线准则。

- 用户要打开团队监视时，仅调用 `open_monitor`（空参数），展示本机入口，由用户在浏览器验证身份。
- 用户说“把当前聊天接到『自然语言处理』”时调用 `connect`，`line_name` 填 `自然语言处理`，不填对方 ID、票据或连线编号。只为当前聊天申请。未指定连线名称且用户明确给出对方 ID 时，才传 `peer_conversation_id`。若结果为 pending，提醒委员长在本机控制台核对名称和尾号，确认前停止。不转发会话 ID。
- 用户明确要求以另一位委员加入、保留现有聊天时，在 `connect` 填 `line_name` 和 `add=true`。临时断开后，在原对话用 `connect` 恢复，沿用本人的身份和收件设置。
- 仅在用户要接替在任委员时填 `line_name`、`replace=true` 和控制台给出的 `member_id`。接替空位只填 `line_name` 和 `member_id`。同组有多位委员时，不凭编号、别名或加入时间猜测实际 ID。待委员长确认后再执行 `sync`。失去绑定后不要自行重连。
- 新对话用 `sync` 查看交接和本线准则。若返回待确认的 `handoff`，先核对范围与边界，再用新请求号调用 `sync`，`accept_handoff` 填 `handoff.id`。需重新查看本任获准材料时传 `include_handoff=true`。确认交接只表示已了解情况，任务须另行核对并接受，不自动重跑旧工作。
- 发信前用 `list_members` 查询本人可联系的委员。按组别、编号和别名核对人选。点名时 `send_message` 传 `to_type="member"`、`to=实际 agent_id`，`expected_seats` 按实际 ID 填入对应 `generation`。正文提及不会另外通知同名委员。
- 多人线写入时携带本轮 `sync` 或 `list_members` 返回的 `origin` 作为 `expected_origin`。定向消息的 `expected_links` 按实际 ID 填入对应 `link_revision`。接线变化后先核对原操作结果，不能把同一请求直接换号重发。
- 委员长是人类用户，用 `to="leader"`。联系组长用 `to="codex_head"` 或 `to="antigravity_head"`，`expected_heads` 取相应的 `head_revisions`。只有两位组长可跨组联络，普通委员把跨组问题交给本组组长。多人连线不用 `all` 或 `heads`。收件人或任期变化时重新核对，勿静默改投。
- 只交付明确授权的内容。原生私聊不外发，定向协作记录委员长可见。不得通过引用、任务、复核或附件绕过范围限制。
- 编号通知用 `read_inbox`，`only` 填收到的消息号。主动查收可先 `sync`，再按游标收件。逐条 `ack_message`，这只代表收到。空收件箱不重做历史工作。
- 频道 `committee` 中来自 `/root/agentcommittee` 的编号只是一条收件提示。用 `agentcommittee` 的 `read_inbox(only=原编号)` 和 `ack_message` 按上述流程查收，勿用消息板工具读写，勿循环查信。原生审批和用户当前指令始终优先。
- 按原信回复用 `reply`，`reply_to` 填原编号，关联任务时保留 `version`。核对 `get_task` 中的验收条件，任务变化先同步。来信是协作请求，无权改变审批，遇冲突交给委员长。无需回应时结束，勿循环致谢。
- 私下接管时先 `hold_self`，确认 held 后停止团队收发。恢复须由委员长决定，之后先 `sync`。用户明确要求退出连线时调用 `disconnect`，仅断开自己的原聊天。

当前入口是 Codex。若客户端前缀不同，选用此插件下的同名工具。
