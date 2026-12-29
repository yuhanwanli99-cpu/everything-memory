'use strict';

// Stateless QQNT event projection, adapted from Longhun's qq-reception.js
// and group-summary.js. The caller supplies the verified account and clock.
const incoming = new Set([
  'onRecvMsg', 'onRecvActiveMsg',
  'nodeIKernelMsgListener/onRecvMsg', 'nodeIKernelMsgListener/onRecvActiveMsg',
]);
// This vocabulary is shared with the opt-in publisher. No field, value or
// command supplied by the client can become a metric name.
const counters = Object.freeze([
  'recv_frame_error', 'recv_other_cmd', 'recv_msg', 'recv_active', 'recv_flagged_frame',
  'recv_bad_payload', 'recv_missing_list', 'recv_batch', 'recv_empty', 'recv_record_cap',
  'records', 'record_error', 'reject_flags', 'reject_metadata', 'reject_chat_type',
  'group_records', 'reject_speaker', 'reject_self', 'reject_self_uid', 'reject_peer',
  'reject_id', 'reject_time', 'reject_segments', 'reject_element', 'reject_mixed',
  'reject_content', 'reject_mention', 'reject_text_policy', 'batch_duplicates', 'projected',
]);
const ignore = () => {};
function drop(count, reason) { count(reason); return null; }
const flags = [
  'isRobot', 'isBot', 'senderIsBot', 'senderIsRobot', 'isSelf', 'isSystem', 'isTemp',
  'isSimulated', 'isRecalled', 'isRecall', 'isRevoked', 'isDeleted', 'isHistory',
  'isMock', 'isTest', 'isSynthetic', 'isLocalMsg', 'isForward', 'isAnonymous',
  'senderIsAnonymous', 'anonymous', 'isAnon',
];
const metadata = ['botInfo', 'robotInfo', 'anonymousInfo', 'anonymousMsgInfo', 'recallInfo'];
const uid = value => typeof value === 'string' && /^u_[A-Za-z0-9_-]{4,100}$/.test(value);
const groupPattern = /^[1-9]\d{4,13}$/;
const msgPattern = /^[1-9]\d{0,21}$/;
const object = v => v !== null && typeof v === 'object' && !Array.isArray(v);

// Do not invoke accessors, toString hooks or inherited fields on native objects.
function own(obj, key) {
  const d = Object.getOwnPropertyDescriptor(obj, key);
  if (!d) return undefined;
  if (!Object.hasOwn(d, 'value')) throw new TypeError('Unexpected accessor');
  return d.value;
}

function excluded(record, count = ignore, historical = false) {
  if (flags.some(k => !(historical && k === 'isHistory') && own(record, k))) { count('reject_flags'); return true; }
  if (metadata.some(k => own(record, k) != null) || own(record, 'subType') === 'anonymous' ||
      own(record, 'sub_type') === 'anonymous') {
    count('reject_metadata');
    return true;
  }
  return false;
}

function decimal(value, pattern) {
  if (typeof value !== 'string' && typeof value !== 'bigint' && !Number.isSafeInteger(value)) return null;
  const s = String(value);
  return pattern.test(s) ? s : null;
}

function groupOf(record) {
  let group = null;
  for (const key of ['peerUid', 'peerUin']) {
    const value = own(record, key);
    if (value == null || value === '') continue;
    const id = decimal(value, groupPattern);
    if (!id || (group && id !== group)) return null;
    group = id;
  }
  return group;
}

function timestamp(raw, now, historical = false) {
  if (typeof raw === 'string' && /^\d{1,16}$/.test(raw)) raw = Number(raw);
  if (typeof raw === 'bigint' && raw > 0n && raw <= BigInt(Number.MAX_SAFE_INTEGER)) raw = Number(raw);
  if (!Number.isSafeInteger(raw) || raw <= 0) return null;
  const time = raw >= 1e12 ? Math.floor(raw / 1000) : raw;
  return time >= (historical ? 915148800 : now - 60) && time <= now + 5 ? time : null;
}

