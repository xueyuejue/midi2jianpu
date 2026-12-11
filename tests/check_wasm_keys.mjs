#!/usr/bin/env node
/**
 * 手动调性的跨工具链产物一致性守卫（v1.256.0）。
 *
 * 背景：v1.255 的 check_wasm_parity.mjs 只比**默认选项**。手动调性这一路
 * 两端入口词法不同：CLI 收字符串 `--key Ebm`，能从字符串认出降号写法并
 * 传 fifthsHint=-3；网页下拉只传 (pitchClass, isMajor)，查表时 Eb 小调
 * 落到升号侧 +6 —— 同一份 MIDI、用户选同一个调，网页出 `1=F# (D#小调)`、
 * `<fifths>6`，命令行出 `1=Gb (Eb小调)`、`<fifths>-3`，文本谱 22 行升降号
 * 写法全变。这不是措辞差异，是记谱分叉，v1.256 已修（新增
 * `_midi2jianpu_set_key_spelling`，网页对 eb/bb 小调传 -3/-2）。
 *
 * 判据：28 种手动调性 × 16 份素材 × 三份产物逐字节相同。唯一归一是 HTML
 * meta 里的「手动指定 X」措辞：CLI 印原始参数（如 `Am` / `C#`），网页印
 * 规范化调名（如 `A小调` / `Db`）；两段各有成因，**只归一这一处**，且
 * 每份 HTML 必须正好一处、形状必须是「手动指定 + 短名字」，否则记未核。
 *
 * 用法：node tests/check_wasm_keys.mjs [--self-test] [--exe <path>]
 */
import { createRequire } from 'node:module';
import { readFileSync, readdirSync, existsSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const FIX = path.join(ROOT, 'tests', 'fixtures');
const WASM_JS = path.join(ROOT, 'docs', 'wasm', 'midi2jianpu.js');

const MIN_PIECES = 16;
const MIN_KEYS = 28;
const PRODUCTS = ['文本谱', 'HTML', 'MusicXML'];
const PREAMBLE = /^共提取 (\d+) 个音符 \(division=(\d+), 拍号=(.+)\) \((.+)\)$/;

// CLI 写法 → WASM (pitchClass, isMajor, fifthsHint)。hint=99 表示 kFifthsAuto。
// 第三位是「调号」（<fifths> 本身），不是主音自己的大调号：小调要给关系大调那一侧
// （Eb 小调六降、Bb 小调五降），C# 大调给 +7。v1.261.0 起 CLI 与网页都走
// keyFifthsOfSpelling，两张表必须同时给出同一个数，否则逐字节比对会分叉。
// 顺序是五度圈（降号侧在前，f = -6..+7）：14 大调 + 14 小调，正好是「有字形的
// 标准调」全集——与网页下拉的档位集合同口径（check_html_controls 的 E 组判这个）。
const KEYS = [
  ['Gb', 6, 1, -6], ['Db', 1, 1, -5], ['Ab', 8, 1, 99], ['Eb', 3, 1, 99],
  ['Bb', 10, 1, 99], ['F', 5, 1, 99], ['C', 0, 1, 99], ['G', 7, 1, 99],
  ['D', 2, 1, 99], ['A', 9, 1, 99], ['E', 4, 1, 99], ['B', 11, 1, 99],
  ['F#', 6, 1, 99], ['C#', 1, 1, 7],
  ['Ebm', 3, 0, -6], ['Bbm', 10, 0, -5], ['Fm', 5, 0, 99], ['Cm', 0, 0, 99],
  ['Gm', 7, 0, 99], ['Dm', 2, 0, 99], ['Am', 9, 0, 99], ['Em', 4, 0, 99],
  ['Bm', 11, 0, 99], ['F#m', 6, 0, 99], ['C#m', 1, 0, 99], ['G#m', 8, 0, 99],
  ['D#m', 3, 0, 6], ['A#m', 10, 0, 7],
];

const failures = [];
function check(cond, msg, extra) {
  if (cond) console.log(`  [PASS] ${msg}`);
  else {
    console.log(`  [FAIL] ${msg}`);
    if (extra) console.log(`         ${String(extra).slice(0, 300)}`);
    failures.push(msg);
  }
}
function defaultExe() {
  const win = path.join(ROOT, 'build', 'midi2jianpu.exe');
  if (existsSync(win)) return win;
  return path.join(ROOT, 'build', 'midi2jianpu');
}

/** 全量素材按固定步长取样：确定性、不手工登记，但仍须核清单没塌。 */
function pieces() {
  const all = readdirSync(FIX).filter((f) => /\.mid$/i.test(f)).sort();
  return all.filter((_, i) => i % 8 === 0).slice(0, MIN_PIECES);
}

/** 行尾归一：网页恒 LF，CLI 落盘可能 CRLF。返回残留 CR 供断言。 */
function toLf(buf) {
  const s = buf.toString('utf8');
  const crlf = (s.match(/\r\n/g) || []).length;
  const loneCr = (s.match(/\r(?!\n)/g) || []).length;
  return { text: s.replace(/\r\n/g, '\n'), crlf, loneCr };
}

/** 剥 CLI 文本谱前言 3 行；形状不对就报错，不许「剥几行算几行」。 */
function stripPreamble(text) {
  const lines = text.split('\n');
  if (lines.length < 4) return { error: `文本谱只有 ${lines.length} 行` };
  if (lines[0] !== '' || lines[2] !== '') return { error: '前言首/末行不是空行' };
  if (!PREAMBLE.test(lines[1])) return { error: `第 2 行不是前言：${JSON.stringify(lines[1].slice(0, 60))}` };
  return { body: lines.slice(3).join('\n') };
}

/**
 * 唯一归一：HTML meta 的「手动指定 X」。要求恰好一处、形状是短名字。
 * 多处 / 零处 / 含换行或标签都记未核，不许把异常形状一并折掉。
 */
function normalizeHtmlMeta(text) {
  const RE = /手动指定 [^｜<\r\n]+/g;
  const hits = text.match(RE) || [];
  if (hits.length !== 1) {
    return { error: `HTML 里「手动指定 X」有 ${hits.length} 处（应为 1 处）` };
  }
  if (!/^手动指定 [^\s｜<>]{1,16}$/.test(hits[0].trim())) {
    return { error: `措辞形状不符：${JSON.stringify(hits[0].slice(0, 60))}` };
  }
  return { text: text.replace(RE, '手动指定 <措辞已归一>'), wording: hits[0].trim() };
}

/** 首个差异字节偏移与两侧片段；相等返回 null。 */
function firstDiff(a, b) {
  if (a === b) return null;
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    if (a[i] !== b[i]) return { at: i, a: a.slice(i, i + 60), b: b.slice(i, i + 60) };
  }
  return { at: n, a: a.slice(n, n + 60), b: b.slice(n, n + 60), lenA: a.length, lenB: b.length };
}

