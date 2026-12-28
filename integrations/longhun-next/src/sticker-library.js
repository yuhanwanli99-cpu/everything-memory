// Host-only. Raw QQ rows and cache paths live for the bound window only.
import {createHash} from 'node:crypto';
import {constants,promises as fs} from 'node:fs';
import path from 'node:path';
import {sanitizeWorkbenchImage} from './workbench-media.js';
import {scrubMemory} from './memory-policy.js';
export const stickerDefaults=Object.freeze({enabled:false,collect:false,send:false,solo:false,vision:false,notes:false,remark:false,
  collectMinute:2,collectHour:10,sendMinute:3,repeatSeconds:300});
export const stickerFail=code=>{throw Object.assign(Error(code),{code});};
export const own=(v,k)=>v && typeof v==='object'?Object.getOwnPropertyDescriptor(v,k)?.value:undefined;
export const exact=(v,keys)=>!!v && typeof v==='object' && !Array.isArray(v) && Reflect.ownKeys(v).length===keys.length &&
  keys.every(k=>Object.hasOwn(Object.getOwnPropertyDescriptor(v,k)??{},'value'));
export const stamp=(uid,md5)=>'st_'+createHash('sha256').update(uid+'\0'+md5.toLowerCase()).digest('hex').slice(0,20);
export const stickerId=id=>typeof id==='string' && /^st_[0-9a-f]{20}$/.test(id);
export const hashOK=v=>typeof v==='string' && /^[a-f\d]{32}$/i.test(v);
const range=(v,lo,hi)=>Number.isSafeInteger(v)&&v>=lo&&v<=hi;
export function cleanNote(v,max=64){
  return typeof v==='string' && v.length<=max && v===v.trim() && !/[\p{Cc}\p{Cf}\p{Cs}\u2028\u2029<>]|(?:https?|file):|[\\/]|龙魂(?:校准|测试)-|\bu_[\w-]{4,}|\bsk-[\w-]{5,}/iu.test(v) && scrubMemory(v)===v;
}
export function stickerSettings(v){
  if(!exact(v,Object.keys(stickerDefaults)) || Object.keys(stickerDefaults).some(k=>typeof v[k]!==typeof stickerDefaults[k]) ||
    !range(v.collectMinute,1,6)||!range(v.collectHour,1,60)||!range(v.sendMinute,1,10)||!range(v.repeatSeconds,1,86400))stickerFail('STICKER_INVALID');
  return Object.freeze({...v});
}
export const emptyBook=()=>({items:[],sends:[],adds:[]});
export function checkBook(book){
  if(!exact(book,['items','sends','adds']) || !Array.isArray(book.items) || book.items.length>220 ||
     ![book.sends,book.adds].every(a=>Array.isArray(a)&&a.length<=60&&a.every(n=>range(n,0,Number.MAX_SAFE_INTEGER))) ||
     !book.items.every(x=>exact(x,['id','note','used','last'])&&stickerId(x.id)&&cleanNote(x.note)&&range(x.used,0,1e9)&&range(x.last,0,Number.MAX_SAFE_INTEGER)))stickerFail('STICKER_INVALID');
  return structuredClone(book);
}
// Record attempts before dispatch. A lost reply cannot release the cooldown or cause a retry.
export function createStickerBook({load,save,config,now}){
  function mutate(fn){const b=checkBook(load());const time=now();
    b.sends=b.sends.filter(t=>time-t<60000);b.adds=b.adds.filter(t=>time-t<3600000);
    function item(id){let r=b.items.find(x=>x.id===id);if(!r){
      if(b.items.length>=220){const i=b.items.findIndex(v=>!v.note && time-v.last>86400000);if(i===-1)stickerFail('STICKER_FULL');b.items.splice(i,1);}
      b.items.push(r={id,note:'',used:0,last:0});}return r;}
    fn(b,item,time);save(checkBook(b));
  }
  return {read:()=>new Map(checkBook(load()).items.map(v=>[v.id,v])),
    note(id,text){if(!cleanNote(text))stickerFail('STICKER_INVALID');mutate((b,get)=>{get(id).note=text;});},
    reserve(kind,id){mutate((b,get,time)=>{
      if(kind==='collect'){
        if(b.adds.length>=config.collectHour||b.adds.filter(t=>time-t<60000).length>=config.collectMinute)stickerFail('STICKER_RATE');
        b.adds.push(time);
      }else{
        const row=get(id);if(b.sends.length>=config.sendMinute || (row.last && time-row.last<config.repeatSeconds*1000))stickerFail('STICKER_RATE');
        row.last=time;b.sends.push(time);
      }
    });},
    sent(id){mutate((b,get)=>get(id).used++);}
  };
}
export function favoriteRows(packet){
  const source=Array.isArray(packet)&&packet.length===1?own(packet,'0'):packet;
  const found=[];let budget=64;
  function visit(o,depth){
    if(!o||typeof o!=='object'||--budget<0||depth>3)return;
    if(Array.isArray(o)){
      if(o.length>500)stickerFail('STICKER_LIST_SHAPE');
      const entries=Array.from({length:o.length},(_,i)=>own(o,i));
      if(entries.length && entries.every(r=>hashOK(own(r,'md5')) && (typeof own(r,'emoPath')==='string'||typeof own(r,'resId')==='string')))found.push(entries);
      return;
    }
    for(const key of Object.keys(o).slice(0,32)){
      const value=own(o,key);
      if(Array.isArray(value)&&!value.length&&/^(?:favEmojiList|emojiList|emojis|favEmojis|list|rows|items|emojiInfoList|favEmojiInfoList)$/i.test(key))found.push([]);
      else visit(value,depth+1);
    }
  }
  visit(source,0);const hits=found.some(a=>a.length)?found.filter(a=>a.length):found;
  if(hits.length!==1)stickerFail('STICKER_LIST_SHAPE');return hits[0];
}
export function cacheIdentity(root,file,kind){
  if(!root||typeof file!=='string'||!path.isAbsolute(file)||file.length>1024||/^[\\/]{2}|[\0-\x1f*?<>|"]|(?:^|[\\/])\.{1,2}(?:$|[\\/])/.test(file)||file.slice(2).includes(':'))return null;
  const parts=path.relative(root,file).split(path.sep);
  if(!/^[1-9]\d{4,13}$/.test(parts[0])||parts[1]!=='nt_qq'||parts[2]!=='nt_data'||parts.length<5||parts.length>10)return null;
  if(kind==='incoming'?!/^Pic\/\d{4}-\d\d\/Ori\/[a-f\d]{32}\.(?:png|gif|jpeg|jpg)$/i.test(parts.slice(3).join('/')):parts[3]!=='Emoji')return null;
  if(!parts.slice(4).every(k=>/^[a-zA-Z0-9_.() -]{1,180}$/.test(k)&&!/[. ]$/.test(k)))return null;
  return parts[0];
}
const same=(a,b)=>a.isFile()&&b.isFile()&&a.nlink===1&&b.nlink===1&&a.dev===b.dev&&a.ino===b.ino&&a.size===b.size&&a.mtimeMs===b.mtimeMs&&a.ctimeMs===b.ctimeMs;
const pathKey=p=>process.platform==='win32'?p.toLowerCase():p;
// Read only the bound original supplied by the native row, never a guessed file or a URL.
export async function readSticker(root,item,nativeImage,active,preview=false){
  const {file,account,kind,md5}=item;
  const check=()=>{if(!active())stickerFail('STICKER_CANCELLED');};check();
  if(!account || cacheIdentity(root,file,kind)!==account||!hashOK(md5))stickerFail('STICKER_CACHE');
  let fd,bytes;
  try{
    const target=path.resolve(file);let dir=root;
    for(const part of ['',...path.relative(root,target).split(path.sep).slice(0,-1)]){
      dir=path.join(dir,part);const st=await fs.lstat(dir);if(st.isSymbolicLink()||!st.isDirectory())stickerFail('STICKER_CACHE');
    }
    const st=await fs.lstat(target);
    if(!same(st,st)||st.isSymbolicLink()||st.size<24||st.size>6*1024*1024||pathKey(await fs.realpath(target))!==pathKey(target))stickerFail('STICKER_CACHE');
    check();fd=await fs.open(target,constants.O_RDONLY|(constants.O_NOFOLLOW||0));if(!same(st,await fd.stat()))stickerFail('STICKER_CACHE');
    bytes=Buffer.alloc(st.size);for(let offset=0;offset<bytes.length;){check();const {bytesRead}=await fd.read(bytes,offset,bytes.length-offset,offset);if(!bytesRead)stickerFail('STICKER_CACHE');offset+=bytesRead;}
    if(!same(st,await fd.stat())||!same(st,await fs.lstat(target))||createHash('md5').update(bytes).digest('hex')!==md5)stickerFail('STICKER_DIGEST');
    check();let width,height,image;const gif=/^GIF8[79]a$/.test(bytes.toString('ascii',0,6));
    if(gif){width=bytes.readUInt16LE(6);height=bytes.readUInt16LE(8);
      if(!width||!height||width*height>4000000||width>4096||height>4096||bytes.at(-1)!==59)stickerFail('STICKER_FORMAT');
      if(preview){const first=nativeImage.createFromBuffer(bytes);if(first.isEmpty())stickerFail('STICKER_FORMAT');image=sanitizeWorkbenchImage(nativeImage,first.toJPEG(84));}
    }else{
      const checked=sanitizeWorkbenchImage(nativeImage,bytes);if(preview)image=checked;
      ({width,height}=nativeImage.createFromBuffer(bytes,{scaleFactor:1}).getSize());
      if(!range(width,1,8192)||!range(height,1,8192)||width*height>8000000)stickerFail('STICKER_FORMAT');
    }
    check();return {width,height,bytes:st.size,picType:gif?2000:1000,image,
      async unchanged(){
        check();const current=await fs.lstat(target);
        return same(st,current)&&!current.isSymbolicLink()&&pathKey(await fs.realpath(target))===pathKey(target);
      }};
  }catch(e){if(e.code?.startsWith?.('STICKER_'))throw e;stickerFail(e.code?.startsWith?.('IMAGE_')?'STICKER_FORMAT':'STICKER_CACHE');}
  finally{bytes?.fill(0);if(fd)await fd.close().catch(()=>{});}
}
