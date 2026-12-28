import kernel from '../vendor/pi/pi-core.cjs';
import { MODEL_TOOL_ID, MODEL_TOOL_NAME, MAX_TOOL_DECLARATIONS, isPublicModelError } from './openai-text-transport.js';

const { Agent, createAssistantMessageEventStream, getSystemMessageText } = kernel;
const MAX_HISTORY_TURNS = 4;
const MAX_TEXT = 4000;
const MAX_SYSTEM_TEXT = 22000; // Behavior instructions + bounded operator-authored persona.
const MAX_REPLY = 2000;
const failure = code => Object.assign(new Error(code), { code });
const stickerFollowups=new Set(['qq_send_sticker','qq_get_sticker_image','qq_sticker_note','qq_set_sticker_remark']);
const knownFollowup = new Map([...[...stickerFollowups].map(name=>[name,'qq_list_stickers']),['web_fetch', 'web_search'], ['qq_mark_read', 'qq_get_unread_messages']]);
const checkText = (value, max) => typeof value === 'string' && value.length <= max && !!value.trim();
const prop = (value, key) => value && typeof value === 'object' ? Object.getOwnPropertyDescriptor(value, key)?.value : undefined;

function transcript(context) {
  return Object.freeze(context.messages.map(m => {
    if (m.role === 'assistant' && m.content?.length === 1 && m.content[0].type === 'toolCall') {
      const { id, name, arguments: args } = m.content[0];
      return Object.freeze({ role: 'assistant', call: { id, name, arguments: args } });
    }
    if (m.role === 'toolResult' && !m.isError && Array.isArray(m.content) && m.content.length === 1 && m.content[0].type === 'text') {
      return Object.freeze({ role: 'tool', toolCallId: m.toolCallId, content: m.content[0].text });
    }
    if (!['system', 'user', 'assistant'].includes(m.role)) throw failure('PI_TRANSCRIPT_INVALID');
    if (Array.isArray(m.content) && m.content.some(block => block.type !== 'text' || typeof block.text !== 'string')) {
      throw failure('PI_TRANSCRIPT_INVALID');
    }
    const content = m.role === 'system' ? getSystemMessageText(m)
      : Array.isArray(m.content) ? m.content.map(x => x.text).join('\n') : m.content;
    if (typeof content !== 'string' || content.length > (m.role === 'system' ? MAX_SYSTEM_TEXT : MAX_TEXT)) throw failure('PI_TRANSCRIPT_INVALID');
    return Object.freeze({ role: m.role, content });
  }));
}

function readReply(raw, tools) {
  const keys = raw && typeof raw === 'object' && !Array.isArray(raw) ? Reflect.ownKeys(raw) : [];
  const text = prop(raw, 'text');
  if (keys.length === 1 && keys[0] === 'text' && checkText(text, MAX_REPLY)) {
    return { stopReason: 'stop', content: [{ type: 'text', text }] };
  }
  const call = prop(raw, 'call'), id = prop(call, 'id'), name = prop(call, 'name'), args = prop(call, 'arguments');
  if (keys.length === 1 && keys[0] === 'call' && typeof id === 'string' && MODEL_TOOL_ID.test(id) && typeof name === 'string') {
    const tool = tools.find(t => t.name === name);
    if (!tool) throw failure('PI_PROVIDER_RESULT_INVALID');
    if (!tool.validate(args)) throw failure('PI_TOOL_ARGUMENTS_INVALID');
    return { stopReason: 'toolUse', content: [{ type: 'toolCall', id, name, arguments: args }] };
  }
  throw failure('PI_PROVIDER_RESULT_INVALID');
}

// Hard host deadline also handles a transport that ignores AbortSignal. No retries.
async function transportOnce(complete, request, signal, timeoutMs) {
  const timeout = new AbortController();
  const combined = AbortSignal.any([signal, timeout.signal]);
  let stop;
  const stopped = new Promise((_, reject) => {
    stop = () => reject(failure(signal.aborted ? 'PI_AGENT_CANCELLED' : 'PI_PROVIDER_TIMEOUT'));
    if (combined.aborted) stop();
    else combined.addEventListener('abort', stop, { once: true });
  });
  const timer = setTimeout(() => timeout.abort(), timeoutMs);
  try {
    return await Promise.race([stopped, Promise.resolve().then(() => {
      if (combined.aborted) throw failure('PI_AGENT_CANCELLED');
      return complete(Object.freeze({ ...request, signal: combined }));
    })]);
  } finally {
    clearTimeout(timer);
    combined.removeEventListener('abort', stop);
  }
}

// Numeric zero is required by Pi's internal message type; it is not provider usage.
const piPlaceholderUsage = () => ({
  input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
  cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 }
});

