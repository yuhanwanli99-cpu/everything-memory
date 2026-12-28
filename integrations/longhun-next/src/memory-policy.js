const issue = code => { throw Object.assign(new Error(code), { code }); };
export const MEMORY_WEIGHTS = Object.freeze({ recency: 4, correction: 7, decision: 5, task: 6 });
export const DEFAULT_MEMORY_POLICY = Object.freeze({ enabled: false, budgetTokens: 600000, modelLimitTokens: 600000, weights: MEMORY_WEIGHTS });
export const COMPACT_AT = .5, TARGET_RATIO = .3;
export const MAX_MEMORY_WIRE_BYTES = 1024 * 1024;
const fields = (value, keys) => value && typeof value === 'object' && !Array.isArray(value) &&
  Reflect.ownKeys(value).length === keys.length && keys.every(k => Object.hasOwn(Object.getOwnPropertyDescriptor(value, k) ?? {}, 'value'));
const within = (value, min, max) => Number.isSafeInteger(value) && value >= min && value <= max;
export const byteEstimate = value => Buffer.byteLength(typeof value === 'string' ? value : JSON.stringify(value), 'utf8');

export function validateMemoryPolicy(value) {
  const keys = Object.keys(MEMORY_WEIGHTS);
  if (!fields(value, Object.keys(DEFAULT_MEMORY_POLICY)) || typeof value.enabled !== 'boolean' ||
      !within(value.budgetTokens, 2048, 1_048_576) || !within(value.modelLimitTokens, 2048, 1_048_576) ||
      !fields(value.weights, keys) || keys.some(k => !within(value.weights[k], 0, 10)) || !keys.some(k => value.weights[k] > 0)) issue('MEMORY_POLICY_INVALID');
  return Object.freeze({ enabled: value.enabled, budgetTokens: value.budgetTokens, modelLimitTokens: value.modelLimitTokens,
    weights: Object.freeze(Object.fromEntries(keys.map(k => [k, value.weights[k]]))) });
}

export function scrubMemory(text) {
  return String(text).replace(/\b(?:Bearer\s+)[A-Za-z0-9._~+/=-]{6,}/gi, 'Bearer [已隐藏]')
    .replace(/\bsk-[A-Za-z0-9_-]{8,}/gi, '[已隐藏]')
    .replace(/((?:api[_ -]?key|access[_ -]?token|password|密码|密钥|cookie)\s*[=:：]\s*)([^\s,，;；]{1,4096})/gi, '$1[已隐藏]')
    .replace(/([?&](?:api_key|token|auth|sig|signature|rkey|skey)=)[^&#\s]+/gi, '$1[已隐藏]')
    .replace(/data:[a-z0-9.+/-]+;base64,[A-Za-z0-9+/=]+/gi, '[媒体内容未归档]')
    .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, ' ');
}

const packet = (facts, summary, recent) => ({ facts, summary: summary.map(({ kind, text }) => ({ kind, text })),
  recent: recent.map(({ u, a }) => ({ user: u, assistant: a })) });
const bits = value => value ? byteEstimate(value) : 0;

function classified(text) {
  if (/(?:更正|纠正|以.{0,40}为准|改成|更改为|此前.{0,16}有误|correction|actually)/i.test(text)) return 'correction';
  if (/(?:决定|约定|确定|同意|采用|选择|confirmed|decided)/i.test(text)) return 'decision';
  if (/(?:待办|接下来|下一步|明天|未完成|提醒|todo|follow up)/i.test(text)) return 'task';
  return 'recency';
}

function excerpts(prior, prefix, weights, cap) {
  const local = prefix.flatMap(e => [e.u, e.a].flatMap((v, index) => {
    const text = Array.from(v.trim()).slice(0, 240).join('');
    return text ? [{ seq: e.seq, kind: classified(text), text: (index ? '助手：' : '发言者：') + text }] : [];
  }));
  const rank = [...prior, ...local].slice(-6000);
  const newest = rank.at(-1)?.seq ?? 0, oldest = rank[0]?.seq ?? 0;
  const score = i => weights[i.kind] * 2 + weights.recency * (i.seq - oldest) / Math.max(1, newest - oldest);
  rank.sort((a, b) => score(b) - score(a) || b.seq - a.seq);
  const kept = [], seen = new Set();
  let used = 2;
  for (const item of rank) {
    if (kept.length >= 1000) break;
    if (seen.has(item.text)) continue;
    const size = byteEstimate(item) + 1;
    if (used + size > cap) continue;
    kept.push(item); seen.add(item.text); used += size;
  }
  return kept.sort((a, b) => a.seq - b.seq);
}

// A local, extractive compactor. No model calls or archive deletions.
export function planMemoryContext({ policy, baselineBytes, anchor = 0, prior = [], episodes = [], facts = [] }) {
  const budget = Math.min(policy.budgetTokens, policy.modelLimitTokens);
  const reserve = Math.floor(budget / 8);
  const base = baselineBytes + reserve;
  const target = Math.floor(budget * TARGET_RATIO);
  if (!Number.isSafeInteger(baselineBytes) || baselineBytes < 0 || base > budget) issue('MEMORY_CONTEXT_LIMIT');
  const contextCeiling = Math.min(budget - base, MAX_MEMORY_WIRE_BYTES);
  const raw = packet(facts, prior, episodes);
  let context = facts.length || prior.length || episodes.length ? JSON.stringify(raw) : '',
    reset = null, compacted = false, targetMet = true;
  if (base + bits(context) >= budget * COMPACT_AT && context) {
    compacted = true;
    const allowance = Math.min(contextCeiling, Math.max(0, target - base));
    const maxFacts = Math.floor(allowance * .4);
    const keptFacts = [];
    for (const row of facts) if (byteEstimate([...keptFacts, row]) <= maxFacts) keptFacts.push(row);
    const recent = [];
    const tailCap = Math.min(Math.floor(budget / 8), Math.floor(allowance * .56));
    let tailSize = 2, index = episodes.length;
    while (index > 0) {
      const last = episodes[index - 1], size = byteEstimate({ user: last.u, assistant: last.a }) + 1;
      if (tailSize + size > tailCap) break;
      recent.unshift(last); tailSize += size; index--;
    }
    const prefix = episodes.slice(0, index);
    const summaryCap = Math.max(0, Math.min(Math.floor(budget / 16), allowance - byteEstimate(packet(keptFacts, [], recent)) - 8));
    const summary = excerpts(prior, prefix, policy.weights, summaryCap);
    // If the current prompt leaves no room for useful excerpts, do not advance
    // the watermark and silently drop the entire archive from future turns.
    if (summary.length && (prefix.length || prior.length)) reset = { covered: prefix.at(-1)?.seq ?? anchor, items: summary };
    context = keptFacts.length || summary.length || recent.length ? JSON.stringify(packet(keptFacts, summary, recent)) : '';
    targetMet = base + bits(context) <= target;
  }
  if (bits(context) > contextCeiling) issue('MEMORY_CONTEXT_LIMIT');
  return Object.freeze({ context, reset, report: Object.freeze({ budget, estimate: base + bits(context), reserve, compacted, targetMet,
    targetPercent: 30, thresholdPercent: 50, retainedFacts: context ? JSON.parse(context).facts.length : 0 }) });
}
