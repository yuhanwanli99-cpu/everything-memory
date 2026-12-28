# QQ 原生能力边界与发送交接证据

本页记录新版与旧工作副本证据的分界。这里只读取了本机既有的脱敏报告和源代码；未启动、操控、重启 QQ，未发送消息，未查看用户的聊天历史、媒体或凭据。以下旧版证据不算新版验收。

## 0.2.7 独立自动试运行

[仅群 9900009901 的新路径](auto-reply-027.md)与下方的人工交接不同。新路径已接入普通文字受控发送，未以历史或模拟结果登记 QQ 实机通过。

## 新版人工交接

- **复制草稿不是发送**。宿主从当前登录、授权群和同一工作台取已完成草稿，生成与当前草稿令牌、群及确切文本绑定的复制预览。用户独立确认后只调用 Electron 的普通系统剪贴板接口写入纯文本；不读取剪贴板，不自动粘贴，不按回车，不调用 QQ 原生发送。结果固定包含 `sent: false`、`nativeSend: false`。
- 多条预览按顺序以换行拼接成**一段剪贴板文本**。原预览里用于展示的时间间隔不是发送调度。若要在 QQ 中逐条发出，不能把“复制多条”记成已实现原生分条。
- **独立回显确认**：只有在同一校准 QQ 窗口被动观察到当前账号和目标群的 own-send 回显、消息 ID 新鲜，且短期内全文相同，才标记回显命中。仅允许 CRLF 与 LF 等价，不做片段或相似匹配。分条剪贴板只有作为一条多行消息完整回显才命中；不自动证明原生分条、引用或最终群成员收到。回显只说明 QQ 观察到本号发出同文，不能单靠回显证明鼠标是谁点的。

离线验证（不访问 QQ 或系统剪贴板）：

```powershell
node --test --test-reporter=spec test/delivery-handoff.test.js test/manual-send-verifier.test.js
```

## 旧证据能说明什么

参考目录：`C:/Program Files/Tencent/qq-ai-control-build`。本文中的状态名来自相应报告已有字段；未把候选事件名、接口名称或只读采样当作可执行授权。

| 能力 | 查到的证据 | 新版能使用的边界 / 仍缺证据 |
|---|---|---|
| 旧版文字 ACK | `test-results/context-aware-deployment.json` 中 `LegacyHostAcknowledgementLiveVerified=true`，但 `NewPublisherQQVerified=false`、`QQModelLiveVerified=false` | 新版可保留同窗口、同群的被动纯文字验证；独立 clipboard 的成功不等于 QQ 原生写入。发送、私聊、@、引用、戳、分条需分别验收目标、授权、调用与 QQ 可见的最终结果。 |
| 语音接收与原生转文字 | `test-results/preview-vision-deployment.json`：`VoiceCaptureLiveVerified=true`、`QQNativeVoiceTextLiveVerified=true`；`QQAutomaticConversionLiveVerified=false`、`QQAutomaticConversionEnabled=false`、`ModelVoiceReplyLiveVerified=false` | 可用已绑定群和消息的被动转写结果；当前受控链明确需要用户手动触发，不等于自动转写、录音识别或真语音发送。 |
| 普通聊天图片 | 同一报告：`CacheCheckLiveVerified=true`，但 `IncomingNativeImageFileProven=false`、`FreshIncomingLiveVerified=false`、`CacheUploadsEnabled=false`、`AutoImageRecognitionEnabled=false` | 只验证缓存检查，不证明当前图片事件与实际文件或可授权 URL 的对应关系。新版现有手动选图不能当作原生消息取图；未知字段不猜路径、不读取整个缓存。 |
| QQ 原生表情收藏与发送、官方备注 | 同一报告：`QQCanonicalFavoriteMappingVerified=false`、`FavoriteMappingObservationLiveVerified=false`、`ProgrammaticStickerActionsEnabled=false`。`README-batch-round1.md` 把旧功能限定为被动样本与人工核对，并确认不能把回调 `0` 当成资产流向被证实。 | 不能装成新版已可收藏、发图、改 QQ 备注或枚举收藏。真实资产归属、原生收藏作用域、写入与查询回读需分开证明。 |
| 群历史、未读、已读、成员、合并转发 | `README-migration-stage1.md` 的迁移表明确标为尚未接入；`reference-gap-review.md` 分列无副作用查询、标已读、合并转发的授权与验收条件。 | 新版的工作台记录与本地游标不是 QQ 历史和 QQ 已读。需要有明确授权范围的真实查询、消掉未读的复核、成员/合并转发原始数据源等证据，不能以同名工具充数。 |
| 主动冒泡和真语音发送 | 最近 `preview-vision-deployment.json` 标出 `ProactiveTimerEnabled=false` 和 `BurstSendingEnabled=false`；`README-qq-bridge-port.md` 说明 QQBridge 的语音发送依赖网关编码和实际发送回读。 | 不直接搬网关、伪造握手或报告已发。需要在新版各自验收被允许的触发范围、短期租约、取消和回读。 |

### 实机验收门槛

1. 指定授权测试账号和目标；准备一个新鲜、未曾发过、不含隐私的文本。先验证错误账号、错误群、改稿、超时、尚未确认时没有复制/回显成功。
2. 在新版确认复制。在 QQ 界面核对目标，操作人员自主决定是否粘贴及发送。没有实际回显时结果应保持待核或过期，不把失败自动重试。再查看是否观察到相同全文的一条 own-send 回显。
3. 每一项真实 QQ 能力以对应 GUI 结果、独立受控回执或双方可见的实际状态分别核对。只有先通过原生交付，才能进一步验收模型控制路径，不把这里的手动交接算成原生消息发送工具。