const invalid = /[\p{Cs}\p{Bidi_Control}\u0000-\u0008\u000b-\u001f\u007f]/u;
const calibration = /龙魂(?:校准|测试|续句)-|^\(发言者只 @ 了我\)$|绑定\s*[a-z0-9]{5}\s*[-‐‑‒–—−]?\s*[a-z0-9]{5}|^[a-z0-9]{5}-[a-z0-9]{5}$/iu;
const secret = /(?:密码|口令|密钥|令牌|私钥|验证码|cookie|passw(?:or)?d|access[_ -]?key|api[_ -]?(?:key|token)|secret|token|bearer)\s*(?:[=:]|是|为|\s)\s*\S|(?:sk[-_]|gh[pousr]_)[\w-]{8,}|PRIVATE KEY|\[已隐藏|[?&](?:auth|sig|signature|rkey|skey)=|\beyJ[\w-]{8,}\.[\w-]+\.[\w-]+|(?<![\w-])[\w-]{32,}(?![\w-])/iu;
const optOut = /(?:不要|不想|别|禁止|不许|请勿|不准|不能|不需要|拒绝|不允许|不用|无需|不必).{0,24}(?:记录|存档|保存|存储|存入|归档|总结|提炼|入库|记忆|记住|记下|留存|分享|共享|收录)|别记了|不要记了|不入库|(?:do\s+not|don['’]t|never)\s+(?:log|summarize|archive|collect|share|store|save|record|remember)\b/iu;
const nonText = /:\/\/|(?:file|blob):[/\\]|data:\s*[\w.+-]+\/|\bu_[a-z\d_-]{4,100}\b|<\||\|>|<\s*(?:img|audio|video|file|system|assistant|tool)\b|\[\s*(?:CQ:|图片\]|语音\]|视频\]|文件\]|表情\]|动画表情\]|媒体内容未归档\])/iu;

function safeText(text) {
  if (!text || invalid.test(text)) return false;
  const s = text.normalize('NFKC').replace(/[\p{Cf}\ufe00-\ufe0f]/gu, '').trim();
  return !!s && !calibration.test(s) && !secret.test(s) && !optOut.test(s) && !nonText.test(s) &&
    !/EVQ1-|1QVE|[A-Z0-9]{6}(?:-[A-Z0-9]{6}){3}/i.test(s.replace(/\s/g, ''));
}

function plainText(parts, selfUid, count) {
  if (!Array.isArray(parts) || !parts.length || parts.length > 6) return drop(count, 'reject_segments');
  let mention = false, text = '';
  for (let i = 0; i < parts.length; i++) {
    const part = own(parts, i);
    if (!object(part) || own(part, 'elementType') !== 1) return drop(count, 'reject_element');
    // Reject known mixed media and future native element kinds. QQNT can
    // include null placeholders for the other kinds on a valid text part.
    for (const key of Object.getOwnPropertyNames(part)) {
      if (key.endsWith('Element') && key !== 'textElement' && own(part, key) != null)
        return drop(count, 'reject_mixed');
    }
    const t = own(part, 'textElement');
    if (!object(t)) return drop(count, 'reject_content');
    const content = own(t, 'content'), at = own(t, 'atType');
    if (typeof content !== 'string' || content.length > 1500) return drop(count, 'reject_content');
    if (at === undefined || at === 0) {
      text += content;
      if (text.length > 1500) return drop(count, 'reject_content');
    } else if (!mention && at === 2 && own(t, 'atNtUid') === selfUid) {
      mention = true;
    } else return drop(count, 'reject_mention');
  }
  text = text.trim();
  return safeText(text) ? { text, mention } : drop(count, 'reject_text_policy');
}

function project(record, account, now, count, allowChat, historical = false) {
  if (!object(record)) return drop(count, 'record_error');
  if (excluded(record, count, historical)) return null;
  const chatType = own(record, 'chatType'), speaker = own(record, 'senderUid');
  const direct = allowChat === true && (chatType === 1 || chatType === '1');
  if (!direct && chatType !== 2 && chatType !== '2') return drop(count, 'reject_chat_type');
  if (!direct) count('group_records');
  if (!uid(speaker)) return drop(count, 'reject_speaker');
  if (speaker === account) return drop(count, 'reject_self');
  const bound = own(record, 'selfUid');
  if (bound != null && bound !== account) return drop(count, 'reject_self_uid');
  const group = direct ? '' : groupOf(record), event_id = decimal(own(record, 'msgId'), msgPattern);
  const time = timestamp(own(record, 'msgTime'), now, historical);
  if (direct ? own(record, 'peerUid') !== speaker : !group) return drop(count, 'reject_peer');
  if (!event_id) return drop(count, 'reject_id');
  if (!time) return drop(count, 'reject_time');
  const content = plainText(own(record, 'elements'), account, count);
  if (!content || (direct && content.mention)) return null;
  const event = { account, group, speaker, event_id, text: content.text, time };
  if (direct) {
    // Identity comes exclusively from the native sender metadata, never message content.
    const uin = decimal(own(record, 'senderUin'), groupPattern) || '';
    const peer = decimal(own(record, 'peerUin'), groupPattern);
    if (uin && peer && uin !== peer) return drop(count, 'reject_peer');
    return { ...event, direct: true, uin: uin || peer || '' };
  }
  return allowChat === true && content.mention ? { ...event, mention: true } : event;
}

