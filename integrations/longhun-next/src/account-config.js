import fs from 'node:fs';
import {stickerDefaults,stickerSettings,emptyBook,checkBook,exact} from './sticker-library.js';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { V2_DEFAULT, validateV2Policy } from './social-v2.js';
import { DEFAULT_ACCESS, DEFAULT_ROLES, validateAccess, validateRoles } from './profile-controls.js';
import { DEFAULT_V2_TOOLING, validateV2Tooling } from './v2-tooling.js';
import { DEFAULT_MEMORY_POLICY, validateMemoryPolicy } from './memory-policy.js';
import { normalizeSearchIndex } from './v2-search.js';

const PROFILE_LIMIT = 128 * 1024;
const keyFormat = /^[!-~]{1,4096}$/;
const sealedFormat = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;
export const isQQUID = value => typeof value === 'string' && /^u_[A-Za-z0-9_-]{4,100}$/.test(value);
const error = code => Object.assign(new Error(code), { code });
const fail = code => { throw error(code); };
const samePath = (left, right) => process.platform === 'win32' ? left.toLowerCase() === right.toLowerCase() : left === right;

export function normalizeConnection(endpoint, modelId) {
  let url;
  if (typeof endpoint !== 'string' || endpoint.length > 2048 || /[\x00-\x1f\x7f]/.test(endpoint)) fail('CONNECTION_ENDPOINT_INVALID');
  try { url = new URL(endpoint.trim()); } catch { fail('CONNECTION_ENDPOINT_INVALID'); }
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) fail('CONNECTION_ENDPOINT_INVALID');
  const ending = url.pathname.replace(/\/+$/, '');
  url.pathname = ending.endsWith('/chat/completions') ? ending : ending + '/chat/completions';
  if (typeof modelId !== 'string' || !modelId.trim() || modelId.length > 160 || /[\x00-\x1f\x7f]/.test(modelId)) fail('CONNECTION_MODEL_INVALID');
  return { endpoint: url.href, modelId: modelId.trim() };
}

function checkedDir(dir, create = false) {
  let s;
  try { s = fs.lstatSync(dir); } catch (e) {
    if (e.code !== 'ENOENT') throw e;
    if (!create) return false;
    try { fs.mkdirSync(dir, { mode: 0o700 }); } catch (mkdirError) { if (mkdirError.code !== 'EEXIST') throw mkdirError; }
    s = fs.lstatSync(dir);
  }
  if (!s.isDirectory() || s.isSymbolicLink() || !samePath(fs.realpathSync.native(dir), dir)) fail('CONNECTION_STORAGE_UNSAFE');
  return true;
}

function profilePath(root, uid, slug, filename, create = false) {
  if (!isQQUID(uid)) fail('CONNECTION_ACCOUNT_NOT_READY');
  let dir = root;
  if (!checkedDir(dir)) return null;
  for (const part of [slug, 'uid-profiles', createHash('sha256').update(uid).digest('hex')]) {
    dir = path.join(dir, part);
    if (!checkedDir(dir, create)) return null;
  }
  return path.join(dir, filename);
}

function readProfile(file) {
  if (!file) return null;
  let s;
  try { s = fs.lstatSync(file); } catch (e) { if (e.code === 'ENOENT') return null; throw e; }
  if (!s.isFile() || s.isSymbolicLink() || s.nlink !== 1 || s.size > PROFILE_LIMIT ||
      !samePath(fs.realpathSync.native(file), file)) fail('CONNECTION_STORAGE_UNSAFE');
  const fd = fs.openSync(file, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0));
  try {
    const checked = fs.fstatSync(fd);
    if (!checked.isFile() || checked.ino !== s.ino || checked.dev !== s.dev || checked.size !== s.size) fail('CONNECTION_STORAGE_UNSAFE');
    const bytes = Buffer.alloc(s.size + 1);
    let size = 0;
    while (size < bytes.length) {
      const count = fs.readSync(fd, bytes, size, bytes.length - size, size);
      if (!count) break;
      size += count;
    }
    const after = fs.fstatSync(fd);
    if (size !== s.size || after.size !== s.size || after.mtimeMs !== s.mtimeMs) fail('CONNECTION_STORAGE_UNSAFE');
    try {
      const data = JSON.parse(bytes.toString('utf8', 0, size));
      if (data && typeof data === 'object' && !Array.isArray(data)) return data;
    } catch { /* fixed diagnostic below */ }
    fail('CONNECTION_RECORD_INVALID');
  } finally { fs.closeSync(fd); }
}

function validSeal(value) {
  return typeof value === 'string' && value.length > 0 && value.length <= 16384 && sealedFormat.test(value);
}

