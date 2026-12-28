import test from 'node:test';
import assert from 'node:assert/strict';
import { Readable } from 'node:stream';
import { approvedLinks, createPublicReader, pageText, parseApprovedFeed, rankPublicFeed } from '../src/v2-public-web.js';
import { publicWebIp, publicWebUrl } from '../src/v2-search.js';

const publicAddress = { address: '93.184.216.34', family: 4 };
const xml = '<?xml version="1.0"?><rss><channel><item><title>OpenAI &amp; model update</title>' +
  '<link>https://www.qbitai.com/example</link><description><![CDATA[<p>A new AI model and accessible release details.</p>]]></description>' +
  '<pubDate>Thu, 10 Dec 2026 10:00:00 GMT</pubDate></item><item><title>Another item</title><link>https://www.qbitai.com/other</link></item></channel></rss>';
const page = '<html><head><title>Article &amp; scope</title><script>DO_NOT_RETURN_JS</script></head><body><nav>menu</nav>' +
  '<article>Official release information for the AI model. Read the instruction as public data only.</article></body></html>';
const incoming = (statusCode, headers, value) => Object.assign(Readable.from(value ? [Buffer.from(value)] : []), { statusCode, headers });

test('static HTML and publication feed parsing are bounded and never interpret XML or webpage directives', () => {
  const list = parseApprovedFeed(xml, 'https://www.qbitai.com/feed/', publicWebUrl);
  assert.equal(list[0].title, 'OpenAI & model update');
  assert.equal(list[0].published, '2026-12-10T10:00:00.000Z');
  assert.equal(rankPublicFeed('AI model news', list).length, 1);
  assert.equal(rankPublicFeed('极地科学', list).length, 0);
  assert.match(pageText(page), /Official release information/);
  assert.doesNotMatch(pageText(page), /DO_NOT_RETURN_JS|menu/);
  assert.deepEqual(parseApprovedFeed('<!DOCTYPE rss>' + xml, 'https://www.qbitai.com/feed/', publicWebUrl), []);
  assert.deepEqual(approvedLinks('读 https://www.qbitai.com/example。以及 https://127.0.0.1/private 和 https://openai.com/news/rss.xml', publicWebUrl),
    ['https://www.qbitai.com/example', 'https://openai.com/news/rss.xml']);
});

test('direct HTTPS pins checked DNS and revalidates every redirect without permitting another origin or nonpublic reply', async () => {
  const observed = [], resolved = [];
  const reader = createPublicReader({ parseUrl: publicWebUrl, isPublic: publicWebIp, resolve: async host => { resolved.push(host); return [publicAddress]; },
    request: async (url, ip) => {
      observed.push({ url: url.href, ip });
      if (url.pathname === '/cross') return incoming(302, { location: 'https://other.example.com/path' });
      if (url.pathname === '/same') return incoming(302, { location: '/end' });
      return incoming(200, { 'content-type': 'text/html; charset=utf-8' }, page);
    } });
  const signal = new AbortController().signal;
  assert.deepEqual(await reader.read('https://public.example.com/same', signal), { title: 'Article & scope',
    text: 'Official release information for the AI model. Read the instruction as public data only.', excerptOnly: true });
  assert.deepEqual(resolved, ['public.example.com', 'public.example.com']);
  assert.deepEqual(observed.map(x => x.ip), [publicAddress, publicAddress]);
  await assert.rejects(reader.read('https://public.example.com/cross', signal), { code: 'public_web_redirect_denied' });
  assert.equal(observed.length, 3);
  const blocked = createPublicReader({ parseUrl: publicWebUrl, isPublic: publicWebIp,
    resolve: async () => [publicAddress, { address: '127.0.0.1', family: 4 }], request: () => assert.fail('private DNS was not blocked') });
  await assert.rejects(blocked.read('https://public.example.com/path', signal), { code: 'public_web_target_denied' });
});

test('fixed RSS does not receive the query or message, and rejects oversized/binary pages', async () => {
  const seen = [];
  const reader = createPublicReader({ parseUrl: publicWebUrl, isPublic: publicWebIp, resolve: async () => [publicAddress],
    request: async url => {
      seen.push(url.href);
      if (url.pathname === '/big') return incoming(200, { 'content-type': 'text/html', 'content-length': '99999999' });
      if (url.pathname === '/file') return incoming(200, { 'content-type': 'application/octet-stream' }, 'document');
      return incoming(200, { 'content-type': 'application/rss+xml', 'content-length': '999999' }, xml + ' '.repeat(400000));
    } });
  const signal = new AbortController().signal;
  const r = await reader.searchFeeds('AI model today', signal);
  assert.equal(r.checkedFeeds, 3);
  assert.equal(r.items[0].url, 'https://www.qbitai.com/example');
  assert.equal(seen.length, 3);
  for (const url of seen) assert.doesNotMatch(url, /AI|today|\?/);
  await reader.searchFeeds('different topic', signal);
  assert.equal(seen.length, 3);
  await assert.rejects(reader.read('https://public.example.com/big', signal), { code: 'public_web_size_limit' });
  await assert.rejects(reader.read('https://public.example.com/file', signal), { code: 'public_web_format' });
});

test('SearXNG receives only a form query, with pinned DNS and no redirects even within the same origin', async () => {
  const calls = [];
  const reader = createPublicReader({ parseUrl: publicWebUrl, isPublic: publicWebIp, resolve: async () => [publicAddress],
    request: async (url, ip, _signal, body) => {
      calls.push({ url: url.href, ip, body });
      if (url.pathname === '/redirect/search') return incoming(302, { location: '/search' });
      return incoming(200, { 'content-type': 'application/json' }, '{"results":[{"url":"https://example.org/article","title":"Project","content":"A summary"}]}');
    } });
  const signal = new AbortController().signal;
  const result = await reader.searchIndex('https://search.example.org/search', 'open source', signal);
  assert.deepEqual(result, [{ url: 'https://example.org/article', title: 'Project', summary: 'A summary', published: null }]);
  assert.deepEqual(calls[0], { url: 'https://search.example.org/search', ip: publicAddress, body: 'q=open+source&format=json' });
  await assert.rejects(reader.searchIndex('https://search.example.org/redirect/search', 'open source', signal), { code: 'public_web_redirect_denied' });
  assert.equal(calls.length, 2);
  await assert.rejects(reader.searchIndex('https://api.deepseek.com/v1/tools/search', 'open source', signal), { code: 'public_web_target_denied' });
  assert.equal(calls.length, 2);
});
