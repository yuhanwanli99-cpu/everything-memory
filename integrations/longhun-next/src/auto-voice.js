// QQ's own PTT conversion, scoped to a single previously calibrated chat window.
// Never open the audio, accept a renderer-supplied route or store a transcript on disk.
import {randomUUID} from 'node:crypto';
import {isDeepStrictEqual, types} from 'node:util';
import path from 'node:path';
import {lstat, realpath} from 'node:fs/promises';
import {autoCallbackCode} from './auto-wire.js';
import {voiceExtraDigest,voiceFolderDigest} from './voice-calibration.js';
import {isQQUID} from './account-config.js';
import {DEFAULT_TEST_GROUP as GROUP} from './profile-controls.js';
import {selectWorkbenchVoice,workbenchVoiceTranscript} from './workbench-media.js';
import {scrubMemory} from './memory-policy.js';

const schemaErrors=new Set(['native_metadata_changed','template_changed','native_argument','native_missing',
  'wire_mismatch','request_shape','ptt_shape','ptt_folder_changed']);
const COMMAND='nodeIKernelMsgService/translatePtt2Text';
const CLAIM='longhun-next:claimVoiceText';
const NUMBER=/^[1-9]\d{0,21}$/;
const own=(o,k)=>o && typeof o==='object'?Object.getOwnPropertyDescriptor(o,k)?.value:undefined;
const exact=(o,keys)=>!!o && typeof o==='object' && !Array.isArray(o) && Reflect.ownKeys(o).length===keys.length &&
  keys.every(k=>Object.hasOwn(Object.getOwnPropertyDescriptor(o,k)??{},'value'));
// Only fixed, local classifications can leave this module. No raw exception text or metadata.
class VoiceFormat extends Error {}
const reject=(reason='request_shape')=>{throw new VoiceFormat(reason);};
const diagnostic=(e,fallback)=>e instanceof VoiceFormat?e.message:fallback;
const normalize=text=>text.normalize('NFKC').replace(/[\s\p{P}]/gu,'');
const sample='苹果香蕉', trial='蓝天白云';
const reserved=text=>[sample,trial,'龙魂语音测试苹果香蕉'].includes(normalize(text)) || /龙魂(?:校准|测试|续句)-/i.test(text);

// Only select a bounded PTT record from the native event. UI sidecars and optional
// metadata are not IPC arguments. Never recursively clone arbitrary message objects.
const numericFields = new Set(['formatType','voiceType','autoConvertText','voiceChangeType','fileId',
  'translateStatus','transferStatus','progress','playState','invalidState']);
const coreFields = new Set(['fileName','filePath','fileSize','fileUuid','md5HexStr','duration','text',
  'canConvert2Text','waveAmplitudes','fileSubId',...numericFields]);
const fileName=/^[\w.-]{1,128}\.(?:amr|silk|slk|ptt|wav)$/i;
const get=(o,k)=>{
  const d=Object.getOwnPropertyDescriptor(o,k);
  if(d && !Object.hasOwn(d,'value'))reject('ptt_accessor');
  return d?.value;
};
function keys(o) {
  if(!o || typeof o!=='object' || Array.isArray(o) || ArrayBuffer.isView(o))reject('ptt_shape');
  const names=Reflect.ownKeys(o);
  if(names.length>192)reject('ptt_field_limit');
  return names.filter(k=>typeof k==='string');
}
function scalarId(value) {
  if(typeof value!=='string' && typeof value!=='bigint' && !Number.isSafeInteger(value))reject('ptt_element_id');
  const id=String(value);if(!NUMBER.test(id))reject('ptt_element_id');return id;
}
function validatePath(value,root) {
  if(value==null || value==='')return;
  if(!root)reject('ptt_cache_root');
  if(typeof value!=='string'||value.length>1024 || !path.isAbsolute(value)||/^[\\/]{2}/.test(value)||
     /(?:^|[\\/])\.{1,2}(?:[\\/]|$)/.test(value)||value.slice(2).includes(':'))reject('ptt_path');
  const rel=path.relative(root,value).split(path.sep).join('/');
  if(!/^[1-9]\d{4,13}\/nt_qq\/nt_data\/Ptt\/\d{4}-\d{2}\/Ori\/[\w.-]{1,128}\.(?:amr|silk|slk|ptt|wav)$/i.test(rel))reject('ptt_path');
}
// Only the exact file already selected by QQ may be checked. Never open the audio,
// enumerate a folder or infer a path from time. A notification can precede the write.
const CACHE_TIMEOUT_MS=8000, STABLE_MS=200;
const pathKey=p=>process.platform==='win32'?p.toLowerCase():p;
async function cacheStamp(element,root) {
  const {filePath,fileSize}=element.pttElement;
  if(!filePath)return {waiting:'cache_no_path'};
  validatePath(filePath,root);
  const file=path.resolve(filePath);
  try {
    const resolved=await realpath(file);
    if(pathKey(resolved)!==pathKey(file))reject('cache_unsafe');
    const stat=await lstat(file,{bigint:true});
    if(!stat.isFile() || stat.isSymbolicLink() || stat.nlink!==1n)reject('cache_unsafe');
    if(stat.size!==BigInt(fileSize))return {waiting:'cache_size'};
    return {stamp:[stat.dev,stat.ino,stat.size,stat.mtimeNs,stat.ctimeNs]};
  } catch(e) {
    if(e instanceof VoiceFormat)throw e;
    if(e?.code==='ENOENT')return {waiting:'cache_missing'};
    if(['EBUSY','EACCES','EPERM'].includes(e?.code))return {waiting:'cache_busy'};
    reject('cache_unsafe');
  }
}
// Keep only the wire shape of an empty UI placeholder observed during this
// run's manual QQ call. Never retain its bytes, other UI fields or another PTT.
function emptyUIKind(raw) {
  const value=own(raw,'extBufForUI');
  if(value===null)return 'null';
  if(value===undefined)return 'absent';
  if(ArrayBuffer.isView(value) && value.byteLength===0)return 'view';
  if(value instanceof ArrayBuffer && value.byteLength===0)return 'buffer';
  if(value instanceof Map && Map.prototype.entries.call(value).next().done)return 'map';
  if(Array.isArray(value) && value.length===0)return 'array';
  if(value && typeof value==='object' && [Object.prototype,null].includes(Object.getPrototypeOf(value)) && !Reflect.ownKeys(value).length)return 'object';
  return 'excluded';
}
const transferKeys=['transferStatus','progress','canConvert2Text','playState','invalidState','translateStatus'];
// These names are schema candidates, not authority to send data. Learn only the
// intersection of the received sample and the operator's successful QQ request.
// A new recording must supply its own values. No opaque IDs, free-form strings,
// arbitrary objects or binary content are reproduced, even if present in both.
const extensionKeys=['isInApplicationDataPath','storeID','fileBizId','otherBusinessInfo','import_rich_media_context'];
const typedLength=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(Uint8Array.prototype),'byteLength').get;
const bufferLength=Object.getOwnPropertyDescriptor(ArrayBuffer.prototype,'byteLength').get;
// On this QQ build the business object has two properties, not just the
// older aiVoiceType. Only reconstruct an inactive info record. In particular,
// never copy a voice identity or text from the calibration (or the new PTT).
const infoKeys=['groupCode','voiceTimbreID','text'];
const plainRecord=v=>v!==null && typeof v==='object' && !types.isProxy(v) &&
  [Object.prototype,null].includes(Object.getPrototypeOf(v));
