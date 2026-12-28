'use strict';

// Fake main-window IPC only. No QQ client, accounts or files.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { createHistory } = require('./history.cjs');

const uid = 'u_QQTestReader', speaker = 'u_OtherTest', group = '1234567890';
const other = '67890012', epoch = Math.floor(Date.now() / 1000) - 365 * 86400;
const msgId = seq => String(7000000000000000000n + BigInt(seq));
const message = (seq, changes = {}) => ({
  msgId: msgId(seq), msgSeq: String(seq), msgTime: epoch + seq, isHistory: true,
  peerUid: group, senderUid: speaker, chatType: 2,
  elements: [{ elementType: 1, textElement: { content: '测试群周六下午集合。' } }], ...changes,
});
function setup({ legacy = false, timeout = 100 } = {}) {
  const wc = { id: 8, mainFrame: { url: 'app://qqnt/index.html#/main/message', routingId: 8, processId: 2 },
    ipc: new EventEmitter(), isDestroyed: () => false };
  const calls = [], counts = [];
  const env = { current: uid, wc, calls, counts, timeout, handlers: {} };
  const transport = createHistory({ current: () => env.current, windows: () => [wc], count: k => counts.push(k), timeout });
  const down = legacy ? 'IPC_DOWN_8' : 'RM_IPCFROM_MAIN8';
  const up = legacy ? 'IPC_UP_8' : 'RM_IPCFROM_RENDERER8';
  function receive(header, data) { return transport.observe(wc, down, [header, data]); }
  function update(ids, updateType = 0, event = 'onGroupListUpdate') {
    return receive({}, [{ cmdName: event, payload: { updateType, groupList: ids.map(groupCode => ({ groupCode })) } }]);
  }
  env.handlers.getGroupList = function ({ answer }) { answer({ result: 0 }); update([group]); };
  wc.ipc.on(up, (event, meta, packet) => {
    const name = (legacy ? packet[0] : packet.cmdName).split('/').at(-1);
    const body = legacy ? packet[1] : packet.payload[0];
    function answer(data) { return receive({ callbackId: meta.callbackId }, data); }
    calls.push({ event, name, body, meta, packet });
    env.handlers[name]?.({ body, answer, update, receive, meta });
  });
  return Object.assign(env, transport, { update, receive, up, down });
}

test('uses only visible groups and native, read-only commands with original large IDs', async () => {
  const f = setup();
  await assert.rejects(f.page(group), /history_scope/);
  f.handlers.getGroupList = ({ answer, update }) => {
    answer({ result: 0 });
    update([other], 2); // a one-group modification is not a complete roster
    update([group, +group, other], 1, 'nodeIKernelGroupListener/onGroupListUpdate');
  };
  assert.deepEqual(await f.groups(), [group, other]);
  const latest = [message(6), message(5), message(4), message(5)];
  f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer({ result: 0, msgList: latest });
  const page = await f.page(group, '0', 4);
  assert.deepEqual(page.items.map(m => m.event_id), [4,5,6].map(msgId));
  assert.equal(page.scanned, 3);
  assert.equal(page.cursor, msgId(4));
  assert.equal(page.done, false);
  assert.equal(page.items[0].seq, '4');
  assert.equal(page.items[0].time, epoch + 4);
  assert.equal(page.items[0].account, uid);
  assert.equal(page.items[0].speaker, speaker);
  assert.equal(page.items[0].group, group);
  assert.deepEqual(f.calls.map(c => c.name), ['getGroupList', 'getAioFirstViewLatestMsgs']);
  assert.equal(f.calls[1].event.sender, f.wc);
  assert.equal(f.calls[1].meta.eventName, 'ntApi');
  assert.deepEqual(f.calls[1].body, { peer: { chatType: 2, peerUid: group, guildId: '' }, cnt: 4 });
  assert.deepEqual(f.calls[0].body, { force_update: false });
  assert.equal(f.calls[0].packet.cmdName, 'nodeIKernelGroupService/getGroupList');
  assert.equal(f.calls[1].packet.cmdName, 'nodeIKernelMsgService/getAioFirstViewLatestMsgs');
});

