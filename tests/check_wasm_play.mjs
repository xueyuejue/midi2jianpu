#!/usr/bin/env node
/**
 * 试听数据的跨工具链一致性守卫（v1.259.0）。
 *
 * 背景：三个跨端守卫（parity / keys / lyrics）比的都是**谱面产物**（文本谱 /
 * HTML / MusicXML）。试听是第四条路径、两套实现：CLI `--player` 把
 * `var M2J_PLAY = {"division":…,"tempo":[…],"notes":[[start,dur,pitch,track,vel]]}`
 * 内嵌进 HTML；网页端 `get_notes_json` 返回 `[{time,pitch,duration,velocity}]`。
 * 各自全绿也可能让「眼睛看的谱」和「耳朵听的音」分叉——v1.259 找到的真缺陷：
 * CLI 试听从 parts 取（splitVoices 已把同声部重叠音截短到下一个音头），网页
 * 从 data.notes 取（没截），stray_pedal.mid 播 2s / 1.5s，差 480 tick。
 *
 * 判据：130 份素材 × 每颗音符的 (起点, 音高, 时值, 力度) 逐项相等。
 * 归一只有一处：CLI 从 tick 经 JS secAt 换成秒（double），网页由 C++
 * `snprintf("%.3f")` 输出，同一时刻在 1ms 边界会一边 62ms 一边 63ms，听感
 * 无差别，按 ±1.2ms 容差带归一（成因写在这里，不是把分叉折进通过）。
 * 配对按 (pitch, velocity) 分组、组内按 time 排序，避免同刻多音配错轨（#24）。
 * 数量不符 / 形状不对一律记残差点名；「未核」与「残差」分两张表（#5/#57）。
 *
 * 用法：node tests/check_wasm_play.mjs [--self-test] [--exe <path>]
 */
import { createRequire } from 'node:module';
import { readFileSync, readdirSync, existsSync, mkdtempSync, rmSync } from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const FIX = path.join(ROOT, 'tests', 'fixtures');
const WASM_JS = path.join(ROOT, 'docs', 'wasm', 'midi2jianpu.js');
const MIN_PIECES = 130;
const MIN_NOTES = 1500;
const TOL_SEC = 0.0012;   // tick→秒 double 换算与 snprintf %.3f 的舍入带

// ---- 纯函数：CLI 内嵌播放器 secAt（与 src/html_writer.cpp playerBlock 同源） ----
/** 输入 M2J_PLAY 对象，返回 tick→秒 的函数。同 tick 后写覆盖，曲首默认 500000us。 */
export function secAtFactory(P) {
  const div = P.division > 0 ? P.division : 480;
  const tempo = (P.tempo && P.tempo.length) ? P.tempo : [[0, 500000]];
  const segs = [[0, 0.0, 500000.0]];   // [tick, 段起始秒, usPerQuarter]
  const uniq = [];
  for (const p of tempo) {
    if (!(p[1] > 0) || p[0] < 0) continue;
    if (uniq.length && uniq[uniq.length - 1][0] === p[0]) uniq[uniq.length - 1] = p;
    else uniq.push(p);
  }
  let sec = 0.0, cur = 0;
  for (const p of uniq) {
    const t = p[0], us = p[1];
    sec += (t - cur) * segs[segs.length - 1][2] / 1e6 / div;
    cur = t;
    if (segs[segs.length - 1][0] === cur) segs[segs.length - 1][2] = us;
    else segs.push([cur, sec, us]);
  }
  return (tick) => {
    const head = segs[0];
    if (tick <= head.tick) return head[1] + (tick - head.tick) * head[2] / 1e6 / div;
    let lo = 0, hi = segs.length;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (segs[mid][0] <= tick) lo = mid; else hi = mid;
    }
    const s = segs[lo];
    return s[1] + (tick - s[0]) * s[2] / 1e6 / div;
  };
}

/** CLI M2J_PLAY.notes → 与网页 get_notes_json 同形状的 {time,pitch,duration,velocity}。 */
export function cliPlayNotes(P) {
  const secAt = secAtFactory(P);
  return P.notes.map((n) => ({
    time: secAt(n[0]), pitch: n[2],
    duration: secAt(n[0] + n[1]) - secAt(n[0]), velocity: n[4],
  }));
}