function businessItem(v) {
  const legacy=exact(v,['aiVoiceType']);
  if(!legacy && !exact(v,['aiVoiceInfo','aiVoiceType']))return;
  const aiVoiceType=own(v,'aiVoiceType');
  if(!Number.isInteger(aiVoiceType) || aiVoiceType< -1 || aiVoiceType>255)return;
  if(legacy)return {kind:'enum',value:{aiVoiceType}};
  const info=own(v,'aiVoiceInfo');
  if(info===null)return {kind:'info_null',value:{aiVoiceInfo:null,aiVoiceType}};
  if(!plainRecord(info))return;
  if(!Reflect.ownKeys(info).length)return {kind:'info_empty',value:{aiVoiceInfo:{},aiVoiceType}};
  if(!exact(info,infoKeys))return;
  const groupCode=own(info,'groupCode'), voiceTimbreID=own(info,'voiceTimbreID'), text=own(info,'text');
  if(![null,'','0',0,GROUP,Number(GROUP)].includes(groupCode) || ![null,'','0',0].includes(voiceTimbreID) ||
      ![null,''].includes(text))return;
  const layout=[groupCode,voiceTimbreID,text].map(x=>x===null?'null':typeof x).join(':');
  return {kind:'info_record',layout,value:{aiVoiceInfo:{groupCode,voiceTimbreID,text},aiVoiceType}};
}
const sameExtension=(a,b)=>a && b && a.kind===b.kind && a.layout===b.layout;
function extensionValue(k,v) {
  if(v===null)return {kind:'null',value:null};
  if(k==='isInApplicationDataPath' && typeof v==='boolean')return {kind:'bool',value:v};
  // A store selector is not a message ID. Keep only a small integral value
  // from this exact recording, never a free-form ID or a synthesized default.
  if(k==='storeID' && Number.isInteger(v) && v>=-1 && v<=65535)return {kind:'store_number',value:v};
  if(k==='fileBizId' && v===0)return {kind:'zero',value:0};
  if(k==='fileBizId' && v==='0')return {kind:'strzero',value:'0'};
  if((k==='fileBizId' || k==='import_rich_media_context') && v==='')return {kind:'empty',value:''};
  if(!v || typeof v!=='object' || types.isProxy(v))return;
  if(k==='import_rich_media_context') {
    if(types.isUint8Array(v) && typedLength.call(v)===0)return {kind:'view',value:new Uint8Array(0)};
    if(types.isArrayBuffer(v) && bufferLength.call(v)===0)return {kind:'buffer',value:new ArrayBuffer(0)};
    if(Array.isArray(v) && !v.length && Reflect.ownKeys(v).length===1)return {kind:'array',value:[]};
    if(types.isMap(v) && Map.prototype.entries.call(v).next().done)return {kind:'map',value:new Map()};
  }
  if(!['otherBusinessInfo','import_rich_media_context'].includes(k) || !plainRecord(v))return;
  if(!Reflect.ownKeys(v).length)return {kind:'object',value:{}};
  if(k==='otherBusinessInfo')return businessItem(v);
}
function extensions(p) {
  const safe=new Map();
  for(const key of extensionKeys) {
    const item=extensionValue(key,own(p,key));
    if(item)safe.set(key,item);
  }
  return safe;
}
function manualShape(frame,received) {
  const {raw,element}=frame;
  const p=element.pttElement, allowed=new Map();
  for(const [key,item] of frame.extensions) {
    if(sameExtension(received.get(key),item))allowed.set(key,{kind:item.kind,layout:item.layout});
  }
  return {ui:emptyUIKind(raw),sizeType:typeof p.fileSize,allowed,
    flags:Object.fromEntries(transferKeys.map(k=>[k,p[k]])),
    known:[...coreFields].filter(k=>Object.hasOwn(p,k))};
}
function matchManualShape(job,shape,publish) {
  const element=job.element, p=element.pttElement;
  // Copy from the latest *projected* recording, never from the first one.
  for(const [key,expected] of shape.allowed) {
    const item=job.extensions.get(key);
    if(!sameExtension(item,expected)) {publish('ptt_changed_'+key);reject('native_metadata_changed');}
    p[key]=item.value;
  }
  if(job.trialRun && shape.allowed.size)publish('trial_ptt_applied_'+shape.allowed.size);
  // Identity, file path, data, duration, progress and play state always belong to
  // the new message. Preserve only an empty UI container or a lossless scalar type.
  if(shape.ui===job.ui) {
    if(shape.ui==='map')element.extBufForUI=new Map();
    if(shape.ui==='array')element.extBufForUI=[];
    if(shape.ui==='object')element.extBufForUI={};
  }
  if(shape.sizeType==='string' && typeof p.fileSize==='number')p.fileSize=String(p.fileSize);
  if(shape.sizeType==='number' && typeof p.fileSize==='string')p.fileSize=Number(p.fileSize);
  if(!job.trialRun)return;
  publish('trial_ui_'+emptyUIKind(element));
  for(const k of shape.known)if(!Object.hasOwn(p,k))publish('trial_missing_'+k);
  for(const k of transferKeys)if(shape.flags[k]!==p[k])publish('trial_diff_'+k);
}
const safeNumber=v=>typeof v==='number' && Number.isFinite(v) && Math.abs(v)<=Number.MAX_SAFE_INTEGER;
function projectElement(raw,root) {
  const names=keys(raw);
  if(get(raw,'elementType')!==4)reject('ptt_shape');
  const e={elementType:4,elementId:scalarId(get(raw,'elementId'))}, p=get(raw,'pttElement');
  const pttKeys=keys(p),out={},extra=[];
  for(const k of names) {
    if(k==='pttElement' || k==='elementType' || k==='elementId')continue;
    if(k==='elementGroupId') {
      const v=get(raw,k); if(safeNumber(v))e[k]=v;
    } else if(k==='extBufForUI') {
      // Empty native buffers may arrive as a typed array, ArrayBuffer or map.
      // Never copy nonempty buffers, invoke getters, or forward a UI-only object.
      const v=own(raw,k);
      if(ArrayBuffer.isView(v) && v.byteLength===0)e[k]=new Uint8Array(0);
      else if(v instanceof ArrayBuffer && v.byteLength===0)e[k]=new ArrayBuffer(0);
      else if(v===null)e[k]=null;
    } else if(/^[a-zA-Z][\w]{0,63}Element$/.test(k)) {
      const v=get(raw,k); if(v!=null)reject('ptt_mixed'); if(v===null)e[k]=null;
    }
  }
  for(const k of pttKeys) {
    if(!coreFields.has(k)) {
      // Separately track unexpected scalar schema changes. Recognized extension
      // values go through the stricter validator and per-run intersection above.
      if(extensionKeys.includes(k))continue;
      const v=own(p,k);
      if(v!=null && ['number','boolean','string'].includes(typeof v) && /^[a-zA-Z][\w]{0,63}$/.test(k) &&
         !/(?:path|url|uri|location|download|cache|ui)/i.test(k))extra.push(k+':'+typeof v);
      continue;
    }
    const v=get(p,k);
    if(v===undefined)continue;
    if(numericFields.has(k)) { if(safeNumber(v) || typeof v==='boolean' || v===null)out[k]=v; continue; }
    if(k==='canConvert2Text') { if(typeof v==='boolean')out[k]=v; continue; }
    if(k==='fileSubId') { if(typeof v==='string' && /^[\x20-\x7e]{0,256}$/.test(v))out[k]=v; continue; }
    if(k==='waveAmplitudes') {
      if(Array.isArray(v) && v.length<=128){
        const samples=Array.from({length:v.length},(_,i)=>own(v,i));
        if(samples.every(safeNumber))out[k]=samples;
      }
      continue;
    }
    if(k==='fileName' && v!=null && v!=='' && (typeof v!=='string'||!fileName.test(v)))reject('ptt_filename');
    if(k==='filePath')validatePath(v,root);
    if(k==='text' && v!=null && (typeof v!=='string'||v.length>1000))reject('ptt_text');
    if(k==='duration' && typeof v==='string' && /^\d{1,2}$/.test(v)){out[k]=Number(v);continue;}
    out[k]=v;
  }
  const missing=[];
  if(out.duration==null || out.duration===0)missing.push('ptt_duration');
  else if(!Number.isInteger(out.duration)||out.duration<1||out.duration>60)reject('ptt_duration');
  if(out.fileSize==null || out.fileSize==='' || out.fileSize===0 || out.fileSize==='0')missing.push('ptt_size');
  else if(!['string','number'].includes(typeof out.fileSize)||!/^\d{1,8}$/.test(String(out.fileSize))||
          Number(out.fileSize)<1||Number(out.fileSize)>8*1024*1024)reject('ptt_size');
  if(out.fileUuid==null || out.fileUuid==='')missing.push('ptt_uuid');
  else if(typeof out.fileUuid!=='string'||!/^[!-~]{1,256}$/.test(out.fileUuid))reject('ptt_uuid');
  if(out.md5HexStr==null || out.md5HexStr==='')missing.push('ptt_digest');
  else if(typeof out.md5HexStr!=='string'||!/^[\da-f]{32}$/i.test(out.md5HexStr))reject('ptt_digest');
  e.pttElement=out;
  return {element:e,missing:missing[0],extra:extra.sort(),ui:emptyUIKind(raw),extensions:extensions(p)};
}
const identity=e=>[e.elementId,e.pttElement.fileUuid,e.pttElement.md5HexStr?.toLowerCase()];
const folder=e=>e.pttElement.filePath?path.dirname(e.pttElement.filePath).toLowerCase():'';
function compatible(a,b) {
  const ids=identity(b),p=a.pttElement,q=b.pttElement;
  return identity(a).every((v,i)=>!v || v===ids[i]) && (!p.duration || p.duration===q.duration) &&
    (!Number(p.fileSize) || Number(p.fileSize)===Number(q.fileSize)) && (!folder(a)||folder(a)===folder(b));
}
function parseRequest(args,wcId,root) {
  const [meta,frame]=args, parts=own(frame,'payload'), body=own(parts,0),peer=own(body,'peer');
  if(args.length!==2 || !exact(meta,['type','eventName','peerId','callbackId']) || meta.type!=='request' || meta.eventName!=='ntApi' || meta.peerId!==wcId ||
    typeof meta.callbackId!=='string' || !/^[!-~]{1,100}$/.test(meta.callbackId) || !exact(frame,['cmdName','cmdType','payload']) ||
    frame.cmdName!==COMMAND || frame.cmdType!=='invoke' || !Array.isArray(parts) || parts.length!==2 || own(parts,1)!==undefined ||
    !exact(body,['msgId','peer','msgElement']) || typeof body.msgId!=='string' || !NUMBER.test(body.msgId) ||
    !exact(peer,['chatType','peerUid','guildId']) || peer.chatType!==2 || peer.peerUid!==GROUP || !['','0'].includes(peer.guildId)) reject();
  const {element,missing,extensions}=projectElement(body.msgElement,root);
  if(missing)reject(missing);
  return {id:body.msgId,callback:meta.callbackId,peer:{...peer},element,extensions,raw:body.msgElement};
}

