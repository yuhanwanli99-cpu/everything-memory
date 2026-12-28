'use strict';

// LiteLoader main entry. Passive group intake stays independent from one-shot
// replies. The optional transport cannot select an outbound recipient.
const { app, BrowserWindow } = require('electron');
const net = require('node:net');
const { extract, counters } = require('./receiver.cjs');

const SOCKET = '/run/eqqbridge/in.sock';
const SESSION = 'nodeIKernelSessionListener/onSessionInitComplete';
const MAX_ACTIVE = 3, MAX_BUFFERED = 64, MAX_WINDOWS = 64, MAX_SEEN = 2048;
const windows = new Map(), seen = new Map(), queue = [], active = new Set();
const own = (o, k) => o && typeof o === 'object' ? Object.getOwnPropertyDescriptor(o, k)?.value : undefined;
const validUID = uid => typeof uid === 'string' && /^u_[A-Za-z0-9_-]{4,100}$/.test(uid);
let locked = null, uid = null, stopping = false, permitted = false, stateRequest = null;
let generation = 0, scheduled = false;
const replies = typeof process !== 'undefined' && process.env?.EQQ_CHAT === '1'
  ? require('./reply.cjs').createReplies({ current: () => !stopping && permitted ? uid : null,
      count: key => count?.(key), windows: () => windows.keys() })
  : null;
const responding = new Set();
const archive = typeof process !== 'undefined' && process.env?.EQQ_HISTORY === '1'
  ? require('./history.cjs').createHistory({ current: () => !stopping && permitted ? uid : null,
      count: key => count?.(key), windows: () => windows.keys() })
  : null;
const backfill = archive && require('./history_runner.cjs').createRunner({
  current: () => !stopping && permitted ? uid : null, reader: archive, exchange,
  count: key => count?.(key), busy: () => responding.size > 0 || queue.length > 3,
});

