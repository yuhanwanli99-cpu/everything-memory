import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';
import { BUILTIN_AVATAR_RELATIVE_PATH, BUILTIN_AVATAR_SOURCE, getBuiltinAvatar } from '../src/builtin-avatar.js';

const source = new URL('../' + BUILTIN_AVATAR_RELATIVE_PATH, import.meta.url);

test('bundled 小鲸鱼 image stays byte-for-byte identical and uses the approved metadata-free image preparation', () => {
  const original = readFileSync(source);
  const { bytes, width, height, sha256 } = BUILTIN_AVATAR_SOURCE;
  assert.equal(original.length, bytes);
  assert.equal(createHash('sha256').update(original).digest('hex'), sha256);
  assert.equal(original.readUInt32BE(16), width);
  assert.equal(original.readUInt32BE(20), height);

  let called = 0;
  const fakePixels = Buffer.alloc(width * height * 4, 13);
  // Minimal fixture parsed by the application's JPEG bounds validator, not a live native decode.
  const jpeg = Buffer.from('ffd8ffc00011080002000203011100021100031100ffd9', 'hex');
  jpeg.writeUInt16BE(height, 7);
  jpeg.writeUInt16BE(width, 9);
  const codec = {
    createFromBuffer(input) {
      called++;
      assert.deepEqual(input, original);
      return { isEmpty: () => false, getSize: () => ({ width, height }), toBitmap: () => fakePixels };
    },
    createFromBitmap(pixels, bounds) {
      assert.equal(pixels, fakePixels);
      assert.deepEqual(bounds, { width, height, scaleFactor: 1 });
      return { toJPEG: () => jpeg };
    }
  };
  const image = getBuiltinAvatar(codec);
  assert.equal(called, 1);
  assert.deepEqual(image, { width, height, bytes: jpeg.length, dataUrl: `data:image/jpeg;base64,${jpeg.toString('base64')}` });
  assert.ok(Object.isFrozen(image));
  assert.equal(fakePixels.some(value => value !== 0), false);
  assert.throws(() => getBuiltinAvatar(null), { code: 'IMAGE_HOST_UNAVAILABLE' });
});

test('a same-size modified asset fails closed before a decoder is called', async t => {
  const root = mkdtempSync(path.join(tmpdir(), 'avatar-proof-'));
  const src = path.join(root, 'src');
  const vendor = path.join(root, 'vendor');
  const provider = path.join(vendor, 'qq-bridge');
  const assets = path.join(provider, 'assets');
  const packageFile = path.join(root, 'package.json');
  const entry = path.join(src, 'builtin-avatar.js');
  const reader = path.join(src, 'workbench-media.js');
  const fixture = path.join(root, BUILTIN_AVATAR_RELATIVE_PATH);
  mkdirSync(src);
  mkdirSync(assets, { recursive: true });
  writeFileSync(packageFile, '{"type":"module"}');
  copyFileSync(new URL('../src/builtin-avatar.js', import.meta.url), entry);
  copyFileSync(new URL('../src/workbench-media.js', import.meta.url), reader);
  const data = readFileSync(source);
  data[100] ^= 1;
  writeFileSync(fixture, data);
  t.after(() => {
    for (const item of [fixture, reader, entry, packageFile]) unlinkSync(item);
    for (const item of [assets, provider, vendor, src, root]) rmdirSync(item);
  });
  const module = await import(pathToFileURL(entry).href);
  let decodes = 0;
  assert.throws(() => module.getBuiltinAvatar({ createFromBuffer() { decodes++; }, createFromBitmap() {} }),
    { code: 'BUILTIN_AVATAR_ASSET_INVALID' });
  assert.equal(decodes, 0);
});
