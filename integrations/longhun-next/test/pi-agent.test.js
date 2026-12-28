import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { createAgentSessions } from '../src/agent-sessions.js';
import { createPiAgentPort } from '../src/pi-agent.js';
import { createOpenAITextTransport } from '../src/openai-text-transport.js';

const event = (changes = {}) => ({
  robotUid: 'bot_A', kind: 'group', conversationId: 'test_group', senderUid: 'speaker_A', eventId: 'event_1',
  text: '第一句', ...changes
});
const err = code => e => e?.code === code;
const deferred = () => {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return { promise, resolve };
};
function setup(complete, opts = {}) {
  const agent = createPiAgentPort({ modelId: 'test-model', complete, ...opts });
  const router = createAgentSessions({ agent, authorize: m => m.kind === 'group' && m.conversationId === 'test_group' });
  router.bindAccount('bot_A');
  return router;
}

test('standalone Pi artifact matches its pinned hash and retains its MIT notice', async () => {
  const read = name => readFile(new URL('../vendor/pi/' + name, import.meta.url));
  const [manifest, bundle, license] = await Promise.all([read('provenance.json'), read('pi-core.cjs'), read('LICENSE.txt')]);
  const meta = JSON.parse(manifest);
  assert.equal(meta.version, '1.8.0');
  assert.equal(bundle.length, meta.bytes);
  assert.equal(createHash('sha256').update(bundle).digest('hex'), '01a3814075d820c5d76aedb581c48cf7dea83073e91ccebca3115566dbb71f40');
  assert.equal(meta.sha256, createHash('sha256').update(bundle).digest('hex'));
  assert.match(license.toString('utf8'), /MIT License/);
});

test('real Pi drives one text completion per authorized event without leaking account or routing fields', async t => {
  const calls = [];
  const router = setup(({ messages, signal, ...rest }) => {
    assert.ok(signal instanceof AbortSignal);
    assert.deepEqual(rest, { modelId: 'test-model' });
    calls.push(messages);
    return { text: '回复 ' + calls.length };
  });
  t.after(router.reset);
  await assert.rejects(router.prompt(event({ conversationId: 'other' })), err('AGENT_SCOPE_DENIED'));
  assert.equal(calls.length, 0);
  assert.deepEqual(await router.prompt(event()), { text: '回复 1' });
  assert.deepEqual(await router.prompt(event({ eventId: 'event_2', text: '再问一句' })), { text: '回复 2' });
  assert.deepEqual(calls[1].slice(1), [
    { role: 'user', content: '第一句' },
    { role: 'assistant', content: '回复 1' },
    { role: 'user', content: '再问一句' }
  ]);
  await router.prompt(event({ senderUid: 'speaker_B', text: '另一个发言者' }));
  assert.deepEqual(calls[2].slice(1), [{ role: 'user', content: '另一个发言者' }]);
  router.bindAccount('bot_B');
  await router.prompt(event({ robotUid: 'bot_B', text: '另一个账号' }));
  assert.deepEqual(calls[3].slice(1), [{ role: 'user', content: '另一个账号' }]);
  assert.equal(calls.length, 4);
});

test('Pi rolls back failed turns, does not accept tools or retry failed events, and bounds prior pairs', async t => {
  const calls = [];
  const router = setup(({ messages }) => {
    calls.push(messages);
    if (messages.at(-1).content === '拒绝工具') return { text: 'reply', tool_calls: [{ name: 'send' }] };
    return { text: '仅文本' };
  });
  t.after(router.reset);
  await router.prompt(event());
  await assert.rejects(router.prompt(event({ eventId: 'bad', text: '拒绝工具' })), err('PI_PROVIDER_RESULT_INVALID'));
  await assert.rejects(router.prompt(event({ eventId: 'bad', text: '拒绝工具' })), err('AGENT_DUPLICATE_EVENT'));
  for (let i = 2; i <= 7; i++) await router.prompt(event({ eventId: 'event_' + i, text: '问题' + i }));
  assert.ok(!calls[2].some(m => m.content === '拒绝工具'));
  const latest = calls.at(-1);
  assert.equal(latest.length, 10);
  assert.equal(latest[0].role, 'system');
  assert.equal(latest.slice(1).filter(m => m.role === 'assistant').length, 4);
  assert.equal(latest[1].content, '问题3');
});

