// Live, fixed public RSS smoke test. No QQ, credentials, chat API or account data.
import { createPublicReader } from '../src/v2-public-web.js';
import { publicWebIp, publicWebUrl } from '../src/v2-search.js';

const reader = createPublicReader({ parseUrl: publicWebUrl, isPublic: publicWebIp });
const signal = AbortSignal.timeout(30000);
const result = await reader.searchFeeds('新闻', signal);
const report = { checkedFeeds: result.checkedFeeds, acceptedFeeds: result.receivedFeeds, matched: result.items.length,
  sourceHealth: result.sourceHealth, followup: null };
if (result.items.length) {
  // At most one public webpage; prefer the TechCrunch source known from the approved corpus.
  const item = result.items.find(x => new URL(x.url).hostname === 'techcrunch.com') ?? result.items[0];
  try {
    const page = await reader.read(item.url, signal);
    report.followup = { host: new URL(item.url).hostname, status: 'read', titleChars: page.title.length, excerptChars: page.text.length };
  } catch (error) {
    report.followup = { status: String(error?.code).startsWith('public_web_') ? error.code : 'public_web_network_error' };
  }
}
console.log(JSON.stringify(report, null, 2));
if (!result.receivedFeeds || report.followup?.status !== 'read') process.exitCode = 1;
