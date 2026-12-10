#!/usr/bin/env node
/**
 * 跨工具链产物一致性守卫（v1.255.0）：网页端（WASM）与 CLI 必须渲染出**同一张谱**。
 *
 * 为什么需要它：仓库里已有 130 份素材 × 三端（文本谱 / HTML / MusicXML）的
 * 结构判据，但它们全部只跑**同一条**工具链——CLI 侧的 check_three_way.py
 * 拿 CLI 的文本谱跟 CLI 的 HTML 比；WASM 侧的 tests/wasm_smoke.mjs 是 142 组
 * 手写断言，只覆盖它自己点名的那几十份素材，而且从来不调用 CLI（它连
 * child_process 都没 import）。于是「同一份 MIDI，网页算出来的谱和命令行
 * 算出来的谱是不是同一张」这件事，此前没有任何一处判据。
 *
 * 这不是假想的风险：两端由两套完全不同的工具链编译（emcc/wasm32 vs
 * MSVC/x64 或 libstdc++），浮点格式化、容器稳定性、`std::string` 的
 * NUL 处理、`#ifdef` 分支都可能各自分化；网页用户看到一份、命令行用户
 * 导出另一份，两边的守卫仍会各自全绿。
 *
 * 实测到的三处**已知差异**（各有成因，逐条归一，不许拿「归一」当挡箭牌吞掉
 * 真正的渲染分叉）：
 *
 *   ① 文本谱前言。CLI 在谱体前面印 3 行——空行、「共提取 N 个音符
 *      (division=…, 拍号=…) (调号来源)」、空行（src/main.cpp 的 `header`
 *      拼法）。网页端 `midi2jianpu_parse` 只返回谱体。归一时**要求**这 3 行
 *      正好是这个形状：形状对不上就记「未核」并点名，不许静默剥掉几行
 *      蒙混过去（#54：跳过与补写必须成对且键一致）。
 *   ② 落盘行尾。CLI 用 `std::ofstream` 文本模式写文件（src/main.cpp 那条
 *      「刻意不开 binary」的注释是有意的既有口径），于是 Windows 上产物是
 *      CRLF、Linux 上仍是 LF；WASM 的返回值恒为 LF。归一做法是「有 CRLF 就
 *      折成 LF」，并且**两边都断言折完没有残留 CR**——若哪天有人在谱体里
 *      塞进一个 CR，这里会报出来而不是被折掉。
 *   ③ 标题。CLI 拿输入文件基名当标题，WASM 侧不设就是「简谱」。这里给
 *      WASM 设同名再比，于是这一项不再是差异，而是**前提**（设不进去就报错）。
 *
 * 判据：三份产物逐字节相等。核过份数 / 产物数 / 未核份数 / 残差处数分开报。
 *
 * 用法：
 *     node tests/check_wasm_parity.mjs                # 全量 130 份 × 3 种产物
 *     node tests/check_wasm_parity.mjs --self-test    # 纯逻辑自测，不需要产物
 *     node tests/check_wasm_parity.mjs --exe <path>   # 指定 CLI
 * 退出码非 0 即失败，可直接用于 CI。
 */
import { createRequire } from 'node:module';
import { readFileSync, readdirSync, existsSync, mkdirSync, rmSync } from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const FIX = path.join(ROOT, 'tests', 'fixtures');
const WASM_JS = path.join(ROOT, 'docs', 'wasm', 'midi2jianpu.js');

// 素材下限：顶层 .mid 现在是 130 份。低于这个数说明清单塌了（子目录素材、
// 漏提交、glob 打到别处），此时「0 处残差」不能读作通过（#28）。
const MIN_PIECES = 130;
const PRODUCTS = ['文本谱', 'HTML', 'MusicXML'];

const failures = [];
function check(cond, msg, extra) {
  if (cond) console.log(`  [PASS] ${msg}`);
  else {
    console.log(`  [FAIL] ${msg}`);
    if (extra) console.log(`         ${String(extra).slice(0, 300)}`);
    failures.push(msg);
  }
}

/** CLI 可执行文件：Windows 是 .exe，Linux/CI 是无后缀（v1.252.1 的教训）。 */
function defaultExe() {
  const win = path.join(ROOT, 'build', 'midi2jianpu.exe');
  if (existsSync(win)) return win;
  const posix = path.join(ROOT, 'build', 'midi2jianpu');
  return posix;
}

/** 把字节里的 CRLF 折成 LF；返回 { text, crlf, loneCr }。 */
function toLf(buf) {
  const s = buf.toString('utf8');
  const crlf = (s.match(/\r\n/g) || []).length;
  const lf = (s.match(/(?<!\r)\n/g) || []).length;
  const loneCr = (s.match(/\r(?!\n)/g) || []).length;
  return { text: s.replace(/\r\n/g, '\n'), crlf, lf, loneCr };
}

