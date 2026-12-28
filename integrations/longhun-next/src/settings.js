const mounts = new WeakMap();
const codes = {
  STICKER_INVALID:'请检查表情开关、频率与备注（不含网址、路径或敏感内容）。',STICKER_SESSION:'请先保存总开关，在支持的 QQ 版本中完成表情工具箱或本轮表情授权。',
  STICKER_BUSY:'表情操作进行中，请等回执。',STICKER_GONE:'条目已失效。刷新收藏或请对方发送一条新表情。',STICKER_ACCOUNT:'未能核对当前账号的表情缓存，请先同步并打开 QQ 收藏页。',
  STICKER_LIST_SHAPE:'QQ 收藏列表结构未识别，未采用。',STICKER_REMARK_SETUP:'请先用选中的表情校准官方备注。',STICKER_REMARK_SHAPE:'本次 QQ 备注请求与选中项或支持的参数不匹配。',
  STICKER_CACHE:'原文件未就绪或不在允许目录。请在 QQ 打开对应表情后刷新。',STICKER_DIGEST:'原文件与 QQ 记录不一致，已阻止。',STICKER_FORMAT:'不支持该图片格式、大小或动图预览。',
  STICKER_RATE:'达到频率上限或同图冷却，未提交。',STICKER_FULL:'本地备注库已满，请清理不用的备注。',STICKER_PAGE:'没有更多可读收藏。',
  STICKER_NO_READBACK:'QQ 写入回调成功，但收藏列表尚未核对。请手动核对，不要重复操作。',STICKER_NO_ECHO:'未核对到同一表情的发送回显，请查看群聊，勿重复发送。',
  STICKER_REJECTED:'QQ 返回了失败回执，没有自动重试。',STICKER_CALLBACK_SHAPE:'未识别 QQ 回调。请核对 QQ 原生界面。',STICKER_WIRE:'QQ 实际请求和本次授权不符。',STICKER_AMBIGUOUS:'列表中出现冲突的表情标识，已停止同步。',
  STICKER_UNCLAIMED:'未收到本轮聊天窗口领取，请检查 QQ 是否已完整重启。',STICKER_TIMEOUT:'等待表情回执超时，未重试。',STICKER_ECHO_MISMATCH:'回显图片与发送目标不符，未重试。',STICKER_CANCELLED:'表情操作已取消。',STICKER_FAILED:'表情操作未确认，请查看审计日志。',
  SETTINGS_NOT_TRUSTED: '当前窗口未通过 QQ 设置页核验，未执行操作。',
  SETTINGS_TOP_FRAME_REQUIRED: '未通过 QQ 设置页核验（顶层窗口），未执行操作。',
  SETTINGS_ORIGIN_MISMATCH: '未通过 QQ 设置页核验（非本机 QQ 页面），未执行操作。',
  SETTINGS_APP_ENTRY_MISMATCH: '未通过 QQ 设置页核验（QQ 内置页面入口），未执行操作。',
  SETTINGS_FILE_ENTRY_MISMATCH: '未通过 QQ 设置页核验（本机 QQ 文件入口），未执行操作。',
  SETTINGS_ROUTE_MISMATCH: '未通过 QQ 设置页核验（设置路由），未执行操作。',
  CONNECTION_HOST_UNAVAILABLE: '新版宿主尚未加载，请正常退出 QQ（含托盘）后重开。',
  CONNECTION_ACCOUNT_NOT_READY: '尚未收到本次 QQ 登录事件。',
  CONNECTION_SESSION_CHANGED: '登录账号发生变化，请刷新后重新操作。',
  CONNECTION_BUSY: '本机已有一次模型测试在运行。',
  CONNECTION_CONFIRM_REQUIRED: '请确认当前操作后再试。',
  CONNECTION_ENDPOINT_INVALID: '接口地址必须为 HTTPS，且不能含用户名、密码、参数或片段。',
  CONNECTION_MODEL_INVALID: '模型名称无效或过长。',
  CONNECTION_KEY_INVALID: '密钥格式无效，请重新填写。',
  CONNECTION_KEY_UNAVAILABLE: '新版密钥未能解密，请重新填写。',
  CONNECTION_ENCRYPTION_UNAVAILABLE: '本机加密不可用，未保存密钥。',
  CONNECTION_STORAGE_UNSAFE: '配置文件或目录不安全，已停止。',
  CONNECTION_RECORD_INVALID: '配置记录无效，未读取或覆盖。',
  CONNECTION_ALREADY_CONFIGURED: '这个账号已配置，新版不会覆盖现有配置。',
  CONNECTION_NOT_CONFIGURED: '请先导入或保存本账号模型配置。',
  LEGACY_CONNECTION_MISSING: '没有找到当前账号的旧版聊天配置；不会改用其他账号。',
  LEGACY_ACCOUNT_MISMATCH: '旧版配置的账号或版本不匹配，未导入。',
  LEGACY_KEY_UNAVAILABLE: '旧版聊天密钥未能解密，请在下方重新填写。',
  PI_PROVIDER_TIMEOUT: '模型请求超时，未自动重试。',
  PI_PROVIDER_FAILED: '模型请求未完成，原因未明确。请在工作台运行「模型自检（不发群）」。',
  MODEL_NETWORK_FAILED: '未连通模型服务或连接中断，请检查网络和接口地址。',
  MODEL_KEY_UNAVAILABLE: '当前账号的模型密钥不可用，请在「连接设置」重新填写。',
  MODEL_REQUEST_INVALID: '模型请求格式不符合要求，请检查模型和工具配置。',
  MODEL_RESPONSE_LIMIT: '模型响应过大，已停止读取。请检查服务商的返回设置。',
  MODEL_RESPONSE_INVALID: '模型返回结构不兼容，请检查接口是否支持 Chat Completions。',
  MODEL_VISION_TRUNCATED: '识图请求被服务端截断，没有采用不完整的答案。请检查服务端输出上限或换用支持图片输入的模型。',
  MODEL_RESPONSE_TRUNCATED: '模型输出达到长度上限，答复被截断。请缩短问题或更换模型。',
  MODEL_RESPONSE_FORMAT: '模型接口未返回有效 JSON，请检查接口地址与服务状态。',
  MODEL_RESPONSE_EMPTY: '模型没有返回可用内容，请检查模型状态或稍后再试。',
  MODEL_TOOL_BATCH: '模型同时请求多个工具，无法安全合并，本轮没有批量执行。',
  MODEL_TOOL_SHAPE: '模型返回的工具调用格式不兼容，请检查模型是否支持函数调用。',
  AUTO_REPLY_UNSAFE: '答复不符合自动发送要求，已拦截。请检查人格和单行文字限制。',
  PI_PROVIDER_RESULT_INVALID: '返回了无法用于本次文字测试的模型结果。',
  AGENT_CANCELLED: '测试已取消，没有发送 QQ 消息。',
  RECEPTION_ALREADY_RUNNING: '已在观察一轮测试消息，请先停止。',
  RECEPTION_NO_QQ_WINDOW: '没有找到可观察的 QQ 窗口。打开测试群后再试。',
  RECEPTION_NOT_READY: '当前没有可用的测试消息，或本轮已结束。',
  RECEPTION_REVIEW_CHANGED: '这条待审消息已变更或失效，请重新核对。',
  V2_PAUSED: '当前账号二代仿真已暂停。先恢复，再手动开启接收。',
  AUTO_SEND_NO_CLAIM: '发送窗口未及时领取本次回复，请检查 QQ 是否已完整重启。',
  AUTO_SEND_NO_CALLBACK: '尚未收到与本次回复匹配的 QQ 成功回调。',
  AUTO_SEND_NO_WIRE: '有 QQ 回调，但没有同时核实发送请求和本号回显。',
  AUTO_SEND_NO_ECHO: 'QQ 接受了请求，但未看到匹配的本号消息。',
  AUTO_SEND_WIRE_MISMATCH: '实际发送请求与本次待发内容不一致，已停止。',
  AUTO_SEND_LIST_ONLY: '看到本号消息，但缺少匹配的发送请求，不能确认。',
  AUTO_SEND_ID_MISMATCH: '看到同文消息，但消息编号不同，不能当作本次回复。',
  AUTO_SEND_TEXT_MISMATCH: '消息编号相同，但回显文字不一致。',
  AUTO_SEND_TIME_MISMATCH: '回显时间超出本轮有效范围。',
  AUTO_SEND_SHAPE_MISMATCH: '本号回显格式与预期不符。',
  AUTO_CAL_NO_REQUEST: '未识别到本轮发送请求。请在电脑 QQ 的指定群内用本号单独发送新口令。',
  AUTO_CAL_NO_ECHO: 'QQ 已返回成功，但没有匹配到本号的校准回显，尚未开始接收。',
  AUTO_CAL_NO_CALLBACK: '已看到本号的校准回显，但未收到 QQ 成功回调。',
  AUTO_CAL_NO_BOTH: '已收到校准请求，但没有等到 QQ 回调和本号回显。',
  AUTO_ORDINARY_BLOCKED: '请在「二代仿真 → 参与与频率」把未直接呼叫时设为「让 Agent 判断是否参与」并保存。',
  AUTO_MENTION_REQUIRED: '请先在「二代仿真 → 唤醒规则」允许真实 @ 本号并保存。',
  AUTO_TRANSPORT_UNAVAILABLE: 'QQ 自动发送通道不可用，请完全退出 QQ 后重开再试。',
  DELIVERY_NOT_READY: '当前没有仍可交接的草稿。',
  DELIVERY_CONFIRM_REQUIRED: '请先确认要复制的内容。',
  DELIVERY_PREVIEW_CHANGED: '要复制的内容已变化，请重新核对。',
  DELIVERY_CLIPBOARD_UNAVAILABLE: '本机剪贴板不可用。',
  DELIVERY_CLIPBOARD_FAILED: '未能写入剪贴板，插件没有发送。',
  DELIVERY_ALREADY_ARMED: '正在核对这条消息的 QQ 回显，未重复复制。',
  V2_TOOLING_INVALID: '请检查唤醒、最大等待和预览范围。关键词最多 16 个，每个不超过 32 字。',
  PI_TOOL_NOT_ALLOWED: '工具未获授权，操作已停止。',
  PI_TOOL_ARGUMENTS_INVALID: '模型传入无效的工具参数，本轮未执行该工具。',
  PI_TOOL_FAILED: '工具执行未通过，本轮未继续请求模型。',
  IMAGE_FORMAT: '请选一张有效的静态 JPEG 或 PNG 图片；不读取文件路径、动图或远程图片。',
  IMAGE_SIZE: '图片文件超出 6 MiB 上限。',
  IMAGE_HOST_UNAVAILABLE: 'QQ 图片解码组件不可用。',
  PI_VISION_REQUEST_FAILED: '携带图片的模型请求未通过。请确认当前接口支持图片输入；未自动重试。',
  VOICE_CATALOG_INVALID: '语音清单无效。请选 1–12 个标准 16 位 PCM WAV，每个不超过 8 MiB、120 秒；文件名请使用简短不重复的中英文，不含编号或密钥。',
  VOICE_OBSERVATION_ACTIVE: '仍在等待本条语音的 QQ 转写结果，暂不能提交模型。',
  MEMORY_POLICY_OFF: '请先在「记忆与黑话」打开并保存本机记忆策略。',
  MEMORY_UNAVAILABLE: '当前 QQ 的 Node 运行时未提供本机 SQLite；记忆未启用。',
  MEMORY_STORAGE_UNSAFE: '记忆库校验未通过，未读取或覆盖原数据。',
  MEMORY_POLICY_INVALID: '请检查预算和权重，至少一个权重需大于 0。',
  MEMORY_CONTEXT_LIMIT: '本轮上下文超过安全预算。原档案保留，没有继续发送请求。',
  MEMORY_SCOPE_DENIED: '当前账号没有这个会话，或群授权已撤回。',
  MEMORY_CANDIDATE_INVALID: '记忆候选格式不合规，凭据不能入库。',
  MEMORY_CANDIDATE_GONE: '该候选已处理或失效，请刷新。',
  MEMORY_SHARING_INVALID: '跨群须选择至少两个仍获准的群；留空关闭，不能使用通配。',
  MEMORY_CAPACITY: '记忆库达到安全上限，未覆盖已有数据。',
  EVERYTHING_UNAVAILABLE: '未连上个人库。请运行 Personal.cmd 并确认 Everything 网页可用。',
  EVERYTHING_INELIGIBLE: '这条记录无法分享。请核对本人笔记的来源、长度和反馈，或选择已批准的本地事实。',
  EVERYTHING_CHANGED: '资料发生变化或无法复核。请刷新会话并在 Everything 网页核对，已有同名笔记需在网页上更正。',
  EVERYTHING_CANCELLED: '已取消本次分享操作。',
  EVERYTHING_UNKNOWN: '无法确认操作结果。请先在 Everything 网页核对记录，避免重复提交。',
  SEARCH_INDEX_INVALID: '请填写可信的公网 HTTPS SearXNG 地址，不含账号、参数或片段；也可留空。',
  AUDIT_INPUT_INVALID: '日志只保留北京时间今天及前两天。',
  V2_POLICY_INVALID: '二代仿真设置无效，请检查各项取值。',
  V2_ACTOR_COOLDOWN: '同一位发言者还在冷却期，未请求模型。',
  V2_DRAFT_BUDGET: '已达到当前账号的每分钟请求上限，未继续请求模型。',
  V2_DECISION_INVALID: '答复为空、超出字数限制或含有无法识别的控制内容，本轮未发送。',
  WEB_REPLY_FORMAT: '已读到网页，但答复混有代码、说明或多段内容，未发送。',
  WEB_REPLY_FIELDS: '已读到网页，但答复字段不完整、重复或包含额外字段，未发送。',
  WEB_REPLY_ACTION: '已读到网页，但模型没有返回单条回复动作，未发送。',
  WEB_REPLY_EMPTY: '已读到网页，但模型摘要为空，未发送。',
  WEB_REPLY_LENGTH: '已读到网页，但摘要超长且无法保留完整短句，未发送。',
  WEB_REPLY_UNSAFE: '已读到网页，但摘要含链接、敏感内容或控制标记，已拦截。',
  ACCESS_INVALID: '群号须为 5–14 位数字，每项最多 50 个。',
  ACCESS_GROUP_DENIED: '该群不在可用白名单内，或已被拒绝名单拦截。',
  ROLE_INVALID: '人格名称不能重复，仅可使用字母、数字、横线和下划线；请检查正文、字数与人格数量。'
};
// Never display an arbitrary provider error, model response or tool argument in Settings.
function describeCode(code) {
  if (typeof code !== 'string') return;
  if (Object.hasOwn(codes, code)) return codes[code];
  const match = /^MODEL_HTTP_([1-5]\d{2})$/.exec(code);
  if (!match) return;
  const status = Number(match[1]);
  const advice = status === 401 ? '认证失败，请检查当前账号的模型密钥。'
    : status === 402 ? '请检查服务商账户的余额和计费状态。'
    : status === 403 ? '访问被拒绝，请检查模型权限和服务商策略。'
    : status === 404 ? '找不到接口或模型，请检查地址和模型名称。'
    : status === 408 || status === 504 ? '服务响应超时，请稍后再试。'
    : status === 429 ? '请求受限，请检查服务商配额或稍后再试。'
    : status === 413 ? '请求过大，请缩短输入或人格。'
    : status === 400 || status === 422 ? '请求未被接受，请检查模型名称和工具兼容性。'
    : status >= 500 ? '服务端异常，请稍后再试。' : '请检查接口地址和服务状态。';
  return '模型接口返回 HTTP ' + status + '：' + advice;
}
const autoGroup = '9900009901';
const autoPhases = {
  calibrating: '自动回复 · 等待本号校准', waiting: '自动回复 · 运行中，等待真实 @', drafting: '自动回复 · 模型处理中', sending: '自动回复 · 等待 QQ 回执'
};
const voicePhases = {
  wait_sample:'第 1 步：请用另一个账号在本群录一条 1–10 秒的新语音，只说「苹果香蕉」。',
  manual:'第 2 步：在机器人 QQ 上右键这条语音，点一次「转文字」。正在等 QQ 回调和识别结果。',
  confirm_sample:'第 3 步：已识别「苹果香蕉」。核对 QQ 显示后点下方的「确认语音校准」。',
  wait_metadata:'已收到语音，正在等 QQ 补齐本条语音的信息。不要手动点转文字。',
  wait_trial:'第 4 步：用刚才的另一个账号重新录一条 1–10 秒语音，只说「蓝天白云」。不要手动转文字。',
  wait_cache:'语音已收到，正在等 QQ 缓存写完（最多 8 秒）。请勿手动点转文字或重发。',
  wait_callback:'已提交 1 次，QQ 返回了未识别的通知。仍在原时限内等正式回调和转写，请勿手动转换。',
  wait_text:'QQ 已返回成功，正在等待同一条语音的文字更新。',
  converting:'QQ 正在转文字，请勿手动转换或重发。',
  passed:'自检通过：已核对两条测试语音及 QQ 自动转写回执。未请求模型，机器人未发群。',
  active:'语音已就绪：新语音由 QQ 转文字，Agent 判断是否需要用文字回复。'
};
const voiceReasons = {
  expired:'回执过期',manual_timeout:'未看到本条语音的手动转文字操作',no_wire:'未观察到 QQ 转写请求',no_callback:'未收到 QQ 转写回调',no_text:'未收到这条语音的文字更新',
  native_exception:'QQ 原生转写接口返回异常，已停止本次转换',native_argument:'QQ 原生接口报告转写参数或类型异常',
  native_file:'QQ 原生接口报告语音文件访问异常',native_missing:'QQ 原生接口报告缺少转写参数或字段',
  profile_changed:'本账号的语音校准记录已变更，本条不再处理',
  native_metadata_changed:'当前语音的扩展字段与手动样本不符，未提交转写',
  callback_error:'QQ 返回了转写错误',text_without_ack:'收到文字但未取得明确的成功回调，本次不算通过',
  callback_failed:'QQ 转写返回非零结果',callback_unrecognized:'QQ 回调中没有可核验的数字结果',request_shape:'QQ 转写请求结构不符',
  cache_no_path:'QQ 未提供这条语音的缓存路径',cache_missing:'等待 QQ 语音文件超时，未提交转写',
  cache_busy:'语音缓存仍被占用，未提交转写',cache_size:'语音缓存大小与消息声明不符，未提交转写',
  cache_unstable:'语音缓存尚未稳定，未提交转写',cache_unsafe:'无法核对语音缓存路径或文件类型',
  cache_changed:'等待领取期间语音文件已变化，未提交转写',
  ptt_shape:'QQ 语音元素结构异常',ptt_field_limit:'语音字段数量异常',ptt_accessor:'语音字段不可直接读取',
  ptt_element_id:'缺少有效的语音元素编号',ptt_mixed:'语音中还包含其他消息元素，请只发一条新录音',
  ptt_filename:'QQ 语音文件名格式不匹配',ptt_path:'语音路径不在允许的 QQ 缓存范围内',ptt_cache_root:'未识别本机 QQ 缓存根目录',
  ptt_duration:'时长信息缺失或超限，测试时请录 3–5 秒',ptt_size:'文件大小信息缺失或超限',
  ptt_uuid:'QQ 未提供有效的语音文件标识',ptt_digest:'QQ 未提供有效的语音摘要',ptt_text:'转写字段格式异常',
  ptt_folder_changed:'语音缓存目录与手动校准不一致',
  template_changed:'新语音与校准结构不一致',wrong_target:'语音身份不符',reused_sample:'请重新录制不同的第二条语音',
  conflicting_text:'同条语音出现不同结果',wrong_sample:'第一条未识别为「苹果香蕉」',wrong_trial:'第二条未识别为「蓝天白云」',
  interference:'同一条语音被重复或手动转换',wire_mismatch:'实际请求与所选语音不符',unclaimed:'QQ 聊天窗口没有领取转写请求，请完整退出后重开',
  dispatch_failed:'未能提交给 QQ',calibration_timeout:'语音校准超过 5 分钟',voice_capacity:'本轮语音去重记录已满'
};
const autoPhaseText = b => b?.options?.voiceTest ? (b.phase==='calibrating'?'语音自检 · 等待本号校准':'语音自检 · 不调用聊天模型') : b?.options?.ordinary && b.phase === 'waiting' ? '自动回复 · 运行中，接收 @ 和普通文字' : autoPhases[b?.phase];
const pictureLabels = {
  ready:'等待新图',received:'已关联图片，等待提问或处理',waiting_path:'等待 QQ 写入图片路径',loading:'正在读取对应的 QQ 图片',
  original_ready:'已准备原图预览',thumbnail_ready:'已准备缩略图',model_returned:'模型已返回，需核对内容',
  IMAGE_BINDING:'无法确认图片属于本轮消息，未上传',IMAGE_NO_PATH:'未取得本条图片路径，请在 QQ 打开图片后再问',
  IMAGE_CACHE_MISSING:'QQ 图片尚未下载，请打开图片后再问',IMAGE_EXPIRED:'图片关联已过期，请重新发图',
  IMAGE_SIZE:'图片数量、大小或尺寸超限',IMAGE_FORMAT:'图片不是可处理的静态 JPEG 或 PNG',
  MODEL_VISION_TRUNCATED:'识图输出被截断，本条未发送，已继续监听',
  IMAGE_PROVIDER_REJECTED:'接口未接受图片，请做识图自检或换支持视觉的模型', IMAGE_RESPONSE_FAILED:'模型未返回有效识图结果',
  IMAGE_HOST_UNAVAILABLE:'当前 QQ 无法处理图片'
};
const autoResults = {
  sticker_failed:'表情未确认，请在表情包页核对，未重试',
  voice_passed:'语音自检通过，测试已结束', voice_failed:'语音自检未通过，测试已结束',
  image_skipped:'已跳过本次识图，仍可接收新消息',
  shared_note_changed:'共享笔记已变化或暂时无法复核，已跳过这次回复，继续接收消息',
  ordinary_thinking: '正在判断是否参与普通群聊', ordinary_ignore: '已收到普通文字，Agent 选择旁听', ordinary_invalid: '普通文字的答复不合规，未发送',
  calibrating: '等待校准', waiting_proofs: '已看到校准请求，等待 QQ 回调和回显',
  waiting_echo: '校准回调成功，等待本号回显', waiting_callback: '已看到本号回显，等待 QQ 回调', ready: '已校准', thinking: '正在生成回复', sending: '正在核对发送结果', confirmed: '已核对本机 QQ 回调和回显，不代表对方已收到',
  stopped: '已手动停止', calibration_failed: '校准未通过，请重新开启',
  callback_failed: 'QQ 发送失败，未重发', unconfirmed: '未确认是否发出，请查看群消息，勿重复发送',
  model_failed: '模型请求失败，未重试', cooldown: '频率受限，已跳过', cancelled: '已取消', invalid_reply: '回复格式不合规，未发送'
};
const benchLabels = {
  idle: '未开始', calibrating: '等待本号校准', waiting: '等待指定测试消息',
  captured: '已收到 · 未上传', drafting: '正在生成草稿', draft_ready: '草稿已生成 · 插件未发送',
  ignored: '旁听 · 不生成草稿', draft_failed: '生成草稿未通过 · 未发群',
  wake_skipped: '未命中唤醒条件 · 未请求模型', preview_ready: '分条预览已生成 · 插件未发送'
};
const wakeLabels = { mention: 'QQ 真实 @', simulated: '测试模拟呼叫', keyword: '关键词', review: '人工测试', no_match: '不匹配',
  sleeping: '当前发言者在临时潜水期', next_wake_keyword: '本轮命中临时唤醒关键词' };
