# 0.2.10 · 网页摘要收尾与实机复验

## 0.2.9 观察到的现象

2026-12-13 北京时间，当前账号 `audit-v2/example.jsonl` 后续有两次真实群聊新闻查询。第一轮 03:10:26–03:10:40，第二轮 03:11:23–03:11:39。两次均为 `web_query_plan / ok` → `web_search / found_public_rss` → `web_fetch / read_public_https` → `autoModel / ok / text` → `autoDecision / failed / V2_DECISION_INVALID`。两轮均未领取发送任务。前一条普通文字发送成功属于另外一轮，不能计入联网回答。

旧解析器只接受结构精确且不超过配置上限的 JSON 决策。旧日志不含模型原文，不能据此区分纯文本、代码围栏、长度、字段或其他不合规情形。小鲸鱼原卡的闲聊规则有“不要总结”，与新闻场景存在潜在冲突，不认定它是唯一原因。

## 本版变化

- 调整的是小鲸鱼在提示词中的投影，不是原卡和用户配置。自动回复 / 固定自检在成功读取公开 HTTPS 网页后，仅在该工具对应的无工具最终续答阶段，把摘要格式要求放到系统提示末尾。工具返回仍是资料，不提升为系统指令。
- 仅受控的本轮真实 @ 或固定自检能使用摘要兼容分支。普通群聊、人工待审、只有搜索结果、读取失败和不匹配的工具回执均不使用。支持严格的单条 `reply`、完整 JSON 代码块和一段简短中文摘要。超长时先检查全文，再尝试仅保留完整短句；没有完整短句就不发。保留原发送安全检查和长度限制，不追加模型请求、不重放旧消息。
- 解析成功时 `autoModel` / `probeModel` 的枚举为 `web_final_json`、`web_final_fenced` 或 `web_final_plain`；按需另记 `web_final_shortened`、`web_final_single_line`。解析失败时通过 `WEB_REPLY_FORMAT/FIELDS/ACTION/EMPTY/LENGTH/UNSAFE` 类别区分原因。日志不写回复或网页原文。

## 复验

1. 从托盘完整退出并重开 QQ。若准备实测，先打开指定群，进入工作台，开启该群试运行并发送新校准口令。看到「等待真实 @」后，让另一号真实 @ 机器人并问「今天最新的 AI 新闻都有什么？」即可。旧口令不可复用。若先做可选的「模型自检（不发群）」，注意两种模式共用一分钟的模型请求预算。
2. 群内验收应看到 `web_search`、`web_fetch`、`autoModel / web_final_*`、`autoDecision / ok / reply`，再核对一次实际提交、匹配回显与回调、`autoReply / ok / callback_and_echo` 并检查群内可见的摘要。固定新闻 RSS 不等于全网；需独立评估新闻日期和内容准确性。
3. 离线命令：`node --test --test-reporter=spec`。合成用例覆盖小鲸鱼、搜索改写、RSS、网页、模型答复、自动模式与自检，不代表本版真实群发送已通过。
