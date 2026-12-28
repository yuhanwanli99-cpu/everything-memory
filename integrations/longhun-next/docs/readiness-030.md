# 龙魂bot Next 0.3.0｜QQBridge 差距、部署与验收

2026-12-13（北京时间） · 本机 Windows / LiteLoaderQQNT · **已更新磁盘副本，待用户正常重开 QQ。不是生产放行。**

## 结论

保留 QQ 内部宿主、Pi Agent 1.8.0 和强制接收范围，重做忙时调度与自动记忆接点。没有证据表明换一个模型内核能补齐 QQ 原生接口或解决主要性能问题。本版不需要运行 DSH、SnowLuma 或 OneBot；模型只走 Pi。没有迁移/改写用户配置，没有重启 QQ、打开自动发送或请求真实模型。

- [41 项对照](feature-status.md) · [注册位置、参考文件 SHA-256、30 个二代开关、模式清单](qqbridge-comparison-030.json)。重新静态核对本机 QQBridge `0.2.2-final`，三处 MCP 入口 38 + 2 + 1，41 个唯一注册点，与固定基线无缺项、无新增、无重名。只是**清点完整**，不是功能全过。
- **23 项受控、4 项本地替代、13 项未接、1 项不引入**。其中 `qq_get_my_recent_messages` 新增已确认自动回复视图，由本地替代变为受控；`qq_list_voices` 由未接变为按轮授权的本地素材清单。两者仍要实测。按项目严格证据口径，本版完整验收 0/41；达到 90% 需至少 37 项，不能把部分实现相加当达标率。
- 当前只向固定测试群 `9900009901` 自动答复真实 @ 本号的文字（含单独 @）。要手动开启、两分钟内校准，并保持设置和群聊窗口；不是无人值守。无三条/十分钟总上限。人工待审模式另有十分钟，不能自动发群。停止不会撤回已提交内容，未确认不重发。

## 对齐到哪一层

| 参考行为及源码位置（qq-bridge-main） | 0.3.0 路径与边界 |
|---|---|
| `src/bridge.js:10916,11090,11169,11495,11631` 唤醒、会话快照、合并、主动机会 | `src/auto-runtime.js`、`auto-reply.js`、`social-v2.js`：可选内存队列，最多 8 条等待、每人 2 条，90 秒过期；同人冷却不挡其他人，账号的请求预算仍生效。合并续句仅在模型调用等待工具时生效，最多等 1–20 秒（按设置），只消费同人下条真实 @，不触发第二次答复。不能主动冒泡、跨群监听或后台常驻。 |
| `src/mcp-snowluma-safe.js`、`src/bridge.js:6945–6954` 群历史与机器人发言 | `src/memory-store.js`、`settings-host.js`、`v2-tooling.js`：自动库独立于人工草稿。按账号、群、发言者隔离，只查可用的最近已确认普通文字、自己的回答及计数，最多 8 组并有结果长度限制。不是客户端历史或原生已读。人工库才允许按需跨群授权事实。 |
| `src/bridge.js:2182–2479` 黑话与记忆 | 复用本地 SQLite、权重压缩、事实和黑话的人工审批。`auto-memory-v1.sqlite` 只在开启记忆后使用，归档与候选在 QQ 回调 0 + 本号匹配回显后提交；接收列表或时钟偏差回显还要有匹配上行。无确认不记新对话；不存网页工具结果、续句或媒体。SQLite 受本机文件访问权限保护，聊天归档非密钥加密库。没有全群后台学习。 |
| `src/bridge.js:1561,1824,2018,2115,2136,8336,8972` 原生媒体 | `src/workbench-media.js`、`settings.js`：人工按轮挑选 WAV 文件，读取标准 44 字节文件头，模型调用才提供文件名、时长、大小、格式和限制；不传原始音频，不提供路径，不支持播放或发送。不自动扫描。已有人工选图、手动 QQ 转写，不能当自动取图/自动语音。 |
| `src/mcp-web-search-safe.js` 网页检索 | `src/v2-search.js`、`v2-public-web.js`、`web-reply.js`：保留可选 SearXNG、固定 RSS 和公开 HTTPS；未配置通用服务时不能宣称覆盖全网。不使用 DeepSeek 官方搜索 Key。 |
| `public/console.html:3274,3354` 配置面板、统计 | `src/settings.js` 显示宿主版本、授权开关数、排队、用量、最近耗时和独立记忆库。`src/openai-text-transport.js` 只统计上游报告的 tokens，缺失显示未上报，部分上报标分母；不是账单，也不是持久的跨天账本。`src/audit-trail.js` 原 256 KiB 写满会停止记录，改按账号/进程/日轮转，最多 128 段；按北京时间午夜归档、保留今天及前两天。 |

