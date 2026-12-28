// Main process only. Renderer and model never supply URLs, queries or POST bodies.
import { request as httpRequest } from 'node:http';
import { createHash } from 'node:crypto';
import { scrubMemory } from './memory-policy.js';

const unavailable = 'EVERYTHING_UNAVAILABLE';
const ineligible = 'EVERYTHING_INELIGIBLE';
const changed = 'EVERYTHING_CHANGED';
const unknown = 'EVERYTHING_UNKNOWN';
const fail = code => { throw Object.assign(Error(code), { code }); };
const positive = n => Number.isSafeInteger(n) && n > 0;
const digest = parts => createHash('sha256').update(JSON.stringify(parts)).digest('hex');
const sizeLimit = 128 * 1024;

export function clean(text, max) {
  if (typeof text !== 'string' || !text.trim() || text.length > max ||
      /[\p{Cs}\p{Bidi_Control}\u0000-\u0008\u000b-\u001f\u007f]/u.test(text)) return false;
  const s = text.normalize('NFKC').replace(/[\p{Cf}\ufe00-\ufe0f]/gu, '');
  return scrubMemory(text) === text && scrubMemory(s) === s && !/(?:密码|口令|密钥|令牌|私钥|验证码|cookie|passw(?:or)?d|api[_ -]?key|secret|token)\s*(?:是|为|[:=])|(?:sk[-_]|gh[pousr]_)[\w-]{8,}|PRIVATE KEY|:\/\/[^\s/]+:[^\s/]+@|\[已隐藏/ui.test(s)
    && !/EVQ1-|1QVE|[A-Z0-9]{6}(?:-[A-Z0-9]{6}){3}/i.test(s.replace(/\s/g, ''));
}

// Bypass environment proxies, follow no redirects, limit the entire body and clock.
// request is injectable from offline tests only. Production always uses 127.0.0.1.
function jsonRequest(request, path, signal, payload) {
  const body = payload && Buffer.from(JSON.stringify(payload));
  return new Promise((resolve, reject) => {
    const req = request({
      hostname: '127.0.0.1', port: 18428, agent: false, signal, path,
      method: body ? 'POST' : 'GET',
      headers: { Accept: 'application/json', ...(body ? {
        'Content-Type': 'application/json', 'Content-Length': body.length
      } : {}) }
    }, res => {
      const status = res.statusCode;
      const stop = reason => { reject(reason); res.destroy(); };
      res.on('error', reject);
      if (status !== 200) return stop(status);
      if (!/^application\/json\s*(?:;|$)/i.test(res.headers['content-type'] || '') ||
          Number(res.headers['content-length']) > sizeLimit) return stop(0);
      const chunks = [];
      let size = 0;
      res.on('data', bytes => {
        size += bytes.length;
        if (size > sizeLimit) return stop(0);
        chunks.push(bytes);
      });
      res.on('end', () => {
        try {
          if (!res.complete) return reject(0);
          const json = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks)));
          resolve({ json, replica: res.headers['x-everything-replica'] });
        } catch { reject(0); }
      });
    });
    req.on('error', reject);
    req.end(body);
  }).catch(reason => {
    if (body) fail([400, 401, 403, 404, 409, 413, 422].includes(reason) ? changed : unknown);
    fail(reason === 404 ? ineligible : unavailable);
  });
}

function selected(data, id) {
  const r = data?.record;
  if (!r || r.id !== id || !positive(r.version) || r.is_current !== true ||
      r.kind !== 'note' || r.actor !== 'owner' || r.source !== '龙魂共享' || !clean(r.text, 600) ||
      !Array.isArray(data.contradicts) || data.contradicts.length ||
      !Array.isArray(data.uncertain) || data.uncertain.length) fail(ineligible);
  // Never project history, feedback, conversation quotes, actor IDs or metadata.
  return { pin: { id, version: r.version, digest: digest([id, r.version, r.text]) }, text: r.text };
}

function relevant(query, text) {
  const haystack = text.normalize('NFKC').toLowerCase();
  const words = query.normalize('NFKC').toLowerCase().slice(0, 256)
    .match(/[\p{Script=Han}]{2,}|[a-z0-9]{2,}/gu) ?? [];
  for (const word of words) {
    if (/^[a-z0-9]/.test(word)) {
      if (haystack.includes(word)) return true;
    } else for (let i = 0; i < word.length - 1; i++) {
      const term = word.slice(i, i + 2);
      if (!/^(什么|怎么|这个|那个|可以|我们|你们|就是|一下|一个|时候|哪里|知道|现在)$/.test(term)
          && haystack.includes(term)) return true;
    }
  }
  return false;
}

function approvedFact(store, binding, p) {
  const view = store.view(binding.uid, binding.id).selected;
  const row = view.facts.find(x => x.lane === 'fact' && x.key === p.key && x.value === p.value);
  if (!row) fail(changed);
  if (!clean(row.key, 80) || !clean(row.value, 800)) fail(ineligible);
  // One external event per reviewed label in this precise scope. Changed values
  // require a correction in Everything, never silent duplicate/conflicting notes.
  const label = row.key.normalize('NFKC').toLowerCase().trim();
  return {
    text: '群友资料 · ' + row.key + '\n' + row.value, kind: 'note', actor: 'other',
    source: '龙魂群聊 · 已审核', external_id: 'longhun:fact:' + digest([binding.id, label])
  };
}

