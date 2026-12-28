// Host only. A calibrated login/window owns one of these inboxes. No directory scan,
// download endpoint, renderer-chosen pathname or persistent picture index.
import path from 'node:path';
import { randomInt } from 'node:crypto';
import { constants, promises as fs } from 'node:fs';
import { setTimeout as pause } from 'node:timers/promises';
import { MAX_PICKED_BYTES, sanitizeWorkbenchImage } from './workbench-media.js';

const TTL=90000, JOIN=6000, LIMIT=16, MAX_IMAGES=3;
const fail=code=>{ throw Object.assign(Error(code),{code}); };
const own=(o,k)=>o && typeof o==='object' ? Object.getOwnPropertyDescriptor(o,k)?.value : undefined;
const key=p=>process.platform==='win32'?p.toLowerCase():p;
const same=(a,b)=>a.isFile() && b.isFile() && a.nlink===1 && b.nlink===1 && a.dev===b.dev && a.ino===b.ino &&
  a.size===b.size && a.mtimeMs===b.mtimeMs && a.ctimeMs===b.ctimeMs;
const digestPattern=/^[a-f0-9]{32}$/i;
const packetData=new WeakMap();

// A one-use, non-serializable grant links the prepared pixels to the first Pi request only.
// Operator-confirmed single favorite preview; bytes were rebuilt by sanitizeWorkbenchImage.
export function stickerPreviewPacket(image,live){
  if(!image?.dataUrl||!live())fail('IMAGE_BINDING');
  const packet=Object.freeze({});packetData.set(packet,{urls:[image.dataUrl],live});return packet;
}
export function takePicturePacket(ticket) {
  const value=packetData.get(ticket); packetData.delete(ticket);
  if(!value || !value.live()) fail('MODEL_REQUEST_INVALID');
  return value.urls;
}

