#!/usr/bin/env python3
"""三端歌词落位一致：HTML / MusicXML / 命令行统计（v1.137.0 起）。

钉三件事：

  1. **每一行的词序列必须相同**。HTML 按「轨 + 声部」成块，MusicXML 在同一个
     `<part>` 里按小节 + 声部交错，两边的整体顺序天生不同；能对齐的是每一行
     （HTML 的 `.track` 块 ↔ MusicXML 的 `<voice>`）内部逐字相同。
  2. **字数必须相同**。少了是丢词，多了是同一个字被画了两遍。
  3. **命令行说「挂上 K 字」时，K 必须等于谱面上真正印出来的字数**。前两轮
     的缺陷都栽在这一点上：字挂在「不印词的那一列」上，统计照算、页面全空。
     命令行**不打印**这句话时同样算失败（v1.223.0：此前 `if m and …` 把缺值
     当通过——这一条会 0 样本空转）。

素材表本身也要有覆盖硬约束（v1.223.0）：每一类自检（chord / merge / voice /
grace / pitch0）都必须有至少 N 份素材，类别不认识也算失败。否则把 CASES 里的
`kind` 全改成同一类、或整表清空，各条自检就一起空转，而通过行仍写「0 处不一致」。

历史上撞过的三个坑（都已闭环，表内素材分别守着）：

  * v1.137.0 和弦列丢词：`chordColumn()` 的歌词形参被写死成空串，
    「主旋律轨本身就是和弦」时整行歌词在 HTML 里凭空消失。
  * v1.138.0 带词的同音仍合并：`5 5` -> `5 -` 之后第二个字的词位没了。
  * v1.139.0 同轨复调的副声部丢词：`assignLyrics` 把词铺在「旋律轨的全部
    音头」上，输出层却只给声部 1 印词——`track_pedal.mid` 的 8 个字只印 3 个。
  * v1.139.0 倚音占词位：倚音不占一列，却算了一个音头，整句词从那里往后错开。
  * v1.140.0 合法 MIDI 音高 0（C-1）被 HTML 当成休止符占位，四个字只印后三个。

每份素材各带一条**自检**，防止本闸空转：

  * `chord`：至少有一个**挂着词的和弦列**。素材被换掉、或和弦列重新丢词，
    这一条先红。
  * `merge`：带词时的词位必须**多于**不带词时，也就是同音合并确实被第二个
    字的音节挡住了。
  * `voice`：至少**两行**挂着词，也就是字确实铺到了副声部上。
  * `pitch0`：MusicXML 里真有 C-1，且 HTML 至少挂上一个字。

用法：
  python tests/check_lyric_sync.py              # 校验表内素材
  python tests/check_lyric_sync.py --self-test  # 纯逻辑自测
  python tests/check_lyric_sync.py --exe PATH   # 指定可执行文件
"""
import glob
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

# 表内素材：`kind` 决定这条用例的自检口径（见文件头）。
CASES = [
    ("pedal.mid", [], "主旋律轨是两个三音和弦", "chord"),
    ("sostenuto.mid", [], "声部1 只有一个和弦列", "chord"),
    ("html_dots.mid", [], "主旋律轨混有 3 个和弦列", "chord"),
    ("xml_structure.mid", [], "主旋律轨混有 1 个和弦列", "chord"),
    ("karaoke.mid", ["--track", "2"], "用 --track 指到纯和弦的钢琴轨", "chord"),
    ("parts.mid", ["--track", "2"], "多声部素材里的伴奏轨", "chord"),
    ("retrigger.mid", [], "主旋律轨头两个音同音相接", "merge"),
    ("sample.mid", [], "第 3 小节有一对同音相接", "merge"),
    ("track_pedal.mid", [], "延音踏板把单线旋律撑成 3 个声部", "voice"),
    ("poly_gate.mid", [], "同轨两条各 12 音的音线", "voice"),
    ("stray_pedal.mid", [], "同轨 3 个声部、7 个音头", "voice"),
    ("port_standard.mid", [], "同轨 2 个声部各 1 个音", "voice"),
    ("overfull.mid", [], "主旋律轨里有一个倚音", "grace"),
    ("pitch0.mid", [], "四个合法 MIDI 音高 0~3，pitch 0 是 C-1", "pitch0"),
]

COL_SPLIT = "<span class='note "
LYRIC = re.compile(r"class='lyric'>(.*?)</span>")
XML_TEXT = re.compile(r"<text>(.*?)</text>")
XML_NOTE = re.compile(r"<note>(.*?)</note>", re.S)
# `<voice>` 是 xs:string，不是整数：`+2` 与 `2` 是两个声部名（v1.220.0 在
# check_xml_staff.py 上踩过同一坑）。这里按字符串原样读，只去两端空白。
XML_VOICE = re.compile(r"<voice>([^<]*)</voice>")
PITCH0 = re.compile(r"<step>C</step><octave>0</octave>")
SLOT = re.compile(r"class='lyric'>")
PLACED = re.compile(r"共\s*(\d+)\s*字，挂上\s*(\d+)\s*字")