/**
 * Active Pi Agent implementing the local session port. Model transport must be
 * injected by the host; there is no default client, credential discovery or fetch.
 */
export function createPiAgentPort({ complete, modelId, systemPrompt = '请用简体中文回复当前发言者。', timeoutMs = 45000,
  tools = [], authorizeTool = () => false } = {}) {
  if (typeof complete !== 'function' || !checkText(modelId, 160) || !checkText(systemPrompt, MAX_SYSTEM_TEXT) ||
      !Number.isSafeInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 90000 || typeof authorizeTool !== 'function' ||
      !Array.isArray(tools) || tools.length > MAX_TOOL_DECLARATIONS || new Set(tools.map(t => t?.name)).size !== tools.length ||
      tools.some(t => !t || typeof t.name !== 'string' || !MODEL_TOOL_NAME.test(t.name) ||
        typeof t.description !== 'string' || !t.parameters || typeof t.validate !== 'function' || typeof t.run !== 'function' ||
        (t.after !== undefined && (knownFollowup.get(t.name) !== t.after || typeof t.isAvailable !== 'function')))) {
    throw failure('PI_AGENT_CONFIGURATION_REQUIRED');
  }
  // Descriptor is only for Pi's protocol. Cost/context figures are not telemetry
  // or provider claims, and no endpoint or credential is discovered by the kernel.
  const model = Object.freeze({
    id: modelId, name: modelId, api: 'longhun-text-port', provider: 'longhun-host', baseUrl: '',
    reasoning: false, input: ['text'], contextWindow: 32768, maxTokens: 1024,
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }
  });

  return Object.freeze({ openSession(_scope, { signal } = {}) {
    if (signal?.aborted) throw failure('PI_AGENT_CANCELLED');
    let closed = false, turn = null;
    const declarations = offered => offered.map(({ name, description, parameters }) => ({ name, description, parameters }));
    const agent = new Agent({
      initialState: { model, systemPrompt, tools: tools.map(tool => ({
        name: tool.name, label: tool.name, description: tool.description, parameters: tool.parameters,
        async execute(_id, args, signal) {
          const current = turn;
          if (closed || !current || current.signal.aborted || signal?.aborted || current.executions !== current.requests - 1 ||
              !current.offered.includes(tool) || authorizeTool() !== true || !tool.validate(args)) {
            throw failure('PI_TOOL_NOT_ALLOWED');
          }
          current.executions++;
          current.lastTool = tool.name;
          const remaining = Math.ceil(current.until - performance.now());
          if (remaining <= 0) { current.error = 'PI_PROVIDER_TIMEOUT'; throw failure(current.error); }
          const deadline = AbortSignal.timeout(remaining);
          const active = AbortSignal.any([current.signal, deadline, ...(signal ? [signal] : [])]);
          let result;
          try { result = await tool.run(args, active); }
          finally { if (deadline.aborted) current.error = 'PI_PROVIDER_TIMEOUT'; }
          active.throwIfAborted();
          if (closed || turn !== current || authorizeTool() !== true) throw failure('PI_TOOL_NOT_ALLOWED');
          const text = JSON.stringify(result);
          if (!checkText(text, 3000)) throw failure('PI_TOOL_RESULT_INVALID');
          return { content: [{ type: 'text', text }], details: {} };
        }
      })) },
      identity: { attribution: null },
      toolExecution: 'sequential',
      beforeToolCall({ toolCall, args, assistantMessage }, signal) {
        const tool = tools.find(t => t.name === toolCall.name);
        if (closed || !turn || turn.executions !== turn.requests - 1 || turn.signal.aborted || signal?.aborted ||
            authorizeTool() !== true || assistantMessage.content.length !== 1 || !tool || !turn.offered.includes(tool) ||
            !tool.validate(toolCall.arguments) || !tool.validate(args) || JSON.stringify(args) !== JSON.stringify(toolCall.arguments)) {
          if (turn) turn.error = 'PI_TOOL_NOT_ALLOWED';
          return { block: true, reason: 'PI_TOOL_NOT_ALLOWED', terminate: true };
        }
      },
      finishTurn({ toolResults }) {
        if (turn && toolResults.some(result => result.isError)) turn.error ??= 'PI_TOOL_FAILED';
        return turn?.error ? { action: 'end' } : undefined;
      },
      streamFn(selected, context, { signal: kernelSignal } = {}) {
        const stream = createAssistantMessageEventStream();
        const current = turn;
        const permitted = !!current && !closed && !current.error && (current.requests === 0 ||
          tools.length > 0 && current.requests <= 2 && current.executions === current.requests && authorizeTool() === true &&
          (current.requests === 1 || knownFollowup.has(current.lastTool)));
        if (permitted) current.requests++;
        const offered = !permitted ? [] : current.requests === 1 ? tools.filter(t => !t.after || (t.direct===true&&stickerFollowups.has(t.name))) :
          current.requests === 2 ? tools.filter(t => t.after && t.after === current.lastTool && t.isAvailable() === true) : [];
        if (current) current.offered = offered;
        const base = { role: 'assistant', api: selected.api, provider: selected.provider, model: selected.id,
          usage: piPlaceholderUsage(), timestamp: Date.now() };
        void (async () => {
          try {
            if (!permitted) throw failure('PI_PROVIDER_BUDGET_EXCEEDED');
            const active = AbortSignal.any([current.signal, ...(kernelSignal ? [kernelSignal] : [])]);
            const remaining = Math.ceil(current.until - performance.now());
            if (remaining <= 0) throw failure('PI_PROVIDER_TIMEOUT');
            const response = await transportOnce(complete, { modelId, messages: transcript(context),
              ...(tools.length ? { toolMode: true, tools: declarations(offered) } : {}) }, active, remaining);
            const answer = readReply(response, offered);
            if (active.aborted || closed || turn !== current) throw failure('PI_AGENT_CANCELLED');
            const message = { ...base, ...answer };
            stream.push({ type: 'start', partial: message });
            stream.push({ type: 'done', reason: message.stopReason, message });
          } catch (error) {
            if (current) current.error ??= isPublicModelError(error?.code) || ['PI_PROVIDER_TIMEOUT', 'PI_PROVIDER_RESULT_INVALID', 'PI_TOOL_ARGUMENTS_INVALID', 'PI_TOOL_NOT_ALLOWED',
              'PI_VISION_REQUEST_FAILED', 'V2_DRAFT_BUDGET', 'MEMORY_UNAVAILABLE', 'MEMORY_STORAGE_UNSAFE', 'MEMORY_CONTEXT_LIMIT', 'MEMORY_SCOPE_DENIED'].includes(error?.code)
              ? error.code : 'PI_PROVIDER_FAILED';
            const reason = (closed || current?.signal.aborted || kernelSignal?.aborted) ? 'aborted' : 'error';
            stream.push({ type: 'error', reason, error: { ...base, content: [], stopReason: reason,
              errorMessage: 'PI_TEXT_REQUEST_UNAVAILABLE' } });
          } finally {
            stream.end();
          }
        })();
        return stream;
      }
    });

    async function prompt(input, { signal } = {}) {
      if (closed || signal?.aborted) throw failure('PI_AGENT_CANCELLED');
      if (turn) throw failure('PI_AGENT_BUSY');
      const text = prop(input, 'text');
      if (!checkText(text, MAX_TEXT)) throw failure('PI_AGENT_INVALID_PROMPT');
      const checkpoint = agent.state.messages.slice();
      // Keep the system message and complete previous pairs; no disk history.
      agent.state.messages = [...checkpoint.filter(m => m.role === 'system'),
        ...checkpoint.filter(m => m.role !== 'system').slice(-2 * MAX_HISTORY_TURNS)];
      const local = new AbortController();
      const cancel = () => { local.abort(); agent.abort(); };
      turn = { signal: local.signal, requests: 0, executions: 0, lastTool: null, offered: [], until: performance.now() + timeoutMs, error: null, cancel };
      signal?.addEventListener('abort', cancel, { once: true });
      let success = false;
      try {
        await agent.prompt(text);
        if (closed || signal?.aborted || local.signal.aborted) throw failure('PI_AGENT_CANCELLED');
        if (!turn.requests || turn.error) throw failure(turn.error ?? 'PI_PROVIDER_FAILED');
        const last = agent.state.messages.at(-1);
        if (last?.role !== 'assistant' || last.stopReason !== 'stop' || last.content.length !== 1 ||
          last.content[0].type !== 'text' || !checkText(last.content[0].text, MAX_REPLY)) throw failure('PI_PROVIDER_RESULT_INVALID');
        success = true;
        // Never persist tool arguments/results in the rolling text history.
        agent.state.messages = agent.state.messages.filter(m => m.role !== 'toolResult' &&
          !(m.role === 'assistant' && m.content?.some(c => c.type === 'toolCall')));
        return Object.freeze({ text: last.content[0].text });
      } finally {
        signal?.removeEventListener('abort', cancel);
        if (closed) agent.state.messages = [];
        else if (!success) agent.state.messages = checkpoint;
        turn = null;
      }
    }

    return Object.freeze({ prompt, close() {
      closed = true;
      if (turn) turn.cancel();
      else agent.state.messages = [];
    } });
  } });
}
