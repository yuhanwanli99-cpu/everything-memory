import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import {createPictureInbox, takePicturePacket} from '../src/auto-images.js';
import {createAutoInbox} from '../src/auto-runtime.js';

function fixture(t,standalone=false){
  const temp=fs.realpathSync(os.tmpdir()),root=fs.mkdtempSync(path.join(temp,'next-picture-'));
  const groupId='9900009901', senderUid='u_FixtureSpeaker', md5HexStr='a'.repeat(32);
  let ms=Date.parse('2026-12-13T19:01:34+08:00');
  const sourcePath=path.join(root,'123456789','nt_qq','nt_data','Pic','2026-12','Ori',md5HexStr+'.jpg');
  const jpeg=Buffer.from('ffd8ffc00011080002000203011100021100031100ffd9','hex');
  fs.mkdirSync(path.dirname(sourcePath),{recursive:true});fs.writeFileSync(sourcePath,jpeg);
  const changes=[],jobs=[],decoded=[];
  const inbox=createPictureInbox({root,now:()=>ms,notify:code=>changes.push(code),standalone,onSolo:(...args)=>jobs.push(args),
    nativeImage:{createFromBuffer(bytes){decoded.push(bytes.length);return {isEmpty:()=>false,getSize:()=>({width:2,height:2}),toBitmap:()=>Buffer.alloc(16)};},
    createFromBitmap:()=>({toJPEG:()=>jpeg})}});
  const picture=(overrides={})=>({senderUid,groupId,id:'99',timestampMs:ms,realMention:false,text:'',pictures:[{md5HexStr,sourcePath}],...overrides});
  t.after(()=>{inbox.close(); if(path.dirname(root)===temp && path.basename(root).startsWith('next-picture-') && fs.realpathSync(root)===root)fs.rmSync(root,{recursive:true,force:true});});
  return {inbox,sourcePath,picture,root,jobs,decoded,md5HexStr,changes,advance(n){ms+=n;}};
}

test('standalone images wait exactly six seconds, merge a same-user question, and leave no timers after stop',t=>{
  t.mock.timers.enable({apis:['setTimeout']});const x=fixture(t,true);
  const step=n=>{x.advance(n);t.mock.timers.tick(n);};
  const first=x.inbox.capture(x.picture());step(2000);
  const follow=x.picture({text:'你看看这张图片',id:'100'});
  for(const patch of [{senderUid:'u_Other'},{groupId:'556655'},{text:'我先出门了'}]) assert.equal(x.inbox.follow({...follow,...patch}),undefined);
  assert.equal(x.inbox.follow(follow),first);step(6000);assert.equal(x.jobs.length,0);
  const second=x.inbox.capture(x.picture({id:'101'}));step(5999);assert.equal(x.jobs.length,0);step(1);
  assert.equal(x.jobs.length,1);assert.equal(x.jobs[0][1],second);
  x.inbox.capture(x.picture({id:'102'}));x.inbox.close();step(100000);assert.equal(x.jobs.length,1);
});

test('picture references and prepared pixels cannot move between actors, sessions, groups or models and expire after 90s',async t=>{
  const x=fixture(t),m=x.picture(),ticket=x.inbox.capture(m);
  for(const other of [{...m,groupId:'222222'},{...m,senderUid:'u_Another'}])
    await assert.rejects(x.inbox.prepare(ticket,other,()=>true),{code:'IMAGE_BINDING'});
  assert.equal(x.decoded.length,0);
  const packet=await x.inbox.prepare(ticket,m,()=>true);
  assert.equal(JSON.stringify([ticket,packet]),'[{},{}]');
  assert.throws(()=>takePicturePacket(structuredClone(packet)),{code:'MODEL_REQUEST_INVALID'});
  assert.equal(takePicturePacket(packet).length,1);assert.throws(()=>takePicturePacket(packet),{code:'MODEL_REQUEST_INVALID'});
  x.advance(90000);assert.equal(x.inbox.follow(x.picture({text:'这是什么'})),undefined);
  await assert.rejects(x.inbox.prepare(ticket,m,()=>true),{code:'IMAGE_EXPIRED'});
});

test('picture reader rejects hardlinks, account-path changes, mismatched aliases and stopped grants',async t=>{
  const x=fixture(t),m=x.picture();fs.linkSync(x.sourcePath,path.join(x.root,'unauthorized.jpg'));
  let ticket=x.inbox.capture(m);
  await assert.rejects(x.inbox.prepare(ticket,m,()=>true),{code:'IMAGE_BINDING'});
  for(const patch of [{sourcePath:x.sourcePath.replace('123456789','987654321')},{fileMd5:'b'.repeat(32)}]) {
    ticket=x.inbox.capture(x.picture({pictures:[{...m.pictures[0],...patch}]}));
    await assert.rejects(x.inbox.prepare(ticket,m,()=>true),{code:'IMAGE_BINDING'});
  }
  assert.equal(x.decoded.length,0);x.inbox.close();
  await assert.rejects(x.inbox.prepare(ticket,m,()=>true),{code:'AGENT_CANCELLED'});
});

test('a queued image is never stolen by a text-only follow-up tool',async()=>{
  const box=createAutoInbox();const actor='u_Fixture';const input={directed:true,picture:{},text:'图片问题',senderUid:actor};
  const wait=box.followup(actor,1000,new AbortController().signal);box.offer(input);
  assert.equal(box.waiting,true);box.offer({directed:true,text:'续句',senderUid:actor});
  assert.equal((await wait).text,'续句');assert.equal(box.take(false).input,input);
});
