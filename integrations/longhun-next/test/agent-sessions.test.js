import test from 'node:test';
import assert from 'node:assert/strict';
import { createAgentSessions } from '../src/agent-sessions.js';

const input = (changes = {}) => ({
  robotUid: 'bot_A', kind: 'group', conversationId: 'group_A',
  senderUid: 'sender_A', eventId: 'event_1', text: '测试', ...changes
});
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return { resolve, promise };
}
const errorCode = code => err => err?.code === code;

test('only an authorized active account reaches the Agent; there is no network fallback', async () => {
  let calls = 0;
  const agent = { openSession() { calls++; return { async prompt() { return { text: '收到' }; } }; } };
  assert.throws(() => createAgentSessions({ agent }), errorCode('AGENT_PORT_REQUIRED'));
  const router = createAgentSessions({ agent, authorize: v => v.conversationId === 'group_A' });
  await assert.rejects(router.prompt(input()), errorCode('AGENT_SCOPE_DENIED'));
  router.bindAccount('bot_A');
  await assert.rejects(router.prompt(input({ robotUid: 'bot_B' })), errorCode('AGENT_SCOPE_DENIED'));
  await assert.rejects(router.prompt(input({ conversationId: 'group_B' })), errorCode('AGENT_SCOPE_DENIED'));
  assert.equal(calls, 0);
  assert.deepEqual(await router.prompt(input()), { text: '收到' });
  assert.equal(calls, 1);
});

test('session identity includes robot, conversation type, conversation and sender; duplicate turns are scoped', async () => {
  const opened = [];
  const router = createAgentSessions({
    authorize: () => true,
    agent: { openSession(scope) {
      const index = opened.push(scope);
      return { async prompt(v) { return { text: index + ':' + v.eventId, send: true }; } };
    } }
  });
  router.bindAccount('bot_A');
  assert.deepEqual(await router.prompt(input()), { text: '1:event_1' });
  await assert.rejects(router.prompt(input()), errorCode('AGENT_DUPLICATE_EVENT'));
  assert.deepEqual(await router.prompt(input({ eventId: 'event_2' })), { text: '1:event_2' });
  assert.deepEqual(await router.prompt(input({ senderUid: 'sender_B' })), { text: '2:event_1' });
  assert.deepEqual(await router.prompt(input({ conversationId: 'group_B' })), { text: '3:event_1' });
  assert.deepEqual(await router.prompt(input({ kind: 'private' })), { text: '4:event_1' });
  router.bindAccount('bot_B');
  assert.deepEqual(await router.prompt(input({ robotUid: 'bot_B' })), { text: '5:event_1' });
  assert.equal(opened[4].robotUid, 'bot_B');
});

test('same scope is not concurrent; stop cancels a late response without retry', async () => {
  const wait = deferred(), entered = deferred();
  let closed = 0, signal, invoked = 0;
  const router = createAgentSessions({ authorize: () => true, agent: {
    openSession() {
      return {
        prompt(_input, opts) { invoked++; signal = opts.signal; entered.resolve(); return wait.promise; },
        close() { closed++; }
      };
    }
  } });
  router.bindAccount('bot_A');
  const job = router.prompt(input());
  await entered.promise;
  await assert.rejects(router.prompt(input({ eventId: 'event_2' })), errorCode('AGENT_SESSION_BUSY'));
  router.reset();
  await assert.rejects(job, errorCode('AGENT_CANCELLED'));
  assert.equal(signal.aborted, true);
  wait.resolve({ text: '旧任务迟到' });
  assert.equal(invoked, 1);
  assert.equal(closed, 1);
});

test('same-UID login rotates session and discards a late session creation', async () => {
  const opened = deferred(), entered = deferred(), disposed = deferred();
  let called = 0;
  const router = createAgentSessions({ authorize: () => true, agent: {
    openSession() {
      if (++called > 1) return { async prompt() { return { text: '新登录' }; } };
      entered.resolve();
      return opened.promise;
    }
  } });
  router.bindAccount('bot_A');
  const before = router.prompt(input());
  await entered.promise;
  router.bindAccount('bot_A');
  await assert.rejects(before, errorCode('AGENT_CANCELLED'));
  opened.resolve({
    async prompt() { assert.fail('old session must not get a prompt'); },
    close() { disposed.resolve(); }
  });
  await disposed.promise;
  assert.deepEqual(await router.prompt(input()), { text: '新登录' });
});

test('revoked authorization or unusable output cannot become host text', async () => {
  let open = true;
  const router = createAgentSessions({ authorize: () => open, agent: {
    openSession() { return { async prompt({ eventId }) {
      if (eventId === 'event_1') return { tool: 'send' };
      open = false;
      return { text: '未授权的结果' };
    } }; }
  } });
  router.bindAccount('bot_A');
  await assert.rejects(router.prompt(input()), errorCode('AGENT_INVALID_RESULT'));
  await assert.rejects(router.prompt(input({ eventId: 'event_2' })), errorCode('AGENT_SCOPE_DENIED'));
});

test('rejects arbitrary fields or accessor inputs without executing them', async () => {
  const router = createAgentSessions({ authorize: () => true, agent: { openSession() { assert.fail('must not open'); } } });
  router.bindAccount('bot_A');
  await assert.rejects(router.prompt(input({ tools: [] })), errorCode('AGENT_INVALID_INPUT'));
  const value = input();
  Object.defineProperty(value, 'text', { get() { assert.fail('must not read getter'); } });
  await assert.rejects(router.prompt(value), errorCode('AGENT_INVALID_INPUT'));
});
