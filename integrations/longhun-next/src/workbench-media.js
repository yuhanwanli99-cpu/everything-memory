const issue = code => { throw Object.assign(new Error(code), { code }); };
const PNG = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
const DEPTH_LIMIT = 8_000_000;
const JPEG_PREFIX = 'data:image/jpeg;base64,';
export const MAX_PICKED_BYTES = 6 * 1024 * 1024;
export const MAX_PREVIEW_BYTES = 768 * 1024;
const validPixels = (width, height) => Number.isSafeInteger(width) && Number.isSafeInteger(height) &&
  width > 0 && height > 0 && width <= 8192 && height <= 8192 && width * height <= DEPTH_LIMIT;

function pngSize(bytes) {
  if (bytes.length < 45 || !bytes.subarray(0, 8).equals(PNG) || bytes.readUInt32BE(8) !== 13 || bytes.toString('ascii', 12, 16) !== 'IHDR') return null;
  const shape = { width: bytes.readUInt32BE(16), height: bytes.readUInt32BE(20) };
  let pos = 8, count = 0, hasData = false;
  while (pos + 12 <= bytes.length && ++count <= 15000) {
    const n = bytes.readUInt32BE(pos), tag = bytes.toString('ascii', pos + 4, pos + 8);
    if (n > bytes.length - pos - 12 || ['acTL', 'fcTL', 'fdAT'].includes(tag)) return null;
    pos += n + 12;
    if (tag === 'IDAT') hasData = true;
    if (tag === 'IEND') return hasData && n === 0 && pos === bytes.length ? shape : null;
  }
  return null;
}

function jpegSize(bytes) {
  if (bytes.length < 20 || bytes[0] !== 255 || bytes[1] !== 216 || bytes.at(-2) !== 255 || bytes.at(-1) !== 217) return null;
  let pos = 2;
  while (pos + 4 < bytes.length && pos < 524288) {
    if (bytes[pos++] !== 255) return null;
    while (bytes[pos] === 255) pos++;
    const tag = bytes[pos++];
    if (tag === 0xda || tag === 0xd9 || pos + 2 > bytes.length) return null;
    const n = bytes.readUInt16BE(pos);
    if (n < 2 || n > bytes.length - pos) return null;
    if ([0xc0, 0xc1, 0xc2].includes(tag) && n >= 8) return { width: bytes.readUInt16BE(pos + 5), height: bytes.readUInt16BE(pos + 3) };
    pos += n;
  }
  return null;
}

// Rebuild manual selections and scoped QQ cache images from bytes; never accept a path or URL here.
export function sanitizeWorkbenchImage(nativeImage, input) {
  if (!(Buffer.isBuffer(input) || input instanceof Uint8Array || input instanceof ArrayBuffer)) issue('IMAGE_FORMAT');
  if (input.byteLength < 20 || input.byteLength > MAX_PICKED_BYTES) issue('IMAGE_SIZE');
  const bytes = Buffer.from(input instanceof ArrayBuffer ? new Uint8Array(input) : input);
  try {
    const shape = pngSize(bytes) ?? jpegSize(bytes);
    if (!shape || !validPixels(shape.width, shape.height)) issue('IMAGE_FORMAT');
    if (!nativeImage?.createFromBuffer || !nativeImage?.createFromBitmap) issue('IMAGE_HOST_UNAVAILABLE');
    const decoded = nativeImage.createFromBuffer(bytes, { scaleFactor: 1 });
    if (decoded.isEmpty()) issue('IMAGE_FORMAT');
    const { width, height } = decoded.getSize();
    if (!validPixels(width, height)) issue('IMAGE_FORMAT');
    const resized = Math.max(width, height) <= 1024 ? decoded : decoded.resize(width >= height ? { width: 1024 } : { height: 1024 });
    const dimensions = resized.getSize();
    if (!validPixels(dimensions.width, dimensions.height) || Math.max(dimensions.width, dimensions.height) > 1024) issue('IMAGE_FORMAT');
    const pixels = resized.toBitmap();
    if (!Buffer.isBuffer(pixels) || pixels.length !== dimensions.width * dimensions.height * 4) issue('IMAGE_FORMAT');
    try {
      const result = nativeImage.createFromBitmap(pixels, { ...dimensions, scaleFactor: 1 }).toJPEG(84);
      const encoded = Buffer.isBuffer(result) && jpegSize(result);
      if (!encoded || encoded.width !== dimensions.width || encoded.height !== dimensions.height || result.length > MAX_PREVIEW_BYTES) issue('IMAGE_FORMAT');
      return Object.freeze({ dataUrl: JPEG_PREFIX + result.toString('base64'), ...dimensions, bytes: result.length });
    } finally { pixels.fill(0); }
  } finally { bytes.fill(0); }
}

export function isWorkbenchImageUrl(url) {
  return typeof url === 'string' && url.length <= JPEG_PREFIX.length + Math.ceil(MAX_PREVIEW_BYTES / 3) * 4 &&
    /^data:image\/jpeg;base64,[A-Za-z0-9+/]+={0,2}$/.test(url);
}

const own = (object, key) => object && typeof object === 'object' ? Object.getOwnPropertyDescriptor(object, key)?.value : undefined;
const peersMatch = (record, group) => {
  const ids = ['peerUid', 'peerUin', 'groupId', 'groupCode'].map(k => own(record, k)).filter(v => v !== undefined && v !== null && v !== '');
  const kind = own(record, 'chatType');
  return (kind === undefined || kind === 2 || kind === '2') && ids.every(id => id === group || id === Number(group)) ? ids.length : -1;
};
const idText = value => typeof value === 'string' || typeof value === 'bigint' || Number.isSafeInteger(value) ? String(value) : '';