test('stopping the router aborts the Pi transport and does not reuse late output after re-login', async () => {
  const wait = deferred(), entered = deferred();
  let count = 0, requestSignal;
  const router = setup(({ messages, signal }) => {
    if (++count === 1) { requestSignal = signal; entered.resolve(); return wait.promise; }
    assert.equal(messages.length, 2);
    return { text: '新登录' };
  });
  const previous = router.prompt(event());
  await entered.promise;
  router.bindAccount('bot_A');
  await assert.rejects(previous, err('AGENT_CANCELLED'));
  assert.ok(requestSignal.aborted);
  wait.resolve({ text: '不应显示' });
  assert.deepEqual(await router.prompt(event()), { text: '新登录' });
  assert.equal(count, 2);
  router.reset();
});

test('host hard timeout releases a stuck transport without retrying or archiving the timed out turn', async t => {
  let calls = 0, lastSignal;
  const router = setup(({ messages, signal }) => {
    calls++;
    if (calls === 1) { lastSignal = signal; return new Promise(() => {}); }
    assert.equal(messages.length, 2);
    return { text: '下一条仍可执行' };
  }, { timeoutMs: 15 });
  t.after(router.reset);
  await assert.rejects(router.prompt(event()), err('PI_PROVIDER_TIMEOUT'));
  assert.ok(lastSignal.aborted);
  assert.equal(calls, 1);
  assert.deepEqual(await router.prompt(event({ eventId: 'event_2' })), { text: '下一条仍可执行' });
});

test('Pi can use the HTTPS model adapter with explicit account-provided key; all transport is offline-mocked', async t => {
  const captured = [];
  const transport = createOpenAITextTransport({
    endpoint: 'https://fixture.invalid/v1/chat/completions',
    readKey: () => 'TEST_KEY_NOT_REAL',
    fetchImpl: async (url, options) => {
      captured.push({ url, options, body: JSON.parse(options.body) });
      return new Response(JSON.stringify({ choices: [{ finish_reason: 'stop', message: { role: 'assistant', content: '离线模拟' } }] }),
        { headers: { 'Content-Type': 'application/json' } });
    }
  });
  const router = setup(transport);
  t.after(router.reset);
  assert.deepEqual(await router.prompt(event()), { text: '离线模拟' });
  assert.equal(captured.length, 1);
  const request = captured[0];
  assert.equal(request.url, 'https://fixture.invalid/v1/chat/completions');
  assert.equal(request.options.redirect, 'error');
  assert.equal(request.options.headers.Authorization, 'Bearer TEST_KEY_NOT_REAL');
  assert.equal(request.body.model, 'test-model');
  assert.equal(request.body.stream, false);
  assert.equal(request.body.tools, undefined);
  assert.ok(!request.options.body.includes('TEST_KEY_NOT_REAL'));
});

test('no insecure endpoint, oversized response, or model tool call reaches the Pi text result', async () => {
  for (const endpoint of ['http://fixture.invalid/chat/completions', 'https://u:p@fixture.invalid/chat/completions',
    'https://fixture.invalid/chat/completions?token=x', 'https://fixture.invalid/not-model']) {
    assert.throws(() => createOpenAITextTransport({ endpoint, readKey: () => 'x' }), err('MODEL_ENDPOINT_INVALID'));
  }
  const input = { modelId: 'fixture', messages: [{ role: 'user', content: 'test' }], signal: new AbortController().signal };
  const cfg = { endpoint: 'https://fixture.invalid/chat/completions', readKey: () => 'synthetic' };
  const oversized = createOpenAITextTransport({ ...cfg, fetchImpl: async () =>
    new Response('x'.repeat(140 * 1024), { headers: { 'Content-Type': 'application/json' } }) });
  await assert.rejects(oversized(input), err('MODEL_RESPONSE_LIMIT'));
  const tool = createOpenAITextTransport({ ...cfg, fetchImpl: async () =>
    Response.json({ choices: [{ finish_reason: 'stop', message: { role: 'assistant', content: 'text', tool_calls: [{ id: 'x' }] } }] }) });
  await assert.rejects(tool(input), err('MODEL_TOOL_SHAPE'));
});