/**
 * 两组试听音符逐项比对。按 (pitch,velocity) 分组、组内按 time 排序，
 * time / duration 各留 tol 秒的舍入带。返回 null 表示一致，否则返回可读残差。
 */
export function comparePlay(cli, wasm, tol = TOL_SEC) {
  if (cli.length !== wasm.length)
    return { why: '音符数不同', cli: cli.length, wasm: wasm.length };
  const key = (n) => `${n.pitch}|${n.velocity}`;
  const cg = new Map(), wg = new Map();
  for (const n of cli) { const k = key(n); if (!cg.has(k)) cg.set(k, []); cg.get(k).push(n); }
  for (const n of wasm) { const k = key(n); if (!wg.has(k)) wg.set(k, []); wg.get(k).push(n); }
  for (const k of new Set([...cg.keys(), ...wg.keys()])) {
    const a = (cg.get(k) || []).slice().sort((x, y) => x.time - y.time);
    const b = (wg.get(k) || []).slice().sort((x, y) => x.time - y.time);
    if (a.length !== b.length)
      return { why: `组 ${k} 数量不同`, cli: a.length, wasm: b.length };
    for (let i = 0; i < a.length; i++) {
      if (Math.abs(a[i].time - b[i].time) > tol)
        return { why: `组 ${k} 起点不同`, at: i, cli: a[i].time, wasm: b[i].time };
      if (Math.abs(a[i].duration - b[i].duration) > tol)
        return { why: `组 ${k} 时值不同`, at: i, cli: a[i].duration, wasm: b[i].duration };
    }
  }
  return null;
}

/** CLI/WASM 状态复位到默认：两个入口的全局态都不跨文件沿用。 */
function resetWasm(mod, putStr) {
  const set = (fn, v) => { if (mod[fn]) mod[fn](v); };
  set('_midi2jianpu_set_track', -1); set('_midi2jianpu_set_transpose', 0);
  set('_midi2jianpu_set_quantize', 1); set('_midi2jianpu_set_bar_numbers', 0);
  set('_midi2jianpu_set_bars', 0); set('_midi2jianpu_set_pickup', 1);
  set('_midi2jianpu_set_gong', 99); set('_midi2jianpu_set_key_changes', 1);
  set('_midi2jianpu_set_use_pentatonic', 1); set('_midi2jianpu_set_use_dynamics', 1);
  set('_midi2jianpu_set_soft_pedal_scale', 0.7); set('_midi2jianpu_set_key_spelling', 99);
  set('_midi2jianpu_set_use_midi_lyrics', 1); putStr(mod._midi2jianpu_set_lyrics, '');
}

function defaultExe() {
  const win = path.join(ROOT, 'build', 'midi2jianpu.exe');
  if (existsSync(win)) return win;
  return path.join(ROOT, 'build', 'midi2jianpu');
}

