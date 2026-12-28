// One native, explicitly approved and calibrated session. The model and page
// have no endpoint or function for injecting arbitrary records or identities.
import { createHash } from 'node:crypto';
import { nativeMessage } from './qq-reception.js';
import { clean } from './everything-memory.js';

const hash = (...parts) => createHash('sha256').update(JSON.stringify(parts)).digest('hex');
const own = (v, key) => v && typeof v === 'object' ? Object.getOwnPropertyDescriptor(v, key)?.value : undefined;
const testText = /龙魂(?:校准|测试|续句)-|^（发言者只 @ 了我）$|^绑定\s*[a-z0-9]{5}-[a-z0-9]{5}$/iu;
const statuses = new Set(['pending', 'processing', 'done', 'failed', 'skipped']);
const blockedRecord = ['isRobot','isBot','senderIsBot','senderIsRobot','isSelf','isSystem','isTemp','isSimulated',
  'isRecalled','isHistory','isMock','isTest','isSynthetic','isLocalMsg','isForward'];
const extraElements = ['flashPicElement','flashElement','multiForwardElement','grayTipElement','walletElement',
  'markdownElement','textGiftElement','recordElement','structLongMsgElement','emojiElement'];
function valid(text, max) {
  if (!clean(text, max)) return false;
  const s = text.normalize('NFKC').replace(/[\p{Cf}\ufe00-\ufe0f]/gu, '');
  return !testText.test(s) &&
    !/(?:https?|file):\/\/|\bu_[a-z\d_-]{4,100}\b|(?:密码|口令|私钥|密钥|令牌|验证码|passw(?:or)?d|cookie|secret|access[_ -]?key|api[_ -]?key|token|bearer)\s*(?:[=:]|是|为|\s)\s*\S+/iu.test(s) &&
    !/(?:\beyJ[\w-]{8,}\.[\w-]+\.[\w-]+|(?<![\w-])[\w-]{32,}(?![\w-]))/u.test(s);
}
const CAPACITY = 64, MAX_AGE = 60_000, PARALLEL = 3;

export function createGroupSummary({ uid, groupId, mode, bridge, authorize, notify, now = Date.now }) {
  const account = hash('longhun:v1:account', uid);
  const group = hash('longhun:v1:group', account, groupId);
  const scope = sender => ({ account, group, speaker: hash('longhun:v1:speaker', group, sender) });
  const seen = new Map(), pending = [], controller = new AbortController();
  const stats = { mode, accepted: 0, duplicate: 0, dropped: 0, failed: 0, replicaPending: 0, last: 'calibrating' };
  let active = 0, route = null, since = null, timer;
  function signalUI() {
    if (timer || controller.signal.aborted) return;
    timer = setTimeout(() => {
      timer = undefined;
      if (!controller.signal.aborted) {
        try { notify(); } catch { /* the settings window was destroyed */ }
      }
    }, 250);
    timer.unref?.();
  }
  function close() {
    controller.abort(); clearTimeout(timer);
    route = null; seen.clear(); pending.length = 0;
  }
  function authorized() {
    try { return !controller.signal.aborted && !!route && authorize(route); }
    catch { return false; }
  }
  const deadline = ms => AbortSignal.any([controller.signal, AbortSignal.timeout(ms)]);
  function rejected(code) {
    stats.last = code;
    stats.failed++;
  }
  async function send(item) {
    if (!authorized()) { rejected('revoked'); close(); return; }
    const fresh = () => authorized() && now() >= item.received && now() - item.received < MAX_AGE;
    if (!fresh()) { stats.dropped++; stats.last = 'expired'; return; }
    try {
      const { json: r, replica } = await bridge.groupPost('ingest', item.payload, deadline(11000), fresh);
      if (!authorized()) { if (!controller.signal.aborted) rejected('revoked'); close(); return; }
      if (!Number.isSafeInteger(r?.id) || r.id < 1 || !statuses.has(r.status) || typeof r.duplicate !== 'boolean') {
        rejected('invalid');
        return;
      }
      if (replica === 'pending') stats.replicaPending++;
      if (r.status === 'failed' || r.status === 'skipped') rejected(r.status);
      else {
        stats.last = replica === 'pending' ? 'replica' : r.status;
        if (r.duplicate) stats.duplicate++;
        else stats.accepted++;
      }
    } catch (error) {
      // Never replay an ambiguous write automatically. The server also keeps a
      // stable event ID so genuine redelivery cannot create another summary.
      if (!controller.signal.aborted) {
        if (!authorized()) { rejected('revoked'); close(); return; }
        rejected(error?.code === 'EVERYTHING_CHANGED' ? 'rejected' : 'offline');
      }
    }
  }
  function drain() {
    while (active < PARALLEL && pending.length && !controller.signal.aborted) {
      const item = pending.shift();
      active++;
      void send(item).finally(() => { active--; signalUI(); drain(); });
    }
  }
  return Object.freeze({
    close,
    snapshot: () => ({ ...stats, queued: pending.length + active }),
    calibrate(wc, timestamp) {
      if (route || controller.signal.aborted || !authorize(wc)) return false;
      route = wc; since = timestamp; stats.last = 'ready';
      return true;
    },
    receive(record) {
      if (!route || controller.signal.aborted || blockedRecord.some(k => own(record, k))) return;
      if (own(record,'botInfo') != null || own(record,'robotInfo') != null) return;
      const clock = now();
      const msg = nativeMessage(record, clock, Math.max(since, clock - 20000), groupId, uid, false, false, 1500);
      if (!msg || msg.senderUid === uid || !/^[1-9]\d{0,21}$/.test(msg.id) ||
          clock - msg.timestampMs > 20000 || !valid(msg.text, 1500) || !/[^\s\p{Cf}]/u.test(msg.text)) return;
      const parts = own(record, 'elements');
      for (let i = 0; i < parts.length; i++) {
        if (extraElements.some(k => own(own(parts, i), k) != null)) return;
      }
      if (seen.has(msg.id)) return;
      for (const [id, prior] of seen) {
        if (clock - prior.at < MAX_AGE) break;
        seen.delete(id);
      }
      if (seen.size >= 2048 || pending.length + active >= CAPACITY) {
        stats.dropped++; stats.last = 'overflow'; signalUI(); return;
      }
      const actor = scope(msg.senderUid);
      const event_id = hash('longhun:v1:event', actor.speaker, msg.id);
      seen.set(msg.id, { at: clock, check: hash(actor.speaker, msg.text, msg.realMention) });
      pending.push({ received: clock, payload: { ...actor, event_id, text: msg.text } });
      if (pending.length === 1) queueMicrotask(drain);
      signalUI();
    },
    async recall(input, live, signal) {
      const actor = scope(input.senderUid);
      const approved = () => authorized() && live() && input.groupId === groupId && input.directed === true &&
        input.wakeReason === 'mention' && !input.voice && !input.picture && input.senderUid !== uid &&
        seen.get(input.eventId)?.check === hash(actor.speaker, input.text, true);
      try {
        if (!approved()) return '';
        const timeout = deadline(1500);
        const lease = signal ? AbortSignal.any([signal, timeout]) : timeout;
        const { json } = await bridge.groupPost('recall', { ...actor, query: input.text }, lease, approved);
        const context = json?.context;
        if (!approved() || lease.aborted || !valid(context, 2400) || Array.from(context).length > 1200) return '';
        return context;
      } catch { return ''; }
    }
  });
}