const fixtureEndpoint = 'https://private-address.invalid/chat/completions';
const tokenMarker = 'FAKE_CREDENTIAL_MARKER';
const privateValue = 'RAW_PRIVATE_BODY_MARKER';
const transportInput = () => ({ modelId: 'fixture', messages: [{ role: 'user', content: 'PRIVATE_INPUT_MARKER' }],
  signal: new AbortController().signal, toolMode: true, tools: [{ name: 'web_search', description: 'fixture', parameters: { type: 'object' } }] });
const choice = (finish_reason, message) => Response.json({ choices: [{ finish_reason, message: {
  role: 'assistant', reasoning_content: privateValue, ...message } }] });
const functionCall = (name = 'web_search', args = '{"query":"新闻"}') => ({ id: 'call_1', type: 'function', function: { name, arguments: args } });

async function expectTransportFailure(mock, expected, readKey = () => tokenMarker) {
  let attempts = 0;
  const transport = createOpenAITextTransport({ endpoint: fixtureEndpoint, readKey,
    fetchImpl: async () => { attempts++; return mock(); } });
  await assert.rejects(transport(transportInput()), failure => {
    assert.equal(failure.code, expected);
    assert.equal(failure.message, expected);
    assert.equal(failure.cause, undefined);
    assert.deepEqual(Object.keys(failure), ['code']);
    assert.doesNotMatch(failure.stack + JSON.stringify(failure), /private-address|PRIVATE_INPUT_MARKER|FAKE_CREDENTIAL_MARKER|RAW_PRIVATE_BODY_MARKER/);
    return true;
  });
  assert.equal(attempts, expected === 'MODEL_KEY_UNAVAILABLE' ? 0 : 1);
}

test('transport reports bounded HTTP status only, isolates key and network errors, and does not retry', async () => {
  for (const status of [100, 199, 301, 400, 401, 402, 403, 404, 408, 429, 500, 503, 599]) {
    await expectTransportFailure(() => status < 200 ? { status } : new Response(privateValue, { status }), 'MODEL_HTTP_' + status);
  }
  for (const status of [0, 99, 600, 401.5, '401', privateValue, undefined]) {
    await expectTransportFailure(() => ({ status }), 'MODEL_RESPONSE_INVALID');
  }
  const throws = () => { throw Object.assign(Error(privateValue + tokenMarker + fixtureEndpoint), { code: privateValue }); };
  await expectTransportFailure(throws, 'MODEL_NETWORK_FAILED');
  await expectTransportFailure(throws, 'MODEL_KEY_UNAVAILABLE', throws);
  await expectTransportFailure(throws, 'MODEL_KEY_UNAVAILABLE', () => '');
  await expectTransportFailure(() => new Response(new ReadableStream({ start(c) { c.error(Error(privateValue)); } }),
    { headers: { 'Content-Type': 'application/json' } }), 'MODEL_NETWORK_FAILED');
});