**权限**：新装时均未授权。自动模式始终只取已保存开关与本次授权的交集；三个新增选项每次默认关闭。已保存全部工具的情况下：基础最多 3 个联网工具；辅助工具加 4 项状态、提示、详情、反馈；排队与辅助同时开再加 1 项等待；独立记忆与辅助同时开最多再加 9 项事实、黑话与历史，共 17 项。读链接须本条带链接，抓取须本轮有搜索结果。人工模式 25 个是不同输入下的声明并集，含 3 个 Next 扩展，不是一次给模型 25 个工具。工具本身不能指定 QQ 发往哪个群。切号、暂停、撤权、窗口退出和模型/发送异常会停止并清空临时队列。

## 一轮实机验收（仅由操作者启动）

1. 正常退出 QQ（含托盘）后重开一次，确认设置 → 龙魂bot Next → 工作台显示 **宿主 0.3.0**。核对 UID、模型、测试群和另一个测试号，不要让旧插件同时自动应答。模型自检是独立请求，可能计费，不会启动发群，也不读取聊天记忆。
2. 按需启用并保存「记忆与黑话」本机记忆；在「二代仿真」保存所需的历史、记忆、等待与辅助开关。有非敏感测试用例后，在工作台「本次运行选项」勾排队、独立记忆、辅助工具。打开群，确认开启，本人发本轮校准口令一次。以界面“等待真实 @”为准。
3. 测试号 A 真实 @ 并发「本轮的代号是蓝风筝，请简短确认」。第一条还在处理时，A 再真实 @「刚才的代号是什么？」。看是否依次处理，接收端不重复；用测试号 B 问同样问题，模型输入不应使用 A 的历史。可另测「我分两条说，请用等待工具等我的下一条」再真实 @ 补充；只有日志出现 `qq_wait_for_messages / message_arrived` 才算合并。模型没调用不算通过。测试只用无敏感内容的假代号，群中每位成员都能看到机器人回复。
4. 至少核对第 4 条和校准后第 11 分钟仍能应答；可测一次公开新闻检索。让 A 提出「把我喜欢浅绿色作为候选」并检查当前自动库。**等回显完成后手动点停止并清空**，再去「记忆与黑话 → 自动回复」检查候选并决定是否批准/删除。审批和配置变更会停止当前会话。人工库和另一个账号不能读到此条。缺少另一个测试号时，隔离验收保持待验证。
5. 可选、独立的人工测试：启动人工待审，收到“请调用语音清单工具列出时长和文件名”后，在「本轮语音库」选 [一秒静音.wav](fixtures/一秒静音.wav)，确认提交。预期 `qq_list_voices / listed`、1000 ms、16044 字节、不发送。限制：1–12 个标准 PCM16 WAV，单个 ≤8 MiB、≤120 秒，文件名勿含隐私。本轮不读写记忆。

## 复测与证据