test('zero memberships, denied calls and a timeout cannot be confused', async () => {
  const f = setup({ timeout: 10 });
  f.handlers.getGroupList = ({ answer }) => answer([{ result: 0, groupList: [] }]);
  assert.deepEqual(await f.groups(), []);
  await assert.rejects(f.page(group), /history_scope/);
  f.handlers.getGroupList = ({ answer }) => answer({ result: 9, errMsg: 'not for logs' });
  await assert.rejects(f.groups(), { message: 'history_denied' });
  assert.equal(f.calls.length, 2);
  f.handlers.getGroupList = () => {};
  await assert.rejects(f.groups(), /history_timeout/);
  assert.equal(f.calls.at(-1).meta.eventName, 'NodeStoreApi');
  assert.equal(f.counts.includes('not for logs'), false);
});

test('Linux store fallback and older IPC only use their joined group snapshot', async () => {
  const f = setup({ legacy: true, timeout: 10 });
  f.handlers.getGroupList = ({ meta, update }) => {
    if (meta.eventName === 'ns-NodeStoreApi-8') update([group]);
  };
  assert.deepEqual(await f.groups(), [group]);
  assert.deepEqual(f.calls.map(c => c.meta.eventName), ['ns-ntApi-8', 'ns-NodeStoreApi-8']);
  f.update([group], 3);
  await assert.rejects(f.page(group), /history_scope/);
  assert.equal(f.calls.length, 2);
});

test('revocation wins before or after the listing callback, including a batched update', async () => {
  for (const timing of ['before', 'after', 'batch', 'refresh']) {
    const f = setup();
    f.handlers.getGroupList = ({ answer, update, receive }) => {
      const groupList = [group, other].map(groupCode => ({ groupCode }));
      if (timing === 'before') update([group], 3);
      if (timing === 'batch') {
        receive({}, [
          { cmdName:'onGroupListUpdate', payload:{groupList, updateType:0} },
          { cmdName:'onGroupListUpdate', payload:{groupList:[{groupCode:group}], updateType:3} },
        ]);
      } else answer({groupList});
      if (timing === 'after') update([group], 3);
      if (timing === 'refresh') update([other, '8901234'], 0);
    };
    assert.deepEqual(await f.groups(), [other], timing);
    await assert.rejects(f.page(group), /history_scope/);
    await assert.rejects(f.page('8901234'), /history_scope/);
    assert.equal(f.calls.length, 1);
    // Only a subsequent explicit listing can grant the removed group again.
    f.handlers.getGroupList = ({ answer }) => answer({ groupList:[{groupCode:group}] });
    assert.deepEqual(await f.groups(), [group]);
  }
});

test('removal between history response and projection invalidates the whole page', async () => {
  const f = setup();
  await f.groups();
  f.handlers.getAioFirstViewLatestMsgs = ({ answer, update }) => {
    answer({ msgList:[message(2)] });
    update([group], 3);
  };
  await assert.rejects(f.page(group), /history_scope/);
  assert.ok(!f.counts.includes('history_page'));
});

test('nested native result statuses and account must agree before projection', async () => {
  const f = setup();
  await f.groups();
  const msgList = [message(2)];
  for (const [extra, reason] of [
    [{errCode:8}, 'denied'], [{retCode:'9'}, 'denied'], [{result:-1}, 'denied'],
    [{selfUid:speaker}, 'account'], [{result:{selfUid:speaker}}, 'account'],
  ]) {
    f.handlers.getAioFirstViewLatestMsgs = ({ answer }) =>
      answer({selfUid:uid, errCode:0, result:{msgList, ...extra}});
    await assert.rejects(f.page(group), { message:'history_' + reason });
  }
  const circular = {msgList};
  circular.result = circular;
  f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer(circular);
  await assert.rejects(f.page(group), /history_format/);
  assert.ok(!f.counts.includes('history_page'));
  f.handlers.getAioFirstViewLatestMsgs = ({ answer }) =>
    answer({result:{selfUid:uid, result:'0', errCode:0, msgList}});
  assert.equal((await f.page(group)).items.length, 1);
});

test('older cursor survives all-text-filtered pages and stops when anchor is repeated', async () => {
  const f = setup();
  await f.groups();
  f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer({ msgList:[
    message(3, { senderUid: uid }), message(4, { elements:[{elementType:2}] }), message(5, { isRecalled:true }),
  ] });
  const a = await f.page(group);
  assert.deepEqual(a, { cursor:msgId(3),items:[],done:false,scanned:3 });
  f.handlers.getMsgsIncludeSelf = ({ answer }) => answer({ msgList:[message(1),message(2),message(3)] });
  const b = await f.page(group, a.cursor);
  assert.deepEqual(b.items.map(r => r.seq),['1','2']);
  assert.deepEqual(f.calls.at(-1).body, { peer:{chatType:2,peerUid:group,guildId:''},
    msgId:msgId(3),cnt:30,queryOrder:false });
  const c = await f.page(group, b.cursor);
  assert.deepEqual(c,{ items:[],cursor:null,done:true,scanned:0 });
  assert.ok(f.counts.includes('history_end'));
});