const numberTag=n=>(n<0?'minus_':'')+Math.abs(n);
// QQ may immediately return an Error, including a cross-realm Error whose
// stack is a lazy accessor. Never materialize it, call toString() or emit text.
// Match a bounded prefix only against constant categories and known field names.
const errorFields=['pttElement','msgElement','msgId','peer','extBufForUI','elementId','elementGroupId',
  ...coreFields,...extensionKeys,'aiVoiceType','aiVoiceInfo','groupCode','voiceTimbreID'];
const fieldKey=s=>s.replaceAll('_','').toLowerCase();
function nativeException(target) {
  const message=own(target,'message');
  const stack=Object.getOwnPropertyDescriptor(target,'stack');
  if(!types.isNativeError(target) && !(typeof message==='string' &&
    (typeof stack?.get==='function' || typeof stack?.value==='string')))return;
  const hint=typeof message==='string'?message.slice(0,512):'';
  const words=new Set((hint.match(/[A-Za-z_]\w*/g)??[]).map(fieldKey));
  const field=errorFields.findLast(k=>words.has(fieldKey(k)));
  let reason='native_exception';
  if(/\b(?:ENOENT|EACCES|EPERM|EBUSY)\b|file (?:not found|does not exist)|文件不存在|无法打开文件/i.test(hint))reason='native_file';
  else if(/\b(?:missing|required|undefined)\b|缺少|缺失|必填/i.test(hint))reason='native_missing';
  else if(/\b(?:argument|parameter|expected|type|typeerror|invalid_arg|napi_invalid_arg)\b|convert (?:a |an )?(?:value|object)|参数|类型/i.test(hint))reason='native_argument';
  return {reason,field};
}
// Limit diagnostics to a closed vocabulary. Never enumerate a callback into audit.
function inspectVoiceCallback(packet) {
  const row=Array.isArray(packet) && packet.length===1?own(packet,0):packet;
  const object=!!row && typeof row==='object' && !Array.isArray(row);
  const hasResult=object && Object.hasOwn(row,'result');
  const shape=packet==null?'empty':Array.isArray(packet)?'array':!object?'scalar':hasResult?'result':
    Object.hasOwn(row,'code')?'code':Object.hasOwn(row,'retCode')?'retcode':'object';
  const tags=[];
  let failure=false,errorNumber,exception;
  const facts=['errCode','errorCode','errno','code','retCode','ret','errMsg','error','err','exception','message','success','isError','errorMsg','errorMessage','errType','data','payload','cmdName','name','stack','error_code','errcode','retcode','ec','em','status','type','isSuccess','errorType','errInfo','errorInfo','response'];
  const kind=v=>v===null?'null':Array.isArray(v)?'array':typeof v==='number'?'number':typeof v==='boolean'?'bool':
    typeof v==='string'?'str':typeof v==='object'?'object':'other';
  const inspect=(target,top)=>{
    if(!target || typeof target!=='object' || Array.isArray(target))return;
    exception??=nativeException(target);
    if(exception)failure=true;
    for(const k of facts) {
      const d=Object.getOwnPropertyDescriptor(target,k); if(!d)continue;
      const v=d.value;
      if(tags.length<8)tags.push((top?'':'sub_')+k+'_'+(Object.hasOwn(d,'value')?kind(v):'accessor'));
      if(['errCode','errorCode','errno','code','retCode','ret','error_code','errcode','retcode','ec'].includes(k)) {
        if(Number.isSafeInteger(v) && v!==0) {
          failure=true;
          if(Math.abs(v)<=99999)errorNumber??=v;
        }
        if(typeof v==='string' && v && v!=='0')failure=true;
      }
      if((['success','isSuccess'].includes(k) && v===false) || (k==='isError' && v===true))failure=true;
      if(['error','err','exception'].includes(k) && v)failure=true;
    }
  };
  inspect(row,true);
  for (const k of ['result','error','err','exception']) inspect(own(row,k),false);
  if(object && !tags.length && !hasResult)tags.push(Reflect.ownKeys(row).length?'other_keys':'empty_object');
  // Unknown data envelopes are neither a success code nor an automatic fallback.
  // Only record the presence/type of expected wrappers, never copy their values.
  if(object && !hasResult)for(const wrapper of ['data','response','payload']) {
    const nested=own(row,wrapper);
    if(nested && typeof nested==='object' && Object.hasOwn(nested,'result'))
      tags.push(wrapper+'_result_'+kind(own(nested,'result')));
  }
  return {shape,tags,hasResult,failure,errorNumber,exception};
}