function selfTest() {
  let n = 0;
  const bad = [];
  const ck = (c, m) => { n++; if (!c) bad.push(m); };
  ck(normalizeHtmlMeta('<div>手动指定 Am ｜ 4/4</div>').wording === '手动指定 Am', '小调措辞匹配');
  ck(normalizeHtmlMeta('手动指定 C# ｜ x').text.includes('<措辞已归一>'), '大调措辞归一');
  ck(normalizeHtmlMeta('无措辞').error !== undefined, '零处措辞报未核');
  ck(normalizeHtmlMeta('手动指定 A ｜ 手动指定 B').error !== undefined, '多处措辞报未核');
  ck(normalizeHtmlMeta('手动指定 A B C ｜ x').error !== undefined, '带空格的异常形状报未核');
  ck(normalizeHtmlMeta('手动指定 <b>x</b> ｜ x').error !== undefined, '带标签的异常形状报未核');
  ck(stripPreamble('\n共提取 1 个音符 (division=480, 拍号=4/4) (手动指定 Am)\n\n1=C').body === '1=C', '文本谱前言剥除');
  ck(stripPreamble('\n不是前言\n\n1=C\n').error !== undefined, '前言形状错报未核');
  ck(firstDiff('abc', 'abc') === null, '相等无差异');
  ck(firstDiff('abc', 'abd').at === 2, '首差异定位');
  ck(firstDiff('ab', 'abc').lenB === 3, '长度不同的首差异');
  ck(toLf(Buffer.from('a\r\nb\nc\rd')).loneCr === 1, '裸 CR 单独计数');
  ck(toLf(Buffer.from('a\r\nb')).crlf === 1, 'CRLF 单独计数');
  ck(KEYS.length === 28, `调性表恰好 28 项（实测 ${KEYS.length}）：14 大调 + 14 小调`);
  // 显式 hint 的只有「查表会落到另一侧」的那些：pc1 / pc6 的另一个写法，
  // 以及关系大调不在查表侧的降号小调。它们的值必须就是标准调号本身。
  const hinted = KEYS.filter((k) => k[3] !== 99);
  ck(JSON.stringify(hinted.map((k) => k[0])) === JSON.stringify(['Gb', 'Db', 'C#', 'Ebm', 'Bbm', 'D#m', 'A#m']),
    '带显式 hint 的恰好 7 个写法（其余靠查表 = 标准值）', hinted.map((k) => k[0]));
  ck(JSON.stringify(hinted.map((k) => k[3])) === JSON.stringify([-6, -5, 7, -6, -5, 6, 7]),
    '7 个显式 hint 的值就是各自的调号（Gb -6 / Db -5 / C# +7 / Ebm -6 / Bbm -5 / D#m +6 / A#m +7）',
    hinted.map((k) => k[3]));
  ck(new Set(KEYS.map((k) => k[0])).size === 28, '调性写法无重复（28 个各不相同）');
  for (const b of bad) console.log(`  [FAIL] ${b}`);
  console.log(`自测 ${n} 项：${bad.length ? `${bad.length} 项失败` : '全部通过'}`);
  return bad.length ? 1 : 0;
}

