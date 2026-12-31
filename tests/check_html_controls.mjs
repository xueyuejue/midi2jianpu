#!/usr/bin/env node
/**
 * 网页控件层的等价性守卫（v1.260.0）。
 *
 * 背景：v1.255~v1.259 四个跨端守卫（parity / keys / lyrics / play）比的都是
 * **产物**：同一份 MIDI，网页 WASM 与 CLI 的文本谱 / HTML / MusicXML / 试听数据
 * 必须逐字节（或逐字段）相同。它们全都直接调 WASM 导出函数——也就是**绕过网页**。
 * 于是 `docs/index.html` 这一层（用户真正点的下拉、勾的复选框、`callWasm()` 里
 * 的参数折算）从头到尾没有任何判据读过：v1.256 抓到的 Ebm/Bbm 分叉就长在这一层，
 * 当时靠人工写探针发现，随后加的 keys 守卫却仍然自带一张映射表——
 * 页面改了、表不动，两边照样各自全绿（#64「另一个入口不等于另一条判据」）。
 *
 * 本守卫把**页面 HTML 本身**当判据来源，分四组：
 *   A. 控件取值矩阵：从 `docs/index.html` 读 7 个下拉的每个非默认选项 + 6 个
 *      复选框的非默认态，逐组用等价的 CLI 写法跑三产物，与网页参数跑出的三产物
 *      逐字节比；16 份取样素材 × 70 组 × 3 产物。
 *   B. 默认态对齐：13 个控件的页面默认值必须等于「不给任何命令行开关」那一侧。
 *      静态断言（13 条）+ 4 份素材的端到端比对（网页按页面默认值设 13 个 state，
 *      CLI 不带任何开关，三产物必须逐字节相同）。
 *   C. 控件登记完备：页面里出现的每个 `<select id>` / `<input type=checkbox>` 都
 *      必须在本文件的登记表里（有等价 CLI 写法，或显式说明为何没有）。新增控件
 *      忘了登记会红，而不是悄悄少核（#62/#63）。
 *   D. 轨道下拉：网页 `track_list` 的轨号 / 轨名 / 旋律音数必须与 CLI
 *      `--list-tracks` 同口径；且**列表里列出的每一轨都真的能转出谱**，转出来的
 *      三产物与 CLI `--track N` 逐字节相同（列得出来却转不出、或两端转出不同谱，
 *      都是用户会撞上的缺陷）。
 *
 * 归一只有三处，各有成因、逐条写在函数注释里：
 *   1. 文本谱前言 3 行（CLI 印 `共提取 N 个音符 (division=…, 拍号=…)`，网页不印）；
 *   2. HTML 标题（CLI 取文件基名，网页取传入标题）；
 *   3. HTML meta 的「手动指定 X」措辞（CLI 印用户原参数 `--key C#` / `--key am`，
 *      网页印规范化后的调名 `Db` / `A小调`；谱面本身由 (音级, 大小调, 升降号侧)
 *      决定，实测 `<fifths>` 两边相同——这是措辞，不是谱面分叉）。
 * 轨名的终端转义形态（v1.325.0 起核过）：名字里含 `\` `"` 或 C0/DEL 字节时，
 * CLI 走 `escapeForTerminal(name, 40)`（终端必须可见化），网页 `track_list`
 * 给 JSON 原串（`jsonEscape` 把 C0/DEL 折成 \u00XX，JSON.parse 后还原，
 * DOM 用 textContent 原样显示）。两者是同一份名字的两种呈现形态，因此判据
 * 用 `expectedTerminalName()` 独立镜像 escapeForTerminal 逐条核对，不再以
 * 「按成因未核」放过——含转义字符的轨名也能被真实查出错字/漏转义。
 *
 * 用法：node tests/check_html_controls.mjs [--self-test] [--exe <path>] [--page <path>]
 * 退出码非 0 即失败，可直接用于 CI。
 */
import { createRequire } from 'node:module';
import { readFileSync, readdirSync, existsSync, mkdtempSync, rmSync } from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
// --page 是取证入口（负向验证要能喂一份改坏的页面副本，而不去动仓库里的文件）；
// 正常跑一律读 docs/index.html。与 --exe 同类。
const PAGE = process.argv.includes('--page')
  ? path.resolve(process.argv[process.argv.indexOf('--page') + 1])
  : path.join(ROOT, 'docs', 'index.html');
const FIX = path.join(ROOT, 'tests', 'fixtures');
const WASM_JS = path.join(ROOT, 'docs', 'wasm', 'midi2jianpu.js');

const MIN_PIECES = 16;          // 控件矩阵取样素材下限（每 8 份取 1 份）
const MIN_GROUPS = 70;          // 控件矩阵组数下限（28 调 + 12 宫音 + 4+11+5+4 档 + 6 复选框）
const MIN_COMPARISONS = 1100;   // A 组实比对数下限（70 × 16 = 1120）
const MIN_KEY_COVERAGE = 28;    // E 组：页面调性档下限（14 大调 + 14 小调，有字形的标准调全集）
const MIN_TRACK_PIECES = 130;   // D 组素材下限（顶层全部）
const MIN_TRACK_RENDERS = 150;  // D 组逐轨出谱比对下限（实测 173）
const DEFAULT_PIECES = 4;       // B 组端到端取样份数

const PRODUCTS = ['文本谱', 'HTML', 'MusicXML'];
const PREAMBLE = /^共提取 (\d+) 个音符 \(division=(\d+), 拍号=(.+)\) \((.+)\)$/;
const META_RE = /手动指定 [^\s｜<>()]{1,16}/g;

// ==================== 纯函数区（--self-test 只跑这一区，不需要产物） ====================

/** 行尾归一：网页恒 LF，CLI 落盘在 Windows 是 CRLF。 */
export function toLf(buf) {
  return buf.toString('utf8').replace(/\r\n/g, '\n');
}

/** 剥 CLI 文本谱前言 3 行；形状不对返回 null（不许「剥几行算几行」）。 */
export function stripPreamble(text) {
  const lines = text.split('\n');
  if (lines.length < 4 || lines[0] !== '' || lines[2] !== '') return null;
  if (!PREAMBLE.test(lines[1])) return null;
  return lines.slice(3).join('\n');
}

/**
 * HTML 归一：标题 + 「手动指定 X」措辞。
 * 返回 { text, metaHits }——metaHits 让调用方知道这条归一是否真的只发生在一处。
 */
export function normalizeHtml(text, stem) {
  let out = text.replace(/<title>[\s\S]*?<\/title>/, '<title>' + stem + '</title>');
  const hits = out.match(META_RE) || [];
  if (hits.length) out = out.replace(META_RE, '手动指定 <归一>');
  return { text: out, metaHits: hits.length };
}

/** 首个差异位置；相等返回 null。 */
export function firstDiff(a, b) {
  if (a === b) return null;
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++)
    if (a[i] !== b[i]) return { at: i, cli: a.slice(i, i + 60), web: b.slice(i, i + 60) };
  return { at: n, cli: a.slice(n, n + 60), web: b.slice(n, n + 60) };
}

