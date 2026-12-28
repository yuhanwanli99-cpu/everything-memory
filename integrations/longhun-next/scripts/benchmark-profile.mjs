// Synthetic local workload only. No live profiles, network, credentials or QQ process.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createConnectionStore } from '../src/account-config.js';
import { DEFAULT_V2_TOOLING } from '../src/v2-tooling.js';
const tmp = fs.realpathSync(os.tmpdir());
const root = fs.mkdtempSync(path.join(tmp, 'longhun-next-bench-'));
const uid = 'u_BenchmarkFixture_123';
try {
  const store = createConnectionStore({ dataRoot: root, safeStorage: { isEncryptionAvailable: () => true,
    encryptString: () => Buffer.from('synthetic'), decryptString: () => { throw Error('no decryption in benchmark'); } } });
  store.saveManual(uid, { modelId: 'fixture-model', endpoint: 'https://fixture.invalid/v1', key: 'fake-fixture' });
  store.saveRoles(uid, { active: '角色', roles: [{ name: '角色', content: '合成资料'.repeat(1350) }], maxInjectChars: 6000 });
  store.saveV2Tooling(uid, DEFAULT_V2_TOOLING);
  const proof = store.autoRevision(uid), timings = [];
  for (let i = 0; i < 125; i++) {
    const start = performance.now();
    if (store.autoRevision(uid) !== proof) throw Error('unstable revision');
    if (i >= 5) timings.push(performance.now() - start);
  }
  timings.sort((a,b) => a-b);
  const ms = n => Math.round(n * 1000) / 1000;
  console.log(JSON.stringify({ node: process.version, revisionChecks: timings.length, medianMs: ms(timings[60]), p95Ms: ms(timings[113]),
    totalMs: ms(timings.reduce((a,b) => a+b)), scope: 'one autoRevision; synthetic local files, warm cache' }));
} finally {
  if (path.dirname(root) === tmp && path.basename(root).startsWith('longhun-next-bench-') && fs.realpathSync(root) === root)
    fs.rmSync(root, { recursive: true, force: true });
}