- 本轮 Node 24.24.0、26.14.0 各 **191/191** 离线测试通过。57 个 JS/MJS/CJS 源码、测试及脚本语法检查通过。模拟 QQ 和合成 HTTP 响应不是实机验收。自检特别覆盖取消、过期、重复消息、同发言者续句、凭据不进请求正文、未确认不归档、切号与跨库拒绝、未批准不读取文件、日志满段和旧版升级。
- 本机 Node 26 合成配置、热缓存、120 次 `autoRevision`：旧版中位数 **6.454 ms**、p95 7.284 ms；新版 **2.332 ms**、p95 2.626 ms。主要换用系统原生路径规范化，保留文件及路径校验。仅代表配置校验，不推算聊天全程加速或并发容量。
- 旧运行证据 `2026-12-13-example-account-digest.jsonl`，SHA-256 `ea1f28bd8cece089b9028eae528157559cf19e90fb61de8074fff93ecfac821a`。三轮 `found_public_rss → final_plain → wire_matched → 本号回显 + result_zero → callback_and_echo`，确认时间 03:59:04、03:59:50、04:00:47，末尾 `autoStopped / limit`。这是旧版行为，缺本版标记、缺接收方证明；新检查器返回 `versionMatched:false`、`wireConfirmed:3`、`localChainVerified:false`。没有据此升级验收状态。

```powershell
Set-Location -LiteralPath 'C:/Program Files/Tencent/longhun-next'
node --test --test-reporter=spec
node scripts/benchmark-profile.mjs
node scripts/verify-coverage.mjs
node scripts/compare-qqbridge.mjs 'C:/Example/Desktop/qq-bridge-main'
node scripts/release-check.mjs '--installed=C:/Example/Documents/LiteloaderQQNT/plugins/longhun-next'
node scripts/release-check.mjs --production  # 当前预期返回 1，不能放行
python scripts/package-release.py           # 仅打本机候选包，先跑离线测试
```

真实会话结束后，对 `data/longhun_next/uid-profiles/<当前账号哈希>/audit-v2/` 中同一进程、同一次测试的日志，按时间和分段顺序传入 `node scripts/verify-auto-run.mjs '<日志绝对路径>'`（多段逐个追加路径）。只检查最后一次会话是否有本版标记、校准、逐次领取、匹配上行、回调、回显、停止及已知异常；不输出聊天内容或标识。`localChainVerified` 只是本机必要条件，不能代替收件号可见性、内容核对、并发、时长或隔离测试。日志非密码学签名，缺失时不可补造。

## 安装、撤回和放行

- 本机安装：`C:/Example/Documents/LiteloaderQQNT/plugins/longhun-next`。安装前与 0.2.12 备份比对 34 项；0.3.0 安装后 35 项与源码和离线包逐项 SHA-256 相符，不含账号、数据或日志。旧版 `gpt_reply` 清单不变。无需再次解压安装。
- 构建摘要 `e4de5e434396d16d5ad06d137599870620e27ffa1b4e68a9afc08bfcaecfc11b`。本机候选 ZIP 摘要 `4d92d78c05e6b1f15e35be7178ae403d63bf94daab45989514a1e4c1de924bce`。清单与工具参数见 `dist/longhun-next-0.3.0-local-rc.json`。
- 回退：先完全退出 QQ，再将现有 `plugins/longhun-next` 移到 `plugins` 外保留；将 `C:/Example/Documents/LiteloaderQQNT/longhun-next-0.2.12-backup-Z3N96Z/longhun-next` 复制回 `plugins/longhun-next`，核对 manifest 0.2.12 再启动。不覆盖 `data`，新自动库留存但旧版不会读它。
- 仍缺 13 个对照项：引用、私聊、戳一戳、成员、群历史、合并转发、收藏表情列表、取图、发送、收藏、本地备注、官方备注、语音发送。另有 4 项只有本地替代：状态、群列表、分条、通用发送。SnowLuma 状态不引入。建议先做收件端和长时稳定性，再验证只读消息与媒体来源，再按目标和回执分别启用写操作；最后再放开会话范围、完善主动唤醒和监控。
- `--production` 目前拒绝。除至少 37 项完整证据外，`docs/acceptance/0.3.0/` 下 `operator-and-recipient`、`continuous-operation`、`asset-rights` 三项需技术负责人复核，每项有同名 `.md` 实证报告和 `.json` 记录（`gate`、`version`、`buildDigest`、`verdict`、`reviewer`、`evidenceSha256`）。检查器只核对文件绑定，不替人评审。随包小鲸鱼卡和形象沿用上游 `vendor/qq-bridge/LICENSE`（PolyForm Noncommercial 1.0.0），Pi 许可证为 MIT。公开分发前核对素材来源与许可；商用前需替换或另获授权。
