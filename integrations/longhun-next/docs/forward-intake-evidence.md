# QQ 合并转发卡片的被动摘要：取证边界

**结论：现有证据不足，未接入解析器。** 旧版与 QQBridge 的本地资料均未建立「未打开的 QQNT 合并转发卡片上已显示的标题/摘要能够由现有被动接收事件稳定读到」的字段契约。没有请求 QQ 或第三方接口、打开聊天历史、扫描私人记录、生成或重放原生请求。

## 已核对的三层证据

| 证据层 | 可证实 | 不可证实 |
| --- | --- | --- |
| 旧版受控 QQ 实机采样 | `qq-ai-control-build/test-results/batch-round1-live-c5759de3/report.json`（SHA-256 `e1bb52d6f13b1eff68be0e091736a6f12e58fbb2539dc9565a2a82f1668d5de8`）。`media.shape.fields.arkElement` 有 5 个观察，全部是 `{type:"null"}`；样本分别是图、静态/GIF 表情和发出的两种表情。`src/batch-sampler.cjs:16–29,54–73` 定义的是媒体样本，结构投影有截断，主动省略正文和部分敏感键；不是合并转发采样。 | `arkElement` 非空时的数据类型、标题/摘要键及其与 UI 的对应；另一类 QQNT 合并转发元素是否存在；凭普通媒体样本断言接收的合并转发也为空。 |
| 旧版迁移状态 | `tools/drafts/reference-contracts.json:534–539`：`qq_get_forward_msg` 为 `missing`，未连执行、没有证据；`tools/reference/migration-stage1-status.json:38–51` 为 `image_forward/not_connected`；`src/migration-workbench.cjs:6` 未开放正文读取。 | 旧版已经解析过原生卡片，或者有可直接迁移的原生执行能力。 |
| QQBridge 源码和合成 fixture | `qq-bridge-main/src/forward.js:20–34` 从归一化 OneBot `forward` 段提取 ID。`bridge.js:1343–1353` 对 `json` 用卡片占位，对 `forward` 用转发及 ID 占位，不读卡片展示摘要。`bridge.js:7012–7053` 另经已授权的桥接服务获取全文，之后才调用 `formatForwardResponse`。`scripts/test-forward.mjs:41–69` 的 `{type:"forward",data:{id:"fwd_001"}}` 与 `{messages:[...]}` 分别是 OneBot 归一化入站段、桥接查询结果的**合成对象**。 | 把 OneBot 段/查询结果当作 QQNT `msgRecord.elements` 的真实形状，或把资源 ID、类型字段、`[聊天记录]` 文本本身当成卡片已展示的可读正文。 |

龙魂bot Next 当前 `src/qq-reception.js` 的普通消息观察路径只接收受控文字（可含本号原生提及），明确排除非空 `arkElement` 等非文字元素。当前没有转发卡片标题、摘要或正文的源数据，未改变现有接收边界，也不登记 `qq_get_forward_msg` 为可用。

## 下一步需要的最小证据

在操作者明确批准的测试会话中，使用**自己制作、内容不敏感**的合并转发样例；至少一个有效样本和一个普通卡片/纯文字占位的反例。先观察未展开时 UI 本身能看见什么，再核对原有获准接收事件的只读结构摘要；不点击获取详情、不发送程序请求。保留：

1. QQNT 构建版本、收到的事件类别、消息元素序号/类型及能区分真合并转发的字段路径与类型。无需保留登录标识、真实群号或资源 ID。
2. 标题/摘要是对象还是内嵌文本、空值和截断策略，以及它们在**未展开**时与 UI 已显示文本逐项匹配的证据。若事件只带资源引用，结论应是目前仅识别转发存在，不能读摘要。
3. 只将该字段路径和类型投影成一份带虚构标题/摘要的 fixture，再测试拒绝普通卡片、未知结构、超长文本、不同会话事件，不下载或展开正文、不跟随媒体/链接、默认不把转发里其他发言者的资料归入当前发言者记忆。

要复核旧报告的负证据，仅投影状态与类型，避免打印原始报告：

```powershell
$p = 'C:\Program Files\Tencent\qq-ai-control-build\test-results\batch-round1-live-c5759de3\report.json'
$r = Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($case in $r.cases) {
  foreach ($record in $case.records) {
    $type = $record.media.shape.fields.arkElement.type
    if ($null -ne $type) { [pscustomobject]@{ Case = $case.id; ArkShape = $type } }
  }
}
```