// This is a fixed-size process snapshot. Nothing from the account, event, IPC
// arguments, socket response, exceptions or wall clock is serialized here.
function diagnostics() {
  if (typeof process === 'undefined' || process.env?.EQQ_RECEIVE_METRICS !== '1') return null;
  const path = '/run/eqqclient/counters.json';
  const temp = '/run/eqqclient/.counters.json.tmp';
  const values = Object.create(null);
  for (const key of [
    'windows_attached', 'windows_detached', 'ready_acks', 'ready_no_ack',
    'ipc_ready', 'ipc_rm_main', 'ipc_rm', 'ipc_down', 'ipc_frames_capped',
    'ipc_error', 'queue_full', 'duplicate', 'queued', 'expired', 'discarded',
    'submitted', 'ack_ok', 'ack_failed', 'direct', 'mention', 'ready_to_reply',
    'route_no_window', 'route_no_friend', 'route_no_api', 'route_timeout', 'route_receipt', 'route_echo',
    'main_screen', 'main_file', 'main_app', 'main_rm', 'main_up', 'main_other', 'uin_known',
    'history_account', 'history_no_window', 'history_no_api', 'history_timeout',
    'history_denied', 'history_format', 'history_scope', 'history_busy', 'history_list',
    'history_page', 'history_end', 'history_store', 'history_events', 'history_filtered',
    'history_overlap', 'history_saved', 'history_handoff', 'history_sequence',
    'history_order', 'history_sequence_unavailable',
    'no_route', 'reply_busy', 'generated', 'withheld', 'sent', 'unconfirmed', ...counters,
  ]) values[key] = 0;
  Object.seal(values);
  let busy = false;
  return {
    count(key, amount = 1) {
      if (Object.hasOwn(values, key) && Number.isSafeInteger(amount) && amount > 0)
        values[key] = Math.min(Number.MAX_SAFE_INTEGER, values[key] + amount);
    },
    async publish() {
      if (busy || stopping) return;
      if (replies && permitted) {
        for (const wc of windows.keys()) {
          try {
            const page = new URL(wc.mainFrame.url);
            if (!/^#\/(?:main|chat|chatwin|message)(?:[/?]|$)/i.test(page.hash)) continue;
            this.count('main_screen');
            this.count(page.protocol === 'app:' ? 'main_app' : page.protocol === 'file:' ? 'main_file' : 'main_other');
            const ports = [wc.mainFrame.ipc, wc.ipc, require('electron').ipcMain];
            if (ports.some(p => p?.listenerCount?.('RM_IPCFROM_RENDERER' + wc.id) === 1)) this.count('main_rm');
            if (ports.some(p => p?.listenerCount?.('IPC_UP_' + wc.id) === 1)) this.count('main_up');
          } catch { /* closed window */ }
        }
      }
      busy = true;
      let fs;
      try {
        fs = require('node:fs/promises');
        await fs.writeFile(temp, JSON.stringify(values), { flag: 'wx', mode: 0o600 });
        await fs.rename(temp, path);
      } catch {
        // Remove a partial or stale temporary file. Never touch a valid snapshot.
        try { await fs?.unlink(temp); } catch { /* diagnostic unavailable */ }
      } finally { busy = false; }
    },
  };
}
const metrics = diagnostics();
const count = metrics?.count;

// Exactly one request and one bounded acknowledgement per local connection.
// Keep error handlers installed through destruction, including late errors.
function exchange(body, done) {
  let socket, timer, closed = false, reply = '';
  const isChat = body.kind === 'chat';
  const history = body.kind === 'history';
  const limit = history ? 131072 : isChat ? 16384 : 4096;
  function finish(ok, result) {
    if (closed) return;
    closed = true;
    clearTimeout(timer);
    try { socket?.destroy(); } catch { /* socket already gone */ }
    done(ok, result);
  }
  const fail = () => finish(false);
  try {
    socket = net.createConnection({ path: SOCKET });
    if (isChat || history) socket.setEncoding?.('utf8');
    socket.on('error', fail);
    socket.once('close', fail);
    socket.once('end', fail);
    socket.once('connect', () => {
      if (closed) return;
      try { socket.write(JSON.stringify(body) + '\n'); }
      catch { fail(); }
    });
    socket.on('data', chunk => {
      if (closed) return;
      try {
        if (chunk.length > limit) return fail();
        reply += chunk.toString('utf8');
        if (reply.length > limit) return fail();
        const i = reply.indexOf('\n');
        if (i < 0) return;
        const result = JSON.parse(reply.slice(0, i));
        finish(i === reply.length - 1 && result?.ok === true && typeof result.status === 'string', result);
      } catch { fail(); }
    });
    timer = setTimeout(fail, body.kind === 'state' ? 4000 : history ? 45000 : isChat ? 109000 : 12000);
    timer.unref?.();
  } catch { fail(); }
  return fail;
}

function reset() {
  generation++;
  backfill?.reset();
  replies?.reset?.();
  uid = null;
  permitted = false;
  count?.('discarded', queue.length);
  queue.length = 0;
  seen.clear();
  stateRequest?.cancel?.();
  stateRequest = null;
  for (const request of active) request.cancel?.();
  active.clear();
  for (const request of responding) request.cancel?.();
  responding.clear();
}

function heartbeat(client = uid ? 'ready' : 'login') {
  if (stopping || stateRequest) return;
  const current = generation;
  const request = stateRequest = {};
  request.cancel = exchange({ kind: 'state', uid, client }, ok => {
    if (current !== generation || stopping) return;
    stateRequest = null;
    permitted = !!uid && ok;
    if (uid) count?.(ok ? 'ready_acks' : 'ready_no_ack');
    if (permitted) schedule();
    else {
      count?.('discarded', queue.length);
      queue.length = 0;
    }
  });
}

function onLogin(next) {
  if (stopping) return;
  // First validated login pins this process. A switch cannot silently turn
  // another QQ account into a source, even while the bridge is unavailable.
  if (!validUID(next) || (locked && next !== locked)) {
    if (uid) reset();
    heartbeat();
    return;
  }
  if (next !== uid) {
    reset();
    locked = uid = next;
  }
  heartbeat();
}

function onLogout() {
  if (stopping) return;
  reset();
  heartbeat();
}

function schedule() {
  if (scheduled || stopping || !permitted || !queue.length) return;
  scheduled = true;
  queueMicrotask(() => {
    scheduled = false;
    while (!stopping && permitted && queue.length && active.size < MAX_ACTIVE) {
      const event = queue.shift();
      const now = Math.floor(Date.now() / 1000);
      if (event.account !== uid) { count?.('discarded'); continue; }
      if (event.time < now - 60 || event.time > now + 5) { count?.('expired'); continue; }
      const request = {};
      active.add(request);
      count?.('submitted');
      request.cancel = exchange({ kind: 'message', event }, ok => {
        count?.(ok ? 'ack_ok' : 'ack_failed');
        active.delete(request);
        // Lost acknowledgements are ambiguous. Do not replay on this connection.
        schedule();
      });
    }
  });
}

async function respond(wc, event, start) {
  if (!replies || !permitted || start !== generation || event.account !== uid) return;
  count?.(event.direct ? 'direct' : 'mention');
  if (event.direct && event.uin) count?.('uin_known');
  if (responding.size >= 5) { count?.('reply_busy'); return; }
  const req = {};
  responding.add(req);
  try {
    const send = await replies.prepare(wc, event);
    if (!send) { count?.('no_route'); return; }
    if (!permitted || start !== generation || event.account !== uid) return;
    count?.('ready_to_reply');
    const result = await new Promise(resolve => {
      req.cancel = exchange({ kind: 'chat', event }, (ok, data) => resolve(ok ? data : null));
    });
    if (!permitted || start !== generation || event.account !== uid || stopping) return;
    if (result?.status !== 'reply' || result?.event_id !== event.event_id ||
        typeof result.reply !== 'string' || !result.reply.trim() || result.reply.length > 1500) {
      count?.('withheld');
      return;
    }
    count?.('generated');
    const sent = await send(result.reply);
    count?.(sent ? 'sent' : 'unconfirmed');
  } catch { count?.('unconfirmed'); }
  finally { responding.delete(req); }
}

function receive(packet, wc) {
  const frames = Array.isArray(packet) ? packet : [packet];
  if (permitted && frames.length > 16) count?.('ipc_frames_capped');
  const incoming = [];
  for (let i = 0; i < Math.min(16, frames.length); i++) {
    const f = own(frames, i);
    if (own(f, 'cmdName') === SESSION) {
      // LiteLoader 1.4.1 does not dispatch all array and IPC_DOWN variants.
      // Read just the public session UID, never the rest of the login payload.
      const next = own(own(f, 'payload'), 'uid');
      if (next !== uid) incoming.length = 0;
      onLogin(next);
    } else if (uid && (permitted || stateRequest)) {
      incoming.push(f);
    }
  }
  if (!uid || !incoming.length) return;
  const now = Math.floor(Date.now() / 1000);
  const events = extract(incoming, uid, now, count, !!replies);
  if (!events.length) return;
  for (const [key, expires] of seen) if (expires < now) seen.delete(key);
  for (const event of events) {
    if (!event.direct && !event.mention && queue.length + active.size >= MAX_BUFFERED) {
      count?.('queue_full'); continue;
    }
    const key = event.group + '/' + event.speaker + '/' + event.event_id;
    if (seen.has(key)) { count?.('duplicate'); continue; }
    if (seen.size >= MAX_SEEN) seen.delete(seen.keys().next().value);
    seen.set(key, event.time + 60);
    if (event.mention || event.direct) {
      const start = generation;
      queueMicrotask(() => void respond(wc, event, start));
      if (event.direct) continue;
    }
    if (queue.length + active.size >= MAX_BUFFERED) { count?.('queue_full'); continue; }
    const { account, group, speaker, event_id, text, time } = event;
    queue.push({ account, group, speaker, event_id, text, time });
    count?.('queued');
  }
  schedule();
}

function onBrowserWindowCreated(window) {
  if (stopping) return;
  try {
    const wc = window?.webContents;
    if (!wc || wc.isDestroyed?.() || windows.has(wc) || windows.size >= MAX_WINDOWS ||
        !Number.isSafeInteger(wc.id) || typeof wc.send !== 'function') return;
    const original = wc.send;
    const main = 'RM_IPCFROM_MAIN' + wc.id, down = 'IPC_DOWN_' + wc.id;
    const channels = new Set([main, 'RM_IPCFROM_' + wc.id, down]);
    let observing = true;
    function tapped(channel, ...args) {
      if (observing && !stopping && channels.has(channel)) {
        if (count && permitted) {
          count('ipc_ready');
          count(channel === main ? 'ipc_rm_main' : channel === down ? 'ipc_down' : 'ipc_rm');
        }
        let historical = false;
        try { historical = archive?.observe(wc, channel, args) === true; }
        catch { count?.('ipc_error'); }
        try { if (!historical) replies?.observe(wc, channel, args); } catch { count?.('ipc_error'); }
        try { if (!historical) receive(args.length > 1 ? args[1] : args[0], wc); }
        catch { count?.('ipc_error'); }
      }
      // Exactly one original call, preserving this, arguments, return and errors.
      return Reflect.apply(original, this, arguments);
    }
    function detach() {
      observing = false;
      count?.('windows_detached');
      windows.delete(wc);
      try { if (wc.send === tapped) wc.send = original; } catch { /* already closed */ }
      wc.removeListener?.('destroyed', detach);
    }
    wc.send = tapped;
    if (wc.send !== tapped) return;
    windows.set(wc, detach);
    count?.('windows_attached');
    wc.once?.('destroyed', detach);
  } catch { /* Window not available, do not interfere. */ }
}

function attachExisting() {
  if (stopping) return;
  try {
    for (const win of BrowserWindow.getAllWindows()) onBrowserWindowCreated(win);
  } catch { /* Electron may still be starting. */ }
}

function shutdown() {
  stopping = true;
  clearInterval(pulse);
  reset();
  for (const detach of windows.values()) detach();
  app.removeListener?.('browser-window-created', attachWindow);
  app.removeListener?.('ready', attachExisting);
}

function attachWindow(_event, win) { onBrowserWindowCreated(win); }

module.exports = { onLogin, onLogout, onBrowserWindowCreated };
const pulse = setInterval(() => {
  heartbeat();
  void backfill?.pulse();
  void metrics?.publish();
}, 10000);
pulse.unref?.();
app.once('before-quit', shutdown);
app.on('browser-window-created', attachWindow);
app.once('ready', attachExisting);
attachExisting();
heartbeat('loaded');
