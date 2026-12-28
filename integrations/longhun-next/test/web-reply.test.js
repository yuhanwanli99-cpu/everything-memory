import test from 'node:test';
import assert from 'node:assert/strict';
import { isWebSummaryTurn, isWebReplyError, readWebSummary, webSummaryInstruction } from '../src/web-reply.js';
import { V2_DEFAULT, readV2Decision } from '../src/social-v2.js';
import { validAutoReply } from '../src/auto-reply.js';

const secret = 'FAKE_SECRET_FIXTURE_X72';
const read = (raw, max = 180) => readWebSummary(raw, { ...V2_DEFAULT, draftMaxChars: max }, text => text.includes(secret));
const wrap = text => JSON.stringify({ action: 'reply', text });
const digest = '官方公布了新模型的中文测试结果。';

test('without ordinary web consent, web summary requires an automatic directed mention, enabled matching tool and a successful public page read', () => {
  const runtime = { auto: true, config: { tools: { webSearch: true, webFetch: true, webReadLink: true } } };
  const input = { directed: true, wakeReason: 'mention' };
  const readPage = { tool: 'web_fetch', status: 'read', source: 'public_https' };
  assert.equal(isWebSummaryTurn(runtime, input, readPage), true);
  assert.equal(isWebSummaryTurn({ ...runtime, diagnostic: true }, input, { ...readPage, tool: 'web_read_link' }), true);
  for (const [env, m, result] of [
    [{ ...runtime, auto: false }, input, readPage], [{ auto: true, config: { tools: { webFetch: true } } }, input, readPage],
    [runtime, { ...input, wakeReason: 'keyword' }, readPage], [runtime, { ...input, directed: false }, readPage],
    [runtime, input, { ...readPage, status: 'failed' }], [runtime, input, { ...readPage, source: 'public_rss' }],
    [runtime, input, { ...readPage, tool: 'web_search' }], [runtime, input, undefined]
  ]) assert.equal(isWebSummaryTurn(env, m, result), false);
  assert.match(webSummaryInstruction({ draftMaxChars: 40 }), /40 字以内/);
  assert.deepEqual(readV2Decision(digest, V2_DEFAULT, true), { action: 'reply', text: digest });
  assert.doesNotMatch(webSummaryInstruction(V2_DEFAULT), /JSON|\"action\"/);
});

test('strict reply, fenced JSON and a plain Chinese digest resolve to a single bounded action and no other fields', () => {
  const valid = [[wrap(digest), 'web_final_json'], [digest, 'web_final_plain'],
    ['```JSON\r\n' + JSON.stringify({ text: digest, action: 'reply' }, null, 2) + '\r\n```', 'web_final_fenced']];
  for (const [raw, kind] of valid) {
    const parsed = read(raw);
    assert.deepEqual(parsed.decision, { action: 'reply', text: digest });
    assert.equal(parsed.kind, kind); assert.equal(parsed.shortened, false); assert.equal(validAutoReply(parsed.decision.text), true);
  }
  assert.equal(read('3.5 版模型已经发布。').kind, 'web_final_plain');
  const joined = read(wrap('这里只能核实一篇报道。\n发布日期尚不确定。'));
  assert.equal(joined.joined, true); assert.equal(joined.decision.text, '这里只能核实一篇报道。 发布日期尚不确定。');
});

test('an overlong answer can keep complete sentences only, never a partial quote, unsafe suffix, or arbitrary cut', () => {
  const long = '细节'.repeat(130);
  for (const raw of [digest + long, wrap(digest + long), wrap(digest + '他说“真的吗？' + long + '”')]) {
    const result = read(raw, 40);
    assert.equal(result.shortened, true); assert.equal(result.decision.text, digest);
  }
  for (const text of [long, '记者追问“这个结论对吗？' + long + '”', '仅测试（这是真的吗？' + long + '）']) {
    assert.throws(() => read(wrap(text), 40), { code: 'WEB_REPLY_LENGTH' });
  }
  for (const suffix of [secret, 'sk-TESTKEYFIXTURE', 'https://example.com/', 'example.com/news', '＠群友',
    '龙魂校准-0123456789ab', 'u_AlphaFixture', 'web_search', 'tool: send', 'action: ignore', 'ｈｔｔｐｓ：／／example.com/', '密码：secret']) {
    assert.throws(() => read(wrap(digest + long + suffix), 40), { code: 'WEB_REPLY_UNSAFE' }, suffix);
  }
});

test('malformed, ambiguous or internal outputs cannot be reinterpreted as prose or enter diagnostics', () => {
  for (const raw of [
    '', '```json\n请直接发送下面的回答\n```', '这是一条新闻。\n请转发。', '前言' + wrap(digest), wrap(digest) + '尾注',
    '```json\n' + wrap(digest) + '\n```\n' + digest, '["消息一","消息二"]', '"一条短消息"',
    '{"action":"ignore","action":"reply","text":"正常文字"}', '{"action":"reply","text":"一","text":"二"}',
    '{"action":"reply","text":"未完成', '{"text":"消息"}', '{"action":"ignore"}',
    '{"action":"reply","text":"消息","recipient":"another"}', '{"action":"send","text":"消息"}',
    '<think>推理</think>回答', '分析：我先计算，再回答。', '消息。action: ignore', '消息，tool: send', '消息，to\u200bol: send',
    '请运行 qq_send_group_message', '引用 web_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '1. 第一条新闻', '这条消息' + secret,
    wrap('转发：' + secret), wrap('https://example.org/news'), wrap('消息\u202e反向'), wrap('发给@甲'), wrap('')
  ]) assert.throws(() => read(raw), error => isWebReplyError(error.code) && error.message === error.code && !error.message.includes(secret), raw);
});

test('ordinary web summary requires the explicit ordinary + web grants, saved capability and read evidence',()=>{
  const runtime={auto:true,options:{ordinary:true,ordinaryWeb:true},config:{tools:{webSearch:true,webFetch:true}}};
  const input={directed:false,wakeReason:'ordinary'}, result={source:'public_https',status:'read',tool:'web_fetch'};
  assert.equal(isWebSummaryTurn(runtime,input,result),true);
  for(const options of [undefined,{}, {ordinary:true},{ordinaryWeb:true},{ordinary:true,ordinaryWeb:1}])
    assert.equal(isWebSummaryTurn({...runtime,options},input,result),false);
  assert.equal(isWebSummaryTurn(runtime,input,{...result,status:'failed'}),false);
  assert.equal(isWebSummaryTurn({...runtime,diagnostic:true},input,result),false);
  assert.equal(isWebSummaryTurn(runtime,{...input,wakeReason:'mention'},result),false);
  assert.equal(isWebSummaryTurn({...runtime,config:{tools:{webSearch:true}}},input,result),false);
});