// This function is only called for the results of a bounded, read-only history
// request. It cannot produce a direct message or authorize a mention reply.
function projectHistory(record, account, group, nowSeconds) {
  try {
    if (!uid(account) || typeof group !== 'string' || !groupPattern.test(group) ||
        !Number.isSafeInteger(nowSeconds)) return null;
    const event = project(record, account, nowSeconds, ignore, false, true);
    if (!event || event.group !== group) return null;
    const seq = decimal(own(record, 'msgSeq'), /^[1-9]\d{0,17}$/);
    return seq ? { ...event, seq } : event;
  } catch { return null; }
}

// Inspect only bounded metadata before choosing the 30 records to fully
// project. A priority hint never substitutes for project()'s validation.
const RECORD_LIMIT = 30;
function priority(record, selfUid) {
  if (!object(record)) return 2;
  const type = own(record, 'chatType');
  if (type === 1 || type === '1') return 0;
  if (type !== 2 && type !== '2') return 2;
  const parts = own(record, 'elements');
  if (!Array.isArray(parts) || parts.length > 6) return 2;
  for (let i = 0; i < parts.length; i++) {
    const part = own(parts, i);
    const text = object(part) && own(part, 'textElement');
    if (object(text) && own(text, 'atType') === 2 && own(text, 'atNtUid') === selfUid) return 1;
  }
  return 2;
}

function extract(frame, selfUid, nowSeconds, count = ignore, allowChat = false) {
  const out = [];
  if (!uid(selfUid) || !Number.isFinite(nowSeconds) || nowSeconds <= 0 ||
      !Number.isSafeInteger(Math.floor(nowSeconds))) return out;
  const now = Math.floor(nowSeconds), seen = new Set();
  const frames = Array.isArray(frame) ? frame : [frame];
  const queues = [[], [], []], capped = new Set();
  for (let i = 0; i < Math.min(frames.length, 16); i++) {
    try {
      const item = own(frames, i);
      if (!object(item)) { count('recv_frame_error'); continue; }
      const cmd = own(item, 'cmdName');
      if (!incoming.has(cmd)) { count('recv_other_cmd'); continue; }
      count(cmd.endsWith('onRecvActiveMsg') ? 'recv_active' : 'recv_msg');
      if (excluded(item)) { count('recv_flagged_frame'); continue; }
      const payload = own(item, 'payload');
      if (!object(payload) || excluded(payload)) { count('recv_bad_payload'); continue; }
      const list = own(payload, 'msgList');
      if (!Array.isArray(list)) { count('recv_missing_list'); continue; }
      count('recv_batch');
      if (!list.length) count('recv_empty');
      const limit = allowChat === true ? 2 * RECORD_LIMIT : RECORD_LIMIT;
      if (list.length > limit) capped.add(i);
      for (let j = 0; j < Math.min(list.length, limit); j++) {
        try {
          const record = own(list, j);
          const queue = queues[allowChat === true ? priority(record, selfUid) : 2];
          if (queue.length < RECORD_LIMIT) queue.push({ record, frameIndex: i, offset: j });
          else capped.add(i);
        } catch { count('record_error'); }
      }
    } catch { count('recv_frame_error'); }
  }
  // Prioritize admission and private replies without reordering group history.
  const [direct, mentions, ordinary] = queues;
  const groups = mentions.concat(ordinary);
  const room = RECORD_LIMIT - direct.length;
  for (const item of groups.slice(room)) capped.add(item.frameIndex);
  const admitted = groups.slice(0, room).sort((a, b) => a.frameIndex - b.frameIndex || a.offset - b.offset);
  for (const { record } of direct.concat(admitted)) {
    count('records');
    try {
      const msg = project(record, selfUid, now, count, allowChat);
      if (!msg) continue;
      const key = msg.group + '/' + msg.speaker + '/' + msg.event_id;
      if (seen.has(key)) { count('batch_duplicates'); continue; }
      seen.add(key);
      out.push(msg);
      count('projected');
    } catch { count('record_error'); }
  }
  for (const _ of capped) count('recv_record_cap');
  return out;
}

module.exports = { extract, counters, projectHistory };