// ---- 自测：纯函数逐个验（#27） ----
function selfTest() {
  let pass = 0, fail = 0;
  const ck = (cond, msg) => {
    if (cond) { pass++; console.log(`  [PASS] ${msg}`); }
    else { fail++; console.log(`  [FAIL] ${msg}`); }
  };
  // secAt：曲首默认 120BPM、division 480 → tick 480 = 1 秒
  let f = secAtFactory({ division: 480, tempo: [[0, 500000]], notes: [] });
  ck(f(0) === 0, 'secAt: 曲首 0 秒');
  ck(Math.abs(f(480) - 0.5) < 1e-9, 'secAt: 480 tick = 0.5 秒（120BPM 一拍）');
  ck(Math.abs(f(240) - 0.25) < 1e-9, 'secAt: 240 tick = 0.25 秒');
  // 变速：tick 480 处 60BPM（1000000us），之后一拍 2 秒
  f = secAtFactory({ division: 480, tempo: [[0, 500000], [480, 1000000]], notes: [] });
  ck(Math.abs(f(480) - 0.5) < 1e-9, 'secAt: 变速点前仍 0.5 秒');
  ck(Math.abs(f(960) - 1.5) < 1e-9, 'secAt: 变速点后 480 tick = 1 秒（60BPM，0.5+1）');
  // 同 tick 后写覆盖
  f = secAtFactory({ division: 480, tempo: [[0, 500000], [0, 1000000]], notes: [] });
  ck(Math.abs(f(480) - 1) < 1e-9, 'secAt: 同 tick 后写覆盖（1000000us 一拍 1 秒）');
  // 非法速度点丢弃
  f = secAtFactory({ division: 480, tempo: [[-1, 1000000], [0, 500000]], notes: [] });
  ck(Math.abs(f(480) - 0.5) < 1e-9, 'secAt: 负 tick 速度点丢弃');
  f = secAtFactory({ division: 480, tempo: [[0, 0], [0, 500000]], notes: [] });
  ck(Math.abs(f(480) - 0.5) < 1e-9, 'secAt: 0 速度点丢弃');
  // cliPlayNotes：起止 tick → 起点秒 + 时值秒
  const cn = cliPlayNotes({ division: 480, tempo: [[0, 500000]],
    notes: [[0, 240, 60, 1, 90], [480, 960, 62, 1, 70]] });
  ck(cn.length === 2 && cn[0].pitch === 60 && cn[0].velocity === 90,
     'cliPlayNotes: 音高/力度透传');
  ck(Math.abs(cn[0].time - 0) < 1e-9 && Math.abs(cn[0].duration - 0.25) < 1e-9,
     'cliPlayNotes: 时值 240 tick = 0.25 秒');
  ck(Math.abs(cn[1].time - 0.5) < 1e-9 && Math.abs(cn[1].duration - 1) < 1e-9,
     'cliPlayNotes: 第二音起点 0.5s、时值 1s');
  // comparePlay：正常 / 4 个字段各注入一次 / 数量不符 / 容差带边界
  const base = [{ time: 0, pitch: 60, duration: 0.5, velocity: 90 },
                { time: 0, pitch: 62, duration: 0.5, velocity: 70 }];
  ck(comparePlay(base, base) === null, 'comparePlay: 两组相同');
  ck(comparePlay(base, base.map(n => ({ ...n, pitch: n.pitch + 1 }))) !== null,
     'comparePlay: 音高注入报残差');
  ck(comparePlay(base, base.map(n => ({ ...n, velocity: n.velocity + 1 }))) !== null,
     'comparePlay: 力度注入报残差');
  ck(comparePlay(base, base.map(n => ({ ...n, time: n.time + 0.01 }))) !== null,
     'comparePlay: 起点注入报残差');
  ck(comparePlay(base, base.map(n => ({ ...n, duration: n.duration + 0.01 }))) !== null,
     'comparePlay: 时值注入报残差');
  ck(comparePlay(base, base.slice(1)) !== null, 'comparePlay: 数量不符报残差');
  ck(comparePlay(base, base.map(n => ({ ...n, time: n.time + 0.0005 }))) === null,
     'comparePlay: 1ms 舍入带内算一致');
  ck(comparePlay(base, base.map(n => ({ ...n, duration: n.duration + 0.0005 }))) === null,
     'comparePlay: 时值 1ms 舍入带内算一致');
  // 同刻同音高不同轨：分组键带力度，不能配错（#24）
  const poly = [{ time: 0, pitch: 60, duration: 0.5, velocity: 90 },
                { time: 0, pitch: 60, duration: 2, velocity: 70 }];
  const polySwap = [poly[1], poly[0]];
  ck(comparePlay(poly, polySwap) === null, 'comparePlay: 同刻同音高按力度分组不配错');
  ck(comparePlay(poly, [poly[0], { ...poly[1], duration: 1.5 }]) !== null,
     'comparePlay: 同刻同音高时值分叉报残差');
  console.log(`试听跨端守卫自测：${pass} 项通过、${fail} 项失败`);
  return fail === 0 ? 0 : 1;
}