test('truncation, empty responses, format errors and bad choices have separate redacted transport codes', async () => {
  const json = body => new Response(body, { headers: { 'Content-Type': 'application/json' } });
  for (const [expected, response] of [
    ['MODEL_RESPONSE_TRUNCATED', () => choice('length', { content: privateValue })],
    ['MODEL_RESPONSE_EMPTY', () => choice('stop', { content: ' ' })],
    ['MODEL_RESPONSE_EMPTY', () => choice('stop', { content: null })],
    ['MODEL_RESPONSE_EMPTY', () => Response.json({ choices: [] })],
    ['MODEL_RESPONSE_EMPTY', () => new Response(null, { status: 204 })],
    ['MODEL_RESPONSE_EMPTY', () => json('  ')],
    ['MODEL_RESPONSE_FORMAT', () => new Response(privateValue, { headers: { 'Content-Type': 'text/html' } })],
    ['MODEL_RESPONSE_FORMAT', () => json('{"error":"' + privateValue)],
    ['MODEL_RESPONSE_FORMAT', () => json(new Uint8Array([0xff]))],
    ['MODEL_RESPONSE_LIMIT', () => json('x'.repeat(128 * 1024 + 1))],
    ['MODEL_RESPONSE_LIMIT', () => choice('stop', { content: 'x'.repeat(2001) })],
    ['MODEL_RESPONSE_INVALID', () => Response.json({ error: { message: privateValue } })],
    ['MODEL_RESPONSE_INVALID', () => Response.json({ choices: [null, null] })],
    ['MODEL_RESPONSE_INVALID', () => choice('stop', { role: 'user', content: privateValue })],
    ['MODEL_RESPONSE_INVALID', () => choice('content_filter', { content: privateValue })]
  ]) await expectTransportFailure(response, expected);
});

test('a text preface cannot widen the tool set, bypass argument validation or permit multiple calls', async () => {
  const call = functionCall();
  for (const [expected, tool_calls] of [
    ['MODEL_TOOL_BATCH', [call, call]], ['MODEL_TOOL_SHAPE', []], ['MODEL_TOOL_SHAPE', null],
    ['MODEL_TOOL_SHAPE', [null]], ['MODEL_TOOL_SHAPE', [{ ...call, id: 'malformed id' }]],
    ['MODEL_TOOL_SHAPE', [functionCall('??')]], ['PI_TOOL_NOT_ALLOWED', [functionCall('unavailable')]],
    ['PI_TOOL_ARGUMENTS_INVALID', [functionCall('web_search', privateValue)]],
    ['PI_TOOL_ARGUMENTS_INVALID', [functionCall('web_search', '[]')]]
  ]) await expectTransportFailure(() => choice('tool_calls', { content: privateValue, tool_calls }), expected);
  await expectTransportFailure(() => choice('stop', { content: privateValue, tool_calls: [call] }), 'MODEL_TOOL_SHAPE');
  await expectTransportFailure(() => choice('tool_calls', { content: [privateValue], tool_calls: [call] }), 'MODEL_TOOL_SHAPE');
});

test('Pi only uses a validated single call, discards its preface and reasoning, then accepts stop with an empty tool list', async t => {
  const requests = [], executions = [];
  const transport = createOpenAITextTransport({ endpoint: fixtureEndpoint, readKey: () => tokenMarker, maxTokens: 384,
    fetchImpl: async (_url, options) => {
      requests.push(JSON.parse(options.body));
      if (requests.length === 1) return choice('tool_calls', { content: 'PREFACE_DO_NOT_REPLY', tool_calls: [functionCall()] });
      return choice('stop', { content: '只返回最终总结', tool_calls: [] });
    } });
  const router = setup(transport, { authorizeTool: () => true, tools: [{ name: 'web_search', description: 'fixture',
    parameters: { type: 'object', properties: { query: { type: 'string' } }, required: ['query'], additionalProperties: false },
    validate: args => Object.keys(args).length === 1 && args.query === '新闻',
    run: args => { executions.push(args.query); return { status: 'found' }; } }] });
  t.after(router.reset);
  assert.deepEqual(await router.prompt(event()), { text: '只返回最终总结' });
  assert.deepEqual(executions, ['新闻']);
  assert.equal(requests.length, 2);
  assert.ok(requests.every(r => r.max_tokens === 384));
  assert.doesNotMatch(JSON.stringify(requests), /PREFACE_DO_NOT_REPLY|RAW_PRIVATE_BODY_MARKER|FAKE_CREDENTIAL_MARKER/);
  assert.equal(requests[1].messages.at(-2).content, null);
  assert.equal(requests[1].messages.at(-1).tool_call_id, 'call_1');
});

