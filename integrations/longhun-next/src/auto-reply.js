import { randomBytes, randomUUID } from 'node:crypto';
import { nativeMessage, TEST_GROUP } from './qq-reception.js';
import {createStickerSession} from './stickers.js';
import { createNativeVoice } from './auto-voice.js';
import { autoCallbackCode, matchesAutoSubmission, parseAutoCalibration, validAutoText } from './auto-wire.js';
import { scrubMemory } from './memory-policy.js';
import { isPublicModelError } from './openai-text-transport.js';
import { AUTO_DEFAULTS, createAutoInbox, createRunMetrics } from './auto-runtime.js';
import { createPictureInbox, isPictureError } from './auto-images.js';
import { isWebReplyError } from './web-reply.js';

const READY = 'longhun-next:auto-ready', CLAIM = 'longhun-next:claimAutoText';
const CALIBRATE_MS = 120000, CLAIM_MS = 3000, RECEIPT_MS = 15000;
const ECHO_SKEW_MS = 2000, FRAME_LIMIT = 16, RECORD_LIMIT = 30;
const incoming = new Set(['nodeIKernelMsgListener/onRecvMsg', 'nodeIKernelMsgListener/onRecvActiveMsg']);
const echo = 'nodeIKernelMsgListener/onAddSendMsg';
// Electron has both positional and details-object navigation events. Subframes never own a grant.
function observeWindow(wc, close, navigate) {
  const started = (e, url, _inPlace, main) => {
    if ((url?.isMainFrame ?? e?.isMainFrame ?? main) !== false) navigate(false);
  };
  const landed = (e, url, main) => {
    if ((url?.isMainFrame ?? e?.isMainFrame ?? main) !== false) navigate(true);
  };
  const handlers = [['destroyed', close], ['render-process-gone', close], ['did-start-navigation', started],
    ['did-navigate', landed], ['did-navigate-in-page', landed]];
  const undo = () => { for (const [name, fn] of handlers) safe(() => wc.removeListener(name, fn)); };
  try { for (const [name, fn] of handlers) wc.on(name, fn); } catch (error) { undo(); throw error; }
  return undo;
}
const issue = code => { throw Object.assign(new Error(code), { code }); };
const own = (v, k) => v && typeof v === 'object' ? Object.getOwnPropertyDescriptor(v, k)?.value : undefined;
const token = /龙魂(?:校准|测试|续句)-[a-f0-9]{12}/i;
const summary = s => ({ sent: s.sent, skipped: s.skipped, lastCode: s.lastCode,
  ...(s.inbox ? s.inbox.stats() : {}),
  ...(s.pictures ? { pictures: s.pictures.stats() } : {}),
  ...(s.voice ? { voice:s.voice.stats() } : {}),
  ...(s.ordinary ? { ordinary: { ...s.ordinary } } : {}),
  ...(s.detailCode ? { detailCode: s.detailCode } : {}) });
const safe = fn => { try { return fn(); } catch { return undefined; } };

export function validAutoReply(text) {
  return validAutoText(text) && scrubMemory(text) === text && !/已隐藏连接密钥|\bu_[A-Za-z0-9_-]{4,100}\b|https?:\/\/|@全体成员/i.test(text);
}

