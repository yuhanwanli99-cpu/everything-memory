const ACCOUNT = /^u_[A-Za-z0-9_-]{4,100}$/;
const GROUP = /^[1-9]\d{4,13}$/;
const EVENT = /^\d{1,22}$/;
const BAD_TEXT = /[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/u;
const LIMIT = 5000;
const MAX_SEEN = 1152;
const validId = (value, check) => typeof value === 'string' && check.test(value);
const own = (o, key) => o && typeof o === 'object' ? Object.getOwnPropertyDescriptor(o, key)?.value : undefined;
const badConfig = () => { throw Object.assign(Error('DELIVERY_PROOF_CONFIG_INVALID'), { code: 'DELIVERY_PROOF_CONFIG_INVALID' }); };

function normalize(text) {
  if (typeof text !== 'string' || text.length > LIMIT || !text.trim() || !text.isWellFormed()) return null;
  const normalized = text.replace(/\r\n/g, '\n');
  return BAD_TEXT.test(normalized) ? null : normalized;
}

/**
 * Feed this only passive own-send events already bound by the host to the same
 * calibrated QQ window; this helper does not observe, read or write QQ itself.
 * Matching proves that a new own-account echo was seen, not how the operator
 * submitted the message. A multi-part clipboard preview still expects ONE text
 * echo including all line breaks, never native burst delivery.
 */
export function createManualSendProof({ robotUid, groupId, text, startedAt, now = Date.now, timeoutMs = 45000, seenEventIds = [] } = {}) {
  let expected = normalize(text);
  text = undefined;
  if (!validId(robotUid, ACCOUNT) || !validId(groupId, GROUP) || !expected || !Number.isSafeInteger(startedAt) || startedAt < 0 ||
      typeof now !== 'function' || !Number.isSafeInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 60000 ||
      !Number.isSafeInteger(startedAt + timeoutMs) || !Array.isArray(seenEventIds) || seenEventIds.length > 1024) badConfig();
  const expiresAt = startedAt + timeoutMs, seen = new Set();
  for (let i = 0; i < seenEventIds.length; i++) {
    const value = own(seenEventIds, String(i));
    if (!validId(value, EVENT)) badConfig();
    seen.add(value);
  }
  seenEventIds = undefined;
  let state = 'awaiting', observedAt;
  function finish(next) { state = next; expected = null; seen.clear(); }
  function check(clock) {
    if (state === 'awaiting' && !Number.isSafeInteger(clock)) finish('cancelled');
    else if (state === 'awaiting' && clock >= expiresAt) finish('expired');
    return state === 'awaiting';
  }
  return Object.freeze({
    observe(frame) {
      const clock = now();
      if (!check(clock) || clock < startedAt || own(frame, 'senderUid') !== robotUid || own(frame, 'groupId') !== groupId) return false;
      const id = own(frame, 'eventId'), time = own(frame, 'timestampMs');
      // Intentionally do not round startedAt down to the QQ clock's second.
      // An event whose timestamp precedes approval is ambiguous, even if its
      // payload is otherwise exact and the same text was really pasted later.
      if (!validId(id, EVENT) || seen.has(id) || !Number.isSafeInteger(time) || time < startedAt || time > clock + 2000 || time >= expiresAt) return false;
      if (seen.size >= MAX_SEEN) { finish('cancelled'); return false; }
      seen.add(id);
      if (normalize(own(frame, 'text')) !== expected) return false;
      observedAt = clock;
      finish('matched');
      return true;
    },
    status() {
      check(now());
      return Object.freeze({ status: state, matched: state === 'matched', expiresAt, nativeSend: false,
        ...(Number.isSafeInteger(observedAt) ? { observedAt } : {}) });
    },
    cancel() { if (state === 'awaiting') finish('cancelled'); }
  });
}