const batchCall = (id, name, args) => ({ ...functionCall(name, typeof args === 'string' ? args : JSON.stringify(args)), id });
const queryCall = (id, query = 'AI 新闻') => batchCall(id, 'web_search', { query });
const fetchCall = (id, result_id) => batchCall(id, 'web_fetch', { result_id });
const articleA = 'web_' + 'a'.repeat(32), articleB = 'web_' + 'b'.repeat(32);
function batchPolicy(reduced, validate = (name, args) => name === 'web_search' ? !!args.query?.trim() && args.query.length <= 128 :
  name === 'web_fetch' && [articleA, articleB].includes(args.result_id)) {
  return { authorize: () => true, validate, onReduced: name => reduced.push(name) };
}

test('only explicit auto web requests disable parallel calls and reduce 2–4 validated same-name calls to the first one', async () => {
  for (const count of [2, 3, 4]) {
    const notes = [], seen = [], sent = [];
    const calls = Array.from({ length: count }, (_, i) => ({ ...queryCall('c_' + i, i ? 'ignored_' + i : '保留 "原文" 新闻'), index: i }));
    const transport = createOpenAITextTransport({ endpoint: fixtureEndpoint, readKey: () => tokenMarker,
      webBatch: batchPolicy(notes, (name, args) => { seen.push([name, args.query]); return true; }),
      fetchImpl: async (_, req) => { sent.push(JSON.parse(req.body)); return choice('tool_calls', { content: 'preface', tool_calls: calls }); } });
    const response = await transport(transportInput());
    assert.equal(sent.length, 1); assert.equal(sent[0].parallel_tool_calls, false);
    assert.equal(seen.length, count); assert.deepEqual(notes, ['web_search']);
    assert.deepEqual(response, { call: { id: 'c_0', name: 'web_search', arguments: { query: '保留 "原文" 新闻' } } });
    assert.doesNotMatch(JSON.stringify(response), /ignored|preface|RAW_PRIVATE_BODY_MARKER/);
  }
  for (const [name, optIn] of [['web_search', false], ['web_read_link', true], ['qq_mark_read', true], [null, true]]) {
    const sent = [], notes = [];
    const transport = createOpenAITextTransport({ endpoint: fixtureEndpoint, readKey: () => tokenMarker,
      webBatch: optIn ? batchPolicy(notes) : null, fetchImpl: async (_, req) => {
        sent.push(JSON.parse(req.body)); return choice('tool_calls', { tool_calls: [queryCall('a'), queryCall('b')] });
      } });
    const input = transportInput(); if (name) input.tools[0].name = name; else input.tools = [];
    await assert.rejects(transport(input), err('MODEL_TOOL_BATCH'));
    assert.equal(sent.length, 1); assert.equal(Object.hasOwn(sent[0], 'parallel_tool_calls'), false); assert.deepEqual(notes, []);
  }
});

