# JX Alert System

亚马逊广告监控：**SparkX MCP** 是唯一数据源（默认只读）；**DeepSeek** 像 WorkBuddy、Claude 等 Agent 一样直接调用 SparkX MCP，按 SparkX 官方 Skills 查询、分析并撰写通知，也在飞书里自由聊天；所有者打开「广告写入」后，负责人可以在飞书里确认修改广告；**飞书自建应用**负责发送；所有者在 **管理台** 配置一切。

| 通知 | 时间（北京） | 接收人 | 内容 |
|---|---|---|---|
| 广告日报 | 每天 08:30 | 通知群（@ 须知点名店铺的运营）+ 总负责人（私聊，可多位） | 美西最近完整日：全公司总销售额与广告销售额、总订单与广告订单、总销量与广告销量、广告花费、ACOS、TACOS、CVR、PPC 等核心指标与环比；有花费店铺明细（广告花费、ACOS、TACOS、CPC、ROAS、CVR 紧跟店铺名，同样区分广告与总数，运营在最后一列）；前一日有花费、当日停投的店铺；须知 |
| 广告异常复盘 | 每天 08:30（可选仅周一） | 广告负责人私聊看全量。所有已映射、负责授权监控店铺的运营可收本人私聊，通知群可收简短提醒 | 美西当日从零点起的可用小时数据，对比前 7 日同一时段。卡片和 Excel 标明实际截止时间。点运营姓名展开活动表格、判断依据和建议。长卡片按顺序续页 |
| 实时监控 | 每小时（发送时段内） | 通知群（@ 对应运营）+ 广告负责人（私聊，可多位）；可选私聊运营 | 美西当日截至目前：高花费无转化、高花费低转化、低花费无转化、低花费高转化；同一活动同类提醒每天一次 |
| 飞书机器人 | 随时 | 群内 @机器人 或私聊 | 收到问题先在消息上点「OK」表示正在回答；自由聊天，需要数据时 DeepSeek 调用 SparkX 只读工具查询，记住同一段对话最近 6 轮；「广告写入」开启后，负责人回复「确认执行」才修改广告 |

通知与接收方式可在管理台独立开关。复盘明细和 Excel 仅私聊发送，未映射店铺保留在全量复盘。通知的 Excel 保存在服务器 `data/reports/`，管理台可下载。预览可测试发送到选定的接收位置，复盘群测试仅发简短提醒。测试不重新调用 DeepSeek，也不计入定时发送。默认模型为 `deepseek-flash`。

管理台分别显示报告生成和飞书送达结果。卡片超出发送限制或飞书明确拒绝卡片格式时，系统会在原发送时段内向同一收件人发一份文本版。飞书返回结果不明时，发送记录会提示人工核对。

### 怎样核对早上的复盘

北京时间 08:30 换算为店铺的美西时间后，系统从当地零点开始，逐小时核对统计日和前七天的汇总记录。八天都有记录的连续时段才参与比较。比如冬季美西 16:30，如果八天都已返回 00 至 15 点的小时记录，卡片显示「美西 16:00 前」。若有一天缺了 14 点，比较就截至 14:00 前；有记录且曝光为零的小时仍算有数据。

在管理台「通知与报告」和复盘 Excel 中可查看小时数据实际核验的北京时间。重试仍按原定 08:30 限定统计时段，订单和销售额则取查询时接口已返回的归因值。之后重新预览可能读到回补值。某个店铺或活动的异常仍需它自己的广告明细支持。

## DeepSeek 如何使用 SparkX

- 工具：三条通知、预览和测试发送只拿到 SparkX 标记为只读（`readOnlyHint`）且在白名单内的工具（`get_user_authorized_context`、`get_ads_perf`、`get_entity_metadata`、`get_operation_log` 等），工具名称、说明和参数结构与 SparkX 原样一致。
- 写入（所有者要求，2026-11-26）：管理台「广告写入」默认关闭。打开后，只有总负责人和广告负责人在飞书里提出修改时，DeepSeek 才拿到白名单内的写入工具（`batch_update_ads`、`create_*` 等）和全部写入 Skill：先列出修改计划（这一轮写入调用全部被拦截），同一位负责人 30 分钟内回复「确认执行」后才执行；每次写入调用都记入管理台「写入记录」。SparkX 的 Skill 平台工具永远不提供。
- 结果：SparkX 的返回原样交给 DeepSeek（含 `meta.hint`）；只有超过 15 万字符的结果会被截断并提示缩小查询。
- 管理台「SparkX 连接」展示官方 Skills 的版本、所需工具、权限及参考资料数量。打开页面会自动检查，调度服务启动时和每小时也会检查一次。发现新提交后，系统从该提交解析整个目录并安装兼容项。上游暂时无法访问时继续使用上次安装的版本。
- 「立即同步」可立即检查官方更新。页面可查看最近一次更新涉及的条目及暂不支持的原因。可选只读 Skill 的开关随更新保留。写入 Skill 由「广告写入」开关及当前 Token 的工具权限控制。
- 优先级：SparkX 返回的数据和官方 Skill 的方法第一，JX 的任务说明和输出格式第二，冲突时以 SparkX 为准；每句话都要有信息量：不写暂定值、币种、数据仍在累计、店铺数之类的提醒和概述（所有者要求，2026-11-26）。
- 任务：每条通知的「任务说明」可在管理台修改；统计日期、店铺范围和输出格式由系统附加。实时监控返回结构化结果，系统核对每个活动 ID 确实出现在 SparkX 结果中、并符合阈值，再按「每个活动每类每天一次」去重。

## 目录

```
src/jx_alert/
  ai/           agent（DeepSeek ↔ SparkX MCP 工具循环）、deepseek（Chat Completions，支持深度思考）、deepseek_config
  sparkx/       client（MCP 会话、只读与写入工具白名单、店铺列表）、skills（官方 Skills 安装与读取）、write_mode（「广告写入」开关）、
                stores（店铺目录）、credentials
  reports/      tasks（每条通知的任务与校验）、lanes（排队与发送前核对）、cards（Markdown → 飞书卡片）、settings、recipients、
                coverage / figures（日报缺数据名单与环比核对）、workbook / xlsx（Excel 副本）、archive（Excel 存档）
  notifications/ feishu_app、outbox、worker、routing、cards
  bot_service.py / bot_agent.py / feishu_bot.py   飞书机器人
  admin_console.py / admin_feishu.py / admin_ui/    管理台
  scheduler.py / api.py / config.py / storage/
```

详见：[通知内容与规则](docs/NOTIFICATIONS.md) · [管理台](docs/CONSOLE.md) · [飞书机器人](docs/FEISHU_BOT.md) · [部署、迁移与回滚](docs/DEPLOY.md)。

## 本地部署

可以在没有公网 IP 的电脑或内网服务器上运行。飞书通过出站长连接接收消息，管理台通过本机 HTTPS 访问。在新目录初始化后，默认只启动预览所需的服务。详见[本地部署与切换步骤](docs/LOCAL.md)。

## 本地测试

```sh
pip install -e ".[dev,bot]"
ruff check . && pytest -q
node --test tests/ui/*.test.cjs
npm install --no-save jsdom@24 && node tests/ui/console.smoke.cjs
```

测试全部使用合成数据和模拟的 SparkX / DeepSeek / 飞书，不访问真实服务。

## 分支

仓库只保留 `main` 一个分支：每次更新测试通过后提交到 `main` 并推送，服务器只部署 `main` 上已核对的提交（见 [部署](docs/DEPLOY.md)）。