/** 从页面读 `<select id="…">` 的全部 option：返回 Map<id, [{value,label}]>。 */
export function parseSelects(html) {
  const out = new Map();
  const sre = /<select\b([^>]*)>([\s\S]*?)<\/select>/g;
  let s;
  while ((s = sre.exec(html))) {
    const im = /\bid="([A-Za-z0-9_-]+)"/.exec(s[1] || '');
    if (!im) { out.set('<无 id 的 select>', []); continue; }
    const opts = [];
    const ore = /<option\b([^>]*)>([\s\S]*?)<\/option>/g;
    let o;
    while ((o = ore.exec(s[2]))) {
      const vm = /\bvalue="([^"]*)"/.exec(o[1] || '');
      // 标签里可能嵌 <code> 之类：只取纯文本，去掉残余标签再 trim。
      const label = o[2].replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim();
      opts.push({ value: vm ? vm[1] : '', label });
    }
    out.set(im[1], opts);
  }
  return out;
}

/** 从页面读复选框：返回 [{id, checked}]。 */
export function parseCheckboxes(html) {
  const out = [];
  const re = /<input\b([^>]*)>/g;
  let m;
  while ((m = re.exec(html))) {
    const attrs = m[1] || '';
    if (!/\btype="checkbox"/.test(attrs)) continue;
    const im = /\bid="([A-Za-z0-9_-]+)"/.exec(attrs);
    if (!im) { out.push({ id: '<无 id 的 checkbox>', checked: false }); continue; }
    out.push({ id: im[1], checked: /\bchecked\b/.test(attrs) });
  }
  return out;
}

// 控件登记表：id -> 页面侧的默认值 / CLI 等价写法 / WASM setter。
// 这里每一行都是「契约」：新增控件必须在这里登记，否则 completeness 报红。
const DEFAULT_VALUE = {
  key: '-1:1', gong: '-1:99', track: '-1', softPedal: '0.7',
  transpose: '0', bars: '0', pickup: '-1',
};
const DEFAULT_CHECKED = {
  usePentatonic: true, quantize: true, barNumbers: false,
  keyChanges: true, useDynamics: true, useMidiLyrics: true,
};
const DEFAULT_WHY = {
  key: '自动识别 = 不给 --key', gong: '自动 = 不给 --gong', track: '全部轨 = 不给 --track',
  softPedal: '0.7 = 不给 --soft-pedal-scale（CLI 默认 0.7）',
  transpose: '0 = 不给 --transpose', bars: '0（自动）= 不给 --bars', pickup: '-1（自动）= 不给 --pickup',
  usePentatonic: '勾选 = 不给 --no-pentatonic', quantize: '勾选 = 不给 --no-quantize',
  barNumbers: '不勾 = 不给 --bar-numbers', keyChanges: '勾选 = 不给 --no-key-changes',
  useDynamics: '勾选 = 不给 --no-dynamics', useMidiLyrics: '勾选 = 不给 --no-midi-lyrics',
};

