import test from 'node:test';
import assert from 'node:assert/strict';
import { Readable } from 'node:stream';
import { normalizeSearchIndex, createWorkbenchSearch, onlyQuestionTerms, publicWebIp, publicWebUrl } from '../src/v2-search.js';
import { createPublicReader } from '../src/v2-public-web.js';

const resolvePublic = async () => [{ address: '93.184.216.34', family: 4 }];
const incoming = (statusCode, headers, body = '') => Object.assign(Readable.from([Buffer.from(body)]), { statusCode, headers });

test('search queries use only the approved message; credential patterns and unapproved words are refused', () => {
  const original = '看看英伟达最新发布了什么新闻，NVIDIA RTX 50';
  assert.equal(onlyQuestionTerms('英伟达 发布 最新', original), true);
  assert.equal(onlyQuestionTerms('NVIDIA RTX 50 新闻', original), true);
  for (const query of ['beijing', '其他群专用回忆', 'NVIDIA 123456789', 'ＮＶＩＤＩＡ １２３４５６７８９', 'NVIDIA u_sample_UID4', 'https://test.invalid/', 'news', 'NVIDIA -site:hostname']) {
    assert.equal(onlyQuestionTerms(query, original + ' １２３４５６７８９'), false, query);
  }
});

test('result URL and DNS checks reject nonpublic networks, tokens, redirects and local schemes', () => {
  assert.equal(publicWebIp('93.184.216.34'), true);
  assert.equal(publicWebIp('2606:2800:220:1:248:1893:25c8:1946'), true);
  for (const address of ['10.0.0.1', '172.18.0.1', '100.64.0.1', '198.51.100.1', '169.254.169.254', '127.0.0.1', '::ffff:127.0.0.1', 'fe80::12', '2001:db8::1', '2002:7f00:1::1']) assert.equal(publicWebIp(address), false);
  assert.equal(publicWebUrl('https://public.example.com/article?id=2').hostname, 'public.example.com');
  for (const url of ['http://public.example.com', 'https://192.168.1.2', 'https://a.local', 'https://u:p@public.example.com',
    'https://public.example.com:4443/path', 'https://public.example.com/page?api_key=dummy', 'https://123/', 'file:///tmp/demo']) assert.equal(publicWebUrl(url), null);
});

test('the optional search address normalizes to a fixed search path and takes no credential or vendor address', () => {
  assert.equal(normalizeSearchIndex(' https://search.example.org/ '), 'https://search.example.org/search');
  assert.equal(normalizeSearchIndex('https://search.example.org/searxng'), 'https://search.example.org/searxng/search');
  assert.equal(normalizeSearchIndex('https://search.example.org/search'), 'https://search.example.org/search');
  assert.equal(normalizeSearchIndex(''), '');
  for (const invalid of ['http://localhost:8080', 'https://192.168.0.1', 'https://search.example.org/?token=not-a-key',
    'https://user:pass@search.example.org/', 'https://api.deepseek.com/v1/tools/search', 'https://search.example.org/%253F']) {
    assert.throws(() => normalizeSearchIndex(invalid), { code: 'SEARCH_INDEX_INVALID' });
  }
});

test('search results have opaque per-round IDs; direct fetch cannot serve a private-result address', async () => {
  const seen = [];
  const publicReader = createPublicReader({ parseUrl: publicWebUrl, isPublic: publicWebIp,
    resolve: async name => name === 'private.example.com' ? [{ address: '192.168.0.1', family: 4 }] : resolvePublic(),
    request: async (url, ip, signal, form) => {
      seen.push([url.href, Object.fromEntries(new URLSearchParams(form))]);
      return incoming(200, { 'content-type': 'application/json' }, JSON.stringify({ results: [{ url: 'https://private.example.com/', title: '私网 DNS 结果' },
        { url: 'https://a.example.com/?token=token', title: '不能采用' }, { url: 'https://public.example.com/', title: '公开项目', content: '<b>提取文本</b>' }] }));
    } });
  const client = createWorkbenchSearch({ question: '本轮问开源项目', canRun: () => true,
    indexEndpoint: 'https://search.example.org/search', publicReader });
  const signal = new AbortController().signal;
  assert.equal(client.canFetch(), false);
  assert.equal((await client.fetch('https://public.example.com', signal)).status, 'failed');
  const result = await client.search('开源 项目', signal);
  assert.equal(result.status, 'found'); assert.equal(result.results.length, 2);
  assert.equal(result.source, 'searxng');
  assert.match(result.results[0].id, /^web_[a-f0-9]{32}$/);
  assert.doesNotMatch(JSON.stringify(result), /https|<b>/);
  assert.equal(client.canFetch(), true);
  const fetched = await client.fetch(result.results[0].id, signal);
  assert.equal(fetched.reason, 'public_web_target_denied');
  assert.equal(client.canFetch(), false);
  assert.deepEqual(seen, [['https://search.example.org/search', { q: '开源 项目', format: 'json' }]]);
});
