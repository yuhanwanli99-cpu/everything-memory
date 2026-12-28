import { randomBytes } from 'node:crypto';
import { isQQUID } from './account-config.js';
import { DEFAULT_TEST_GROUP, isGroupId } from './profile-controls.js';
import { classifyWake, DEFAULT_V2_TOOLING } from './v2-tooling.js';
import { selectWorkbenchVoice, workbenchVoiceTranscript } from './workbench-media.js';
import { createManualSendProof } from './manual-send-verifier.js';

export const TEST_GROUP = DEFAULT_TEST_GROUP;
const receiveEvents = new Set(['nodeIKernelMsgListener/onRecvMsg', 'nodeIKernelMsgListener/onRecvActiveMsg']);
const selfEcho = 'nodeIKernelMsgListener/onAddSendMsg';
const pttUpdate = 'nodeIKernelMsgListener/onActiveMsgInfoUpdate';
const own = (o, k) => o && typeof o === 'object' ? Object.getOwnPropertyDescriptor(o, k)?.value : undefined;
const issue = code => { throw Object.assign(new Error(code), { code }); };
const navigation = ['destroyed', 'did-start-navigation', 'did-navigate-in-page'];
const RECEIVE_MS = 120000, REVIEW_MS = 90000, LIVE_MS = 600000, QUEUE_MAX = 8, QUEUE_AGE = 180000;

export function nativeMessage(record, clock, earliest, groupId, mentionUid = null, delivery = false, acceptPictures = false, textLimit = 560) {
  const senderUid = own(record, 'senderUid'), id = own(record, 'msgId'), chatType = own(record, 'chatType');
  if (!isQQUID(senderUid) || !['number', 'string'].includes(typeof chatType) || String(chatType) !== '2' ||
      !['string', 'number', 'bigint'].includes(typeof id) || typeof id === 'number' && !Number.isSafeInteger(id) ||
      !/^\d{1,22}$/.test(String(id))) return null;
  const peers = ['peerUid', 'peerUin'].map(k => own(record, k)).filter(v => v !== undefined && v !== null && v !== '');
  if (!peers.length || peers.some(p => p !== groupId && p !== Number(groupId))) return null;
  const rawTime = own(record, 'msgTime');
  if (!(typeof rawTime === 'number' || typeof rawTime === 'string' && /^\d{1,16}$/.test(rawTime))) return null;
  const n = Number(rawTime), time = n < 1e12 ? n * 1000 : n;
  if (!Number.isSafeInteger(time) || time < Math.floor(earliest / 1000) * 1000 || time > clock + 3000) return null;
  const parts = own(record, 'elements');
  const maxText = delivery ? 5000 : textLimit;
  if (!Array.isArray(parts) || parts.length < 1 || parts.length > (delivery ? 8 : mentionUid ? 6 : 1)) return null;
  let plain = '', realMention = false, pictures;
  for (let index = 0; index < parts.length; index++) {
    const one = own(parts, String(index));
    if (acceptPictures && !delivery && own(one, 'elementType') === 2) {
      const picture = own(one, 'picElement');
      if (!picture || typeof picture !== 'object' || Array.isArray(picture) ||
          ['textElement','pttElement','replyElement','arkElement','fileElement','faceElement','videoElement','marketFaceElement','flashPicElement']
            .some(k => own(one,k) != null) || own(picture,'isFlashPic') || own(picture,'isFlash') || own(picture,'isBurnAfterReading')) return null;
      (pictures ??= []).push(picture); continue;
    }
    if (own(one, 'elementType') !== 1 ||
        ['picElement', 'pttElement', 'replyElement', 'arkElement', 'fileElement', 'faceElement', 'videoElement', 'marketFaceElement']
          .some(k => own(one, k) != null)) return null;
    const t = own(one, 'textElement'), hint = own(t, 'atType'), content = own(t, 'content');
    if (typeof content !== 'string' || content.length > maxText) return null;
    if (hint === undefined || hint === 0) { plain += content; if (plain.length > maxText) return null; }
    else if (mentionUid && !realMention && hint === 2 && own(t, 'atNtUid') === mentionUid) realMention = true;
    else return null;
  }
  return { senderUid, id: String(id), text: delivery ? plain : plain.trim(), realMention, timestampMs: time, ...(pictures ? {pictures} : {}) };
}

