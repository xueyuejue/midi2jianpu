#!/usr/bin/env node
/**
 * 外部歌词入口的跨工具链产物一致性守卫（v1.257.0）。
 *
 * 背景：check_wasm_parity.mjs 只比**不带歌词**的默认产物，check_wasm_keys.mjs
 * 只比手动调性。歌词是另一条读入路径：CLI 从磁盘读字节 → normalizeLyricFileBytes
 * → detectLyricFormat(路径, 文本) → 解析；网页从 textarea / 上传文件读字节 →
 * midi2jianpu_decode_lyric_file（同一个归一函数）→ set_lyrics → 解析。两边
 * 各有一套「扩展名与内容不符时回退」「格式嗅探」的分支，任何一侧漂移都会让
 * 网页用户与命令行用户拿到挂词不同的谱，而两端守卫各自全绿。
 *
 * 判据：16 组歌词形状 × 文本谱 / HTML / MusicXML 三份产物逐字节相同。
 * 归一只有三处已知成因：CLI 文本谱前言 3 行（src/main.cpp header）、落盘
 * 行尾（std::ofstream 文本模式，Windows CRLF / Linux LF）、HTML 标题取文件
 * 基名。「未核」与「残差」分成两张表，形状对不上一律记未核并点名。
 *
 * 用法：node tests/check_wasm_lyrics.mjs [--self-test] [--exe <path>]
 */
