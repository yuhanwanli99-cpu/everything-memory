# qq-bridge 功能覆盖率基线

基准：本机 qq-bridge 0.2.2-final 源码的注册点盘点，38 个 QQ、2 个联网、1 个网关状态，共 41 项。目标是超过 90%：至少 **37 项**有新版实机证据。不复制上游源码，不把旧版实机证据、同名声明、离线假模型或计划排除项记成新版通过。除非用户另行确定业务验收口径，分母不变。

| 类别 | 固定基线项目 |
|---|---|
| 文字、状态、互动（8） | `qq_status`、`qq_send_group_message`、`qq_reply`、`qq_social_state`、`qq_send_private_message`、`qq_send_burst`、`qq_send_message`、`qq_send_poke` |
| 原生查询与状态改变（8） | `qq_list_groups`、`qq_get_group_members`、`qq_get_group_history`、`qq_get_unread_messages`、`qq_get_recent_messages`、`qq_mark_read`、`qq_get_my_recent_messages`、`qq_get_message_detail` |
| 业务与记忆（11） | `qq_get_active_members`、`qq_get_prompt`、`qq_set_wake_config`、`qq_wait_for_messages`、`qq_report_feedback`、`qq_memory_append`、`qq_memory_query`、`qq_memory_remove`、`qq_memory_clear`、`qq_slang_query`、`qq_slang_submit` |
| 原生媒体与图库（11） | `qq_get_message_images`、`qq_list_stickers`、`qq_get_sticker_image`、`qq_send_sticker`、`qq_collect_sticker`、`qq_send_voice`、`qq_list_voices`、`qq_get_self_image`、`qq_sticker_note`、`qq_set_sticker_remark`、`qq_get_forward_msg` |
| 联网与网关（3） | `web_search`、`web_fetch`、`snowluma_status`（独立新版不依赖该网关；不能当成已复刻） |

阶段 0.1.2：新版通过实机的基线业务 **0/41**；已经验证的是业务之外的技术底座（真实 Pi 核心、隔离的 Agent 会话、模拟提供方的离线请求），下一步是宿主身份与白名单接入，而不是一次注册所有工具。

近期实现与未接原生能力的逐项核对见 [0.2.0 总体验收](release-020-acceptance.md)。受控工具数与 QQBridge 原生功能验收数不能互相替代。