const webSourceLabels = { searxng: '独立网页搜索', public_rss: '固定新闻源 RSS', public_https: '公开 HTTPS 摘录' };
function modelCheckResult(result) {
  if (result.replyReady !== true) return '自检未获得合规答复，未发送 QQ 消息。';
  const ready = '模型已生成合规答复，未发群。';
  const trail = result.toolTrail;
  if (!Array.isArray(trail) || trail.length > 2) return ready + '联网结果无法核验。';
  if (!trail.length) return ready + '本次未调用联网工具。';
  const steps = [];
  for (const entry of trail) {
    const { tool, status, source } = entry ?? {};
    let step;
    if (tool === 'web_search') {
      if (status === 'found') step = '搜索已找到结果';
      if (status === 'empty') step = '已搜索，未找到结果';
      if (status === 'failed') step = '搜索失败';
    } else if (tool === 'web_fetch') {
      if (status === 'read') step = '已读取搜索结果网页';
      if (status === 'failed') step = '网页读取失败';
    }
    if (!step) return ready + '联网结果无法核验。';
    const label = typeof source === 'string' && Object.hasOwn(webSourceLabels, source) ? webSourceLabels[source] : '';
    steps.push(step + (label ? '（' + label + '）' : ''));
  }
  return ready + steps.join(' → ') + '。';
}
const styles = `
.longhun-next {padding: clamp(12px, 3vw, 24px); max-width: 820px; margin: 0 auto; font-size: 14px; line-height: 1.55; box-sizing: border-box;}
.longhun-next * {box-sizing: border-box;}
.longhun-next [hidden] {display:none!important;}
.longhun-next h2,.longhun-next h3,.longhun-next p {margin: 0;}
.longhun-next h2 {font-size:22px;}
.longhun-next .lh-sticker-grid {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,200px),1fr));gap:9px;margin-top:8px;}
.longhun-next .lh-sticker-grid>* {min-width:0;}
.longhun-next [data-id="sticker-preview-image"] {display:block;max-width:min(100%,260px);max-height:220px;object-fit:contain;border-radius:8px;}
.longhun-next .lh-sticker-gallery {display:grid;grid-template-columns:repeat(auto-fit,minmax(88px,1fr));gap:8px;}
.longhun-next .lh-sticker-gallery img {display:block;width:100%;height:88px;object-fit:contain;margin-bottom:4px;}
.longhun-next .lh-sticker-gallery button {min-width:0;font-size:12px;overflow-wrap:anywhere;}
.longhun-next [data-id="sticker-status"] {font-weight:600;overflow-wrap:anywhere;}
.longhun-next h3 {font-size:16px;}
.longhun-next .lh-hero,.longhun-next .lh-card {padding:16px; border-radius:12px; border:1px solid color-mix(in srgb,currentColor 17%,transparent); overflow-wrap:anywhere;}
.longhun-next .lh-hero {background:color-mix(in srgb,#3775f2 9%,transparent);}
.longhun-next .lh-card > * + *, .longhun-next .lh-hero > * + * {margin-top:8px;}
.longhun-next .lh-nav,.longhun-next .lh-actions {display:flex; gap:8px; flex-wrap:wrap; margin:12px 0;}
.longhun-next button {font:inherit; color:inherit; padding:7px 12px; border-radius:7px; border:1px solid color-mix(in srgb,currentColor 25%,transparent); background:transparent; cursor:pointer;}
.longhun-next button[data-primary=true],.longhun-next button[aria-pressed=true] {color:white; background:#3268d6; border-color:#3268d6;}
.longhun-next button:disabled {opacity:.52; cursor:default;}
.longhun-next .lh-chip {font-weight:700; color:inherit;}
.longhun-next .lh-muted {opacity:.78;}
.longhun-next pre {margin:0; padding:10px; border-radius:8px; background:color-mix(in srgb,currentColor 6%,transparent); white-space:pre-wrap; overflow-wrap:anywhere;}
.longhun-next .lh-selectable-cue {-webkit-user-select:text!important; user-select:text!important; cursor:text;}
.longhun-next label {display:grid; gap:4px;}
.longhun-next :is(input, select, textarea) {max-width:100%; width:100%; min-height:34px; font:inherit; color:inherit; background:transparent; border:1px solid color-mix(in srgb,currentColor 22%,transparent); border-radius:6px; padding:5px 8px;}
.longhun-next textarea {resize:vertical; min-height:112px;}
.longhun-next button.lh-toggle {display:flex; width:100%; min-height:42px; gap:10px; align-items:center; justify-content:space-between; text-align:left;}
.longhun-next .lh-toggle-label {min-width:0; overflow-wrap:anywhere;}
.longhun-next .lh-toggle-state {flex:none; border-radius:5px; padding:2px 7px; font-size:12px; font-weight:700; background:color-mix(in srgb,currentColor 9%,transparent);}
.longhun-next button.lh-toggle[aria-checked=true] {border-color:#3268d6;}
.longhun-next button.lh-toggle[aria-checked=true] .lh-toggle-state {background:#3268d6; color:white;}
.longhun-next button.lh-toggle:focus-visible {outline:2px solid #3268d6; outline-offset:2px;}
.longhun-next .lh-fold {border:1px solid color-mix(in srgb,currentColor 17%,transparent); border-radius:9px; padding:10px 12px;}
.longhun-next .lh-fold > summary {cursor:pointer; font-weight:650;}
.longhun-next .lh-media {padding:10px; border-radius:8px; border:1px solid color-mix(in srgb,currentColor 15%,transparent);}
.longhun-next .lh-media > * + * {margin-top:7px;}
.longhun-next .lh-sharing {padding:14px; border-radius:10px; background:color-mix(in srgb,#3775f2 6%,transparent);}
.longhun-next .lh-sharing > * + * {margin-top:8px;}
.longhun-next .lh-sharing-line {display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px;}
.longhun-next .lh-sharing-line > :first-child {flex:1 1 170px; min-width:0;}
.longhun-next .lh-sharing-line button {font-size:13px;}
.longhun-next .lh-sharing-entry {border-top:1px solid color-mix(in srgb,currentColor 12%,transparent); padding:8px 0;}
.longhun-next .lh-sharing-entry p {white-space:pre-wrap;}
.longhun-next .lh-sharing label {font-weight:600;}
.longhun-next .lh-sharing input {font-weight:400;}
.longhun-next [data-id="everything-form"] {align-items:flex-end;}
.longhun-next [data-id="everything-local"] {margin-top:16px;}
.longhun-next [data-id="everything-local"] > p {margin:4px 0 8px;}
.longhun-next [data-id="everything-status"]:not(:empty) {font-weight:600; padding:8px; border-left:3px solid #3775f2;}
.longhun-next img.lh-picture {display:block; max-width:100%; max-height:260px; height:auto; width:auto; object-fit:contain; border-radius:6px;}
.longhun-next select option {color:CanvasText; background:Canvas;}
.longhun-next .lh-settings-grid {display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,190px),1fr)); gap:12px; margin:12px 0;}
.longhun-next details > * + * {margin-top:8px;}
.longhun-next .lh-feedback {margin-top:10px; overflow-wrap:anywhere;}
.longhun-next dialog {max-width:min(460px,92vw); padding:18px; border-radius:12px;}
.longhun-next dialog > p {margin:0 0 12px; max-height:min(56vh,26rem); overflow-y:auto; white-space:pre-wrap; overflow-wrap:anywhere;}
`;

