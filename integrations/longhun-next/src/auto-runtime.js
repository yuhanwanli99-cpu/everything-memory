import { DEFAULT_V2_TOOLING } from './v2-tooling.js';

// A run starts with no implicit access to new data. Old renderers ask for none of these options.
export const RUNTIME_VERSION = '0.3.15';
export const AUTO_DEFAULTS = Object.freeze({ queue: false, memory: false, tools: false });
export const AUTO_WEB = Object.freeze(['webSearch', 'webFetch', 'webReadLink']);
export const AUTO_LOCAL = Object.freeze(['socialState', 'getPrompt', 'getMessageDetail', 'reportFeedback']);
export const AUTO_MEMORY = Object.freeze(['memoryQuery', 'memoryAppend', 'memoryRemove', 'memoryClear', 'slangQuery', 'slangSubmit', 'observedRecent', 'ownDrafts', 'observedActivity']);
export function autoOptions(raw) {
  const keys = Object.keys(AUTO_DEFAULTS);
  // A 0.3.0 payload cannot grant access to unmentioned group text.
  if (raw && Object.hasOwn(raw, 'ordinary')) keys.push('ordinary');
  if (raw && Object.hasOwn(raw, 'ordinaryWeb')) keys.push('ordinaryWeb');
  for (const key of ['pictures','soloPictures','voice','voiceTest','stickers','stickerTest']) if (raw && Object.hasOwn(raw, key)) keys.push(key);
  const invalid = () => { throw Object.assign(Error('V2_TOOLING_INVALID'), { code: 'V2_TOOLING_INVALID' }); };
  if (!raw || typeof raw !== 'object' || Array.isArray(raw) || Reflect.ownKeys(raw).length !== keys.length) invalid();
  const out = {};
  for (const k of keys) {
    const value = Object.getOwnPropertyDescriptor(raw, k)?.value;
    if (typeof value !== 'boolean') invalid();
    out[k] = value;
  }
  if (out.ordinaryWeb === true && out.ordinary !== true) invalid();
  if (out.soloPictures && (!out.pictures || !out.ordinary)) invalid();
  if(out.stickerTest && (!out.stickers||out.ordinary||out.ordinaryWeb||out.queue||out.tools||out.memory||out.pictures||out.voice||out.voiceTest))invalid();
  if(out.voiceTest && out.stickers)invalid();
  if (out.voiceTest && (!out.voice || out.ordinary || out.ordinaryWeb || out.pictures || out.queue || out.memory || out.tools)) invalid();
  if (out.voice && !out.voiceTest && !out.ordinary) invalid();
  return Object.freeze(out);
}
export function automaticTools(saved, options = AUTO_DEFAULTS) {
  const enabled = [...AUTO_WEB, ...(options.tools ? AUTO_LOCAL : []), ...(options.memory && options.tools ? AUTO_MEMORY : [])];
  if (options.queue && options.tools) enabled.push('waitMessages');
  const tools = { ...DEFAULT_V2_TOOLING.tools };
  for (const key of enabled) tools[key] = saved.tools[key] === true;
  return Object.freeze({ ...DEFAULT_V2_TOOLING, maxWaitSeconds: saved.maxWaitSeconds ?? DEFAULT_V2_TOOLING.maxWaitSeconds, tools: Object.freeze(tools) });
}

