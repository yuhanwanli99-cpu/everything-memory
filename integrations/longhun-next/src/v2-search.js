import { randomBytes } from 'node:crypto';
import { isIP } from 'node:net';
import { scrubMemory } from './memory-policy.js';
import { approvedLinks, pageText } from './v2-public-web.js';

const PUBLICATION = /^\d{4}-\d{2}-\d{2}(?:T[0-9:.+-]+Z?)?$/;
const outputId = /^web_[a-f0-9]{32}$/;
const secretKey = /(?:api[_-]?key|access[_-]?token|token|auth|authorization|sig|signature|credential|password|session(?:id)?|rkey|skey|secret|ticket)/i;
const issue = code => { throw Object.assign(new Error(code), { code }); };
const output = (status, rest = {}) => Object.freeze({ status, ...rest });

export function reasonableSearchQuery(query) {
  if (typeof query !== 'string' || !query.trim() || query.length > 128 || /[\x00-\x1f\x7f]/.test(query) || scrubMemory(query) !== query) return false;
  const normalized = query.normalize('NFKC').toLowerCase();
  if (normalized.length > 128 || /\d{8,}|\bu_[a-z0-9_-]+|[\\/@=%]|https?:|(?:^|\s)[-+](?=[a-z])/i.test(normalized) || scrubMemory(normalized) !== normalized) return false;
  return /[\p{L}\p{N}]/u.test(normalized);
}

export function onlyQuestionTerms(query, question) {
  if (typeof question !== 'string' || !reasonableSearchQuery(query)) return false;
  const norm = text => text.normalize('NFKC').toLowerCase();
  const normalized = norm(query);
  const selected = normalized.match(/[\p{L}\p{M}\p{N}._-]+/gu) ?? [];
  const source = norm(question), words = new Set(source.match(/[a-z0-9._-]+/g) ?? []);
  const neutral = new Set(['最新', '新闻', '官方', '公告', 'latest', 'news']);
  return selected.length >= 1 && selected.length <= 16 && selected.some(word => !neutral.has(word) && source.includes(word)) &&
    selected.every(word => neutral.has(word) || (/^[a-z0-9._-]+$/.test(word) ? words.has(word) : source.includes(word)));
}

export function publicWebIp(address) {
  const family = isIP(address);
  if (family === 4) {
    const [a, b, c] = address.split('.').map(Number);
    return a > 0 && a < 224 && ![10, 127].includes(a) &&
      !(a === 100 && b >= 64 && b <= 127) && !(a === 169 && b === 254) && !(a === 172 && b >= 16 && b <= 31) &&
      !(a === 192 && (b === 168 || b === 0 && [0, 2].includes(c) || b === 88 && c === 99)) &&
      !(a === 198 && (b === 18 || b === 19 || b === 51 && c === 100)) && !(a === 203 && b === 0 && c === 113);
  }
  if (family !== 6 || address.includes('%') || !/^[23][a-f0-9]{3}:/i.test(address)) return false;
  // Reject common documentation, relay/translation and special global-prefix assignments.
  const [first, second = ''] = address.toLowerCase().split(':');
  return first !== '2002' && first !== '3fff' && !(first === '2001' && (!second || ['0', '0000', '2', '0002', '10', '0010', '20', '0020', 'db8', '0db8'].includes(second)));
}

export function publicWebUrl(input) {
  if (typeof input !== 'string' || input.length > 1600 || /[\x00-\x20\x7f\\]/.test(input)) return null;
  try {
    const u = new URL(input), host = u.hostname.toLowerCase().replace(/\.$/, '');
    if (u.protocol !== 'https:' || u.username || u.password || u.port || u.hash || isIP(host) || host === 'api.deepseek.com' ||
        !/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,61}$/.test(host) ||
        /\.(?:localhost|local|test|invalid|example|internal|onion|lan|home|arpa)$/.test(host) ||
        [...u.searchParams.keys()].some(k => secretKey.test(k)) || scrubMemory(decodeURIComponent(u.href)) !== decodeURIComponent(u.href)) return null;
    u.hostname = host;
    return u;
  } catch { return null; }
}

