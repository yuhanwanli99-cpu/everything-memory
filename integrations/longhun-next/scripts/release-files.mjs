// Exact runtime allowlist; never distribute profiles, local files or debug material.
const files014 = [
  'manifest.json', 'package.json', 'src/main.cjs', 'src/preload.js', 'src/settings.js',
  'src/settings-host.js', 'src/account-config.js', 'src/agent-sessions.js', 'src/pi-agent.js',
  'src/openai-text-transport.js', 'vendor/pi/pi-core.cjs', 'vendor/pi/LICENSE.txt', 'vendor/pi/provenance.json'
];
const files015 = [...files014, 'src/qq-reception.js', 'src/social-v2.js'];
const files016 = [...files015, 'src/profile-controls.js'];
const files017 = [...files016, 'src/v2-tooling.js'];
const files018 = [...files017, 'src/workbench-media.js'];
const files019 = [...files018, 'src/memory-policy.js', 'src/memory-store.js'];
const files020 = [...files019, 'src/v2-search.js', 'src/audit-trail.js'];
const files021 = [...files020, 'src/v2-public-web.js'];
const files022 = [...files021, 'src/builtin-personas.js', 'vendor/qq-bridge/roles/小鲸鱼.md', 'vendor/qq-bridge/LICENSE'];
const files023 = [...files022, 'src/conversation-tools.js', 'src/delivery-handoff.js', 'src/manual-send-verifier.js', 'src/builtin-avatar.js',
  'vendor/qq-bridge/assets/deepseek娘.png'];
const files027 = [...files023, 'src/auto-wire.js', 'src/auto-reply.js'];
const files0210 = [...files027, 'src/web-reply.js'];
const files030 = [...files0210, 'src/auto-runtime.js'];
const files033 = [...files030,'src/auto-images.js'];
const files036 = [...files033,'src/auto-voice.js'];
const files0312 = [...files036,'src/voice-calibration.js'];
const files0313 = [...files0312,'src/sticker-library.js','src/sticker-native.js','src/stickers.js'];
const files0314 = [...files0313, 'src/everything-memory.js'];
export const previousLists = { '0.1.4': files014, '0.1.5': files015, '0.1.6': files016, '0.1.7': files017, '0.1.8': files018, '0.1.9': files019,
  '0.2.0': files020, '0.2.1': files021, '0.2.2': files022, '0.2.3': files023, '0.2.4': files023, '0.2.5': files023, '0.2.6': files023, '0.2.7': files027, '0.2.8': files027, '0.2.9': files027, '0.2.10': files0210, '0.2.11': files0210, '0.2.12': files0210, '0.3.0': files030, '0.3.1': files030, '0.3.2': files030, '0.3.3': files033, '0.3.4': files033, '0.3.5': files033, '0.3.6': files036, '0.3.7': files036, '0.3.8': files036, '0.3.9': files036, '0.3.10': files036, '0.3.11': files036, '0.3.12':files0312, '0.3.13':files0313, '0.3.14':files0314 };
export const releaseFiles = Object.freeze([...files0314, 'src/group-summary.js']);
export const releaseVersion = '0.3.15';