function pathsOf(pic) {
  const values=['sourcePath','originImagePath','originalImagePath','filePath','localPath','thumbnailPath','thumbPath'].map(k=>own(pic,k));
  const thumbs=own(pic,'thumbPath');
  if(thumbs instanceof Map) {
    try {
      let n=0; for(const item of Map.prototype.values.call(thumbs)) { if(++n>16) break; values.push(item); }
    } catch { /* unusable map */ }
  } else if (thumbs && typeof thumbs==='object') {
    for(const id of ['0','1','2','3','4','5','720','198','140','300','1080']) values.push(own(thumbs,id));
  }
  return values.filter(v=>typeof v==='string' && v.length>0 && v.length<=1024);
}
function project(pic,root,month) {
  const digests=['md5HexStr','md5','fileMd5','fileMD5'].map(k=>own(pic,k)).filter(v=>v!=null && v!=='');
  if(digests.some(d=>typeof d!=='string' || !digestPattern.test(d) || d.toLowerCase()!==digests[0].toLowerCase())) fail('IMAGE_BINDING');
  let digest=digests[0]?.toLowerCase(), folder;
  const candidates=new Map();
  const paths=pathsOf(pic);
  for(const raw of paths) {
    if(!path.isAbsolute(raw) || /^[\\/]{2}/.test(raw) || /[\x00-\x1f*?"<>|]/.test(raw) || raw.slice(2).includes(':') || /(?:^|[\\/])\.{1,2}(?:[\\/]|$)/.test(raw)) continue;
    const file=path.resolve(raw), rel=path.relative(root,file).split(path.sep).join('/');
    const match=/^([1-9]\d{4,13})\/nt_qq\/nt_data\/Pic\/(\d{4}-\d{2})\/(Ori|Thumb)\/([a-f0-9]{32})(?:_(\d{1,4}))?\.(jpg|jpeg|png)$/i.exec(rel);
    if(!match || match[2]!==month || (match[3].toLowerCase()==='ori')!==(match[5]===undefined)) continue;
    const base=path.dirname(path.dirname(file)), id=match[4].toLowerCase();
    if(digest && id!==digest || folder && key(folder)!==key(base)) fail('IMAGE_BINDING');
    folder=base;digest=id;
    candidates.set(file,match[5]===undefined?'original':'thumbnail');
  }
  if(!digest && paths.length) fail('IMAGE_BINDING');
  if(folder) {
    // QQ commonly supplies the not-yet-downloaded Ori path but writes only _0 / _720 thumbnails.
    for(const ext of ['jpg','png']) candidates.set(path.join(folder,'Ori',digest+'.'+ext),'original');
    for(const suffix of ['_0.jpg','_720.jpg','_0.png','_720.png']) candidates.set(path.join(folder,'Thumb',digest+suffix),'thumbnail');
  }
  const files=[...candidates].sort((a,b)=>rank(a)-rank(b));
  return {digest,account:folder?path.relative(root,folder).split(path.sep)[0]:null,files};
}
function rank([file,kind]) { return kind==='original'?0:/_0\./i.test(file)?1:/_720\./i.test(file)?2:3; }
async function readFile(root,file,nativeImage,check) {
  const parts=path.relative(root,file).split(path.sep);
  if(parts.length!==7 || parts.some(c=>!c || c==='..') || path.isAbsolute(parts[0])) fail('IMAGE_BINDING');
  let current=root, handle, bytes;
  try {
    check();
    for(const part of ['',...parts.slice(0,-1)]) {
      if(part) current=path.join(current,part);
      const st=await fs.lstat(current);
      if(!st.isDirectory() || st.isSymbolicLink()) fail('IMAGE_BINDING');
    }
    const stat=await fs.lstat(file);
    if(!stat.isFile() || stat.nlink!==1 || stat.isSymbolicLink() || key(await fs.realpath(file))!==key(file)) fail('IMAGE_BINDING');
    if(stat.size<20 || stat.size>MAX_PICKED_BYTES) fail('IMAGE_SIZE');
    check(); handle=await fs.open(file,constants.O_RDONLY|(constants.O_NOFOLLOW??0));
    if(!same(stat,await handle.stat())) fail('IMAGE_BINDING');
    bytes=Buffer.alloc(stat.size);
    for(let pos=0;pos<bytes.length;) {
      check(); const {bytesRead}=await handle.read(bytes,pos,Math.min(65536,bytes.length-pos),pos);
      if(!bytesRead) fail('IMAGE_CACHE_MISSING'); pos+=bytesRead;
    }
    if(!same(stat,await handle.stat()) || !same(stat,await fs.lstat(file)) || key(await fs.realpath(file))!==key(file)) fail('IMAGE_BINDING');
    check();
    try { return sanitizeWorkbenchImage(nativeImage,bytes); }
    catch(e) { if(['IMAGE_SIZE','IMAGE_HOST_UNAVAILABLE'].includes(e?.code)) throw e; fail('IMAGE_FORMAT'); }
  } finally { bytes?.fill(0); if(handle) await handle.close().catch(()=>{}); }
}

// Never let an unrelated text turn, an older picture or a second speaker select another person's file.
const referencesPicture=text=>/(?:这|那|上|刚|刚才|刚发的|刚刚的|发的|前面|我发的|之前的)(?:一)?(?:张|个)?(?:图|照片|相片|截图|图片|画面)|图片|表情包|这[个张]表情|照片|相片|截图|识图|看图|图里|图中|图上|看看这|帮我看|看一?下这|这(?:个|是|个是)?(?:啥|什么)|这张|看得到吗|能看到吗|这是什么|\b(?:image|photo|picture|screenshot)\b/iu.test(text);
const knownErrors=new Set(['IMAGE_BINDING','IMAGE_CACHE_MISSING','IMAGE_FORMAT','IMAGE_SIZE','IMAGE_HOST_UNAVAILABLE','IMAGE_EXPIRED','IMAGE_NO_PATH']);
export const isPictureError=code=>knownErrors.has(code);
export function createPictureInbox({root,nativeImage,now=Date.now,standalone=false,onSolo,notify}) {
  if(!root || !path.isAbsolute(root) || !nativeImage?.createFromBuffer || !nativeImage?.createFromBitmap) fail('IMAGE_HOST_UNAVAILABLE');
  root=path.resolve(root);
  const recent=new Map(), tickets=new WeakMap(), abort=new AbortController();
  let account=null,closed=false;
  const stats={received:0,prepared:0,answered:0,failed:0,last:'ready'};
  const change=code=>{stats.last=code;notify(code);};
  function forget(sender) {
    const r=recent.get(sender); if(!r) return;
    clearTimeout(r.solo); clearTimeout(r.expiry); recent.delete(sender);
  }
  function projectAll(m) {
    if(!m.pictures?.length || m.pictures.length>MAX_IMAGES) fail('IMAGE_SIZE');
    const month=new Date(m.timestampMs+8*3600000).toISOString().slice(0,7);
    const images=m.pictures.map(p=>project(p,root,month));
    const ids=new Set(images.map(i=>i.account).filter(Boolean));
    if(ids.size>1 || account && ids.size && !ids.has(account)) fail('IMAGE_BINDING');
    return images;
  }
  function capture(m) {
    if(closed) return;
    const prior=recent.get(m.senderUid);
    if(prior && m.timestampMs<prior.time) return;
    forget(m.senderUid);
    if(recent.size>=LIMIT) forget(recent.keys().next().value);
    const ticket=Object.freeze({}), r={ticket,sender:m.senderUid,group:m.groupId,id:m.id,time:m.timestampMs,created:now()};
    try { r.images=projectAll(m); account??=r.images.find(i=>i.account)?.account; } catch(e) { r.error=isPictureError(e.code)?e.code:'IMAGE_BINDING'; }
    tickets.set(ticket,r); recent.set(r.sender,r); stats.received++;
    r.expiry=setTimeout(()=>{ if(recent.get(r.sender)===r) forget(r.sender); },TTL);r.expiry.unref?.();
    if(standalone && !m.realMention && !m.text && !r.error) {
      r.solo=setTimeout(()=>{ if(!closed && recent.get(r.sender)===r && now()-r.created<TTL)
        onSolo({senderUid:r.sender,id:r.id,realMention:false,text:'（群友单独发来图片，请根据画面判断是否值得接话）'},ticket);
      },JOIN); r.solo.unref?.();
    }
    change(r.error || (r.images.every(i=>i.files.length)?'received':'waiting_path'));
    return ticket;
  }
  function update(m) {
    const r=recent.get(m.senderUid);
    if(closed || !r || r.error || m.id!==r.id || m.groupId!==r.group || !m.pictures?.length) return;
    let images; try {images=projectAll(m);} catch {return;}
    if(images.length!==r.images.length || images.some((i,k)=>r.images[k].digest && i.digest!==r.images[k].digest)) return;
    account??=images.find(i=>i.account)?.account;
    for(const [i,item] of images.entries()) if(!r.images[i].files.length && item.digest) r.images[i]=item;
    if(stats.last==='waiting_path' && r.images.every(i=>i.files.length)) change('received');
  }
  function follow(m) {
    const r=recent.get(m.senderUid);
    if(closed || !r || r.group!==m.groupId || m.timestampMs<r.time || now()<r.created || now()-r.created>=TTL ||
        !referencesPicture(m.text) && !(m.realMention && !m.text)) return;
    clearTimeout(r.solo); return r.ticket;
  }
  async function prepare(ticket,input,active) {
    const r=tickets.get(ticket);
    const check=()=>{
      if(closed || abort.signal.aborted || !active()) fail('AGENT_CANCELLED');
      if(!r || r.sender!==input.senderUid || r.group!==input.groupId) fail('IMAGE_BINDING');
      if(now()<r.created || now()-r.created>=TTL) fail('IMAGE_EXPIRED');
    };
    check(); if(r.error) fail(r.error);
    change('loading');
    const urls=[]; let thumb=false;
    for(let i=0;i<r.images.length;i++) {
      let result,reason='IMAGE_NO_PATH';
      for(const ms of [0,200,500,900]) {
        if(ms) await pause(ms,undefined,{signal:abort.signal});
        check();
        for(const [file,kind] of r.images[i].files) {
          try {
            result=await readFile(root,file,nativeImage,()=>{if(closed) fail('AGENT_CANCELLED');});
            thumb ||= kind==='thumbnail';break;
          }
          catch(e) {
            if(['IMAGE_BINDING','AGENT_CANCELLED','IMAGE_HOST_UNAVAILABLE'].includes(e?.code)) throw e;
            if(isPictureError(e?.code)) reason=e.code;
            else if(reason==='IMAGE_NO_PATH') reason='IMAGE_CACHE_MISSING';
          }
        }
        if(result || ['IMAGE_FORMAT','IMAGE_SIZE'].includes(reason)) break;
      }
      check(); if(!result) fail(reason); urls.push(result.dataUrl);
    }
    const packet=Object.freeze({});
    packetData.set(packet,{urls:Object.freeze(urls),live:()=>{check();return true;}});
    stats.prepared++; change(thumb?'thumbnail_ready':'original_ready'); return packet;
  }
  return Object.freeze({capture,update,follow,prepare,
    source(ticket,input){const r=tickets.get(ticket);return r&&r.group===input.groupId&&r.sender===input.senderUid&&now()-r.created<TTL?r.id:null;},
    result(code){ if(closed)return; if(code==='model_returned') stats.answered++; else stats.failed++; change(code); },
    stats:()=>({...stats}),
    close(){ closed=true;abort.abort();for(const sender of recent.keys()) forget(sender); }
  });
}

// A local operator can test whether a provider really accepts image_url. No QQ data,
// no paths, and no answer encoded in the prompt. Electron's Windows bitmap layout is BGRA.
export function createVisionChallenge(nativeImage, live) {
  if (!nativeImage?.createFromBitmap) fail('IMAGE_HOST_UNAVAILABLE');
  const colors=[[0,0,255,255],[0,255,0,255],[255,0,0,255],[0,255,255,255]];
  const palette='RGBY', width=480, height=320, pixels=Buffer.alloc(width*height*4);
  let answer='';
  try {
    for(let i=0;i<6;i++) {
      const code=randomInt(colors.length);answer+=palette[code];
      const pixel=Buffer.from(colors[code]);
      for(let row=0;row<160;row++) {
        const start=((Math.floor(i/3)*160+row)*width+(i%3)*160)*4;
        pixels.fill(pixel,start,start+160*4);
      }
    }
    const jpeg=nativeImage.createFromBitmap(pixels,{width,height,scaleFactor:1}).toJPEG(90);
    if(!Buffer.isBuffer(jpeg) || jpeg.length<20 || jpeg.length>196608) fail('IMAGE_HOST_UNAVAILABLE');
    const packet=Object.freeze({});
    packetData.set(packet,{live,urls:['data:image/jpeg;base64,'+jpeg.toString('base64')]});
    return {packet,match:value=>typeof value==='string' && value.toUpperCase().replace(/[\s,，]/gu,'')===answer};
  } finally {pixels.fill(0);}
}
