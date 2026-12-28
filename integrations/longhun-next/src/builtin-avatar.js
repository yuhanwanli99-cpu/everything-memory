import { createHash } from 'node:crypto';
import { closeSync, constants, fstatSync, lstatSync, openSync, readSync, realpathSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { sanitizeWorkbenchImage } from './workbench-media.js';

export const BUILTIN_AVATAR_RELATIVE_PATH = 'vendor/qq-bridge/assets/deepseek娘.png';
export const BUILTIN_AVATAR_SOURCE = Object.freeze({
  bytes: 467124,
  width: 552,
  height: 770,
  sha256: '4590113f7551abfd25c8cb2a2fb7ccfdc10a217cacb6bf63d32a16fe9d13ac06'
});

const file = fileURLToPath(new URL('../' + BUILTIN_AVATAR_RELATIVE_PATH, import.meta.url));
const PNG_SIGNATURE = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
const normalized = value => process.platform === 'win32' ? value.toLowerCase() : value;
const invalid = () => Object.assign(Error('BUILTIN_AVATAR_ASSET_INVALID'), { code: 'BUILTIN_AVATAR_ASSET_INVALID' });

function loadFixedPng() {
  let fd, keep = false;
  const contents = Buffer.alloc(BUILTIN_AVATAR_SOURCE.bytes);
  try {
    const hint = lstatSync(file);
    if (!hint.isFile() || hint.isSymbolicLink() || hint.nlink !== 1 || hint.size !== contents.length ||
        normalized(realpathSync(file)) !== normalized(file)) throw invalid();
    fd = openSync(file, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0));
    const st = fstatSync(fd);
    if (!st.isFile() || st.nlink !== 1 || st.size !== contents.length || st.dev !== hint.dev || st.ino !== hint.ino) throw invalid();
    let read = 0;
    while (read < contents.length) {
      const n = readSync(fd, contents, read, contents.length - read, read);
      if (n === 0) throw invalid();
      read += n;
    }
    if (fstatSync(fd).size !== contents.length || !contents.subarray(0, 8).equals(PNG_SIGNATURE) ||
        contents.toString('ascii', 12, 16) !== 'IHDR' || contents.readUInt32BE(16) !== BUILTIN_AVATAR_SOURCE.width ||
        contents.readUInt32BE(20) !== BUILTIN_AVATAR_SOURCE.height ||
        createHash('sha256').update(contents).digest('hex') !== BUILTIN_AVATAR_SOURCE.sha256) throw invalid();
    keep = true;
    return contents;
  } catch { throw invalid(); }
  finally {
    if (fd !== undefined) closeSync(fd);
    if (!keep) contents.fill(0);
  }
}

// Only call after the host has checked current persona, owner binding and explicit
// upload permission. This fixed asset loader does not accept a path or invoke QQ/model APIs.
export function getBuiltinAvatar(nativeImage) {
  const bytes = loadFixedPng();
  try { return sanitizeWorkbenchImage(nativeImage, bytes); }
  finally { bytes.fill(0); }
}