// CLI 文本谱的前言 3 行（src/main.cpp: `header` = "\n共提取 …\n\n"）。
// 拍号摘要本身会带括号：变拍号的素材印的是「4/4 → 6/8(第3小节)」，
// 所以这里不能用 `[^)]*`（v1.255.0 实测 8 份变拍号素材就是这么被误判的），
// 改成「两端锚定 + 中间贪婪」：尾巴必须是 `) (调号来源)`。
const PREAMBLE = /^共提取 (\d+) 个音符 \(division=(\d+), 拍号=(.+)\) \((.+)\)$/;

/**
 * 剥掉 CLI 文本谱前言。返回 { body, stats } 或 { error }。
 * 形状不对就报错，不许「剥几行算几行」——那会把真正的谱体差异折进归一里。
 */
function stripPreamble(lines) {
  if (lines.length < 4) return { error: `文本谱只有 ${lines.length} 行，连前言都放不下` };
  if (lines[0] !== '') return { error: `第 1 行应为空行，实际 ${JSON.stringify(lines[0].slice(0, 40))}` };
  const m = PREAMBLE.exec(lines[1]);
  if (!m) return { error: `第 2 行不是「共提取 …」前言：${JSON.stringify(lines[1].slice(0, 60))}` };
  if (lines[2] !== '') return { error: `第 3 行应为空行，实际 ${JSON.stringify(lines[2].slice(0, 40))}` };
  return {
    body: lines.slice(3).join('\n'),
    stats: { notes: Number(m[1]), division: Number(m[2]), meter: m[3], keySource: m[4] },
  };
}

/** 首个差异字节偏移与两侧片段；相等返回 null。 */
function firstDiff(a, b) {
  if (a === b) return null;
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) if (a[i] !== b[i]) return { at: i, a: a.slice(i, i + 60), b: b.slice(i, i + 60) };
  return { at: n, a: a.slice(n, n + 60), b: b.slice(n, n + 60), lenA: a.length, lenB: b.length };
}

function selfTest() {
  let n = 0;
  const bad = [];
  const ck = (cond, msg) => { n++; if (!cond) bad.push(msg); };

  // toLf：三种行尾形态各验一次，并且「残留 CR」要能数出来
  let r = toLf(Buffer.from('a\r\nb\r\nc', 'utf8'));
  ck(r.text === 'a\nb\nc' && r.crlf === 2 && r.loneCr === 0, 'toLf: CRLF 折成 LF 且计数正确');
  r = toLf(Buffer.from('a\nb\nc', 'utf8'));
  ck(r.text === 'a\nb\nc' && r.crlf === 0 && r.lf === 2, 'toLf: 纯 LF 原样不动');
  r = toLf(Buffer.from('a\rb', 'utf8'));
  ck(r.loneCr === 1 && r.crlf === 0, 'toLf: 裸 CR 单独计数（不折掉）');
  r = toLf(Buffer.from('a\r\r\nb', 'utf8'));
  ck(r.crlf === 1 && r.loneCr === 1 && r.text === 'a\r\nb', 'toLf: CR CRLF 混排只折后者');

  // stripPreamble：正例 + 三种错形状
  let p = stripPreamble(['', '共提取 32 个音符 (division=480, 拍号=4/4) (MIDI调号)', '', '1=C 大调', '----']);
  ck(!p.error && p.body === '1=C 大调\n----', 'stripPreamble: 正例剥 3 行');
  ck(p.stats && p.stats.notes === 32 && p.stats.division === 480 && p.stats.meter === '4/4',
     'stripPreamble: 顺便解出音符数 / division / 拍号');
  ck(stripPreamble(['', '拍号=4/4', '', 'x']).error !== undefined, 'stripPreamble: 第 2 行形状不对要报错');
  ck(stripPreamble(['', '共提取 1 个音符 (division=480, 拍号=4/4) (x)', 'y', 'z']).error !== undefined,
     'stripPreamble: 第 3 行不是空行要报错');
  ck(stripPreamble(['', 'a', '']).error !== undefined, 'stripPreamble: 行数不够要报错');

  // firstDiff：相等 / 首字节不同 / 前缀相同后长度不同
  ck(firstDiff('abc', 'abc') === null, 'firstDiff: 相等返回 null');
  let d = firstDiff('abc', 'xbc');
  ck(d && d.at === 0, 'firstDiff: 首字节不同定位 0');
  d = firstDiff('ab', 'abcd');
  ck(d && d.at === 2 && d.lenA === 2 && d.lenB === 4, 'firstDiff: 前缀相同报长度与偏移');
  d = firstDiff('abcd', 'ab');
  ck(d && d.at === 2, 'firstDiff: 反向长度差也定位到 2');

  console.log('');
  console.log(`跨端产物守卫自测：共 ${n} 项`);
  if (bad.length) {
    for (const b of bad) console.log(`  [FAIL] ${b}`);
    console.log(`跨端产物守卫自测：${n} 项，${bad.length} 项失败`);
    return 1;
  }
  return 0;
}