test('first empty page and an inclusive tail have independent read-only cross checks', async () => {
  const f=setup();
  await f.groups();
  f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer({ msgList:[] });
  f.handlers.getMsgsIncludeSelf = ({ answer }) => answer({ msgList:[message(9)] });
  const a=await f.page(group);
  assert.equal(a.cursor,msgId(9));
  assert.equal(f.calls.at(-1).body.msgId,'0');
  f.handlers.getMsgsBySeqAndCount = ({ answer }) => answer({ msgList:[message(7),message(8),message(9),message(10)] });
  const b=await f.page(group,a.cursor);
  assert.equal(b.scanned,2);
  assert.deepEqual(b.items.map(x=>x.seq),['7','8']);
  assert.equal(f.calls.at(-1).body.msgSeq,'9');
  assert.ok(f.counts.includes('history_sequence'));
  f.handlers.getMsgsBySeqAndCount = ({ answer }) => answer({ msgList:[message(7),message(8)] });
  assert.equal((await f.page(group,b.cursor)).done,true);
});

test('deprecated sequence check cannot keep an empty history page pending', async () => {
  const f=setup({timeout:10});
  await f.groups();
  f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer({ msgList:[message(30)] });
  const a=await f.page(group);
  f.handlers.getMsgsIncludeSelf = ({ answer }) => answer({ msgList:[] });
  const b=await f.page(group,a.cursor);
  assert.deepEqual(b,{items:[],cursor:null,done:true,scanned:0});
  assert.ok(f.counts.includes('history_timeout'));
  assert.ok(f.counts.includes('history_sequence_unavailable'));
  f.handlers.getMsgsIncludeSelf = ({ answer }) => answer({result:10001});
  await assert.rejects(f.page(group,a.cursor),/history_denied/);
});

test('ambiguous same-second pages never advance, even when a row is filtered', async () => {
  for (const seq of [null, '9']) {
    const f = setup();
    await f.groups();
    const earlier = message(8, {msgSeq:seq, msgTime:epoch+9, isSelf:true});
    f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer({msgList:[message(9), earlier]});
    await assert.rejects(f.page(group), /history_order/);
    assert.ok(!f.counts.includes('history_end'));
    assert.ok(!f.counts.includes('history_page'));
    assert.equal(f.counts.filter(k => k === 'history_order').length, 1);
  }
});

test('ambiguous order across the cursor holds the checkpoint, including optional sequence queries', async () => {
  for (const mode of ['inclusive', 'exclusive', 'sequence', 'resume']) {
    const f = setup();
    await f.groups();
    const otherRow = message(8, {msgSeq:null, msgTime:epoch+9});
    const anchor = message(9);
    f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer({msgList:[anchor]});
    const cursor = mode === 'resume' ? anchor.msgId : (await f.page(group)).cursor;
    f.handlers.getMsgsByMsgId = ({ answer }) => answer({msgList:[anchor]});
    f.handlers.getMsgsIncludeSelf = ({ answer }) => answer({msgList:
      mode === 'inclusive' ? [anchor, otherRow] : mode === 'sequence' ? [anchor] : [otherRow]});
    f.handlers.getMsgsBySeqAndCount = ({ answer }) => answer({msgList:[otherRow]});
    await assert.rejects(f.page(group, cursor), /history_order/);
    assert.equal(f.counts.includes('history_end'), false);
    assert.equal(f.counts.includes('history_sequence_unavailable'), false);
    // On retry, only the actual group sequence establishes the older row.
    f.handlers.getMsgsIncludeSelf = ({ answer }) => answer({msgList:[
      message(10, {msgTime:epoch+9}), {...otherRow, msgSeq:'8'},
    ]});
    const retry = await f.page(group, cursor);
    assert.deepEqual(retry.items.map(r => r.seq), ['8']);
    assert.equal(retry.cursor, msgId(8));
  }
});

