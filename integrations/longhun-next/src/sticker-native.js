// One narrow host -> trusted chat preload lease. No route/request supplied by the Agent or settings page.
import {randomUUID, randomBytes} from 'node:crypto';
import {isDeepStrictEqual} from 'node:util';
import path from 'node:path';
import {DEFAULT_TEST_GROUP as GROUP} from './profile-controls.js';
import {nativeMessage} from './qq-reception.js';
import {autoCallbackCode} from './auto-wire.js';
import {own,exact,cleanNote,hashOK,stickerFail} from './sticker-library.js';
const names=Object.freeze({list:'fetchFavEmojiList',collect:'addFavEmoji',send:'sendMsg',remark:'modifyFavEmojiDesc'});
const command=op=>'nodeIKernelMsgService/'+names[op];
export const stickerClaim='longhun-next:claimSticker';
export function makeStickerRequest(op,item,media,opts={}) {
  if(op==='list')return {resId:opts.cursor||'',count:100,backwardFetch:true,forceRefresh:!!opts.refresh};
  if(!hashOK(item?.md5))stickerFail('STICKER_INVALID');
  if(op==='collect')return {req:{isMarkFace:false,emojiPath:item.file,fileSize:String(media.bytes),fileName:path.basename(item.file),md5:item.md5,isOrigin:true,emojiId:'',packageId:0}};
  if(op==='send'){
    const pic={md5HexStr:item.md5,picWidth:media.width,picHeight:media.height,fileSize:String(media.bytes),fileName:path.basename(item.file),
      sourcePath:item.file,thumbPath:new Map(),original:true,picSubType:1,picType:media.picType,fileUuid:'',fileSubId:'',thumbFileSize:0,summary:''};
    return {msgId:'7'+Array.from(randomBytes(18),b=>String(b%10)).join(''),peer:{chatType:2,peerUid:GROUP,guildId:''},
      msgElements:[{elementType:2,elementId:'',picElement:pic,extBufForUI:new Uint8Array(0)}],msgAttributeInfos:new Map()};
  }
  if(op==='remark'){
    if(!cleanNote(opts.note,20)||!opts.note||!item.resId||!opts.format)stickerFail('STICKER_REMARK_SETUP');
    const id=opts.format.id==='numeric'?item.emoId:opts.format.id==='string'?String(item.emoId):'';
    if(id==null||id==='undefined')stickerFail('STICKER_INVALID');
    const req={emojiId:id,resId:item.resId,md5:item.md5,desc:opts.note};
    return opts.format.wrapper==='direct'?req:{[opts.format.wrapper]:req};
  }
  stickerFail('STICKER_INVALID');
}
// An unobserved remark envelope cannot be inferred from the method name. Learn
// only closed shape enums on an explicit, short-lived manual calibration.
function remarkShape(body,item){
  const wrapper=exact(body,['req'])?'req':exact(body,['request'])?'request':'direct';
  const v=wrapper==='direct'?body:own(body,wrapper);
  if(!exact(v,['emojiId','resId','md5','desc'])||!hashOK(v.md5)||v.md5.toLowerCase()!==item.md5||!item.resId||item.resId!==v.resId||!cleanNote(v.desc,20)||!v.desc)return null;
  const id=v.emojiId===''?'empty':item.emoId!=null&&v.emojiId===item.emoId?'numeric':item.emoId!=null&&v.emojiId===String(item.emoId)?'string':null;
  return id?{format:{wrapper,id},note:v.desc}:null;
}
export function openStickerWire({wc,uid,allowChat,live,now=Date.now,notify,timeout=12000}){
  const up='RM_IPCFROM_RENDERER'+wc.id;let pending,closed=false;
  const valid=p=>p && !closed && p===pending && now()>=p.at && now()<p.end && live() && !p.signal?.aborted;
  function finish(p,code){
    if(!p||p!==pending)return;pending=null;clearTimeout(p.timer);p.signal?.removeEventListener('abort',p.abort);
    if(p.nonce)try{wc.send('longhun-next:auto-cancel',p.nonce);}catch{}
    if(code)p.reject(Object.assign(Error(code),{code}));else p.resolve({packet:p.packet,learned:p.learned});
  }
  function complete(p){if(p.wire&&p.ack&&(p.op!=='send'||p.echo))finish(p,valid(p)?null:'STICKER_CANCELLED');}
  function claim(event,input){const p=pending;
    if(!p?.nonce||!exact(input,['nonce'])||input.nonce!==p.nonce||p.claimed||event.sender!==wc||!allowChat(event)||!valid(p)||now()-p.at>=3000)return null;
    if(p.checking)return null;
    const issue=ok=>{
      if(!ok||!valid(p)||now()-p.at>=3000||!allowChat(event)){finish(p,ok?'STICKER_CANCELLED':'STICKER_CACHE');return null;}
      p.claimed=true;notify('claimed_'+p.op);
      return {nonce:p.nonce,webContentsId:wc.id,callbackId:p.callback,expiresAt:p.at+3000,op:p.op,body:p.body};
    };
    p.checking=true;
    return p.unchanged?p.unchanged().then(issue).catch(()=>{finish(p,'STICKER_CACHE');return null;}):issue(true);
  }
  function observed(event,meta,frame){const p=pending;
    if(!p||p.wire||event?.sender!==wc||!allowChat(event)||!valid(p))return;
    const cb=own(meta,'callbackId');if(p.op==='learn' ? own(frame,'cmdName')!==command('remark') : cb!==p.callback || !p.claimed)return;
    if(!exact(meta,['type','eventName','peerId','callbackId'])||meta.type!=='request'||meta.peerId!==wc.id||meta.eventName!=='ntApi'||typeof cb!=='string'||!cb||cb.length>128||
      !exact(frame,['cmdName','cmdType','payload'])||frame.cmdName!==command(p.op==='learn'?'remark':p.op)||frame.cmdType!=='invoke'||!Array.isArray(frame.payload)||frame.payload.length!==2||own(frame.payload,1)!==undefined)return finish(p,'STICKER_WIRE');
    if(p.op==='learn'){
      p.learned=remarkShape(own(frame.payload,0),p.item);if(!p.learned)return finish(p,'STICKER_REMARK_SHAPE');p.callback=cb;
    }else if(!isDeepStrictEqual(own(frame.payload,0),p.body))return finish(p,'STICKER_WIRE');
    p.wire=true;notify('wire_'+p.op);complete(p);
  }
  const message=(event,name,...args)=>{if(name===up)observed(event,...args);};
  function callback(id,packet){const p=pending;if(!id||!p||p.callback!==id)return false;
    if(!p.wire||!valid(p)){finish(p,'STICKER_WIRE');return true;}
    const code=autoCallbackCode(packet);const row=Array.isArray(packet)?own(packet,0):packet;
    const rejected=v=>own(v,'error')||own(v,'success')===false||own(v,'isError')===true||
      ['errCode','errorCode','code','retCode'].some(k=>![undefined,null,'',0,'0'].includes(own(v,k)));
    if(code!==0||rejected(row)||rejected(own(row,'result'))){
      const message=own(row,'message')??own(row,'errMsg');
      if(typeof message==='string'){
        const tokens=new Set((message.slice(0,384).match(/[A-Za-z_]\w*/g)??[]).map(k=>k.toLowerCase().replaceAll('_','')));
        const field=['resId','count','backwardFetch','forceRefresh','emojiPath','fileName','md5','packageId','fileSize','desc','emojiId','picSubType','picType','sourcePath','thumbPath','picElement','msgElements','msgId','peer','req'].find(k=>tokens.has(k.toLowerCase()));
        if(field)notify('unexpected_'+p.op+'_'+field);
      }
      finish(p,code===null?'STICKER_CALLBACK_SHAPE':'STICKER_REJECTED');return true;
    }
    if(!p.ack){p.ack=true;p.packet=packet;notify('ack_'+p.op);}complete(p);return true;
  }
  function echo(record){const p=pending;if(p?.op!=='send'||!p.wire||!valid(p))return;
    const m=nativeMessage(record,now(),p.at-1500,GROUP,null,false,true);
    if(!m||m.senderUid!==uid||m.id!==p.body.msgId||m.pictures?.length!==1||m.text||own(record,'elements')?.length!==1)return;
    const digest=own(m.pictures[0],'md5HexStr');
    if(!hashOK(digest)||digest.toLowerCase()!==p.item.md5)return finish(p,'STICKER_ECHO_MISMATCH');
    p.echo=true;notify('echo_send');complete(p);
  }
  function request(op,item,media,options={}){
    if(pending)stickerFail('STICKER_BUSY');if(closed||!live()||options.signal?.aborted)stickerFail('STICKER_CANCELLED');
    const at=now(),learn=op==='learn';const body=learn?null:makeStickerRequest(op,item,media,options);
    return new Promise((resolve,reject)=>{
      const ms=learn?60000:timeout;
      const p=pending={op,item,body,unchanged:media?.unchanged,at,end:at+ms,signal:options.signal,nonce:learn?null:randomUUID(),callback:learn?null:randomUUID(),resolve,reject};
      p.abort=()=>finish(p,'STICKER_CANCELLED');p.signal?.addEventListener('abort',p.abort,{once:true});
      p.timer=setTimeout(()=>finish(p,!p.claimed&&!learn?'STICKER_UNCLAIMED':p.ack?'STICKER_NO_ECHO':'STICKER_TIMEOUT'),ms);p.timer.unref?.();
      try{if(learn)notify('learning_remark');else wc.send('longhun-next:sticker-ready',p.nonce);}catch{finish(p,'STICKER_CANCELLED');}
    });
  }
  function close(){if(closed)return;closed=true;finish(pending,'STICKER_CANCELLED');wc.ipc.removeHandler(stickerClaim);wc.ipc.removeListener(up,observed);wc.removeListener('ipc-message',message);}
  wc.ipc.handle(stickerClaim,claim);try{wc.ipc.on(up,observed);wc.on('ipc-message',message);}catch(e){close();throw e;}
  return Object.freeze({request,callback,echo,close});
}
