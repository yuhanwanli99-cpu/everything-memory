import { createHash, timingSafeEqual } from 'node:crypto';

const GROUP = /^[1-9]\d{4,13}$/;
const LEASE = /^[a-zA-Z0-9_.:-]{16,180}$/;
const DIGEST = /^[a-f0-9]{64}$/;
const MAX_PARTS = 5;
const MAX_PART_LENGTH = 1600;
const MAX_LENGTH = 5000;
const controls = /[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/u;
const fail = code => { throw Object.assign(Error(code), { code }); };
const own = (object, key) => object && typeof object === 'object' ? Object.getOwnPropertyDescriptor(object, key)?.value : undefined;

function copyText(text) {
  if (typeof text !== 'string' || text.length > MAX_PART_LENGTH || !text.trim() || !text.isWellFormed()) return null;
  const normalized = text.replace(/\r\n/g, '\n');
  return controls.test(normalized) ? null : normalized;
}

/**
 * Only the host supplies a current, authoritative workbench snapshot. scopeToken
 * must identify this individual completed draft, e.g. its retained review ID.
 * Keep that token server-side; the renderer needs only this displayed preview
 * and approvalId. Line breaks preserve burst order, not timing or QQ semantics.
 */
export function previewDraftHandoff(workbench, scopeToken) {
  if (typeof scopeToken !== 'string' || !LEASE.test(scopeToken)) return null;
  const phase = own(workbench, 'phase'), groupId = own(workbench, 'groupId');
  if (typeof groupId !== 'string' || !GROUP.test(groupId)) return null;
  let parts;
  if (phase === 'draft_ready') {
    if (own(workbench, 'previewParts') != null) return null;
    parts = [copyText(own(workbench, 'draft'))];
  } else if (phase === 'preview_ready') {
    if (own(workbench, 'draft') != null) return null;
    const plan = own(workbench, 'previewParts');
    if (!Array.isArray(plan) || !plan.length || plan.length > MAX_PARTS) return null;
    parts = Array.from({ length: plan.length }, (_, i) => copyText(own(own(plan, String(i)), 'text')));
  } else return null;
  if (parts.some(x => x === null)) return null;
  const text = parts.join('\n');
  if (text.length > MAX_LENGTH) return null;
  const approvalId = createHash('sha256').update(JSON.stringify(['clipboard_handoff_v1', scopeToken, groupId, phase, parts])).digest('hex');
  return Object.freeze({ approvalId, groupId, partCount: parts.length, text });
}

/** Copy only the exact still-current preview; never take draft bytes or a target from IPC input. */
export function copyDraftHandoff({ clipboard, workbench, scopeToken, approvalId, confirm } = {}) {
  if (confirm !== true) fail('DELIVERY_CONFIRM_REQUIRED');
  const draft = previewDraftHandoff(workbench, scopeToken);
  if (!draft) fail('DELIVERY_NOT_READY');
  if (typeof approvalId !== 'string' || !DIGEST.test(approvalId) ||
      !timingSafeEqual(Buffer.from(approvalId, 'hex'), Buffer.from(draft.approvalId, 'hex'))) fail('DELIVERY_PREVIEW_CHANGED');
  if (typeof clipboard?.writeText !== 'function') fail('DELIVERY_CLIPBOARD_UNAVAILABLE');
  try { clipboard.writeText(draft.text); } catch { fail('DELIVERY_CLIPBOARD_FAILED'); }
  // This means only that the trusted Electron clipboard write did not throw.
  // Do not read the clipboard, perform a keystroke, dispatch IPC to QQ, or infer delivery.
  return Object.freeze({ copied: true, sent: false, nativeSend: false, groupId: draft.groupId,
    partCount: draft.partCount, charCount: draft.text.length });
}
