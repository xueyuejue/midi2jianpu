#!/usr/bin/env node
/**
 * 网页「复制简谱文本」按钮的反馈守护（v1.193.0）。
 *
 * 旧实现把「当前按钮文字」当成要恢复的旧标签，1.5 秒内连点两次时第二次
 * 读到的已经是「已复制」，它的定时器把按钮永久改不回原名；第一次的定时器
 * 还会提前抹掉第二次的提示。`document.execCommand('copy')` 返回 false 时
 * 也不看结果，没写进剪贴板却照样显示「已复制」——用户以为抄走了，粘出来
 * 还是上一份内容。
 *
 * 这里不依赖浏览器或 jsdom：从 docs/index.html 抽出 copyToClipboard 的源码，
 * 用假的 navigator / document / 定时器跑真实函数，逐条断言按钮文字与错误
 * 提示。纯 Node，无第三方依赖。
 *
 * 用法：node tests/check_html_copy.mjs
 * 退出码非 0 即失败，可直接用于 CI。
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const PAGE = path.join(ROOT, 'docs', 'index.html');
const ORIGINAL = '复制简谱文本';

const failures = [];
function check(cond, msg, extra) {
  if (cond) console.log(`  [PASS] ${msg}`);
  else {
    console.log(`  [FAIL] ${msg}`);
    if (extra) console.log(`         ${String(extra).slice(0, 300)}`);
    failures.push(msg);
  }
}

/** 从 openIdx 处的 `{` 起做花括号配对，跳过字符串与注释。 */
function matchBrace(src, openIdx) {
  let depth = 0, quote = null, esc = false, lineComment = false, blockComment = false;
  for (let i = openIdx; i < src.length; i++) {
    const c = src[i], n = src[i + 1];
    if (lineComment) { if (c === '\n') lineComment = false; continue; }
    if (blockComment) { if (c === '*' && n === '/') { blockComment = false; i++; } continue; }
    if (quote) {
      if (esc) esc = false;
      else if (c === '\\') esc = true;
      else if (c === quote) quote = null;
      continue;
    }
    if (c === '/' && n === '/') { lineComment = true; i++; continue; }
    if (c === '/' && n === '*') { blockComment = true; i++; continue; }
    if (c === '"' || c === "'" || c === '`') { quote = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') {
      depth--;
      if (depth === 0) return i + 1;
    }
  }
  return -1;
}

/** 抽出 copyTimer 声明 + copyToClipboard 函数，供 new Function 执行。 */
function extractCopySource(page) {
  const fnAt = page.indexOf('function copyToClipboard');
  if (fnAt < 0) return null;
  const varAt = page.lastIndexOf('var copyTimer', fnAt);
  const start = varAt >= 0 ? varAt : fnAt;
  const brace = page.indexOf('{', fnAt);
  if (brace < 0) return null;
  const end = matchBrace(page, brace);
  return end > 0 ? page.slice(start, end) : null;
}

function makeHarness({ clipboard = 'none', execResult = true } = {}) {
  const timers = [];
  let now = 0, seq = 1;
  const fakeSetTimeout = (fn, ms) => {
    const id = seq++;
    timers.push({ id, at: now + ms, fn });
    return id;
  };
  const fakeClearTimeout = (id) => {
    const i = timers.findIndex((t) => t.id === id);
    if (i >= 0) timers.splice(i, 1);
  };
  const advance = (ms) => {
    now += ms;
    for (;;) {
      const due = timers.filter((t) => t.at <= now).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      timers.splice(timers.indexOf(due), 1);
      due.fn();
    }
  };
  const errors = [];
  const document = {
    createElement: () => ({ style: {}, value: '', select() {} }),
    body: { appendChild() {}, removeChild() {} },
    execCommand: () => {
      if (execResult === 'throw') throw new Error('denied');
      return execResult;
    },
  };
  let navigator = {};
  if (clipboard === 'resolve') navigator = { clipboard: { writeText: () => Promise.resolve() } };
  if (clipboard === 'reject') navigator = { clipboard: { writeText: () => Promise.reject(new Error('denied')) } };
  const showErr = (m) => errors.push(m);
  const src = extractCopySource(readFileSync(PAGE, 'utf8'));
  if (!src) throw new Error('docs/index.html 里找不到 copyToClipboard');
  const factory = new Function(
    'navigator', 'document', 'showErr', 'setTimeout', 'clearTimeout',
    `${src}\nreturn copyToClipboard;`);
  const fn = factory(navigator, document, showErr, fakeSetTimeout, fakeClearTimeout);
  const btn = { textContent: ORIGINAL, dataset: {} };
  return { fn, btn, errors, advance };
}

