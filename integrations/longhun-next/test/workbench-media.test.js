import test from 'node:test';
import assert from 'node:assert/strict';
import { isWorkbenchImageUrl, sanitizeWorkbenchImage, selectWorkbenchVoice, workbenchVoiceTranscript } from '../src/workbench-media.js';
import { DEFAULT_V2_TOOLING, validateV2Tooling } from '../src/v2-tooling.js';

const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAAXNSR0IArs4c6QAAAARnQU1BAACxjwv8YQUAAAAJcEhZcwAADsMAAA7DAcdvqGQAAAATSURBVBhXY2Bg+P+fAQ4aGP4DAB90A377lKv2AAAAAElFTkSuQmCC', 'base64');
const jpegFixture = Buffer.from('ffd8ffc00011080002000203011100021100031100ffd9', 'hex');

test('picked images are limited to bytes, dimensions and still PNG/JPEG; outputs are rebuilt from pixels', () => {
  const pixels = Buffer.alloc(16, 22);
  let decoded = 0;
  const native = {
    createFromBuffer(bytes) { decoded++; assert.deepEqual(bytes, png); return { isEmpty: () => false, getSize: () => ({ width: 2, height: 2 }), toBitmap: () => pixels }; },
    createFromBitmap(bytes, options) {
      assert.equal(bytes, pixels); assert.deepEqual(options, { width: 2, height: 2, scaleFactor: 1 });
      return { toJPEG: () => jpegFixture };
    }
  };
  for (const obj of ['C:\\tmp\\image.png', 'https://example.invalid/image.png', { data: png }]) {
    assert.throws(() => sanitizeWorkbenchImage(native, obj), { code: 'IMAGE_FORMAT' });
  }
  const over = Buffer.from(png); over.writeUInt32BE(9000, 16);
  const animated = Buffer.from(png); animated.write('acTL', animated.indexOf('IDAT'));
  for (const candidate of [Buffer.concat([png, Buffer.alloc(4)]), over, animated]) {
    assert.throws(() => sanitizeWorkbenchImage(native, candidate), { code: 'IMAGE_FORMAT' });
  }
  assert.equal(decoded, 0);
  const result = sanitizeWorkbenchImage(native, png);
  assert.equal(decoded, 1);
  assert.deepEqual(result, { dataUrl: 'data:image/jpeg;base64,' + jpegFixture.toString('base64'), width: 2, height: 2, bytes: jpegFixture.length });
  assert.equal(isWorkbenchImageUrl(result.dataUrl), true);
  assert.deepEqual(pixels, Buffer.alloc(16));
});

test('explicit PTT selection and update require the same message, group and sender', () => {
  const binding = { groupId: '9900009901', senderUid: 'u_abcdef', startedAt: 1_800_000_000_000, now: 1_800_000_000_001 };
  const record = { peerUid: binding.groupId, chatType: 2, senderUid: binding.senderUid, msgId: '123', msgTime: '1800000000',
    elements: [{ elementType: 4, pttElement: { text: ' 可公开测试文字 ' } }] };
  assert.equal(selectWorkbenchVoice(record, binding), '123');
  for (const data of [{ senderUid: 'u_others' }, { chatType: 1 }, { peerUid: '12345678' }, { msgTime: '1799999999' }, { elements: [] }]) {
    assert.equal(selectWorkbenchVoice({ ...record, ...data }, binding), null);
  }
  const scope = { ...binding, id: '123' };
  assert.equal(workbenchVoiceTranscript({ records: [record] }, scope), '可公开测试文字');
  assert.equal(workbenchVoiceTranscript({ records: [{ ...record, peerUid: undefined }] }, scope), null);
  for (const change of [{ msgId: '999' }, { senderUid: 'u_other' }, { peerUid: '55555555' }, { elements: [{ elementType: 1, pttElement: { text: '不匹配' } }] }]) {
    assert.equal(workbenchVoiceTranscript({ records: [{ ...record, ...change }] }, scope), null);
  }
  assert.equal(workbenchVoiceTranscript({ records: [record, { ...record, elements: [{ elementType: 4, pttElement: { text: '另一个冲突结果' } }] }] }, scope), null);
});

test('old 0.1.7 three-flag structure migrates without enabling new media capabilities', () => {
  const prior = { ...DEFAULT_V2_TOOLING, tools: { socialState: true, waitMessages: false, previewMessage: false } };
  assert.deepEqual(validateV2Tooling(prior).tools, { ...DEFAULT_V2_TOOLING.tools, socialState: true });
  assert.throws(() => validateV2Tooling({ ...prior, tools: { ...prior.tools, path: 'arbitrary' } }), { code: 'V2_TOOLING_INVALID' });
});