# 每类自检至少要有的素材份数。素材表的 kind 被改错、或整表清空时，
# 各条「防空转」的自检会一起空转（v1.223.0）。
KIND_MIN = {"chord": 6, "merge": 2, "voice": 4, "grace": 1, "pitch0": 1}


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


def html_columns(body):
    """把 HTML 谱面按音符列切开，返回 [(是否和弦列, 歌词文本), ...]。"""
    out = []
    for chunk in body.split(COL_SPLIT)[1:]:
        cls = chunk[:chunk.find("'")]
        m = LYRIC.search(chunk)
        out.append((cls.startswith("chordcol"), m.group(1) if m else ""))
    return out


def html_rows(body):
    """HTML 按「轨 + 声部」成块，返回每个块里的非空词序列。"""
    rows = []
    for block in body.split("class='track'")[1:]:
        words = tuple(t for t in LYRIC.findall(block) if t.strip())
        if words:
            rows.append(words)
    return rows


def xml_rows(body):
    """MusicXML 按 `<part>` 分块、块内按 `<voice>` 分组，返回非空词序列。

    单声部 part 不写 `<voice>`（旧版逐字节输出不能变），一律当声部 1。
    """
    rows = []
    for part in body.split("<part ")[1:]:
        groups = {}
        order = []
        for note in XML_NOTE.findall(part):
            m = XML_TEXT.search(note)
            if not m or not m.group(1).strip():
                continue
            v = XML_VOICE.search(note)
            key = v.group(1).strip() if v else ""
            key = key or "1"
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(m.group(1))
        for key in order:
            rows.append(tuple(groups[key]))
    return rows


def compare(html_body, xml_body):
    """返回 (html 行序列, xml 行序列, 挂着词的和弦列数)。"""
    chord_lyrics = sum(1 for is_chord, t in html_columns(html_body)
                       if is_chord and t.strip())
    return html_rows(html_body), xml_rows(xml_body), chord_lyrics


def slot_count(html_body):
    """HTML 里的词位总数（含空词位）。判同音合并有没有被抑制就看它。"""
    return len(SLOT.findall(html_body))


# ---- 内置歌词（0x05）页眉 / 警告 / 实印同口径（v1.285.0） ----
# 旧页眉只说「MIDI 内置（10 音节）」、网页提示栏只说「自带 10 个歌词音节」，
# 谱面只印得出 8 个字时一处也不说；现在页眉必须把「挂上几字、几字没有音头
# 可挂」说清楚，且与 CLI stderr 警告、HTML 实印非空词数三方一致。
BUILTIN_HDR = re.compile(r"歌词：MIDI 内置（(\d+) 音节([^）]*)）")
BUILTIN_WARN = re.compile(
    r"(\d+) 个歌词字没有音头可挂（共 (\d+) 字，挂上 (\d+) 字）")
MIN_BUILTIN_PIECES = 12     # 实测 15 份带内置歌词的素材
MIN_BUILTIN_SKIP = 2        # 其中真丢字的（twolyrics / html_meta_inject / track_leak）

# ---- 外部歌词页眉（v1.286.0）：格式 + 挂上数 ----
# 旧页眉把外部歌词一律写成「歌词：外部 LRC」——贴 JSON 时与同页提示栏
# 「按 JSON 解析」自相矛盾（v1.175.0 修过网页端同一句话，页眉漏了）；外部
# 歌词丢字时只报「外部 LRC」，CLI 已有「N 个歌词字没有音头可挂」的警告、
# 网页 lyric_info 已报挂上数，页眉一个字都不说（#97 的另一端）。
EXT_HDR = re.compile(r"歌词：外部 (LRC|JSON)(?:（(\d+) 字([^）]*)）)?")
MIN_EXT_PIECES = 16        # 实测 18 份（14 组 CASES + 4 份内存样本）
MIN_EXT_SKIP = 10          # 实测 16 份真丢字


