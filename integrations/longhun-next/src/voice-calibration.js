// Compatibility evidence only. This record cannot authorize a model call, an IPC
// route or a group. Those are always bound again by the live login and group cue.
import { createHash } from 'node:crypto';
import path from 'node:path';
import { DEFAULT_TEST_GROUP as GROUP } from './profile-controls.js';

const protocol='qq-ptt-v1'; // Change when the accepted wire contract changes.
const hash=value=>createHash('sha256').update(JSON.stringify(value)).digest('hex');
const digest=v=>typeof v==='string' && /^[a-f0-9]{64}$/.test(v);
const hostOK=v=>typeof v==='string' && /^\d{1,3}\.\d{1,3}\.\d{1,4}-\d{1,10}$/.test(v);
const shapeKeys=new Map([
  ['isInApplicationDataPath',['null','bool']], ['storeID',['null','store_number']],
  ['fileBizId',['null','zero','strzero','empty']],
  ['otherBusinessInfo',['null','object','enum','info_null','info_empty','info_record']],
  ['import_rich_media_context',['null','empty','view','buffer','array','map','object']]
]);
const exact=(v,keys)=>v && typeof v==='object' && !Array.isArray(v) && Object.keys(v).length===keys.length && keys.every(k=>Object.hasOwn(v,k));
export const voiceExtraDigest=extra=>hash(extra);
// Bind the account-specific Ptt parent, not a recording path or a calendar month.
// Call only on folders already checked by the media path validator.
export const voiceParentDigest=(uid,parent)=>hash([uid,path.resolve(parent).toLowerCase()]);
export const voiceFolderDigest=(uid,folder)=>voiceParentDigest(uid,path.resolve(folder,'../..'));
function validShape(s) {
  if(!exact(s,['guildId','folderKey','extraKey','ui','sizeType','extensions']) || !['','0'].includes(s.guildId) ||
    !digest(s.folderKey) || !digest(s.extraKey) || !['null','view','buffer','absent','map','array','object','excluded'].includes(s.ui) ||
    !['string','number'].includes(s.sizeType) || !Array.isArray(s.extensions) || s.extensions.length>shapeKeys.size)return false;
  const seen=new Set();
  for(const entry of s.extensions) {
    if(!Array.isArray(entry) || entry.length!==3)return false;
    const [k,kind,layout]=entry;
    if(seen.has(k) || !shapeKeys.get(k)?.includes(kind))return false;
    if(kind==='info_record' ? typeof layout!=='string' || !/^(null|number|string):(null|number|string):(null|string)$/.test(layout) : layout!==null)return false;
    seen.add(k);
  }
  return true;
}
function payload(uid,build,shape) {
  if(!hostOK(build) || (shape!==null && !validShape(shape)))throw Error('invalid_voice_profile');
  const fields={protocol,build,group:GROUP,shape};
  return {...fields,check:hash([uid,fields])};
}
function decode(uid,build,data) {
  if(!hostOK(build))return {state:'unavailable'};
  if(!data)return {state:'new'};
  if(!exact(data,['protocol','build','group','shape','check']) || data.protocol!==protocol || data.group!==GROUP || data.build!==build ||
     !validShape(data.shape) || data.check!==payload(uid,build,data.shape).check)return {state:'stale'};
  const {guildId,folderKey,extraKey,ui,sizeType,extensions}=data.shape;
  return {state:'ready',check:data.check,template:{peer:{chatType:2,peerUid:GROUP,guildId},folderKey,extraKey,
    shape:{ui,sizeType,allowed:new Map(extensions.map(([key,kind,layout])=>[key,{kind,layout:layout??undefined}]))}}};
}
export function createVoiceProfiles(store,build) {
  const retired=new Set();
  const load=uid=>{
    if(!hostOK(build))return {state:'unavailable'};
    try {
      const result=decode(uid,build,store.readVoiceCalibration(uid));
      return result.check && retired.has(result.check)?{state:'stale'}:result;
    } catch {return {state:'stale'};}
  };
  return Object.freeze({load,
    save(uid,template) {
      if(!hostOK(build) || !template.folder)return null;
      const {ui,sizeType,allowed}=template.shape;
      const data=payload(uid,build,{guildId:template.peer.guildId,folderKey:voiceFolderDigest(uid,template.folder),
        extraKey:voiceExtraDigest(template.extra),ui,sizeType,
        extensions:[...allowed].map(([key,{kind,layout}])=>[key,kind,layout??null])});
      store.saveVoiceCalibration(uid,data);
      retired.delete(data.check);
      return load(uid).check===data.check ? data.check : null;
    },
    invalidate(uid,check) {
      // An earlier session must not erase a different, newer calibration.
      if(!check || load(uid).check!==check)return false;
      retired.add(check);
      store.saveVoiceCalibration(uid,payload(uid,build,null));
      return true;
    }
  });
}
