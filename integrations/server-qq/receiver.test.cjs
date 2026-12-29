'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { extract, projectHistory } = require('./receiver.cjs');

const self = 'u_FakeAccount', friend = 'u_FakeMember', group = '12345678', now = 1800000000;
const text = '读书会周六在青禾图书馆北门集合。';
const part = (content, fields = {}) => ({ elementType: 1, textElement: { content, ...fields } });
const at = (uid = self) => part('@助手', { atType: 2, atNtUid: uid });
const record = (patch = {}) => ({
  chatType: 2, peerUid: group, senderUid: friend, msgId: '9876543210123456789', msgTime: now,
  elements: [part(text)], ...patch,
});
const frame = (msgList, cmdName = 'nodeIKernelMsgListener/onRecvMsg') => ({ cmdName, payload: { msgList } });
const run = (patch = {}) => extract(frame([record(patch)]), self, now);
const expected = { account: self, group, speaker: friend, event_id: '9876543210123456789', text, time: now };

test('history preserves numeric order and time without authorizing any replies', () => {
  const when = now - 1000000;
  const historical = patch => record({isHistory:true,msgTime:when*1000,msgSeq:23456n,elements:[at(),part(text)],...patch});
  assert.deepEqual(projectHistory(historical(),self,group,now),{...expected,time:when,seq:'23456'});
  assert.deepEqual(extract(frame([historical({msgTime:now})]),self,now,undefined,true),[]);
  for (const bad of [{chatType:1},{peerUid:'999999'},{senderUid:self},{isRecalled:true},{isBot:true},
    {msgTime:now+15},{isAnonymous:true},{elements:[part('不要记录我这条消息')]},{elements:[part('密码是example')]}])
    assert.equal(projectHistory(historical(bad),self,group,now),null);
});

test('only the chat-enabled listener projects inbound direct and native self mentions', () => {
  const chat = patch => extract(frame([record(patch)]), self, now, undefined, true);
  const direct = { chatType: 1, peerUid: friend, senderUin: 7654321 };
  assert.deepEqual(run(direct), []);
  assert.deepEqual(chat(direct), [{...expected,group:'',direct:true,uin:'7654321'}]);
  assert.deepEqual(chat({...direct,peerUid:'u_OtherMember'}), []);
  assert.deepEqual(chat({...direct,peerUin:'9889999'}), []);
  assert.deepEqual(chat({...direct,isTemp:true}), []);
  assert.deepEqual(chat({ elements:[part('@助手 '+text)] })[0].mention, undefined);
  assert.deepEqual(chat({ elements:[at(),part(text)] }), [{...expected,mention:true}]);
  assert.deepEqual(chat({ elements:[at(friend),part(text)] }), []);
});

test('only new native group messages project to the closed shape', () => {
  for (const name of ['nodeIKernelMsgListener/onRecvMsg', 'nodeIKernelMsgListener/onRecvActiveMsg',
    'onRecvMsg', 'onRecvActiveMsg']) {
    const raw = record({ nick: '不导出', peerUin: Number(group), senderUin: 7654321 });
    assert.deepEqual(extract(frame([raw], name), self, now + .5), [expected]);
  }
  for (const name of ['onAddSendMsg', 'nodeIKernelMsgListener/onMsgInfoListUpdate',
    'onActiveMsgInfoUpdate', 'nodeIKernelMsgListener/onRecallMsg', 'other/onRecvMsg', 'getHistory']) {
    assert.deepEqual(extract(frame([record()], name), self, now), []);
  }
  assert.deepEqual(run({ chatType: '2', peerUid: '', peerUin: 12345678, msgId: 9876543210123456789n }), [expected]);
  assert.deepEqual(run({ msgId: 42 })[0].event_id, '42');
});

test('validates account, group agreement and non-self UID before text', () => {
  for (const account of [null, '', 1234, '123456', 'u_abc', 'u_short!']) {
    assert.deepEqual(extract(frame([record()]), account, now), []);
  }
  for (const patch of [
    { chatType: 1 }, { chatType: '100' }, { chatType: 3 }, { chatType: [2] },
    { peerUid: undefined }, { peerUid: '01234567' }, { peerUid: 'u_OtherPeer' },
    { peerUin: '112233' }, { peerUid: 123.5 }, { peerUid: '1234' }, { peerUid: '1'.repeat(15) },
    { senderUid: self }, { selfUid: 'u_WrongAccount' }, { senderUid: 123456 },
    { senderUid: 'u_na' }, { senderUid: undefined }, { msgId: Number.MAX_SAFE_INTEGER + 1 },
    { msgId: 0 }, { msgId: -1n }, { msgId: '02' }, { msgId: '5'.repeat(23) }, { msgId: true },
  ]) assert.deepEqual(run(patch), []);
});

