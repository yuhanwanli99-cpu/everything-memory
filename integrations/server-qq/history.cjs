'use strict';

// QQNT read-only group list and visible history. No activation/read receipts,
// general command endpoint, attachment requests, storage or outgoing messages.
const { randomUUID } = require('node:crypto');
const { resolve } = require('node:path');
const { fileURLToPath } = require('node:url');
const { projectHistory } = require('./receiver.cjs');

const GROUP = /^[1-9]\d{4,13}$/, ID = /^[1-9]\d{0,21}$/, SEQ = /^[1-9]\d{0,17}$/;
const own = (o, k) => o && typeof o === 'object' ? Object.getOwnPropertyDescriptor(o, k)?.value : undefined;
const decimal = (n, pattern) => (typeof n === 'string' || typeof n === 'bigint' || Number.isSafeInteger(n))
  && pattern.test(String(n)) ? String(n) : null;
const commands = Object.freeze({
  groups: 'nodeIKernelGroupService/getGroupList',
  store: 'getGroupList',
  latest: 'nodeIKernelMsgService/getAioFirstViewLatestMsgs',
  history: 'nodeIKernelMsgService/getMsgsIncludeSelf',
  sequence: 'nodeIKernelMsgService/getMsgsBySeqAndCount',
  anchor: 'nodeIKernelMsgService/getMsgsByMsgId',
});
const updates = new Set(['nodeIKernelGroupListener/onGroupListUpdate', 'onGroupListUpdate']);
class HistoryError extends Error {}
function fail(reason) { throw new HistoryError('history_' + reason); }