async function main() {
  const exeArg = process.argv.indexOf('--exe');
  const exe = exeArg >= 0 ? process.argv[exeArg + 1] : defaultExe();
  const { createRequire } = await import('node:module');
  const require = createRequire(import.meta.url);
  let factory;
  try { factory = require(WASM_JS); }
  catch (e) { console.log('  [FAIL] JS 胶水层无法加载: ' + e.message); return 1; }
  const mod = await factory({ locateFile: (f) => path.join(path.dirname(WASM_JS), f) });

  const picked = pieces();
  const tmp = path.join(os.tmpdir(), 'm2j_keys_' + process.pid);
  mkdirSync(tmp, { recursive: true });

  function setTitle(t) {
    const n = mod.lengthBytesUTF8(t) + 1, p = mod._malloc(n);
    mod.stringToUTF8(t, p, n); mod._midi2jianpu_set_title(p); mod._free(p);
  }
  function reset() {
    // WASM 全局状态：12 个 CLI 对应开关全部复位，新增的 hint 也在这里复位。
    mod._midi2jianpu_set_track(-1);
    mod._midi2jianpu_set_use_midi_lyrics(1);
    mod._midi2jianpu_set_use_pentatonic(1);
    mod._midi2jianpu_set_use_dynamics(1);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_bar_numbers(0);
    mod._midi2jianpu_set_key_changes(1);
    mod._midi2jianpu_set_soft_pedal_scale(0.7);
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_bars(0);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_gong(-1, 99);
    if (typeof mod._midi2jianpu_set_key_spelling !== 'function') {
      console.log('  [FAIL] WASM 缺 _midi2jianpu_set_key_spelling，请重编 docs/wasm/');
      return false;
    }
    mod._midi2jianpu_set_key_spelling(99);
    const n = mod.lengthBytesUTF8('') + 1, p = mod._malloc(n);
    mod.stringToUTF8('', p, n); mod._midi2jianpu_set_lyrics(p); mod._free(p);
    return true;
  }
  function call(fnName, midi, pc, major) {
    const fn = mod['_' + fnName], ptr = mod._malloc(midi.length);
    mod.HEAPU8.set(midi, ptr);
    fn(ptr, midi.length, pc, major);
    const len = mod._midi2jianpu_result_len(), buf = mod._malloc(len + 1);
    mod._midi2jianpu_copy_result(buf, len + 1);
    const out = mod.UTF8ToString(buf);
    mod._free(ptr); mod._free(buf);
    return out;
  }

  let compared = 0, normalized = 0;
  const residuals = [], skipped = [];
  for (const [key, pc, major, hint] of KEYS) {
    for (const name of picked) {
      const abs = path.join(FIX, name), stem = name.replace(/\.mid$/i, '');
      const outs = PRODUCTS.map((_, i) => path.join(tmp, `o${i}`));
      const r = spawnSync(exe, [abs, '--key', key, '--output', outs[0],
                                '--html', outs[1], '--musicxml', outs[2]],
                          { cwd: tmp, encoding: 'utf8' });
      if (r.status !== 0) {
        skipped.push({ key, name, why: `CLI 退出码 ${r.status}：${(r.stderr || '').trim().split('\n').slice(-1)[0] || '无输出'}` });
        continue;
      }
      if (outs.some((p) => !existsSync(p))) {
        skipped.push({ key, name, why: 'CLI 没生成三份产物' });
        continue;
      }
      if (!reset()) return 1;
      mod._midi2jianpu_set_key_spelling(hint);
      setTitle(stem);
      const midi = readFileSync(abs);
      const wasm = [call('midi2jianpu_parse', midi, pc, major),
                    call('midi2jianpu_html', midi, pc, major),
                    call('midi2jianpu_musicxml', midi, pc, major)];
      let bad = false;
      for (let i = 0; i < PRODUCTS.length; i++) {
        const kind = PRODUCTS[i];
        const w = toLf(Buffer.from(wasm[i], 'utf8'));
        if (w.text === '' || w.crlf > 0 || w.loneCr > 0) {
          skipped.push({ key, name, why: `网页端 ${kind} 返回空或含 CR（CRLF ${w.crlf} / 裸 CR ${w.loneCr}）` });
          bad = true; break;
        }
        const c = toLf(readFileSync(outs[i]));
        if (c.loneCr > 0) {
          skipped.push({ key, name, why: `CLI ${kind} 含裸 CR ${c.loneCr} 处` });
          bad = true; break;
        }
        let want = c.text;
        if (kind === '文本谱') {
          const st = stripPreamble(want);
          if (st.error) {
            skipped.push({ key, name, why: '文本谱前言形状不符：' + st.error });
            bad = true; break;
          }
          want = st.body;
        }
        if (kind === 'HTML') {
          const st = normalizeHtmlMeta(want);
          if (st.error) {
            skipped.push({ key, name, why: st.error });
            bad = true; break;
          }
          want = st.text;
          const ws = normalizeHtmlMeta(w.text);
          if (ws.error) {
            skipped.push({ key, name, why: '网页端 ' + ws.error });
            bad = true; break;
          }
          w.text = ws.text;
        }
        const d = firstDiff(w.text, want);
        if (d) {
          residuals.push({ key, name, kind, at: d.at, wasm: d.a, cli: d.b });
          bad = true; break;
        }
        compared++;
      }
      if (!bad) normalized++;
    }
  }

  console.log(`手动调性跨端比对：${picked.length} 份素材 × ${KEYS.length} 种调性 × ` +
              `${PRODUCTS.length} 产物，${compared} 份逐字节相同，未核 ${skipped.length} 份，` +
              `残差 ${residuals.length} 处（HTML 页眉措辞归一 ${normalized} 份）`);
  for (const r of residuals.slice(0, 12)) {
    console.log(`  ${r.key} / ${r.name} ${r.kind} 第 ${r.at} 字节起不同（网页 ${JSON.stringify(r.wasm)} / CLI ${JSON.stringify(r.cli)}）`);
  }
  if (residuals.length > 12) console.log(`  ……另有 ${residuals.length - 12} 处未列出`);
  for (const s of skipped.slice(0, 12)) console.log(`  ${s.key} / ${s.name}: 未能比对 —— ${s.why}`);
  if (skipped.length > 12) console.log(`  ……另有 ${skipped.length - 12} 份未列出`);

  let errs = 0;
  const fail = (m) => { console.log('  [FAIL] ' + m); errs++; };
  if (picked.length === 0) fail('素材清单为空：本次未核');
  if (picked.length > 0 && picked.length < MIN_PIECES) fail(`素材只有 ${picked.length} 份（下限 ${MIN_PIECES}）`);
  if (picked.some((p) => !existsSync(path.join(FIX, p)))) fail('取样清单里有不存在的素材');
  if (KEYS.length < MIN_KEYS) fail(`调性表只有 ${KEYS.length} 项（下限 ${MIN_KEYS}）`);
  if (compared === 0) fail('一份产物都没比过：本次未核');
  if (compared < MIN_PIECES * MIN_KEYS * PRODUCTS.length) {
    fail(`逐字节比过的产物只有 ${compared} 份（下限 ${MIN_PIECES * MIN_KEYS * PRODUCTS.length}）`);
  }
  if (skipped.length > 0) fail(`有 ${skipped.length} 份未能比对（不是通过）：见上方点名`);
  if (residuals.length > 0) fail(`网页端与 CLI 有 ${residuals.length} 处产物不同`);
  if (errs === 0) {
    console.log('手动调性跨端一致：HTML 页眉「手动指定 X」按成因归一（CLI 用原始 --key 参数，' +
                '网页用规范化调名），其余每个字节都相同');
  }
  return errs === 0 ? 0 : 1;
}

if (process.argv.includes('--self-test')) process.exitCode = selfTest();
else main().then((rc) => { process.exitCode = rc; }).catch((e) => { console.error(e); process.exitCode = 1; });