def external_errors(label, header, stderr_text, printed, want_fmt):
    """检查一份外部歌词谱：页眉格式、CLI 警告、HTML 实印字数三方对账。"""
    errs = []
    m = EXT_HDR.search(header or "")
    if not m:
        return ["%s：页眉找不到「歌词：外部 LRC/JSON」——无法对账" % label]
    if m.group(1) != want_fmt:
        errs.append("%s：页眉把外部歌词标成 %s，实际按 %s 解析"
                    % (label, m.group(1), want_fmt))
    w = BUILTIN_WARN.search(stderr_text or "")
    if w:
        skipped, wt, placed = int(w.group(1)), int(w.group(2)), int(w.group(3))
        if m.group(2) is None:
            errs.append("%s：丢了 %d 字，页眉却没写挂上数（页眉：%s）"
                        % (label, skipped, m.group(0)))
        else:
            if int(m.group(2)) != wt:
                errs.append("%s：警告说共 %d 字，页眉说 %s 字"
                            % (label, wt, m.group(2)))
            want = "，挂上 %d 字，%d 字没有音头可挂" % (placed, skipped)
            if want not in m.group(3):
                errs.append("%s：页眉没写出与警告同组的「%s」（页眉：%s）"
                            % (label, want, m.group(0)))
        if printed != placed:
            errs.append("%s：警告说挂上 %d 字，HTML 实印 %d 字"
                        % (label, placed, printed))
    else:
        if m.group(2) is not None:
            errs.append("%s：没有丢字却写了挂上数（页眉：%s）" % (label, m.group(0)))
    return errs


def builtin_errors(label, header, stderr_text, printed):
    """检查一份内置歌词谱：页眉、CLI 警告、HTML 实印字数三方对账。

    printed 是 HTML 里非空的 class='lyric' 个数（空词位是延续占位，不算字）。
    警告出现时页眉必须逐字写出同一组数（挂上 Y 字，K 字没有音头可挂）；
    没有警告时页眉不许出现「挂上」后半句，且实印数 == 音节总数。
    """
    errs = []
    m = BUILTIN_HDR.search(header or "")
    if not m:
        return ["%s：页眉找不到「歌词：MIDI 内置（N 音节…）」——无法对账" % label]
    total = int(m.group(1))
    tail = m.group(2)
    w = BUILTIN_WARN.search(stderr_text or "")
    if w:
        skipped, wt, placed = int(w.group(1)), int(w.group(2)), int(w.group(3))
        if wt != total:
            errs.append("%s：警告说共 %d 字，页眉说 %d 音节" % (label, wt, total))
        want = "，挂上 %d 字，%d 字没有音头可挂" % (placed, skipped)
        if want not in tail:
            errs.append("%s：页眉没写出与警告同组的「%s」（页眉：%s）"
                        % (label, want, m.group(0)))
        if printed != placed:
            errs.append("%s：警告说挂上 %d 字，HTML 实印 %d 字"
                        % (label, placed, printed))
    else:
        if "挂上" in tail:
            errs.append("%s：没有丢字却写了挂上数（页眉：%s）" % (label, m.group(0)))
        if printed != total:
            errs.append("%s：没有丢字警告，但页眉 %d 音节、HTML 实印 %d 字"
                        % (label, total, printed))
    return errs


def coverage_errors(cases):
    """素材表自身的覆盖：每类自检都不能空转，类别也不许写错（v1.223.0）。"""
    if not cases:
        return ["素材表为空：本闸一次都不会跑（不是通过）"]
    counts = {}
    for row in cases:
        counts[row[3]] = counts.get(row[3], 0) + 1
    out = []
    for kind, need in KIND_MIN.items():
        got = counts.get(kind, 0)
        if got < need:
            out.append("素材表里 %s 类只有 %d 份，应至少 %d 份——这类自检空转"
                       % (kind, got, need))
    unknown = sorted(set(counts) - set(KIND_MIN))
    if unknown:
        out.append("素材表里有未知的自检类别 %s：这些行只会走默认分支" % unknown)
    return out


def make_lrc(path):
    """40 个互不相同的汉字，一音一字时不会因重字掩盖错位。"""
    syl = "".join(chr(0x4E00 + i) for i in range(40))
    with open(path, "w", encoding="utf-8") as f:
        f.write("[00:00.00]" + syl + "\n")