// No disk queue. Only checked, in-scope messages from the current run may enter.
// Never re-enqueue a model request, dispatched job, or old login's work.
export const QUEUE_CAPACITY = 8, PER_SPEAKER = 2, QUEUE_TTL = 90000;
// Ordinary conversation ages out sooner: don't interject into a stale thread.
const ttl = input => input.directed === false ? 20000 : QUEUE_TTL;
export function createAutoInbox({ now = Date.now, delayFor = () => 0 } = {}) {
  const pending = [];
  let expired = 0, overflow = 0, waiter;
  const cancelled = () => Object.assign(Error('AGENT_CANCELLED'), { code: 'AGENT_CANCELLED' });
  function prune(clock) {
    for (let i = pending.length - 1; i >= 0; i--) {
      if (pending[i].created > clock || clock - pending[i].created >= ttl(pending[i].input)) {
        pending.splice(i, 1); expired++;
      }
    }
  }
  return Object.freeze({
    offer(input) {
      const clock = now(); prune(clock);
      if (waiter && (clock >= waiter.end || clock < waiter.start)) waiter.finish();
      if (!input.picture && input.directed !== false && waiter?.actor === input.senderUid) { waiter.finish(input); return true; }
      const same = row => row.input.senderUid === input.senderUid;
      const fullActor = pending.filter(same).length >= PER_SPEAKER;
      if (pending.length >= QUEUE_CAPACITY || fullActor) {
        overflow++;
        // A plain message must not displace an explicit mention, even at the per-sender limit.
        const victim = input.directed === true ? pending.findIndex(row => row.input.directed === false && (!fullActor || same(row))) : -1;
        if (victim < 0) return false;
        pending.splice(victim, 1);
      }
      pending.push({ input, created: clock }); return true;
    },
    // Consume one same-speaker mention instead of replying twice. No group scan, no transcripts on disk.
    followup(actor, ms, signal) {
      if (waiter || !Number.isInteger(ms) || ms < 1000 || ms > 20000 || signal.aborted) throw cancelled();
      const start = now(); prune(start);
      return new Promise((resolve, reject) => {
        const finish = (input, error) => {
          if (waiter !== lease) return;
          waiter = null; clearTimeout(timer); signal.removeEventListener('abort', cancel);
          if (error) reject(error);
          else resolve(input ? { status:'message_arrived', text:input.text } : { status:'timeout' });
        };
        const cancel = () => finish(null, cancelled());
        const lease = waiter = { actor, start, end:start + ms, finish, cancel };
        const timer = setTimeout(finish, ms);
        signal.addEventListener('abort', cancel, { once:true });
        const i = pending.findIndex(row => !row.input.picture && row.input.directed !== false && row.input.senderUid === actor);
        if (i >= 0) finish(pending.splice(i, 1)[0].input);
      });
    },
    get waiting() { return !!waiter; },
    take(busy) {
      const clock = now(); prune(clock);
      let delay = Infinity, ordinaryIndex = -1;
      for (let i = 0; i < pending.length; i++) {
        const item = pending[i];
        delay = Math.min(delay, item.created + ttl(item.input) - clock);
        if (busy) continue;
        const wait = delayFor(item.input.senderUid, item.input.directed === false);
        if (wait === 0) {
          if (item.input.directed !== false) return { input: pending.splice(i, 1)[0].input };
          if (ordinaryIndex < 0) ordinaryIndex = i;
        }
        if (Number.isFinite(wait) && wait > 0) delay = Math.min(delay, wait);
      }
      if (ordinaryIndex >= 0) return { input: pending.splice(ordinaryIndex, 1)[0].input };
      return Number.isFinite(delay) ? { delay: Math.max(1, Math.ceil(delay)) } : {};
    },
    clear() { waiter?.cancel(); const n = pending.length; pending.length = 0; return n; },
    stats() { return { queued: pending.length, expired, overflow }; }
  });
}

// Only provider-supplied counts are usable. Do not report Pi's mandatory zero placeholders as usage.
export function createRunMetrics() {
  let requests = 0, reported = 0, total = 0, failed = 0, lastMs = null;
  const count = v => Number.isSafeInteger(v) && v >= 0;
  return Object.freeze({
    begin() { requests++; },
    usage(raw) {
      const value = raw?.total_tokens ?? (count(raw?.prompt_tokens) && count(raw?.completion_tokens)
        ? raw.prompt_tokens + raw.completion_tokens : null);
      if (count(value) && count(total + value) && reported < requests) { total += value; reported++; }
    },
    finish(success, elapsed) { if (!success) failed++; lastMs = Math.max(0, Math.round(elapsed)); },
    snapshot() { return { requests, reported, total: reported ? total : null, failed, lastMs }; }
  });
}