async function main() {
  const require = createRequire(import.meta.url);
  const exeArg = process.argv.indexOf('--exe');
  const exe = exeArg >= 0 ? path.resolve(process.argv[exeArg + 1]) : defaultExe();
  if (!existsSync(WASM_JS)) { console.log('[FAIL] 缺少 docs/wasm/midi2jianpu.js'); return 1; }
  const mod = await require(WASM_JS)({ locateFile: (f) => path.join(path.dirname(WASM_JS), f) });
  const putStr = (fn, s) => {
    const n = mod.lengthBytesUTF8(s) + 1, p = mod._malloc(n);
    mod.stringToUTF8(s, p, n); fn(p); mod._free(p);
  };
  const wasmNotes = (abs) => {
    const mid = readFileSync(abs);
    const p = mod._malloc(mid.length); mod.HEAPU8.set(mid, p);
    mod._midi2jianpu_get_notes_json(p, mid.length);
    const len = mod._midi2jianpu_result_len(), q = mod._malloc(len + 1);
    mod._midi2jianpu_copy_result(q, len + 1);
    const txt = mod.UTF8ToString(q); mod._free(p); mod._free(q);
    return JSON.parse(txt);
  };
  const cliNotes = (abs, tmp) => {
    const html = path.join(tmp, 'p.html');
    const r = spawnSync(exe, [abs, '--html', html, '--player'], { cwd: tmp, encoding: 'utf8' });
    if (r.status !== 0) return { error: 'CLI 退出码 ' + r.status };
    const s = readFileSync(html, 'utf8');
    const m = /var M2J_PLAY = (\{.*?\});/s.exec(s);
    if (!m) return { error: 'HTML 里找不到 M2J_PLAY' };
    return cliPlayNotes(JSON.parse(m[1]));
  };

  const tmp = mkdtempSync(path.join(os.tmpdir(), 'm2j-play-guard-'));
  let rawErrs = 0;
  try {
    const files = readdirSync(FIX).filter((f) => /\.mid$/i.test(f)).sort();
    let compared = 0, notes = 0;
    const residuals = [], skipped = [];
    for (const f of files) {
      resetWasm(mod, putStr);
      const abs = path.join(FIX, f);
      const c = cliNotes(abs, tmp), w = wasmNotes(abs);
      if (c.error) { skipped.push({ f, why: c.error }); continue; }
      if (!w.length) { skipped.push({ f, why: '网页端无音符（CLI 有 ' + c.length + ' 颗）' }); continue; }
      const bad = comparePlay(c, w);
      if (bad) { residuals.push({ f, ...bad }); continue; }
      compared++; notes += c.length;
    }
    for (const r of residuals.slice(0, 12))
      console.log(`  [残差] ${r.f}: ${r.why}${r.at !== undefined ? ` 第 ${r.at} 颗` : ''}` +
                  ` CLI=${r.cli} 网页=${r.wasm}`);
    if (residuals.length > 12) console.log(`  ……另有 ${residuals.length - 12} 处未列出`);
    for (const s of skipped.slice(0, 12)) console.log(`  ${s.f}: 未核 —— ${s.why}`);
    if (skipped.length > 12) console.log(`  ……另有 ${skipped.length - 12} 份未列出`);

    let errs = 0;
    const fail = (m) => { console.log('  [FAIL] ' + m); errs++; };
    if (files.length === 0) fail('素材清单为空：本次未核');
    if (files.length > 0 && files.length < MIN_PIECES)
      fail(`素材只有 ${files.length} 份（下限 ${MIN_PIECES}）：清单不全，不能据此说跨端一致`);
    if (compared === 0) fail('一份都没比过：本次未核');
    if (compared > 0 && compared < MIN_PIECES)
      fail(`比过的素材只有 ${compared} 份（下限 ${MIN_PIECES}）`);
    if (notes > 0 && notes < MIN_NOTES)
      fail(`核过的音符只有 ${notes} 颗（下限 ${MIN_NOTES}）`);
    if (skipped.length > 0) fail(`有 ${skipped.length} 份未核（不是通过）：见上方点名`);
    if (residuals.length > 0) fail(`试听数据与 CLI 有 ${residuals.length} 份不同`);
    if (errs === 0)
      console.log(`试听数据跨端一致：${compared} 份素材 / ${notes} 颗音符的四字段逐项相等` +
                  `（起点/时值 ±${(TOL_SEC * 1000).toFixed(1)}ms 舍入带按 snprintf %.3f 归一）`);
    rawErrs = errs;
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
  return rawErrs === 0 ? 0 : 1;
}

if (process.argv.includes('--self-test')) process.exitCode = selfTest();
else main().then((rc) => { process.exitCode = rc; }).catch((e) => { console.error(e); process.exitCode = 1; });
