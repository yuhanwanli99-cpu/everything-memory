import fs from 'node:fs';
import { createHash, randomBytes } from 'node:crypto';
import { createRequire } from 'node:module';
import { planMemoryContext, scrubMemory } from './memory-policy.js';
import { canUseGroup, isGroupId } from './profile-controls.js';

const require = createRequire(import.meta.url);
const uidValid = s => typeof s === 'string' && /^u_[A-Za-z0-9_-]{4,100}$/.test(s);
const HASH = /^[a-f0-9]{64}$/;
const CANDIDATE = /^[a-f0-9]{32}$/;
const DB_LIMIT = 64 * 1024 * 1024;
const PIN_LIMIT = 3;
const issue = code => { throw Object.assign(new Error(code), { code }); };
const hash = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');

function sameFile(path) {
  try {
    const info = fs.lstatSync(path);
    const key = p => process.platform === 'win32' ? p.toLowerCase() : p;
    if (!info.isFile() || info.isSymbolicLink() || info.nlink !== 1 || key(fs.realpathSync.native(path)) !== key(path) || info.size > DB_LIMIT) issue('MEMORY_STORAGE_UNSAFE');
    return info;
  } catch (reason) { if (reason?.code === 'ENOENT') return null; throw reason; }
}

const schema = `
  CREATE TABLE profile (owner TEXT PRIMARY KEY);
  CREATE TABLE scopes (id TEXT PRIMARY KEY, grp TEXT NOT NULL, actor TEXT NOT NULL, seen INTEGER NOT NULL,
    floor INTEGER NOT NULL DEFAULT 0, covered INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '[]', UNIQUE(grp, actor));
  CREATE INDEX scopes_actor ON scopes(actor, grp);
  CREATE TABLE episodes (seq INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL REFERENCES scopes(id), event TEXT NOT NULL,
    u TEXT NOT NULL, a TEXT NOT NULL, seen INTEGER NOT NULL, UNIQUE(scope, event));
  CREATE INDEX episodes_scope ON episodes(scope, seq);
  CREATE TABLE facts (scope TEXT NOT NULL REFERENCES scopes(id), lane TEXT NOT NULL, key TEXT NOT NULL, label TEXT NOT NULL,
    value TEXT NOT NULL, seen INTEGER NOT NULL, PRIMARY KEY(scope, lane, key));
  CREATE TABLE pending (id TEXT PRIMARY KEY, scope TEXT NOT NULL REFERENCES scopes(id), lane TEXT NOT NULL, op TEXT NOT NULL,
    key TEXT NOT NULL, label TEXT NOT NULL, value TEXT NOT NULL, seen INTEGER NOT NULL);
  CREATE INDEX pending_scope ON pending(scope, seen);
  CREATE TABLE sharing (actor TEXT PRIMARY KEY, groups_json TEXT NOT NULL);
  PRAGMA user_version=1;
`;

// A v1 database remains readable by an older plugin. Only the first authorized
// pin creates this extension. Neither previews nor resolved text belong here.
const pinSchema = `CREATE TABLE everything_pins (
  scope TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
  id INTEGER NOT NULL CHECK(id BETWEEN 1 AND 9007199254740991),
  version INTEGER NOT NULL CHECK(version BETWEEN 1 AND 9007199254740991),
  digest TEXT NOT NULL CHECK(length(digest)=64 AND digest NOT GLOB '*[^a-f0-9]*'),
  PRIMARY KEY(scope,id)
) STRICT, WITHOUT ROWID`;
const positive = n => Number.isSafeInteger(n) && n > 0;
const exact = (row, fields) => row && typeof row === 'object' && !Array.isArray(row) &&
  Reflect.ownKeys(row).length === fields.length &&
  fields.every(key => Object.hasOwn(Object.getOwnPropertyDescriptor(row, key) ?? {}, 'value'));

function checkedPin(row, code) {
  if (!exact(row, ['id', 'version', 'digest']) || !positive(row.id) || !positive(row.version) ||
      typeof row.digest !== 'string' || !HASH.test(row.digest)) issue(code);
  return { id: row.id, version: row.version, digest: row.digest };
}

function hasPinsTable(db) {
  const row = db.prepare("SELECT type,sql FROM sqlite_schema WHERE name='everything_pins' COLLATE NOCASE").get();
  if (!row) return false;
  if (row.type !== 'table' || row.sql !== pinSchema) issue('MEMORY_STORAGE_UNSAFE');
  return true;
}

