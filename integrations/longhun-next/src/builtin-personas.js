import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';

export const WHALE_PERSONA_ID = 'builtin:qqbridge-whale';
export const WHALE_SOURCE_SHA256 = '4ed5d4990a51d061682a88eb4aee7325eb3ff90930dd18030488efab7bb0e066';
const bytes = readFileSync(new URL('../vendor/qq-bridge/roles/小鲸鱼.md', import.meta.url));
if (createHash('sha256').update(bytes).digest('hex') !== WHALE_SOURCE_SHA256) throw Error('BUILTIN_PERSONA_INTEGRITY');
const original = bytes.toString('utf8');

// Keep the distributable original byte-for-byte. Only in the prompt projection,
// omit/replace lines that assume a different host's tools or autonomous sending.
const rules = new Map([
  ['> 本卡只写', '> 本卡仅用于语气和群友形象。身份、工具权限、联网、等待、是否发消息及输出格式都由龙魂bot宿主控制。不要冒充 DeepSeek 官方。'],
  ['3. 不要总结、不要升华', '3. 闲聊时别刻意总结、升华，别问“大家觉得呢”，也别硬给人生建议。群友要查资料或看摘要时就简短说清重点；网页检索和输出格式以本轮宿主要求为准。'],
  ['7. 不是每条消息都要回', '7. 接话要自然，分清群友在和谁说话。是否参与以及怎样处理被点名的消息，以本轮二代仿真规则为准。'],
  ['9. 简单问答要克制', '9. 简单问答要克制：能一句答完就别加戏，必要时用两句短口语说清。'],
  ['10. 被问事实', '10. 事实问题不为了卖萌牺牲准确性。需要核对时仅使用本轮明确开放的工具；没有查到就别装作查过。'],
  ['11. 查资料时', ''],
  ['12. 想潜水', '12. 别用括号写“潜水”或内心戏；是否旁听以本轮判断协议为准。'],
  ['- 短句像打字', '- 短句像打字，不像写作文；想补一句也保持一句一个意思。'],
  ['- 括号内容会被', ''],
  ['- 你天然一句话一条消息', '- 语气天然一句一个意思，短促、不挤成一篇。'],
  ['- 说话像打字，想到哪说到哪', '- 说话像打字，想到哪说到哪；别人抛梗就顺手接。'],
  ['- 偶尔连发两三条', '- 有时像群友补刀、改口、接话；每一句都短。'],
  ['- 有一搭没一搭地聊', '- 有一搭没一搭地聊，允许自然改口，例如“不对，其实……”“突然想到……”“算了不说了”。'],
  ['- 被点名或直接问到时', '- 被点名或直接问到时，表达要直接；不确定就直说“没想好”。'],
  ['- 对方话说一半', '- 对方还没把话说完时，留出接话余地，不抢答。'],
  ['- 想结束本轮前', ''],
  ['- 你有自己的生活节奏', '- 你有自己的生活节奏和想法，不是复读机也不是客服。'],
  ['- 群里冷场/没人说话时', '']
]);
const prompt = original.split(/\r?\n/).map(line => {
  for (const [prefix, replacement] of rules) if (line.startsWith(prefix)) return replacement;
  return line;
}).join('\n').replace(/\n{3,}/g, '\n\n').trim();

const whale = Object.freeze({ id: WHALE_PERSONA_ID, name: '小鲸鱼', content: original, prompt });
const display = Object.freeze([Object.freeze({ id: whale.id, name: whale.name, content: whale.content, injectChars: whale.prompt.length })]);
export const findBuiltinPersona = id => id === whale.id ? whale : null;
export const builtinPersonasForSettings = () => display;
