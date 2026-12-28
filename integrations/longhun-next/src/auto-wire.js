import { types } from 'node:util';
import { DEFAULT_TEST_GROUP } from './profile-controls.js';

// Read only the known QQ 9.9.38 plain-text request. Never retain any of the
// request objects as a future send template or accept a route from the model.
const mapSize = Object.getOwnPropertyDescriptor(Map.prototype, 'size').get;
const own = (v, key) => v && typeof v === 'object' ? Object.getOwnPropertyDescriptor(v, key)?.value : undefined;
function fields(v, required, optional = []) {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return false;
  const keys = Reflect.ownKeys(v);
  return required.every(k => Object.hasOwn(v, k)) && keys.every(k => (required.includes(k) || optional.includes(k)) &&
    Object.hasOwn(Object.getOwnPropertyDescriptor(v, k), 'value'));
}
function tuple(v, size) {
  if (!Array.isArray(v) || v.length !== size || Reflect.ownKeys(v).length !== size + 1) return false;
  for (let i = 0; i < size; i++) if (!Object.hasOwn(Object.getOwnPropertyDescriptor(v, i) ?? {}, 'value')) return false;
  return true;
}

export function parseAutoCalibration(wcId, channel, args, expectedCue) {
  if (typeof expectedCue !== 'string' || !/^龙魂校准-[0-9a-f]{12}$/.test(expectedCue)) return null;
  return readPlainSend(wcId, channel, args, expectedCue);
}

// Verify a request the QQ host actually received, independently of the renderer claiming a grant.
// This check never constructs or transmits a packet and never accepts a new destination.
export function matchesAutoSubmission(wcId, channel, args, expected) {
  if (!expected || !validAutoText(expected.text) || !/^7\d{18}$/.test(expected.msgId)) return false;
  const request = readPlainSend(wcId, channel, args, expected.text);
  if (!request || request.callbackId !== expected.callbackId || request.msgId !== expected.msgId) return false;
  const body = args[1].payload[0], item = body.msgElements[0];
  return body.msgId === expected.msgId && body.peer.guildId === '' && item.elementId === '' &&
    fields(item.textElement, ['content']) && types.isMap(own(body, 'msgAttributeInfos')) && mapSize.call(body.msgAttributeInfos) === 0;
}

function readPlainSend(wcId, channel, args, expectedText) {
  if (!Number.isSafeInteger(wcId) || wcId < 1 || channel !== 'RM_IPCFROM_RENDERER' + wcId || !tuple(args, 2)) return null;
  const [meta, frame] = args;
  if (!fields(meta, ['type', 'eventName', 'peerId', 'callbackId']) || meta.type !== 'request' || meta.eventName !== 'ntApi' ||
      meta.peerId !== wcId || typeof meta.callbackId !== 'string' || !/^[!-~]{1,100}$/.test(meta.callbackId) ||
      !fields(frame, ['cmdName', 'cmdType', 'payload']) || frame.cmdName !== 'nodeIKernelMsgService/sendMsg' ||
      frame.cmdType !== 'invoke' || !tuple(frame.payload, 2) || frame.payload[1] !== undefined) return null;
  const body = frame.payload[0];
  if (!fields(body, ['peer', 'msgElements'], ['msgId', 'msgAttributeInfos']) ||
      !fields(body.peer, ['chatType', 'peerUid'], ['guildId']) || body.peer.chatType !== 2 ||
      body.peer.peerUid !== DEFAULT_TEST_GROUP || ![undefined, ''].includes(own(body.peer, 'guildId')) ||
      !tuple(body.msgElements, 1)) return null;
  const item = body.msgElements[0];
  if (!fields(item, ['elementType', 'textElement'], ['elementId']) || item.elementType !== 1) return null;
  const text = item.textElement;
  if (!fields(text, ['content'], ['atType', 'atNtUid', 'atUid', 'atTinyId']) || text.content !== expectedText ||
      ![undefined, 0].includes(own(text, 'atType')) ||
      ['atNtUid', 'atUid', 'atTinyId'].some(k => ![undefined, '', '0', 0].includes(own(text, k)))) return null;
  const id = own(body, 'msgId');
  const msgId = (typeof id === 'string' || typeof id === 'bigint' || Number.isSafeInteger(id)) && /^[1-9]\d{0,21}$/.test(String(id))
    ? String(id) : null;
  return { callbackId: meta.callbackId, msgId };
}

export function autoCallbackCode(value) {
  const array = Array.isArray(value);
  if (array && !tuple(value, 1)) return null;
  let result = array ? value[0] : value;
  if (Number.isSafeInteger(result)) return result;
  result = own(result, 'result');
  if (!array && !Number.isSafeInteger(result)) result = own(result, 'result');
  return Number.isSafeInteger(result) ? result : null;
}

// Keep this predicate mirrored in the sandbox preload (no local ES imports).
export function validAutoText(text) {
  return typeof text === 'string' && text.length > 0 && text.length <= 300 && /[^\s\p{Cf}]/u.test(text) &&
    !/[\p{Cc}\p{Cs}\p{Bidi_Control}\u2028\u2029]/u.test(text) && !/龙魂(?:校准|测试|续句)-[a-f0-9]{12}/i.test(text);
}