function mainFrame(wc) {
  try {
    if (!Number.isSafeInteger(wc.id) || wc.id < 1 || wc.isDestroyed?.()) return null;
    const frame = wc.mainFrame, url = new URL(frame.url);
    if (url.username || url.password || !/^#\/main(?:[/?]|$)/i.test(url.hash)) return null;
    if (url.protocol === 'app:') {
      if (!['', '.', '-', 'qqnt', 'qq'].includes(url.host) ||
          !['/index.html', '/renderer/index.html'].includes(url.pathname)) return null;
    } else {
      if (!['file:', 'local:'].includes(url.protocol) || url.host || !process.resourcesPath) return null;
      const entry = resolve(fileURLToPath(new URL('file://' + url.pathname)));
      if (!['app/application.asar', 'app', 'app.asar'].some(p =>
        entry === resolve(process.resourcesPath, p, 'renderer/index.html'))) return null;
    }
    return frame;
  } catch { return null; }
}

function route(windows) {
  let main = false;
  for (const wc of windows()) {
    const frame = mainFrame(wc);
    if (!frame) continue;
    main = true;
    const ports = new Set([frame.ipc, wc.ipc]);
    try { ports.add(require('electron').ipcMain); } catch { /* fixture or per-frame handler */ }
    for (const legacy of [false, true]) {
      const channel = (legacy ? 'IPC_UP_' : 'RM_IPCFROM_RENDERER') + wc.id;
      const listeners = [...ports].filter(ipc => ipc?.listenerCount?.(channel));
      if (!listeners.length) continue;
      if (listeners.length !== 1 || listeners[0].listenerCount(channel) !== 1) fail('no_api');
      return { wc, frame, channel, ipc: listeners[0], legacy };
    }
  }
  fail(main ? 'no_api' : 'no_window');
}

function checked(packet, account, depth = 0) {
  if (depth > 2) fail('format');
  const value = Array.isArray(packet) && packet.length === 1 ? own(packet, 0) : packet;
  for (const k of ['result', 'errCode', 'retCode']) {
    const code = own(value, k);
    if (code == null || code === 0 || code === '0') continue;
    // A nested result can carry its own error and account even when the row
    // lacks selfUid. Check the envelope before using either message list.
    if (k === 'result' && typeof code === 'object') checked(code, account, depth + 1);
    else fail('denied');
  }
  if (value === false || (typeof value === 'number' && value !== 0)) fail('denied');
  const self = own(value, 'selfUid');
  if (self != null && self !== account) fail('account');
  return value;
}

function roster(value) {
  const tuple = Array.isArray(value) && value.length === 2 && Array.isArray(own(value, 1));
  const type = tuple ? own(value, 0) : own(value, 'updateType');
  const rows = tuple ? own(value, 1) : own(value, 'groupList');
  if (rows === undefined) return null;
  if (!Array.isArray(rows) || rows.length > 10000) fail('format');
  const ids = new Set();
  for (let i = 0; i < rows.length; i++) {
    const row = own(rows, i);
    const id = decimal(own(row, 'groupCode'), GROUP);
    if (!id) fail('format');
    if (type !== 3 && (own(row, 'isQuit') || own(row, 'isDismissed'))) continue;
    ids.add(id);
  }
  return { type, ids };
}

// The oldest record may be media, the local account's own post or a filtered
// message. Its native ID still matters for pagination. Never round a QQ ID.
function rawRows(list, account, group) {
  if (!Array.isArray(list) || list.length > 512) fail('format');
  const unique = new Map();
  for (let i = 0; i < list.length; i++) {
    const row = own(list, i);
    const self = own(row, 'selfUid');
    if (self != null && self !== account) fail('account');
    const peer = [own(row, 'peerUid'), own(row, 'peerUin')].filter(n => n != null && n !== '');
    if (![2, '2'].includes(own(row, 'chatType')) || !peer.length ||
        peer.some(n => decimal(n, GROUP) !== group)) fail('scope');
    const id = decimal(own(row, 'msgId'), ID);
    if (!id || unique.has(id)) continue;
    const raw = Number(decimal(own(row, 'msgTime'), /^[1-9]\d{0,15}$/));
    if (!Number.isSafeInteger(raw) || raw <= 0) continue;
    const time = raw >= 1e12 ? Math.floor(raw / 1000) : raw;
    const seq = decimal(own(row, 'msgSeq'), SEQ);
    unique.set(id, { row, id, time, seq });
  }
  if (list.length && !unique.size) fail('format');
  return [...unique.values()].sort(chronological);
}

function chronological(a, b) {
  if (a.time !== b.time) return a.time - b.time;
  if (a.id === b.id) return 0;
  // A QQ message ID is opaque. Array position and ID order cannot resolve
  // same-second ties. Keep the last confirmed cursor rather than skip a row.
  if (!a.seq || !b.seq || a.seq === b.seq) fail('order');
  return a.seq.length - b.seq.length || (a.seq < b.seq ? -1 : 1);
}

function createHistory({ current, windows, count = () => {}, timeout = 12000 }) {
  let epoch = 0, pending = null, running = null, owner = null, joined = new Set(), bound = null;
  let listing = null;
  const anchors = new Map();

  function reset() {
    epoch++;
    joined.clear();
    anchors.clear();
    bound = owner = running = listing = null;
    pending?.finish('account');
  }

  async function run(group, act) {
    const token = {};
    try {
      if (running) fail('busy');
      running = token;
      const account = current(), generation = epoch;
      if (typeof account !== 'string' || !/^u_[A-Za-z0-9_-]{4,100}$/.test(account)) fail('account');
      const target = route(windows);
      function check() {
        if (epoch !== generation || current() !== account) fail('account');
        if (mainFrame(target.wc) !== target.frame || target.ipc.listenerCount(target.channel) !== 1)
          fail('no_window');
        if (group != null && (owner !== account || bound !== target.frame || !joined.has(group)))
          fail('scope');
      }
      check();
      const result = await act({ ...target, account, check });
      check();
      return result;
    } catch (err) {
      const safe = err instanceof HistoryError ? err : new HistoryError('history_format');
      count(safe.message);
      throw safe;
    } finally {
      if (running === token) running = null;
    }
  }

  function request(target, which, body) {
    target.check();
    const { wc, frame, ipc, channel, legacy } = target;
    const callbackId = randomUUID(), store = which === 'store';
    const eventName = store ? 'NodeStoreApi' : 'ntApi';
    const meta = legacy ? { type: 'request', callbackId, eventName: 'ns-' + eventName + '-' + wc.id }
      : { type: 'request', callbackId, eventName, peerId: wc.id };
    const cmdName = commands[which];
    const packet = legacy ? (store ? [cmdName] : [cmdName, body, null])
      : { cmdName, cmdType: 'invoke', payload: store ? [] : [body, undefined] };
    return new Promise((resolveRequest, reject) => {
      function finish(error, value) {
        if (pending?.callbackId !== callbackId) return;
        pending = null;
        clearTimeout(timer);
        if (error) reject(new HistoryError('history_' + error));
        else resolveRequest(value);
      }
      const timer = setTimeout(() => finish('timeout'), which === 'sequence' ? Math.min(4000, timeout) : timeout);
      pending = { target, callbackId, finish, list: store || which === 'groups' };
      try {
        const event = { sender: wc, senderFrame: frame, frameId: frame.routingId, processId: frame.processId };
        if (!ipc.emit(channel, event, meta, packet)) finish('no_api');
      } catch { finish('no_api'); }
    });
  }

  function applyRoster(list, job, event) {
    if (!list) return;
    if (list.type === 3) {
      for (const id of list.ids) {
        listing?.revoked.add(id);
        joined.delete(id);
        anchors.delete(id);
      }
    } else if ([undefined, 0, 1].includes(list.type)) {
      if (job?.list && pending === job) {
        if (event) count('history_events');
        listing.candidate = list.ids;
        job.finish(null, list.ids);
      } else {
        // Additional refreshes can revoke but never expand a grant, including
        // events delivered before groups() resumes after the list callback.
        const ids = listing?.candidate || joined;
        for (const id of ids) if (!list.ids.has(id)) { ids.delete(id); anchors.delete(id); }
      }
    }
  }

  function observe(wc, channel, args) {
    const job = pending, target = job?.target || listing?.target;
    if (!target && !owner) return false;
    if ((target ? target.wc !== wc : wc.mainFrame !== bound) ||
        !['RM_IPCFROM_MAIN' + wc.id, 'RM_IPCFROM_' + wc.id, 'IPC_DOWN_' + wc.id].includes(channel))
      return false;
    const matches = !!job && own(own(args, 0), 'callbackId') === job.callbackId;
    try {
      target?.check();
      const account = target?.account || owner;
      if (current() !== account) return matches;
      const packet = own(args, 1);
      if (matches) {
        const val = checked(packet, account);
        if (!job.list) {
          const list = own(val, 'msgList') ?? own(own(val, 'result'), 'msgList');
          if (!Array.isArray(list)) fail('format');
          job.finish(null, list);
          return true;
        }
        const direct = roster(val);
        if (direct) {
          applyRoster(direct, job, false);
          return true;
        }
        // A successful acknowledgement may precede onGroupListUpdate.
      }
      const events = Array.isArray(packet) ? packet : [packet];
      for (let i = 0; i < Math.min(64, events.length); i++) {
        const evt = own(events, i);
        if (!updates.has(own(evt, 'cmdName'))) continue;
        applyRoster(roster(checked(own(evt, 'payload'), account)), job, true);
      }
    } catch (error) {
      if (matches || job?.list)
        job.finish(error instanceof HistoryError ? error.message.slice(8) : 'format');
    }
    return matches;
  }

  async function groups() {
    return run(null, async target => {
      joined.clear();
      anchors.clear();
      owner = bound = null;
      const scan = { target, revoked: new Set(), candidate: null };
      listing = scan;
      try {
        const ids = await request(target, 'groups', { force_update: false }).catch(error => {
          if (error.message !== 'history_timeout') throw error;
          count('history_store');
          return request(target, 'store');
        });
        target.check();
        for (const id of scan.revoked) ids.delete(id);
        joined = ids;
        owner = target.account;
        bound = target.frame;
        count('history_list');
        return [...ids];
      } finally {
        if (listing === scan) listing = null;
      }
    });
  }

  async function page(group, cursor = '0', limit = 30) {
    return run(group, async target => {
      if (typeof group !== 'string' || !GROUP.test(group) || typeof cursor !== 'string' ||
          (cursor !== '0' && !ID.test(cursor)) || !Number.isInteger(limit) || limit < 2 || limit > 100)
        fail('scope');
      const { account } = target;
      const peer = { chatType: 2, peerUid: group, guildId: '' };
      async function fetch(which, params) {
        const raw = await request(target, which, { peer, ...params });
        target.check();
        return rawRows(raw, account, group);
      }
      const first = cursor === '0';
      let rows = first ? await fetch('latest', { cnt: limit }) : [];
      if (!rows.length) rows = await fetch('history', { msgId: cursor, cnt: limit, queryOrder: false });
      if (!first) {
        const idx = rows.findIndex(r => r.id === cursor);
        let anchor = idx >= 0 ? rows[idx] : anchors.get(group);
        if (anchor?.id !== cursor)
          anchor = (await fetch('anchor', { msgIds: [cursor] })).find(r => r.id === cursor);
        if (!anchor) fail('format');
        if (idx >= 0) {
          count('history_overlap');
          rows = rows.slice(0, idx);
        } else rows = rows.filter(row => chronological(row, anchor) < 0);
        if (!rows.length && anchor.seq && anchor.seq !== '1') {
          // Cross-check an inclusive page ending at its own anchor by native group sequence.
          // Some QQ versions no longer implement this optional method. A successful
          // empty page from the primary reader remains the end of the visible range.
          try {
            count('history_sequence');
            const check = await fetch('sequence', { msgSeq: anchor.seq, cnt: limit, queryOrder: false });
            rows = check.filter(r => r.id !== cursor && chronological(r, anchor) < 0);
          } catch (error) {
            if (!['history_no_api', 'history_timeout', 'history_format', 'history_denied'].includes(error.message))
              throw error;
            count('history_sequence_unavailable');
            count(error.message);
          }
        }
      }
      // Keep the newest part of an oversized response so the next anchor skips no rows.
      rows = rows.slice(-limit);
      const scanned = rows.length;
      if (!rows.length) {
        count('history_end');
        return { items: [], cursor: null, done: true, scanned };
      }
      const items = [], now = Math.floor(Date.now() / 1000);
      for (const { row } of rows) {
        const item = projectHistory(row, account, group, now);
        if (item) items.push(item);
        else count('history_filtered');
      }
      const { id, time, seq } = rows[0];
      anchors.set(group, { id, time, seq });
      count('history_page');
      return { items, cursor: id, done: false, scanned };
    });
  }

  return Object.freeze({ observe, reset, groups, page });
}

module.exports = { createHistory };