// Continuous operation is scoped to this login and is never persisted. No QQ target or native job is accepted from the settings page or the Agent.
// A session owns exactly one settings window, one login generation and, after calibration, one QQ chat window.
export function createAutoReply({ getWindows = () => [], allowChat, qqMediaRoot, nativeImage, voiceProfiles, stickerStore, qqVersion, notify = () => {}, record = () => {}, now = Date.now }) {
  let current = null;
  const summaries = new WeakMap(), recent = new WeakMap();
  const emit = s => safe(() => notify(s.owner));
  const log = (s, action, status, code) => safe(() => record(s.bound.uid, action, status, code));
  function detach(s, keep) {
    for (const [wc, undo] of s.windows) if (wc !== keep) { undo(); s.windows.delete(wc); }
  }
  function stop(reason = 'cancelled') {
    const s = current;
    if (!s) return;
    current = null;
    s.groupSummary?.close();
    s.voice?.close();s.stickers?.close();
    s.pictures?.close();
    clearTimeout(s.queueTimer);
    if (s.inbox) s.skipped += s.inbox.clear();
    if (s.pending?.claimed && reason !== 'callback_failed') reason = 'unconfirmed';
    if (s.pending) {
      const p = s.pending;
      p.unwatchWire?.();
      if (reason === 'unconfirmed') {
        const detail = !p.claimed ? 'NO_CLAIM' : p.wireConflict ? 'WIRE_MISMATCH' : !p.ack ? 'NO_CALLBACK'
          : p.candidate && !p.wire ? 'LIST_ONLY' : p.notes.has('id_mismatch') ? 'ID_MISMATCH'
          : p.notes.has('text_mismatch') ? 'TEXT_MISMATCH' : p.notes.has('time_mismatch') ? 'TIME_MISMATCH'
          : p.notes.has('shape_mismatch') ? 'SHAPE_MISMATCH' : !p.wire ? 'NO_WIRE' : 'NO_ECHO';
        s.detailCode = 'AUTO_SEND_' + detail;
        log(s, 'autoDeliveryCheck', 'failed', s.detailCode);
      }
    }
    if (s.lastCode === 'cooldown') s.detailCode = undefined;
    s.lastCode = reason;
    clearTimeout(s.calibrationTimer); clearTimeout(s.receiptTimer);
    clearEarly(s);
    if (s.handler) safe(() => s.route.ipc.removeHandler(CLAIM));
    if (s.pending) safe(() => s.route.send('longhun-next:auto-cancel', s.pending.nonce));
    detach(s);
    s.unwatchOwner?.();
    if (s.browser) safe(() => s.browser.removeListener('closed', s.close));
    safe(() => s.job?.cancel());
    s.pending = s.job = s.calibration = null;
    summaries.set(s.bound, summary(s));
    log(s, 'autoStopped', ['stopped', 'cancelled','voice_passed'].includes(reason) ? 'ok' : 'failed', reason);
    emit(s);
  }
  function expireCalibration(s) {
    if (s !== current || s.phase !== 'calibrating') return;
    const c = s.calibration;
    const missing = !c ? 'request' : c.ack ? 'echo' : c.echo ? 'callback' : 'both';
    s.detailCode = 'AUTO_CAL_NO_' + missing.toUpperCase();
    log(s, 'autoCalibration', 'failed', 'timeout_waiting_' + missing);
    stop('calibration_failed');
  }
  function live(s) {
    if (!s || current !== s) return false;
    if (s.phase === 'calibrating' && now() >= s.calStart + CALIBRATE_MS) { expireCalibration(s); return false; }
    if (s.pending && now() >= (s.pending.claimed ? s.pending.deadline : s.pending.expiresAt)) { stop('unconfirmed'); return false; }
    if (s.owner.isDestroyed?.() || s.route?.isDestroyed?.()) { stop(); return false; }
    return true;
  }
  // Account/config I/O is deliberately kept off the hot path for unrelated QQ events.
  function authorized(s) {
    if (!live(s)) return false;
    if (safe(() => s.authorize() && (!s.route || allowChat({ sender: s.route, senderFrame: s.route.mainFrame }))) !== true) {
      stop(); return false;
    }
    return true;
  }
  function deliveryNote(s, p, code) {
    if (p.notes.has(code)) return;
    p.notes.add(code);
    log(s, 'autoDeliveryCheck', 'observed', code);
  }
  function markEcho(s, p, code) {
    if (s !== current || s.pending !== p || p.echo) return;
    p.echo = true;
    log(s, 'autoEcho', 'observed', code);
    if (p.ack) receipt(s);
  }
  function watchClaimedRequest(s, p) {
    const wc = s.route, ipc = wc.ipc, channel = 'RM_IPCFROM_RENDERER' + wc.id;
    const observed = (event, ...args) => {
      if (s !== current || s.pending !== p || p.wire || !p.claimed || event?.sender !== wc ||
          own(args[0], 'callbackId') !== p.callbackId || !safe(() => allowChat(event)) || !live(s)) return;
      p.unwatchWire();
      if (!safe(() => matchesAutoSubmission(wc.id, channel, args, p))) {
        p.wireConflict = true;
        stop('unconfirmed'); return;
      }
      p.wire = true;
      deliveryNote(s, p, 'wire_matched');
      if (p.candidate) markEcho(s, p, p.candidate);
    };
    const message = (event, name, ...args) => { if (name === channel) observed(event, ...args); };
    p.unwatchWire = () => {
      safe(() => ipc.removeListener(channel, observed));
      safe(() => wc.removeListener('ipc-message', message));
    };
    // Only the calibrated window, only between the one-time claim and the first matching request or stop.
    try { ipc.on(channel, observed); wc.on('ipc-message', message); }
    catch { p.unwatchWire(); return false; }
    return true;
  }
  function armDeliveryDeadline(s, p) {
    clearTimeout(s.receiptTimer);
    const deadline = p.claimed ? p.deadline : p.expiresAt;
    s.receiptTimer = setTimeout(() => {
      if (current !== s || s.pending !== p) return;
      if (now() >= deadline) stop('unconfirmed');
      else armDeliveryDeadline(s, p);
    }, Math.max(1, deadline - now()));
    s.receiptTimer.unref?.();
  }
  function claim(s, event, input) {
    const p = s.pending;
    if (!p || p.claimed || current !== s || s.phase !== 'sending' || event?.sender !== s.route ||
        !input || typeof input !== 'object' || Array.isArray(input) || Reflect.ownKeys(input).length !== 1 ||
        own(input, 'nonce') !== p.nonce || !allowChat(event) || !authorized(s) || now() >= p.expiresAt) return null;
    // The handoff, not the eventual receipt, consumes the single-use grant. No retry under any outcome.
    if (!watchClaimedRequest(s, p)) { stop('unconfirmed'); return null; }
    p.claimed = true;
    armDeliveryDeadline(s, p);
    log(s, 'autoDispatch', 'observed', 'claimed');
    return { nonce: p.nonce, webContentsId: s.route.id, groupId: TEST_GROUP, callbackId: p.callbackId,
      msgId: p.msgId, text: p.text, expiresAt: p.expiresAt };
  }
  function calibrated(s) {
    const c = s.calibration;
    if (!c?.ack || !c.echo || !authorized(s)) return;
    try {
      if(s.options.stickers){
        s.stickers=createStickerSession({wc:s.route,uid:s.bound.uid,root:qqMediaRoot,nativeImage,now,allowChat,build:qqVersion,
          store:stickerStore,mediaScope:voiceProfiles?.load(s.bound.uid)?.template?.folderKey,config:stickerStore.readStickers(s.bound.uid),live:()=>authorized(s),testOnly:!!s.options.stickerTest,
          notify(code){log(s,'autoSticker',code.startsWith('STICKER_')?'failed':'observed',code);
            queueMicrotask(()=>{if(current===s)emit(s);});}});
      }
      if (!s.options.voiceTest && !s.options.stickerTest) {
        s.route.ipc.handle(CLAIM, (event, input) => safe(() => claim(s, event, input)) ?? null);
        s.handler = true;
      }
      if (s.options.voice) {
        s.voice=createNativeVoice({wc:s.route,uid:s.bound.uid,root:qqMediaRoot,now,allowChat,voiceProfiles,
          authorized:()=>authorized(s),testOnly:s.options.voiceTest===true,
          notify(code,failed){
            log(s,'autoVoice',failed?'failed':'observed',code);
            queueMicrotask(()=>{if(current===s)emit(s);});
          },
          finish(ok){if(current===s)stop(ok?'voice_passed':'voice_failed');},
          onText(m){
            if(current!==s || s.options.voiceTest || !s.options.ordinary || !s.voice?.stats().verified || s.seen.has(m.id))return;
            if (s.seen.size>=1024) { for(const [id,at] of s.seen) if(now()-at>=60000)s.seen.delete(id); }
            if (s.seen.size>=1024)return;
            s.seen.set(m.id,now());
            offer(s,{...m,realMention:false,voice:true});
          }
        });
      }
    } catch { stop('calibration_failed'); return; }
    // Only calibration expires. Per-message claim and receipt timers remain independent.
    clearTimeout(s.calibrationTimer);
    s.calibrationTimer = null;
    s.calibration = null;
    s.phase = 'waiting'; s.lastCode = 'ready'; s.calibratedAt = now();
    if (s.groupSummary && !s.groupSummary.calibrate(s.route, s.calibratedAt)) { stop('calibration_failed'); return; }
    log(s, 'autoCalibration', 'ok', 'callback_and_echo'); emit(s);
    if(s.stickers)queueMicrotask(()=>{if(current===s)void s.stickers.action('sync').catch(()=>{});});
  }
  function receipt(s) {
    if (!s.pending?.ack || !s.pending.echo || !authorized(s)) return;
    clearTimeout(s.receiptTimer);
    s.pending.unwatchWire?.();
    const commit = s.pending.afterReceipt, sticker=s.pending.sticker;
    if (s.pending.ordinary && !s.pending.voice) s.ordinary.sent++;
    if (s.pending.voice) log(s,'autoVoice','ok','reply_confirmed');
    s.pending = null; s.sent++;
    // Defer SQLite work until QQ's event returns. Never archive an unconfirmed dispatch.
    if (commit) queueMicrotask(() => {
      if (current !== s || !authorized(s)) return;
      try {
        const result = commit();
        s.memoryReport = { ...s.memoryReport, ...result };
        log(s, 'autoMemory', 'ok', result.pending ? 'pending' : 'archived');
      } catch {
        s.memoryReport = { ...s.memoryReport, failed: true };
        log(s, 'autoMemory', 'failed', 'storage_failed');
      }
      emit(s);
    });
    log(s, 'autoReply', 'ok', 'callback_and_echo');
    if(sticker){void sendSticker(s,sticker);return;}
    s.phase = 'waiting'; s.lastCode = 'confirmed'; emit(s); scheduleDrain(s);
  }
  async function sendSticker(s,id){
    if(!s.stickers||!authorized(s))return;
    s.phase='sending';emit(s);
    try{await s.stickers.action('send',id);if(!authorized(s))return;s.sent++;s.lastCode='confirmed';}
    catch{if(current!==s)return;s.lastCode='sticker_failed';}
    s.phase='waiting';emit(s);scheduleDrain(s);
  }
  function deliver(s, text, afterReceipt, ordinary, voice, sticker) {
    if (!authorized(s)) return;
    if (!validAutoReply(text)) {
      s.detailCode = 'AUTO_REPLY_UNSAFE';
      stop('invalid_reply'); return;
    }
    const start = now();
    const p = s.pending = { nonce: randomUUID(), callbackId: randomUUID(), text, afterReceipt, ordinary, voice, sticker,
      msgId: '7' + Array.from(randomBytes(18), byte => String(byte % 10)).join(''),
      start, expiresAt: start + CLAIM_MS, deadline: start + RECEIPT_MS,
      claimed: false, wire: false, ack: false, echo: false, notes: new Set() };
    s.phase = 'sending'; s.lastCode = 'sending';
    armDeliveryDeadline(s, p);
    emit(s);
    // Only a nonce goes on this event. The host checks the current window, login and access again at claim time.
    if (current !== s || s.pending !== p) return;
    try { s.route.send(READY, p.nonce); } catch { if (current === s && s.pending === p) stop('unconfirmed'); }
  }
  function abstain(s, invalid = false, voice = false) {
    if (invalid) s.skipped++; else if (!voice) s.ordinary.ignored++;
    if (voice) log(s,'autoVoice',invalid?'failed':'ok',invalid?'invalid_reply':'ignored');
    s.phase = 'waiting'; s.lastCode = invalid ? 'ordinary_invalid' : 'ordinary_ignore';
    log(s, 'autoDecision', invalid ? 'failed' : 'ok', invalid ? 'ordinary_invalid' : 'ignore');
    emit(s); scheduleDrain(s);
  }
  async function run(s, input) {
    if (s.options.voiceTest || s.options.stickerTest || !authorized(s) || s.phase !== 'drafting') return;
    let job;
    try {
      let waited = false;
      const runtime = Object.freeze({ auto: true, config: s.config, options: s.options, metrics: s.metrics, groupSummary: s.groupSummary,
        stickers:s.stickers,sourceEvent:input.picture?s.pictures?.source(input.picture,input):undefined,
        preparePictures: input.picture && s.pictures ? async () => {
          const gif=await s.stickers?.prepareGIF(input,runtime.sourceEvent,runtime.isAuthorized);
          return gif??s.pictures.prepare(input.picture,input,runtime.isAuthorized);
        } : undefined,
        async wait(ms, signal) {
          if (!runtime.isAuthorized() || waited || !s.inbox || !s.config.tools.waitMessages || ms > s.config.maxWaitSeconds * 1000) issue('PI_TOOL_NOT_ALLOWED');
          waited = true;
          const next = s.inbox.followup(input.senderUid, ms, signal);
          scheduleDrain(s);
          const result = await next;
          if (!runtime.isAuthorized() || signal.aborted) issue('AGENT_CANCELLED');
          emit(s);
          return result;
        },
        isAuthorized: () => s.phase === 'drafting' && s.job === job && authorized(s) });
      job = s.job = s.makeJob(input, runtime);
      const result = await job.run();
      if (!runtime.isAuthorized()) return;
      if (input.picture) s.pictures.result('model_returned');
      s.toolTrail = result?.trail ?? (result?.activity ? [result.activity] : []);
      if(result?.action==='sticker' && result.sticker && s.stickers){
        log(s,'autoSticker','observed','solo_decision');await sendSticker(s,result.sticker);return;
      }
      if (result?.stickerSkipped){s.skipped++;s.phase='waiting';s.lastCode='sticker_failed';emit(s);scheduleDrain(s);return;}
      if (!input.directed && result?.action === 'ignore') { abstain(s,false,input.voice); return; }
      if (!input.directed && (result?.action !== 'reply' || !validAutoReply(result.text))) { abstain(s,true,input.voice); return; }
      if (result?.action !== 'reply') { stop('invalid_reply'); return; }
      log(s, 'autoDecision', 'ok', 'reply');
      s.memoryReport = result.memoryReport ?? null;
      s.feedback = result.feedback ?? null;
      deliver(s, result.text, s.options.memory ? result.afterReceipt : undefined, !input.directed, input.voice,result.sticker);
    } catch (error) {
      if (current !== s) return;
      const code = error?.code;
      if (code === 'EVERYTHING_CHANGED') {
        s.skipped++; s.phase = 'waiting'; s.lastCode = 'shared_note_changed';
        log(s, 'autoDecision', 'failed', 'shared_note_changed');
        emit(s); scheduleDrain(s); return;
      }
      const throttled = ['V2_ACTOR_COOLDOWN', 'V2_DRAFT_BUDGET'].includes(code);
      if (input.picture && !throttled) {
        const photoRejected = ['MODEL_HTTP_400','MODEL_HTTP_413','MODEL_HTTP_415','MODEL_HTTP_422','PI_VISION_REQUEST_FAILED'].includes(code);
        const truncated = code === 'MODEL_VISION_TRUNCATED';
        const problem = isPictureError(code) || truncated ? code : photoRejected ? 'IMAGE_PROVIDER_REJECTED' : 'IMAGE_RESPONSE_FAILED';
        s.pictures.result(problem);
        if (truncated || photoRejected || isPictureError(code)) {
          s.skipped++; s.phase='waiting'; s.lastCode='image_skipped';
          log(s,'autoDecision','failed',problem); emit(s); scheduleDrain(s); return;
        }
      }
      const invalid = code === 'V2_DECISION_INVALID' || isWebReplyError(code);
      if (invalid && !input.directed) { abstain(s,true,input.voice); return; }
      const reason = throttled ? 'cooldown' : invalid ? 'invalid_reply' : 'model_failed';
      const diagnostic = isPublicModelError(code) || isWebReplyError(code) || ['PI_PROVIDER_TIMEOUT', 'PI_PROVIDER_FAILED', 'PI_PROVIDER_RESULT_INVALID', 'V2_DECISION_INVALID',
        'V2_DRAFT_BUDGET', 'V2_ACTOR_COOLDOWN', 'PI_TOOL_FAILED', 'PI_TOOL_ARGUMENTS_INVALID', 'PI_TOOL_NOT_ALLOWED'].includes(code) ? code : reason;
      log(s, 'autoDecision', 'failed', diagnostic);
      if (!throttled) { if (diagnostic !== reason) s.detailCode = diagnostic; stop(reason); return; }
      s.detailCode = diagnostic;
      s.skipped++; s.phase = 'waiting'; s.lastCode = reason; emit(s); scheduleDrain(s);
    } finally {
      if (s.job === job) { s.job = null; safe(() => job?.cancel()); }
    }
  }
  function begin(s, input) {
    s.phase = 'drafting'; s.lastCode = input.directed ? 'thinking' : 'ordinary_thinking'; s.toolTrail = [];
    s.detailCode = undefined;
    s.feedback = s.memoryReport = null;
    queueMicrotask(() => { if (current === s) { emit(s); void run(s, input); } });
  }
  function scheduleDrain(s) {
    if (!s.inbox || s !== current || s.drainScheduled) return;
    s.drainScheduled = true;
    queueMicrotask(() => {
      s.drainScheduled = false;
      if (current !== s || !live(s)) return;
      clearTimeout(s.queueTimer);
      const next = s.inbox.take(s.phase !== 'waiting');
      const stats = s.inbox.stats();
      if (stats.expired > s.notedExpired) {
        s.skipped += stats.expired - s.notedExpired; s.notedExpired = stats.expired;
        log(s, 'autoQueue', 'observed', 'expired');
      }
      if (next.input) {
        if (s.wasBacklogged) log(s, 'autoQueue', 'observed', 'resumed');
        s.wasBacklogged = stats.queued > 0;
        begin(s, next.input);
        if (stats.queued) scheduleDrain(s);
        return;
      }
      if (!next.delay) s.wasBacklogged = false;
      if (next.delay) {
        if (!s.wasBacklogged) log(s, 'autoQueue', 'observed', 'waiting');
        s.wasBacklogged = true;
        s.queueTimer = setTimeout(() => scheduleDrain(s), next.delay);
        s.queueTimer.unref?.();
      }
      emit(s);
    });
  }
  function received(s, records, count, alreadyBusy) {
    for (let i = 0; i < count && current===s; i++) {
      s.voice?.receive(own(records,i));
      s.stickers?.receive(own(records,i));s.stickers?.echo(own(records,i));
      if (s.options.voiceTest || s.options.stickerTest || current!==s) continue;
      s.groupSummary?.receive(own(records, i));
      const clock = now();
      const m = nativeMessage(own(records, i), clock, Math.max(s.calibratedAt, clock - 20000), TEST_GROUP, s.bound.uid, false, !!s.pictures);
      if (!m || m.senderUid === s.bound.uid || !/^[1-9]\d{0,21}$/.test(m.id) ||
          m.text.length > 500 || token.test(m.text) || scrubMemory(m.text) !== m.text) continue;
      m.groupId = TEST_GROUP;
      if (s.seen.has(m.id)) { if (m.pictures) s.pictures.update(m); continue; }
      const pictureOnly = m.pictures && !m.realMention && !m.text;
      if (!pictureOnly && !m.realMention && (!s.ordinary || !/[^\s\p{Cf}]/u.test(m.text) || /^[＠@]/u.test(m.text))) continue;
      // Reserve before scheduling: duplicate events, even via the other QQ listener, never run a second job.
      if (s.seen.size >= 1024) {
        for (const [id, at] of s.seen) { if (clock - at < 60000) break; s.seen.delete(id); }
        if (s.seen.size >= 1024) { stop(); return; }
      }
      s.seen.set(m.id, clock);
      const picture = m.pictures ? s.pictures.capture(m) : s.pictures?.follow(m);
      if (pictureOnly || (m.pictures && !picture)) continue;
      offer(s,m,picture,alreadyBusy);
    }
  }
  function offer(s,m,picture,alreadyBusy=false) {
    if (current!==s || s.options.voiceTest || s.options.stickerTest || (!m.realMention && !s.ordinary)) return;
    const input = Object.freeze({ senderUid: m.senderUid, eventId: m.id, groupId: TEST_GROUP,
      text: m.text || (picture ? '请看看我发的图片，简要说说里面有什么。' : '（发言者只 @ 了我）'),
      wakeReason: m.realMention ? 'mention' : 'ordinary', directed: m.realMention, ...(m.voice ? {voice:true} : {}), ...(picture ? {picture} : {}) });
    if (!input.directed && !input.voice) s.ordinary.received++;
    if (s.inbox) {
      const before = s.inbox.stats().overflow;
      s.inbox.offer(input);
      if (s.inbox.stats().overflow > before) { s.skipped++; if (!before) log(s, 'autoQueue', 'observed', 'full'); }
      scheduleDrain(s);
    } else if (alreadyBusy || s.phase !== 'waiting') s.skipped++;
    else begin(s, input);
  }
  function note(s, code) {
    if (s.calNotes.has(code)) return;
    s.calNotes.add(code);
    log(s, 'autoCalibration', 'observed', code);
  }
  function clearEarly(s, wc) {
    if (wc) { clearTimeout(s.early.get(wc)?.timer); s.early.delete(wc); return; }
    for (const entry of s.early.values()) clearTimeout(entry.timer);
    s.early.clear();
  }
  function acceptCalibrationEcho(s, evidence) {
    const proof = s.calibration;
    if (proof.msgId && proof.msgId !== evidence.id) { note(s, 'echo_id_mismatch'); return; }
    // Seconds get only their native precision. Millisecond events may never predate this run.
    const lower = Math.max(s.calStart, proof.start - ECHO_SKEW_MS);
    if (evidence.time < (evidence.seconds ? Math.floor(lower / 1000) * 1000 : lower)) {
      note(s, 'echo_time_rejected'); return;
    }
    note(s, evidence.source);
    note(s, 'same_message');
    proof.echo = true;
    if (proof.ack) calibrated(s);
    else { s.lastCode = 'waiting_callback'; emit(s); }
  }
  function calibrationRecord(s, wc, cmd, record) {
    if (s.calibration?.echo || own(record, 'senderUid') !== s.bound.uid) return;
    const clock = now();
    const m = nativeMessage(record, clock, s.calStart, TEST_GROUP, null, true);
    if (!m) {
      // Only diagnose a candidate carrying the exact fresh token, never arbitrary QQ traffic.
      const first = own(own(record, 'elements'), '0');
      if (own(own(first, 'textElement'), 'content') === s.cue) {
        const raw = own(record, 'msgTime');
        const n = typeof raw === 'number' || typeof raw === 'string' ? Number(raw) : NaN;
        const ms = n < 1e12 ? n * 1000 : n;
        note(s, Number.isSafeInteger(ms) && (ms < Math.floor(s.calStart / 1000) * 1000 || ms > clock + 3000)
          ? 'echo_time_rejected' : 'echo_shape_rejected');
      }
      return;
    }
    if (m.text !== s.cue) return;
    if (!/^[1-9]\d{0,21}$/.test(m.id)) { note(s, 'echo_id_invalid'); return; }
    const evidence = { id: m.id, at: clock, time: m.timestampMs, seconds: Number(own(record, 'msgTime')) < 1e12,
      source: cmd === echo ? 'echo_add' : cmd.endsWith('/onRecvMsg') ? 'echo_recv' : 'echo_active' };
    if (s.calibration) { acceptCalibrationEcho(s, evidence); return; }
    // A self echo can be delivered before the outgoing IPC observer. It cannot bind a route.
    // Retain only one short-lived, token-matched descriptor per trusted window, never a body.
    if (!allowChat({ sender: wc, senderFrame: wc.mainFrame })) return;
    clearEarly(s, wc);
    evidence.timer = setTimeout(() => { if (s.early.get(wc) === evidence) s.early.delete(wc); }, ECHO_SKEW_MS);
    evidence.timer.unref?.();
    s.early.set(wc, evidence);
    note(s, 'echo_before_request');
  }
  function replyRecord(s, p, cmd, record) {
    if (!p?.claimed || p.echo || s.pending !== p || own(record, 'senderUid') !== s.bound.uid) return;
    // Do not observe unrelated senders, unrelated chats or arbitrary text. All stored evidence is categorical.
    const peers = ['peerUid', 'peerUin'].map(key => own(record, key)).filter(v => v !== undefined && v !== null && v !== '');
    if (!peers.length || peers.some(v => v !== TEST_GROUP && v !== Number(TEST_GROUP)) ||
        ![2, '2'].includes(own(record, 'chatType'))) return;
    const clock = now(), lower = Math.max(s.calibratedAt, p.start - ECHO_SKEW_MS);
    const m = nativeMessage(record, clock, lower, TEST_GROUP, null, true);
    if (!m) {
      const id = own(record, 'msgId');
      if (id !== p.msgId && !(typeof id === 'bigint' && String(id) === p.msgId)) return;
      const raw = own(record, 'msgTime'), t = typeof raw === 'string' || typeof raw === 'number' ? Number(raw) : NaN;
      const ms = t < 1e12 ? t * 1000 : t;
      deliveryNote(s, p, Number.isSafeInteger(ms) && (ms < Math.floor(lower / 1000) * 1000 || ms > clock + 3000)
        ? 'time_mismatch' : 'shape_mismatch');
      return;
    }
    if (m.id !== p.msgId && m.text !== p.text) return;
    const source = cmd === echo ? 'add' : cmd.endsWith('/onRecvMsg') ? 'recv' : 'active';
    deliveryNote(s, p, 'echo_' + source);
    if (m.id !== p.msgId) { deliveryNote(s, p, 'id_mismatch'); return; }
    if (m.text !== p.text) { deliveryNote(s, p, 'text_mismatch'); return; }
    const seconds = Number(own(record, 'msgTime')) < 1e12;
    if (m.timestampMs < (seconds ? Math.floor(lower / 1000) * 1000 : lower)) {
      deliveryNote(s, p, 'time_mismatch'); return;
    }
    const skew = m.timestampMs < (seconds ? Math.floor(p.start / 1000) * 1000 : p.start);
    if (source === 'add' && !skew) { markEcho(s, p, 'same_message'); return; }
    // A list notification or a clock-skewed local echo alone is not proof. Also require the exact actual
    // outgoing request. No matching by text OR ID, no trusting the callback on its own, no resubmission.
    p.candidate = skew ? 'matched_' + source + '_skew' : 'matched_' + source;
    if (p.wire) markEcho(s, p, p.candidate);
    else deliveryNote(s, p, 'waiting_wire');
  }
  function down(s, wc, channel, args) {
    if ((s.route && wc !== s.route) || (channel !== 'RM_IPCFROM_MAIN' + wc.id && channel !== 'IPC_DOWN_' + wc.id) || !live(s)) return;
    const packet = args[1], cal = s.phase === 'calibrating', proof = cal ? s.calibration : s.pending;
    if (!cal && s.stickers?.callback(own(args[0],'callbackId'),packet)) return;
    if (!cal && s.voice?.callback(own(args[0],'callbackId'),packet)) return;
    if (proof && (cal || proof.claimed) && own(args[0], 'callbackId') === proof.callbackId) {
      const code = autoCallbackCode(packet);
      if (code !== 0) {
        log(s, cal ? 'autoCalibration' : 'autoCallback', 'failed', code === null ? 'unknown_result' : 'result_nonzero');
        stop(cal ? 'calibration_failed' : code === null ? 'unconfirmed' : 'callback_failed'); return;
      }
      if (!proof.ack) log(s, cal ? 'autoCalibration' : 'autoCallback', 'observed', 'result_zero');
      proof.ack = true;
      if (proof.echo) { if (cal) calibrated(s); else receipt(s); }
      else if (cal) { s.lastCode = 'waiting_echo'; emit(s); }
      return;
    }
    const batch = Array.isArray(packet), frames = batch ? Math.min(packet.length, FRAME_LIMIT) : 1;
    let remaining = RECORD_LIMIT;
    for (let i = 0; i < frames && remaining && current === s; i++) {
      const frame = batch ? own(packet, i) : packet, cmd = own(frame, 'cmdName'), payload = own(frame, 'payload');
      if (cmd === echo) {
        remaining--;
        const record = own(payload, 'msgRecord');
        if (cal) calibrationRecord(s, wc, cmd, record);
        else {s.stickers?.echo(record);replyRecord(s, proof, cmd, record);}
      } else if (!cal && (s.pictures || s.voice || s.stickers) && cmd === 'nodeIKernelMsgListener/onActiveMsgInfoUpdate') {
        s.voice?.update(payload);
        if ((!s.pictures && !s.stickers) || current!==s) continue;
        // Updates may complete an already-bound picture, never introduce a new chat turn.
        const list = own(payload,'msgList') ?? own(payload,'msgRecords') ?? (Array.isArray(payload) ? payload : [own(payload,'msgRecord') ?? payload]);
        if (!Array.isArray(list)) continue;
        const limit = Math.min(remaining,list.length); remaining-=limit;
        for(let j=0;j<limit;j++) {
          s.stickers?.receive(own(list,j),true);if(!s.pictures)continue;
          const clock=now(), m=nativeMessage(own(list,j),clock,Math.max(s.calibratedAt,clock-90000),TEST_GROUP,s.bound.uid,false,true);
          if (m?.pictures && s.seen.has(m.id)) s.pictures.update({...m,groupId:TEST_GROUP});
        }
      } else if (incoming.has(cmd)) {
        const records = own(payload, 'msgList');
        if (!Array.isArray(records)) continue;
        const count = Math.min(remaining, records.length);
        remaining -= count;
        if (!cal) {
          if (proof?.claimed) {
            for (let j = 0; j < count && current === s && s.pending === proof && !proof.echo; j++) {
              replyRecord(s, proof, cmd, own(records, j));
            }
          }
          if (current === s) received(s, records, count, !!proof);
        } else for (let j = 0; j < count && s.phase === 'calibrating' && current === s; j++) {
          calibrationRecord(s, wc, cmd, own(records, j));
        }
      }
      // Do not accept any other messages from a packet received before calibration completed.
      if (cal && s.phase !== 'calibrating') return;
    }
  }
  function watch(window) {
    const s = current, wc = window?.webContents;
    if (!s || s.phase !== 'calibrating' || s.route || !wc || wc === s.owner || s.windows.has(wc) || s.windows.size >= 24 ||
        !Number.isSafeInteger(wc.id) || wc.id <= 0 || typeof wc.send !== 'function' || !wc.ipc?.handle || !wc.ipc?.removeHandler ||
        !safe(() => allowChat({ sender: wc, senderFrame: wc.mainFrame }))) return;
    const original = wc.send, upChannel = 'RM_IPCFROM_RENDERER' + wc.id, ipc = wc.ipc;
    const onUp = (event, ...args) => {
      if (current !== s || s.route || event?.sender !== wc || !safe(() => allowChat(event))) return;
      const request = safe(() => parseAutoCalibration(wc.id, upChannel, args, s.cue));
      if (!request || !live(s)) return;
      const early = s.early.get(wc);
      clearEarly(s);
      s.route = wc; s.calibration = { ...request, ack: false, echo: false, start: now() };
      detach(s, wc);
      safe(() => ipc.removeListener(upChannel, onUp));
      safe(() => wc.removeListener('ipc-message', onIpcMessage));
      s.lastCode = 'waiting_proofs';
      log(s, 'autoCalibration', 'observed', 'request');
      if (early && request.msgId && early.at <= s.calibration.start && s.calibration.start - early.at < ECHO_SKEW_MS) {
        acceptCalibrationEcho(s, early);
      }
      if (!s.calibration?.echo) emit(s);
    };
    // The older QQ host also emits this on WebContents. Only inspect this window's exact native channel.
    // The first valid request removes both temporary listeners before any callback is accepted.
    const onIpcMessage = (event, channel, ...args) => { if (channel === upChannel) onUp(event, ...args); };
    let unwatch;
    const closed = () => {
      if (current !== s) return;
      if (s.route === wc) { stop(); return; }
      undo(); s.windows.delete(wc);
      if (!s.windows.size) stop('calibration_failed');
    };
    const navigated = landed => {
      clearEarly(s, wc);
      // Before a request is bound, opening the test group may switch QQ's SPA route.
      // Keep the scoped listener and require a trusted top frame again on every calibration request.
      if (s.route === wc || (landed && !safe(() => allowChat({ sender: wc, senderFrame: wc.mainFrame })))) closed();
    };
    function forward(channel, ...args) {
      if (current === s && s.windows.has(wc)) safe(() => down(s, wc, channel, args));
      return Reflect.apply(original, this, [channel, ...args]);
    }
    function undo() {
      clearEarly(s, wc);
      safe(() => ipc.removeListener(upChannel, onUp));
      safe(() => wc.removeListener('ipc-message', onIpcMessage));
      unwatch?.();
      safe(() => { if (wc.send === forward) wc.send = original; });
    }
    try {
      ipc.on(upChannel, onUp);
      wc.on('ipc-message', onIpcMessage);
      unwatch = observeWindow(wc, closed, navigated);
      wc.send = forward;
      if (wc.send !== forward) throw Error('unavailable');
      s.windows.set(wc, undo);
    } catch { undo(); }
  }
  return Object.freeze({
    watch, stop,
    get running() { return !!current && live(current); },
    get drafting() { return current?.phase === 'drafting' || current?.phase === 'sending'; },
    // Other trusted settings windows of the same login can emergency-stop, never claim or see the cue.
    stopFor(bound) { if (current?.bound === bound) stop('stopped'); },
    summaryFor(bound) { return summaries.get(bound); },
    stickerAccess(owner,bound) {
      const s=current;if(!s||s.owner!==owner||s.bound!==bound||!s.stickers||!authorized(s))issue('STICKER_SESSION');
      return s.stickers;
    },
    confirmVoice(owner,bound,proof) {
      const s=current;
      if(!s || s.owner!==owner || s.bound!==bound || !s.voice?.confirm(proof)) issue('RECEPTION_REVIEW_CHANGED');
    },
    snapshot(owner, bound) {
      const s = current;
      if (!s || s.bound !== bound || !live(s)) return null;
      const state = { reviewMode: 'auto', phase: s.phase, groupId: TEST_GROUP, auto: summary(s), options: s.options, metrics: s.metrics.snapshot(), waitingFollowup: !!s.inbox?.waiting,
        ...(s.groupSummary ? { groupSummary: s.groupSummary.snapshot() } : {}),
        ...(s.phase === 'calibrating' ? { until: s.calStart + CALIBRATE_MS } : {}) };
      if (s.owner !== owner) return { ...state, anotherWindow: true };
      return { ...state, ...(s.stickers?{stickers:s.stickers.snapshot()}:{}), ...(s.voice?.confirmation() ? {voiceProof:s.voice.confirmation()} : {}), ...(s.memoryReport ? { memoryReport: s.memoryReport } : {}), ...(s.feedback ? { feedback: s.feedback } : {}),
        ...(s.phase === 'calibrating' ? { calibration: s.cue } : {}), ...(s.toolTrail?.length ? { toolTrail: s.toolTrail } : {}) };
    },
    start({ owner, bound, config, authorize, makeJob, options = AUTO_DEFAULTS, delayFor, groupSummary }) {
      if (current && live(current)) issue('RECEPTION_ALREADY_RUNNING');
      if (!recent.has(bound)) recent.set(bound, new Map());
      const s = { owner, bound, config, authorize, makeJob, options, groupSummary, metrics: createRunMetrics(),
        ordinary: options.ordinary === true ? { received: 0, ignored: 0, sent: 0 } : null,
        inbox: options.queue ? createAutoInbox({ now, delayFor }) : null, notedExpired: 0,
        calStart: now(), early: new Map(), calNotes: new Set(),
        phase: 'calibrating', lastCode: 'calibrating',
        cue: '龙魂校准-' + randomBytes(6).toString('hex'), windows: new Map(), seen: recent.get(bound), sent: 0,
        skipped: 0, close: () => { if (current === s) stop(); } };
      let notifyingPictures=false;
      if(options.pictures===true) s.pictures=createPictureInbox({root:qqMediaRoot,nativeImage,now,
        standalone:!!s.ordinary && options.soloPictures===true,
        onSolo(m,ticket){if (authorized(s)) offer(s,m,ticket);},
        notify(code){
          if (notifyingPictures && ['received','waiting_path'].includes(code)) return;
          notifyingPictures=true;
          queueMicrotask(()=>{
            notifyingPictures=false;
            if (current!==s) return;
            log(s,'autoImage', code.startsWith('IMAGE_')?'failed':'observed', code); emit(s);
          });
        }
      });
      current = s;
      summaries.delete(bound);
      s.calibrationTimer = setTimeout(() => expireCalibration(s), CALIBRATE_MS);
      s.calibrationTimer.unref?.();
      try {
        s.unwatchOwner = observeWindow(owner, s.close, s.close);
        s.browser = owner.getOwnerBrowserWindow?.();
        s.browser?.once('closed', s.close);
        for (const window of getWindows()) watch(window);
        if (!s.windows.size) issue('AUTO_TRANSPORT_UNAVAILABLE');
      } catch (error) { stop('calibration_failed'); throw error; }
      emit(s);
    }
  });
}
