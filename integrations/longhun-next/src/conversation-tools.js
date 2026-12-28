import { createHash } from 'node:crypto';
import { scrubMemory } from './memory-policy.js';

const UID = /^u_[A-Za-z0-9_-]{4,100}$/;
const GROUP = /^[1-9]\d{4,13}$/;
const EVENT = /^\d{1,22}$/;
const MAX_SCOPES = 32;
const MAX_RECORDS = 64;
const MAX_DEDUPE = 256;
const MAX_TEXT = 600;
const MAX_LIMIT = 8;
const RESULT_BUDGET = 2300;
// Reserve space for counters, the returned cursor, and their field names.
const ROW_BUDGET = RESULT_BUDGET - 512;
const DEFAULT_LIMIT = 4;
const SOURCE = Object.freeze({ scope: 'reviewed_workbench', nativeQQ: false });
const fail = code => { throw Object.assign(Error(code), { code }); };

function properties(raw, keys) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw) || Reflect.ownKeys(raw).length !== keys.length) fail('CONVERSATION_INVALID');
  const result = Object.create(null);
  for (const key of keys) {
    const item = Object.getOwnPropertyDescriptor(raw, key);
    if (!item || !Object.hasOwn(item, 'value')) fail('CONVERSATION_INVALID');
    result[key] = item.value;
  }
  return result;
}

function limitOf(input) {
  if (input === undefined || input && typeof input === 'object' && !Array.isArray(input) && Reflect.ownKeys(input).length === 0) return DEFAULT_LIMIT;
  const { limit } = properties(input, ['limit']);
  if (!Number.isSafeInteger(limit) || limit < 1 || limit > MAX_LIMIT) fail('CONVERSATION_INVALID');
  return limit;
}

const yes = action => { try { return action() === true; } catch { return false; } };

function addCount(n) { return n < Number.MAX_SAFE_INTEGER ? n + 1 : n; }

/**
 * In-memory projection of explicitly approved workbench records. Construct one
 * instance per login epoch; it has no QQ client, IPC, filesystem, nor network
 * side effects. Only the host may bind an actor/group or append a record.
 */
