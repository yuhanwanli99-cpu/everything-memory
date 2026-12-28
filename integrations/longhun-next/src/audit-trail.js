import fs from 'node:fs';
import path from 'node:path';
import { randomBytes } from 'node:crypto';

const DAY = 86400000, TZ = 8 * 3600000;
const FILE = /^(\d{4}-\d{2}-\d{2})-([a-f0-9]{24})(?:-\d{4})?\.jsonl$/;
const ENUM = /^[A-Za-z][A-Za-z0-9_]{0,49}$/;
const CAP = 256 * 1024, MAX_PARTS = 128;
export const auditDay = ms => new Date(ms + TZ).toISOString().slice(0, 10);
const timestamp = ms => new Date(ms + TZ).toISOString().replace('Z', '+08:00');
const pathKey = p => process.platform === 'win32' ? p.toLowerCase() : p;

function folder(p, create = false) {
  if (!p) return false;
  try { if (create) fs.mkdirSync(p, { mode: 0o700 }); } catch (error) { if (error.code !== 'EEXIST') throw error; }
  try { return fs.lstatSync(p).isDirectory() && pathKey(fs.realpathSync.native(p)) === pathKey(p); }
  catch (error) { if (error.code === 'ENOENT') return false; throw error; }
}
function regular(p) {
  try {
    const stat = fs.lstatSync(p);
    if (!stat.isFile() || stat.isSymbolicLink() || stat.nlink !== 1 || stat.size > CAP || pathKey(fs.realpathSync.native(p)) !== pathKey(p)) return false;
    return stat;
  } catch (error) { if (error.code === 'ENOENT') return null; throw error; }
}
const cappedList = directory => fs.readdirSync(directory, { withFileTypes: true })
  .filter(e => e.isFile() && FILE.test(e.name)).sort((a, b) => a.name.localeCompare(b.name)).slice(0, 4096);

export function createAuditTrail({ location, locations, operations, now = Date.now, schedule = true }) {
  if (typeof location !== 'function' || typeof locations !== 'function' || !Array.isArray(operations)) throw new TypeError('audit config');
  const permitted = new Set(operations), run = randomBytes(12).toString('hex');
  // One account/run/day per stream. Never rotate into a path that failed validation.
  const cursors = new Map();
  let timer, closed = false, failedWrites = 0, failedMaintenance = 0, lastMaintenance;
  function maintain() {
    if (closed) return;
    const today = auditDay(now()), cutoff = auditDay(now() - 2 * DAY);
    let moved = 0, removed = 0;
    try {
      for (const root of locations().slice(0, 128)) {
        if (!folder(root)) continue;
        const archive = path.join(root, 'archive');
        if (!folder(archive, true)) continue;
        for (const base of [root, archive]) {
          for (const row of cappedList(base)) {
            const when = FILE.exec(row.name)[1], source = path.join(base, row.name);
            if (!regular(source)) continue;
            try {
              if (when < cutoff) { fs.unlinkSync(source); removed++; }
              else if (base === root && when < today && regular(path.join(archive, row.name)) === null) {
                fs.renameSync(source, path.join(archive, row.name)); moved++;
              }
            } catch (error) { if (error.code !== 'ENOENT') failedMaintenance++; }
          }
        }
      }
      lastMaintenance = { day: today, moved, removed };
    } catch { failedMaintenance++; }
  }
  function arm() {
    if (closed || !schedule) return;
    timer = setTimeout(() => { maintain(); arm(); }, DAY - ((now() + TZ) % DAY) + 1000);
    timer.unref?.();
  }
  arm();
  return Object.freeze({
    record(uid, operation, status, code) {
      if (closed || !permitted.has(operation) || !['ok', 'failed', 'observed'].includes(status)) return;
      const ms = now(), day = auditDay(ms);
      try {
        const root = location(uid, true);
        if (!folder(root, true)) throw Error('invalid audit directory');
        const row = JSON.stringify({ at: timestamp(ms), operation, status,
          ...(typeof code === 'string' && ENUM.test(code) ? { code } : {}) }) + '\n';
        const cursor = cursors.get(root), prefix = day + '-' + run;
        let part = cursor?.day === day ? cursor.part : 0, file;
        while (true) {
          if (part >= MAX_PARTS) throw Error('audit limit');
          const suffix = part ? '-' + String(part).padStart(4, '0') : '';
          file = path.join(root, prefix + suffix + '.jsonl');
          const info = regular(file);
          if (info === false) throw Error('invalid audit file');
          if ((info?.size ?? 0) + Buffer.byteLength(row) <= CAP) break;
          part++;
        }
        cursors.set(root, { day, part });
        fs.appendFileSync(file, row, { flag: fs.constants.O_APPEND | fs.constants.O_CREAT | fs.constants.O_WRONLY | (fs.constants.O_NOFOLLOW ?? 0), mode: 0o600 });
      } catch { failedWrites++; }
    },
    read(uid, offset) {
      if (!Number.isSafeInteger(offset) || offset < 0 || offset > 2) return null;
      const day = auditDay(now() - offset * DAY), root = location(uid, false), records = [];
      try {
        if (folder(root)) for (const dir of [root, path.join(root, 'archive')]) {
          if (!folder(dir)) continue;
          const latest = fs.readdirSync(dir, { withFileTypes: true })
            .filter(e => e.isFile() && FILE.exec(e.name)?.[1] === day).slice(0, 4096)
            .map(e => { const file = path.join(dir, e.name); return { file, info: regular(file) }; })
            .filter(e => e.info).sort((a, b) => b.info.mtimeMs - a.info.mtimeMs || b.file.localeCompare(a.file));
          for (const { file } of latest.slice(0, 8)) {
            if (!regular(file)) continue;
            const rows = fs.readFileSync(file, 'utf8').split('\n').slice(-201).reverse();
            for (const line of rows) {
              if (line.length < 2 || line.length > 360) continue;
              let row;
              try { row = JSON.parse(line); } catch { continue; }
              if (!permitted.has(row?.operation) || !['ok', 'failed', 'observed'].includes(row.status) ||
                  typeof row.at !== 'string' || row.at.slice(0, 10) !== day || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+08:00$/.test(row.at)) continue;
              records.push({ at: row.at, operation: row.operation, status: row.status,
                ...(typeof row.code === 'string' && ENUM.test(row.code) ? { code: row.code } : {}) });
            }
          }
        }
      } catch { /* audit unavailability must not prevent using the plugin */ }
      return { day, rows: records.sort((a, b) => b.at.localeCompare(a.at)).slice(0, 100), failedWrites, failedMaintenance, lastMaintenance };
    },
    maintain,
    close() { closed = true; cursors.clear(); clearTimeout(timer); }
  });
}