/** 调性下拉的标签 -> CLI 写法：「1=C」→C，「a 小调（1=C）」→Am，「eb 小调（1=Gb）」→Ebm。 */
export function keyNameOf(label) {
  let m = /^1=(.+)$/.exec(label);
  if (m) return m[1];
  m = /^([a-g](?:#|b)?)\s*小调/.exec(label);
  if (m) return m[1][0].toUpperCase() + m[1].slice(1) + 'm';
  return null;
}

/** 页面控件取值 -> 等价 CLI 参数。返回 null 表示这档在 CLI 里没有写法（记未核）。 */
export function cliArgsFor(id, value, label) {
  switch (id) {
    case 'usePentatonic': return value ? [] : ['--no-pentatonic'];
    case 'quantize': return value ? [] : ['--no-quantize'];
    case 'barNumbers': return value ? ['--bar-numbers'] : [];
    case 'keyChanges': return value ? [] : ['--no-key-changes'];
    case 'useDynamics': return value ? [] : ['--no-dynamics'];
    case 'useMidiLyrics': return value ? [] : ['--no-midi-lyrics'];
    case 'softPedal': {
      // 页面的「关闭」是 0，与 CLI 的 --no-soft-pedal 同一语义（midifile.cpp 里
      // scale <= 0 视为完全关闭，连事件计数都归零）。写成 --soft-pedal-scale 0
      // 也能得到同一结果，但那是「碰巧」，用显式开关更能钉住语义。
      const v = parseFloat(value);
      return v === 0 ? ['--no-soft-pedal'] : ['--soft-pedal-scale', String(v)];
    }
    case 'transpose': { const n = parseInt(value, 10); return n === 0 ? [] : ['--transpose', String(n)]; }
    case 'bars': { const n = parseInt(value, 10); return n === 0 ? [] : ['--bars', String(n)]; }
    case 'pickup': {
      const n = parseInt(value, 10);
      if (n < 0) return [];
      return n === 0 ? ['--no-pickup'] : ['--pickup', String(n)];
    }
    case 'gong': return ['--gong', label];
    case 'key': { const name = keyNameOf(label); return name === null ? null : ['--key', name]; }
    default: return null;
  }
}

/** 页面控件取值 -> WASM setter 调用（`key` 不在这里：它是每次渲染的入参）。 */
export function applyControl(mod, id, value) {
  switch (id) {
    case 'usePentatonic': return mod._midi2jianpu_set_use_pentatonic(value ? 1 : 0);
    case 'quantize': return mod._midi2jianpu_set_quantize(value ? 1 : 0);
    case 'barNumbers': return mod._midi2jianpu_set_bar_numbers(value ? 1 : 0);
    case 'keyChanges': return mod._midi2jianpu_set_key_changes(value ? 1 : 0);
    case 'useDynamics': return mod._midi2jianpu_set_use_dynamics(value ? 1 : 0);
    case 'useMidiLyrics': return mod._midi2jianpu_set_use_midi_lyrics(value ? 1 : 0);
    case 'softPedal': return mod._midi2jianpu_set_soft_pedal_scale(parseFloat(value));
    case 'transpose': return mod._midi2jianpu_set_transpose(parseInt(value, 10));
    case 'bars': return mod._midi2jianpu_set_bars(parseInt(value, 10));
    case 'pickup': return mod._midi2jianpu_set_pickup(parseInt(value, 10));
    case 'gong': { const v = String(value).split(':'); return mod._midi2jianpu_set_gong(Number(v[0]), Number(v[1])); }
    default: return undefined;
  }
}

/**
 * A 组的待比组表：从页面读出「非默认档」的每一个取值。
 * 默认档不在这里比——它由 B 组（静态 + 端到端）与 check_wasm_parity.mjs 的全默认跑
 * 负责，避免同一件事两处记账（#18 一计数器一成因）。
 */
export function controlGroups(html) {
  const sel = parseSelects(html);
  const groups = [];
  for (const o of sel.get('key') || [])
    if (/^\d+:/.test(o.value)) groups.push({ id: 'key', value: o.value, label: o.label });
  for (const o of sel.get('gong') || [])
    if (/^\d+:/.test(o.value)) groups.push({ id: 'gong', value: o.value, label: o.label });
  for (const id of ['softPedal', 'transpose', 'bars', 'pickup'])
    for (const o of sel.get(id) || []) {
      if (o.value === DEFAULT_VALUE[id]) continue;
      groups.push({ id, value: o.value, label: o.label });
    }
  // 复选框测「与默认相反」的那一侧（默认那一侧在 B 组）
  for (const cb of parseCheckboxes(html))
    groups.push({ id: cb.id, value: !cb.checked, label: !cb.checked ? '勾选' : '取消勾选' });
  return groups;
}

/** B1：页面默认态必须等于「不给开关」那一侧。返回问题列表（空 = 通过）。 */
export function defaultStateErrors(html) {
  const errs = [];
  const sel = parseSelects(html);
  for (const [id, want] of Object.entries(DEFAULT_VALUE)) {
    const opts = sel.get(id);
    if (!opts || !opts.length) { errs.push(`页面缺下拉 #${id}`); continue; }
    // <select> 的默认值 = 第一个 option（浏览器语义；没有 selected 时选第一项）
    const got = opts[0].value;
    if (got !== want) errs.push(`#${id} 默认值是 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}（${DEFAULT_WHY[id]}）`);
  }
  const cbs = parseCheckboxes(html);
  for (const [id, want] of Object.entries(DEFAULT_CHECKED)) {
    const cb = cbs.find((x) => x.id === id);
    if (!cb) { errs.push(`页面缺复选框 #${id}`); continue; }
    if (cb.checked !== want) errs.push(`#${id} 默认${cb.checked ? '勾选' : '未勾选'}，应为${want ? '勾选' : '未勾选'}（${DEFAULT_WHY[id]}）`);
  }
  return errs;
}

/** C：页面里出现、登记表里没有的控件。返回 [{id, kind}]。 */
export function unregisteredControls(html) {
  const known = new Set([...Object.keys(DEFAULT_VALUE), ...Object.keys(DEFAULT_CHECKED)]);
  const out = [];
  for (const id of parseSelects(html).keys()) if (!known.has(id)) out.push({ id, kind: 'select' });
  for (const cb of parseCheckboxes(html)) if (!known.has(cb.id)) out.push({ id: cb.id, kind: 'checkbox' });
  return out;
}

/** CLI --list-tracks 的两种行形态 -> [{i,name,notes}]。 */
// 所有「有字形的标准调」：五度圈 f = -6..+7（f=-7 要 Cb，本工具调名表只有 12 个
// 音级各一个字形，Cb 写不出来）。这张表在守卫里手写，不引用产品表（#70）；
// 顺序就是五度圈顺序，降号侧在前。
export const STD_MAJOR = ['Gb', 'Db', 'Ab', 'Eb', 'Bb', 'F', 'C', 'G', 'D', 'A', 'E', 'B', 'F#', 'C#'];
export const STD_MINOR = ['eb', 'bb', 'f', 'c', 'g', 'd', 'a', 'e', 'b', 'f#', 'c#', 'g#', 'd#', 'a#'];

// 音名 -> 音级。同一音级两种写法都收，用来判「档的标签与档的取值是不是同一个音」。
// 含理论上合法、但本工具调名表没有字形的写法（Cb / Fb / E# / B#）：它们要走到
// 「不在标准调全集里」那条，而不是被当成拼错（两条错的性质不同）。
export const NAME_PC = {
  C: 0, 'C#': 1, Db: 1, D: 2, 'D#': 3, Eb: 3, E: 4, Fb: 4, 'E#': 4, F: 5,
  'F#': 6, Gb: 6, G: 7, 'G#': 8, Ab: 8, A: 9, 'A#': 10, Bb: 10, B: 11,
  Cb: 11, 'B#': 0,
};

/**
 * E 组：页面调性下拉的档位集合必须正好是「有字形的标准调全集」。
 *
 * 四条：① 缺一档报红并点名（用户选不到 Db 大调就是这条能抓到的真实问题）；
 * ② 多一档也报（页面出现 Cb / 非标准写法说明有人手改且没登记）；
 * ③ 标签名与 value 的音级必须自洽（「1=Db」配 value `3:1:-5` 是同一页两个调）；
 * ④ 同一音级两个写法时两档的调号侧必须不同（都写 -5 等于有一档是摆设）。
 * A 组（逐字节 vs CLI 同名写法）覆盖得了 ③，但它是产物比对、只跑 16 份取样；
 * 这四条是静态的，能精确点名，且缺档这类问题 A 组看不见（少一组就是少一组）。
 */
export function keyCoverageErrors(html) {
  const errs = [];
  const sel = parseSelects(html);
  const major = [];
  const minor = [];
  for (const o of sel.get('key') || []) {
    if (o.value === '-1:1') continue;              // 自动识别不是调，不参与集合
    const v = String(o.value).split(':');
    const isMajor = v[1] === '1';
    const name = keyNameOf(o.label);
    if (name === null) { errs.push(`调性档「${o.label}」的标签读不出调名（形状变了？）`); continue; }
    // 大调用 `1=X` 里的 X（Db / F#）；小调取标签首词的原样小写（eb / d#），与
    // STD_MINOR 同一口径，别把 Ebm 的 m 带进集合比对。
    const shown = isMajor ? name : name[0].toLowerCase() + name.slice(1).replace(/m$/, '');
    const base = shown[0].toUpperCase() + shown.slice(1);
    const pcOfName = NAME_PC[base];
    if (pcOfName === undefined) { errs.push(`调性档「${o.label}」的主音名 ${base} 不是合法音名`); continue; }
    if (pcOfName !== Number(v[0]))
      errs.push(`调性档「${o.label}」标着 ${base}（音级 ${pcOfName}）却传音级 ${v[0]}`);
    (isMajor ? major : minor).push({ name: shown, value: o.value, label: o.label, hint: v.length > 2 ? Number(v[2]) : 99 });
  }

  for (const n of STD_MAJOR) if (!major.some((o) => o.name === n)) errs.push(`缺大调档 1=${n}：这个调有标准调号，但页面选不到`);
  for (const n of STD_MINOR) if (!minor.some((o) => o.name === n)) errs.push(`缺小调档 ${n} 小调：这个调有标准调号，但页面选不到`);
  for (const o of major) if (!STD_MAJOR.includes(o.name)) errs.push(`大调档 1=${o.name} 不在标准调全集里：要么是笔误，要么该登记成因`);
  for (const o of minor) if (!STD_MINOR.includes(o.name)) errs.push(`小调档 ${o.name} 不在标准调全集里：要么是笔误，要么该登记成因`);

  // 同音级两档（升号侧 / 降号侧）各自要有一个不同的调号侧
  for (const [group, tag] of [[major, '大调'], [minor, '小调']]) {
    const byPc = new Map();
    for (const o of group) {
      const pc = Number(String(o.value).split(':')[0]);
      byPc.set(pc, [...(byPc.get(pc) || []), o]);
    }
    for (const [pc, list] of byPc) {
      if (list.length === 1) continue;
      if (list.length > 2) { errs.push(`音级 ${pc} 有 ${list.length} 个${tag}档：一个音级最多两个写法（升号侧 / 降号侧）`); continue; }
      const a = list[0].hint;
      const b = list[1].hint;
      if (a === 99 || b === 99)
        errs.push(`音级 ${pc} 的两个${tag}档「${list[0].label}」「${list[1].label}」有一档没写调号侧（留成自动查表）：两档都要显式，否则判不出是不是同一侧`);
      else if (a === b)
        errs.push(`音级 ${pc} 的两个${tag}档「${list[0].label}」「${list[1].label}」调号侧都是 ${a}：至少一档是摆设`);
    }
  }
  return errs;
}

/** 从页面读轨道下拉的每一档（D 组用）。 */
export function parseTrackList(text) {
  const out = [];
  // 纯鼓轨印「鼓轨 (跳过 N 鼓件音)」（不印旋律音数），其余印「旋律 N 音」。
  const re = /^\s+#(\d+)(?:\s+"((?:[^"\\]|\\.)*)")?\s+(?:鼓轨 \(跳过 (\d+) 鼓件音\)|旋律 (\d+) 音)/gm;
  let m;
  while ((m = re.exec(text)))
    out.push({ i: +m[1], name: m[2] || '', notes: m[4] !== undefined ? +m[4] : 0 });
  return out;
}

/**
 * 轨名比对：CLI 用 escapeForTerminal(name, 40) 截到 40 个码位并补「…」，
 * 网页给全名。两边比的是同一份名字，只是终端表有长度上限——超长的按
 * 「前 40 码位 + …」比，且必须真的带省略号（没带说明 CLI 没截，形态变了）。
 * 返回 {ok} 或 {why}。
 */
export function compareTrackName(cliName, webName) {
  const cps = Array.from(webName);
  if (cps.length > 40) {
    const want = cps.slice(0, 40).join('') + '…';
    if (cliName !== want) return { why: `超长轨名的截断形态不符（CLI=${JSON.stringify(cliName)}）` };
    return { ok: true, truncated: true };
  }
  if (cliName !== webName) return { why: `轨名不同（CLI=${JSON.stringify(cliName)} 网页=${JSON.stringify(webName)}）` };
  return { ok: true, truncated: false };
}

/** 轨名是否需要终端转义（含 \ " 或 C0/DEL 字节）——与 CLI 的 escapeForTerminal 同判据。 */
export function nameNeedsEscape(name) {
  for (const ch of Array.from(name)) {
    const cp = ch.codePointAt(0);
    if (ch === '\\' || ch === '"' || cp < 0x20 || cp === 0x7f) return true;
  }
  return false;
}

/**
 * 网页 track_list 的原串 -> CLI --list-tracks 的终端显示形态（v1.325.0）。
 * 独立镜像 src/notation.cpp 的 truncateUtf8Chars(maxChars) + escapeForTerminal：
 * 先按码点截断（留 …），再转义 \ " \n \r \t 与其余 C0/DEL（\xNN）。
 * 这样含转义字符的轨名不必「按成因未核」，可直接逐条对账。
 */
export function expectedTerminalName(webName, maxChars = 40) {
  const cps = Array.from(webName);
  const cut = maxChars > 0 && cps.length > maxChars;
  const src = cut ? cps.slice(0, maxChars).join('') : webName;
  let out = '';
  for (const ch of src) {
    const cp = ch.codePointAt(0);
    if (ch === '\\') out += '\\\\';
    else if (ch === '"') out += '\\"';
    else if (ch === '\n') out += '\\n';
    else if (ch === '\r') out += '\\r';
    else if (ch === '\t') out += '\\t';
    else if (cp < 0x20 || cp === 0x7f)
      out += '\\x' + cp.toString(16).padStart(2, '0');
    else out += ch;
  }
  return cut ? out + '…' : out;
}

// ==================== 运行区 ====================

function defaultExe() {
  const win = path.join(ROOT, 'build', 'midi2jianpu.exe');
  if (existsSync(win)) return win;
  return path.join(ROOT, 'build', 'midi2jianpu');
}

/** 素材取样：每 8 份取 1 份，确定性、不手工登记。 */
function samplePieces() {
  const all = readdirSync(FIX).filter((f) => /\.mid$/i.test(f)).sort();
  return all.filter((_, i) => i % 8 === 0).slice(0, MIN_PIECES);
}

function reset(mod) {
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
  mod._midi2jianpu_set_key_spelling(99);
  const n = mod.lengthBytesUTF8('') + 1;
  const p = mod._malloc(n);
  mod.stringToUTF8('', p, n);
  mod._midi2jianpu_set_lyrics(p);
  mod._free(p);
}

function putStr(mod, fn, s) {
  const n = mod.lengthBytesUTF8(s) + 1;
  const p = mod._malloc(n);
  mod.stringToUTF8(s, p, n);
  fn(p);
  mod._free(p);
}

/** 网页侧渲染一份素材的三产物。keyPc/keyMajor 是渲染入参（与 callWasm 同形）。 */
function wasmRender(mod, midi, stem, keyPc, keyMajor) {
  const p = mod._malloc(midi.length);
  mod.HEAPU8.set(midi, p);
  putStr(mod, mod._midi2jianpu_set_title, stem);
  const out = {};
  const fns = { 文本谱: 'midi2jianpu_parse', HTML: 'midi2jianpu_html', MusicXML: 'midi2jianpu_musicxml' };
  for (const [name, fn] of Object.entries(fns)) {
    mod['_' + fn](p, midi.length, keyPc, keyMajor);
    const n = mod._midi2jianpu_result_len();
    const q = mod._malloc(n + 1);
    mod._midi2jianpu_copy_result(q, n + 1);
    out[name] = toLf(Buffer.from(mod.UTF8ToString(q), 'utf8'));
    mod._free(q);
  }
  mod._free(p);
  return out;
}

/** CLI 侧渲染一份素材的三产物（写到临时目录再读回，与真实用法同一条路径）。 */
function cliRender(exe, tmp, abs, stem, args) {
  const files = {
    文本谱: path.join(tmp, stem + '.txt'),
    HTML: path.join(tmp, stem + '.html'),
    MusicXML: path.join(tmp, stem + '.xml'),
  };
  const r = spawnSync(exe, [abs, '--output', files.文本谱, '--html', files.HTML, '--musicxml', files.MusicXML, ...args],
                      { cwd: tmp, encoding: 'utf8' });
  if (r.status !== 0) return { status: r.status, stderr: (r.stderr || '').slice(0, 200) };
  const out = {};
  for (const k of PRODUCTS) out[k] = toLf(readFileSync(files[k]));
  return { status: 0, out };
}

/**
 * 三产物归一并比对；返回第一处差异（含产物名）或 null。
 *
 * 两侧都要走同一条归一：「手动指定 X」在 CLI 侧印的是用户原参数（--key C#），
 * 在网页侧印的是规范化后的调名（Db），两边各自不同但都是**同一个调**——
 * 所以两侧都替换成同一个占位符。替换前先对齐「处数」，一侧有、另一侧没有
 * 说明这条归一本身失效了（措辞变了 / 提示丢了），必须报出来而不是折掉（#57）。
 */
function compareProducts(cliOut, webOut, stem) {
  const c = {};
  const w = {};
  const cMeta = {};
  const wMeta = {};
  for (const k of PRODUCTS) {
    if (k === '文本谱') {
      // 前言整段（含「(自动猜测) / (手动指定 C)」那一组）是 CLI 独有的，网页不印；
      // 所以文本谱只做剥前言、不做措辞归一（归一HTML 的正则不该碰正文）。
      c[k] = stripPreamble(cliOut[k]) ?? cliOut[k];
      w[k] = stripPreamble(webOut[k]) ?? webOut[k];
      cMeta[k] = 0;
      wMeta[k] = 0;
      continue;
    }
    const nc = normalizeHtml(cliOut[k], stem);
    const nw = normalizeHtml(webOut[k], stem);
    if (k === 'HTML') {
      c[k] = nc.text;
      w[k] = nw.text;
      cMeta[k] = nc.metaHits;
      wMeta[k] = nw.metaHits;
    } else {
      c[k] = cliOut[k];
      w[k] = webOut[k];
      cMeta[k] = 0;
      wMeta[k] = 0;
    }
  }
  for (const k of PRODUCTS) {
    if (cMeta[k] !== wMeta[k])
      return { product: k, shape: `「手动指定」处数 CLI=${cMeta[k]} 网页=${wMeta[k]}` };
    const d = firstDiff(c[k], w[k]);
    if (d) return { product: k, ...d };
  }
  return null;
}

async function fullAudit() {
  const exe = process.argv.includes('--exe')
    ? process.argv[process.argv.indexOf('--exe') + 1]
    : defaultExe();
  if (!existsSync(exe)) { console.log(`  [FAIL] 找不到 CLI：${exe}`); return 1; }

  const page = readFileSync(PAGE, 'utf8');
  const mod = await createRequire(import.meta.url)(WASM_JS)({ locateFile: (f) => path.join(path.dirname(WASM_JS), f) });
  const tmp = mkdtempSync(path.join(os.tmpdir(), 'm2j_ctl_'));
  let errs = 0;
  const fail = (m) => { console.log('  [FAIL] ' + m); errs++; };

  // ---- C. 控件登记完备（先做：后面所有分组都依赖它） ----
  const unreg = unregisteredControls(page);
  const nSelects = parseSelects(page).size;
  const nChecks = parseCheckboxes(page).length;
  if (nSelects === 0 || nChecks === 0) fail('页面里读不到控件（形状变了？）');
  for (const u of unreg) fail(`页面新增了未登记的控件 ${u.kind} #${u.id}：请在登记表里补上等价 CLI 写法（或说明为何没有）`);

  // ---- B1. 默认态静态断言 ----
  for (const e of defaultStateErrors(page)) fail('默认态：' + e);

  const pieces = samplePieces();
  if (pieces.length === 0) fail('素材清单为空：本次未核');
  if (pieces.length > 0 && pieces.length < MIN_PIECES) fail(`取样素材只有 ${pieces.length} 份（下限 ${MIN_PIECES}）`);

  // ---- B2. 默认态端到端：页面默认值 vs CLI 不带开关 ----
  let defCompared = 0;
  for (const f of pieces.slice(0, DEFAULT_PIECES)) {
    const abs = path.join(FIX, f);
    const stem = f.replace(/\.mid$/i, '');
    reset(mod);
    for (const [id, v] of Object.entries(DEFAULT_VALUE)) if (id !== 'key' && id !== 'track') applyControl(mod, id, v);
    for (const [id, v] of Object.entries(DEFAULT_CHECKED)) applyControl(mod, id, v ? 1 : 0);
    const w = wasmRender(mod, readFileSync(abs), stem, -1, 1);
    const c = cliRender(exe, tmp, abs, stem, []);
    if (c.status !== 0) { fail(`默认态端到端 ${f}: CLI rc=${c.status}`); continue; }
    const d = compareProducts(c.out, w, stem);
    if (d) fail(`默认态端到端 ${f}: ${d.product} 第 ${d.at} 字符起不同 CLI=${JSON.stringify(d.cli)} 网页=${JSON.stringify(d.web)}`);
    else defCompared++;
  }
  if (defCompared === 0) fail('默认态端到端一份都没比过：本次未核');

  // ---- E. 调性档完备性（静态：缺档 / 多档 / 标签与取值不符 / 同音级双档调号相同） ----
  const keyErrs = keyCoverageErrors(page);
  for (const e of keyErrs) fail('调性档：' + e);
  const keyOpts = (parseSelects(page).get('key') || []).filter((o) => /^\d+:/.test(o.value));
  if (keyOpts.length < MIN_KEY_COVERAGE)
    fail(`页面调性档只有 ${keyOpts.length} 个（下限 ${MIN_KEY_COVERAGE}）：有标准调选不到了`);

  // ---- A. 控件取值矩阵 ----
  const groups = controlGroups(page);
  if (groups.length < MIN_GROUPS) fail(`控件组只有 ${groups.length} 组（下限 ${MIN_GROUPS}）：页面被删选项了？`);
  let compared = 0;
  const residuals = [];
  const skipped = [];
  for (const g of groups) {
    const cargs = cliArgsFor(g.id, g.value, g.label);
    if (cargs === null) { skipped.push({ g, why: 'CLI 无等价写法' }); continue; }
    for (const f of pieces) {
      const abs = path.join(FIX, f);
      const stem = f.replace(/\.mid$/i, '');
      const midi = readFileSync(abs);
      reset(mod);
      let keyPc = -1;
      let keyMajor = 1;
      if (g.id === 'key') {
        const v = String(g.value).split(':');
        keyPc = Number(v[0]);
        keyMajor = Number(v[1]);
        if (v.length > 2) mod._midi2jianpu_set_key_spelling(Number(v[2]));
        else mod._midi2jianpu_set_key_spelling(99);
      } else {
        applyControl(mod, g.id, g.value);
      }
      const w = wasmRender(mod, midi, stem, keyPc, keyMajor);
      const c = cliRender(exe, tmp, abs, stem, cargs);
      if (c.status !== 0) { skipped.push({ g, f, why: `CLI rc=${c.status}` }); continue; }
      const d = compareProducts(c.out, w, stem);
      if (d) residuals.push({ g, f, ...d });
      else compared++;
    }
  }

  // ---- D. 轨道下拉 ----
  const allPieces = readdirSync(FIX).filter((f) => /\.mid$/i.test(f)).sort();
  let listPieces = 0;
  let listBad = 0;
  let renders = 0;
  let renderBad = 0;
  let renderRefused = 0;
  let nameTruncated = 0;
  let escapeVerified = 0;
  const dBad = [];
  for (const f of allPieces) {
    const abs = path.join(FIX, f);
    const stem = f.replace(/\.mid$/i, '');
    const midi = readFileSync(abs);
    const p = mod._malloc(midi.length);
    mod.HEAPU8.set(midi, p);
    const sp = mod._midi2jianpu_track_list(p, midi.length);
    const jtxt = sp ? mod.UTF8ToString(sp) : '';
    mod._free(p);
    let tracks = null;
    try { tracks = JSON.parse(jtxt); } catch (e) { tracks = null; }
    const cli = spawnSync(exe, [abs, '--list-tracks'], { encoding: 'utf8' });
    if (!tracks || cli.status !== 0) { dBad.push({ f, why: '列表读不到' }); listBad++; continue; }
    const cliText = toLf(Buffer.from(cli.stdout || '', 'utf8'));
    const head = /轨道列表 \(format (\d+), 共 (\d+) 轨\)/.exec(cliText);
    const cliTracks = parseTrackList(cliText);
    const diffs = [];
    if (!head) diffs.push('CLI 表头形状不符');
    else if (+head[2] !== tracks.length) diffs.push(`轨数 CLI=${head[2]} 网页=${tracks.length}`);
    if (cliTracks.length !== tracks.length) diffs.push(`行数 CLI=${cliTracks.length} 网页=${tracks.length}`);
    for (const t of tracks) {
      const c = cliTracks.find((x) => x.i === t.i);
      if (!c) { diffs.push(`轨 #${t.i} 网页列了 CLI 没列`); continue; }
      if (c.notes !== (t.notes || 0)) diffs.push(`#${t.i} 旋律音数 CLI=${c.notes} 网页=${t.notes || 0}`);
      const name = t.name || '';
      const wantName = expectedTerminalName(name, 40);
      if (c.name !== wantName)
        diffs.push(`#${t.i} 轨名不符（CLI=${JSON.stringify(c.name)} 期望=${JSON.stringify(wantName)} 网页=${JSON.stringify(name)}）`);
      else if (Array.from(name).length > 40) nameTruncated++;
      if (nameNeedsEscape(name)) escapeVerified++;
    }
    for (const c of cliTracks) if (!tracks.find((x) => x.i === c.i)) diffs.push(`轨 #${c.i} CLI 列了 网页没列`);
    if (diffs.length) { listBad++; if (dBad.length < 12) dBad.push({ f, diffs }); }
    else listPieces++;

    // 列表里的每一轨都要真的能转出谱，且两端同一份
    for (const t of tracks) {
      const c = cliRender(exe, tmp, abs, stem + '.t' + t.i, ['--track', String(t.i)]);
      reset(mod);
      mod._midi2jianpu_set_track(t.i);
      const w = wasmRender(mod, midi, stem, -1, 1);
      if (c.status !== 0) {
        // CLI 拒绝（空轨 / 无旋律）：网页也必须不给出谱面，否则「选了却得到别的谱」
        const webText = w.文本谱;
        const webEmpty = webText.includes('未提取到音符') || webText.includes('错误') || !webText.trim();
        if (!webEmpty) {
          renderBad++;
          if (dBad.length < 12) dBad.push({ f, why: `轨 #${t.i} CLI rc=${c.status} 但网页出了谱：${JSON.stringify(webText.slice(0, 80))}` });
        } else renderRefused++;
        continue;
      }
      const d = compareProducts(c.out, w, stem);
      if (d) renderBad++;
      else renders++;
    }
  }
  for (const b of dBad) fail(`轨道：${b.f} ${b.diffs ? '— ' + b.diffs.join('；') : b.why}`);
  if (dBad.length > 12) fail(`……另有 ${dBad.length - 12} 处轨道残差未列出`);
  if (listPieces === 0) fail('轨道列表一份都没核对过：本次未核');
  if (listPieces < MIN_TRACK_PIECES) fail(`轨道列表核过 ${listPieces} 份（下限 ${MIN_TRACK_PIECES}）`);
  if (renders < MIN_TRACK_RENDERS) fail(`逐轨出谱只比过 ${renders} 组（下限 ${MIN_TRACK_RENDERS}）`);
  if (listBad + renderBad > 0) fail(`轨道列表 / 逐轨出谱有 ${listBad + renderBad} 处不同：见上方点名`);

  // ---- v1.324.0（#137）弱起与量化的先后顺序：显式点名，不靠取样撞上 ----
  // 网页曾经在 quantizeTiming 之前设 pickupTicks，而 CLI 在量化之后设；
  // quantizeTiming 的「小节线归位」会读 barGridOf → effectivePickupTicks，
  // 顺序分叉让 midi_lyric_grace.mid 在 --pickup 1/2 下 CLI 印 -%%、网页不印。
  // A 组每 8 份取 1 份，这份素材未必选得中，故在此单独钉死三产物等价。
  // v1.347.0（#160）：两端一起改成「手动弱起先落量化」（归位要看到真实弱起
  // 网格），旧版 CLI 文本谱里的 -%% 碎尾消失——当时的「保留 -%% 占位」
  // 断言钉的是坏行为，反转成「不许再有」，parity 对比原样保留。
  {
    const f137 = 'midi_lyric_grace.mid';
    const abs137 = path.join(FIX, f137);
    const stem137 = f137.replace(/\.mid$/i, '');
    for (const beats of [1, 2]) {
      const tag = stem137 + '_pickup' + beats;
      const c137 = cliRender(defaultExe(), tmp, abs137, tag, ['--pickup', String(beats)]);
      reset(mod);
      mod._midi2jianpu_set_pickup(beats);
      const w137 = wasmRender(mod, readFileSync(abs137), stem137, -1, 1);
      const d137 = c137.status === 0 ? compareProducts(c137.out, w137, stem137) : null;
      if (d137)
        fail(`#160 弱起先落量化：pickup=${beats} × ${f137}: `
             + `${d137.product} 第 ${d137.at} 字符起不同 `
             + `CLI=${JSON.stringify(d137.cli)} 网页=${JSON.stringify(d137.web)}`);
      if (c137.status === 0 && c137.out['文本谱'].includes('-%%'))
        fail(`#160 弱起先落量化：pickup=${beats} × ${f137} CLI 文本谱不该再有 -%% 碎尾`);
    }
    reset(mod);
  }

  // ---- A 组的记账 ----
  if (compared === 0) fail('控件矩阵一份都没比过：本次未核');
  if (compared > 0 && compared < MIN_COMPARISONS) fail(`控件矩阵只比过 ${compared} 组（下限 ${MIN_COMPARISONS}）`);
  for (const r of residuals.slice(0, 12))
    fail(`${r.g.id}=${r.g.value}（${r.g.label}）× ${r.f}: ${r.product} 第 ${r.at} 字符起不同 ` +
         `CLI=${JSON.stringify(r.cli)} 网页=${JSON.stringify(r.web)}`);
  if (residuals.length > 12) fail(`……另有 ${residuals.length - 12} 处控件残差未列出`);
  for (const s of skipped.slice(0, 8)) fail(`${s.g.id}=${s.g.value} × ${s.f || '(全组)'}: 未核 —— ${s.why}`);

  if (errs === 0) {
    console.log(`网页控件层与 CLI 等价：${groups.length} 组控件取值 × ${pieces.length} 份素材 = ${compared} 组三产物逐字节相同` +
                `（默认态另比 ${defCompared} 份）；轨道列表 ${listPieces} 份 / 逐轨出谱 ${renders} 组也逐字节相同，` +
                `两端一致拒绝 ${renderRefused} 例，超长轨名按 40 码位截断比对 ${nameTruncated} 处，` +
                `转义形态轨名 ${escapeVerified} 处按 escapeForTerminal 口径逐条核过`);
  }
  rmSync(tmp, { recursive: true, force: true });
  return errs === 0 ? 0 : 1;
}

// ==================== 自测 ====================

function selfTest() {
  let fails = 0;
  let passes = 0;
  const ck = (cond, msg, extra) => {
    if (cond) { console.log(`  [PASS] ${msg}`); passes++; }
    else { console.log(`  [FAIL] ${msg}`); if (extra) console.log('         ' + String(extra).slice(0, 300)); fails++; }
  };
  const eq = (a, b) => JSON.stringify(a) === JSON.stringify(b);

  // --- 解析 ---
  const fake = `
    <select id="key"><option value="-1:1">自动识别</option><optgroup label="大调">
      <option value="0:1">1=C</option><option value="1:1">1=C#</option></optgroup></select>
    <select id="gong"><option value="-1:99">自动</option><option value="1:-5">Db</option></select>
    <select><option value="9">无 id</option></select>
    <input type="checkbox" id="quantize" checked title="x"><input id="barNumbers" type="checkbox">
    <input type="text" id="notACheckbox">
  `;
  const sel = parseSelects(fake);
  ck(eq([...sel.keys()], ['key', 'gong', '<无 id 的 select>']), 'parseSelects: 读出两个具名 select + 一个无 id 的（要报出来）', [...sel.keys()]);
  ck(eq(sel.get('key').map((o) => o.value), ['-1:1', '0:1', '1:1']), 'parseSelects: optgroup 里的 option 也读到');
  ck(eq(sel.get('key')[2].label, '1=C#'), 'parseSelects: 标签取纯文本');
  const cbs = parseCheckboxes(fake);
  ck(eq(cbs.map((x) => x.id), ['quantize', 'barNumbers']), 'parseCheckboxes: 只认 type=checkbox');
  ck(cbs[0].checked === true && cbs[1].checked === false, 'parseCheckboxes: checked 属性与顺序无关');

  // --- 标签 -> CLI 写法 ---
  ck(keyNameOf('1=C') === 'C', 'keyNameOf: 1=C -> C');
  ck(keyNameOf('1=F#') === 'F#', 'keyNameOf: 1=F# -> F#');
  ck(keyNameOf('a 小调（1=C）') === 'Am', 'keyNameOf: a 小调 -> Am（首字母大写，否则 CLI 只认小写侧）');
  ck(keyNameOf('eb 小调（1=Gb）') === 'Ebm', 'keyNameOf: eb 小调 -> Ebm');
  ck(keyNameOf('自动识别') === null, 'keyNameOf: 自动识别 无 CLI 写法');

  // --- CLI 参数折算 ---
  ck(eq(cliArgsFor('softPedal', '0.7', '弱奏 0.7（默认）'), ['--soft-pedal-scale', '0.7']), 'cliArgsFor: 软踏板 0.7 -> --soft-pedal-scale 0.7');
  ck(eq(cliArgsFor('softPedal', '0', '关闭'), ['--no-soft-pedal']), 'cliArgsFor: 软踏板 0 -> --no-soft-pedal（不是 scale 0）');
  ck(eq(cliArgsFor('pickup', '-1', '自动'), []), 'cliArgsFor: 弱起自动 -> 不带开关');
  ck(eq(cliArgsFor('pickup', '0', '无弱起'), ['--no-pickup']), 'cliArgsFor: 弱起 0 -> --no-pickup');
  ck(eq(cliArgsFor('pickup', '2', '2 拍'), ['--pickup', '2']), 'cliArgsFor: 弱起 2 -> --pickup 2');
  ck(eq(cliArgsFor('bars', '0', '自动'), []), 'cliArgsFor: 每行小节 0 -> 不带开关');
  ck(eq(cliArgsFor('transpose', '0', '不移调'), []), 'cliArgsFor: 移调 0 -> 不带开关');
  ck(eq(cliArgsFor('quantize', false, '取消勾选'), ['--no-quantize']), 'cliArgsFor: 取消量化 -> --no-quantize');
  ck(eq(cliArgsFor('barNumbers', true, '勾选'), ['--bar-numbers']), 'cliArgsFor: 勾选小节号 -> --bar-numbers');
  ck(cliArgsFor('track', '-1', '自动') === null, 'cliArgsFor: 轨道下拉无单值写法（由 D 组逐轨覆盖）');

  // --- 默认态与完备性（用合成页面，钉住判据本身的形状） ---
  const goodPage = `
    <select id="key"><option value="-1:1">自动识别</option></select>
    <select id="gong"><option value="-1:99">自动</option></select>
    <select id="track"><option value="-1">自动</option></select>
    <select id="softPedal"><option value="0.7">0.7</option></select>
    <select id="transpose"><option value="0">不移调</option></select>
    <select id="bars"><option value="0">自动</option></select>
    <select id="pickup"><option value="-1">自动</option></select>
    <input type="checkbox" id="usePentatonic" checked><input type="checkbox" id="quantize" checked>
    <input type="checkbox" id="barNumbers"><input type="checkbox" id="keyChanges" checked>
    <input type="checkbox" id="useDynamics" checked><input type="checkbox" id="useMidiLyrics" checked>
  `;
  ck(defaultStateErrors(goodPage).length === 0, 'defaultStateErrors: 全对的合成页面零问题', defaultStateErrors(goodPage));
  ck(unregisteredControls(goodPage).length === 0, 'unregisteredControls: 13 个登记过的控件都不报');
  const badPage = goodPage
    .replace('<option value="0">不移调</option>', '<option value="-12">低八度</option>')
    .replace('id="barNumbers">', 'id="barNumbers" checked>')
    + '<select id="volume"><option value="9">9</option></select><input type="checkbox" id="newBox" checked>';
  const derrs = defaultStateErrors(badPage);
  ck(derrs.some((e) => /#transpose/.test(e)), 'defaultStateErrors: 移调默认档被改会点名 #transpose', derrs);
  ck(derrs.some((e) => /#barNumbers/.test(e)), 'defaultStateErrors: 小节号默认勾选被改会点名 #barNumbers', derrs);
  ck(eq(unregisteredControls(badPage).map((x) => x.id).sort(), ['newBox', 'volume']), 'unregisteredControls: 新增的 select 与 checkbox 都报出来');
  ck(controlGroups(goodPage).filter((g) => g.id === 'transpose').length === 0,
     'controlGroups: 合成页面里只有默认档时不产生待比组（默认档归 B 组）');
  const twoPage = goodPage.replace('<option value="0.7">0.7</option>',
    '<option value="0.7">0.7</option><option value="0.5">0.5</option>');
  ck(eq(controlGroups(twoPage).filter((g) => g.id === 'softPedal').map((g) => g.value), ['0.5']),
     'controlGroups: 新增的 0.5 档进矩阵，默认档 0.7 不进');

  // --- E 组：调性档完备性 ---
  // 合成一份「有字形的标准调全集」页面，再逐项破坏，验判据点得出名字。
  const keySel = (majorRows, minorRows) =>
    '<select id="key"><option value="-1:1">自动识别</option>' +
    majorRows.map(([v, l]) => `<option value="${v}">${l}</option>`).join('') +
    minorRows.map(([v, l]) => `<option value="${v}">${l}</option>`).join('') + '</select>';
  const MAJOR_ROWS = [['6:1:-6', '1=Gb'], ['1:1:-5', '1=Db'], ['8:1', '1=Ab'], ['3:1', '1=Eb'],
    ['10:1', '1=Bb'], ['5:1', '1=F'], ['0:1', '1=C'], ['7:1', '1=G'], ['2:1', '1=D'],
    ['9:1', '1=A'], ['4:1', '1=E'], ['11:1', '1=B'], ['6:1:6', '1=F#'], ['1:1:7', '1=C#']];
  const MINOR_ROWS = [['3:0:-6', 'eb 小调（1=Gb）'], ['10:0:-5', 'bb 小调（1=Db）'],
    ['5:0', 'f 小调（1=Ab）'], ['0:0', 'c 小调（1=Eb）'], ['7:0', 'g 小调（1=Bb）'],
    ['2:0', 'd 小调（1=F）'], ['9:0', 'a 小调（1=C）'], ['4:0', 'e 小调（1=G）'],
    ['11:0', 'b 小调（1=D）'], ['6:0', 'f# 小调（1=A）'], ['1:0', 'c# 小调（1=E）'],
    ['8:0', 'g# 小调（1=B）'], ['3:0:6', 'd# 小调（1=F#）'], ['10:0:7', 'a# 小调（1=C#）']];
  const full = keyCoverageErrors(keySel(MAJOR_ROWS, MINOR_ROWS));
  ck(full.length === 0, 'keyCoverageErrors: 14 大 + 14 小全集的合成页面零问题', full);
  ck(keyCoverageErrors(readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8')).length === 0,
     'keyCoverageErrors: 仓库里那份 docs/index.html 的调性档是全的');
  const noDb = keyCoverageErrors(keySel(MAJOR_ROWS.filter(([v]) => v !== '1:1:-5'), MINOR_ROWS));
  ck(noDb.some((e) => /缺大调档 1=Db/.test(e)), 'keyCoverageErrors: 删掉 1=Db 要点名', noDb);
  const noA = keyCoverageErrors(keySel(MAJOR_ROWS, MINOR_ROWS.filter(([v]) => v !== '10:0:7')));
  ck(noA.some((e) => /缺小调档 a# 小调/.test(e)), 'keyCoverageErrors: 删掉 a# 小调要点名', noA);
  const extraCb = keyCoverageErrors(keySel([...MAJOR_ROWS, ['11:1:-7', '1=Cb']], MINOR_ROWS));
  ck(extraCb.some((e) => /1=Cb 不在标准调全集里/.test(e)), 'keyCoverageErrors: 多出的 1=Cb 要报', extraCb);
  const mism = keyCoverageErrors(keySel(MAJOR_ROWS.map(([v, l]) => (v === '1:1:-5' ? ['3:1:-5', l] : [v, l])), MINOR_ROWS));
  ck(mism.some((e) => /标着 Db（音级 1）却传音级 3/.test(e)), 'keyCoverageErrors: 标签 1=Db 配音级 3 要报', mism);
  const same = keyCoverageErrors(keySel(MAJOR_ROWS.map(([v, l]) => (v === '1:1:-5' ? ['1:1:7', l] : [v, l])), MINOR_ROWS));
  ck(same.some((e) => /调号侧都是 7/.test(e)), 'keyCoverageErrors: 1=Db 与 1=C# 同侧（都 +7）要报', same);
  const auto = keyCoverageErrors(keySel(MAJOR_ROWS.map(([v, l]) => (v === '6:1:6' ? ['6:1', l] : [v, l])), MINOR_ROWS));
  ck(auto.some((e) => /有一档没写调号侧/.test(e)), 'keyCoverageErrors: 同音级双档留一档自动要报', auto);
  ck(STD_MAJOR.length === 14 && STD_MINOR.length === 14, '标准调全集是 14 大 + 14 小（fifths -6..+7）');
  ck(MIN_KEY_COVERAGE === STD_MAJOR.length + STD_MINOR.length, '下限应等于标准调全集大小');

  // --- 归一 ---
  ck(firstDiff('abc', 'abc') === null, 'firstDiff: 相同返回 null');
  const d1 = firstDiff('abc', 'abd');
  ck(d1 && d1.at === 2, 'firstDiff: 相同前缀时定位到首个不同字符');
  const d2 = firstDiff('abc', 'ab');
  ck(d2 && d2.at === 2 && d2.cli === 'c', 'firstDiff: 长度不同也要定位（不用 slice 掩盖）');
  ck(stripPreamble('') === null, 'stripPreamble: 空串不当作前言');
  ck(stripPreamble('\n共提取 1 个音符 (division=480, 拍号=4/4) (自动猜测)\n\nX') === 'X',
     'stripPreamble: 真实前言剥掉三行');
  ck(stripPreamble('\n随便一行\n\nX') === null, 'stripPreamble: 第 2 行不是前言就返回 null（不硬剥）');
  const nh = normalizeHtml('<title>a.mid</title><div class="meta">手动指定 C# ｜ x</div>', 'b');
  ck(nh.text === '<title>b</title><div class="meta">手动指定 <归一> ｜ x</div>', 'normalizeHtml: 标题与「手动指定 X」各自归一（只吃名字，不吃空格/括号）', nh.text);
  ck(nh.metaHits === 1, 'normalizeHtml: 报出 meta 命中数（1 处）');
  ck(normalizeHtml('手动指定 A ｜ 手动指定 B', 'x').metaHits === 2, 'normalizeHtml: 两处也能数出来（调用方据此判未核）');

  // --- 轨道列表解析 ---
  const listText = '轨道列表 (format 1, 共 3 轨):\n' +
    '  #0  "Conductor"   旋律 0 音\n' +
    '  #1  "Vocal"   旋律 8 音   乐器: 钢琴\n' +
    '  #2  "Drums"   鼓轨 (跳过 192 鼓件音)   鼓件: 开镲 64, 底鼓 32\n';
  const lt = parseTrackList(listText);
  ck(eq(lt.map((x) => x.i), [0, 1, 2]), 'parseTrackList: 三行都读到');
  ck(lt[1].notes === 8 && lt[1].name === 'Vocal', 'parseTrackList: 旋律行取音数与轨名');
  ck(lt[2].notes === 0 && lt[2].name === 'Drums', 'parseTrackList: 纯鼓轨行（无「旋律」字段）也读到，音数记 0');
  ck(parseTrackList('  #0   旋律 3 音\n')[0].name === '', 'parseTrackList: 无轨名的行名字记空串');
  ck(nameNeedsEscape('普通名字') === false, 'nameNeedsEscape: 普通名字不需要转义');
  ck(nameNeedsEscape('a"b') === true && nameNeedsEscape('a\\b') === true, 'nameNeedsEscape: 引号与反斜杠需要转义');
  ck(nameNeedsEscape('a\u001bb') === true && nameNeedsEscape('a\u007fb') === true, 'nameNeedsEscape: C0 与 DEL 需要转义');
  const longName = '长'.repeat(45);
  ck(compareTrackName('长'.repeat(40) + '…', longName).truncated === true,
     'compareTrackName: 超长名字按前 40 码位 + … 比（CLI 终端表有长度上限）');
  ck(compareTrackName('长'.repeat(40), longName).why !== undefined,
     'compareTrackName: 超长名字少了省略号要报（说明截断形态变了）');
  ck(compareTrackName('Vocal', 'Vocal').ok === true && compareTrackName('Vocal', 'Vox').why !== undefined,
     'compareTrackName: 普通名字逐字比');
  ck(expectedTerminalName('Vocal') === 'Vocal',
     'expectedTerminalName: 普通名字原样');
  ck(expectedTerminalName('say "Q" \\ C:\\dir') === 'say \\"Q\\" \\\\ C:\\\\dir',
     'expectedTerminalName: 引号与反斜杠按 escapeForTerminal 可见化');
  ck(expectedTerminalName('A\u001b[31m\nB\t\u007f') === 'A\\x1b[31m\\nB\\t\\x7f',
     'expectedTerminalName: C0 / DEL / 换行 / TAB 全转义为可见写法');
  ck(expectedTerminalName('长'.repeat(45)) === '长'.repeat(40) + '…',
     'expectedTerminalName: 先按 40 码位截断再转义并补省略号');
  ck(expectedTerminalName('"' + '长'.repeat(45)) === '\\"' + '长'.repeat(39) + '…',
     'expectedTerminalName: 截断点落在转义字符之后不错位');

  if (fails === 0) console.log(`自测通过：${passes} 项`);
  else console.log(`自测失败：${fails} 项`);
  return fails === 0 ? 0 : 1;
}

if (process.argv.includes('--self-test')) process.exitCode = selfTest();
else fullAudit().then((rc) => { process.exitCode = rc; }).catch((e) => { console.error(e); process.exitCode = 1; });