function readPins(db, scopeId) {
  if (!db || !hasPinsTable(db)) return [];
  const rows = db.prepare('SELECT id,version,digest FROM everything_pins WHERE scope=? ORDER BY id LIMIT ?')
    .all(scopeId, PIN_LIMIT + 1);
  if (rows.length > PIN_LIMIT) issue('MEMORY_STORAGE_UNSAFE');
  return rows.map(row => checkedPin(row, 'MEMORY_STORAGE_UNSAFE'));
}

function boundedText(s, max, minimum = 1) {
  return typeof s === 'string' && s.length <= max && s.trim().length >= minimum && scrubMemory(s) === s;
}
function normalizedKey(s) { return s.normalize('NFKC').toLowerCase().trim(); }

function candidateFields(value) {
  if (!value || !['fact', 'slang'].includes(value.lane) || !['upsert', 'remove', 'clear'].includes(value.op)) issue('MEMORY_CANDIDATE_INVALID');
  if (value.lane === 'slang' && value.op !== 'upsert') issue('MEMORY_CANDIDATE_INVALID');
  if (value.op === 'clear') return { lane: value.lane, op: value.op, key: '', label: '', value: '' };
  if (!boundedText(value.label, value.lane === 'slang' ? 40 : 80)) issue('MEMORY_CANDIDATE_INVALID');
  const key = normalizedKey(value.label);
  if (!key || key.length > 120 || /[\r\n\t]/.test(key)) issue('MEMORY_CANDIDATE_INVALID');
  if (value.op === 'upsert' && !boundedText(value.value, value.lane === 'slang' ? 400 : 800)) issue('MEMORY_CANDIDATE_INVALID');
  return { lane: value.lane, op: value.op, key, label: value.label.trim(), value: value.op === 'upsert' ? value.value.trim() : '' };
}

const emptyView = () => ({ scopes: [], selected: null });