function main() {
  const argv = process.argv.slice(2);
  if (argv.includes('--self-test')) return selfTest();

  const exe = argv.includes('--exe') ? argv[argv.indexOf('--exe') + 1] : defaultExe();
  if (!existsSync(exe)) {
    console.log('找不到 CLI：', exe);
    return 2;
  }
  if (!existsSync(WASM_JS)) {
    console.log('找不到 WASM 产物：', WASM_JS);
    return 2;
  }

  const pieces = readdirSync(FIX).filter((f) => f.toLowerCase().endsWith('.mid')).sort();
  const require = createRequire(import.meta.url);
  let factory = null;
  try {
    factory = require(WASM_JS);
  } catch (e) {
    console.log('  [FAIL] JS 胶水层无法加载: ' + e.message);
    return 1;
  }

  return factory({ locateFile: (f) => path.join(path.dirname(WASM_JS), f) }).then((mod) => {
    // ---- 网页端调用路径（与 docs/index.html 的 callWasm 同款）----
    let midi = null;
    function setMidi(b) { midi = b; }
    function setTitle(t) {
      if (typeof mod._midi2jianpu_set_title !== 'function') return false;
      const n = mod.lengthBytesUTF8(t) + 1;
      const p = mod._malloc(n);
      mod.stringToUTF8(t, p, n);
      mod._midi2jianpu_set_title(p);
      mod._free(p);
      return true;
    }
    function call(fnName, keyPitch, isMajor) {
      const fn = mod['_' + fnName];
      if (typeof fn !== 'function') return null;
      const ptr = mod._malloc(midi.length);
      mod.HEAPU8.set(midi, ptr);
      fn(ptr, midi.length, keyPitch, isMajor);
      const len = mod._midi2jianpu_result_len();
      const buf = mod._malloc(len + 1);
      mod._midi2jianpu_copy_result(buf, len + 1);
      const out = mod.UTF8ToString(buf);
      mod._free(ptr);
      mod._free(buf);
      return out;
    }

    const tmp = path.join(os.tmpdir(), 'm2j_parity_' + process.pid);
    mkdirSync(tmp, { recursive: true });

    let compared = 0;            // 逐字节比过的产物份数
    let unverified = 0;          // 没法比的素材（原因点名）
    const residuals = [];        // 真有差异的（网页端与 CLI 对不上）
    const skipped = [];          // 没能比的（原因逐份点名，不算通过）
    const crlfPieces = [];       // 落盘行尾形态抽样（用于通过行如实报）
    for (const name of pieces) {
      const abs = path.join(FIX, name);
      const stem = name.replace(/\.mid$/i, '');
      const oTxt = path.join(tmp, stem + '.txt');
      const oHtml = path.join(tmp, stem + '.html');
      const oXml = path.join(tmp, stem + '.xml');
      const r = spawnSync(exe, [abs, '--output', oTxt, '--html', oHtml, '--musicxml', oXml],
                          { cwd: tmp, encoding: 'utf8' });
      if (r.status !== 0) {
        unverified++;
        skipped.push({ name, why: `CLI 退出码 ${r.status}：${(r.stderr || '').trim().split('\n').slice(-1)[0] || '无输出'}` });
        continue;
      }
      const missing = [oTxt, oHtml, oXml].filter((p) => !existsSync(p));
      if (missing.length) {
        unverified++;
        skipped.push({ name, why: 'CLI 没生成 ' + missing.map((p) => path.basename(p)).join(' / ') });
        continue;
      }

      setMidi(readFileSync(abs));
      if (!setTitle(stem)) {
        unverified++;
        skipped.push({ name, why: 'WASM 缺 _midi2jianpu_set_title，标题无法对齐' });
        continue;
      }

      const wasmProducts = {
        '文本谱': call('midi2jianpu_parse', -1, 1),
        'HTML': call('midi2jianpu_html', -1, 1),
        'MusicXML': call('midi2jianpu_musicxml', -1, 1),
      };
      const cliFiles = { '文本谱': oTxt, 'HTML': oHtml, 'MusicXML': oXml };

      let bad = false;
      for (const kind of PRODUCTS) {
        const w = wasmProducts[kind];
        if (typeof w !== 'string' || w === '') {
          unverified++;
          skipped.push({ name, why: `网页端 ${kind} 返回空` });
          bad = true;
          break;
        }
        // 网页端必须是纯 LF：返回值是内存字符串，不该被平台行尾污染
        const wl = toLf(Buffer.from(w, 'utf8'));
        if (wl.loneCr > 0 || wl.crlf > 0) {
          unverified++;
          skipped.push({ name, why: `网页端 ${kind} 含 CR（CRLF ${wl.crlf} / 裸 CR ${wl.loneCr}）` });
          bad = true;
          break;
        }
        const cl = toLf(readFileSync(cliFiles[kind]));
        if (cl.loneCr > 0) {
          unverified++;
          skipped.push({ name, why: `CLI ${kind} 含裸 CR ${cl.loneCr} 处（不是 CRLF 折行）` });
          bad = true;
          break;
        }
        if (kind === '文本谱') crlfPieces.push(cl.crlf > 0 ? 'CRLF' : 'LF');

        let want = cl.text;
        if (kind === '文本谱') {
          const st = stripPreamble(cl.text.split('\n'));
          if (st.error) {
            unverified++;
            skipped.push({ name, why: '文本谱前言形状不符：' + st.error });
            bad = true;
            break;
          }
          want = st.body;
        }
        const d = firstDiff(wl.text, want);
        if (d) {
          residuals.push({ name, kind, at: d.at, wasm: d.a, cli: d.b,
                           lenA: d.lenA, lenB: d.lenB });
          bad = true;
          break;
        }
        compared++;
      }
      if (bad) continue;
    }
    rmSync(tmp, { recursive: true, force: true });

    // ---- 判据：先报事实，再报结论 ----
    // 两张表分开：residuals 是「两端对不上」（真差异），skipped 是「这次没法比」
    // （成因逐份点名）。合成一个数字会让同一句里出现两个口径不同的 8（#9）。
    console.log(`跨端产物逐字节比对：素材 ${pieces.length} 份，产物 ${compared} 份逐字节相同，` +
                `未核 ${skipped.length} 份，残差 ${residuals.length} 处`);
    for (const r of residuals.slice(0, 12)) {
      console.log(`  ${r.name} ${r.kind} 第 ${r.at} 字节起不同` +
                  `（网页 ${JSON.stringify(r.wasm)} / CLI ${JSON.stringify(r.cli)}` +
                  (r.lenA !== undefined ? `，长度 ${r.lenA} / ${r.lenB}` : '') + '）');
    }
    if (residuals.length > 12) console.log(`  ……另有 ${residuals.length - 12} 处未列出`);
    for (const s2 of skipped.slice(0, 12)) {
      console.log(`  ${s2.name}: 未能比对 —— ${s2.why}`);
    }
    if (skipped.length > 12) console.log(`  ……另有 ${skipped.length - 12} 份未列出`);

    let errs = 0;
    const fail = (m) => { console.log('  [FAIL] ' + m); errs++; };
    if (pieces.length === 0) fail('素材清单为空：一份 .mid 都没数到，本次未核');
    if (pieces.length > 0 && pieces.length < MIN_PIECES) {
      fail(`素材只有 ${pieces.length} 份（下限 ${MIN_PIECES}）：清单不全，不能据此说跨端一致`);
    }
    if (compared === 0) fail('一份产物都没比过：本次未核');
    if (compared > 0 && compared < MIN_PIECES * PRODUCTS.length) {
      fail(`逐字节比过的产物只有 ${compared} 份（下限 ${MIN_PIECES * PRODUCTS.length}）：本次未核`);
    }
    if (skipped.length > 0) fail(`有 ${skipped.length} 份素材未能比对（不是通过）：见上方点名`);
    if (residuals.length > 0) fail(`网页端与 CLI 有 ${residuals.length} 处产物不同`);
    // 行尾形态是**前提**而不是判据：如实报出来，别让读者以为这里核过行尾一致性。
    // 一份都没核成时不许印这一行（否则「0 份 CRLF / 0 份 LF」读起来像核过了）。
    if (crlfPieces.length > 0) {
      const crlf = crlfPieces.filter((x) => x === 'CRLF').length;
      console.log(`  落盘行尾：${crlf} 份 CRLF / ${crlfPieces.length - crlf} 份 LF` +
                  `（CLI 文本模式写文件，Windows 折 CRLF、Linux 保持 LF；已按平台归一）`);
    }
    if (errs === 0) {
      console.log(`跨端产物一致：${pieces.length} 份素材 × ${PRODUCTS.length} 种产物逐字节相同` +
                  `（文本谱剥 CLI 前言 3 行、落盘行尾按平台归一、标题按文件基名对齐）`);
    }
    return errs === 0 ? 0 : 1;
  });
}

process.exitCode = 1;
const ret = main();
if (ret && typeof ret.then === 'function') {
  ret.then((rc) => { process.exitCode = rc; });
} else {
  process.exitCode = ret;
}