// Select only one new PTT in the currently approved group/from the same test sender.
export function selectWorkbenchVoice(record, { groupId, senderUid, startedAt, now }) {
  const id = idText(own(record, 'msgId')), kind = own(record, 'chatType'), rawTime = own(record, 'msgTime');
  const timestamp = typeof rawTime === 'number' || typeof rawTime === 'string' && /^\d{1,16}$/.test(rawTime) ? Number(rawTime) : NaN;
  const ms = timestamp < 1e12 ? timestamp * 1000 : timestamp;
  const parts = own(record, 'elements');
  if (!/^\d{1,22}$/.test(id) || own(record, 'senderUid') !== senderUid || (kind !== 2 && kind !== '2') || peersMatch(record, groupId) < 1 ||
      !Number.isSafeInteger(ms) || ms < Math.floor(startedAt / 1000) * 1000 || ms > now + 3000 || !Array.isArray(parts) || parts.length !== 1) return null;
  const element = own(parts, '0'), ptt = own(element, 'pttElement');
  return own(element, 'elementType') === 4 && ptt && typeof ptt === 'object' ? id : null;
}

// Use only the specific event identified by the prior native manual test.
// Walk a bounded payload; accept text only on the original PTT element, not arbitrary callback text.
export function workbenchVoiceTranscript(payload, binding) {
  let budget = 120;
  const visited = new Set();
  const seen = new Set();
  function walk(node, depth, knownGroup) {
    if (!node || typeof node !== 'object' || depth > 6 || budget-- <= 0 || visited.has(node)) return;
    visited.add(node);
    const matches = peersMatch(node, binding.groupId);
    if (matches < 0) return;
    const group = knownGroup || matches > 0;
    if (idText(own(node, 'msgId')) === binding.id) {
      // Require an observed matching peer plus a matching original or omitted update sender.
      const sender = own(node, 'senderUid'), parts = own(node, 'elements');
      if (!group || (sender !== undefined && sender !== binding.senderUid) || !Array.isArray(parts) || parts.length !== 1) return;
      const element = own(parts, '0'), text = own(own(element, 'pttElement'), 'text');
      const ptt=own(element,'pttElement');
      if (binding.elementId && ((own(element,'elementId')!=null && idText(own(element,'elementId'))!==binding.elementId) ||
          (own(ptt,'fileUuid') && own(ptt,'fileUuid')!==binding.fileUuid) ||
          (own(ptt,'md5HexStr') && String(own(ptt,'md5HexStr')).toLowerCase()!==binding.md5.toLowerCase()))) return;
      if (own(element, 'elementType') === 4 && typeof text === 'string' && text.trim() && text.length <= 1000 &&
          !/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/.test(text)) seen.add(text.trim());
      return;
    }
    for (const key of Object.keys(node).slice(0, 24)) walk(own(node, key), depth + 1, group);
  }
  walk(payload, 0, false);
  return seen.size === 1 ? [...seen][0] : null;
}

// The settings page passes only the canonical PCM WAV header. Never accept a path,
// embedded labels, sound samples, arbitrary data chunks, or a URL as a library entry.
export function approvedVoiceCatalog(rows) {
  const invalid = () => issue('VOICE_CATALOG_INVALID');
  if (!Array.isArray(rows) || !rows.length || rows.length > 12 || Reflect.ownKeys(rows).length !== rows.length + 1) invalid();
  const names = new Set(), voices = [];
  for (let i=0;i<rows.length;i++) {
    const row = Object.getOwnPropertyDescriptor(rows,i)?.value;
    if (!row || typeof row !== 'object' || Reflect.ownKeys(row).length !== 3) invalid();
    const field = k => Object.getOwnPropertyDescriptor(row,k)?.value;
    const name = field('name'), size = field('size'), header = field('header');
    if (typeof name !== 'string' || !/^[\p{L}\p{N}][\p{L}\p{N} _()-]{0,47}\.wav$/iu.test(name) ||
        /(?:sk-|u_|\d{7,}|token|password|密钥|密码)/i.test(name) || names.has(name.normalize('NFKC').toLowerCase()) ||
        !Number.isSafeInteger(size) || size <= 44 || size > 8*1024*1024 || !(header instanceof Uint8Array) || header.byteLength !== 44) invalid();
    names.add(name.normalize('NFKC').toLowerCase());
    const b = Buffer.from(header), channels=b.readUInt16LE(22), rate=b.readUInt32LE(24), stride=b.readUInt16LE(32);
    const bytes=size-44, perSecond=rate*stride;
    if (b.toString('latin1',0,4)!=='RIFF' || b.readUInt32LE(4)!==size-8 || b.toString('latin1',8,16)!=='WAVEfmt ' ||
        b.readUInt32LE(16)!==16 || b.readUInt16LE(20)!==1 || ![1,2].includes(channels) || rate<8000 || rate>96000 ||
        b.readUInt16LE(34)!==16 || stride!==channels*2 || b.readUInt32LE(28)!==perSecond || b.toString('latin1',36,40)!=='data' ||
        b.readUInt32LE(40)!==bytes || bytes%stride || bytes>perSecond*120 || bytes<perSecond/100) invalid();
    voices.push(Object.freeze({name,bytes:size,durationMs:Math.round(bytes*1000/perSecond),format:'wav_pcm16'}));
  }
  return Object.freeze({status:'listed',scope:'operator_selected',voices:Object.freeze(voices),sendAvailable:false,
    limits:Object.freeze({maxItems:12,maxBytes:8*1024*1024,maxDurationSeconds:120})});
}