def self_test():
    fails = 0
    total_items = 0
    good_html = ("<div class='track'>"
                 "<span class='note chordcol'><span class='core'><span class='stack'>"
                 "<span class='tone'></span></span></span>"
                 "<span class='lyric'>甲</span></span>"
                 "<span class='note quarter'><span class='core'></span>"
                 "<span class='lyric'></span></span>"
                 "<span class='note quarter'><span class='core'></span>"
                 "<span class='lyric'>乙</span></span>"
                 "</div>")
    good_xml = ('<part id="P1">'
                "<note><lyric><text>甲</text></lyric></note>"
                "<note><lyric><text>乙</text></lyric></note>"
                "</part>")

    def expect(name, cond, extra=""):
        nonlocal fails, total_items
        total_items += 1
        if cond:
            print("  [PASS] " + name)
        else:
            print("  [FAIL] " + name + ("  " + extra if extra else ""))
            fails += 1

    hr, xr, cl = compare(good_html, good_xml)
    expect("正常单声部：两行识别成一条词序列",
           hr == xr == [("甲", "乙")] and cl == 1, "%r / %r / %d" % (hr, xr, cl))

    bad = good_html.replace("<span class='lyric'>甲</span>",
                            "<span class='lyric'></span>")
    hr, xr, cl = compare(bad, good_xml)
    expect("和弦列丢词：行序列不等，且「挂着词的和弦列」归零",
           hr != xr and cl == 0, "%r / %r / %d" % (hr, xr, cl))

    pad = "<div class='track'><span class='note chordcol'>" \
          "<span class='lyric'> </span></span></div>"
    hr, xr, cl = compare(pad + good_html, good_xml)
    expect("空白歌词列既不算词、也不算和弦列",
           hr == xr == [("甲", "乙")] and cl == 1, "%r / %r / %d" % (hr, xr, cl))

    # 多声部：HTML 按声部成块、XML 按小节 + 声部交错，整体顺序不同不算错
    two_html = ("<div class='track'><span class='note quarter'>"
                "<span class='lyric'>甲</span></span>"
                "<span class='note quarter'><span class='lyric'>戊</span></span></div>"
                "<div class='track'><span class='note quarter'>"
                "<span class='lyric'>乙</span></span>"
                "<span class='note quarter'><span class='lyric'>己</span></span></div>")
    two_xml = ('<part id="P1">'
               "<note><lyric><text>甲</text></lyric></note>"
               "<note><voice>2</voice><lyric><text>乙</text></lyric></note>"
               "<note><lyric><text>戊</text></lyric></note>"
               "<note><voice>2</voice><lyric><text>己</text></lyric></note>"
               "</part>")
    hr, xr, _ = compare(two_html, two_xml)
    expect("多声部：行间顺序不同不算错，按行对齐",
           sorted(hr) == sorted(xr) == [("乙", "己"), ("甲", "戊")],
           "%r / %r" % (hr, xr))

    # 副声部丢词（v1.139 的形态）：XML 有两行、HTML 只剩一行
    drop_html = ("<div class='track'><span class='note quarter'>"
                 "<span class='lyric'>甲</span></span>"
                 "<span class='note quarter'><span class='lyric'>戊</span></span></div>"
                 "<div class='track'><span class='note quarter'>"
                 "<span class='lyric'></span></span></div>")
    hr, xr, _ = compare(drop_html, two_xml)
    expect("副声部丢词：行序列不等",
           sorted(hr) != sorted(xr), "%r / %r" % (hr, xr))

    # 同一行内部顺序错乱必须报出来（行内是严格序列，不是集合）
    swap_html = good_html.replace(">甲<", ">TMP<").replace(">乙<", ">甲<") \
                         .replace(">TMP<", ">乙<")
    hr, xr, _ = compare(swap_html, good_xml)
    expect("同一行内两个字对调：行序列不等",
           hr != xr, "%r / %r" % (hr, xr))

    # 词位计数：merge 类用例靠它判「同音合并有没有被抑制」
    merged_html = good_html.replace(
        "<span class='lyric'>乙</span>",
        "<span class='lyric'>乙</span></span>"
        "<span class='note quarter'><span class='core'></span>"
        "<span class='lyric'>丙</span>")
    expect("词位计数只数 class='lyric' 的列，合并被抑制时变多",
           slot_count(good_html) == 3 and slot_count(merged_html) > 3,
           "%d / %d" % (slot_count(good_html), slot_count(merged_html)))

    # 音高 0（C-1）在 MusicXML 的 <octave> 里表示不了（合法区间 0~9），
    # v1.204.0 起按整八度折回成 C0 记谱，音级不变。这里同时守住「别把普通
    # C4 当成它」——C4 的八度是 4，与折回后的 0 仍可区分。
    pitch0_xml = "<note><pitch><step>C</step><octave>0</octave></pitch></note>"
    pitch4_xml = "<note><pitch><step>C</step><octave>4</octave></pitch></note>"
    expect("音高 0 在 MusicXML 里折成 C0，别把普通 C 当成它",
           bool(PITCH0.search(pitch0_xml)) and not PITCH0.search(pitch4_xml))

    # `<voice>` 是 xs:string：`+2` 不能当整数 2 去归一，否则两个声部被并成一行，
    # 逐行比对就少了一行（v1.220.0 在 check_xml_staff.py 上踩过同一坑）。
    plus_xml = ('<part id="P1">'
                "<note><lyric><text>甲</text></lyric></note>"
                "<note><voice>+2</voice><lyric><text>乙</text></lyric></note>"
                "</part>")
    expect("schema 词法：<voice>+2</voice> 是另一个声部，不并进声部 1",
           xml_rows(plus_xml) == [("甲",), ("乙",)], "%r" % (xml_rows(plus_xml),))

    pad_xml = ('<part id="P1">'
               "<note><lyric><text>甲</text></lyric></note>"
               "<note><voice> 2 </voice><lyric><text>乙</text></lyric></note>"
               "</part>")
    expect("schema 词法：<voice> 两端空白照 xs:string 去空白后仍分开",
           xml_rows(pad_xml) == [("甲",), ("乙",)], "%r" % (xml_rows(pad_xml),))

    # 内置歌词三方对账（v1.285.0）：页眉 / 警告 / 实印必须同口径。
    hdr_ok = "歌词：MIDI 内置（10 音节，挂上 8 字，2 字没有音头可挂，另 1 轨的 10 个音节已忽略）"
    warn_ok = "警告: 2 个歌词字没有音头可挂（共 10 字，挂上 8 字）"
    expect("内置歌词：扣掉2字后页眉与警告同组、实印数一致",
           builtin_errors("t", hdr_ok, warn_ok, 8) == [],
           "%r" % (builtin_errors("t", hdr_ok, warn_ok, 8),))
    expect("内置歌词：全挂上时不写挂上后半句、实印==音节",
           builtin_errors("t", "歌词：MIDI 内置（5 音节）", "", 5) == [])
    expect("内置歌词：旧页眉只说音节总数必须报",
           builtin_errors("t", "歌词：MIDI 内置（10 音节）", warn_ok, 8) != [])
    expect("内置歌词：页眉说挂上8字而实印7字必须报",
           builtin_errors("t", hdr_ok, warn_ok, 7) != [])
    expect("内置歌词：没有警告却写了挂上数必须报",
           builtin_errors("t", hdr_ok, "", 8) != [])

    # 外部歌词页眉（v1.286.0）：格式 + 挂上数。
    ext_ok = "歌词：外部 JSON（10 字，挂上 8 字，2 字没有音头可挂）"
    expect("外部歌词：JSON 页眉格式对、挂上数与警告同组",
           external_errors("t", ext_ok, warn_ok, 8, "JSON") == [],
           "%r" % (external_errors("t", ext_ok, warn_ok, 8, "JSON"),))
    expect("外部歌词：页眉写 LRC 而实际按 JSON 解析必须报",
           external_errors("t", ext_ok.replace("JSON", "LRC"), warn_ok, 8, "JSON")
           != [])
    expect("外部歌词：丢字却没写挂上数必须报",
           external_errors("t", "歌词：外部 JSON", warn_ok, 8, "JSON") != [])
    expect("外部歌词：页眉挂上数与警告不等必须报",
           external_errors("t",
                           "歌词：外部 JSON（10 字，挂上 7 字，3 字没有音头可挂）",
                           warn_ok, 8, "JSON") != [])
    expect("外部歌词：全挂上时写挂上数必须报",
           external_errors("t", ext_ok, "", 8, "JSON") != [])
    expect("外部歌词：全挂上时无括号且实印相符则通过",
           external_errors("t", "歌词：外部 JSON", "", 3, "JSON") == [])

    # 素材表覆盖：整表清空 / 缺类 / 类别写错，都必须报「空转」而不是通过。
    expect("素材表为空报未核", coverage_errors([]) != [])
    expect("素材表缺 merge 类报空转",
           any("merge" in e for e in coverage_errors(
               [("a.mid", [], "", "chord")])))
    expect("素材表里有未知类别要报出来",
           any("未知" in e for e in coverage_errors(
               [("a.mid", [], "", "chord")] * 6 + [("b.mid", [], "", "voise")])))

    print("自测 %d 项，失败 %d 项" % (total_items, fails))
    return fails