// Explicitly armed, temporary observation. The only send() in the wrapper is
// forward-to-the-original for existing QQ calls; this module generates no QQ traffic.
export function createReception({ getWindows = () => [], notify = () => {}, onManualEcho = () => {}, now = Date.now } = {}) {
  let active = null;
  const idle = Object.freeze({ phase: 'idle' });
  const emit = s => { try { notify(s.owner); } catch { /* no UI side effects */ } };
  function detach(s, keep = null) {
    for (const [wc, undo] of s.detach) {
      if (wc === keep) continue;
      undo(); s.detach.delete(wc);
    }
  }
  function stop() {
    const s = active;
    active = null;
    if (!s) return;
    s.groupSummary?.close();
    clearTimeout(s.timer);
    clearTimeout(s.voice?.timer);
    clearTimeout(s.proofTimer);
    s.proof?.cancel();
    detach(s);
    for (const e of navigation) s.owner.removeListener?.(e, s.onClose);
    for (const e of navigation) s.calibrated?.removeListener?.(e, s.onClose);
    s.waitingFollowup?.cancel();
    s.cancelDraft?.();
    s.input = null;
    s.result = null;
    s.image = s.voice = s.transcript = null;
    s.queue?.splice(0);
    s.seen?.clear();
    emit(s);
  }
  function isCurrent(s) {
    if (s !== active) return false;
    if (now() >= s.until || s.owner.isDestroyed?.() || s.calibrated?.isDestroyed?.()) {
      stop();
      return false;
    }
    return true;
  }
  function renew(s, ms) {
    clearTimeout(s.timer);
    s.until = now() + ms;
    s.timer = setTimeout(() => { if (active === s) stop(); }, ms);
    s.timer.unref?.();
  }
  function readyForReview(s, input) {
    s.input = input;
    s.reviewId = randomBytes(16).toString('hex');
    s.phase = ['no_match', 'sleeping'].includes(input.wakeReason) ? 'wake_skipped' : 'captured';
    emit(s);
  }
  function liveFrame(s, records) {
    for (let i = 0; i < Math.min(30, records.length); i++) {
      const m = nativeMessage(own(records, i), now(), s.calibratedAt, s.groupId, s.bound.uid);
      if (!m || m.senderUid === s.bound.uid || s.seen.has(m.id) || m.text.length > 500 ||
          /^龙魂(?:校准|测试|续句)-[a-f0-9]{12}(?:\s|$)/i.test(m.text)) continue;
      const text = m.text || (m.realMention ? '（发言者只 @ 了我）' : '');
      if (!text) continue;
      const normal = classifyWake(s.tooling, { realMention: m.realMention, simulatedCall: false, text });
      const why = s.tooling.tools.setWakeConfig && s.bound.wake ? s.bound.wake.evaluate(s.groupId, m.senderUid, normal, text) : normal;
      if (why !== 'mention' && !(s.includeKeywords && ['keyword', 'next_wake_keyword'].includes(why))) continue;
      if (s.seen.size >= 1024) { s.dropped++; continue; }
      s.seen.add(m.id);
      const approvedInput = Object.freeze({ senderUid: m.senderUid, groupId: s.groupId, eventId: m.id,
        text, directed: why === 'mention', wakeReason: why, capturedAt: now() });
      if (s.phase === 'waiting' && !s.input) { readyForReview(s, approvedInput); continue; }
      if (s.queue.length >= QUEUE_MAX) { s.dropped++; continue; }
      s.queue.push(approvedInput);
      emit(s);
    }
  }
  function onFrame(s, wc, channel, args) {
    if (!isCurrent(s) || channel !== 'RM_IPCFROM_MAIN' + wc.id && channel !== 'IPC_DOWN_' + wc.id) return;
    const packet = args[1], frame = Array.isArray(packet) ? own(packet, 0) : packet, command = own(frame, 'cmdName');
    const payload = own(frame, 'payload');
    if (s.phase === 'calibrating' && command === selfEcho) {
      const m = nativeMessage(own(payload, 'msgRecord'), now(), s.started, s.groupId);
      if (m?.senderUid !== s.bound.uid || m.text !== s.calibration) return;
      if (s.groupSummary && !s.groupSummary.calibrate(wc, now())) return;
      s.calibrated = wc;
      wc.once?.('destroyed', s.onClose);
      if (s.groupSummary) for (const e of navigation.slice(1)) wc.once?.(e, s.onClose);
      s.calibratedAt = now();
      s.phase = 'waiting';
      if (s.live) {
        detach(s, wc);
        if (s.summaryOnly) { clearTimeout(s.timer); s.until = Number.MAX_SAFE_INTEGER; }
        else renew(s, LIVE_MS);
      }
      emit(s);
      return;
    }
    // Only fresh incoming records from the exact calibrated chat window.
    // No history loads, drafts, outgoing echoes or synthetic follow-ups.
    if (s.groupSummary && wc === s.calibrated) {
      const frames = Array.isArray(packet) ? packet : [packet];
      let room = 30;
      for (let i = 0; i < Math.min(frames.length, 16) && room; i++) {
        const f = own(frames, i);
        if (!receiveEvents.has(own(f, 'cmdName'))) continue;
        const records = own(own(f, 'payload'), 'msgList');
        if (!Array.isArray(records)) continue;
        for (let j = 0; j < records.length && room; j++, room--) s.groupSummary.receive(own(records, j));
      }
      if (s.summaryOnly) return;
    }
    if (s.proof?.status().status === 'awaiting' && wc === s.calibrated && command === selfEcho) {
      const m = nativeMessage(own(payload, 'msgRecord'), now(), s.calibratedAt, s.groupId, null, true);
      if (m && s.proof.observe({ senderUid: m.senderUid, groupId: s.groupId, text: m.text, eventId: m.id, timestampMs: m.timestampMs })) {
        clearTimeout(s.proofTimer);
        if (!s.live) detach(s);
        try { onManualEcho(s.bound.uid); } catch { /* passive receipt */ }
        emit(s);
      }
      return;
    }
    if (s.phase === 'captured' && s.voice && wc === s.calibrated) {
      const voice = s.voice;
      if (voice.stage === 'waiting_audio' && receiveEvents.has(command)) {
        const list = own(payload, 'msgList');
        if (!Array.isArray(list)) return;
        for (let i = 0; i < Math.min(30, list.length); i++) {
          const id = selectWorkbenchVoice(own(list, i), { groupId: s.groupId, senderUid: s.input.senderUid,
            startedAt: voice.started, now: now() });
          if (id && id !== s.input.eventId) { voice.id = id; voice.stage = 'waiting_transcript'; emit(s); return; }
        }
      } else if (voice.stage === 'waiting_transcript' && command === pttUpdate) {
        const text = workbenchVoiceTranscript(payload, { groupId: s.groupId, senderUid: s.input.senderUid, id: voice.id });
        if (text) {
          clearTimeout(voice.timer);
          s.transcript = text;
          s.voice = null;
          s.voiceStatus = 'ready';
          s.reviewId = randomBytes(16).toString('hex');
          if (!s.live) detach(s);
          emit(s);
        }
      }
      return;
    }
    if (s.live && !s.waitingFollowup && s.calibrated === wc && receiveEvents.has(command)) {
      const records = own(payload, 'msgList');
      if (Array.isArray(records)) liveFrame(s, records);
      return;
    }
    if (s.phase !== 'waiting' && !(s.phase === 'drafting' && s.waitingFollowup) || s.calibrated !== wc || !receiveEvents.has(command)) return;
    const records = own(payload, 'msgList');
    if (!Array.isArray(records)) return;
    // Peek at most 30 candidate records. Unrelated payloads are not retained.
    for (let i = 0; i < Math.min(30, records.length); i++) {
      if (s.waitingFollowup) {
        const wait = s.waitingFollowup;
        const m = nativeMessage(own(records, i), now(), wait.started, s.groupId);
        if (!m || m.senderUid !== s.input.senderUid || m.id === s.input.eventId || !m.text.startsWith(s.followupCue + ' ')) continue;
        const text = m.text.slice(s.followupCue.length + 1).trim();
        if (!text || text.length > 500) continue;
        wait.complete({ status: 'message_arrived', text });
        return;
      }
      const m = nativeMessage(own(records, i), now(), s.calibratedAt, s.groupId, s.bound.uid);
      if (!m || m.senderUid === s.bound.uid || !m.text.startsWith(s.prefix + ' ')) continue;
      const raw = m.text.slice(s.prefix.length + 1).trim();
      if (!raw || raw.length > 500) continue;
      const simulatedCall = raw === '呼叫' || raw.startsWith('呼叫 ');
      const text = simulatedCall ? raw.slice(2).trim() || '（用户只呼叫了我）' : raw;
      const initialWake = classifyWake(s.tooling, { realMention: m.realMention, simulatedCall, text });
      const wakeReason = s.tooling.tools.setWakeConfig && s.bound.wake ? s.bound.wake.evaluate(s.groupId, m.senderUid, initialWake, text) : initialWake;
      const directed = ['mention', 'simulated'].includes(wakeReason);
      detach(s);
      renew(s, REVIEW_MS);
      readyForReview(s, Object.freeze({ senderUid: m.senderUid, eventId: m.id, text, directed, wakeReason, groupId: s.groupId }));
      return;
    }
  }
  function watch(window) {
    const s = active, wc = window?.webContents;
    if (!s || !(s.phase === 'calibrating' || wc === s.calibrated && (s.phase === 'waiting' || s.live ||
        s.proof?.status().status === 'awaiting' || s.phase === 'drafting' && s.waitingFollowup || s.phase === 'captured' && s.voice)) || !wc || wc.isDestroyed?.() ||
        !Number.isSafeInteger(wc.id) || typeof wc.send !== 'function' || s.detach.has(wc) || s.detach.size >= 32) return;
    const original = wc.send;
    let observe = true;
    function tapped(channel, ...args) {
      if (observe) {
        try { onFrame(s, wc, channel, args); } catch { /* never alter QQ's send() */ }
      }
      return Reflect.apply(original, this, [channel, ...args]);
    }
    try {
      wc.send = tapped;
      if (wc.send !== tapped) return;
    } catch { return; }
    s.detach.set(wc, () => {
      observe = false;
      try { if (wc.send === tapped) wc.send = original; } catch { /* window may be closed */ }
    });
  }
  function waitForFollowup(s, ms, signal) {
    if (!isCurrent(s) || s.phase !== 'drafting' || s.waitingFollowup || !s.tooling.tools.waitMessages || signal.aborted ||
        !Number.isInteger(ms) || ms < 1000 || ms > s.tooling.maxWaitSeconds * 1000) issue('PI_TOOL_NOT_ALLOWED');
    return new Promise((resolve, reject) => {
      let timer;
      const done = (error, result) => {
        if (s.waitingFollowup !== lease) return;
        s.waitingFollowup = null;
        clearTimeout(timer);
        signal.removeEventListener('abort', lease.cancel);
        if (!s.live) detach(s);
        if (active === s) emit(s);
        if (error) reject(Object.assign(new Error(error), { code: error }));
        else resolve(result);
      };
      const lease = { started: now(), complete: result => done(null, result), cancel: () => done('AGENT_CANCELLED') };
      s.waitingFollowup = lease;
      signal.addEventListener('abort', lease.cancel, { once: true });
      timer = setTimeout(() => lease.complete({ status: 'timeout' }), ms);
      watch({ webContents: s.calibrated });
      if (!s.detach.size) done('RECEPTION_NO_QQ_WINDOW');
      else emit(s);
    });
  }
  function review(owner, bound, reviewId) {
    const s = active;
    if (!s || s.owner !== owner || s.bound !== bound || !isCurrent(s) || s.phase !== 'captured' || !s.input) issue('RECEPTION_NOT_READY');
    if (typeof reviewId !== 'string' || reviewId !== s.reviewId) issue('RECEPTION_REVIEW_CHANGED');
    return s;
  }
  return Object.freeze({
    watch, stop,
    invalidateReview() { if (['captured', 'drafting'].includes(active?.phase)) stop(); },
    get running() { return !!active && isCurrent(active); },
    get drafting() { return active?.phase === 'drafting'; },
    snapshot(owner, bound) {
      const s = active;
      if (!s || s.owner !== owner || s.bound !== bound || !isCurrent(s)) return idle;
      return { phase: s.phase, groupId: s.groupId, until: s.until, ...(s.phase === 'calibrating' ? { calibration: s.calibration } : {}),
        ...(s.phase === 'waiting' && !s.live ? { prefix: s.prefix } : {}),
        ...(s.groupSummary ? { groupSummary: s.groupSummary.snapshot() } : {}),
        ...(s.live ? { reviewMode: 'live', queueCount: s.queue.length, droppedCount: s.dropped, includeKeywords: s.includeKeywords,
          ...(['captured', 'draft_ready', 'preview_ready', 'draft_failed', 'ignored'].includes(s.phase) ? { queueHead: s.reviewId } : {}) } : {}),
        ...(s.proof ? { manualProof: s.proof.status() } : {}),
        ...(s.phase === 'captured' ? { reviewId: s.reviewId } : {}),
        ...(s.phase === 'captured' && s.image ? { image: s.image } : {}),
        ...(s.phase === 'captured' && s.voice ? { voiceStatus: s.voice.stage } : s.voiceStatus ? { voiceStatus: s.voiceStatus } : {}),
        ...(s.phase === 'captured' && s.transcript ? { transcript: s.transcript } : {}),
        ...(s.tooling.tools.waitMessages && ['captured', 'drafting'].includes(s.phase) ? { followupCue: s.followupCue } : {}),
        ...(s.waitingFollowup ? { awaitingFollowup: true } : {}),
        ...(s.input ? { senderLabel: 'UID …' + s.input.senderUid.slice(-6), text: s.input.text, directed: s.input.directed,
          wakeReason: s.input.wakeReason } : {}),
        ...(s.preview ? { previewParts: s.preview } : {}), ...(s.toolActivity ? { toolActivity: s.toolActivity } : {}),
        ...(s.toolTrail ? { toolTrail: s.toolTrail } : {}),
        ...(s.feedback ? { feedback: s.feedback } : {}),
        ...(s.memoryReport ? { memoryReport: s.memoryReport } : {}),
        ...(s.result ? { draft: s.result } : {}) };
    },
    start(owner, bound, groupId, tooling = DEFAULT_V2_TOOLING, { live = false, includeKeywords = false, groupSummary, summaryOnly = false } = {}) {
      if (active && isCurrent(active)) issue('RECEPTION_ALREADY_RUNNING');
      if (!owner || !isQQUID(bound?.uid)) issue('CONNECTION_ACCOUNT_NOT_READY');
      if (!isGroupId(groupId)) issue('ACCESS_GROUP_DENIED');
      const token = randomBytes(6).toString('hex');
      if ((groupSummary && !live) || (summaryOnly && !groupSummary)) issue('V2_TOOLING_INVALID');
      const s = { owner, bound, groupId, tooling, live, includeKeywords, groupSummary, summaryOnly, queue: [], seen: new Set(), dropped: 0,
        started: now(), phase: 'calibrating', calibration: '龙魂校准-' + token,
        prefix: '龙魂测试-' + token, followupCue: '龙魂续句-' + token, detach: new Map(), onClose: () => { if (active === s) stop(); } };
      active = s;
      renew(s, RECEIVE_MS);
      try {
        for (const e of navigation) owner.once?.(e, s.onClose);
        for (const window of getWindows()) watch(window);
        if (!s.detach.size) issue('RECEPTION_NO_QQ_WINDOW');
      } catch (error) {
        stop();
        throw error;
      }
      emit(s);
    },
    stopFor(owner, bound) {
      if (active?.owner === owner && active.bound === bound) stop();
    },
    nextFor(owner, bound, head) {
      const s = active;
      if (!s || s.owner !== owner || s.bound !== bound || !isCurrent(s) || !s.live || s.voice ||
          !['captured', 'draft_ready', 'preview_ready', 'draft_failed', 'ignored'].includes(s.phase)) issue('RECEPTION_NOT_READY');
      if (typeof head !== 'string' || head !== s.reviewId) issue('RECEPTION_REVIEW_CHANGED');
      clearTimeout(s.proofTimer); s.proof?.cancel(); s.proof = null;
      s.input = s.result = s.preview = s.toolActivity = s.toolTrail = s.feedback = s.memoryReport = s.image = s.voiceStatus = s.transcript = s.reviewId = null;
      while (s.queue.length) {
        const next = s.queue.shift();
        if (now() - next.capturedAt > QUEUE_AGE) { s.dropped++; continue; }
        readyForReview(s, next);
        return;
      }
      s.phase = 'waiting';
      emit(s);
    },
    authorizedDraft(owner, bound) {
      const s = active;
      if (!s || s.owner !== owner || s.bound !== bound || !isCurrent(s) || !['draft_ready', 'preview_ready'].includes(s.phase)) return null;
      return { workbench: { phase: s.phase, draft: s.result, previewParts: s.preview, groupId: s.groupId }, scopeToken: s.reviewId };
    },
    manualProofWaiting(owner, bound) {
      const s = active;
      return !!(s && s.owner === owner && s.bound === bound && isCurrent(s) && s.proof?.status().status === 'awaiting');
    },
    armManualProof(owner, bound, text) {
      const s = active;
      if (!s || s.owner !== owner || s.bound !== bound || !isCurrent(s) || !s.calibrated ||
          !['draft_ready', 'preview_ready'].includes(s.phase) || s.proof?.status().status === 'awaiting') return false;
      const timeoutMs = Math.max(1, Math.min(45000, s.until - now()));
      const proof = createManualSendProof({ robotUid: bound.uid, groupId: s.groupId, text, startedAt: now(), timeoutMs, now });
      s.proof = proof;
      watch({ webContents: s.calibrated });
      if (!s.detach.has(s.calibrated)) { proof.cancel(); return false; }
      clearTimeout(s.proofTimer);
      s.proofTimer = setTimeout(() => {
        if (s !== active || s.proof !== proof) return;
        if (!s.live) detach(s);
        emit(s);
      }, timeoutMs + 5);
      s.proofTimer.unref?.();
      return true;
    },
    setImage(owner, bound, reviewId, getImage) {
      const s = review(owner, bound, reviewId);
      if (!s.tooling.tools.getImages || s.voice) issue('PI_TOOL_NOT_ALLOWED');
      s.image = getImage();
      s.reviewId = randomBytes(16).toString('hex');
      emit(s);
    },
    startVoice(owner, bound, reviewId) {
      const s = review(owner, bound, reviewId);
      if (!s.tooling.tools.getVoiceText || s.voice || s.transcript) issue('PI_TOOL_NOT_ALLOWED');
      const voice = { stage: 'waiting_audio', started: now() };
      s.voice = voice;
      s.voiceStatus = null;
      s.reviewId = randomBytes(16).toString('hex');
      voice.timer = setTimeout(() => {
        if (s !== active || s.voice !== voice) return;
        s.voice = null;
        s.voiceStatus = 'timeout';
        if (!s.live) detach(s);
        emit(s);
      }, Math.min(45000, Math.max(1, s.until - now())));
      voice.timer.unref?.();
      watch({ webContents: s.calibrated });
      if (!s.detach.size) { clearTimeout(voice.timer); s.voice = null; issue('RECEPTION_NO_QQ_WINDOW'); }
      emit(s);
    },
    async draft(owner, bound, reviewId, createJob) {
      const s = review(owner, bound, reviewId);
      if (s.voice) issue('VOICE_OBSERVATION_ACTIVE');
      // Build configuration before consuming consent; a missing config can be fixed
      // while still local. Once model execution starts, a result or failure consumes it.
      const job = createJob(s.input, Object.freeze({ config: s.tooling, image: s.image, transcript: s.transcript, groupSummary: s.groupSummary,
        wait: (ms, signal) => waitForFollowup(s, ms, signal),
        isAuthorized: () => s.phase === 'drafting' && isCurrent(s) }));
      s.phase = 'drafting';
      s.cancelDraft = job.cancel;
      if (!s.live) renew(s, REVIEW_MS);
      emit(s);
      try {
        const result = await job.run();
        if (!isCurrent(s)) issue('AGENT_CANCELLED');
        if (result?.action !== 'ignore' && !(result?.action === 'reply' && typeof result.text === 'string' && result.text) &&
            !(result?.action === 'preview' && Array.isArray(result.parts) && result.parts.length)) {
          issue('V2_DECISION_INVALID');
        }
        s.phase = result.action === 'ignore' ? 'ignored' : result.action === 'preview' ? 'preview_ready' : 'draft_ready';
        s.result = result.action === 'reply' ? result.text : null;
        s.preview = result.action === 'preview' ? result.parts : null;
        s.toolActivity = result.activity ?? null;
        s.toolTrail = result.trail ?? null;
        s.feedback = result.feedback ?? null;
        s.memoryReport = result.memoryReport ?? null;
      } catch (error) {
        if (isCurrent(s)) s.phase = 'draft_failed';
        throw error;
      } finally {
        s.cancelDraft = null;
        s.image = s.transcript = null;
        job.cancel();
        if (isCurrent(s)) { if (!s.live) renew(s, REVIEW_MS); emit(s); }
      }
    }
  });
}