export function createConnectionStore({ dataRoot, safeStorage } = {}) {
  if (typeof dataRoot !== 'string' || !path.isAbsolute(dataRoot)) fail('CONNECTION_STORAGE_UNSAFE');
  const root = path.resolve(dataRoot);
  const ownFile = (uid, create) => profilePath(root, uid, 'longhun_next', 'chat-connection.json', create);
  const v2File = (uid, create) => profilePath(root, uid, 'longhun_next', 'social-v2.json', create);
  const legacyFile = uid => profilePath(root, uid, 'gpt_reply', 'control-settings.json');
  const searchIndexFile = (uid, create) => profilePath(root, uid, 'longhun_next', 'search-index.json', create);
  function canSeal() {
    try { return safeStorage?.isEncryptionAvailable() === true; } catch { return false; }
  }
  function readOwn(uid) {
    const record = readProfile(ownFile(uid));
    if (!record) return null;
    if (record.version !== 1 || record.accountUid !== uid || !validSeal(record.encryptedKey)) fail('CONNECTION_RECORD_INVALID');
    return Object.freeze({ ...normalizeConnection(record.endpoint, record.modelId), encryptedKey: record.encryptedKey });
  }
  function readSearchIndex(uid) {
    const record = readProfile(searchIndexFile(uid));
    if (!record) return '';
    if (record.version !== 1 || record.accountUid !== uid || record.provider !== 'searxng' || typeof record.endpoint !== 'string') fail('CONNECTION_RECORD_INVALID');
    return normalizeSearchIndex(record.endpoint);
  }
  function seal(key) {
    if (typeof key !== 'string' || !keyFormat.test(key)) fail('CONNECTION_KEY_INVALID');
    if (!canSeal()) fail('CONNECTION_ENCRYPTION_UNAVAILABLE');
    try {
      const result = safeStorage.encryptString(key).toString('base64');
      if (validSeal(result)) return result;
    } catch { /* fixed diagnostic below */ }
    fail('CONNECTION_ENCRYPTION_UNAVAILABLE');
  }
  function decrypt(record, fallbackCode) {
    if (!canSeal()) fail('CONNECTION_ENCRYPTION_UNAVAILABLE');
    try {
      if (validSeal(record?.encryptedKey)) {
        const key = safeStorage.decryptString(Buffer.from(record.encryptedKey, 'base64'));
        if (typeof key === 'string' && keyFormat.test(key)) return key;
      }
    } catch { /* do not expose raw storage errors */ }
    fail(fallbackCode);
  }
  function writeOwn(uid, data, insertOnly, target = ownFile(uid, true), validateExisting = () => readOwn(uid)) {
    writeRecord(target, { version: 1, accountUid: uid, ...data }, insertOnly, validateExisting);
  }
  function writeRecord(target, data, insertOnly, validateExisting) {
    if (!target) fail('CONNECTION_STORAGE_UNSAFE');
    const tmp = target + '.' + randomUUID() + '.tmp';
    let created = false;
    try {
      const fd = fs.openSync(tmp, 'wx', 0o600);
      created = true;
      try { fs.writeFileSync(fd, JSON.stringify(data, null, 2) + '\n'); }
      finally { fs.closeSync(fd); }
      if (insertOnly) {
        // Publish atomically without ever clobbering another window's existing profile.
        try { fs.linkSync(tmp, target); } catch (e) {
          if (e.code === 'EEXIST') fail('CONNECTION_ALREADY_CONFIGURED');
          throw e;
        }
      } else {
        // Validate existing file (including account binding) before replacing it.
        if (fs.existsSync(target)) validateExisting();
        fs.renameSync(tmp, target);
        created = false;
      }
    } finally {
      if (created) fs.unlinkSync(tmp);
    }
  }
  function readV2(uid) {
    const data = readProfile(v2File(uid));
    if (!data) return V2_DEFAULT;
    if (data.version !== 1 || data.accountUid !== uid) fail('CONNECTION_RECORD_INVALID');
    return validateV2Policy(data.policy);
  }
  function section(name, fallback, validate) {
    const filename = (uid, create) => profilePath(root, uid, 'longhun_next', name, create);
    function read(uid) {
      const data = readProfile(filename(uid));
      if (!data) return fallback;
      if (data.version !== 1 || data.accountUid !== uid) fail('CONNECTION_RECORD_INVALID');
      return validate(data.config);
    }
    return { read, save(uid, value) {
      const config = validate(value);
      writeOwn(uid, { config }, false, filename(uid, true), () => read(uid));
    } };
  }
  const stickers=section('sticker-settings-v1.json',stickerDefaults,stickerSettings);
  const stickerBook=section('sticker-notes-v1.json',emptyBook(),checkBook);
  const stickerFormat=section('sticker-remark-v1.json',null,value=>{
    if(!exact(value,['build','format'])||typeof value.build!=='string'||!/^\d+\.\d+\.\d+-\d+$/.test(value.build) || !exact(value.format,['wrapper','id']) ||
       !['direct','req','request'].includes(value.format.wrapper)||!['empty','numeric','string'].includes(value.format.id))fail('STICKER_INVALID');
    return value;
  });
  const roles = section('personas.json', DEFAULT_ROLES, validateRoles);
  const access = section('access.json', DEFAULT_ACCESS, validateAccess);
  const v2Tooling = section('v2-tooling.json', DEFAULT_V2_TOOLING, validateV2Tooling);
  const memory = section('memory-policy.json', DEFAULT_MEMORY_POLICY, validateMemoryPolicy);
  return Object.freeze({
    status(uid) {
      const profile = readOwn(uid);
      return {
        configured: !!profile,
        ...(profile ? { modelId: profile.modelId, endpointOrigin: new URL(profile.endpoint).origin } : {}),
        encryptionAvailable: canSeal()
      };
    },
    importLegacy(uid) {
      if (readOwn(uid)) fail('CONNECTION_ALREADY_CONFIGURED');
      const old = readProfile(legacyFile(uid));
      if (!old) fail('LEGACY_CONNECTION_MISSING');
      if (old.version !== 3 || old.accountUid !== uid || old.config?.accountUid !== uid) fail('LEGACY_ACCOUNT_MISMATCH');
      const fields = normalizeConnection(old.config.baseUrl, old.config.model);
      writeOwn(uid, { ...fields, encryptedKey: seal(decrypt(old, 'LEGACY_KEY_UNAVAILABLE')) }, true);
    },
    saveManual(uid, { endpoint, modelId, key }) {
      const fields = normalizeConnection(endpoint, modelId);
      writeOwn(uid, { ...fields, encryptedKey: seal(key) }, false);
    },
    // No native target, plaintext UID or chat data is needed in this file.
    readVoiceCalibration(uid) {
      return readProfile(profilePath(root,uid,'longhun_next','voice-calibration-v1.json'));
    },
    saveVoiceCalibration(uid,data) {
      const file=profilePath(root,uid,'longhun_next','voice-calibration-v1.json',true);
      writeRecord(file,data,false,()=>{
        // Repair bad JSON on a fresh, successful calibration, never replace links.
        try {readProfile(file);} catch(e){if(e.code!=='CONNECTION_RECORD_INVALID')throw e;}
      });
    },
    readV2,
    readStickers:stickers.read,saveStickers:stickers.save,
    readStickerBook:stickerBook.read,saveStickerBook:stickerBook.save,
    readStickerFormat:stickerFormat.read,saveStickerFormat:stickerFormat.save,
    readRoles: roles.read, saveRoles: roles.save,
    readAccess: access.read, saveAccess: access.save,
    readV2Tooling: v2Tooling.read, saveV2Tooling: v2Tooling.save,
    readMemoryPolicy: memory.read, saveMemoryPolicy: memory.save,
    autoMemoryLocation(uid, create = false) { return profilePath(root, uid, 'longhun_next', 'auto-memory-v1.sqlite', create); },
    memoryLocation(uid, create = false) { return profilePath(root, uid, 'longhun_next', 'memory-v1.sqlite', create); },
    auditLocation(uid, create = false) { return profilePath(root, uid, 'longhun_next', 'audit-v2', create); },
    auditLocations() {
      const slug = path.join(root, 'longhun_next'), parent = path.join(slug, 'uid-profiles');
      if (!checkedDir(root) || !checkedDir(slug) || !checkedDir(parent)) return [];
      return fs.readdirSync(parent, { withFileTypes: true }).filter(item => item.isDirectory() && /^[a-f0-9]{64}$/.test(item.name))
        .slice(0, 128).flatMap(item => {
          const dir = path.join(parent, item.name), candidate = path.join(dir, 'audit-v2');
          try { return checkedDir(dir) && checkedDir(candidate) ? [candidate] : []; } catch { return []; }
        });
    },
    searchStatus(uid) {
      try { const endpoint = readSearchIndex(uid); return { configured: !!endpoint, endpoint }; }
      catch { return { configured: false, invalid: true, endpoint: '' }; }
    },
    saveSearchIndex(uid, address) {
      const endpoint = normalizeSearchIndex(address);
      writeOwn(uid, { provider: 'searxng', endpoint }, false, searchIndexFile(uid, true), () => readSearchIndex(uid));
    },
    saveV2(uid, policy) {
      const checked = validateV2Policy(policy);
      writeOwn(uid, { policy: checked }, false, v2File(uid, true), () => readV2(uid));
    },
    // Internal only: invalidate an automatic run even if a setting is changed by another instance.
    // Hash the sealed record; never decrypt credentials to compare revisions.
    autoRevision(uid) {
      const chat = readOwn(uid);
      if (!chat) fail('CONNECTION_NOT_CONFIGURED');
      return createHash('sha256').update(JSON.stringify([chat, readV2(uid), roles.read(uid), access.read(uid),
        v2Tooling.read(uid), memory.read(uid), readSearchIndex(uid)])).digest('hex');
    },
    forAgent(uid) {
      const record = readOwn(uid);
      if (!record) fail('CONNECTION_NOT_CONFIGURED');
      return Object.freeze({
        endpoint: record.endpoint,
        modelId: record.modelId,
        readKey: () => decrypt(record, 'CONNECTION_KEY_UNAVAILABLE')
      });
    }
  });
}