export function onSettingWindowCreated(view) {
  mounts.get(view)?.();
  const doc = view.ownerDocument;
  const api = doc.defaultView?.longhunNext;
  const create = (tag, text) => {
    const node = doc.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const button = text => {
    const node = create('button', text);
    node.type = 'button';
    return node;
  };
  const mark = (node, id) => { node.setAttribute('data-id', id); return node; };
  const row = (...nodes) => { const r = create('div'); r.className = 'lh-actions'; r.append(...nodes); return r; };
  const primary = el => el.setAttribute('data-primary', 'true');
  // A real button (the same primitive as Save) instead of depending on QQ's native checkbox styling.
  const check = (id, name) => {
    const control = mark(button(), id);
    control.className = 'lh-toggle';
    control.setAttribute('role', 'switch');
    control.setAttribute('aria-label', name);
    const caption = create('span', name); caption.className = 'lh-toggle-label';
    const indicator = mark(create('span'), id + '-state'); indicator.className = 'lh-toggle-state';
    indicator.setAttribute('aria-hidden', 'true');
    control.append(caption, indicator);
    let value = false;
    const listeners = [];
    Object.defineProperty(control, 'checked', {
      get: () => value,
      set(checked) { value = checked === true; control.setAttribute('aria-checked', String(value)); indicator.textContent = value ? '已开启' : '已关闭'; }
    });
    control.checked = false;
    control.addEventListener('click', () => {
      if (control.disabled) return;
      control.checked = !control.checked;
      for (const notify of listeners) notify();
    });
    return { label: control, input: control, onChange: fn => listeners.push(fn) };
  };
  const field = (caption, type, example) => {
    const label = create('label', caption + ' ');
    const input = create('input');
    input.type = type;
    input.placeholder = example;
    input.autocomplete = 'off';
    label.append(input);
    const line = create('p');
    line.append(label);
    return { line, input };
  };
  const page = create('section');
  page.className = 'longhun-next';
  page.setAttribute('aria-label', '龙魂bot Next 设置');
  const account = mark(create('p'), 'account');
  const config = mark(create('p'), 'config');
  const feedback = mark(create('p'), 'feedback');
  feedback.className = 'lh-feedback';
  feedback.setAttribute('role', 'status');
  const refreshButton = mark(button('刷新状态'), 'refresh');
  const importButton = mark(button('从旧版导入聊天配置'), 'import');
  const testButton = mark(button('测试 Agent 连接（一次）'), 'test');
  const saveButton = button('保存手动配置');
  const startButton = mark(button('开始接收测试'), 'start-reception');
  const liveButton = mark(button('开启群消息人工待审（10 分钟）'), 'start-live-reception');
  const autoButton = mark(button('开启自动回复（仅群 ' + autoGroup + '）'), 'start-auto-reception');
  const autoStickerState=mark(create('p'),'auto-sticker-state');autoStickerState.className='lh-muted';
  const autoPanel = mark(create('section'), 'auto-panel'); autoPanel.className = 'lh-media';
  const autoStatus = mark(create('p'), 'auto-status'); autoStatus.className = 'lh-chip'; autoStatus.setAttribute('role', 'status');
  const autoNote = mark(create('p'), 'auto-note');
  const autoReport = mark(create('p'), 'auto-report'); autoReport.setAttribute('role', 'status');
  const autoFeedback = mark(create('p'), 'auto-feedback'); autoFeedback.setAttribute('role', 'status');
  const checkModel = mark(button('模型自检（不发群）'), 'test-auto-model');
  const modelFeedback = mark(create('p'), 'auto-model-feedback'); modelFeedback.setAttribute('role', 'status');
  const checkVision = mark(button('识图自检（不发群）'),'test-vision-model');
  const checkVoice = mark(button('语音自检（不发群）'),'test-voice-native');
  const stickerOption=check('auto-stickers','本轮允许 Agent 使用表情包');
  const voiceOption = check('auto-voice','QQ 语音识别与文字回复');
  const voiceHint = mark(create('p'),'auto-voice-hint'); voiceHint.className='lh-muted';
  const voiceStatus = mark(create('p'),'auto-voice-status'); voiceStatus.setAttribute('role','status');
  const voiceConfirm = mark(button('确认语音校准'),'confirm-voice');
  const autoActions = row(checkModel, checkVision, checkVoice, autoButton);
  const advancedAuto = mark(create('details'), 'auto-options'); advancedAuto.className = 'lh-fold';
  const ordinaryOption = check('auto-ordinary', '普通群消息也让 Agent 判断是否回复');
  const ordinaryWebOption = check('auto-ordinary-web', '普通消息也允许按需联网');
  const ordinaryHint = mark(create('p'), 'auto-ordinary-hint'); ordinaryHint.className = 'lh-muted';
  const pictureOption = check('auto-pictures','自动识图：图文、@ 配图和先发图再问');
  const soloOption = check('auto-pictures-solo','单独发图也交给 Agent 判断');
  const pictureHint = mark(create('p'),'auto-pictures-hint'); pictureHint.className='lh-muted';
  const pictureStatus = mark(create('p'),'auto-pictures-status'); pictureStatus.setAttribute('role','status');
  const ordinaryCounts = mark(create('p'), 'auto-ordinary-counts'); ordinaryCounts.setAttribute('role', 'status');
  const queueOption = check('auto-queue', '忙时排队，冷却结束后依次处理');
  const memoryOption = check('auto-memory', '使用独立的自动回复记忆');
  const localOption = check('auto-local-tools', '允许已勾选的会话、反馈与记忆工具');
  const autoOptionInfo = mark(create('p'), 'auto-options-info'); autoOptionInfo.className = 'lh-muted';
  const grantedInfo = mark(create('p'), 'auto-grants'); grantedInfo.className = 'lh-muted';
  const sessionInfo = mark(create('p'), 'auto-session-info');
  const usageInfo = mark(create('p'), 'auto-usage'); usageInfo.className = 'lh-muted';
  advancedAuto.append(create('summary', '本次运行选项'), queueOption.label,
    create('p', '最多 8 条，每人 2 条。真实 @ 优先，90 秒过期；普通文字 20 秒过期。停止立即清空。'),
    memoryOption.label, autoOptionInfo, localOption.label,
    create('p', '只开放「二代仿真」已保存的工具。等待续句还要开启排队，记忆、黑话与已确认记录还要开启独立记忆。修改记忆须人工审批。'));
  autoPanel.append(autoStatus, autoNote, ordinaryOption.label, ordinaryWebOption.label, ordinaryHint, pictureOption.label, soloOption.label, pictureHint, voiceOption.label, voiceHint, stickerOption.label, advancedAuto, grantedInfo, autoActions, sessionInfo, autoStickerState, ordinaryCounts, pictureStatus, voiceStatus, voiceConfirm, autoReport, usageInfo, autoFeedback, modelFeedback);
  const runtimeChoices = () => ({ queue: queueOption.input.checked, memory: memoryOption.input.checked, tools: localOption.input.checked,
    ...(stickerOption.input.checked ? {stickers:true}:{}),
    ...(voiceOption.input.checked ? {voice:true} : {}),
    ...(pictureOption.input.checked ? {pictures:true,...(soloOption.input.checked ? {soloPictures:true} : {})} : {}),
    ...(ordinaryOption.input.checked ? {ordinary:true, ...(ordinaryWebOption.input.checked ? {ordinaryWeb:true} : {})} : {}) });
  const nextLiveButton = mark(button('处理下一条'), 'advance-reception');
  const copyDraft = mark(button('复制草稿到剪贴板'), 'copy-draft');
  const stopButton = mark(button('停止并清空'), 'stop-reception');
  const draftButton = mark(button('让二代仿真判断'), 'draft');
  primary(startButton);
  primary(draftButton);
  const endpoint = field('聊天接口地址', 'url', 'https://服务商地址/v1');
  const model = field('模型名称', 'text', '服务商提供的模型 ID');
  const key = field('密钥', 'password', '密钥不回显，也不用发到群里');
  key.input.autocomplete = 'new-password';
  const searchAddress = field('SearXNG 服务地址', 'url', 'https://search.example.org（留空仅查固定来源）');
  mark(searchAddress.input, 'search-index');
  const saveSearchIndex = mark(button('保存独立搜索地址'), 'save-search-index');
  const searchStatus = mark(create('p'), 'search-status');
  const searchPane = create('details'); searchPane.className = 'lh-fold';
  searchPane.append(create('summary', '高级：独立网页搜索（选填）'), searchStatus,
    create('p', '只接受你信任、开启了 JSON 返回的公网 HTTPS SearXNG。不填地址也能读公开链接和查固定 RSS。不需要搜索 Key。'), searchAddress.line, row(saveSearchIndex));
  const details = create('details');
  details.append(create('summary', '手动填写或替换本账号的聊天配置'), endpoint.line, model.line, key.line, saveButton);
  const hero = create('header');
  hero.className = 'lh-hero';
  hero.append(create('h2', '龙魂bot Next'), create('p', 'Pi Agent · 二代仿真'), account, config);
  const benchTab = mark(button('工作台'), 'bench-tab'), configTab = mark(button('连接设置'), 'config-tab');
  const socialTab = mark(button('二代仿真'), 'social-tab');
  const sessionsTab = mark(button('会话与审批'), 'sessions-tab');
  const rolesTab = mark(button('人格与角色'), 'roles-tab');
  const accessTab = mark(button('访问与安全'), 'access-tab');
  const memoryTab = mark(button('记忆与黑话'), 'memory-tab');
  const auditTab = mark(button('审计日志'), 'audit-tab');
  const bench = mark(create('section'), 'workbench'), settings = mark(create('section'), 'connection');
  const social = mark(create('section'), 'chat-behavior');
  const sessions = mark(create('section'), 'sessions'), roles = mark(create('section'), 'roles'), access = mark(create('section'), 'access');
  const memoryPanel = mark(create('section'), 'memory');
  const auditPanel = mark(create('section'), 'audit');
  for (const panel of [bench, settings, social, sessions, roles, access, memoryPanel, auditPanel]) panel.className = 'lh-card';
  const phaseLabel = mark(create('p'), 'reception-phase'); phaseLabel.className = 'lh-chip';
  const instructions = mark(create('p'), 'instructions');
  const cue = mark(create('pre'), 'reception-cue');
  cue.className = 'lh-selectable-cue';
  const copyCalibration = mark(button('复制校准口令'), 'copy-calibration');
  const calibrationFeedback = mark(create('p'), 'calibration-feedback');
  calibrationFeedback.setAttribute('role', 'status');
  const captured = mark(create('pre'), 'captured');
  const draftText = mark(create('pre'), 'draft-text');
  const followupCue = mark(create('pre'), 'followup-cue');
  followupCue.className = 'lh-selectable-cue';
  const wakeInfo = mark(create('p'), 'wake-info');
  const toolInfo = mark(create('p'), 'tool-info');
  const media = mark(create('section'), 'workbench-media'); media.className = 'lh-media';
  const imagePanel = mark(create('div'), 'image-panel'); imagePanel.className = 'lh-media';
  const picture = mark(create('img'), 'image-preview'); picture.className = 'lh-picture'; picture.alt = '本轮将使用的图片预览';
  const pictureInfo = mark(create('p'), 'image-preview-info');
  const chooseImage = mark(create('input'), 'choose-image'); chooseImage.type = 'file'; chooseImage.accept = 'image/jpeg,image/png';
  const chooseLabel = create('label', '本轮识图素材（请主动选择已保存的聊天图片或截图）'); chooseLabel.append(chooseImage);
  const stageImage = mark(button('绑定图片并预览'), 'stage-image');
  const removeImage = mark(button('移除图片'), 'remove-image');
  imagePanel.append(chooseLabel, row(stageImage, removeImage), pictureInfo, picture);
  const voicePanel = mark(create('div'), 'voice-panel'); voicePanel.className = 'lh-media';
  const voiceNote = mark(create('p'), 'voice-note');
  const voiceText = mark(create('pre'), 'voice-transcript');
  const observeVoice = mark(button('开始等待本轮语音'), 'observe-voice');
  voicePanel.append(voiceNote, observeVoice, voiceText);
  media.append(create('h3', '本轮媒体（确认后才可发送给模型）'), imagePanel, voicePanel);
  const voiceFiles = mark(create('input'), 'voice-files'); voiceFiles.type='file'; voiceFiles.accept='.wav'; voiceFiles.multiple=true;
  const voiceFilesLabel=create('label','本轮手动选择 1–12 个 WAV（标准 16 位 PCM）'); voiceFilesLabel.append(voiceFiles);
  const voiceLibrary=mark(create('details'),'voice-library'); voiceLibrary.className='lh-fold';
  const clearVoices=mark(button('清除所选文件'),'clear-voices');
  voiceLibrary.append(create('summary','本轮语音库（可选）'),voiceFilesLabel,
    create('p','文件名会提供给模型，请不要选含私人信息的文件。仅检查标准 44 字节文件头，每个最多 8 MiB、120 秒。不会上传录音、发语音或写入记忆。'),clearVoices);
  let libraryReview = null, approvedReview = null;
  clearVoices.addEventListener('click',()=>{ voiceFiles.value=''; });
  const localFeedback = mark(create('pre'), 'tool-feedback');
  const memoryStatus = mark(create('p'), 'memory-round-status');
  const liveInfo = mark(create('p'), 'live-queue-info');
  const proofInfo = mark(create('p'), 'manual-send-proof');
  const { input: keywordIntake, label: keywordIntakeLabel } = check('live-keywords', '待审队列同时接收设置过的唤醒关键词，不限于 @');
  const { input: avatarPermit, label: avatarPermitLabel } = check('avatar-consent', '仅本轮允许模型查看并分析内置小鲸鱼形象图');
  const workbenchControlsNote = mark(create('p'), 'workbench-controls-note'); workbenchControlsNote.className = 'lh-muted';
  const groupLabel = create('label', '选择测试群（可在「访问与安全」编辑）');
  const group = mark(create('select'), 'test-group'); groupLabel.append(group);
  const summaryPanel = mark(create('section'), 'group-summary');
  summaryPanel.className = 'lh-media';
  const summaryOnly = mark(button('仅开启后台收件（不发群）'), 'start-group-summary');
  const summaryAlso = check('group-summary-also', '本轮人工待审或自动回复同时开启后台收件');
  const summaryInfo = mark(create('p'), 'group-summary-info');
  const summaryNotice = '手动校准后，群友的新纯文字（含未 @）会经本机个人库送到 Everything 服务器，由服务器上的本地小模型归纳。请先取得群内授权。';
  const combinedNotice = '另行开启后台收件。' + summaryNotice + '若启用记忆，真实 @ 的纯文字在无工具时可把同群同一发言人的相关资料交给聊天模型。';
  summaryPanel.append(create('h4', 'Everything · 群聊自动摘要'), create('p', summaryNotice),
    create('p', '先启动个人库并保持设置窗口开启。仅后台收件不需要配置聊天模型，不发群，不读历史或媒体。停止或切号会清空本机队列，已提交的文字需在个人库中管理。'),
    summaryInfo, summaryOnly, summaryAlso.label);
  const manualIntro = mark(create('p', '接收测试和群消息待审仅生成草稿，逐条确认才请求模型。'), 'manual-intro');
  bench.append(create('h3', '白名单群工作台'), groupLabel, summaryPanel, autoPanel, manualIntro,
    phaseLabel, liveInfo, instructions, cue, copyCalibration, calibrationFeedback, wakeInfo, captured, media, voiceLibrary, avatarPermitLabel, followupCue, toolInfo, localFeedback, memoryStatus,
    draftText, proofInfo, keywordIntakeLabel, workbenchControlsNote, row(startButton, liveButton, stopButton, draftButton, copyDraft, nextLiveButton));
  settings.append(create('h3', 'Agent 连接设置'), create('p', '配置按当前登录账号隔离，密钥不回显。'),
    row(importButton, testButton), details);
  const participation = mark(create('select'), 'unaddressed');
  const participationLabel = create('label', '未直接呼叫时');
  for (const [value, name] of [['agent', '让 Agent 判断是否参与'], ['listen', '只旁听，不请求模型']]) {
    const option = create('option', name);
    option.value = value;
    participation.append(option);
  }
  participationLabel.append(participation);
  const numberField = (caption, id, min, max) => {
    const f = field(caption, 'number', min + '–' + max);
    mark(f.input, id);
    Object.assign(f.input, { min: String(min), max: String(max), step: '1', required: true });
    return f;
  };
  const cooldown = numberField('同一发言者冷却（秒）', 'v2-cooldown', 0, 300);
  const perMinute = numberField('每分钟最多请求模型次数', 'v2-per-minute', 1, 12);
  const maxChars = numberField('草稿最大长度', 'v2-max-chars', 40, 300);
  const v2Inputs = [participation, cooldown.input, perMinute.input, maxChars.input];
  const policyGrid = create('div');
  policyGrid.className = 'lh-settings-grid';
  policyGrid.append(participationLabel, cooldown.line, perMinute.line, maxChars.line);
  const saveV2Button = mark(button('保存二代仿真设置'), 'save-social');
  primary(saveV2Button);
  const fold = (id, name, description, ...nodes) => {
    const d = mark(create('details'), id); d.className = 'lh-fold';
    d.append(create('summary', name), create('p', description), ...nodes);
    return d;
  };
  const wakeMode = mark(create('select'), 'wake-mode');
  const wakeModeLabel = create('label', '唤醒模式'); wakeModeLabel.append(wakeMode);
  const mention = check('wake-mention', '允许真实 @ 本号和测试模拟呼叫');
  const setWakeConfig = check('tool-set-wake', '让模型设置本发言者的临时潜水规则（最多 5 分钟）');
  const keywords = field('唤醒关键词（逗号分隔）', 'text', '例如：龙魂，DeepSeek'); mark(keywords.input, 'wake-keywords');
  const stateTool = check('tool-social-state', '查看当前会话状态');
  const waitTool = check('tool-wait', '等待同一发言者的续句');
  const previewTool = check('tool-preview', '预览分条发送（仅本机）');
  const imageTool = check('tool-get-images', '识图：手选图片或本次授权的 QQ 群图');
  const voiceTool = check('tool-voice-text', '语音：QQ 原生转文字（自动模式需本次授权）');
  const promptTool = check('tool-prompt', '查看本轮规则与工具权限');
  const detailTool = check('tool-detail', '查看本轮测试消息详情');
  const feedbackTool = check('tool-feedback-toggle', '提交本轮反馈到工作台');
  const selfImageTool = check('tool-self-image', '小鲸鱼内置形象图（仍需本轮授权）');
  const conversationTools = new Map(Object.entries({ observedRecent: '查看已批准的近期记录或已确认自动问答', observedUnread: '查看未确认的本地消息',
    localAck: '确认本地已读（水位，不改变 QQ 已读）', ownDrafts: '查看本地草稿或已确认自动回复', observedActivity: '查询当前发言者活动计数' })
    .map(([key, label]) => [key, check('tool-' + key, label)]));
  const webSearch = check('tool-web-search', '让模型自行决定是否联网，并从本轮问题选关键词');
  const webFetch = check('tool-web-fetch', '允许读取本轮搜索结果中的一个网页');
  const webReadLink = check('tool-web-link', '允许读取消息里给出的公开网页链接（免密钥）');
  const webFetchHint = mark(create('p', '要读取搜索结果，请先开启上一项。下面的「公开网页链接」可独立开启，不需要搜索服务地址。'), 'web-fetch-hint');
  webFetchHint.className = 'lh-muted';
  const saveWeb = mark(button('保存联网开关'), 'save-web-toggles'); primary(saveWeb);
  const webSettingsState = mark(create('p'), 'web-settings-state');
  webSettingsState.setAttribute('role', 'status');
  const webFeedback = mark(create('p'), 'web-save-feedback');
  webFeedback.setAttribute('role', 'status');
  const memoryTools = new Map(Object.entries({ memoryQuery: '查找已批准事实', memoryAppend: '提交记忆候选', memoryRemove: '建议删除一条事实',
    memoryClear: '建议清除当前会话事实', slangQuery: '查找已批准的用语释义', slangSubmit: '提交用语释义候选' })
    .map(([key, label]) => [key, check('tool-' + key, label)]));
  const waitLimit = numberField('最长等待（秒）', 'wait-seconds', 1, 20);
  const previewParts = numberField('预览最多条数', 'preview-parts', 1, 5);
  const gap = numberField('预览条间隔（毫秒）', 'preview-gap', 0, 10000);
  const saveTooling = mark(button('保存唤醒与工具设置'), 'save-tooling'); primary(saveTooling);
  const toolingInputs = [wakeMode, mention.input, keywords.input, stateTool.input, waitTool.input, previewTool.input,
    imageTool.input, voiceTool.input, promptTool.input, detailTool.input, feedbackTool.input,
    waitLimit.input, previewParts.input, gap.input, webSearch.input, webFetch.input, webReadLink.input, setWakeConfig.input, selfImageTool.input,
    ...[...memoryTools.values(), ...conversationTools.values()].map(x => x.input)];
  function setTooling(tooling) {
    fillOptions(wakeMode, [['review', '接收带口令的测试消息'], ['rules', '只接收匹配唤醒规则的测试消息']], tooling?.wakeMode);
    mention.input.checked = !!tooling?.wakeOnMention;
    keywords.input.value = tooling?.keywords?.join(', ') ?? '';
    stateTool.input.checked = !!tooling?.tools?.socialState;
    waitTool.input.checked = !!tooling?.tools?.waitMessages;
    previewTool.input.checked = !!tooling?.tools?.previewMessage;
    imageTool.input.checked = !!tooling?.tools?.getImages;
    voiceTool.input.checked = !!tooling?.tools?.getVoiceText;
    promptTool.input.checked = !!tooling?.tools?.getPrompt;
    detailTool.input.checked = !!tooling?.tools?.getMessageDetail;
    feedbackTool.input.checked = !!tooling?.tools?.reportFeedback;
    selfImageTool.input.checked = !!tooling?.tools?.getSelfImage;
    for (const [key, field] of conversationTools) field.input.checked = !!tooling?.tools?.[key];
    webSearch.input.checked = !!tooling?.tools?.webSearch;
    webFetch.input.checked = !!tooling?.tools?.webFetch;
    webReadLink.input.checked = !!tooling?.tools?.webReadLink;
    setWakeConfig.input.checked = !!tooling?.tools?.setWakeConfig;
    for (const [key, field] of memoryTools) field.input.checked = !!tooling?.tools?.[key];
    waitLimit.input.value = tooling ? String(tooling.maxWaitSeconds) : '';
    previewParts.input.value = tooling ? String(tooling.maxPreviewParts) : '';
    gap.input.value = tooling ? String(tooling.previewGapMs) : '';
  }
  const basic = fold('v2-basic', '参与与频率', '“只旁听”不会把未 @ 文字交给模型。选择 Agent 判断后，还要在工作台单独允许本次运行接收普通群消息。', policyGrid, row(saveV2Button));
  const changeRuntime = mark(button('暂停二代仿真'), 'toggle-v2-runtime');
  const resetRuntime = mark(button('重置临时状态'), 'reset-v2-runtime');
  const runtimeLabel = mark(create('span'), 'v2-runtime-state'); runtimeLabel.className = 'lh-chip';
  basic.open = true;
  social.append(create('h3', '聊天行为 · 二代仿真'),
    create('p', '按当前账号独立保存。恢复不会自动开始接收消息，也不会自动发送。'), row(changeRuntime, resetRuntime, runtimeLabel),
    basic,
    fold('v2-wake', '唤醒规则', '口令测试需要本轮口令；群消息待审模式只收校准群里真实 @ 本号或你允许的唤醒关键词，不会自动请求模型。', wakeModeLabel, mention.label, keywords.line, setWakeConfig.label),
    fold('v2-tools', '工具开关', '关闭的工具不提供给模型。通常每轮一项工具；搜索后读取结果、读取本地未读后确认水位可两步完成。',
      stateTool.label, waitTool.label, previewTool.label, imageTool.label, voiceTool.label, promptTool.label, detailTool.label, feedbackTool.label, selfImageTool.label),
    fold('v2-wait', '等待工具参数', '人工测试须带续句口令；自动模式需同时启用排队和辅助工具，只合并同一发言者下一条真实 @。', waitLimit.line),
    fold('v2-send-preview', '分条发送预览', '只显示计划，不会向 QQ 发送消息。', previewParts.line, gap.line),
    fold('v2-memory-tools', '记忆与黑话工具', '需先在同级「记忆与黑话」启用本机记忆。所有写入或删除只提交候选，再由你批准。',
      ...[...memoryTools.values()].map(x => x.label)),
    fold('v2-conversation-tools', '本地会话与未读', '人工记录仅本次登录可用；自动模式须另开独立记忆和辅助工具，只看同群同发言者已确认的自动问答，不查 QQ 原生历史或更改已读。',
      ...[...conversationTools.values()].map(x => x.label)),
    fold('v2-web-tools', '联网工具', '开启后可免密钥读公开链接、查固定新闻 RSS。模型可以改写关键词、翻译和读取结果。',
      webSearch.label, webFetch.label, webFetchHint, webReadLink.label, row(saveWeb), webSettingsState, webFeedback, searchPane), row(saveTooling));
  const accountSession = mark(create('p'), 'session-state');
  const pending = mark(create('p'), 'pending-status');
  const pendingText = mark(create('pre'), 'pending-text');
  const sessionDraft = mark(create('pre'), 'session-draft');
  const approve = mark(button('确认并生成判断'), 'approve-review'); primary(approve);
  const discard = mark(button('清除本轮'), 'discard-review');
  sessions.append(create('h3', '当前测试会话'), create('p', '只显示本账号、本设置窗口的测试会话，不读取历史聊天。'),
    accountSession, create('h3', '待审批的模型请求'), pending, pendingText, sessionDraft, row(approve, discard));

  const activeRoleLabel = mark(create('p'), 'active-role');
  const pickRole = mark(create('select'), 'pick-role');
  const pickRoleLabel = create('label', '内置与我的人格'); pickRoleLabel.append(pickRole);
  const roleName = field('人格名称', 'text', '例如：龙魂'); mark(roleName.input, 'role-name'); roleName.input.maxLength = 64;
  const roleContent = mark(create('textarea'), 'role-content'); roleContent.rows = 6; roleContent.maxLength = 20000;
  const roleContentLabel = create('label', '人格提示词（Markdown 纯文本）'); roleContentLabel.append(roleContent);
  const injectLimit = numberField('人格注入上限（字符）', 'role-limit', 1000, 20000);
  const roleLength = mark(create('p'), 'role-length'); roleLength.className = 'lh-muted';
  const roleSource = mark(create('p'), 'role-source'); roleSource.className = 'lh-muted';
  const storeRole = mark(button('保存人格'), 'store-role'); primary(storeRole);
  const copyRole = mark(button('另存为副本'), 'copy-role');
  const activate = mark(button('启用选中人格'), 'activate-role');
  const clearRole = mark(button('取消当前人格'), 'clear-role');
  const deleteRole = mark(button('删除选中人格'), 'delete-role');
  const saveLimit = mark(button('保存注入上限'), 'save-role-limit');
  roles.append(create('h3', '人格与角色'), activeRoleLabel,
    create('p', '人格控制表达风格；二代仿真的判断协议和权限不随人格改变。只有你确认将消息交给模型时，才会一同传送启用的人格。'),
    pickRoleLabel, roleSource, roleName.line, roleContentLabel, roleLength, row(storeRole, copyRole, activate, clearRole, deleteRole), injectLimit.line, saveLimit);

  const whitelist = field('允许的测试群（逗号或空格分隔）', 'text', '9900009901'); mark(whitelist.input, 'allowed-groups');
  const blacklist = field('拒绝的群（优先于白名单）', 'text', '留空表示不额外拒绝'); mark(blacklist.input, 'blocked-groups');
  const accessLabel = mark(create('p'), 'access-status');
  const storeAccess = mark(button('保存访问范围'), 'store-access'); primary(storeAccess);
  access.append(create('h3', '访问与安全'),
    create('p', '按当前 QQ 登录账号独立保存。空白名单拒绝全部；修改后立即停止当前测试和自动回复，不会自动重启。'),
    whitelist.line, blacklist.line, row(storeAccess), accessLabel,
    create('p', '管理操作仅通过 QQ 本机设置窗口。这里不开外部管理服务，不使用额外的控制台令牌。'));
  const memoryEnabled = check('memory-enabled', '启用按发言者隔离的记忆（默认关闭）');
  const memoryBudget = numberField('上下文预算（token 估算）', 'memory-budget', 2048, 1048576);
  const memoryLimit = numberField('当前模型窗口上限（token）', 'memory-model-limit', 2048, 1048576);
  const weightFields = new Map(Object.entries({ recency: '近期', correction: '更正', decision: '决定', task: '待办' })
    .map(([key, label]) => [key, numberField(label + '权重', 'weight-' + key, 0, 10)]));
  const saveMemory = mark(button('保存记忆策略'), 'save-memory-policy'); primary(saveMemory);
  const refreshMemory = mark(button('刷新会话与候选'), 'refresh-memory');
  const removeMemory = mark(button('清除所选会话记忆'), 'erase-memory');
  const policyInfo = mark(create('p'), 'memory-policy-info');
  const archiveSelect = mark(create('select'), 'memory-archive');
  fillOptions(archiveSelect, [['manual', '人工待审'], ['auto', '自动回复（独立，不跨群）']], 'manual');
  const archiveLabel = create('label', '查看记忆库'); archiveLabel.append(archiveSelect);
  const archiveArgs = () => archiveSelect.value === 'auto' ? { archive: 'auto' } : {};
  const scopeSelect = mark(create('select'), 'memory-scope');
  const scopeLabel = create('label', '会话与发言者'); scopeLabel.append(scopeSelect);
  const memorySummary = mark(create('p'), 'memory-summary');
  const facts = mark(create('div'), 'memory-facts');
  const memoryPending = mark(create('div'), 'memory-pending');
  const sharing = mark(create('section'), 'everything-sharing'); sharing.className = 'lh-sharing';
  const sharingLine = (...nodes) => {
    const line = create('div'); line.className = 'lh-sharing-line'; line.append(...nodes); return line;
  };
  const sharingScope = mark(create('p'), 'everything-scope');
  const pinCount = mark(create('span'), 'everything-count'); pinCount.className = 'lh-toggle-state';
  const noteId = field('Everything 笔记编号', 'text', '例如 127');
  mark(noteId.input, 'everything-id');
  Object.assign(noteId.input, { inputMode: 'numeric', maxLength: 16 });
  const pinNote = mark(button('绑定到本会话'), 'everything-pin'); primary(pinNote);
  const pinHint = mark(create('p'), 'everything-hint'); pinHint.className = 'lh-muted';
  const pins = mark(create('div'), 'everything-pins');
  const sharingStatus = mark(create('p'), 'everything-status'); sharingStatus.setAttribute('role', 'status');
  const localFacts = mark(create('section'), 'everything-local');
  localFacts.append(create('strong', '本地事实与用语'),
    create('p', '只可逐条存入已批准的事实。Everything 会标为他人笔记，网页、QQ 私聊和 MCP 均可检索。重复存入会去重，不覆盖更正。删除时需分别处理。'),
    facts);
  sharing.append(sharingLine(create('h3', 'Everything 共享'), pinCount), sharingScope,
    create('p', '先运行 Personal.cmd 连接个人库。在 Everything 新建本人笔记，来源填「龙魂共享」，正文最多 600 字。两端不会自动同步聊天记录。'),
    mark(sharingLine(noteId.line, pinNote), 'everything-form'), pinHint, pins,
    fold('everything-rules', '什么时候会引用笔记？',
      '启用本机记忆后，只有真实 @ 的纯文字消息，且本轮未提供任何工具（含联网、表情和本地工具），才会按相关字词检索。自动回复还需勾选独立记忆。',
      create('p', '每个会话最多绑定 3 条。有反例或待定反馈的笔记不会被引用。笔记更正或删除后，原绑定自动失效。要分享新版本，请先解除旧绑定。')),
    create('p', '只有当前会话的模型会收到命中的笔记内容。群回复可能让全群看到。'),
    sharingStatus, localFacts);
  const shareGroups = field('同一发言者的跨群共享群号（逗号分隔，留空关闭）', 'text', '至少两个已允许的群'); mark(shareGroups.input, 'memory-share');
  const saveSharing = mark(button('保存跨群共享范围'), 'save-memory-sharing');
  const budgetGrid = create('div'); budgetGrid.className = 'lh-settings-grid';
  budgetGrid.append(memoryBudget.line, memoryLimit.line, ...[...weightFields.values()].map(x => x.line));
  const memoryOptions = fold('memory-options', '上下文、预算与摘要权重', '预算按较小的模型窗口生效；50% 触发本机摘录压缩，尽量降到 30%。原始归档保留。',
    memoryEnabled.label, budgetGrid, policyInfo, row(saveMemory));
  memoryOptions.open = true;
  memoryPanel.append(create('h3', '记忆与黑话'),
    create('p', '每个 QQ 登录账号、群、发言者各自隔离。默认不跨群。跨群只允许明确选择的群读取同一发言者的已批准事实，不共享原文、摘要或黑话候选。'),
    memoryOptions,
    archiveLabel, scopeLabel, row(refreshMemory), memorySummary, sharing, memoryPending, shareGroups.line, row(saveSharing, removeMemory));
  const auditRange = mark(create('select'), 'audit-range');
  const auditLabel = create('label', '日期（北京时间）'); auditLabel.append(auditRange);
  fillOptions(auditRange, [['0', '今天'], ['1', '昨天'], ['2', '前天']], '0');
  const auditReload = mark(button('刷新日志'), 'reload-audit');
  const auditNote = mark(create('p'), 'audit-note');
  const auditRows = mark(create('pre'), 'audit-output');
  auditPanel.append(create('h3', '审计日志'),
    create('p', '记录当前账号的设置、测试、审批和工具结果。每天北京时间 00:00 归档，保留今天及前两天。不记密钥、正文、网址或工具参数。'),
    auditLabel, row(auditReload), auditNote, auditRows);
  const stickerTab=mark(button('表情包'),'tab-stickers'),stickPanel=mark(create('section'),'panel-stickers');stickPanel.className='lh-card';
  const stickFlags=Object.entries({enabled:'表情库总开关',collect:'Agent 可收藏新表情',send:'Agent 可发送收藏表情',solo:'允许只发表情，不配文字',vision:'Agent 可查看收藏图像',notes:'Agent 可写本地语义备注',remark:'Agent 可改 QQ 官方备注'}).map(([k,label])=>[k,check(k==='enabled'?'sticker-enabled':'sticker-allow-'+k,label)]);
  const stickLimits=Object.entries({collectMinute:['每分钟收藏',1,6],collectHour:['每小时收藏',1,60],sendMinute:['每分钟发送',1,10],repeatSeconds:['同图冷却（秒）',1,86400]}).map(([k,[label,min,max]])=>{
    const f=field(label+' · '+min+'–'+max,'number','');mark(f.input,'sticker-'+k);f.input.min=String(min);f.input.max=String(max);return [k,f];});
  const sb=(k,text)=>mark(button(text),'sticker-'+k),stickSave=sb('save','保存表情设置'),stickStart=sb('start','开启表情工具箱'),stickStop=sb('stop','停止本轮');
  const stickMessage=mark(create('p'),'sticker-feedback'),stickStatus=mark(create('p'),'sticker-status'),stickSummary=create('p');
  stickStatus.setAttribute('role','status');stickMessage.setAttribute('role','status');stickSummary.className='lh-muted';
  const stickSelect=mark(create('select'),'sticker-select'),stickLabel=create('label','当前账号 · QQ 收藏 / 本轮新图');stickLabel.append(stickSelect);
  const stickFilter=field('检索本页及已加载的收藏','search','名称、情绪、场景'),stickNote=field('备注草稿','text','例如：猫猫震惊 · 难以置信 · 听到离谱消息');
  mark(stickFilter.input,'sticker-filter');mark(stickNote.input,'sticker-draft');stickNote.input.maxLength=64;
  const thumb=mark(create('img'),'sticker-preview-image');thumb.setAttribute('alt','当前表情预览');thumb.hidden=true;
  const gallery=mark(create('div'),'sticker-gallery'),galleryPrev=sb('prev','上一组'),galleryNext=sb('next','下一组'),galleryLoad=sb('load','加载 8 张预览');
  gallery.className='lh-sticker-gallery';let galleryRows=[],galleryOffset=0,gallerySignature='';
  const stickButtons=Object.fromEntries(Object.entries({sync:'刷新 QQ 收藏',more:'加载更多',preview:'预览',suggest:'AI 识别并拟备注',note:'保存本地备注',collect:'收藏到 QQ',send:'发送到本群',learn:'校准官方备注',remark:'写入 QQ 备注'}).map(([k,v])=>[k,sb(k,v)]));
  const stickLayout=create('div');stickLayout.className='lh-sticker-grid';stickLayout.append(...stickFlags.map(([,c])=>c.label));
  const stickNumbers=create('div');stickNumbers.className='lh-sticker-grid';stickNumbers.append(...stickLimits.map(([,f])=>f.line));
  const stickDetails=create('details');stickDetails.className='lh-fold';stickDetails.append(create('summary','频率与同图冷却'),stickNumbers);
  primary(stickSave);primary(stickStart);
  stickPanel.append(create('h3','表情库与使用权限'),create('p','先保存总开关，开启工具箱后回工作台发送本轮群口令。工具箱不自动聊天；收藏、发送、改备注和单图识别均需逐次确认。'),
    stickLayout,stickDetails,create('p','自动模式：在工作台另勾选「本轮允许 Agent 使用表情包」。主动收藏需同时开启识图；单独发来的表情还需开启单图识别。文字回合会提供候选备注，图片仅在授权后交给模型。'),
    row(stickSave,stickStart,stickStop),stickStatus,row(stickButtons.sync,stickButtons.more),stickFilter.line,row(galleryPrev,galleryLoad,galleryNext),gallery,stickLabel,stickSummary,thumb,
    row(stickButtons.preview,stickButtons.suggest),stickNote.line,row(stickButtons.note,stickButtons.collect,stickButtons.send),
    create('p','QQ 官方备注：选中收藏，点校准后 60 秒内到 QQ 收藏页手动修改同一项。核对成功后可写入，最多 20 字。本地备注不修改 QQ。'),
    row(stickButtons.learn,stickButtons.remark),stickMessage);
  let stickSignature=null,stickTicket,selectedSticker,stickRows=[];
  const clearPreview=()=>{thumb.hidden=true;thumb.removeAttribute?.('src');};
  const stickerResults={synced:'已同步 QQ 收藏。',noted:'本地备注已保存。',sent_confirmed:'QQ 回调与同群表情回显均已核对。',collected:'已在 QQ 收藏列表确认新增项。',duplicate:'已收藏或本轮已提交，不重复操作。',remark_calibrated:'官方备注接口已校准。',remark_confirmed:'QQ 备注已回读核对。',unchanged:'备注没有变化。',learning_remark:'请在 60 秒内手动修改选中项的 QQ 官方备注。',incoming:'已收到新图，可在列表中选择。',waiting_original:'等待 QQ 缓存原图。',ready:'等待同步。'};
  function redrawStickers(){
    const ui=state?.workbench,session=ui?.stickers,prefs=state?.stickerSettings,ready=!!state?.ready&&!!prefs,locked=busy||!ready||!!state?.testing;
    if(stickTicket!==state?.ticket){stickTicket=state?.ticket;stickFilter.input.value=stickNote.input.value=stickMessage.textContent='';selectedSticker='';clearPreview();}
    const sig=JSON.stringify([stickTicket,prefs]);if(sig!==stickSignature){stickSignature=sig;for(const [k,c] of stickFlags)c.input.checked=!!prefs?.[k];for(const [k,f] of stickLimits)f.input.value=String(prefs?.[k]??'');}
    stickSave.disabled=locked||ui?.phase!=='idle';for(const [,c] of [...stickFlags,...stickLimits])c.input.disabled=stickSave.disabled;
    stickStart.disabled=stickSave.disabled||!prefs?.enabled||!state?.stickerSupported||!!state?.runtimePaused||!api?.stickerAction;
    stickStop.hidden=!ui?.options?.stickers;stickStop.disabled=!ready;
    const code=session?.last;stickStatus.textContent=!ready?'等待账号登录。':!state.stickerSupported?'该 QQ 版本尚未适配表情接口。':session?
      '群 '+autoGroup+' · 已加载 '+session.items.length+' 项 · '+(stickerResults[code]||describeCode(code)||(session.busy?'等待 QQ 回执…':'本轮已绑定')):
      ui?.options?.stickers?'请回工作台发送本轮校准口令。':prefs.enabled?'已开启，等待绑定聊天窗口。':'本账号未启用表情库。';
    const q=stickFilter.input.value.trim().toLowerCase();stickRows=[...(session?.candidates??[]),...(session?.items??[]).filter(v=>!q||(v.note+' '+v.remark).toLowerCase().includes(q))];
    fillOptions(stickSelect,[['','请选择一项'],...stickRows.map((v,i)=>[v.id,(v.at?'新收 · '+new Date(v.at).toLocaleTimeString()+' · '+(v.isSticker?'表情':'普通图片'):'收藏 '+(i+1)+' · '+(v.note||v.remark||'未备注'))+(v.duplicate?' · 已提交':'')+(!v.available?' · 未缓存':'')])],stickSelect.value);
    const all=stickRows.filter(v=>!v.at&&v.available);
    const signature=JSON.stringify([state?.ticket,session?.updated,q,all.map(r=>[r.id,r.note,r.remark])]);
    if(signature!==gallerySignature){galleryOffset=0;gallery.replaceChildren();gallerySignature=signature;}
    galleryRows=all.slice(galleryOffset,galleryOffset+8);
    galleryLoad.textContent=all.length?'预览第 '+(galleryOffset+1)+'–'+(galleryOffset+galleryRows.length)+' 张 / '+all.length:'暂无已缓存表情';
    const item=stickRows.find(v=>v.id===stickSelect.value);
    if(selectedSticker!==item?.id){selectedSticker=item?.id;clearPreview();stickNote.input.value=item?.note||item?.remark||'';}
    stickSummary.textContent=item?(item.at?'新收项仅保留 90 秒。请预览核对。':'QQ 备注：'+(item.remark||'无')+' · 已确认发送 '+item.used+' 次'+(item.last?' · 上次尝试 '+new Date(item.last).toLocaleString():'')):'';
    const blocked=locked||!session||session.busy||ui.phase!=='waiting';stickSelect.disabled=stickFilter.input.disabled=blocked;stickNote.input.disabled=blocked||!item;
    galleryPrev.disabled=blocked||galleryOffset===0;galleryNext.disabled=blocked||galleryOffset+8>=all.length;
    galleryLoad.disabled=blocked||!galleryRows.length;
    for(const child of gallery.children){child.disabled=blocked;child.setAttribute('aria-pressed',String(child.value===selectedSticker));}
    for(const [k,btn] of Object.entries(stickButtons))btn.disabled=blocked || (k==='more'?!session?.canPage:k==='sync'?false:!item ||
      (['preview','suggest','send','collect'].includes(k)&&!item.available) || (k==='suggest'&&!state.configured) || (k==='collect'?(!item.at||item.duplicate):!!item.at&&!['preview','suggest'].includes(k)) || k==='remark'&&!session.remarkReady);
  }
  stickSelect.addEventListener('change',redrawStickers);stickFilter.input.addEventListener('input',redrawStickers);
  const sheet = create('style', styles);
  const nav = row(benchTab, stickerTab, sessionsTab, rolesTab, socialTab, memoryTab, accessTab, configTab, auditTab, refreshButton);
  page.append(sheet, hero, nav, bench, stickPanel, sessions, roles, social, memoryPanel, access, settings, auditPanel, feedback);
  function tab(name) {
    for (const [key, nav, panel] of [['bench', benchTab, bench],['stickers',stickerTab,stickPanel], ['sessions', sessionsTab, sessions], ['roles', rolesTab, roles],
      ['social', socialTab, social], ['memory', memoryTab, memoryPanel], ['access', accessTab, access], ['config', configTab, settings], ['audit', auditTab, auditPanel]]) {
      panel.hidden = key !== name;
      nav.setAttribute('aria-pressed', String(key === name));
    }
  }
  stickerTab.addEventListener('click',()=>tab('stickers'));
  benchTab.addEventListener('click', () => tab('bench'));
  sessionsTab.addEventListener('click', () => tab('sessions'));
  rolesTab.addEventListener('click', () => tab('roles'));
  accessTab.addEventListener('click', () => tab('access'));
  socialTab.addEventListener('click', () => tab('social'));
  memoryTab.addEventListener('click', () => { tab('memory'); void loadMemory(scopeSelect.value || null); });
  configTab.addEventListener('click', () => tab('config'));
  auditTab.addEventListener('click', () => { tab('audit'); void loadAudit(); });
  auditRange.addEventListener('change', () => void loadAudit());
  auditReload.addEventListener('click', () => void loadAudit());
  tab('bench');

  const dialog = mark(create('dialog'), 'consent');
  const dialogText = create('p');
  const yes = button('确认');
  const no = button('取消');
  dialog.append(dialogText, no, ' ', yes);
  page.append(dialog);
  view.replaceChildren(page);

  let state = null, pendingConsent = null, busy = false, operationEpoch = 0, sequence = 0, liveSequence = 0, dead = false,
    loadedPolicy, loadedTooling, loadedAccess, loadedRoles, roleTicket, loadedSearch, loadedMemory, currentMemory = null, memorySequence = 0, auditSequence = 0,
    avatarReviewId = null, copyingCalibration = false, feedbackCalibration = null, modelCheckTicket, optionTicket;
  const localListen = () => state?.workbench?.directed === false && state?.socialV2?.unaddressed === 'listen';
  function fillOptions(select, entries, value) {
    select.replaceChildren(...entries.map(([id, label]) => { const opt = create('option', label); opt.value = id; return opt; }));
    select.value = entries.some(([id]) => id === value) ? value : entries[0]?.[0] ?? '';
  }
  async function loadAudit() {
    if (dead || !state?.ready || !api?.readAudit) return;
    const ticket = state.ticket, seq = ++auditSequence;
    auditNote.textContent = '正在读取…'; auditRows.textContent = '';
    try {
      const r = await api.readAudit({ ticket, offset: Number(auditRange.value) });
      if (dead || seq !== auditSequence || state?.ticket !== ticket) return;
      if (!r?.ok) { auditNote.textContent = describeCode(r?.code) ?? '日志读取未完成。'; return; }
      const data = r.logs;
      auditNote.textContent = data.day + ' · 最近 ' + data.rows.length + ' 条' +
        (data.failedWrites || data.failedMaintenance ? ' · 有写入或归档失败' : '');
      const labels = { ok: '成功', failed: '失败', observed: '已观察' };
      auditRows.textContent = data.rows.map(row => row.at.slice(11, 23) + '  ' + row.operation + '  ' + (labels[row.status] ?? row.status) +
        (row.code ? '  ' + row.code : '')).join('\n') || '这一天没有记录。';
    } catch { if (!dead && seq === auditSequence) auditNote.textContent = '日志读取未完成。'; }
  }
  let memoryScopes = [], shareTarget = null, shareActions = [];
  const activeTarget = target => !!target && target === shareTarget && target.ticket === state?.ticket &&
    target.archive === archiveSelect.value && target.scopeId === scopeSelect.value && target.scopeId === currentMemory?.id;
  function parseNoteId() {
    const raw = noteId.input.value.trim();
    if (!/^[1-9]\d{0,15}$/.test(raw) || !Number.isSafeInteger(Number(raw))) return null;
    return Number(raw);
  }
  function updateSharing() {
    const enabled = typeof api?.everythingMemory === 'function';
    const locked = !enabled || refreshMemory.disabled || !activeTarget(shareTarget);
    const policyOff = !state?.memory?.policy?.enabled;
    const processing = state?.testing || state?.workbench?.phase === 'drafting';
    const rows = currentMemory?.pins ?? [], full = rows.length >= 3;
    const id = parseNoteId(), duplicate = rows.some(item => item.id === id);
    pinCount.textContent = '已绑定 ' + rows.length + ' / 3';
    noteId.input.disabled = locked || policyOff || processing || full;
    pinNote.disabled = noteId.input.disabled || !id || duplicate;
    for (const { control, action } of shareActions) control.disabled = locked || (action !== 'unpin' && (policyOff || processing));
    pinHint.textContent = !enabled ? '当前宿主未提供 Everything 共享，请更新插件并重新打开 QQ。'
      : !shareTarget ? '请选择记忆库和会话。'
      : policyOff ? '请先启用并保存本机记忆。关闭时仍可解除绑定。'
      : processing ? '正在处理模型请求，请稍后再绑定或存入笔记。'
      : full ? '已绑定 3 条。请先解除一条再添加。'
      : duplicate ? '本会话已绑定该编号。要更新版本，请先解除旧绑定。'
      : !id && noteId.input.value ? '请输入有效的正整数编号。'
      : !rows.length ? '当前会话尚未绑定笔记。' : '';
    pinHint.hidden = !pinHint.textContent;
  }
  function changeSharing(target, request) {
    if (!activeTarget(target) || !api?.everythingMemory || refreshMemory.disabled) return;
    const { action, id } = request;
    const confirmation = action === 'pin'
      ? '绑定 Everything 笔记 #' + id + ' 的当前版本。相关内容可交给本会话的模型，群回复可能让全群看到。'
      : action === 'unpin' ? '解除笔记 #' + id + ' 的绑定。Everything 原笔记会保留。'
      : '把所选事实存为他人笔记，供 Everything 网页、QQ 私聊和 MCP 检索。请确认有权分享。\n' + request.key + ' · ' + request.value;
    return run(async auth => {
      const result = await api.everythingMemory({ ...auth, scopeId: target.scopeId, ...archiveArgs(), ...request });
      if (result?.ok && activeTarget(target)) await loadMemory(target.scopeId);
      return result;
    }, target.label + '\n' + confirmation + (action === 'export' ? '' : ' 变更绑定会停止本轮接收和自动回复。'), result => {
      if (action === 'unpin') return '已解除笔记 #' + id + ' 的绑定。';
      if (!Number.isSafeInteger(result.id) || !Number.isSafeInteger(result.version)) return codes.EVERYTHING_UNKNOWN;
      const record = '#' + result.id + ' · 版本 ' + result.version;
      if (action === 'pin') return '已绑定笔记 ' + record + '。';
      return '已存入 Everything ' + record + '。' + (result.replica === 'pending' ? '备机同步待确认，请勿重复提交。'
        : result.replica === 'confirmed' ? '备机同步已确认。' : '');
    }, sharingStatus, () => activeTarget(target))();
  }
  noteId.input.addEventListener('input', () => { sharingStatus.textContent = ''; updateSharing(); });
  pinNote.addEventListener('click', () => {
    updateSharing();
    if (!pinNote.disabled) return changeSharing(shareTarget, { action: 'pin', id: parseNoteId() });
  });
  function renderSharing() {
    const scope = memoryScopes.find(item => item.id === currentMemory?.id), archive = archiveSelect.value;
    if (!scope || !activeTarget(shareTarget)) {
      noteId.input.value = sharingStatus.textContent = '';
      shareTarget = scope ? { ticket: state.ticket, scopeId: scope.id, archive,
        label: (archive === 'auto' ? '自动回复' : '人工待审') + ' · 群 ' + scope.groupId + ' · ' + scope.senderLabel } : null;
    }
    const target = shareTarget;
    sharingScope.textContent = target?.label ?? '按账号、记忆库、群和发言者分别授权。';
    shareActions = [];
    function entry(label, caption, id, request) {
      const line = sharingLine(label); line.className += ' lh-sharing-entry';
      if (request) {
        const control = mark(button(caption), id);
        control.addEventListener('click', () => changeSharing(target, request));
        shareActions.push({ control, action: request.action }); line.append(control);
      }
      return line;
    }
    const saved = currentMemory?.pins ?? [];
    if (saved.some(item => item.id === parseNoteId())) noteId.input.value = '';
    pins.replaceChildren(...saved.map(({ id, version }) =>
      entry(create('strong', '笔记 #' + id + ' · 版本 ' + version), '解除绑定', 'everything-unpin-' + id, { action: 'unpin', id })));
    pins.hidden = !saved.length;
    const approved = currentMemory?.facts ?? [];
    localFacts.hidden = !approved.length;
    facts.replaceChildren(...approved.map(({ lane, key, value }, index) => {
      const label = create('div');
      label.append(create('strong', (lane === 'fact' ? '事实 · ' : '用语 · ') + key), create('p', value));
      return entry(label, '存入 Everything', 'everything-export-' + index, lane === 'fact' ? { action: 'export', key, value } : null);
    }));
  }
  function renderMemory(view, waitingScope) {
    currentMemory = view?.selected ?? null;
    const list = memoryScopes = view?.scopes ?? [];
    fillOptions(scopeSelect, [['', '选择本账号下的一个会话'], ...list.map(x => [x.id,
      '群 ' + x.groupId + ' · ' + x.senderLabel + (x.pending ? ' · 待审批 ' + x.pending : '')])], currentMemory?.id ?? waitingScope);
    memorySummary.textContent = currentMemory ? '原始归档 ' + currentMemory.episodeCount + ' 组 · 摘录 ' + currentMemory.summaryEntries + ' 条'
      : list.length ? '请选择一个会话。' : '还没有本账号的记忆或候选。';
    renderSharing();
    shareGroups.input.value = currentMemory?.sharedGroups.join(', ') ?? '';
    shareGroups.input.placeholder = currentMemory?.allowedGroups?.join(', ') || '至少两个已允许的群';
    memoryPending.replaceChildren(...(currentMemory?.pending ?? []).map(item => {
      const entry = create('div'); entry.className = 'lh-media';
      const label = item.op === 'clear' ? '清除此会话的事实' : item.op === 'remove' ? '删除：' + item.key : item.key + '：' + item.value;
      const approveMemory = button('批准'), rejectMemory = button('拒绝');
      const scopeId = currentMemory.id, source = archiveArgs();
      for (const [button, decision] of [[approveMemory, 'approve'], [rejectMemory, 'reject']]) button.addEventListener('click',
        run(async args => {
          const result = await api.reviewMemory({ ...args, scopeId, candidateId: item.id, decision, ...source });
          if (result?.ok) await loadMemory(scopeId);
          return result;
        }, '仅处理当前账号和所选发言者的这条候选。' + (decision === 'approve' ? '批准后生效：' : '拒绝：') + label,
        () => decision === 'approve' ? '候选已批准。' : '候选已拒绝。'));
      entry.append(create('p', (item.lane === 'slang' ? '用语候选 · ' : '记忆候选 · ') + label), row(approveMemory, rejectMemory));
      return entry;
    }));
    redraw();
  }
  async function loadMemory(scopeId = null) {
    if (dead || !state?.ready || !state.memory?.available || !api?.viewMemory) return;
    const seq = ++memorySequence, ticket = state.ticket, archive = archiveSelect.value;
    if (currentMemory && scopeId !== currentMemory.id) renderMemory({ scopes: memoryScopes }, scopeId);
    try {
      const result = await api.viewMemory({ ticket, scopeId, ...archiveArgs() });
      if (dead || seq !== memorySequence || state?.ticket !== ticket || archiveSelect.value !== archive) return;
      if (result?.ok) renderMemory(result.view);
      else feedback.textContent = describeCode(result?.code) ?? '记忆读取未完成。';
    } catch { if (!dead && seq === memorySequence) feedback.textContent = '记忆读取未完成。'; }
  }
  function loadRoleEditor() {
    const item = currentBuiltin(pickRole.value) ?? state?.personas?.roles.find(r => r.name === pickRole.value);
    roleName.input.value = item?.name ?? '';
    roleContent.value = item?.content ?? '';
  }
  function currentBuiltin(id) { return state?.builtInPersonas?.find(r => r.id === id); }
  function updateRoleLength() {
    const count = roleContent.value.trim().length, limit = state?.personas?.maxInjectChars;
    const builtIn = currentBuiltin(pickRole.value);
    roleLength.textContent = builtIn ? '原卡 ' + count + ' 字符 · 二代注入 ' + Math.min(limit || builtIn.injectChars, builtIn.injectChars) + ' 字符'
      : count + ' 字符' + (limit && count > limit ? ' · 使用时仅注入前 ' + limit + ' 字符' : '');
  }
  for (const control of [ordinaryOption, ordinaryWebOption, pictureOption, soloOption, voiceOption, queueOption, memoryOption, localOption]) control.onChange(redraw);
  group.addEventListener('change', () => { summaryAlso.input.checked = false; redraw(); });
  pickRole.addEventListener('change', () => { loadRoleEditor(); redraw(); });
  roleContent.addEventListener('input', updateRoleLength);
  const webChoices = () => ({ webSearch: webSearch.input.checked, webFetch: webSearch.input.checked && webFetch.input.checked, webReadLink: webReadLink.input.checked });
  function webChanged() { webFeedback.textContent = ''; redraw(); }
  webSearch.onChange(() => { if (!webSearch.input.checked) webFetch.input.checked = false; webChanged(); });
  webFetch.onChange(webChanged);
  webReadLink.onChange(webChanged);
  conversationTools.get('observedUnread').onChange(() => {
    if (!conversationTools.get('observedUnread').input.checked) conversationTools.get('localAck').input.checked = false;
    redraw();
  });
  function finishConsent(value) {
    const done = pendingConsent;
    pendingConsent = null;
    try { if (dialog.open) dialog.close(); }
    finally { done?.(value); }
  }
  function ask(note) {
    if (typeof dialog.showModal !== 'function') return Promise.resolve(null);
    dialogText.textContent = note;
    return new Promise(resolve => {
      pendingConsent = resolve;
      try { dialog.showModal(); } catch { pendingConsent = null; resolve(null); return; }
      no.focus();
    });
  }
  yes.addEventListener('click', () => finishConsent(true));
  no.addEventListener('click', () => finishConsent(false));
  dialog.addEventListener('cancel', e => { e.preventDefault(); finishConsent(false); });
  dialog.addEventListener('close', () => { if (!dialog.open && pendingConsent) finishConsent(false); });

  function redraw() {
    redrawStickers();
    const ready = !!state?.ok && state.ready, b = state?.workbench, phase = b?.phase || 'idle';
    const v2 = ready && state.socialV2;
    const policySignature = v2 ? JSON.stringify([state.ticket, v2]) : null;
    if (policySignature !== loadedPolicy) {
      loadedPolicy = policySignature;
      participation.value = v2?.unaddressed ?? 'agent';
      cooldown.input.value = v2 ? String(v2.minIntervalSeconds) : '';
      perMinute.input.value = v2 ? String(v2.maxDraftsPerMinute) : '';
      maxChars.input.value = v2 ? String(v2.draftMaxChars) : '';
    }
    saveV2Button.disabled = !v2 || busy || !!state?.testing || phase === 'drafting';
    for (const field of v2Inputs) field.disabled = saveV2Button.disabled;
    const tooling = ready && state.v2Tooling;
    const toolingSignature = tooling ? JSON.stringify([state.ticket, tooling]) : null;
    if (loadedTooling !== toolingSignature) { loadedTooling = toolingSignature; setTooling(tooling); }
    saveTooling.disabled = !tooling || busy || !!state?.testing || phase === 'drafting';
    for (const field of toolingInputs) field.disabled = saveTooling.disabled;
    webFetch.input.disabled = saveTooling.disabled || !webSearch.input.checked;
    conversationTools.get('localAck').input.disabled = saveTooling.disabled || !conversationTools.get('observedUnread').input.checked;
    const dirtyWeb = !!tooling && Object.entries(webChoices()).some(([flag, enabled]) => enabled !== !!tooling.tools?.[flag]);
    saveWeb.disabled = saveTooling.disabled || !dirtyWeb;
    webSettingsState.textContent = !ready ? '账号未就绪，请检查页面顶部的状态。'
      : !tooling ? '尚未读到工具设置，请点「刷新状态」。'
      : phase === 'drafting' || state.testing ? '模型请求正在运行，完成后可修改联网开关。'
      : busy ? '正在处理操作或等待确认。'
      : dirtyWeb ? '开关已修改，还没保存。' : '联网开关已与当前保存的设置一致。';
    const paused = !!state?.runtimePaused, live = b?.reviewMode === 'live', auto = b?.reviewMode === 'auto' && phase !== 'idle';
    changeRuntime.disabled = resetRuntime.disabled = !ready || busy;
    changeRuntime.textContent = paused ? '恢复二代仿真' : '暂停二代仿真';
    runtimeLabel.textContent = ready ? (paused ? '当前状态：已暂停' : '当前状态：待手动开启') : '等待登录';
    if (!paused && live && phase !== 'idle') runtimeLabel.textContent = '当前状态：群消息待审中';
    if (!paused && auto) runtimeLabel.textContent = '当前状态：' + autoPhaseText(b);
    const mem = ready && state.memory;
    const mSignature = mem ? JSON.stringify([state.ticket, mem.policy]) : null;
    if (mSignature !== loadedMemory) {
      loadedMemory = mSignature;
      memoryEnabled.input.checked = !!mem?.policy?.enabled;
      memoryBudget.input.value = mem ? String(mem.policy.budgetTokens) : '';
      memoryLimit.input.value = mem ? String(mem.policy.modelLimitTokens) : '';
      for (const [key, item] of weightFields) item.input.value = mem ? String(mem.policy.weights[key]) : '';
    }
    policyInfo.textContent = mem ? (mem.available ? '有效预算：' + Math.min(mem.policy.budgetTokens, mem.policy.modelLimitTokens) + '。' : '本机 SQLite 不可用。') : '等待当前账号登录。';
    saveMemory.disabled = !mem?.available || busy;
    for (const n of [memoryEnabled.input, memoryBudget.input, memoryLimit.input, ...[...weightFields.values()].map(x => x.input)]) n.disabled = saveMemory.disabled;
    archiveSelect.disabled = scopeSelect.disabled = refreshMemory.disabled = !mem?.available || busy;
    updateSharing();
    shareGroups.line.hidden = saveSharing.hidden = archiveSelect.value === 'auto';
    auditRange.disabled = auditReload.disabled = !ready || busy;
    removeMemory.disabled = !currentMemory || refreshMemory.disabled;
    shareGroups.input.disabled = saveSharing.disabled = saveSharing.hidden || removeMemory.disabled;
    const ac = ready && state.access, role = ready && state.personas;
    const groups = ac ? ac.allowGroups.filter(id => !ac.denyGroups.includes(id)) : [];
    const accessSignature = ac ? JSON.stringify([state.ticket, ac]) : null;
    if (accessSignature !== loadedAccess) {
      summaryAlso.input.checked = false;
      const oldGroup = group.value;
      loadedAccess = accessSignature;
      whitelist.input.value = ac ? ac.allowGroups.join(', ') : '';
      blacklist.input.value = ac ? ac.denyGroups.join(', ') : '';
      fillOptions(group, groups.length ? groups.map(g => [g, g]) : [['', '没有可用的测试群']], oldGroup);
    }
    group.disabled = busy || !ready || !groups.length || phase !== 'idle';
    if (groups.includes(b?.groupId)) group.value = b.groupId;
    accessLabel.textContent = ac ? '可用测试群：' + groups.length + ' 个。凭据加密：' + (state.encryptionAvailable ? '可用' : '不可用') : '等待登录。';
    storeAccess.disabled = whitelist.input.disabled = blacklist.input.disabled = !ac || busy;
    const builtIns = ready ? state.builtInPersonas ?? [] : [];
    const roleSignature = role ? JSON.stringify([state.ticket, role, builtIns.map(r => r.id)]) : null;
    if (roleSignature !== loadedRoles) {
      const selected = role && roleTicket === state.ticket ? pickRole.value : role?.active;
      loadedRoles = roleSignature;
      roleTicket = role ? state.ticket : undefined;
      fillOptions(pickRole, [['', '新建人格'], ...builtIns.map(r => [r.id, r.name + '（内置）']),
        ...(role ? role.roles.map(r => [r.name, r.name]) : [])], selected);
      injectLimit.input.value = role ? String(role.maxInjectChars) : '';
      loadRoleEditor();
    }
    const canEdit = !!role && !busy && !state.testing;
    const selected = canEdit && role.roles.some(r => r.name === pickRole.value);
    const selectedBuiltin = currentBuiltin(pickRole.value), activeBuiltin = currentBuiltin(role?.active);
    activeRoleLabel.textContent = role?.active ? '已启用：' + (activeBuiltin ? activeBuiltin.name + '（内置）' : role.active) : '未启用人格。';
    roleSource.textContent = selectedBuiltin ? 'QQBridge 原版内置卡（只读）。使用时由宿主管理工具和发言；需要编辑请另存副本。' : '';
    roleSource.hidden = !roleSource.textContent;
    roleName.input.readOnly = roleContent.readOnly = !!selectedBuiltin;
    updateRoleLength();
    for (const n of [pickRole, roleName.input, roleContent, injectLimit.input, saveLimit]) n.disabled = !canEdit;
    storeRole.disabled = !canEdit || !!selectedBuiltin;
    deleteRole.disabled = !selected;
    copyRole.disabled = activate.disabled = !canEdit || !(selected || selectedBuiltin);
    clearRole.disabled = !canEdit || !role.active;
    account.textContent = !api ? '新版宿主未加载。'
      : ready ? '当前账号：' + state.accountLabel
      : state?.ok === false ? describeCode(state.code) ?? '未能读取设置状态。' : '等待当前 QQ 账号登录。';
    config.textContent = ready && state.configured
      ? '已配置：' + state.modelId + ' · ' + state.endpointOrigin
      : '尚未配置模型连接。';
    refreshButton.disabled = !api || busy;
    importButton.disabled = !ready || busy || state.configured || !state.encryptionAvailable || state.testing;
    testButton.disabled = !ready || busy || auto || !state.configured || state.testing;
    saveButton.disabled = !ready || busy || !state.encryptionAvailable || state.testing;
    const indexSignature = ready ? JSON.stringify([state.ticket, state.search?.endpoint ?? '']) : '';
    if (loadedSearch !== indexSignature) { loadedSearch = indexSignature; searchAddress.input.value = ready ? state.search?.endpoint ?? '' : ''; }
    saveSearchIndex.disabled = searchAddress.input.disabled = !ready || busy;
    searchStatus.textContent = state?.search?.configured ? '已配置通用网页搜索地址，使用时才连接。'
      : state?.search?.invalid ? '独立搜索地址无效，当前仅查固定新闻源。' : '未配置通用搜索地址；固定 RSS 和直读链接仍可用。';
    for (const f of [endpoint, model, key]) f.input.disabled = !ready || busy;
    const modelBlock = !ready ? '请先登录 QQ。' : paused ? '请先到「二代仿真」恢复。'
      : busy || state.testing ? '正在处理其他操作，请稍候。' : !b?.phase ? '工作台状态未就绪，请刷新。'
      : phase !== 'idle' ? '请先停止当前测试。'
      : !state.configured ? '请先到「连接设置」配置模型。'
      : !groups.includes(autoGroup) ? '测试群 ' + autoGroup + ' 未获允许，请检查「访问与安全」。'
      : '';
    if (optionTicket !== state?.ticket || phase !== 'idle' || !state?.groupSummarySupported) summaryAlso.input.checked = false;
    if (optionTicket !== state?.ticket || auto) {
      optionTicket = state?.ticket;
      for (const control of [ordinaryOption, ordinaryWebOption, pictureOption, soloOption, voiceOption, stickerOption, queueOption, memoryOption, localOption]) control.input.checked = false;
    }
    stickerOption.label.hidden=auto || !state?.stickerSettings?.enabled;
    stickerOption.input.disabled=auto||!state?.stickerSupported||!state?.stickerSettings?.enabled||!!modelBlock;
    if(stickerOption.input.disabled)stickerOption.input.checked=false;
    advancedAuto.hidden = auto;
    const plainSupported = state?.automaticPolicy?.ordinary === true;
    const canConsider = plainSupported && v2?.unaddressed === 'agent';
    if (!canConsider) ordinaryOption.input.checked = false;
    ordinaryOption.label.hidden = auto || !plainSupported;
    ordinaryOption.input.disabled = !!modelBlock || auto || !canConsider || group.value !== autoGroup;
    const allowPlainWeb = state?.automaticPolicy?.ordinaryWeb === true && ordinaryOption.input.checked;
    const webSaved = !!(tooling?.tools?.webSearch || tooling?.tools?.webReadLink);
    ordinaryWebOption.label.hidden = !allowPlainWeb || auto;
    ordinaryWebOption.input.disabled = !allowPlainWeb || ordinaryOption.input.disabled || !webSaved;
    if (!allowPlainWeb || !webSaved) ordinaryWebOption.input.checked = false;
    ordinaryHint.hidden = auto || !plainSupported;
    const webHint = !webSaved ? '要联网，请在「二代仿真 → 联网工具」开启并保存搜索或链接读取。'
      : !ordinaryWebOption.input.checked ? '普通文字不联网搜索；需要搜索请开启上方联网开关。'
      : !tooling.tools.webSearch ? '仅可读消息中的公开链接；搜索开关尚未开启。'
      : state.search?.configured ? '普通文字可按需用已配置的搜索服务。' : '普通文字可按需查固定新闻源 RSS，不是全网搜索。';
    ordinaryHint.textContent = !canConsider ? codes.AUTO_ORDINARY_BLOCKED : ordinaryOption.input.checked
      ? '本群未 @ 文字会交给聊天模型判断，即使旁听也可能计费。' + webHint
      : '关闭时只有真实 @ 才能触发回复。开启后，Agent 可以接话，也可以保持安静。';
    const hostVoice=state?.automaticPolicy?.voice===true;
    const hasVoice=hostVoice && tooling?.tools?.getVoiceText===true;
    voiceOption.label.hidden=voiceHint.hidden=auto || !hostVoice;
    voiceOption.input.disabled=auto || !!modelBlock || !hasVoice || !ordinaryOption.input.checked || group.value!==autoGroup;
    if(!hasVoice || !ordinaryOption.input.checked)voiceOption.input.checked=false;
    const calibration=state?.automaticPolicy?.voiceCalibration;
    const reusable=calibration==='ready';
    checkVoice.textContent=reusable?'重新校准语音（不发群）':'语音自检（不发群）';
    voiceHint.textContent=!hasVoice?'请先在「二代仿真 → 工具开关」开启并保存 QQ 原生转文字。'
      : (reusable?'本账号语音已校准。勾选后发送本轮群口令即可，无需再录测试语音。'
        : calibration==='stale'?'语音校准已失效，请重新进行两条语音自检。'
        : calibration==='unavailable'?'未识别 QQ 完整版本，本轮需要两条语音校准，结果不跨次使用。'
        : '本账号首次使用需校准两条语音，通过后自动保存。')+
        (!ordinaryOption.input.checked?'请先勾选「普通群消息也让 Agent 判断是否回复」。':'仅处理 1–60 秒新语音，模型只接收合规转写。');
    const hostPictures=state?.automaticPolicy?.pictures===true;
    const picturesAllowed=hostPictures && tooling?.tools?.getImages===true;
    if(!picturesAllowed) pictureOption.input.checked=false;
    if(!pictureOption.input.checked || !ordinaryOption.input.checked) soloOption.input.checked=false;
    pictureOption.label.hidden=pictureHint.hidden=auto || !hostPictures;
    pictureOption.input.disabled=auto || !!modelBlock || !picturesAllowed || group.value!==autoGroup;
    soloOption.label.hidden=auto || !pictureOption.input.checked || !ordinaryOption.input.checked;
    soloOption.input.disabled=pictureOption.input.disabled || soloOption.label.hidden;
    pictureHint.textContent=!picturesAllowed ? '请先在「二代仿真 → 工具开关」开启识图并保存。'
      : !pictureOption.input.checked ? '开启后会将符合条件的本群新图重编码后交给聊天模型。请先做识图自检。'
      : (ordinaryOption.input.checked ? '未 @ 的看图提问也能识别。' : '未开普通消息时，提问需要真实 @ 本号。') +
        (soloOption.input.checked ? '单独的图片等 6 秒合并追问，无追问也会发送给模型。' : '单独发图只等同一人 90 秒内的看图追问。') + '每条 1–3 张，支持静态 JPEG、PNG。';
    const allowMemory = !!mem?.available && mem.policy?.enabled === true;
    if (!allowMemory) memoryOption.input.checked = false;
    queueOption.input.disabled = localOption.input.disabled = !!modelBlock || auto;
    memoryOption.input.disabled = !!modelBlock || auto || !allowMemory;
    autoOptionInfo.textContent = allowMemory ? '仅在 QQ 本机确认发出后保存普通文字对话，按账号、群和发言者隔离。历史可交给当前模型，不与人工待审或其他群共享。'
      : '请先在「记忆与黑话」启用并保存本机记忆策略。';
    const opts = auto && b.options;
    const grant = opts || runtimeChoices();
    const permissions = ready && state.automaticPolicy;
    if (permissions && tooling) {
      const selected = [...permissions.web, ...(grant.tools ? permissions.local : []),
        ...(grant.tools && grant.queue ? ['waitMessages'] : []), ...(grant.tools && grant.memory ? permissions.memory : [])];
      const count = selected.filter(k => tooling.tools[k]).length;
      const search = tooling.tools.webSearch ? (state.search?.configured ? '通用搜索 + RSS' : '固定 RSS') : '搜索关闭';
      grantedInfo.textContent = '宿主 ' + permissions.version + (grant.ordinary ? ' · @ 消息可用工具开关 ' : ' · 本次可用工具开关 ') + count + ' 项（按消息条件加载） · ' + search +
        (tooling.tools.webReadLink ? ' · 可读用户链接' : '');
    } else grantedInfo.textContent = '';
    grantedInfo.hidden = !grantedInfo.textContent;
    const q = b?.auto;
    sessionInfo.textContent = opts ? [opts.queue ? '排队 ' + q.queued + '/8 · 过期 ' + q.expired + ' · 超额 ' + q.overflow : '忙时跳过',
      opts.memory ? '独立记忆已开启' : '不读写记忆', opts.tools ? '按设置开放辅助工具' : '仅联网工具'].join(' · ') : '';
    if (opts?.ordinary) sessionInfo.textContent += opts.ordinaryWeb ? (tooling?.tools?.webSearch ? ' · 普通消息可按需搜索' : ' · 普通消息仅可读链接') : ' · 普通消息不联网';
    if (opts?.pictures) sessionInfo.textContent += opts.soloPictures ? ' · 自动识图（含单独发图）' : ' · 自动识图（配文或追问）';
    if (b?.waitingFollowup) sessionInfo.textContent += ' · 正在等同一发言者再次 @';
    sessionInfo.hidden = !sessionInfo.textContent;
    const metrics = auto && b.metrics;
    usageInfo.textContent = metrics ? '本次模型请求 ' + metrics.requests + ' 次 · 失败 ' + metrics.failed + ' 次 · ' +
      (metrics.total == null ? '用量未上报' : '已上报 ' + metrics.total + ' tokens（' + metrics.reported + '/' + metrics.requests + ' 次）') +
      (metrics.lastMs == null ? '' : ' · 最近 ' + (metrics.lastMs / 1000).toFixed(2) + ' 秒') : '';
    usageInfo.hidden = !usageInfo.textContent;
    const autoReason = modelBlock || (group.value !== autoGroup ? '请先选择群 ' + autoGroup + '。'
      : !tooling?.wakeOnMention ? codes.AUTO_MENTION_REQUIRED
      : typeof api?.startAutoReception !== 'function' ? codes.AUTO_TRANSPORT_UNAVAILABLE : '');
    checkModel.disabled = auto || !!modelBlock || typeof api?.testAutoModel !== 'function';
    checkVoice.hidden=auto || !hostVoice;
    checkVoice.disabled=auto || !ready || busy || paused || !!state?.testing || phase!=='idle' || !hasVoice || !groups.includes(autoGroup) || group.value!==autoGroup || !api?.startAutoReception;
    checkVision.hidden = auto || !hostPictures; checkVision.disabled = checkModel.disabled || !hostPictures;
    checkModel.hidden = autoActions.hidden = auto;
    if (auto || !ready || state.ticket !== modelCheckTicket) modelFeedback.textContent = '';
    modelCheckTicket = state?.ticket;
    modelFeedback.hidden = !modelFeedback.textContent;
    autoButton.disabled = auto || !!autoReason;
    autoButton.hidden = auto;
    autoStatus.textContent = auto ? autoPhaseText(b) : '自动回复 · 已关闭';
    autoNote.textContent = auto ? '仅群 ' + autoGroup + ' · 校准后持续运行。请保持设置窗口和群聊窗口打开，可随时点「停止并清空」。'
      : autoReason || (grant.ordinary ? '校准后持续运行，回复真实 @，普通文字由 Agent 判断是否参与。' : '校准后持续运行，仅回复真实 @ 本号的文字，不限总条数和运行时长。');
    const summary = auto ? b.auto : ready && phase === 'idle' ? state.autoSummary : null;
    if(opts?.stickers && !opts.stickerTest)sessionInfo.textContent+=' · 表情库 '+(b.stickers?.items?.length??0)+' 项';
    if(opts?.stickerTest){autoStatus.textContent='表情工具箱 · '+(phase==='calibrating'?'等待群口令':'已绑定，不自动聊天');autoNote.textContent='发送群口令后，切回「表情包」页操作。';grantedInfo.hidden=sessionInfo.hidden=usageInfo.hidden=true;}
    if(opts?.voiceTest) {
      autoNote.textContent='仅在群 '+autoGroup+' 验证 QQ 语音转写。保持工作台和群聊开启，机器人不发消息。';
      grantedInfo.hidden=sessionInfo.hidden=usageInfo.hidden=true;
    }
    autoStickerState.hidden=!b?.stickers;
    autoStickerState.textContent=b?.stickers?'表情：'+(stickerResults[b.stickers.last]||describeCode(b.stickers.last)||(b.stickers.busy?'处理中':'已绑定'))+' · 请到「表情包」查看 '+b.stickers.items.length+' 项收藏。':'';
    const voice=summary?.voice;
    voiceStatus.hidden=!voice;
    if(auto && phase==='waiting' && opts?.voice && !opts.voiceTest && voice) {
      if(voice.phase==='failed')autoStatus.textContent='自动回复 · 文字运行中，语音已停止';
      else if(voice.verified)autoStatus.textContent='自动回复 · 文字和语音运行中';
      else autoStatus.textContent='自动回复 · 文字运行中，等待语音校准';
    }
    const skipHint={too_long:'测试语音请控制在 1–10 秒内。',already_converted:'这条已有转写，请新录一条未转文字的语音。',rate_limited:'转写频率受限，本条已跳过。',filtered:'转写含测试口令或敏感标记，未提交。'};
    const voiceHelp=voice?.phase==='failed' ? '语音已停：'+(Object.hasOwn(voiceReasons,voice.reason)?voiceReasons[voice.reason]+(['callback_failed','callback_error'].includes(voice.reason) && Number.isSafeInteger(voice.callbackCode)?'，返回码 '+voice.callbackCode:'')+'（'+voice.reason+'）':'请检查审计日志')+'。没有重试。'
      : !auto && voice?.phase!=='passed' ? '已结束' : voicePhases[voice?.phase];
    voiceStatus.textContent=voice ? (auto?'本轮':'上轮')+'语音：收到 '+voice.received+' · 自动提交 '+voice.submitted+' · 转写确认 '+voice.converted+' · 跳过 '+voice.skipped+'。'+(voiceHelp??'')+(auto && Object.hasOwn(skipHint,voice.last)?skipHint[voice.last]:'') : '';
    if(voice?.needsCalibration)voiceStatus.textContent+=' 请停止本轮后重新进行语音自检。';
    else if(voice?.phase==='failed' && auto)voiceStatus.textContent+=' 请停止本轮后再开启；无须重发旧语音。';
    else if(voice?.restored && auto && voice.phase==='active')voiceStatus.textContent+=' 已沿用本账号校准，可以直接发送新语音。';
    else if(voice?.saved===true && (voice.phase==='passed' || voice.phase==='active'))voiceStatus.textContent+=' 校准已保存到本账号。';
    else if(voice?.saved===false)voiceStatus.textContent+=' 校准未保存，下次仍需校准。';
    voiceConfirm.hidden=!auto || !b?.voiceProof || voice?.phase!=='confirm_sample' || !!b.anotherWindow;
    voiceConfirm.disabled=voiceConfirm.hidden || busy || typeof api?.changeV2Runtime!=='function';
    const pic=summary?.pictures;
    pictureStatus.hidden=!pic;
    pictureStatus.textContent=pic ? (auto?'本轮':'上轮')+'识图：收到 '+pic.received+' 条 · 已取图 '+pic.prepared+' · 模型返回 '+pic.answered+' · 失败 '+pic.failed+' · '+(pictureLabels[pic.last]??'请查看审计日志') : '';
    const counts = summary?.ordinary;
    ordinaryCounts.hidden = !counts;
    ordinaryCounts.textContent = counts ? (auto ? '本轮' : '上轮') + '普通文字：收到 ' + counts.received + ' · 旁听 ' + counts.ignored + ' · 已确认回复 ' + counts.sent : '';
    const until = auto && phase === 'calibrating' && Number.isFinite(b.until) ? new Date(b.until) : null;
    const cutoff = until && Number.isFinite(until.getTime()) ? ' · 校准截止 ' + until.toTimeString().slice(0, 8) : '';
    const detail = describeCode(summary?.detailCode);
    autoReport.textContent = summary ? (auto ? '本轮' : '上轮') + '已确认 ' + summary.sent + ' 条 · 跳过 ' + summary.skipped + ' 条 · ' +
      (Object.hasOwn(autoResults, summary.lastCode) ? autoResults[summary.lastCode] : '请查看审计日志') + cutoff +
      (detail ? '。' + detail : '') : '';
    autoReport.hidden = !autoReport.textContent;
    if (auto) autoFeedback.textContent = '';
    autoFeedback.hidden = !autoFeedback.textContent;
    const intake = b?.groupSummary, only = intake?.mode === 'only';
    summaryPanel.hidden = !state?.groupSummarySupported;
    summaryOnly.hidden = summaryAlso.label.hidden = phase !== 'idle';
    const stages = { calibrating: '等待校准', ready: '已校准，正在收件', pending: '等待摘要', processing: '正在摘要', done: '摘要完成',
      replica: '备机未确认', offline: '未确认收件，请检查个人库连接', invalid: '服务返回异常', rejected: '服务器拒绝收件',
      skipped: '服务器已跳过', failed: '摘要失败', expired: '排队过期', overflow: '队列已满', revoked: '权限已失效' };
    summaryInfo.textContent = intake ? '群 ' + b.groupId + ' · ' + (Object.hasOwn(stages, intake.last) ? stages[intake.last] : '请检查连接') +
      ' · 已收件 ' + intake.accepted + ' · 排队 ' + intake.queued + ' · 重复 ' + intake.duplicate +
      ' · 丢弃 ' + intake.dropped + ' · 失败或未确认 ' + intake.failed + (intake.replicaPending ? ' · 备机未确认 ' + intake.replicaPending : '') : '后台收件未开启。';
    autoPanel.hidden = only;
    for (const n of [manualIntro, keywordIntakeLabel, startButton, liveButton, draftButton, workbenchControlsNote, approve]) n.hidden = auto || only;
    phaseLabel.hidden = auto;
    phaseLabel.textContent = only && phase === 'waiting' ? '已校准 · 仅后台收件' : auto ? autoPhaseText(b) : live && phase === 'waiting' ? '已校准 · 等待群里的 @ 消息' : benchLabels[phase] || benchLabels.idle;
    liveInfo.textContent = live ? '群 ' + b.groupId + ' · 还有 ' + b.queueCount + ' 条排队' +
      (b.droppedCount ? ' · 已丢弃 ' + b.droppedCount + ' 条超限或过期消息' : '') : '';
    liveInfo.hidden = !live || only;
    instructions.textContent = auto && b.anotherWindow ? '自动回复正在另一个设置窗口运行。请回到原窗口校准，或在这里停止。'
      : auto ? (phase === 'calibrating' ? (b.auto?.lastCode === 'calibrating'
        ? '请用当前登录的机器人账号，在群 ' + autoGroup + ' 手动发送下方完整校准口令。'
        : '正在核对本轮校准，请勿重复发送口令。')
      : phase === 'waiting' ? (opts?.ordinary ? '请让其他群友直接发一句普通文字，无需 @。可通过普通文字计数区分旁听与未接收。' : '请让另一位群友用 QQ 的 @ 功能选中本号，单独 @ 也可以。')
      : phase === 'drafting' ? (b.auto?.lastCode === 'ordinary_thinking' ? '已收到普通文字，正在判断是否接话。' : '当前模型正在处理这条 @ 消息，成功后自动回复。') : '正在核对 QQ 发送结果。已提交的消息无法通过停止撤回。')
      : phase === 'calibrating' ? '请用当前登录的机器人账号，在测试群手动发下面整条校准口令。'
      : only ? '本轮只收群友新发的纯文字，无需 @。不生成草稿，不发送消息。'
      : phase === 'waiting' ? (live ? '请在此白名单群真实 @ 本号。' + (b.includeKeywords ? '也可以发已配置的唤醒关键词。' : '')
        : '请用另一个账号在同一个群发下面这行。可同时真实 @ 本号，或在正文前加“呼叫 ”模拟。')
      : phase === 'captured' ? (localListen() ? '当前设置为未呼叫时只旁听，不会请求模型。'
        : '先核对下面的消息。确认后，才会把这条文字交给当前账号的模型。')
      : phase === 'ignored' ? '这条消息选择旁听，没有发给群友。'
      : phase === 'draft_ready' ? '下面是本机草稿。需要发给群友请自行复制并发送。'
      : phase === 'preview_ready' ? '下面是分条预览。复制时合成一次文本，插件不会在 QQ 发消息。'
      : phase === 'wake_skipped' ? '未触发唤醒，不生成审批。可清空后重试。'
      : phase === 'drafting' ? (b.awaitingFollowup ? '正在等待，请同一发言者现在发送下方续句。' : '模型正在处理本轮测试。')
      : phase === 'draft_failed' ? '这一轮已尝试过，不会自动重试。'
      : '「开始接收测试」仅观察 2 分钟，不影响自动回复。停止会清空本轮文字和草稿。';
    if(opts?.stickerTest && phase!=='calibrating')instructions.textContent='已绑定当前窗口。请打开「表情包」查看收藏和测试操作。';
    if (opts?.voiceTest && phase!=='calibrating' && !b.anotherWindow) instructions.textContent='请按语音栏提示操作，5 分钟内完成。';
    cue.textContent = phase === 'calibrating' ? b.calibration ?? '' : phase === 'waiting' && !live && !auto ? b.prefix + ' 你好' : '';
    cue.hidden = !cue.textContent;
    copyCalibration.hidden = phase !== 'calibrating' || !cue.textContent;
    copyCalibration.disabled = copyCalibration.hidden || copyingCalibration || busy || !api?.copyCalibrationCue;
    if (copyCalibration.hidden || feedbackCalibration !== b?.calibration) calibrationFeedback.textContent = '';
    calibrationFeedback.hidden = !calibrationFeedback.textContent;
    captured.textContent = b?.text ? '收到 ' + b.senderLabel + '：\n' + b.text : '';
    captured.hidden = !captured.textContent;
    wakeInfo.textContent = b?.wakeReason ? '唤醒原因：' + wakeLabels[b.wakeReason] : '';
    wakeInfo.hidden = !wakeInfo.textContent;
    followupCue.textContent = b?.followupCue ? '若模型调用等待工具，同一发言者可发：\n' + b.followupCue + ' 补充文字' : '';
    followupCue.hidden = !followupCue.textContent;
    const toolTrail = b?.toolTrail ?? (b?.toolActivity ? [b.toolActivity] : []);
    toolInfo.textContent = toolTrail.length ? '本轮工具：' + toolTrail.map(x => x.tool + ' · ' + x.status +
      (webSourceLabels[x.source] ? ' · ' + webSourceLabels[x.source] : '') + (x.planned ? ' · 模型改写查询' : '')).join(' → ') : '';
    toolInfo.hidden = !toolInfo.textContent;
    localFeedback.textContent = b?.feedback ? '本机工具反馈：\n' + b.feedback : '';
    localFeedback.hidden = !localFeedback.textContent;
    const mr = b?.memoryReport;
    memoryStatus.textContent = mr ? '记忆估算 ' + (mr.estimate ?? '—') + ' / ' + (mr.budget ?? '—') +
      (mr.compacted ? ' · 已做本机摘录压缩' + (mr.targetMet ? '' : '（未达 30%）') : '') +
      (mr.pending ? ' · 已提交候选' : '') + (mr.archived ? ' · 已归档' : '') + (mr.failed ? ' · 本轮写入失败' : '') : '';
    memoryStatus.hidden = !memoryStatus.textContent;
    const voicePending = ['waiting_audio', 'waiting_transcript'].includes(b?.voiceStatus);
    const mayImage = !auto && phase === 'captured' && !!tooling?.tools?.getImages;
    const selectedReview = !auto && phase==='captured' && !localListen() ? b?.reviewId : null;
    if (libraryReview !== selectedReview) { libraryReview = selectedReview; voiceFiles.value=''; voiceLibrary.open=false; }
    voiceLibrary.hidden = !selectedReview; voiceFiles.disabled = clearVoices.disabled = !selectedReview || busy || paused || voicePending;
    const mayVoice = !auto && phase === 'captured' && !!tooling?.tools?.getVoiceText;
    media.hidden = !mayImage && !mayVoice; imagePanel.hidden = !mayImage; voicePanel.hidden = !mayVoice;
    const hasImage = mayImage && /^data:image\/jpeg;base64,[A-Za-z0-9+/]+={0,2}$/.test(b?.image?.dataUrl ?? '');
    picture.hidden = !hasImage;
    if (hasImage) picture.src = b.image.dataUrl;
    else picture.removeAttribute?.('src');
    pictureInfo.textContent = hasImage ? '将使用这张预览（已去掉原文件元数据）：' + b.image.width + ' × ' + b.image.height : '尚未绑定图片。';
    chooseImage.disabled = !mayImage || busy || voicePending;
    stageImage.disabled = chooseImage.disabled || !chooseImage.files?.length;
    removeImage.disabled = !hasImage || chooseImage.disabled;
    observeVoice.disabled = !mayVoice || busy || voicePending || !!b?.transcript;
    voiceText.textContent = b?.transcript ?? ''; voiceText.hidden = !voiceText.textContent;
    voiceNote.textContent = b?.voiceStatus === 'waiting_audio' ? '请让本轮同一测试发言者，在同群发一条新的语音。'
      : b?.voiceStatus === 'waiting_transcript' ? '已绑定语音。请在 QQ 对这条语音点「转文字」。'
      : b?.voiceStatus === 'ready' ? '已收到 QQ 转写，核对后再决定是否交给模型。'
      : b?.voiceStatus === 'timeout' ? '未在时限内收到匹配的语音转写，可重新开始。'
      : '手动点 QQ 转文字；本工具不读取或上传录音。';
    const preview = (b?.previewParts ?? []).map((p, i) => (i + 1) + '. ' + (p.delayMs ? '（间隔 ' + p.delayMs + 'ms）' : '') + p.text).join('\n');
    draftText.textContent = auto ? '' : b?.draft || preview;
    draftText.hidden = !draftText.textContent;
    const offered = !auto && state?.handoff, proof = !auto && b?.manualProof, proofWaiting = proof?.status === 'awaiting';
    proofInfo.textContent = proofWaiting ? '已复制 · 请自行在同群粘贴并发送（建议等待 1 秒以上）。正在观察本号回显。'
      : proof?.status === 'matched' ? '观察到本号同群同文的 QQ 回显；插件没有发送。'
      : proof?.status === 'expired' ? '没有在时限内看到同文回显，不能据此认定发出。' : '';
    proofInfo.hidden = !proofInfo.textContent;
    copyDraft.hidden = !offered;
    copyDraft.disabled = !offered || busy || paused || proofWaiting;
    nextLiveButton.hidden = !live || !b?.queueHead;
    nextLiveButton.disabled = !live || busy || paused || voicePending || !b?.queueHead;
    nextLiveButton.textContent = phase === 'captured' ? '略过本条' : '处理下一条';
    if (avatarReviewId !== b?.reviewId) { avatarReviewId = b?.reviewId; avatarPermit.checked = false; }
    avatarPermitLabel.hidden = !(state?.avatarEligible && tooling?.tools?.getSelfImage && phase === 'captured');
    avatarPermit.disabled = avatarPermitLabel.hidden || busy || paused;
    startButton.disabled = !ready || busy || paused || !groups.length || phase !== 'idle' || !!state?.testing;
    liveButton.disabled = keywordIntake.disabled = startButton.disabled;
    summaryOnly.disabled = summaryAlso.input.disabled = startButton.disabled || !state?.groupSummarySupported;
    stopButton.disabled = !ready || phase === 'idle';
    draftButton.disabled = auto || !ready || busy || paused || voicePending || phase !== 'captured' || (!state.configured && !localListen()) || !!state.testing;
    workbenchControlsNote.textContent = !ready ? '账号未就绪，请检查页面顶部的状态。'
      : paused ? '二代仿真已暂停；请先到「二代仿真」恢复。'
      : busy || state.testing ? '正在处理当前操作，请完成确认或等待结果。'
      : !groups.length ? '没有允许的测试群，请核对「访问与安全」。'
      : phase === 'captured' && voicePending ? '正在等待语音转写，完成后才能判断。'
      : phase === 'captured' && !state.configured && !localListen() ? '尚未配置模型，请先到「连接设置」。'
      : phase === 'idle' ? '可以开始测试；收到待审消息后才可「让二代仿真判断」。'
      : '当前这轮还在工作台里。如要开始新一轮，请先「停止并清空」。';
    const canReview = !auto && phase === 'captured' && !localListen();
    const pendingCount = (canReview ? 1 : 0) + (live ? b.queueCount : 0);
    sessionsTab.textContent = '会话与审批' + (pendingCount ? ' · ' + pendingCount : '');
    accountSession.textContent = b?.groupId ? '群 ' + b.groupId + ' · ' + phaseLabel.textContent : '暂无测试会话。';
    pending.textContent = opts?.voiceTest ? '语音自检不会生成或发送群回复。' : auto ? '本轮启用了自动回复，无需逐条审批。' : pendingCount ? '当前有 ' + pendingCount + ' 条待处理消息；只审批工作台当前这一条。' : '没有待审批的模型请求。';
    pendingText.textContent = canReview ? b.text : '';
    pendingText.hidden = !pendingText.textContent;
    sessionDraft.textContent = draftText.textContent ? '本机草稿/预览（插件未发送）：\n' + draftText.textContent : '';
    sessionDraft.hidden = !sessionDraft.textContent;
    approve.disabled = !canReview || draftButton.disabled;
    discard.textContent = auto ? '停止并清空' : '清除本轮';
    discard.disabled = stopButton.disabled;
  }

  async function refresh({ accountChanged = false } = {}) {
    if (dead || !api) return;
    if (accountChanged) {
      operationEpoch++;
      finishConsent(false);
      busy = false;
      state = null;
      feedback.textContent = '';
      webFeedback.textContent = autoFeedback.textContent = '';
      for (const f of [endpoint, model, key, searchAddress]) f.input.value = '';
      chooseImage.value = ''; voiceFiles.value=''; approvedReview=null;
      memorySequence++; archiveSelect.value = 'manual';
      renderMemory(null);
      auditSequence++;
      auditNote.textContent = auditRows.textContent = '';
      redraw();
    }
    const seq = ++sequence;
    let next;
    try { next = await api.status(); }
    catch { next = { ok: false, code: 'CONNECTION_HOST_UNAVAILABLE' }; }
    if (dead || seq !== sequence) return;
    if (state?.ticket && next?.ticket !== state.ticket) {
      memorySequence++;
      archiveSelect.value = 'manual';
      renderMemory(null);
    }
    state = next;
    redraw();
  }

  function run(action, note, onSuccess, feedbackTarget = feedback, stillSelected = () => true) {
    return async () => {
      if (!api || !state?.ready || dead || busy) return;
      busy = true;
      const epoch = ++operationEpoch, ticket = state.ticket;
      const current = () => !dead && epoch === operationEpoch && state?.ticket === ticket && stillSelected();
      feedbackTarget.textContent = '';
      redraw();
      try {
        const consent = await ask(typeof note === 'function' ? note() : note);
        if (!current()) return;
        if (consent !== true) {
          feedbackTarget.textContent = consent === null ? '无法打开确认窗口；未执行，请重新打开设置后再试。' : '已取消，未执行。';
          return;
        }
        const result = await action({ ticket, confirm: true });
        if (!current()) return;
        if (!result?.ok) feedbackTarget.textContent = describeCode(result?.code) ?? '操作未完成，请刷新后检查。';
        else feedbackTarget.textContent = onSuccess(result);
      } catch {
        if (current()) feedbackTarget.textContent = '操作未完成，请刷新后检查。';
      } finally {
        if (operationEpoch === epoch) approvedReview=null;
        if (!dead && operationEpoch === epoch) {
          key.input.value = '';
          busy = false;
          redraw();
          await refresh();
        }
      }
    };
  }
  for(const [control,by] of [[galleryPrev,-8],[galleryNext,8]])control.addEventListener('click',()=>{
    if(control.disabled)return;galleryOffset+=by;gallery.replaceChildren();redrawStickers();
  });
  let pageRequest;
  galleryLoad.addEventListener('click',run(value=>api.stickerAction({...value,action:'gallery',ids:pageRequest.ids}),()=>{
    pageRequest={key:gallerySignature,ids:galleryRows.map(v=>v.id)};return '仅在本机核对并预览这一组已缓存的 QQ 表情，不上传给模型。';
  },result=>{
    if(pageRequest.key!==gallerySignature)return '收藏列表已变化，请重新预览。';
    gallery.replaceChildren(...result.images.map(({id,url},i)=>{
      const item=galleryRows.find(r=>r.id===id);const btn=button('');btn.value=id;
      if(typeof url==='string'&&/^data:image\/jpeg;base64,/.test(url)){
        const image=create('img');image.setAttribute('src',url);image.setAttribute('alt','表情 '+(galleryOffset+i+1));btn.append(image);
      }else btn.append(create('span','无预览 · '));
      btn.append(create('span',item?.note||item?.remark||'表情 '+(galleryOffset+i+1)));
      btn.addEventListener('click',()=>{if(!btn.disabled){stickSelect.value=id;redrawStickers();}});return btn;
    }));return '已加载 '+result.images.filter(v=>v.url).length+' 张，点击选中。';
  },stickMessage));
  stickSave.addEventListener('click',run(value=>api.stickerAction({...value,action:'save',config:Object.fromEntries([
    ...stickFlags.map(([k,c])=>[k,c.input.checked]),...stickLimits.map(([k,f])=>[k,Number(f.input.value)])])}),
    '保存当前账号的表情授权和频率。本次不会请求 QQ、上传图片或发消息。',()=> '已保存。',stickMessage));
  stickStart.addEventListener('click',run(value=>api.startAutoReception({...value,groupId:autoGroup,options:{queue:false,tools:false,memory:false,stickers:true,stickerTest:true}}),
    '仅绑定群 '+autoGroup+' 并同步本号 QQ 收藏。群内新图片只保留临时引用，不自动发群或调用模型。',()=>{tab('bench');return '请手动发送工作台的群口令。';},stickMessage));
  stickStop.addEventListener('click',()=>stop());
  const notesFor={sync:'读取当前账号的 QQ 收藏，刷新列表。',more:'读取下一页 QQ 收藏。',preview:'仅在本机预览选中项，不上传。',suggest:'将选中的单张表情预览交给当前模型拟写备注，可能计费。不保存，需另行确认。',
    note:'只保存本地备注，留空表示清除。',send:'将选中的一张真实 QQ 收藏表情发送到群 '+autoGroup+'。请先预览核对。',collect:'把选中的新图加入本号 QQ 收藏，有备注草稿时一并保存为本地备注。',
    learn:'开始后请在 60 秒内到 QQ 手动修改该表情的备注。插件只核对操作和列表，不代改。',remark:'将备注草稿写入这条 QQ 真实收藏，替换原备注。'};
  for(const [action,btn] of Object.entries(stickButtons)){
    let snapshot;
    btn.addEventListener('click',run(value=>api.stickerAction({...value,...snapshot}),()=>{
      snapshot={action,...(['sync','more'].includes(action)?{}:{id:selectedSticker}),...(['note','remark','collect'].includes(action)?{note:stickNote.input.value.trim()}:{})};
      return notesFor[action]+(snapshot.note?' 备注：'+snapshot.note:'');
    },r=>{
      if(action==='preview'&&snapshot.id===selectedSticker&&/^data:image\/jpeg;base64,/.test(r.preview)){thumb.setAttribute('src',r.preview);thumb.hidden=false;return '仅本机预览。';}
      if(action==='suggest'&&snapshot.id===selectedSticker){stickNote.input.value=r.note;return '已拟好，请核对后保存。';}
      return stickerResults[r.status]||'请查看当前状态。';
    },stickMessage));
  }
  refreshButton.addEventListener('click', () => void refresh());
  importButton.addEventListener('click', run(value => api.importLegacy(value),
    '从旧版读取当前账号的聊天接口、模型和密钥，单独加密保存。不会读取其他账号、独立搜索密钥或聊天记忆，也不会请求模型。',
    () => '本账号已导入。可选择单独测试 Agent 连接。'));
  saveButton.addEventListener('click', run(value => api.saveConnection({ ...value, endpoint: endpoint.input.value,
    modelId: model.input.value, key: key.input.value }),
  '保存并替换本账号现有的聊天接口、模型和密钥，不会请求模型。',
  () => '本账号配置已保存。'));
  testButton.addEventListener('click', run(value => api.testConnection(value),
    '经 Pi Agent 向当前服务商发送一条固定测试文本，可能计费。不上传聊天记录、不发 QQ 消息，不自动重试。',
    result => result.matched ? '测试通过：Pi Agent 收到了约定回执。'
      : '服务返回了文字，但不是约定回执，不能记为测试通过。'));
  saveSearchIndex.addEventListener('click', run(value => api.saveSearchIndex({ ...value, endpoint: searchAddress.input.value }),
    '仅保存当前账号信任的搜索地址。允许在获批搜索时向该服务提交本轮关键词，保存不会联网。留空即停用通用搜索，不影响聊天。',
    result => result.search?.configured ? '独立搜索地址已保存。' : '已关闭独立网页搜索；仍可读公开链接和查固定新闻源。'));
  saveV2Button.addEventListener('click', run(value => api.saveSocialV2({ ...value, policy: {
    unaddressed: participation.value, minIntervalSeconds: cooldown.input.value === '' ? null : Number(cooldown.input.value),
    maxDraftsPerMinute: Number(perMinute.input.value), draftMaxChars: Number(maxChars.input.value)
  } }), '保存当前账号的二代仿真设置，不请求模型、不发 QQ 消息。', () => '二代仿真设置已保存。'));
  changeRuntime.addEventListener('click', run(value => api.changeV2Runtime({ ...value, action: state.runtimePaused ? 'resume' : 'pause' }),
    () => state.runtimePaused ? '恢复当前账号的二代仿真权限。不会自动开启群消息待审。'
      : '暂停本账号的群消息接收、自动回复、待审队列与在途模型请求。不会删除持久记忆。',
    result => result.runtimePaused ? '已暂停二代仿真。' : '已恢复，可手动开启群消息待审。'));
  resetRuntime.addEventListener('click', run(value => api.changeV2Runtime({ ...value, action: 'reset' }),
    '清空本次登录的临时队列、草稿、唤醒和本地已读水位。不会删除 QQ 聊天、持久记忆或日志。', () => '临时状态已重置。'));
  saveTooling.addEventListener('click', run(value => api.saveV2Tooling({ ...value, config: {
    wakeMode: wakeMode.value, wakeOnMention: !!mention.input.checked,
    keywords: keywords.input.value.split(/[,，]/).map(s => s.trim()).filter(Boolean), maxWaitSeconds: Number(waitLimit.input.value),
    maxPreviewParts: Number(previewParts.input.value), previewGapMs: gap.input.value === '' ? null : Number(gap.input.value),
    tools: { socialState: !!stateTool.input.checked, waitMessages: !!waitTool.input.checked, previewMessage: !!previewTool.input.checked,
      getImages: !!imageTool.input.checked, getVoiceText: !!voiceTool.input.checked, getPrompt: !!promptTool.input.checked,
      getMessageDetail: !!detailTool.input.checked, reportFeedback: !!feedbackTool.input.checked,
      ...Object.fromEntries([...memoryTools].map(([key, item]) => [key, !!item.input.checked])),
      ...webChoices(), setWakeConfig: !!setWakeConfig.input.checked, getSelfImage: !!selfImageTool.input.checked,
      ...Object.fromEntries([...conversationTools].map(([key, item]) => [key, !!item.input.checked])) }
  } }), '保存当前账号的规则和工具权限；会结束旧测试，不请求模型，也不发送消息。', () => '已保存，下次接收测试生效。'));
  saveWeb.addEventListener('click', run(value => api.saveV2Tooling({ ...value, web: webChoices() }),
    '仅保存当前账号的三个联网开关，不保存其他未提交的编辑。会结束正在进行的测试，但不会立即联网或发送消息。',
    result => {
      if (result.v2Tooling) {
        loadedTooling = JSON.stringify([state.ticket, result.v2Tooling]);
        state = { ...state, v2Tooling: result.v2Tooling };
      }
      return '联网开关已保存。';
    }, webFeedback));
  saveMemory.addEventListener('click', run(value => api.saveMemoryPolicy({ ...value, policy: {
    enabled: !!memoryEnabled.input.checked, budgetTokens: Number(memoryBudget.input.value), modelLimitTokens: Number(memoryLimit.input.value),
    weights: Object.fromEntries([...weightFields].map(([key, item]) => [key, item.input.value === '' ? null : Number(item.input.value)]))
  } }), '应用当前账号的记忆策略。开启后，获批的普通文字测试可能本地归档，下次同一发言者的测试可引用；关闭不删除已有记忆。', () => '记忆策略已保存。'));
  archiveSelect.addEventListener('change', () => {
    memorySequence++; renderMemory(null); void loadMemory(null);
  });
  scopeSelect.addEventListener('change', () => void loadMemory(scopeSelect.value || null));
  refreshMemory.addEventListener('click', () => void loadMemory(scopeSelect.value || null));
  saveSharing.addEventListener('click', run(async value => {
    const scopeId = currentMemory?.id;
    const result = await api.setMemorySharing({ ...value, scopeId, groups: shareGroups.input.value.split(/[,，\s]+/).filter(Boolean) });
    if (result?.ok) await loadMemory(scopeId);
    return result;
  }, '仅让所选发言者的已批准事实在这些已授权群之间可查。留空关闭；原文、摘要和其他人的内容不会共享。', () => '跨群范围已保存。'));
  removeMemory.addEventListener('click', run(async value => {
    const scopeId = currentMemory?.id;
    const result = await api.eraseMemory({ ...value, scopeId, ...archiveArgs() });
    if (result?.ok) await loadMemory(scopeId);
    return result;
  }, '清除所选发言者在这一个会话的事实、候选和本地原始归档，同时解除 Everything 绑定。Everything 个人库、QQ 聊天和其他会话的记录会保留。如需停用跨群共享，请另行关闭。', () => '所选会话的本地记忆已清除。'));
  const splitGroups = text => text.split(/[,，\s]+/).filter(Boolean);
  storeAccess.addEventListener('click', run(value => api.saveAccess({ ...value, config: {
    allowGroups: splitGroups(whitelist.input.value), denyGroups: splitGroups(blacklist.input.value)
  } }), '保存当前账号的允许和拒绝名单，并取消正在进行的测试。不会发送消息。', () => '访问范围已保存。'));
  const roleChange = (mutate, note, success) => run(value => {
    const config = structuredClone(state.personas);
    mutate(config, pickRole.value);
    return api.saveRoles({ ...value, config });
  }, note, () => success);
  const formRole = () => ({ name: roleName.input.value.trim(), content: roleContent.value });
  storeRole.addEventListener('click', roleChange((p, selected) => {
    const updated = formRole();
    const index = p.roles.findIndex(r => r.name === selected);
    if (index < 0) p.roles.push(updated);
    else p.roles.splice(index, 1, updated);
    if (p.active && selected === p.active) p.active = updated.name;
  }, '保存或更新当前账号的人格。不会请求模型；已有待审内容将失效。', '人格已保存。'));
  copyRole.addEventListener('click', roleChange((p, selected) => {
    const builtIn = currentBuiltin(selected);
    if (!builtIn) { p.roles.push(formRole()); return; }
    const base = builtIn.name + '-副本', names = new Set(p.roles.map(x => x.name));
    let name = base;
    for (let i = 2; names.has(name); i++) name = base + i;
    p.roles.push({ name, content: builtIn.content });
  }, () => currentBuiltin(pickRole.value) ? '把内置原卡另存为当前账号的可编辑副本，不改变当前启用的人格。'
    : '以编辑框中的新名称另存一份人格，不更改来源。请确认已填写不同名称。', '人格副本已保存。'));
  activate.addEventListener('click', roleChange((p, selected) => { p.active = selected; },
    '在本账号后续测试中使用已保存的人格。编辑框里的未保存修改不生效。', '人格已启用。'));
  clearRole.addEventListener('click', roleChange(p => { p.active = null; }, '取消启用当前人格，但保留已保存的人格。', '已取消当前人格。'));
  deleteRole.addEventListener('click', roleChange((p, selected) => {
    p.roles = p.roles.filter(r => r.name !== selected);
    if (p.active === selected) p.active = null;
  }, () => '确认删除当前账号中已保存的「' + pickRole.value + '」？此操作不能撤销。', '人格已删除。'));
  saveLimit.addEventListener('click', roleChange(p => { p.maxInjectChars = Number(injectLimit.input.value); },
    '保存人格注入上限。不会修改原始人格正文或请求模型。', '人格注入上限已保存。'));
  startButton.addEventListener('click', run(value => api.startReception({ ...value, groupId: group.value }),
    () => '只在群 ' + group.value + ' 观察本轮口令和下一条指定文字。不请求模型、不发消息、不保存正文。',
    () => '测试已开始，请按工作台的口令操作。'));
  summaryOnly.addEventListener('click', run(value => api.startLiveReception({ ...value, groupId: group.value, includeKeywords: false, groupSummary: 'only' }),
    () => '仅开启群 ' + group.value + ' 的后台收件，不发送消息。' + summaryNotice,
    () => '请用当前 QQ 号发校准口令。校准后开始后台收件。'));
  const intakeOption = () => state?.groupSummarySupported && summaryAlso.input.checked ? { groupSummary: 'also' } : {};
  liveButton.addEventListener('click', run(value => api.startLiveReception({ ...value, groupId: group.value, includeKeywords: !!keywordIntake.checked, ...intakeOption() }),
    () => '手动校准群 ' + group.value + ' 后，仅在这个群等 10 分钟；进入待审的只有真实 @ 本号' +
      (keywordIntake.checked ? '或已配置关键词' : '') + '的普通文字。不会自动回复。' + (intakeOption().groupSummary ? combinedNotice : '进入待审不等于上传。'),
    () => '待审队列已开启，请用当前 QQ 号发校准口令。'));
  checkModel.addEventListener('click', run(value => {
    modelFeedback.hidden = false;
    modelFeedback.textContent = '正在检查模型和联网工具，不会向 QQ 群发消息。';
    return api.testAutoModel(value);
  }, '仅用固定的 AI 新闻问题和已启用的人格测试当前模型，可调用已开启的联网工具读取公开网页。' +
    '最多 4 次模型请求，可能计费。不读取真实群消息，不保存记忆，不发送 QQ 消息，也不会开启自动回复。',
  modelCheckResult, modelFeedback));
  checkVision.addEventListener('click',run(value=>{
    modelFeedback.hidden=false;
    modelFeedback.textContent='正在测试当前模型是否能读图，不会发群。';
    return api.testAutoModel({...value,vision:true});
  },'只发送一张本机随机生成的彩色色块图给当前模型，最多请求一次，使用服务商默认输出额度，按实际用量可能计费。不用群聊照片、聊天记录或人格，不会发群。',
  result=>result.visionCheck===true && result.matched===true ? '识图自检通过：当前接口准确读出了测试图。' : '识图未通过：模型没有准确读出色块，请检查模型是否支持图片输入。',modelFeedback));
  checkVoice.addEventListener('click',run(value=>api.startAutoReception({...value,groupId:autoGroup,
    options:{queue:false,memory:false,tools:false,voice:true,voiceTest:true}}),
    '只验证群 '+autoGroup+' 的两条新语音。通过后仅为本账号保存校准信息；本次始终重新验证。本人先手动发校准口令，另一个账号录「苹果香蕉」，在机器人 QQ 手动转文字一次。确认后只对同一人新录的「蓝天白云」尝试一次自动转写。QQ 可能通过腾讯服务处理语音。机器人不发消息，不调用模型，不保存录音或转写。',
    ()=>'语音自检已启动，请手动发送群校准口令。',autoFeedback));
  let pendingVoiceProof;
  voiceConfirm.addEventListener('click',run(value=>api.changeV2Runtime({...value,action:'confirm_voice',proof:pendingVoiceProof}),()=>{
    pendingVoiceProof=state.workbench?.voiceProof;
    return '已核对机器人 QQ 第一条语音转写为「苹果香蕉」？确认后只自动验证同一账号下一条新录的「蓝天白云」。'+
      (state.workbench?.options?.voiceTest?'验证后结束自检，不发群。':'成功后本群后续语音会交给 QQ 转文字，合规文字交给当前模型判断是否回复。');
  },()=> '请用同一账号新录「蓝天白云」，不要手动转文字。'));
  let consentOptions;
  autoButton.addEventListener('click', run(value => {
    const options = consentOptions;
    return api.startAutoReception({ ...value, groupId: autoGroup, ...intakeOption(), ...(Object.values(options).some(Boolean) ? { options } : {}) });
  }, () => {
    const options = consentOptions = runtimeChoices();
    return '确认开启群 ' + autoGroup + ' 的自动回复？请先打开该群，保持设置窗口开启，本人用当前账号手动发送本轮校准口令。校准后持续运行，不限总条数和运行时长。' +
      (options.ordinary ? '接收本群其他人的真实 @ 和未 @ 普通文字。未 @ 文字也会发给当前聊天模型，由 Agent 判断是否回复，旁听也可能计费。' +
        (options.ordinaryWeb ? '同意普通消息按已保存的联网开关查询公开信息。' +
          (state.v2Tooling.tools.webSearch ? (state.search?.configured ? '公开关键词可提交给配置的搜索服务。' : '搜索范围为固定新闻源 RSS。') : '') +
          (state.v2Tooling.tools.webFetch || state.v2Tooling.tools.webReadLink ? '可按开关读取搜索结果或消息中的公开链接。' : '') +
          '每条最多 4 次模型请求，仍受频率预算限制。' : '普通文字不联网搜索。') : '只处理该群其他人真实 @ 本号的普通文字（含仅 @）。') +
      '@ 消息将自动交给当前模型，使用已配置的人格和已开启的联网工具，可能计费。' +
      (options.queue ? '忙时仅在本机排队，最多 8 条、每人 2 条，真实 @ 优先、90 秒过期。' + (options.ordinary ? '普通文字 20 秒过期。' : '') : '忙时跳过新消息。') +
      (options.pictures ? '允许把本群新收到的静态图片重编码后交给当前模型，识图使用服务商默认输出额度，可能计费。优先原图，也可用 QQ 缩略图。支持图文、同一人 90 秒内的看图提问；不读其他群、历史或记忆，图片不归档。' +
        (options.soloPictures ? '没有提问的单独图片也会在 6 秒后交给模型。' : '没有提问的单独图片不会上传。') : '') +
      (options.stickers?'允许同步本人 QQ 收藏，向模型提供候选标签，按表情页已保存权限使用。'+
        (state.stickerSettings.send?'可自动向本群发送真实收藏表情。':'')+(state.stickerSettings.collect?'可收藏本轮识别的群友表情。':'')+
        (state.stickerSettings.vision?'可将选中的收藏图交给当前模型。':'')+(state.stickerSettings.remark?'可改 QQ 官方备注。':'')+(state.stickerSettings.notes?'可修改本地备注。':''):'')+
      (options.voice ? '允许本群 QQ 原生语音转文字。'+(state.automaticPolicy?.voiceCalibration==='ready'
        ? '本账号语音已校准，群口令确认后直接接收新语音，无需再念测试句。'
        : '请在 5 分钟内完成两条语音校准，测试语音不交给模型。')+
        '群友的新语音可由腾讯处理，仅转写文字交给当前模型判断，可用文字回群，可能计费。不读取或保存录音，转写不归档、不联网检索。' : '') +
      (options.memory ? '使用独立记忆库，将同群同发言者的历史交给当前模型。QQ 回调和回显确认后才归档合规普通文字，不跨群，不含媒体。' : intakeOption().groupSummary ? '不向聊天模型提供记忆。' : options.pictures || options.voice ? '不读写聊天记忆。' : '不读写聊天记忆或媒体。') +
      (intakeOption().groupSummary ? combinedNotice : '') +
      (options.tools ? '允许已保存的辅助工具和本地反馈。记忆或黑话改动仍需审批。' : '') +
      (options.queue && options.tools && state.v2Tooling?.tools.waitMessages ? '模型可以合并同一发言者下一条真实 @，只回答一次。' : '') +
      (options.stickers && state.stickerSettings.send?'机器人可自动发文字和已授权的表情，':'机器人会自动向此群发送纯文字，')+'无需逐条审批，失败不重发，不涉及其他群。可随时点「停止并清空」；关闭设置或切号后需重新开启。';
  }, () => { feedback.textContent = ''; return ''; }, autoFeedback));
  copyCalibration.addEventListener('click', async () => {
    if (dead || copyCalibration.disabled || state?.workbench?.phase !== 'calibrating') return;
    const ticket = state.ticket, calibration = state.workbench.calibration;
    const current = () => !dead && state?.ticket === ticket && state?.workbench?.calibration === calibration;
    copyingCalibration = true;
    feedbackCalibration = calibration;
    calibrationFeedback.textContent = '';
    redraw();
    try {
      const result = await api.copyCalibrationCue({ ticket, calibration, confirm: true });
      if (current()) calibrationFeedback.textContent = result?.ok && result.copied ? '校准口令已复制。请回到选中的群手动粘贴并发送。' :
        describeCode(result?.code) ?? '复制未完成。可以选中上方口令，按 Ctrl+C。';
    } catch {
      if (current()) calibrationFeedback.textContent = '复制未完成。可以选中上方口令，按 Ctrl+C。';
    } finally {
      copyingCalibration = false;
      if (!dead) redraw();
    }
  });
  nextLiveButton.addEventListener('click', run(value => api.advanceReception({ ...value, head: state.workbench?.queueHead }),
    () => state.workbench?.phase === 'captured' ? '略过当前消息，不请求模型，也不发送。'
      : '清除当前草稿和未完成回显，继续检查下一条。', () => '已处理当前队列项。'));
  copyDraft.addEventListener('click', run(value => api.copyDraftHandoff({ ...value, approvalId: state.handoff?.approvalId }),
    () => '仅复制已核对的草稿到本机剪贴板。需本人在群 ' + state.handoff?.groupId + ' 手动粘贴并点击发送。' +
      (state.handoff?.partCount > 1 ? '预览的多条将合在一次复制中，不是 QQ 分批发送。' : ''),
    result => result.observing ? '已复制，尚未发送。' : '已复制，插件没有发送，也没有拿到可观察的 QQ 回显。'));
  chooseImage.addEventListener('change', () => redraw());
  stageImage.addEventListener('click', run(async value => {
    const file = chooseImage.files?.[0], reviewId = state.workbench?.reviewId;
    if (!file || file.size > 6 * 1024 * 1024) return { ok: false, code: 'IMAGE_SIZE' };
    const bytes = new Uint8Array(await file.arrayBuffer());
    chooseImage.value = '';
    return api.stageWorkbenchImage({ ...value, reviewId, bytes });
  }, '只把手动选中的图片绑定到本轮，在本地生成预览，不会上传。', () => '图片已绑定，请核对本地预览。'));
  removeImage.addEventListener('click', run(value => api.stageWorkbenchImage({ ...value, reviewId: state.workbench?.reviewId, bytes: null }),
    '从本轮移除图像。不会改动磁盘文件。', () => '图片已移除。'));
  observeVoice.addEventListener('click', run(value => api.observeWorkbenchVoice({ ...value, reviewId: state.workbench?.reviewId }),
    '本轮只观察同群同发言者接下来发的一条语音，以及你手动请求的 QQ 转写。不会读、播放或上传录音。',
    () => '开始等待，请按工作台指示测试。'));
  const review = run(async value => {
    const { reviewId, files, avatar, allowModel } = approvedReview;
    const same = () => state?.ticket === value.ticket && state.workbench?.reviewId === reviewId && state.workbench?.phase === 'captured';
    if (!same()) return {ok:false,code:'RECEPTION_REVIEW_CHANGED'};
    if (files.length) {
      const live=await api.status();
      if (!same() || live?.ticket!==value.ticket || live?.workbench?.reviewId!==reviewId || live.workbench.phase!=='captured')
        return {ok:false,code:'RECEPTION_REVIEW_CHANGED'};
    }
    if (files.length > 12 || files.some(f => f.size <= 44 || f.size > 8*1024*1024)) return {ok:false,code:'VOICE_CATALOG_INVALID'};
    const selectedVoices = await Promise.all(files.map(async file=>({name:file.name, size:file.size,
      header:new Uint8Array(await file.slice(0,44).arrayBuffer())})));
    if (!same()) return {ok:false,code:'RECEPTION_REVIEW_CHANGED'};
    return api.draftReception({ ...value, allowModel, reviewId, ...(avatar ? {allowAvatar:true} : {}),
      ...(selectedVoices.length ? {selectedVoices} : {}) });
  }, () => {
      const files=voiceLibrary.hidden ? [] : Array.from(voiceFiles.files ?? []);
      approvedReview={reviewId:state.workbench?.reviewId,files,allowModel:!localListen(),avatar:!avatarPermitLabel.hidden && avatarPermit.checked};
      if (localListen()) return '按当前设置直接旁听，不请求模型，不发 QQ 消息。';
      const note = files.length || (state?.v2Tooling && Object.values(state.v2Tooling.tools).some(Boolean))
        ? '将本轮文字和人格交给模型，通常一个工具。模型可读取你核对的图片或 QQ 转写；等待仅接收同一发言者带续句口令的一条文字。不发回群。'
        : '将本轮这一条测试文字和已启用的人格交给当前模型一次，可能计费。草稿不会发回群。';
      const web = state?.v2Tooling?.tools?.webSearch, readLink = state?.v2Tooling?.tools?.webReadLink;
      const contextRead = !files.length && [...conversationTools.keys()].some(key => state?.v2Tooling?.tools?.[key]);
      return (web ? '模型可选择或改写关键词。' + (state.search?.configured ? '可能把当轮关键词交给你设置的搜索服务；' : '') +
        '也可查固定 RSS 并读一条结果；本轮最多 4 次模型请求。 ' : '') +
        (readLink ? '允许读取本轮消息明确给出的一个公开链接。 ' : '') +
        (web ? '已选媒体和启用的人格仍只按本轮批准范围提供给聊天模型；结果不会自动回群。' : note) +
        (files.length ? ' 允许模型查询本轮所选 ' + files.length + ' 个 WAV 的文件名、时长和大小。列出语音并生成草稿可能产生两次模型请求。不上传音频，不发语音，本轮不读写记忆。' : '') +
        (!files.length && state.memory?.policy?.enabled ? ' 已开启记忆：模型可引用当前发言者允许的记忆，获批的普通文字可能归档到本机。' : '') +
        (contextRead ? ' 允许访问当前群与发言者之前逐条批准的本地文本，仅限这次登录。' : '') +
        (!avatarPermitLabel.hidden && avatarPermit.checked ? ' 本轮允许发送随插件提供的小鲸鱼二创图给模型。' : '');
    },
    result => result.workbench?.phase === 'ignored' ? '本轮选择旁听，未在 QQ 发送。'
      : result.workbench?.phase === 'preview_ready' ? '已生成分条预览，未在 QQ 发送。' : '已返回草稿，未在 QQ 发送。');
  draftButton.addEventListener('click', review);
  approve.addEventListener('click', review);
  const stop = async () => {
    if (dead || !state?.ready) return;
    const ticket = state.ticket;
    finishConsent(false);
    try {
      const result = await api.stopReception({ ticket, confirm: true });
      if (dead || state?.ticket !== ticket) return;
      if (result?.ok) { liveSequence++; state = result; redraw(); }
      else feedback.textContent = describeCode(result?.code) ?? '未能停止，请刷新后检查。';
      if (!busy) await refresh();
    } catch { if (!dead) feedback.textContent = '未能停止，请刷新后检查。'; }
  };
  stopButton.addEventListener('click', stop);
  discard.addEventListener('click', stop);
  const unsubscribe = api?.onSessionChanged?.(() => void refresh({ accountChanged: true }));
  const unbench = api?.onWorkbenchChanged?.(async () => {
    if (!busy) { void refresh(); return; }
    if (pendingConsent || !state?.ticket) return;
    const seq = sequence, live = ++liveSequence, ticket = state.ticket;
    try {
      const next = await api.status();
      if (dead || !busy || seq !== sequence || live !== liveSequence || ticket !== next?.ticket || (next.workbench?.phase !== 'drafting' && !next.workbench?.stickers)) return;
      state = { ...state, workbench: next.workbench };
      redraw();
    } catch { /* normal completion refresh handles unavailable status */ }
  });
  mounts.set(view, () => { dead = true; sequence++; key.input.value = searchAddress.input.value = ''; finishConsent(false); unsubscribe?.(); unbench?.(); });
  redraw();
  void refresh();
}
