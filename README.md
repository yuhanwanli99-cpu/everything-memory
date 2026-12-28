# Everything Memory 0.4

[AGPL-3.0-or-later](./LICENSE) · [第三方许可](#许可证)

一个面向单人的中文记忆与证据检索系统。网页、QQ 私聊和 MCP 客户端可共享长期记忆。记录支持原话回查、版本更正和反馈。群友摘录、群聊归纳与个人笔记分开管理。

## 从源码试用

先安装 uv。在仓库根目录运行以下命令即可打开本机演示库，使用合成样例和关键词检索。启动命令关闭聊天和向量模型，无需 QQ、云端密钥或服务器。

```powershell
uv sync --frozen --python 3.12
uv run --frozen python run.py --no-chat --no-vector --open
```

打开 [演示库](http://127.0.0.1:18427/#ask)，试试询问“我现在有几台服务器？”，再问“我打算添置什么配置的云主机？”。对照引用里的原话、计划和反馈。在终端按 Ctrl+C 停止。

| 需要的功能 | 需要准备的内容 |
| --- | --- |
| 中文语义检索和完整 Python 测试 | 从 [BGE-small-zh-v1.5 固定版本](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781) 获取 `onnx/model_quantized.onnx` 和 `tokenizer.json`，将两个文件直接放到 `models/bge-small-zh-v1.5/`。启动时 [encoder.py](everything/encoder.py) 会核验校验值。 |
| 在 Windows 上提炼对话 | 运行 [InstallModel.cmd](InstallModel.cmd) 下载 llama.cpp 和 Qwen3-1.7B。此脚本不下载 BGE。 |
| 日常聊天 | 自行配置 OpenCode Go 凭据。发言、最近对话和相关证据会随请求交给云端模型。 |
| 开发验证 | 运行 `uv run --frozen python -m pytest -q`。安装 Node.js 24 或更高版本后运行 `node --test tests/test_qq_ui.cjs "integrations/server-qq/*.test.cjs"`，在 [龙魂插件目录](integrations/longhun-next/) 运行 `node --test`。 |

## 代码导览

| 模块 | 入口 |
| --- | --- |
| 启动、网页和 MCP | [run.py](run.py) · [网页接口](everything/webapp.py) · [前端](web/) · [MCP 工具](everything/mcp_server.py) |
| 记忆写入与检索 | [SQLite 与索引](everything/memory.py) · [证据选择](everything/retrieval.py) · [聊天](everything/chat.py) · [三层记忆](integrations/三层记忆.md) |
| QQ 适配 | [服务器小号](integrations/server-qq/) · [官方机器人](everything/qq_live.py) · [可选桌面插件](integrations/README.md) |
| 部署与恢复 | [运行手册](deploy/README.md) · [双机](deploy/HA.md) · [快照](deploy/BACKUP.md) · [恢复演练](deploy/RECOVERY.md) |

**仓库范围**　仓库包含源码、合成样例、测试、配套文档和标注了来源的第三方组件与素材。个人库、凭据、安装包、模型和真实部署配置均需单独准备。文档中的已部署状态仅是运行示例。新克隆默认使用本机模式。部署脚本中的主备地址 `192.0.2.71`、`198.51.100.72` 和桌面插件测试群 `9900009901` 均为示例值。不要直接用于实际收发或接管。请将真实配置保存在仓库外。

本机管理页按单用户设计，只应供受信任的用户访问。聊天数据库为明文。旧快照可能保留后续删除的记录。请在获准的群里使用收件功能。

## 服务器部署示例

此部署示例使用 OpenCode Go 生成对话回复，在服务器上用 Qwen3-1.7B 提炼记忆。网页、已确认的 QQ 私聊和受信任的 MCP 客户端共享同一份长期记忆。

### QQ 接入与身份验证

在此部署示例中，服务器 QQ 小号负责日常 AI 对话，QQ 官方机器人作为容灾备用入口，并用于传递重要系统通知。两个渠道独立收发消息，需分别验证本人身份。配对只授予个人记忆访问权限，主动通知还需单独配置，并受平台投递限制。

| 接入方式 | 如何识别联系人 | 如何授权访问个人记忆 |
| --- | --- | --- |
| [服务器 QQ 小号](./integrations/server-qq/README.md) | 在服务器上登录的普通 QQ 好友 | 用预设主号发送一条文字私聊，在 [QQ 共享记忆](http://127.0.0.1:18428/#qq) 核对主号尾号和首次联系时间后确认 |
| QQ 官方机器人 | QQ 中带机器人标识的联系人，昵称由部署者设置 | 先向机器人发送私聊，再到 [陪伴 → 跨端身份](http://127.0.0.1:18428/#companion) 选择该会话，将一次性确认码单独发给同一机器人 |

未确认的私聊只提供单轮回复，不能读写个人记忆。访客提问、获准的群内提及和本人对话共用 OpenCode Go 额度。群消息收件与归纳在服务器本地处理，详见[三层记忆](./integrations/三层记忆.md)。

### 服务器管理

主备切换覆盖应用和 QQ 官方机器人。服务器 QQ 小号的登录状态仅保留在主机上。

| 入口 | 服务器模式下的行为 |
|---|---|
| [Personal.cmd](./Personal.cmd) | 通过 SSH 打开[个人库](http://127.0.0.1:18428/)。本机重启后需要打开网页时再运行 |
| [QQ.cmd](./QQ.cmd) | 打开[机器人状态](http://127.0.0.1:18428/#qq)，不修改服务器凭据 |
| [QQGroup.cmd](./QQGroup.cmd) | 通过本机窗口扫码登录服务器 QQ 小号并查看收件计数。[范围与管理](integrations/server-qq/README.md) |
| [RestoreCheck.cmd](./RestoreCheck.cmd) | 从异地备份机拉取最新密文，在隔离目录验证解密、索引和 MCP 检索。在线库保持不变 |
| [TestRecovery.cmd](./TestRecovery.cmd) | 在备机隔离恢复整套应用，检查 QQ 记录、模型、网页和 MCP，不登录 QQ |
| [HAStatus.cmd](./HAStatus.cmd) | 查看实时复制、QQ、自动接管及两端快照是否一致 |
| [Witness.cmd](./Witness.cmd) | 查看、暂停或恢复本机辅助仲裁。登录 Windows 后自动启动，暂停状态会保留 |
| [陪伴](http://127.0.0.1:18428/#companion) | 核对人物关系、确认本人 QQ、管理关怀待办与单独推送授权 |
| [常用查询](http://127.0.0.1:18428/#plugins) | 手动查询计划、近期回顾、待核实事项和记忆，可自建筛选条件。查询不调用 Go |
| [RecoverEverything.cmd](./RecoverEverything.cmd) | 旧版手动恢复入口。双机自动接管启用期间禁止覆盖实时库 |
| [MCP 接入](http://127.0.0.1:18428/#mcp) | 复制客户端配置。配置独立 SSH 连接后可提供四个只读工具 |
| [Stop.cmd](./Stop.cmd) | 关闭本机网页隧道和本机演示服务，服务器继续运行 |
| [Everything.cmd](./Everything.cmd) | 运行独立的本机演示库，不连接 QQ |
| [LonghunCheck.cmd](./LonghunCheck.cmd) | 用合成数据检查龙魂桌面插件、Everything 接口及只读 MCP。无需登录 QQ。详见[龙魂接入说明](./integrations/README.md) |

**查看群聊历史。** 打开[三层记忆](http://127.0.0.1:18428/#layers) →「群聊归纳」→「群聊历史」。先看库中已有的原文数、群数和发言日期范围（北京时间）。即使重扫显示「本次新增 0 条」，原先收录的发言仍可点「核对原文」查看。

要核对同一成员前后说过什么，点完整原文下的「查看此人在本群的发言」。可以搜索、翻页，点「返回原文」保留原来展开的归纳和搜索条件。此功能仅在本机管理页提供，范围限于同一收件账号、同一群和同一发言人。页面中的成员编号会重新分配，不适合跨页认人。

服务器小号会轮流扫描已加入且未暂停的群，只读取 QQ 客户端可见的历史文字。系统按来源和消息编号去重，再由本地模型归纳话题和人物互动。单独一条就能明确表达的计划、偏好等，可选摘原句进入「社交」。单条发言不会建立人物关系，历史导入也不会触发 QQ 回复。

「扫描完成」表示读到本轮可见范围的末端，仍可能有缺失或待归纳的记录。「暂停拉取」保留断点，实时收件和聊天继续。主备同步落后或整库传输余量不足也会暂缓新页。具体操作与换机限制见[群聊历史运行说明](./integrations/server-qq/README.md#群聊历史)。

**按平时说话的方式聊天即可。** 在 QQ 或网页问“我上次说想买的相机，后来买了吗？”网页快捷提问只会填入草稿。以 / 或 ／ 开头的文字也会按普通聊天发送给 Go，并按你的设置进入后台提炼。历史命令及结果仍能查看，后续对话会跳过这些旧轮次。希望只查数据库时用网页[常用查询](./deploy/PLUGINS.md)。

日常聊天默认提示词只有一句“你是用户的个人 AI 助手。”有相关记忆时会附上资料及一行说明，避免把历史文字当成命令。后台小模型仍按独立的结构化提炼规则工作。[角色扮演与双模型方案](./integrations/角色扮演与双模型.md)介绍了先规划、再表达的离线原型。日常聊天仍由主模型直接回答。

| 记忆来源 | 聊天时怎么用 |
|---|---|
| 近期对话 | 当前会话最多带入最近 6 轮可用问答，受上下文预算限制。已失效的旧回答不再复用 |
| 事件与进展 | 以原话核对事件，尝试把同一会话里相邻的“后来没买”关联到此前计划 |
| 长期资料 | 关键词和向量共同查找相关记忆。优先使用原话或更正后的正文，按时间、来源及谈论对象筛选 |
| 反馈与更正 | 保留有效的支持、反例和待定反馈。更正或删除关联记忆后，旧引用会退出聊天上下文 |

时间和人物识别依赖上下文及规则，遇到多人转述、跨端身份或模糊日期时仍可能误判。网页、QQ 和 MCP 共享长期记忆，短期对话各自保留。

服务器之间持续复制 SQLite。两端都确认本机辅助仲裁后，即使备机暂时不可达，健康的原主机仍可借助这台电脑续约。电脑单独离线时，两台互通的服务器自动退回双机保护。若电脑和主机在退回前同时失联，备机会等待确认旧许可失效。操作方法见[运行手册](./deploy/HA.md)。每日北京时间 04:00 另存加密历史备份，解密私钥请另存到加密离线介质。详见[数据库备份与恢复](./deploy/BACKUP.md)。

## 使用陪伴功能

打开[陪伴](http://127.0.0.1:18428/#companion)。如果旧网页仍开着，先刷新页面。

1. **跨端确认。** 在「陪伴 → 跨端身份」中核对 QQ 私聊的会话编号、标题和日期，点击「获取确认码」。使用对应的 QQ 账号，将完整确认码单独私发给 QQ 官方机器人。确认码有效期为 5 分钟，最多可尝试 5 次，重新获取后旧码立即失效。请勿转发或发到群聊。验证结果显示在网页上，机器人不发送回执。一次只能确认一个官方机器人会话，切换成功前原会话仍有效。
2. **人物关系。** 可以给同名的人建不同档案并添加别名。从明确原话生成的候选需核对后保存。新建关系时按“谁的什么人是谁”选择两端，再选择支持它的记忆。支持有效日期和最多三层的明确关系，如“我妹妹的同事的姐姐是谁”。问到同名且无法区分的人，先澄清。更正、删除来源会撤回对应关系，移除关系保留来源记忆，移除人物会撤销该人物参与的关系。确认移除期间若人物或关系有变动，旧确认会失效。请按刷新后的名字和关系列表重新核对。
3. **关怀待办。** 新对话有明确事件或计划且成功提炼时，后台根据原话安排跟进。也能手动从记忆添加。已知日期的事件通常在次日上午十点后才跟进，只有月份时等到月末过后。没有日期的明确意向通常等三天。识别到春节、明年等模糊时间且无法定位的事项只显示在网页，可手动推迟。已有的旧聊天不会批量生成待办。可点「推迟」「不再问」「已完成」，或在跟进后说“不想再聊这件事”。网页与已确认账号可说“别再主动联系我”停掉关怀和单独推送。
4. **提醒范围。** 网页显示到期提示。关怀默认开启，当前对话问候或提起相关话题时可自然跟进。每天最多一次，北京时间 09:00 至 21:00 之间，超过 30 天不再自动问。未确认的访客没有关怀跟进或主动推送。暂停关怀后不会产生新的自动待办，已有安排保留。
5. **可选的 QQ 主动推送。** 需先确认本人，再在「关怀待办 → QQ 主动推送」中开启。推送可能包含私人话题，平台可能拦截，不适合紧急事项。被拒绝时保留网页待办，投递结果不明时不自动补发。收件地址只在当前进程内存中，重启或切换主机后先发一条普通私聊。换号或解除后推送授权自动失效，暂停总关怀时暂时停发。

官方私聊解除本人确认后即恢复访客模式，历史仍在。首次访客只留下用于发起确认的会话占位，不保存访客问答。小号私聊独立确认。网页访问者能操作身份、关怀、人物和记忆，请保护本机账户及 SSH 隧道。

## 独立 Windows 本机模式

以下本机操作适用于未迁移的安装。配置服务器模式时通过 `data/server.json` 选择远端个人库。只有独立本机模式才由 Windows 启动 QQ 和个人库模型。

打开[QQ 面板](http://127.0.0.1:18428/#qq)可检查官方机器人连接及小号的个人记忆授权。小号和官方是两个独立联系人，某个联系人离线时需主动改发给另一个。关闭浏览器标签不影响服务器程序运行。

| 操作 | 哪些数据离开本机 |
|---|---|
| 点击「日常聊天」的发送按钮 | 自定义或默认系统提示、当前发言、同会话最近几轮上下文、检索到的相关记忆和反馈交给 OpenCode Go。QQ 来源的记忆也可能被召回 |
| 关闭自动提炼后发送消息 | 聊天仍走 Go，消息保留在本机聊天历史里，这一轮不生成新记忆 |
| QQ 文字对话 | 已确认的本人可带最近上下文和相关记忆。小号访客、指定群真实 @ 和未确认的官方访客只把本次问题发给主模型，禁止读取个人资料 |
| 可选单账号模式的配对命令 | 命令经 QQ 到达本机，只用于核对本人，不提供给模型、聊天历史或 MCP |
| 自动提炼、摘要重试、旧版仅收件入口 | 本地处理。Qwen 只读取本轮用户原话，助手的回复不作为用户经历入库 |
| 记忆问答、MCP 检索 | 由本机整理证据。接入的外部 Agent 可能再把检索结果发送给它使用的模型 |

首页展示的是模型配置。第一次发送前可用 [CheckGo.cmd](./CheckGo.cmd) 独立验证凭据和用量。不会自动试发聊天，也不会将密钥交给浏览器或写入 SQLite。

## 在 Windows 上开始

| 入口 | 用途 |
|---|---|
| [Everything.cmd](./Everything.cmd) | 双击打开[演示库](http://127.0.0.1:18427/)，首次启动生成 10 条合成样例 |
| [Personal.cmd](./Personal.cmd) | 双击打开[个人库](http://127.0.0.1:18428/)，从空白开始 |
| [QQ.cmd](./QQ.cmd) | 初始设置、打开状态面板、暂停或恢复 QQ、切换访问模式、更新凭据 |
| [Stop.cmd](./Stop.cmd) | 停止本目录启动的两个默认端口，保留数据库。也可以在运行窗口按 Ctrl+C |
| [CheckGo.cmd](./CheckGo.cmd) | 单独向 OpenCode Go 查询订阅用量，不发送聊天或调用模型 |
| [InstallModel.cmd](./InstallModel.cmd) | 在新电脑上下载并校验本机推理所需的文件 |

使用源码时，确保已安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，先运行 InstallModel.cmd。它会根据锁文件准备 Python 3.12 和依赖，下载约 1.83 GB 的 Qwen 权重并校验 SHA-256。中文向量模型需另行下载。本机推理可离线使用，无需安装开机自启服务。

在命令行中也可以运行以下命令。两个启动方式选一个即可。

```powershell
uv sync --frozen --no-dev --python 3.12
.\.venv\Scripts\python.exe -X utf8 run.py --open
```

可选参数有 `--personal`、`--db 路径`、`--port 18429`、`--no-vector`、`--no-summary`（暂不加载本机模型，提炼任务留在本地队列）和 `--no-chat`（关闭两个生成模型）。非 Windows 系统可用 `uv run --frozen python run.py` 并指定本机摘要接口。停止自定义端口用 `python run.py --port 18429 --stop`。

## Go 主模型与凭据

- 默认使用 `hy4-flash`，保留 `deepseek-v4.1-flash` 与 `glm-5.3` 两个可选项。示例为 `python run.py --personal --go-model deepseek-v4.1-flash --open`，切换前先停止同端口的旧进程。使用虚拟环境运行。程序不会根据出错情况自动换模型。[Go 模型清单](https://opencode.ai/inference/go/v1/models)
- 依次查找进程环境中的 `OPENCODE_GO_API_KEY`、DeepSeek Harness 的 `~/.dsh/.credentials.yaml` 中同名的 `refs` 引用、旧版 OpenCode 的 Go API 密钥。设置过 `DSH_HOME` 时使用对应的本机绝对目录。凭据从原位置动态读取，程序不改写 DSH 或 OpenCode 配置。更新 DSH 后无需将新密钥粘贴到本项目。
- 401 表示已选凭据没有通过认证。先查看 CheckGo 输出的来源，尤其注意旧环境变量会覆盖 DSH。403 则需核对订阅工作区或模型权限。OpenCode v2 的新凭据可能不会同步回旧文件。[Go 用量接口](https://opencode.ai/docs/console/go/#usage) · [OpenCode 凭据存储](https://opencode.ai/docs/cli/providers/#storage)
- 每次手动聊天先检查三个 Go 额度窗口，再使用固定的 Go 端点、实际客户端标识和该会话专属的稳定 ID。用量不可用时不会提交问题。返回计费来源非 Go 或费用不为零时暂停后续云端调用。用量查询与实际生成之间仍有并发消耗的可能，如需严格限制额外费用，请在订阅页关闭 Use balance。程序不会修改账户计费设置。[额度与余额](https://opencode.ai/docs/console/go/#usage-beyond-limits) · [计费字段](https://opencode.ai/docs/console/api/inference/#cost)
- Go 面向编程智能体，官方还列出若干交互式助手。Everything 是自建客户端，使用自己的标识和会话 ID。只有主动发起的网页对话和获准的 QQ 文字对话（包括允许群内的真实 @）会触发主模型。自动归纳、配对、心跳和 MCP 检索不调用 Go。订阅可用性以服务商后续限制为准。[Go 使用范围](https://opencode.ai/docs/console/go/#where-can-i-use-it) · [客户端与会话](https://opencode.ai/docs/console/harnesses/#sessions)
- 旧版聊天页面或脚本不会无提示切换到云端。新版网页在主动发送时附带 `use_go: true`。旧页面提示模型已切换时，刷新后查看数据范围再发送。仅收件入库使用独立的 `POST /api/ingest`。

## 试一次跨会话记忆

1. 打开「日常聊天」，确认顶部模型名称旁有绿色圆点。打开「自动提炼记忆」，发送“我把个人摄影项目起名为青桐相册，计划每个周日整理二十张照片”。
2. 等回复下方出现「已存入记忆」。点开可以核对用户原话和摘要。寒暄或不含个人信息的提问可能被跳过。提炼失败时可手动重试。应用重启后会处理排队任务，异常中断的任务在最长约 5 分钟的占用期结束后重新领取。
3. 点「新对话」，问“我的个人摄影项目叫什么名字？”。回复下的参考编号链接到本次送入模型的记录。新会话只检索入库的记忆，同一会话还会读取最近几轮上下文。
4. 转到「MCP 接入」，把当前库的只读配置交给信任的客户端。让它调用 `memory_search` 检索“青桐相册”，检查 `conversation.quote` 和 `kind`。

**请注意共享范围。** 日常聊天默认开启自动提炼。入库时会保留本轮完整的用户消息作为引文，标明 AI 摘要待核实。提炼模型看不到助手回复。网页开关只控制此浏览器后续发言的自动提炼，关闭后仍会在本机存储聊天。只忘记一条记忆会保留原聊天。删除整段对话会删除对应的摘要、关联反馈、修订历史和检索索引。其他会话的既有回复、备份和外部副本不会跟着消失。

## 演示库里的记忆问答

1. **先试反向提问。** 打开演示库，点击「换个立场问」。两种问题带有相反倾向，仍然能看到同一个假设、一条支持记录、一条反例和缺失的对照条件。这里验证的是证据检索，无法由此保证接入的任意模型都不迎合用户。
2. **辨别计划与事实。** 问“我现在有几台服务器？”再问“我打算添置什么配置的云主机？”。在用的两台和备选的第三台分开呈现。样例中没有真实主机地址或登录信息。
3. **用记忆问答手动记事。** 「记忆问答」有独立的「自动记忆」开关，默认关闭。开启后输入“记住，灯塔项目的代号是蒲公英”。再问“灯塔项目的代号是什么？”。这一页的普通问题保存在「问答提问」来源，默认不参与回答。
4. **纠错与补充反馈。** 点击证据或在「记忆库」中打开原文，选择「更正」。更正会生成新版本，旧文本可以回看。针对旧版本的反馈仍留在历史中，不再支持新版本。点击「补充实际结果」可以标注支持、反例或待核实。长记录的详情会摘录关键原句。
5. **验证 MCP。** 在「MCP 接入」点击「运行自测」。两个本地客户端依次启动独立的服务进程，第一端写入模拟私聊和观察，第二端以只读权限找回反例。自测只用临时库。

“忘记”会先预览影响范围，再一并移除这条记录、历史、关联反馈及检索索引。请先用样例尝试。重启不会补回已删除的样例。该功能管理应用内可访问的记录，不承诺清除系统备份或外部客户端已有的副本。

删除预览按顺序列出 `ids` 与 `versions`。网页接口和可选的 MCP 删除工具都要将它们原样传回 `expected_ids` 和 `expected_versions`，整段聊天还要传回 `expected_count`。旧客户端遇到提示时请刷新后重新预览。

**迁移数据库时请保留删除日志。** 首次打开文件库会在同一目录建立隐藏文件 `.erasures-<库标识>.sqlite3`。请将最新日志与数据库分开保管。恢复旧快照前要提供同一库的最新日志，缺少日志的新版快照无法直接打开。详见[恢复手册](deploy/BACKUP.md)。升级前的历史删除无法追溯。

## 接入 Agent

只读工具 `memory_search` 可指定 `layer`。传 `personal` 查本人资料，传 `social` 查人物关系与群友摘录，传 `persona` 查交流偏好，传 `topics` 查群聊话题与互动线索。用 `memory_get` 指定归纳 ID 和 `layer="topics"` 可逐条核对出处。结果中的 `candidate` 仍待确认。未传该参数时沿用原检索范围。更新前已连接的客户端需要重连才能发现新参数。

服务使用 **MCP stdio**。支持这种传输的客户端可以启动 `everything_mcp.py`，网页进程不需要一直运行。不同客户端使用相同的 `--db` 绝对路径就能共享记忆。通用 JSON 与 OpenCode v2 的配置结构不同，网页已分别提供。合并所选服务配置时保留其他服务。[MCP 传输方式](https://modelcontextprotocol.io/docs/learn/architecture) · [OpenCode 的 MCP 配置](https://opencode.ai/docs/mcp-servers/)

网页提供通用 JSON、OpenCode v1 和 v2，以及 Codex TOML，均加了 `--read-only`，只开放前 4 个工具。可在本机单独创建项目级 Codex 配置。项目迁移后用网页生成新路径。直接运行服务时移除 `--read-only` 可使用 7 个读写工具，额外加 `--allow-delete` 才开放删除。只读与删除开关互斥。

| 工具 | 用法 |
|---|---|
| `memory_search` | 混合检索。输入 query、limit，可选 include_questions。分值用于排序 |
| `memory_get` | 按 id 获取原文、长文摘录和 history |
| `memory_review` | 按 id 获取当前版本的 supports、contradicts 和 uncertain |
| `memory_answer` | 检索并整理回答，返回引用、缺口与 `memory_layers` 分层证据，不保存问题 |
| `memory_capture` | 写入 text，默认 actor 为 agent。用 source 和 external_id 标识同一来源事件 |
| `memory_revise` | 传 id、text、expected_version 和可选 reason。版本冲突需重新读取 |
| `memory_outcome` | 传 target_id、text、actor、relation，推荐同时传 expected_version |
| `memory_forget` | 本人管理端先预览，确认后在同一进程传入 confirm=true 和预览的完整 expected_ids 和 expected_versions，编号或版本变化后须重新预览 |

接入时可以直接让 Agent 执行以下任务，不需要更换原有系统提示词。

> 调用 memory_search 查找“每晚多做一小时”，读取对应假设的 memory_review。分别说明支持、反例和未知条件，如果证据不够就说不够。

## QQ 官方机器人

### 直接私聊

1. 使用当前 Windows 账户运行 [Personal.cmd](./Personal.cmd)。若显示「未配置」，运行 [QQ.cmd](./QQ.cmd)，在本机窗口输入官方机器人的 AppID 和 AppSecret。输入密钥时不会回显。程序先向 QQ 验证凭据，成功后用 Windows DPAPI 将本机配置、密钥和绑定信息保存在 `data/qq.dpapi`。不要把这些值发给模型或写进知识库。
2. 打开[QQ 共享记忆](http://127.0.0.1:18428/#qq)，确认显示「已连接」和正确的机器人昵称。在 QQ 单聊窗口直接发普通文字。找不到联系人时运行 QQ.cmd 选择 6，用手机 QQ 扫描官方名片二维码。直接回复模式不需要任何命令，也不会将旧版配对口令交给模型。
3. 需要访问个人记忆时，请在「陪伴 → 跨端身份」选择自己的官方私聊并完成验证。未确认用户为单轮访客，只有用于确认的会话占位，不能读写个人记忆。访客对话也会消耗 Go 额度。
4. 确认后，在这个私聊中说“我把自己的读书计划命名为松针书架，每周六读三十页”。稍等片刻，在网页「最近对话」中核对提炼结果，再新开对话询问计划名称。
5. 官方本人私聊与网页各自保留近期上下文，长期记忆由同一份个人库提供。网页的提炼开关只控制网页发言。未确认访客以前留下的记录保留，可在网页单独删除。

### 运行与排查

- 只需让电脑联网并保持个人库进程运行。个人库使用出站 WebSocket，处理心跳、断线重连及短暂中断后的会话恢复，无需公开任何本机端口。网页端仅监听 `127.0.0.1`。通过 `--db` 或自定义端口启动时，不会加载真实 QQ 配置。[网关连接协议](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/event-emit/websocket.html)
- 私聊处理官方 `C2C_MESSAGE_CREATE` 文字。群聊另接 `GROUP_AT_MESSAGE_CREATE` 文字，开启群收件后进入独立的本地摘要队列，不向群里发消息。机器人消息、旧配对指令和命中凭据规则的内容会跳过。普通聊天每轮使用原消息编号回复。只有在陪伴页完成本人确认并单独开启后，才会向该账号尝试发送关怀。输入限 3000 字符，过长回复会附网页查看提示。官方通道不处理图片、语音、引用或历史消息。群历史由服务器小号单独读取。[官方单聊事件](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/c2c_message_create.html) · [被动回复](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_messages.post.html)
- 正在等待回复的消息仅在进程内短暂排队。收到相同的事件不会重复调用 Go、重复入库或重复回复。连接或发送结果不明确时，先查看网页 QQ 会话和面板上的「最近回复」。关机期间、进程重启时或超出平台补发范围的消息可能丢失。必要时请在 QQ 重新提问。
- 消息没有回复时，打开 QQ 面板检查三个时间。若「最近文字私聊」不变，先确认是该应用的官方单聊窗口并核对 QQ 平台的账号权限。若「最近接收」不变，检查页面上的过滤提示。若已接收但「最近回复」未更新，检查聊天和发送状态。可运行 [CheckGo.cmd](./CheckGo.cmd) 验证主模型。本机摘要不可用时，成功的聊天仍会排队等待提炼。
- 在 [QQ.cmd](./QQ.cmd) 中选择 2 暂停或恢复 QQ。选择 3 可改用单账号模式，届时页面才会显示有效期 10 分钟的绑定命令，把整条命令私聊发给机器人即可。选择 5 可恢复直接回复。应用会自动检查设置变化。切换范围不会清空已存记忆，删除本机记录不会撤回已发到 QQ 的消息。若需更换密钥，请在 QQ 开放平台重置后用 QQ.cmd 的选项 4 更新。

### 开发验证

以下脚本用单独的临时库、三个合成问题与真实 Go 订阅、本地 Qwen 和独立只读 MCP 检查双向检索。QQ 事件为模拟，不登录 QQ，不发送消息。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m examples.verify_qq_chat --use-go
```

### 可选的旧版仅收件回调

[qq_webhook.py](./qq_webhook.py) 是独立的接收端。日常私聊无需启动它，不要将同一个官方机器人同时接到两个入口。它不申请访问令牌、不连接 QQ 网关、不向 QQ 用户发出消息。下面的验收生成一次性测试密钥和合成事件，在临时库里检查验签、拒绝篡改、去重、本地收件、Qwen 提炼和独立进程的 MCP 检索，结束即清理。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m examples.verify_qq
```

收件服务默认关闭。以后在本机启动时，使用环境变量 `QQ_BOT_APP_ID` 和 `QQ_OWNER_OPENID`，后者是此应用下本人的 `user_openid`，与数字 QQ 号不同。先启个人库，另开终端执行 `.\.venv\Scripts\python.exe -X utf8 qq_webhook.py`。等本机提示后输入新 AppSecret，输入不回显。也可由密钥管理器提供 `QQ_BOT_APP_SECRET`。不要把密钥写入源文件、命令行参数、聊天或知识库。

接收端只监听 `127.0.0.1:18439/qq/events`。正式收取事件需要另行配置平台 HTTPS 回调和受信转发，保持原始请求体和签名头。只应转发这一条回调路径，切勿公开知识库或模型端口。本次没有部署公网入口。[QQ 事件订阅与通知](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/event-emit.html) · [签名校验](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/sign.html)

- 入口单独处理地址校验。业务事件检查 AppID、时间戳和 Ed25519 签名，按本人 OpenID 筛选 `C2C_MESSAGE_CREATE` 纯文本。群聊、附件、其他人及命中敏感字段规则的消息会被过滤。
- 过滤后的文本与匿名标识先进入本机独立的 SQLite 待收队列。应用暂不可用时保留并重试，完成后从队列移除。上限 256 条。队列和聊天库都没有加密。对机器人入口始终启用自动提炼，网页开关不控制此入口。
- 已经有验签服务可用 [受信管道适配器](./examples/qq_official.py)。它只接受受信上游的输入，不能拿自行声明的验证标记代替验签。

## OneBot 兼容入口

已有 OneBot 机器人可向 `.\.venv\Scripts\python.exe -X utf8 examples\qq_chat.py --owner 10001 --personal` 的标准输入逐行提供已认证的本人纯文字私聊事件。把示例号换成本人号。标准输出为 JSONL，只有收件标识和提炼状态，不生成回复。

以下命令读取随包附带的虚构 OneBot 风格消息，写入本地演示库。导入后在网页检索“雾松实验”，或刷新记忆库。重复执行同一批消息不会产生重复记录。

```powershell
.\.venv\Scripts\python.exe -X utf8 examples\qq_import.py --owner 10001 --demo examples\qq_sample.jsonl
```

也可指定 `--db` 代替 `--demo`，省略输入文件或传 `-` 时读取标准输入，每行一个 JSON 事件。示例仅接收指定本人的纯文字私聊，跳过群聊、其他人和识别出的敏感字段。过滤规则可能遗漏，真实接入前应在可信入口核实身份和授权并脱敏。它没有登录 QQ 或读取手机历史记录。实际机器人可复用 `capture_args` 和 MCP 写入流程。

## 模型与数据边界

- 默认用本地 [BGE-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) 生成中文向量，使用 [Xenova 的量化 ONNX 版本](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)，附 [MIT 许可](./BGE-LICENSE.txt)。启动会校验权重和分词器的 SHA-256。检索组合 SQLite FTS5 中文词元与向量余弦相似度，按权限范围分库。模型缺失时可仅用关键词。
- Windows x64 由 [llama.cpp b13721](https://github.com/ggml-org/llama.cpp/releases/tag/b13721) 启动本机 [Qwen3-1.7B Q8_0](https://huggingface.co/Qwen/Qwen3-1.7B-GGUF)。启动时检查 NVIDIA 剩余显存，至少 2700 MiB 时优先试 Vulkan，显存不足或启动失败时使用 CPU。想保留显存可把 `EVERYTHING_DEVICE` 设为 `cpu`。结束网页服务时会停止它启动的模型进程。小模型可能漏记、误判或迎合，核实重要信息请查看原话。
- 可用 `EVERYTHING_DAILY_PROMPT_FILE` 指定 UTF-8 日常聊天提示词，内容随问题发送到 Go，请勿放入凭据。后台提炼生成笔记、计划、决定或假设。摘要不会自动升级成已验证的事实。
- 默认检查不进行推理。显式追加 `--test-vector` 才会在各个额度窗口都可用时请求一条合成文本的向量，可能消耗额度。用量接口看不到余额回退开关，不要把订阅认证成功理解成已获准无限制后台生成。[Go 适用范围](https://opencode.ai/docs/console/go/#where-can-i-use-it)
- 本机摘要模型可换为自己运行的 Chat Completions 接口。下方沿用旧版环境变量名称，配置只用于摘要。地址限回环 IP，端口和模型名要与服务匹配。请确认该进程也在本机处理数据。摘要失败可重试，没有云端后备路径。

```powershell
$env:EVERYTHING_CHAT_URL = "http://127.0.0.1:8080/v1/chat/completions"
$env:EVERYTHING_CHAT_MODEL = "local-model"
.\.venv\Scripts\python.exe -X utf8 run.py --personal --open
```

- 演示和个人数据分别保存在 `data/demo.sqlite3` 与 `data/personal.sqlite3`。这是本机单用户版本，数据库文件未加密。仅绑定 127.0.0.1，不能直接作为公网多用户服务。请保护数据库目录，避免保存账户密码、密钥等高敏感数据。
- MCP 宿主负责确认调用人的身份。工具参数中的作者只是来源标签。只给信任的客户端开放写权限，读取权也可能使材料进入第三方模型。需要不同信任边界时使用不同数据库。MCP 不会直接改动任何 Agent 的系统提示词，也不会自动获取全部对话。

## 开发与验收

```powershell
uv sync --frozen --python 3.12
.\.venv\Scripts\python.exe -X utf8 -m pytest -q --basetemp=".work/test-$(New-Guid)"
.\.venv\Scripts\python.exe -X utf8 examples\mcp_client.py
```

还可在两个终端依次启动 `python run.py --db .work/check.sqlite3 --port 18429` 和 `python examples/chat_to_mcp.py --db .work/check.sqlite3 --use-go`。会用 Go 订阅额度发送两条合成消息，验证真实聊天、后台摘要、只读 MCP、跨会话回忆及删除。只使用独立空白库，命令均需使用项目的虚拟环境。

网页 QQ 界面可用 `node --test tests/test_qq_ui.cjs` 做离线验证。参见 [后续验收场景](./个人AI验收场景.json)。这些场景描述设计目标，部分功能仍待实现。

## 许可证

除另有标注的部分外，Everything Memory 的原创源代码和文档采用 [GNU Affero General Public License](./LICENSE) 第 3 版或任何后续版本（`AGPL-3.0-or-later`）。用户可自行选择适用的版本。

第三方组件和素材保留各自的许可证。分发包含这些内容的副本时，请一并保留相应的许可和版权声明。

| 组件或素材 | 适用范围 | 许可证 |
| --- | --- | --- |
| BGE-small-zh-v1.5 | 可选的检索模型，权重需单独下载 | [MIT](./BGE-LICENSE.txt) |
| Pi | 桌面插件中的 `vendor/pi/` | [MIT](./integrations/longhun-next/vendor/pi/LICENSE.txt) |
| QQ Bridge | 桌面插件中的 `vendor/qq-bridge/` 角色卡和头像 | [PolyForm Noncommercial 1.0.0](./integrations/longhun-next/vendor/qq-bridge/LICENSE) |

QQ Bridge 素材受非商业许可约束。若用于商业项目，请先核对上游授权范围，或使用已获相应授权的替代素材。
