import https from 'node:https';
import { lookup } from 'node:dns/promises';
import { isIP } from 'node:net';
import { scrubMemory } from './memory-policy.js';

const CAP = 384 * 1024;
const REDIRECTS = new Set([301, 302, 303, 307, 308]);
const WEB_FEEDS = Object.freeze([
  'https://www.qbitai.com/feed/',
  'https://techcrunch.com/category/artificial-intelligence/feed/',
  'https://openai.com/news/rss.xml'
]);
const fail = code => { throw Object.assign(Error(code), { code }); };
const ENTITY = new Map([['amp', '&'], ['lt', '<'], ['gt', '>'], ['quot', '"'], ['apos', "'"], ['nbsp', ' '], ['ndash', '–'], ['mdash', '—']]);
const MIME = /^(?:text\/(?:html|plain|xml)|application\/(?:xhtml\+xml|xml|rss\+xml|atom\+xml))(?:\s*;|$)/i;
const JSON_MIME = /^application\/(?:json|[a-z0-9.+-]+\+json)(?:\s*;|$)/i;

export function decodeWebEntities(text) {
  return text.replace(/&(#x[0-9a-f]{1,6}|#\d{1,7}|[a-z]{2,8});/gi, (source, entity) => {
    if (entity[0] !== '#') return ENTITY.get(entity.toLowerCase()) ?? source;
    const n = /^#x/i.test(entity) ? parseInt(entity.slice(2), 16) : Number(entity.slice(1));
    return n >= 32 && n <= 0x10ffff && !(n >= 0xd800 && n <= 0xdfff) ? String.fromCodePoint(n) : ' ';
  });
}
export function pageText(raw, cap = 1200) {
  const plain = typeof raw !== 'string' ? '' : raw.slice(0, CAP).replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1')
    .replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/<(script|style|template|noscript|svg|iframe|nav|footer|form)(?:\s[^>]{0,3000})?>[\s\S]*?<\/\1\s*>/gi, ' ')
    .replace(/<[^>]{0,2000}>/g, ' ');
  return scrubMemory(decodeWebEntities(plain)).replace(/[\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g, '')
    .replace(/\s+/g, ' ').trim().slice(0, cap);
}

function tag(body, names) {
  for (const name of names) {
    const m = new RegExp('<' + name + '(?:\\s[^>]{0,2000})?>([\\s\\S]*?)<\\/' + name + '\\s*>', 'i').exec(body);
    if (m) return m[1];
  }
  return '';
}
function rssLink(row, feedUrl, parseUrl) {
  const bare = pageText(tag(row, ['link']), 1600);
  const attr = /<link\b[^>]{0,1200}\bhref\s*=\s*(?:"([^"]{1,1600})"|'([^']{1,1600})')/i.exec(row);
  const input = bare || decodeWebEntities(attr?.[1] || attr?.[2] || '');
  if (!input) return null;
  try { return parseUrl(new URL(input, feedUrl).href); } catch { return null; }
}
export function parseApprovedFeed(xml, feedUrl, parseUrl) {
  if (typeof xml !== 'string' || xml.length > CAP || /<!\s*(?:doctype|entity)\b/i.test(xml.slice(0, 4000))) return [];
  const start = /<(item|entry)(?:\s[^>]{0,1600})?>/gi, results = [];
  const lower = xml.toLowerCase();
  for (let i = 0; i < 36; i++) {
    const m = start.exec(xml);
    if (!m) break;
    const end = lower.indexOf('</' + m[1].toLowerCase() + '>', start.lastIndex);
    if (end < 0) break;
    if (end - start.lastIndex > 45000) { start.lastIndex = end + 3 + m[1].length; continue; }
    const row = xml.slice(start.lastIndex, end);
    start.lastIndex = end + 3 + m[1].length;
    const title = pageText(tag(row, ['title']), 100), u = rssLink(row, feedUrl, parseUrl);
    if (!title || !u) continue;
    const dateText = pageText(tag(row, ['pubDate', 'published', 'updated']), 90), date = dateText ? Date.parse(dateText) : NaN;
    results.push({ title, url: u.href, summary: pageText(tag(row, ['description', 'summary', 'content:encoded']), 235),
      published: Number.isFinite(date) ? new Date(date).toISOString() : null });
  }
  return results;
}
export function rankPublicFeed(query, items) {
  const text = query.normalize('NFKC').toLowerCase();
  const terms = new Set((text.match(/[a-z][a-z0-9-]{1,24}/g) ?? []).filter(s => !['the', 'for', 'latest', 'news', 'today', 'and'].includes(s)));
  for (const word of text.replace(/最新|新聞|新闻|今天|消息|日报|动态|发布/g, ' ').match(/\p{Script=Han}{2,}/gu) ?? []) {
    for (let i = 0; i + 1 < word.length && terms.size < 24; i++) terms.add(word.slice(i, i + 2));
  }
  const seen = new Set(), ranked = [];
  for (const item of items) {
    if (seen.has(item.url)) continue;
    seen.add(item.url);
    const head = item.title.toLowerCase(), abstract = item.summary.toLowerCase();
    const score = [...terms].reduce((sum, term) => sum + (head.includes(term) ? 2 : abstract.includes(term) ? 1 : 0), 0);
    if (terms.size && !score) continue;
    ranked.push({ item, score, time: item.published ? Date.parse(item.published) : 0 });
  }
  return ranked.sort((a, b) => b.score - a.score || b.time - a.time).slice(0, 4).map(x => x.item);
}

