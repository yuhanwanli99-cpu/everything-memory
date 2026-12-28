// Offline, one account/run at a time. This only checks the client's evidence chain, not the recipient.
import fs from 'node:fs';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { releaseVersion } from './release-files.mjs';
const currentTag = 'v' + releaseVersion.replaceAll('.', '_') + '_qmt_';
const nowCode = new RegExp('^'+currentTag+'([01]{3})(?:_plain(?:_web)?)?(?:_pic|_solo)?(?:_voice|_vt)?(?:_stk|_st)?$');
const seenEcho = /^(?:same_message|matched_(?:add|recv|active)(?:_skew)?)$/;
export function evaluateRun(rows) {
  const voiceSteps=['manual','manual_wire','manual_callback_zero','confirm_sample','wait_trial','wait_cache','cache_ready','converting','claimed','auto_wire','auto_callback_zero','passed'];
  let run, tag, turn, previous='',voiceStep=0,voicePassed=false;
  for(const row of rows) {
    const {operation:op, status, code, at}=row;
    const ok=status==='ok', observed=status==='observed';
    if(op==='autoRun' && observed) { tag=nowCode.test(code)?code.slice(currentTag.length):undefined; continue; }
    if(op==='login') {tag=turn=undefined; if(run && !run.closed) run.interrupted=true; continue;}
    if(op==='startAutoReception' && ok) {
      const stickers=tag?.endsWith('_stk'), stickerTest=tag?.endsWith('_st');
      if(stickers||stickerTest)tag=tag.replace(/_st(?:k)?$/,'');
      run={...(stickers||stickerTest?{stickers,stickerTest}:{}),versionMatched:!!tag,queue:tag?.[0]==='1',memory:tag?.[1]==='1',tools:tag?.[2]==='1',ordinary:tag?.includes('_plain')===true,ordinaryWeb:tag?.includes('_plain_web')===true,pictures:/_(?:pic|solo)(?:_voice)?$/.test(tag),soloPictures:tag?.includes('_solo')===true,voice:tag?.endsWith('_voice')===true,voiceTest:tag?.endsWith('_vt')===true,ignored:0,calibrated:false,
        requests:0,claims:0,confirmed:0,wireConfirmed:0,archived:0,candidates:0,queueResumes:0,followups:0,
        errors:0,anomalies:0,closed:false,manualStop:false,interrupted:false};
      tag=turn=undefined; previous='';voiceStep=0;voicePassed=false;
    }
    if(!run || run.closed || run.interrupted) continue;
    if(typeof at!=='string' || !Number.isFinite(Date.parse(at)) || at<previous) run.anomalies++;
    previous=at;
    if(status==='failed' && (op.startsWith('auto') || op==='qq_wait_for_messages')) run.errors++;
    if(op==='autoCalibration' && ok && code==='callback_and_echo') run.calibrated=true;
    if(run.voiceTest) {
      if(run.stickerTest || run.stickers)run.anomalies++;
      if(op==='autoVoice' && observed && voiceSteps.includes(code)) {
        if(!run.calibrated || voiceSteps[voiceStep]!==code) run.anomalies++;
        else voiceStep++;
      }
      if(['autoDispatch','autoModel','autoReply','autoMemory','autoDecision','probeModel'].includes(op))run.anomalies++;
      if(op==='autoStopped' && ok && code==='voice_passed') voicePassed=true;
    }
    if(op==='autoQueue' && observed && code==='resumed') run.queueResumes++;
    if(op==='autoModel' && observed && ['first_request','after_tool','query_planner'].includes(code)) {
      run.requests++;
      if(code==='first_request') {
        if(!run.calibrated || turn && !turn.complete) run.anomalies++;
        turn={};
      }
    }
    if(op==='autoDecision' && ok && code==='ignore') {
      if(!run.ordinary || !turn || turn.decision || turn.complete) run.anomalies++;
      else {turn.complete=true; turn.ignored=true; run.ignored++;}
    }
    if(op==='autoDecision' && ok && code==='reply') {
      if(!turn || turn.decision || turn.complete) run.anomalies++; else turn.decision=true;
    }
    if(op==='autoDispatch' && observed && code==='claimed') {
      run.claims++;
      if(!turn?.decision || turn.claim) run.anomalies++; else turn.claim=true;
    }
    if(op==='qq_wait_for_messages' && observed && code==='message_arrived' && turn && !turn.complete) run.followups++;
    if(op==='autoCallback' && observed && code==='result_zero') {
      if(!turn?.claim || turn.ack) run.anomalies++; else turn.ack=true;
    }
    if(op==='autoEcho' && observed && seenEcho.test(code)) {
      if(!turn?.claim || turn.echo) run.anomalies++; else turn.echo=true;
    }
    if(op==='autoDeliveryCheck' && observed && code==='wire_matched') {
      if(!turn?.claim || turn.wire || turn.complete) run.anomalies++; else turn.wire=true;
    }
    if(op==='autoReply' && ok && code==='callback_and_echo') {
      if(!turn?.claim || !turn.echo || !turn.ack || turn.complete) run.anomalies++;
      else {turn.complete=true; run.confirmed++; if(turn.wire) run.wireConfirmed++;}
    }
    if(op==='autoMemory' && ok) {
      if(!run.memory || !turn?.complete || turn.ignored || turn.saved || !['pending','archived'].includes(code)) run.anomalies++;
      else {turn.saved=true; if(code==='pending') run.candidates++; else run.archived++;}
    }
    if(op==='autoStopped') { run.closed=true; run.manualStop=ok && code==='stopped'; }
  }
  if(!run) return {localChainVerified:false,reason:'NO_START'};
  const localChainVerified=!run.stickerTest && run.versionMatched && run.calibrated && run.manualStop && !run.errors && !run.anomalies &&
    run.claims>0 && run.claims===run.wireConfirmed && run.confirmed===run.claims && turn?.complete===true;
  const nativeVoiceVerified=run.voiceTest && run.versionMatched && run.calibrated && voicePassed && voiceStep===voiceSteps.length &&
    !run.ordinary && !run.queue && !run.memory && !run.tools && !run.pictures && !run.anomalies && !run.errors && run.closed;
  return {...run,localChainVerified,nativeVoiceVerified,recipientVerified:false};
}
export function readRun(paths) {
  if(!paths.length || paths.length>128) throw Error('请传入同一次运行的审计文件，按分段时间排序');
  const hashes=[],rows=[];let stream;
  for(const p of paths) {
    const file=path.resolve(p), m=/^(\d{4}-\d\d-\d\d)-([a-f0-9]{24})(?:-\d{4})?\.jsonl$/.exec(path.basename(file));
    const stat=fs.lstatSync(file);
    if(!m || !stat.isFile() || stat.nlink!==1 || stat.size>256*1024) throw Error('无效的日志文件');
    const dir=path.dirname(fs.realpathSync(file));
    const identity=(path.basename(dir)==='archive'?path.dirname(dir):dir)+'/'+m[2];
    if(stream && identity!==stream) throw Error('不可合并不同的账号或进程'); stream=identity;
    const data=fs.readFileSync(file);
    hashes.push(createHash('sha256').update(data).digest('hex'));
    for(const line of data.toString('utf8').split('\n')) {
      if(!line.trim()) continue;
      if(line.length>360) throw Error('日志超长');
      let row; try {row=JSON.parse(line);} catch {throw Error('日志不完整');}
      if(typeof row?.operation!=='string' || typeof row.at!=='string' || row.at.slice(0,10)!==m[1]) throw Error('日志格式不符');
      rows.push(row);
    }
  }
  return {hashes,...evaluateRun(rows)};
}
if(process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href===import.meta.url) {
  const result=readRun(process.argv.slice(2)); console.log(JSON.stringify(result,null,2));
  if(!result.localChainVerified && !result.nativeVoiceVerified) process.exitCode=1;
}