const flush = async () => { await Promise.resolve(); await Promise.resolve(); };

async function main() {
  console.log('网页复制按钮反馈：');

  // 1. execCommand 成功：立即显示「已复制」，1.5 秒后恢复原名。
  {
    const h = makeHarness({ execResult: true });
    h.fn('abc', h.btn);
    check(h.btn.textContent === '已复制', '复制成功后按钮显示「已复制」', h.btn.textContent);
    h.advance(1500);
    check(h.btn.textContent === ORIGINAL, '1.5 秒后恢复原按钮名', h.btn.textContent);
  }

  // 2. execCommand 返回 false：绝不谎报成功。
  {
    const h = makeHarness({ execResult: false });
    h.fn('abc', h.btn);
    check(h.btn.textContent === ORIGINAL && h.errors.length === 1,
      'execCommand 返回 false 时不显示「已复制」并报错',
      `${h.btn.textContent} / ${h.errors.join('|')}`);
  }

  // 3. execCommand 抛异常：同样不能谎报。
  {
    const h = makeHarness({ execResult: 'throw' });
    h.fn('abc', h.btn);
    check(h.btn.textContent === ORIGINAL && h.errors.length === 1,
      'execCommand 抛异常时只说复制失败，不改按钮文字',
      `${h.btn.textContent} / ${h.errors.join('|')}`);
  }

  // 4. 1.5 秒内连点两次：最终必须回到原名（旧版永久卡在「已复制」）。
  {
    const h = makeHarness({ execResult: true });
    h.fn('abc', h.btn);
    h.advance(500);
    h.fn('abc', h.btn);
    h.advance(1000);   // 第一次点击的定时器到点，第二次还剩 500ms
    check(h.btn.textContent === '已复制',
      '连点后第二次的「已复制」不被第一次的定时器提前抹掉', h.btn.textContent);
    h.advance(500);
    check(h.btn.textContent === ORIGINAL,
      '连点两次后最终恢复原名（旧版永久卡在「已复制」）', h.btn.textContent);
  }

  // 5. 连点三次：仍只保留最后一个定时器。
  {
    const h = makeHarness({ execResult: true });
    h.fn('abc', h.btn); h.advance(400);
    h.fn('abc', h.btn); h.advance(400);
    h.fn('abc', h.btn);
    h.advance(1000);
    check(h.btn.textContent === '已复制', '连点三次期间按钮保持「已复制」', h.btn.textContent);
    h.advance(500);
    check(h.btn.textContent === ORIGINAL, '连点三次后也能恢复原名', h.btn.textContent);
  }

  // 6. navigator.clipboard 成功路径。
  {
    const h = makeHarness({ clipboard: 'resolve' });
    h.fn('abc', h.btn);
    await flush();
    check(h.btn.textContent === '已复制', 'Clipboard API 成功时显示「已复制」', h.btn.textContent);
    h.advance(1500);
    check(h.btn.textContent === ORIGINAL, 'Clipboard API 路径同样会恢复原名', h.btn.textContent);
  }

  // 7. Clipboard API 被拒：退回 execCommand，按返回真假说话。
  {
    const h = makeHarness({ clipboard: 'reject', execResult: false });
    h.fn('abc', h.btn);
    await flush();
    check(h.btn.textContent === ORIGINAL && h.errors.length === 1,
      'Clipboard API 被拒且兜底失败时不谎报成功',
      `${h.btn.textContent} / ${h.errors.join('|')}`);
  }

  console.log('');
  if (failures.length) {
    console.log(`X ${failures.length} 项失败`);
    process.exit(1);
  }
  console.log('网页复制反馈全部通过');
}

main().catch((e) => {
  console.error(e.stack || e.message);
  process.exit(1);
});
