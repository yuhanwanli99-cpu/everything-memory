'use strict';

// A single-use response to a projected, live incoming message. No renderer
// bindings, account files, friend list, destination argument or general RPC.
const { randomUUID, randomBytes } = require('node:crypto');
const { resolve } = require('node:path');
const { fileURLToPath } = require('node:url');

const own = (o, k) => o && typeof o === 'object' ? Object.getOwnPropertyDescriptor(o, k)?.value : undefined;
const uid = s => typeof s === 'string' && /^u_[A-Za-z0-9_-]{4,100}$/.test(s);
const digits = s => typeof s === 'string' && /^[1-9]\d{4,13}$/.test(s);
const now = () => Math.floor(Date.now() / 1000);
const live = time => Number.isSafeInteger(time) && time >= now() - 120 && time <= now() + 5;
const command = 'nodeIKernelMsgService/sendMsg', buddy = 'nodeIKernelBuddyService/isBuddy';
const reports = new Set(['onRecvMsg', 'onRecvActiveMsg', 'onAddSendMsg', 'onMsgInfoListUpdate', 'onActiveMsgInfoUpdate']);

function textOK(value) {
  if (typeof value !== 'string' || !value.trim() || value.length > 1500 ||
      /[\p{Cs}\p{Bidi_Control}\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/u.test(value)) return false;
  const clean = value.normalize('NFKC').replace(/[\p{Cf}\ufe00-\ufe0f]/gu, '').trim();
  return clean.length > 0 &&
    !/龙魂(?:校准|测试|续句)-|EVQ1-|1QVE|\[CQ:|<\||\|>|(?:sk[-_]|gh[pousr]_)[\w-]{8,}|PRIVATE KEY|(?:密码|密钥|口令|验证码|私钥|令牌|cookie|password|token|secret|api[_ -]?key|bearer)\s*(?:[=:]|是|为|\s)\s*\S|[?&](?:auth|sig|signature|token)=/iu.test(clean);
}

function chatFrame(wc, mainOnly = false) {
  try {
    if (!Number.isSafeInteger(wc.id) || wc.id < 1 || wc.isDestroyed?.()) return null;
    const frame = wc.mainFrame, page = new URL(frame.url);
    if (page.username || page.password || !/^#\/(?:main|chat|chatwin|message)(?:[/?]|$)/i.test(page.hash) ||
        (mainOnly && !/^#\/main(?:[/?]|$)/i.test(page.hash))) return null;
    if (page.protocol === 'app:') {
      if (!['', '.', '-', 'qqnt', 'qq'].includes(page.host) ||
          !['/index.html', '/renderer/index.html'].includes(page.pathname)) return null;
    } else {
      if (!['file:', 'local:'].includes(page.protocol) || page.host || !process.resourcesPath) return null;
      const file = resolve(fileURLToPath(new URL('file://' + page.pathname)));
      if (!['app/application.asar', 'app', 'app.asar'].some(p =>
        file === resolve(process.resourcesPath, p, 'renderer/index.html'))) return null;
    }
    return frame;
  } catch { return null; }
}

// Select just one existing QQ handler for this exact WebContents. Never fan
// out through multiple emitters or retry on another route after submission.
function transport(wc, frame) {
  const emitters = new Set([frame.ipc, wc.ipc]);
  try { emitters.add(require('electron').ipcMain); } catch { /* no application-wide listener */ }
  for (const legacy of [false, true]) {
    const channel = (legacy ? 'IPC_UP_' : 'RM_IPCFROM_RENDERER') + wc.id;
    const listeners = [...emitters].filter(ipc => ipc?.listenerCount?.(channel));
    if (!listeners.length) continue;
    if (listeners.length !== 1 || listeners[0].listenerCount(channel) !== 1) return null;
    return { channel, ipc: listeners[0], legacy };
  }
  return null;
}

function response(packet) {
  if (!Array.isArray(packet)) return packet;
  return packet.length === 1 ? own(packet, 0) : undefined;
}

function confirmedFriend(packet, speaker) {
  const value = response(packet);
  if (value === true) return true;
  if (own(value, 'uid') != null && own(value, 'uid') !== speaker) return false;
  const flag = own(value, 'isBuddy'), result = own(value, 'result');
  if (flag !== undefined) return flag === true && (result === undefined || result === 0);
  return result === true;
}

function confirmedAck(packet) {
  const value = response(packet);
  if (value === 0) return true;
  const result = own(value, 'result');
  return result === 0 || own(result, 'result') === 0;
}

function matches(record, job) {
  const { account, peer, msgId, text, start } = job;
  const id = own(record, 'msgId'), peerId = own(record, 'peerUid');
  if ((typeof id === 'bigint' ? String(id) : id) !== msgId ||
      own(record, 'senderUid') !== account ||
      ![peer.chatType, String(peer.chatType)].includes(own(record, 'chatType')) ||
      (Number.isSafeInteger(peerId) ? String(peerId) : peerId) !== peer.peerUid) return false;
  const status = own(record, 'sendStatus'), time = own(record, 'msgTime');
  if (status != null && ![2, '2'].includes(status)) return false;
  if (time != null) {
    if (!['number', 'string', 'bigint'].includes(typeof time)) return false;
    const seconds = Number(time) >= 1e12 ? Math.floor(Number(time) / 1000) : Number(time);
    if (!Number.isSafeInteger(seconds) || seconds < start - 3 || seconds > now() + 5) return false;
  }
  const parts = own(record, 'elements');
  if (!Array.isArray(parts) || parts.length !== 1) return false;
  const part = own(parts, 0), t = own(part, 'textElement');
  return own(part, 'elementType') === 1 && own(t, 'content') === text &&
    [undefined, 0].includes(own(t, 'atType'));
}

function createReplies({ current, count = () => {}, windows = () => [] }) {
  const pending = new Map(), seen = new Map();
  let generation = 0;

  function reset() {
    generation++;
    for (const job of pending.values()) job.finish(false);
    // Keep short-lived event IDs through a logout to suppress a replay.
  }

  function route(origin) {
    let local = false;
    const candidates = new Set([origin, ...windows()]);
    for (const wc of candidates) {
      if (origin?.session && wc?.session !== origin.session) continue;
      const frame = chatFrame(wc, wc !== origin);
      if (!frame) continue;
      local = true;
      const target = transport(wc, frame);
      if (target) return { ...target, wc, frame };
    }
    count(local ? 'route_no_api' : 'route_no_window');
    return null;
  }

  function request(binding, text) {
    if (!binding.active() || pending.size >= 16) return Promise.resolve(false);
    const { wc, frame, ipc, channel, peer, account, legacy } = binding;
    const check = text === undefined;
    const msgId = check ? null : '7' + Array.from(randomBytes(18), b => b % 10).join('');
    const callbackId = randomUUID();
    const body = check ? { uid: peer.peerUid } : {
      msgId, peer: { ...peer },
      msgElements: [{ elementType: 1, elementId: '', textElement: { content: text } }],
      msgAttributeInfos: new Map(),
    };
    return new Promise(resolveRequest => {
      const timer = setTimeout(() => { count('route_timeout'); finish(false); }, check ? 3500 : 15000);
      timer.unref?.();
      function finish(ok) {
        if (!pending.delete(callbackId)) return;
        clearTimeout(timer);
        resolveRequest(ok === true && binding.active());
      }
      pending.set(callbackId, { wc, peer, account, msgId, text, start: now(), finish, ack: false, echo: false });
      try {
        const event = { sender: wc, senderFrame: frame, frameId: frame.routingId, processId: frame.processId };
        const cmdName = check ? buddy : command;
        const meta = legacy ? { type: 'request', eventName: 'ns-ntApi-' + wc.id, callbackId } :
          { type: 'request', eventName: 'ntApi', peerId: wc.id, callbackId };
        const packet = legacy ? [cmdName, body, null] : { cmdName, cmdType: 'invoke', payload: [body, undefined] };
        if (!ipc.emit(channel, event, meta, packet)) { count('route_no_api'); finish(false); }
      } catch { count('route_no_api'); finish(false); }
    });
  }

  function observe(wc, channel, args) {
    if (!pending.size) return;
    try {
      if (!['RM_IPCFROM_MAIN' + wc.id, 'RM_IPCFROM_' + wc.id, 'IPC_DOWN_' + wc.id].includes(channel)) return;
      const callbackId = own(own(args, 0), 'callbackId');
      const packet = own(args, 1);
      const job = pending.get(callbackId);
      if (job && job.wc === wc) {
        if (!job.msgId) return job.finish(confirmedFriend(packet, job.peer.peerUid));
        if (!confirmedAck(packet)) return job.finish(false);
        if (!job.ack) count('route_receipt');
        job.ack = true;
        if (job.echo) job.finish(true);
        return;
      }
      const frames = Array.isArray(packet) ? packet : [packet];
      let budget = 30;
      for (let i = 0; i < Math.min(frames.length, 16) && budget; i++) {
        const frame = own(frames, i), cmd = own(frame, 'cmdName');
        if (typeof cmd !== 'string' || !reports.has(cmd.replace(/^nodeIKernelMsgListener\//, ''))) continue;
        const payload = own(frame, 'payload');
        const records = own(payload, 'msgList') ?? own(payload, 'msgRecords') ??
          (Array.isArray(payload) ? payload : [own(payload, 'msgRecord') ?? payload]);
        if (!Array.isArray(records)) continue;
        for (let n = 0; n < records.length && budget; n++, budget--) {
          const record = own(records, n);
          for (const active of pending.values()) {
            if (active.wc !== wc || !active.msgId || active.echo || !matches(record, active)) continue;
            active.echo = true;
            count('route_echo');
            if (active.ack) active.finish(true);
          }
        }
      }
    } catch { /* An unknown QQ packet cannot prove a native receipt. */ }
  }

  async function prepare(wc, event) {
    try {
      const account = own(event, 'account'), speaker = own(event, 'speaker');
      const group = own(event, 'group'), eventId = own(event, 'event_id'), time = own(event, 'time');
      const direct = own(event, 'direct') === true, mention = own(event, 'mention') === true;
      if (!uid(account) || !uid(speaker) || account === speaker || current() !== account ||
          !live(time) || typeof eventId !== 'string' || !/^[1-9]\d{0,21}$/.test(eventId) ||
          !textOK(own(event, 'text')) || (direct ? group !== '' || mention : !digits(group) || !mention)) return null;
      const target = route(wc);
      if (!target) return null;
      const key = [account, group, speaker, eventId].join('/');
      for (const [k, expiry] of seen) if (expiry < now()) seen.delete(k);
      if (seen.has(key) || seen.size >= 2048) return null;
      seen.set(key, time + 120);
      const epoch = generation;
      const peer = { chatType: direct ? 1 : 2, peerUid: direct ? speaker : group, guildId: '' };
      const active = () => {
        try {
          return generation === epoch && current() === account && live(time) &&
            chatFrame(target.wc, target.wc !== wc) === target.frame &&
            target.ipc.listenerCount(target.channel) === 1;
        } catch { return false; }
      };
      const binding = { ...target, active, account, peer };
      async function allowed() {
        if (!active()) return false;
        if (direct && !await request(binding)) { count('route_no_friend'); return false; }
        return active();
      }
      if (!await allowed()) return null;
      let used = false;
      return async function send(text) {
        if (used) return false;
        used = true;
        if (!textOK(text) || !await allowed()) return false;
        return request(binding, text);
      };
    } catch { return null; }
  }

  return Object.freeze({ prepare, observe, reset });
}

module.exports = { createReplies };
