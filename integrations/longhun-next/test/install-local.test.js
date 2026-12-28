import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const install = fileURLToPath(new URL('../scripts/install-local.mjs', import.meta.url));

test('clean install and explicit upgrade only publish the new plugin, leaving legacy and profiles intact', t => {
  const tmp = fs.realpathSync(os.tmpdir());
  const root = fs.mkdtempSync(path.join(tmp, 'longhun-next-install-'));
  t.after(() => {
    if (path.dirname(root) !== tmp || !path.basename(root).startsWith('longhun-next-install-') || fs.realpathSync(root) !== root) {
      throw Error('unsafe test cleanup');
    }
    fs.rmSync(root, { recursive: true, force: true });
  });
  const plugins = path.join(root, 'plugins'), legacy = path.join(plugins, 'untouched');
  const next = path.join(plugins, 'longhun-next');
  fs.mkdirSync(legacy, { recursive: true });
  fs.mkdirSync(path.join(root, 'data'));
  const legacyPath = path.join(legacy, 'manifest.json'), data = path.join(root, 'data', 'fixture');
  const original = JSON.stringify({ slug: 'gpt_reply' });
  fs.writeFileSync(legacyPath, original);
  fs.writeFileSync(data, 'fixture never migrated');
  const run = (...args) => spawnSync(process.execPath, [install, root, ...args], { encoding: 'utf8' });
  fs.unlinkSync(legacyPath);
  assert.notEqual(run().status,0);
  assert.notEqual(run('--unexpected').status,0);
  const standalone=run('--standalone');
  assert.equal(standalone.status,0,standalone.stderr);
  assert.equal(JSON.parse(standalone.stdout).oldManifestUnchanged,null);
  fs.renameSync(next,path.join(root,'first-install'));
  fs.writeFileSync(legacyPath,original);
  const fresh = run();
  assert.equal(fresh.status, 0, fresh.stderr);
  assert.equal(JSON.parse(fresh.stdout).files, 43);
  assert.equal(JSON.parse(fresh.stdout).backup, null);
  assert.notEqual(run().status, 0);
  assert.notEqual(run('--upgrade-from=0.2.6').status, 0);
  const manifest = path.join(next, 'manifest.json');
  const previous = JSON.stringify({ slug: 'longhun_next', version: '0.2.6' });
  fs.writeFileSync(manifest, previous);
  for (const file of ['auto-wire.js', 'auto-reply.js', 'web-reply.js', 'auto-runtime.js', 'auto-images.js', 'auto-voice.js', 'voice-calibration.js','group-summary.js','everything-memory.js','sticker-library.js','sticker-native.js','stickers.js']) fs.unlinkSync(path.join(next, 'src', file));
  const stray = path.join(next, 'unrecognized.txt');
  fs.writeFileSync(stray, 'keep');
  assert.notEqual(run('--upgrade-from=0.2.6').status, 0);
  assert.equal(fs.readFileSync(stray, 'utf8'), 'keep');
  fs.unlinkSync(stray);
  const updated = run('--upgrade-from=0.2.6');
  assert.equal(updated.status, 0, updated.stderr);
  const receipt = JSON.parse(updated.stdout);
  assert.equal(receipt.version, '0.3.15');
  assert.equal(receipt.destination, next);
  assert.equal(receipt.files, 43);
  for (const file of ['auto-wire.js', 'auto-reply.js', 'web-reply.js', 'auto-runtime.js', 'auto-images.js', 'auto-voice.js', 'voice-calibration.js','group-summary.js','everything-memory.js','sticker-library.js','sticker-native.js','stickers.js']) {
    assert.equal(fs.existsSync(path.join(receipt.backup, 'src', file)), false);
    assert.equal(fs.existsSync(path.join(next, 'src', file)), true);
  }
  assert.ok(!receipt.backup.startsWith(plugins + path.sep));
  assert.equal(fs.readFileSync(path.join(receipt.backup, 'manifest.json'), 'utf8'), previous);
  for (const version of ['0.2.7', '0.2.8', '0.2.9', '0.2.10', '0.2.11', '0.2.12', '0.3.0', '0.3.1', '0.3.2', '0.3.3', '0.3.4', '0.3.5', '0.3.6', '0.3.7', '0.3.8', '0.3.9', '0.3.10', '0.3.11', '0.3.12', '0.3.13','0.3.14']) {
    const hasWebReply = ['0.2.10', '0.2.11', '0.2.12', '0.3.0', '0.3.1', '0.3.2', '0.3.3', '0.3.4', '0.3.5', '0.3.6', '0.3.7', '0.3.8', '0.3.9', '0.3.10', '0.3.11', '0.3.12', '0.3.13','0.3.14'].includes(version);
    const hasAutoImages = ['0.3.3','0.3.4','0.3.5', '0.3.6', '0.3.7', '0.3.8', '0.3.9', '0.3.10', '0.3.11', '0.3.12', '0.3.13','0.3.14'].includes(version);
    const hasAutoVoice = ['0.3.6','0.3.7', '0.3.8', '0.3.9', '0.3.10', '0.3.11', '0.3.12', '0.3.13','0.3.14'].includes(version);
    fs.unlinkSync(path.join(next,'src','group-summary.js'));
    if (version !== '0.3.14') fs.unlinkSync(path.join(next,'src','everything-memory.js'));
    if (!['0.3.13','0.3.14'].includes(version)) for(const file of ['sticker-library.js','sticker-native.js','stickers.js'])fs.unlinkSync(path.join(next,'src',file));
    if(!['0.3.12','0.3.13','0.3.14'].includes(version))fs.unlinkSync(path.join(next,'src','voice-calibration.js'));
    if (!hasAutoVoice) fs.unlinkSync(path.join(next,'src','auto-voice.js'));
    if (!hasAutoImages) fs.unlinkSync(path.join(next,'src','auto-images.js'));
    if (!version.startsWith('0.3.')) fs.unlinkSync(path.join(next, 'src', 'auto-runtime.js'));
    if (!hasWebReply) fs.unlinkSync(path.join(next, 'src', 'web-reply.js'));
    const prior = JSON.stringify({ slug: 'longhun_next', version });
    fs.writeFileSync(manifest, prior);
    const pilotUpgrade = run('--upgrade-from=' + version);
    assert.equal(pilotUpgrade.status, 0, pilotUpgrade.stderr);
    const installed = JSON.parse(pilotUpgrade.stdout);
    assert.equal(installed.version, '0.3.15');
    assert.equal(installed.files, 43);
    assert.equal(fs.existsSync(path.join(next,'src','voice-calibration.js')),true);
    assert.equal(fs.existsSync(path.join(installed.backup,'src','voice-calibration.js')),['0.3.12','0.3.13','0.3.14'].includes(version));
    assert.equal(fs.existsSync(path.join(installed.backup,'src','stickers.js')),['0.3.13','0.3.14'].includes(version));
    assert.equal(fs.existsSync(path.join(installed.backup,'src','everything-memory.js')),version==='0.3.14');
    assert.equal(fs.existsSync(path.join(installed.backup,'src','group-summary.js')),false);
    assert.equal(fs.existsSync(path.join(next,'src','group-summary.js')),true);
    assert.equal(fs.existsSync(path.join(next,'src','everything-memory.js')),true);
    assert.equal(fs.existsSync(path.join(installed.backup,'src','auto-voice.js')),hasAutoVoice);
    assert.equal(fs.existsSync(path.join(installed.backup,'src','auto-images.js')),hasAutoImages);
    assert.equal(fs.readFileSync(path.join(installed.backup, 'manifest.json'), 'utf8'), prior);
    assert.ok(fs.existsSync(path.join(installed.backup, 'src', 'auto-reply.js')));
    assert.ok(fs.existsSync(path.join(next, 'src', 'web-reply.js')));
    assert.equal(fs.existsSync(path.join(installed.backup, 'src', 'web-reply.js')), hasWebReply);
  }
  assert.equal(fs.readFileSync(legacyPath, 'utf8'), original);
  assert.equal(fs.readFileSync(data, 'utf8'), 'fixture never migrated');
});
