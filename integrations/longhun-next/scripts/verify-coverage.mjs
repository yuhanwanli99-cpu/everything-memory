// Check the coverage ledger, not runtime reachability or the authenticity of listed evidence.
import { readFileSync, statSync, realpathSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

export const EXPECTED_TOTAL = 41;
export const STATES = Object.freeze(['受控', '本地替代', '未接', '不引入', '新版实机通过']);

const toolToken = /`((?:qq|web|snowluma)_[a-z0-9_]+)`/g;
const toolCell = /^`((?:qq|web|snowluma)_[a-z0-9_]+)`$/;
const allowedEvidence = /^[\p{L}\p{N}_%+./\-]+(?:#[\p{L}\p{N}_.%+\-]+)?$/u;

function cells(line) {
  const m = /^\s*\|(.+)\|\s*$/.exec(line);
  return m ? m[1].split(/(?<!\\)\|/u).map(s => s.trim()) : null;
}

function tableAfter(text, header) {
  const lines = text.split(/\r?\n/);
  const matches = lines.map(cells);
  const at = matches.findIndex(row => row && header.every((name, i) => row[i] === name) && row.length === header.length);
  if (at === -1 || !matches[at + 1]?.every(value => /^:?-+:?$/.test(value)) || matches[at + 1].length !== header.length) {
    throw Error(`找不到可核对的表：${header[0]}`);
  }
  const rows = [];
  for (let i = at + 2; i < matches.length && matches[i]; i++) rows.push({ line: i + 1, columns: matches[i] });
  return rows;
}

export function verifyCoverage(baseline, status, { evidenceExists = () => false } = {}) {
  const errors = [];
  const identifiers = [];
  for (const { line, columns } of tableAfter(baseline, ['类别', '固定基线项目'])) {
    if (columns.length !== 2) errors.push(`基线第 ${line} 行：列数错误`);
    const ids = [...(columns[1] ?? '').matchAll(toolToken)].map(m => m[1]);
    const declared = /[（(](\d+)[）)]\s*$/u.exec(columns[0] ?? '');
    if (!declared || Number(declared[1]) !== ids.length) errors.push(`基线第 ${line} 行：类别数量与条目数量不一致`);
    identifiers.push(...ids);
  }
  const expected = new Set(identifiers);
  if (expected.size !== EXPECTED_TOTAL || identifiers.length !== EXPECTED_TOTAL) errors.push('固定基线必须包含 41 个互不重复的功能');

  const counts = Object.fromEntries(STATES.map(state => [state, 0]));
  const items = [];
  const seen = new Set();
  for (const { line, columns } of tableAfter(status, ['QQBridge 项', '当前状态', 'Next 实际链路或缺口', '验收凭据'])) {
    const [name, state, implementation, acceptance] = columns;
    const id = toolCell.exec(name ?? '')?.[1];
    if (columns.length !== 4 || !id || !implementation || !acceptance) {
      errors.push(`对照第 ${line} 行：必须填写工具、状态、作用及验收四列`);
      continue;
    }
    if (!expected.has(id)) errors.push(`对照第 ${line} 行：不是固定基线项 ${id}`);
    if (seen.has(id)) errors.push(`对照第 ${line} 行：重复 ${id}`);
    seen.add(id);
    if (!STATES.includes(state)) errors.push(`对照第 ${line} 行：无效状态 ${state || '空'}`);
    else counts[state]++;

    if (state === '新版实机通过') {
      const reports = [...acceptance.matchAll(/\[[^\]]+\]\(([^)\s]+)\)/g)]
        .map(match => match[1]).filter(ref => allowedEvidence.test(ref) && !ref.startsWith('/') && !ref.startsWith('#'));
      if (!reports.some(evidenceExists)) errors.push(`对照第 ${line} 行：${id} 缺少工作区中可读取的实机报告链接`);
    }
    items.push({ id, state });
  }
  for (const id of expected) if (!seen.has(id)) errors.push(`缺少功能行 ${id}`);
  return {
    valid: errors.length === 0, total: expected.size, listed: items.length, counts, items,
    verifiedNewRuntime: counts['新版实机通过'], errors
  };
}

export function inspectCoverageFromWorkspace() {
  const root = realpathSync(fileURLToPath(new URL('..', import.meta.url)));
  const docs = path.join(root, 'docs');
  function evidenceExists(reference) {
    try {
      const target = path.resolve(docs, decodeURIComponent(reference.split('#', 1)[0]));
      const actual = realpathSync(target);
      const relative = path.relative(root, actual);
      if (!relative || path.isAbsolute(relative) || relative === '..' || relative.startsWith('..' + path.sep)) return false;
      return statSync(actual).isFile();
    } catch { return false; }
  }
  return verifyCoverage(
    readFileSync(path.join(docs, 'coverage-baseline.md'), 'utf8'),
    readFileSync(path.join(docs, 'feature-status.md'), 'utf8'), { evidenceExists }
  );
}

function runCli(argv) {
  if (argv.length > 1 || (argv.length === 1 && argv[0] !== '--json')) {
    console.error('用法：node scripts/verify-coverage.mjs [--json]');
    return 2;
  }
  try {
    const result = inspectCoverageFromWorkspace();
    if (argv.length) console.log(JSON.stringify(result, null, 2));
    else if (!result.valid) for (const reason of result.errors) console.error(reason);
    else {
      console.log(`账本校验：${result.listed}/${result.total} 项逐条列出。`);
      console.log(`状态：${STATES.map(s => `${s} ${result.counts[s]}`).join('、')}。`);
      console.log(`相对原始分母，新版实机通过证据已登记 ${result.verifiedNewRuntime}/${result.total}；此命令没有执行通讯能力。`);
    }
    return result.valid ? 0 : 1;
  } catch (reason) {
    console.error(`无法核对账本：${reason.message}`);
    return 1;
  }
}

if (process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url) {
  process.exitCode = runCli(process.argv.slice(2));
}