export function createEverythingBridge({ request = httpRequest, confirm } = {}) {
  async function ready(signal) {
    const { json: s } = await jsonRequest(request, '/api/status', signal);
    if (s?.app !== 'everything-memory' || s.demo !== false || s.deployment?.kind !== 'vps' ||
        (s.deployment.role === 'recovered' && s.deployment.ha?.role !== 'promoted') ||
        s.deployment.ha?.lease_valid === false) fail(unavailable);
  }
  async function read(id, signal) {
    if (!positive(id)) fail(ineligible);
    // Older Everything builds ignore the projection. Always recheck the same
    // allowlist in the main process before any renderer or model can see text.
    return selected((await jsonRequest(request, '/api/memories/' + id + '?projection=longhun', signal)).json, id);
  }
  async function approve(owner, message, detail) {
    if (typeof confirm !== 'function' || await confirm(owner, message, detail) !== true) fail('EVERYTHING_CANCELLED');
  }
  return Object.freeze({
    async groupPost(action, body, signal, authorized) {
      if (!['ingest', 'recall'].includes(action) || !authorized()) fail(changed);
      await ready(signal);
      if (signal.aborted || !authorized()) fail(changed);
      const result = await jsonRequest(request, '/api/longhun/' + action, signal, body);
      if (signal.aborted || !authorized()) fail(changed);
      return result;
    },
    async manage({ store, uid, p, owner, check }) {
      check();
      if (p.action === 'unpin') {
        if (!positive(p.id)) fail(ineligible);
        const pins = store.view(uid, p.scopeId).selected.pins;
        const pin = pins.find(x => x.id === p.id);
        if (!pin) fail(changed);
        store.unpin(uid, p.scopeId, p.id);
        return { ok: true, id: pin.id, version: pin.version };
      }
      const binding = store.adminBinding(uid, p.scopeId);
      const target = (p.archive === 'auto' ? '自动回复' : '手动工作台') + ' · 群 ' + binding.groupId +
        ' · 发言者 …' + binding.senderUid.slice(-6) + ' · 范围 ' + binding.id.slice(0, 10);
      const verify = () => {
        check();
        if (store.adminBinding(uid, p.scopeId).id !== binding.id) fail(changed);
      };
      if (p.action === 'pin') {
        if (!positive(p.id)) fail(ineligible);
        const signal = AbortSignal.timeout(4500);
        await ready(signal);
        verify();
        const { pin, text } = await read(p.id, signal);
        verify();
        await approve(owner, '允许龙魂在该群使用这条笔记？',
          target + '\nEverything #' + pin.id + ' · 第 ' + pin.version + ' 版\n' +
          '匹配的资料会提供给龙魂当前模型，群内所有人可能看到回复。更正或删除后停止引用。\n\n' + text);
        verify();
        const fresh = AbortSignal.timeout(4500);
        await ready(fresh);
        verify();
        const current = await read(p.id, fresh);
        verify();
        if (current.pin.digest !== pin.digest) fail(changed);
        store.pin(uid, p.scopeId, pin);
        return { ok: true, id: pin.id, version: pin.version };
      }
      if (p.action !== 'export') fail(ineligible);
      const note = approvedFact(store, binding, p);
      await approve(owner, '将这条已批准的群资料存入个人库？',
        target + '\n以他人笔记存入 Everything。网页、可访问个人库的 QQ 私聊和 MCP 均可检索。' +
        '两端独立保存，删除时需分别处理。\n\n' + note.text);
      verify();
      await ready(AbortSignal.timeout(4500));
      verify();
      const body = approvedFact(store, binding, p);
      const { json: r, replica } = await jsonRequest(request, '/api/memories', AbortSignal.timeout(11000), body);
      try { check(); } catch { fail(unknown); }
      if (!positive(r?.id) || !positive(r?.version) || r.external_id !== note.external_id ||
          r.source !== note.source || r.actor !== 'other' || r.is_current !== true) fail(unknown);
      if (r.kind !== 'note' || r.text !== note.text) fail(changed);
      return { ok: true, id: r.id, version: r.version,
        ...(['confirmed','pending'].includes(replica) ? { replica } : {}) };
    },

    async recall(store, binding, query, authorized, signal) {
      // A disconnected tunnel or a withdrawn grant must not stop ordinary replies.
      try {
        const pins = store.pins(binding);
        if (!pins.length || pins.length > 3 || !authorized()) return [];
        const timeout = AbortSignal.timeout(1500);
        const deadline = signal ? AbortSignal.any([signal, timeout]) : timeout;
        await ready(deadline);
        if (!authorized()) return [];
        const rows = await Promise.allSettled(pins.map(pin => read(pin.id, deadline)));
        if (deadline.aborted || !authorized()) return [];
        const live = store.pins(binding);
        const result = [];
        for (const [i, row] of rows.entries()) {
          if (row.status !== 'fulfilled') continue;
          const { pin, text } = row.value;
          if (pin.digest === pins[i].digest && pin.version === pins[i].version &&
              live.some(x => x.id === pin.id && x.version === pin.version && x.digest === pin.digest) &&
              relevant(query, text)) result.push({ key: 'Everything 群资料', value: text, shared: true });
        }
        return result;
      } catch { return []; }
    }
  });
}