test('an invalid, mixed, unissued or unauthorized tail rejects the whole web batch before reduction; no extra model call', async () => {
  const first = queryCall('first'), second = queryCall('other');
  const invalid = [
    [first, first], [first, null], [first, { ...second, index: 4 }], [first, { ...second, unknown: 1 }],
    [first, { ...second, function: { ...second.function, unknown: true } }], [first, queryCall('bad id')],
    [first, queryCall('other', '')], [first, queryCall('other', 'x'.repeat(129))],
    [first, batchCall('other', 'web_search', '{"query":"ok","query":"secret"}')],
    [first, batchCall('other', 'web_search', '{"query":"ok","extra":1}')],
    [first, batchCall('other', 'web_search', 'not-json')], [first, batchCall('other', 'web_search', { query: 1 })],
    [first, batchCall('other', 'web_read_link', { link_index: 1 })], [first, fetchCall('other', articleA)],
    [first, batchCall('other', 'qq_mark_read', {})], [first, batchCall('other', 'arbitrary_send', {})],
    [fetchCall('one', articleA), fetchCall('two', 'web_' + 'f'.repeat(32))],
    Array.from({ length: 5 }, (_, n) => queryCall('id_' + n))
  ];
  for (const calls of invalid) {
    const notes = []; let requests = 0;
    const transport = createOpenAITextTransport({ endpoint: fixtureEndpoint, readKey: () => tokenMarker, webBatch: batchPolicy(notes),
      fetchImpl: async () => { requests++; return choice('tool_calls', { tool_calls: calls }); } });
    const input = transportInput(); input.tools[0].name = calls[0].function.name;
    await assert.rejects(transport(input), e => ['MODEL_TOOL_BATCH', 'PI_TOOL_ARGUMENTS_INVALID', 'MODEL_TOOL_SHAPE', 'PI_TOOL_NOT_ALLOWED'].includes(e.code), JSON.stringify(calls));
    assert.deepEqual(notes, []); assert.equal(requests, 1);
  }
  for (const reason of ['revoked', 'stop', 'reused', 'unadvertised']) {
    const notes = []; let grants = 0;
    const transport = createOpenAITextTransport({ endpoint: fixtureEndpoint, readKey: () => tokenMarker,
      webBatch: { ...batchPolicy(notes), authorize: () => ++grants === 1 || reason !== 'revoked' },
      fetchImpl: async () => choice(reason === 'stop' ? 'stop' : 'tool_calls', { tool_calls: [first, second] }) });
    const input = transportInput();
    if (reason === 'unadvertised') input.tools[0].name = 'web_fetch';
    if (reason === 'reused') input.messages.push({ role: 'assistant', call: { id: 'other', name: 'web_search', arguments: { query: 'earlier' } } });
    await assert.rejects(transport(input), err(['revoked', 'unadvertised'].includes(reason) ? 'PI_TOOL_NOT_ALLOWED' : 'MODEL_TOOL_BATCH'));
    assert.deepEqual(notes, []);
  }
});

test('real Pi receives just one call and one result per web step; omitted calls never enter the transcript', async t => {
  const sent = [], notes = [], executed = [];
  const transport = createOpenAITextTransport({ endpoint: fixtureEndpoint, readKey: () => tokenMarker, maxTokens: 384,
    webBatch: batchPolicy(notes), fetchImpl: async (_, req) => {
      sent.push(JSON.parse(req.body));
      if (sent.length === 1) return choice('tool_calls', { tool_calls: [queryCall('search'), queryCall('ignored_1', '隐藏的第二个查询')] });
      if (sent.length === 2) return choice('tool_calls', { tool_calls: [fetchCall('read', articleA), fetchCall('ignored_2', articleB)] });
      return choice('stop', { content: '仅本轮摘要' });
    } });
  const make = (name, key, extra = {}) => ({ name, description: 'fixture', ...extra,
    parameters: { type: 'object', properties: { [key]: { type: 'string' } }, required: [key], additionalProperties: false },
    validate: args => Object.keys(args).length === 1 && typeof args[key] === 'string',
    run: args => { executed.push(args[key]); return { status: 'ok' }; } });
  const router = setup(transport, { authorizeTool: () => true, tools: [make('web_search', 'query'),
    make('web_fetch', 'result_id', { after: 'web_search', isAvailable: () => true })] });
  t.after(router.reset);
  assert.deepEqual(await router.prompt(event()), { text: '仅本轮摘要' });
  assert.deepEqual(executed, ['AI 新闻', articleA]); assert.deepEqual(notes, ['web_search', 'web_fetch']);
  assert.deepEqual(sent.map(r => r.parallel_tool_calls), [false, false, undefined]);
  assert.deepEqual(sent.map(r => r.max_tokens), [384, 384, 384]);
  assert.doesNotMatch(JSON.stringify(sent), /ignored_[12]|隐藏的第二个查询|web_b{32}/);
  assert.deepEqual(sent[2].messages.filter(m => m.role === 'tool').map(m => m.tool_call_id), ['search', 'read']);
});