def main():
    if "--self-test" in sys.argv:
        return 1 if self_test() else 0

    exe = default_exe()
    if "--exe" in sys.argv:
        exe = sys.argv[sys.argv.index("--exe") + 1]
    if not os.path.exists(exe):
        print("找不到可执行文件: %s" % exe)
        return 2

    tmp = tempfile.mkdtemp(prefix="m2j-lyric-")
    lrc = os.path.join(tmp, "long.lrc")
    make_lrc(lrc)

    bad = 0
    checked = 0
    placed_checked = 0
    ext_checked = 0
    ext_skipped = 0
    for e in coverage_errors(CASES):
        print("[FAIL] " + e)
        bad += 1
    for name, flags, note, kind in CASES:
        mid = os.path.join(FIX, name)
        if not os.path.exists(mid):
            print("[FAIL] %s 缺失（先跑 tests/fixtures/make_fixture.py）" % name)
            bad += 1
            continue
        h = os.path.join(tmp, name.replace(".mid", ".html"))
        x = os.path.join(tmp, name.replace(".mid", ".xml"))
        cmd = [exe, mid, "--lyrics", lrc, "--html", h, "--musicxml", x] + flags
        r = subprocess.run(cmd, capture_output=True)
        if r.returncode != 0 or not os.path.exists(h) or not os.path.exists(x):
            print("[FAIL] %s %s 未能出谱（rc=%d）%s"
                  % (name, " ".join(flags), r.returncode,
                     r.stderr.decode("utf-8", "replace")[:200]))
            bad += 1
            continue
        checked += 1
        tag = "%s %s" % (name, " ".join(flags)) if flags else name
        hbody = open(h, encoding="utf-8").read()
        hr, xr, cl = compare(hbody, open(x, encoding="utf-8").read())
        hn = sum(len(t) for t in hr)
        xn = sum(len(t) for t in xr)

        if hn != xn:
            print("[FAIL] %s：HTML %d 字与 MusicXML %d 字不等（%s）"
                  % (tag, hn, xn, note))
            bad += 1
        if sorted(hr) != sorted(xr):
            print("[FAIL] %s：逐行的词序列不一致（%s）\n       html=%r\n       xml =%r"
                  % (tag, note, hr, xr))
            bad += 1

        # 命令行统计与谱面字数必须对得上：这一条正是前两轮缺陷的藏身处
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        m = PLACED.search(out)
        if not m:
            # v1.223.0：旧版 `if m and …` 把「命令行不打印挂上字数」当通过，
            # 这一条就 0 样本空转了。
            print("[FAIL] %s：命令行没打印「共 N 字，挂上 M 字」——"
                  "这一条没有样本可核（%s）" % (tag, note))
            bad += 1
        elif int(m.group(2)) != hn:
            print("[FAIL] %s：命令行说「挂上 %s 字」，谱面只有 %d 字（%s）"
                  % (tag, m.group(2), hn, note))
            bad += 1
        else:
            placed_checked += 1

        # 外部歌词页眉（v1.286.0）：来源标注必须是 LRC、丢字时与警告同组、
        # 与 HTML 实印字面相符。
        for e in external_errors(tag, hbody, r.stderr.decode("utf-8", "replace"),
                                 hn, "LRC"):
            print("[FAIL] " + e)
            bad += 1
        ext_checked += 1
        if BUILTIN_WARN.search(r.stderr.decode("utf-8", "replace")):
            ext_skipped += 1

        if kind == "chord":
            if cl == 0:
                print("[FAIL] %s：没有挂着词的和弦列（%s）——本闸空转" % (tag, note))
                bad += 1
        elif kind == "merge":
            # 同一份素材不带词时的词位数必然更少，否则说明它已经不含同音相接。
            ph = os.path.join(tmp, name.replace(".mid", "_plain.html"))
            subprocess.run([exe, mid, "--html", ph] + flags, capture_output=True)
            if os.path.exists(ph):
                n0 = slot_count(open(ph, encoding="utf-8").read())
                n1 = slot_count(hbody)
                if n1 <= n0:
                    print("[FAIL] %s：带词 %d 个词位、不带词 %d 个（%s）——"
                          "同音合并没被抑制，本闸空转" % (tag, n1, n0, note))
                    bad += 1
            else:
                print("[FAIL] %s：不带词的那份没出谱——本闸空转" % tag)
                bad += 1
        elif kind == "voice":
            if len(hr) < 2:
                print("[FAIL] %s：只有 %d 行挂着词（%s）——副声部的字又没了，"
                      "本闸空转" % (tag, len(hr), note))
                bad += 1
        elif kind == "pitch0":
            xbody = open(x, encoding="utf-8").read()
            if not PITCH0.search(xbody):
                print("[FAIL] %s：MusicXML 里没有 C-1（%s）——素材已变，本闸空转"
                      % (tag, note))
                bad += 1
            if hn == 0:
                print("[FAIL] %s：一个字都没挂上（%s）——本闸空转" % (tag, note))
                bad += 1
        else:                                   # grace
            ph = os.path.join(tmp, name.replace(".mid", "_plain.html"))
            subprocess.run([exe, mid, "--html", ph] + flags, capture_output=True)
            if not os.path.exists(ph):
                print("[FAIL] %s：不带词的那份没出谱——本闸空转" % tag)
                bad += 1
            else:
                n0 = slot_count(open(ph, encoding="utf-8").read())
                n1 = slot_count(hbody)
                if n1 != n0:
                    print("[FAIL] %s：带词 %d 个词位、不带词 %d 个（%s）——"
                          "倚音不该多占一列" % (tag, n1, n0, note))
                    bad += 1
                if hn == 0:
                    print("[FAIL] %s：一个字都没挂上（%s）——本闸空转" % (tag, note))
                    bad += 1
    if checked == 0:
        print("[FAIL] 一份素材都没出谱：本闸一次比对都没做（不是通过）")
        bad += 1

    # ---- 内置歌词（0x05）：页眉 / 警告 / 实印同口径（v1.285.0） ----
    bi_checked = 0
    bi_skipped = 0
    for mid in sorted(glob.glob(os.path.join(FIX, "*.mid"))):
        name = os.path.basename(mid)
        h = os.path.join(tmp, "bi_" + name.replace(".mid", ".html"))
        if os.path.exists(h):
            os.remove(h)
        r = subprocess.run([exe, mid, "--html", h], capture_output=True)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        if "MIDI 内置歌词:" not in out:
            continue
        if r.returncode != 0 or not os.path.exists(h):
            print("[FAIL] %s 带内置歌词却未能出谱（rc=%d）：本闸在该素材上无样本可核"
                  % (name, r.returncode))
            bad += 1
            continue
        hb = open(h, encoding="utf-8").read()
        err_text = r.stderr.decode("utf-8", "replace")
        printed = sum(1 for t in LYRIC.findall(hb) if t.strip())
        errs = builtin_errors(name, hb, err_text, printed)
        for e in errs:
            print("[FAIL] " + e)
            bad += 1
        bi_checked += 1
        if BUILTIN_WARN.search(err_text):
            bi_skipped += 1

    # 两份内存样本：末字落在曲终之后（5 音节只挂 4 字）；量化并掉一个音头
    # （4 音节只挂 3 字），关掉量化又回到 4 字全挂上——页眉必须跟着改口。
    sys.path.insert(0, FIX)
    import make_fixture
    samples = (
        ("midi_lyric_tail.mid", make_fixture.build_midi_lyric_tail, [],
         "歌词：MIDI 内置（5 音节，挂上 4 字，1 字没有音头可挂）", 4, 1),
        ("midi_lyric_quant.mid", make_fixture.build_midi_lyric_quant, [],
         "歌词：MIDI 内置（4 音节，挂上 3 字，1 字没有音头可挂）", 3, 1),
        ("midi_lyric_quant.mid", make_fixture.build_midi_lyric_quant,
         ["--no-quantize"], "歌词：MIDI 内置（4 音节）", 4, 0),
    )
    for name, builder, extra, want_hdr, want_n, want_skip in samples:
        m = os.path.join(tmp, "ms_" + name)
        open(m, "wb").write(builder())
        h = m + ".html"
        r = subprocess.run([exe, m, "--html", h] + extra, capture_output=True)
        err_text = r.stderr.decode("utf-8", "replace")
        if r.returncode != 0 or not os.path.exists(h):
            print("[FAIL] 内存样本 %s %s 未能出谱（rc=%d）"
                  % (name, " ".join(extra), r.returncode))
            bad += 1
            continue
        hb = open(h, encoding="utf-8").read()
        printed = sum(1 for t in LYRIC.findall(hb) if t.strip())
        tag = "%s %s" % (name, " ".join(extra)) if extra else name
        if want_hdr not in hb:
            print("[FAIL] %s：页眉没写「%s」（实际：%s）"
                  % (tag, want_hdr, (re.search(r"歌词：[^｜<]*", hb) or
                                     type("M", (), {"group": lambda self, n=0: ""})()).group(0)))
            bad += 1
        if printed != want_n:
            print("[FAIL] %s：HTML 实印 %d 字，应为 %d 字" % (tag, printed, want_n))
            bad += 1
        for e in builtin_errors(tag, hb, err_text, printed):
            print("[FAIL] " + e)
            bad += 1
        bi_checked += 1
        if want_skip:
            bi_skipped += 1
        else:
            # 关掉量化这份不许报丢字警告
            if BUILTIN_WARN.search(err_text):
                print("[FAIL] %s：4 字全挂上却报了丢字警告：%s" % (tag, err_text.strip()))
                bad += 1

    # ---- 外部歌词页眉（v1.286.0）：JSON 被写成 LRC、丢字不报挂上数 ----
    # 磁盘素材没有 .json 外部歌词，用内存造的三种形状钉住：JSON 丢字（10 字
    # 配 karaoke 的 8 个音头）、JSON 全挂上（3 字）、LRC 丢字（10 字）；另加
    # 「.lrc 扩展名里放 JSON」走 CLI 回退后的格式标注（应该是 JSON）。
    ext_samples = (
        ("ext_json10.json",
         '[{"start_beat":0,"text":"a"},{"start_beat":1,"text":"b"},'
         '{"start_beat":2,"text":"c"},{"start_beat":3,"text":"d"},'
         '{"start_beat":4,"text":"e"},{"start_beat":5,"text":"f"},'
         '{"start_beat":6,"text":"g"},{"start_beat":7,"text":"h"},'
         '{"start_beat":8,"text":"i"},{"start_beat":9,"text":"j"}]',
         "JSON", 8, [(-1, "歌词：外部 JSON（10 字，挂上 8 字，2 字没有音头可挂）")]),
        ("ext_json3.json",
         '[{"start_beat":0,"text":"甲"},{"start_beat":1,"text":"乙"},'
         '{"start_beat":2,"text":"丙"}]',
         "JSON", 3, [(-1, "歌词：外部 JSON")]),
        ("ext_lrc10.lrc", "[00:00.00]abcdefghij\n", "LRC", 8,
         [(-1, "歌词：外部 LRC（10 字，挂上 8 字，2 字没有音头可挂）")]),
        ("ext_wrong.lrc",
         '[{"start_beat":0,"text":"甲"},{"start_beat":1,"text":"乙"},'
         '{"start_beat":2,"text":"丙"}]',
         "JSON", 3, [(-1, "歌词：外部 JSON")]),
    )
    kara = os.path.join(FIX, "karaoke.mid")
    for fname, content, fmt, want_n, want_hdrs in ext_samples:
        lp = os.path.join(tmp, fname)
        with open(lp, "w", encoding="utf-8") as f:
            f.write(content)
        h = os.path.join(tmp, fname + ".html")
        r = subprocess.run([exe, kara, "--lyrics", lp, "--html", h],
                           capture_output=True)
        if r.returncode != 0 or not os.path.exists(h):
            print("[FAIL] 外部样本 %s 未能出谱（rc=%d）" % (fname, r.returncode))
            bad += 1
            continue
        hb = open(h, encoding="utf-8").read()
        err_text = r.stderr.decode("utf-8", "replace")
        printed = sum(1 for t in LYRIC.findall(hb) if t.strip())
        if printed != want_n:
            print("[FAIL] 外部样本 %s：HTML 实印 %d 字，应为 %d 字"
                  % (fname, printed, want_n))
            bad += 1
        for _, want_hdr in want_hdrs:
            if want_hdr not in hb:
                print("[FAIL] 外部样本 %s：页眉没写「%s」（实际：%s）"
                      % (fname, want_hdr,
                         (re.search(r"歌词：外部[^｜<]*", hb) or
                          type("M", (), {"group": lambda self, n=0: ""})()).group(0)))
                bad += 1
        if "（" in (re.search(r"歌词：外部[^｜<]*", hb) or
                    type("M", (), {"group": lambda self, n=0: ""})()).group(0) \
                and want_n == 3:
            print("[FAIL] 外部样本 %s：全挂上时不应有挂上括号" % fname)
            bad += 1
        for e in external_errors(fname, hb, err_text, printed, fmt):
            print("[FAIL] " + e)
            bad += 1
        ext_checked += 1
        if BUILTIN_WARN.search(err_text):
            ext_skipped += 1

    if ext_checked < MIN_EXT_PIECES:
        print("[FAIL] 外部歌词页眉只核到 %d 份（至少 %d 份）——本闸在缩水的语料上空转"
              % (ext_checked, MIN_EXT_PIECES))
        bad += 1
    if ext_skipped < MIN_EXT_SKIP:
        print("[FAIL] 真丢字的外部歌词样本只有 %d 份（至少 %d 份）——"
              "「挂上几字」那条判据没有样本可咬" % (ext_skipped, MIN_EXT_SKIP))
        bad += 1

    if bi_checked < MIN_BUILTIN_PIECES:
        print("[FAIL] 内置歌词只核到 %d 份（至少 %d 份）——本闸在缩水的语料上空转"
              % (bi_checked, MIN_BUILTIN_PIECES))
        bad += 1
    if bi_skipped < MIN_BUILTIN_SKIP:
        print("[FAIL] 真丢字的内置歌词样本只有 %d 份（至少 %d 份）——"
              "「挂上几字」那条判据没有样本可咬" % (bi_skipped, MIN_BUILTIN_SKIP))
        bad += 1

    print("校验 %d 份素材（%d 组），命令行统计核到 %d 组，内置歌词核到 %d 份"
          "（%d 份真丢字），外部歌词页眉核到 %d 份（%d 份真丢字），%d 处不一致"
          % (checked, len(CASES), placed_checked, bi_checked, bi_skipped,
             ext_checked, ext_skipped, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