test('blocks bots, anonymous senders, history, recall, mock, system and local records', () => {
  for (const name of ['isSelf', 'isBot', 'senderIsBot', 'isRobot', 'senderIsRobot', 'isTemp',
    'isRecalled', 'isDeleted', 'isLocalMsg', 'isForward', 'isHistory', 'isAnonymous', 'isSystem',
    'isSynthetic', 'isTest', 'isMock', 'isSimulated', 'senderIsAnonymous']) {
    assert.deepEqual(run({ [name]: true }), []);
  }
  for (const name of ['anonymous', 'anonymousInfo', 'botInfo', 'robotInfo', 'recallInfo']) {
    assert.deepEqual(run({ [name]: {} }), []);
  }
  assert.deepEqual(run({ isAnonymous: false, anonymous: null, botInfo: null }), [expected]);
  assert.deepEqual(run({ sub_type: 'anonymous' }), []);
  assert.deepEqual(extract({ ...frame([record()]), isHistory: true }, self, now), []);
});

test('time is seconds using a bounded freshness window, including native milliseconds', () => {
  for (const delta of [-60, -5, 0, 5]) {
    const seconds = now + delta;
    for (const raw of [seconds, String(seconds), seconds * 1000 + 10, String(seconds * 1000), BigInt(seconds)]) {
      assert.deepEqual(run({ msgTime: raw }), [{ ...expected, time: seconds }]);
    }
  }
  for (const raw of [now - 61, now + 6, now * 1000 - 60001, now + .2, NaN, true, '1e9', undefined]) {
    assert.deepEqual(run({ msgTime: raw }), []);
  }
  for (const clock of [undefined, null, now * 1000, '1800000000', Infinity, NaN, -1]) {
    assert.deepEqual(extract(frame([record()]), self, clock), []);
  }
});

test('plain segments join without a fabricated space and only one native self mention is removable', () => {
  const elements = [at(), part('  读书会周六', { atType: 0 }), { ...part('在青禾图书馆北门集合。  '), picElement: null }];
  assert.deepEqual(run({ elements }), [expected]);
  assert.equal(run({ elements: [part('😀'.repeat(750))] })[0].text.length, 1500);
  for (const mixed of [
    [], [at()], [at(friend), part(text)], [at(), at(), part(text)], [part(text, { atType: 1 })],
    [part(text, { atType: '0' })], [part(42)], [part('a'.repeat(1499)), part('😀')],
    Array.from({ length: 7 }, () => part('A')), [part(text), { elementType: 2, picElement: {} }],
  ]) assert.deepEqual(run({ elements: mixed }), []);
  for (const media of ['replyElement', 'pttElement', 'grayTipElement', 'multiForwardElement',
    'picElement', 'recordElement', 'arkElement', 'newUnknownElement']) {
    assert.deepEqual(run({ elements: [{ ...part(text), [media]: {} }] }), []);
  }
});

test('rejects calibration, credentials, URLs, media markers, opt-outs and sensitive Unicode variants', () => {
  for (const content of [
    '', '\t ', '\u200b', '\ud800', '\u202e反向', '龙魂校准-abcdef123456', '龙魂测试-1234',
    '绑定 Y2345-D6789', '绑定 ＡＢＣＤＥ－ＦＧＨＩＪ', 'EVQ1-ABCDEF-GHIJKL-MNOPQR-STUVWX-1QVE',
    '密\u200b码：示例值', '验证码 246810', 'ＴＯＫＥＮ＝example', 'Bearer fake123',
    'http://example.invalid', 'u_FakeMember', '[CQ:image]', '[图片]', '不要帮我记住这句话',
    '请勿将这次活动归档', 'Do not log this.', '（发言者只 @ 了我）', 'a'.repeat(32),
  ]) assert.deepEqual(run({ elements: [part(content)] }), [], content);
});

test('bounded batches deduplicate within the exact speaker scope without caching across calls', () => {
  const raw = [frame([record()]), frame([record(), record({ senderUid: 'u_OtherMember' }),
    record({ peerUid: '7654321' })], 'onRecvActiveMsg')];
  const copy = structuredClone(raw);
  const result = extract(raw, self, now);
  assert.equal(result.length, 3);
  assert.deepEqual(result, extract(raw, self, now));
  assert.deepEqual(raw, copy);
  assert.equal(extract(frame(Array.from({ length: 41 }, (_, i) => record({ msgId: i + 1 }))), self, now).length, 30);
  assert.equal(extract(Array.from({ length: 18 }, (_, i) => frame([record({ msgId: i + 1 })])), self, now).length, 16);
});