export function createMemoryStore({ location, now = Date.now, getAccess, automatic = false }) {
  // The manual database keeps its historical owner/hash format. Neither can impersonate the other.
  const namespace = automatic ? 'next-confirmed-auto-1' : 'next-memory-1';
  const ownerHash = uid => hash(automatic ? [namespace, uid] : uid);
  if (typeof location !== 'function' || typeof getAccess !== 'function') throw new TypeError('memory requires owned storage and live access controls');
  let engine, active;
  function available() {
    if (engine === undefined) {
      // Some bundled Electron versions do not expose node:sqlite; no fallback to a different user's data.
      try { engine = require('node:sqlite').DatabaseSync ?? null; } catch { engine = null; }
    }
    return !!engine;
  }
  function close() {
    const old = active; active = undefined;
    if (old) old.db.close();
  }
  function tx(db, run) {
    db.exec('BEGIN IMMEDIATE');
    try { const value = run(); db.exec('COMMIT'); return value; }
    catch (error) { db.exec('ROLLBACK'); throw error; }
  }
  function open(uid, create = false) {
    if (!uidValid(uid)) issue('MEMORY_SCOPE_DENIED');
    if (!available()) issue('MEMORY_UNAVAILABLE');
    const filename = location(uid, create);
    if (!filename) return null;
    const entry = sameFile(filename);
    if (!entry && !create) return null;
    for (const suffix of ['-wal', '-shm', '-journal']) sameFile(filename + suffix);
    if (active && active.uid === uid && !entry) issue('MEMORY_STORAGE_UNSAFE');
    if (active && active.uid === uid && active.filename === filename) return active.db;
    close();
    let db;
    try {
      db = new engine(filename, { open: true, enableForeignKeyConstraints: true });
      db.exec('PRAGMA trusted_schema=OFF; PRAGMA secure_delete=ON; PRAGMA busy_timeout=350;');
      if (!entry) {
        if (!create) issue('MEMORY_STORAGE_UNSAFE');
        tx(db, () => { db.exec(schema); db.prepare('INSERT INTO profile VALUES (?)').run(ownerHash(uid)); });
      } else if (db.prepare('PRAGMA user_version').get().user_version !== 1 || db.prepare('SELECT owner FROM profile LIMIT 1').get()?.owner !== ownerHash(uid)) {
        issue('MEMORY_STORAGE_UNSAFE');
      }
      const page = db.prepare('PRAGMA page_size').get().page_size;
      if (!Number.isSafeInteger(page) || page < 512 || page > 65536) issue('MEMORY_STORAGE_UNSAFE');
      db.exec('PRAGMA max_page_count=' + Math.floor(DB_LIMIT / page));
      active = { uid, filename, db };
      return db;
    } catch (error) {
      db?.close();
      if (error?.code === 'MEMORY_STORAGE_UNSAFE') throw error;
      issue('MEMORY_STORAGE_UNSAFE');
    }
  }
  function scopeOf(uid, groupId, senderUid) {
    if (!uidValid(uid) || !uidValid(senderUid) || uid === senderUid || !canUseGroup(getAccess(uid), groupId)) issue('MEMORY_SCOPE_DENIED');
    return Object.freeze({ uid, groupId, senderUid, id: hash([namespace, uid, 'group', groupId, senderUid]) });
  }
  function verifyScope(s) {
    const checked = scopeOf(s?.uid, s?.groupId, s?.senderUid);
    if (checked.id !== s.id) issue('MEMORY_SCOPE_DENIED');
    return checked;
  }
  function stored(db, s) {
    return db.prepare('SELECT * FROM scopes WHERE id=? AND grp=? AND actor=?').get(s.id, s.groupId, s.senderUid);
  }
  function adminScope(uid, id) {
    if (typeof id !== 'string' || !HASH.test(id)) issue('MEMORY_SCOPE_DENIED');
    const db = open(uid), scope = db?.prepare('SELECT * FROM scopes WHERE id=?').get(id);
    if (!scope || hash([namespace, uid, 'group', scope.grp, scope.actor]) !== id) issue('MEMORY_SCOPE_DENIED');
    return { db, scope };
  }
  function ensure(db, s) {
    if (!stored(db, s)) {
      if (db.prepare('SELECT COUNT(*) AS n FROM scopes').get().n >= 128) issue('MEMORY_CAPACITY');
      db.prepare('INSERT INTO scopes(id,grp,actor,seen) VALUES(?,?,?,?)').run(s.id, s.groupId, s.senderUid, now());
    }
  }
  function groups(db, actor) {
    if (automatic) return [];
    const row = db.prepare('SELECT groups_json FROM sharing WHERE actor=?').get(actor);
    const result = row ? JSON.parse(row.groups_json) : [];
    if (!Array.isArray(result) || result.length > 50 || result.some(g => !isGroupId(g))) issue('MEMORY_STORAGE_UNSAFE');
    return result;
  }
  function recall(db, s, lane, query, limit) {
    if (!db) return [];
    const local = db.prepare('SELECT key,label,value,seen FROM facts WHERE scope=? AND lane=? ORDER BY seen DESC LIMIT 160').all(s.id, lane);
    let shared = [];
    // Slang is deliberately not shared. Facts only cross groups when both are expressly selected and allowed now.
    const chosen = lane === 'fact' ? groups(db, s.senderUid).filter(g => canUseGroup(getAccess(s.uid), g)) : [];
    if (chosen.includes(s.groupId) && chosen.length > 1) {
      const peers = chosen.filter(g => g !== s.groupId);
      shared = db.prepare(`SELECT f.key,f.label,f.value,f.seen FROM facts f JOIN scopes v ON f.scope=v.id
        WHERE f.lane=? AND v.actor=? AND v.grp IN (${peers.map(() => '?').join(',')}) ORDER BY f.seen DESC LIMIT 160`).all(lane, s.senderUid, ...peers);
    }
    const n = normalizedKey(query), termSet = new Set(n.split(/\s+/).filter(Boolean).slice(0, 12));
    for (const word of n.match(/\p{Script=Han}{3,}/gu) ?? []) {
      for (let i = 0; i + 1 < word.length && termSet.size < 24; i++) termSet.add(word.slice(i, i + 2));
    }
    const terms = [...termSet], seen = new Set(), out = [];
    for (const [list, sharedFlag] of [[local, false], [shared, true]]) for (const row of list) {
      if (seen.has(row.key) || terms.length && !terms.some(t => normalizedKey(row.label + ' ' + row.value).includes(t))) continue;
      seen.add(row.key); out.push({ key: row.label, value: row.value, shared: sharedFlag });
      if (out.length >= limit) return out;
    }
    return out;
  }
  function hideDerived(db, actor, id) {
    if (automatic) {
      db.prepare(`UPDATE scopes SET floor=COALESCE((SELECT MAX(seq) FROM episodes WHERE scope=?),0), covered=0,summary='[]' WHERE id=?`).run(id, id);
      return;
    }
    db.prepare(`UPDATE scopes SET floor=COALESCE((SELECT MAX(seq) FROM episodes WHERE episodes.scope=scopes.id),0),
      covered=0,summary='[]' WHERE actor=?`).run(actor);
  }

  return Object.freeze({ available, close, scopeOf,
    adminBinding(uid, id) {
      const { scope } = adminScope(uid, id);
      return scopeOf(uid, scope.grp, scope.actor);
    },
    pins(binding) {
      const s = verifyScope(binding);
      return readPins(open(s.uid), s.id);
    },
    pin(uid, scopeId, pin) {
      const { db, scope } = adminScope(uid, scopeId);
      const s = scopeOf(uid, scope.grp, scope.actor);
      const row = checkedPin(pin, 'MEMORY_CANDIDATE_INVALID');
      tx(db, () => {
        if (!hasPinsTable(db)) db.exec(pinSchema);
        const prior = readPins(db, s.id);
        if (prior.length >= PIN_LIMIT && !prior.some(p => p.id === row.id)) issue('MEMORY_CAPACITY');
        db.prepare(`INSERT INTO everything_pins(scope,id,version,digest) VALUES(?,?,?,?)
          ON CONFLICT(scope,id) DO UPDATE SET version=excluded.version,digest=excluded.digest`)
          .run(s.id, row.id, row.version, row.digest);
      });
    },
    unpin(uid, scopeId, id) {
      // Local removal, like erase(), remains possible after group access is revoked.
      const { db, scope } = adminScope(uid, scopeId);
      if (!positive(id)) issue('MEMORY_CANDIDATE_INVALID');
      if (hasPinsTable(db)) db.prepare('DELETE FROM everything_pins WHERE scope=? AND id=?').run(scope.id, id);
    },
    // Confirmed automatic turns only. No access to the manual workbench ledger or native QQ history.
    confirmed(binding, kind, limit = 4) {
      if (!automatic || !['recent', 'own', 'activity'].includes(kind) || !Number.isInteger(limit) || limit < 1 || limit > 8) issue('MEMORY_SCOPE_DENIED');
      const s = verifyScope(binding), db = open(s.uid), scope = db && stored(db, s);
      const result = { status: 'observed', scope: 'confirmed_auto', nativeQQ: false };
      if (kind === 'activity') {
        const count = scope ? db.prepare('SELECT COUNT(*) AS n FROM episodes WHERE scope=? AND seq>?').get(s.id, scope.floor).n : 0;
        return { ...result, confirmedTurns: count };
      }
      const rows = scope ? db.prepare('SELECT u,a FROM episodes WHERE scope=? AND seq>? ORDER BY seq DESC LIMIT ?').all(s.id, scope.floor, limit) : [];
      const turns = [];
      for (const row of rows) {
        const item = { ...(kind === 'recent' ? { question: scrubMemory(row.u) } : {}), reply: scrubMemory(row.a) };
        if (JSON.stringify([...turns, item]).length > 2400) break;
        turns.unshift(item);
      }
      return { ...result, turns };
    },
    query(binding, lane, query = '') {
      const s = verifyScope(binding);
      if (!['fact', 'slang'].includes(lane) || !boundedText(query, 200, 0)) issue('MEMORY_CANDIDATE_INVALID');
      // Keep complete facts and remain within the Pi tool-result limit even if a
      // stored value uses a lot of JSON escapes. No group/account ID is returned.
      const out = [];
      for (const row of recall(open(s.uid), s, lane, query, 5)) {
        if (JSON.stringify([...out, row]).length <= 2700) out.push(row);
        if (out.length === 3) break;
      }
      return out;
    },
    context(binding, policy, baselineBytes, query, extraFacts = [], groupContext = '') {
      const s = verifyScope(binding), db = open(s.uid), saved = db && stored(db, s);
      const anchor = saved ? Math.max(saved.floor, saved.covered) : 0;
      const pending = saved ? db.prepare('SELECT COUNT(*) AS n,COALESCE(SUM(length(u)+length(a)),0) AS nchar FROM episodes WHERE scope=? AND seq>?').get(s.id, anchor) : null;
      if (pending?.n > 3000 || pending?.nchar > 1_200_000) issue('MEMORY_CONTEXT_LIMIT');
      const episodes = saved ? db.prepare('SELECT seq,u,a FROM episodes WHERE scope=? AND seq>? ORDER BY seq').all(s.id, anchor) : [];
      const prior = saved ? JSON.parse(saved.summary) : [];
      if (!Array.isArray(prior) || prior.length > 1000 || prior.some(x => !Number.isSafeInteger(x?.seq) || typeof x.text !== 'string' ||
        x.text.length > 550 || !['recency', 'correction', 'decision', 'task'].includes(x.kind))) issue('MEMORY_STORAGE_UNSAFE');
      const facts = recall(db, s, 'fact', scrubMemory(query).slice(0, 200), 8);
      if (!Array.isArray(extraFacts) || extraFacts.length > PIN_LIMIT) issue('MEMORY_CANDIDATE_INVALID');
      for (const item of extraFacts) {
        if (!exact(item, ['key', 'value', 'shared']) || item.shared !== true ||
            !boundedText(item.key, 80) || !boundedText(item.value, 600)) issue('MEMORY_CANDIDATE_INVALID');
        facts.push({ key: item.key, value: item.value, shared: true });
      }
      if (groupContext) {
        if (!boundedText(groupContext, 2400) || Array.from(groupContext).length > 1200) issue('MEMORY_CANDIDATE_INVALID');
        facts.push({ key: '同群发言人资料与相处偏好（自动提炼，待核实）', value: groupContext, shared: true });
      }
      const plan = planMemoryContext({ policy, baselineBytes, anchor, prior, episodes, facts });
      // A one-turn attachment must not move the persistent compaction watermark.
      if (!extraFacts.length && !groupContext && saved && plan.reset) db.prepare('UPDATE scopes SET covered=?,summary=? WHERE id=? AND floor=? AND covered=?')
        .run(plan.reset.covered, JSON.stringify(plan.reset.items), s.id, saved.floor, saved.covered);
      return plan;
    },
    commit(binding, { eventId, reply, proposal }) {
      const s = verifyScope(binding);
      if (!reply && !proposal) return { archived: false, pending: false };
      if (typeof eventId !== 'string' || !/^\d{1,22}$/.test(eventId)) issue('MEMORY_CANDIDATE_INVALID');
      const item = proposal ? candidateFields(proposal) : null, ts = now(), db = open(s.uid, true);
      const archived = reply ? [scrubMemory(reply.u).slice(0, 500), scrubMemory(reply.a).slice(0, 600)] : null;
      return tx(db, () => {
        ensure(db, s);
        if (archived) {
          const event = hash(eventId), prior = db.prepare('SELECT seq FROM episodes WHERE scope=? AND event=?').get(s.id, event);
          if (!prior) {
            if (db.prepare('SELECT COUNT(*) AS n FROM episodes WHERE scope=?').get(s.id).n >= 3000) issue('MEMORY_CAPACITY');
            db.prepare('INSERT INTO episodes(scope,event,u,a,seen) VALUES(?,?,?,?,?)').run(s.id, event, ...archived, ts);
          }
        }
        let pending = false;
        if (item) {
          const prior = db.prepare('SELECT id FROM pending WHERE scope=? AND lane=? AND op=? AND key=? AND value=?')
            .get(s.id, item.lane, item.op, item.key, item.value);
          if (!prior) {
            if (db.prepare('SELECT COUNT(*) AS n FROM pending WHERE scope=?').get(s.id).n >= 40) issue('MEMORY_CAPACITY');
            db.prepare('INSERT INTO pending VALUES(?,?,?,?,?,?,?,?)').run(randomBytes(16).toString('hex'), s.id, item.lane, item.op, item.key, item.label, item.value, ts);
          }
          pending = true;
        }
        db.prepare('UPDATE scopes SET seen=? WHERE id=?').run(ts, s.id);
        return { archived: !!archived, pending };
      });
    },
    validateProposal: candidateFields,
    view(uid, id = null) {
      const db = open(uid);
      if (!db && id === null) return emptyView();
      const scopes = db ? db.prepare(`SELECT v.id,v.grp,v.actor,v.seen,(SELECT COUNT(*) FROM pending p WHERE p.scope=v.id) AS pending
        FROM scopes v ORDER BY seen DESC,id LIMIT 128`).all().map(row => ({ id: row.id, groupId: row.grp, senderLabel: 'UID …' + row.actor.slice(-6),
        pending: row.pending, at: row.seen })) : [];
      if (id === null) return { scopes, selected: null };
      const { scope } = adminScope(uid, id);
      const facts = db.prepare('SELECT lane,label AS key,value FROM facts WHERE scope=? ORDER BY seen DESC LIMIT 120').all(scope.id);
      const pending = db.prepare('SELECT id,lane,op,label AS key,value FROM pending WHERE scope=? ORDER BY seen DESC LIMIT 40').all(scope.id);
      const episodeCount = db.prepare('SELECT COUNT(*) AS n FROM episodes WHERE scope=?').get(scope.id).n;
      const items = JSON.parse(scope.summary);
      return { scopes, selected: { id: scope.id, facts, pending, pins: readPins(db, scope.id), episodeCount, summaryEntries: Array.isArray(items) ? items.length : 0,
        sharedGroups: groups(db, scope.actor), allowedGroups: getAccess(uid).allowGroups.filter(g => canUseGroup(getAccess(uid), g)) } };
    },
    review(uid, id, candidateId, decision) {
      if (typeof candidateId !== 'string' || !CANDIDATE.test(candidateId) || !['approve', 'reject'].includes(decision)) issue('MEMORY_CANDIDATE_INVALID');
      const { scope, db } = adminScope(uid, id);
      return tx(db, () => {
        const item = db.prepare('SELECT * FROM pending WHERE id=? AND scope=?').get(candidateId, scope.id);
        if (!item) issue('MEMORY_CANDIDATE_GONE');
        if (decision === 'approve') {
          if (!canUseGroup(getAccess(uid), scope.grp)) issue('MEMORY_SCOPE_DENIED');
          const verified = candidateFields(item);
          if (verified.key !== item.key) issue('MEMORY_STORAGE_UNSAFE');
          let invalidate = true;
          if (item.op === 'upsert') {
            const found = db.prepare('SELECT 1 FROM facts WHERE scope=? AND lane=? AND key=?').get(scope.id, item.lane, item.key);
            if (!found && db.prepare('SELECT COUNT(*) AS n FROM facts WHERE scope=?').get(scope.id).n >= 120) issue('MEMORY_CAPACITY');
            // Fresh local keys have no earlier approved value to retire. A new
            // shared key can shadow another group's value, so stay conservative.
            invalidate = !!found || (item.lane === 'fact' && groups(db, scope.actor).includes(scope.grp));
            db.prepare(`INSERT INTO facts VALUES(?,?,?,?,?,?) ON CONFLICT(scope,lane,key)
              DO UPDATE SET label=excluded.label,value=excluded.value,seen=excluded.seen`).run(scope.id, item.lane, item.key, item.label, item.value, now());
          } else if (item.op === 'remove') db.prepare('DELETE FROM facts WHERE scope=? AND lane=? AND key=?').run(scope.id, item.lane, item.key);
          else db.prepare('DELETE FROM facts WHERE scope=? AND lane=?').run(scope.id, item.lane);
          if (invalidate) hideDerived(db, scope.actor, scope.id);
        }
        db.prepare('DELETE FROM pending WHERE id=? AND scope=?').run(candidateId, scope.id);
      });
    },
    setSharing(uid, id, selected) {
      if (automatic) issue('MEMORY_SHARING_INVALID');
      const { scope, db } = adminScope(uid, id);
      const unique = Array.isArray(selected) && selected.length <= 50 && new Set(selected);
      if (!unique || unique.size !== selected.length || selected.length === 1 || selected.some(g => !canUseGroup(getAccess(uid), g))) issue('MEMORY_SHARING_INVALID');
      tx(db, () => {
        db.prepare(`INSERT INTO sharing VALUES (?,?) ON CONFLICT(actor) DO UPDATE SET groups_json=excluded.groups_json`)
          .run(scope.actor, JSON.stringify([...unique].sort()));
        hideDerived(db, scope.actor, scope.id);
      });
    },
    erase(uid, id) {
      const { scope, db } = adminScope(uid, id);
      tx(db, () => {
        if (hasPinsTable(db)) db.prepare('DELETE FROM everything_pins WHERE scope=?').run(scope.id);
        db.prepare('DELETE FROM episodes WHERE scope=?').run(scope.id);
        db.prepare('DELETE FROM pending WHERE scope=?').run(scope.id);
        db.prepare('DELETE FROM facts WHERE scope=?').run(scope.id);
        if (automatic) { db.prepare('DELETE FROM scopes WHERE id=?').run(scope.id); return; }
        hideDerived(db, scope.actor, scope.id);
      });
    },
    invalidateSharingContext(uid) {
      if (!available()) return;
      const db = open(uid);
      if (db) tx(db, () => {
        for (const row of db.prepare('SELECT actor FROM sharing LIMIT 128').all()) hideDerived(db, row.actor);
      });
    }
  });
}
