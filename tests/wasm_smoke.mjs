#!/usr/bin/env node
/**
 * WASM 冒烟测试：校验 docs/wasm/ 里提交的产物是否真的具备网页所需的全部能力。
 *
 * 背景：这个仓库曾经出现过「源码已加 MusicXML 导出，但 docs/wasm/ 里的
 * midi2jianpu.js 是旧的，缺 _midi2jianpu_musicxml」的静默回归 —— CLI 全绿、
 * 网页按钮点了没反应。CLI 测试永远发现不了这类问题，只能由本脚本兜住。
 *
 * 用法：
 *     node tests/wasm_smoke.mjs [midi2jianpu.js 路径]
 * 默认路径：docs/wasm/midi2jianpu.js
 *
 * 退出码非 0 即失败，可直接用于 CI。
 */
import { createRequire } from 'node:module';
import { readFileSync, existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const FIXTURES = path.join(ROOT, 'tests', 'fixtures');

const jsPath = path.resolve(process.argv[2] || path.join(ROOT, 'docs', 'wasm', 'midi2jianpu.js'));

const failures = [];
function check(cond, msg, extra) {
  if (cond) {
    console.log(`  [PASS] ${msg}`);
  } else {
    console.log(`  [FAIL] ${msg}`);
    if (extra) console.log(`         ${String(extra).slice(0, 300)}`);
    failures.push(msg);
  }
}

/** 网页 docs/index.html 里 callWasm() 的同款调用路径，顺便验证它没写错 */
function makeCaller(mod) {
  let midi = null;
  let lyrics = '';
  let title = '';
  let useMidiLyrics = 1;

  function setMidi(bytes) {
    midi = bytes;
  }
  function setLyrics(txt) {
    lyrics = txt || '';
  }
  function setTitle(txt) {
    title = txt || '';
  }
  function setUseMidiLyrics(on) {
    useMidiLyrics = on ? 1 : 0;
  }
  function call(fnName, keyPitch, isMajor) {
    const fn = mod['_' + fnName];
    if (typeof fn !== 'function') return null;

    const ptr = mod._malloc(midi.length);
    mod.HEAPU8.set(midi, ptr);

    if (mod._midi2jianpu_set_lyrics) {
      const n = mod.lengthBytesUTF8(lyrics) + 1;
      const lp = mod._malloc(n);
      mod.stringToUTF8(lyrics, lp, n);
      mod._midi2jianpu_set_lyrics(lp);
      mod._free(lp);
    }

    if (mod._midi2jianpu_set_title) {
      const n = mod.lengthBytesUTF8(title) + 1;
      const tp = mod._malloc(n);
      mod.stringToUTF8(title, tp, n);
      mod._midi2jianpu_set_title(tp);
      mod._free(tp);
    }

    // 内置歌词开关也是全局状态，网页每次转换都重设，这里保持一致
    if (mod._midi2jianpu_set_use_midi_lyrics) {
      mod._midi2jianpu_set_use_midi_lyrics(useMidiLyrics);
    }

    fn(ptr, midi.length, keyPitch, isMajor);
    const len = mod._midi2jianpu_result_len();
    const buf = mod._malloc(len + 1);
    mod._midi2jianpu_copy_result(buf, len + 1);
    const out = mod.UTF8ToString(buf);

    mod._free(ptr);
    mod._free(buf);
    return out;
  }
  return { setMidi, setLyrics, setTitle, setUseMidiLyrics, call };
}

const sampleMidi = readFileSync(path.join(FIXTURES, 'sample.mid'));
const humanMidi = readFileSync(path.join(FIXTURES, 'humanized.mid'));
const sampleLrc = readFileSync(path.join(FIXTURES, 'sample.lrc'), 'utf8');

check(existsSync(jsPath), `产物存在: ${path.relative(ROOT, jsPath)}`);

const require = createRequire(import.meta.url);
let factory = null;
try {
  factory = require(jsPath);
} catch (e) {
  console.log(`  [FAIL] JS 胶水层无法加载: ${e.message}\n`);
  console.log('先编译：emcmake cmake -B build-wasm -S . -DM2J_BUILD_WASM=ON && cmake --build build-wasm');
  process.exit(1);
}

check(typeof factory === 'function', 'JS 胶水层可加载（MODULARIZE 导出为函数）');

const mod = await factory({
  locateFile: (f) => path.join(path.dirname(jsPath), f),
});
const c = makeCaller(mod);

// ---- 1. 导出符号齐全：网页能点到的每个按钮背后都得有函数 ----
const REQUIRED = [
  '_midi2jianpu_parse',
  '_midi2jianpu_html',
  '_midi2jianpu_musicxml', // 曾经缺失的那个
  '_midi2jianpu_staff_svg', // 网页「下载五线谱」按钮背后
  '_midi2jianpu_set_lyrics',
  '_midi2jianpu_get_notes_json',
  '_midi2jianpu_result_len',
  '_midi2jianpu_copy_result',
  '_midi2jianpu_key_change_count', // 网页的转调提示
  '_midi2jianpu_tempo_change_count', // 网页的「LRC 已按变速分段对齐」提示
  '_midi2jianpu_set_use_pentatonic', // 网页的五声校正开关
  '_midi2jianpu_pentatonic_info', // 网页的调式提示
  '_midi2jianpu_set_use_dynamics', // 网页的「力度与演奏法」开关
  '_midi2jianpu_set_soft_pedal_scale', // 网页的软踏板强度下拉
  '_midi2jianpu_expression_count', // 网页的表情检出提示
  '_midi2jianpu_part_info', // 网页的声部乐器标注提示
  '_midi2jianpu_tempo_ramp_count', // 网页的「其中 N 处渐快渐慢」提示
  '_malloc',
  '_free',
];
for (const s of REQUIRED) {
  check(typeof mod[s] === 'function', `导出符号 ${s}`);
}
// 新版 Emscripten 不再默认暴露内存视图；网页靠它把 MIDI 字节写进 wasm
check(mod.HEAPU8 instanceof Uint8Array, '导出 HEAPU8 内存视图');

// ---- 2. 文本简谱 ----
c.setMidi(sampleMidi);
c.setLyrics('');
const text = c.call('midi2jianpu_parse', -1, 1);
check(text && text.length > 0, '文本简谱非空');
check(/1=C/.test(text || ''), '文本简谱含调号（首调写法 1=C）', text);
check(!/错误/.test(text || ''), '文本简谱无错误信息', text);

// ---- 3. HTML 谱面 ----
const html = c.call('midi2jianpu_html', -1, 1);
check(html && html.includes('class=\'staff\''), 'HTML 含谱面容器');
check(html && html.includes('class=\'measure\''), 'HTML 含小节');
check(html && html.includes('class=\'row\''), 'HTML 含行分组（每行固定小节数）');
check(html && html.includes('class=\'bgrp'), 'HTML 含连成一体的减时线组');

// ---- 4. MusicXML（本次重点）----
const xml = c.call('midi2jianpu_musicxml', -1, 1);
check(xml && xml.includes('<score-partwise'), 'MusicXML 含 score-partwise 根元素',
  xml && xml.slice(0, 200));
check(xml && xml.includes('<attributes>'), 'MusicXML 含 attributes（MuseScore 能打开的前提）', xml);
check(xml && xml.includes('<divisions>'), 'MusicXML 含 divisions');
check(xml && xml.includes('<key>'), 'MusicXML 含调号');
check(xml && xml.includes('<time>'), 'MusicXML 含拍号');
check(xml && xml.includes('<note>'), 'MusicXML 含音符');
check(xml && !xml.includes('<error>'), 'MusicXML 无错误节点');

// ---- 5. 歌词：设置后应一字一音地出现 ----
c.setMidi(sampleMidi);
c.setLyrics(sampleLrc);
c.setTitle('蝶衣碎雪');
const htmlLyric = c.call('midi2jianpu_html', -1, 1);
const firstChar = sampleLrc.split('\n').map((l) => l.replace(/^\[[^\]]*\]/, '')).join('').trim()[0];
check(htmlLyric && htmlLyric.includes(firstChar),
  `HTML 谱面含歌词首字「${firstChar}」`, '歌词没进谱面');

// 标题应写成歌名；调号行不能再出现重复的 "1 = 1=C"
check(htmlLyric && htmlLyric.includes('<h1>蝶衣碎雪</h1>'), 'HTML 谱面标题取传入的歌名',
  htmlLyric && (htmlLyric.match(/<h1>[^<]*<\/h1>/) || [''])[0]);
check(!/1 = 1=C/.test(htmlLyric || ''), '调号行不重复写 "1 = 1=C"');
check(/<footer[^>]*>[^<]*v\d/.test(htmlLyric || ''), '页脚标注版本号');

// ---- 6. 真实录音 MIDI（量化 + 首调）也能走通 ----
c.setMidi(humanMidi);
c.setLyrics('');
const humanText = c.call('midi2jianpu_parse', -1, 1);
check(humanText && /1=C/.test(humanText), '真实录音 MIDI 识别为 a 小调（记作 1=C）', humanText);
const humanXml = c.call('midi2jianpu_musicxml', -1, 1);
check(humanXml && humanXml.includes('<attributes>'), '真实录音 MIDI 的 MusicXML 含 attributes');

// ---- 7. 播放用音符 JSON ----
const notesJson = c.call('midi2jianpu_get_notes_json', -1, 1);
let notes = null;
try {
  notes = JSON.parse(notesJson || 'null');
} catch (e) {
  /* 留给下面的断言报错 */
}
check(Array.isArray(notes) && notes.length > 0, '音符 JSON 合法且非空', notesJson && notesJson.slice(0, 120));
check(notes && notes.length && typeof notes[0].time === 'number',
  '音符 JSON 字段 time/pitch 完整', notes && JSON.stringify(notes[0]));

// ---- 8. 打击乐轨：网页叫谱面里不能出现鼓 ----
// 鼓轨音符数远超旋律时，旧的"音符最多即旋律轨"逻辑会把鼓当旋律转出来，
// 谱面变成 `1,, #4,, #6,,` 的垃圾，和弦与歌词也跟着挂错。CLI 与网页共用
// 同一份解析代码，这里兜住网页侧。
const drumsPath = path.join(FIXTURES, 'drums.mid');
if (existsSync(drumsPath)) {
  const d = makeCaller(mod);
  d.setMidi(readFileSync(drumsPath));
  d.setLyrics('');
  const drumsText = d.call('midi2jianpu_parse', -1, 1);
  check(drumsText && /已跳过 192 个打击乐音符/.test(drumsText),
    '鼓轨音符被跳过并提示用户', drumsText && drumsText.slice(0, 200));
  check(drumsText && !/\[Drums\]/.test(drumsText), '文本谱面里没有鼓轨', drumsText);
  check(drumsText && !/1,,/.test(drumsText), '鼓的音高没有混进简谱', drumsText);

  const drumsHtml = d.call('midi2jianpu_html', -1, 1);
  check(drumsHtml && !drumsHtml.includes('Drums'), 'HTML 谱面里没有鼓轨');
  check(drumsHtml && drumsHtml.includes('已跳过鼓轨'), 'HTML 页眉标注已跳过鼓轨');

  // 播放用的音符也不能有鼓，否则网页会拿合成器去"弹"军鼓
  const drumsNotes = JSON.parse(d.call('midi2jianpu_get_notes_json', -1, 1) || 'null');
  check(Array.isArray(drumsNotes) && drumsNotes.length === 32,
    '播放音符只剩旋律与钢琴（32 个），实际: ' + (Array.isArray(drumsNotes) ? drumsNotes.length : 'null'));
} else {
  check(false, '素材 drums.mid 存在（先跑 make_fixture.py）');
}

// ---- 9. 和声粒度与变速标记（与 CLI 共用同一份代码，网页侧也兜一道）----
const harmonyPath = path.join(FIXTURES, 'harmony.mid');
if (existsSync(harmonyPath)) {
  const h = makeCaller(mod);
  h.setMidi(readFileSync(harmonyPath));
  h.setLyrics('');
  const hText = h.call('midi2jianpu_parse', -1, 1);
  check(hText && hText.includes("[C] 1' 7 [Am] 6 5"),
    '一小节里同时标出 C 与 Am', hText && hText.slice(0, 200));
  check(hText && hText.includes('♩=120 → 90(第5小节)'),
    '页眉写出中途变速', hText && hText.slice(0, 160));

  const hHtml = h.call('midi2jianpu_html', -1, 1);
  check(hHtml && (hHtml.match(/class='chordx'/g) || []).length === 16,
    'HTML 有 16 个和弦（8 小节 x 2），全部挂在音符上方');
  check(hHtml && (hHtml.match(/class='tempo'/g) || []).length === 2,
    'HTML 只印 2 个速度标记（每轨各印一遍会变 4 个）');
} else {
  check(false, '素材 harmony.mid 存在（先跑 make_fixture.py）');
}

// ---- 10. 弱起小节（网页侧同样要按新网格划小节线）----
// 弱起曲目的第一小节不满四拍，网页版与 CLI 共用 BarGrid，若只改了 CLI，
// 网页导出的小节号与和弦仍会整体错一拍。
const pickupPath = path.join(FIXTURES, 'pickup.mid');
if (existsSync(pickupPath)) {
  const p = makeCaller(mod);
  p.setMidi(readFileSync(pickupPath));
  p.setLyrics('');
  const pText = p.call('midi2jianpu_parse', -1, 1);
  check(pText && pText.includes('弱起 1 拍'), '文本谱头标注弱起', pText && pText.slice(0, 200));
  check(pText && pText.includes("[G] 5  |"), '弱起小节的和弦是 G', pText && pText.slice(0, 300));
  const pHtml = p.call('midi2jianpu_html', -1, 1);
  check(pHtml && pHtml.includes('弱起 1 拍'), 'HTML 页眉标注弱起');
  check(pHtml && (pHtml.match(/class='barno'>1</g) || []).length === 2,
    '两条轨的第一个完整小节都编号为 1（弱起小节不编号）');
  const pXml = p.call('midi2jianpu_musicxml', -1, 1);
  check(pXml && pXml.includes('number="0" implicit="yes"'),
    'MusicXML 把弱起小节标成 implicit', pXml && pXml.slice(0, 300));
} else {
  check(false, '素材 pickup.mid 存在（先跑 make_fixture.py）');
}

// ---- 11. 一字多音：网页 HTML 弧线 + 网页导出的 MusicXML 歌词 ----
// 网页版不经过 main.cpp，若只给 CLI 接上歌词，用户下载 MusicXML 仍然没词。
const melismaPath = path.join(FIXTURES, 'melisma.mid');
if (existsSync(melismaPath)) {
  const m = makeCaller(mod);
  m.setMidi(readFileSync(melismaPath));
  m.setLyrics('[00:00.00]一二三四\n[00:04.00]五六七八\n');
  const mHtml = m.call('midi2jianpu_html', -1, 1);
  check(mHtml && (mHtml.match(/class='sgrp'/g) || []).length === 4,
    'HTML 给四个字各画一条连音线弧线');
  check(mHtml && mHtml.includes("class='staff hasslur'"), '连音线轨抬高和弦带');
  const mXml = m.call('midi2jianpu_musicxml', -1, 1);
  check(mXml && mXml.includes('<lyric') && mXml.includes('<text>一</text>'),
    '网页导出的 MusicXML 带歌词');
  check(mXml && (mXml.match(/<slur type="start"/g) || []).length === 4,
    '网页导出的 MusicXML 有 4 个连音线起点');
  // XSD 把 <lyric> 写成 <xs:choice>：<extend/> 独占时不能再带 <syllabic>。
  // 网页版不经过 main.cpp，writer 一改两端同时生效，这里也守一道（v1.204.0）。
  check(mXml && !/<syllabic>(?:end|middle)<\/syllabic><extend/.test(mXml),
    '网页导出的 MusicXML 不再写 XSD 里不存在的 syllabic+extend 组合');
  check(mXml && (mXml.match(/<lyric number="1"><extend type="stop"\/><\/lyric>/g) || []).length === 4,
    '延续音写成独占的 <extend type="stop"/>，仍是 4 个字各一次');
} else {
  check(false, '素材 melisma.mid 存在（先跑 make_fixture.py）');
}

// ---- 12. MIDI 内置歌词：不贴 LRC 也该有词 ----
// 网页版不经过 main.cpp，且用户可能根本没打开歌词面板。上一版只认
// set_lyrics 传进来的 LRC，自带歌词的 .mid 打开后是空白谱面。
const karaokePath = path.join(FIXTURES, 'karaoke.mid');
if (existsSync(karaokePath)) {
  const k = makeCaller(mod);
  const kb = readFileSync(karaokePath);
  k.setMidi(kb);
  k.setLyrics('');                 // 刻意不提供 LRC

  const kHtml = k.call('midi2jianpu_html', -1, 1);
  check(kHtml && kHtml.includes("<span class='lyric'>你</span>"),
    '网页版自动显示 MIDI 内置歌词', kHtml && kHtml.slice(0, 200));
  check(kHtml && kHtml.includes('歌词：MIDI 内置（5 音节）'),
    '页眉标注歌词来源');
  check(kHtml && kHtml.includes("<span class='lyric'>Hello</span>"),
    '英文单词按一个音节显示，未被拆成字母');
  check(kHtml && (kHtml.match(/class='sgrp'/g) || []).length === 3,
    '3 条连音线弧线');

  const kXml = k.call('midi2jianpu_musicxml', -1, 1);
  check(kXml && kXml.includes('<text>Hello</text>'),
    '网页导出的 MusicXML 带内置歌词');
  check(kXml && (kXml.match(/<slur type="start"/g) || []).length === 3,
    '网页导出的 MusicXML 有 3 个连音线起点');

  // 网页用来提示「无需另找 LRC」的查询接口
  const qp = mod._malloc(kb.length);
  mod.HEAPU8.set(kb, qp);
  const cnt = mod._midi2jianpu_midi_lyric_count
    ? mod._midi2jianpu_midi_lyric_count(qp, kb.length) : -1;
  mod._free(qp);
  check(cnt === 5, '内置歌词音节数查询接口返回 5', String(cnt));

  k.setUseMidiLyrics(false);
  const kOff = k.call('midi2jianpu_html', -1, 1);
  check(kOff && !kOff.includes("<span class='lyric'>你</span>"),
    '关闭内置歌词开关后谱面无词');
  check(kOff && !kOff.includes('歌词：MIDI 内置'),
    '关闭后页眉也不再标注来源');
  k.setUseMidiLyrics(true);

  k.setLyrics('[00:00.00]甲乙\n');
  const kExt = k.call('midi2jianpu_html', -1, 1);
  check(kExt && kExt.includes('歌词：外部 LRC')
    && !kExt.includes("<span class='lyric'>你</span>"),
    '粘贴 LRC 后优先使用外部歌词');
} else {
  check(false, '素材 karaoke.mid 存在（先跑 make_fixture.py）');
}

// ---- 13. 中途变拍号：WASM 产物必须带上新的拍号 map ----
const meterPath = path.join(FIXTURES, 'meter.mid');
if (existsSync(meterPath)) {
  const mc = makeCaller(mod);
  mc.setMidi(new Uint8Array(readFileSync(meterPath)));
  mc.setTitle('拍号测试');
  const mh = mc.call('midi2jianpu_html', -1, 1);
  check(mh && mh.includes('4/4 → 3/4(第3小节) → 6/8(第5小节)'),
    'WASM 版页眉写出拍号摘要（旧产物只会写最后一个 6/8）');
  // 变拍号是「逐行生效」的标记（v1.271.0）：两条谱行各标一次 3/4 与 6/8。
  check(mh && (mh.match(/class='meter'>/g) || []).length === 4
    && (mh.match(/class='meter'>3\/4/g) || []).length === 2
    && (mh.match(/class='meter'>6\/8/g) || []).length === 2,
    'WASM 版谱面两条谱行各标两个新拍号');
  check(mh && !mh.includes('弱起'), 'WASM 版不再误判弱起');
  check(mh && mh.includes('歌词：MIDI 内置（24 音节）')
    && (mh.match(/class='sgrp'/g) || []).length === 2,
    'WASM 版变拍号下内置歌词与连音线仍正确');
  check(mh && mh.includes('已跳过鼓轨'), 'WASM 版仍能提示鼓轨被丢弃');

  const mx = mc.call('midi2jianpu_musicxml', -1, 1);
  check(mx && mx.includes('<beats>3</beats>') && mx.includes('<beats>6</beats>')
    && mx.includes('<beat-type>8</beat-type>'),
    'WASM 版 MusicXML 在变拍号小节写出新的 <time>');
  check(mx && mx.includes('<lyric'), 'WASM 版 MusicXML 仍带内置歌词');

  mc.setMidi(new Uint8Array(sampleMidi));
  const mPlain = mc.call('midi2jianpu_html', -1, 1);
  check(mPlain && !mPlain.includes("class='meter'>"), 'WASM 版单拍号素材不出现拍号标签');
} else {
  check(false, '素材 meter.mid 存在（先跑 make_fixture.py）');
}

// ---- 14. 中途转调：WASM 产物必须带上调号 map 与转调点查询 ----
const modulationPath = path.join(FIXTURES, 'modulation.mid');
if (existsSync(modulationPath)) {
  const modBytes = new Uint8Array(readFileSync(modulationPath));
  const qc = mod._malloc(modBytes.length);
  mod.HEAPU8.set(modBytes, qc);
  const kc = mod._midi2jianpu_key_change_count
    ? mod._midi2jianpu_key_change_count(qc, modBytes.length) : -1;
  mod._free(qc);
  check(kc === 2, '转调点查询接口返回 2（网页据此提示按段换算）', String(kc));

  const kc2 = makeCaller(mod);
  kc2.setMidi(modBytes);
  kc2.setTitle('转调测试');
  const kh = kc2.call('midi2jianpu_html', -1, 1);
  check(kh && kh.includes('1=C 大调 → 1=D(第5小节) → 1=F(第9小节)'),
    'WASM 版页眉写出完整转调链（旧产物只会写最后一个调号）');
  check(kh && (kh.match(/class='keychg'>/g) || []).length === 4
    && kh.includes("class='keychg'>转 1=D"),
    'WASM 版谱面在两条轨各标出 2 处转调');
  check(kh && kh.includes('歌词：MIDI 内置（46 音节）')
    && (kh.match(/class='sgrp'/g) || []).length === 2,
    'WASM 版转调下内置歌词与连音线仍正确');

  const kt = kc2.call('midi2jianpu_parse', -1, 1);
  check(kt && kt.includes('1 2 3 4') && kt.includes('#6, 1 2 3')
    && kt.includes('5, 1 2 3') && kt.includes('[转1=D]'),
    'WASM 版同一个 C4 在三段唱名不同（旧产物全曲按 F 大调算）');

  const kx = kc2.call('midi2jianpu_musicxml', -1, 1);
  const kf = kx ? [...kx.matchAll(/<fifths>(-?\d+)<\/fifths>/g)].map(m => m[1]) : [];
  check(kf.length === 6 && kf.filter(v => v === '0').length === 2
    && kf.filter(v => v === '2').length === 2 && kf.filter(v => v === '-1').length === 2,
    'WASM 版 MusicXML 每个声部写出 C / D / F 三个调号', String(kf));

  // 网页下拉框选调时，转调链要整体平移，不能跳回 MIDI 的绝对调号
  const kg = kc2.call('midi2jianpu_html', 7, 1);
  check(kg && kg.includes('1=G 大调 → 1=A(第5小节) → 1=C(第9小节)'),
    'WASM 版手动选 G 调后转调链整体平移');

  const sq = mod._malloc(sampleMidi.length);
  mod.HEAPU8.set(sampleMidi, sq);
  const zero = mod._midi2jianpu_key_change_count(sq, sampleMidi.length);
  mod._free(sq);
  check(zero === 0, '单调号素材的转调点查询返回 0', String(zero));
} else {
  check(false, '素材 modulation.mid 存在（先跑 make_fixture.py）');
}

// ---- 15. 五声调式：宫音校正 + 调式查询 + 网页开关 ----
const pentPath = path.join(FIXTURES, 'pentatonic.mid');
if (existsSync(pentPath)) {
  const pentBytes = new Uint8Array(readFileSync(pentPath));
  const pq = mod._malloc(pentBytes.length);
  mod.HEAPU8.set(pentBytes, pq);
  const info = mod._midi2jianpu_pentatonic_info(pq, pentBytes.length);
  mod._free(pq);
  // final=G(7) * 10000 + gong=C(0) * 100 + 徵(5) = 70005（v1.172 两位宽编码）
  check(info === 70005, '调式查询接口打包出 G 徵调式 / 宫音 C', String(info));

  const sq2 = mod._malloc(sampleMidi.length);
  mod.HEAPU8.set(sampleMidi, sq2);
  const sigInfo = mod._midi2jianpu_pentatonic_info(sq2, sampleMidi.length);
  mod._free(sq2);
  check(sigInfo === 0, '自带 0x59 调号的文件不报五声校正（以调号为准）', String(sigInfo));

  const pc = makeCaller(mod);
  pc.setMidi(pentBytes);
  pc.setTitle('五声调式测试');
  const ph = pc.call('midi2jianpu_html', -1, 1);
  check(ph && ph.includes('1=C 大调 · G 徵调式（宫音 C）'),
    'WASM 版按宫音校正为 1=C 并写出调式名');
  check(ph && ph.includes('五声宫音校正'), 'WASM 版页眉标明识别来源');
  const pt = pc.call('midi2jianpu_parse', -1, 1);
  check(pt && pt.includes('[C] 1 2 3 5'), 'WASM 版 G 记作 5 而不是 1', pt);
  const px = pc.call('midi2jianpu_musicxml', -1, 1);
  check(px && px.includes('<words>G 徵调式（宫音 C）</words>')
    && px.includes('<fifths>0</fifths>'),
    'WASM 版 MusicXML 写调式文字标记与 C 大调调号');

  // 网页复选框关掉：回到 KS 的 1=G，查询接口也归零
  mod._midi2jianpu_set_use_pentatonic(0);
  const pOff = pc.call('midi2jianpu_html', -1, 1);
  check(pOff && pOff.includes('1=G 大调') && !pOff.includes('G 徵调式'),
    'WASM 版关闭五声校正后回到 1=G', (pOff || '').slice(0, 400));
  const offQ = mod._malloc(pentBytes.length);
  mod.HEAPU8.set(pentBytes, offQ);
  check(mod._midi2jianpu_pentatonic_info(offQ, pentBytes.length) === 0,
    '关闭开关后调式查询返回 0');
  mod._free(offQ);
  mod._midi2jianpu_set_use_pentatonic(1);
  check(pc.call('midi2jianpu_html', -1, 1).includes('1=C 大调 · G 徵调式'),
    '重新打开开关后恢复校正');
} else {
  check(false, '素材 pentatonic.mid 存在（先跑 make_fixture.py）');
}

// ---- 16. LRC 时间轴 × tempo map（网页版走的是同一套 C++ 解析器）----
const tlPath = path.join(FIXTURES, 'tempolrc.mid');
const tlLrcPath = path.join(FIXTURES, 'tempolrc.lrc');
if (existsSync(tlPath) && existsSync(tlLrcPath)) {
  const tlBytes = new Uint8Array(readFileSync(tlPath));
  const tlLrc = readFileSync(tlLrcPath, 'utf8');
  const tlOffLrc = readFileSync(path.join(FIXTURES, 'tempolrc_offset.lrc'), 'utf8');
  const expect = '春风又绿江南岸边明月何时照我还乡小楼昨夜又东风起故国不堪回首月中';

  const tq = mod._malloc(tlBytes.length);
  mod.HEAPU8.set(tlBytes, tq);
  check(mod._midi2jianpu_tempo_change_count(tq, tlBytes.length) === 1,
    '变速点查询返回 1 处（120 -> 60 BPM）');
  mod._free(tq);
  const sq0 = mod._malloc(sampleMidi.length);
  mod.HEAPU8.set(sampleMidi, sq0);
  check(mod._midi2jianpu_tempo_change_count(sq0, sampleMidi.length) === 0,
    '单调速素材不报变速');
  mod._free(sq0);

  const tc = makeCaller(mod);
  tc.setMidi(tlBytes);
  tc.setLyrics(tlLrc);
  tc.setTitle('变速歌词测试');
  const th = tc.call('midi2jianpu_html', -1, 1);
  const htmlWords = th ? [...th.matchAll(/class='lyric'>([^<]*)</g)].map(m => m[1]).join('') : '';
  check(htmlWords === expect,
    'WASM HTML 逐字写出 32 个歌词字（后半段没跑偏）', htmlWords);

  const tx = tc.call('midi2jianpu_musicxml', -1, 1);
  const xmlWords = tx ? [...tx.matchAll(/<text>(.*?)<\/text>/g)].map(m => m[1]).join('') : '';
  check(xmlWords === expect,
    'WASM MusicXML 的 <lyric> 也是完整 32 字', xmlWords);

  tc.setLyrics(tlOffLrc);
  const thOff = tc.call('midi2jianpu_html', -1, 1);
  const offWords = thOff ? [...thOff.matchAll(/class='lyric'>([^<]*)</g)].map(m => m[1]).join('') : '';
  check(offWords === expect,
    'WASM 版 [offset:-2000] 与主 LRC 等价', offWords);
} else {
  check(false, '素材 tempolrc.mid / tempolrc.lrc 存在（先跑 make_fixture.py）');
}

// ---- 17. 坏数据不能把整页搞崩 ----
c.setMidi(new Uint8Array([1, 2, 3, 4, 5]));
const bad = c.call('midi2jianpu_parse', -1, 1);
check(typeof bad === 'string' && bad.length > 0, '非法 MIDI 返回错误文本而非崩溃', bad);
const badXml = c.call('midi2jianpu_musicxml', -1, 1);
check(typeof badXml === 'string' && badXml.includes('<error>'), '非法 MIDI 的 MusicXML 返回 error 节点', badXml);

// ---- 18. 演奏表情：网页开关、计数查询与三层输出 ----
const exPath = path.join(FIXTURES, 'expression.mid');
if (existsSync(exPath)) {
  const exBytes = new Uint8Array(readFileSync(exPath));
  const ep = mod._malloc(exBytes.length);
  mod.HEAPU8.set(exBytes, ep);
  check(mod._midi2jianpu_expression_count(ep, exBytes.length) === 24,
    '表情计数查询返回 24 处（11 力度 + 2 渐变 + 6 演奏法 + 3 弯音 + 2 段落）',
    mod._midi2jianpu_expression_count(ep, exBytes.length));
  mod._midi2jianpu_set_use_dynamics(0);
  check(mod._midi2jianpu_expression_count(ep, exBytes.length) === 0,
    '关掉开关后表情计数返回 0（网页提示随之消失）');
  mod._midi2jianpu_set_use_dynamics(1);
  mod._free(ep);

  const ec = makeCaller(mod);
  ec.setMidi(exBytes);
  ec.setTitle('表情测试');
  const eh = ec.call('midi2jianpu_html', -1, 1) || '';
  check(eh.includes("class='section'>Verse") && eh.includes("class='wedge'>cresc.") &&
        eh.includes("class='artic'>↗"), 'WASM HTML 写出段落名 / 渐强 / 滑音');
  const exml = ec.call('midi2jianpu_musicxml', -1, 1) || '';
  check(exml.includes('<staccatissimo/>') &&
        exml.includes('<wedge type="crescendo"') &&
        exml.includes('<trill-mark/>'), 'WASM MusicXML 写出断奏 / 渐强 / 颤音');
  mod._midi2jianpu_set_use_dynamics(0);
  const eoff = ec.call('midi2jianpu_html', -1, 1) || '';
  check(!eoff.includes("class='section'>") && !eoff.includes("class='artic'>"),
    'WASM 关掉开关后 HTML 无表情标记');
  mod._midi2jianpu_set_use_dynamics(1);

  const nj = ec.call('midi2jianpu_get_notes_json', -1, 1);
  const n0 = JSON.parse(nj || '[]');
  check(Array.isArray(n0) && n0.length > 0 && typeof n0[0].velocity === 'number',
    '播放 JSON 带 note-on velocity（网页据此区分强弱）',
    nj && nj.slice(0, 120));
} else {
  check(false, '素材 expression.mid 存在（先跑 make_fixture.py）');
}

// ---- 19. 声部乐器标注查询（网页据此在文件面板提示声部构成）----
// 这是 v1.21.0 新增的导出；旧 wasm 产物缺它，网页「声部」提示会拿不到数据。
const partsPath = path.join(FIXTURES, 'parts.mid');
if (existsSync(partsPath)) {
  const pb = new Uint8Array(readFileSync(partsPath));
  const pq = mod._malloc(pb.length);
  mod.HEAPU8.set(pb, pq);
  const pinfo = mod._midi2jianpu_part_info
    ? mod.UTF8ToString(mod._midi2jianpu_part_info(pq, pb.length)) : null;
  mod._free(pq);
  check(typeof pinfo === 'string' && pinfo.includes('声部：')
    && pinfo.includes('Vocal·长笛') && pinfo.includes('Piano·钢琴')
    && pinfo.includes('Bass·原声贝斯'),
    'part_info 返回各声部与 GM 乐器中文名', pinfo);

  // 同样的查询接口对普通（带 0xC0）曲子也能稳定返回字符串（不崩溃）
  const sq3 = mod._malloc(sampleMidi.length);
  mod.HEAPU8.set(sampleMidi, sq3);
  const sInfo = mod.UTF8ToString(mod._midi2jianpu_part_info(sq3, sampleMidi.length));
  mod._free(sq3);
  check(typeof sInfo === 'string' && sInfo.length > 0,
    'part_info 对任意曲子返回非空字符串', sInfo);
  // 无 0xC0 的曲子不强行拼乐器名这一点由单元测试的构造样例锁死；
  // 这里只验证接口稳健、不会返回 null 或抛异常。
} else {
  check(false, '素材 parts.mid 存在（先跑 make_fixture.py）');
}

// ---- 20. 和弦转位 / 七和弦：网页与 MusicXML 导出必须同步 ----
// 和弦检测在 C++ 里改一次，网页和导出就都得跟着变；这里用 chords.mid 锁住
// C/E（转位）与 Bm7b5（半减七），避免出现「CLI 有斜杠、网页却没有」的半截状态。
const chordsPath = path.join(FIXTURES, 'chords.mid');
if (existsSync(chordsPath)) {
  const cb = new Uint8Array(readFileSync(chordsPath));
  const cq = makeCaller(mod);
  cq.setMidi(cb);
  const ch = cq.call('midi2jianpu_html', -1, 1) || '';
  check(ch.includes('C/E') && ch.includes('Bm7b5') && ch.includes('G7sus4'),
    'WASM HTML 写出转位 C/E 与扩充和弦', ch.slice(0, 200));
  const cxml = cq.call('midi2jianpu_musicxml', -1, 1) || '';
  check(cxml.includes('<harmony>') && cxml.includes('<bass-step>E</bass-step>') &&
        cxml.includes('text="m7b5"'),
    'WASM MusicXML 写出 <harmony> 与转位低音', cxml.slice(0, 300));
} else {
  check(false, '素材 chords.mid 存在（先跑 make_fixture.py）');
}

// ---- 21. 渐快渐慢：网页谱面与 MusicXML 都只写一个 rit./accel. ----
// 一段 rit. 在 MIDI 里是几十个连续 set_tempo。谱面必须收成一个记号，
// 否则网页会被逐小节的速度采样刷屏、导出的 MusicXML 又反过来整段丢失。
const rampPath = path.join(FIXTURES, 'tempo_ramp.mid');
if (existsSync(rampPath)) {
  const rb = new Uint8Array(readFileSync(rampPath));
  const rq = makeCaller(mod);
  rq.setMidi(rb);
  const rh = rq.call('midi2jianpu_html', -1, 1) || '';
  check(rh.includes('accel. 100→140') && rh.includes('rit. 140→80'),
    'WASM HTML 把 26 个自动化节点收成 accel. / rit.', rh.slice(0, 300));
  const marks = rh.match(/<span class='tempo[^']*'>[^<]*<\/span>/g) || [];
  check(marks.length === 4, `WASM HTML 只有 4 个速度标记，实际 ${marks.length}`);

  const rxml = rq.call('midi2jianpu_musicxml', -1, 1) || '';
  check(rxml.includes('<words>rit.</words>') && rxml.includes('<words>accel.</words>'),
    'WASM MusicXML 写出 rit. / accel. 文字记号', rxml.slice(0, 300));

  // 网页提示要用折叠后的计数，不是 26
  const pcq = mod._malloc(rb.length);
  mod.HEAPU8.set(rb, pcq);
  const tc = mod._midi2jianpu_tempo_change_count(pcq, rb.length);
  const trc = mod._midi2jianpu_tempo_ramp_count(pcq, rb.length);
  mod._free(pcq);
  check(tc === 3, `变速处数按折叠后算（3 处），实际 ${tc}`);
  check(trc === 2, `其中渐快渐慢 2 处，实际 ${trc}`);
} else {
  check(false, '素材 tempo_ramp.mid 存在（先跑 make_fixture.py）');
}

// ---- 22. 长音跨小节：网页谱面与 MusicXML 都写延音线，不写休止符 ----
// long_tie.mid 的旋律轨有一个 6 拍长音和一个 10 拍长音。量化阶段曾把超过
// 全音符的时值钳到 4 拍，余下时间变成休止符——谱面上`3 - - -` 之后跟着
// `0 - 4 5`，唱到一半凭空静音两拍。
const longTiePath = path.join(FIXTURES, 'long_tie.mid');
if (existsSync(longTiePath)) {
  const lb = new Uint8Array(readFileSync(longTiePath));
  const lq = makeCaller(mod);
  lq.setMidi(lb);
  const lh = lq.call('midi2jianpu_html', -1, 1) || '';
  const dashes = (lh.match(/<span class='num'>-<\/span>/g) || []).length;
  check(dashes === 8,
    `WASM HTML 写出 8 个延音线（6 拍 2 个 + 10 拍 6 个），实际 ${dashes}`);
  check(!/>0<\/span>/.test(lh.split('Piano')[0] || ''),
    'WASM HTML 的旋律轨没有把延音写成休止符 0');

  const lxml = lq.call('midi2jianpu_musicxml', -1, 1) || '';
  const ls = (lxml.match(/<tie type="start"\/>/g) || []).length;
  const le = (lxml.match(/<tie type="stop"\/>/g) || []).length;
  check(ls === 3 && le === 3,
    `WASM MusicXML 的 <tie> 起止成对（3/3），实际 ${ls}/${le}`);
} else {
  check(false, '素材 long_tie.mid 存在（先跑 make_fixture.py）');
}

// ---- 23. 同轨复调：一条轨两个声部，网页与 MusicXML 都不让小节溢出 ----
// polyphony.mid 是钢琴左右手写进同一个轨（右手四分音符 + 左手长音）。
// 旧版把「同拍不同值」也当和弦，4/4 小节被撑成 8 拍。
const polyPath = path.join(FIXTURES, 'polyphony.mid');
if (existsSync(polyPath)) {
  const pb = new Uint8Array(readFileSync(polyPath));
  const pq = makeCaller(mod);
  pq.setMidi(pb);

  const ph = pq.call('midi2jianpu_html', -1, 1) || '';
  const staffs = (ph.match(/<div class='staff/g) || []).length;
  check(staffs === 2, `WASM HTML 拆成两块谱面（两个声部），实际 ${staffs}`);
  check(/声部 2/.test(ph), 'WASM HTML 标题标出声部号');

  const pxml = pq.call('midi2jianpu_musicxml', -1, 1) || '';
  const backups = (pxml.match(/<backup>/g) || []).length;
  check(backups === 4, `WASM MusicXML 每个复调小节各一次 <backup>，实际 ${backups}`);
  check(/<voice>2<\/voice>/.test(pxml), 'WASM MusicXML 写出 <voice>2</voice>');

  // 逐小节核对总时值（<chord/> 不推进，<backup> 回退）
  const divM = pxml.match(/<divisions>(\d+)<\/divisions>/);
  const dv = divM ? parseInt(divM[1], 10) : 480;
  const bodies = pxml.match(/<measure [^>]*>[\s\S]*?<\/measure>/g) || [];
  const overflow = bodies.filter((body) => {
    let pos = 0;
    let mx = 0;
    const frags = body.match(/<note>[\s\S]*?<\/note>|<backup>[\s\S]*?<\/backup>/g) || [];
    for (const f of frags) {
      const dm = f.match(/<duration>(\d+)<\/duration>/);
      if (!dm) continue;
      const dur = parseInt(dm[1], 10);
      if (f.startsWith('<backup>')) pos -= dur;
      else if (!f.includes('<chord/>')) { pos += dur; mx = Math.max(mx, pos); }
    }
    return mx !== 4 * dv;
  });
  check(overflow.length === 0,
    `WASM MusicXML 每个小节正好 4 拍，溢出小节 ${overflow.length} 个`);
} else {
  check(false, '素材 polyphony.mid 存在（先跑 make_fixture.py）');
}

// ---- 24. 文件头 MThd：SMPTE 时间基准与 format 2 独立序列 ----
// 这两类文件过去会被静默读错：SMPTE 的 0xE728 被当成无符号 PPQ 59176，
// format 2 的多段独立序列被并成一首。网页若不提示，用户只会觉得「转换坏了」。
const smptePath = path.join(FIXTURES, 'smpte.mid');
check(existsSync(smptePath), '素材 smpte.mid 存在（先跑 make_fixture.py）');
if (existsSync(smptePath)) {
  const sb = new Uint8Array(readFileSync(smptePath));
  const sptr = mod._malloc(sb.length);
  mod.HEAPU8.set(sb, sptr);
  const fh = mod.UTF8ToString(mod._midi2jianpu_file_header_info(sptr, sb.length));
  mod._free(sptr);
  check(/SMPTE 25 fps/.test(fh) && /500 tick/.test(fh),
    `WASM 报出 SMPTE 折算结果，实际：${fh}`);

  const sc = makeCaller(mod);
  sc.setMidi(sb);
  const sh = sc.call('midi2jianpu_html', -1, 1) || '';
  check(sh.includes('SMPTE 25 fps'), 'WASM HTML 页眉写有时间基准');

  const sx = sc.call('midi2jianpu_musicxml', -1, 1) || '';
  const sd = sx.match(/<divisions>(\d+)<\/divisions>/);
  check(sd && sd[1] === '500',
    `WASM MusicXML divisions 用折算后的 500，实际 ${sd && sd[1]}`);
  const smeasures = (sx.match(/<measure /g) || []).length;
  check(smeasures === 4, `WASM MusicXML 四个小节，实际 ${smeasures}`);
}

// 曲首同 tick 两条 set_tempo（60 先写、120 后写）：网页与 CLI 共用解析层，
// 必须同样取后写覆盖；旧版折出 1000 tick/拍，把四分音印成八分音。
const st0Path = path.join(FIXTURES, 'smpte_tempo0.mid');
check(existsSync(st0Path), '素材 smpte_tempo0.mid 存在（先跑 make_fixture.py）');
if (existsSync(st0Path)) {
  const sb2 = new Uint8Array(readFileSync(st0Path));
  const sp2 = mod._malloc(sb2.length);
  mod.HEAPU8.set(sb2, sp2);
  const fh2 = mod.UTF8ToString(mod._midi2jianpu_file_header_info(sp2, sb2.length));
  mod._free(sp2);
  check(/SMPTE 25 fps/.test(fh2) && /500 tick/.test(fh2) && /♩=120/.test(fh2),
    `WASM 按后写的 120BPM 折算 division，实际：${fh2}`);

  const c2 = makeCaller(mod);
  c2.setMidi(sb2);
  const sx2 = c2.call('midi2jianpu_musicxml', -1, 1) || '';
  const sd2 = sx2.match(/<divisions>(\d+)<\/divisions>/);
  check(sd2 && sd2[1] === '500',
    `WASM MusicXML divisions 用折算后的 500，实际 ${sd2 && sd2[1]}`);
  check(sx2.includes('<sound tempo="120"/>'), 'WASM MusicXML 谱头速度取后写的 120');
  check((sx2.match(/<type>quarter<\/type>/g) || []).length === 4 &&
        !sx2.includes('<type>eighth</type>') && !sx2.includes('<type>half</type>'),
    'WASM 四个 500 tick 的音都是四分音符（旧版印成八分）');
}

// 合法 MIDI 音高 0 是 C-1，不是休止符：网页版共用 html_writer，旧版把
// 落在 pitch 0 上的歌词吞掉，MusicXML 却照写。
const p0Path = path.join(FIXTURES, 'pitch0.mid');
const p0LrcPath = path.join(FIXTURES, 'pitch0.lrc');
check(existsSync(p0Path) && existsSync(p0LrcPath),
  '素材 pitch0.mid/.lrc 存在（先跑 make_fixture.py）');
if (existsSync(p0Path) && existsSync(p0LrcPath)) {
  const p0Bytes = new Uint8Array(readFileSync(p0Path));
  const cP0 = makeCaller(mod);
  cP0.setMidi(p0Bytes);
  cP0.setLyrics(readFileSync(p0LrcPath, 'utf8'));
  const p0Html = cP0.call('midi2jianpu_html', -1, 1) || '';
  const p0Xml = cP0.call('midi2jianpu_musicxml', -1, 1) || '';
  const p0Words = [...p0Html.matchAll(/class='lyric'>([^<]*)</g)]
    .map((m) => m[1]).filter((w) => w.trim()).join('');
  const p0XmlWords = [...p0Xml.matchAll(/<text>([^<]*)<\/text>/g)]
    .map((m) => m[1]).join('');
  check(p0Words === '甲乙丙丁' && p0XmlWords === '甲乙丙丁',
    'WASM 的 pitch 0 音符照常挂词，HTML 与 MusicXML 都是甲乙丙丁',
    `html=${p0Words} xml=${p0XmlWords}`);
  // <octave> 的合法区间是 0~9，C-1 表示不了，v1.204.0 起折成 C0 记谱。
  check(p0Xml.includes('<pitch><step>C</step><octave>0</octave></pitch>'),
    'WASM MusicXML 把 pitch 0 折成合法八度 C0（音级不变）');
}

const f2Path = path.join(FIXTURES, 'format2.mid');
check(existsSync(f2Path), '素材 format2.mid 存在（先跑 make_fixture.py）');
if (existsSync(f2Path)) {
  const fb = new Uint8Array(readFileSync(f2Path));
  const fptr = mod._malloc(fb.length);
  mod.HEAPU8.set(fb, fptr);
  const finfo = mod.UTF8ToString(mod._midi2jianpu_file_header_info(fptr, fb.length));
  mod._free(fptr);
  check(/format 2/.test(finfo) && /2 段/.test(finfo),
    `WASM 说明 format 2 只转了第一段，实际：${finfo}`);

  const fc = makeCaller(mod);
  fc.setMidi(fb);
  const fhtml = fc.call('midi2jianpu_html', -1, 1) || '';
  check(fhtml.includes('SongA') && !fhtml.includes('SongB'),
    'WASM HTML 只有 SongA，另一段没混进来');
  const fxml = fc.call('midi2jianpu_musicxml', -1, 1) || '';
  check((fxml.match(/<measure /g) || []).length === 4,
    `WASM MusicXML 只写 SongA 的 4 小节，实际 ${(fxml.match(/<measure /g) || []).length}`);
}

// 网页脚本里两处返回 char* 的调用必须过 UTF8ToString。少包一层就会在上传
// 文件时抛 TypeError（拿指针当字符串用），连带 convert() 都不执行。
const pageHtml = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
check(/UTF8ToString\(\s*wasmMod\._midi2jianpu_part_info/.test(pageHtml),
  'docs/index.html 的 part_info 用 UTF8ToString 取了字符串');
check(/UTF8ToString\(\s*wasmMod\._midi2jianpu_file_header_info/.test(pageHtml),
  'docs/index.html 的 file_header_info 用 UTF8ToString 取了字符串');

// ---- 25. 事件流对齐与音符配对：0xA0 / 重触发 / 悬挂音 / 双歌词轨 ----
// 这四个都是「文件没按理想写法写」就悄悄出错的情形，网页端必须和 CLI 同步修好，
// 否则用户只会看到「未提取到音符」或者半截歌词。
function readFixture(name) {
  const p = path.join(FIXTURES, name);
  check(existsSync(p), `素材 ${name} 存在（先跑 make_fixture.py）`);
  return existsSync(p) ? new Uint8Array(readFileSync(p)) : null;
}

const atBytes = readFixture('aftertouch.mid');
if (atBytes) {
  const ac = makeCaller(mod);
  ac.setMidi(atBytes);
  const ahtml = ac.call('midi2jianpu_html', -1, 1) || '';
  check(!ahtml.includes('未提取到音符'),
    '0xA0 复音触后不再把整轨读崩（网页不再报「未提取到音符」）');
  const axml = ac.call('midi2jianpu_musicxml', -1, 1) || '';
  const am = (axml.match(/<measure /g) || []).length;
  check(am === 4, `WASM MusicXML 四个小节，实际 ${am}`);
  const anotes = (axml.match(/<note>/g) || []).length;
  check(anotes === 16, `WASM MusicXML 16 个音符，实际 ${anotes}`);
}

const rtBytes = readFixture('retrigger.mid');
if (rtBytes) {
  const rc = makeCaller(mod);
  rc.setMidi(rtBytes);
  const rxml = rc.call('midi2jianpu_musicxml', -1, 1) || '';
  const rnotes = (rxml.match(/<note>/g) || []).length;
  check(rnotes === 8, `同音重触发不吞音，8 个音符，实际 ${rnotes}`);
  const rc4 = (rxml.match(/<step>C<\/step><octave>4<\/octave>/g) || []).length;
  check(rc4 === 2, `两个 C4 都在，实际 ${rc4} 个`);
}

const dgBytes = readFixture('dangling.mid');
if (dgBytes) {
  const dc = makeCaller(mod);
  dc.setMidi(dgBytes);
  const dxml = dc.call('midi2jianpu_musicxml', -1, 1) || '';
  const dnotes = (dxml.match(/<note>/g) || []).length;
  check(dnotes === 16, `轨尾悬挂音补收，16 个音符，实际 ${dnotes}`);
  const dhtml = dc.call('midi2jianpu_html', -1, 1) || '';
  check(dhtml.includes('1=C 大调'), '少一个音不再把调性带偏成 F / D 小调');
}

const tlBytes = readFixture('twolyrics.mid');
if (tlBytes) {
  const tptr = mod._malloc(tlBytes.length);
  mod.HEAPU8.set(tlBytes, tptr);
  const n = mod._midi2jianpu_midi_lyric_count(tptr, tlBytes.length);
  mod._free(tptr);
  check(n === 10, `双歌词轨只算一条，10 个音节，实际 ${n}`);

  const tc = makeCaller(mod);
  tc.setMidi(tlBytes);
  const thtml = tc.call('midi2jianpu_html', -1, 1) || '';
  const words = (thtml.match(/<span class='lyric'>([^<]*)<\/span>/g) || [])
    .map((w) => w.replace(/<[^>]*>/g, '')).filter(Boolean).join('');
  check(words === '春眠不觉晓处处闻', `网页歌词不再两段交错，实际：${words}`);
  check(thtml.includes('另 1 轨的 10 个音节已忽略'), '网页页眉说明忽略了另一条歌词轨');
}

// ---- 26. 控制器语义提示：网页能读到踏板 / 清音 / CC7 改了什么 ----
// 这三项都在用户看不见的地方改谱面（时值变长、幽灵音消失、多出力度记号），
// 网页文件面板若不说一句，用户只会觉得「谱和 DAW 里对不上」。
function controllerInfo(bytes) {
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const s = mod.UTF8ToString(mod._midi2jianpu_controller_info(ptr, bytes.length));
  mod._free(ptr);
  return s || '';
}

const pedBytes = readFixture('pedal.mid');
if (pedBytes) {
  check(/延音踏板：补长 6 个音/.test(controllerInfo(pedBytes)),
    `WASM 报出踏板补长 6 个音，实际：${controllerInfo(pedBytes)}`);
}
const aoBytes = readFixture('allnotesoff.mid');
if (aoBytes) {
  check(/强制清音：截尾 1 个音/.test(controllerInfo(aoBytes)),
    `WASM 报出清音截尾，实际：${controllerInfo(aoBytes)}`);
}
const c7Bytes = readFixture('cc7volume.mid');
if (c7Bytes) {
  check(/CC7 主音量：补入 8 个力度点/.test(controllerInfo(c7Bytes)),
    `WASM 报出 CC7 力度点，实际：${controllerInfo(c7Bytes)}`);
}
const plainBytes = readFixture('sample.mid');
if (plainBytes) {
  check(controllerInfo(plainBytes) === '',
    `普通 PPQ 文件不输出控制器提示，实际：${controllerInfo(plainBytes)}`);
}

// ---- 27. 控制器语义在 WASM 三个输出层同步生效 ----
if (pedBytes) {
  const pc = makeCaller(mod);
  pc.setMidi(pedBytes);
  const phtml = pc.call('midi2jianpu_html', -1, 1) || '';
  check(phtml.includes('延音踏板：补长 6 个音'),
    '网页 HTML 页眉写明踏板补长');
  check(!phtml.includes('1= 3= 5='), '网页谱面不再是一串十六分音符');
  const pxml = pc.call('midi2jianpu_musicxml', -1, 1) || '';
  const pdurs = (pxml.match(/<duration>1920<\/duration>/g) || []).length;
  check(pdurs >= 6, `WASM MusicXML 六个音都补成 4 拍，实际 ${pdurs} 个 1920`);
}
if (aoBytes) {
  const ac = makeCaller(mod);
  ac.setMidi(aoBytes);
  const axml = ac.call('midi2jianpu_musicxml', -1, 1) || '';
  const anotes = (axml.match(/<note>/g) || []).length;
  check(anotes >= 7, `WASM MusicXML 含 7 个真实音符，实际 ${anotes}`);
  check(!axml.includes('声部2'), '清音后不再拆出假声部');
}
if (c7Bytes) {
  const cc = makeCaller(mod);
  cc.setMidi(c7Bytes);
  const chtml = cc.call('midi2jianpu_html', -1, 1) || '';
  // HTML 用的是 <span class='dyn'>p</span> / <span class='wedge'>cresc.</span>，
  // 不是 CLI 文本里的方括号写法。
  check(/<span class='dyn'>p<\/span>/.test(chtml) &&
        /<span class='dyn'>mf<\/span>/.test(chtml) &&
        /<span class='wedge'>cresc\.<\/span>/.test(chtml),
    '网页谱面印出 CC7 带来的 p / mf / cresc.');
  check(chtml.includes('CC7 主音量：补入 8 个力度点'),
    '网页 HTML 页眉写明 CC7 力度点');
}
const pchBytes = readFixture('pedal_channels.mid');
if (pchBytes) {
  check(/延音踏板：补长 1 个音/.test(controllerInfo(pchBytes)),
    `WASM 踏板按通道隔离（只补 1 个音），实际：${controllerInfo(pchBytes)}`);
  // 网页端没有 --no-pickup，稀疏素材会自动判弱起，4 拍音在 MusicXML 里被
  // 拆成 960+960 的连音线；精确时值由 CLI 冒烟 [37] 用 --no-pickup 锁定。
  const gc = makeCaller(mod);
  gc.setMidi(pchBytes);
  const gxml = gc.call('midi2jianpu_musicxml', -1, 1) || '';
  const glong = (gxml.match(/<duration>960<\/duration>/g) || []).length;
  check(glong >= 2 && gxml.includes('<tie '),
    `网页 MusicXML 把补长的 4 拍写成分段连音，实际 ${glong} 段 960`);
}

// 新导出同样返回 char*，网页必须过 UTF8ToString（v1.26.0 在 part_info 上
// 踩过一次 TypeError，上传直接崩）。
const pageHtml2 = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
check(/UTF8ToString\(\s*wasmMod\._midi2jianpu_controller_info/.test(pageHtml2),
  'docs/index.html 的 controller_info 用 UTF8ToString 取了字符串');

// ---- 28. RPN 弯音范围：每通道、可中途改，网页三层输出必须与 CLI 一致 ----
// 旧实现把范围压成一个全局量，最后一个 RPN 覆盖全曲，网页端会把通道 1 的
// 2 半音颤音放大成 12 半音滑音。这里同时锁住导出符号、文件面板与 MusicXML 音高。
function bendRangeInfo(bytes) {
  if (!mod._midi2jianpu_bend_range_info) return '';
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const s = mod.UTF8ToString(mod._midi2jianpu_bend_range_info(ptr, bytes.length));
  mod._free(ptr);
  return s || '';
}
check(typeof mod._midi2jianpu_bend_range_info === 'function',
  'WASM 导出 _midi2jianpu_bend_range_info');
const brcBytes = readFixture('bendrange_channels.mid');
if (brcBytes) {
  const info = bendRangeInfo(brcBytes);
  check(/±12/.test(info) && /按通道与时间生效/.test(info),
    `WASM 报出弯音范围，实际：${info}`);
  const bc = makeCaller(mod);
  bc.setMidi(brcBytes);
  const bx = bc.call('midi2jianpu_musicxml', -1, 1) || '';
  check(/<step>C<\/step><octave>5<\/octave>/.test(bx) &&
        /<step>D<\/step><octave>4<\/octave>/.test(bx),
    '网页 MusicXML 两个通道分别升到 C5 / D4');
  const bh = bc.call('midi2jianpu_html', -1, 1) || '';
  check(bh.includes('弯音范围：±12'), '网页 HTML 页眉写明弯音范围');
  const plainB = readFixture('sample.mid');
  if (plainB) check(bendRangeInfo(plainB) === '',
    '没有 RPN 的普通文件返回空串');
}
const brtBytes = readFixture('bendrange_timeline.mid');
if (brtBytes) {
  check(/±2 \/ ±12/.test(bendRangeInfo(brtBytes)),
    'WASM 列出中途改过的两种范围');
  const bt = makeCaller(mod);
  bt.setMidi(brtBytes);
  const bx2 = bt.call('midi2jianpu_musicxml', -1, 1) || '';
  check(/<step>C<\/step><octave>5<\/octave>/.test(bx2) &&
        /<step>D<\/step><octave>4<\/octave>/.test(bx2),
    '网页 MusicXML 中途改范围不倒灌到前一个音');
}
const brxBytes = readFixture('bendrange_crosstrack.mid');
if (brxBytes) {
  check(/±12/.test(bendRangeInfo(brxBytes)),
    'WASM 认出写在另一条轨上的 RPN');
}
check(/UTF8ToString\(\s*wasmMod\._midi2jianpu_bend_range_info/.test(pageHtml2),
  'docs/index.html 的 bend_range_info 用 UTF8ToString 取了字符串');

// ---- 29. 省略状态字节：网页端也要把系统事件之后的半首曲子读回来 ----
// 旧实现把 meta / SysEx 的状态字节当成 running status，歌词之后的音符
// 会被读成 meta 事件，整段消失。这里锁住新导出、文件面板和 MusicXML。
function runningStatusInfo(bytes) {
  if (!mod._midi2jianpu_running_status_info) return '';
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const s = mod.UTF8ToString(mod._midi2jianpu_running_status_info(ptr, bytes.length));
  mod._free(ptr);
  return s || '';
}
check(typeof mod._midi2jianpu_running_status_info === 'function',
  'WASM 导出 _midi2jianpu_running_status_info');
for (const [name, needHint] of [
  ['running_meta.mid', true],
  ['running_sysex.mid', true],
  ['running_realtime.mid', false],
  ['running_standard.mid', false],
]) {
  const bytes = readFixture(name);
  if (!bytes) continue;
  const info = runningStatusInfo(bytes);
  if (needHint) {
    check(/补回 1 处/.test(info), `${name}：WASM 报出补回处数，实际：${info}`);
  } else {
    check(info === '', `${name}：无需补回时返回空串，实际：${info}`);
  }
  const caller = makeCaller(mod);
  caller.setMidi(bytes);
  const xml = caller.call('midi2jianpu_musicxml', -1, 1) || '';
  check(/<step>C<\/step><octave>4<\/octave>/.test(xml) &&
        /<step>D<\/step><octave>4<\/octave>/.test(xml),
    `${name}：网页 MusicXML 读出 C4 / D4 两个音`);
}
check(/UTF8ToString\(\s*wasmMod\._midi2jianpu_running_status_info/.test(pageHtml2),
  'docs/index.html 的 running_status_info 用 UTF8ToString 取了字符串');

// ---- 30. MIDI Port：网页端同样按 (port, channel) 隔离控制器 ----
// FF 21 被忽略时，port 0 的踏板会补长 port 1 的音、port 0 的 RPN ±12
// 会把 port 1 的默认 ±2 弯音一起放大。这里锁住新导出与文件面板。
function portInfo(bytes) {
  if (!mod._midi2jianpu_port_info) return '';
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const s = mod.UTF8ToString(mod._midi2jianpu_port_info(ptr, bytes.length));
  mod._free(ptr);
  return s || '';
}
check(typeof mod._midi2jianpu_port_info === 'function',
  'WASM 导出 _midi2jianpu_port_info');
const portPedalBytes = readFixture('port_pedal.mid');
if (portPedalBytes) {
  const info = portInfo(portPedalBytes);
  check(/MIDI Port：2 处声明，共 2 个端口/.test(info),
    `port_pedal：WASM 报出端口数，实际：${info}`);
  check(/同通道号跨端口已隔离/.test(info),
    'port_pedal：WASM 说明端口隔离结果');
}
const portBendBytes = readFixture('port_bend.mid');
if (portBendBytes) {
  const caller = makeCaller(mod);
  caller.setMidi(portBendBytes);
  const xml = caller.call('midi2jianpu_musicxml', -1, 1) || '';
  check(/<step>C<\/step><octave>5<\/octave>/.test(xml) &&
        /<step>E<\/step><octave>4<\/octave>/.test(xml),
    'port_bend：网页 MusicXML 是 C5 / E4，不是两个都按 ±12 推到 C5 / D5');
}
const portPrefixBytes = readFixture('port_prefix.mid');
if (portPrefixBytes) {
  check(/通道前缀：1 处（按规范不影响通道消息）/.test(portInfo(portPrefixBytes)),
    'port_prefix：WASM 报出 FF 20 但不重定向通道');
}
for (const name of ['port_prefix_base.mid', 'port_standard.mid', 'sample.mid']) {
  const bytes = readFixture(name);
  if (!bytes) continue;
  check(portInfo(bytes) === '', `${name}：无端口声明时返回空串`);
}
check(/UTF8ToString\(\s*wasmMod\._midi2jianpu_port_info/.test(pageHtml2),
  'docs/index.html 的 port_info 用 UTF8ToString 取了字符串');


// ---- 31. SysEx 鼓模式：网页端也要按 GS/XG 设定丢掉鼓件音 ----
// 旧实现把 0xF0 整段跳过，只按「通道 9 是鼓」硬判定，于是 GS/XG 文件里
// 被 SysEx 设成鼓的 part 会转成 `1,, 2,, #4,,` 一串低音垃圾。这里锁住新
// 导出、文件面板与网页 MusicXML。
function sysExInfo(bytes) {
  if (!mod._midi2jianpu_sysex_info) return '';
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const s = mod.UTF8ToString(mod._midi2jianpu_sysex_info(ptr, bytes.length));
  mod._free(ptr);
  return s || '';
}
check(typeof mod._midi2jianpu_sysex_info === 'function',
  'WASM 导出 _midi2jianpu_sysex_info');
const sxGsBytes = readFixture('sysex_gs_drum.mid');
if (sxGsBytes) {
  const info = sysExInfo(sxGsBytes);
  check(/1 处 GS\/XG 设定/.test(info) && /已跳过 8 个鼓件音/.test(info),
    `sysex_gs_drum：WASM 报出鼓模式与跳过数，实际：${info}`);
  const caller = makeCaller(mod);
  caller.setMidi(sxGsBytes);
  const xml = caller.call('midi2jianpu_musicxml', -1, 1) || '';
  const steps = [...xml.matchAll(/<step>[A-G]<\/step>/g)];
  check(steps.length === 8 && !/<octave>2<\/octave>/.test(xml),
    'sysex_gs_drum：网页 MusicXML 只有 8 个旋律音，没有低八度鼓件音');
}
const sxXgBytes = readFixture('sysex_xg_drum.mid');
if (sxXgBytes) {
  check(/已跳过 8 个鼓件音/.test(sysExInfo(sxXgBytes)),
    'sysex_xg_drum：XG 写法同样被 WASM 认出');
}
const sxResetBytes = readFixture('sysex_gs_reset.mid');
if (sxResetBytes) {
  check(/1 处 GM\/GS\/XG Reset 恢复默认/.test(sysExInfo(sxResetBytes)) &&
        /已跳过 4 个鼓件音/.test(sysExInfo(sxResetBytes)),
    'sysex_gs_reset：WASM 报出 Reset 只撤销后半段');
}
const sxCh9Bytes = readFixture('sysex_ch9_normal.mid');
if (sxCh9Bytes) {
  const caller = makeCaller(mod);
  caller.setMidi(sxCh9Bytes);
  const xml = caller.call('midi2jianpu_musicxml', -1, 1) || '';
  check([...xml.matchAll(/<step>[A-G]<\/step>/g)].length === 16,
    'sysex_ch9_normal：通道 10 改回钢琴后网页 MusicXML 有 16 个音');
}
for (const name of ['sysex_unknown.mid', 'sample.mid', 'port_standard.mid']) {
  const bytes = readFixture(name);
  if (!bytes) continue;
  check(sysExInfo(bytes) === '', `${name}：无 GS/XG 设定时返回空串`);
}
check(/UTF8ToString\(\s*wasmMod\._midi2jianpu_sysex_info/.test(pageHtml2),
  'docs/index.html 的 sysex_info 用 UTF8ToString 取了字符串');


// ---- 32. Bank Select / Program Change：网页端同样按时间轴处理 ----
// 旧实现忽略 CC0 / CC32，XG 用 `Bn 00 7F` 指定的鼓通道会转成假旋律；
// 0xC0 也只记最后一个音色号，中途换乐器时前半首声部被错标。
function bankInfo(bytes) {
  if (!mod._midi2jianpu_bank_info) return '';
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const s = mod.UTF8ToString(mod._midi2jianpu_bank_info(ptr, bytes.length));
  mod._free(ptr);
  return s || '';
}
check(typeof mod._midi2jianpu_bank_info === 'function',
  'WASM 导出 _midi2jianpu_bank_info');
const bxBytes = readFixture('bank_xg_drum.mid');
if (bxBytes) {
  const info = bankInfo(bxBytes);
  check(/2 处 Bank Select/.test(info) && /1 条 XG 鼓组通道/.test(info),
    `bank_xg_drum：WASM 报出 Bank Select 与鼓组通道，实际：${info}`);
  const caller = makeCaller(mod);
  caller.setMidi(bxBytes);
  const xml = caller.call('midi2jianpu_musicxml', -1, 1) || '';
  const steps = [...xml.matchAll(/<step>[A-G]<\/step>/g)];
  check(steps.length === 8 && !/<octave>2<\/octave>/.test(xml),
    'bank_xg_drum：网页 MusicXML 只有 8 个旋律音，没有低八度鼓件音');
}
const bnBytes = readFixture('bank_normal.mid');
if (bnBytes) {
  const caller = makeCaller(mod);
  caller.setMidi(bnBytes);
  const xml = caller.call('midi2jianpu_musicxml', -1, 1) || '';
  check([...xml.matchAll(/<step>[A-G]<\/step>/g)].length >= 16,
    'bank_normal：普通音色库对照的网页 MusicXML 不丢音');
}
const ptBytes = readFixture('program_timeline.mid');
if (ptBytes) {
  const caller = makeCaller(mod);
  caller.setMidi(ptBytes);
  const xml = caller.call('midi2jianpu_musicxml', -1, 1) || '';
  check(/<instrument-name>钢琴<\/instrument-name>/.test(xml) &&
        !/<instrument-name>小提琴<\/instrument-name>/.test(xml),
    'program_timeline：网页 MusicXML 的声部乐器名按首音时刻取钢琴');
}
for (const name of ['program_timeline.mid', 'sample.mid', 'sysex_gs_drum.mid']) {
  const bytes = readFixture(name);
  if (!bytes) continue;
  check(bankInfo(bytes) === '', `${name}：无 Bank Select 时返回空串`);
}
check(/UTF8ToString\(\s*wasmMod\._midi2jianpu_bank_info/.test(pageHtml2),
  'docs/index.html 的 bank_info 用 UTF8ToString 取了字符串');


// ---- 33. --track 按轨隔离：网页端段落选择 ----
// CLI 的 --track 过去只在末尾丢音符，网页则根本没法选段落。现在两者共用
// 解析层的 trackFilter，网页通过 _midi2jianpu_set_track 设置。
check(typeof mod._midi2jianpu_set_track === 'function',
  'WASM 导出 _midi2jianpu_set_track');
check(typeof mod._midi2jianpu_track_info === 'function',
  'WASM 导出 _midi2jianpu_track_info');

function withBytes(name, fn) {
  const bytes = readFixture(name);
  if (!bytes) return;
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  try { fn(ptr, bytes.length); } finally { mod._free(ptr); }
}
function trackInfo(bytes) {
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const s = mod.UTF8ToString(mod._midi2jianpu_track_info(ptr, bytes.length));
  mod._free(ptr);
  return s || '';
}
const tlWasm = readFixture('track_leak.mid');
if (tlWasm) {
  mod._midi2jianpu_set_track(-1);
  check(trackInfo(tlWasm) === '', '默认不指定轨时 track_info 返回空串');
  withBytes('track_leak.mid', (p, n) => {
    check(mod._midi2jianpu_midi_lyric_count(p, n) === 16,
      '默认读取两轨共 16 个歌词音节');
  });

  mod._midi2jianpu_set_track(0);
  const ti0 = trackInfo(tlWasm);
  check(/按轨隔离/.test(ti0) && /轨 0/.test(ti0),
    `选中轨 0 后 track_info 说明隔离范围，实际：${ti0}`);
  withBytes('track_leak.mid', (p, n) => {
    check(mod._midi2jianpu_midi_lyric_count(p, n) === 0,
      '选中轨 0 后网页读到的内置歌词音节数为 0');
  });
  const callerT0 = makeCaller(mod);
  callerT0.setMidi(tlWasm);
  const txt0 = callerT0.call('midi2jianpu_parse', -1, 1) || '';
  check(!/歌词|力度/.test(txt0) || !/p\b/.test(txt0),
    '选中轨 0 后网页简谱不混入别轨的力度记号');

  mod._midi2jianpu_set_track(1);
  withBytes('track_leak.mid', (p, n) => {
    check(mod._midi2jianpu_midi_lyric_count(p, n) === 16,
      '切到轨 1 后网页又读回该轨的 16 个歌词音节');
  });
  check(/轨 1/.test(trackInfo(tlWasm)), 'track_info 跟着段落切换改口');

  // 全局状态：测试完必须复位，否则后面的断言会沿用上一段选择
  mod._midi2jianpu_set_track(-1);
  check(trackInfo(tlWasm) === '', '复位到 -1 后 track_info 重新为空');
}
const tcWasm = readFixture('track_conductor.mid');
if (tcWasm) {
  mod._midi2jianpu_set_track(1);
  withBytes('track_conductor.mid', (p, n) => {
    const fh = mod.UTF8ToString(mod._midi2jianpu_file_header_info(p, n));
    check(typeof fh === 'string', '选段后文件头提示仍能正常返回');
  });
  const callerTc = makeCaller(mod);
  callerTc.setMidi(tcWasm);
  const xmlTc = callerTc.call('midi2jianpu_musicxml', -1, 1) || '';
  check(/<beats>3<\/beats>/.test(xmlTc),
    '选中轨 1 后网页 MusicXML 仍用别轨 conductor 的 3/4 拍');
  mod._midi2jianpu_set_track(-1);
}
check(/UTF8ToString\(\s*wasmMod\._midi2jianpu_track_info/.test(pageHtml2),
  'docs/index.html 的 track_info 用 UTF8ToString 取了字符串');
check(/_midi2jianpu_set_track\(currentTrack\(\)\)/.test(pageHtml2),
  'docs/index.html 转换前按当前下拉框重设段落');
check(/<select id="track"/.test(pageHtml2) && /function fillTrackOptions/.test(pageHtml2),
  'docs/index.html 提供段落下拉框并按 MThd 轨数填充');

// ---- 34. WASM 产物版本必须与源码一致（防止只发 CLI、忘记重编 wasm） ----
// 历史教训：v1.35.0 ~ v1.37.0 的 CLI 都修好了，docs/wasm/ 却一直是 1.34.0 的
// 产物，网页转换器连续三版拿不到修复、页脚版本号也一直滞后。这里直接比对
// version.hpp 与 WASM 生成的页脚，漏重编就当场失败。
const versionHpp = readFileSync(path.join(ROOT, 'include', 'midi2jianpu', 'version.hpp'), 'utf8');
const srcVer = (versionHpp.match(/M2J_VERSION\s+"([^"]+)"/) || [])[1] || '';
const wasmVer = ((htmlLyric || '').match(/<footer[^>]*>[^<]*v([\d.]+)/) || [])[1] || '';
check(/^\d+\.\d+\.\d+$/.test(srcVer), `version.hpp 能读出版本号（${srcVer}）`);
check(srcVer !== '' && srcVer === wasmVer,
  `WASM 产物与源码版本一致（v${srcVer}）`,
  `页脚 v${wasmVer} / 源码 v${srcVer}；改了 src/ 后请重编 docs/wasm/`);

// ---- 35. v1.36.0 CC64 踏板迟滞：网页端也要延到真正的释放点 ----
// 127 -> 50（死区 33..63）-> 0：旧二值判定在 50 处就断开（1 拍），迟滞后
// 延到真正释放点（2 拍）。CLI 有素材和冒烟组，网页端由这里兜住。
const phPath = path.join(FIXTURES, 'pedal_hysteresis.mid');
if (existsSync(phPath)) {
  const ph = makeCaller(mod);
  ph.setMidi(new Uint8Array(readFileSync(phPath)));
  ph.setLyrics('');
  const phXml = ph.call('midi2jianpu_musicxml', -1, 1) || '';
  const pitched = [...phXml.matchAll(/<note\b[\s\S]*?<\/note>/g)]
    .map((m) => m[0]).filter((b) => !/<rest\b/.test(b));
  check(pitched.length === 1, '踏板迟滞素材在网页端解析出 1 个实音', phXml.slice(0, 200));
  check(pitched.length === 1 && /<duration>960<\/duration>/.test(pitched[0])
    && /<type>half<\/type>/.test(pitched[0]),
    'CC64 迟滞：网页 WASM 延到真正释放点（960 tick / half，旧产物是 1 拍）',
    pitched[0] || '');
}

// ---- 36. 截断 MIDI：网页端同样不能越过 buffer 末尾读幻影音符 ----
// 浏览器里最容易遇到的就是「下载到一半的 .mid」。旧 WASM 会继续读线性内存
// 里相邻堆块，2 音素材冒出 10 个音；修复后停在文件末尾并报告数据不完整。
const truncPath = path.join(FIXTURES, 'truncated.mid');
if (existsSync(truncPath)) {
  const tmCaller = makeCaller(mod);
  tmCaller.setMidi(new Uint8Array(readFileSync(truncPath)));
  tmCaller.setLyrics('');
  const tmXml = tmCaller.call('midi2jianpu_musicxml', -1, 1) || '';
  const tmNotes = [...tmXml.matchAll(/<note\b[\s\S]*?<\/note>/g)]
    .map((m) => m[0]).filter((b) => !/<rest\b/.test(b));
  check(tmNotes.length === 2,
    '截断 MIDI 在网页 WASM 里也只出 2 个实音（旧产物会冒出幻影音符）',
    tmXml.slice(0, 200));
  const tmRaw = new Uint8Array(readFileSync(truncPath));
  const tmPtr = mod._malloc(tmRaw.length);
  mod.HEAPU8.set(tmRaw, tmPtr);
  const tmLyric = mod._midi2jianpu_midi_lyric_count(tmPtr, tmRaw.length);
  mod._free(tmPtr);
  check(tmLyric === 0, '截断 MIDI 在网页端不冒出乱码歌词音节');
  withBytes('truncated.mid', (p, n) => {
    const fh = mod.UTF8ToString(mod._midi2jianpu_file_header_info(p, n));
    check(/文件数据不完整/.test(fh), 'file_header_info 向网页报告数据被截断', fh);
  });
}


// ---- 37. v1.39.0 CC66 持音踏板：网页端也要保持踩下瞬间正按着的键 ----
// 3 个和弦音应延到 1920 tick，踩下之后新弹的 D4 仍是 480 tick。旧 WASM 会把
// CC66 当普通控制器跳过，四个音全是 480；controller_info 也要向网页说明。
const sostPath = path.join(FIXTURES, 'sostenuto.mid');
if (existsSync(sostPath)) {
  const sostCaller = makeCaller(mod);
  sostCaller.setMidi(new Uint8Array(readFileSync(sostPath)));
  sostCaller.setLyrics('');
  const sostXml = sostCaller.call('midi2jianpu_musicxml', -1, 1) || '';
  const sostNotes = [...sostXml.matchAll(/<note\b[\s\S]*?<\/note>/g)]
    .map((m) => m[0]).filter((b) => !/<rest\b/.test(b));
  const sostDurs = sostNotes
    .map((b) => (b.match(/<duration>(\d+)<\/duration>/) || [])[1] || '?');
  check(sostDurs.length === 4 &&
    sostDurs.filter((d) => d === '1920').length === 3 &&
    sostDurs.filter((d) => d === '480').length === 1,
    'CC66 在网页 WASM 里保持 3 个和弦音（1920），新弹的音仍是 480',
    sostDurs.join(','));
  withBytes('sostenuto.mid', (p, n) => {
    const ci = mod.UTF8ToString(mod._midi2jianpu_controller_info(p, n));
    check(/持音踏板/.test(ci), 'controller_info 向网页报告持音踏板', ci);
  });
}



// ---- 38. v1.40.0 CC11 渐强渐弱按通道归属 ----
// 旋律(ch0)渐弱、伴奏(ch1)渐强：旧 WASM 会把两条 wedge 合并，网页谱面印
// cresc. 而力度写 ff→pp。v1.43.0 起两个声部各自印自己的渐变，v1.45.0
// 起同轨单 part 的 MusicXML 也按 <voice> 各写一份 dim. / cresc.。
const dcPath = path.join(FIXTURES, 'dyn_channels.mid');
if (existsSync(dcPath)) {
  const dc = makeCaller(mod);
  dc.setMidi(new Uint8Array(readFileSync(dcPath)));
  dc.setLyrics('');
  const dcXml = dc.call('midi2jianpu_musicxml', -1, 1) || '';
  check(/diminuendo/.test(dcXml) && /crescendo/.test(dcXml),
    '网页 WASM 的 MusicXML 两个声部各写自己的渐弱 / 渐强', dcXml.slice(0, 200));
  check(/<voice>1<\/voice>/.test(dcXml) && /<voice>2<\/voice>/.test(dcXml),
    '网页 WASM 的 direction 带 <voice> 归属', dcXml.slice(0, 200));
  const dcHtml = dc.call('midi2jianpu_html', -1, 1) || '';
  check(/>dim\.</.test(dcHtml) && />cresc\.</.test(dcHtml),
    '网页 WASM 的 HTML 两个声部各写自己的渐变（v1.43.0）', dcHtml.slice(0, 200));
  check(/Verse/.test(dcHtml), '网页 WASM 仍显示全局段落名');
}


// ---- 39. v1.41.0 CC67 软踏板：网页端也要衰减起音力度 ----
// 旧 WASM 把 CC67 当普通控制器跳过，播放 JSON 里全是原始 velocity，
// 两处重音都还在；controller_info 也不会提「软踏板」。
const spPath = path.join(FIXTURES, 'soft_pedal.mid');
if (existsSync(spPath)) {
  const sp = makeCaller(mod);
  sp.setMidi(new Uint8Array(readFileSync(spPath)));
  sp.setLyrics('');
  const spNotes = JSON.parse(sp.call('midi2jianpu_get_notes_json', -1, 1) || '[]');
  const spVel = spNotes.map((n) => n.velocity);
  check(spVel.includes(77) && spVel.includes(42) && spVel.includes(110),
    'WASM 播放 JSON 里踏板内 110→77、60→42，踏板外仍是 110', spVel.join(','));
  const spXml = sp.call('midi2jianpu_musicxml', -1, 1) || '';
  check((spXml.match(/<accent\/>/g) || []).length === 1,
    '网页 WASM 的 MusicXML 只剩 1 个重音记号');
  withBytes('soft_pedal.mid', (p, n) => {
    const ci = mod.UTF8ToString(mod._midi2jianpu_controller_info(p, n));
    check(/软踏板/.test(ci), 'controller_info 向网页报告软踏板', ci);
  });
}
// ---- 39b. v1.46.0 软踏板系数可配：网页端也能调强度 / 关闭 ----
// 默认 0.7 把踏板内 110→77、60→42；把系数调到 1 或关闭，网页 JSON 应还原成
// 原始 110 / 60，且 controller_info 不再提软踏板。改完必须把全局系数复位成 0.7，
// 否则后面的测试（含其它曲子的 CC67）会沿用 1.0。
if (existsSync(spPath)) {
  mod._midi2jianpu_set_soft_pedal_scale(1.0);
  const sp1 = makeCaller(mod);
  sp1.setMidi(new Uint8Array(readFileSync(spPath)));
  sp1.setLyrics('');
  const sp1Notes = JSON.parse(sp1.call('midi2jianpu_get_notes_json', -1, 1) || '[]');
  const sp1Vel = sp1Notes.map((n) => n.velocity);
  check(!sp1Vel.includes(77) && !sp1Vel.includes(42) && sp1Vel.includes(110),
    'scale=1.0 网页 JSON 还原原始力度(无衰减)', sp1Vel.join(','));
  withBytes('soft_pedal.mid', (p, n) => {
    const ci = mod.UTF8ToString(mod._midi2jianpu_controller_info(p, n));
    check(!/软踏板/.test(ci), 'scale=1.0 时 controller_info 不报软踏板', ci);
  });

  mod._midi2jianpu_set_soft_pedal_scale(0.0);
  const sp0 = makeCaller(mod);
  sp0.setMidi(new Uint8Array(readFileSync(spPath)));
  sp0.setLyrics('');
  const sp0Notes = JSON.parse(sp0.call('midi2jianpu_get_notes_json', -1, 1) || '[]');
  const sp0Vel = sp0Notes.map((n) => n.velocity);
  check(sp0Vel.includes(110) && !sp0Vel.includes(77),
    'scale=0.0 关闭软踏板，网页 JSON 也不衰减', sp0Vel.join(','));

  mod._midi2jianpu_set_soft_pedal_scale(0.5);
  const sp5 = makeCaller(mod);
  sp5.setMidi(new Uint8Array(readFileSync(spPath)));
  sp5.setLyrics('');
  const sp5Notes = JSON.parse(sp5.call('midi2jianpu_get_notes_json', -1, 1) || '[]');
  const sp5Vel = sp5Notes.map((n) => n.velocity);
  check(sp5Vel.includes(55) && sp5Vel.includes(30) && sp5Vel.includes(110),
    'scale=0.5 网页 JSON 半衰减(110→55、60→30)', sp5Vel.join(','));

  // 复位成默认 0.7，避免污染后续测试
  mod._midi2jianpu_set_soft_pedal_scale(0.7);
}
// ---- 40. v1.42.0 SMF chunk 级边界重同步 ----
// 旧 WASM 遇到 MThd 后的私有 chunk / 写错的首轨长度会直接判「无音符」，
// 网页端只剩一个空谱面。修复后应照常读出 4 个音，并把结构提示送进页眉。
const crPath = path.join(FIXTURES, 'chunk_resync.mid');
if (existsSync(crPath)) {
  mod._midi2jianpu_set_track(-1);
  const cr = makeCaller(mod);
  cr.setMidi(new Uint8Array(readFileSync(crPath)));
  cr.setLyrics('');
  const crXml = cr.call('midi2jianpu_musicxml', -1, 1) || '';
  const crNotes = [...crXml.matchAll(/<note\b[\s\S]*?<\/note>/g)]
    .map((m) => m[0]).filter((b) => !/<rest\b/.test(b));
  check(crNotes.length === 4,
    'WASM 重同步后仍读出 4 个旋律音（旧产物是 0 个）', String(crNotes.length));
  const crHtml = cr.call('midi2jianpu_html', -1, 1) || '';
  check(/文件结构提示/.test(crHtml) && /非 MTrk 扩展块/.test(crHtml) &&
    /重同步 1 条轨道边界/.test(crHtml),
    'WASM HTML 页眉同时写明扩展块与边界重同步', crHtml.slice(0, 220));
  withBytes('chunk_resync.mid', (p, n) => {
    const fh = mod.UTF8ToString(mod._midi2jianpu_file_header_info(p, n));
    check(/文件结构提示/.test(fh) && /重同步/.test(fh),
      'file_header_info 向网页报告 chunk 边界修复', fh);
  });
  withBytes('expression.mid', (p, n) => {
    const fh = mod.UTF8ToString(mod._midi2jianpu_file_header_info(p, n));
    check(!/文件结构提示/.test(fh), '合法 SMF 在网页端不误报结构异常', fh);
  });
}

// ---- 41. v1.43.0 通道级楔形：网页端每个声部各写自己的渐强渐弱 ----
// 旧 WASM 把 wedge 和全局段落名一起塞进「只写第一个声部 / 第一个 part」
// 的门控，第二条轨的 crescendo 连同 wedge stop 一起消失。修复后 MusicXML
// 两个 part 各写一份 wedge，HTML 两行谱各写一个，全局 Verse 仍只出现一次。
const wtPath = path.join(FIXTURES, 'wedge_tracks.mid');
if (existsSync(wtPath)) {
  mod._midi2jianpu_set_track(-1);
  const wt = makeCaller(mod);
  wt.setMidi(new Uint8Array(readFileSync(wtPath)));
  wt.setLyrics('');
  const wtXml = wt.call('midi2jianpu_musicxml', -1, 1) || '';
  const p1 = wtXml.indexOf('<part id="P1"');
  const p2 = wtXml.indexOf('<part id="P2"');
  check(p1 >= 0 && p2 > p1, 'WASM MusicXML 写出两个 part');
  const part1 = wtXml.slice(p1, p2);
  const part2 = wtXml.slice(p2);
  check(/diminuendo/.test(part1) && !/crescendo/.test(part1),
    'WASM P1 只写旋律通道的渐弱');
  check(/crescendo/.test(part2) && !/diminuendo/.test(part2),
    'WASM P2 补写伴奏通道的渐强');
  check((wtXml.match(/<words>Verse<\/words>/g) || []).length === 1,
    'WASM 全局段落名只写一次');
  const wtHtml = wt.call('midi2jianpu_html', -1, 1) || '';
  check(/>dim\.</.test(wtHtml) && />cresc\.</.test(wtHtml),
    'WASM HTML 两行谱各写自己的渐变');
  check((wtHtml.match(/class='section'/g) || []).length === 1,
    'WASM HTML 全局段落名只印一次');
}

// ---- 42. v1.44.0 越界长度字段：网页端按锚点重同步，不误报数据截断 ----
// 旧 WASM 把「声明长度越过文件末尾」一律当成真·截断，两轨并成一轨、
// 段落 #1 选不到旋律，文件面板还误报数据不完整。修复后应读出 4 个音，
// file_header_info / HTML 页眉只报「重同步 1 条轨道边界」。
const olPath = path.join(FIXTURES, 'oversized_len.mid');
if (existsSync(olPath)) {
  withBytes('oversized_len.mid', (p, n) => {
    const fh = mod.UTF8ToString(mod._midi2jianpu_file_header_info(p, n));
    check(/文件结构提示/.test(fh) && /重同步 1 条轨道边界/.test(fh),
      'file_header_info 报告越界长度字段的边界修复', fh);
    check(!/文件数据不完整/.test(fh), '网页端不误报文件数据不完整', fh);
  });
  mod._midi2jianpu_set_track(-1);
  const ol = makeCaller(mod);
  ol.setMidi(new Uint8Array(readFileSync(olPath)));
  ol.setLyrics('');
  const olNotes = JSON.parse(ol.call('midi2jianpu_get_notes_json', -1, 1) || 'null');
  check(Array.isArray(olNotes) && olNotes.length === 4,
    'WASM 越界长度字段后仍读出 4 个旋律音', String(olNotes && olNotes.length));
  const olHtml = ol.call('midi2jianpu_html', -1, 1) || '';
  check(/文件结构提示/.test(olHtml) && !/文件数据不完整/.test(olHtml),
    'WASM HTML 页眉只报结构修复', olHtml.slice(0, 220));

  // 网页段落选择：#1 才是真正的旋律轨，旧产物并轨后这里会是空谱面
  mod._midi2jianpu_set_track(1);
  const ol2 = makeCaller(mod);
  ol2.setMidi(new Uint8Array(readFileSync(olPath)));
  ol2.setLyrics('');
  const ol2Notes = JSON.parse(ol2.call('midi2jianpu_get_notes_json', -1, 1) || 'null');
  check(Array.isArray(ol2Notes) && ol2Notes.length === 4,
    'WASM 段落选择 #1 能选中真正的旋律轨', String(ol2Notes && ol2Notes.length));
  mod._midi2jianpu_set_track(-1);

  withBytes('truncated.mid', (p, n) => {
    const fh = mod.UTF8ToString(mod._midi2jianpu_file_header_info(p, n));
    check(/文件数据不完整/.test(fh) && !/文件结构提示/.test(fh),
      '真·截断文件在网页端仍按 v1.38 报数据不完整', fh);
  });
}

// ---- 43. v1.45.0 同轨多声部：WASM MusicXML 按 <voice> 各写 direction ----
// 旧 WASM 整个 part 只取一个主导通道，第二 / 第三声部的 crescendo 与
// p→ff 力度档位整条丢失。修复后每个 <voice> 各写一份、wedge number
// 递增到 3，direction 带 <voice> 归属，全局段落名仍只写一次。
const vtPath = path.join(FIXTURES, 'voice_trio.mid');
if (existsSync(vtPath)) {
  mod._midi2jianpu_set_track(-1);
  const vt = makeCaller(mod);
  vt.setMidi(new Uint8Array(readFileSync(vtPath)));
  vt.setLyrics('');
  const vtXml = vt.call('midi2jianpu_musicxml', -1, 1) || '';
  check((vtXml.match(/crescendo/g) || []).length === 2 &&
        (vtXml.match(/diminuendo/g) || []).length === 1,
    'WASM 三个声部写出 2 个渐强 + 1 个渐弱');
  check(/number="1"/.test(vtXml) && /number="2"/.test(vtXml) &&
        /number="3"/.test(vtXml),
    'WASM wedge number 按声部递增到 3');
  check(/<direction[^>]*>[\s\S]*?<voice>3<\/voice>[\s\S]*?<\/direction>/.test(vtXml),
    'WASM direction 带 <voice>3 归属');
  check((vtXml.match(/<words>Verse<\/words>/g) || []).length === 1,
    'WASM 全局段落名仍只写一次');

  const dcW = makeCaller(mod);
  dcW.setMidi(new Uint8Array(readFileSync(path.join(FIXTURES, 'dyn_channels.mid'))));
  dcW.setLyrics('');
  const dcXml = dcW.call('midi2jianpu_musicxml', -1, 1) || '';
  check(/crescendo/.test(dcXml) && /<dynamics><p\/>/.test(dcXml),
    'WASM dyn_channels 补回副声部 crescendo 与 p 力度');

  const wsW = makeCaller(mod);
  wsW.setMidi(new Uint8Array(readFileSync(path.join(FIXTURES, 'wedge_tracks.mid'))));
  wsW.setLyrics('');
  const wsXml = wsW.call('midi2jianpu_musicxml', -1, 1) || '';
  check(!wsXml.includes('        <voice>'),
    'WASM 单声部 direction 不写多余的 <voice>');
}

// ---- 44. v1.47.0 键盘大谱表：WASM MusicXML 也排成上下两行谱 ----
// 旧产物整份 part 只挑一个谱号，钢琴左手被塞进高音谱号、满屏加线。修复后
// 声明 <staves>2</staves>、上下谱表各一个谱号，音符带 <staff> 归属。
const gsPath = path.join(FIXTURES, 'grand_staff.mid');
if (existsSync(gsPath)) {
  mod._midi2jianpu_set_track(-1);
  const gs = makeCaller(mod);
  gs.setMidi(new Uint8Array(readFileSync(gsPath)));
  gs.setLyrics('');
  const gsXml = gs.call('midi2jianpu_musicxml', -1, 1) || '';
  check(gsXml.includes('<staves>2</staves>'), 'WASM 大谱表声明两行谱');
  check(gsXml.includes('<clef number="1"><sign>G</sign><line>2</line></clef>') &&
        gsXml.includes('<clef number="2"><sign>F</sign><line>4</line></clef>'),
    'WASM 上下谱表分别是高音 / 低音谱号');
  check((gsXml.match(/<staff>1<\/staff>/g) || []).length >= 8 &&
        (gsXml.match(/<staff>2<\/staff>/g) || []).length >= 5,
    'WASM 音符按音高分流到上下谱表');

  const plainWs = makeCaller(mod);
  plainWs.setMidi(new Uint8Array(readFileSync(path.join(FIXTURES, 'sample.mid'))));
  plainWs.setLyrics('');
  const plainXml = plainWs.call('midi2jianpu_musicxml', -1, 1) || '';
  check(!plainXml.includes('<staves>') && !plainXml.includes('<staff>'),
    'WASM 普通旋律声部仍保持单谱表输出');
}

// ---- 45. v1.48.0 小节中途变速：速度记号保留小节内位置 ----
// 旧产物按小节把速度记号收进 map<bar, mark>，同一小节多个阶跃只留最后一个，
// 且一律写在小节开头 —— 网页导出的 MusicXML 会被 MuseScore 整小节按新速度播。
const mtPath = path.join(FIXTURES, 'midtempo.mid');
if (existsSync(mtPath)) {
  mod._midi2jianpu_set_track(-1);
  const mt = makeCaller(mod);
  mt.setMidi(new Uint8Array(readFileSync(mtPath)));
  mt.setLyrics('');
  const mtXml = mt.call('midi2jianpu_musicxml', -1, 1) || '';
  check(mtXml.includes('<per-minute>90</per-minute>') &&
        mtXml.includes('<per-minute>60</per-minute>'),
    'WASM 同一小节的 90 / 60 两个阶跃都写出来');
  check(mtXml.includes('<offset>480</offset>') &&
        mtXml.includes('<offset>1440</offset>'),
    'WASM 中途变速用 <offset> 标回小节内拍位');
  check((mtXml.match(/<offset>/g) || []).length === 2,
    'WASM 只给中途变速的点写 <offset>');

  const rp = makeCaller(mod);
  rp.setMidi(new Uint8Array(readFileSync(path.join(FIXTURES, 'tempo_ramp.mid'))));
  rp.setLyrics('');
  const rpXml = rp.call('midi2jianpu_musicxml', -1, 1) || '';
  check((rpXml.match(/<offset>960<\/offset>/g) || []).length === 2,
    'WASM 渐快 / 渐慢落定点回到该小节第 3 拍');
}

// ---- 46. v1.49.0 小节中途换力度档：档位写到真实拍位 ----
// 旧产物只在每小节开头取 dynamicAt(barStart)，中途的 p 被 f 顶掉、整条丢失，
// f 也被挤到下一小节 —— 网页导出的谱面力度与 MIDI 播放对不上。
const dsPath = path.join(FIXTURES, 'dyn_step.mid');
if (existsSync(dsPath)) {
  mod._midi2jianpu_set_track(-1);
  const ds = makeCaller(mod);
  ds.setMidi(new Uint8Array(readFileSync(dsPath)));
  ds.setLyrics('');
  const dsXml = ds.call('midi2jianpu_musicxml', -1, 1) || '';
  check(dsXml.includes('<dynamics><ff/></dynamics>') &&
        dsXml.includes('<dynamics><p/></dynamics>') &&
        dsXml.includes('<dynamics><f/></dynamics>') &&
        dsXml.includes('<dynamics><mp/></dynamics>'),
    'WASM 四个力度档位都写出来，中途换档不再整条丢失');
  check(dsXml.includes('<offset>480</offset>') &&
        dsXml.includes('<offset>1440</offset>'),
    'WASM 中途换档用 <offset> 标回小节内拍位');
  check((dsXml.match(/<offset>/g) || []).length === 2,
    'WASM 只给小节中途的换档写 <offset>');

  const vt = makeCaller(mod);
  vt.setMidi(new Uint8Array(readFileSync(path.join(FIXTURES, 'voice_trio.mid'))));
  vt.setLyrics('');
  const vtXml = vt.call('midi2jianpu_musicxml', -1, 1) || '';
  check(!vtXml.includes('<offset>'),
    'WASM 渐变段内部的中间档位不逐个补 <offset>');
}

// ---- 47. v1.50.0 文本谱 / HTML 的中途换档落到真实拍位 ----
// 旧产物只在 openBar 里取一次 dynamicAt，网页谱面同样把第 2 拍的 p 整条丢掉、
// 把 f 顶到下一小节。现在浮标挂在出事那个音头上，样式只在用到时才随页输出
// （没有这种记号的谱子必须保持原样字节）。
if (existsSync(dsPath)) {
  const dsh = makeCaller(mod);
  dsh.setMidi(new Uint8Array(readFileSync(dsPath)));
  dsh.setLyrics('');
  const dsHtml = dsh.call('midi2jianpu_html', -1, 1) || '';
  check((dsHtml.match(/class='dynx'>p</g) || []).length === 1,
    'WASM HTML 把中途换档的 p 浮在第 2 拍那个音头上');
  check((dsHtml.match(/class='dynx'>f</g) || []).length === 1,
    'WASM HTML 的 f 落在第 4 拍，不再顶到下一小节');
  check(dsHtml.includes('.dynx{'),
    'WASM HTML 在用到浮标时随页带 dynx 样式');

  const plainCaller = makeCaller(mod);
  plainCaller.setMidi(new Uint8Array(readFileSync(path.join(FIXTURES, 'chords.mid'))));
  plainCaller.setLyrics('');
  const plainHtml = plainCaller.call('midi2jianpu_html', -1, 1) || '';
  check(!plainHtml.includes('dynx'),
    'WASM 没有中途换档的谱子不输出 dynx 样式（既有输出逐字节不变）');
}

// ---- 48. v1.51.0 调号链路（网页端没有移调参数，锁住共享 core 不被带偏）----
// --transpose 改成「音符 + MIDI 调号一起平移」后，调号解析/中途转调这条
// 共用链路必须一字不动：网页端读同一份 core，1=Bb → 1=D 的唱名与
// MusicXML 的 <fifths> -2 / 2 都要保持原样。
const tkPath = path.join(FIXTURES, 'transpose_key.mid');
if (existsSync(tkPath)) {
  const tk = makeCaller(mod);
  tk.setMidi(new Uint8Array(readFileSync(tkPath)));
  tk.setLyrics('');
  const tkText = tk.call('midi2jianpu_parse', -1, 1) || '';
  check(tkText.includes('1=Bb') && tkText.includes('1=D'),
    'WASM 文本谱仍读作 1=Bb → 1=D（移调改动没有波及不传移调的路径）', tkText);
  check(!tkText.includes('2 3 4 5'),
    'WASM 不带移调时唱名仍是 1 2 3 4');

  const tkXml = tk.call('midi2jianpu_musicxml', -1, 1) || '';
  check(tkXml.includes('<fifths>-2</fifths>') &&
        tkXml.includes('<fifths>2</fifths>'),
    'WASM MusicXML 的调号仍是 -2（Bb）与 2（D）');

  const tkHtml = tk.call('midi2jianpu_html', -1, 1) || '';
  check(tkHtml.includes('1=Bb'),
    'WASM HTML 页眉仍写 1=Bb');
}

// ---- 49. v1.52.0 文本谱和弦并格（三端里只有文本谱是「横排」的）----
// sample.mid 钢琴左手是 C-E-G 三个全音符：旧版一个音印一格，4/4 的小节被
// 写成 12 拍。网页端读同一份 core，文本谱必须同步并成 `1,+3,+5,`，
// 而 HTML（竖排和弦列）与 MusicXML（<chord/>）本来就没错，不能被带偏。
const smPath = path.join(FIXTURES, 'sample.mid');
if (existsSync(smPath)) {
  const sm = makeCaller(mod);
  sm.setMidi(new Uint8Array(readFileSync(smPath)));
  sm.setLyrics('');
  const smText = sm.call('midi2jianpu_parse', -1, 1) || '';
  check(smText.includes('1,+3,+5, - - -'),
    'WASM 文本谱把同拍三音并成一格 `1,+3,+5, - - -`', smText);
  check(!smText.includes('3, - - -'),
    'WASM 文本谱里和弦音不再各占一格');

  const smHtml = sm.call('midi2jianpu_html', -1, 1) || '';
  check(smHtml.includes("class='note chordcol whole'"),
    'WASM HTML 仍用竖排和弦列（chordcol），没被文本谱改动波及');
}

// ---- 50. v1.53.0 时值折算不许把小节撑过拍号（网页端同一份 core）----
// overfull.mid 第 2 小节是「16 分音符 + 3.75 拍休止」，第 3 小节是
// 「四分音符 + 1 拍休止 + 倚音 + 二分音符」。文本谱必须拆成 `0 - -` + `-_.`，
// 倚音也不能再把前面的休止吞掉；HTML 走视觉排版，本来就不受时值字符串影响。
const ofPath = path.join(FIXTURES, 'overfull.mid');
if (existsSync(ofPath)) {
  const of = makeCaller(mod);
  of.setMidi(new Uint8Array(readFileSync(ofPath)));
  of.setLyrics('');
  const ofText = of.call('midi2jianpu_parse', -1, 1) || '';
  check(ofText.includes('0 - - -_.'),
    'WASM 文本谱把 3.75 拍休止拆成 `0 - -` + `-_.`', ofText);
  check(!ofText.includes('0 - - -  |'),
    'WASM 文本谱里休止不再把小节撑过小节线');
  check(ofText.includes("0 (2')5'"),
    'WASM 文本谱保留倚音前面的休止', ofText);

  const ofHtml = of.call('midi2jianpu_html', -1, 1) || '';
  check(ofHtml.includes("class='note sixteenth'") &&
        ofHtml.includes("class='note half'"),
    'WASM HTML 的音符时值排版不受影响');
}

// ---- 51. v1.54.0 门限空档并进前一个音（网页端同一份 core）----
// gate_gap.mid 的四分音符只响 400 tick（DAW 门限 85%），空档 80 tick 在
// 谱面上写不出休止符。修复前文本谱一小节只剩 3 拍、MusicXML 却补出 16 分
// 休止，三端对不上；网页端读同一份 core，必须一起变成四个四分音符。
const ggPath = path.join(FIXTURES, 'gate_gap.mid');
if (existsSync(ggPath)) {
  const gg = makeCaller(mod);
  gg.setMidi(new Uint8Array(readFileSync(ggPath)));
  gg.setLyrics('');
  const ggText = gg.call('midi2jianpu_parse', -1, 1) || '';
  check(ggText.includes('1 2 3 4  |'),
    'WASM 文本谱第 1 小节读作四个四分音符（旧版只有 3 拍）', ggText);
  check(ggText.includes('5 0 6 7  |'),
    'WASM 文本谱保留真四分休止');
  check(!ggText.includes('1_. 2_. 3_. 4_.'),
    'WASM 文本谱不再写成「附点八分」串');

  const ggXml = gg.call('midi2jianpu_musicxml', -1, 1) || '';
  check(!ggXml.includes('<type>16th</type>'),
    'WASM MusicXML 里不再补出假的 16 分休止');
  check(ggXml.includes('<note><rest/><duration>480</duration>'),
    'WASM MusicXML 保留真四分休止');

  const ggHtml = gg.call('midi2jianpu_html', -1, 1) || '';
  check((ggHtml.match(/class='note quarter'/g) || []).length === 8,
    'WASM HTML 仍是 8 个四分音符列（7 音 + 1 休止）');
}

// ---- 52. v1.55.0 复调轨按声部补空档（网页端同一份 core）----
// poly_gap.mid：左手按住全音符让整轨判成复调，右手是 DAW 门限 85% 的
// 四分音符。修复前文本谱一小节只剩 3 拍、MusicXML 补出 7 个 16 分休止，
// 网页端读同一份 core，必须一起变成四个四分音符，左手声部一字不改。
const pgPath = path.join(FIXTURES, 'poly_gap.mid');
if (existsSync(pgPath)) {
  const pg = makeCaller(mod);
  pg.setMidi(new Uint8Array(readFileSync(pgPath)));
  pg.setLyrics('');
  const pgText = pg.call('midi2jianpu_parse', -1, 1) || '';
  check(pgText.includes('1 2 3 4  |'),
    'WASM 文本谱右手第 1 小节读作四个四分音符（旧版只有 3 拍）', pgText);
  check(pgText.includes("5 6 7 1'  |"),
    'WASM 文本谱右手第 2 小节同样读作 4 拍');
  check(!pgText.includes('1_. 2_. 3_. 4_.'),
    'WASM 文本谱不再写成「附点八分」串');
  check(pgText.includes('1, - - -  |'),
    'WASM 文本谱左手全音符仍单独成声部、时值一字不改');

  const pgXml = pg.call('midi2jianpu_musicxml', -1, 1) || '';
  check(!pgXml.includes('<type>16th</type>'),
    'WASM MusicXML 里不再补出假的 16 分休止');
  check(!pgXml.includes('<rest/>'),
    'WASM MusicXML 里不再补出任何假休止');

  const pgHtml = pg.call('midi2jianpu_html', -1, 1) || '';
  check((pgHtml.match(/class='note quarter'/g) || []).length === 8,
    'WASM HTML 是 8 个四分音符列');
  check(pgHtml.includes("class='note whole'"),
    'WASM HTML 保留左手的全音符列');
}

// ---- 53. v1.56.0 复调轨门限因子按声部估（网页端同一份 core）----
// poly_gate.mid：左手 24 个八分连奏音把整轨 dur/ioi 众数锁死在 1.0，
// 右手门限 70% 的 12 个四分音符全被写成附点八分、MusicXML 补出 12 个
// 16 分休止。网页端读同一份 core，必须一起变成四分音符，左手一字不改。
const pgatePath = path.join(FIXTURES, 'poly_gate.mid');
if (existsSync(pgatePath)) {
  const pgt = makeCaller(mod);
  pgt.setMidi(new Uint8Array(readFileSync(pgatePath)));
  pgt.setLyrics('');
  const pgtText = pgt.call('midi2jianpu_parse', -1, 1) || '';
  check(pgtText.includes('1 2 3 4  |'),
    'WASM 文本谱右手第 1 小节读作四个四分音符（旧版是附点八分）', pgtText);
  check(pgtText.includes("5 6 7 1'  |"),
    'WASM 文本谱右手第 2 小节同样读作 4 拍');
  check(pgtText.includes('7 6 5 4  |'),
    'WASM 文本谱右手第 3 小节同样读作 4 拍');
  check(!pgtText.includes('1_. 2_. 3_. 4_.'),
    'WASM 文本谱不再写成「附点八分」串');
  check(pgtText.includes('1,_ #1,_ 2,_'),
    'WASM 文本谱左手 24 个八分连奏音一字不改');
  check(!pgtText.includes('-_  |') && !pgtText.includes('-=  |'),
    'WASM 文本谱末音不被虚增、没有凭空多出第 4 小节');

  const pgtXml = pgt.call('midi2jianpu_musicxml', -1, 1) || '';
  check(!pgtXml.includes('<type>16th</type>'),
    'WASM MusicXML 里不再补出假的 16 分休止');
  check(!pgtXml.includes('<rest/>'),
    'WASM MusicXML 里不再补出任何假休止');

  const pgtHtml = pgt.call('midi2jianpu_html', -1, 1) || '';
  check((pgtHtml.match(/class='note quarter'/g) || []).length === 12,
    'WASM HTML 是 12 个四分音符列');
  check((pgtHtml.match(/class='note eighth'/g) || []).length === 24,
    'WASM HTML 是 24 个八分音符列');
}

// ---- 54. v1.58.0 休止符时值拆分（网页端同一份 core）----
// rest_split.mid：1.75 / 1.25 / 3.75 拍三段不规则休止必须拆成标准时值之和，
// 每个 <note><rest/> 的 <duration> 与 <type>/<dot/> 严格一致，总时长守恒。
const rsPath = path.join(FIXTURES, 'rest_split.mid');
if (existsSync(rsPath)) {
  const rst = makeCaller(mod);
  rst.setMidi(new Uint8Array(readFileSync(rsPath)));
  rst.setLyrics('');
  const rsText = rst.call('midi2jianpu_parse', -1, 1) || '';
  check(rsText.includes('1= 0 - - -_.  |') && rsText.includes('2 0 - -  |'),
    'WASM 文本谱不受拆分影响：前两小节仍各守恒 4 拍', rsText);
  check(rsText.includes('3= 0. -= 4= 0 -= 5_  |'),
    'WASM 最后一小节也拆段并守恒 4 拍（v1.59.0）', rsText);

  const rsXml = rst.call('midi2jianpu_musicxml', -1, 1) || '';
  check(rsXml.includes('<score-partwise'), 'WASM 导出 MusicXML');
  check(!rsXml.includes('<duration>840</duration>') &&
        !rsXml.includes('<duration>600</duration>') &&
        !rsXml.includes('<duration>1800</duration>'),
    'WASM 三段不规则间隙不再各写成一个近似休止符');
  check(rsXml.includes('<note><rest/><duration>720</duration><voice>1</voice>'
        + '<type>quarter</type><dot/></note>'),
    'WASM 1.75 拍拆出附点四分休止 720');
  check(rsXml.includes('<note><rest/><duration>360</duration><voice>1</voice>'
        + '<type>eighth</type><dot/></note>'),
    'WASM 3.75 拍拆出附点八分休止 360');

  const TP = { whole: 4, half: 2, quarter: 1, eighth: 0.5,
               '16th': 0.25, '32nd': 0.125, '64th': 0.0625 };
  const divM = rsXml.match(/<divisions>(\d+)<\/divisions>/);
  const div = divM ? Number(divM[1]) : 480;
  const restLines = (rsXml.match(/<note><rest\/>[^\n]*<\/note>/g) || []);
  let rsBad = 0;
  for (const line of restLines) {
    const dm = line.match(/<duration>(\d+)<\/duration>/);
    const tm = line.match(/<type>([^<]+)<\/type>/);
    if (!dm || !tm) continue;
    let want = TP[tm[1]] === undefined ? 1 : TP[tm[1]];
    if (line.includes('<dot/>')) want *= 1.5;
    if (Math.abs(Number(dm[1]) / div - want) > 1e-6) rsBad++;
  }
  check(rsBad === 0, 'WASM 每个休止符 duration 与 type/dot 严格一致',
    String(rsBad));
  check(restLines.length === 7, 'WASM 共 7 个休止符（6 段拆分 + 1 个精确对照）',
    String(restLines.length));
  const rsSums = [...rsXml.matchAll(/<measure[^>]*>([\s\S]*?)<\/measure>/g)]
    .map(m => [...m[1].matchAll(/<duration>(\d+)<\/duration>/g)]
      .reduce((a, d) => a + Number(d[1]), 0));
  check(JSON.stringify(rsSums) === JSON.stringify([1920, 1920, 1920]),
    'WASM 三个小节总时长都守恒为 1920 tick', JSON.stringify(rsSums));
}

// ---- 55. v1.59.0 小节中间休止符精确拆段（网页端同一份 core）----
// rest_midbar.mid：1.75 / 1.25 拍两段间隙夹在小节中间，后面紧跟音头。
// 旧版按最近档记成 0. / 0，第 1 小节读 3.5 拍；新版拆成 0. -= / 0 -=，
// 两小节都守恒 4 拍。网页端读同一份 core，必须一起修好。
const rmPath = path.join(FIXTURES, 'rest_midbar.mid');
if (existsSync(rmPath)) {
  const rm = makeCaller(mod);
  rm.setMidi(new Uint8Array(readFileSync(rmPath)));
  rm.setLyrics('');
  const rmText = rm.call('midi2jianpu_parse', -1, 1) || '';
  check(rmText.includes('1= 0. -= 2= 0 -= 3_  |'),
    'WASM 两段不规则休止精确拆成 0. -= / 0 -=', rmText);
  check(!rmText.includes('1= 0. 2= 0 3_'),
    'WASM 旧的按最近档近似写法不再出现', rmText);
  check(rmText.includes('4 5 6 7  |'),
    'WASM 第 2 小节四个四分音符逐字节不变', rmText);

  const rmXml = rm.call('midi2jianpu_musicxml', -1, 1) || '';
  const rmSums = [...rmXml.matchAll(/<measure[^>]*>([\s\S]*?)<\/measure>/g)]
    .map(m => [...m[1].matchAll(/<duration>(\d+)<\/duration>/g)]
      .reduce((a, d) => a + Number(d[1]), 0));
  check(JSON.stringify(rmSums) === JSON.stringify([1920, 1920]),
    'WASM 两小节总时长都守恒 1920 tick', JSON.stringify(rmSums));

  const rmHtml = rm.call('midi2jianpu_html', -1, 1) || '';
  check(rmHtml.includes("class='note sixteenth'"),
    'WASM HTML 十六分音符排版不受休止拆段影响', rmHtml.slice(-200));
}


// ---- 56. v1.60.0 HTML 谱面附点标记（网页端同一份 core）----
// html_dots.mid 把 0.375 / 0.75 / 1.5 拍的附点单音、附点休止符、柱式和弦
// 与 3 拍延音线长音放在同一份素材里。旧版 HTML 一个 dotted class 都没有，
// 网页端读同一份 core，必须一起把 CSS 的 .dotted .num::after 接上。
const hdpPath = path.join(FIXTURES, 'html_dots.mid');
if (existsSync(hdpPath)) {
  const hdp = makeCaller(mod);
  hdp.setMidi(new Uint8Array(readFileSync(hdpPath)));
  hdp.setLyrics('');
  const hdpText = hdp.call('midi2jianpu_parse', -1, 1) || '';
  check(hdpText.includes('1_. 2=. 3=. 4. 5  |'),
    'WASM 文本谱附点记号不变', hdpText);
  check(hdpText.includes('0_.'),
    'WASM 文本谱保留附点八分休止', hdpText);

  const hdpHtml = hdp.call('midi2jianpu_html', -1, 1) || '';
  check((hdpHtml.match(/class='note eighth dotted'/g) || []).length === 3,
    'WASM HTML 两处 0.75 拍单音与附点八分休止都画点');
  check((hdpHtml.match(/class='note sixteenth dotted'/g) || []).length === 2,
    'WASM HTML 两个 0.375 拍画附点十六分');
  check((hdpHtml.match(/class='note quarter dotted'/g) || []).length === 2,
    'WASM HTML 1.5 拍单音与和弦都画附点四分');
  check((hdpHtml.match(/class='tone dotted'/g) || []).length === 3,
    'WASM HTML 三串柱式和弦各只画一个点（挂在最低音）');
  check(!hdpHtml.includes("class='note chordcol eighth dotted'"),
    'WASM HTML 和弦整列不挂 dotted');
  check(!hdpHtml.includes("class='note half dotted'") &&
        !hdpHtml.includes("class='note whole dotted'"),
    'WASM HTML 3 拍 / 6 拍靠延音线表达，不画附点');

  const hdpXml = hdp.call('midi2jianpu_musicxml', -1, 1) || '';
  check((hdpXml.match(/<dot\/>/g) || []).length >= 16,
    'WASM MusicXML 仍有 <dot/> 作真值');
}


// ---- 57. v1.61.0 HTML 休止符精确拆列（网页端同一份 core）----
// html_rests.mid 把 1.75 / 1.25 / 2.5 / 2.25 拍四段不规则间隙与
// 0.75 / 1.0 拍两个精确档放在同一份素材里。旧版 HTML 用 durStyleOf()
// 的最近档把 1.75 拍画成 1.5 拍、1.25 拍画成 1 拍，网页端读同一份
// core，必须一起按精确档位之和拆成多列。
const hrpPath = path.join(FIXTURES, 'html_rests.mid');
if (existsSync(hrpPath)) {
  const hrp = makeCaller(mod);
  hrp.setMidi(new Uint8Array(readFileSync(hrpPath)));
  hrp.setLyrics('');
  const hrpText = hrp.call('midi2jianpu_parse', -1, 1) || '';
  check(hrpText.includes('0. -= 2= 0 -= 3_  |'),
    'WASM 文本谱 1.75 / 1.25 拍精确拆段不变', hrpText);
  check(hrpText.includes('0 - -_ 6=') && hrpText.includes("0 - -= 1'= 0"),
    'WASM 文本谱 2.5 / 2.25 拍精确拆段不变', hrpText);

  const hrpHtml = hrp.call('midi2jianpu_html', -1, 1) || '';
  check((hrpHtml.match(/<span class='num'>0<\/span>/g) || []).length === 10,
    'WASM HTML 四段拆列 + 两个精确档共 10 个 0 列');
  const hrp16 = "<span class='note sixteenth'><span class='oct'></span>" +
                "<span class='core'><span class='num'>0</span>";
  check(hrpHtml.split(hrp16).length - 1 === 3,
    'WASM HTML 1.75 / 1.25 / 2.25 拍各补一个十六分休止续列');
  const hrp8 = "<span class='note eighth'><span class='oct'></span>" +
               "<span class='core'><span class='num'>0</span>";
  check(hrpHtml.split(hrp8).length - 1 === 1,
    'WASM HTML 2.5 拍第二段是八分休止列');
  check((hrpHtml.match(/--n:1/g) || []).length === 2,
    'WASM HTML 2.5 / 2.25 拍首段是二分休止');
  check((hrpHtml.match(/class='note eighth dotted'/g) || []).length === 1,
    'WASM HTML 0.75 拍精确档仍是单列附点八分');

  const hrpXml = hrp.call('midi2jianpu_musicxml', -1, 1) || '';
  check((hrpXml.match(/<rest/g) || []).length === 10,
    'WASM MusicXML 也是 10 个 rest note，与 HTML 逐列对应');
}

// ---- 58. v1.70.0 大谱表跨谱表楔形：WASM 起止落同一谱表 ----
// 旧产物每条 <direction> 的 <staff> 各自按拍位取：渐强起点在上行谱、终点
// 在下行谱，hairpin 被拆成两段断裂的楔形。修复后以起点谱表为锚，stop 与
// 起音共用同一 <staff>，整条楔形留在同一行谱。
const gswPath = path.join(FIXTURES, 'grand_staff_wedge.mid');
if (existsSync(gswPath)) {
  mod._midi2jianpu_set_track(-1);
  const gsw = makeCaller(mod);
  gsw.setMidi(new Uint8Array(readFileSync(gswPath)));
  gsw.setLyrics('');
  const gswXml = gsw.call('midi2jianpu_musicxml', -1, 1) || '';
  check(/<staves>2<\/staves>/.test(gswXml),
    'WASM 跨谱表楔形素材被判为大谱表');
  const wstaffs = [];
  for (const blk of gswXml.match(/<direction\b[^>]*>[\s\S]*?<\/direction>/g) || []) {
    if (blk.includes('<wedge')) {
      const m = blk.match(/<staff>(\d+)<\/staff>/);
      wstaffs.push(m ? m[1] : null);
    }
  }
  check(wstaffs.length === 2 && wstaffs[0] === '1' && wstaffs[1] === '1',
    'WASM crescendo 起与 stop 止都落 staff 1（旧产物 stop 落 staff 2），实际 ' +
    JSON.stringify(wstaffs));
}

// ---- 59. v1.80.0 旧编码 MIDI：WASM 与 CLI 走同一条 UTF-8 归一 ----
// 文本 meta 是裸字节。网页端把 .mid 读成 Uint8Array 直接喂进 WASM，若解析层
// 不归一，UTF8ToString 会把 GBK / Shift-JIS 字节变成 U+FFFD；MusicXML 更是
// 整份打不开。三份素材同源，GBK 版与 UTF-8 版的 MusicXML 必须逐字节一致。
const lgPath = path.join(FIXTURES, 'legacy_gbk.mid');
const luPath = path.join(FIXTURES, 'legacy_utf8.mid');
const lsPath = path.join(FIXTURES, 'legacy_sjis.mid');
if (existsSync(lgPath) && existsSync(luPath) && existsSync(lsPath)) {
  mod._midi2jianpu_set_track(-1);
  const lc = makeCaller(mod);
  lc.setLyrics('');
  lc.setMidi(new Uint8Array(readFileSync(lgPath)));
  const lcgXml = lc.call('midi2jianpu_musicxml', -1, 1) || '';
  const lcgHtml = lc.call('midi2jianpu_html', -1, 1) || '';
  lc.setMidi(new Uint8Array(readFileSync(luPath)));
  const lcuXml = lc.call('midi2jianpu_musicxml', -1, 1) || '';
  lc.setMidi(new Uint8Array(readFileSync(lsPath)));
  const lcsXml = lc.call('midi2jianpu_musicxml', -1, 1) || '';
  check(lcgXml === lcuXml && lcgXml.includes('副歌段落'),
    'WASM 把 GBK 文本 meta 归一后，与 UTF-8 对照素材的 MusicXML 逐字节一致');
  check(lcgHtml.includes('主旋律 钢琴') && !lcgHtml.includes('\uFFFD'),
    'WASM HTML 的中文轨名正常，没有替换字符');
  check(lcsXml.includes('サビ段落') && lcsXml.includes('の') &&
    !lcsXml.includes('\uFFFD'),
    'WASM 也能解 Shift-JIS 的假名段落名与歌词');
}

// ---- 60. v1.86.0 越界点事件：网页端也不再谎报变拍号 / 变速 / 转调 ----
// CLI 冒烟 [99] 覆盖三端，但网页跑的是 WASM 编译出来的同一份 midifile.cpp。
// 这里端到端确认 docs/wasm/ 里的产物确实带上了修复（漏重编就会红）：
// 1 小节 4 个音的谱面页眉必须如实提示「已丢弃 N 个越界事件」，而不是
// 「4/4 → 3/4(第11小节)」「♩=120 → 256」「1=C → 1=D」「·小提琴」。
const sePath = path.join(FIXTURES, 'stray_events.mid');
if (existsSync(sePath)) {
  mod._midi2jianpu_set_track(-1);
  const sc = makeCaller(mod);
  sc.setLyrics('');
  sc.setMidi(new Uint8Array(readFileSync(sePath)));
  const seHtml = sc.call('midi2jianpu_html', -1, 1) || '';
  const seXml = sc.call('midi2jianpu_musicxml', -1, 1) || '';
  check(seHtml.includes('已丢弃') && seHtml.includes('曲长超出谱面上限 512 小节'),
    'WASM HTML 页眉如实提示已丢弃越界事件', seHtml.slice(0, 300));
  check(!seHtml.includes('→ 3/4') && !seHtml.includes('→ 256') &&
        !seHtml.includes('→ 1=D') && !seHtml.includes('小提琴'),
    'WASM HTML 不再谎报变拍号 / 变速 / 转调 / 乐器名', seHtml.slice(0, 300));
  check(seHtml.includes('1 2 3 4') || seHtml.includes('1</span>'),
    'WASM 仍照常输出 4 个界内音符', seHtml.slice(0, 300));
  check(seHtml.length < 1024 * 1024 && seXml.length < 1024 * 1024,
    'WASM HTML / MusicXML 体积有界');
}

// ---- 61. v1.87.0 解析期事件过闸：网页端也不铺幽灵长音、不报幽灵诊断 ----
// 踏板 / SysEx / FF21 / CC7 在解析循环里就被消费掉，漏重编 WASM 就会让
// 网页端继续铺 256 个空小节、页眉凭空报出「SysEx 鼓模式」「MIDI Port」等。
const v87PedPath = path.join(FIXTURES, 'stray_pedal.mid');
const v87DiagPath = path.join(FIXTURES, 'stray_diag.mid');
if (existsSync(v87PedPath) && existsSync(v87DiagPath)) {
  mod._midi2jianpu_set_track(-1);
  const v87Caller = makeCaller(mod);
  v87Caller.setLyrics('');
  v87Caller.setMidi(new Uint8Array(readFileSync(v87PedPath)));
  const v87PedHtml = v87Caller.call('midi2jianpu_html', -1, 1) || '';
  check(v87PedHtml.includes('已丢弃') && v87PedHtml.includes('曲长超出谱面上限 512 小节'),
    'WASM 页眉如实提示已丢弃越界抬踏板', v87PedHtml.slice(0, 300));
  check(!v87PedHtml.includes('已截断') && !v87PedHtml.includes('弱起 3 拍'),
    'WASM 不再把音符夹成幽灵长音、也不谎报弱起', v87PedHtml.slice(0, 300));
  check(v87PedHtml.length < 30000,
    'WASM HTML 体积有界（旧版约 615 KB）', v87PedHtml.length);
  v87Caller.setMidi(new Uint8Array(readFileSync(v87DiagPath)));
  const v87DiagHtml = v87Caller.call('midi2jianpu_html', -1, 1) || '';
  for (const ghost of ['SysEx 鼓模式', 'MIDI Port', '通道前缀',
                       'CC7 主音量', '音色库/音色设定', '小提琴']) {
    check(!v87DiagHtml.includes(ghost), `WASM 页眉不再凭空报出 ${ghost}`,
      v87DiagHtml.slice(0, 300));
  }
  check(v87DiagHtml.includes('已丢弃') && v87DiagHtml.includes('钢琴'),
    'WASM 诊断素材仍保留界内钢琴音色并如实提示', v87DiagHtml.slice(0, 300));
}

// ---- 62. v1.88.0 护栏收口：网页端不再因合法极晚长音铺 6000 个空小节 ----
// CLI 冒烟 [101] 覆盖三端，这里端到端确认 docs/wasm/ 里的 .wasm 确实带上
// 512 小节上限（漏重编就会是 2.46 MB HTML + 「已截断 2 个」）。
const v88LatePath = path.join(FIXTURES, 'late_note.mid');
if (existsSync(v88LatePath)) {
  mod._midi2jianpu_set_track(-1);
  const v88Caller = makeCaller(mod);
  v88Caller.setLyrics('');
  v88Caller.setMidi(new Uint8Array(readFileSync(v88LatePath)));
  const v88Html = v88Caller.call('midi2jianpu_html', -1, 1) || '';
  const v88Xml = v88Caller.call('midi2jianpu_musicxml', -1, 1) || '';
  check(v88Html.includes('已截断 1 个音符') && v88Html.includes('曲长超出谱面上限 512 小节'),
    'WASM 页眉如实提示长曲截断 1 个（v1.203 起不再一口咬定损坏）', v88Html.slice(0, 300));
  check(!v88Html.includes('已截断 2 个'),
    'WASM 不再把同一个音重复计成 2 个', v88Html.slice(0, 300));
  check(v88Html.length < 30000 && v88Xml.length < 30000,
    'WASM HTML / MusicXML 体积有界（旧版 2.46 MB / 888 KB）',
    v88Html.length + ' / ' + v88Xml.length);
  check(v88Html.includes('1 2 3 4') || v88Html.includes('1</span>'),
    'WASM 仍照常输出 4 个界内音符', v88Html.slice(0, 300));
}

// ---- 63. v1.89.0 护栏与拍号解耦：网页端同样不误杀、不放大 ----
// CLI 冒烟 [102] 覆盖三端，这里端到端确认 docs/wasm/ 里的 .wasm 确实带上
// 「固定 4/4 基准 cap + 离谱拍号校验」（漏重编就会是 128 音 / 49 MB HTML）。
const v89ShortPath = path.join(FIXTURES, 'edge', 'short_meter.mid');
const v89AbsurdPath = path.join(FIXTURES, 'absurd_meter.mid');
if (existsSync(v89ShortPath) && existsSync(v89AbsurdPath)) {
  mod._midi2jianpu_set_track(-1);
  const v89Caller = makeCaller(mod);
  v89Caller.setLyrics('');
  v89Caller.setMidi(new Uint8Array(readFileSync(v89ShortPath)));
  const v89ShortHtml = v89Caller.call('midi2jianpu_html', -1, 1) || '';
  check(!v89ShortHtml.includes('已截断') &&
        !v89ShortHtml.includes('时间轴跨度异常'),
    'WASM 短拍号长曲不再谎报截断 / 时间轴异常', v89ShortHtml.slice(0, 300));
  check(v89ShortHtml.includes('1/16') && v89ShortHtml.includes('4/4'),
    'WASM 仍照常显示合法的 1/16 → 4/4 变拍号', v89ShortHtml.slice(0, 300));
  check((v89ShortHtml.match(/class='note/g) || []).length > 100,
    'WASM 短拍号长曲的 160 个音照常出谱',
    (v89ShortHtml.match(/class='note/g) || []).length);

  v89Caller.setMidi(new Uint8Array(readFileSync(v89AbsurdPath)));
  const v89AbsurdHtml = v89Caller.call('midi2jianpu_html', -1, 1) || '';
  const v89AbsurdXml = v89Caller.call('midi2jianpu_musicxml', -1, 1) || '';
  check(!v89AbsurdHtml.includes('255/1') && !v89AbsurdHtml.includes('1/256'),
    'WASM 页眉不再出现离谱拍号', v89AbsurdHtml.slice(0, 300));
  check(v89AbsurdHtml.length < 300000 && v89AbsurdXml.length < 150000,
    'WASM HTML / MusicXML 体积有界（旧版 49.5 MB / 5.35 MB）',
    v89AbsurdHtml.length + ' / ' + v89AbsurdXml.length);
  check(v89AbsurdHtml.includes('已截断 1 个越界音符'),
    'WASM 仍如实提示极长音被截断', v89AbsurdHtml.slice(0, 300));
}
// ---- 64. v1.90.0 页眉转义：网页端同样不注入可执行脚本 ----
// 网页端走同一个 html_writer.cpp；漏重编 docs/wasm/ 时旧 .wasm 仍会
// 把 0x03 轨名原样拼进 <div class="meta">，这一组能直接抓到。
const v90InjectPath = path.join(FIXTURES, 'html_meta_inject.mid');
if (existsSync(v90InjectPath)) {
  mod._midi2jianpu_set_track(-1);
  const v90Caller = makeCaller(mod);
  v90Caller.setLyrics('');
  v90Caller.setMidi(new Uint8Array(readFileSync(v90InjectPath)));
  const v90Html = v90Caller.call('midi2jianpu_html', -1, 1) || '';
  check(!v90Html.includes('<script>alert(1)</script>'),
    'WASM HTML 不含可执行的注入脚本', v90Html.slice(0, 300));
  check(v90Html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'),
    'WASM 页眉轨名转义成实体', v90Html.slice(0, 300));
  check(v90Html.includes('A&amp;B') && !v90Html.includes('A&amp;amp;B'),
    'WASM 的 & 只转义一次，没有双重转义', v90Html.slice(0, 300));
  check((v90Html.match(/<script/g) || []).length === 0,
    'WASM 未开播放器时整份页面没有 script 标签', v90Html.slice(0, 300));
  check(v90Html.includes('class=\'note'),
    'WASM 转义后谱面音符照常出谱', v90Html.slice(0, 300));
}

// ---- 65. v1.100.0 外部歌词时间轴越界：网页端也不把歌词挂到曲首 ----
// 网页端的 set_lyrics 走同一个 parseLrcText；漏重编 docs/wasm/ 时旧 .wasm
// 仍会把 [offset:999999999999] 环绕后的假 tick 当真。
if (existsSync(v90InjectPath)) {
  const v100Caller = makeCaller(mod);
  v100Caller.setMidi(new Uint8Array(readFileSync(v90InjectPath)));
  v100Caller.setLyrics('[00:00.00]你好\n[00:01.00]世界\n');
  const v100OkHtml = v100Caller.call('midi2jianpu_html', -1, 1) || '';
  check(v100OkHtml.includes("<span class='lyric'>你</span>") &&
        v100OkHtml.includes("<span class='lyric'>世</span>"),
    'WASM 正常 LRC 两个词都出谱', v100OkHtml.slice(0, 300));
  v100Caller.setLyrics('[offset:999999999999]\n[00:00.00]你好\n[00:01.00]世界\n');
  const v100BadHtml = v100Caller.call('midi2jianpu_html', -1, 1) || '';
  check(!v100BadHtml.includes("<span class='lyric'>世</span>") &&
        !v100BadHtml.includes("<span class='lyric'>你</span>"),
    'WASM 越界 LRC 不再把歌词错挂到曲首', v100BadHtml.slice(0, 300));
  check(v100BadHtml.includes('class=\'note'),
    'WASM 越界歌词不影响音符照常出谱', v100BadHtml.slice(0, 300));
  v100Caller.setLyrics('[99999999:00.00]你好\n');
  const v100StampHtml = v100Caller.call('midi2jianpu_html', -1, 1) || '';
  check(!v100StampHtml.includes("<span class='lyric'>你</span>"),
    'WASM 巨大时间戳同样不产出错挂歌词', v100StampHtml.slice(0, 300));
  v100Caller.setLyrics('');
}

// ---- 66. v1.102.0 LRC 首行 UTF-8 BOM：网页端也不静默丢词 ----
// set_lyrics 传进来的 JS 字符串由 stringToUTF8 编成 EF BB BF 开头；
// parseLrcTextImpl 要求 line[0]=='['，旧版首行整行被跳过。
if (existsSync(v90InjectPath)) {
  const v102Caller = makeCaller(mod);
  v102Caller.setMidi(new Uint8Array(readFileSync(v90InjectPath)));
  v102Caller.setLyrics('\uFEFF[00:00.00]你好\n[00:01.00]世界\n');
  const v102BomHtml = v102Caller.call('midi2jianpu_html', -1, 1) || '';
  check(v102BomHtml.includes("<span class='lyric'>你</span>") &&
        v102BomHtml.includes("<span class='lyric'>世</span>"),
    'WASM LRC 首行带 UTF-8 BOM 两行词都出谱', v102BomHtml.slice(0, 300));
  check(!v102BomHtml.includes('\uFFFD'),
    'WASM BOM 不产生 U+FFFD 替换字符', v102BomHtml.slice(0, 300));
  v102Caller.setLyrics('[00:00.00]你好\n[00:01.00]世界\n');
  const v102PlainHtml = v102Caller.call('midi2jianpu_html', -1, 1) || '';
  check(v102PlainHtml.includes("<span class='lyric'>你</span>") &&
        v102PlainHtml.includes("<span class='lyric'>世</span>"),
    'WASM 无 BOM 对照仍逐字节一致', v102PlainHtml.slice(0, 300));
  v102Caller.setLyrics('');
}

// ---- 67. v1.103.0 外部歌词控制字符：网页端也不再印裸 C0 / DEL ----
// set_lyrics 传进来的是 JS 字符串（已是 Unicode），不做字节转码；但纯文本
// 入口的 sanitizeLyricControls 对三端一视同仁。MusicXML 的 xmlEscape() 早就
// 会丢 C0，HTML 页眉转义却不会 —— 同一份词在网页端 HTML 里留下非法控制字节。
if (existsSync(v90InjectPath)) {
  const v103Caller = makeCaller(mod);
  v103Caller.setMidi(new Uint8Array(readFileSync(v90InjectPath)));
  v103Caller.setLyrics('[00:00.00]你\u0001\u007F好\n[00:01.00]世界\n');
  const v103Html = v103Caller.call('midi2jianpu_html', -1, 1) || '';
  check(v103Html.includes("<span class='lyric'>你</span>") &&
        v103Html.includes("<span class='lyric'>好</span>"),
    'WASM LRC 里的裸 C0/DEL 被过滤，中文仍完整出谱', v103Html.slice(0, 300));
  check(!/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/.test(v103Html),
    'WASM HTML 不含任何裸 C0 / DEL 控制字符', v103Html.slice(0, 300));
  const v103Xml = v103Caller.call('midi2jianpu_musicxml', -1, 1) || '';
  check(!/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/.test(v103Xml),
    'WASM MusicXML 同样不含裸控制字符', v103Xml.slice(0, 300));
  v103Caller.setLyrics('\uFEFF[00:00.00]你好\n[00:01.00]世界\n');
  const v103Bom = v103Caller.call('midi2jianpu_html', -1, 1) || '';
  check(v103Bom.includes("<span class='lyric'>你</span>") &&
        v103Bom.includes("<span class='lyric'>世</span>"),
    'WASM UTF-8 BOM 首行仍不丢词（v1.102.0 零回归）', v103Bom.slice(0, 300));
  v103Caller.setLyrics('[00:00.00]你好\n[00:01.00]世界\n');
  const v103Plain = v103Caller.call('midi2jianpu_html', -1, 1) || '';
  check(v103Plain.includes("<span class='lyric'>你</span>") &&
        v103Plain.includes("<span class='lyric'>世</span>"),
    'WASM 正常 LRC 逐字节零回归', v103Plain.slice(0, 300));
  v103Caller.setLyrics('');
}

// ---- 68. v1.104.0 网页端歌词上传字节解码：覆盖 GBK / UTF-16 / UTF-8 ----
// 旧版网页用 FileReader.readAsText(f) 默认 UTF-8 读上传歌词，GBK / UTF-16 在
// 进 WASM 前就被浏览器折成 U+FFFD；v1.104.0 改为 readAsArrayBuffer 取原始字节，
// 交给新增的 _midi2jianpu_decode_lyric_file（包装 CLI 的 normalizeLyricFileBytes，
// 与 CLI 读盘入口同款解码）。本组直接调该导出，断言各编码正确还原中文、无 U+FFFD。
{
  const fn = mod._midi2jianpu_decode_lyric_file;
  check(typeof fn === 'function', 'WASM 导出 _midi2jianpu_decode_lyric_file 存在');
  function hexBytes(hex) {
    const out = new Uint8Array(hex.length / 2);
    for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(i * 2, 2), 16);
    return out;
  }
  function decodeBytes(hex) {
    const bytes = hexBytes(hex);
    const ptr = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, ptr);
    const sptr = fn(ptr, bytes.length);
    const txt = sptr ? mod.UTF8ToString(sptr) : '';
    mod._free(ptr);
    return txt;
  }
  const gbk = decodeBytes('C4E3BAC3');            // GBK 你好
  check(gbk === '你好', 'GBK 字节解码为「你好」', gbk);
  check(!gbk.includes('�'), 'GBK 解码无 U+FFFD', gbk);

  const u16 = decodeBytes('FFFE604F7D59');        // UTF-16LE BOM + 你好
  check(u16 === '你好', 'UTF-16LE BOM 解码为「你好」', u16);
  check(!u16.includes('�'), 'UTF-16LE 解码无 U+FFFD', u16);

  const u8 = decodeBytes('E4BDA0E5A5BD');         // UTF-8 你好
  check(u8 === '你好', 'UTF-8 字节解码为「你好」', u8);

  const u8bom = decodeBytes('EFBBBFE4BDA0E5A5BD'); // UTF-8 BOM + 你好
  check(u8bom.includes('你好') && !u8bom.includes('�'),
    'UTF-8 BOM 解码含「你好」且无 U+FFFD', u8bom);

  const u32 = decodeBytes('FFFE0000');            // UTF-32LE BOM（无内容）
  check(u32 === '', 'UTF-32LE BOM 空内容返回空串', u32);

  // v1.107.0：无 BOM 的 UTF-16（NUL 是合法 UTF-8，旧版被原样放过 -> 时间戳失效）
  const lrcLe = '5B00300030003A00300030002E00300030005D00604F7D59';
  const noBomLe = decodeBytes(lrcLe);             // [00:00.00]你好
  check(noBomLe === '[00:00.00]你好', 'UTF-16LE 无 BOM 解码为 LRC 原文', noBomLe);
  const lrcBe = '005B00300030003A00300030002E00300030005D4F60597D';
  const noBomBe = decodeBytes(lrcBe);
  check(noBomBe === '[00:00.00]你好', 'UTF-16BE 无 BOM 解码为 LRC 原文', noBomBe);
  const noBomOdd = decodeBytes('5B00300030003A00300030002E00300030005D00604F7D');
  check(noBomOdd === '[00:00.00]你',
    '奇数长度的无 BOM UTF-16 忽略残缺尾字节', noBomOdd);
}

// ---- 69. v1.106.0 网页端歌词 dropped 计数可见：越界时间戳不再静默丢弃 ----
// CLI 在歌词时间戳超出谱面可解释范围时打印「警告: 已忽略 N 行歌词」，网页此前
// 在渲染路径里直接丢弃 dropped（0 行可解析时还会回退 MIDI 内置「LY」音节），
// 用户只会以为程序漏了。新增 _midi2jianpu_lyric_dropped(midi,size,lyrics) 与 CLI
// 同口径（都来自 parseLrcText 的 dropped）。本组直接调该导出验证计数。
if (existsSync(v90InjectPath)) {
  const fn = mod._midi2jianpu_lyric_dropped;
  check(typeof fn === 'function', 'WASM 导出 _midi2jianpu_lyric_dropped 存在');
  // 该导出按全局 g_trackFilter 解析；先复位到全部轨，保证计数与轨道选择无关。
  if (mod._midi2jianpu_set_track) mod._midi2jianpu_set_track(-1);
  const injMidi = new Uint8Array(readFileSync(v90InjectPath));
  const injPtr = mod._malloc(injMidi.length);
  mod.HEAPU8.set(injMidi, injPtr);
  function droppedOf(lyr) {
    const n = mod.lengthBytesUTF8(lyr) + 1;
    const lp = mod._malloc(n);
    mod.stringToUTF8(lyr, lp, n);
    const d = fn(injPtr, injMidi.length, lp);
    mod._free(lp);
    return d;
  }
  const normalDrop = droppedOf('[00:00.00]你好\n[00:01.00]世界\n');
  check(normalDrop === 0, 'WASM 正常 LRC 的 dropped 计数为 0', normalDrop);
  const offsetDrop = droppedOf('[offset:999999999999]\n[00:00.00]你好\n[00:01.00]世界\n');
  check(offsetDrop === 2, 'WASM 越界 offset 两行都计入 dropped', offsetDrop);
  const mixedDrop = droppedOf('[00:00.00]你好\n[99999999:00.00]世界\n');
  check(mixedDrop === 1, 'WASM 混合时间戳只把越界那行计入 dropped', mixedDrop);
  const emptyDrop = droppedOf('');
  check(emptyDrop === 0, 'WASM 空歌词的 dropped 计数为 0', emptyDrop);
  mod._free(injPtr);
}

// ---- 70. v1.108.0 同时间戳多行歌词：网页贴双语 LRC 时原文不再整行消失 ----
// 网页的歌词输入框直接吃 LRC 文本（set_lyrics -> parseLrcText），所以「原文一行、
// 译文一行共用一个 [mm:ss.xx]」这条路径在浏览器里同样会撞上 assignLyrics 的同戳
// 丢行缺陷。这里断言两行的字都进了谱面。
if (existsSync(v90InjectPath)) {
  const c70 = makeCaller(mod);
  c70.setMidi(new Uint8Array(readFileSync(v90InjectPath)));
  c70.setLyrics('[00:00.00]你好\n[00:00.00]Hello\n[00:02.00]再见\n');
  const h70 = c70.call('midi2jianpu_html', -1, 1) || '';
  check(h70.includes("<span class='lyric'>你</span>") &&
        h70.includes("<span class='lyric'>好</span>"),
    'WASM 双语同戳：原文两个字都出谱（旧版整行丢失）', h70.slice(0, 200));
  check(h70.includes("<span class='lyric'>H</span>") &&
        h70.includes("<span class='lyric'>再</span>"),
    'WASM 双语同戳：译文与下一句照常落字', h70.slice(0, 200));
  const x70 = c70.call('midi2jianpu_musicxml', -1, 1) || '';
  check(x70.includes('<text>你</text>') && x70.includes('<text>H</text>'),
    'WASM MusicXML 歌词与 HTML 同口径（原文在前）', x70.slice(0, 200));
  // 负向对照：单行歌词仍是逐字节等价的老口径。
  c70.setLyrics('[00:00.00]你好\n[00:02.00]再见\n');
  const h70b = c70.call('midi2jianpu_html', -1, 1) || '';
  check(h70b.includes("<span class='lyric'>你</span>") &&
        h70b.includes("<span class='lyric'>再</span>"),
    'WASM 单行歌词零回归', h70b.slice(0, 200));
  c70.setLyrics('');
}

// ---- 71. v1.109.0 LRC 时间戳宽进：冒号式百分秒 / 小时级 / 括号内空格 ----
// 网页歌词框直接吃 LRC 文本（set_lyrics -> parseLrcText），旧版只按第一个冒号
// 切一刀：冒号式百分秒慢掉两位、小时级归零堆到曲首、括号内空格整行不识。
// 这里按「歌词落在第几个音」逐条钉住——只断言「词出现过」是抓不到错位的。
if (existsSync(v90InjectPath)) {
  const c71 = makeCaller(mod);
  c71.setMidi(new Uint8Array(readFileSync(v90InjectPath)));
  // 每个音恰好一个 <span class='lyric'>（没词时是空的），线性顺序与音头一致：
  // 目标词之前已经有几个 lyric span，它就是第几个音。按 <span class='note 切段
  // 会被页面里 JS 模板字符串中的同类片段干扰（实测偏 +2）。
  function noteIndex70(html, ch) {
    const at = html.indexOf("class='lyric'>" + ch + '</span>');
    if (at < 0) return -1;
    return (html.slice(0, at).match(/class='lyric'>/g) || []).length;
  }
  c71.setLyrics('[ti:x]\n[00:00:00]甲\n[00:02:50]乙\n');
  const h71a = c71.call('midi2jianpu_html', -1, 1) || '';
  check(noteIndex70(h71a, '甲') === 0 && noteIndex70(h71a, '乙') === 5,
    'WASM 冒号式百分秒 [00:02:50] 落在第 6 个音（旧版第 5 个）',
    String(noteIndex70(h71a, '乙')));

  c71.setLyrics('[00:00:02.50]丙\n');
  const h71b = c71.call('midi2jianpu_html', -1, 1) || '';
  check(noteIndex70(h71b, '丙') === 5,
    'WASM 小时级 [00:00:02.50] 不再归零堆到曲首',
    String(noteIndex70(h71b, '丙')));

  c71.setLyrics('[ 00:01.00 ]丁\n');
  const h71c = c71.call('midi2jianpu_html', -1, 1) || '';
  check(noteIndex70(h71c, '丁') === 2,
    'WASM 括号内带空格的时间戳被接受（旧版 0 行，回退内置 LY）',
    String(noteIndex70(h71c, '丁')));

  c71.setLyrics('[00:02.00]戊\n');
  const h71d = c71.call('midi2jianpu_html', -1, 1) || '';
  check(noteIndex70(h71d, '戊') === 4,
    'WASM 规范写法落点零回归', String(noteIndex70(h71d, '戊')));
  c71.setLyrics('');
}

// ---- 72. v1.111.0 网页端也认 JSON 歌词（与 CLI 同一套格式判定）----
// 网页的 set_lyrics 原先写死 parseLrcText：把 CLI 那份
// [{"start_beat":N,"text":"…"}] 贴进歌词框，一行都取不到，页面静默回退成
// MIDI 内置的「LY」音节——同一份文件在命令行里是好好的。现在走
// detectLyricFormat("") 的内容嗅探，LRC / JSON 自动分流，三端一个口径。
if (existsSync(v90InjectPath)) {
  const c72 = makeCaller(mod);
  c72.setMidi(new Uint8Array(readFileSync(v90InjectPath)));
  // 第 71 组的 noteIndex70 是块作用域内的函数，这里另起一个同口径的
  const noteIndex72 = (html, ch) => {
    const at = html.indexOf("class='lyric'>" + ch + '</span>');
    if (at < 0) return -1;
    return (html.slice(0, at).match(/class='lyric'>/g) || []).length;
  };
  const jsonLy = '[{"start_beat":0,"text":"你"},{"start_beat":4,"text":"好"}]';

  c72.setLyrics(jsonLy);
  const h72 = c72.call('midi2jianpu_html', -1, 1) || '';
  check(h72.includes("<span class='lyric'>你</span>") &&
        h72.includes("<span class='lyric'>好</span>"),
    'WASM 贴 JSON 歌词能出词（旧版 0 行，回退内置 LY）', h72.slice(0, 200));
  check(!h72.includes("class='lyric'>LY"),
    'WASM 贴 JSON 歌词不再回退成 MIDI 内置的 LY 音节', h72.slice(0, 200));
  check(noteIndex72(h72, '你') === 0 && noteIndex72(h72, '好') === 4,
    'WASM JSON 的 start_beat 按 beat 换算后落在第 0 / 第 4 个音',
    `${noteIndex72(h72, '你')},${noteIndex72(h72, '好')}`);

  const x72 = c72.call('midi2jianpu_musicxml', -1, 1) || '';
  check(x72.includes('<text>你</text>') && x72.includes('<text>好</text>'),
    'WASM 导出 MusicXML 带同一份 JSON 歌词', x72.slice(0, 200));

  // 单字 JSON 也要落在它自己的 beat 上，别被当成整行铺开
  c72.setLyrics('[{"start_beat":2,"text":"甲"}]');
  const h72b = c72.call('midi2jianpu_html', -1, 1) || '';
  check(noteIndex72(h72b, '甲') === 2,
    'WASM 单字 JSON 落在 start_beat=2 对应的第 3 个音',
    String(noteIndex72(h72b, '甲')));

  // 越界 start_beat：与 CLI 一样计入 dropped、0 行时回退内置歌词
  if (mod._midi2jianpu_lyric_dropped) {
    const inj72 = new Uint8Array(readFileSync(v90InjectPath));
    const p72 = mod._malloc(inj72.length);
    mod.HEAPU8.set(inj72, p72);
    const n72 = mod.lengthBytesUTF8('[{"start_beat":999999,"text":"乙"}]') + 1;
    const lp72 = mod._malloc(n72);
    mod.stringToUTF8('[{"start_beat":999999,"text":"乙"}]', lp72, n72);
    const d72 = mod._midi2jianpu_lyric_dropped(p72, inj72.length, lp72);
    mod._free(lp72);
    mod._free(p72);
    check(d72 === 1, 'WASM JSON 的越界 start_beat 也计入 dropped', d72);
  }
  c72.setLyrics('[{"start_beat":999999,"text":"乙"}]');
  const h72c = c72.call('midi2jianpu_html', -1, 1) || '';
  check(h72c.includes("class='lyric'>LY"),
    'WASM 越界 start_beat 的 JSON 一行不剩，与 CLI 一样回退内置音节',
    h72c.slice(0, 160));

  // 畸形 JSON 不崩、不产生歌词（WASM 默认关异常，这里绝不能 abort 整页）
  c72.setLyrics('[{"start_beat":0,"text":');
  const h72d = c72.call('midi2jianpu_html', -1, 1) || '';
  check(h72d.includes('简谱') || h72d.includes('jpl'),
    'WASM 畸形 JSON 仍能出谱（不崩）', h72d.slice(0, 120));

  // 负向对照：LRC 仍走 LRC 分支，落点与旧版一致
  c72.setLyrics('[00:00.00]你好\n');
  const h72e = c72.call('midi2jianpu_html', -1, 1) || '';
  check(noteIndex72(h72e, '你') === 0 && noteIndex72(h72e, '好') === 4,
    'WASM LRC 仍按 LRC 解析，落点零回归',
    `${noteIndex72(h72e, '你')},${noteIndex72(h72e, '好')}`);
  c72.setLyrics('');
}

// ---- 73. v1.112.0 歌词体检：网页要知道「认了几个字 / 一行都没认出来」----
// 上一版只暴露 dropped 计数，于是「贴进去的歌词一个字都没认出来」这件事在
// 网页上完全看不见：谱面静默回退成 MIDI 内置的「LY」音节，提示栏一声不吭。
// 新导出 lyric_info 一次回「按哪种格式解析出几个字、忽略几行歌词 / 几个字」，
// 格式判定与解析仍在 C++（与 CLI 同一条路），网页不重写嗅探规则。v1.179.0
// 补：dropped 的计数单位也按格式分流，成因不得只写「越界时间戳」。
if (existsSync(v90InjectPath)) {
  const inj73 = new Uint8Array(readFileSync(v90InjectPath));
  check(typeof mod._midi2jianpu_lyric_info === 'function',
    'WASM 产物带 _midi2jianpu_lyric_info 导出（v1.112.0）',
    typeof mod._midi2jianpu_lyric_info);
  const lyricInfo = (text) => {
    const p = mod._malloc(inj73.length);
    mod.HEAPU8.set(inj73, p);
    const n = mod.lengthBytesUTF8(text) + 1;
    const lp = mod._malloc(n);
    mod.stringToUTF8(text, lp, n);
    const s = mod._midi2jianpu_lyric_info(p, inj73.length, lp);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(lp);
    mod._free(p);
    return out;
  };

  check(lyricInfo('[00:00.00]你好\n[00:02.00]再见\n').includes('按 LRC 解析 4 字'),
    'lyric_info 认 LRC 并报出字数', lyricInfo('[00:00.00]你好\n[00:02.00]再见\n'));
  check(lyricInfo('[{"start_beat":0,"text":"你"},{"start_beat":1,"text":"好"}]')
          .includes('按 JSON 解析 2 字'),
    'lyric_info 认 JSON 并报出字数（格式判定与 CLI 同口径）',
    lyricInfo('[{"start_beat":0,"text":"你"},{"start_beat":1,"text":"好"}]'));
  check(lyricInfo('[{"start_beat":2,"text":"啊"}]').includes('按 JSON 解析 1 字'),
    'lyric_info 单字 JSON 计 1 字，不按字节数报 3',
    lyricInfo('[{"start_beat":2,"text":"啊"}]'));

  // 一个字都没认出来：必须明说（此前页面完全沉默）
  const noLyric = lyricInfo('这首歌的歌词\n没有时间戳\n');
  check(noLyric.includes('未识别出歌词行') && noLyric.includes('mm:ss'),
    'lyric_info 对无时间戳的纯文本明说「未识别出歌词行」并指出格式要求', noLyric);

  // 全都越界：LRC 按「行歌词」报，成因同时列出数值越界与条目格式错误
  const allOut = lyricInfo('[offset:999999999999]\n[00:00.00]你\n[999999:00.00]鬼\n');
  check(allOut.includes('2 行歌词全部被忽略') &&
        allOut.includes('数值超出谱面时间轴范围，或歌词条目格式错误'),
    'lyric_info 对 LRC 全部越界按「行歌词」报并列出两种成因', allOut);

  // v1.179.0：JSON 的每个元素就是一个字，dropped 不能说成「行」。
  const jsonAll = lyricInfo('[{"start_beat":999999,"text":"你"},'
                          + '{"start_beat":9999999,"text":"鬼"}]');
  check(jsonAll.includes('2 个字全部被忽略') && !jsonAll.includes('行'),
    'lyric_info 对 JSON 全部越界按「个字」报，不再说「行」', jsonAll);

  // start_beat=0 完全合法，但 text 不是字符串——dropped 的成因是格式错误，
  // 旧版却说「越界时间戳」，把用户指去改一个正确的时间戳。
  const jsonFmt = lyricInfo('[{"start_beat":0,"text":123}]');
  check(jsonFmt.includes('1 个字全部被忽略') && jsonFmt.includes('歌词条目格式错误'),
    'lyric_info 对 JSON 条目格式错误不再谎称「越界时间戳」', jsonFmt);

  // 部分越界：既报字数也按格式报忽略数
  const partOut = lyricInfo('[00:00.00]你\n[999999:00.00]鬼\n');
  check(partOut.includes('按 LRC 解析 1 字') && partOut.includes('忽略 1 行歌词'),
    'lyric_info LRC 部分越界时同时报字数与忽略行数', partOut);
  const jsonPart = lyricInfo('[{"start_beat":0,"text":"你"},'
                           + '{"start_beat":999999,"text":"鬼"}]');
  check(jsonPart.includes('按 JSON 解析 1 字') &&
        jsonPart.includes('忽略 1 个字') &&
        !jsonPart.includes('行越界时间戳'),
    'lyric_info JSON 部分越界按「忽略 1 个字」报', jsonPart);

  // 与 dropped 计数同口径：同一段文本两处报出来的丢弃数必须一致
  if (mod._midi2jianpu_lyric_dropped) {
    const droppedCount = (text) => {
      const p = mod._malloc(inj73.length);
      mod.HEAPU8.set(inj73, p);
      const n = mod.lengthBytesUTF8(text) + 1;
      const lp = mod._malloc(n);
      mod.stringToUTF8(text, lp, n);
      const d = mod._midi2jianpu_lyric_dropped(p, inj73.length, lp);
      mod._free(lp);
      mod._free(p);
      return d;
    };
    const txt = '[00:00.00]你\n[999999:00.00]鬼\n[9999999:00.00]神\n';
    check(droppedCount(txt) === 2 && lyricInfo(txt).includes('忽略 2 行歌词'),
      'lyric_info 的忽略行数与 lyric_dropped 一致', droppedCount(txt));
  }

  // 空 / 全空白：返回空串，网页不往提示栏塞废话
  check(lyricInfo('') === '' && lyricInfo('  \n\t ') === '',
    'lyric_info 对空歌词与全空白歌词返回空串',
    JSON.stringify([lyricInfo(''), lyricInfo('  \n\t ')]));

  // 静态守护：网页必须真的调用它，并且拖拽入口按扩展名 + MThd 魔数分流
  // （拖一个 .lrc 进来曾被当 MIDI 解析，页面直接报「无法解析MIDI文件」）。
  const page = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
  check(page.includes('_midi2jianpu_lyric_info(') &&
        page.includes('function handlePickedFile') &&
        page.includes('LYRIC_EXT') && page.includes('applyLyricBytes'),
    '网页接入 lyric_info，且拖拽按扩展名 + MThd 魔数分流歌词 / MIDI');
  // 旧 wasm 的兜底分支拿不到格式，只能用中性「条」，不能再把 JSON 说成「行」。
  check(!page.includes("' 行（时间戳超出谱面可解释范围）'") &&
        page.includes("' 条（数值超出谱面时间轴范围，或歌词条目格式错误）'"),
    '网页旧 wasm 兜底不再说「N 行（时间戳超出…）」');
}

// ---- 74. v1.113.0 挂不上的歌词字：网页也要说清「解析 N 字、挂上 M 字」----
// 一行字多于这段旋律的音头数时，多出来的字会被铺排丢掉；同戳行数多于音头时
// 后面几行整行消失。上一版 lyric_info 只报「解析 N 字」，用户以为谱面上真有
// N 个字，翻到那句却只剩半行。这里锁住三个数（解析 / 挂上 / 丢字）并把
// 「挂上几个」与页面上真印出来的 span 数对上，免得文案与渲染各说一套。
if (existsSync(v90InjectPath)) {
  const inj74 = new Uint8Array(readFileSync(v90InjectPath));
  const info74 = (text) => {
    const p = mod._malloc(inj74.length);
    mod.HEAPU8.set(inj74, p);
    const n = mod.lengthBytesUTF8(text) + 1;
    const lp = mod._malloc(n);
    mod.stringToUTF8(text, lp, n);
    const s = mod._midi2jianpu_lyric_info(p, inj74.length, lp);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(lp);
    mod._free(p);
    return out;
  };

  const lrc74ok = '[00:00.00]一二\n[00:02.00]三四\n';
  check(info74(lrc74ok).includes('挂上 4 字') &&
        !info74(lrc74ok).includes('没有音头可挂'),
    '字与音头够用时报「挂上 4 字」，不提丢字', info74(lrc74ok));

  const over74 = '[00:00.00]一二三四五六七八九十\n';
  const overInfo74 = info74(over74);
  check(overInfo74.includes('按 LRC 解析 10 字，挂上 8 字') &&
        overInfo74.includes('2 字没有音头可挂'),
    '十字配八个音头：解析 10 字、挂上 8 字、丢 2 字', overInfo74);

  const many74 = Array.from({ length: 12 }, (_, i) => `[00:00.00]行${i + 1}\n`).join('');
  const manyInfo74 = info74(many74);
  check(manyInfo74.includes('挂上 8 字') && manyInfo74.includes('19 字没有音头可挂'),
    '同戳 12 行只配 8 个音头：挂上与丢字分别报数', manyInfo74);
  check(manyInfo74.includes('4 行整行没挂上'),
    '并把整行消失的行数单独点出来', manyInfo74);

  const late74 = '[00:00.00]你好\n[00:30.00]后会有期\n';
  check(info74(late74).includes('1 行整行没挂上'),
    '整行落在全曲最后一个音之后：同样算整行没挂上', info74(late74));

  // 每个音符格都带一个空的 <span class='lyric'>（占位），只数有字的那些，
  // 否则「印了几个字」会被占位符放大一倍。
  const spanText74 = (html) =>
    [...html.matchAll(/<span class='lyric'>([^<]*)<\/span>/g)]
      .map((m) => m[1]).filter((t) => t !== '');
  const c74 = makeCaller(mod);
  c74.setMidi(inj74);
  c74.setLyrics(over74);
  const spansOver = spanText74(c74.call('midi2jianpu_html', -1, 1) || '');
  check(spansOver.length === 8 && spansOver.join('') === '一二三四五六七八',
    '页面只印出「挂上」的那 8 个字，与体检口径一致', JSON.stringify(spansOver));

  c74.setLyrics(lrc74ok);
  const spansOk = spanText74(c74.call('midi2jianpu_html', -1, 1) || '');
  check(spansOk.length === 4 && spansOk.join('') === '一二三四',
    '字够用时四个字一个不少', JSON.stringify(spansOk));
}

// ---- 75. v1.114.0 网页轨道下拉框按真实 MTrk 块，不再信头部的 16 位轨数 ----
// 网页过去直接读 MThd offset 10..11 生成选项，而那个数字经常是错的：合并轨
// 后忘了改头会让 4 轨的曲子只剩 2 个选项，溢出成 0 则一个选项都没有（选不了
// 任何轨，尽管 --track 3 照样能转），多写几轨又会凭空冒出几个空轨（选了就报
// 「未提取到音符」）。这里锁住 track_list 的清单与头部数字无关，并静态守住
// 网页真的走这条导出、头部计数只做兜底。
const partsPath75 = path.join(ROOT, 'tests', 'fixtures', 'parts.mid');
if (existsSync(partsPath75)) {
  const parts75 = new Uint8Array(readFileSync(partsPath75));
  const trackList75 = (bytes) => {
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod._midi2jianpu_track_list(p, bytes.length);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(p);
    return JSON.parse(out);
  };
  // 只改头里那个 16 位轨数，文件里的 MTrk 块一个不动
  const withHeaderCount75 = (bytes, n) => {
    const copy = new Uint8Array(bytes);
    copy[10] = (n >> 8) & 0xff;
    copy[11] = n & 0xff;
    return copy;
  };
  const hdr75 = (bytes) => (bytes[10] << 8) | bytes[11];

  const base75 = trackList75(parts75);
  check(base75.length === 4 && base75.map((t) => t.i).join(',') === '0,1,2,3',
    'track_list 列出全部 4 条真实轨道', JSON.stringify(base75));
  check(base75[0].name === 'Conductor' && base75[1].name === 'Vocal' &&
        base75[1].notes === 15 && base75[1].inst === '长笛' &&
        base75[2].notes === 12 && base75[3].notes === 8,
    '轨名 / 音数 / 乐器与 --list-tracks 同口径', JSON.stringify(base75));

  for (const fake of [0, 2, 7]) {
    const arr = trackList75(withHeaderCount75(parts75, fake));
    check(arr.length === 4,
      `头部写着 ${fake} 轨时仍按 4 个真实块给出选项（不是 ${fake} 个）`,
      JSON.stringify(arr.map((t) => t.i)));
  }
  check(hdr75(parts75) === 4,
    '素材本身的头部轨数是对的（上面几条只改了副本）');

  // 下拉框的清单不能跟着当前选中轨走，否则选完第 2 轨就只剩一个选项
  if (mod._midi2jianpu_set_track) {
    mod._midi2jianpu_set_track(2);
    check(trackList75(parts75).length === 4,
      '选中某一轨之后 track_list 仍列出全部轨');
    mod._midi2jianpu_set_track(-1);
  }

  // 轨名是 0x03 里的自由文本：引号 / 反斜杠 / 换行 / 裸 C0 都要转义，
  // 否则 JSON.parse 抛错，整个下拉框会变成空的。
  const be32 = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
  const vlq = (n) => { const o = [n & 0x7f]; n = Math.floor(n / 128); while (n > 0) { o.unshift((n & 0x7f) | 0x80); n = Math.floor(n / 128); } return o; };
  const weird = smfWithName([0x61, 0x22, 0x62, 0x5c, 0x63, 0x0a, 0x64, 0x01, 0x65]); // a"b\c\nd<C0>e
  function smfWithName(nameBytes) {
    const body = [...vlq(0), 0xff, 0x03, ...vlq(nameBytes.length), ...nameBytes,
                  ...vlq(0), 0x90, 60, 100, ...vlq(480), 0x80, 60, 0,
                  ...vlq(0), 0xff, 0x2f, 0x00];
    const head = [0x4d, 0x54, 0x68, 0x64, ...be32(6), 0, 1, 0, 1, 0x01, 0xe0];
    return new Uint8Array([...head, 0x4d, 0x54, 0x72, 0x6b, ...be32(body.length), ...body]);
  }
  let weirdParsed = null;
  try { weirdParsed = trackList75(weird); } catch (e) { weirdParsed = null; }
  check(weirdParsed && weirdParsed.length === 1 &&
        weirdParsed[0].name === 'a"b\\c\nd\u0001e',
    '轨名里的引号 / 反斜杠 / 换行 / 裸 C0 都正确转义，JSON 仍可解析',
    weirdParsed ? JSON.stringify(weirdParsed[0].name) : 'JSON.parse 失败');

  const page75 = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
  check(page75.includes('_midi2jianpu_track_list(') &&
        page75.includes('function trackListFromWasm') &&
        page75.includes('function trackListFromHeader'),
    '网页走 track_list 生成下拉框，头部计数只作旧 wasm 的兜底');
  check(page75.includes('for (var i = 0; i < tracks.length; i++)'),
    '网页按 track_list 的条目数逐个建选项（不再用头部数字当循环上界）');
}

// ---- 76. v1.115.0 网页「自带几个歌词音节」要说清在哪条轨 ----
// 旧页面只数 normalizeMidiLyrics 的音节数，一句「此文件自带 10 个歌词音节」
// 既不说词在哪条轨，也不说另有一条歌词轨整轨被忽略；更糟的是在单轨模式下
// 选了一条没有词的轨，页面会说「此文件没有内置歌词」——文件明明有词，只是
// 不在这一轨上，用户会去找一个根本不存在的 LRC。现在这句由 C++ 的
// midiLyricHint 统一算（与 CLI 同一个 pickMidiLyricTrack 口径），网页只负责显示。
const twoLyrics76 = path.join(ROOT, 'tests', 'fixtures', 'twolyrics.mid');
if (existsSync(twoLyrics76)) {
  const two76 = new Uint8Array(readFileSync(twoLyrics76));
  const hint76 = (track) => {
    mod._midi2jianpu_set_track(track);
    const p = mod._malloc(two76.length);
    mod.HEAPU8.set(two76, p);
    const s = mod._midi2jianpu_midi_lyric_info(p, two76.length);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(p);
    return out;
  };
  const auto76 = hint76(-1);
  check(auto76.includes('此文件自带 10 个歌词音节（轨 1）'),
    '自动模式点明词在第几轨', auto76);
  check(auto76.includes('另 1 轨的 10 个音节已忽略'),
    '另一条歌词轨被整轨忽略这件事也要说', auto76);

  const none76 = hint76(0);
  check(none76.includes('轨 0 没有歌词') && none76.includes('10 个音节在轨 1'),
    '选中没有词的轨时指出词其实在哪条轨', none76);
  check(!none76.includes('此文件没有内置歌词'),
    '选中没有词的轨时不能说「此文件没有」', none76);
  check(none76.includes('「自动」'),
    '并给出可操作的建议（把轨道选回自动）', none76);

  const other76 = hint76(2);
  check(other76.includes('轨 2 自带 10 个歌词音节') &&
        other76.includes('另 1 轨的 10 个音节不参与'),
    '选中带词的轨时注明别的轨这次不参与', other76);
  mod._midi2jianpu_set_track(-1);

  // 「歌词 N 字」曾是 0x05 事件数：karaoke.mid 的 Vocal 轨有 9 条事件
  // （@KMIDI / - / _ / / 都在里面），真正能唱的只有 5 个字。
  const kar76 = new Uint8Array(readFileSync(path.join(ROOT, 'tests', 'fixtures', 'karaoke.mid')));
  const kp76 = mod._malloc(kar76.length);
  mod.HEAPU8.set(kar76, kp76);
  const klist76 = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(kp76, kar76.length)));
  mod._free(kp76);
  check(klist76.length === 3 && klist76[1].lyrics === 5,
    'track_list 的歌词字数是可唱音节数，不是 0x05 事件数（9）',
    JSON.stringify(klist76.map((t) => t.lyrics)));

  // 没有词的谱：说得出口「没有内置歌词」，而不是空串让提示栏开天窗。
  const plain76 = new Uint8Array(readFileSync(path.join(ROOT, 'tests', 'fixtures', 'parts.mid')));
  const pp76 = mod._malloc(plain76.length);
  mod.HEAPU8.set(plain76, pp76);
  const plainHint76 = mod.UTF8ToString(mod._midi2jianpu_midi_lyric_info(pp76, plain76.length));
  mod._free(pp76);
  check(plainHint76 === '此文件没有内置歌词', '无内置歌词的文件如实说明', plainHint76);

  const page76 = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
  check(page76.includes('_midi2jianpu_midi_lyric_info(') &&
        page76.includes('_midi2jianpu_midi_lyric_count('),
    '网页优先用 lyric_info 说话，只给旧 wasm 留 count 兜底');
}

// ---- 77. v1.116.0 选中没有旋律音符的轨：说清里面有什么、旋律在哪 ----
// 解析层按轨过滤后只剩这一条轨，别的轨的音符已经丢了，所以「旋律在轨 1」
// 只能靠全曲重解析说出来（只走这条出错路径）。旧代码更糟：选中一条鼓轨会报
// 「文件里只有打击乐轨」，而 drums.mid 有 32 个旋律音，只是不在那条轨上。
{
  const two77 = new Uint8Array(readFileSync(path.join(ROOT, 'tests', 'fixtures', 'twolyrics.mid')));
  const drum77 = new Uint8Array(readFileSync(path.join(ROOT, 'tests', 'fixtures', 'drums.mid')));
  const at77 = (bytes, track, fn) => {
    mod._midi2jianpu_set_track(track);
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod[fn](p, bytes.length, 0, 1);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(p);
    mod._midi2jianpu_set_track(-1);
    return out;
  };

  const ly77 = at77(two77, 2, '_midi2jianpu_parse');
  check(ly77.includes('轨 2 没有旋律音符') && ly77.includes('只有 10 个歌词音节') &&
        ly77.includes('旋律在轨 1（8 音）'),
    '只有歌词的轨说清里面有什么、旋律在哪', ly77);
  check(!ly77.includes('未提取到音符'), '不再只用一句「未提取到音符」打发', ly77);

  const dr77 = at77(drum77, 3, '_midi2jianpu_parse');
  check(dr77.includes('只有 192 个鼓件音') && dr77.includes('旋律在轨 2（24 音）'),
    '网页选中鼓轨时给出鼓件音数与旋律轨', dr77);
  check(!dr77.includes('文件里只有打击乐'),
    '选的是鼓轨，不能说成「文件里只有打击乐」（全曲还有 32 个旋律音）', dr77);

  const html77 = at77(two77, 2, '_midi2jianpu_html');
  check(html77.startsWith('<p>') && html77.includes('旋律在轨 1（8 音）') &&
        html77.trimEnd().endsWith('</p>'),
    'HTML 通道的错误页是同一句话、且仍是完整的一段', html77);

  // 全曲模式（没选轨）说的话不变：这时「这个文件没有旋律」才是真的
  const all77 = at77(drum77, -1, '_midi2jianpu_parse');
  check(!all77.startsWith('错误:'), '全曲模式照常转换，不冒「没有旋律音符」', all77.slice(0, 60));

  // 下拉框：有词没音符的轨不能再标成「无音符」，否则用户根本不会去点它
  const page77 = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
  check(page77.includes("（只有歌词 ' + t.lyrics + ' 字）"),
    '下拉框把「有词没音符」的轨标成「只有歌词 N 字」');
  check(page77.includes('_midi2jianpu_track_list('),
    '这条标签读的是 track_list 的每轨歌词数，不是头部轨数');
}

// ---- 78. v1.117.0 track_list 的每轨通道布局 ----
// 一条轨混多个通道（format 0 的常态、DAW 的「主旋律+伴奏一条轨」）时，
// 下拉框里的乐器名只代表主导通道。不把通道列表带出来，用户没法解释
// 「同一条轨里为什么有两种乐器」，也不知道 --track 切不开这层结构。
{
  const trio78 = new Uint8Array(readFileSync(path.join(ROOT, 'tests', 'fixtures', 'voice_trio.mid')));
  const p78 = mod._malloc(trio78.length);
  mod.HEAPU8.set(trio78, p78);
  const tl78 = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(p78, trio78.length)));
  mod._free(p78);

  check(Array.isArray(tl78[1].channels) && tl78[1].channels.length === 3,
    'track_list 带出每轨的通道数（voice_trio 的旋律轨是 3 个通道）',
    JSON.stringify(tl78.map((t) => t.channels)));
  check(JSON.stringify(tl78[1].channels) === '[0,1,2]',
    '通道号按升序给出，不重复', JSON.stringify(tl78[1].channels));
  check(Array.isArray(tl78[0].channels) && tl78[0].channels.length === 0,
    '没有音符的 conductor 轨给空数组，不是 null', JSON.stringify(tl78[0]));

  // 纯鼓轨的通道表里是通道 9 —— 鼓件音也算一次 note-on，
  // 否则这条轨在诊断里会变成「没有任何通道」。
  const drum78 = new Uint8Array(readFileSync(path.join(ROOT, 'tests', 'fixtures', 'drums.mid')));
  const pd78 = mod._malloc(drum78.length);
  mod.HEAPU8.set(drum78, pd78);
  const dl78 = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(pd78, drum78.length)));
  mod._free(pd78);
  check(JSON.stringify(dl78[3].channels) === '[9]',
    '鼓轨的通道是 9（鼓件音同样计入通道布局）', JSON.stringify(dl78[3].channels));

  // 老字段一个都不能少：网页的当前版本仍读 notes / drum / lyrics / inst
  const ok78 = ['i', 'name', 'notes', 'drum', 'lyrics', 'inst', 'channels']
    .every((k) => k in dl78[1]);
  check(ok78, 'track_list 的既有字段全部保留，只新增 channels', JSON.stringify(dl78[1]));

  // v1.233：drum 是「通道 10 上的音」这个分类数，不是丢弃数。GS 把通道 10
  // 恢复成普通乐器时那些音照样进谱面，网页拿 drum 当「跳过」会把还在谱面里
  // 的音说成丢掉。drumdrop 才是丢弃数，drumkept 是留下的那部分。
  check(dl78[3].drumdrop === dl78[3].drum && dl78[3].drumkept === 0,
    '纯鼓轨：drum 全被丢掉，drumdrop == drum、drumkept == 0',
    JSON.stringify([dl78[3].drum, dl78[3].drumdrop, dl78[3].drumkept]));
  const ch9n = new Uint8Array(readFileSync(path.join(ROOT, 'tests', 'fixtures', 'sysex_ch9_normal.mid')));
  const p9n = mod._malloc(ch9n.length);
  mod.HEAPU8.set(ch9n, p9n);
  const t9n = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(p9n, ch9n.length)));
  mod._free(p9n);
  check(t9n[1].drum === 8 && t9n[1].drumdrop === 0 && t9n[1].drumkept === 8,
    '通道 10 恢复普通乐器：drum 8 全留下，drumdrop 必须是 0',
    JSON.stringify([t9n[1].drum, t9n[1].drumdrop, t9n[1].drumkept]));

  const page78 = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
  check(page78.includes("' · 通道 ' + t.channels.join(',')"),
    '下拉框对多通道轨补一句「通道 0,1」');
}

// ---- 79. v1.118.0 track_list 的逐通道乐器名 ----
// 只有通道号还不够：同一轨 ch0 钢琴、ch1 小提琴时，下拉框仍写着笼统的
// 「乐器: 钢琴」。新字段 insts 把每条通道在它首音时刻的 GM 名带出来。
{
  const vlq79 = (n) => {
    const o = [n & 0x7f]; n = Math.floor(n / 128);
    while (n > 0) { o.unshift((n & 0x7f) | 0x80); n = Math.floor(n / 128); }
    return o;
  };
  const be32 = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
  const body79 = [
    ...vlq79(0), 0xff, 0x03, 3, 0x44, 0x75, 0x6f,   // "Duo"
    ...vlq79(0), 0xc0, 0,                           // 通道 0 钢琴
    ...vlq79(0), 0xc1, 40,                          // 通道 1 小提琴 (GM 40)
    ...vlq79(0), 0x90, 60, 90, ...vlq79(480), 0x80, 60, 0,
    ...vlq79(0), 0x91, 67, 90, ...vlq79(480), 0x81, 67, 0,
    ...vlq79(0), 0xff, 0x2f, 0,
  ];
  const head79 = [0x4d, 0x54, 0x68, 0x64, ...be32(6), 0, 1, 0, 1, 0x01, 0xe0];
  const dual79 = new Uint8Array([...head79, 0x4d, 0x54, 0x72, 0x6b,
    ...be32(body79.length), ...body79]);
  const p79 = mod._malloc(dual79.length);
  mod.HEAPU8.set(dual79, p79);
  const tl79 = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(p79, dual79.length)));
  mod._free(p79);
  check(tl79.length === 1 && Array.isArray(tl79[0].insts) && tl79[0].insts.length === 2,
    'track_list 带出同轨每通道的乐器名', JSON.stringify(tl79[0]));
  check(JSON.stringify(tl79[0].insts) === '[{"c":0,"n":"钢琴"},{"c":1,"n":"小提琴"}]',
    '逐通道乐器按通道号升序、名字可读', JSON.stringify(tl79[0].insts));
  check(['i', 'name', 'notes', 'drum', 'lyrics', 'inst', 'channels', 'insts']
    .every((k) => k in tl79[0]),
  'insts 作为新字段加入，既有字段一个不少', JSON.stringify(tl79[0]));

  // 没有 0xC0 的多通道轨：insts 是空数组，不能凭空编一个乐器出来。
  const trio79 = new Uint8Array(readFileSync(path.join(FIXTURES, 'voice_trio.mid')));
  const pt79 = mod._malloc(trio79.length);
  mod.HEAPU8.set(trio79, pt79);
  const t79 = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(pt79, trio79.length)));
  mod._free(pt79);
  check(Array.isArray(t79[1].insts) && t79[1].insts.length === 0,
    '没有音色声明的多通道轨 insts 为空数组，不是 null', JSON.stringify(t79[1]));

  const page79 = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
  check(page79.includes("t.insts.map(function (x) { return x.c + '=' + x.n; })"),
    '网页下拉框把每个通道的乐器名点出来');
}

// ---- 80. v1.119.0 track_list 的鼓件名 ----
// 「跳过 192 鼓件音」回答不了「丢的是底鼓还是镲片」。新字段 druminsts
// 由诊断层统一生成，命令行与网页不会再各写一套鼓名表。
{
  const drums80 = new Uint8Array(readFileSync(path.join(FIXTURES, 'drums.mid')));
  const p80 = mod._malloc(drums80.length);
  mod.HEAPU8.set(drums80, p80);
  const tl80 = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(p80, drums80.length)));
  mod._free(p80);
  const dr80 = tl80[3];
  check(dr80.drum === 192 && dr80.druminsts === '开镲 64, 闭镲 64, 军鼓 32, 底鼓 32',
    'track_list 把鼓件按中文名与次数带出来', JSON.stringify(dr80));
  check(['i', 'name', 'notes', 'drum', 'lyrics', 'inst', 'channels', 'insts', 'druminsts']
    .every((k) => k in dr80),
  'druminsts 作为新字段加入，既有字段一个不少', JSON.stringify(dr80));
  check(tl80[1].druminsts === '' && tl80[2].druminsts === '',
    '非鼓轨的 druminsts 是空串，不会凭空多一句', JSON.stringify(tl80[1]));

  const page80 = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
  check(page80.includes("if (t.druminsts) label += '：' + t.druminsts;"),
    '网页下拉框把鼓件清单接在「跳过 N 鼓件音」后面');
}

// ---- 81. v1.120.0 track_list 的鼓件清单列全 ----
// 默认 4 项上限只给空轨提示；--list-tracks 与 track_list 是完整诊断。
// sysex_ch9_normal.mid 有 5 种鼓件，旧版报「高音邦戈 1 等」，第 5 种被吞。
{
  const five = new Uint8Array(readFileSync(path.join(FIXTURES, 'sysex_ch9_normal.mid')));
  const pf = mod._malloc(five.length);
  mod.HEAPU8.set(five, pf);
  const tlf = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(pf, five.length)));
  mod._free(pf);
  const df = tlf[1];
  check(df.drum === 8 && df.druminsts.includes('高音阿哥哥 1') &&
    !df.druminsts.includes('等'),
  'track_list 列全五种鼓件，末尾没有「等」', JSON.stringify(df));
  check(tlf.every((t) => !t.druminsts.includes('等')),
    '整份文件的鼓件清单都没有截断标记', JSON.stringify(tlf));
}

// ---- 82. v1.121.0 track_list 写明「未指定音色」 ----
// programAt 返回 -1 的含义是「文件没写 0xC0」，不是「读不出来」；GM 规范下
// 这种通道就是 0 号音色。inst 现在把默认值写明，program 的语义不变，逐通道
// insts 仍是空数组——那里回答的是另一个问题：各通道各自声明了什么。
{
  const np = new Uint8Array(readFileSync(path.join(FIXTURES, 'bank_no_program.mid')));
  const pn = mod._malloc(np.length);
  mod.HEAPU8.set(np, pn);
  const tln = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(pn, np.length)));
  mod._free(pn);
  check(tln[1].inst === '未指定（GM 默认为钢琴）' &&
    tln[2].inst === '未指定（GM 默认为钢琴）',
  '没有 0xC0 的旋律轨在 inst 里写明「未指定」与 GM 默认音色',
  JSON.stringify(tln.map((t) => t.inst)));
  check(tln[0].inst === '',
    '没有音符的指挥轨 inst 仍是空串，不冒充钢琴', JSON.stringify(tln[0]));
  check(Array.isArray(tln[1].insts) && tln[1].insts.length === 0,
    '逐通道 insts 仍为空数组：它答的是「各通道声明了什么」',
    JSON.stringify(tln[1].insts));

  // 每条轨都写了音色的文件一个字段都不变。
  const pm = new Uint8Array(readFileSync(path.join(FIXTURES, 'parts.mid')));
  const ppm = mod._malloc(pm.length);
  mod.HEAPU8.set(pm, ppm);
  const tlp = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(ppm, pm.length)));
  mod._free(ppm);
  check(tlp[1].inst === '长笛' && tlp[2].inst === '钢琴' &&
    !tlp.some((t) => t.inst.includes('未指定')),
  '都声明了音色的文件照旧只报乐器名', JSON.stringify(tlp.map((t) => t.inst)));
}

// ---- 83. v1.122.0 track_list 的轨名：控制字符只以 \u00XX 出现 ----
// 网页下拉框用 innerHTML 拼选项，轨名里的 ESC 若原样进 JSON → 原样进页面。
// jsonEscape 早就在转 C0，这里把它钉死：JSON 文本里一个裸 C0 / DEL 都不许有，
// 而解析回来又要与文件里的字节一字不差（转义不能丢信息）。
// 注意 40 字符上限只服务命令行那张表，网页下拉框要完整名字。
{
  const hp = new Uint8Array(readFileSync(path.join(FIXTURES, 'hostile_name.mid')));
  const ph = mod._malloc(hp.length);
  mod.HEAPU8.set(hp, ph);
  const rawJson = mod.UTF8ToString(mod._midi2jianpu_track_list(ph, hp.length));
  mod._free(ph);
  check(!/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/.test(rawJson),
    'track_list 的 JSON 文本里没有裸控制字符',
    JSON.stringify(rawJson.slice(0, 160)));
  const tlh = JSON.parse(rawJson);
  check(tlh[1].name === 'Line\nBreak "Q" \\ \u001b[31mRED\u001b[0m \u0001END\u007f',
    '控制字符在 JSON 里往返一圈回到原样（转义不丢信息）',
    JSON.stringify(tlh[1].name));
  check(rawJson.includes('\\u001b') && rawJson.includes('\\u0001') &&
    rawJson.includes('\\u007f'),
  'JSON 文本里是 \\u00XX 而不是裸字节（下拉框 textContent 也不会渲染出控制符）',
  JSON.stringify(rawJson.slice(0, 160)));
  check(tlh[2].name === '长'.repeat(80),
    'JSON 不做 40 字符截断：网页下拉框要完整名字，上限只服务命令行那张表',
    String(tlh[2].name.length));
}

// ---- 84. v1.124.0 轨号超过 255：音符归属不串轨 ----
// active 表把 (通道, 音高, 轨号) 压成一个 64 位 key，轨号原本只占低 8 位：
// 第 256 条轨的同一个 (通道, 音高) 会和轨 0 撞成一个 key —— 网页的段落
// 下拉框会显示轨 0「2 音」、轨 256「0 音」，选中轨 256 后谱面一片空白。
// 这里现场拼一份 257 轨的 SMF：每轨同通道、同 tick、同音高，最容易撞。
{
  const tracks = 257;
  const body = new Uint8Array([
    0x00, 0x90, 0x3c, 0x64,   // tick 0 按下 C4
    0x83, 0x60, 0x80, 0x3c, 0x00,  // tick 480 抬手
    0x00, 0xff, 0x2f, 0x00,   // EOT
  ]);
  const chunk = new Uint8Array(8 + body.length);
  chunk.set([0x4d, 0x54, 0x72, 0x6b], 0);            // "MTrk"
  new DataView(chunk.buffer).setUint32(4, body.length);
  chunk.set(body, 8);

  const many = new Uint8Array(14 + tracks * chunk.length);
  many.set([0x4d, 0x54, 0x68, 0x64], 0);             // "MThd"
  const hv = new DataView(many.buffer, 4, 10);
  hv.setUint32(0, 6);
  hv.setUint16(4, 1);            // format 1
  hv.setUint16(6, tracks);       // 头里的 16 位轨数
  hv.setUint16(8, 480);          // division
  for (let i = 0; i < tracks; i++) many.set(chunk, 14 + i * chunk.length);

  const pmany = mod._malloc(many.length);
  mod.HEAPU8.set(many, pmany);
  const tlm = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_track_list(pmany, many.length)));
  mod._free(pmany);
  check(tlm.length === tracks, 'track_list 给出 257 条（下拉框不会少一段）',
    String(tlm.length));
  const badM = tlm.filter((t) => t.notes !== 1);
  check(badM.length === 0,
    '257 条轨每轨 1 个音（旧实现轨 0 报 2、轨 256 报 0）',
    JSON.stringify(badM.slice(0, 3).map((t) => t.notes)));

  mod._midi2jianpu_set_track(tracks - 1);
  const callerM = makeCaller(mod);
  callerM.setMidi(many);
  const txtM = callerM.call('midi2jianpu_parse', -1, 1) || '';
  // WASM 的 parse 不带 CLI 那行「共提取 N 个音符」，谱面自己写着音数
  check(/声部：轨 256/.test(txtM) && /\(1 音符\)/.test(txtM),
    '选中第 256 段时网页谱面拿到自己那 1 个音（旧实现是空的）',
    txtM.slice(0, 120));
  mod._midi2jianpu_set_track(-1);
}

// ---- 85. v1.125.0 巨额 delta 不翻负 ----
// 每条事件前都写满 4 字节 VLQ 上限（0x0FFFFFFF）：18 个 delta 累到 4.83e9，
// 32 位 long 会在第 9 个 delta 之后翻负。负 tick 躲过「tick >= cap」这道
// 单侧闸，网页版曾把 4 个幽灵音（tick ≈ -1.88e9）画进谱面，两段之间
// 5 亿 tick 的空档被铺成一整行 670 万字符的横线。
{
  const bodyU = [];
  for (let i = 0; i < 9; i++) {
    bodyU.push(0xff, 0xff, 0xff, 0x7f, 0x90, 60 + i, 0x64);   // delta, note-on
    bodyU.push(0xff, 0xff, 0xff, 0x7f, 0x80, 60 + i, 0x00);   // delta, note-off
  }
  bodyU.push(0x00, 0xff, 0x2f, 0x00);                          // EOT
  const hb = new Uint8Array(bodyU);
  const hchunk = new Uint8Array(8 + hb.length);
  hchunk.set([0x4d, 0x54, 0x72, 0x6b], 0);                     // "MTrk"
  new DataView(hchunk.buffer).setUint32(4, hb.length);
  hchunk.set(hb, 8);

  const huge = new Uint8Array(14 + hchunk.length);
  huge.set([0x4d, 0x54, 0x68, 0x64], 0);                       // "MThd"
  const hh = new DataView(huge.buffer, 4, 10);
  hh.setUint32(0, 6);
  hh.setUint16(4, 1);            // format 1
  hh.setUint16(6, 1);            // 1 条轨
  hh.setUint16(8, 480);          // division
  huge.set(hchunk, 14);

  const phHuge = mod._malloc(huge.length);
  mod.HEAPU8.set(huge, phHuge);
  const tlHuge = JSON.parse(
    mod.UTF8ToString(mod._midi2jianpu_track_list(phHuge, huge.length)));
  mod._free(phHuge);
  check(tlHuge.length === 1 && tlHuge[0].notes === 0,
    '9 个巨额 delta 的音一个都不进谱（旧实现漏出 4 个 tick 为负的幽灵音）',
    JSON.stringify(tlHuge.map((t) => t.notes)));

  const cHuge = makeCaller(mod);
  cHuge.setMidi(huge);
  const txtHuge = cHuge.call('midi2jianpu_parse', -1, 1) || '';
  // 网页版没有音符时返回那句短提示（CLI 走 stderr，网页走返回值）
  check(txtHuge.length < 100 && /未提取到音符/.test(txtHuge),
    '网页谱面只回一句「未提取到音符」，不吐那行 670 万字符的横线',
    txtHuge.slice(0, 80));
}

// ---- 86. v1.126.0 VLQ 最多 4 字节 ----
// SMF 规范：VLQ 上限 4 字节。旧实现 while 一路吃、uint32 回绕：5 字节
// VLQ 的真实 35 位值 0x1_0000_0005 被悄悄当成 5，delta 回绕成小值就
// 凭空造音符（网页谱面多出一个音、零诊断）。现在 4 字节封顶，越界
// 按损坏事件计数并停在本轨。
{
  const bodyU = [
    0x00, 0x90, 0x3c, 0x64,                       // note-on 60
    0x83, 0x60, 0x80, 0x3c, 0x00,                 // delta 480, note-off
    0x90, 0x80, 0x80, 0x80, 0x05,                 // 5 字节 VLQ（非法，回绕成 5）
    0x90, 0x3e, 0x64,                             // 旧实现凭空多出的音
    0x00, 0xff, 0x2f, 0x00,                       // EOT
  ];
  const hb = new Uint8Array(bodyU);
  const chunk = new Uint8Array(8 + hb.length);
  chunk.set([0x4d, 0x54, 0x72, 0x6b], 0);         // "MTrk"
  new DataView(chunk.buffer).setUint32(4, hb.length);
  chunk.set(hb, 8);

  const mid = new Uint8Array(14 + chunk.length);
  mid.set([0x4d, 0x54, 0x68, 0x64], 0);           // "MThd"
  const mh = new DataView(mid.buffer, 4, 10);
  mh.setUint32(0, 6);
  mh.setUint16(4, 1);                             // format 1
  mh.setUint16(6, 1);                             // 1 条轨
  mh.setUint16(8, 480);                           // division
  mid.set(chunk, 14);

  const ph = mod._malloc(mid.length);
  mod.HEAPU8.set(mid, ph);
  const tl = JSON.parse(
    mod.UTF8ToString(mod._midi2jianpu_track_list(ph, mid.length)));
  mod._free(ph);
  check(tl.length === 1 && tl[0].notes === 1,
    '非法 5 字节 VLQ 之后的假音符不再进谱（旧实现 2 个音）',
    JSON.stringify(tl.map((t) => t.notes)));

  const c = makeCaller(mod);
  c.setMidi(mid);
  const txt = c.call('midi2jianpu_parse', -1, 1) || '';
  check(/\(1 音符\)/.test(txt) && !/\(2 音符\)/.test(txt),
    '网页谱面只有真实的那 1 个音',
    txt.slice(0, 60));
}

// ---- 87. v1.142.0 format 2 的轨道诊断要按整份文件解析 ----
// 谱面默认只转 format 2 的第 0 段，这是设计；但网页下拉框与歌词体检说的是
// 「整份文件有什么」。旧实现两条诊断都走默认解析，SongB 的轨名 / 音符 /
// 歌词在解析层就被丢掉，页面于是显示空轨并说「此文件没有内置歌词」。
{
  const trackList = (name) => {
    const bytes = new Uint8Array(readFileSync(path.join(FIXTURES, name)));
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod._midi2jianpu_track_list(p, bytes.length);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(p);
    return JSON.parse(out);
  };
  const lyricHint = (name, track) => {
    const bytes = new Uint8Array(readFileSync(path.join(FIXTURES, name)));
    mod._midi2jianpu_set_track(track);
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod._midi2jianpu_midi_lyric_info(p, bytes.length);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(p);
    return out;
  };

  const a = trackList('format2.mid');
  check(a.length === 2 && a[0].name === 'SongA' && a[1].name === 'SongB',
    'format2.mid 的下拉框列出两段真实轨名（旧版 SongB 是空名）',
    JSON.stringify(a.map((t) => t.name)));
  check(a[0].notes === 16 && a[1].notes === 8,
    '两段各自的音符数都保留（旧版第二段 0 音）',
    JSON.stringify(a.map((t) => t.notes)));

  const b = trackList('track_fmt2.mid');
  check(b.length === 2 && b[0].name === 'SongA' && b[1].name === 'SongB',
    '带内置歌词的 format 2 也能列出两段轨名',
    JSON.stringify(b.map((t) => t.name)));
  check(b[0].notes === 4 && b[1].notes === 4 && b[1].lyrics === 8,
    '第二段的 4 音与 8 个歌词音节都进诊断（与 CLI --list-tracks 一致）',
    JSON.stringify(b.map((t) => [t.notes, t.lyrics])));

  const autoHint = lyricHint('track_fmt2.mid', -1);
  check(autoHint.includes('此文件自带 8 个歌词音节（轨 1）'),
    '自动模式指出词在第二段（旧版只说「没有内置歌词」）', autoHint);
  const noneHint = lyricHint('track_fmt2.mid', 0);
  check(noneHint.includes('8 个音节在轨 1') &&
        !noneHint.includes('此文件没有内置歌词'),
    '选了没词的轨时指路到轨 1，不说「此文件没有」', noneHint);
  const oneHint = lyricHint('track_fmt2.mid', 1);
  check(oneHint.includes('轨 1 自带 8 个歌词音节'),
    '选中带词的第二段时如实报 8 字', oneHint);
  const twoHint = lyricHint('track_fmt2.mid', 2);
  check(twoHint.includes('轨 2 没有歌词') && twoHint.includes('8 个音节在轨 1'),
    '越界轨也不会把第二段的词说成不存在', twoHint);

  mod._midi2jianpu_set_track(-1);
}

// ---- 88. v1.143.0 网页歌词体检跟随「力度与演奏法」开关 ----
// overfull.mid 的 8 个音里有 1 个倚音。开启力度时倚音不占词位，8 字只挂 7；
// 关闭力度后 ExpressionMap 整体停用，倚音按普通音头参与铺排，8 字全挂上。
// 旧版 lyric_info() 漏了 applyRenderOptions()，两种情况都答「挂上 7 字」，
// 关闭力度时就和同一份 HTML 的 8 字自相矛盾。
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'overfull.mid')));
  const lrc = '[00:00.00]一二三四五六七八\n';
  const run = (dyn) => {
    mod._midi2jianpu_set_use_dynamics(dyn);
    const p = mod._malloc(midi.length);
    mod.HEAPU8.set(midi, p);
    const n = mod.lengthBytesUTF8(lrc) + 1;
    const lp = mod._malloc(n);
    mod.stringToUTF8(lrc, lp, n);
    mod._midi2jianpu_set_lyrics(lp);
    const info = mod.UTF8ToString(mod._midi2jianpu_lyric_info(p, midi.length, lp));
    const html = mod.UTF8ToString(mod._midi2jianpu_html(p, midi.length));
    mod._free(lp);
    mod._free(p);
    const words = [...html.matchAll(/class='lyric'>([^<]*)</g)]
      .map((m) => m[1]).filter((w) => w.trim());
    return { info, words };
  };

  const on = run(1);
  check(on.info.includes('挂上 7 字') && on.info.includes('1 字没有音头可挂'),
    '开启力度时体检报 7 字并说明倚音不占词位', on.info);
  check(on.words.length === 7 && on.words.join('') === '一二三四五六七',
    '开启力度时谱面确实只印前 7 字', on.words.join(''));

  const off = run(0);
  check(off.info.includes('挂上 8 字') && !off.info.includes('没有音头可挂'),
    '关闭力度后体检报 8 字，不再误报丢字', off.info);
  check(off.words.length === 8 && off.words.join('') === '一二三四五六七八',
    '关闭力度后谱面 8 字全印，体检与谱面一致', off.words.join(''));

  const infoCount = (s) => Number((s.match(/挂上 (\d+) 字/) || [])[1]);
  check(infoCount(on.info) === on.words.length &&
        infoCount(off.info) === off.words.length,
    '两种开关下体检报的「挂上 N 字」都等于谱面实际字数',
    `${on.info} / ${on.words.length}；${off.info} / ${off.words.length}`);

  mod._midi2jianpu_set_use_dynamics(1);
}

// ---- 89. v1.144.0 倚音不再吞掉它前面的休止列 ----
// HTML 的倚音分支原来直接 continue，把「倚音前面那段空拍」一起跳过。
// parts.mid 的 2 拍弱起因此只画出 1 拍（少了开头的 0 列）；网页端与
// 命令行、MusicXML 的谱面结构就此分叉。
{
  for (const [name, barIndex, wantCols] of
       [['parts.mid', 0, 2], ['overfull.mid', 2, 3]]) {
    const midi = new Uint8Array(readFileSync(path.join(FIXTURES, name)));
    const p = mod._malloc(midi.length);
    mod.HEAPU8.set(midi, p);
    const html = mod.UTF8ToString(mod._midi2jianpu_html(p, midi.length));
    mod._free(p);
    const bars = html.split("<span class='measure'>").slice(1);
    const bar = bars[barIndex] || '';
    const cols = (bar.match(/<span class='note /g) || []).length;
    check(cols === wantCols,
      `${name} 第 ${barIndex + 1} 小节 ${wantCols} 列（旧版少一列）`,
      `实际 ${cols} 列`);
    check(bar.includes("<span class='num'>0</span>"),
      `${name} 第 ${barIndex + 1} 小节的空拍补成了 0 列`, bar.slice(0, 80));
    if (bar.includes("class='grace'")) {
      const r0 = bar.indexOf("<span class='num'>0</span>");
      const g0 = bar.indexOf("class='grace'");
      check(r0 >= 0 && r0 < g0, `${name} 的 0 列排在倚音之前`,
        `rest=${r0} grace=${g0}`);
    }
  }
}

// ---- 90. v1.145.0 --no-dynamics 不再抹掉 MusicXML 的速度 ----
// 速度记号原先整块长在 emitDirections 里，而那个 lambda 的第一句就是
// `if (!expr.enabled()) return;`。网页端勾掉「力度与演奏法」后，MusicXML
// 里的 <metronome> / <sound tempo> 跟着一起消失（midtempo.mid 4 -> 1），
// 导进 MuseScore 一律按 120 播到底。速度是回放速度，不是演奏法。
{
  const temposOf = (frame, name) => {
    const midi = new Uint8Array(readFileSync(path.join(FIXTURES, name)));
    const p = mod._malloc(midi.length);
    mod.HEAPU8.set(midi, p);
    const xml = mod.UTF8ToString(
      mod._midi2jianpu_musicxml(p, midi.length, frame[0], frame[1])) || '';
    mod._free(p);
    return [...xml.matchAll(/<sound tempo="(\d+)"\/>/g)].map((m) => m[1]).join(',');
  };
  for (const [name, want] of
       [['midtempo.mid', '120,90,60,120'], ['tempo_ramp.mid', '']]) {
    mod._midi2jianpu_set_use_dynamics(1);
    const on = temposOf([-1, 1], name);
    mod._midi2jianpu_set_use_dynamics(0);
    const off = temposOf([-1, 1], name);
    mod._midi2jianpu_set_use_dynamics(1);
    check(on === off, `${name} 网页关掉「力度与演奏法」后速度序列一字不差`,
      `${on} vs ${off}`);
    if (want) {
      check(off === want,
        `${name} 的 120→90→60→120 全在（旧版只剩 120）`, off);
    } else {
      check(off.split(',').length === 6,
        `${name} 六条速度全在（旧版 1 条）`, off);
    }
  }
}

// ---- 91. v1.146.0 MusicXML 短轨尾节补齐（各 part 等长） ----
// score-partwise 是矩形谱：各 <part> 的 <measure> 按「在自己 part 里的第几个」
// 对齐，小节数必须相同。渲染循环按片段推进，某条轨提前没音了它的 part 就停在
// 那儿（sample.mid 的 Pad 只有 3 小节，Vocal / Piano 有 4 个）。网页端与 CLI
// 共用同一份 writer，这里验证导出结果确实补齐了、而且补的是整小节休止。
{
  const partMeasures = (xml) => {
    const out = {};
    for (const m of xml.matchAll(/<part id="([^"]+)">([\s\S]*?)<\/part>/g)) {
      out[m[1]] = [...m[2].matchAll(/<measure number="([^"]+)"/g)].map((x) => x[1]);
    }
    return out;
  };
  const xmlOf = (name) => {
    const midi = new Uint8Array(readFileSync(path.join(FIXTURES, name)));
    const p = mod._malloc(midi.length);
    mod.HEAPU8.set(midi, p);
    const xml = mod.UTF8ToString(
      mod._midi2jianpu_musicxml(p, midi.length, -1, 1)) || '';
    mod._free(p);
    return xml;
  };
  for (const [name, want] of [['sample.mid', 4], ['pedal_channels.mid', 3]]) {
    const xml = xmlOf(name);
    const pm = partMeasures(xml);
    const ids = Object.keys(pm);
    check(ids.length >= 2, `${name} 至少两个 part`, ids.join(','));
    const lens = ids.map((k) => pm[k].length);
    check(lens.every((n) => n === want),
      `${name} 网页导出的各 part 小节数都等于 ${want}（旧版长短不一）`,
      lens.join(','));
  }
  // 短 part 的尾节必须是整小节休止
  const xml = xmlOf('sample.mid');
  const p3 = (xml.match(/<part id="P3">([\s\S]*?)<\/part>/) || ['', ''])[1];
  const ms = [...p3.matchAll(/<measure number="[^"]+"[^>]*>[\s\S]*?<\/measure>/g)];
  const tail = ms.length ? ms[ms.length - 1][0] : '';
  check(tail.includes('<rest measure="yes"/>') && !tail.includes('<pitch>'),
    'sample.mid 的 Pad 尾节是整小节休止', tail.slice(0, 120));
}

// ---- 92. v1.156.0 网页选调不再被页眉记到 MIDI 文件头上 ----
// 网页版的调号下拉框走 keyPitch >= 0，与 CLI 的 --key 是同一件事。页眉原来
// 只看「文件里有没有 0x59 调号事件」，于是用户自己选了 D 调，页眉却仍旧印
// 「MIDI调号」——把人的选择说成文件自带的。transpose_key.mid 里明写着 1=Bb，
// 正好用来分辨这两种情况。
{
  const midiKey = new Uint8Array(readFileSync(path.join(FIXTURES, 'transpose_key.mid')));
  const metaOf = (keyPitch, isMajor) => {
    const p = mod._malloc(midiKey.length);
    mod.HEAPU8.set(midiKey, p);
    const html = mod.UTF8ToString(
      mod._midi2jianpu_html(p, midiKey.length, keyPitch, isMajor)) || '';
    mod._free(p);
    const m = html.match(/<div class="meta">([\s\S]*?)<\/div>/);
    return m ? m[1].replace(/<[^>]+>/g, '') : '';
  };

  const auto = metaOf(-1, 1);
  check(auto.includes('MIDI调号') && !auto.includes('手动指定'),
    '自动定调时页眉照旧写 MIDI调号', auto);

  const picked = metaOf(2, 1);        // 用户选 D
  check(picked.includes('手动指定 D'), '网页选调后页眉写「手动指定 D」', picked);
  check(!picked.includes('MIDI调号'),
    '网页选调后页眉不再谎称 MIDI调号', picked);
  check(picked.includes('1=D'),
    '选 D 之后谱面确实是 1=D（页眉与调性一致）', picked);
  // v1.256.0 / v1.261.0：升降号侧就是「调号」本身。CLI --key Ebm 换算成
  // 关系大调 Gb 的六降传下去（不是主音 Eb 自己的三降）；网页下拉此前把这个
  // 侧整个丢了，查表落到 +6，于是同一份 MIDI 网页出 1=F# (D#小调)、
  // <fifths>6，命令行出 1=Gb (Eb小调)、<fifths>-6 —— 谱面 22 行升降号写法全变。
  // v1.261.0 又把 -3/-2（主音侧）改成 -6/-5（关系大调侧），这里连 setter
  // 的越界拒绝一起钉住。
  const resultOf = (fn, keyPitch, isMajor) => {
    const p = mod._malloc(midiKey.length);
    mod.HEAPU8.set(midiKey, p);
    const out = mod.UTF8ToString(mod['_' + fn](p, midiKey.length, keyPitch, isMajor)) || '';
    mod._free(p);
    return out;
  };
  const fifthsOf = (x) => (x.match(/<fifths>(-?\d+)<\/fifths>/) || [])[1];
  check(typeof mod._midi2jianpu_set_key_spelling === 'function',
    'WASM 导出降号拼写 setter（网页与 CLI 的 --key 同源）');
  const ebAuto = fifthsOf(resultOf('midi2jianpu_musicxml', 3, 0));
  check(ebAuto === '6', '不给 hint 时仍是旧行为（Eb 小调查表成 6 升）', ebAuto);
  check(mod._midi2jianpu_set_key_spelling(-6) === -6,
    'set_key_spelling(-6) 返回实际生效值');
  check(fifthsOf(resultOf('midi2jianpu_musicxml', 3, 0)) === '-6',
    'Ebm 与 CLI 一致：<fifths>-6（关系大调 Gb 的六降，不是主音侧 -3、也不是 +6）');
  check(resultOf('midi2jianpu_parse', 3, 0).startsWith('1=Gb (Eb小调'),
    'Ebm 文本谱首行与 CLI 一致：1=Gb (Eb小调…)',
    resultOf('midi2jianpu_parse', 3, 0).slice(0, 40));
  check(mod._midi2jianpu_set_key_spelling(-5) === -5 &&
        fifthsOf(resultOf('midi2jianpu_musicxml', 10, 0)) === '-5',
    'Bbm 与 CLI 一致：<fifths>-5（关系大调 Db 的五降）');
  check(mod._midi2jianpu_set_key_spelling(8) === -5,
    '越界 hint 被拒绝且不静默钳位（保持上一次的 -5）');
  mod._midi2jianpu_set_key_spelling(99);  // 复位，别污染后续段
}

// ---- 93. v1.157.0 四分三连音在网页版也成组标注，增强 LRC 不再吞整句 ----
// 网页与 CLI 共用 notation.cpp 的三连音判据：只认 1/3 体系时，四分三连音
// （每个 2/3 拍）会被当成附点八分画出去，一小节四拍变 4.25 拍。
{
  const tq = new Uint8Array(readFileSync(path.join(FIXTURES, 'triplet_quarter.mid')));
  const p = mod._malloc(tq.length);
  mod.HEAPU8.set(tq, p);
  const html = mod.UTF8ToString(mod._midi2jianpu_html(p, tq.length, -1, 1)) || '';
  const xml = mod.UTF8ToString(mod._midi2jianpu_musicxml(p, tq.length, -1, 1)) || '';

  // 歌词：未闭合的 `<数字…:` 只丢标签本体。旧版把整行剩余的字全丢掉，
  // 网页提示栏还会显示「未识别出歌词」。
  const lrc = '[00:01.00]<3 心:跳一下';
  const n = mod.lengthBytesUTF8(lrc) + 1;
  const lp = mod._malloc(n);
  mod.stringToUTF8(lrc, lp, n);
  const info = mod.UTF8ToString(mod._midi2jianpu_lyric_info(p, tq.length, lp)) || '';
  mod._free(lp);
  mod._free(p);

  check(html.includes('trip'), '四分三连音在网页谱面上成组标注（trip）',
    html.slice(0, 160));
  check(xml.includes('<time-modification><actual-notes>3</actual-notes>'),
    '网页导出的 MusicXML 带 3:2 time-modification', xml.slice(0, 160));
  check(xml.includes('<type>quarter</type>'),
    '四分三连音的 <type> 是 quarter（不是 eighth）');
  // `<3 心:跳一下` 共 8 个字（含字面量 `<3`）。旧版在这里直接把整行丢掉，
  // 网页提示栏显示「未识别出歌词行」。
  const parsed = (info.match(/，?按 (?:LRC|JSON) 解析 (\d+) 字/) || [])[1];
  check(parsed && Number(parsed) >= 7,
    '未闭合增强标签不再吞掉后面的正文（解析出 ' + parsed + ' 字）', info);
}

// ---- 94. v1.158.0 网页版也不再把 3.708 拍的休止画成 4 拍 ----
// 网页与 CLI 共用 html_writer.cpp 的休止拆列：按最近档上取整时，1780 tick
// 的休止会画成一个 4 拍的 0 列，这一小节读出 4.25 拍。修好之后拆成
// 3.5 + 0.5 + 0.125 三列，余下不足 1/8 拍的部分留成看不见的洞。
{
  const og = new Uint8Array(readFileSync(path.join(FIXTURES, 'offgrid_rest.mid')));
  const p = mod._malloc(og.length);
  mod.HEAPU8.set(og, p);
  const html = mod.UTF8ToString(mod._midi2jianpu_html(p, og.length, -1, 1)) || '';
  const xml = mod.UTF8ToString(mod._midi2jianpu_musicxml(p, og.length, -1, 1)) || '';
  mod._free(p);

  check((html.match(/class='note whole'/g) || []).length === 1,
    '网页谱面只剩第 1 小节那一个整小节休止列（第 2 小节不再画 4 拍）',
    html.slice(0, 200));
  check(html.includes('thirtysecond'),
    '休止拆到三十二分（0.125 拍）那一列，而不是整小节一列', html.slice(0, 200));
  check(xml.includes('<duration>1780</duration>'),
    '网页导出的 MusicXML 仍写真实时值 1780', xml.slice(0, 200));
}


// ---- 95. v1.164.0 网页移调：与 CLI --transpose 同一层换算、同一句措辞 ----
// 网页过去完全没有移调能力：MIDI 定在 Bb、歌手只能唱到 F，用户只能回 DAW 里
// 重新导出。这里走的是 CLI 的 transposeData()，位置也一样（解析之后、量化与
// 定调之前），所以谱面音高、调号、页眉措辞、试听音高四者不会各说各话。
{
  const tk = readFixture('transpose_key.mid');   // 文件自带 1=Bb，第 5 小节转 1=D
  const tMeta = (semis, keyPitch, isMajor) => {
    const p = mod._malloc(tk.length);
    mod.HEAPU8.set(tk, p);
    mod._midi2jianpu_set_transpose(semis);
    const html = mod.UTF8ToString(mod._midi2jianpu_html(
      p, tk.length, keyPitch === undefined ? -1 : keyPitch,
      isMajor === undefined ? 1 : isMajor)) || '';
    mod._free(p);
    const m = html.match(/<div class="meta">([\s\S]*?)<\/div>/);
    return { meta: m ? m[1].replace(/<[^>]+>/g, '') : '', html };
  };
  const tXml = (semis) => {
    const p = mod._malloc(tk.length);
    mod.HEAPU8.set(tk, p);
    mod._midi2jianpu_set_transpose(semis);
    const x = mod.UTF8ToString(mod._midi2jianpu_musicxml(p, tk.length, -1, 1)) || '';
    mod._free(p);
    return x;
  };
  const fifthsOf = (x) => [...x.matchAll(/<fifths>(-?\d+)<\/fifths>/g)].map((m) => m[1]);

  check(typeof mod._midi2jianpu_set_transpose === 'function' &&
        typeof mod._midi2jianpu_transpose_folded === 'function',
    '网页移调的两个导出都在（否则下拉框点了没反应）');

  const plain = tMeta(0);
  const up2 = tMeta(2);
  check(up2.meta.includes('1=C') && plain.meta.includes('1=Bb'),
    '移调 +2 后页眉从 1=Bb 变 1=C（调号一起平移）', up2.meta);
  check(up2.meta.includes('MIDI调号，已随移调平移'),
    '移调后页眉说清「MIDI调号，已随移调平移」，不谎称文件本来就写着这个调', up2.meta);
  check(!plain.meta.includes('已随移调平移'),
    '没移调时页眉不多这句（默认输出不变）', plain.meta);

  const oct = tMeta(12);
  check(oct.meta.includes('1=Bb') && !oct.meta.includes('已随移调平移'),
    '整八度移调不改调性：仍是 1=Bb，也不声称调号平移过', oct.meta);

  const picked = tMeta(2, 2, 1);                 // 用户选 D，再 +2
  check(picked.meta.includes('手动指定 D，已随移调平移') && picked.meta.includes('1=E'),
    '手动选调 + 移调：页眉说的是用户选的 D，谱面是 1=E', picked.meta);

  const minor = tMeta(5, 9, 0);                  // 用户选 a 小调，再 +5
  check(minor.meta.includes('手动指定 A小调'),
    '小调选调后页眉写主音名「A小调」，不再写成关系大调的「C」', minor.meta);

  const f0 = fifthsOf(tXml(0));
  const f2 = fifthsOf(tXml(2));
  check(f0[0] === '-2' && f2[0] === '0',
    `MusicXML 的 <fifths> 跟着移调平移（${f0[0]} → ${f2[0]}）`, f2.join(','));

  // 试听音高必须与谱面一致：谱面移了 +2，播放还是原调就成了两首曲子
  const pitches = (semis) => {
    const p = mod._malloc(tk.length);
    mod.HEAPU8.set(tk, p);
    mod._midi2jianpu_set_transpose(semis);
    const j = JSON.parse(mod.UTF8ToString(mod._midi2jianpu_get_notes_json(p, tk.length)) || '[]');
    mod._free(p);
    return j.map((n) => n.pitch);
  };
  const base = pitches(0);
  const moved = pitches(2);
  check(base.length > 0 && base.length === moved.length &&
        moved.every((v, i) => v === base[i] + 2),
    `试听音高逐个 +2（${moved.length} 个音）`, moved.slice(0, 6).join(','));

  // 文本谱也走同一条移调路径（网页「复制简谱」按钮）
  const textOf = (semis) => {
    const p = mod._malloc(tk.length);
    mod.HEAPU8.set(tk, p);
    mod._midi2jianpu_set_transpose(semis);
    const t = mod.UTF8ToString(mod._midi2jianpu_parse(p, tk.length, -1, 1)) || '';
    mod._free(p);
    return t;
  };
  check(textOf(0) !== textOf(2) && textOf(0) === textOf(0),
    '文本谱同样按移调后的音高写（复制出来的谱子与网页一致）');

  // 幂等：同一份文件连渲染两次 0 半音，结果必须逐字节相同（不累加）
  const a1 = tMeta(0).html, a2 = tMeta(0).html;
  check(a1 === a2, '移调是「每次从原文件重算」而不是在上一次结果上累加');

  // 越界拒绝：±60 之外不生效，不静默钳位
  const back = mod._midi2jianpu_set_transpose(61);
  const now = mod._midi2jianpu_set_transpose(0);
  check(back === 0 && now === 0, 'set_transpose(61) 被拒绝，仍停在 0（不静默钳位到 60）');

  // 越界折回：+60 必然把高音推出 127，页面要如实报折回数
  tMeta(60);
  const folded = mod._midi2jianpu_transpose_folded();
  tMeta(0);
  check(folded > 0, `移调越界时上报折回音数（${folded} 个音）`);
  check(mod._midi2jianpu_transpose_folded() === 0, '回到 0 半音后折回计数清零');
}

// ---- 96. v1.165.0 网页「每行小节数」：与 CLI --bars 同口径，顺带补上打印不断行 ----
// 网页过去只有「一行约 16 拍」的自动折算：打印成歌本时行宽参差，而且基础打印
// 样式只护住 .measure、不护 .row —— 一行会被分页撕成两半，剩下的半行看着像
// 漏印。这里把 CLI --bars 的语义搬到网页（0 = 自动，1~8 = 固定），取值域一致。
{
  const bp = readFixture('sample.mid');
  const bpHtml = (perRow) => {
    const p = mod._malloc(bp.length);
    mod.HEAPU8.set(bp, p);
    mod._midi2jianpu_set_bars(perRow);
    const h = mod.UTF8ToString(mod._midi2jianpu_html(p, bp.length, -1, 1)) || '';
    mod._free(p);
    return h;
  };
  const rowsOf = (html) => html.split("<div class='row'").slice(1);
  const countsOf = (html) => rowsOf(html).map((c) => (c.match(/class='measure/g) || []).length);
  const measuresOf = (html) => (html.match(/class='measure/g) || []).length;

  check(typeof mod._midi2jianpu_set_bars === 'function',
    '网页每行小节数的导出在（否则下拉框点了没反应）');

  const auto = bpHtml(0);
  check(!auto.includes('@media print{.row{break-inside:avoid'),
    '自动折算（默认）不多出 .row 打印保护，输出与旧版一致');

  const four = bpHtml(4);
  check(four.includes('@media print{.row{break-inside:avoid'),
    '指定每行小节数后带上 .row 打印保护（一行不再被分页撕开）');

  const c4 = countsOf(four);
  check(c4.length > 0 && Math.max(...c4) <= 4 && c4.some((n) => n === 4),
    `每行最多 4 小节且确实压满过 4（各行列数 ${c4.join('/')}）`);

  // 换档位只改分行，不改内容：小节总数三种设置下必须一致
  const c2 = countsOf(bpHtml(2));
  check(measuresOf(auto) === measuresOf(four) && measuresOf(auto) === measuresOf(bpHtml(8)),
    `换每行小节数不增删小节（${measuresOf(auto)} 小节）`);
  check(c2.length > c4.length,
    `每行 2 小节的行数多于每行 4 小节（${c2.length} > ${c4.length}）`);

  // 变拍号：自动折算只认第一小节拍号，固定 N 则一段到底（CLI 注释里的原话）
  const tk = readFixture('transpose_key.mid');
  const tkCounts = (perRow) => {
    const p = mod._malloc(tk.length);
    mod.HEAPU8.set(tk, p);
    mod._midi2jianpu_set_bars(perRow);
    const h = mod.UTF8ToString(mod._midi2jianpu_html(p, tk.length, -1, 1)) || '';
    mod._free(p);
    return countsOf(h);
  };
  const tkAuto = tkCounts(0), tk3 = tkCounts(3);
  check(tk3.length > 0 && Math.max(...tk3) <= 3 && tk3.length !== tkAuto.length,
    `转调素材：自动 ${tkAuto.length} 行、固定 3 小节 ${tk3.length} 行（行宽被压平）`);

  // 文本谱与 MusicXML 不分行，不能跟着变
  const textOf = (perRow) => {
    const p = mod._malloc(bp.length);
    mod.HEAPU8.set(bp, p);
    mod._midi2jianpu_set_bars(perRow);
    const t = mod.UTF8ToString(mod._midi2jianpu_parse(p, bp.length, -1, 1)) || '';
    mod._free(p);
    return t;
  };
  const xmlOf = (perRow) => {
    const p = mod._malloc(bp.length);
    mod.HEAPU8.set(bp, p);
    mod._midi2jianpu_set_bars(perRow);
    const x = mod.UTF8ToString(mod._midi2jianpu_musicxml(p, bp.length, -1, 1)) || '';
    mod._free(p);
    return x;
  };
  check(textOf(0) === textOf(6) && xmlOf(0) === xmlOf(6),
    '每行小节数只作用于 HTML：文本谱与 MusicXML 一字不改');

  // 幂等：同一设置连渲染两次必须同字节（不在上一次结果上叠加）
  check(bpHtml(5) === bpHtml(5), '每行小节数是「每次重设」而不是累积');

  // 越界拒绝：CLI --bars 只认 1~8（0 是自动），网页同样不静默钳位
  mod._midi2jianpu_set_bars(4);
  const r9 = mod._midi2jianpu_set_bars(9);
  const rn = mod._midi2jianpu_set_bars(-1);
  check(r9 === 4 && rn === 4, `set_bars 越界被拒绝并保持原值（9→${r9}, -1→${rn}）`);

  // 复位，别把状态漏给后面的用例
  mod._midi2jianpu_set_bars(0);
  check(bpHtml(0) === auto, '复位到自动后输出回到默认版式');
}

// ---- 97. v1.166.0 网页「弱起」开关：与 CLI --pickup / --no-pickup 同源 ----
// 网页过去只能自动判定弱起，且自动判错时无从纠正（CLI 有 --pickup 覆盖）。
// 这里把三态语义搬到网页：-1 自动 / 0 关闭 / >0 手动拍数，换算与越界校验
// 共用 notation.cpp 的 applyPickupOption，绝不出现「网页与 CLI 不同谱」。
{
  const pk = readFixture('pickup.mid');
  const render = (beats) => {
    const p = mod._malloc(pk.length);
    mod.HEAPU8.set(pk, p);
    mod._midi2jianpu_set_pickup(beats);
    const h = mod.UTF8ToString(mod._midi2jianpu_html(p, pk.length, -1, 1)) || '';
    mod._free(p);
    return h;
  };
  const errOf = (beats) => {
    mod._midi2jianpu_set_pickup(beats);
    render(beats);
    return mod.UTF8ToString(mod._midi2jianpu_pickup_error()) || '';
  };

  check(typeof mod._midi2jianpu_set_pickup === 'function' &&
        typeof mod._midi2jianpu_pickup_error === 'function',
    '网页弱起开关与错误提示的导出都在（否则下拉框点了没反应）');

  const auto = render(-1);
  check(auto === render(-1), '自动弱起（默认）连渲染两次同字节（无状态累积）');

  // 无弱起：CLI --no-pickup 把 data.pickupTicks 设 0，谱面与自动不同。
  const off = render(0);
  check(off !== auto && auto.includes('弱起'),
    '关闭弱起后谱面改变且自动版确有弱起标签');
  check(errOf(0) === '', '关闭弱起不产生错误提示');

  // 手动 1 拍：与 CLI --pickup 1 走同一换算；pickup.mid 自动判的也是 1 拍，
  // 所以这时谱面与自动版应当逐字节一致（同值不同来源，结果不许分叉）。
  const one = render(1);
  check(one === auto, '手动 1 拍与自动判出的 1 拍谱面逐字节一致');
  check(errOf(1) === '', '合法手动拍数不产生错误提示');

  // 手动 2 拍：与自动不同，证明「手动值真的写进了谱面」。
  const two = render(2);
  check(two !== auto && two !== off, '手动 2 拍产生第三套谱面（值真生效）');

  // 越界：4/4 里 4 拍 = 整小节，CLI 直接 rc=1；网页无 rc，退回自动判定
  // 并给出原因，绝不把越界值静默写进谱面。
  const bad = render(4);
  check(bad === auto, '越界 4 拍退回自动判定，谱面不留下越界痕迹');
  const be = errOf(4);
  check(be.includes('整小节') || be.includes('不小于'),
    `越界拍数给出可读原因（${be.slice(0, 40)}）`);
  check(errOf(1) === '', '越界后回到合法值，错误提示被清掉');

  // 非有限值与过大拍数拒绝，返回旧值，页面可据此把下拉拉回。
  mod._midi2jianpu_set_pickup(2);
  const nan = mod._midi2jianpu_set_pickup(NaN);
  const inf = mod._midi2jianpu_set_pickup(Infinity);
  const big = mod._midi2jianpu_set_pickup(99);
  check(nan === 2 && inf === 2 && big === 2,
    `NaN/Inf/99 被拒绝并保持原值（${nan}/${inf}/${big}）`);

  // 只作用于谱面：试听音符时间不随弱起改动（弱起是记谱网格，不是播放偏移）。
  const notesOf = (beats) => {
    const p = mod._malloc(pk.length);
    mod.HEAPU8.set(pk, p);
    mod._midi2jianpu_set_pickup(beats);
    const j = mod.UTF8ToString(mod._midi2jianpu_get_notes_json(p, pk.length)) || '';
    mod._free(p);
    return j;
  };
  check(notesOf(-1) === notesOf(0), '弱起开关不改变试听音符时间（与 CLI 同口径）');

  mod._midi2jianpu_set_pickup(-1);
  check(render(-1) === auto, '复位到自动后输出回到默认版式');
}

// ---- 98. v1.167.0 网页「宫音」下拉：与 CLI --gong 同源 ----
// 五声曲自动判定的宫音会错（pentatonic.mid 自动是 G 徵调式 1=C，--gong F
// 却是 G 商调式 1=F），网页过去只有开关没有手动指定，判错无从纠正。
// 换算统一走 notation.cpp::keyFromGongTransposed，CLI 与网页不会分叉。
{
  const pt = readFixture('pentatonic.mid');
  const reset = () => {
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_bars(0);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_use_pentatonic(1);
    mod._midi2jianpu_set_gong(-1, 99);
  };
  const render = (fn) => {
    const p = mod._malloc(pt.length);
    mod.HEAPU8.set(pt, p);
    const out = mod.UTF8ToString(fn(p, pt.length, -1, 1)) || '';
    mod._free(p);
    return out;
  };
  const html = () => render(mod._midi2jianpu_html);

  check(typeof mod._midi2jianpu_set_gong === 'function',
    '宫音下拉的导出存在（否则选了没反应）');

  reset();
  const auto = html();
  check(auto.includes('G 徵调式') && auto.includes('1=C'),
    '默认自动宫音与 CLI 的 pentatonic.mid 判定一致');
  check(mod._midi2jianpu_set_gong(-1, 99) === -1 && html() === auto,
    '自动宫音连渲染两次同字节（无状态累积）');

  check(mod._midi2jianpu_set_gong(5, 99) === 5, 'set_gong(5) 返回实际生效值');
  const f = html();
  check(f !== auto && f.includes('手动指定宫音 F') && f.includes('G 商调式'),
    'F 宫：页眉措辞与调式名都与 CLI --gong F 同口径');
  check(html() === f, '同一宫音连渲染两次同字节');

  check(mod._midi2jianpu_set_gong(1, -5) === 1, 'Db 宫（降号侧 hint）被接受');
  const db = html();
  check(db !== f && db.includes('宫音 Db'),
    '降号写法被记住，不查表写成 C#');

  // 三个输出入口都要响应同一个宫音，不能只改 HTML。
  reset();
  const aText = render(mod._midi2jianpu_parse);
  const aXml = render(mod._midi2jianpu_musicxml);
  mod._midi2jianpu_set_gong(5, 99);
  const fText = render(mod._midi2jianpu_parse);
  const fXml = render(mod._midi2jianpu_musicxml);
  // 文本谱页眉不写 keySourceNote（那是 HTML 专用），只写调号与调式名。
  check(fText !== aText && fText.includes('1=F') && fText.includes('宫音 F'),
    '文本谱也随宫音改变，页眉调号与调式名一起变');
  check(fXml !== aXml && fXml.includes('<fifths>-1</fifths>'),
    'MusicXML 也随宫音改变，调号写成 F 的 -1');

  // 宫音是「原调」：移调时宫音与升降号侧一起走，页眉保留用户选的原名。
  reset();
  mod._midi2jianpu_set_gong(5, 99);
  mod._midi2jianpu_set_transpose(2);
  const shifted = html();
  check(shifted.includes('手动指定宫音 F，已随移调平移') && shifted.includes('1=G'),
    '手动宫音随移调平移，页眉仍写用户选的原宫音');
  check(shifted !== f, '移调后的谱面与原调不同');

  // 越界不静默钳位：返回旧值，谱面保持上一次合法选择。
  reset();
  mod._midi2jianpu_set_gong(5, 99);
  check(mod._midi2jianpu_set_gong(12, 99) === 5 && html() === f,
    'pc=12 越界被拒绝，仍用原宫音');
  check(mod._midi2jianpu_set_gong(-2, 99) === 5 &&
        mod._midi2jianpu_set_gong(5, 8) === 5,
    'pc=-2 / hint=8 越界都被拒绝');

  reset();
  check(html() === auto, '复位后输出回到默认判定');
}

// ---- 99. v1.168.0 网页「时值量化」开关：与 CLI --no-quantize 同源 ----
// 人演奏的 note-off 普遍提前，自动量化把 humanized.mid 的附点八分吸附成
// 普通八分；CLI 有 --no-quantize 出口，网页过去强制量化无从还原原始时值。
// 两个入口调用的仍是同一个 m2j::quantizeTiming()，只差一个布尔。
{
  const hm = readFixture('humanized.mid');
  const reset = () => {
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_bars(0);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_gong(-1, 99);
    mod._midi2jianpu_set_quantize(1);
  };
  const render = (fn) => {
    const p = mod._malloc(hm.length);
    mod.HEAPU8.set(hm, p);
    const out = mod.UTF8ToString(fn(p, hm.length, -1, 1)) || '';
    mod._free(p);
    return out;
  };
  const html = () => render(mod._midi2jianpu_html);

  check(typeof mod._midi2jianpu_set_quantize === 'function' &&
        typeof mod._midi2jianpu_quantize_adjusted === 'function',
    '量化开关与修正数报告两个导出都在');

  reset();
  const on = html();
  const adjusted = mod._midi2jianpu_quantize_adjusted();
  check(adjusted > 0, '默认开量化时如实报告修正音符数');
  check(html() === on && mod._midi2jianpu_quantize_adjusted() === adjusted,
    '同开关连渲染两次同字节、修正数不累积');

  check(mod._midi2jianpu_set_quantize(0) === 0, 'set_quantize(0) 返回实际生效值');
  const off = html();
  check(off !== on && off.includes('='),
    '关量化后谱面改变，保留原始附点时值');
  check(mod._midi2jianpu_quantize_adjusted() === 0,
    '关量化后修正数归零，状态行不顶上一版的数字');
  check(html() === off, '关量化连渲染两次同字节');

  // 三个渲染入口都要响应同一个开关，不能只改 HTML。
  // 注意先拨回开：上面几步把开关留在了「关」，直接取 on* 会拿到关量化版。
  mod._midi2jianpu_set_quantize(1);
  const onText = render(mod._midi2jianpu_parse);
  const onXml = render(mod._midi2jianpu_musicxml);
  mod._midi2jianpu_set_quantize(0);
  const offText = render(mod._midi2jianpu_parse);
  const offXml = render(mod._midi2jianpu_musicxml);
  check(offText !== onText && offXml !== onXml,
    '文本谱与 MusicXML 也随量化开关改变');

  // 越界/任意整数按布尔口径接受；非 0 一律开，与 set_use_* 一致。
  check(mod._midi2jianpu_set_quantize(7) === 1 && html() === on,
    '非 0 值按「开」处理，谱面与默认量化一致');

  reset();
  check(html() === on, '复位后输出回到默认量化版式');
}

// ---- 100. v1.169.0 网页「文本谱小节号」：与 CLI --bar-numbers 同源 ----
// CLI `--bar-numbers` 给复制出去的文本谱每行开头加 [N] 前缀；网页此前复制
// 简谱拿到的是无编号文本，长谱按小节定位无从下手。formatJianpu 第 3 参
// 本就支持，这里只把布尔透传到 parse 入口，HTML/XML 不受影响（本就印小节号）。
{
  const sp = readFixture('sample.mid');
  const render = (fn) => {
    const p = mod._malloc(sp.length);
    mod.HEAPU8.set(sp, p);
    const out = mod.UTF8ToString(fn(p, sp.length, -1, 1)) || '';
    mod._free(p);
    return out;
  };

  check(typeof mod._midi2jianpu_set_bar_numbers === 'function',
    '文本小节号开关的导出存在');

  mod._midi2jianpu_set_bar_numbers(0);
  const plain = render(mod._midi2jianpu_parse);
  check(plain.indexOf('[2]') < 0, '默认关：文本谱没有行首小节号');

  check(mod._midi2jianpu_set_bar_numbers(1) === 1, 'set_bar_numbers(1) 返回生效值');
  const numbered = render(mod._midi2jianpu_parse);
  check(numbered !== plain && numbered.includes('[2]') && numbered.includes('[3]'),
    '开：文本谱每行开头出现 [2] [3] 小节号');
  check(render(mod._midi2jianpu_parse) === numbered, '同开关连出两次同字节');

  // 只作用于文本谱：HTML/XML 不受这个开关影响，与 CLI 的警告口径一致。
  const htmlOn = render(mod._midi2jianpu_html);
  const xmlOn = render(mod._midi2jianpu_musicxml);
  mod._midi2jianpu_set_bar_numbers(0);
  check(render(mod._midi2jianpu_html) === htmlOn &&
        render(mod._midi2jianpu_musicxml) === xmlOn,
    'HTML 与 MusicXML 不随此开关改变（本就无条件印小节号）');

  check(mod._midi2jianpu_set_bar_numbers(7) === 1 &&
        render(mod._midi2jianpu_parse) === numbered,
    '非 0 值按「开」处理');
  mod._midi2jianpu_set_bar_numbers(0);
  check(render(mod._midi2jianpu_parse) === plain, '复位后文本谱回到无编号版');
}

// ---- 101. v1.170.0 网页「中途转调」：与 CLI --no-key-changes 同源 ----
// CLI 关掉转调后全曲按曲首一个调记谱：文本页眉不写转调链、HTML 不标
// 「转 1=D」、MusicXML 只写一次 <key>。此前网页只读 key_change_count
// 做提示，没有任何开关能真正关掉转调。这里守三端一致，并守无转调文件
// 逐字节不变（这正是默认开启的零回归要求）。
{
  const mod_ = readFixture('modulation.mid');
  const sample = readFixture('sample.mid');
  const render = (bytes, fn) => {
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const out = mod.UTF8ToString(fn(p, bytes.length, -1, 1)) || '';
    mod._free(p);
    return out;
  };

  check(typeof mod._midi2jianpu_set_key_changes === 'function',
    '中途转调开关的导出存在');
  check(mod._midi2jianpu_set_key_changes(1) === 1,
    'set_key_changes(1) 返回生效值');

  const onHtml = render(mod_, mod._midi2jianpu_html);
  const onText = render(mod_, mod._midi2jianpu_parse);
  const onXml = render(mod_, mod._midi2jianpu_musicxml);
  check(onHtml.includes('1=C') && onHtml.includes('转 1=D'),
    '开：HTML 页眉有转调链、变化小节标「转 1=D」');

  mod._midi2jianpu_set_key_changes(0);
  const offHtml = render(mod_, mod._midi2jianpu_html);
  const offText = render(mod_, mod._midi2jianpu_parse);
  const offXml = render(mod_, mod._midi2jianpu_musicxml);
  check(!offHtml.includes('转 1=D') && offHtml.indexOf('1=C 大调 →') < 0,
    '关：HTML 没有转调链与转调标签，全曲一个调');
  check(offHtml !== onHtml && offText !== onText && offXml !== onXml,
    '文本 / HTML / MusicXML 三端都随开关改变，不会只改一端');
  const keysOn = (onXml.match(/<key>/g) || []).length;
  const keysOff = (offXml.match(/<key>/g) || []).length;
  check(keysOff < keysOn && keysOff === 2,
    '关：MusicXML 每个 part 只写一次 <key>（开时 ' + keysOn + ' 个，关时 ' + keysOff + ' 个）');

  // 无转调文件关掉开关必须逐字节不变：默认开启时一个字节都没动。
  const sOn = [render(sample, mod._midi2jianpu_parse),
               render(sample, mod._midi2jianpu_html),
               render(sample, mod._midi2jianpu_musicxml)];
  const sOff = [render(sample, mod._midi2jianpu_parse),
                render(sample, mod._midi2jianpu_html),
                render(sample, mod._midi2jianpu_musicxml)];
  check(sOn.every((v, i) => v === sOff[i]),
    '无转调文件（sample.mid）开关前后三端逐字节一致');

  check(mod._midi2jianpu_set_key_changes(7) === 1 &&
        render(mod_, mod._midi2jianpu_html) === onHtml,
    '非 0 值按「开」处理，谱面与默认一致');
  mod._midi2jianpu_set_key_changes(1);
  check(render(mod_, mod._midi2jianpu_html) === onHtml,
    '复位后输出回到默认开启版');
}

// ---- 102. v1.171.0 关掉内置歌词后提示改口，与 CLI --no-midi-lyrics 同源 ----
// 此前 midiLyricHint() 完全不看 g_useMidiLyrics：关掉后谱面已经没词了，
// 提示栏却还说「此文件自带 N 个歌词音节（轨 1）」，选到无词轨甚至诱导
// 「把轨道选回自动才会用上」。CLI 这时早已改口「已忽略 … N 个事件」。
{
  const kb = readFixture('karaoke.mid');
  const hint = (on, track) => {
    mod._midi2jianpu_set_use_midi_lyrics(on ? 1 : 0);
    mod._midi2jianpu_set_track(track);
    const p = mod._malloc(kb.length);
    mod.HEAPU8.set(kb, p);
    const s = mod.UTF8ToString(mod._midi2jianpu_midi_lyric_info(p, kb.length)) || '';
    mod._free(p);
    return s;
  };

  const on = hint(true, -1), off = hint(false, -1);
  check(/自带 \d+ 个歌词音节/.test(on), '开：仍提示自带音节（原行为不变）', on);
  check(/已忽略 MIDI 内置歌词: \d+ 个事件/.test(off), '关：与 CLI 同口径提示已忽略', off);
  check(!off.includes('自带') && !off.includes('才会用上'),
    '关：不再说自带、不再诱导换轨', off);
  check(on !== off, '开关确实改变提示文案');

  // 关态切到无词轨：v1.292.0 起按当前轨数事件，0 条时与 CLI 一样不出这句；
  // 绝不能报「已忽略 0 个事件」，也不能说回「把轨道选回自动才会用上」。
  const offOther = hint(false, 2);
  check(offOther === '',
    '关+无词轨：本轨 0 条时不报 0、不诱导换轨', offOther);

  check(/自带/.test(hint(true, -1)), '复位开态');
}

// ---- 103. v1.172.0 宫音提示编码两位宽：gong=10/11 不再串位 ----
// detectPentatonic 枚举 12 个宫音，gongPc 能到 10(A#)/11(B)。旧编码
// final*100+gong*10+mode 在 gong>=10 时向百位进位，网页解码出的宫音与
// 终止音全错（B宫徵调式被说成「1=C# / G徵」，与谱面页眉「1=B」矛盾）。
// 这里现场拼两份五声单轨 SMF，验证新编码 final*10000+gong*100+mode
// 解出的值与 CLI 页眉真值一致；不动谱面输出。
{
  // gong 宫五声（宫商角徵羽 = 0/2/4/7/9），末音落 finalRel 指定的正音
  const pentMidi = (gong, finalRel) => {
    const pcs = [0, 2, 4, 7, 9].map((d) => (gong + d) % 12);
    const seq = pcs.concat(pcs.slice().reverse(), pcs, [(gong + finalRel) % 12]);
    let body = [0x00, 0xff, 0x03, 0x06, 0x43, 0x6f, 0x6e, 0x64, 0x75, 0x63, 0x74,
                0x00, 0xff, 0x51, 0x03, 0x07, 0xa1, 0x20,
                0x00, 0xff, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08];
    let tick = 0;
    const vlq = (n) => { const b = [n & 0x7f]; n >>= 7; while (n) { b.unshift((n & 0x7f) | 0x80); n >>= 7; } return b; };
    for (const pc of seq) {
      const pitch = 60 + pc;
      body = body.concat(vlq(tick === 0 ? 0 : 0), [0x90, pitch, 0x5a]);
      body = body.concat(vlq(480), [0x80, pitch, 0x00]);
      tick += 480;
    }
    body = body.concat(vlq(0), [0xff, 0x2f, 0x00]);
    const chunk = new Uint8Array(8 + body.length);
    chunk.set([0x4d, 0x54, 0x72, 0x6b], 0);
    new DataView(chunk.buffer).setUint32(4, body.length);
    chunk.set(body, 8);
    const all = new Uint8Array(14 + chunk.length);
    all.set([0x4d, 0x54, 0x68, 0x64], 0);
    const hv = new DataView(all.buffer, 4, 10);
    hv.setUint32(0, 6); hv.setUint16(4, 1); hv.setUint16(6, 1); hv.setUint16(8, 480);
    all.set(chunk, 14);
    return all;
  };

  const query = (bytes) => {
    mod._midi2jianpu_set_use_pentatonic(1);
    mod._midi2jianpu_set_gong(-1, 99);
    mod._midi2jianpu_set_transpose(0);
    const p = mod._malloc(bytes.length); mod.HEAPU8.set(bytes, p);
    const info = mod._midi2jianpu_pentatonic_info(p, bytes.length);
    mod._free(p);
    return info;
  };
  // 网页解码口径（与 index.html 逐字一致）
  const decode = (pi) => ({ fin: Math.floor(pi / 10000),
                            gong: Math.floor(pi / 100) % 100, md: pi % 100 });

  const bGong = query(pentMidi(11, 7));   // B宫徵(7)、终止 pc=6
  const b = decode(bGong);
  check(b.gong === 11 && b.fin === 6 && b.md === 5,
    'B宫(11)徵调式解出宫音11/终止6/徵5', `${bGong} -> ${JSON.stringify(b)}`);

  const aGong = query(pentMidi(10, 9));   // A#宫羽(9)、终止 pc=7
  const a = decode(aGong);
  check(a.gong === 10 && a.fin === 7 && a.md === 6,
    'A#宫(10)羽调式解出宫音10/终止7/羽6', `${aGong} -> ${JSON.stringify(a)}`);

  // 低宫音仍按原有语义，只是整体放大到两位宽
  const cGong = query(pentMidi(0, 7));    // C宫徵、终止 pc=7
  const c = decode(cGong);
  check(c.gong === 0 && c.fin === 7 && c.md === 5,
    'C宫(0)徵调式解出宫音0/终止7/徵5', `${cGong} -> ${JSON.stringify(c)}`);
}

// ---- 104. v1.175.0 歌词格式导出：网页不再对 JSON 谎称 LRC tempo map ----
// CLI 只在 LRC 时说「歌词秒数已按 tempo map 分段换算」；这个判定与
// lyric_info 里的「按 LRC / 按 JSON 解析」同走 detectLyricFormat("")。
{
  check(typeof mod._midi2jianpu_lyric_format === 'function',
    'WASM 产物带 _midi2jianpu_lyric_format 导出（v1.175.0）');
  const lyricFormat = (text) => {
    const n = mod.lengthBytesUTF8(text) + 1;
    const p = mod._malloc(n);
    mod.stringToUTF8(text, p, n);
    const v = mod._midi2jianpu_lyric_format(p);
    mod._free(p);
    return v;
  };
  const lrcText = '[00:00.00]春\n[00:01.00]江';
  const jsonText = '[{"start_beat":0,"text":"春"}]';
  check(lyricFormat(lrcText) === 1, 'LRC 秒时间戳判为 1');
  check(lyricFormat(jsonText) === 2, 'JSON start_beat 判为 2');
  check(lyricFormat('  ' + lrcText) === 1, '前导空白的 LRC 仍判 1（不靠首字符猜）');
  check(lyricFormat('[{"text":"春","start_beat":0}]') === 2,
    '字段顺序颠倒的 JSON 仍判 2');

  const sample = readFixture('sample.mid');
  const lyricInfoOf = (text) => {
    const p = mod._malloc(sample.length);
    mod.HEAPU8.set(sample, p);
    const n = mod.lengthBytesUTF8(text) + 1;
    const lp = mod._malloc(n);
    mod.stringToUTF8(text, lp, n);
    const s = mod._midi2jianpu_lyric_info(p, sample.length, lp);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(lp);
    mod._free(p);
    return out;
  };
  check(lyricFormat(lrcText) === 1 && lyricInfoOf(lrcText).includes('按 LRC 解析'),
    '同一 LRC：format 导出与 lyric_info 说法一致');
  check(lyricFormat(jsonText) === 2 && lyricInfoOf(jsonText).includes('按 JSON 解析'),
    '同一 JSON：format 导出与 lyric_info 说法一致');
}

// ---- 105. v1.176.0 试听数据与时值量化同源：关掉量化后耳朵听到的也变 ----
{
  const human = readFixture('humanized.mid');
  const firstPlayNote = (on) => {
    mod._midi2jianpu_set_track(-1);
    mod._midi2jianpu_set_quantize(on);
    const p = mod._malloc(human.length);
    mod.HEAPU8.set(human, p);
    mod._midi2jianpu_get_notes_json(p, human.length);
    const len = mod._midi2jianpu_result_len();
    const b = mod._malloc(len + 1);
    mod._midi2jianpu_copy_result(b, len + 1);
    const txt = mod.UTF8ToString(b);
    mod._free(p);
    mod._free(b);
    return JSON.parse(txt)[0];
  };
  // humanized.mid：division=960、♩=72；量化开首音 480 tick=0.417s，
  // 关掉后保留原 408 tick=0.354s（CLI --player 的同口径真值）。
  const on = firstPlayNote(1);
  const off = firstPlayNote(0);
  firstPlayNote(1); // 复位，别影响后面的用例
  check(Math.abs(on.duration - 0.417) < 0.002,
    '量化开：试听首音 0.417s（CLI 播放器 480 tick）', JSON.stringify(on));
  check(Math.abs(off.duration - 0.354) < 0.002,
    '量化关：试听首音 0.354s（CLI 播放器 408 tick）', JSON.stringify(off));
  check(on.duration !== off.duration, '量化开关确实改变试听时值',
    `${on.duration} vs ${off.duration}`);
  check(on.pitch === off.pitch && on.velocity === off.velocity,
    '量化只改时值，不改音高与力度');
}

// ---- 106. v1.176.0 试听音高同样吃弯音修正，与三端谱面共用一个函数 ----
{
  const bendMidi = readFixture('bendrange_channels.mid');
  const p = mod._malloc(bendMidi.length);
  mod.HEAPU8.set(bendMidi, p);
  mod._midi2jianpu_set_track(-1);
  mod._midi2jianpu_get_notes_json(p, bendMidi.length);
  const len = mod._midi2jianpu_result_len();
  const b = mod._malloc(len + 1);
  mod._midi2jianpu_copy_result(b, len + 1);
  const notes = JSON.parse(mod.UTF8ToString(b));
  mod._free(p);
  mod._free(b);
  check(notes.length === 2, '弯音素材试听数据仍有两个音', JSON.stringify(notes));
  check(notes[0].pitch === 72 && notes[1].pitch === 62,
    '试听音高 72 / 62（与 CLI --player 的谱面音高一致）',
    JSON.stringify(notes.map((n) => n.pitch)));
}

// ---- 107. v1.180.0 CC121 清空 RPN 选择器（孤立 CC6 不再改弯音范围）----
// RP-015：CC121 把 RPN/NRPN 选择器置 127/127，已存参数值不变。旧版只清踏板，
// RPN 还停在 0/0，其后孤立 CC6=12 被当成弯音灵敏度（±2 变 ±12），满弯音的
// C4 从 D（简谱 2）记成高八度的 C（简谱 1'）。CLI 冒烟 [157] 是同一份输入。
{
  const be32 = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
  const vlq = (n) => { const o = [n & 0x7f]; n = Math.floor(n / 128); while (n > 0) { o.unshift((n & 0x7f) | 0x80); n = Math.floor(n / 128); } return o; };
  const rpnMidi = (explicitNull) => {
    const body = [
      ...vlq(0), 0xb0, 101, 0, ...vlq(0), 0xb0, 100, 0,   // 选中 RPN 0
      ...vlq(0), 0xb0, 121, 0,                             // CC121
    ];
    if (explicitNull)
      body.push(...vlq(0), 0xb0, 101, 127, ...vlq(0), 0xb0, 100, 127);
    body.push(
      ...vlq(0), 0xb0, 6, 12,                              // 孤立 CC6
      ...vlq(0), 0xe0, 0x7f, 0x7f,                         // 满弯音
      ...vlq(0), 0x90, 60, 100, ...vlq(480), 0x80, 60, 0,
      ...vlq(0), 0xff, 0x2f, 0x00);
    const head = [0x4d, 0x54, 0x68, 0x64, ...be32(6), 0, 1, 0, 1, 0x01, 0xe0];
    return new Uint8Array([...head, 0x4d, 0x54, 0x72, 0x6b, ...be32(body.length), ...body]);
  };
  const parse107 = (bytes) => {
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod._midi2jianpu_parse(p, bytes.length, 0, 1);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(p);
    return out;
  };
  const byCc121 = parse107(rpnMidi(false));
  const explicitNull = parse107(rpnMidi(true));
  check(!byCc121.includes('弯音范围'),
    'WASM CC121 后孤立 CC6 不再产生弯音范围设定', byCc121.slice(0, 120));
  // 同页前面几组改过量化等全局态，音符的延长线格式可能不同；只钉音高：
  // 第一个音必须是 2（默认 ±2），绝不能是 1'（±12 的高八度 C）。
  check(/\b2[\s\-]/.test(byCc121) && !byCc121.includes("1'"),
    'WASM 满弯音音符记为 2（±2），不再错成 1\'（±12）', byCc121.slice(-80));
  check(byCc121 === explicitNull,
    'WASM CC121 与显式 127/127 退出 RPN 文本谱逐字节相同',
    `cc121=${JSON.stringify(byCc121.slice(-30))} null=${JSON.stringify(explicitNull.slice(-30))}`);
}

// ---- 108. v1.181.0 NRPN 选择器的 CC6 不改弯音范围 ----
// RPN 由 CC101/100 选、NRPN 由 CC99/98 选，二者共用 CC6/38 数据入口。
// 旧版只跟踪 RPN，选过 NRPN 后 CC6=12 被当成 RPN 0 的弯音灵敏度，
// 满弯音的 C4 从 D（简谱 2）记成高八度的 C（简谱 1'）。CLI 冒烟 [158] 同输入。
{
  const be32 = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
  const vlq = (n) => { const o = [n & 0x7f]; n = Math.floor(n / 128); while (n > 0) { o.unshift((n & 0x7f) | 0x80); n = Math.floor(n / 128); } return o; };
  const nrpnMidi = (explicitNull, sel) => {
    const body = [
      ...vlq(0), 0xb0, 101, 0, ...vlq(0), 0xb0, 100, 0,   // 选中 RPN 0
      ...vlq(0), 0xb0, 6, 2,                               // ±2
    ];
    if (explicitNull)
      body.push(...vlq(0), 0xb0, 101, 127, ...vlq(0), 0xb0, 100, 127);
    body.push(
      ...vlq(0), 0xb0, sel, 0,                             // 选 NRPN MSB/LSB
      ...vlq(0), 0xb0, 6, 12,                              // NRPN 的 CC6
      ...vlq(0), 0xe0, 0x7f, 0x7f,                         // 满弯音
      ...vlq(0), 0x90, 60, 100, ...vlq(480), 0x80, 60, 0,
      ...vlq(0), 0xff, 0x2f, 0x00);
    const head = [0x4d, 0x54, 0x68, 0x64, ...be32(6), 0, 1, 0, 1, 0x01, 0xe0];
    return new Uint8Array([...head, 0x4d, 0x54, 0x72, 0x6b, ...be32(body.length), ...body]);
  };
  const parse108 = (bytes) => {
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod._midi2jianpu_parse(p, bytes.length, 0, 1);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(p);
    return out;
  };
  for (const sel of [99, 98]) {
    const buggy = parse108(nrpnMidi(false, sel));
    const ctrl = parse108(nrpnMidi(true, sel));
    check(!buggy.includes('弯音范围'),
      `WASM CC${sel} 选中 NRPN 后 CC6 不产生弯音范围设定`, buggy.slice(0, 120));
    // 前面几组改过量化等全局态，延长线格式可能不同；只钉音高。
    check(/\b2[\s\-]/.test(buggy) && !buggy.includes("1'"),
      `WASM CC${sel} 后满弯音音符记为 2（±2），不再错成 1'（±12）`, buggy.slice(-80));
    check(buggy === ctrl,
      `WASM CC${sel} NRPN 与显式退出 RPN 文本谱逐字节相同`,
      `buggy=${JSON.stringify(buggy.slice(-30))} ctrl=${JSON.stringify(ctrl.slice(-30))}`);
  }
}

// ---- 109. v1.182.0 跨小节非整拍延续段的 HTML 拍数 ----
// 4/4 里 tick1680 起一个 1 拍音，被小节线 1920 切成 0.5+0.5 拍。
// 旧 HTML 把续段 llround 成 1 拍（quarter -），文本/MusicXML 都是 0.5 拍。
{
  const be32 = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
  const vlq = (n) => { const o = [n & 0x7f]; n = Math.floor(n / 128); while (n > 0) { o.unshift((n & 0x7f) | 0x80); n = Math.floor(n / 128); } return o; };
  const body = [
    0x00, 0xff, 0x58, 0x04, 4, 2, 0x18, 8,            // 4/4
    0x8d, 0x10, 0x90, 60, 64,                         // delta 1680 = 3.5 拍，NoteOn
    0x83, 0x60, 0x80, 60, 0,                          // delta 480，NoteOff
    0x00, 0xff, 0x2f, 0x00,
  ];
  const head = [0x4d, 0x54, 0x68, 0x64, ...be32(6), 0, 1, 0, 1, 0x01, 0xe0];
  const midi = new Uint8Array([...head, 0x4d, 0x54, 0x72, 0x6b, ...be32(body.length), ...body]);
  const p = mod._malloc(midi.length);
  mod.HEAPU8.set(midi, p);
  const s = mod._midi2jianpu_html(p, midi.length, 0, 1);
  const html = s ? mod.UTF8ToString(s) : '';
  mod._free(p);
  const bars = html.split("<span class='measure'").slice(1);
  const bar2 = bars[bars.length - 1] || '';
  check(bar2.includes("class='note eighth'") && !bar2.includes("class='note quarter'"),
    'WASM 跨小节 0.5 拍续段是 eighth 列，不是整拍 quarter', bar2.slice(0, 160));
}

// ---- 110. v1.183.0 外部歌词时文本谱与 HTML/XML 选同一旋律轨 ----
// 同一份 lyric_track.mid：没有歌词时 Acc 音多、赢；贴入 LRC 后 Vox 的
// 六个音头与行首对齐、赢。网页「复制简谱」走 midi2jianpu_parse，必须和
// 页面上看到的 HTML、下载的 MusicXML 一样把和弦挂在 Vox 轨。
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'lyric_track.mid')));
  const lrc = readFileSync(path.join(FIXTURES, 'lyric_track.lrc'), 'utf8');
  const w = makeCaller(mod);
  w.setMidi(midi);
  w.setLyrics('');
  const plain = w.call('midi2jianpu_parse', -1, 1) || '';
  w.setLyrics(lrc);
  const text = w.call('midi2jianpu_parse', -1, 1) || '';
  const html = w.call('midi2jianpu_html', -1, 1) || '';
  const xml = w.call('midi2jianpu_musicxml', -1, 1) || '';
  check(plain.includes('[Acc] (24 音符) · 和弦: 3 个'),
    'WASM 无歌词时文本谱和弦标在 Acc 轨', plain.slice(0, 160));
  // v1.196.0：声明数改成「Vox 这条谱行真画出去的」= 3。Vox 只唱 2 小节，第 4 个
  // 和弦落在它收尾之后的伴奏区，网页文本谱与 HTML 按设计不补尾休止，那里不印。
  check(text.includes('[Vox] (6 音符) · 和弦: 3 个'),
    'WASM 外部歌词时文本谱和弦改标在 Vox 轨，声明数与谱面一致', text.slice(0, 200));
  check(!text.includes('[Acc] (24 音符) · 和弦'),
    'WASM 外部歌词时文本谱不再把和弦留在 Acc 轨', text.slice(0, 200));
  const vh = html.indexOf('<h3>Vox');
  const vhend = html.indexOf('<h3>', vh + 1);
  const voxHtml = vh >= 0 && vhend > vh ? html.slice(vh, vhend) : '';
  check((voxHtml.match(/class='chordx'/g) || []).length === 3,
    'WASM HTML 三条和弦全部落在 Vox 轨', voxHtml.slice(0, 80));
  const p2 = xml.indexOf('<part id="P2">');
  const p3 = xml.indexOf('<part id="P3">');
  const voxXml = p2 >= 0 && p3 > p2 ? xml.slice(p2, p3) : '';
  // 人声轨被补到全曲末节，尾节的和弦也写进去 —— 所以比文本谱多一个。
  check((voxXml.match(/<harmony>/g) || []).length === 4,
    'WASM MusicXML 四条 <harmony> 全部落在 Vox 轨（含补出来的尾节）',
    voxXml.slice(0, 80));
  w.setLyrics('');
  const reset = w.call('midi2jianpu_parse', -1, 1) || '';
  check(reset.includes('[Acc] (24 音符) · 和弦: 3 个') && reset === plain,
    'WASM 清空歌词后文本谱回到 Acc 轨且逐字节复原', reset.slice(0, 160));
}

// ---- 111. v1.185.0 同音不同字：网页复制简谱也要保留两次起音 ----
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'same_pitch_lyric.mid')));
  const w = makeCaller(mod);
  w.setMidi(midi);
  w.setLyrics('');
  w.setUseMidiLyrics(true);
  const text = w.call('midi2jianpu_parse', 0, 1) || '';
  const html = w.call('midi2jianpu_html', 0, 1) || '';
  const xml = w.call('midi2jianpu_musicxml', 0, 1) || '';
  check(text.includes('1 1 2 3') && !text.includes('1 - 2 3'),
    'WASM 同音不同字时文本谱保留两次起音', text.slice(0, 200));
  check(html.includes("<span class='lyric'>甲</span>") &&
          html.includes("<span class='lyric'>乙</span>"),
    'WASM HTML 两个字各挂各的音头', html.slice(0, 200));
  check(xml.includes('<text>甲</text>') && xml.includes('<text>乙</text>'),
    'WASM MusicXML 两个字各挂各的音头', xml.slice(0, 200));
}

// ---- 112. v1.185.0 倚音带弯音：文本/HTML 与 XML/试听同音高 ----
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'grace_bend.mid')));
  const w = makeCaller(mod);
  w.setMidi(midi);
  w.setLyrics('');
  const text = w.call('midi2jianpu_parse', 0, 1) || '';
  const html = w.call('midi2jianpu_html', 0, 1) || '';
  const xml = w.call('midi2jianpu_musicxml', 0, 1) || '';
  const notes = JSON.parse(w.call('midi2jianpu_get_notes_json', 0, 1) || '[]');
  check(text.includes('(3)') && !text.includes('(2)'),
    'WASM 文本谱倚音写弯后 E（3）', text.slice(0, 200));
  check(html.includes("<span class='grace'>3</span>"),
    'WASM HTML 倚音列写弯后音高', html.slice(0, 200));
  check(xml.includes('<grace/><pitch><step>E</step>'),
    'WASM MusicXML 倚音仍是弯后 E', xml.slice(0, 200));
  check(notes.length > 0 && notes[0].pitch === 64,
    'WASM 试听数据里的倚音也是 E4', JSON.stringify(notes[0] || null));
}

// ---- 113. v1.186.0 歌词改选旋律轨后和弦检测排除人声 ----
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'lyric_chord.mid')));
  const lrc = readFileSync(path.join(FIXTURES, 'lyric_chord.lrc'), 'utf8');
  const w = makeCaller(mod);
  w.setMidi(midi);
  w.setLyrics(lrc);
  const text = w.call('midi2jianpu_parse', 0, 1) || '';
  const html = w.call('midi2jianpu_html', 0, 1) || '';
  const xml = w.call('midi2jianpu_musicxml', 0, 1) || '';
  check(!text.includes('F#dim') && !html.includes('F#dim') && !xml.includes('F#dim'),
    'WASM 贴 LRC 后三端都不再把 Vox 的 F# 算进和弦',
    text.slice(0, 160) + html.slice(0, 120) + xml.slice(0, 120));
  check(text.includes('[C]') && text.includes('[F]'),
    'WASM 文本谱在 Vox 轨标出 C / F', text.slice(0, 240));
  check(html.includes("chordx'>C") && html.includes("chordx'>F"),
    'WASM HTML 和弦标记同步为 C / F', html.slice(0, 200));
  check(xml.includes('<root-step>F</root-step>'),
    'WASM MusicXML 和弦根音同步为 F', xml.slice(0, 200));
  w.setLyrics('');
  const plain = w.call('midi2jianpu_parse', 0, 1) || '';
  check(plain.includes('F#dim'),
    'WASM 不给歌词的对照组仍保留旧旋律轨下的 F#dim', plain.slice(0, 200));
}

// ---- 114. v1.187.0 歌词体检与谱面吃同一份开关（量化合并音头后落字数要跟着降）----
// 量化网格是 div/24，两个差 6 tick 的音头会并成一格：素材 quant_lyric.mid 的
// Vox 轨未量化 6 个唯一音头、量化后 5 个。lyric_info 过去只落渲染开关、不落
// quantizeTiming，于是默认开着量化时它按 6 个音头报「挂上 6 字」，而同页
// HTML 只印得出 5 个字，连「1 字没有音头可挂」都不说。
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'quant_lyric.mid')));
  const lrc = readFileSync(path.join(FIXTURES, 'quant_lyric.lrc'), 'utf8');
  const infoOf = (text, quantize) => {
    mod._midi2jianpu_set_quantize(quantize ? 1 : 0);
    const p = mod._malloc(midi.length);
    mod.HEAPU8.set(midi, p);
    const n = mod.lengthBytesUTF8(text) + 1;
    const lp = mod._malloc(n);
    mod.stringToUTF8(text, lp, n);
    const s = mod._midi2jianpu_lyric_info(p, midi.length, lp);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(lp);
    mod._free(p);
    return out;
  };
  const spanCount = (html) =>
    [...html.matchAll(/<span class='lyric'>([^<]*)<\/span>/g)]
      .map((m) => m[1]).filter((t) => t !== '').length;
  const w = makeCaller(mod);
  w.setMidi(midi);
  w.setLyrics(lrc);

  mod._midi2jianpu_set_quantize(1);
  const htmlOn = w.call('midi2jianpu_html', -1, 1) || '';
  const infoOn = infoOf(lrc, true);
  check(spanCount(htmlOn) === 5,
    '量化开：246 与 240 并成一格，谱面只印 5 个字', String(spanCount(htmlOn)));
  check(infoOn.includes('挂上 5 字'),
    '量化开：体检与谱面同口径，报「挂上 5 字」', infoOn);
  check(infoOn.includes('1 字没有音头可挂'),
    '量化开：挂不上的那 1 个字必须如实报出来', infoOn);

  mod._midi2jianpu_set_quantize(0);
  const htmlOff = w.call('midi2jianpu_html', -1, 1) || '';
  const infoOff = infoOf(lrc, false);
  check(spanCount(htmlOff) === 6,
    '量化关：6 个音头各承一个字，谱面印 6 个字', String(spanCount(htmlOff)));
  check(infoOff.includes('挂上 6 字') && !infoOff.includes('没有音头可挂'),
    '量化关：体检同样报「挂上 6 字」且不提丢字', infoOff);

  // 移调不改音头表，落字数与量化口径都必须稳住（顺手守住「别把移调漏掉」）。
  mod._midi2jianpu_set_quantize(1);
  mod._midi2jianpu_set_transpose(5);
  const infoTr = infoOf(lrc, true);
  const htmlTr = w.call('midi2jianpu_html', -1, 1) || '';
  check(infoTr.includes('挂上 5 字') && spanCount(htmlTr) === 5,
    '移调 +5 并开量化：体检与谱面仍同为 5 字',
    infoTr + ' / ' + String(spanCount(htmlTr)));
  mod._midi2jianpu_set_transpose(0);
  mod._midi2jianpu_set_quantize(1);
  w.setLyrics('');
}

// ---- 115. v1.189.0 WASM 导出的负数边界与量化开关刷新提示 ----
// 两个把 int 当 size_t 用的老坑：copy_result(maxLen<=0) 让 memcpy 拿到
// (size_t)-1 直接 trap，INT_MIN 还让 maxLen-1 溢出；loadJ(size<0) 让
// 「短文件」判断失效、memcmp("MThd") 越界读。网页本身传的都是合法值，
// 但导出 API 的其它调用方一碰就崩，且 114 组冒烟从未测过这些参数。
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'sample.mid')));
  const p = mod._malloc(midi.length);
  mod.HEAPU8.set(midi, p);
  mod._midi2jianpu_parse(p, midi.length, -1, 1);
  const n = mod._midi2jianpu_result_len();
  for (const maxLen of [0, -1, -2147483648]) {
    const buf = mod._malloc(n + 8);
    for (let i = 0; i < n + 8; i++) mod.HEAPU8[buf + i] = 0x41;
    mod._midi2jianpu_copy_result(buf, maxLen);
    check(mod.HEAPU8[buf] === 0x41 && mod.HEAPU8[buf + 1] === 0x41,
      `copy_result(${maxLen}) 不 trap、不写调用方缓冲区`,
      `首字节=${mod.HEAPU8[buf]}`);
    mod._free(buf);
  }
  const negErr = (fn, size) => {
    const r = fn(p, size, -1, 1);
    return r ? mod.UTF8ToString(r) : '';
  };
  check(negErr(mod._midi2jianpu_parse, -1).includes('错误'),
    'parse(size=-1) 返回友好错误而非 WASM trap');
  check(negErr(mod._midi2jianpu_html, -100).includes('错误'),
    'html(size=-100) 返回友好错误而非 WASM trap');
  const xmlNeg = negErr(mod._midi2jianpu_musicxml, -1);
  check(xmlNeg.includes('error') && !xmlNeg.includes('越界读'),
    'musicxml(size=-1) 返回错误 XML 而非 WASM trap', xmlNeg.slice(0, 80));
  // 负数调用不能污染下一次正常渲染。
  const normal = negErr(mod._midi2jianpu_parse, midi.length);
  check(normal.includes('1=C') && normal.includes('音符'),
    '负 size 早退后下一次正常解析仍然完整', normal.slice(0, 120));
  mod._free(p);
  // 页面侧：量化开关必须和其他开关一样「先推状态 → 刷提示 → 重画」。
  const page189 = readFileSync(path.join(ROOT, 'docs', 'index.html'), 'utf8');
  const qstart = page189.indexOf('quantBox.onchange');
  const qbody = page189.slice(qstart, page189.indexOf('};', qstart));
  check(qbody.includes('updateFileHints()') &&
        qbody.indexOf('_midi2jianpu_set_quantize') < qbody.indexOf('updateFileHints()') &&
        qbody.indexOf('updateFileHints()') < qbody.indexOf('convert()'),
    '取消量化后提示栏随谱面一起刷新（v1.187 修复不再被 UI 路径绕过）',
    qbody.slice(0, 180));
}
// ---- 116. v1.190.0 同轨复调三连音：WASM 三端也逐声部检测 ----
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'poly_triplet.mid')));
  const w = makeCaller(mod);
  w.setMidi(midi);
  w.setLyrics('');
  const text = w.call('midi2jianpu_parse', 0, 1) || '';
  const html = w.call('midi2jianpu_html', 0, 1) || '';
  const xml = w.call('midi2jianpu_musicxml', 0, 1) || '';
  const count = (s, needle) => s.split(needle).length - 1;
  check(count(text, '3(') === 2,
    'WASM 文本谱两组 3(...)', text.slice(0, 200));
  check(count(html, "class='trip'") === 2,
    'WASM HTML 两组三连音标记', String(count(html, "class='trip'")));
  check(count(xml, '<time-modification>') === 6,
    'WASM MusicXML 两组三连音都写 3:2 time-modification',
    String(count(xml, '<time-modification>')));
  check(count(xml, '<type>16th</type><dot/>') === 0,
    'WASM MusicXML 第一组不再写成附点十六分');
}
// ---- 117. v1.191.0 外部歌词覆盖内置歌词：网页体检必须说清谁让位 ----
// CLI 在 src/main.cpp 说明「外部歌词优先，MIDI 内置歌词已让位」，网页此前
// 把 midi_lyric_info 的「自带 5 个歌词音节」与 lyric_info 的「按 LRC 解析」
// 并列显示却不解释哪份词真正上了谱。v1.192 起让位说明只在 midi_lyric_info
// 里说一次，lyric_info 不再重复，避免两条提示各说一遍看着像两个问题。
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'karaoke.mid')));
  const lrc = readFileSync(path.join(FIXTURES, 'enhanced.lrc'), 'utf8');
  const p = mod._malloc(midi.length);
  mod.HEAPU8.set(midi, p);
  const n = mod.lengthBytesUTF8(lrc) + 1;
  const lp = mod._malloc(n);
  mod.stringToUTF8(lrc, lp, n);
  mod._midi2jianpu_set_track(-1);
  mod._midi2jianpu_set_use_midi_lyrics(1);
  const info = mod.UTF8ToString(mod._midi2jianpu_lyric_info(p, midi.length, lp)) || '';
  const builtin = mod.UTF8ToString(
    mod._midi2jianpu_midi_lyric_info(p, midi.length, 1)) || '';
  check(!info.includes('外部歌词优先，MIDI 内置歌词已让位'),
    'lyric_info 不再重复让位说明（由 midi_lyric_info 说一次）', info);
  check(builtin.includes('自带 5 个歌词音节') && builtin.includes('轨 1') &&
        builtin.includes('外部歌词优先，MIDI 内置歌词已让位'),
    '内置歌词提示说清词在哪条轨、以及本次已让位', builtin);

  mod._midi2jianpu_set_use_midi_lyrics(0);
  const infoOff = mod.UTF8ToString(mod._midi2jianpu_lyric_info(p, midi.length, lp)) || '';
  const builtinOff = mod.UTF8ToString(
    mod._midi2jianpu_midi_lyric_info(p, midi.length, 1)) || '';
  check(!infoOff.includes('已让位') && builtinOff.includes('已忽略 MIDI 内置歌词'),
    '关掉内置歌词后不再声称有词让位', infoOff + ' | ' + builtinOff);
  mod._midi2jianpu_set_use_midi_lyrics(1);

  const empty = mod._malloc(1);
  mod.stringToUTF8('', empty, 1);
  const infoEmpty = mod.UTF8ToString(mod._midi2jianpu_lyric_info(p, midi.length, empty)) || '';
  check(infoEmpty === '' && !mod.UTF8ToString(
      mod._midi2jianpu_midi_lyric_info(p, midi.length, 0)).includes('已让位'),
    '没贴歌词时两条提示都不凭空说让位', infoEmpty);
  mod._free(empty); mod._free(lp); mod._free(p);
}
// ---- 118. v1.192.0 选中没有内置歌词的轨 + 外部歌词：不许再建议「选回自动」----
// 旧版在轨 2（Piano，无词）+ 外部 LRC 时说「文件的 5 个音节在轨 1，把轨道
// 选回「自动」才会用上」；但自动模式仍优先外部歌词，照做只会换掉旋律轨，
// 内置歌词还是不会生效。第三个参数让 C++ 知道外部歌词在场，说法随之改口。
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'karaoke.mid')));
  const p = mod._malloc(midi.length);
  mod.HEAPU8.set(midi, p);
  mod._midi2jianpu_set_use_midi_lyrics(1);
  const phrase = '外部歌词优先，MIDI 内置歌词已让位';
  const hint = (track, ext) => {
    mod._midi2jianpu_set_track(track);
    return mod.UTF8ToString(
      mod._midi2jianpu_midi_lyric_info(p, midi.length, ext)) || '';
  };
  const ext2 = hint(2, 1);
  // v1.293.0：轨 2 本身没有内置歌词，这次渲染根本没有词被外部歌词顶掉，
  // 不能再凭全曲别处的 5 个音节说「已让位」；只保留「词在轨 1」的定位。
  check(ext2.includes('轨 2 没有歌词') && ext2.includes('5 个音节在轨 1') &&
        !ext2.includes(phrase) && !ext2.includes('「自动」'),
    '选中无词的轨时既不假建议选回自动，也不谎报已让位', ext2);
  const noExt2 = hint(2, 0);
  check(noExt2.includes('「自动」') && !noExt2.includes('已让位'),
    '没有外部歌词时仍保留可操作建议（旧行为不变）', noExt2);
  const ext1 = hint(1, 1);
  check(ext1.includes('轨 1 自带 5 个歌词音节') && ext1.includes(phrase),
    '选中自带词的轨也说明内置歌词已让位', ext1);
  const auto = hint(-1, 1);
  check(auto.includes('此文件自带 5 个歌词音节（轨 1）') && auto.includes(phrase),
    '自动模式同样说明内置歌词已让位', auto);
  mod._midi2jianpu_set_track(-1);
  mod._free(p);
}
// ---- 119. v1.194.0 同 tick 的极短音不是倚音，网页也不许丢音 ----
// 第 1 小节 tick 0 上是「极短 F4 + 4 拍 G4」。旧判据把 F4 当倚音，三个输出层
// 都是「整组同 tick 音一起跳过」，G4 跟着消失，这一小节只剩 `0 - - -`。
// 网页走的是同一条 C++ 渲染链，这里锁住它在 wasm 里的表现。
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'onset_grace.mid')));
  const p = mod._malloc(midi.length);
  mod.HEAPU8.set(midi, p);
  mod._midi2jianpu_set_track(-1);
  // 前面几组动过移调 / 宫音，这里复位到默认，否则唱名与 CLI 对不上。
  mod._midi2jianpu_set_transpose(0);
  mod._midi2jianpu_set_gong(-1, 99);
  mod._midi2jianpu_set_use_pentatonic(1);
  // 调号必须显式传「自动」（-1, 1）：这两个形参没有默认值，省略就等于
  // 指定 C 小调，唱名会整体错位（第一次写这组时就踩到了）。
  const txt = mod.UTF8ToString(mod._midi2jianpu_parse(p, midi.length, -1, 1)) || '';
  check(!txt.includes('0 - - -'),
    '网页文本谱第 1 小节不再退化成整小节休止（旧版丢音）', txt.slice(-260));
  check(txt.includes('4%%') && txt.includes('5 - - -'),
    '极短音与同 tick 长音都还在网页文本谱里', txt.slice(-260));
  const html = mod.UTF8ToString(mod._midi2jianpu_html(p, midi.length, -1, 1)) || '';
  const firstMeasure = html.split("class='measure'")[1] || '';
  check(!/<div class='measure'><span class='marks'><span class='rest'/.test(html) &&
        firstMeasure.slice(0, 400).includes('>5'),
    '网页 HTML 第 1 小节仍印出 G4（旧版是整小节休止）', firstMeasure.slice(0, 200));
  const xml = mod.UTF8ToString(mod._midi2jianpu_musicxml(p, midi.length, -1, 1)) || '';
  check((xml.match(/<pitch>/g) || []).length === 4,
    '网页导出的 MusicXML 四颗音一颗不少',
    String((xml.match(/<pitch>/g) || []).length));
  mod._free(p);
}
// ---- 120. v1.195.0 网页页眉的弱起拍数不再被四舍五入说错 ----
// 网页与 CLI 共用 pickupLabel()：一位小数会把十六分弱起（0.25 拍）说成
// 「0.2 拍」，0.05 的整数容差更会把 3.96 拍说成「4 拍」——后者正是同一套
// 入口里被拒绝的取值。网页页眉是用户判断「弱起判对没判对」的唯一依据。
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'chords.mid')));
  const p = mod._malloc(midi.length);
  mod.HEAPU8.set(midi, p);
  mod._midi2jianpu_set_track(-1);
  mod._midi2jianpu_set_transpose(0);
  mod._midi2jianpu_set_gong(-1, 99);
  mod._midi2jianpu_set_use_pentatonic(1);
  const render = (beats) => {
    mod._midi2jianpu_set_pickup(beats);
    return mod.UTF8ToString(mod._midi2jianpu_parse(p, midi.length, -1, 1)) || '';
  };
  const t025 = render(0.25);
  check(t025.includes('弱起 0.25 拍') && !t025.includes('弱起 0.2 拍'),
    '网页页眉把十六分弱起写成 0.25 拍（旧版说 0.2 拍）', t025.slice(0, 200));
  mod._midi2jianpu_set_pickup(0.25);
  const h025 = mod.UTF8ToString(mod._midi2jianpu_html(p, midi.length, -1, 1)) || '';
  check(h025.includes('弱起 0.25 拍') && !h025.includes('弱起 0.2 拍'),
    '网页 HTML 页眉与文本谱同一口径', h025.slice(0, 200));
  const t396 = render(3.96);
  check(t396.includes('弱起 3.96 拍') && !t396.includes('弱起 4 拍'),
    '3.96 拍不再被说成整小节的 4 拍', t396.slice(0, 200));
  const t004 = render(0.04);
  check(t004.includes('弱起 0.04 拍') && !t004.includes('弱起 0 拍'),
    '极短弱起不再说成「0 拍」', t004.slice(0, 200));
  const t375 = render(3.75);
  check(t375.includes('弱起 3.75 拍'),
    '附点四分弱起写 3.75 拍（旧版说 3.8 拍）', t375.slice(0, 200));
  mod._midi2jianpu_set_pickup(-1);
  mod._free(p);
}
// ---- 121. v1.196.0 旋律轨整小节休止的地方，和弦不再消失 ----
// 旋律轨前几小节整小节休止、伴奏在那里走和声（前奏 / 间奏最常见）。网页与
// CLI 共用同一套 writer，旧版三端都把和弦挂在音头上：文本谱与 HTML 在一段
// 休止里只留最后一个和弦，MusicXML 则整小节休止的小节一个 <harmony> 都不写。
{
  const midi = new Uint8Array(readFileSync(path.join(FIXTURES, 'lyric_chord.mid')));
  const p = mod._malloc(midi.length);
  mod.HEAPU8.set(midi, p);
  mod._midi2jianpu_set_track(-1);
  mod._midi2jianpu_set_transpose(0);
  mod._midi2jianpu_set_gong(-1, 99);
  mod._midi2jianpu_set_use_pentatonic(1);
  mod._midi2jianpu_set_pickup(-1);
  // 调号必须显式传「自动」（-1, 1）：这两个形参没有默认值。
  const xml = mod.UTF8ToString(mod._midi2jianpu_musicxml(p, midi.length, -1, 1)) || '';
  const html = mod.UTF8ToString(mod._midi2jianpu_html(p, midi.length, -1, 1)) || '';
  const txt = mod.UTF8ToString(mod._midi2jianpu_parse(p, midi.length, -1, 1)) || '';
  check((xml.match(/<harmony>/g) || []).length === 4,
    '网页导出的 MusicXML 四个和弦一个不少（旧版整小节休止的小节写 0 个）',
    String((xml.match(/<harmony>/g) || []).length));
  check(xml.includes('<offset>960</offset>'),
    '小节中段的和弦用 <offset> 落在第 3 拍，不被顶到第一拍',
    xml.slice(xml.indexOf('<offset>'), xml.indexOf('<offset>') + 60));
  check((html.match(/class='chordx'/g) || []).length === 4 &&
        html.includes("chordx'>Gmaj7"),
    '网页 HTML 四个和弦与文本谱、MusicXML 同数（旧版只挂一个）',
    String((html.match(/class='chordx'/g) || []).length));
  check(txt.includes('[Gmaj7]'),
    '网页文本谱也印出落在休止中段的 Gmaj7（旧版被吞）',
    txt.slice(-320));
  // 声明数必须等于谱面真能数到的：不传歌词时旋律轨是音符最多的 Acc（铺满全曲），
  // 声明 3 个、HTML 画出 3 个。
  const claim = (txt.match(/和弦: (\d+) 个/) || [])[1];
  const kinds = new Set([...html.matchAll(/class='chordx'>([^<]*)</g)].map(m => m[1]));
  check(claim === String(kinds.size),
    '网页文本谱「和弦: N 个」的 N 等于 HTML 画出的不同和弦名个数',
    `${claim} vs ${JSON.stringify([...kinds])}`);
  mod._free(p);

  // 带歌词时旋律轨改挂到短得多的 Vox 轨：伴奏在它收尾之后还在换和弦，那片区域
  // 文本谱与 HTML 按设计不补尾休止，MusicXML 却必须把 part 补到全曲末节。声明
  // 数只能报「画得到的」——旧版报 4，读者数得到 3。
  {
    const ltMidi = new Uint8Array(readFileSync(path.join(FIXTURES, 'lyric_track.mid')));
    const ltLrc = readFileSync(path.join(FIXTURES, 'lyric_track.lrc'), 'utf8');
    const lp2 = mod._malloc(mod.lengthBytesUTF8(ltLrc) + 1);
    mod.stringToUTF8(ltLrc, lp2, mod.lengthBytesUTF8(ltLrc) + 1);
    mod._midi2jianpu_set_lyrics(lp2);
    const q = mod._malloc(ltMidi.length);
    mod.HEAPU8.set(ltMidi, q);
    const ltTxt = mod.UTF8ToString(mod._midi2jianpu_parse(q, ltMidi.length, -1, 1)) || '';
    const ltXml = mod.UTF8ToString(mod._midi2jianpu_musicxml(q, ltMidi.length, -1, 1)) || '';
    const ltHtml = mod.UTF8ToString(mod._midi2jianpu_html(q, ltMidi.length, -1, 1)) || '';
    mod._free(q);
    mod._free(lp2);
    mod._midi2jianpu_set_lyrics(0);
    const ltClaim = (ltTxt.match(/和弦: (\d+) 个/) || [])[1];
    const ltKinds = new Set([...ltHtml.matchAll(/class='chordx'>([^<]*)</g)].map(m => m[1]));
    check(ltClaim === String(ltKinds.size) && ltClaim === '3',
      'Vox 只唱 2 小节：网页声明 3 个 = HTML 画出的 3 个（旧版声明 4 个）',
      `${ltClaim} vs ${JSON.stringify([...ltKinds])}`);
    check((ltXml.match(/<harmony>/g) || []).length === 4,
      '网页 MusicXML 的 Vox 补到全曲末节，尾节和弦也写（4 个）',
      String((ltXml.match(/<harmony>/g) || []).length));
  }
}
// ---- 122. v1.198.0 网页声部提示不再漏掉被 SysEx 改回普通乐器的通道 10 ----
// 缺陷：partPrograms() 把所有通道 9 音符从统计里剔掉（注释写「鼓轨已在解析阶段
// 丢弃」），可 GS/XG 把通道 10 改回普通乐器后那些音是旋律音、照常上谱：网页的
// 声部提示只剩 Melody，谱面却打出两条。派生的视图不该重拍上游的判断。
{
  const ch9Path = path.join(FIXTURES, 'sysex_ch9_normal.mid');
  if (existsSync(ch9Path)) {
    const cb = new Uint8Array(readFileSync(ch9Path));
    const cq = mod._malloc(cb.length);
    mod.HEAPU8.set(cb, cq);
    mod._midi2jianpu_set_track(-1);
    const cInfo = mod.UTF8ToString(mod._midi2jianpu_part_info(cq, cb.length));
    const cTxt = mod.UTF8ToString(mod._midi2jianpu_parse(cq, cb.length, -1, 1)) || '';
    mod._free(cq);
    check(cInfo.includes('Ch9 Piano') && cInfo.includes('Melody'),
      '网页声部提示把两条声部都列出来（旧版只有 Melody）', cInfo);
    check(cTxt.includes('[Ch9 Piano] (8 音符)'),
      '谱面照常画出这条轨（前提成立）', cTxt.slice(0, 160));

    // 单轨模式：旧版连「声部：」都不印。
    mod._midi2jianpu_set_track(1);
    const cq2 = mod._malloc(cb.length);
    mod.HEAPU8.set(cb, cq2);
    const cInfo1 = mod.UTF8ToString(mod._midi2jianpu_part_info(cq2, cb.length));
    mod._free(cq2);
    mod._midi2jianpu_set_track(-1);
    check(cInfo1 === '声部：Ch9 Piano',
      '单轨模式也报得出声部名', cInfo1);
  } else {
    check(false, '素材 sysex_ch9_normal.mid 存在');
  }
}
// ---- 123. v1.199.0 网页传入的调性音级越界：不崩页，也不读出假调名 ----
// 缺陷：三个导出只判 `keyPitch >= 0` 就把它当音级塞进 KeyEstimate，而
// keyFifths()/keyName() 拿它当裸下标查 12 项常量表。实测 keyPitch=12（大调）
// 让整页 `Aborted()`；=100 不崩但把相邻内存里的音色名印成调名（页眉「1=弦乐
// 合奏」）；MusicXML 更写出 <fifths>-1870628864</fifths>。音级是模 12 的量，
// 修法为归一化，网页侧与 notation 侧各收口一次。
{
  const kBytes = new Uint8Array(readFileSync(path.join(FIXTURES, 'sample.mid')));
  const kc = makeCaller(mod);
  kc.setMidi(kBytes);
  const callKey = (fn, keyPitch, isMajor) => {
    try {
      return { text: kc.call(fn, keyPitch, isMajor) || '', err: null };
    } catch (e) {
      return { text: '', err: e.message };
    }
  };

  // 旧版这里直接抛 Aborted，脚本会当场死掉；所以先单点验「不抛」。
  const kHtml12 = callKey('midi2jianpu_html', 12, 1);
  check(kHtml12.err === null,
    'keyPitch=12（大调）不再让网页整页 Aborted', kHtml12.err);
  const kHtml0 = callKey('midi2jianpu_html', 0, 1);
  check(kHtml12.text === kHtml0.text,
    'keyPitch=12 与 0 渲染出逐字相同的谱面（音级模 12）',
    `${kHtml12.text.length} vs ${kHtml0.text.length} 字节`);

  // 旧版：keyPitch=100 -> 4，但 100 当裸下标读穿了常量表，印出别的字符串。
  const kHtml100 = callKey('midi2jianpu_html', 100, 1);
  check(kHtml100.err === null && /1=E\b/.test(kHtml100.text),
    'keyPitch=100 归一成 4（E），不再吐出音色名当调名',
    kHtml100.text.slice(0, 120));
  check(!kHtml100.text.includes('弦乐合奏'),
    'keyPitch=100 的页眉里没有读穿内存带来的音色名');

  const kParse13 = callKey('midi2jianpu_parse', 13, 1);
  const kParse1 = callKey('midi2jianpu_parse', 1, 1);
  check(kParse13.err === null && kParse13.text === kParse1.text,
    '文本谱 keyPitch=13 与 1 逐字相同');

  const kXml1000 = callKey('midi2jianpu_musicxml', 1000, 1);
  const fifthsOf = (t) => {
    const m = t.match(/<fifths>(-?\d+)<\/fifths>/);
    return m ? Number(m[1]) : NaN;
  };
  check(kXml1000.err === null && Math.abs(fifthsOf(kXml1000.text)) <= 7,
    'MusicXML keyPitch=1000 的 <fifths> 落在 -7..7（旧版 -1870628864）',
    String(fifthsOf(kXml1000.text)));

  // 全矩阵汇总：三个入口 × 12 个越界值 × 大小调，一个都不许抛。
  const badPitches = [-13, -2, -1, 12, 13, 24, 100, 1000, 2147483647];
  let thrown = 0, hugeFifths = 0;
  for (const fn of ['midi2jianpu_parse', 'midi2jianpu_html',
                    'midi2jianpu_musicxml']) {
    for (const p of badPitches) {
      for (const maj of [1, 0]) {
        const r = callKey(fn, p, maj);
        if (r.err !== null) thrown++;
        if (fn === 'midi2jianpu_musicxml' && Math.abs(fifthsOf(r.text)) > 7)
          hugeFifths++;
      }
    }
  }
  check(thrown === 0,
    `54 次越界调性调用全部返回（0 次异常，实际 ${thrown}）`,
    String(thrown));
  check(hugeFifths === 0,
    `越界调性的 XML 调号全部在 -7..7（越界 ${hugeFifths} 处）`,
    String(hugeFifths));
}

// ---- 124. v1.200.0 set_soft_pedal_scale 的 NaN 不再静默关闭软踏板 ----
// CLI 的 --soft-pedal-scale 走 parseFiniteDouble 明确拒绝非有限值，网页的
// parseFloat 也有 isNaN 兜底，唯独这条 WASM 导出旧版只做 `<0` / `>1` 两次
// 比较：NaN 两者皆假，原样进 g_softPedalScale，下游 `>0` 判据随之失效，
// 同一份软踏板谱子凭空多出一条断音记号（等于把软踏板悄悄关掉）。
{
  const spBytes = new Uint8Array(readFileSync(path.join(FIXTURES, 'soft_pedal.mid')));
  const sp = makeCaller(mod);
  sp.setMidi(spBytes);
  const setScale = (v) => mod._midi2jianpu_set_soft_pedal_scale(v);
  const render = () => sp.call('midi2jianpu_parse', -1, 1) || '';

  setScale(0.7);
  const base = render();
  check(base.includes('断音/重音 1'),
    '默认 0.7 下软踏板压暗一个音，只留一条断音（前提成立）', base.slice(0, 120));
  setScale(0);
  const off = render();
  check(off.includes('断音/重音 2') && off !== base,
    '系数 0 关闭软踏板，多出一条断音（前提成立）', off.slice(0, 120));

  // 旧版 NaN 会变成 off：跟在 0 后面看不出来，所以必须从 0.7 切过去再比。
  setScale(NaN);
  check(render() === off,
    'NaN 跟在 0 后面保留上一次有效值（0）');
  setScale(0.7);
  setScale(NaN);
  const afterNan = render();
  check(afterNan === base,
    'NaN 跟在 0.7 后面不再静默关闭软踏板（旧版变成 off）', afterNan.slice(0, 120));
  check(afterNan !== off,
    'NaN 之后的输出仍与关闭态不同');

  // 有限越界值与 ±Inf 的钳位语义是本轮刻意保留的，顺手钉住零回归。
  setScale(Infinity);
  const infOut = render();
  setScale(1);
  const oneOut = render();
  check(infOut === oneOut, '+Inf 仍钳成 1（钳位语义未动）');
  setScale(-Infinity);
  check(render() === off, '-Inf 仍钳成 0');
  setScale(2);
  check(render() === oneOut, '有限越界 2 仍钳成 1');
  setScale(0.7);
  check(render() === base, '复位回 0.7 后输出与基线逐字相同');
}

// v1.201.0：网页文本谱与 HTML 的音符声明都由绘制方回报，同音合并后两端一致。
for (const [name, want] of [['retrigger', 7], ['sample', 31]]) {
  const bytes = readFixture(name + '.mid');
  if (!bytes) continue;
  const caller = makeCaller(mod);
  caller.setMidi(bytes);
  const txt = caller.call('midi2jianpu_parse', -1, 1) || '';
  const html = caller.call('midi2jianpu_html', -1, 1) || '';
  const tSum = [...txt.matchAll(/^\[[^\]]+\] \((\d+) 音符\)/gm)]
    .reduce((a, m) => a + Number(m[1]), 0);
  const hSum = [...html.matchAll(/<small>\((\d+) 音符\)<\/small>/g)]
    .reduce((a, m) => a + Number(m[1]), 0);
  check(tSum === want,
    `${name}：网页文本谱按绘制音头报 ${want}（旧版按原始事件虚报）`, [tSum, want]);
  check(hSum === want, `${name}：网页 HTML 报 ${want}`, [hSum, want]);
  check(tSum === hSum, `${name}：两端声明数一致`, [tSum, hSum]);
}

// v1.202.0：size 是 JS 侧传进来的 int，v1.189 只拦了负数。传 INT_MAX 时
// loadMidiFromMemory 按 2GB 长度一路读，24 个读文件导出全部 trap，整个实例报废。
{
  const bytes = readFixture('sample.mid');
  const badSize = 0x7fffffff;
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const lp = mod._malloc(32);
  mod.HEAPU8.set(Buffer.from('[00:01.00]\u8bcd'), lp);
  mod.HEAPU8[lp + 13] = 0;
  const readExports = [
    'parse', 'html', 'musicxml', 'track_info', 'track_list', 'file_header_info',
    'part_info', 'get_notes_json', 'controller_info', 'bend_range_info',
    'running_status_info', 'port_info', 'sysex_info', 'bank_info',
    'lyric_dropped', 'lyric_info', 'midi_lyric_count', 'midi_lyric_info',
    'pentatonic_info', 'key_change_count', 'tempo_change_count',
    'tempo_ramp_count', 'expression_count', 'decode_lyric_file',
  ];
  const trapped = [];
  const invoke = (name) => {
    const fn = mod['_midi2jianpu_' + name];
    if (name === 'parse' || name === 'html' || name === 'musicxml')
      return fn(ptr, badSize, -1, 1);
    if (name === 'lyric_dropped') return fn(ptr, badSize, lp);
    if (name === 'lyric_info' || name === 'midi_lyric_info')
      return fn(ptr, badSize, lp, 0);
    return fn(ptr, badSize);
  };
  for (const name of readExports) {
    try { invoke(name); } catch (e) { trapped.push(name); }
  }
  check(trapped.length === 0,
    `${readExports.length} 个读文件导出在 size=INT_MAX 下都不 trap`, trapped.join(','));
  const txt = mod.UTF8ToString(invoke('parse'));
  check(txt === '\u9519\u8bef: \u65e0\u6cd5\u89e3\u6790MIDI\u6587\u4ef6',
    '越界长度的文本谱返回明确的解析失败提示，不吐半份谱', txt);
  const json = mod.UTF8ToString(invoke('get_notes_json'));
  check(json === '[]', '越界长度的试听音符返回空数组', json);
  const lrc = mod.UTF8ToString(invoke('decode_lyric_file'));
  check(lrc === '', '越界长度的歌词解码返回空串', lrc);
  mod._free(ptr);
  mod._free(lp);
}

// ---- v1.203.0 时间轴截断分三档：网页端也不再诬告合法长曲 ----
// 512 个 4/4 基准小节在 180BPM 下只有约 11 分钟，12 分钟的快歌会被截断；
// 旧版文件面板与谱面页眉一律写「疑似损坏的 delta-time」。
{
  const vlq203 = (n) => {
    const o = [n & 0x7f];
    n >>= 7;
    while (n) { o.unshift((n & 0x7f) | 0x80); n >>= 7; }
    return o;
  };
  const trk203 = (bytes) => {
    const body = Uint8Array.from(bytes);
    const out = new Uint8Array(8 + body.length);
    out.set([0x4d, 0x54, 0x72, 0x6b], 0);
    out[4] = (body.length >>> 24) & 0xff;
    out[5] = (body.length >>> 16) & 0xff;
    out[6] = (body.length >>> 8) & 0xff;
    out[7] = body.length & 0xff;
    out.set(body, 8);
    return out;
  };
  const smf203 = (body) => {
    const t = trk203(body);
    const out = new Uint8Array(14 + t.length);
    out.set([0x4d, 0x54, 0x68, 0x64, 0, 0, 0, 6, 0, 0, 0, 1, 0x01, 0xe0], 0);
    out.set(t, 14);
    return out;
  };
  // 600 个基准小节、2400 个四分音：跨度刚好 600 小节，超出 512 上限。
  const body203 = [0x00, 0xff, 0x03, 0x04, 0x4c, 0x6f, 0x6e, 0x67,
                   0x00, 0xc0, 0x00];
  for (let i = 0; i < 2400; i++) {
    body203.push(0x00, 0x90, 0x3c, 0x64);
    body203.push(...vlq203(480), 0x80, 0x3c, 0x00);
  }
  body203.push(0x00, 0xff, 0x2f, 0x00);
  const long203 = smf203(body203);

  mod._midi2jianpu_set_track(-1);
  const ptr203 = mod._malloc(long203.length);
  mod.HEAPU8.set(long203, ptr203);
  const fh203 = mod.UTF8ToString(
    mod._midi2jianpu_file_header_info(ptr203, long203.length));
  check(fh203.includes('曲长超出谱面上限 512 小节') &&
        fh203.includes('源文件约 600 小节'),
    'WASM 文件面板报长曲与实测跨度', fh203);
  check(!fh203.includes('疑似损坏'),
    'WASM 不再把合法长曲判成坏 delta', fh203);
  mod._free(ptr203);

  const c203 = makeCaller(mod);
  c203.setMidi(long203);
  const html203 = c203.call('midi2jianpu_html', -1, 1) || '';
  check(html203.includes('曲长超出谱面上限 512 小节') &&
        html203.includes('源文件约 600 小节'),
    'WASM 谱面页眉同口径报长曲', html203.slice(0, 300));
  check(!html203.includes('疑似损坏'),
    'WASM 谱面页眉不再诬告', html203.slice(0, 300));
}

// v1.205.0：跨度整除成小节时，512.001 会印成「超出上限 512 小节：源文件约
// 512 小节」。一个数字说超了、另一个说正好等于上限，读的人只能猜。网页的
// 文件面板与谱面页眉都走 truncationLabel，这条口径要一起验。
{
  const vlq205 = (n) => {
    const o = [n & 0x7f];
    n >>= 7;
    while (n) { o.unshift((n & 0x7f) | 0x80); n >>= 7; }
    return o;
  };
  const smf205 = (body) => {
    const b = Uint8Array.from(body);
    const out = new Uint8Array(22 + b.length);
    out.set([0x4d, 0x54, 0x68, 0x64, 0, 0, 0, 6, 0, 0, 0, 1, 0x01, 0xe0,
             0x4d, 0x54, 0x72, 0x6b], 0);
    out[18] = (b.length >>> 24) & 0xff;
    out[19] = (b.length >>> 16) & 0xff;
    out[20] = (b.length >>> 8) & 0xff;
    out[21] = b.length & 0xff;
    out.set(b, 22);
    return out;
  };
  // n 个十六分音符从 tick 0 起首尾相接；tail 只加在末音的时值上。
  // 音高逐音轮转：恒定音高的连续同音会按简谱规范合并成 `1 - - -`
  // （CLI 与网页一致，见 notation.cpp / html_writer.cpp 的同音合并），
  // 那样数出来的是「合并后的音头」，不是「不丢音」。
  const sixteenths205 = (n, tail) => {
    const body = [0x00, 0xff, 0x03, 0x04, 0x42, 0x6f, 0x75, 0x6e,
                  0x00, 0xc0, 0x00];
    for (let i = 0; i < n; i++) {
      const p = 60 + (i % 12);
      body.push(0x00, 0x90, p, 0x64);
      body.push(...vlq205(120 + (i === n - 1 ? tail : 0)), 0x80, p, 0x00);
    }
    body.push(0x00, 0xff, 0x2f, 0x00);
    return smf205(body);
  };
  const header205 = (midi) => {
    const p = mod._malloc(midi.length);
    mod.HEAPU8.set(midi, p);
    const s = mod.UTF8ToString(mod._midi2jianpu_file_header_info(p, midi.length));
    mod._free(p);
    return s;
  };

  // A) 正好铺满 512 小节：一个音不丢，也不该有任何截断提示。
  const exact205 = sixteenths205(8192, 0);
  const exactHdr205 = header205(exact205);
  check(!exactHdr205.includes('文件结构提示'),
    'WASM 文件面板：正好卡在 512 小节不报截断', exactHdr205);
  const c205a = makeCaller(mod);
  c205a.setMidi(exact205);
  const html205a = c205a.call('midi2jianpu_html', -1, 1) || '';
  check(!html205a.includes('文件结构提示'),
    'WASM 谱面页眉：正好 512 小节不报截断', html205a.slice(0, 300));
  check((html205a.match(/class='note /g) || []).length === 8192,
    'WASM：512 小节内的 8192 个音一个不少',
    String((html205a.match(/class='note /g) || []).length));

  // B) 末音多 1 tick：报 512.1，且不再出现「源文件约 512 小节」。
  const over205 = sixteenths205(8192, 1);
  const overHdr205 = header205(over205);
  check(overHdr205.includes('源文件约 512.1 小节'),
    'WASM 文件面板：越界 1 tick 报到 0.1 小节', overHdr205);
  check(!overHdr205.includes('源文件约 512 小节'),
    'WASM 文件面板：不报与上限等同的 512 小节', overHdr205);

  const c205 = makeCaller(mod);
  c205.setMidi(over205);
  const html205 = c205.call('midi2jianpu_html', -1, 1) || '';
  check(html205.includes('源文件约 512.1 小节'),
    'WASM 谱面页眉：与文件面板同口径', html205.slice(0, 300));
}

// v1.206.0：大谱表两行谱不能共用同一个 <voice>。CLI 修了 writer，
// 网页走同一份 wasm，必须一起核，否则「网页下载 MusicXML」还是旧的坏谱。
{
  const voiceStaffClash = (xml) => {
    const bad = [];
    for (const part of xml.match(/<part id="[^"]+">[\s\S]*?<\/part>/g) || []) {
      for (const meas of part.match(/<measure[^>]*>[\s\S]*?<\/measure>/g) || []) {
        const seen = new Map();
        for (const body of meas.match(/<note>[\s\S]*?<\/note>/g) || []) {
          const v = (body.match(/<voice>(\d+)<\/voice>/) || [])[1] || '1';
          const s = (body.match(/<staff>(\d+)<\/staff>/) || [])[1] || '1';
          if (seen.has(v) && seen.get(v) !== s) bad.push(`voice ${v} staff ${seen.get(v)}/${s}`);
          seen.set(v, s);
        }
      }
    }
    return bad;
  };
  for (const name of ['grand_staff.mid', 'staff_switch.mid']) {
    const midi = readFileSync(path.join(FIXTURES, name));
    const c206 = makeCaller(mod);
    c206.setMidi(midi);
    const x206 = c206.call('midi2jianpu_musicxml', -1, 1) || '';
    check(x206.includes('<staves>2</staves>') && x206.includes('<backup>'),
      `WASM ${name} 仍是双谱表`, x206.slice(0, 200));
    const clash = voiceStaffClash(x206);
    check(clash.length === 0,
      `WASM ${name} 同一 voice 不跨两行谱`, clash.slice(0, 3).join(', '));
    check(x206.includes('<voice>2</voice>'),
      `WASM ${name} 下行谱已换成独立声部号`, x206.slice(0, 300));
  }
}

// v1.207.0：带 voice+staff 的 <direction>，声部号必须在本小节那行谱上有音符。
// 网页走同一份 wasm，必须一起核，否则「网页下载 MusicXML」落在空时间线。
{
  const dirVoicePairErrors = (xml) => {
    const bad = [];
    for (const part of xml.match(/<part id="[^"]+">[\s\S]*?<\/part>/g) || []) {
      for (const meas of part.match(/<measure[^>]*>[\s\S]*?<\/measure>/g) || []) {
        const notes = new Set();
        for (const body of meas.match(/<note>[\s\S]*?<\/note>/g) || []) {
          if (/<rest/.test(body)) continue;
          const v = (body.match(/<voice>(\d+)<\/voice>/) || [])[1] || '1';
          const s = (body.match(/<staff>(\d+)<\/staff>/) || [])[1] || '1';
          notes.add(v + '/' + s);
        }
        for (const d of meas.match(/<direction[\s\S]*?<\/direction>/g) || []) {
          const vm = d.match(/<voice>(\d+)<\/voice>/);
          const sm = d.match(/<staff>(\d+)<\/staff>/);
          if (vm && sm && !notes.has(vm[1] + '/' + sm[1]))
            bad.push(`voice ${vm[1]} staff ${sm[1]}`);
        }
      }
    }
    return bad;
  };
  for (const name of ['grand_staff.mid', 'staff_switch.mid']) {
    const midi = readFileSync(path.join(FIXTURES, name));
    const c207 = makeCaller(mod);
    c207.setMidi(midi);
    const x207 = c207.call('midi2jianpu_musicxml', -1, 1) || '';
    check(x207.includes('<staves>2</staves>'),
      `WASM ${name} 仍是双谱表`, x207.slice(0, 200));
    const bad = dirVoicePairErrors(x207);
    check(bad.length === 0,
      `WASM ${name} 方向记号的声部号有对应音符`, bad.slice(0, 3).join(', '));
  }
}

// ---- 130. PPQ 不被 24 整除：网页侧同样不许把单旋律推成复调 ----
// division=1024 / 1000 都不被 24 整除，旧实现按截断的 div/24 网格吸附音头，
// 相位误差逐拍累积，八个四分音符被拆成两个声部、时值碎成记不出来的数。
{
  // VLQ 必须「高位组带 0x80、低位组收尾」：先取低 7 位当尾巴，再把剩余高位
  // 依次 unshift 上去。写成「先把低字节或上 0x80」的版本在 n>=128 时会算错
  // （1024 被写成 0x80 0x08，解出来是 8），这条趟过坑。
  const vlqP = (n) => {
    const o = [n & 0x7f];
    n = Math.floor(n / 128);
    while (n > 0) {
      o.unshift((n & 0x7f) | 0x80);
      n = Math.floor(n / 128);
    }
    return o;
  };
  const be32P = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
  const smfPpq = (div) => {
    const scale = [60, 62, 64, 65, 67, 69, 71, 72];
    const evs = [];
    scale.forEach((p, i) => {
      evs.push([i * div, 2, [0x90, p, 90]]);
      evs.push([(i + 1) * div, 1, [0x80, p, 0]]);
    });
    evs.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    let last = 0;
    const body = [...vlqP(0), 0xff, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08,
                  ...vlqP(0), 0xff, 0x51, 0x03, 0x07, 0xa1, 0x20,
                  ...vlqP(0), 0xc0, 0x00];
    for (const [tick, , raw] of evs) {
      body.push(...vlqP(tick - last), ...raw);
      last = tick;
    }
    body.push(...vlqP(0), 0xff, 0x2f, 0x00);
    const head = [0x4d, 0x54, 0x68, 0x64, ...be32P(6), 0, 1, 0, 1,
                  (div >> 8) & 255, div & 255];
    return new Uint8Array([...head, 0x4d, 0x54, 0x72, 0x6b,
                           ...be32P(body.length), ...body]);
  };
  for (const div of [1024, 1000]) {
    const cp = makeCaller(mod);
    cp.setMidi(smfPpq(div));
    const xp = cp.call('midi2jianpu_musicxml', -1, 1) || '';
    const quarters = (xp.match(/<type>quarter<\/type>/g) || []).length;
    check(quarters === 8,
      `WASM div=${div} 的 MusicXML 写出 8 个四分音符，实际 ${quarters}`,
      xp.slice(0, 200));
    check(!xp.includes('<rest/>'),
      `WASM div=${div} 的 MusicXML 不补出虚假休止符`, xp.slice(0, 200));
    check(!xp.includes('<backup>'),
      `WASM div=${div} 的单旋律不被拆成两个声部`, xp.slice(0, 200));
  }
}

// ---- 131. 末音的断奏不许用凭空的「下一音头」顶替 ----
// 网页侧走同一份 ExpressionMap。旧实现给末音补的分母是 max(原始时值, 一拍)，
// 连奏的等间隔八分音符流末音 ratio 恒 0.5（十六分 0.25），会在最后一颗音上
// 多印一个 `·` / `▼`。这里直接用 8 个等间隔音头复现，并留一个「第 3 个音真短」
// 的对照，确认判据本身没被削弱。
{
  const vlqL = (n) => {
    const o = [n & 0x7f];
    n = Math.floor(n / 128);
    while (n > 0) {
      o.unshift((n & 0x7f) | 0x80);
      n = Math.floor(n / 128);
    }
    return o;
  };
  const be32L = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
  const smfRun = (step, raws) => {
    const pitches = [60, 62, 64, 65, 67, 69, 71, 72];
    const evs = [];
    pitches.forEach((p, i) => {
      evs.push([i * step, 2, [0x90, p, 90]]);
      evs.push([i * step + raws[i], 1, [0x80, p, 0]]);
    });
    evs.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    let last = 0;
    const body = [...vlqL(0), 0xff, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08,
                  ...vlqL(0), 0xff, 0x51, 0x03, 0x07, 0xa1, 0x20,
                  ...vlqL(0), 0xc0, 0x00];
    for (const [tick, , raw] of evs) {
      body.push(...vlqL(tick - last), ...raw);
      last = tick;
    }
    body.push(...vlqL(0), 0xff, 0x2f, 0x00);
    const head = [0x4d, 0x54, 0x68, 0x64, ...be32L(6), 0, 1, 0, 1, 0x01, 0xe0];
    return new Uint8Array([...head, 0x4d, 0x54, 0x72, 0x6b,
                           ...be32L(body.length), ...body]);
  };

  for (const [tag, step] of [['eighth', 240], ['sixteenth', 120]]) {
    const cl = makeCaller(mod);
    cl.setMidi(smfRun(step, Array(8).fill(step)));
    const tl = cl.call('midi2jianpu_parse', -1, 1) || '';
    check(!tl.includes('断音/重音'),
      `WASM 连奏${tag}流的末音不再凭空多一个断奏`, tl.slice(0, 160));
    // 只看谱面正文：页眉的「声部：轨 0·钢琴」自带一个间隔点，不是断奏记号
    const body = tl.split('-----').pop();
    check(!body.includes('·') && !body.includes('▼'),
      `WASM 连奏${tag}流的谱面里没有 · / ▼`, body.slice(0, 200));
    const xl = cl.call('midi2jianpu_musicxml', -1, 1) || '';
    check(!xl.includes('<staccato'),
      `WASM 连奏${tag}流的 MusicXML 不写断奏记号`, xl.slice(0, 200));
  }

  const cs = makeCaller(mod);
  cs.setMidi(smfRun(240, [240, 240, 60, 240, 240, 240, 240, 240]));
  const ts = cs.call('midi2jianpu_parse', -1, 1) || '';
  check(ts.includes('断音/重音 1'), 'WASM 只有那个真短的音响了断奏倍', ts.slice(0, 240));
  check((ts.match(/▼/g) || []).length === 1, 'WASM 谱面里正好一个 ▼', ts.slice(-160));
  const xs = cs.call('midi2jianpu_musicxml', -1, 1) || '';
  check((xs.match(/<staccatissimo\/>/g) || []).length === 1,
    'WASM MusicXML 里正好一个 <staccatissimo/>',
    String((xs.match(/<staccatissimo\/>/g) || []).length));
}

// ---- 132. direction 不许声明一条本小节不存在的时间线 ----
// 网页的「弱起」下拉与 CLI 的 --pickup 同源。`--pickup 2` 把 xml_structure.mid
// 的第 1 小节截成弱起后，左手的 mp 落在只有右手音符的小节里；旧写法仍写
// <voice>2</voice><staff>2</staff>，记号挂在一条不存在的时间线上。
{
  const midi = readFileSync(path.join(FIXTURES, 'xml_structure.mid'));
  const cp = makeCaller(mod);
  cp.setMidi(midi);
  if (mod._midi2jianpu_set_pickup) mod._midi2jianpu_set_pickup(2);
  const xp = cp.call('midi2jianpu_musicxml', -1, 1) || '';
  const m0 = xp.split('</measure>')[0];
  check(m0.includes('<staves>2</staves>'), 'WASM 弱起样本仍是大谱表', m0.slice(0, 160));
  check(!m0.includes('<voice>2</voice>'),
    'WASM 弱起小节里没有第二声部的音，direction 不写 <voice>2</voice>', m0.slice(-160));
  check(!m0.includes('<staff>2</staff>'),
    'WASM 同一条 direction 也不写 <staff>2</staff>', m0.slice(-160));
  check(xp.includes('<voice>2</voice>'),
    'WASM 第二声部真正进入的小节仍写 <voice>2</voice>', xp.slice(-160));
  check((m0.match(/<dynamics>/g) || []).length === 2,
    'WASM 两条力度记号都还在（只是不再声明声部归属）',
    String((m0.match(/<dynamics>/g) || []).length));
  if (mod._midi2jianpu_set_pickup) mod._midi2jianpu_set_pickup(-1);
}

// ---- 133. 弯音修正越出 MIDI 音域必须按八度折回 ----
// 网页与 CLI 共用 notation.cpp 的 foldBendPitch()。RPN 弯音范围规范上限是
// 48 半音：C8(108)+48=156 会让 MusicXML 写出 <octave>12</octave>（XSD 判整份
// 文件非法），试听 JSON 也会去合成一颗谱面上并不存在的音。
{
  const midi = readFileSync(path.join(FIXTURES, 'bend_octave.mid'));
  const cp = makeCaller(mod);
  cp.setMidi(midi);
  const xp = cp.call('midi2jianpu_musicxml', -1, 1) || '';
  const octs = [...xp.matchAll(/<octave>(-?\d+)<\/octave>/g)].map(m => Number(m[1]));
  check(octs.length > 0 && Math.max(...octs) <= 9 && Math.min(...octs) >= 0,
    'WASM <octave> 全落在 XSD 允许的 0~9', JSON.stringify([...new Set(octs)]));
  check(xp.includes('<octave>9</octave>'),
    'WASM C8+48 折回后写成 <octave>9</octave>', xp.slice(0, 200));
  check(!xp.includes('<octave>12</octave>'),
    'WASM 不再写出 <octave>12</octave>', xp.slice(0, 200));
  const tp = cp.call('midi2jianpu_parse', -1, 1) || '';
  check(tp.includes('弯音修正后有 2 个音越出 MIDI 音域'),
    'WASM 页眉如实报告折回', tp.slice(0, 240));
  check(!tp.includes("''''''"), 'WASM 文本谱不再写出 6 个以上八度点', tp.slice(-160));
  // 试听 JSON 的音高同样不许越界（否则声音比谱面高好几个八度）。
  const nj = cp.call('midi2jianpu_get_notes_json', -1, 1) || '';
  const pitches = [...nj.matchAll(/"pitch":(\d+)/g)].map(m => Number(m[1]));
  check(pitches.length > 0 && Math.max(...pitches) <= 127,
    'WASM 试听音高不超过 MIDI 上界 127',
    JSON.stringify(pitches.slice(0, 8)));
}

// ---- 134. 跨 3 字节 VLQ 边界的 delta：网页按真实 tick 记谱 ----
// 旧版 5 处手写 vlq() 把续位标打在低字节上：vlq(480) 解成 12291、
// vlq(16384) 解成 1。网页自定义 MIDI 的时间轴因此全是错的，只是断言
// 从来不查时间。这里既有素材（3 字节 delta 真值 18720 tick），也有
// 现场编码的 16384 tick 边界，逼编码器与时间轴一起受验。
{
  const vlq134 = (n) => {
    const o = [n & 0x7f]; n = Math.floor(n / 128);
    while (n > 0) { o.unshift((n & 0x7f) | 0x80); n = Math.floor(n / 128); }
    return o;
  };
  const be32_134 = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
  const name134 = [0x4c, 0x6f, 0x6e, 0x67];
  const body134 = [...vlq134(0), 0xff, 0x03, ...vlq134(name134.length), ...name134,
                  ...vlq134(0), 0xc0, 0x00,
                  ...vlq134(0), 0x90, 60, 96,
                  ...vlq134(16384), 0x80, 60, 0,
                  ...vlq134(0), 0xff, 0x2f, 0x00];
  const head134 = [0x4d, 0x54, 0x68, 0x64, ...be32_134(6), 0, 1, 0, 1, 0x01, 0xe0];
  const track134 = [0x4d, 0x54, 0x72, 0x6b, ...be32_134(body134.length), ...body134];
  const bigDelta = new Uint8Array([...head134, ...track134]);
  const bc = makeCaller(mod); bc.setMidi(bigDelta);
  const bn = JSON.parse(bc.call('midi2jianpu_get_notes_json', -1, 1) || '[]');
  check(bn.length === 1 && bn[0].duration > 17 && bn[0].duration < 17.2,
    '现场编码的 3 字节 VLQ 16384 tick 解成 17.1 秒（旧编码器只有 0.002 秒）',
    JSON.stringify(bn));

  const midi134 = readFileSync(path.join(FIXTURES, 'vlq3byte.mid'));
  const ptr134 = mod._malloc(midi134.length);
  mod.HEAPU8.set(midi134, ptr134);
  const hint134 = mod.UTF8ToString(
    mod._midi2jianpu_file_header_info(ptr134, midi134.length));
  mod._free(ptr134);
  check(!hint134.includes('曲长超出谱面上限'),
    '40 拍的合法 3 字节间隔不触发时间轴护栏', hint134);
  const c134 = makeCaller(mod); c134.setMidi(midi134);
  const notes134 = JSON.parse(c134.call('midi2jianpu_get_notes_json', -1, 1) || '[]');
  check(notes134.length === 3 &&
        Math.abs(notes134[1].time - 20) < 0.01 &&
        Math.abs(notes134[2].time - 21) < 0.01,
    '三颗音的起拍是 0 / 20 / 21 秒（D4 没有掉回第 1 小节）',
    JSON.stringify(notes134));
  const text134 = c134.call('midi2jianpu_parse', -1, 1) || '';
  check((text134.match(/\|/g) || []).length === 11,
    'WASM 文本谱 11 小节，D4 落在第 11 节', text134.slice(-160));
  const html134 = c134.call('midi2jianpu_html', -1, 1) || '';
  check((html134.match(/class='measure'/g) || []).length === 11,
    'WASM HTML 同样 11 小节', html134.slice(-160));
  const xml134 = c134.call('midi2jianpu_musicxml', -1, 1) || '';
  check(xml134.includes('<measure number="11">') &&
        (xml134.match(/<pitch>/g) || []).length === 3,
    'WASM MusicXML 写到第 11 小节且保留 3 颗音', xml134.slice(-160));
}
// ---- 135. 倚音的弯音按它自己的发声时刻算（v1.213.0）----
// edge/grace_bend_after.mid：D4 倚音在 tick 20~60，弯音 tick 65 才落下，
// C4 主音 tick 70 起。旧版用主音前的窗口猜倚音弯音，三端写 E4 而试听
// 播 D4。网页这里把文本 / HTML / MusicXML / notes JSON 一起核。
{
  const midi135 = readFileSync(path.join(FIXTURES, 'edge', 'grace_bend_after.mid'));
  const w135 = makeCaller(mod); w135.setMidi(midi135); w135.setLyrics('');
  const text135 = w135.call('midi2jianpu_parse', 0, 1) || '';
  const html135 = w135.call('midi2jianpu_html', 0, 1) || '';
  const xml135 = w135.call('midi2jianpu_musicxml', 0, 1) || '';
  const notes135 = JSON.parse(w135.call('midi2jianpu_get_notes_json', 0, 1) || '[]');
  check(text135.includes('(2)') && !text135.includes('(3)'),
    'WASM 文本谱倚音写未弯的 D（2）', text135.slice(0, 200));
  check(html135.includes("<span class='grace'>2</span>") &&
        !html135.includes("<span class='grace'>3</span>"),
    'WASM HTML 倚音列同样是 D', html135.slice(0, 200));
  check(xml135.includes('<grace/><pitch><step>D</step>') &&
        !xml135.includes('<grace/><pitch><step>E</step>'),
    'WASM MusicXML 倚音也是 D', xml135.slice(0, 200));
  check(notes135.length > 0 && notes135[0].pitch === 62,
    'WASM 试听的倚音仍是 D4(62)，与三端谱面同高', JSON.stringify(notes135[0] || null));
}
// ---- 136. v1.234.0 按住不放的弯音：网页试听与三份产物一起抬到弯后音高 ----
// 0xE0 是电平不是脉冲：`track_rpn_setup.mid` 把 RPN 设成 ±12 后满弯按下、
// 之后不再发消息，4 颗音全都按 +12 发声。旧模型只认「音符区间内」的事件，
// 后 3 颗音的区间里一个事件都没有，于是谱面与试听记 62/64/66 —— 比耳朵低
// 整整一个八度。
const heldPath = path.join(FIXTURES, 'track_rpn_setup.mid');
if (existsSync(heldPath)) {
  const hb = makeCaller(mod);
  hb.setMidi(new Uint8Array(readFileSync(heldPath)));
  hb.setLyrics('');
  const hbNotes = JSON.parse(hb.call('midi2jianpu_get_notes_json', -1, 1) || '[]');
  const hbPitch = hbNotes.map((n) => n.pitch);
  check(hbPitch.length === 4 && hbPitch.join(',') === '72,74,76,78',
    '保持弯音的 4 颗音都按 +12 记（旧版 72/62/64/66）', hbPitch.join(','));
  const hbXml = hb.call('midi2jianpu_musicxml', -1, 1) || '';
  check(hbXml.includes('<step>D</step><octave>5</octave>') &&
        !hbXml.includes('<octave>4</octave>'),
    'WASM MusicXML 同样记成第 5 八度，不再低一个八度',
    (hbXml.match(/<pitch>[\s\S]*?<\/pitch>/g) || []).join(' '));
}
// ---- 137. v1.235.0 CC121 复位弯音轮：网页试听也不该高一个八度 ----
// MIDI 1.0 / RP-015：Reset All Controllers 把 pitch bend 归中，但 RPN 里
// 已存的参数值（弯音范围）不变。同一 tick 之后的音必须记回源音高。
function vlq137(n) {
  const out = [n & 0x7F];
  n >>= 7;
  while (n) { out.unshift((n & 0x7F) | 0x80); n >>= 7; }
  return out;
}
function smf137(cc121) {
  const evs = [
    [0, [0xB0, 0x65, 0x00]], [0, [0xB0, 0x64, 0x00]],
    [0, [0xB0, 0x06, 0x0C]],                    // RPN 0 = ±12
    [0, [0xB0, 0x65, 0x7F]], [0, [0xB0, 0x64, 0x7F]],
    [0, [0xE0, 0x7F, 0x7F]],                    // 满弯 +12
    [0, [0x90, 0x3C, 0x60]],                    // C4
    [440, [0x80, 0x3C, 0x00]],
    [479, cc121 ? [0xB0, 0x79, 0x00] : [0xE0, 0x00, 0x40]],
    [480, [0x90, 0x3E, 0x60]],                  // D4
    [920, [0x80, 0x3E, 0x00]],
    [960, [0x90, 0x40, 0x60]],                  // E4
    [1400, [0x80, 0x40, 0x00]],
  ];
  const body = [];
  let last = 0;
  for (const [tick, data] of evs) {
    body.push(...vlq137(tick - last), ...data);
    last = tick;
  }
  body.push(...vlq137(0), 0xFF, 0x2F, 0x00);
  const head = [0x4D, 0x54, 0x68, 0x64, 0, 0, 0, 6,
                0, 0, 0, 1, 0x01, 0xE0];
  const len = body.length;
  const trk = [0x4D, 0x54, 0x72, 0x6B,
               (len >>> 24) & 255, (len >>> 16) & 255,
               (len >>> 8) & 255, len & 255];
  return new Uint8Array([...head, ...trk, ...body]);
}
const cc137 = makeCaller(mod);
cc137.setMidi(smf137(true));
cc137.setLyrics('');
const n137 = JSON.parse(cc137.call('midi2jianpu_get_notes_json', -1, 1) || '[]');
const pitch137 = n137.map((n) => n.pitch);
check(pitch137.join(',') === '72,62,64',
  'CC121 后两颗音记回源音高（旧版 72,74,76，高一个八度）', pitch137.join(','));
const x137 = cc137.call('midi2jianpu_musicxml', -1, 1) || '';
check(x137.includes('<step>D</step><octave>4</octave>') &&
      x137.includes('<step>E</step><octave>4</octave>') &&
      !x137.includes('<step>D</step><octave>5</octave>'),
  'WASM MusicXML 后两颗音是 D4/E4',
  (x137.match(/<pitch>[\s\S]*?<\/pitch>/g) || []).join(' '));
check(x137.includes('<step>C</step><octave>5</octave>'),
  'WASM MusicXML 弯音那颗音仍是 C5（满弯 +12）',
  (x137.match(/<pitch>[\s\S]*?<\/pitch>/g) || []).join(' '));
// ---- 138. v1.236.0 CC121 把 Expression 回满：网页端力度记号与显式回满同源 ----
// MIDI 1.0 / RP-015：CC121 把 CC11 Expression 置 127。漏掉这条复位，
// CC11=p → CC121 → 弹音的网页谱面仍是 [p]，而显式写 CC11=127 是 [ff]。
function vlq138(n) {
  const out = [n & 0x7F];
  n >>= 7;
  while (n) { out.unshift((n & 0x7F) | 0x80); n >>= 7; }
  return out;
}
function smf138(mode) {
  // mode: 0 不复位 / 1 CC121 / 2 显式 CC11=127
  const reset = mode === 1 ? [0xB0, 0x79, 0x00] :
                mode === 2 ? [0xB0, 0x0B, 0x7F] : [0xB0, 0x62, 0x00];
  const evs = [
    [0, [0xB0, 0x0B, 0x14]],                    // CC11 = 20 (p)
    [0, [0x90, 0x3C, 0x64]],                    // C4
    [440, [0x80, 0x3C, 0x00]],
    [479, reset],
    [480, [0x90, 0x3E, 0x64]],                  // D4
    [920, [0x80, 0x3E, 0x00]],
    [960, [0x90, 0x40, 0x64]],                  // E4
    [1400, [0x80, 0x40, 0x00]],
  ];
  const body = [];
  let last = 0;
  for (const [tick, data] of evs) {
    body.push(...vlq138(tick - last), ...data);
    last = tick;
  }
  body.push(...vlq138(0), 0xFF, 0x2F, 0x00);
  const head = [0x4D, 0x54, 0x68, 0x64, 0, 0, 0, 6,
                0, 0, 0, 1, 0x01, 0xE0];
  const len = body.length;
  const trk = [0x4D, 0x54, 0x72, 0x6B,
               (len >>> 24) & 255, (len >>> 16) & 255,
               (len >>> 8) & 255, len & 255];
  return new Uint8Array([...head, ...trk, ...body]);
}
const cc138 = makeCaller(mod);
const dyn138 = (mode) => {
  const bytes = smf138(mode);
  cc138.setMidi(bytes);
  cc138.setLyrics('');
  const x = cc138.call('midi2jianpu_musicxml', -1, 1) || '';
  const hRaw = cc138.call('midi2jianpu_html', -1, 1) || '';
  // v1.237 起 HTML meta 面板会说出 CC121 复位；谱面正文比较要归一。
  const h = hRaw.replace(/<div class="meta">[\s\S]*?<\/div>/,
                         '<div class="meta">x</div>');
  // 数值导出不走 makeCaller.call()（它返回字符串），直接调用。
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const n = mod._midi2jianpu_expression_count(ptr, bytes.length);
  mod._free(ptr);
  return { x, h, n };
};
const d138cc = dyn138(1), d138ex = dyn138(2), d138none = dyn138(0);
check(d138cc.x === d138ex.x && d138cc.h === d138ex.h,
  'WASM CC121 回满与显式 CC11=127 的 MusicXML / HTML 逐字节相同',
  (d138cc.x.match(/<dynamics>/g) || []).length + '/' +
  (d138ex.x.match(/<dynamics>/g) || []).length);
check(d138cc.n === 2 && d138ex.n === 2 && d138none.n === 1,
  '力度记号计数：CC121 与显式回满都是 2、无复位是 1',
  `${d138cc.n}/${d138ex.n}/${d138none.n}`);
check(d138cc.x.includes('<p/>') && d138cc.x.includes('<ff/>') &&
      d138none.x.includes('<p/>') && !d138none.x.includes('<ff/>'),
  '复位前 [p]、复位后 [ff]；负向样本不凭空出现 [ff]',
  (d138cc.x.match(/<dynamics>[\s\S]*?<\/dynamics>/g) || []).join(' '));
// ---- 139. v1.237.0 CC121 复位判据：CC7 不冒充 Expression、同 tick 分先后 ----
function vlq139(n) {
  const out = [n & 0x7F];
  n >>= 7;
  while (n) { out.unshift((n & 0x7F) | 0x80); n >>= 7; }
  return out;
}
function smf139(mode) {
  const evs = [];
  if (mode === 'cc7only') evs.push([0, [0xB0, 0x07, 20]]);
  else evs.push([0, [0xB0, 0x0B, 20]]);
  evs.push([0, [0x90, 0x3C, 100]], [440, [0x80, 0x3C, 0]]);
  if (mode === 'order' || mode === 'order2') {
    const first = mode === 'order' ? [0xB0, 0x79, 0] : [0xB0, 0x0B, 20];
    const second = mode === 'order' ? [0xB0, 0x0B, 20] : [0xB0, 0x79, 0];
    evs.push([479, first], [479, second]);
  } else if (mode === 'plain') {
    evs.push([479, [0xB0, 0x79, 0]]);
  } else {
    evs.push([479, [0xB0, 0x62, 0]]);
  }
  evs.push([480, [0x90, 0x3E, 100]], [920, [0x80, 0x3E, 0]],
           [960, [0x90, 0x40, 100]], [1400, [0x80, 0x40, 0]]);
  const body = [];
  let last = 0;
  for (const [tick, data] of evs) {
    body.push(...vlq139(tick - last), ...data);
    last = tick;
  }
  body.push(...vlq139(0), 0xFF, 0x2F, 0x00);
  const head = [0x4D, 0x54, 0x68, 0x64, 0, 0, 0, 6,
                0, 0, 0, 1, 0x01, 0xE0];
  const len = body.length;
  const trk = [0x4D, 0x54, 0x72, 0x6B,
               (len >>> 24) & 255, (len >>> 16) & 255,
               (len >>> 8) & 255, len & 255];
  return new Uint8Array([...head, ...trk, ...body]);
}
const cc139 = makeCaller(mod);
const dyn139 = (mode) => {
  const bytes = smf139(mode);
  cc139.setMidi(bytes);
  cc139.setLyrics('');
  // controller_info 返回 const char*、不写 g_result：必须直接 UTF8ToString，
  // 走 makeCaller.call() 会拿到上一次渲染留下的 XML。
  const ptr = mod._malloc(bytes.length);
  mod.HEAPU8.set(bytes, ptr);
  const lab = mod.UTF8ToString(mod._midi2jianpu_controller_info(ptr, bytes.length));
  mod._free(ptr);
  return {
    t: cc139.call('midi2jianpu_parse', -1, 1) || '',
    x: cc139.call('midi2jianpu_musicxml', -1, 1) || '',
    lab,
  };
};
const r139 = {};
for (const m of ['cc7only', 'plain', 'order', 'order2'])
  r139[m] = dyn139(m);
check(!r139.cc7only.t.includes('[ff]') &&
      !r139.cc7only.lab.includes('复位 Expression'),
  'WASM 负向：只有 CC7=20 时 CC121 不凭空造 [ff]',
  r139.cc7only.t);
check(!r139.order.t.includes('[ff]') && r139.order2.t.includes('[ff]'),
  'WASM 同 tick：显式 CC11 在后者胜出，复位在后者回满',
  r139.order.t + ' / ' + r139.order2.t);
check(r139.plain.t.includes('[ff]') && r139.plain.x.includes('<ff/>') &&
      r139.plain.lab.includes('CC121 复位 Expression：回满 127 共 1 处') &&
      r139.plain.lab.includes('CC121 归中弯音轮：1 次复位信号'),
  'WASM 面板说出两个复位信号，谱面在复位后回满',
  r139.plain.lab);
console.log('');
console.log('');
// ---- 140. v1.238.0 晚到的下一小节不许把上一小节的音尾拉过小节线 ----
// 与 CLI 冒烟 [193] 共用同一份取证样本（随机小曲守卫 seed 106 第 4 份）：第二
// 小节整体晚到 32 tick，旧版把第一小节最后一颗音 gate 合并拉过小节线，三连音
// 组就在小节线处裂成单音组。字节取自 tests/smoke.py 的 smf193，不另造一份。
const smf140 = new Uint8Array(Buffer.from(
  '4d546864000000060001000201804d54726b0000004f00ff0309436f6e647563746f7200' +
  'ff51030927c000ff58040703180800ff5902fe018a40ff5804060318088900ff58040203' +
  '180800ff51030b71b08300ff58040201180800ff5103068a1b00ff2f004d54726b000001' +
  '2900ff03044c65616400c0000090485d810080484000904a508100804a4000904c4b8100' +
  '804c4000904a608100804a4000904a4b8100804a4000904b478100804b4000904b488100' +
  '804b4000904c618100804c4000904b6c8100804b4000904a3e60804a4000904b4c60804b' +
  '4018904a5f8100804a400090494581008049400090486b81008048400090486b84408048' +
  '40009049506080494000904a4948804a4000904a578140804a4000904b6a8140804b4000' +
  '904b428300804b4000904a6e8100804a4000904a4d8100804a4000904b658100804b4000' +
  '904c4060804c4000904b5b8300804b4000904b418140804b400090476760804740009049' +
  '3d810080494000904a418100804a4000904945810080494000904a548300804a4000904b' +
  '5a8600804b4000ff2f00', 'hex'));
const cc140 = makeCaller(mod);
cc140.setMidi(smf140);
cc140.setLyrics('');
const t140 = cc140.call('midi2jianpu_parse', -1, 1) || '';

/** 每个 3(...) 组里有几个音头（与 CLI 冒烟 [193] 同一套词法）。 */
function tripletSizes140(text) {
  const sizes = [];
  let cur = 0;
  let inside = false;
  for (const tok of text.split(/\s+/)) {
    if (!tok) continue;
    if (tok.startsWith('3(')) {
      const rest = tok.slice(2);
      inside = true;
      cur = 0;
      if (rest.endsWith(')')) {
        sizes.push(1);
        inside = false;
      } else if (rest) {
        cur = 1;
      }
      continue;
    }
    if (!inside) continue;
    if (tok === ')') {
      sizes.push(cur);
      inside = false;
    } else if (tok.endsWith(')')) {
      sizes.push(cur + 1);
      inside = false;
    } else {
      cur += 1;
    }
  }
  return sizes;
}
const sizes140 = tripletSizes140(t140);
check(sizes140.length >= 3 && sizes140.every((n) => n === 3),
  'WASM 同源归位：三连音组整组三个音头，不在小节线处裂开',
  JSON.stringify(sizes140) + ' / ' + t140.slice(-200));
check(t140.split('|').filter((s) => s.trim()).length === 5,
  'WASM 文本谱仍按 5 小节分开（归位没有吞掉小节线）',
  String(t140.split('|').length - 1));
// ---- 141. v1.239.0 跨过小节线的音不许当倚音（整颗跳过后少拍）----
// 与 CLI 冒烟 [194] 共用同一份取证样本：第一小节末一颗 40 tick 的音跨过小节
// 线 20 tick，旧版把它当下一小节长音的倚音「整颗不占拍」，第一小节印出 4.75
// 拍 / 应 5 拍。字节取自 tests/smoke.py 的 smf194，不另造一份。
const smf141 = new Uint8Array(Buffer.from(
  '4d546864000000060001000301e04d54726b0000004600ff0309436f6e647563746f7200' +
  'ff5103061a8000ff58040502180800ff5902ff019260ff58040302180800ff51030b71b0' +
  'a160ff58040301180800ff5103068a1b00ff2f004d54726b000001ce00ff03044c656164' +
  '00c0283f90476487408047400090466681208046400090446e8120804440009043578120' +
  '8043400590434983608043400790455f7880454009904160788041400d90455778804540' +
  '089041541e80414012903d6a8740803d400a903c698170803c4009904057788040400a90' +
  '3c6e3a803c4008903e428170803e4008903d458550803d40029039567880394000903564' +
  '817080354005903352618033400090396181208039400090396b81208039400090374a81' +
  '208037400b90394a788039400f90354f81708035400a90355483608035400a9039504a80' +
  '39400090356581208035400090355081208035400090336b812080334006903257817080' +
  '32400990336d8b20803340099034578538803440029037478f0080374000903740812080' +
  '37400090364e81208036400090373e81208037400b903754788037400990356481708035' +
  '40069031455c8031400090305d81208030400090314381208031400090336d8120803340' +
  '0090336d81208033400090355a81208035400090343c8120803440079036678170803640' +
  '0f90353c8170803540099037548550803740009035418120803540009035678120803540' +
  '00903641812080364007903760814a80374000ff2f004d54726b0000007c00ff03055069' +
  '616e6f00c100926091304f0091335a009137588268813340008137408268813040855091' +
  '3c390091403e009143428268813c40008140408268814340907091354d0091385500913c' +
  '3b8550813540855081384000813c408b209132510091353a0091393f8550813240008139' +
  '40855081354000ff2f00', 'hex'));
const cc141 = makeCaller(mod);
cc141.setMidi(smf141);
cc141.setLyrics('');
mod._midi2jianpu_set_pickup(0);     // 与 CLI 的 --no-pickup 同口径（三态：-1 自动 / 0 关）
const t141 = cc141.call('midi2jianpu_parse', -1, 1) || '';
mod._midi2jianpu_set_pickup(-1);    // 复位，别把弱起关掉留给后面的段
check(t141.includes('1%%') && t141.includes('-%%'),
  'WASM 同源：跨线音印成 1%%、下一小节用 -%% 续写（旧版两者都没有）',
  t141.slice(-220));
check(!t141.includes('(1)b6,'),
  'WASM 同源：跨线音不再冒充下一小节主音的倚音 (1)b6,', t141.slice(-220));
// ---- 142. v1.240.0 一组三连音不许跨过小节线（半组按 1/3 拍记就多拍）----
// 与 CLI 冒烟 [195] 共用同一份取证样本：第一小节末尾一颗音被量化拉到下一
// 音头（160 tick = 1/3 拍），与后两颗凑成「三音等长且相接」被认成三连音组，
// 可这一组跨过了小节线；越线那颗在本小节只剩 100 tick 却按 1/3 拍记账，
// 第一小节印出 5.083 拍 / 应 5 拍。拒绝跨线组之后它走「写满本小节 + 延长
// 线续上」，`3(7 )` 变成 `7=`。字节取自 tests/smoke.py 的 smf195。
const smf142 = new Uint8Array(Buffer.from(
  '4d546864000000060001000201e04d54726b0000004800ff0309436f6e647563746f7200ff51' +
  '0305161500ff58040502180800ff5902ff00b820ff580402011808ad00ff58040c03180800ff' +
  '5103068a1bc340ff58040203180800ff2f004d54726b000002a900ff03044c65616400c01300' +
  '904a3e8120804a400090484181208048400090483d81208048400090495e8120804940009049' +
  '4a812080494000904b468120804b4000904d5c8120804d4000904b548120804b4000904c6081' +
  '20804c4000904b618120804b4000904b618120804b4000904d518120804d4009905140817080' +
  '51400b9050487880504005904c4a811b804c4000904a428120804a4000904966812080494000' +
  '90494d812080494006904d528b20804d4001904d4f78804d4006904d498170804d400f904951' +
  '20804940019045518b2080454004904159873b8041400090426d812080424000904251812080' +
  '424000904042812080404000903e5f8120803e4000903e628120803e4000903d438120803d40' +
  '0d904141855080414008904152817980414000903f658120803f4000903f448120803f400090' +
  '3d608120803d4005903c5d8170803c4009903b6678803b400e903b488360803b4003903f6281' +
  '70803f4006903b698170803b4001903c64812c803c400390386a788038400090374685508037' +
  '400c903b588731803b4007903d638740803d4005903f608740803f400e90413f836080414006' +
  '90414c788041400990405381708040400b9040484480404005903f6b8f00803f4000903d5a81' +
  '20803d4000903c6e8120803c4000903d548120803d400c903d3e78803d4002903e5d78803e40' +
  '06903d488157803d4000903c518120803c4000903d488120803d4000903d4a8120803d400e90' +
  '3d668550803d4000903d3f8120803d4000903c5e8120803c4000903c618120803c4000903d67' +
  '8120803d4000903e4b8120803e4000904059812080404000903e5e8120803e4000903e3c8120' +
  '803e4000903c698120803c400a903d6e8158803d400990406b83578040400090445281208044' +
  '4000904250812080424000904358812080434000ff2f00', 'hex'));
const cc142 = makeCaller(mod);
cc142.setMidi(smf142);
cc142.setLyrics('');
const t142 = cc142.call('midi2jianpu_parse', -1, 1) || '';
const groups142 = [...t142.matchAll(/3\(([^)]*)\)/g)]
  .map((m) => m[1].trim().split(/\s+/).filter(Boolean).length);
check(groups142.length >= 8 && groups142.every((n) => n === 3),
  `WASM 同源：每支 3(...) 组都恰 3 个音头（旧版有 1 颗、2 颗的半组），实测 ${JSON.stringify(groups142)}`,
  t142.slice(-260));
check(!t142.includes('3(7 )'),
  'WASM 同源：行尾不再挂单颗 3(7 )（那一颗在本小节只剩 100 tick）',
  t142.slice(-260));
// ---- 143. v1.284.0 转调 / 渐慢提示计数与实印记号同口径 ----
// 网页提示「检测到 N 处转调」「其中 N 处渐快渐慢」过去直接数 keyChangesOf
// 原始事件与 tempoMarksOf 全部记号：同小节 C→G→C 吸附后实印 0 处却报 2 处，
// 末小节之后的转调 / 渐慢也照报，与三端谱面（及 v1.283.0 已裁过的页眉）
// 对不上。判据：两份缺陷样本必须 0，小节内真转调 / 真变速 / 真渐变仍照数。
{
  const callN143 = (fnName, bytes) => {
    const fn = mod['_' + fnName];
    if (typeof fn !== 'function') return null;
    const ptr = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, ptr);
    const v = fn(ptr, bytes.length);
    mod._free(ptr);
    return v;
  };
  const samebarRt143 = new Uint8Array(Buffer.from(
    '4d546864000000060001000201e04d54726b0000003400ff0309436f6e647563746f7200ff510307a12000ff58040402' +
    '180800ff590200008740ff590201008360ff5902000000ff2f004d54726b0000003500ff03064d656c6f647900c00000' +
    '903c5a8360803c4000903d5a8360803d4000903e5a8360803e4000903f5a8360803f4000ff2f00', 'hex'));
  const tailRamp143 = new Uint8Array(Buffer.from(
    '4d546864000000060001000201e04d54726b0000006e00ff0309436f6e647563746f7200ff510307a12000ff58040402' +
    '180800ff590200008740ff51030a2c2b8740ff51030927c078ff510309a31b78ff51030a2c2b78ff51030ac55a78ff51' +
    '030b71b078ff51030c350078ff51030d143778ff51030e15c578ff51030f424000ff2f004d54726b0000003500ff0306' +
    '4d656c6f647900c00000903c5a8360803c4000903d5a8360803d4000903e5a8360803e4000903f5a8360803f4000ff2f' +
    '00', 'hex'));
  const tailKey143 = new Uint8Array(Buffer.from(
    '4d546864000000060001000201e04d54726b0000004d00ff0309436f6e647563746f7200ff510307a12000ff58040402' +
    '180800ff5902000000ff0605496e74726f8f00ff51030a2c2b00ff5902010000ff58040302180800ff06045461696c00' +
    'ff2f004d54726b0000004300ff03064d656c6f647900c00000903c5a8360803c4000903d5a8360803d4000903e5a8360' +
    '803e4000903f5a8360803f4000b00b3c8170b00b5a8170b00b6e00ff2f00', 'hex'));
  const kcSamebar143 = callN143('midi2jianpu_key_change_count', samebarRt143);
  check(kcSamebar143 === 0,
    '同小节 C→G→C 吸附后实印 0 处转调：key_change_count 返回 0（旧版按原始事件报 2）',
    String(kcSamebar143));
  const kcTail143 = callN143('midi2jianpu_key_change_count', tailKey143);
  check(kcTail143 === 0,
    '末小节之后的转调：key_change_count 返回 0（旧版报 1）', String(kcTail143));
  const tcTail143 = callN143('midi2jianpu_tempo_change_count', tailRamp143);
  check(tcTail143 === 1,
    '小节内的真变速仍计 1 处：tempo_change_count 返回 1', String(tcTail143));
  const trTail143 = callN143('midi2jianpu_tempo_ramp_count', tailRamp143);
  check(trTail143 === 0,
    '末小节之后的 rit. 不计入渐变处数：tempo_ramp_count 返回 0（旧版报 1）',
    String(trTail143));

  const mod143 = readFixture('modulation.mid');
  const ramp143 = readFixture('tempo_ramp.mid');
  if (mod143) {
    const kcMod143 = callN143('midi2jianpu_key_change_count', mod143);
    check(kcMod143 === 2,
      '反向：谱面内两次真实转调仍报 2 处', String(kcMod143));
  }
  if (ramp143) {
    const trMod143 = callN143('midi2jianpu_tempo_ramp_count', ramp143);
    check(trMod143 === 2,
      '反向：谱面内两段渐快渐慢仍计 2 处', String(trMod143));
  }

  const tk = makeCaller(mod);
  tk.setMidi(tailKey143);
  tk.setTitle('尾后转调');
  const tkHtml = tk.call('midi2jianpu_html', -1, 1) || '';
  check(tkHtml.includes('1=C 大调') && !tkHtml.includes('1=G(第2小节)'),
    'WASM 尾后转调不进页眉（与 key_change_count 同口径）', tkHtml.slice(0, 220));
  const tr = makeCaller(mod);
  tr.setMidi(tailRamp143);
  tr.setTitle('尾后渐慢');
  const trHtml = tr.call('midi2jianpu_html', -1, 1) || '';
  check(trHtml.includes('♩=120 → 90(第1小节)') && !trHtml.includes('rit.') &&
        !trHtml.includes('accel.'),
    'WASM 尾后渐慢不进页眉速度链、谱面不印 rit./accel.', trHtml.slice(0, 260));
  const trXml = tr.call('midi2jianpu_musicxml', -1, 1) || '';
  check(!trXml.includes('rit.') && !trXml.includes('accel.'),
    'WASM 尾后渐慢不在 MusicXML 写 rit./accel.');
}

// ---- 144. v1.285.0 内置歌词「挂上几字」在网页提示栏与页眉同口径 ----
// 旧版网页提示栏只说「此文件自带 N 个歌词音节」、页眉只说「MIDI 内置（N 音节）」，
// 谱面只印得出更少的字时一处也不提；而提示栏按全曲解析（没过量化 / 渲染管线），
// 量化并掉音头后还会把挂上数算回未量化的口径。判据：页眉、提示栏报的挂上数
// == HTML 实印非空词数，全挂上时维持原句不追加。
{
  const lyricSpans144 = (html) =>
    (html.match(/class='lyric'>[^<]+/g) || []).length;
  const lyricInfo144 = (bytes, track, ext) => {
    mod._midi2jianpu_set_track(track);
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod._midi2jianpu_midi_lyric_info(p, bytes.length, ext || 0);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(p);
    return out;
  };
  const lyricHtml144 = (bytes, track) => {
    mod._midi2jianpu_set_track(track);
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    mod._midi2jianpu_html(p, bytes.length, -1, 1);
    const len = mod._midi2jianpu_result_len();
    const buf = mod._malloc(len + 1);
    mod._midi2jianpu_copy_result(buf, len + 1);
    const html = mod.UTF8ToString(buf);
    mod._free(p); mod._free(buf);
    return html;
  };
  const two144 = readFixture('twolyrics.mid');
  mod._midi2jianpu_set_use_midi_lyrics(1);
  mod._midi2jianpu_set_quantize(1);
  const infoTwo144 = lyricInfo144(two144, -1, 0);
  check(infoTwo144.includes('挂上 8 字') && infoTwo144.includes('2 字没有音头可挂') &&
        infoTwo144.includes('另 1 轨的 10 个音节已忽略'),
    'twolyrics 提示栏说出挂上 8 字、2 字没有音头可挂并保留忽略说明', infoTwo144);
  const htmlTwo144 = lyricHtml144(two144, -1);
  check(htmlTwo144.includes('歌词：MIDI 内置（10 音节，挂上 8 字，2 字没有音头可挂，另 1 轨的 10 个音节已忽略）'),
    'twolyrics 页眉写出同一组挂上数',
    (htmlTwo144.match(/歌词：[^｜<]*/) || [''])[0]);
  check(lyricSpans144(htmlTwo144) === 8,
    'twolyrics HTML 实印非空词数与挂上数一致', String(lyricSpans144(htmlTwo144)));
  const infoExt144 = lyricInfo144(two144, -1, 1);
  check(infoExt144.includes('已让位') && !infoExt144.includes('挂上'),
    '外部歌词在场时内置歌词不再报挂上数', infoExt144);

  // 量化合并两个差 6 tick 的音头：提示栏与页眉必须跟同页谱面一起变成挂上 3 字。
  const quant144 = new Uint8Array(Buffer.from(
    '4d546864000000060001000201e04d54726b0000002600ff0309436f6e647563746f72' +
    '00ff510307a12000ff58040402180800ff5902000000ff2f004d54726b0000004f00ff030556' +
    '6f63616c00c03600903c5a00ff0503e794b206903e5a00ff0503e4b9998350803c400a803e40' +
    '0090405a00ff0503e4b89983608040400090415a00ff0503e4b881836080414000ff2f00', 'hex'));
  mod._midi2jianpu_set_quantize(1);
  const infoQ144 = lyricInfo144(quant144, -1, 0);
  const htmlQ144 = lyricHtml144(quant144, -1);
  check(infoQ144.includes('挂上 3 字') && infoQ144.includes('1 字没有音头可挂'),
    '量化并掉音头后提示栏说挂上 3 字（不是未量化的 4 字）', infoQ144);
  check(htmlQ144.includes('歌词：MIDI 内置（4 音节，挂上 3 字，1 字没有音头可挂）') &&
        lyricSpans144(htmlQ144) === 3,
    '量化后页眉与 HTML 实印同为 3 字',
    (htmlQ144.match(/歌词：[^｜<]*/) || [''])[0]);
  mod._midi2jianpu_set_quantize(0);
  const infoQOff144 = lyricInfo144(quant144, -1, 0);
  const htmlQOff144 = lyricHtml144(quant144, -1);
  check(infoQOff144.includes('此文件自带 4 个歌词音节（轨 1）') &&
        !infoQOff144.includes('挂上') && !infoQOff144.includes('没有音头可挂'),
    '关掉量化后 4 字全挂上，提示栏不再报丢字', infoQOff144);
  check(htmlQOff144.includes('歌词：MIDI 内置（4 音节）') &&
        lyricSpans144(htmlQOff144) === 4,
    '关掉量化后页眉不追加挂上数、实印 4 字',
    (htmlQOff144.match(/歌词：[^｜<]*/) || [''])[0]);
  mod._midi2jianpu_set_quantize(1);

  // format 2：默认只画第 0 段（没词），提示栏描述全曲时不能借全曲音头报挂上数；
  // 选中带词的第 1 段（8 音节配 4 音）才说挂上 4 字。
  const fmt144 = readFixture('track_fmt2.mid');
  const infoFmtAuto144 = lyricInfo144(fmt144, -1, 0);
  check(infoFmtAuto144.includes('此文件自带 8 个歌词音节（轨 1）') &&
        !infoFmtAuto144.includes('挂上'),
    'format 2 默认段没词时提示栏不按全曲音头报挂上数', infoFmtAuto144);
  const infoFmtOne144 = lyricInfo144(fmt144, 1, 0);
  const htmlFmtOne144 = lyricHtml144(fmt144, 1);
  check(infoFmtOne144.includes('轨 1 自带 8 个歌词音节') &&
        infoFmtOne144.includes('挂上 4 字') &&
        infoFmtOne144.includes('4 字没有音头可挂'),
    'format 2 选中带词段时提示栏说挂上 4 字', infoFmtOne144);
  check(htmlFmtOne144.includes('歌词：MIDI 内置（8 音节，挂上 4 字，4 字没有音头可挂）') &&
        lyricSpans144(htmlFmtOne144) === 4,
    'format 2 选中带词段页眉与实印同为 4 字',
    (htmlFmtOne144.match(/歌词：[^｜<]*/) || [''])[0]);
  mod._midi2jianpu_set_track(-1);
}

// ---- 145. v1.286.0 外部歌词页眉：格式说对 + 丢字报挂上数 ----
// 旧页眉把外部歌词一律写成「歌词：外部 LRC」，贴 JSON 时与同页提示栏
// 「按 JSON 解析」矛盾；外部歌词丢字时页眉不报挂上数（CLI 有警告、提示栏
// 有挂上数）。判据：页眉格式 == 实际解析格式，丢字时页眉挂上数 == CLI 警告
// == HTML 实印非空词数，全挂上时保持原句不追加。
{
  mod._midi2jianpu_set_track(-1);
  mod._midi2jianpu_set_quantize(1);
  const spans145 = (html) => (html.match(/class='lyric'>[^<]+/g) || []).length;
  const extInfo145 = (bytes, text) => {
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const n = mod.lengthBytesUTF8(text) + 1;
    const lp = mod._malloc(n);
    mod.stringToUTF8(text, lp, n);
    const s = mod._midi2jianpu_lyric_info(p, bytes.length, lp);
    const out = s ? mod.UTF8ToString(s) : '';
    mod._free(lp); mod._free(p);
    return out;
  };
  const kara145 = readFixture('karaoke.mid');
  const chars145 = '甲乙丙丁戊己庚辛壬癸'.split('');
  const json10_145 = JSON.stringify(chars145.map((t, i) => ({ start_beat: i, text: t })));
  const c145 = makeCaller(mod);
  c145.setMidi(kara145);
  c145.setLyrics(json10_145);
  c145.setTitle('外部 JSON');
  const html145 = c145.call('midi2jianpu_html', -1, 1) || '';
  check(html145.includes('歌词：外部 JSON（10 字，挂上 8 字，2 字没有音头可挂）'),
    'JSON 外部歌词页眉标成 JSON 并报挂上 8 字',
    (html145.match(/歌词：[^｜<]*/) || [''])[0]);
  check(spans145(html145) === 8, 'JSON 外部歌词 HTML 实印 8 字',
    String(spans145(html145)));
  const li145 = extInfo145(kara145, json10_145);
  check(li145.includes('按 JSON 解析 10 字') && li145.includes('挂上 8 字'),
    '同页提示栏也按 JSON 解析并报挂上 8 字（两处不再互相矛盾）', li145);

  const json3_145 = JSON.stringify(chars145.slice(0, 3).map((t, i) => ({ start_beat: i, text: t })));
  const c145b = makeCaller(mod);
  c145b.setMidi(kara145);
  c145b.setLyrics(json3_145);
  const html145b = c145b.call('midi2jianpu_html', -1, 1) || '';
  check(html145b.includes('歌词：外部 JSON') &&
        !html145b.includes('歌词：外部 JSON（') &&
        !html145b.includes('歌词：外部 LRC'),
    'JSON 全挂上时页眉保持原句、只写格式名',
    (html145b.match(/歌词：[^｜<]*/) || [''])[0]);

  const c145c = makeCaller(mod);
  c145c.setMidi(kara145);
  c145c.setLyrics('[00:00.00]甲乙丙丁戊己庚辛壬癸\n');
  const html145c = c145c.call('midi2jianpu_html', -1, 1) || '';
  check(html145c.includes('歌词：外部 LRC（10 字，挂上 8 字，2 字没有音头可挂）'),
    'LRC 外部歌词同样报挂上 8 字',
    (html145c.match(/歌词：[^｜<]*/) || [''])[0]);

  const c145d = makeCaller(mod);
  c145d.setMidi(kara145);
  c145d.setLyrics('[00:00.00]甲乙丙\n');
  const html145d = c145d.call('midi2jianpu_html', -1, 1) || '';
  check(html145d.includes('歌词：外部 LRC') &&
        !html145d.includes('歌词：外部 LRC（'),
    'LRC 全挂上时页眉保持旧文案原样',
    (html145d.match(/歌词：[^｜<]*/) || [''])[0]);

  const c145e = makeCaller(mod);
  c145e.setMidi(kara145);
  c145e.setLyrics('');
  const html145e = c145e.call('midi2jianpu_html', -1, 1) || '';
  check(html145e.includes('歌词：MIDI 内置（5 音节）') && !html145e.includes('外部'),
    '清空外部歌词后页眉回到内置歌词标注',
    (html145e.match(/歌词：[^｜<]*/) || [''])[0]);
}

// ---- 146. v1.287.0 弱起改末小节：提示计数必须与同页谱面同源 ----
// 提示栏的转调 / 变速 / 表情计数都裁到 notatedSpanEnd（最后一个音所在
// 小节的右端）。弱起选项会改 BarGrid：同一份「1 拍弱起 + 1 整小节」的
// 5 音曲子，自动判 1 拍时末小节在 tick 2400，尾后 tick 3000 的转调 / 变速 /
// 段落名都该裁掉；选「无弱起」后末小节延到 3840，三样都进页眉与谱面。
// 旧导出直接数原始数据，不应用 g_pickupBeats：页眉已印出变化链，提示栏
// 三个计数却都报 0（同一页两套结论）。
{
  function vlq146(n) {
    const out = [n & 0x7F];
    n >>= 7;
    while (n) { out.unshift((n & 0x7F) | 0x80); n >>= 7; }
    return out;
  }
  function smf146() {
    const evs = [];
    let seq = 0;
    const add = (tick, bytes) => evs.push([tick, seq++, bytes]);
    add(0, [0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08]);
    add(0, [0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20]);
    add(0, [0xFF, 0x59, 0x02, 0x00, 0x00]);
    [0, 480, 960, 1440, 1920].forEach((t, i) => {
      add(t, [0x90, 60 + i * 2, 80]);
      add(t + 480, [0x80, 60 + i * 2, 0]);
    });
    add(3000, [0xFF, 0x51, 0x03, 0x0F, 0x42, 0x40]);
    add(3000, [0xFF, 0x59, 0x02, 0x01, 0x00]);
    add(3000, [0xFF, 0x06, 0x04, 0x54, 0x61, 0x69, 0x6C]);
    add(3100, [0xFF, 0x2F, 0x00]);
    evs.sort((a, b) => (a[0] - b[0]) || (a[1] - b[1]));
    const trk = [];
    let last = 0;
    for (const [tick, , data] of evs) {
      trk.push(...vlq146(tick - last), ...data);
      last = tick;
    }
    const smf = [];
    smf.push(0x4D, 0x54, 0x68, 0x64, 0, 0, 0, 6, 0, 0, 0, 1, 0x01, 0xE0);
    smf.push(0x4D, 0x54, 0x72, 0x6B,
      (trk.length >>> 24) & 255, (trk.length >>> 16) & 255,
      (trk.length >>> 8) & 255, trk.length & 255);
    smf.push(...trk);
    return new Uint8Array(smf);
  }
  const pk146 = smf146();
  mod._midi2jianpu_set_track(-1);
  mod._midi2jianpu_set_transpose(0);
  mod._midi2jianpu_set_quantize(1);
  mod._midi2jianpu_set_use_dynamics(1);
  mod._midi2jianpu_set_key_changes(1);
  mod._midi2jianpu_set_pickup(-1);
  const html146 = (pickup) => {
    mod._midi2jianpu_set_pickup(pickup);
    const c146 = makeCaller(mod);
    c146.setMidi(pk146);
    c146.setLyrics('');
    c146.setTitle('弱起提示');
    return c146.call('midi2jianpu_html', -1, 1) || '';
  };
  const meta146 = (html) => (html.match(/<div class="meta">(.*?)<\/div>/s) || [])[1] || '';
  const counts146 = (pickup) => {
    mod._midi2jianpu_set_pickup(pickup);
    const p = mod._malloc(pk146.length);
    mod.HEAPU8.set(pk146, p);
    const r = {
      key: mod._midi2jianpu_key_change_count(p, pk146.length),
      tempo: mod._midi2jianpu_tempo_change_count(p, pk146.length),
      ramp: mod._midi2jianpu_tempo_ramp_count(p, pk146.length),
      expr: mod._midi2jianpu_expression_count(p, pk146.length),
    };
    mod._free(p);
    return r;
  };
  const mAuto146 = meta146(html146(-1));
  check(!mAuto146.includes('1=G') && !mAuto146.includes('→ 60') &&
        !mAuto146.includes('段落 1'),
    '默认自动弱起 1 拍：尾后转调/变速/段落名都被裁掉', mAuto146);
  const cAuto146 = counts146(-1);
  check(cAuto146.key === 0 && cAuto146.tempo === 0 && cAuto146.expr === 0,
    '自动弱起下三个提示计数都是 0（与页眉一致）', JSON.stringify(cAuto146));
  const mNo146 = meta146(html146(0));
  check(mNo146.includes('1=C 大调 → 1=G(第2小节)') &&
        mNo146.includes('♩=120 → 60(第2小节)') && mNo146.includes('段落 1'),
    '无弱起：末小节延到 3840，三条尾后记号都进页眉', mNo146);
  const cNo146 = counts146(0);
  check(cNo146.key === 1, '无弱起 key_change_count 报 1 处转调', String(cNo146.key));
  check(cNo146.tempo === 1, '无弱起 tempo_change_count 报 1 处变速', String(cNo146.tempo));
  check(cNo146.ramp === 0, '无弱起阶跃变速不是渐慢，tempo_ramp_count 仍 0', String(cNo146.ramp));
  check(cNo146.expr === 1, '无弱起 expression_count 报 1 处表情（段落）', String(cNo146.expr));
  mod._midi2jianpu_set_key_changes(0);
  const mOff146 = meta146(html146(0));
  const cOff146 = counts146(0);
  check(!mOff146.includes('1=G') && cOff146.key === 1,
    '关掉转调开关：页眉不印转调，但 key_change_count 仍报 1 让提示栏说「已忽略」',
    cOff146.key + ' | ' + mOff146);
  mod._midi2jianpu_set_key_changes(1);
  mod._midi2jianpu_set_pickup(-1);
}

// ---- 147. v1.288.0 五声宫音校正提示必须与同页页眉同管线 ----
// pentatonic_info 过去只 applyTranspose，漏了 applyRenderOptions 与量化：
// 「忽略内置歌词」会清空 midiLyrics，而 midiLyrics 给所在轨 +5 证据分，
// 直接决定 pickMelodyTrack 选哪条旋律轨。合成两轨样本：轨 0 是 8 个音的
// C 宫五声（C D E G A），轨 1 是 4 个音（F# A C# F#）自带歌词。默认歌词
// 参与选轨时页眉判 A（F#小调）且不校正；关掉内置歌词后旋律轨回到轨 0，
// 页眉改口「1=C 大调 · C 宫调式 / 五声宫音校正」，提示栏却因旧导出仍
// 按有词轨算出「没检出」而一声不吭（同页两套结论）。
{
  function vlq147(n) {
    const out = [n & 0x7F];
    n >>= 7;
    while (n) { out.unshift((n & 0x7F) | 0x80); n >>= 7; }
    return out;
  }
  function buildTrack147(events, endTick) {
    const evs = events.slice();
    evs.push([endTick, 1e9, [0xFF, 0x2F, 0x00]]);
    evs.sort((a, b) => (a[0] - b[0]) || (a[1] - b[1]));
    const body = [];
    let last = 0;
    for (const [tick, , data] of evs) {
      body.push(...vlq147(tick - last), ...data);
      last = tick;
    }
    return [0x4D, 0x54, 0x72, 0x6B,
      (body.length >>> 24) & 255, (body.length >>> 16) & 255,
      (body.length >>> 8) & 255, body.length & 255, ...body];
  }
  function smf147() {
    const t0 = [];
    let seq = 0;
    const add0 = (tick, data) => t0.push([tick, seq++, data]);
    [60, 62, 64, 67, 69, 72, 69, 60].forEach((p, i) => {
      add0(i * 480, [0x90, p, 90]);
      add0(i * 480 + 400, [0x80, p, 0]);
    });
    const t1 = [];
    seq = 0;
    const add1 = (tick, data) => t1.push([tick, seq++, data]);
    const lyricBytes = [[0xE4, 0xB8, 0x80], [0xE4, 0xB8, 0x81],
                        [0xE4, 0xB8, 0x82], [0xE4, 0xB8, 0x83]];
    [66, 69, 73, 78].forEach((p, i) => {
      add1(i * 480, [0xFF, 0x05, 0x03, ...lyricBytes[i]]);
      add1(i * 480, [0x91, p, 100]);
      add1(i * 480 + 400, [0x81, p, 0]);
    });
    const smf = [0x4D, 0x54, 0x68, 0x64, 0, 0, 0, 6,
                 0, 1, 0, 2, 0x01, 0xE0,
                 ...buildTrack147(t0, 3840), ...buildTrack147(t1, 1920)];
    return new Uint8Array(smf);
  }
  const pk147 = smf147();
  mod._midi2jianpu_set_track(-1);
  mod._midi2jianpu_set_transpose(0);
  mod._midi2jianpu_set_quantize(1);
  mod._midi2jianpu_set_use_dynamics(1);
  mod._midi2jianpu_set_use_pentatonic(1);
  mod._midi2jianpu_set_pickup(-1);
  mod._midi2jianpu_set_gong(-1, 99);
  mod._midi2jianpu_set_key_spelling(99);
  const c147 = makeCaller(mod);
  c147.setMidi(pk147);
  c147.setLyrics('');
  c147.setTitle('五声提示');
  const setLyr147 = (on) => {
    mod._midi2jianpu_set_use_midi_lyrics(on ? 1 : 0);
    c147.setUseMidiLyrics(!!on);
  };
  const meta147 = (html) => (html.match(/<div class="meta">(.*?)<\/div>/s) || [])[1] || '';
  const pi147 = () => {
    const p = mod._malloc(pk147.length);
    mod.HEAPU8.set(pk147, p);
    const r = mod._midi2jianpu_pentatonic_info(p, pk147.length);
    mod._free(p);
    return r;
  };
  setLyr147(true);
  const mOn147 = meta147(c147.call('midi2jianpu_html', -1, 1) || '');
  check(!mOn147.includes('五声宫音校正') && pi147() === 0,
    '默认内置歌词参与选轨：页眉不校正、pentatonic_info 也为 0', mOn147);
  setLyr147(false);
  const mOff147 = meta147(c147.call('midi2jianpu_html', -1, 1) || '');
  check(mOff147.includes('1=C 大调') && mOff147.includes('五声宫音校正'),
    '关掉内置歌词：旋律轨回到五声轨，页眉改口 1=C / 五声宫音校正', mOff147);
  const piOff147 = pi147();
  check(piOff147 === 1,
    '关掉内置歌词：pentatonic_info 报 C 宫调式（终音 0 / 宫音 0 / 宫 1），与页眉一致',
    String(piOff147));
  mod._midi2jianpu_set_transpose(2);
  const mTr147 = meta147(c147.call('midi2jianpu_html', -1, 1) || '');
  const piTr147 = pi147();
  check(piTr147 === 20201 && mTr147.includes('1=D 大调') && mTr147.includes('D 宫调式'),
    '移调 +2 同时移宫音：pentatonic_info 报 20201，与页眉 1=D / D 宫调式一致',
    piTr147 + ' | ' + mTr147);
  mod._midi2jianpu_set_transpose(0);
  setLyr147(true);
  const mBack147 = meta147(c147.call('midi2jianpu_html', -1, 1) || '');
  const piBack147 = pi147();
  check(piBack147 === 0 && !mBack147.includes('五声宫音校正'),
    '打开内置歌词恢复原判定：pentatonic_info 回 0、页眉回自动猜测',
    piBack147 + ' | ' + mBack147);
}

// ---- 148. v1.289.0 外部歌词「是否真的被采用」与同页页眉/谱面同源 ----
// midi_lyric_info 的第三个参数过去由网页按「歌词框非空」传入：贴一段还没
// 写对的文字（或注释）时一个字都解析不出来，谱面与页眉仍回退 MIDI 内置
// 歌词，提示栏却说「外部歌词优先，MIDI 内置歌词已让位」——同页三处打架
// （CLI 只在 lyricLines 非空时才打印让位说明）。新导出 external_lyric_active
// 与渲染同一入口（parseLyricsAuto）判定是否真会被采用：空 / 全空白 /
// 零解析 / 时间戳全越界都回 0；LRC 与 JSON 都解析出字才回 1。
{
  const kb = readFixture('karaoke.mid');
  mod._midi2jianpu_set_track(-1);
  mod._midi2jianpu_set_transpose(0);
  mod._midi2jianpu_set_quantize(1);
  mod._midi2jianpu_set_use_midi_lyrics(1);
  mod._midi2jianpu_set_use_pentatonic(1);
  mod._midi2jianpu_set_use_dynamics(1);
  mod._midi2jianpu_set_pickup(-1);
  mod._midi2jianpu_set_gong(-1, 99);
  mod._midi2jianpu_set_key_spelling(99);
  const strPtr148 = (s) => {
    const n = mod.lengthBytesUTF8(s) + 1;
    const p = mod._malloc(n);
    mod.stringToUTF8(s, p, n);
    return p;
  };
  const extActive148 = (text) => {
    if (typeof mod._midi2jianpu_external_lyric_active !== 'function') return null;
    const p = mod._malloc(kb.length);
    mod.HEAPU8.set(kb, p);
    const lp = strPtr148(text);
    const r = mod._midi2jianpu_external_lyric_active(p, kb.length, lp);
    mod._free(lp);
    mod._free(p);
    return r;
  };
  const midiHint148 = (flag) => {
    const p = mod._malloc(kb.length);
    mod.HEAPU8.set(kb, p);
    const ptr = mod._midi2jianpu_midi_lyric_info(p, kb.length, flag);
    const s = ptr ? mod.UTF8ToString(ptr) : '';
    mod._free(p);
    return s;
  };
  const html148 = (lyrics) => {
    const c = makeCaller(mod);
    c.setMidi(kb);
    c.setLyrics(lyrics);
    c.setTitle('外部歌词');
    return c.call('midi2jianpu_html', -1, 1) || '';
  };
  const words148 = (html) =>
    [...html.matchAll(/class='lyric'>([^<]*)</g)].map((m) => m[1]).join('');
  const meta148 = (html) => (html.match(/<div class="meta">(.*?)<\/div>/s) || [])[1] || '';

  check(extActive148('') === 0 && extActive148('   \n\t ') === 0,
    '空 / 全空白歌词：external_lyric_active 判 0（未采用）',
    String(extActive148('')) + '/' + String(extActive148('   \n\t ')));

  const garbage = '这不是歌词\n只是随便写的话';
  const allDropped = '[offset:999999999999]\n[00:00.10]你\n[00:00.60]好';
  check(extActive148(garbage) === 0 && extActive148(allDropped) === 0,
    '零解析文字与时间戳全越界的 LRC：external_lyric_active 判 0（谱面回退内置）',
    String(extActive148(garbage)) + '/' + String(extActive148(allDropped)));

  const hGarbage = html148(garbage);
  const mGarbage = meta148(hGarbage);
  const gExt = extActive148(garbage);
  const hintGarbage = midiHint148(gExt === null ? 1 : gExt);
  check(gExt === 0 && mGarbage.includes('歌词：MIDI 内置（5 音节）') &&
        hintGarbage.includes('此文件自带 5 个歌词音节（轨 1）') &&
        !hintGarbage.includes('已让位') &&
        words148(hGarbage) === '你好世界Hello',
    '贴零解析文字：页眉/谱面仍用内置歌词，提示栏不说「已让位」',
    hintGarbage + ' | ' + mGarbage + ' | ' + words148(hGarbage));
  check(midiHint148(1).includes('MIDI 内置歌词已让位'),
    '旧口径（非空即传 1）在零解析文字下仍说已让位（复现旧分叉供对照）',
    midiHint148(1));

  const lrc = '[00:00.10]你\n[00:00.60]好';
  const hLrc = html148(lrc);
  const mLrc = meta148(hLrc);
  const hintLrc = midiHint148(extActive148(lrc));
  check(extActive148(lrc) === 1 && mLrc.includes('歌词：外部 LRC') &&
        hintLrc.includes('MIDI 内置歌词已让位') && words148(hLrc) === '你好',
    '有效 LRC：external_lyric_active 判 1，页眉/提示/谱面一致用外部歌词',
    String(extActive148(lrc)) + ' | ' + mLrc + ' | ' + hintLrc + ' | ' + words148(hLrc));

  const jl = '[{"start_beat":1,"text":"你"},{"start_beat":2,"text":"好"}]';
  const hJson = html148(jl);
  const mJson = meta148(hJson);
  const hintJson = midiHint148(extActive148(jl));
  check(extActive148(jl) === 1 && mJson.includes('歌词：外部 JSON') &&
        hintJson.includes('MIDI 内置歌词已让位') && words148(hJson) === '你好',
    '有效 JSON：external_lyric_active 判 1，页眉按外部 JSON 标注',
    String(extActive148(jl)) + ' | ' + mJson + ' | ' + hintJson);

  const hDrop = html148(allDropped);
  const mDrop = meta148(hDrop);
  const dExt = extActive148(allDropped);
  const hintDrop = midiHint148(dExt === null ? 1 : dExt);
  check(dExt === 0 && mDrop.includes('歌词：MIDI 内置（5 音节）') &&
        !hintDrop.includes('已让位') && words148(hDrop) === '你好世界Hello',
    '时间戳全越界的 LRC：判定 0，页眉与谱面回退内置歌词且提示不说已让位',
    hintDrop + ' | ' + mDrop);
}

// ---- 149. v1.290.0 format 2 的「选回自动」是假建议 ----
// track_fmt2.mid 有两段独立序列：轨 0「SongA」无词，轨 1「SongB」有 8 个
// 内置音节。选轨 0 时提示栏过去说「把轨道选回「自动」才会用上」，但自动
// 仍只转第一段，谱面一个字都印不出来。普通文件（twolyrics.mid）的自动
// 模式确实会采用别的轨歌词，老建议必须逐字节保留。
{
  const fmt149 = readFixture('track_fmt2.mid');
  const two149 = readFixture('twolyrics.mid');
  const setup149 = (track) => {
    mod._midi2jianpu_set_track(track);
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_use_midi_lyrics(1);
    mod._midi2jianpu_set_use_pentatonic(1);
    mod._midi2jianpu_set_use_dynamics(1);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_gong(-1, 99);
    mod._midi2jianpu_set_key_spelling(99);
    mod._midi2jianpu_set_lyrics('');
  };
  const hint149 = (bytes, track) => {
    setup149(track);
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const ptr = mod._midi2jianpu_midi_lyric_info(p, bytes.length, 0);
    const s = ptr ? mod.UTF8ToString(ptr) : '';
    mod._free(p);
    return s;
  };
  const words149 = (bytes, track) => {
    setup149(track);
    const c = makeCaller(mod);
    c.setMidi(bytes);
    c.setLyrics('');
    c.setTitle('选段对账');
    const html = c.call('midi2jianpu_html', -1, 1) || '';
    return [...html.matchAll(/class='lyric'>([^<]*)</g)].map((m) => m[1]).join('');
  };

  const fmt0 = hint149(fmt149, 0);
  check(fmt0.includes('8 个音节在轨 1') && fmt0.includes('选到轨 1') &&
        !fmt0.includes('「自动」'),
    "format 2 选了没词的段：指到有词的那段，不再建议选回自动", fmt0);
  const fmtAuto = hint149(fmt149, -1);
  check(fmtAuto.includes('；这些词在另一段，选到轨 1') &&
        words149(fmt149, -1) === '',
    'format 2 自动模式也点明词不在当前段（谱面确实 0 字）', fmtAuto);
  const fmt1 = hint149(fmt149, 1);
  check(fmt1.includes('轨 1 自带 8 个歌词音节') &&
        fmt1.includes('挂上 4 字') && words149(fmt149, 1) === '乙乙乙乙',
    '选到有词的第二段：提示挂上数与谱面 4 字一致',
    fmt1 + ' | ' + words149(fmt149, 1));
  const fmt2 = hint149(fmt149, 2);
  check(fmt2.includes('选到轨 1') && !fmt2.includes('「自动」'),
    '越界轨也不把第二段的词说成不存在或改口自动', fmt2);
  const two0 = hint149(two149, 0);
  check(two0.includes('10 个音节在轨 1') && two0.includes('「自动」') &&
        !two0.includes('另一段') && words149(two149, 0) === '' &&
        words149(two149, -1) !== '',
    '普通文件保留「选回自动」：自动模式真的会用上别的轨歌词', two0);
  setup149(0);
  const pf = mod._malloc(fmt149.length);
  mod.HEAPU8.set(fmt149, pf);
  const extPtr = mod._midi2jianpu_midi_lyric_info(pf, fmt149.length, 1);
  const fmtExt = extPtr ? mod.UTF8ToString(extPtr) : '';
  mod._free(pf);
  setup149(-1);
  check(!fmtExt.includes('已让位') && !fmtExt.includes('选到轨 1') &&
        fmtExt.includes('8 个音节在轨 1'),
    'format 2 默认段没词时不谎报让位，也不给无效选段建议', fmtExt);
}

// ---- 150. v1.291.0 format 2 多歌词轨时提示标点叠成「，；」 ----
// v1.290.0 给自动模式补「这些词在另一段」时，在 droppedLyricNote() 已以
// 「，另 N 轨…」结尾之后又加了一个「，」，拼出「，；」。原 track_fmt2.mid
// 只有一条歌词轨，碰不到这半条支路；这里在它后面接第三MTrk（轨 2 自带 1
// 个歌词音节），让「忽略别轨」与「选段建议」同时出现在同一句提示里。
{
  const base150 = readFixture('track_fmt2.mid');
  const trk150 = [
    0x4D, 0x54, 0x72, 0x6B, 0, 0, 0, 20,
    0x00, 0xFF, 0x05, 0x03, 0xE4, 0xB8, 0x99,
    0x00, 0x90, 0x3C, 0x64,
    0x83, 0x60, 0x80, 0x3C, 0x00,
    0x00, 0xFF, 0x2F, 0x00,
  ];
  const fmt150 = new Uint8Array(base150.length + trk150.length);
  fmt150.set(base150);
  fmt150.set(trk150, base150.length);
  fmt150[10] = 0;
  fmt150[11] = 3;
  const setup150 = (track) => {
    mod._midi2jianpu_set_track(track);
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_use_midi_lyrics(1);
    mod._midi2jianpu_set_use_pentatonic(1);
    mod._midi2jianpu_set_use_dynamics(1);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_gong(-1, 99);
    mod._midi2jianpu_set_key_spelling(99);
    mod._midi2jianpu_set_lyrics('');
  };
  const hint150 = (bytes, track, ext) => {
    setup150(track);
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const ptr = mod._midi2jianpu_midi_lyric_info(p, bytes.length, ext || 0);
    const s = ptr ? mod.UTF8ToString(ptr) : '';
    mod._free(p);
    return s;
  };

  const auto150 = hint150(fmt150, -1);
  check(auto150.includes('8 个歌词音节（轨 1）') &&
        auto150.includes('另 1 轨的 1 个音节已忽略') &&
        !auto150.includes('，；'),
    'format 2 两条歌词轨：忽略说明与选段建议不拼出「，；」', auto150);
  check(auto150.includes('已忽略；这些词在另一段，选到轨 1') === true,
    '忽略说明后用单个「；」接选段建议', auto150);
  const track0150 = hint150(fmt150, 0);
  check(track0150.includes('选到轨 1') && !track0150.includes('「自动」'),
    '第三段也有词时，选第一段仍指到正确的那一段', track0150);
  const track1150 = hint150(fmt150, 1);
  check(track1150.includes('轨 1 自带 8 个歌词音节') &&
        track1150.includes('挂上 4 字'),
    '选到词最多的那一段：挂上数照旧报 4 字', track1150);
  const track2150 = hint150(fmt150, 2);
  check(track2150.includes('轨 2 自带 1 个歌词音节') &&
        track2150.includes('另 1 轨的 8 个音节不参与'),
    '第三MTrk 真被解析成一条独立歌词轨', track2150);
  const two150 = hint150(readFixture('twolyrics.mid'), -1);
  check(two150.includes('另 1 轨的 10 个音节已忽略') &&
        !two150.includes('这些词在另一段'),
    '普通双歌词轨文件不误报 format 2 的选段建议', two150);
  const ext150 = hint150(fmt150, -1, 1);
  check(!ext150.includes('已让位') && !ext150.includes('这些词在另一段'),
    '外部歌词在场且默认段没词时不给假建议、也不谎报让位', ext150);
}

// ---- 151. v1.292.0 关内置歌词时的事件数要看当前段，不看全曲 ----
// midiLyricHint() 的「已忽略 MIDI 内置歌词: N 个事件」过去直接数全曲解析
// 出来的 data.midiLyrics：选中轨 1 的 twolyrics.mid 会说 20，而 CLI
// --track 1 --no-midi-lyrics 只说 10；format 2 默认只转第一段 SongA（无词），
// 网页却把第二段 SongB 的 4 个事件说成「已忽略」，CLI 根本不印这句。
// 「忽略了几条」必须和 CLI 的 builtinLyricEvents 同一把尺子：当前选轨 /
// 当前 format 2 序列里、渲染开关清空前的原始 0x05 事件数。
{
  const two151 = readFixture('twolyrics.mid');
  const f2_151 = readFixture('track_fmt2.mid');
  const kara151 = readFixture('karaoke.mid');
  const hint151 = (bytes, track, useMidi, external) => {
    mod._midi2jianpu_set_track(track);
    mod._midi2jianpu_set_use_midi_lyrics(useMidi);
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_gong(-1, 99);
    mod._midi2jianpu_set_key_spelling(99);
    mod._midi2jianpu_set_lyrics('');
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const ptr = mod._midi2jianpu_midi_lyric_info(p, bytes.length, external || 0);
    const s = ptr ? mod.UTF8ToString(ptr) : '';
    mod._free(p);
    mod._midi2jianpu_set_use_midi_lyrics(1);
    mod._midi2jianpu_set_track(-1);
    return s;
  };
  const two1151 = hint151(two151, 1, 0);
  check(two1151 === '已忽略 MIDI 内置歌词: 10 个事件',
    '选中轨 1 时只数该轨的 10 个事件（旧版数全曲 20）', two1151);
  const twoAuto151 = hint151(two151, -1, 0);
  check(twoAuto151 === '已忽略 MIDI 内置歌词: 20 个事件',
    '默认全曲仍数 20 个事件，旧口径未被误改', twoAuto151);
  const kara151h = hint151(kara151, -1, 0);
  check(kara151h === '已忽略 MIDI 内置歌词: 9 个事件',
    '普通单歌词轨素材的 9 个事件照旧', kara151h);
  const f2Auto151 = hint151(f2_151, -1, 0);
  check(f2Auto151 === '',
    'format 2 默认段没词时不出这句，不说全曲没词/不数另一段的 4 条', f2Auto151);
  const f2One151 = hint151(f2_151, 1, 0);
  check(f2One151 === '已忽略 MIDI 内置歌词: 4 个事件',
    '选到有词的第二段才报 4 个事件（与 CLI --track 1 同源）', f2One151);
  const f2On151 = hint151(f2_151, -1, 1);
  check(f2On151.includes('此文件自带 8 个歌词音节') &&
        f2On151.includes('这些词在另一段'),
    '开回内置歌词时全曲定位提示保持原样，不受事件数口径改动影响', f2On151);
  const twoExt151 = hint151(two151, 1, 0, 1);
  check(twoExt151 === '已忽略 MIDI 内置歌词: 10 个事件' &&
        !twoExt151.includes('已让位'),
    '外部歌词在场且关内置歌词时，事件数同样按当前段算', twoExt151);
}

// ---- 152. v1.293.0 外部歌词让位提示要说当前渲染口径 ----
// midi_lyric_info 的 data 是全曲解析，旧版拿它判「外部歌词优先，MIDI 内置
// 歌词已让位」：format 2 默认只转第一段 SongA（无词），却把第二段 SongB 的
// 8 个音节说成被顶掉；--track 0 选中无词的轨时也把轨 1 的词说成已让位。
// CLI 的 externalLyricYieldHint(data) 只看当前解析结果，这两种情况一声不吭。
// 网页必须同一把尺子：当前渲染范围里有词被外部歌词顶掉才说这句。
{
  const f2_152 = readFixture('track_fmt2.mid');
  const leak152 = readFixture('track_leak.mid');
  const two152 = readFixture('twolyrics.mid');
  const hint152 = (bytes, track) => {
    mod._midi2jianpu_set_track(track);
    mod._midi2jianpu_set_use_midi_lyrics(1);
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_gong(-1, 99);
    mod._midi2jianpu_set_key_spelling(99);
    mod._midi2jianpu_set_lyrics('');
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const ln = mod.lengthBytesUTF8(sampleLrc) + 1;
    const lp = mod._malloc(ln);
    mod.stringToUTF8(sampleLrc, lp, ln);
    const ext = mod._midi2jianpu_external_lyric_active(p, bytes.length, lp);
    const ptr = mod._midi2jianpu_midi_lyric_info(p, bytes.length, ext);
    const s = ptr ? mod.UTF8ToString(ptr) : '';
    mod._free(lp); mod._free(p);
    mod._midi2jianpu_set_track(-1);
    return s;
  };
  const phrase152 = '外部歌词优先，MIDI 内置歌词已让位';
  const f2Auto152 = hint152(f2_152, -1);
  check(!f2Auto152.includes(phrase152) &&
        f2Auto152.includes('此文件自带 8 个歌词音节（轨 1）'),
    'format 2 默认段无词时不把另一段的音节说成已让位', f2Auto152);
  const f2Zero152 = hint152(f2_152, 0);
  check(!f2Zero152.includes(phrase152) &&
        f2Zero152.includes('轨 0 没有歌词') &&
        f2Zero152.includes('8 个音节在轨 1'),
    'format 2 选中无词段时只说词在哪，不说已让位', f2Zero152);
  const f2One152 = hint152(f2_152, 1);
  check(f2One152.includes(phrase152),
    '选到有词的第二段时让位说明照旧', f2One152);
  const leakZero152 = hint152(leak152, 0);
  check(!leakZero152.includes(phrase152) &&
        leakZero152.includes('16 个音节在轨 1'),
    '选中无词的轨时不把别轨的歌词说成已让位', leakZero152);
  const twoAuto152 = hint152(two152, -1);
  check(twoAuto152.includes(phrase152),
    '默认全曲有词时让位说明保持原样', twoAuto152);
}

// ---- 153. 只有元数据歌词事件时不能说成「此文件没有内置歌词」（v1.294.0）----
// CLI 在 main.cpp 里把「一条 0x05 都没有」与「有 0x05，但全是 @KMIDI /
// @TITLE / - / + / / 这些不可唱的元数据与延续前缀」分开说；网页提示过去
// 一律走 lyricSyllablesByTrack() 的空分支，把后者也报成「此文件没有内置
// 歌词」，用户据此去找一份根本不存在的 LRC。这里现场拼两份单轨 SMF：
// 一份塞 4 条不可唱事件，一份一条歌词都不写，验证两种「没有」分开。
{
  const vlq153 = (n) => {
    const b = [n & 0x7f];
    n >>= 7;
    while (n) { b.unshift((n & 0x7f) | 0x80); n >>= 7; }
    return b;
  };
  const meta153 = (kind, text) => {
    const bytes = Array.from(new TextEncoder().encode(text));
    return [0xff, kind].concat(vlq153(bytes.length), bytes);
  };
  const smf153 = (withMetaLyrics) => {
    let body = [0x00].concat(meta153(0x03, 'Conductor'),
                              [0x00, 0xff, 0x51, 0x03, 0x07, 0xa1, 0x20],
                              [0x00, 0xff, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08]);
    for (const [tick, text] of (withMetaLyrics
        ? [[0, '@KMIDI KARAOKE FILE'], [0, '@TITLE=DEMO'], [480, '-'], [960, '+']]
        : [])) {
      body = body.concat(vlq153(tick), meta153(0x05, text));
    }
    let tick = 0;
    for (const pitch of [60, 62, 64, 65]) {
      body = body.concat(vlq153(tick === 0 ? 0 : 0), [0x90, pitch, 0x5a]);
      body = body.concat(vlq153(480), [0x80, pitch, 0x00]);
      tick += 480;
    }
    body = body.concat(vlq153(0), [0xff, 0x2f, 0x00]);
    const chunk = new Uint8Array(8 + body.length);
    chunk.set([0x4d, 0x54, 0x72, 0x6b], 0);
    new DataView(chunk.buffer).setUint32(4, body.length);
    chunk.set(body, 8);
    const all = new Uint8Array(14 + chunk.length);
    all.set([0x4d, 0x54, 0x68, 0x64], 0);
    const hv = new DataView(all.buffer, 4, 10);
    hv.setUint32(0, 6); hv.setUint16(4, 1); hv.setUint16(6, 1); hv.setUint16(8, 480);
    all.set(chunk, 14);
    return all;
  };
  const hint153 = (bytes, ext) => {
    mod._midi2jianpu_set_track(-1);
    mod._midi2jianpu_set_use_midi_lyrics(1);
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_gong(-1, 99);
    mod._midi2jianpu_set_key_spelling(99);
    mod._midi2jianpu_set_lyrics('');
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod.UTF8ToString(mod._midi2jianpu_midi_lyric_info(p, bytes.length, ext));
    mod._free(p);
    return s;
  };
  const metaOnly153 = smf153(true);
  const bare153 = smf153(false);
  const metaHint153 = hint153(metaOnly153, 0);
  check(metaHint153.includes('MIDI 内置歌词: 4 条事件里没有可唱音节') &&
        metaHint153.includes('元数据与延续符不计'),
    '只有元数据歌词事件时点明事件数与成因', metaHint153);
  check(!metaHint153.includes('此文件没有内置歌词'),
    '有 0x05 事件时不再谎称文件没有内置歌词', metaHint153);
  check(hint153(metaOnly153, 1) === metaHint153,
    '外部歌词在场时仍如实报不可唱事件，不谎报让位');
  check(hint153(bare153, 0) === '此文件没有内置歌词',
    '真的一条歌词事件都没有时保持原文案');
}

// ---- 154. 「无可唱音节」条数按当前渲染口径，不报全曲（v1.295.0）----
// v1.294 的这条提示数的是全曲 0x05 事件；CLI 的 builtinLyricEvents 是
// 按轨 / format 2 当前段过滤后的数。多轨文件选轨 0/1 时 CLI 报 2/3 条，
// 网页若数全曲就一律报 5 条；format 2 默认只转第一段时报全曲更错。
{
  const vlq154 = (n) => {
    const b = [n & 0x7f];
    n >>= 7;
    while (n) { b.unshift((n & 0x7f) | 0x80); n >>= 7; }
    return b;
  };
  const meta154 = (kind, text) => {
    const bytes = Array.from(new TextEncoder().encode(text));
    return [0xff, kind].concat(vlq154(bytes.length), bytes);
  };
  const track154 = (name, pitches, lyricTexts) => {
    let body = [0x00].concat(meta154(0x03, name));
    let t = 0;
    for (const [tick, text] of lyricTexts)
      body = body.concat(vlq154(tick - t), meta154(0x05, text)), t = tick;
    t = 0;
    for (const pitch of pitches) {
      body = body.concat(vlq154(t), [0x90, pitch, 0x5a]);
      body = body.concat(vlq154(480), [0x80, pitch, 0x00]);
      t = 0;
    }
    body = body.concat(vlq154(0), [0xff, 0x2f, 0x00]);
    const chunk = new Uint8Array(8 + body.length);
    chunk.set([0x4d, 0x54, 0x72, 0x6b], 0);
    new DataView(chunk.buffer).setUint32(4, body.length);
    chunk.set(body, 8);
    return chunk;
  };
  const smf154 = (format, tracks) => {
    const chunks = tracks.reduce((a, t) => a.concat(Array.from(t)), []);
    const all = new Uint8Array(14 + chunks.length);
    all.set([0x4d, 0x54, 0x68, 0x64], 0);
    const hv = new DataView(all.buffer, 4, 10);
    hv.setUint32(0, 6); hv.setUint16(4, format);
    hv.setUint16(6, tracks.length); hv.setUint16(8, 480);
    all.set(chunks, 14);
    return all;
  };
  const hint154 = (bytes, track) => {
    mod._midi2jianpu_set_track(track);
    mod._midi2jianpu_set_use_midi_lyrics(1);
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_lyrics('');
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod.UTF8ToString(mod._midi2jianpu_midi_lyric_info(p, bytes.length, 0));
    mod._free(p);
    return s;
  };
  const metaOnly = [[0, '@KMIDI KARAOKE FILE'], [480, '-']];
  const metaMore = [[0, '@KMIDI KARAOKE FILE'], [480, '@TITLE=X'], [960, '+']];
  // format 1 多轨：轨 0 两条、轨 1 三条不可唱事件，全曲 5 条
  const f1 = smf154(1, [track154('V0', [60, 62, 64, 65], metaOnly),
                        track154('V1', [67, 69, 71, 72], metaMore)]);
  check(hint154(f1, 0).includes('MIDI 内置歌词: 2 条事件里没有可唱音节'),
    'format 1 选轨 0 报该轨 2 条而非全曲 5 条', hint154(f1, 0));
  check(hint154(f1, 1).includes('MIDI 内置歌词: 3 条事件里没有可唱音节'),
    'format 1 选轨 1 报该轨 3 条而非全曲 5 条', hint154(f1, 1));
  check(hint154(f1, -1).includes('MIDI 内置歌词: 5 条事件里没有可唱音节'),
    'format 1 自动模式仍报全曲 5 条', hint154(f1, -1));
  // format 2 两段：默认只转第一段 2 条，选第二段 3 条
  const f2 = smf154(2, [track154('SongA', [60, 62, 64, 65], metaOnly),
                        track154('SongB', [67, 69, 71, 72], metaMore)]);
  check(hint154(f2, -1).includes('MIDI 内置歌词: 2 条事件里没有可唱音节'),
    'format 2 默认只转第一段报 2 条而非全曲 5 条', hint154(f2, -1));
  check(hint154(f2, 1).includes('MIDI 内置歌词: 3 条事件里没有可唱音节'),
    'format 2 选第二段报 3 条', hint154(f2, 1));
  mod._midi2jianpu_set_track(-1);
}

// ---- 155. 当前范围无 0x05 事件时不能谎称「此文件没有内置歌词」（v1.296.0）----
// v1.295 让「N 条不可唱事件」按渲染口径数，但 N=0 时仍回到「此文件没有
// 内置歌词」。文件别处有不可唱事件、当前轨 / format 2 当前段一条都没有时，
// CLI 的 builtinLyricEvents==0 一声不吭；网页那句话把别处的事件说成不存在。
{
  const vlq155 = (n) => {
    const b = [n & 0x7f];
    n >>= 7;
    while (n) { b.unshift((n & 0x7f) | 0x80); n >>= 7; }
    return b;
  };
  const meta155 = (kind, text) => {
    const bytes = Array.from(new TextEncoder().encode(text));
    return [0xff, kind].concat(vlq155(bytes.length), bytes);
  };
  const track155 = (name, lyricTexts) => {
    let body = [0x00].concat(meta155(0x03, name));
    let t = 0;
    for (const [tick, text] of lyricTexts)
      body = body.concat(vlq155(tick - t), meta155(0x05, text)), t = tick;
    t = 0;
    for (const pitch of [60, 62, 64, 65]) {
      body = body.concat(vlq155(t), [0x90, pitch, 0x5a]);
      body = body.concat(vlq155(480), [0x80, pitch, 0x00]);
      t = 0;
    }
    body = body.concat(vlq155(0), [0xff, 0x2f, 0x00]);
    const chunk = new Uint8Array(8 + body.length);
    chunk.set([0x4d, 0x54, 0x72, 0x6b], 0);
    new DataView(chunk.buffer).setUint32(4, body.length);
    chunk.set(body, 8);
    return chunk;
  };
  const smf155 = (format, tracks) => {
    const chunks = tracks.reduce((a, t) => a.concat(Array.from(t)), []);
    const all = new Uint8Array(14 + chunks.length);
    all.set([0x4d, 0x54, 0x68, 0x64], 0);
    const hv = new DataView(all.buffer, 4, 10);
    hv.setUint32(0, 6); hv.setUint16(4, format);
    hv.setUint16(6, tracks.length); hv.setUint16(8, 480);
    all.set(chunks, 14);
    return all;
  };
  const hint155 = (bytes, track, ext = 0) => {
    mod._midi2jianpu_set_track(track);
    mod._midi2jianpu_set_use_midi_lyrics(1);
    mod._midi2jianpu_set_transpose(0);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_pickup(-1);
    mod._midi2jianpu_set_gong(-1, 99);
    mod._midi2jianpu_set_key_spelling(99);
    mod._midi2jianpu_set_lyrics('');
    const p = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, p);
    const s = mod.UTF8ToString(mod._midi2jianpu_midi_lyric_info(p, bytes.length, ext));
    mod._free(p);
    return s;
  };
  const metaOnly155 = [[0, '@KMIDI KARAOKE FILE'], [480, '-']];
  const metaMore155 = [[0, '@KMIDI KARAOKE FILE'], [480, '@TITLE=X'], [960, '+']];
  // format 1：轨 0/1 有不可唱事件，轨 2 一条都没有
  const f1 = smf155(1, [track155('V0', metaOnly155),
                        track155('V1', metaMore155),
                        track155('V2', [])]);
  check(hint155(f1, 2) === '',
    '选到无歌词事件的轨时不谎称「此文件没有内置歌词」', hint155(f1, 2));
  check(hint155(f1, 2, 1) === '',
    '外部歌词在场时同样不谎报「没有歌词」或让位', hint155(f1, 2, 1));
  check(hint155(f1, -1).includes('5 条事件里没有可唱音节'),
    '自动模式仍按全曲如实报 5 条不可唱事件', hint155(f1, -1));
  // format 2：默认只转第一段，而不可唱事件全写在第二段
  const f2 = smf155(2, [track155('SongA', []), track155('SongB', metaMore155)]);
  check(hint155(f2, -1) === '',
    'format 2 默认段无事件时不拿另一段的事件下结论', hint155(f2, -1));
  check(hint155(f2, 1).includes('3 条事件里没有可唱音节'),
    '选到有不可唱事件的第二段仍照报 3 条', hint155(f2, 1));
  mod._midi2jianpu_set_track(-1);
}

// ---- 156. 空轨提示的「旋律在哪条轨」必须按整份 format 2 算（v1.297.0）----
// 选到没有旋律音符的轨时，WASM 的 emptyTrackNote 重新解析全曲。format 2 的
// 各 MTrk 是独立序列：keepAllFormat2=false 只留第一段（轨 1，3 音），把
// 真正音符最多的轨 2（8 音）丢掉，提示错指到轨 1；CLI 走 true 与
// --list-tracks 一致。这组把三端同一句提示钉在同一把尺子上。
{
  const vlq156 = (n) => {
    const b = [n & 0x7f];
    n >>= 7;
    while (n) { b.unshift((n & 0x7f) | 0x80); n >>= 7; }
    return b;
  };
  const name156 = (text) => {
    const bytes = Array.from(new TextEncoder().encode(text));
    return [0x00, 0xff, 0x03].concat(vlq156(bytes.length), bytes);
  };
  // 一条轨：n 个音，每音 240 tick 间隔；n=0 时只有轨名 + end
  const track156 = (name, n) => {
    let body = name156(name);
    let t = 0;
    for (let i = 0; i < n; i++) {
      body = body.concat(vlq156(t), [0x90, 60 + i, 0x5a]);
      body = body.concat(vlq156(240), [0x80, 60 + i, 0x00]);
      t = 240;
    }
    body = body.concat(vlq156(0), [0xff, 0x2f, 0x00]);
    const chunk = new Uint8Array(8 + body.length);
    chunk.set([0x4d, 0x54, 0x72, 0x6b], 0);
    new DataView(chunk.buffer).setUint32(4, body.length);
    chunk.set(body, 8);
    return chunk;
  };
  const smf156 = (tracks) => {
    const chunks = tracks.reduce((a, t) => a.concat(Array.from(t)), []);
    const all = new Uint8Array(14 + chunks.length);
    all.set([0x4d, 0x54, 0x68, 0x64], 0);
    const hv = new DataView(all.buffer, 4, 10);
    hv.setUint32(0, 6); hv.setUint16(4, 2);
    hv.setUint16(6, tracks.length); hv.setUint16(8, 480);
    all.set(chunks, 14);
    return all;
  };
  // 三段 format 2：轨 0 空、轨 1 三音、轨 2 八音
  const f2 = smf156([track156('Empty', 0), track156('Seg1', 3), track156('Seg2', 8)]);
  const parse156 = (track) => {
    mod._midi2jianpu_set_track(track);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_pickup(-1);
    const p = mod._malloc(f2.length);
    mod.HEAPU8.set(f2, p);
    const s = mod.UTF8ToString(mod._midi2jianpu_parse(p, f2.length, -1, 1));
    mod._free(p);
    return s;
  };
  const hint0 = parse156(0);
  check(hint0.includes('旋律在轨 2（8 音）'),
    '空轨提示按整份 format 2 指出音符最多的轨 2', hint0);
  check(!hint0.includes('旋律在轨 1（3 音）'),
    '不再把只留首段得到的轨 1 当成旋律所在', hint0);
  const hint1 = parse156(1);
  check(hint1.includes('(3 音符)') || hint1.includes('3 音符'),
    '选到真有 3 音的段仍正常出谱，空轨提示不误伤', hint1.slice(0, 80));
  mod._midi2jianpu_set_track(-1);
}

// ---- 157. 当前轨只有不可唱歌词事件时不能谎称「没有歌词」（v1.298.0）----
// 轨 0 有 5 个可唱音节、轨 1 只有 @KMIDI / - / _ 三条不可唱事件。CLI 选轨 1
// 报「3 条事件里没有可唱音节」；旧网页拿全曲音节表判断，轨 1 的 mine==0
// 就说「轨 1 没有歌词；文件的 5 个音节在轨 0，把轨道选回自动才会用上」——
// 照做也印不出那三条事件。这组把「当前渲染范围有没有可唱音节」钉在渲染口径上。
{
  const vlq157 = (n) => {
    const b = [n & 0x7f];
    n >>= 7;
    while (n) { b.unshift((n & 0x7f) | 0x80); n >>= 7; }
    return b;
  };
  const meta157 = (type, text) => {
    const bytes = Array.from(new TextEncoder().encode(text));
    return [0xff, type].concat(vlq157(bytes.length), bytes);
  };
  const track157 = (name, lyrics) => {
    const evs = [[0, 0, meta157(0x03, name)]];
    for (const [pitch, start, dur] of [[60, 0, 200], [62, 480, 200], [64, 960, 200]]) {
      evs.push([start, 1, [0x90, pitch, 100]]);
      evs.push([start + dur, 0, [0x80, pitch, 0]]);
    }
    for (const [tick, text] of lyrics) evs.push([tick, 2, meta157(0x05, text)]);
    evs.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    let body = [], prev = 0;
    for (const [tick, , raw] of evs) { body = body.concat(vlq157(tick - prev), raw); prev = tick; }
    body = body.concat(vlq157(0), [0xff, 0x2f, 0x00]);
    const chunk = new Uint8Array(8 + body.length);
    chunk.set([0x4d, 0x54, 0x72, 0x6b], 0);
    new DataView(chunk.buffer).setUint32(4, body.length);
    chunk.set(body, 8);
    return chunk;
  };
  const smf157 = (tracks) => {
    const chunks = tracks.reduce((a, t) => a.concat(Array.from(t)), []);
    const all = new Uint8Array(14 + chunks.length);
    all.set([0x4d, 0x54, 0x68, 0x64], 0);
    const hv = new DataView(all.buffer, 4, 10);
    hv.setUint32(0, 6); hv.setUint16(4, 1);
    hv.setUint16(6, tracks.length); hv.setUint16(8, 480);
    all.set(chunks, 14);
    return all;
  };
  const f1 = smf157([
    track157('Vocal', [[0, '春江花月夜']]),
    track157('Meta', [[0, '@KMIDI'], [480, '-'], [960, '_']]),
  ]);
  const hint157 = (track) => {
    mod._midi2jianpu_set_track(track);
    mod._midi2jianpu_set_use_midi_lyrics(1);
    mod._midi2jianpu_set_quantize(1);
    mod._midi2jianpu_set_pickup(-1);
    const p = mod._malloc(f1.length);
    mod.HEAPU8.set(f1, p);
    const s = mod.UTF8ToString(mod._midi2jianpu_midi_lyric_info(p, f1.length, 0));
    mod._free(p);
    return s;
  };
  check(hint157(-1).includes('此文件自带 5 个歌词音节（轨 0）'),
    '自动模式仍按全曲点明词所在的轨 0', hint157(-1));
  check(hint157(0).includes('轨 0 自带 5 个歌词音节'),
    '选到真有词的轨 0 仍如实报音节数', hint157(0));
  const hMeta = hint157(1);
  check(hMeta.includes('3 条事件里没有可唱音节'),
    '选到只有不可唱事件的轨 1 按 CLI 报事件数与成因', hMeta);
  check(!hMeta.includes('轨 1 没有歌词'),
    '不再把「只有不可唱事件」谎报成「没有歌词」', hMeta);
  mod._midi2jianpu_set_track(-1);
}

// ---- 158. SVG 五线谱导出与 CLI 同源（v1.299.0）----
// 网页按钮直接调这个导出；它必须吃与 MusicXML 同一条渲染链，不能出现
// 「下载的 XML 有词 / SVG 没词」这种同页自相矛盾。
{
  c.setMidi(sampleMidi);
  c.setLyrics('');
  c.setUseMidiLyrics(1);
  const svg158 = c.call('midi2jianpu_staff_svg', -1, 1);
  check(typeof svg158 === 'string' && svg158.includes('<svg xmlns='),
    'WASM 导出完整 SVG 五线谱', (svg158 || '').slice(0, 120));
  check(svg158 && svg158.includes('class="notehead"') &&
        svg158.includes('class="staff"'),
    'SVG 含符头与五行谱线', (svg158 || '').slice(0, 120));
  check(svg158 && !svg158.includes('<error>') && !svg158.includes('<script'),
    'SVG 无错误节点、无脚本');
  check(svg158 === c.call('midi2jianpu_staff_svg', -1, 1),
    '两次导出逐字节同（无时间戳 / 无随机量）');
  // v1.300.0：谱号只在每行首小节画；早先每小节重复画，谱号数会等于
  // 小节数。这里数 measureno（每小节一个）作独立尺子，不依赖行数假设。
  const clef158 = (svg158.match(/class="clef"/g) || []).length;
  const bars158 = (svg158.match(/class="measureno"/g) || []).length;
  check(clef158 > 0 && bars158 > 0 && clef158 < bars158,
    '谱号数小于小节数（按行首画，不是每小节重复）',
    `clef=${clef158} bars=${bars158}`);
  // v1.301.0：符干方向不能整体反向。早先 97% 符干画反，方向几乎全同向。
  // 这里从 SVG 自身的 stem y1/y2 数上下方向，两种方向都存在才算对。
  let down159 = 0, up159 = 0;
  for (const mm of svg158.matchAll(/<line class="stem"[^>]*y1="(\d+)"[^>]*y2="(\d+)"/g)) {
    const ya = +mm[1], yb = +mm[2];
    if (yb > ya) down159++; else if (yb < ya) up159++;
  }
  check(down159 > 0 && up159 > 0,
    '符干上下方向都有（非整体反向）', `down=${down159} up=${up159}`);
  // v1.302.0：<staff> 是 XML 子元素不是属性，早先按属性读恒取 1，
  // 把大谱表下行谱画到 treble 位置。用键盘大谱表素材钉住：下行谱
  // C2 的符头必须落在 bass 映射的 cy=184，而不是误读的 180。
  const grandPath = path.join(FIXTURES, 'grand_staff.mid');
  if (existsSync(grandPath)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(grandPath)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgG = g.call('midi2jianpu_staff_svg', -1, 1);
    const cyG = [...svgG.matchAll(/<ellipse class="notehead"[^>]*cy="(\d+)"/g)]
      .map(m => +m[1]);
    check(cyG.includes(184) && !cyG.includes(180),
      '大谱表下行谱 C2 落在 bass 位置 cy=184（<staff>子元素被正确读取）',
      `has184=${cyG.includes(184)} has180=${cyG.includes(180)}`);
  }
  // v1.303.0：休止符没有音高，早先按默认 step=""/octave=4 走音高映射，
  // 高低音谱表的休止符全落到两谱表之间的空档（旧值 107/197/186）。
  // bend_octave.mid 有 treble + bass 两谱表，修后休止符各自落在本谱表内，
  // 两谱表空档里一个都不许有。谱线 y 随 #140 系统顶抬升而下移，故按产物
  // 实际谱线切带，不再写死 100/210。
  const restPath = path.join(FIXTURES, 'bend_octave.mid');
  if (existsSync(restPath)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(restPath)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgR = g.call('midi2jianpu_staff_svg', -1, 1);
    const ry = [...svgR.matchAll(/<path class="rest" d="M\d+ (\d+)/g)]
      .map(m => +m[1]);
    const sy = [...new Set([...svgR.matchAll(
      /<line class="staff" x1="150" y1="(\d+)"/g)].map(m => +m[1]))].sort((a, b) => a - b);
    const bands = [];
    for (const y of sy) {
      if (bands.length && y - bands[bands.length - 1][1] === 10)
        bands[bands.length - 1][1] = y;
      else bands.push([y, y]);
    }
    check(bands.length >= 2 && ry.length > 0 &&
          ry.every(y => bands.some(b => y >= b[0] - 8 && y <= b[1] + 8)),
      '休止符落在本谱表内，不在两谱表空档（随谱号翻转已修）',
      `restY=${ry.join(',')} bands=${bands.map(b => b.join('..')).join(',')}`);
  }
  // v1.307.0：休止符几何重钉（#119）——线从下往上数，全休止符挂第 4 线
  // （sy+10=70）下方，矩形 70..77 → path y=70；二分休止符坐第 3 线（sy+20=80）
  // 上方，矩形 73..80 → path y=73。v1.304 曾误挂到第二间（path y=82/82）。
  // longbar.mid 的休止符依次是 whole / whole / half，且两个 whole 带附点。
  const wholePath = path.join(FIXTURES, 'longbar.mid');
  if (existsSync(wholePath)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(wholePath)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgW = g.call('midi2jianpu_staff_svg', -1, 1);
    const wy = [...svgW.matchAll(/<path class="rest" d="M\d+ (\d+)/g)]
      .map(m => +m[1]);
    check(wy.length >= 3 && wy[0] === 70 && wy[1] === 70 && wy[2] === 73,
      '全休止符挂第 4 线下方（70/70）、二分坐第 3 线上方（73），不是旧版 82/77',
      `restY=${wy.join(',')}`);
    const wd = [...svgW.matchAll(/<circle class="dot" cx="\d+" cy="(\d+)"/g)]
      .map(m => +m[1]);
    check(wd.length === 2 && wd.every(y => y === 75),
      '带附点的全休止符补出附点并落在第三间（75/75）',
      `dotY=${wd.join(',')}`);
  }
  // v1.307.0：附点整族补判据——带附点的休止符此前完全不画点，音符附点固定
  // y-3 不在间里。html_dots.mid 有 17 个 <dot/>（含 1 个附点休止符）；
  // SVG 附点数须等于 XML，且全部落在间里（sy=60，间中心 y ≡ 5 mod 10）。
  const dotPath = path.join(FIXTURES, 'html_dots.mid');
  if (existsSync(dotPath)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(dotPath)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const dxml = g.call('midi2jianpu_musicxml', -1, 1) || '';
    const svgD = g.call('midi2jianpu_staff_svg', -1, 1);
    const expDots = (dxml.match(/<dot\/>/g) || []).length;
    const dots = [...svgD.matchAll(/<circle class="dot" cx="(\d+)" cy="(-?\d+)"/g)]
      .map(m => ({ cx: +m[1], cy: +m[2] }));
    check(expDots === 17 && dots.length === expDots,
      '附点总数等于 XML <dot/>（含附点休止符，不再丢点）',
      `xml=${expDots} svg=${dots.length}`);
    check(dots.length > 0 &&
      dots.every(d => (((d.cy % 10) + 10) % 10) === 5),
      '附点全部落在间里（sy=60，间中心 y ≡ 5 mod 10），不压线',
      `dotY=${dots.map(d => d.cy).join(',')}`);
  }
  // v1.305.0：调号按本谱表线间落位，不能按 i%3 排螺旋（3 个降号第 2 个
  // 就掉出谱表底线），低音谱表也不能照搬高音位置。modulation.mid 两条轨
  // 各 2 升 + 1 降：treble 升 405/420、bass 升 565/580、treble 降 765、bass 降 925。
  const keyPath = path.join(FIXTURES, 'modulation.mid');
  if (existsSync(keyPath)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(keyPath)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgK = g.call('midi2jianpu_staff_svg', -1, 1);
    const ky = [...svgK.matchAll(/<text class="keysig"[^>]*y="(\d+)"[^>]*>([#b])<\/text>/g)]
      .map(m => `${m[1]}${m[2]}`);
    check(ky.length === 6 && ky.join(',') === '405#,420#,565#,580#,765b,925b',
      '调号按高音/低音谱表线间落位（非螺旋乱排）',
      `keys=${ky.join(',')}`);
  }
  // v1.306.0：加线只画到符头压住的加线为止。absurd_meter.mid 第一小节
  // C5/C4/D4/E4/F4 里 D4 悬在底线下第一间，旧版用 y+5 余量多画一条 y=110
  // 的假加线（C4 自身的 y=110 是真的），全曲加线从 2 条回到 1 条。
  const ledgerPath = path.join(FIXTURES, 'absurd_meter.mid');
  if (existsSync(ledgerPath)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(ledgerPath)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgL = g.call('midi2jianpu_staff_svg', -1, 1);
    const ly = [...svgL.matchAll(/<line class="ledger"[^>]*y1="(-?\d+)"/g)]
      .map(m => +m[1]);
    check(ly.length === 1 && ly[0] === 110,
      '加线只画到符头压住的加线（D4 不再多画假加线，仅 C4 一条 y=110）',
      `ledgerY=${ly.join(',')}`);
  }
}

// ---- v1.308.0：演奏法记号符号化（#120）----
// 旧版把 MusicXML 元素名当文字印出（写着 staccatissimo）且单字段覆盖。
// expression.mid 的 7 处记号：staccatissimo 1 / staccato 1 / accent 4 /
// trill-mark 1。WASM 导出与 CLI 同源，逐项核 data-mark 与图形形态。
{
  const articPath = path.join(FIXTURES, 'expression.mid');
  if (existsSync(articPath)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(articPath)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgA = g.call('midi2jianpu_staff_svg', -1, 1);
    const marks = [...svgA.matchAll(/class="artic" data-mark="([^"]+)"/g)].map(m => m[1]);
    check(marks.length === 7 && marks.filter(x => x === 'staccatissimo').length === 1
          && marks.filter(x => x === 'staccato').length === 1
          && marks.filter(x => x === 'accent').length === 4
          && marks.filter(x => x === 'trill-mark').length === 1,
      'WASM SVG 的 7 处演奏法记号都带 data-mark 且各类齐全', marks.join(','));
    check(!/>staccatissimo<\/text>/.test(svgA) && !/>accent<\/text>/.test(svgA)
          && !/>staccato<\/text>/.test(svgA) && />tr<\/text>/.test(svgA),
      'WASM SVG 不把英文元素名当文字印出，颤音写 tr');
    const poly = (svgA.match(/<polygon class="artic" data-mark="staccatissimo"/g) || []).length;
    const line = (svgA.match(/<polyline class="artic" data-mark="accent"/g) || []).length;
    const circ = (svgA.match(/<circle class="artic" data-mark="staccato"/g) || []).length;
    check(poly === 1 && line === 4 && circ === 1,
      'WASM SVG 的记号形态与种类匹配（1 楔形 + 4 折线 + 1 圆点）',
      `poly=${poly} line=${line} circle=${circ}`);
  }
}

// ---- v1.309.0：符尾（#121）----
// 旧版只画符干不画符尾。expression.mid 有 2 颗无梁短音（十六分 1 颗两条、
// 八分 1 颗一条），WASM 与 CLI 同源，逐项核 data-flags / data-type / 子段数。
{
  const flagPath = path.join(FIXTURES, 'expression.mid');
  if (existsSync(flagPath)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(flagPath)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgF = g.call('midi2jianpu_staff_svg', -1, 1);
    const tags = [...svgF.matchAll(/<path class="flag" data-flags="(\d+)" data-type="([^"]+)" d="([^"]*)"\/>/g)];
    const barsF = tags.reduce((n, m) => n + (m[3].match(/M/g) || []).length, 0);
    check(tags.length === 2 && barsF === 3
          && tags.some(m => m[1] === '1' && m[2] === 'eighth')
          && tags.some(m => m[1] === '2' && m[2] === '16th'),
      'WASM SVG 的 2 颗无梁短音挂符尾共 3 条（八分 1 + 十六分 2）',
      `flags=${tags.length} bars=${barsF}`);
    check(tags.length > 0 && tags.every(m => /q12 (?:5|-5) 7 (?:13|-13)/.test(m[3])),
      'WASM SVG 符尾一律朝符干右侧、朝符头方向弯');
    check(!/class="flag"[^>]*data-type="quarter"/.test(svgF)
          && (svgF.match(/<path class="flag"/g) || []).length === 2,
      'WASM SVG 四分音符与连梁音不挂符尾');
  }
}

// ---- v1.310.0：连音线（#122）----
// 旧版固定画在符头上方 y-20、控制点只按起音 y1-36。karaoke.mid 3 条（起音
// 都带歌词 → 上方）、meter.mid 2 条，WASM 与 CLI 同源，逐条核弧顶坐标。
{
  const slurPath = path.join(FIXTURES, 'karaoke.mid');
  if (existsSync(slurPath)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(slurPath)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgS = g.call('midi2jianpu_staff_svg', -1, 1);
    const slurD = [...svgS.matchAll(/<path class="slur" d="([^"]+)"/g)].map(m => m[1]);
    check(slurD.length === 3 && slurD[0] === 'M246 90 Q258 69 271 85'
          && slurD[1] === 'M296 80 Q308 59 321 75'
          && slurD[2] === 'M506 60 Q518 39 531 55',
      'WASM SVG 的 3 条连音线弧顶按两端更低侧外移 16px（不再固定起音 y-36）',
      slurD.join(' | '));
    check(!/Q258 74|Q308 64|Q518 44/.test(svgS),
      'WASM SVG 不再出现旧版固定控制点 y=起音 y-36 的连音线');
  }
  const meterPath = path.join(FIXTURES, 'meter.mid');
  if (existsSync(meterPath)) {
    const g2 = makeCaller(mod);
    g2.setMidi(new Uint8Array(readFileSync(meterPath)));
    g2.setLyrics('');
    g2.setUseMidiLyrics(1);
    const svgS2 = g2.call('midi2jianpu_staff_svg', -1, 1);
    const slurD2 = [...svgS2.matchAll(/<path class="slur" d="([^"]+)"/g)].map(m => m[1]);
    check(slurD2.length === 2 && slurD2[0] === 'M246 90 Q258 74 271 90'
          && slurD2[1] === 'M666 80 Q682 59 699 75',
      'WASM SVG 的 meter.mid 两条连音线：等高保持对称、不等高弧顶按止音抬高',
      slurD2.join(' | '));
  }
}

// ---- v1.311.0：延音线（#123）----
// 旧版固定画在符头上方 y-14、按 voice 单键且每换谱行清空。sample.mid 有
// 1 对符干朝上（C4）的跨小节延音线，应落下方；long_tie.mid 3 对里有 2 段
// 跨谱行，旧版换行只剩 nx-24 幽灵弧，新版行末与下行各续一段。
{
  const tieSample = path.join(FIXTURES, 'sample.mid');
  if (existsSync(tieSample)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(tieSample)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgT = g.call('midi2jianpu_staff_svg', -1, 1);
    const tieD = [...svgT.matchAll(/<path class="tie" d="([^"]+)"/g)].map(m => m[1]);
    check(tieD.length === 2 && tieD[0] === 'M321 399 Q388 413 456 399'
          && tieD[1] === 'M506 336 Q586 322 666 336',
      'WASM SVG 延音线按符干对侧落下方 14px、弧顶再外移 14px（不再固定上方）',
      tieD.join(' | '));
    check(!svgT.includes('M321 371 Q388 357 456 371'),
      'WASM SVG 不再出现旧版一律画上方的延音线路径');
  }
  const tieLong = path.join(FIXTURES, 'long_tie.mid');
  if (existsSync(tieLong)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(tieLong)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgT2 = g.call('midi2jianpu_staff_svg', -1, 1);
    const tieD2 = [...svgT2.matchAll(/<path class="tie" d="([^"]+)"/g)].map(m => m[1]);
    check(tieD2.length === 5
          && tieD2[0] === 'M876 114 Q927 128 978 114'
          && tieD2[1] === 'M234 454 Q240 468 246 454',
      'WASM SVG 跨谱行延音线在行末与下一行各画一段续接（3 对 + 2 续接 = 5 段）',
      tieD2.join(' | '));
    check(!svgT2.includes('M222 426 Q234 412 246 426'),
      'WASM SVG 不再出现旧版换行清空后的 nx-24 幽灵弧');
  }
}

// ---- v1.312.0：连梁（#124）----
// 旧版每个 <beam> 画一条固定 22px 水平短线：beam_levels 85 个元素 → 85 条；
// 新版按 (staff, voice) 成组，主梁横跨整组、次梁向符头偏 8px、钩形梁向组内伸。
{
  const beamLevels = path.join(FIXTURES, 'beam_levels.mid');
  if (existsSync(beamLevels)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(beamLevels)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgB = g.call('midi2jianpu_staff_svg', -1, 1);
    const bLines = [...svgB.matchAll(/<line class="beam"[^>]*>/g)].map(m => m[0]);
    check(bLines.length === 31
          && bLines[0].includes('data-level="1" data-role="run" x1="240" y1="74" x2="258" y2="69"')
          && bLines[1].includes('data-level="2" data-role="run" x1="240" y1="82" x2="258" y2="77"'),
      'WASM SVG 连梁成组：85 个 <beam> 归并成 31 段，次梁向符头偏 8px',
      bLines.slice(0, 2).join(' | '));
    check(!svgB.includes('x1="246" y1="76" x2="268"'),
      'WASM SVG 不再出现旧版 22px 固定水平短线');
  }
  const beamHooks = path.join(FIXTURES, 'beam_hooks.mid');
  if (existsSync(beamHooks)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(beamHooks)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgH = g.call('midi2jianpu_staff_svg', -1, 1);
    const hLines = [...svgH.matchAll(/<line class="beam"[^>]*>/g)].map(m => m[0]);
    check(hLines.length === 26
          && svgH.includes('data-level="2" data-role="forward hook" x1="240" y1="84" x2="244" y2="83"')
          && svgH.includes('data-level="2" data-role="backward hook" x1="252" y1="81" x2="258" y2="79"'),
      'WASM SVG 钩形连梁：56 个 <beam> 归并成 26 段，forward/backward hook 朝组内伸',
      hLines.slice(0, 3).join(' | '));
  }
}

// ---- v1.313.0：歌词 / 和弦名 / 方向记号的落位与避让（#125）----
// 旧版注记按固定格位排（方向 x=212+i*34、和弦 x=212+i*40）、offset 读了就丢，
// 楔形一律 18px 水平短线；新版按 tick 落位、分行避让，歌词按符头挂靠。
{
  const midTempo = path.join(FIXTURES, 'midtempo.mid');
  if (existsSync(midTempo)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(midTempo)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgM = g.call('midi2jianpu_staff_svg', -1, 1);
    check(svgM.includes('<text class="direction" x="284" y="38" font-size="11" data-kind="tempo" data-tick="480" data-offset="480" data-row="0" data-staff="1">♩=90</text>')
          && svgM.includes('<text class="direction" x="321" y="38" font-size="11" data-kind="tempo" data-tick="1440" data-offset="1440" data-row="0" data-staff="1">♩=60</text>')
          && !svgM.includes('x="212" y="40"'),
      'WASM SVG 小节中途变速按 offset 落位并依次避让（x=284/321，不再固定 x=212）',
      (svgM.match(/class="direction"[^>]*>[^<]*/g) || []).slice(0, 4).join(' | '));
  }
  const trio = path.join(FIXTURES, 'voice_trio.mid');
  if (existsSync(trio)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(trio)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgT = g.call('midi2jianpu_staff_svg', -1, 1);
    const wedges = [...svgT.matchAll(/<path class="wedge"[^>]*\/>/g)].map(m => m[0]);
    check(wedges.length === 3
          && wedges[0].includes('data-wedge="crescendo" data-tick="0" data-offset="0" data-row="0" data-staff="1" fill="none" d="M332 34 L350 29 M332 34 L350 39"')
          && wedges[1].includes('data-wedge="diminuendo" data-tick="0" data-offset="0" data-row="1" data-staff="1" fill="none" d="M263 15 L281 20 M263 25 L281 20"')
          && !svgT.includes('>stop</text>'),
      'WASM SVG 楔形按起音画两段斜线（渐强左窄右宽、渐弱左宽右窄），stop 不落笔',
      wedges.slice(0, 2).join(' | '));
  }
  const karaoke = path.join(FIXTURES, 'karaoke.mid');
  if (existsSync(karaoke)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(karaoke)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgK = g.call('midi2jianpu_staff_svg', -1, 1);
    check(svgK.includes('<text class="lyric" x="240" y="130" font-size="13" data-verse="1" data-row="0">你</text>')
          && svgK.includes('<text class="lyric" x="267" y="130" font-size="13" data-verse="1" data-row="0">—</text>')
          && (svgK.match(/class="lyric"/g) || []).length === 8,
      'WASM SVG 歌词挂在符头正下方（x-6）、延音补位「—」x-4，8 条歌词一条不少',
      (svgK.match(/class="lyric"[^>]*>[^<]*/g) || []).slice(0, 4).join(' | '));
  }
}

// ---- v1.314.0：调号横排、拍号接续、临时记号按调号/小节作用域落位（#126）----
{
  const dynStep = path.join(FIXTURES, 'dyn_step.mid');
  if (existsSync(dynStep)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(dynStep)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgD = g.call('midi2jianpu_staff_svg', -1, 1);
    const accs = [...svgD.matchAll(/<text class="accidental"[^>]*>[^<]*<\/text>/g)].map(m => m[0]);
    check(svgD.includes('<text class="keysig" x="194" y="85" font-size="14">b</text>')
          && svgD.includes('<text class="keysig" x="203" y="70" font-size="14">b</text>')
          && svgD.includes('<text class="keysig" x="212" y="90" font-size="14">b</text>')
          && svgD.includes('<text class="timesig" x="233" y="80" font-size="13">4</text>'),
      'WASM SVG 三个降号横排 x=194/203/212，拍号接在调号后 x=233',
      (svgD.match(/class="keysig"[^>]*>[^<]*/g) || []).slice(0, 3).join(' | '));
    check(accs.length === 6
          && svgD.includes('<text class="accidental" x="252" y="110" font-size="15" data-acc="flat">b</text>')
          && svgD.includes('<text class="accidental" x="277" y="110" font-size="15" data-acc="natural">&#x266E;</text>'),
      'WASM SVG 临时记号按小节作用域：调号已含的 E♭ 省印、D♭ 印 b、回 D 自然印还原号',
      accs.slice(0, 3).join(' | '));
  }
  const restHole = path.join(FIXTURES, 'rest_hole_nextbar.mid');
  if (existsSync(restHole)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(restHole)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgR = g.call('midi2jianpu_staff_svg', -1, 1);
    const accR = [...svgR.matchAll(/<text class="accidental"[^>]*>[^<]*<\/text>/g)].map(m => m[0]);
    check(svgR.includes('<text class="keysig" x="194" y="65" font-size="14">#</text>')
          && svgR.includes('<text class="keysig" x="221" y="75" font-size="14">#</text>')
          && accR.length === 1
          && accR[0].includes('x="507" y="265"') && accR[0].includes('data-acc="natural"')
          && !svgR.includes('x="732"'),
      'WASM SVG 四升号横排 x=194..221；调号已含的 C# 不再印 #，D 自然补还原号',
      accR.join(' | '));
  }
}
// ---- v1.315.0：谱名超宽截断 / 小节号 / 小节线（框架族，#127）----
{
  const hostile = path.join(FIXTURES, 'hostile_name.mid');
  if (existsSync(hostile)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(hostile)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgH = g.call('midi2jianpu_staff_svg', -1, 1);
    const pns = [...svgH.matchAll(/<text class="partname"[^>]*>[^<]*<\/text>/g)].map(m => m[0]);
    check(pns.length >= 2 && pns[0].includes('Line Break')
          && pns[1].includes('长长长长长长长长…'),
      'WASM SVG 换行谱名折成空格、80 汉字截断为 8 字 + 省略号',
      pns.slice(0, 2).join(' | '));
  }
  const injected = path.join(FIXTURES, 'html_meta_inject.mid');
  if (existsSync(injected)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(injected)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgI = g.call('midi2jianpu_staff_svg', -1, 1);
    check(!svgI.includes('<script') && svgI.includes('&lt;script&gt;alert…'),
      'WASM SVG 注入谱名 XML 转义并截断，不产可执行脚本',
      (svgI.match(/<text class="partname"[^>]*>[^<]*/) || [''])[0]);
  }
  const aftertouch = path.join(FIXTURES, 'aftertouch.mid');
  if (existsSync(aftertouch)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(aftertouch)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgA = g.call('midi2jianpu_staff_svg', -1, 1);
    check(svgA.includes('class="partname" x="40" y="66" font-size="13">Aftertouch Vo…</text>')
          && svgA.includes('class="measureno" x="154" y="52" font-size="10">1</text>')
          && svgA.includes('class="barline" x1="360" y1="60" x2="360" y2="100" stroke-width="1"')
          && svgA.includes('class="barline" x1="990" y1="60" x2="990" y2="100" stroke-width="3"'),
      'WASM SVG 超宽英文谱名截断，小节号与终线仍按 XML 落位',
      (svgA.match(/class="partname"[^>]*>[^<]*/) || [''])[0]);
  }
}
// ---- v1.316.0：SVG 文本族控制字符折空格（#128）----
{
  const vlq = n => {
    const out = [n & 0x7F]; n >>>= 7;
    while (n) { out.unshift((n & 0x7F) | 0x80); n >>>= 7; }
    return out;
  };
  const meta = (type, raw) => [0xFF, type, ...vlq(raw.length), ...raw];
  const evs = [
    [0, meta(0x03, [...'Ctrl'].map(c => c.charCodeAt(0)))],
    [0, meta(0x06, [0x53, 0x65, 0x63, 0x0D, 0x0A, 0x41, 0x09, 0x42])],
    [0, 0xC0, 0x00], [0, 0x90, 0x3C, 0x50], [480, 0x80, 0x3C, 0x40],
    [480, 0xFF, 0x2F, 0x00],
  ];
  const body = [];
  let last = 0;
  for (const [tick, ...raw0] of evs) {
    body.push(...vlq(tick - last), ...raw0.flat()); last = tick;
  }
  const hdr = [0x4D, 0x54, 0x68, 0x64, 0, 0, 0, 6, 0, 0, 0, 1, 0x01, 0xE0];
  const trk = [0x4D, 0x54, 0x72, 0x6B,
    (body.length >>> 24) & 0xFF, (body.length >>> 16) & 0xFF,
    (body.length >>> 8) & 0xFF, body.length & 0xFF];
  const g = makeCaller(mod);
  mod._midi2jianpu_set_use_dynamics(1);
  g.setMidi(new Uint8Array([...hdr, ...trk, ...body]));
  g.setLyrics('');
  g.setUseMidiLyrics(1);
  const svgC = g.call('midi2jianpu_staff_svg', -1, 1);
  check(svgC.includes('data-kind="words"') &&
        />Sec +A B<\/text>/.test(svgC),
    'WASM SVG 方向记词的 CRLF/TAB 折成空格',
    (svgC.match(/data-kind="words"[^>]*>[^<]*/) || [''])[0]);
  check(!svgC.includes('Sec\r\nA\tB'),
    'WASM SVG 不再把控制字符原样塞进 <text>');
}
// ---- v1.317.0：长注记按小节右边界收敛（#129）----
{
  const um = path.join(FIXTURES, 'utf8_marker.mid');
  if (existsSync(um)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(um)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgU = g.call('midi2jianpu_staff_svg', -1, 1);
    check(svgU.includes('>超长中文段落名称超…</text>')
          && svgU.includes('>ABCDEFGHIJABCDE…</text>')
          && svgU.includes('>副歌第一段从这里开…</text>')
          && !svgU.includes('超长中文段落名称超长中文段落名称超长中文段落名称超长中文段落名称超长中文段落名称'),
      'WASM SVG 三条超长方向记词按 112px 截断补省略号，不再越出小节',
      (svgU.match(/data-kind="words"[^>]*>[^<]*/g) || []).slice(0, 3).join(' | '));
  }
  const pt = path.join(FIXTURES, 'parts.mid');
  if (existsSync(pt)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(pt)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgP = g.call('midi2jianpu_staff_svg', -1, 1);
    check(svgP.includes('<text class="harmony" x="939" y="38" font-size="11" '
                        + 'data-kind="harmony" data-tick="1440" data-offset="0" '
                        + 'data-row="0" data-staff="1">Csus4/G</text>')
          && !svgP.includes('<text class="harmony" x="951"'),
      'WASM SVG 行尾短和弦名左移到 x=939 保留全文（旧版 x=951 越界）',
      (svgP.match(/class="harmony"[^>]*>[^<]*/g) || []).slice(-1)[0]);
  }
}
// ---- v1.318.0：歌词超宽按小节可用宽度夹回/截断（#130）----
{
  const vlq = n => { const o = [n & 0x7F]; n >>>= 7; while (n) { o.unshift((n & 0x7F) | 0x80); n >>>= 7; } return o; };
  const meta = (t, raw) => [0xFF, t, ...vlq(raw.length), ...raw];
  const evs = [
    [0, meta(0x03, [...'LyrLong'].map(c => c.charCodeAt(0)))],
    [0, [0xC0, 0x00]], [0, [0x90, 0x3C, 0x50]],
    [0, meta(0x05, new Array(60).fill(0x41))],
    [480, [0x80, 0x3C, 0x40]], [480, meta(0x2F, [])],
  ];
  const body = []; let last = 0;
  for (const [tick, ...raw] of evs) { body.push(...vlq(tick - last), ...raw.flat()); last = tick; }
  const hdr = [0x4D, 0x54, 0x68, 0x64, 0, 0, 0, 6, 0, 0, 0, 1, 0x01, 0xE0];
  const trk = [0x4D, 0x54, 0x72, 0x6B, (body.length >>> 24) & 255, (body.length >>> 16) & 255, (body.length >>> 8) & 255, body.length & 255];
  const g = makeCaller(mod);
  g.setMidi(new Uint8Array([...hdr, ...trk, ...body]));
  g.setLyrics('');
  const svgL = g.call('midi2jianpu_staff_svg', -1, 1);
  check(svgL.includes('<text class="lyric" x="156" y="130" font-size="13" data-verse="1" data-row="0">AAAAAAAAAAAAAAAAAAAAAAAAAAA…</text>')
        && !svgL.includes('A'.repeat(60)),
    'WASM SVG 60 个 A 的长音节夹到 x=156 后按 362px 截断补省略号',
    (svgL.match(/class="lyric"[^>]*>[^<]*/) || [''])[0]);
  const kt = path.join(FIXTURES, 'karaoke.mid');
  if (existsSync(kt)) {
    const g2 = makeCaller(mod);
    g2.setMidi(new Uint8Array(readFileSync(kt)));
    g2.setLyrics('');
    g2.setUseMidiLyrics(1);
    const svgT = g2.call('midi2jianpu_staff_svg', -1, 1);
    check((svgT.match(/class="lyric"/g) || []).length === 8 && !svgT.includes('…')
          && svgT.includes('x="536" y="130"') && !svgT.includes('x="527"'),
      'WASM SVG 短歌词不补省略号，Hello 后「—」右移避让（500→536）');
  }
}
// ---- v1.319.0：SVG 属性值（data-*）统一转义（#131）----
// WASM 的 SVG 入口吃 MIDI 重建的 MusicXML（_midi2jianpu_staff_svg），楔形
// type 只能来自受控枚举——字符串型属性（type 带 < & > "）的转义由 CLI 与
// check_staff_svg.py 的原文扫描兜住；这里用同一份 WASM 产物做逐字节等价：
// 经 MIDI -> MusicXML -> SVG 链路的属性族输出必须与 CLI 端那份完全一致。
// 期望值抄自 CLI 对同一份 voice_trio 的产物（ASCII 属性链，无排版差异）。
{
  const trio = path.join(FIXTURES, 'voice_trio.mid');
  if (existsSync(trio)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(trio)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgT = g.call('midi2jianpu_staff_svg', -1, 1);
    const wedges = [...svgT.matchAll(/<path class="wedge"[^>]*\/>/g)].map(m => m[0]);
    check(wedges.length === 3
          && wedges[0] === '<path class="wedge" data-kind="wedge" data-wedge="crescendo" data-tick="0" data-offset="0" data-row="0" data-staff="1" fill="none" d="M332 34 L350 29 M332 34 L350 39"/>'
          && wedges[1] === '<path class="wedge" data-kind="wedge" data-wedge="diminuendo" data-tick="0" data-offset="0" data-row="1" data-staff="1" fill="none" d="M263 15 L281 20 M263 25 L281 20"/>'
          && !svgT.includes('>stop</text>'),
      'WASM SVG 楔形枚举值属性逐字节不变（data-wedge=crescendo/diminuendo，stop 不落笔）',
      wedges.slice(0, 2).join(' | '));
  }
}
// ---- v1.320.0：歌词基线按谱表下方最低墨迹避让（#132）----
{
  const kara = path.join(FIXTURES, 'karaoke.mid');
  if (existsSync(kara)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(kara)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgK = g.call('midi2jianpu_staff_svg', -1, 1);
    const ys = [...svgK.matchAll(/<text class="lyric" x="\d+" y="(\d+)"/g)].map(m => m[1]);
    const led = [...svgK.matchAll(/<line class="ledger" x1="\d+" y1="(\d+)"/g)].map(m => m[1]);
    check(ys.length === 8 && ys.every(y => y === '130') &&
          led.includes('110') && !svgK.includes('y="122"'),
      'WASM SVG 低音歌词基线整体下移到 130（离加线/符头 110 留 3px）',
      ys.join(','));
    // 独立几何尺子：13px 歌词字盒 [x,x+w]×[y-12,y+2] 与符头/加线/符干零重叠
    const shapes = [...svgK.matchAll(/<(ellipse|line) class="(notehead|ledger|stem)"([^>]*)\/>/g)]
      .map(m => ({ cls: m[2],
                   a: Object.fromEntries([...m[3].matchAll(/(\w+)="([^"]*)"/g)]
                     .map(x => [x[1], +x[2]])) }));
    const textW = t => [...t].reduce((w, c) => w + (c.codePointAt(0) >= 0x2E80 ? 11 : 7), 0);
    let hits = 0;
    for (const m of svgK.matchAll(/<text class="lyric" x="(\d+)" y="(\d+)"[^>]*>([^<]*)<\/text>/g)) {
      const x = +m[1], y = +m[2], w = textW(m[3]);
      const b = [x, x + w, y - 12, y + 2];
      for (const s of shapes) {
        let e;
        if (s.cls === 'notehead') e = [s.a.cx - 6, s.a.cx + 6, s.a.cy - 5, s.a.cy + 5];
        else if (s.cls === 'ledger') e = [s.a.x1, s.a.x2, s.a.y1 - 1, s.a.y1 + 1];
        else e = [s.a.x1 - 1, s.a.x2 + 1, Math.min(s.a.y1, s.a.y2) - 1,
                  Math.max(s.a.y1, s.a.y2) + 1];
        if (Math.max(b[0], e[0]) < Math.min(b[1], e[1]) &&
            Math.max(b[2], e[2]) < Math.min(b[3], e[3])) hits++;
      }
    }
    check(hits === 0, 'WASM SVG 歌词与符头/加线/符干墨迹盒零重叠', 'hits=' + hits);
  }
}
// ---- v1.321.0：超宽歌词溢出换行，不再空串占位丢字（#133）----
{
  // 与 CLI 冒烟 [205] 同口径的最小 SMF：两个四分音符各带 40 字符歌词 meta。
  const vlq = n => {
    const out = [n & 0x7f];
    n >>= 7;
    while (n) { out.push((n & 0x7f) | 0x80); n >>= 7; }
    return Buffer.from(out.reverse());
  };
  const meta = (t, d) => Buffer.concat([Buffer.from([0, 0xff, t]), vlq(d.length), d]);
  const chunk = d => Buffer.concat([Buffer.from('MTrk'), Buffer.from(d.length.toString(16).padStart(8, '0'), 'hex'), d]);
  const t0 = Buffer.concat([meta(0x03, Buffer.from('Conductor')),
    meta(0x51, Buffer.from([0x07, 0xa1, 0x20])),
    meta(0x58, Buffer.from([0x04, 0x18, 0x08, 0x08])),
    meta(0x59, Buffer.from([0x00, 0x00])), Buffer.from([0, 0xff, 0x2f, 0])]);
  const t1 = Buffer.concat([meta(0x03, Buffer.from('Vocal')),
    meta(0x05, Buffer.from('a'.repeat(40))), Buffer.from([0, 0x90, 0x3c, 0x5a]),
    vlq(480), Buffer.from([0x80, 0x3c, 0x40]),
    meta(0x05, Buffer.from('b'.repeat(40))), Buffer.from([0, 0x90, 0x3e, 0x5a]),
    vlq(480), Buffer.from([0x80, 0x3e, 0x40]), Buffer.from([0, 0xff, 0x2f, 0])]);
  const hdr = Buffer.concat([Buffer.from('MThd'), Buffer.from([0, 0, 0, 6, 0, 1, 0, 2, 1, 0xe0])]);
  const g = makeCaller(mod);
  g.setMidi(new Uint8Array(Buffer.concat([hdr, chunk(t0), chunk(t1)])));
  g.setLyrics('');
  g.setUseMidiLyrics(1);
  const svgW = g.call('midi2jianpu_staff_svg', -1, 1);
  const lyW = [...svgW.matchAll(/<text class="lyric" x="(\d+)" y="(\d+)"[^>]*data-row="(\d+)">([^<]*)<\/text>/g)]
    .map(m => ({ x: +m[1], y: +m[2], row: +m[3], text: m[4] }));
  check(lyW.length === 2
        && lyW[0].row === 0 && lyW[0].text.startsWith('a') && lyW[0].text.endsWith('…')
        && lyW[1].row === 1 && lyW[1].text.startsWith('b') && lyW[1].text.endsWith('…')
        && lyW[1].y === lyW[0].y + 14,
      'WASM SVG 两条超宽歌词：次条溢出换到下一行并印出文字（不再空串占位）',
      lyW.map(l => l.row + ':' + l.text.slice(0, 6)).join(' | '));
  // 真实素材守回归：无空串、data-row 与基线同步、不越小节右缘。
  const textW = t => [...t].reduce((w, c) => w + (c.codePointAt(0) >= 0x2E80 ? 11 : 7), 0);
  let bad = 0, total = 0;
  for (const [name, base] of [['karaoke.mid', 130], ['track_leak.mid', 280]]) {
    const fp = path.join(FIXTURES, name);
    if (!existsSync(fp)) continue;
    const g2 = makeCaller(mod);
    g2.setMidi(new Uint8Array(readFileSync(fp)));
    g2.setLyrics('');
    g2.setUseMidiLyrics(1);
    const svg = g2.call('midi2jianpu_staff_svg', -1, 1);
    for (const m of svg.matchAll(/<text class="lyric" x="(\d+)" y="(\d+)"[^>]*data-row="(\d+)">([^<]*)<\/text>/g)) {
      const x = +m[1], y = +m[2], row = +m[3], txt = m[4];
      total++;
      if (!txt || y !== base + row * 14 || x < 150 || x + textW(txt) > 150 + 4 * 210 - 2) bad++;
    }
  }
  check(total > 0 && bad === 0,
    'WASM SVG 真实素材歌词无空串、data-row 与基线同步且不越界',
    'n=' + total + ' bad=' + bad);
}

// ---- v1.322.0：三端页眉谱名统一折叠，HTML <h3> 不再被换行拆行（#134）----
{
  const hs = path.join(FIXTURES, 'hostile_name.mid');
  if (existsSync(hs)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(hs)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const htmlH = g.call('midi2jianpu_html', -1, 1);
    const mH3 = htmlH.match(/<h3>([\s\S]*?)<\/h3>/);
    const h3 = mH3 ? mH3[1] : '';
    const wantName = 'Line Break "Q" \\ [31mRED[0m END';
    check(h3.includes(wantName) && h3.includes('<small>')
          && !h3.includes('\n') && h3.includes(wantName + ' <small>'),
      'WASM HTML <h3> 与文本谱页眉同形：换行压成单空格、ESC 丢弃',
      h3.slice(0, 120));
    const xmlH = g.call('midi2jianpu_musicxml', -1, 1);
    check(xmlH.includes('<part-name>' + 'Line Break &quot;Q&quot; \\ [31mRED[0m END</part-name>')
          && !xmlH.includes('Line\nBreak'),
      'WASM MusicXML <part-name> 同形（不再原样保留换行/ESC）',
      (xmlH.match(/<part-name>[^<]*<\/part-name>/) || [''])[0].slice(0, 120));
    const svgH = g.call('midi2jianpu_staff_svg', -1, 1);
    const mPart = svgH.match(/<text class="partname"[^>]*>([^<]*)<\/text>/);
    const partTxt = mPart ? mPart[1] : '';
    check(partTxt.startsWith('Line Break ') && partTxt.endsWith('…') && !partTxt.includes('\n'),
      'WASM SVG partname 同形并按像素截断（不再把换行留在属性里）',
      partTxt.slice(0, 120));
    // 正常短名不被改坏
    const af = path.join(FIXTURES, 'aftertouch.mid');
    if (existsSync(af)) {
      const g2 = makeCaller(mod);
      g2.setMidi(new Uint8Array(readFileSync(af)));
      g2.setLyrics('');
      g2.setUseMidiLyrics(1);
      const html2 = g2.call('midi2jianpu_html', -1, 1);
      const m2 = html2.match(/<h3>([\s\S]*?)<\/h3>/);
      const t2 = m2 ? m2[1] : '';
      check(t2.length > 0 && !/[\n\t]/.test(t2) && !t2.includes('  '),
        'WASM 正常素材 aftertouch 的 HTML 标题无控制字符、无连续空白',
        t2.slice(0, 120));
    }
  }
}
// ---- v1.323.0：歌词同行避让两处修正（#135）----
{
  // ① 大谱表两行歌词素材：2 小节，每小节 staff1 / staff2 各 4 字。两行各自
  //    自 240 / 450 起排（旧版 ranges 只按视觉行号分组，低音行被挤到 252 档）。
  const gl = path.join(FIXTURES, 'grand_lyric.mid');
  if (existsSync(gl)) {
    const g = makeCaller(mod);
    g.setMidi(new Uint8Array(readFileSync(gl)));
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svgGl = g.call('midi2jianpu_staff_svg', -1, 1);
    const lyG = [...svgGl.matchAll(/<text class="lyric" x="(\d+)" y="(\d+)"[^>]*data-row="(\d+)">([^<]*)<\/text>/g)]
      .map(m => ({ x: +m[1], y: +m[2], row: +m[3], text: m[4] }));
    const y125 = lyG.filter(l => l.y === 125).map(l => l.x);
    const y211 = lyG.filter(l => l.y === 211).map(l => l.x);
    check(lyG.length === 16
          && y125.join(',') === '240,265,290,315,450,475,500,525'
          && y211.join(',') === '240,265,290,315,450,475,500,525',
      'WASM SVG 大谱表两行歌词各自自 240/450 起排（旧版低音行被挤到 252/259 档）',
      'n=' + lyG.length + ' y125=' + y125.join(',') + ' y211=' + y211.join(','));
    check(lyG.every(l => l.row === 0),
      'WASM SVG 两行歌词全落在 data-row=0（staff 键不印进 data-row）',
      'rows=' + [...new Set(lyG.map(l => l.row))].join(','));
    // 独立几何尺子：同 y 的歌词按 x 排序后相邻不得叠字（同谱表双声部也不叠）。
    const width = t => [...t].reduce((w, c) => w + (c.codePointAt(0) >= 0x2E80 ? 11 : 7), 0);
    let overlap = 0;
    for (const y of new Set(lyG.map(l => l.y))) {
      const xs = lyG.filter(l => l.y === y).sort((a, b) => a.x - b.x);
      for (let i = 1; i < xs.length; i++) {
        if (xs[i].x < xs[i - 1].x + width(xs[i - 1].text)) overlap++;
      }
    }
    check(overlap === 0, 'WASM SVG 同行歌词相邻不叠字（独立几何尺子按 y 分组）',
      'overlap=' + overlap);
  }
}

// ---- v1.324.0：歌词同行避让右移后复检收敛（#136）----
{
  const dl = path.join(FIXTURES, 'dense_lyric.mid');
  if (existsSync(dl)) {
    const d = makeCaller(mod);
    d.setMidi(new Uint8Array(readFileSync(dl)));
    d.setLyrics('');
    d.setUseMidiLyrics(1);
    const svgDl = d.call('midi2jianpu_staff_svg', -1, 1);
    const lyD = [...svgDl.matchAll(/<text class="lyric" x="(\d+)" y="(\d+)"[^>]*data-row="(\d+)">([^<]*)<\/text>/g)]
      .map(m => ({ x: +m[1], y: +m[2], row: +m[3], text: m[4] }));
    // #140 注记抬升后系统整体下移 17px（y 130→147），x 与行号不变
    const want = [
      [240,147,0],[252,147,0],[264,147,0],[276,147,0],[288,147,0],
      [300,147,0],[312,147,0],[324,147,0],[336,147,0],[348,147,0],
      [302,161,1],[314,161,1],[326,161,1],[338,161,1],[350,161,1],[333,175,2]
    ];
    check(lyD.length === 16
          && lyD.every((l, i) => l.x === want[i][0] && l.y === want[i][1]
                                && l.row === want[i][2]),
      'WASM SVG 密集双声部 16 字精确落位（右移后复检收敛，三行全印）',
      'n=' + lyD.length + ' head=' + lyD.slice(0, 4).map(l => l.x).join(',')
      + ' tail=' + lyD.slice(-4).map(l => l.x).join(','));
    const width = t => [...t].reduce((w, c) => w + (c.codePointAt(0) >= 0x2E80 ? 11 : 7), 0);
    check(lyD.every(l => l.text.length > 0 && l.x + width(l.text) <= 358),
      'WASM SVG 密集双声部 16 字无空串、不越出小节右边界 358',
      'empty=' + lyD.filter(l => !l.text).length);
    let overlap = 0;
    for (const y of new Set(lyD.map(l => l.y))) {
      const xs = lyD.filter(l => l.y === y).sort((a, b) => a.x - b.x);
      for (let i = 1; i < xs.length; i++) {
        if (xs[i].x < xs[i - 1].x + width(xs[i - 1].text)) overlap++;
      }
    }
    check(overlap === 0, 'WASM SVG 密集双声部同视觉行零叠字（独立几何尺子）',
      'overlap=' + overlap);
  }
}

// ---- v1.326.0：跨谱表避让（#138）----
// 外部 LRC 全挂在第一谱表时，第二谱表朝上符干 / 符头不得穿过第一谱表歌词。
{
  const lrcPath = path.join(FIXTURES, 'melisma.lrc');
  if (existsSync(lrcPath)) {
    const lrc209 = readFileSync(lrcPath, 'utf8');
    for (const name of ['grand_staff.mid', 'xml_structure.mid']) {
      const mid = path.join(FIXTURES, name);
      if (!existsSync(mid)) continue;
      const c = makeCaller(mod);
      c.setMidi(new Uint8Array(readFileSync(mid)));
      c.setLyrics(lrc209);
      const svg = c.call('midi2jianpu_staff_svg', -1, 1) || '';
      // 按 x1 分组（同一系统里五行是一组）：大谱表只有 5 条顶线累加时
      // 不能用 ys[5] 这种「唯一 y 的第 6 个」——它只在单系统单声部素材里
      // 才等于 staff2 顶线。这里按 x1 切组，每组取最小 y = 该谱表顶线，
      // 两谱表就是「staff2 顶线 - staff1 顶线」这个真实 gap。
      const byX = new Map();
      for (const mm of svg.matchAll(/<line class="staff" x1="(\d+)" y1="(\d+)"/g)) {
        const x1 = +mm[1], y = +mm[2];
        if (!byX.has(x1)) byX.set(x1, new Set());
        byX.get(x1).add(y);
      }
      let gapOk = false;
      for (const [, ys0] of byX) {
        const yy = [...ys0].sort((a, b) => a - b);
        if (yy.length === 10 && yy[5] > yy[0] + 64) { gapOk = true; break; }
      }
      check(gapOk, `WASM ${name} 外部 LRC 下跨谱表避让撑开 gap（staff2 顶线 > staff1 顶线 + 64）`,
        [...byX.keys()].join('/'));
      // 独立几何尺子：歌词字盒 (x, x+w, y-12, y+2) 与 stem/notehead/ledger 不得相交
      const shapes = [];
      for (const m of svg.matchAll(/<ellipse class="notehead" cx="([\-\d.]+)" cy="([\-\d.]+)"/g)) {
        const cx = +m[1], cy = +m[2];
        shapes.push(['notehead', cx - 6, cx + 6, cy - 5, cy + 5]);
      }
      for (const m of svg.matchAll(/<line class="stem" x1="([\-\d.]+)" y1="([\-\d.]+)" x2="([\-\d.]+)" y2="([\-\d.]+)"/g)) {
        const x1 = +m[1], y1 = +m[2], x2 = +m[3], y2 = +m[4];
        shapes.push(['stem', Math.min(x1, x2) - 1, Math.max(x1, x2) + 1,
                     Math.min(y1, y2) - 1, Math.max(y1, y2) + 1]);
      }
      for (const m of svg.matchAll(/<line class="ledger" x1="([\-\d.]+)" y1="([\-\d.]+)" x2="([\-\d.]+)"/g)) {
        const x1 = +m[1], yy = +m[2], x2 = +m[3];
        shapes.push(['ledger', Math.min(x1, x2), Math.max(x1, x2), yy - 1, yy + 1]);
      }
      const width = t => [...t].reduce((w, ch) => w + (ch.codePointAt(0) >= 0x2E80 ? 11 : 7), 0);
      let hits = 0;
      for (const m of svg.matchAll(/<text class="lyric" x="(\d+)" y="(\d+)"[^>]*>([^<]*)<\/text>/g)) {
        const x0 = +m[1], y0 = +m[2], w = width(m[3]);
        if (w <= 0) continue;
        const box = [x0, x0 + w, y0 - 12, y0 + 2];
        for (const s2 of shapes) {
          if (Math.max(box[0], s2[1]) < Math.min(box[1], s2[2])
              && Math.max(box[2], s2[3]) < Math.min(box[3], s2[4])) hits++;
        }
      }
      check(hits === 0, `WASM ${name} 外部 LRC 歌词与 stem/notehead/ledger 零碰撞`,
        'hits=' + hits);
    }
  }
}

// ---- v1.327.0：系统块高兜住底谱表最低墨迹（#139）----
// #138 撑开 gap 后底谱表随 gap 下移，part_h 若仍按默认 150，低音 C2 的下
// 加线会掉到块底 190 之外（y=200）。修复后无条件按 staffCount 与底谱表
// 真实下沿补 part_h：默认 20+64+65+4=153（SVG 高 273），
// grand_staff + 外部 LRC 20+80+65+4=169（SVG 高 289）。
{
  const mid = path.join(FIXTURES, 'grand_staff.mid');
  const lrcPath = path.join(FIXTURES, 'melisma.lrc');
  if (existsSync(mid) && existsSync(lrcPath)) {
    const lrc = readFileSync(lrcPath, 'utf8');
    const c0 = makeCaller(mod);
    c0.setMidi(new Uint8Array(readFileSync(mid)));
    const svg0 = c0.call('midi2jianpu_staff_svg', -1, 1) || '';
    const c1 = makeCaller(mod);
    c1.setMidi(new Uint8Array(readFileSync(mid)));
    c1.setLyrics(lrc);
    const svg1 = c1.call('midi2jianpu_staff_svg', -1, 1) || '';
    const hOf = s => {
      const m = s.match(/height="(\d+)"/);
      return m ? +m[1] : -1;
    };
    check(hOf(svg0) === 273,
      `WASM grand_staff 默认块高补到 153（SVG 高 ${hOf(svg0)}）`);
    check(hOf(svg1) === 289,
      `WASM grand_staff + 外部 LRC 块高补齐到 169（SVG 高 ${hOf(svg1)}）`);
    // 独立几何尺子：块底 = 20(TOP) + 20(块内上留白) + 169 = 209，最低下加线
    // 不得越过去（旧版 y=200 越出块底 190）。
    let ledMax = -1;
    for (const m of svg1.matchAll(/<line class="ledger" x1="\d+" y1="(\d+)"/g))
      ledMax = Math.max(ledMax, +m[1]);
    check(ledMax > 0 && ledMax <= 209,
      `WASM 底谱表最低加线 y=${ledMax} 不越过块底 209`);
  }
}

// ---- v1.328.0：系统块顶兜住高音墨迹与注记（#140）----
{
  const mid = path.join(FIXTURES, 'beam_octave.mid');
  if (existsSync(mid)) {
    const c = makeCaller(mod);
    c.setMidi(new Uint8Array(readFileSync(mid)));
    const svg = c.call('midi2jianpu_staff_svg', -1, 1) || '';
    const hm = svg.match(/height="(\d+)"/);
    check(hm && +hm[1] === 555,
      `WASM beam_octave 系统顶撑开后 SVG 高 ${hm ? hm[1] : -1}`);
    const neg = svg.match(/(?:cy|y1|y2)="-\d+"/g) || [];
    check(neg.length === 0, `WASM beam_octave 零负坐标墨迹（${neg.length} 处）`);
    // 独立几何尺子：注记盒与符头/加线/符干盒不得横纵同时相交
    const inks = [];
    for (const m of svg.matchAll(
      /<ellipse class="notehead" cx="([\d.]+)" cy="([\d.]+)"/g))
      inks.push([+m[1] - 6, +m[1] + 6, +m[2] - 5, +m[2] + 5]);
    for (const m of svg.matchAll(
      /<line class="ledger" x1="([\d.]+)" y1="([\d.]+)" x2="([\d.]+)"/g))
      inks.push([+m[1], +m[3], +m[2] - 1, +m[2] + 1]);
    for (const m of svg.matchAll(
      /<line class="stem" x1="([\d.]+)" y1="([\d.]+)" x2="([\d.]+)" y2="([\d.]+)"/g))
      inks.push([+m[1] - 1, +m[1] + 1,
        Math.min(+m[2], +m[4]) - 1, Math.max(+m[2], +m[4]) + 1]);
    let hits = 0;
    for (const m of svg.matchAll(
      /<text class="(?:direction|harmony)" x="([\d.]+)" y="([\d.]+)"[^>]*>([^<]*)</g)) {
      const x = +m[1], y = +m[2], w = Math.max(1, (m[3] || '').length * 7);
      const ab = [x, x + w, y - 9, y + 2];
      for (const ib of inks) {
        if (Math.max(ab[0], ib[0]) < Math.min(ab[1], ib[1]) &&
            Math.max(ab[2], ib[2]) < Math.min(ab[3], ib[3])) hits++;
      }
    }
    check(inks.length > 0 && hits === 0,
      `WASM 注记与高音墨迹零相交（${inks.length} 处墨迹，hits=${hits}）`);
  }
}

// ---- v1.329.0：系统上方避让纳入连音线弧顶（#141）----
{
  const lrcPath = path.join(FIXTURES, 'melisma.lrc');
  const mid = path.join(FIXTURES, 'voice_trio.mid');
  if (existsSync(lrcPath) && existsSync(mid)) {
    const c = makeCaller(mod);
    c.setMidi(new Uint8Array(readFileSync(mid)));
    c.setLyrics(readFileSync(lrcPath, 'utf8'));
    const svg = c.call('midi2jianpu_staff_svg', -1, 1) || '';
    const hm = svg.match(/height="(\d+)"/);
    check(hm && +hm[1] === 287,
      `WASM voice_trio 外部 LRC 注记抬到弧顶之上（SVG 高 ${hm ? hm[1] : -1}）`);
    // 独立几何尺子：注记盒与 slur/tie 的二次贝塞尔曲线零相交，弧线不越顶
    const arcs = [];
    for (const m of svg.matchAll(
      /<path class="(slur|tie)" d="M(-?\d+) (-?\d+) Q(-?\d+) (-?\d+) (-?\d+) (-?\d+)"\/>/g)) {
      const v = [1, 2, 3, 4, 5, 6].map(i => +m[i]);
      const pts = [];
      for (let i = 0; i <= 80; i++) {
        const t = i / 80, u = 1 - t;
        pts.push([u * u * v[0] + 2 * u * t * v[2] + t * t * v[4],
                  u * u * v[1] + 2 * u * t * v[3] + t * t * v[5]]);
      }
      arcs.push([m[1], pts]);
    }
    let hits = 0, neg = 0;
    for (const [cl, pts] of arcs)
      for (const [x, y] of pts) if (y < 0) neg++;
    for (const m of svg.matchAll(
      /<text class="(?:direction|harmony)" x="([\d.]+)" y="([\d.]+)"[^>]*>([^<]*)</g)) {
      const x = +m[1], y = +m[2], w = Math.max(1, (m[3] || '').length * 7);
      for (const [cl, pts] of arcs)
        for (const [px, py] of pts)
          if (x <= px && px <= x + w && y - 9 <= py && py <= y + 2) hits++;
    }
    check(arcs.length > 0 && neg === 0 && hits === 0,
      `WASM 注记与连音线弧顶零相交、弧线不越画布顶（${arcs.length} 段，hits=${hits}，neg=${neg}）`);
  }
}

// ---- v1.330.0：演奏法记号纳入四向墨迹预算与避让（#142）----
{
  const lrcPath = path.join(FIXTURES, 'melisma.lrc');
  const midTp = path.join(FIXTURES, 'track_pedal.mid');
  const midOe = path.join(FIXTURES, 'octave_extremes.mid');
  if (existsSync(lrcPath) && existsSync(midTp) && existsSync(midOe)) {
    const exportSvg = (mid, lrc) => {
      const c = makeCaller(mod);
      c.setMidi(new Uint8Array(readFileSync(mid)));
      c.setLyrics(lrc ? readFileSync(lrc, 'utf8') : '');
      return c.call('midi2jianpu_staff_svg', -1, 1) || '';
    };
    // 独立几何尺子：从 SVG 实际画出的记号形状取盒、弧线 80 点采样，
    // 不读实现里的外推量。
    const scan = (svg) => {
      const arts = [], arcs = [], lyrics = [];
      const boxOf = (tag, attrs) => {
        if (tag === 'circle')
          return [+attrs.cx - 2, +attrs.cx + 2, +attrs.cy - 2, +attrs.cy + 2];
        if (tag === 'line')
          return [Math.min(+attrs.x1, +attrs.x2) - 1,
            Math.max(+attrs.x1, +attrs.x2) + 1,
            Math.min(+attrs.y1, +attrs.y2) - 1,
            Math.max(+attrs.y1, +attrs.y2) + 1];
        if (tag === 'polygon' || tag === 'polyline') {
          const ns = (attrs.points || '').split(/[ ,]+/).map(Number);
          if (ns.length < 4) return null;
          const xs = ns.filter((_, i) => i % 2 === 0);
          const ys = ns.filter((_, i) => i % 2 === 1);
          return [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
        }
        if (tag === 'text') {
          const w = [...(attrs.text || '')].reduce((a, ch) =>
            a + (ch.codePointAt(0) >= 0x2E80 ? 11 : 7), 0);
          return w > 0 ? [+attrs.x, +attrs.x + w, +attrs.y - 9, +attrs.y + 2] : null;
        }
        return null;
      };
      for (const m of svg.matchAll(/<(circle|line|polygon|polyline|text) class="artic"([^>]*?)(?:\/>|>([^<]*)<)/g)) {
        const attrs = {};
        for (const a of m[2].matchAll(/(\w[\w-]*)="([^"]*)"/g)) attrs[a[1]] = a[2];
        attrs.text = m[3] || '';
        const b = boxOf(m[1], attrs);
        if (b) arts.push(b);
      }
      for (const m of svg.matchAll(/<path class="(slur|tie)" d="M(-?\d+) (-?\d+) Q(-?\d+) (-?\d+) (-?\d+) (-?\d+)"\/>/g)) {
        const v = [2, 3, 4, 5, 6, 7].map(i => +m[i]);
        const pts = [];
        for (let i = 0; i <= 80; i++) {
          const t = i / 80, u = 1 - t;
          pts.push([u * u * v[0] + 2 * u * t * v[2] + t * t * v[4],
                    u * u * v[1] + 2 * u * t * v[3] + t * t * v[5]]);
        }
        arcs.push(pts);
      }
      for (const m of svg.matchAll(/<text class="lyric" x="([\d.-]+)" y="([\d.-]+)"[^>]*>([^<]*)</g)) {
        const w = [...m[3]].reduce((a, ch) =>
          a + (ch.codePointAt(0) >= 0x2E80 ? 11 : 7), 0);
        if (w > 0) lyrics.push([+m[1], +m[1] + w, +m[2] - 12, +m[2] + 2]);
      }
      const overlap = (a, b) =>
        Math.max(a[0], b[0]) < Math.min(a[1], b[1]) &&
        Math.max(a[2], b[2]) < Math.min(a[3], b[3]);
      let lyArts = 0, arcArts = 0;
      for (const lb of lyrics) for (const ab of arts) if (overlap(lb, ab)) lyArts++;
      for (const ab of arts)
        for (const pts of arcs)
          for (const [x, y] of pts)
            if (ab[0] <= x && x <= ab[1] && ab[2] <= y && y <= ab[3]) { arcArts++; break; }
      return { arts: arts.length, arcs: arcs.length, lyrics: lyrics.length, lyArts, arcArts };
    };

    const svgTpLrc = exportSvg(midTp, lrcPath);
    const g1 = scan(svgTpLrc);
    check(svgTpLrc.includes('points="243,130 249,130 246,122"') &&
      g1.arts > 0 && g1.lyrics > 0 && g1.lyArts === 0,
      `WASM track_pedal 外部 LRC 歌词与演奏法记号零相交（${g1.arts} 记号/${g1.lyrics} 字，hits=${g1.lyArts}）`,
      g1);
    const svgTpDef = exportSvg(midTp, null);
    const g2 = scan(svgTpDef);
    check(svgTpDef.includes('points="243,136 249,136 246,128"') &&
      g2.arts > 0 && g2.arcs > 0 && g2.arcArts === 0,
      `WASM 同侧延音线按 #148 精确弧面外推 6px（y=128..136），弧线零相交（${g2.arts} 记号/${g2.arcs} 弧，hits=${g2.arcArts}）`,
      g2);
    const svgOeLrc = exportSvg(midOe, lrcPath);
    const g3 = scan(svgOeLrc);
    check(svgOeLrc.includes('points="663,79 669,79 666,87"') &&
      g3.arts > 0 && g3.arcs > 0 && g3.arcArts === 0 && g3.lyArts === 0,
      `WASM 同侧连音线按 #148/#149 精确几何外推（y=79..87），弧顶零相交（${g3.arts} 记号/${g3.arcs} 弧，hits=${g3.arcArts}）`,
      g3);
  }
}

// ---- v1.331.0：歌词基线避让纳入向下弧线（#143）----
{
  const lrcPath = path.join(FIXTURES, 'melisma.lrc');
  const cases = [
    ['poly_triplet', 442, 168],
    ['voice_trio', 287, 198],
    ['polyphony', 270, 171],
  ];
  if (existsSync(lrcPath)) {
    const scanLyArc = (svg) => {
      const lyrs = [], arcs = [];
      const dw = (t) => {
        let w = 0;
        for (const ch of t) w += ch.codePointAt(0) >= 0x2E80 ? 11 : 7;
        return w;
      };
      for (const m of svg.matchAll(/<text class="lyric" x="([\d.-]+)" y="([\d.-]+)"[^>]*>([^<]*)</g)) {
        const w = dw(m[3]);
        if (w > 0) lyrs.push([+m[1], +m[1] + w, +m[2] - 12, +m[2] + 2]);
      }
      for (const m of svg.matchAll(/<path class="(?:slur|tie)" d="M(-?\d+) (-?\d+) Q(-?\d+) (-?\d+) (-?\d+) (-?\d+)"\/>/g)) {
        const v = [1, 2, 3, 4, 5, 6].map(i => +m[i]);
        const pts = [];
        for (let i = 0; i <= 80; i++) {
          const t = i / 80, u = 1 - t;
          pts.push([u * u * v[0] + 2 * u * t * v[2] + t * t * v[4],
                    u * u * v[1] + 2 * u * t * v[3] + t * t * v[5]]);
        }
        arcs.push(pts);
      }
      let hits = 0;
      for (const b of lyrs)
        for (const pts of arcs)
          for (const [x, y] of pts)
            if (b[0] <= x && x <= b[1] && b[2] <= y && y <= b[3]) { hits++; break; }
      return { nLy: lyrs.length, nArc: arcs.length, hits };
    };
    for (const [name, wantH, wantY] of cases) {
      const mid = path.join(FIXTURES, name + '.mid');
      if (!existsSync(mid)) continue;
      const c = makeCaller(mod);
      c.setMidi(new Uint8Array(readFileSync(mid)));
      c.setLyrics(readFileSync(lrcPath, 'utf8'));
      const svg = c.call('midi2jianpu_staff_svg', -1, 1) || '';
      const hm = svg.match(/height="(\d+)"/);
      const g = scanLyArc(svg);
      check(hm && +hm[1] === wantH &&
        svg.includes(`class="lyric" x="240" y="${wantY}"`) &&
        g.nLy > 0 && g.nArc > 0 && g.hits === 0,
        `WASM ${name} 向下弧线下推歌词到 y=${wantY}、高 ${wantH}、弧线零相交（${g.nLy} 字/${g.nArc} 弧，hits=${g.hits}）`,
        g);
    }
  }
}
// ---- v1.332.0：HTML 小节拍数与文本谱同口径（续段 / 尾休止 / 倚音续段，#144）----
{
  // 网页端走的是同一份 html_writer.cpp：这三处修复在 WASM 里也必须生效，
  // 否则「网页下载的谱」与「命令行出的谱」小节拍数分叉。
  const noteB = { thirtysecond: 0.125, sixteenth: 0.25, eighth: 0.5,
                  quarter: 1.0, half: 2.0, whole: 4.0 };
  const takeSpan = (s, start) => {
    const open = s.indexOf("<span", start);
    if (open < 0) return -1;
    let depth = 0, i = open;
    while (i < s.length) {
      if (s.startsWith("<span", i)) depth++;
      else if (s.startsWith("</span>", i)) { depth--; if (!depth) return s.indexOf(">", i) + 1; }
      i = s.indexOf("<", i + 1);
      if (i < 0) return -1;
    }
    return -1;
  };
  const barBeats = (frag) => {
    const out = [];
    let i = 0;
    while (true) {
      const j = frag.indexOf("<span class='note ", i);
      if (j < 0) break;
      const end = takeSpan(frag, j);
      if (end < 0) break;
      const col = frag.slice(j, end);
      const m = col.match(/^<span class='note ([^']*)'([^>]*)>/);
      if (m) {
        const parts = m[1].split(' ');
        const base = parts.find(p => p in noteB);
        const nm = m[2].match(/--n:(\d+)/);
        if (base) {
          if (nm) out.push(parseInt(nm[1], 10) + 1);
          else {
            const dotted = parts.includes('dotted') ||
              (parts.includes('chordcol') && col.includes('dotted'));
            out.push(noteB[base] * (dotted ? 1.5 : 1.0));
          }
        }
      }
      i = end;
    }
    return out;
  };
  const htmlBars = (html) => {
    const blocks = html.split("<div class='track'").slice(1);
    if (!blocks.length) return [];
    const bars = [];
    const segs = blocks[0].split("<span class='measure'").slice(1);
    for (const seg of segs) bars.push(barBeats(seg));
    return bars;
  };
  const cases = [
    ['parts.mid', 1, 1, 4.0],
    ['overfull.mid', 2, 3, 2.0],
    ['html_dots.mid', 1, 1, 4.0],
    ['html_rests.mid', 3, 2, 4.0],
    ['rest_hole_nextbar.mid', 1, 6, 5.875],
  ];
  for (const [name, pk, barIdx, want] of cases) {
    const bytes = readFixture(name);
    if (!bytes) continue;
    const q = mod._malloc(bytes.length);
    mod.HEAPU8.set(bytes, q);
    mod._midi2jianpu_set_pickup(pk);
    const h = mod.UTF8ToString(mod._midi2jianpu_html(q, bytes.length, -1, 1)) || '';
    mod._free(q);
    mod._midi2jianpu_set_pickup(-1);
    const bars = htmlBars(h);
    const cols = bars[barIdx] || [];
    const got = cols.length ? Math.round(cols.reduce((a, b) => a + b, 0) * 1000) / 1000 : null;
    check(got === want, `WASM ${name} --pickup ${pk} bar${barIdx + 1} 列拍数 ${want}（旧版分叉）`, `实际 ${got}`);
  }
  // 旧版会多出来一列 0.125 拍的 `-%%`（倚音跨小节续段）
  {
    const bytes = readFixture('parts.mid');
    if (bytes) {
      const q = mod._malloc(bytes.length);
      mod.HEAPU8.set(bytes, q);
      mod._midi2jianpu_set_pickup(1);
      const h = mod.UTF8ToString(mod._midi2jianpu_html(q, bytes.length, -1, 1)) || '';
      mod._free(q);
      mod._midi2jianpu_set_pickup(-1);
      check(!h.includes("class='note thirtysecond'"),
        'WASM parts.mid --pickup 1 无 0.125 拍续列（倚音续段不出列）');
    }
  }
}

// ---- v1.333.0：SVG 临时记号不退回压进头部区（#145）----
{
  // 头部占位纳入后，track_rpn_setup 第 1 小节还原号从 227 夹到 243
  // （旧版压住 x=233 的拍号「4」）。独立尺子：只读 SVG 的 accidental 与
  // timesig 字盒区间，不读期望模型。
  const overlap145 = (svg) => {
    const box = (el) => {
      const m = el.match(/x="(\d+)" y="(\d+)"[^>]*font-size="(\d+)"/);
      if (!m) return null;
      const x = +m[1], y = +m[2], fs = +m[3];
      const t = el.replace(/<[^>]*>/g, '');
      const w = t.length ? fs * (t.charCodeAt(0) > 0x2e7f ? 1.0 : 0.55) : fs * 0.55;
      return [x, y - fs * 0.8, x + w, y + fs * 0.2];
    };
    const accs = [...svg.matchAll(/<text class="accidental"[^>]*>[^<]*<\/text>/g)].map(m => box(m[0]));
    const hdrs = [...svg.matchAll(/<text class="(?:timesig|keysig|clef)"[^>]*>[^<]*<\/text>/g)].map(m => box(m[0]));
    let n = 0;
    for (const a of accs) for (const h of hdrs) {
      if (a && h && a[0] < h[2] && h[0] < a[2] && a[1] < h[3] && h[1] < a[3]) n++;
    }
    return n;
  };
  for (const name of ['track_rpn_setup', 'modulation', 'track_conductor']) {
    const bytes = readFixture(name + '.mid');
    if (!bytes) continue;
    const g = makeCaller(mod);
    g.setMidi(bytes);
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svg = g.call('midi2jianpu_staff_svg', -1, 1) || '';
    const x0 = [...svg.matchAll(/class="accidental" x="(\d+)"/g)].map(m => +m[1]);
    check(x0.length > 0, `WASM ${name}.mid SVG 含临时记号`);
    check(!x0.includes(227), `WASM ${name}.mid 临时记号不再落 227（旧版压拍号）`, x0.slice(0, 3).join(','));
    check(overlap145(svg) === 0, `WASM ${name}.mid 临时记号与头部字盒零交叠`);
  }
}

// ---- v1.334.0：两位数拍号下 SVG 临时记号不压拍号（#146）----
{
  // 56 字节最小 SMF：12/8 + Db 大调（-5）+ 首音 E4 自然。
  // -5 调号 tsx = 150+44+5*9+12 = 251；「12」占 14.3px，
  // 旧版写死 tsx+10 = 261 令还原号压住「12」，按位数算两位起 8px → 267。
  const hex146 = "4d546864000000060000000101e0"
    + "4d54726b00000022"
    + "00ff58040c03180800ff5902fb0000ff510307a120"
    + "00904060836080400000ff2f00";
  const bytes146 = Uint8Array.from(hex146.match(/../g), b => parseInt(b, 16));
  const g146 = makeCaller(mod);
  g146.setMidi(bytes146);
  g146.setLyrics('');
  g146.setUseMidiLyrics(1);
  const svg146 = g146.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg146.includes('class="timesig" x="251" y="80" font-size="13">12<'),
        'WASM 12/8 拍号上排「12」落 x=251');
  check(svg146.includes('class="accidental" x="267"') &&
        !svg146.includes('class="accidental" x="261"'),
        'WASM 12/8 首音还原号按两位拍号宽夹到 x=267（旧版 261 压「12」）');
  const box146 = (el) => {
    const m = el.match(/x="(\d+)" y="(\d+)"[^>]*font-size="(\d+)"/);
    if (!m) return null;
    const x = +m[1], y = +m[2], fs = +m[3];
    const t = el.replace(/<[^>]*>/g, '');
    return [x, y - fs * 0.8, x + fs * (t.length ? (t.charCodeAt(0) > 0x2e7f ? 1.0 : 0.55) : 0.55), y + fs * 0.2];
  };
  const accs146 = [...svg146.matchAll(/<text class="accidental"[^>]*>[^<]*<\/text>/g)].map(m => box146(m[0]));
  const hdrs146 = [...svg146.matchAll(/<text class="(?:timesig|keysig|clef)"[^>]*>[^<]*<\/text>/g)].map(m => box146(m[0]));
  let hit146 = 0;
  for (const a of accs146) for (const h of hdrs146)
    if (a && h && a[0] < h[2] && h[0] < a[2] && a[1] < h[3] && h[1] < a[3]) hit146++;
  check(accs146.length > 0 && hit146 === 0, 'WASM 12/8 首音还原号与头部字盒零交叠');
}

// ---- v1.335.0：演奏法外推并入块高预算（#147）----
{
  // 随机小曲 seed 18010（655 字节 SMF）：低音谱表 C2 的 trill-mark 同侧有
  // 延音线，#142 外推 13px；旧版预算未含外推，墨迹 384 越过块底 380。
  const b64_147 =
    'TVRoZAAAAAYAAQACAeBNVHJrAAAASAD/AwlDb25kdWN0b3IA/1EDCSfAAP9YBAcDGAgA/1kCAwGaIP9YBAIDGAgA/1EDBoobiyD/WAQGAxgIiyD/WAQEAhgI'
    + 'AP8vAE1UcmsAAAIpAP8DBExlYWQAwCgAkCs3ALBlAACwZAAAsAYMALBlfwCwZH8MkDtgh0CAO0ANkD9ag2CAP0ACkD1fgVWAPUAAkC1IDpBAUYFw4CtFhVCA'
    + 'QEAAkEBtKOAAQHiAQEAAkEFkgSCAQUAAkEJfgSCAQkAHkENXeIBDQA2QRE0V4CtFQYArQACAREAIkEJHcJAoSA3gVTprgChAgg6AQkAEkENmgXCAQ0AKkENp'
    + 'MeAAQIETgENADpBIbmqQKFYK4CtFgWaAKEB4gEhAAJAoVA2QRUw84ABAgSeALUANgEVAAJBERIEggERAAJBDTIEggENAAJBDWSjgKzVrgChADYBDQACQQl0o'
    + '4FVKeIBCQACQQk0o4ABAeIBCQACQQEEo4FVKeIBAQAWQQlY34ABAgSeAQkAAkC0zDZBFSoFwgEVAB5BGUYNggEZAAJBIUoEggEhAAJBIZyjgVTp4gEhAAJBH'
    + 'UyjgAEB4gEdAAJBFUoEggEVAAJBDQ4EggENAAJBCVijgKzV4gEJAA5BDTXiAQ0APkEU8HOAAQDaQLz4egEVABpA9bIFwgD1ABpA9TDzgKzWBNIA9QAuQPG0e'
    + '4ABAWoA8QASQQDyBcOBVOoVQgEBADJA+VDzgK0WBNIA+QAmQQk4K4ABAIIAtQACAL0AAgEJACJBIP4FwgEhACpBISYFekC9SEuBVSoVQgEhAC5BMXnjgKzVb'
    + 'gC9Agg2ATEAGkEs8M+AAQIEagEtAAP8vAA==';
  const bin147 = atob(b64_147);
  const bytes147 = Uint8Array.from(bin147, c => c.charCodeAt(0));
  const g147 = makeCaller(mod);
  g147.setMidi(bytes147);
  g147.setLyrics('');
  g147.setUseMidiLyrics(1);
  const svg147 = g147.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg147.includes('data-mark="trill-mark" x="666" y="382"') &&
        svg147.includes('viewBox="0 0 1030 659"'),
        'WASM 外推的 trill-mark 并入块高：#148 精确弧几何 y=382 / 画布高 659');
  check(!svg147.includes('data-mark="trill-mark" x="666" y="385"'),
        'WASM #147 保守外推的 trill-mark 坐标不再出现');
}

// ---- v1.336.0：相邻弧线与演奏法/注记避让（#148）----
{
  // 随机小曲 seed 18030 / 18041：#148 改按同小节同谱表全部弧的真实贝塞尔
  // 几何迭代外推，注记-弧判据改闭区间；旧版 8 处红项全部归零。
  const cases148 = [
    ['18030', 'TVRoZAAAAAYAAQACAeBNVHJrAAAAVgD/AwlDb25kdWN0b3IA/1EDBhqAAP9YBAkDGAgA/1kCAAGQcP9YBAICGAgA/1EDBooblkD/WAQCAhgIAP9RAwehII8A/1gEBgMYCAD/UQMGihsA/y8ATVRyawAAAUMA/wMETGVhZADAKACQKzkAkEZXh0CARkAAkEVsgSCARUAAkERHgSCAREAAkERkgSCAREAAkEJkgSCAQkAAkERRgSCAREAAkEJbgSCAQkAOkEBVgWKAK0AAgEBAB5A8VIVQgDxAAZBAUniAQEACkD5RboA+QECQOEp4gDhACZA5QGuQLTaBcIAtQIJ1gDlABZA3XCqAN0AAkDNfh0CAM0ABkDdQgW+QL1aBcIAvQAGAN0AAkDVGg32ANUAekChZAZAzU4FwgDNAApAzRYNggDNABZA3SIFogDdADJA4SYIgkCtOhRSAKEA8gCtAgmiAOEALkDhth0CAOEAJkDhcgXCAOEACkDxigVqQIUd4gDxADZBAUYNggEBAAJBBY2uAIUA1gEFAAJBBQ4EggEFAAJBCaIEggEJAB5BDY4JUgENAAP8vAA==',
      'data-mark="accent" fill="none" points="872,255 882,259 872,263"',
      'viewBox="0 0 1030 676"'],
    ['18041', 'TVRoZAAAAAYAAQADAeBNVHJrAAAAPwD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAMBGAgA/1kCAADDQP9YBAUDGAiSYP9YBAkDGAgA/1EDC3GwAP8vAE1UcmsAAAF/AP8DBExlYWQAwAAAkD9BgSCAP0AAkEFSgSCAQUAAkD9DgSCAP0AJkD1kh0CAPUAKkEFag2CAQUAHkEFogXCAQUANkEBfeIBAQAeQPD94gDxAAJA4WHiAOEANkDlqgXCAOUALkDtsMoA7QASQO06DYIA7QAaQO0x4gDtAAJA6UYEggDpAAJA4bIEggDhAAJA4SYEggDhAA5A4VHiAOEAHkDQ/eIA0QA6QMlyHQIAyQAqQMT14gDFABJAwSYMwgDBADJAySYsggDJADZAzYodAgDNAB5A0YniANEAKkDBdeIAwQAmQMVOBPYAxQAOQME2BcIAwQACQMG2BIIAwQACQMGeBIIAwQACQMFOBIIAwQA2QMWCDUIAxQAKQNGqBcIA0QACQNEKBIIA0QACQNmeBIIA2QACQOD6BIIA4QAuQPFCBcIA8QAeQPF2BXIA8QB6QPWCHQIA9QACQPGmBIIA8QACQPGyBIIA8QACQPWqBIIA9QAeQPlmFSYA+QAD/LwBNVHJrAAAAYAD/AwVQaWFubwDBAACROU8AkTxXAJFAN4VQgUBAhVCBOUAAgTxAuCCROVMAkT08AJFAUYIsgTlAAIE9QIIsgUBAjgiROUEAkTw3AJFAQIQcgTxAAIFAQIQcgTlAAP8vAA==',
      'data-mark="accent" fill="none" points="478,60 488,64 478,68"',
      'viewBox="0 0 1030 796"'],
  ];
  for (const [sd, b64, artWant, boxWant] of cases148) {
    const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    const g = makeCaller(mod);
    g.setMidi(bytes);
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svg = g.call('midi2jianpu_staff_svg', -1, 1) || '';
    check(svg.includes(artWant) && svg.includes(boxWant),
      'WASM seed ' + sd + ' 弧线与演奏法/注记零交叠（#148）');
  }
}

// ---- v1.337.0：演奏法外推上限与精确记号盒（#149）----
{
  // 随机小曲 seed 18293：叠置同侧 tie 曾把 trill-mark 纵向推到 32px 以外；
  // #149 按精确文字盒求交并限制纵向 <=14px，超出改走横向让位。
  const cases149 = [
    ['18293', 'TVRoZAAAAAYAAQACAeBNVHJrAAAATwD/AwlDb25kdWN0b3IA/1EDB6EgAP9YBAwDGAgA/1kCBAGWQP9YBAQDGAiHQP9YBAUCGAgA/1EDCSfAuCD/WAQDAxgIAP9RAwaKGwD/LwBNVHJrAAAB/wD/AwRMZWFkAMAAALBlAACwZAAAsAYMALBlfwCwZH8HkEdVhVCAR0AJkEVdhVCARUAOkEdRgmDgKzWIIoBHQACQRkAo4FVKeIBGQACQRkoo4ABAeIBGQACQRkmBIJAoPwCARkAAkEVnKOBVOniARUAAkERnKOAAQHiAREAAkERTKOBVOniAREAKkERJgmjgAECEToAoQINqgERAApBDYIFwgENAApBETjzgVTqBNIBEQA2QQEk84CtFgTSAQEAEkDxPHuAAQFqAPEAKkDhgE+ArNTyAOEAAkDRRAJAtVgCQNmh44CtFgmiANkANkDc8POAAQIE0gDdAAJA1X4EggDVAAJA3SIEggDdAAJA3W4ETgDRADYA3QAKQOFaBcIA4QAaQNms84FVKgTSANkAFkDZHHuAAQFqANkAKkDZfg2CANkACkDVjUoAtQB6ANUAEkDZcgTTgVUqDApArRYEagDZAB5A6W4E04ABAhByAOkAAkDhNgSCAOEAAkDlLgR+AK0ABgDlAAJA5bIEggDlAB5A5SoFwgDlAD5A7VIExgDtADZA8UHiAPEAJkD1cgXCAPUABkDlcgXCAOUAGkDtDW4A7QACQKDQAkDlPgTTgVTqEHIAoQACAOUAPkDg+eOAAQC2QKDqBNIAoQIEHgDhAC5A8P1PgVUqBe4A8QAD/LwA=', 'data-mark="trill-mark" x="880" y="144"'],
    ['18447', 'TVRoZAAAAAYAAQADAeBNVHJrAAAARgD/AwlDb25kdWN0b3IA/1EDBhqAAP9YBAICGAgA/1kCAQCWQP9YBAYDGAgA/1EDC3GwoWD/WAQCAxgIAP9RAwknwAD/LwBNVHJrAAABVAD/AwRMZWFkAMATAJAvOAuQSkd4gEpADpBIYHiASEAAkEhqgSCASEAAkEdtgSCAR0AAkEU8gSCARUALkEFueIBBQAiQRU1MkCs9PIBFQACQR22BIIBHQACQRWaBIIBFQACQRmaBIIBGQAqQRk6DGoAvQACARkAAkCs3B5BGT4c5gCtAB4BGQDuQRWB4gEVAB5BHUIV/gCtAgUGAR0ACkEVHeIBFQAOQRkp4gEZAAZBHYSmAR0AAkBw/BJBDXINggENABZBHUHiAR0AAkEdBb4AcQIRhgEdABJBFWWuARUAAkEhrgSCASEAAkEZigSCARkAAkEVMgSCARUAFkEFnhzuAQUAAkDJUAJArVw2QO0OBY4AyQIFwgCtAAIA7QACQLzwPkDw8eIA8QA+QQEeBcIBAQAmQQkFRgEJAAJAfRQmQOmyBZ4AfQIFwgC9AAIA6QAD/LwBNVHJrAAAAXQD/AwVQaWFubwDBAACRMlMAkTVJAJE5SINggTJAAIE1QACBOUCDYJE1MgCROE0AkTxVg2CBNUAAgThAAIE8QINgkTdaAJE7RQCRPkmDYIE3QACBO0AAgT5AAP8vAA==', 'viewBox="0 0 1030 1161"'],
  ];
  for (const [sd, b64, want] of cases149) {
    const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    const g = makeCaller(mod);
    g.setMidi(bytes);
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svg = g.call('midi2jianpu_staff_svg', -1, 1) || '';
    check(svg.includes(want), 'WASM seed ' + sd + ' 演奏法留存在 30px 内（#149）');
  }
}

// ---- v1.338.0：大谱表多视觉行歌词撑开 gap（#150）----
{
  // rich seed 50005：staff1 歌词同行避让换行出第二视觉行、staff2 无歌词；旧版
  // gap 停在 64（staff2 顶 124）把第二行歌词压进低音谱表，新版撑到 82。
  const b64_150 = 'TVRoZAAAAAYAAQADAeBNVHJrAAAAXQD/AwlDb25kdWN0b3IA/1EDCSfAAP9YBAcDGAgA/1kC/QCnMP9YBAICGAiWQP9YBAMCGAiWQP9YBAkDGAgA/wYG5Ymv5q2MoWD/WAQJAxgIkHD/WAQMAxgIAP8vAE1UcmsAAAceAP8DBVBpYW5vAMAAAJBCeAD/BQPov5gAkEV4AJEmRniAQkAAgEVAAJBEQAD/BQPlpJyBcIBEQACQRngA/wUD5LiNeIBGQACQRmAA/wUD5pWFgXCARkAAkEhgAP8FD+aIquaWreaIluiAhemhtjyASEAAkERQAP8FA+aXtgCQR1A8gERAAIBHQACQQx4A/wUD5pyIAJBPHniAQ0AAgE9AAJBBQAD/BQPlpJyBcIBBQACQPS0A/wUD5LitAJBALYFwgD1AAIBAQACQQW4A/wUD5Y2XAJBNbniAQUAAgE1AAJA9YAD/BQbop4nooYx4gD1AAIEmQACQQW4A/wUJ6IqC5Y+z6L65PIBBQACQPUAA/wUJ55yL55yL5pyJgXCAPUAAkDkeAP8FA+S5oYFwgDlAAJA4HgD/BQnlj6XlrZDnlKiBcIA4QACQNlgA/wUD5Y+IPIA2QACQMkAA/wUD6aaWgXCAMkAAkDZ4AP8FA+WbnoFwgDZAgXCQOB4A/wUD57u/AJA8HniAOEAAgDxAeJBIHgD/BQPmmI4AkDweeIBIQACAPEAAkEZ4AP8FA+aVhTyARkAAkEJgAP8FA+S4nACQRmCBcIBCQACARkAAkERIAP8FA+WwjwCQS0iBcIBEQACAS0AAkEZgAP8FBueahOatjIFwgEZAAJBKWAD/BQbmjaLooYyBcIBKQACQSW4A/wUD5pe2gXCASUAAkEseAP8FA+eFpzyAS0AAkEpYAP8FFemhtuWHuuWwj+iKguWPs+i+ueeVjHiASkAAkEp4AP8FCeWtkOeUqOadpQCRJEY8gEpAAJBIeAD/BQnor43lj6XlrZAAkEt4gXCASEAAgEtAAJBKHgD/BQPpppZ4gEpAeJBMeAD/BQPlsI+BcIBMQACQSngA/wUG5q2M6K+NeIBKQACQSkgA/wUJ6KeJ6KGM5Y67PIBKQACBJEAAkE9AAP8FGOiHs+aNouihjOWIsOS4i+S4gOinhuiniXiAT0AAkE1IAP8FA+eFp3iATUAAkEtYAP8FD+WHuuWwj+iKguWPs+i+uYNggEtAAJBMQAD/BQPmmKgAkFNAgXCATEAAgFNAAJBCWAD/BQPpppYAkEZYAJEpRodAgEJAAIBGQACBKUAAkD5IAP8FCeiHs+aNouihjACRKUaCaIA+QACQPm4A/wUD5aScAJBCboVQgD5AAIBCQDyQQngA/wUD5pWFgXCAQkAAkEZIAP8FD+eUqOadpeaKiuatjOivjTyARkAAkElQAP8FBuW4puaSkXiASUCCaJBHHgD/BQPml7aBcIEpQINggEdAAJBLUAD/BQPov5iBcIBLQACQQkAA/wUD5L2VAJEpRoFwgEJAAJBCYAD/BQ/lsI/oioLlj7PovrnnlYwAkElggmiAQkAAgElAAJBELQD/BQbmiKrmlq14gERAAJBIHgD/BQ/liKvlrr3nnIvnnIvmnImBcIBIQACQSS0A/wUS5Y+l5a2Q55So5p2l5oqK5q2MeIBJQACQRUgA/wUD5Y+IeIBFQDyQSR4A/wUD5ZueAJBVHoVQgElAAIBVQACQR24A/wUD5LiNPIBHQACQSFAA/wUD5Y+IPIBIQACQRx4A/wUD5Y+IPIBHQACQSW4A/wUD5L2VPIBJQDyQTUAA/wUD5Y+IeIBNQACQUS0A/wUY5a2Q55So5p2l5oqK5q2M6K+N5bim5pKReIBRQACQT0AA/wUD5rGfPIBPQACQS2AA/wUD5aCqeIBLQACQS0gA/wUD5Y2XeIBLQIVQkE1IAP8FA+aYjgCQUEiCaIBNQACAUEAAkEweAP8FA+WyuDyATEAAkEpAAP8FA+aciACQUUB4gEpAAIBRQACQSGAA/wUD5LiceIBIQACQSlgA/wUD5pWFPIBKQACQTHgA/wUD5Y+IPIEpQACATEAAkD9YAP8FA+S4jTyAP0AAkEMtAP8FA+WPiIJogENAAJBEHgD/BQPlm56BcIBEQACQRW4A/wUD5piOeIBFQACQRW4A/wUD5bK4PIBFQACQRm4A/wUD5L2VeIBGQACQREgA/wUP5LiA6KeG6KeJ6KGM5Y67hVCAREAAkEZuAP8FA+WPiHiARkAAkEhgAP8FA+aYjniASEAAkEpYAP8FA+WknHiASkAAkExuAP8FDOatjOivjeWPpeWtkDyATEA8kEktAP8FCeiHs+aNouihjACRMkaBcIBJQACQSEgA/wUD6aOOPIBIQACQSm4A/wUD5piOgmiASkAAkEtuAP8FFeWIsOS4i+S4gOinhuinieihjOWOu3iAS0AAkEtIAP8FA+axn3iAS0AAkE1QAP8FA+aciIsggE1AAJBNSAD/BQPljZd4gE1AgXCQUXgA/wUD5pyIeIBRQACQVG4A/wUY55WM55Sa6Iez5o2i6KGM5Yiw5LiL5LiAPIBUQJZAgTJAAP8vAE1UcmsAAAD1AP8DBVBpYW5vAMEwAJEuVQCRMkIAkTVAjRCBLkAAgTJAAIE1QACRJ10AkSpWAJEuOo0QgSdAAIEqQACBLkCNEJEyUgCRNlAAkTk1h0CBMkAAgTZAAIE5QIdAkTVJAJE5SwCRPFeBcIE1QACBOUAAgTxAkHCRMlsAkTZXAJE5QYsggTJAAIE2QACBOUAAkS5FAJExTgCRNWSQcIEuQACBMUAAgTVAAJEkNACRJ10AkStYkHCBJEAAgSdAAIErQACRM1AAkTZPAJE6N4QcgTNAAIE2QACBOkCMVJEmTwCRKUsAkS1OhVCBJkAAgSlAAIEtQAD/LwA=';
  const bytes = Uint8Array.from(atob(b64_150), c => c.charCodeAt(0));
  const g = makeCaller(mod);
  g.setMidi(bytes);
  g.setLyrics('');
  g.setUseMidiLyrics(1);
  const svg = g.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg.includes('viewBox="0 0 1030 1585"'),
    'WASM seed 50005 大谱表多视觉行歌词撑开 gap（#150，画布高 1585）');
}

// ---- v1.339.0：跨声部歌词避让与 #138 判据方向（#151）----
{
  // rich seed 50031：3 声部 + 大谱表 + 175 音节歌词。旧版上一 part 歌词带压进
  // 下一 part 顶谱表向上墨迹（20 处：压 tie 8 / 符干 1 / 符头 4 / 加线 4），
  // 新版把上一 part 块高撑到 180（画布高 1194 -> 1224）。
  const b64_151 = 'TVRoZAAAAAYAAQAEAeBNVHJrAAAAQQD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAkDGAgA/1kC/QCQcP9YBAwDGAjDQP9YBAcDGAiNEP9YBAICGAgA/y8ATVRyawAAA0sA/wMFUGlhbm8AwBMAkFRIAP8FA+e7v3iAVECCaJBQQAD/BQPpppY8gFBAAJBRWAD/BQPpo46BcIBRQACQUkAA/wUD5LmhgXCAUkAAkFR4AP8FBuiKguWPswCQWHiBcIBUQACAWEAAkFJgAP8FA+WknIFwgFJAAJBSQAD/BQPmpbyBcIBSQACQUngA/wUD5piOgmiAUkAAkFF4AP8FBuihjOWOuzyAUUAAkD5IAP8FA+WgqoJogD5AAJBAQAD/BQPmnIg8gEBAAJA+WAD/BQPljZcAkEpYPIA+QACASkAAkDxuAP8FA+aXtjyAPEAAkEBQAP8FA+aciIsggEBAPJA/LQD/BQPkuaGDYIA/QACQPkgA/wUD5bCPgmiAPkAAkCZQAP8FA+aYpQCQKVA8gCZAAIApQACQJFgA/wUD5pyIh0CAJEAAkCZIAP8FGOWIq+Wuveeci+eci+acieayoeacieiiq4VQgCZAAJAnHgD/BQPpppYAkCsePIAnQACAK0AAkClIAP8FA+aYjoFwgClAAJAtUAD/BQbmiJbogIUAkDlQhVCALUAAgDlAAJApHgD/BQPov5gAkCweeIApQACALEAAkCZ4AP8FA+axnzyAJkAAkCV4AP8FA+mjjjyAJUAAkCceAP8FA+S4nIVQgCdAAJAoWAD/BQPljruFUIAoQACQJFgA/wUD5LmheIAkQACQJGAA/wUG5Ye65bCPg2CAJEAAkCRQAP8FA+WbvYVQgCRAAJAoYAD/BQznlKjmnaXmiormrYx4gChAAJAkWAD/BRLlj7PovrnnlYznlJroh7PmjaJ4gCRAAJAkSAD/BQPmlYWBcIAkQACQJEgA/wUV55qE5q2M6K+N5Y+l5a2Q55So5p2leIAkQACQJHgA/wUD5piOeIAkQACQJEgA/wUG6Iez5o2iAJAwSHiAJEAAgDBAAJAkWAD/BQPloKp4gCRAg2CQKEgA/wUD5LiNgXCAKEAAkExQAP8FA+S4rYFwgExAAJBQYAD/BQPkuK2BcIBQQACQUGAA/wUD54WnPIBQQACQUGAA/wUD5ZuegXCAUEAAkFFAAP8FA+aYqACQRUB4gFFAAIBFQACQUR4A/wUD5Y+IPIBRQAD/LwBNVHJrAAAAZgD/AwVQaWFubwDBAACRN1UAkTtEAJE+VwCxCxSIOIE3QACBO0AAgT5AnniRKFgAkStPAJEvNIVQgShAAIErQACBL0CHQLELbp9wkTtRAJE/PwCRQleNEIE7QACBP0AAgUJAAP8vAE1UcmsAAAEcAP8DBVdlZGdlAMIAAJI/WoNggj9AAJJISYFwgkhAgXCSR0OBcIJHQIFwkjtkg2CCO0AAkkZGg2CCRkAAkjBAg2CCMEAAkjxIg2CCPEAAkkM/g2CCQ0AAkkZRgXCCRkCBcJIyQIFwgjJAgXCSR0eDYIJHQACSQUSDYIJBQACSPGOBcII8QIFwkkhCgXCCSECBcJJGW4FwgkZAgXCSPl+DYII+QACSO12DYII7QACSPj6DYII+QACSQEyBcIJAQIFwkkhHgXCCSECBcJI0YYFwgjRAgXCSSD+BcIJIQIFwkkZbgXCCRkCBcJI6T4FwgjpAgXCSNGSBcII0QIFwkj9WgXCCP0CBcJJCP4FwgkJAgXCSPl+DYII+QAD/LwA=';
  const bytes = Uint8Array.from(atob(b64_151), c => c.charCodeAt(0));
  const g = makeCaller(mod);
  g.setMidi(bytes);
  g.setLyrics('');
  g.setUseMidiLyrics(1);
  const svg = g.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg.includes('viewBox="0 0 1030 1224"'),
    'WASM seed 50031 跨声部歌词避让撑开块高（#151，画布高 1224）');
}

// ---- v1.340.0：注记抬升按 part 自身墨迹（#152）----
{
  // rich seed 50031 / 50037：旧版 annLift 是整个系统一把尺子，part1 的注记
  // 被 part0 的高音抬走反而压住自己 part 的音符（50031 的 ff 压住本 part
  // 符头 ×2 与加线 ×1；50037 的 p 压住本 part tie ×2）。新版按 part 自身
  // 墨迹（含本 part 上方弧线）判交叠并只抬本 part 的注记。
  const cases152 = [
    ['50031', 'TVRoZAAAAAYAAQAEAeBNVHJrAAAAQQD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAkDGAgA/1kC/QCQcP9YBAwDGAjDQP9YBAcDGAiNEP9YBAICGAgA/y8ATVRyawAAA0sA/wMFUGlhbm8AwBMAkFRIAP8FA+e7v3iAVECCaJBQQAD/BQPpppY8gFBAAJBRWAD/BQPpo46BcIBRQACQUkAA/wUD5LmhgXCAUkAAkFR4AP8FBuiKguWPswCQWHiBcIBUQACAWEAAkFJgAP8FA+WknIFwgFJAAJBSQAD/BQPmpbyBcIBSQACQUngA/wUD5piOgmiAUkAAkFF4AP8FBuihjOWOuzyAUUAAkD5IAP8FA+WgqoJogD5AAJBAQAD/BQPmnIg8gEBAAJA+WAD/BQPljZcAkEpYPIA+QACASkAAkDxuAP8FA+aXtjyAPEAAkEBQAP8FA+aciIsggEBAPJA/LQD/BQPkuaGDYIA/QACQPkgA/wUD5bCPgmiAPkAAkCZQAP8FA+aYpQCQKVA8gCZAAIApQACQJFgA/wUD5pyIh0CAJEAAkCZIAP8FGOWIq+Wuveeci+eci+acieayoeacieiiq4VQgCZAAJAnHgD/BQPpppYAkCsePIAnQACAK0AAkClIAP8FA+aYjoFwgClAAJAtUAD/BQbmiJbogIUAkDlQhVCALUAAgDlAAJApHgD/BQPov5gAkCweeIApQACALEAAkCZ4AP8FA+axnzyAJkAAkCV4AP8FA+mjjjyAJUAAkCceAP8FA+S4nIVQgCdAAJAoWAD/BQPljruFUIAoQACQJFgA/wUD5LmheIAkQACQJGAA/wUG5Ye65bCPg2CAJEAAkCRQAP8FA+WbvYVQgCRAAJAoYAD/BQznlKjmnaXmiormrYx4gChAAJAkWAD/BRLlj7PovrnnlYznlJroh7PmjaJ4gCRAAJAkSAD/BQPmlYWBcIAkQACQJEgA/wUV55qE5q2M6K+N5Y+l5a2Q55So5p2leIAkQACQJHgA/wUD5piOeIAkQACQJEgA/wUG6Iez5o2iAJAwSHiAJEAAgDBAAJAkWAD/BQPloKp4gCRAg2CQKEgA/wUD5LiNgXCAKEAAkExQAP8FA+S4rYFwgExAAJBQYAD/BQPkuK2BcIBQQACQUGAA/wUD54WnPIBQQACQUGAA/wUD5ZuegXCAUEAAkFFAAP8FA+aYqACQRUB4gFFAAIBFQACQUR4A/wUD5Y+IPIBRQAD/LwBNVHJrAAAAZgD/AwVQaWFubwDBAACRN1UAkTtEAJE+VwCxCxSIOIE3QACBO0AAgT5AnniRKFgAkStPAJEvNIVQgShAAIErQACBL0CHQLELbp9wkTtRAJE/PwCRQleNEIE7QACBP0AAgUJAAP8vAE1UcmsAAAEcAP8DBVdlZGdlAMIAAJI/WoNggj9AAJJISYFwgkhAgXCSR0OBcIJHQIFwkjtkg2CCO0AAkkZGg2CCRkAAkjBAg2CCMEAAkjxIg2CCPEAAkkM/g2CCQ0AAkkZRgXCCRkCBcJIyQIFwgjJAgXCSR0eDYIJHQACSQUSDYIJBQACSPGOBcII8QIFwkkhCgXCCSECBcJJGW4FwgkZAgXCSPl+DYII+QACSO12DYII7QACSPj6DYII+QACSQEyBcIJAQIFwkkhHgXCCSECBcJI0YYFwgjRAgXCSSD+BcIJIQIFwkkZbgXCCRkCBcJI6T4FwgjpAgXCSNGSBcII0QIFwkj9WgXCCP0CBcJJCP4FwgkJAgXCSPl+DYII+QAD/LwA=', 'viewBox="0 0 1030 1224"'],
    ['50037', 'TVRoZAAAAAYAAQAEAeBNVHJrAAAAUwD/AwlDb25kdWN0b3IA/1EDCSfAAP9YBAwDGAgA/1kC+wGWQP9YBAQCGAitAP9YBAQDGAiHQP9YBAQCGAieAP9YBAICGAiPAP9YBAMCGAgA/y8ATVRyawAAA94A/wMFUGlhbm8AwCgAkEstAP8FA+eFp4sggEtAAJBNWAD/BQPmpbwAkFFYg2CATUAAgFFAAJBRHgD/BRLmnaXmiormrYzor43luKbmkpEAkFUegXCAUUAAgFVAAJBRQAD/BQPnu7+FUIBRQACQLEgA/wUD5bCPAJAvSIdAgCxAAIAvQACQKm4A/wUD5oiRPIAqQACQK0gA/wUD5Y+IgXCAK0AAkC8tAP8FA+WknHiAL0AAkC8eAP8FA+S5oYNggC9AAJAzUAD/BQPmsZ88gDNAAJAkUAD/BQPml7aHQIAkQDyQJEAA/wUD5pyIPIAkQACQKB4A/wUD5Zu9AJAcHniAKEAAgBxAAJAqHgD/BQzpobblh7rlsI/oioJ4gCpAgXCQLFAA/wUD5LmhPIAsQACQKngA/wUD5L2VPIAqQACQKVAA/wUD5pilPIApQACQKVAA/wUD5pe2PIApQACQJ24A/wUD5pioeIAnQACQSUAA/wUD5Litg2CASUAAkEVuAP8FA+S9lXiARUAAkENYAP8FA+aYpYdAgENAAJBDQAD/BQPmnIgAkDdAeIBDQACAN0AAkERYAP8FA+aciHiAREAAkEN4AP8FA+eFpwCQSnh4gENAAIBKQACQUngA/wUD5LicPIBSQACQTkAA/wUD5bK4g2CATkAAkE0tAP8FCeinieihjOWOuwCQWS2BcIBNQACAWUAAkE9uAP8FD+aIluiAhemhtuWHuuWwjwCQQ254gE9AAIBDQACQS1gA/wUD6aOOAJA/WDyAS0AAgD9AjwCQSW4A/wUD5Zu9eIBJQACQTWAA/wUV5Yiw54m55Yir5a6955yL55yL5pyJh0CATUCEHJBJLQD/BQPkuaEAkD0tPIBJQACAPUAAkEdQAP8FA+WknACQU1CBcIBHQACAU0CBcJAzYAD/BQPmmKgAkDZgPIAzQACANkAAkDd4AP8FEuiiq+aIquaWreaIluiAhemhtoNggDdAAJA4QAD/BQnmnInooqvmiKoAkDtAeIA4QACAO0AAkDdQAP8FA+S5oTyAN0B4kEV4AP8FA+i/mACQSXg8gEVAAIBJQACQSUAA/wUD6aOOPIBJQIQckEh4AP8FA+aVhTyASEAAkEctAP8FA+aYjniAR0AAkE9IAP8FA+alvHiAT0AAkFMtAP8FD+WPpeWtkOeUqOadpeaKijyAU0AAkFN4AP8FA+e7v3iAU0CFUJBPLQD/BQPmnIiBcIBPQACQT0AA/wUY55qE5q2M6K+N5Y+l5a2Q55So5p2l5oqKPIBPQACQT1gA/wUJ6KeJ6KGM5Y67eIBPQAD/LwBNVHJrAAAAzQD/AwVQaWFubwDBMACRN1kAkTtYAJE+SwCxCxSWQIE3QACBO0AAgT5AjwCROEYAkTtiAJE/XodAgThAAIE7QACBP0CHQJEpMwCRLT8AkTBMg2CBKUAAgS1AAIEwQIkwsQtugXCRKjoAkS4+AJExModAgSpAAIEuQACBMUAAkShfAJEsWwCRL0CDYIEoQACBLEAAgS9AiyCRJlIAkSpfAJEtZINggSZAAIEqQACBLUCaIJE6PQCRPkUAkUE6iyCBOkAAgT5AAIFBQAD/LwBNVHJrAAABXwD/AwVXZWRnZQDCAACSQT+BcIJBQIFwkjdkg2CCN0AAkjFjgXCCMUCBcJIyR4FwgjJAgXCSP0iBcII/QIFwkkBEgXCCQECBcJI6VIFwgjpAgXCSOVKBcII5QIFwkkBhgXCCQECBcJI2WoNggjZAAJIwVoFwgjBAgXCSRESBcIJEQIFwkjtJg2CCO0AAkjtXg2CCO0AAkjpegXCCOkCBcJI+YYFwgj5AgXCSMEeBcIIwQIFwkj5Mg2CCPkAAkkZVg2CCRkAAkj1cg2CCPUAAkjFkg2CCMUAAkkFbg2CCQUAAkkdZgXCCR0CBcJI3X4NggjdAAJJGYYFwgkZAgXCSQ02BcIJDQIFwkkI9g2CCQkAAkjdJg2CCN0AAkjpMgXCCOkCBcJIzS4NggjNAAJIwVoFwgjBAgXCSRVKBcIJFQIFwkjtDgXCCO0CBcJI7WoNggjtAAJI5UoNggjlAAP8vAA==', 'viewBox="0 0 1030 1666"'],
  ];
  for (const [sd, b64, vb] of cases152) {
    const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    const g = makeCaller(mod);
    g.setMidi(bytes);
    g.setLyrics('');
    g.setUseMidiLyrics(1);
    const svg = g.call('midi2jianpu_staff_svg', -1, 1) || '';
    check(svg.includes(vb),
      'WASM seed ' + sd + ' 注记按 part 抬升后画布高符合（#152）：' + vb);
  }
}

// ---- v1.340.1：注记抬升按 part 自身弧线（#153，v1.340.0 回归）----
{
  // rich seed 50041：v1.340.0 把上方弧线混进系统级 arcInk[sys]（top 已加
  // partOffset），注记抬升段又按 part 迭代并减回 partOffset，part1 的弧顶
  // 被 part2 的 partOffset 减成 -166，整系统下移 137px（281 处坐标错）。
  const bytes153 = Uint8Array.from(atob('TVRoZAAAAAYAAQAEAeBNVHJrAAAAOAD/AwlDb25kdWN0b3IA/1EDBhqAAP9YBAYDGAgA/1kC/AGhYP9YBAkDGAiQcP9YBAYDGAgA/y8ATVRyawAAAP0A/wMETGVhZADASYJokEceAJA7HoFwgEdAAIA7QACQR248gEdAAJBISINggEhAAJBIHgCQSx6BcIBIQACAS0AAkElQPIBJQACQM2CLIIAzQACQVGCLIIBUQACQQi08gEJAAJA+LYFwgD5AAJBCboFwgEJAAJBCUDyAQkAAkENQPIBDQACQRR6BcIBFQACQRG6CaIBEQACQRXgAkDl4PIBFQACAOUAAkElAgmiASUAAkEduAJBTboFwgEdAAIBTQHiQR1g8gEdAAJBGWDyARkAAkDEthVCAMUCCaJAvYHiAL0AAkDNAeIAzQACQM1A8gDNAAJA3YDyAN0AA/y8ATVRyawAAAHcA/wMFUGlhbm8AwQCLIJEvVwCRM2IAkTZVhVCBL0AAgTNAAIE2QIVQkSVOAJEoUACRLGOCaIElQACBKEAAgSxAiDiRL00AkTJiAJE2P5BwgS9AAIEyQACBNkAAkSo/AJEtSwCRMWGFUIEqQACBLUAAgTFAAP8vAE1UcmsAAACtAP8DBVdlZGdlAMIAAJJATYFwgkBAgXCSRUmBcIJFQIFwkjFGg2CCMUAAkkU+g2CCRUAAkkJCg2CCQkAAkjFJg2CCMUAAkjJYgXCCMkCBcJJHXINggkdAAJI9Y4Nggj1AAJI3RYNggjdAAJIxPYNggjFAAJJDQYNggkNAAJJAQYNggkBAAJI0ToNggjRAAJJHPIFwgkdAgXCSRF6DYIJEQACSM0OBcIIzQAD/LwA='), c => c.charCodeAt(0));
  const g153 = makeCaller(mod);
  g153.setMidi(bytes153);
  g153.setLyrics('');
  g153.setUseMidiLyrics(1);
  const svg153 = g153.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg153.includes('viewBox="0 0 1030 1060"'),
    'WASM seed 50041 跨 part 弧线不误抬整系统（#153，画布 1060）');
}

// ---- v1.341.0：跨声部注记避让向下墨迹（#154）----
{
  // rich seed 50048：part1 的 Chorus 2 / Cdim 注记压住 part0 低音谱表
  // 的符头 / 下加线 / 符干 / 演奏法共 22 处；#154 按 x 交叠撑开上一 part
  // 块高，画布从 778 变为 802。
  const bytes154 = Uint8Array.from(atob('TVRoZAAAAAYAAQADAeBNVHJrAAAAmQD/AwlDb25kdWN0b3IA/1EDB6EgAP9YBAQDGAgA/1kCAgGPAP9YBAMCGAgA/wZI6LaF6ZW/5Lit5paH5q616JC95ZCN56ew6LaF6ZW/5Lit5paH5q616JC95ZCN56ew6LaF6ZW/5Lit5paH5q616JC95ZCN56ewAP8GCENob3J1cyAyoWD/WAQMAxgIlkD/WAQEAxgIAP8vAE1UcmsAAAFwAP8DBVBpYW5vAMAoAJBLHgCQTx4AsAscg2CAS0AAgE9AAJBKLTyASkAAkE5QgXCATkA8kFJ4eIBSQACQQG54gEBAAJA+QHiAPkAAkDpAAJA9QHiAOkAAgD1AAJA8SHiAPEAAkEBIPIBAQACQQUA8gEFAAJBCboFwgEJAAJBCYHiAQkAAkCUegXCAJUAAkCRugXCAJEAAkCRIPIAkQACQJkA8gCZAAJAqSACQNkg8gCpAAIA2QACQKXiCaIApQACQJ0CBcIAnQACQJWA8gCVAAJAkQACQJ0A8gCRAAIAnQACQJkA8gCZAAJArLYsggCtAAJBBeIJogEFAAJA9SHiAPUAAkD9gAJBLYDyAP0AAgEtAAJBAHoVQgEBAPJA/bniAP0AAkDJug2CAMkAAkDEtALALXYVQgDFAAJAvLYJogC9AAJAtHodAgC1AAJAvHjyAL0CBcJAtQACQOUA8gC1AAIA5QACQLliHQIAuQAD/LwBNVHJrAAAA1wD/AwVXZWRnZQDCAACSNF6DYII0QACSN0SBcII3QIFwkj9XgXCCP0CBcJIyPINggjJAAJI/Q4Nggj9AAJIxXINggjFAAJJCTIFwgkJAgXCSR0SDYIJHQACSOz+BcII7QIFwkkRRgXCCRECBcJJGWINggkZAAJI/RINggj9AAJI2XIFwgjZAgXCSPWGBcII9QIFwkjxVgXCCPECBcJI1VINggjVAAJJETINggkRAAJI4YoNggjhAAJI2TYFwgjZAgXCSP0iBcII/QIFwkjpGg2CCOkAA/y8A'), c => c.charCodeAt(0));
  const g154 = makeCaller(mod);
  g154.setMidi(bytes154);
  g154.setLyrics('');
  g154.setUseMidiLyrics(1);
  const svg154 = g154.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg154.includes('viewBox="0 0 1030 802"'),
    'WASM seed 50048 跨声部注记避开上一 part 向下墨迹（#154，画布 802）');
}

// ---- v1.342.0：跨谱表上方弧线避让歌词 / 演奏法，反向侧弧线避让记号（#155）----
{
  // rich seed 50044：staff2 的 F3 上方 tie 弧顶钻进 staff1 歌词「春」字盒。
  const bytes155 = Uint8Array.from(atob('TVRoZAAAAAYAAQADAeBNVHJrAAAAdwD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAICGAgA/1kC+wCHQP9YBAMCGAiWQP9YBAwDGAgA/wYY6LaF6ZW/5Lit5paH5q616JC95ZCN56ewrQD/WAQDAhgIAP8GBEHmrrWLIP9YBAQDGAiPAP9YBAQDGAgA/y8ATVRyawAAAxQA/wMJ5Li75peL5b6LAMAAAJA1bgD/BQPnhacAsAsog2CANUAAkDlIAP8FA+S4rYE4sEB/giiAOUAAkD1uAP8FA+aYpYVCsEAAhV6APUAAkC5AAP8FA+aYjgCQIkCDYIAuQACAIkAAkCxAAP8FA+S4jYJogCxAAJAsUAD/BQPmnIiDYIAsQACQLVgA/wUD5bCPPIAtQACQLEgA/wUD54WnPIAsQACQKngA/wUD5LiciyCAKkAAkCtIAP8FA+mjjoNdsEB/h0OAK0AAkE4eAP8FA+aYjgCQQh6BbrBAAAKwC3CJMIBOQACAQkAAkEpuAP8FDOW4puaSkeWIsOeJuYFwgEpAAJBIUAD/BQPlpJyDYIBIQACQRngA/wUD5LitPIBGQACQQh4A/wUD5Litg2CAQkAAkEZYAP8FBuWIsOeJuXiARkAAkEoeAP8FGOeci+acieayoeacieiiq+aIquaWreaIlgCQPh48gEpAAIA+QACQQ2AA/wUD5Y2XAJErRoNggENAAJBBbgD/BQPloKqCaIBBQACQRW4A/wUD5Y+IgmiARUAAkERAAP8FA+WwjzyAREAAkEVQAP8FA+mjjniARUA8kEh4AP8FA+aIkTyASEAAkExQAP8FBuW4puaSkYIusEB/gTKATEAAkEt4AP8FA+WbnjyAS0AAkElIAP8FA+i/mIFwgElAAJBHbgD/BQPlj4g8gEdAAJBDeAD/BQnogIXpobblh7o8gENAAJBUQAD/BQPlj4gAkEhAAJEnRjyAVEAAgEhAAJBUHgD/BRjoioLlj7PovrnnlYznlJroh7PmjaLooYwAkFcegnOwQAAxgStAPIBUQACAV0B4kFRgAP8FA+S4rTyAVEAAkFJYAP8FGOeci+acieayoeacieiiq+aIquaWreaIloFwgFJAAJEyRoFwkEN4AP8FD+eJueWIq+Wuveeci+eci4NggENAAJA/HgD/BQzotoXplb/nmoTmrYw8gD9AAJA+HgD/BQPpo454gD5AAJBCYAD/BQPlpJw8gSdAAIBCQIdAgTJAAP8vAE1UcmsAAAEAAP8DBVBpYW5vAMEwAJEsPgCRMFAAkTNFALELFINggSxAAIEwQACBM0CDYJEmVACRKjQAkS1EiyCBJkAAgSpAAIEtQACRJzsAkSs9AJEuN4sggSdAAIErQACBLkAAkSZCAJEpRQCRLTyFUIEmQACBKUAAgS1AkHCRM0MAkTZSAJE6VoFwsQtug2CBM0AAgTZAAIE6QJBwkStgAJEvRgCRMlGFUIErQACBL0AAgTJAhVCRJ1cAkSpbAJEuS4NggSdAAIEqQACBLkCDYJEvRgCRMlgAkTZTgXCBL0AAgTJAAIE2QIVQkS1JAJEwUACRNEWBcIEtQACBMEAAgTRAAP8vAA=='), c => c.charCodeAt(0));
  const g155 = makeCaller(mod);
  g155.setMidi(bytes155);
  g155.setLyrics('');
  g155.setUseMidiLyrics(1);
  const svg155 = g155.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg155.includes('viewBox="0 0 1030 1231"'),
    'WASM seed 50044 跨谱表上方 tie 避让歌词（#155，画布 1231，旧版 1221）');
}

// ---- v1.344.0：跨声部注记避让向下弧线量纲、弧面端点相接（#157）----
{
  // rich seed 50517：#154 注记避让的向下弧线 y 从初始 STAFF_GAP 换算到
  // 最终 gap（旧版少 (staff-1)*(gapPrev-64)=55px），注记整体下移。
  const bytes157a = Uint8Array.from(atob('TVRoZAAAAAYAAQAEAeBNVHJrAAAAXQD/AwlDb25kdWN0b3IA/1EDCSfAAP9YBAcDGAgA/1kCAQGnMP9YBAkDGAihYP9YBAQCGAiPAP9YBAQCGAgA/wYY6LaF6ZW/5Lit5paH5q616JC95ZCN56ewAP8vAE1UcmsAAATCAP8DBVBpYW5vAMAAAJBQLQD/BQPnu78AkStGALAHDTyAUEAAkE9uAP8FA+WPiACQQ254gE9AAIBDQACQUS0A/wUD6aaWAJBYLTyAUUAAgFhAAJBNYAD/BQPmmI6BcIBNQACQUUAA/wUD5Y+IeIBRQDyQUFAA/wUP6KKr5oiq5pat5oiW6ICFeIBQQACQUC0A/wUD5bCPeIBQQACQTngA/wUD5pyIPIBOQACQTS0A/wUD5pyIgXCATUAAkEkeAP8FA+aYpXiASUAAkEgeAP8FA+eFpzyASEAAkEhQAP8FA+WgqniASEAAkEpIAP8FDOeVjOeUmuiHs+aNojyASkAAkEhYAP8FFeeUmuiHs+aNouihjOWIsOS4i+S4gACQPFh4gEhAAIA8QACQRWAA/wUY6IqC5Y+z6L6555WM55Sa6Iez5o2i6KGMAJEmRoFwgEVAAJBHHgD/BQPmlYU8gEdAeJBDLQD/BQ/luKbmkpHliLDnibnliKt4gENAAJBHLQD/BQPmmI4AkEstPIBHQACAS0AAkEd4AP8FEueci+acieayoeacieiiq+aIqoFwgStAAIBHQACQS1gA/wUJ5pat5oiW6ICFAJBOWHiAS0AAgE5AAJBPQAD/BQPnu7+BcIBPQACQTm4A/wUD5pilgXCATkAAkFJIAP8FBuaKiuatjACQVkg8gFJAAIBWQACQVB4A/wUD5oiReIBUQACQUFAA/wUD5ZueAJBTUDyAUEAAgFNAAJErRoIskDtYAP8FA+aciACQL1iBcIA7QACAL0AAkD8tAP8FA+WPiHiAP0AAkENYAP8FA+aYqACQR1iBcIBDQACAR0AAkENAAP8FEueJueWIq+Wuveeci+eci+aciYFwgENAeJA/HgD/BQnooqvmiKrmlq2BcIA/QACQPmAA/wUS5bim5pKR5Yiw54m55Yir5a69eIA+QACQPXgA/wUD6aaWPIEmQACAPUAAkEZYAP8FCeW4puaSkeWIsACRJEaBcIBGQACQR2AA/wUD6aaWhVCAR0AAkEZYAP8FA+S4jYJogEZAAJBCSAD/BQPpo46CaIErQIJogEJAAJA+HgD/BQbor43luKZ4gD5AAJBBeAD/BQPkvZUAkTFGeIBBQACQQG4A/wUD5pilgmiAQEAAkDweAP8FA+S4rTyAPEAAkEBYAP8FA+aVhTyAQEAAkD5uAP8FA+alvDyAPkAAkD5uAP8FA+WPiDyAPkAAkD9YAP8FA+i/mHiAP0AAkENIAP8FA+WPiACQN0iBcIEkQHiAQ0AAgDdAAJBFSAD/BQPkvZWDELAHWoJAgEVAAJBDYAD/BQPmnIh4gENAAJA/HgD/BQPmlYU8gD9AAJBDLQD/BQPml7YAkEYtPIBDQACARkAAkENIAP8FBueJueWIqwCRJUaGabBAf4UmsEAAgnGAQ0AAkSpGgXCBMUAAkENIAP8FBuiiq+aIqniAQ0AAkERuAP8FA+eFp3iAREAAkEZ4AP8FDOmhtuWHuuWwj+iKgoNggSVAg2CARkAAkEUtAP8FA+S4jTyARUAAkEdYAP8FA+mmljyAR0CCLJBDbgD/BRXlj7PovrnnlYznlJroh7PmjaLooYw8gENAjwCBKkAA/y8ATVRyawAAAIAA/wMFUGlhbm8AwTAAkTdHAJE6VQCRPjQAsQsUjRCBN0AAgTpAAIE+QJogkTo1AJE9YwCRQWCEHIE6QACBPUAAgUFAh3yxC26VSJEkOgCRJzoAkStYh0CBJEAAgSdAAIErQIdAkTtfAJE/WgCRQjuHQIE7QACBP0AAgUJAAP8vAE1UcmsAAAEdAP8DBVdlZGdlAMIAAJI+QIFwgj5AgXCSRkCBcIJGQIFwkjpMg2CCOkAAkjlJgXCCOUCBcJJIW4FwgkhAgXCSN0+BcII3QIFwkkRWgXCCRECBcJJFR4FwgkVAgXCSPEKBcII8QIFwkjNTgXCCM0CBcJI8SIFwgjxAgXCSSEiBcIJIQIFwkkQ+g2CCREAAkkdCgXCCR0CBcJI1R4FwgjVAgXCSMliDYIIyQACSREyDYIJEQACSP0WDYII/QACSQGGBcIJAQIFwkjRHgXCCNECBcJIyXINggjJAAJI5RINggjlAAJJIVINggkhAAJI9YINggj1AAJJAP4FwgkBAgXCSSFKBcIJIQIFwkjk8g2CCOUAAkkhBg2CCSEAA/y8A'), c => c.charCodeAt(0));
  const g157a = makeCaller(mod);
  g157a.setMidi(bytes157a);
  g157a.setLyrics('');
  g157a.setUseMidiLyrics(1);
  const svg157a = g157a.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg157a.includes('viewBox="0 0 1030 1307"'),
    'WASM seed 50517 注记避让向下弧线量纲换算（#157，画布 1307，旧版 1293）');
}
{
  // rich seed 50520：staff2 上方 tie 终点 x=754 恰落在 staff1 歌词字盒左缘
  // 754 上。旧版开区间跳过，SVG 里真实相交；#157 按闭区间口径撑 gap。
  const bytes157b = Uint8Array.from(atob('TVRoZAAAAAYAAQADAeBNVHJrAAAAUwD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAkDGAgA/1kCBAGyUP9YBAkDGAiQcP9YBAYDGAiWQP9YBAkDGAgA/wYFVmVyc2WQcP9YBAMCGAgA/y8ATVRyawAABJUA/wMETGVhZADAMACQPG4A/wUM6Iez5o2i6KGM5YiweIA8QACQPG4A/wUD5ZueeIA8QACQQG4A/wUD5qW8hVCAQEAAkD9uAP8FA+aYpQCQRm6CaIA/QACARkAAkEN4AP8FDOWIsOeJueWIq+WuvQCQRniBcIBDQACARkCBcJBHWAD/BQPmlYV4gEdAAJBGHgD/BQ/otoXplb/nmoTmrYzor414gEZAAJBEQAD/BQPlsI88gERAAJBIWAD/BQnor43lj6XlrZA8gEhAAJEnRoMkkD1gAP8FA+e7vwCQRGA8gD1AAIBEQACQPmAA/wUD5rGfgXCAPkAAkD54AP8FA+aYpQCQSng8gD5AAIBKQACQPFgA/wUD6aOOPIA8QACQOy0A/wUD5Y67eIA7QIVQkDdQAP8FA+aYjjyAN0AAkDt4AP8FA+WbnoJogDtAAJA7UAD/BQPnhac8gDtAAJBLLQD/BQPnu7+BcIBLQACQTC0A/wUJ55Sa6Iez5o2igXCATEAAkFBYAP8FA+WgqoJogFBAAJBQeAD/BQPpo44AkFR4gXCBJ0B4gFBAAIBUQACQTC0A/wUD6aOOeIBMQACQSh4A/wUM6ICF6aG25Ye65bCPeIBKQACQTngA/wUD5pioAJBaeHiATkAAgFpAAJBOYAD/BQ/nlJroh7PmjaLooYzliLCCaIBOQACQUHgA/wUD5pWFeIBQQACQVG4A/wUJ6K+N5Y+l5a2QPIBUQACQVG4A/wUD54WnPIBUQACQTmAA/wUM6L6555WM55Sa6IezhVCATkAAkE94AP8FA+aYpYFwgE9AAJBLHgD/BQPlj4iCaIBLQACQS0gA/wUD5rGfAJBOSIFwgEtAAIBOQACQTB4A/wUS5Y+l5a2Q55So5p2l5oqK5q2MAJBAHniATEAAgEBAAJBMSAD/BQPlpJyCaIBMQACQSEAA/wUD5pWFPIBIQACQRlgA/wUD5L2VPIBGQACQRmAA/wUD5Y+IPIBGQACQRkgA/wUG5bim5pKRg2CARkAAkEZ4AP8FA+i/mBOwQH+FPYBGQACQSh4A/wUS6KKr5oiq5pat5oiW6ICF6aG2PIBKQACQSG4A/wUD5oiReIBIQACQPUgA/wUV5o2i6KGM5Yiw5LiL5LiA6KeG6KeJErBAf4IhsEAAebBAf4IkgD1AAJBBSAD/BQPkuJx4gEFAAJBCWAD/BRXplb/nmoTmrYzor43lj6XlrZDnlKgMsEAAgwGwQABTgEJAAJBDUAD/BQzlj7PovrnnlYznlJo8gENAAJA/eAD/BQbmiKrmlq08gD9AAJA/YAD/BQPmmI48gD9AAJBBLQD/BRjmnaXmiormrYzor43luKbmkpHliLDnibk8gEFAAJA/QAD/BQnmkpHliLDnibmBcIA/QACQQ2AA/wUD5LicgXCAQ0AAkEN4AP8FA+S4rYJogENAAJBBYAD/BQPkuaGFUIBBQACQQW4A/wUP55yL55yL5pyJ5rKh5pyJgXCAQUAAkEAeAP8FA+e7v4FwgEBAAJBEbgD/BQPloKoAkTJGiyCARECFUIEyQAD/LwBNVHJrAAAAswD/AwVQaWFubwDBMACxCxSQcJEwYwCRMzsAkTdNiDiBMEAAgTNAAIE3QIg4kTVKAJE4VgCRPEKQcIE1QACBOEAAgTxAAJEkNgCRKFQAkStTiDixC26IOIEkQACBKEAAgStAiyCRKE4AkSxhAJEvQ4sggShAAIEsQACBL0AAkTk6AJE9YwCRQDSIOIE5QACBPUAAgUBAiDiROVUAkT1VAJFAWYVQgTlAAIE9QACBQEAA/y8A'), c => c.charCodeAt(0));
  const g157b = makeCaller(mod);
  g157b.setMidi(bytes157b);
  g157b.setLyrics('');
  g157b.setUseMidiLyrics(1);
  const svg157b = g157b.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg157b.includes('viewBox="0 0 1030 1186"'),
    'WASM seed 50520 弧面端点相接闭区间避让（#157，画布 1186，旧版 1180）');
}

// ---- v1.346.0：跨谱表弧进演奏法避让视野、跨声部演奏法 vs 上挂弧线（#159）----
{
  // rich seed 50839：staff1 深音的下挂延音线压住 staff2 音符上方的 accent。
  // rigs 按 staff 分键查不到别的谱表伸过来的弧；#159 把同小节全部谱表的
  // 弧合并成一张表（ev.y 已含谱表偏移，纯拼接），accent 让位。
  const bytes159a = Uint8Array.from(atob('TVRoZAAAAAYAAQADAeBNVHJrAAAASQD/AwlDb25kdWN0b3IA/1EDB6EgAP9YBAQCGAgA/1kCAQCeAP9YBAQCGAgA/wYEQeauta0A/1gEBAMYCI8A/1gEAwIYCAD/LwBNVHJrAAAB1wD/AwVHcmFuZADAAINgkD9gPIA/QACQP0iHQIA/QACQP0CBcIA/QHiQPVA8gD1AAJBESDyAREAAkEMth0CAQ0AAkEMeeIBDQACQRy0+sEB/OoBHQACQSEiDYIBIQACQRGA8gERAPJBIbgCQPG48gEhAAIA8QACQMi14gDJAAJAzeIIMsEAAhTSAM0AAkDJYgXCAMkCBcJAzYIFwgDNAAJAxHgCQNR54gDFAAIA1QACQSliHQIBKQACQRkg8gEZAAJBCeACQRXiDYIBCQACARUAAkEAeeIBAQACQQVA8gEFAAJBBUACQSFCBcIBBQACASEAAkERAh0CAREA8kEhAg2CASEAAkExgeIBMQACQSHg8gEhAAJBEboFwgERAAJAlHoNggCVAAJAkUDyAJEAAkChueIAoQACQKXh4gClAAJArWHiAK0AAkC9QPIAvQACQR0CBcIBHQACQQ0A8gENAAJBDSACQR0iDYIBDQACAR0AAkEJQPIBCQACQRkA8gEZAAJBHWDyAR0AAkEVYgXCARUAAkEkegXCASUAAkEtggXCAS0AAkE0ePIBNQIJokE9AeIBPQACQTVgAkFlYPIBNQACAWUAAkFEePIBRQACQUEg8gFBAAP8vAE1UcmsAAACaAP8DBVBpYW5vAMEwALELFJ4AkSRGAJEoNwCRK1uHQIEkQACBKEAAgStAh0CROEYAkTxhAJE/Y4VQsQtuiTCBOEAAgTxAAIE/QACRJ04AkSo6AJEuOYNggSdAAIEqQACBLkCSYJEmTwCRKToAkS1bgXCBJkAAgSlAAIEtQIVQkTdHAJE6NwCRPkSFUIE3QACBOkAAgT5AAP8vAA=='), c => c.charCodeAt(0));
  const g159a = makeCaller(mod);
  g159a.setMidi(bytes159a);
  g159a.setLyrics('');
  g159a.setUseMidiLyrics(1);
  const svg159a = g159a.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg159a.includes('viewBox="0 0 1030 763"'),
    'WASM seed 50839 跨谱表弧进演奏法避让视野（#159，画布 763）');
}
{
  // rich seed 50992：part0 staff2 的 accent 压住 part1 staff1 和弦上挂
  // 延音线。#151 只管歌词带、#154 只管注记带；#159 把上一 part 向下墨迹
  // （含演奏法 / 向下弧线）对下一 part 向上墨迹的避让补上。
  const bytes159b = Uint8Array.from(atob('TVRoZAAAAAYAAQAEAeBNVHJrAAAAkwD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAcDGAgA/1kC/QEA/wYw6LaF6ZW/5Lit5paH5q616JC95ZCN56ew6LaF6ZW/5Lit5paH5q616JC95ZCN56ewpzD/WAQMAxgIw0D/WAQMAxgIw0D/WAQCAhgIAP8GCENob3J1cyAyh0D/WAQEAhgIngD/WAQEAhgIAP8vAE1UcmsAAAO6AP8DCeS4u+aXi+W+iwDAEwCQMmAAsAsogXCAMkB4kDFIPIAxQACQMHiBcIAwQACQLlh4gC5AAJAqbgCQLm54gCpAAIAuQACQKHiBcIAoQACQJniBcIAmQACQJUh4gCVAAJAmLQCQLS14gCZAAIAtQACQJUA8gCVAAJEsRniQM1h4gDNAAJAxWIFwgDFAAJAxSACQNEh4gDFAAIA0QACQLR6BcIAtQACQKWA8gClAAJArWIFwgCtAAJApYDyAKUCBcJApQHiAKUAAkCVgPIAlQACQKVA8gClAAIEsQACQS0gAkS5GPIBLQIFwkElIPIBJQACQSy08gEtAAJBLSDyAS0AAkEoeAJBNHjyASkAAgE1AeJBKHniASkAAkEluPIBJQACQSC2BcIBIQACQSUCBcIBJQACQSlg8gEpAeJBJQHiASUAAkEtIPIBLQACBLkAAkCtuAJEnRjyAK0AAkCtYeIArQACQL2CCaIAvQACQL2CFUIAvQACQMy2CaIAzQACQMR4AkD0eh0CAMUAAgD1AgXCQM0A8gDNAAJAxLQCRKUZ4gDFAAJAtbodAgC1AAJApeIJogSdAgmiAKUAAkC1gh0CALUAAkClAPIApQACQKXg8gClAAIEpQACQLC2HQIAsQACQLHiCaIAsQACQKx6HQIArQINgkCcteIAnQACQTWCDYIBNQIsgkFFgh0CAUUAAkDNQAJErRniAM0AAkDVgeIA1QACQOS0AkD0tgXCAOUAAgD1AAJA7LQCQLy2LIIA7QACAL0AAkDctAJA6LXiAN0AAgDpAAJA7YINggDtAAJA/SIIYsAtxUIA/QIsggStAAJAweACQM3iBcIAwQACAM0AAkDEehVCAMUAAkC1QPIAtQIJokC9QPIAvQACQQh4AkEkeAJEoRjyAQkAAgElAAJBEbniAREAAkEYePIBGQACQR2AAkE5gPIBHQACATkAAkEceg2CAR0AAkEktPIBJQHiBKEAAkFBYAJEwRoFwgFBAAJBRHoNggFFAAJBPeINggE9AeJBOUACQUlB4gE5AAIBSQACQUHh4gFBAAJBRSDyAUUCBcJBQWDyAUEAAkEMtAJBPLYFwgENAAIBPQACQQ0gAkE9Ig2CAQ0AAgE9Ah0CQQngAkEV4PIBCQACARUA8kD5gAJAyYHiBMEAAgD5AAIAyQACQKHiDYIAoQACQJEiBcIAkQACQJR48gCVAAJAleIdAgCVAAJAkbgCQJ248gCRAAIAnQACQJmA8gCZAAJAobjyAKEAA/y8ATVRyawAAAPgA/wMFUGlhbm8AwQCaIJE8SACRQFQAkUNRgySBPEAAgUBAAIFDQIlskTxCAJE/RgCRQ16FUIE8QACBP0AAgUNAkHCROkUAkT1TAJFBRZZAgTpAAIE9QACBQUAAkTJZAJE1SwCROWKLIIEyQACBNUAAgTlAiyCRJFMAkSg/AJErXpZAgSRAAIEoQACBK0CWQJE3SQCROkgAkT5IiyCBN0AAgTpAAIE+QIsgkSc1AJEqQwCRLkCDYIEnQACBKkAAgS5AkmCROVUAkTxjAJFARI8AgTlAAIE8QACBQEAAkS9PAJEzQQCRNmCHQIEvQACBM0AAgTZAAP8vAE1UcmsAAAJPAP8DBVdlZGdlAMIAAJI4ZIFwgjhAgXCSRUCDYIJFQACSQWSDYIJBQACSOkuBcII6QIFwkjE/g2CCMUAAkjpMg2CCOkAAkjdYg2CCN0AAkkVfg2CCRUAAkkg9g2CCSEAAkkBCgXCCQECBcJJBV4FwgkFAgXCSOkmDYII6QACSNUWBcII1QIFwkj5AgXCCPkCBcJI+V4Nggj5AAJI/SoNggj9AAJI6P4FwgjpAgXCSQUKBcIJBQIFwkjBRgXCCMECBcJJFRIFwgkVAgXCSM02BcIIzQIFwkjtGg2CCO0AAkkRQg2CCREAAkjtfg2CCO0AAkjNGg2CCM0AAkkRag2CCREAAkj5dgXCCPkCBcJJBP4NggkFAAJI5SoNggjlAAJJCXoNggkJAAJJBYYNggkFAAJI1S4FwgjVAgXCSMU6BcIIxQIFwkj8+g2CCP0AAkjhigXCCOECBcJI0XINggjRAAJJHXINggkdAAJI4V4NggjhAAJI6UoNggjpAAJJDQIFwgkNAgXCSNUGDYII1QACSQ0+BcIJDQIFwkjtVgXCCO0CBcJJGS4NggkZAAJJBTIFwgkFAgXCSMUqBcIIxQIFwkjVXg2CCNUAAkkJWg2CCQkAAkj1YgXCCPUCBcJJBYoNggkFAAJI6SoNggjpAAJIxV4FwgjFAgXCSQkmBcIJCQIFwkkBjgXCCQECBcJIxPoNggjFAAJI5T4NggjlAAJI7RoFwgjtAgXCSNEiBcII0QIFwkkJig2CCQkAAkjZFg2CCNkAAkjVNgXCCNUAA/y8A'), c => c.charCodeAt(0));
  const g159b = makeCaller(mod);
  g159b.setMidi(bytes159b);
  g159b.setLyrics('');
  g159b.setUseMidiLyrics(1);
  const svg159b = g159b.call('midi2jianpu_staff_svg', -1, 1) || '';
  check(svg159b.includes('viewBox="0 0 1030 2103"'),
    'WASM seed 50992 跨声部演奏法避让上挂弧线（#159，画布 2103）');
}

// ---- v1.347.0：手动弱起写回先于量化（#160，与 CLI 同序修复）----
{
  // v1.324.0（#137）曾把网页端弱起统一到「量化之后」（与旧 CLI 同序），
  // 但那正是残缝根因：quantizeTiming 的「小节线归位」读小节网格，手动值
  // 后落时看见的还是自动判定旧网格，midi_lyric_grace --pickup 2 末小节
  // 印 -%%。现在两端一起先落：网页同款素材同款拍数也必须无碎尾。
  const bytes160 = readFixture('midi_lyric_grace.mid');
  const auto160 = (() => {
    const g = makeCaller(mod);
    g.setMidi(bytes160);
    g.setLyrics('');
    return g.call('midi2jianpu_parse', -1, 1) || '';
  })();
  const render160 = (beats) => {
    mod._midi2jianpu_set_pickup(beats);
    const g = makeCaller(mod);
    g.setMidi(bytes160);
    g.setLyrics('');
    const t = g.call('midi2jianpu_parse', -1, 1) || '';
    mod._midi2jianpu_set_pickup(-1);
    return t;
  };
  const t160 = render160(2);
  check(t160.includes('弱起 2 拍') && !t160.includes('-%%'),
    'WASM 手动 2 拍弱起先落量化，末小节不再印 -%% 碎尾（#160）');
  check(t160.includes('6  |'),
    'WASM 末小节干净印 6（#160，旧序为 -%% 6）', t160.slice(-200));
  check(render160(-1) === auto160,
    '复位自动后输出回到默认版式（弱起开关无状态残留）');
}

if (failures.length) {
  console.log(`X ${failures.length} 项失败`);
  process.exit(1);
}
console.log('全部通过');
