import test from 'node:test';
import assert from 'node:assert/strict';
import { createGroupSummary } from '../src/group-summary.js';

const uid = 'u_OnlyFixture', groupId = '100005', senderUid = 'u_OtherFixture';
const tick = () => new Promise(resolve => setImmediate(resolve));
function setup(scope = {}) {
  const route = {}, posts = [];
  const f = { now: 1800000001000, live: true, context: '群内观星活动集合', result: {id: 12, status: 'pending', duplicate: false} };
  const bridge = { async groupPost(action, body, signal, allow) {
    assert.equal(allow(), true); assert.equal(signal.aborted, false);
    posts.push({ action, body });
    if (action === 'recall') return { json:{context:f.context} };
    if (f.wait) await f.wait;
    return { json:f.result };
  } };
  const intake = createGroupSummary({uid, groupId, ...scope, mode:'only', bridge, now:()=>f.now, authorize: wc=>wc===route && f.live, notify:()=>{}});
  const record = (id, text, fields={}) => ({ senderUid, chatType:2, peerUid:scope.groupId ?? groupId, msgId:String(id),
    msgTime:f.now, elements:[
      { elementType:1, textElement:{atType:2,atNtUid:scope.uid ?? uid,content:'@助手'} },
      { elementType:1, textElement:{content:text} }
    ],...fields });
  assert.equal(intake.calibrate({}, f.now),false);
  assert.equal(intake.calibrate(route, f.now),true);
  return { f, intake, posts, record };
}

test('group intake is bound to account, group, sender and exact native event across sessions', async () => {
  const sent = [];
  for (const scope of [{},{},{groupId:'100006'},{uid:'u_NewAccount'}]) {
    const { intake, posts, record } = setup(scope);
    const r = record(5,'周末集合');
    intake.receive(r); intake.receive(r);
    intake.receive(record(6,'周末集合',{senderUid:'u_AnotherMember'}));
    await tick();
    assert.equal(posts.length,2);
    assert.notEqual(posts[0].body.speaker,posts[1].body.speaker);
    sent.push(posts[0].body);
    intake.close();
  }
  assert.deepEqual(sent[0],sent[1]);
  assert.equal(sent[0].account,sent[2].account);
  assert.notEqual(sent[0].account,sent[3].account);
  for(const key of ['group','speaker','event_id']) assert.equal(new Set(sent.map(s=>s[key])).size,3);
});

test('group recall rejects fabricated context, swapped actor, revived event, oversize text and credentials', async () => {
  const { f, intake, posts, record } = setup();
  const text = '周末集合';
  const input = {eventId:'5',senderUid,groupId,directed:true,wakeReason:'mention',text};
  const recall = patch => intake.recall({...input,...patch},()=>true);
  assert.equal(await recall(), '');
  intake.receive(record(5,text));
  await tick();
  for(const patch of [{groupId:'100006'},{senderUid:uid},{senderUid:'u_AnotherMember'},{text:'另一句话'},
    {eventId:'9'}, {directed:false},{wakeReason:'simulated'}, {voice:true},{picture:true}]) assert.equal(await recall(patch),'');
  assert.equal(posts.length,1);
  assert.equal(await recall(), f.context);
  for(const message of ['密码：123456', '密\u200b钥=隐藏', '好'.repeat(1201), '😀'.repeat(1201), undefined, null, []]) {
    f.context = message;
    assert.equal(await recall(),'');
  }
  f.context = '😀'.repeat(1200);
  assert.equal(await recall(),f.context);
  intake.close();
  assert.equal(await recall(),'');
});

test('group intake rejects stale queue entries and treats duplicate, failed, skipped and malformed receipts separately', async () => {
  const { f, intake, posts, record } = setup();
  let release;
  f.wait = new Promise(resolve=>{release=resolve;});
  for(let id=1;id<=6;id++) intake.receive(record(id,'观星'));
  await tick();
  assert.equal(posts.length,3);
  f.now+=60001; release(); await tick();
  assert.equal(posts.length,3); assert.equal(intake.snapshot().dropped,3);
  let id = 10;
  for(const status of ['done','failed','skipped','unknown']) {
    f.result = { id, status, duplicate:true };
    intake.receive(record(id++,'观星')); await tick();
  }
  assert.equal(intake.snapshot().duplicate,1);
  assert.equal(intake.snapshot().failed,3);
  intake.close();
});
