// First install or explicit upgrade of this plugin only. Never reads account data.
import fs from 'node:fs';
import { previousLists, releaseFiles as list, releaseVersion } from './release-files.mjs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';

const source = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const profile = path.resolve(process.argv[2] ?? '');
const from = /^--upgrade-from=([0-9.]+)$/.exec(process.argv[3] ?? '')?.[1];
const upgrade = Object.hasOwn(previousLists, from) ? from : undefined;
const standalone = process.argv[3] === '--standalone';
const plugins = path.join(profile, 'plugins');
const destination = path.join(plugins, 'longhun-next');
const previousList = previousLists[upgrade];
const alias = pathname => process.platform === 'win32' ? pathname.toLowerCase() : pathname;
const plainDir = directory => {
  const info = fs.lstatSync(directory);
  return info.isDirectory() && !info.isSymbolicLink() && alias(fs.realpathSync(directory)) === alias(directory);
};
const hash = filename => createHash('sha256').update(fs.readFileSync(filename)).digest('hex');
const file = filename => {
  const info = fs.lstatSync(filename);
  return info.isFile() && !info.isSymbolicLink() && info.nlink === 1 && alias(fs.realpathSync(filename)) === alias(filename);
};
function inventory(root, expected) {
  if (!plainDir(root)) throw Error('安装目录校验失败');
  const result = {};
  function walk(dir, prefix = '') {
    for (const item of fs.readdirSync(dir, { withFileTypes: true })) {
      const absolute = path.join(dir, item.name), rel = prefix + item.name;
      if (item.isDirectory() && expected.some(p => p.startsWith(rel + '/')) && plainDir(absolute)) walk(absolute, rel + '/');
      else if (item.isFile() && expected.includes(rel) && file(absolute)) result[rel] = hash(absolute);
      else throw Error('发现清单之外的文件或目录：' + rel);
    }
  }
  walk(root);
  if (!expected.every(rel => Object.hasOwn(result, rel))) throw Error('安装目录缺少预期文件');
  return result;
}
const matches = (actual, expected) => Object.keys(expected).length === Object.keys(actual).length &&
  Object.entries(expected).every(([key, value]) => actual[key] === value);
if (!process.argv[2] || !path.isAbsolute(process.argv[2]) || !plainDir(profile) || !plainDir(plugins) ||
    (process.argv.length !== 3 && !((upgrade || standalone) && process.argv.length === 4))) {
  throw Error('请指定现有的 LiteLoaderQQNT 配置根目录');
}
let previous = null;
if (upgrade) {
  previous = inventory(destination, previousList);
  const installed = JSON.parse(fs.readFileSync(path.join(destination, 'manifest.json'), 'utf8'));
  if (installed.slug !== 'longhun_next' || installed.version !== upgrade) throw Error('安装版本与升级参数不符，未覆盖');
} else if (fs.existsSync(destination)) throw Error('新版目标已存在，不覆盖');
let legacy = null;
for (const dir of fs.readdirSync(plugins, { withFileTypes: true })) {
  if (!dir.isDirectory() || dir.isSymbolicLink()) continue;
  const f = path.join(plugins, dir.name, 'manifest.json');
  let m;
  try {
    const info = fs.lstatSync(f);
    if (info.size > 32768 || !file(f)) continue;
    m = JSON.parse(fs.readFileSync(f, 'utf8'));
  } catch { continue; }
  if (m.slug === 'longhun_next' && !(upgrade && alias(path.dirname(f)) === alias(destination))) {
    throw Error('插件标识 longhun_next 已在另一目录安装，不覆盖');
  }
  if (m.slug === 'gpt_reply') legacy = f;
}
if (!legacy && !standalone && !upgrade) throw Error('这个配置根目录没有找到旧版龙魂bot，未安装');
const legacyHash = () => legacy ? hash(legacy) : null;
const prior = legacyHash();
const mf = JSON.parse(fs.readFileSync(path.join(source, 'manifest.json'), 'utf8'));
if (mf.slug !== 'longhun_next' || mf.version !== releaseVersion) throw Error('不是预期的独立新版，拒绝安装');
const stage = fs.mkdtempSync(path.join(profile, '.longhun-next-stage-'));
// Stage lives beside plugins, not inside its loader-visible directory.
if (path.dirname(stage) !== profile || path.dirname(destination) !== plugins || !plainDir(stage)) {
  throw Error('安装目录校验失败');
}
const hashes = {};
for (const rel of list) {
  const original = path.join(source, rel), target = path.join(stage, rel);
  if (!file(original)) throw Error('安装源文件无效：' + rel);
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.copyFileSync(original, target, fs.constants.COPYFILE_EXCL);
  hashes[rel] = hash(original);
  if (hash(target) !== hashes[rel]) throw Error('副本校验失败：' + rel);
}
if (!plainDir(plugins) || !matches(inventory(stage, list), hashes) || legacyHash() !== prior ||
    (upgrade ? !matches(inventory(destination, previousList), previous) : fs.existsSync(destination))) {
  throw Error('安装环境已变化，未发布');
}
let backup = null, movedOld = false, published = false;
try {
  if (upgrade) {
    const backupRoot = fs.mkdtempSync(path.join(profile, 'longhun-next-' + upgrade + '-backup-'));
    if (path.dirname(backupRoot) !== profile || !plainDir(backupRoot)) throw Error('备份目录校验失败');
    backup = path.join(backupRoot, 'longhun-next');
    fs.renameSync(destination, backup);
    movedOld = true;
  }
  fs.renameSync(stage, destination);
  published = true;
  if (!matches(inventory(destination, list), hashes) || (backup && !matches(inventory(backup, previousList), previous)) || legacyHash() !== prior) {
    throw Error('发布后校验失败');
  }
} catch (error) {
  try {
    if (!plainDir(plugins) || !plainDir(profile)) throw Error('回滚目录已变化');
    if (published) fs.renameSync(destination, stage);
    if (movedOld) fs.renameSync(backup, destination);
  } catch { throw Error('发布失败，未能自动恢复；备份位置：' + backup + '；暂存位置：' + stage, { cause: error }); }
  throw error;
}
console.log(JSON.stringify({ version: mf.version, destination, backup, files: list.length,
  allHashesMatch: true, oldManifestUnchanged: legacy ? true : null, hostRestarted: false, profilesReadOrChanged: false }, null, 2));
