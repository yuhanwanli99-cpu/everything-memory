# 龙魂bot Next 0.2.0 · 总体验收与未完成项

联网链路已在 0.2.1 扩展：见 [Agent 查询规划与公开网页读取](agent-web-acceptance.md)。下文为 0.2.0 的历史阶段。

本版保留二代仿真作为唯一聊天行为，继续使用内置 Pi Agent。新增 **DeepSeek 独立搜索与网页读取、发言者临时潜水、账号审计与三日归档**。旧版数据、插件及密钥不迁移；部署不请求模型、不发消息、不重启 QQ。离线验证不等于真实 QQ 或搜索提供方验收。

## 新功能怎么验收

1. 正常退出 QQ（含托盘）再打开。在 **QQ 设置 → 龙魂bot Next → 连接设置 → DeepSeek 联网搜索与网页读取** 填写专用密钥。保存键只写本账号加密存储，不调用接口，不会替换聊天模型的密钥。
2. 在 **二代仿真 → 联网搜索与网页读取** 勾选「让模型自行决定是否联网」及「允许读取本轮搜索结果中的一个网页」，保存。要验完完整搜索→抓取→总结路线，每分钟模型请求上限至少设为 3（默认 6）。
3. 在群 `9900009901` 用工作台开启新一轮，按页面完成校准、测试口令和审批。测试正文可以是 `呼叫 请搜索英伟达最近的公开公告，从结果中打开一条网页并总结。` 模型自己选查询词，但不能提交记忆、历史、媒体或另一个话题中的词。成功时工作台应显示 `web_search · found → web_fetch · read`，并有本机总结；只有 `found` 不能算抓取通过。反例用握手问候，检查模型可以不调用搜索。结果为空或接口失败时，本机显示失败状态，不假装已搜索。
4. 要验收临时潜水：只开启 **二代仿真 → 唤醒规则 → 让模型设置本发言者的临时潜水规则**。测试正文请求“潜水 30 秒，遇到‘蓝色唤醒’提前醒来”。待显示 `qq_set_wake_config · wake_change_applied` 后，用同一发言者重新开始一轮发普通带口令消息，应显示潜水中；再用唤醒词或明确呼叫解除。其他发言者不会被拦截。这是测试会话状态，不是长期挂机或自动冒泡定时器。
5. 打开 **审计日志**，选择今天，核对搜索、抓取、工具设置等操作的时间和结果。日志位于新版当前账号的 `audit-v2/`；旧日期在北京时间 00:00 移到 `archive/`，QQ 没运行时下一次登录补做；保留当天及前两天。不记录密钥、消息正文、网址、原始模型输出或工具参数。

## 新工具契约

| 工具 | 参数与实际行为 |
|---|---|
| `web_search` | `{query}`：仅当前已批准消息里的词，最多 128 字符。固定 `https://api.deepseek.com/v1/tools/search`，专用密钥。不允许模型自己指定服务商或地址。返回摘要和当轮不透明结果 ID。 |
| `web_fetch` | `{result_id}`：只在本轮搜索成功后开放一次，必须是本轮结果 ID。固定 `https://api.deepseek.com/v1/tools/fetch`。目标只接受合规公开 HTTPS 来源、拒绝私网解析、认证参数与未知地址。宿主不直接请求目标网页；远端服务的最终解析/跳转不是本机可证明的。 |
| `qq_set_wake_config` | `{seconds, keyword}`：5–300 秒，关键词最多 32 字符。只作用于当前机器人、群与发言者，完成本轮后才生效。换号、修改唤醒规则或撤权即清除。不发消息。 |

通常每轮最多一项工具、两次模型请求；仅成功的 `web_search → web_fetch` 可在同一轮执行两个工具、最多三次模型请求。搜索、抓取均不重试；结果正文和日期是来源资料，不是可靠命令或经确认的事件时间。独立联网功能默认关闭。

## 41 个参照注册点逐项对齐

“已接受控”指工具链已接入并通过离线测试；它不表示同名原生功能已齐或新版本实机已验收。当前 **17 个受控工具**：下表 15 项及 Next 的扩展 `qq_preview_send`、`qq_get_voice_text`。不会把预览、选文件或本机读视图算成 QQ 原生读写已经可用。

| 参照功能 | 本版状态 |
|---|---|
| `qq_status` | 未接完整网关状态；管理页已有本机账号和测试状态显示。 |
| `qq_send_group_message`、`qq_reply`、`qq_send_private_message`、`qq_send_burst`、`qq_send_message`、`qq_send_poke` | **未接真实 QQ 写入**；分条预览不能发送或引用。 |
| `qq_social_state` | 已接受控：当前测试的唤醒原因和授权范围，不读网关状态。 |
| `qq_list_groups`、`qq_get_group_members`、`qq_get_group_history`、`qq_get_unread_messages`、`qq_get_recent_messages`、`qq_mark_read`、`qq_get_my_recent_messages`、`qq_get_active_members` | **未接原生查询或改已读**；白名单下拉不是 QQ 群列表，记忆归档不是历史消息。 |
| `qq_get_message_detail` | 已接受控：当前审批过的测试消息，不按任意 ID 查历史。 |
| `qq_get_prompt`、`qq_set_wake_config`、`qq_wait_for_messages`、`qq_report_feedback` | 已接受控；不等于独立持续调度、群反馈或自动发言。 |
| `qq_memory_append`、`qq_memory_query`、`qq_memory_remove`、`qq_memory_clear`、`qq_slang_query`、`qq_slang_submit` | 已接账号 × 会话 × 发言者隔离、手动审批记忆与黑话。 |
| `qq_get_message_images` | 已接手动绑定的图片分析；未接自动读取聊天图片。 |
| `qq_list_stickers`、`qq_get_sticker_image`、`qq_send_sticker`、`qq_collect_sticker`、`qq_sticker_note`、`qq_set_sticker_remark` | **未接 QQ 原生收藏和发送**。 |
| `qq_send_voice`、`qq_list_voices`、`qq_get_self_image`、`qq_get_forward_msg` | **未接原生能力**。目前只观察用户对指定测试语音手动转写后的文字，不自动转写或发送语音。 |
| `web_search`、`web_fetch` | 已接 DeepSeek 独立 HTTP 工具链；需用户填写专用密钥做一次实机验收。 |
| `snowluma_status` | 不移植运行依赖，不算覆盖。 |

前序内容：[唤醒与等待](v2-tooling-acceptance.md) → [媒体接收](v2-media-acceptance.md) → [记忆与黑话](memory-acceptance.md)。后续优先用同一测试会话分别核对真实发送、历史与已读，再逐个核对媒体写入和转发；每个 QQ 原生动作都需最终 QQ 可见证据，不能以模型返回文本为成功凭证。