test('malformed records, inherited properties and getters cannot inject or block adjacent messages', () => {
  let read = false;
  const bad = Object.defineProperty(record(), 'isSelf', { get() { read = true; return false; } });
  const input = [null, {}, { cmdName: 'onRecvMsg', payload: { msgList: {} } },
    frame([bad, undefined, [], Object.create(record({ msgId: '2' })), record({ msgId: 1 })])];
  assert.deepEqual(extract(input, self, now), [{ ...expected, event_id: '1' }]);
  assert.equal(read, false);
});

test('busy groups cannot displace a private message or a native mention in a later frame', () => {
  const direct = record({ chatType: 1, peerUid: friend, senderUin: 7654321 });
  const mention = record({ msgId: 999, elements: [at(), part(text)] });
  for (const size of [29, 30, 31, 500]) {
    const groupRows = Array.from({ length: size }, (_, i) => record({ msgId: i + 1 }));
    const metrics = {};
    const batch = [frame(groupRows), frame([mention, direct])];
    const result = extract(batch, self, now, k => { metrics[k] = (metrics[k] ?? 0) + 1; }, true);
    assert.equal(result.length, 30);
    assert.equal(result[0].direct, true);
    assert.equal(result.at(-1).mention, true);
    assert.deepEqual(result.slice(1, -1).map(row => row.event_id), groupRows.slice(0, 28).map(row => String(row.msgId)));
    assert.equal(metrics.recv_record_cap, 1);
    assert.equal(metrics.records, 30);
    assert.equal(metrics.projected, 30);
    assert.equal(extract(batch, self, now).some(event => event.direct || event.mention), false);
  }
});

test('same-frame prioritization keeps the cap and never invokes record accessors', () => {
  const rows = Array.from({ length: 30 }, (_, i) => record({ msgId: i + 1 }));
  const direct = record({ chatType: '1', peerUid: friend });
  let read = false;
  const bad = Object.defineProperty(record(), 'chatType', { get() { read = true; return 1; } });
  const invalid = record({ chatType: 1, peerUid: friend, isHistory: true });
  const result = extract(frame([...rows, bad, invalid, direct]), self, now, undefined, true);
  assert.equal(read, false);
  assert.equal(result.filter(msg => msg.direct).length, 1);
  assert.equal(result.length, 29);
});

test('diagnosis counts fixed rejection stages and never changes the accepted projections', () => {
  const { counters } = require('./receiver.cjs');
  const values = Object.fromEntries(counters.map(name => [name, 0]));
  const count = key => {
    assert.ok(Object.hasOwn(values, key), key);
    values[key]++;
  };
  const cases = [
    ['record_error', null],
    ['reject_flags', record({ isSelf: true })],
    ['reject_metadata', record({ anonymousInfo: {} })],
    ['reject_chat_type', record({ chatType: 1 })],
    ['reject_speaker', record({ senderUid: '' })],
    ['reject_self', record({ senderUid: self })],
    ['reject_self_uid', record({ selfUid: '' })],
    ['reject_peer', record({ peerUin: '0' })],
    ['reject_id', record({ msgId: '0' })],
    ['reject_time', record({ msgTime: now - 61 })],
    ['reject_segments', record({ elements: [] })],
    ['reject_element', record({ elements: [{ elementType: 2 }] })],
    ['reject_mixed', record({ elements: [{ ...part(text), picElement: {} }] })],
    ['reject_content', record({ elements: [part(42)] })],
    ['reject_mention', record({ elements: [part(text, { atType: '0' })] })],
    ['reject_text_policy', record({ elements: [part('请不要记录这次活动。')] })],
  ];
  const input = [
    null, { cmdName: 'not-an-event-secret-field' }, { ...frame([]), isHistory: true },
    { cmdName: 'onRecvMsg' }, { cmdName: 'onRecvMsg', payload: { msgRecord: record() } },
    frame([], 'onRecvActiveMsg'), frame([...cases.map(([_, item]) => item), record(), record()]),
  ];
  assert.deepEqual(extract(input, self, now, count), extract(input, self, now));
  for (const [key] of cases) assert.equal(values[key], 1, key);
  for (const key of ['recv_frame_error', 'recv_other_cmd', 'recv_flagged_frame', 'recv_bad_payload',
    'recv_missing_list', 'recv_empty', 'recv_active', 'projected', 'batch_duplicates']) {
    assert.equal(values[key], 1, key);
  }
  assert.equal(values.recv_batch, 2);
  assert.equal(values.records, cases.length + 2);
  assert.equal(values.group_records, cases.length - 2);
  assert.deepEqual(Object.keys(values), counters);
});