export function normalizeSearchIndex(value) {
  if (typeof value !== 'string' || value.length > 240) issue('SEARCH_INDEX_INVALID');
  if (!value.trim()) return '';
  const url = publicWebUrl(value.trim());
  if (!url || /[?#]/.test(value) || url.hostname === 'deepseek.com' || url.hostname.endsWith('.deepseek.com')) issue('SEARCH_INDEX_INVALID');
  const prefix = url.pathname.replace(/\/+$/, '');
  const parts = prefix ? prefix.slice(1).split('/') : [];
  if (parts.length > 8 || parts.some(part => !/^[A-Za-z0-9_-]{1,60}$/.test(part))) issue('SEARCH_INDEX_INVALID');
  url.pathname = prefix.endsWith('/search') ? prefix : prefix + '/search';
  return url.href;
}

export function createWorkbenchSearch({ question, canRun, planQuery, publicReader, indexEndpoint = '' }) {
  const results = new Map();
  const links = approvedLinks(question, publicWebUrl);
  let searched = false, fetched = false, openedLink = false;
  const permit = signal => { signal.throwIfAborted(); if (canRun() !== true) issue('search_not_ready'); };
  function indexRows(rows, source) {
    const found = [], seen = new Set();
    for (const row of rows) {
      if (found.length >= 4) break;
      const url = publicWebUrl(row?.url), title = pageText(row?.title, 105);
      if (!url || !title || seen.has(url.href)) continue;
      const id = 'web_' + randomBytes(16).toString('hex');
      const date = row.published;
      const reportedDate = typeof date === 'string' && date.length <= 40 &&
        PUBLICATION.test(date) && Number.isFinite(Date.parse(date)) ? date : null;
      const item = { id, title, summary: pageText(row.summary, 230), reportedDate, source };
      if (JSON.stringify([...found, item]).length > 1960) continue;
      seen.add(url.href); results.set(id, url.href); found.push(item);
    }
    return found;
  }
  const bodyResult = (found, meta) => output(found.length ? 'found' : 'empty', { untrustedSource: true,
    dateNote: '日期来自发布者或搜索服务，不一定是事件日期。', ...meta, results: found });
  async function direct(url, signal) {
    if (!publicReader) return output('failed', { reason: 'public_web_unavailable' });
    try { permit(signal); const page = await publicReader.read(url, signal); permit(signal);
      return output('read', { ...page, source: 'public_https', untrustedSource: true });
    } catch (error) {
      signal.throwIfAborted();
      return output('failed', { reason: ['public_web_target_denied', 'public_web_redirect_denied', 'public_web_http_failed',
        'public_web_format', 'public_web_size_limit', 'public_web_timeout', 'public_web_empty'].includes(error?.code) ? error.code : 'public_web_unavailable' });
    }
  }
  return Object.freeze({
    canFetch() { return results.size > 0 && !fetched; },
    hasResult(id) { return !fetched && typeof id === 'string' && outputId.test(id) && results.has(id); },
    linkCount: links.length,
    async openLink(index, signal) {
      if (openedLink || !Number.isSafeInteger(index) || index < 1 || index > links.length) return output('failed', { reason: 'public_web_target_denied' });
      openedLink = true;
      return direct(links[index - 1], signal);
    },
    async search(query, signal) {
      if (searched) return output('failed', { reason: 'search_query_denied' });
      searched = true;
      let approvedQuery = query, planned = false;
      if (!onlyQuestionTerms(query, question)) {
        if (!planQuery) return output('failed', { reason: 'search_query_denied' });
        try { permit(signal); approvedQuery = await planQuery(signal); permit(signal); planned = true; }
        catch (error) {
          signal.throwIfAborted();
          return output('failed', { reason: error?.code === 'V2_DRAFT_BUDGET' ? 'search_planner_budget' : 'search_planner_unavailable' });
        }
      }
      if (!reasonableSearchQuery(approvedQuery)) return output('failed', { reason: 'search_query_denied' });
      let reason = 'search_index_not_configured';
      if (indexEndpoint && publicReader) {
        try {
          permit(signal);
          const rows = await publicReader.searchIndex(normalizeSearchIndex(indexEndpoint), approvedQuery, signal);
          permit(signal);
          const items = indexRows(rows, 'searxng');
          if (items.length) return bodyResult(items, { source: 'searxng', planned });
          reason = 'search_index_no_results';
        } catch (error) {
          signal.throwIfAborted();
          reason = ['public_web_target_denied', 'public_web_redirect_denied', 'public_web_http_failed', 'public_web_format',
            'public_web_size_limit', 'public_web_timeout'].includes(error?.code) ? error.code : 'search_index_unavailable';
        }
      }
      if (!publicReader) return output('failed', { reason });
      try {
        permit(signal);
        const feeds = await publicReader.searchFeeds(approvedQuery, signal);
        permit(signal);
        const items = indexRows(feeds.items, 'public_rss');
        return bodyResult(items, { source: 'public_rss', planned, fallbackReason: reason,
          coverage: '仅固定新闻 RSS，非全网搜索', checkedFeeds: feeds.checkedFeeds, receivedFeeds: feeds.receivedFeeds });
      } catch { signal.throwIfAborted(); return output('failed', { reason: 'public_web_unavailable', fallbackReason: reason }); }
    },
    async fetch(id, signal) {
      if (fetched || typeof id !== 'string' || !outputId.test(id) || !results.has(id)) return output('failed', { reason: 'search_target_denied' });
      fetched = true;
      return direct(results.get(id), signal);
    }
  });
}