export function createConversationLedger({ robotUid, authorize, now = Date.now } = {}) {
  if (typeof robotUid !== 'string' || !UID.test(robotUid) || typeof authorize !== 'function' || typeof now !== 'function') fail('CONVERSATION_INVALID');
  const scopes = new Map();
  let closed = false;

  function forget(key) {
    const entry = scopes.get(key);
    if (!entry) return;
    entry.rows.length = 0;
    entry.seenEvents.clear();
    scopes.delete(key);
  }

  function clear() {
    for (const key of scopes.keys()) forget(key);
  }

  function lookup(key, scope) {
    if (closed || !yes(() => authorize(scope))) {
      forget(key);
      fail('CONVERSATION_SCOPE_REVOKED');
    }
    return scopes.get(key);
  }

  function bind(config) {
    const { groupId, senderUid } = properties(config, ['groupId', 'senderUid']);
    if (typeof groupId !== 'string' || !GROUP.test(groupId) || typeof senderUid !== 'string' || !UID.test(senderUid) || senderUid === robotUid) fail('CONVERSATION_INVALID');
    const scope = Object.freeze({ robotUid, groupId, senderUid });
    const key = JSON.stringify([groupId, senderUid]);
    let entry = lookup(key, scope);
    if (!entry) {
      if (scopes.size >= MAX_SCOPES) forget(scopes.keys().next().value);
      entry = { rows: [], seenEvents: new Map(), nextSeq: 1, localCursor: 0, counts: { incoming: 0, draft: 0 },
        expiredUnreadCount: 0, lastIncomingAt: null, lastDraftAt: null };
    }
    scopes.delete(key);
    scopes.set(key, entry);

    function ownScope() {
      if (lookup(key, scope) !== entry) fail('CONVERSATION_SCOPE_REVOKED');
    }

    function append(kind, input) {
      ownScope();
      const { eventId, text } = properties(input, ['eventId', 'text']);
      if (typeof eventId !== 'string' || !EVENT.test(eventId) || typeof text !== 'string' || !text.trim() || text.length > MAX_TEXT) fail('CONVERSATION_INVALID');
      const content = scrubMemory(text).toWellFormed().trim();
      if (!content || content.length > MAX_TEXT) fail('CONVERSATION_INVALID');
      const eventKey = kind + ':' + eventId;
      const signature = createHash('sha256').update(content, 'utf8').digest('hex');
      const prior = entry.seenEvents.get(eventKey);
      if (prior) {
        if (prior.signature !== signature) fail('CONVERSATION_EVENT_CONFLICT');
        return Object.freeze({ status: 'duplicate', seq: prior.seq });
      }
      const clock = now();
      if (!Number.isSafeInteger(clock) || clock < 0 || clock > 253402300799999 || entry.nextSeq >= Number.MAX_SAFE_INTEGER) fail('CONVERSATION_INVALID');
      const recordedAt = new Date(clock).toISOString(), seq = entry.nextSeq++;
      entry.rows.push(Object.freeze({ seq, kind, text: content, recordedAt }));
      entry.counts[kind] = addCount(entry.counts[kind]);
      if (kind === 'incoming') entry.lastIncomingAt = recordedAt;
      else entry.lastDraftAt = recordedAt;
      entry.seenEvents.set(eventKey, { seq, signature });
      if (entry.seenEvents.size > MAX_DEDUPE) entry.seenEvents.delete(entry.seenEvents.keys().next().value);
      if (entry.rows.length > MAX_RECORDS) {
        const removed = entry.rows.shift();
        if (removed.kind === 'incoming' && removed.seq > entry.localCursor) entry.expiredUnreadCount = addCount(entry.expiredUnreadCount);
      }
      return Object.freeze({ status: 'appended', seq });
    }

    function openView(authTurn = () => true) {
      if (typeof authTurn !== 'function') fail('CONVERSATION_INVALID');
      ownScope();
      if (!yes(authTurn)) fail('CONVERSATION_SCOPE_REVOKED');
      const delivered = new Set(), grants = new Set();
      let ended = false;

      function authorizeView() {
        if (ended || !yes(authTurn)) fail('CONVERSATION_SCOPE_REVOKED');
        ownScope();
      }

      const unreadRows = () => entry.rows.filter(row => row.kind === 'incoming' && row.seq > entry.localCursor);

      function query(what, options) {
        authorizeView();
        const limit = limitOf(options), unread = unreadRows();
        const choices = what === 'unread' ? unread : (what === 'draft' ? entry.rows.filter(row => row.kind === 'draft').reverse() : [...entry.rows].reverse());
        const rows = [];
        let chars = 2;
        for (const row of choices) {
          const add = JSON.stringify(row).length + 1;
          if (rows.length >= limit || chars + add > ROW_BUDGET) break;
          rows.push(row); chars += add;
        }
        if (what !== 'unread') rows.reverse();
        // Remove expired grants/records from a live view too; an old proof is
        // never a way to acknowledge a message that the ledger lost to eviction.
        const eligible = new Set(unread.map(row => row.seq));
        for (const seq of delivered) if (!eligible.has(seq)) delivered.delete(seq);
        for (const seq of grants) if (!eligible.has(seq)) grants.delete(seq);
        for (const row of rows) if (eligible.has(row.seq)) delivered.add(row.seq);
        let throughSeq = null;
        for (const row of unread) {
          if (!delivered.has(row.seq)) break;
          throughSeq = row.seq;
        }
        if (throughSeq !== null) grants.add(throughSeq);
        return Object.freeze({ status: 'observed', ...SOURCE, messages: Object.freeze(rows), unreadCount: unread.length,
          expiredUnreadCount: entry.expiredUnreadCount, throughSeq, limitReached: rows.length < choices.length });
      }

      return Object.freeze({
        recent: options => query('recent', options),
        unread: options => query('unread', options),
        myRecent: options => query('draft', options),
        activity() {
          authorizeView();
          return Object.freeze({ status: 'observed', ...SOURCE, participantCount: Number(entry.counts.incoming > 0),
            approvedMessages: entry.counts.incoming, draftCount: entry.counts.draft,
            lastSpokeAt: entry.lastIncomingAt, lastDraftAt: entry.lastDraftAt,
            unreadCount: unreadRows().length, expiredUnreadCount: entry.expiredUnreadCount });
        },
        markRead(input) {
          authorizeView();
          const { throughSeq } = properties(input, ['throughSeq']);
          if (!Number.isSafeInteger(throughSeq) || throughSeq <= 0) fail('CONVERSATION_INVALID');
          if (!grants.has(throughSeq)) fail('CONVERSATION_CURSOR_UNSEEN');
          const unread = unreadRows(), target = unread.findIndex(row => row.seq === throughSeq);
          if (target < 0 || unread.slice(0, target + 1).some(row => !delivered.has(row.seq))) fail('CONVERSATION_CURSOR_STALE');
          entry.localCursor = throughSeq;
          for (const seq of delivered) if (seq <= throughSeq) delivered.delete(seq);
          for (const seq of grants) if (seq <= throughSeq) grants.delete(seq);
          return Object.freeze({ status: 'marked_local', state: 'local_read_only', ...SOURCE, throughSeq,
            markedCount: target + 1, unreadCount: unread.length - target - 1, expiredUnreadCount: entry.expiredUnreadCount });
        },
        close() { ended = true; delivered.clear(); grants.clear(); }
      });
    }

    return Object.freeze({
      appendIncoming: input => append('incoming', input),
      appendDraft: input => append('draft', input),
      openView
    });
  }

  return Object.freeze({ bind, clear, close() { closed = true; clear(); } });
}