export function createNativeVoice({wc,uid,root,now=Date.now,authorized,allowChat,testOnly,voiceProfiles,notify,finish,onText}) {
  const channel='RM_IPCFROM_RENDERER'+wc.id, start=now(), seen=new Map(), recent=[];
  const stats={phase:'wait_sample',received:0,submitted:0,converted:0,skipped:0,verified:false,testOnly,reason:''};
  let current,template,confirmId,sampleActor,sampleIdentity,armedAt,deadlineTimer,jobTimer,closed=false,registered=false;
  // Only an explicitly opted-in, currently bound live session can reuse a
  // profile. A self-test always proves both samples afresh, even after a pass.
  let profileCheck;
  const matchesExtra=extra=>template.extraKey ? voiceExtraDigest(extra)===template.extraKey : isDeepStrictEqual(template.extra,extra);
  const matchesFolder=element=>{
    const dir=folder(element);
    return !!dir && (template.folderKey ? voiceFolderDigest(uid,dir)===template.folderKey : template.folder===dir);
  };
  const publish=(code,failed=false)=>{stats.last=code;notify(code,failed);};
  function stage(next) {stats.phase=next; publish(next);}
  function clearJob() {
    clearTimeout(jobTimer);
    const old=current; current=null; clearTimeout(old?.cacheTimer);
    if(old?.nonce) try {wc.send('longhun-next:auto-cancel',old.nonce);} catch {}
  }
  function close() {
    if(closed)return;
    closed=true;clearTimeout(deadlineTimer);clearJob();
    if(registered) try {wc.ipc.removeHandler(CLAIM);} catch { /* route may already have gone away */ }
    wc.ipc.removeListener(channel,onUp);wc.removeListener('ipc-message',onIpc);
    template=confirmId=sampleActor=sampleIdentity=undefined;seen.clear();recent.length=0;
  }
  function fail(code) {
    if(closed)return;
    if(code==='profile_changed'){stats.needsCalibration=true;stats.verified=false;}
    if(profileCheck && schemaErrors.has(code)) {
      stats.needsCalibration=true;stats.verified=false;
      try {if(voiceProfiles.invalidate(uid,profileCheck))publish('profile_invalidated');}
      catch {publish('profile_invalidate_failed');}
    }
    stats.phase='failed';stats.reason=code;close();publish(code,true);
    if(testOnly) finish(false);
  }
  const live=()=>!closed && authorized();
  // Profile changes in a second instance revoke in-flight voice work, not text.
  function profileCurrent() {
    if(!profileCheck || voiceProfiles.load(uid).check===profileCheck)return true;
    fail('profile_changed');return false;
  }
  function timeoutReason(job) {
    if(job.cacheWait)return job.cacheReason;
    if(job.missing)return job.missing;
    if(!job.automatic && !job.callback)return 'manual_timeout';
    if(job.automatic && !job.claimed)return 'unclaimed';
    if(!job.wire)return 'no_wire';
    if(!job.ack && job.unrecognized)return job.text?'text_without_ack':'callback_unrecognized';
    return job.ack?'no_text':'no_callback';
  }
  function timeout(job,ms) {
    clearTimeout(jobTimer);job.deadline=now()+ms;
    jobTimer=setTimeout(()=>{
      if(closed || current!==job)return;
      fail(timeoutReason(job));
    },ms);jobTimer.unref?.();
  }
  function complete() {
    const job=current;
    if(!job || !job.wire || !job.ack || !job.text || !live() || !profileCurrent())return;
    if(!stats.verified && now()-start>=300000)return fail('calibration_timeout');
    if(now()>=job.deadline) return fail('expired');
    if(!job.automatic) {
      if(normalize(job.text)!==sample)return fail('wrong_sample');
      template=job.template; sampleActor=job.senderUid; sampleIdentity=identity(job.element);
      clearJob();confirmId=randomUUID();stage('confirm_sample');return;
    }
    const {text,senderUid,id,trialRun}=job;
    clearJob();stats.converted++;
    if(trialRun) {
      if(normalize(text)!==trial)return fail('wrong_trial');
      stats.verified=true; clearTimeout(deadlineTimer);sampleActor=sampleIdentity=undefined;
      if(voiceProfiles) {
        try {
          // Save the empty UI container actually used on the successful trial.
          profileCheck=voiceProfiles.save(uid,{...template,shape:{...template.shape,ui:emptyUIKind(job.element)}});
        } catch {profileCheck=null;}
        stats.saved=!!profileCheck;publish(profileCheck?'profile_saved':'profile_not_saved');
      }
      if(testOnly){stage('passed');close();finish(true);}else {armedAt=now();stage('active');}
      return;
    }
    stats.phase='active';
    if(reserved(text) || text.length>500 || scrubMemory(text)!==text || /验证码|支付密码|登录密码|动态口令|\bu_[A-Za-z0-9_-]{4,100}\b/i.test(text) || /[\p{Cc}\p{Cs}\p{Bidi_Control}\u2028\u2029]/u.test(text)) {
      stats.skipped++;publish('filtered');return;
    }
    publish('transcript_ready');
    queueMicrotask(()=>{if(!testOnly && stats.verified && live())onText({senderUid,id,text});});
  }
  function onUp(event,...args) {
    const job=current;
    if(!job || closed || event?.sender!==wc || own(args[1],'cmdName')!==COMMAND || !allowChat(event))return;
    const msgId=own(own(own(args[1],'payload'),0),'msgId');
    if(msgId!==job.id && (!job.callback || own(args[0],'callbackId')!==job.callback))return;
    let frame;
    try {frame=parseRequest(args,wc.id,root);} catch(e) {return fail(diagnostic(e,'request_shape'));}
    if(frame.id!==job.id || !compatible(job.element,frame.element))return fail('wrong_target');
    if(now()>=job.deadline)return fail('expired');
    if(job.automatic) {
      if(!job.claimed || frame.callback!==job.callback)return fail('interference');
      if(!isDeepStrictEqual(job.element,frame.raw) || !isDeepStrictEqual(template.peer,frame.peer))return fail('wire_mismatch');
    } else {
      if(job.callback && frame.callback!==job.callback)return fail('interference');
      // The user-chosen native request may complete an early receive record, but
      // it cannot replace any already-known identity, size, duration or account.
      if (job.missing && !job.element.pttElement.fileUuid && !job.element.pttElement.md5HexStr) return fail(job.missing);
      if(frame.element.pttElement.duration>10)return fail('ptt_duration');
      if(job.wire)return;
      job.element=frame.element; job.missing=null; job.callback=frame.callback;
      const shape=manualShape(frame,job.extensions);
      publish('manual_ui_'+shape.ui);
      const rawPTT=own(frame.raw,'pttElement');
      const extraKeys=keys(rawPTT).filter(k=>!coreFields.has(k));
      if(extraKeys.length)publish('manual_extra_ptt_fields');
      // Only names from the fixed schema may appear in diagnostics. Group all
      // other omissions by type and count, without evaluating property accessors.
      const omitted=new Set();let count=0;
      for(const k of extraKeys) {
        if(shape.allowed.has(k))continue;
        const d=Object.getOwnPropertyDescriptor(rawPTT,k);
        const tag=!Object.hasOwn(d,'value')?'getter':d.value===null?'null':typeof d.value;
        if(extensionKeys.includes(k))publish('manual_skip_'+k+'_'+tag);
        if(k==='storeID' || k==='otherBusinessInfo') {
          const why=!frame.extensions.has(k)?'unsupported':!job.extensions.has(k)?'unpaired':'type_diff';
          publish('manual_'+k+'_'+why);
        }
        omitted.add(tag);count++;
      }
      for(const [key,{kind}] of shape.allowed)publish('manual_ext_'+key+'_'+kind);
      if(count)publish('manual_excluded_'+count);
      for(const tag of omitted)publish('manual_excluded_'+tag);
      for(const key of coreFields)if(Object.hasOwn(rawPTT,key) && !Object.hasOwn(frame.element.pttElement,key))publish('manual_omitted_'+key);
      if(keys(frame.raw).some(k=>!Object.hasOwn(frame.element,k) && k!=='extBufForUI'))publish('manual_extra_outer_fields');
      job.template={peer:frame.peer,extra:job.extra,folder:folder(frame.element),shape};
    }
    if(job.wire)return; // Electron may project one request through both observers.
    job.wire=true;publish(job.automatic?'auto_wire':'manual_wire');complete();
  }
  function onIpc(event,name,...args){if(name===channel)onUp(event,...args);}
  function claim(event,input) {
    const job=current;
    if(!job?.automatic || !job.nonce || job.missing || job.claimed || (!stats.verified && now()-start>=300000) || !exact(input,['nonce']) || input.nonce!==job.nonce || event?.sender!==wc ||
      !allowChat(event) || !live() || job!==current || now()>=job.deadline || now()<job.created)return null;
    if(job.claimPending || !job.cacheStamp)return null;
    job.claimPending=true;
    // A nonce is usable once only. A replacement or a stop during the final async check revokes it.
    return cacheStamp(job.element,root).then(result=>{
      if(current!==job || !live() || !allowChat(event) || now()>=job.deadline || !profileCurrent())return null;
      if(!isDeepStrictEqual(result.stamp,job.cacheStamp)){fail('cache_changed');return null;}
      const expiresAt=job.deadline;
      job.claimed=true; stats.submitted++; recent.push(now()); timeout(job,45000); publish('claimed');
      return {nonce:job.nonce,callbackId:job.callback,webContentsId:wc.id,expiresAt,
        msgId:job.id,peer:template.peer,msgElement:job.element};
    }).catch(e=>{if(current===job)fail(diagnostic(e,'cache_unsafe'));return null;});
  }
  const canEnrich=job=>job && !job.wire && (job.missing || job.cacheWait || !job.automatic);
  function receive(record) {
    if(closed || stats.phase==='confirm_sample')return;
    const actor=own(record,'senderUid'),parts=own(record,'elements');
    if(!isQQUID(actor) || actor===uid || !Array.isArray(parts) || parts.length!==1 || own(own(parts,0),'elementType')!==4)return;
    const clock=now();
    const id=selectWorkbenchVoice(record,{senderUid:actor,groupId:GROUP,now:clock,startedAt:Math.max(armedAt??start,clock-20000)});
    if(!id || !NUMBER.test(id))return;
    if(seen.has(id)) { if(canEnrich(current))enrich(record); return; }
    if(seen.size>=1024) {
      for(const [prior,time] of seen) { if(clock-time<90000) break; seen.delete(prior); }
      if(seen.size>=1024)return fail('voice_capacity');
    }
    seen.set(id,clock);
    stats.received++;
    if(current || (stats.phase==='wait_trial' && actor!==sampleActor)) {stats.skipped++;return;}
    if(!live())return;
    if(!stats.verified && clock-start>=300000)return fail('calibration_timeout');
    const automatic=!!template, trialRun=stats.phase==='wait_trial';
    let projected;
    try {projected=projectElement(own(parts,0),root);}catch(e){return fail(diagnostic(e,'ptt_shape'));}
    const job={id,senderUid:actor,automatic,trialRun,created:clock,...projected};
    if(job.missing) {
      if (!stats.verified && job.element.pttElement.duration>10) {stats.skipped++;publish('too_long');return;}
      if (job.element.pttElement.text?.trim()) {stats.skipped++;publish('already_converted');return;}
      current=job; timeout(job,automatic?4000:45000); publish('waiting_'+job.missing);
      stage(automatic?'wait_metadata':'manual');return;
    }
    startJob(job);
  }
  function enrich(record) {
    const job=current;
    if(!canEnrich(job) || !record || closed || own(record,'senderUid')!==job.senderUid || now()>=job.deadline)return;
    const id=selectWorkbenchVoice(record,{senderUid:job.senderUid,groupId:GROUP,now:now(),startedAt:Math.max(armedAt??start,job.created-20000)});
    if(id!==job.id)return;
    let next;
    const optional=!job.automatic && !job.missing;
    try {next=projectElement(own(own(record,'elements'),0),root);} catch (e) {
      if(optional)return;
      return fail(diagnostic(e,'ptt_shape'));
    }
    if(next.missing)return;
    if(optional) {
      // The first receive may precede QQ's metadata refresh as well. This
      // changes only the candidate shapes, never the target or the deadline.
      const before=job.element.pttElement.filePath, after=next.element.pttElement.filePath;
      if(!compatible(job.element,next.element) || !after || (before && pathKey(path.resolve(before))!==pathKey(path.resolve(after))) ||
        next.element.pttElement.text?.trim() || !live())return;
      if(!isDeepStrictEqual(job.extensions,next.extensions)) {
        job.extensions=next.extensions;
        if(!job.refreshed){job.refreshed=true;publish('manual_metadata_refresh');}
      }
      return;
    }
    if(job.cacheWait) {
      // QQ may refresh transfer status during the write. Do not swap the selected media.
      const oldPath=job.element.pttElement.filePath, nextPath=next.element.pttElement.filePath;
      if(!nextPath)return;
      if(!compatible(job.element,next.element) || (oldPath && pathKey(path.resolve(oldPath))!==pathKey(path.resolve(nextPath))))return fail('wrong_target');
      if(!matchesFolder(next.element))return fail('ptt_folder_changed');
      if(next.element.pttElement.text?.trim())return fail('interference');
      if(!matchesExtra(next.extra))return fail('template_changed');
      job.element=next.element;job.ui=next.ui;job.extensions=next.extensions;
      if(job.trialRun && !job.refreshed){job.refreshed=true;publish('trial_metadata_refresh');}
      return;
    }
    if(!compatible(job.element,next.element))return fail('wrong_target');
    if(!live())return;
    if(!job.automatic) {
      if(next.element.pttElement.duration>10)return fail('ptt_duration');
      // Keep the same 45 s deadline and do not emit a second manual stage.
      Object.assign(job,next); publish('metadata_ready'); return;
    }
    clearTimeout(jobTimer); current=null; stats.phase=job.trialRun?'wait_trial':'active';
    publish('metadata_ready'); startJob({...job,...next});
  }
  function startJob(job) {
    const {element,automatic,trialRun}=job,clock=now();
    if(!stats.verified && element.pttElement.duration>10){stats.skipped++;publish('too_long');return;}
    if(element.pttElement.text?.trim()){stats.skipped++;publish('already_converted');return;}
    if(automatic) {
      if(!matchesExtra(job.extra))return fail('template_changed');
      if((!template.folderKey && !template.folder) || (folder(element) && !matchesFolder(element)))return fail('ptt_folder_changed');
      if(trialRun && identity(element).slice(1).some((v,i)=>v===sampleIdentity[i+1]))return fail('reused_sample');
      while(recent.length && clock-recent[0]>=60000)recent.shift();
      if(recent.length>=6){stats.skipped++;publish('rate_limited');return;}
    }
    current=job;
    if(!automatic) {timeout(job,45000);stage('manual');return;}
    job.cacheWait=true;job.cacheReason='cache_unstable';timeout(job,CACHE_TIMEOUT_MS);stage('wait_cache');
    void pollCache(job);
  }
  async function pollCache(job) {
    if(current!==job || !job.cacheWait || closed)return;
    try {
      const result=await cacheStamp(job.element,root);
      if(current!==job || !job.cacheWait || closed)return;
      if(now()>=job.deadline)return fail(job.cacheReason);
      if(result.waiting || !isDeepStrictEqual(result.stamp,job.cacheStamp) || now()-job.created<2*STABLE_MS) {
        const reason=result.waiting ?? 'cache_unstable';
        if(job.cacheReason!==reason && result.waiting)publish('waiting_'+result.waiting);
        job.cacheReason=reason; job.cacheStamp=result.stamp;
        job.cacheTimer=setTimeout(()=>void pollCache(job),STABLE_MS);
        job.cacheTimer.unref?.();return;
      }
      if(!live())return;
      if(!stats.verified && now()-start>=300000)return fail('calibration_timeout');
      if(!profileCurrent())return;
      job.cacheWait=false;publish('cache_ready');
      if(!matchesFolder(job.element))return fail('ptt_folder_changed');
      matchManualShape(job,template.shape,publish);
      if(stats.restored && emptyUIKind(job.element)!==template.shape.ui)return fail('native_metadata_changed');
      job.nonce=randomUUID(); job.callback=randomUUID();timeout(job,3000);stage('converting');
      if(current!==job || !live())return;
      try {wc.send('longhun-next:voice-ready',job.nonce);} catch {fail('dispatch_failed');}
    } catch(e){if(current===job)fail(diagnostic(e,'cache_unsafe'));}
  }
  function callback(id,packet) {
    const job=current;
    if(!id || !job?.callback || id!==job.callback || closed)return false;
    if(!job.wire){fail('no_wire');return true;}
    const prefix=job.automatic?'auto':'manual';
    const code=autoCallbackCode(packet);
    const view=inspectVoiceCallback(packet);
    if(code===null || view.failure) {
      if(!job.unrecognized || view.failure) {
        publish(prefix+'_callback_shape_'+view.shape);
        for(const tag of view.tags)publish(prefix+'_cb_'+tag);
      }
      // A declared failure, a contradictory status or a malformed result is terminal.
      // A code/errCode field is never promoted to a successful QQ result.
      if(view.failure || (code===null && view.hasResult)) {
        if(view.exception) {
          if(view.exception.field)publish(prefix+'_error_field_'+view.exception.field);
          fail(view.exception.reason);return true;
        }
        if(view.errorNumber!==undefined) {
          stats.callbackCode=view.errorNumber;
          publish(prefix+'_error_'+numberTag(view.errorNumber));
        }
        fail(view.failure?'callback_error':'callback_unrecognized');return true;
      }
      if(code===null) {
        // Some packets can be notifications. Keep the original deadline, never
        // resubmit, and still require a separate, explicit zero plus matching text.
        if(!job.unrecognized && !job.ack) {
          job.unrecognized=true; stage('wait_callback');
        }
        if(own(packet,'cmdName')==='nodeIKernelMsgListener/onActiveMsgInfoUpdate')update(own(packet,'payload'));
        return true;
      }
    }
    if(code!==0){
      if(Math.abs(code)<=99999) {
        stats.callbackCode=code;
        publish(prefix+'_result_'+numberTag(code));
      }
      fail('callback_failed');return true;
    }
    if(!job.ack){job.ack=true;publish(prefix+'_callback_zero');}
    if(job.unrecognized && !job.text && stats.phase!=='wait_text')stage('wait_text');
    complete();return true;
  }
  function update(payload) {
    const job=current;
    if(!job || closed)return;
    if(canEnrich(job)) {
      const rows=own(payload,'msgList')??own(payload,'records')??own(payload,'msgRecords')??(Array.isArray(payload)?payload:[own(payload,'msgRecord')??payload]);
      if(Array.isArray(rows))for(let i=0;current===job && i<Math.min(rows.length,24);i++)enrich(own(rows,i));
      return;
    }
    if(!job.wire)return;
    const text=workbenchVoiceTranscript(payload,{id:job.id,senderUid:job.senderUid,groupId:GROUP,elementId:job.element.elementId,
      fileUuid:job.element.pttElement.fileUuid,md5:job.element.pttElement.md5HexStr});
    if(!text)return;
    if(job.text && job.text!==text)return fail('conflicting_text');
    if(!job.text && job.unrecognized && !job.ack)publish('text_before_ack');
    job.text=text;complete();
  }
  try {
    wc.ipc.handle(CLAIM,claim);registered=true;
    wc.ipc.on(channel,onUp);wc.on('ipc-message',onIpc);
    const saved=!testOnly && voiceProfiles?.load(uid);
    if(saved?.state==='ready') {
      template=saved.template;profileCheck=saved.check;armedAt=now();
      stats.verified=true;stats.restored=true;stats.phase='active';publish('profile_restored');
    } else {
      if(saved?.state==='stale')publish('profile_stale');
      deadlineTimer=setTimeout(()=>fail('calibration_timeout'),300000);deadlineTimer.unref?.();
    }
  } catch {close();throw Error('voice_channel_unavailable');}
  return Object.freeze({receive,callback,update,close,stats:()=>({...stats}),confirmation:()=>confirmId,
    confirm(proof){
      if(!confirmId || proof!==confirmId || stats.phase!=='confirm_sample' || !live() || now()-start>=300000)return false;
      confirmId=undefined;armedAt=now();stage('wait_trial');return true;
    }
  });
}