test('a short filtered first page still seeks older records using its oldest raw row', async () => {
  const f = setup();
  await f.groups();
  const msgList = Array.from({length:36}, (_, i) => message(100+i, {isSelf:i < 21}));
  f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer({msgList});
  const first = await f.page(group, '0', 50);
  assert.equal(first.scanned, 36);
  assert.equal(first.items.length, 15);
  assert.equal(first.done, false);
  assert.equal(first.cursor, msgId(100));
  f.handlers.getMsgsIncludeSelf = ({ answer }) => answer({msgList:[msgList[0]]});
  f.handlers.getMsgsBySeqAndCount = ({ answer }) => answer({msgList:[message(99),message(98)]});
  const next = await f.page(group, first.cursor, 50);
  assert.equal(next.scanned, 2);
  assert.deepEqual(next.items.map(item => item.seq), ['98','99']);
});

test('resume from a persisted cursor without requiring the previous process or reading other peers', async () => {
  const f=setup();
  await f.groups();
  f.handlers.getMsgsIncludeSelf = ({ answer }) => answer({ msgList:[message(7),message(6)] });
  f.handlers.getMsgsByMsgId = ({ answer }) => answer({ msgList:[message(8)] });
  const b=await f.page(group,msgId(8));
  assert.deepEqual(b.items.map(x=>x.seq),['6','7']);
  assert.deepEqual(f.calls.at(-1).body.msgIds,[msgId(8)]);
  assert.equal(b.cursor,msgId(6));
});

test('message type, group, account, cursor, callback identity, channel and limits are all checked', async () => {
  const f=setup();
  await f.groups();
  for (const args of [[other], [group,'evil'], [group,1], [group,'0',0],[group,'0',101]])
    await assert.rejects(f.page(...args),/history_scope/);
  assert.equal(f.calls.length,1);
  for (const patch of [{peerUid:other},{peerUin:other},{chatType:1},{selfUid:speaker}]) {
    f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer({ msgList:[message(4,patch)] });
    await assert.rejects(f.page(group),/history_(scope|account)/);
  }
  f.handlers.getAioFirstViewLatestMsgs = ({ answer, meta, receive }) => {
    receive({callbackId:'bad'}, { msgList:[message(1)] });
    f.observe(f.wc,'IPC_DOWN_9',[meta,{ msgList:[message(2)] }]);
    f.observe({...f.wc},f.down,[meta,{ msgList:[message(3)] }]);
    answer({ msgList:[message(4),message(5,{msgId:9007199254740992})] });
  };
  const result=await f.page(group);
  assert.deepEqual(result.items.map(m=>m.event_id),[msgId(4)]);
});

test('no historical mention can trigger a reply or pass credential and opt-out filters', async () => {
  const f=setup();
  await f.groups();
  const part=content=>({elementType:1,textElement:{content}});
  f.handlers.getAioFirstViewLatestMsgs = ({ answer }) => answer({ msgList:[
    message(7,{elements:[{elementType:1,textElement:{content:'@助手',atType:2,atNtUid:uid}},part('准备今晚的读书会。')]}),
    message(8,{elements:[part('这条不要记录')]}),
    message(9,{elements:[part('密码为测试值')]}),
    message(10,{isRobot:true}),
    message(11,{senderUid:uid}),
    message(12,{msgTime:epoch+400*86400}),
  ] });
  const b=await f.page(group);
  assert.equal(b.items.length,1);
  assert.equal(b.items[0].text,'准备今晚的读书会。');
  assert.equal('mention' in b.items[0],false);
  assert.equal('direct' in b.items[0],false);
  assert.equal(f.counts.includes('history_filtered'),true);
});

test('one request in flight, logout interruption, account changes and navigation revoke authority', async () => {
  const f=setup();
  await f.groups();
  let answer;
  f.handlers.getAioFirstViewLatestMsgs = callback=>{answer=callback.answer;};
  const a=f.page(group);
  await assert.rejects(f.page(group),/history_busy/);
  f.reset();
  answer({msgList:[message(5)]});
  await assert.rejects(a,/history_account/);
  await assert.rejects(f.page(group),/history_scope/);
  await f.groups();
  f.current=speaker;
  await assert.rejects(f.page(group),/history_scope/);
  f.current=uid;
  const b=f.page(group);
  f.wc.mainFrame.url='https://example.invalid/';
  answer({msgList:[message(6)]});
  await assert.rejects(b,/history_no_window/);
});

test('accessors are never invoked or passed to the projector',async()=>{
  const f=setup();
  await f.groups();
  let touched=false;
  const raw=message(4);
  Object.defineProperty(raw,'msgId',{get(){touched=true;return msgId(4);}});
  f.handlers.getAioFirstViewLatestMsgs = ({answer})=>answer({msgList:[raw]});
  await assert.rejects(f.page(group),/history_format/);
  assert.equal(touched,false);
});
