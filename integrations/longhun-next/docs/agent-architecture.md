# Agent-only 聊天链路

参考本机 qq-bridge 的 `bridge.js` 中的会话路由和 DSH `session.prompt` 调用方式，不复用 DSH 协议、鉴权、文本配置或运行时。源码已接入独立的 Pi Agent Core 1.8.0（MIT）；QQ 宿主目前只接登录边界和本机配置，不接群聊。核心的来源、许可证与 SHA-256 见 `vendor/pi/`。早先单独做过 QQ 容器兼容性检测，但它不是新版插件的验收证据。

```text
QQ 宿主入站 → 账号/会话白名单 → Agent 会话路由 → session.prompt
                                                        ↓
                                  宿主核对授权和输出 ← Agent 结果
```

- 每个 Agent 会话按「机器人账号 × 会话类型 × 会话 ID × 发言者」分开。宿主负责账号和会话授权，不从聊天文本或 Agent 结果接收路由。
- Agent 端口：`agent.openSession(scope, {signal})` 返回会话；路由只调用 `session.prompt({eventId, text}, {signal})`。`src/pi-agent.js` 每个会话用一份真实 Pi Agent，并将受控的文本 transcript 交给显式注入的传输函数。只接受文字结果，不开放 QQ、文件、联网或发送工具。
- `src/openai-text-transport.js` 提供仅 HTTPS 的 OpenAI-compatible 文字传输，由未来宿主使用**当前账号**管理员设置的 endpoint 和密钥读取器构建，不自动发现、不读取环境变量、不降级到其他客户端。只发模型名、文字、输出参数，不发账号或消息路由。单事件最多一次请求，有总超时，无重试。Pi 内部数值占位不是实际 Token 用量。
- 目前仅保留最多四个前序对话对作为离线小闭环的临时上限；**正式的 Token 预算、压缩和长期记忆尚未实现**，不迁移旧配置，也不把这四对固化为正式产品的记忆策略。失败回滚临时历史。
- 同一会话最多一个执行中的事件；重复事件拒绝，不自动重试。切号（含重新登录同一账号）和停止清空临时会话、取消在途工作并丢弃迟到结果。去重是本次运行的有界内存保护，不是跨重启的持久凭证。无真实客户端或外部服务故障时，不降级为直连模型。
- 本机连通试验用当前账号连接配置构造独立 Agent，会话只收到固定文本，未授权不启动；其回复只比较固定回执，不转 QQ。
- `node --test test/agent-sessions.test.js test/pi-agent.test.js test/connection.test.js` 包含路由、账号绑定和真实 Pi 核心配合模拟 HTTPS 请求的合成验收。尚无本插件真实模型请求或群回显验收。
