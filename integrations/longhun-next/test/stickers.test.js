import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {declarationMatrix} from '../scripts/compare-qqbridge.mjs';
import {stickerToolNames,stickerTurn} from '../src/stickers.js';
import {favoriteRows,cacheIdentity,createStickerBook,emptyBook,stickerDefaults,stamp,cleanNote} from '../src/sticker-library.js';
import {makeStickerRequest} from '../src/sticker-native.js';
import path from 'node:path';

test('stickers per-tool declarations match the actual conditional Pi schemas; IDs cannot be invented by callers',()=>{
  const entries=declarationMatrix().stickerOptIn;assert.deepEqual(entries.map(v=>v.name).sort(),[...stickerToolNames].sort());
  for(const d of entries){const saved=JSON.parse(readFileSync(new URL('../docs/tools/stickers/'+d.name+'.json',import.meta.url),'utf8'));
    assert.equal(saved.enabledByDefault,false);assert.deepEqual(saved.parameters,d.parameters);assert.equal(saved.description,d.description);
    assert.equal(d.parameters.additionalProperties,false);assert.ok(!('path' in d.parameters.properties));}
  const id=stamp('a','a'.repeat(32));assert.notEqual(id,stamp('b','a'.repeat(32)));
  const {tools}=stickerTurn({input:{},config:{...stickerDefaults,send:true,notes:true,remark:true,vision:true},items:[{id,note:'合成',last:0,used:0,available:true}],sensitive:()=>false,now:10000});
  assert.equal(tools.find(t=>t.name==='qq_set_sticker_remark'),undefined);
  const send=tools.find(t=>t.name==='qq_send_sticker');assert.ok(send.validate({id}));assert.equal(send.validate({id,group:'1'}),false);
  assert.equal(send.validate({id:stamp('other','a'.repeat(32))}),false);
  assert.equal(cleanNote('https://example.invalid/'),false);assert.equal(cleanNote('私密\n文本'),false);
});

test('stickers attempt quotas and repeated asset cooldown survive session restarts',()=>{
  let data=emptyBook(),now=1234000;const id=stamp('a','a'.repeat(32));
  const open=()=>createStickerBook({load:()=>data,save:next=>{data=next;},config:{...stickerDefaults,collectHour:2},now:()=>now});
  open().reserve('send',id);open().sent(id);open().note(id,'惊讶');now+=60001;
  assert.throws(()=>open().reserve('send',id),{code:'STICKER_RATE'});
  open().reserve('collect',id);open().reserve('collect',id);now+=60001;
  assert.throws(()=>open().reserve('collect',id),{code:'STICKER_RATE'});now+=3600000;
  open().reserve('send',id);open().reserve('collect',id);assert.equal(open().read().get(id).used,1);
});

test('stickers strict cache boundary and unambiguous data-only list parsing',()=>{
  const root=path.resolve('Base');const folder=path.join(root,'12345','nt_qq','nt_data');
  assert.equal(cacheIdentity(root,path.join(folder,'Emoji','a.png'),'favorite'),'12345');
  for(const f of [path.resolve('outside','a.png'),path.join(folder,'Pic','a.png'),path.join(root,'12345','nt_data','Emoji','a.png')])assert.equal(cacheIdentity(root,f,'favorite'),null);
  let reads=0;const trap=Object.defineProperty({},'md5',{get(){reads++;throw Error('getter');}});
  assert.throws(()=>favoriteRows({rows:[trap]}),{code:'STICKER_LIST_SHAPE'});assert.equal(reads,0);
  const row={md5:'a'.repeat(32),resId:'bound',emoPath:'x'};assert.equal(favoriteRows({result:0,data:{rows:[row]}})[0],row);
  assert.throws(()=>favoriteRows({items:[row],rows:[row]}),{code:'STICKER_LIST_SHAPE'});
  assert.throws(()=>makeStickerRequest('remark',row,null,{note:'备注'}),{code:'STICKER_REMARK_SETUP'});
});
