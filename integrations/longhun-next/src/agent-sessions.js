// Host-side Agent port. It neither calls a model API directly nor adds QQ actions.
const id = /^[A-Za-z0-9_-]{1,128}$/;
const limits = { sessions: 32, recentEvents: 128, input: 4000, output: 2000 };
const failure = code => Object.assign(new Error(code), { code });
const openKey = scope => JSON.stringify([scope.robotUid, scope.kind, scope.conversationId, scope.senderUid]);
const validId = value => typeof value === 'string' && id.test(value);

function readInput(value) {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw failure('AGENT_INVALID_INPUT');
  const input = {};
  const fields = ['robotUid', 'kind', 'conversationId', 'senderUid', 'eventId', 'text'];
  const keys = Reflect.ownKeys(value);
  if (keys.length !== fields.length || keys.some(k => !fields.includes(k))) throw failure('AGENT_INVALID_INPUT');
  for (const k of fields) {
    const descriptor = Object.getOwnPropertyDescriptor(value, k);
    if (!descriptor || !Object.hasOwn(descriptor, 'value')) throw failure('AGENT_INVALID_INPUT');
    input[k] = descriptor.value;
  }
  if (!['group', 'private'].includes(input.kind) ||
    !['robotUid', 'conversationId', 'senderUid', 'eventId'].every(k => validId(input[k])) ||
    typeof input.text !== 'string' || !input.text.trim() || input.text.length > limits.input) {
    throw failure('AGENT_INVALID_INPUT');
  }
  return Object.freeze(input);
}

function closeSession(session) {
  try { Promise.resolve(session?.close?.()).catch(() => {}); } catch { /* best effort */ }
}

function abortable(signal, run) {
  let listener;
  const cancel = new Promise((_, reject) => {
    listener = () => reject(failure('AGENT_CANCELLED'));
    if (signal.aborted) listener();
    else signal.addEventListener('abort', listener, { once: true });
  });
  return Promise.race([cancel, Promise.resolve().then(run)])
    .finally(() => signal.removeEventListener('abort', listener));
}

/**
 * agent.openSession(scope, { signal }) resolves a session exposing prompt(input, { signal }).
 * Scope and trusted authorization are supplied by the host, never chosen by the model.
 */
export function createAgentSessions({ agent, authorize } = {}) {
  if (typeof agent?.openSession !== 'function' || typeof authorize !== 'function') throw failure('AGENT_PORT_REQUIRED');
  let currentUid = null;
  const sessions = new Map();

  function approved(input) {
    if (currentUid !== input.robotUid) return false;
    try { return authorize(input) === true && currentUid === input.robotUid; } catch { return false; }
  }

  function reset() {
    currentUid = null;
    const old = [...sessions.values()];
    sessions.clear();
    for (const entry of old) {
      entry.running?.abort();
      closeSession(entry.session);
    }
  }

  function bindAccount(uid) {
    if (!validId(uid)) throw failure('AGENT_INVALID_ACCOUNT');
    // A new trusted login epoch also resets same-UID sessions.
    reset();
    currentUid = uid;
  }

  async function prompt(value) {
    const input = readInput(value);
    if (!approved(input)) throw failure('AGENT_SCOPE_DENIED');
    const { eventId, text, ...scope } = input;
    const key = openKey(scope);
    let entry = sessions.get(key);
    if (!entry) {
      if (sessions.size >= limits.sessions) throw failure('AGENT_SESSION_LIMIT');
      entry = { session: null, running: null, events: new Set() };
      sessions.set(key, entry);
    }
    if (entry.events.has(eventId)) throw failure('AGENT_DUPLICATE_EVENT');
    if (entry.running) throw failure('AGENT_SESSION_BUSY');
    entry.events.add(eventId);
    if (entry.events.size > limits.recentEvents) entry.events.delete(entry.events.values().next().value);
    const controller = new AbortController();
    entry.running = controller;
    const { signal } = controller;
    const check = () => {
      if (signal.aborted || sessions.get(key) !== entry) throw failure('AGENT_CANCELLED');
      if (!approved(input)) throw failure('AGENT_SCOPE_DENIED');
      if (signal.aborted || sessions.get(key) !== entry) throw failure('AGENT_CANCELLED');
    };
    try {
      return await abortable(signal, async () => {
        check();
        if (!entry.session) {
          const opened = await agent.openSession(Object.freeze(scope), { signal });
          try {
            check();
            if (typeof opened?.prompt !== 'function') throw failure('AGENT_INVALID_SESSION');
            entry.session = opened;
          } catch (error) {
            closeSession(opened);
            throw error;
          }
        }
        const answer = await entry.session.prompt(Object.freeze({ eventId, text }), { signal });
        check();
        const textResult = answer && typeof answer === 'object' ? Object.getOwnPropertyDescriptor(answer, 'text')?.value : undefined;
        if (typeof textResult !== 'string' || !textResult.trim() || textResult.length > limits.output) {
          throw failure('AGENT_INVALID_RESULT');
        }
        // The host receives text, not permission or an instruction to send a QQ message.
        return Object.freeze({ text: textResult });
      });
    } catch (error) {
      if (error?.code === 'AGENT_SCOPE_DENIED' && sessions.get(key) === entry && entry.session) {
        // A completed-but-denied turn cannot remain in an Agent transcript.
        const denied = entry.session;
        entry.session = null;
        closeSession(denied);
      }
      throw error;
    } finally {
      if (entry.running === controller) entry.running = null;
    }
  }
  return Object.freeze({ bindAccount, prompt, reset });
}