import { createRequire } from 'node:module';
import { readFileSync, readdirSync, existsSync, mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const FIX = path.join(ROOT, 'tests', 'fixtures');
const WASM_JS = path.join(ROOT, 'docs', 'wasm', 'midi2jianpu.js');
const PREAMBLE = /^共提取 (\d+) 个音符 \(division=(\d+), 拍号=(.+)\) \((.+)\)$/;
const MIN_GROUPS = 16;
const MIN_PRODUCTS = 48;
const PRODUCTS = ['文本谱', 'HTML', 'MusicXML'];

// 8 组真实 .lrc 配对（素材与歌词同名），8 组刁钻形状。每组都写清成因，
// 不靠「随便挑几份」——清单本身要有下限、名字要真实存在（#63）。
const JSON_TEXT = '[{"start_beat":0,"text":"你好"},{"start_beat":4,"text":"世界"}]';
const GROUPS = [
  { tag: 'sample-lrc', mid: 'sample.mid', lrc: 'sample.lrc', ext: '.lrc' },
  { tag: 'lyric_chord-lrc', mid: 'lyric_chord.mid', lrc: 'lyric_chord.lrc', ext: '.lrc' },
  { tag: 'lyric_track-lrc', mid: 'lyric_track.mid', lrc: 'lyric_track.lrc', ext: '.lrc' },
  { tag: 'melisma-lrc', mid: 'melisma.mid', lrc: 'melisma.lrc', ext: '.lrc' },
  { tag: 'pitch0-lrc', mid: 'pitch0.mid', lrc: 'pitch0.lrc', ext: '.lrc' },
  { tag: 'quant_lyric-lrc', mid: 'quant_lyric.mid', lrc: 'quant_lyric.lrc', ext: '.lrc' },
  { tag: 'smpte_tempo0-lrc', mid: 'smpte_tempo0.mid', lrc: 'smpte_tempo0.lrc', ext: '.lrc' },
  { tag: 'tempolrc-lrc', mid: 'tempolrc.mid', lrc: 'tempolrc.lrc', ext: '.lrc' },
  // 8 组刁钻形状：JSON、扩展名与内容互错、变速 offset / 多时间戳、只有元信息、
  // 纯文本、忽略内置歌词。CLI 有「主格式 0 条时回退」分支，网页只有内容嗅探。
  { tag: 'json-ok', mid: 'sample.mid', text: JSON_TEXT, ext: '.json' },
  { tag: 'json-as-lrc', mid: 'sample.mid', text: JSON_TEXT, ext: '.lrc' },
  { tag: 'lrc-as-json', mid: 'sample.mid', text: '[00:00.00]春风又绿\r\n[00:02.00]江南岸边', ext: '.json' },
  { tag: 'multi-time', mid: 'tempolrc.mid', lrc: 'tempolrc_multi.lrc', ext: '.lrc' },
  { tag: 'offset', mid: 'tempolrc.mid', lrc: 'tempolrc_offset.lrc', ext: '.lrc' },
  { tag: 'meta-only', mid: 'sample.mid', text: '[ti:只有标题]\r\n[ar:某某]\r\n', ext: '.lrc' },
  { tag: 'plain-text', mid: 'sample.mid', text: '春风又绿\r\n江南岸边', ext: '.txt' },
  { tag: 'no-midi-lyrics', mid: 'lyric_track.mid', lrc: 'lyric_track.lrc', ext: '.lrc', noMidi: true },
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

/** 行尾归一：网页恒 LF，CLI 落盘可能 CRLF；裸 CR 单列，绝不混进「已归一」。 */
function toLf(buf) {
  const s = buf.toString('utf8');
  return { text: s.replace(/\r\n/g, '\n'), crlf: (s.match(/\r\n/g) || []).length,
           loneCr: (s.match(/\r(?!\n)/g) || []).length };
}

/** 剥 CLI 文本谱前言 3 行；形状不对记未核，不许「剥几行算几行」。 */
function stripPreamble(text) {
  const lines = text.split('\n');
  if (lines.length < 4) return { error: `文本谱只有 ${lines.length} 行` };
  if (lines[0] !== '' || lines[2] !== '') return { error: '前言首/末行不是空行' };
  if (!PREAMBLE.test(lines[1])) return { error: `第 2 行不是前言：${JSON.stringify(lines[1].slice(0, 60))}` };
  return { body: lines.slice(3).join('\n') };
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

/** 歌词字节：中文必须按 UTF-8 字节数交给 WASM，不能用 JS 字符串长度。 */
function lyricBytes(g) {
  if (g.lrc) return readFileSync(path.join(FIX, g.lrc));
  return Buffer.from(g.text, 'utf8');
}

function selfTest() {
  let n = 0;
  const bad = [];
  const ck = (c, m) => { n++; if (!c) bad.push(m); };
  ck(stripPreamble('\n共提取 8 个音符 (division=480, 拍号=4/4) (MIDI调号)\n\n1=C').body === '1=C', '文本谱前言剥除');
  ck(stripPreamble('\n不是前言\n\n1=C\n').error !== undefined, '前言形状错报未核');
  ck(stripPreamble('1=C\n').error !== undefined, '没有前言报未核');
  ck(PREAMBLE.test('共提取 8 个音符 (division=480, 拍号=1/16 → 4/4(第2小节)) (MIDI调号)'), '变拍号前言形状');
  ck(toLf(Buffer.from('a\r\nb\nc\rd')).loneCr === 1, '裸 CR 单独计数');
  ck(toLf(Buffer.from('a\r\nb')).crlf === 1, 'CRLF 单独计数');
  ck(toLf(Buffer.from('a\nb')).text === 'a\nb', 'LF 原样');
  ck(firstDiff('abc', 'abc') === null, '相等无差异');
  ck(firstDiff('abc', 'abd').at === 2, '首差异定位');
  ck(firstDiff('ab', 'abc').lenB === 3, '长度不同的首差异');
  ck(GROUPS.length === MIN_GROUPS, `歌词组合恰好 ${MIN_GROUPS} 组（实测 ${GROUPS.length}）`);
  ck(new Set(GROUPS.map((g) => g.tag)).size === GROUPS.length, '组合标签无重复');
  ck(GROUPS.filter((g) => g.noMidi).length === 1, '只有一组关掉内置歌词');
  ck(GROUPS.filter((g) => g.lrc).length + GROUPS.filter((g) => g.text).length === GROUPS.length &&
     GROUPS.some((g) => g.lrc) && GROUPS.some((g) => g.text), '每组恰好一种歌词来源，两种都有');
  ck(lyricBytes(GROUPS.find((g) => g.tag === 'json-ok')).length ===
     Buffer.from(JSON_TEXT, 'utf8').length, '中文歌词按 UTF-8 字节数计（不是 JS 字符串长度）');
  ck(GROUPS.every((g) => existsSync(path.join(FIX, g.mid))), '每组素材名真实存在');
  ck(GROUPS.filter((g) => g.lrc).every((g) => existsSync(path.join(FIX, g.lrc))), '每组文件歌词真实存在');
  for (const b of bad) console.log(`  [FAIL] ${b}`);
  console.log(`自测 ${n} 项：${bad.length ? `${bad.length} 项失败` : '全部通过'}`);
  return bad.length ? 1 : 0;
}

async function main() {
  const exeArg = process.argv.indexOf('--exe');
  const exe = exeArg >= 0 ? process.argv[exeArg + 1] : defaultExe();
  const { createRequire: cr } = await import('node:module');
  const require2 = cr(import.meta.url);
  let factory;
  try { factory = require2(WASM_JS); }
  catch (e) { console.log('  [FAIL] JS 胶水层无法加载: ' + e.message); return 1; }
  const mod = await factory({ locateFile: (f) => path.join(path.dirname(WASM_JS), f) });
  const tmp = path.join(os.tmpdir(), 'm2j_lyrics_' + process.pid);
  mkdirSync(tmp, { recursive: true });

  function putStr(fn, s) {
    const n = mod.lengthBytesUTF8(s) + 1, p = mod._malloc(n);
    mod.stringToUTF8(s, p, n); fn(p); mod._free(p);
  }
  function result() {
    const n = mod._midi2jianpu_result_len(), p = mod._malloc(n + 1);
    mod._midi2jianpu_copy_result(p, n + 1);
    const s = mod.UTF8ToString(p); mod._free(p); return s;
  }
  function reset(g) {
    // WASM 是全局状态：每项设置都复位，否则上一组的歌词 / 开关会串进下一组。
    mod._midi2jianpu_set_track(-1);
    mod._midi2jianpu_set_use_midi_lyrics(g.noMidi ? 0 : 1);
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
    putStr(mod._midi2jianpu_set_title, g.mid.replace(/\.mid$/i, ''));
    const bytes = lyricBytes(g);
    // 网页上传文件走 decode_lyric_file（与 CLI 读盘同一归一函数），再交给 set_lyrics。
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const dp = mod._midi2jianpu_decode_lyric_file(p, bytes.length);
    const text = mod.UTF8ToString(dp);
    mod._free(p);
    putStr(mod._midi2jianpu_set_lyrics, text);
  }

  const residuals = [];   // 两端产物真不同
  const skipped = [];     // 这次没法比（成因逐组点名）
  const crlfGroups = [];  // CLI 落盘行尾形态（前提，不是判据）
  let compared = 0;

  for (const g of GROUPS) {
    const midPath = path.join(FIX, g.mid);
    if (!existsSync(midPath)) { skipped.push({ tag: g.tag, why: `素材 ${g.mid} 不存在` }); continue; }
    const dir = path.join(tmp, g.tag);
    mkdirSync(dir, { recursive: true });
    const lrcPath = path.join(dir, 'lyrics' + g.ext);
    const bytes = lyricBytes(g);
    writeFileSync(lrcPath, bytes);
    const cliArgs = [exe, midPath, '--lyrics', lrcPath];
    if (g.noMidi) cliArgs.push('--no-midi-lyrics');
    const base = path.join(dir, 'cli');
    cliArgs.push('--output', base + '.txt', '--html', base + '.html',
                 '--musicxml', base + '.xml');
    const r = spawnSync(exe, cliArgs.slice(1), { encoding: 'utf8', timeout: 120000 });
    if (r.error || r.status !== 0) {
      skipped.push({ tag: g.tag, why: `CLI 退出码 ${r.status}${r.error ? ' ' + r.error.message : ''}` });
      continue;
    }
    reset(g);
    const mid = readFileSync(midPath);
    const wasmOut = (fn) => {
      const p = mod._malloc(mid.length);
      mod.HEAPU8.set(mid, p);
      fn(p, mid.length, -1, 1);
      const o = result(); mod._free(p); return o;
    };
    const wasm = { '文本谱': wasmOut(mod._midi2jianpu_parse),
                   'HTML': wasmOut(mod._midi2jianpu_html),
                   'MusicXML': wasmOut(mod._midi2jianpu_musicxml) };
    let groupCrlf = null;
    for (const kind of PRODUCTS) {
      const file = base + (kind === '文本谱' ? '.txt' : kind === 'HTML' ? '.html' : '.xml');
      if (!existsSync(file)) { skipped.push({ tag: g.tag, why: `CLI 没生成 ${kind}` }); continue; }
      const w = toLf(Buffer.from(wasm[kind]));
      const c = toLf(readFileSync(file));
      if (w.loneCr) { skipped.push({ tag: g.tag, why: `网页端 ${kind} 含裸 CR` }); continue; }
      if (c.loneCr) { skipped.push({ tag: g.tag, why: `CLI ${kind} 含裸 CR` }); continue; }
      let a = w.text, b = c.text;
      if (kind === '文本谱') {
        const sa = stripPreamble(a), sb = stripPreamble(b);
        // 网页端没有 CLI 前言；只有 CLI 那一侧需要剥。
        if (sb.error) { skipped.push({ tag: g.tag, why: `CLI 文本谱前言形状不符：${sb.error}` }); continue; }
        b = sb.body;
      }
      const d = firstDiff(a, b);
      if (d) residuals.push({ tag: g.tag, kind, ...d });
      else { compared++; if (groupCrlf === null) groupCrlf = c.crlf > 0 ? 'CRLF' : 'LF'; }
    }
    if (groupCrlf) crlfGroups.push(groupCrlf);
  }

  // ---- 判据：先报事实，再报结论（#9：未核与残差两张表）----
  console.log(`外部歌词跨端比对：${GROUPS.length} 组歌词形状，${compared} 份产物逐字节相同，` +
              `未核 ${skipped.length} 组，残差 ${residuals.length} 处`);
  for (const r of residuals.slice(0, 12)) {
    console.log(`  ${r.tag} ${r.kind} 第 ${r.at} 字节起不同` +
                `（网页 ${JSON.stringify(r.a)} / CLI ${JSON.stringify(r.b)}` +
                (r.lenA !== undefined ? `，长度 ${r.lenA} / ${r.lenB}` : '') + '）');
  }
  if (residuals.length > 12) console.log(`  ……另有 ${residuals.length - 12} 处未列出`);
  for (const s of skipped.slice(0, 12)) console.log(`  ${s.tag}: 未能比对 —— ${s.why}`);
  if (skipped.length > 12) console.log(`  ……另有 ${skipped.length - 12} 组未列出`);

  let errs = 0;
  const fail = (m) => { console.log('  [FAIL] ' + m); errs++; };
  if (GROUPS.length === 0) fail('歌词组合清单为空：本次未核');
  if (GROUPS.length > 0 && GROUPS.length < MIN_GROUPS)
    fail(`歌词组合只有 ${GROUPS.length} 组（下限 ${MIN_GROUPS}）：清单不全，不能据此说跨端一致`);
  if (compared === 0) fail('一份产物都没比过：本次未核');
  if (compared > 0 && compared < MIN_PRODUCTS)
    fail(`逐字节相同的产物只有 ${compared} 份（下限 ${MIN_PRODUCTS}）：` +
         `覆盖率不足，不能据此说跨端一致（比过 ${compared + residuals.length} 份，残差另计）`);
  if (skipped.length > 0) fail(`有 ${skipped.length} 组未能比对（不是通过）：见上方点名`);
  if (residuals.length > 0) fail(`网页端与 CLI 有 ${residuals.length} 处产物不同`);
  if (crlfGroups.length > 0) {
    const c = crlfGroups.filter((x) => x === 'CRLF').length;
    console.log(`  落盘行尾：${c} 组 CRLF / ${crlfGroups.length - c} 组 LF` +
                `（CLI 文本模式写文件，Windows 折 CRLF、Linux 保持 LF；已按平台归一）`);
  }
  if (errs === 0) {
    console.log(`外部歌词跨端一致：${GROUPS.length} 组 × ${PRODUCTS.length} 种产物逐字节相同` +
                `（文本谱剥 CLI 前言 3 行、落盘行尾按平台归一、标题按文件基名对齐）`);
  }
  return errs === 0 ? 0 : 1;
}

if (process.argv.includes('--self-test')) process.exitCode = selfTest();
else main().then((rc) => { process.exitCode = rc; }).catch((e) => { console.error(e); process.exitCode = 1; });