function pinnedRequest(url, address, signal, form = null) {
  return new Promise((resolve, reject) => {
    const handle = https.request(url, {
      method: form === null ? 'GET' : 'POST', agent: false, rejectUnauthorized: true, servername: url.hostname, signal,
      lookup(host, options, callback) {
        if (host !== url.hostname) return callback(Error('public_web_target_denied'));
        return options?.all ? callback(null, [address]) : callback(null, address.address, address.family);
      },
      headers: { Accept: form === null ? 'text/html,application/rss+xml,application/atom+xml,application/xml,text/plain' : 'application/json',
        'Accept-Encoding': 'identity', 'User-Agent': 'LonghunNext-PublicReader/1.0',
        ...(form === null ? {} : { 'Content-Type': 'application/x-www-form-urlencoded', 'Content-Length': String(Buffer.byteLength(form)) }) }
    }, resolve);
    handle.on('error', reject);
    handle.end(form ?? undefined);
  });
}

export function createPublicReader({ parseUrl, isPublic, resolve = name => lookup(name, { all: true }), request = pinnedRequest, now = Date.now }) {
  const feedCache = new Map();
  async function verifiedPage(input, signal, { feedPrefix = false, form = null } = {}) {
    const first = parseUrl(input);
    if (!first) fail('public_web_target_denied');
    const search = form !== null;
    let now = first;
    for (let hop = 0; hop < 3; hop++) {
      signal.throwIfAborted();
      const addresses = await resolve(now.hostname);
      if (!Array.isArray(addresses) || addresses.length < 1 || addresses.length > 24 ||
          addresses.some(x => !isPublic(x?.address) || x.family !== isIP(x.address))) fail('public_web_target_denied');
      signal.throwIfAborted();
      const response = await request(now, addresses.find(a => a.family === 4) ?? addresses[0], signal, form);
      try {
        const code = response.statusCode, headers = response.headers ?? {};
        if (REDIRECTS.has(code)) {
          if (search) fail('public_web_redirect_denied'); // never forward a query to a redirected endpoint
          let target;
          try { if (typeof headers.location === 'string' && headers.location.length <= 1600) target = parseUrl(new URL(headers.location, now).href); } catch { /* denied below */ }
          if (!target || target.origin !== first.origin || target.href === now.href || hop === 2) fail('public_web_redirect_denied');
          now = target;
          continue;
        }
        if (code !== 200) fail('public_web_http_failed');
        if (typeof headers['content-type'] !== 'string' || !(search ? JSON_MIME : MIME).test(headers['content-type']) ||
            String(headers['content-encoding'] || 'identity').toLowerCase() !== 'identity') fail('public_web_format');
        const len = headers['content-length'];
        if (len !== undefined && (!/^\d+$/.test(String(len)) || Number(len) > CAP && !feedPrefix)) fail('public_web_size_limit');
        const parts = []; let size = 0;
        for await (const value of response) {
          signal.throwIfAborted();
          const block = Buffer.isBuffer(value) ? value : Buffer.from(value);
          if (size + block.length > CAP) {
            if (!feedPrefix) fail('public_web_size_limit');
            const rest = CAP - size;
            if (rest > 0) parts.push(block.subarray(0, rest));
            size = CAP;
            break;
          }
          size += block.length; parts.push(block);
          if (feedPrefix && size === CAP) break;
        }
        const charset = /(?:^|;)\s*charset\s*=\s*["']?([A-Za-z0-9_-]+)/i.exec(headers['content-type'])?.[1]?.toLowerCase() ?? 'utf-8';
        if (!(search ? ['utf-8', 'utf8', 'us-ascii'] : ['utf-8', 'utf8', 'us-ascii', 'gb18030', 'gb2312', 'gbk']).includes(charset)) fail('public_web_format');
        return { body: new TextDecoder(charset, { fatal: search }).decode(Buffer.concat(parts, size)), url: now.href };
      } finally { response.destroy?.(); }
    }
    fail('public_web_redirect_denied');
  }
  function bounded(signal, fn) {
    signal.throwIfAborted();
    const timer = AbortSignal.timeout(9000), active = AbortSignal.any([signal, timer]);
    let cancel;
    const limit = new Promise((_, reject) => { cancel = () => reject(Object.assign(Error('public_web_timeout'), { code: 'public_web_timeout' }));
      if (active.aborted) cancel(); else active.addEventListener('abort', cancel, { once: true }); });
    return Promise.race([limit, Promise.resolve().then(() => fn(active))]).finally(() => active.removeEventListener('abort', cancel));
  }
  return Object.freeze({
    async searchIndex(endpoint, query, signal) {
      const url = parseUrl(endpoint);
      if (!url || url.search || !url.pathname.endsWith('/search') || typeof query !== 'string' || !query.trim() || query.length > 128) {
        fail('public_web_target_denied');
      }
      // SearXNG's documented Search API. No per-chat auth, cookies, model or account input.
      const form = new URLSearchParams({ q: query.trim(), format: 'json' }).toString();
      const { body } = await bounded(signal, active => verifiedPage(url.href, active, { form }));
      let index;
      try { index = JSON.parse(body); } catch { fail('public_web_format'); }
      if (!Array.isArray(index?.results)) fail('public_web_format');
      return index.results.slice(0, 60).map(x => ({ url: x?.url, title: x?.title, summary: x?.content,
        published: typeof x?.publishedDate === 'string' && Number.isFinite(Date.parse(x.publishedDate)) ? new Date(x.publishedDate).toISOString() : null }));
    },
    async read(url, signal) {
      const picked = await bounded(signal, active => verifiedPage(url, active));
      const article = tag(picked.body, ['article', 'main', 'body']);
      const text = pageText(article || picked.body, 1450);
      if (text.length < 35) fail('public_web_empty');
      return { title: pageText(tag(picked.body, ['title']), 100), text, excerptOnly: true };
    },
    async searchFeeds(query, signal) {
      const pages = await Promise.allSettled(WEB_FEEDS.map(async url => {
        const cached = feedCache.get(url);
        if (cached && now() - cached.at < 120000) return cached.items;
        const page = await bounded(signal, active => verifiedPage(url, active, { feedPrefix: true }));
        const items = parseApprovedFeed(page.body, page.url, parseUrl);
        if (items.length) feedCache.set(url, { at: now(), items }); // public feeds only, never store the query or direct links
        return items;
      }));
      signal.throwIfAborted();
      const groups = pages.map(x => x.status === 'fulfilled' ? x.value : []);
      return { items: rankPublicFeed(query, groups.flat()), receivedFeeds: groups.filter(group => group.length > 0).length, checkedFeeds: WEB_FEEDS.length,
        sourceHealth: pages.map((x, i) => ({ host: new URL(WEB_FEEDS[i]).hostname, items: groups[i].length,
          status: x.status === 'fulfilled' ? (groups[i].length ? 'parsed' : 'no_feed_items') :
            (String(x.reason?.code).startsWith('public_web_') ? x.reason.code : 'network_failed') })) };
    }
  });
}

export function approvedLinks(question, parseUrl) {
  const urls = [];
  for (const match of question.matchAll(/https:\/\/[^\s<>"'，。！？、；：）]+/giu)) {
    const raw = match[0].replace(/[),.!?;:]+$/g, ''), u = parseUrl(raw);
    if (u && !urls.includes(u.href)) urls.push(u.href);
    if (urls.length >= 3) break;
  }
  return urls;
}
