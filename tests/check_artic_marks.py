#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演奏法记号三端对账：文本谱的 ▼ / · / > / ↗ / ↘ / tr、MusicXML 的
<articulations> / <ornaments> / <slide>、HTML 的 .artic 必须是同一批记号，
落在同一个小节；页眉声明的「断音/重音 N · 滑音/颤音 M」必须与真印数相等。

为什么需要它（v1.267.0）：

  * 力度与和弦记号在 v1.266 前后各自有了逐素材判据，而演奏法同样从三个入口
    各印一遍，`<staccatissimo>` / `class='artic'` 在 tests/ 里此前只有几处
    素材专属的 smoke 断言，没有一条按全素材、按小节、按选项路去量的判据。
  * 这不只补空白。`track_pedal.mid` 的踏板把极短音补长，MusicXML 把一个音
    切成 head + tieEnd 两段；续段起点恰好落在另一颗短音的音头上，旧版写端
    只判 !isChordMember，于是 expr.noteAt() 把那颗音的 ▼ 又抄到续段上：
    文本 / HTML 各 7 个，XML 9 个——等于给延音标了断奏。
  * 三端各自对「真音头」的口径必须一致：文本/HTML 只画音头，XML 的 tieEnd
    也必须跳过。若只比总数、不比小节，整体平移或重复一处也可能蒙混过去
    （#72），所以 A 比同批、B 比逐小节。

判据（逐素材）：

  A 三端同批：文本谱记号多重集 == MusicXML == HTML。滑音方向在 MusicXML
    里不编码（start+stop 两只 <slide>），统一归一为 slide，不拿格式差异
    冒充缺陷；方向本身由 check_pitch_truth.py 独立守着。
  B 逐小节对位：按小节序号聚合的直方图，文本谱与 MusicXML 逐节相等；
    只比至少一端有记号的小节，两端都空不算核过（#39）。
  C 词汇表闭合：三端的每个记号都必须落在独立字表里，多出来的档位点名。
  D 声明与实印：页眉「断音/重音 N」== ▼/·/> 的印数，「滑音/颤音 M」== 
    滑音/颤音的印数（按事件数，不是不同名数；与和弦声明口径不同，#70）。
  E 选项路：--pickup 1 / --transpose +2 三端仍同批；--no-dynamics 三端清零。

用法：
    python tests/check_artic_marks.py [--exe PATH] [--fixture NAME]
    python tests/check_artic_marks.py --self-test

不依赖第三方库；失败返回非 0，可直接用于 CI。
"""
import glob
import html
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")
EDGE = os.path.join(FIX, "edge")
EXE = os.path.join(ROOT, "build", "midi2jianpu.exe")

# 独立词表（#27）：不 import 产品的 NoteExpression::symbol()，产品多印一种
# 字形时 C 会点名，而不是把归因搞成「三端不一致」。
STACCATO = ("▼", "·", ">")
BEND = ("↗", "↘", "tr")
GLYPHS = STACCATO + BEND
XML_GLYPH = {"staccatissimo": "▼", "staccato": "·", "accent": ">",
             "trill-mark": "tr"}
RE_GLYPH = re.compile(r"▼|·|>|↗|↘|tr")
RE_TRACK_HEAD = re.compile(r"^\[[^\]]+\] \(\d+ 音符\)")
RE_DECL_STACC = re.compile(r"断音/重音\s*(\d+)")
RE_DECL_BEND = re.compile(r"滑音/颤音\s*(\d+)")
RE_XML_PART = re.compile(r"<part\b.*?</part>", re.S)
RE_XML_MEASURE = re.compile(r"<measure\b.*?</measure>", re.S)
RE_XML_NOTE = re.compile(r"<note\b.*?</note>", re.S)
RE_XML_ART = re.compile(r"<(staccatissimo|staccato|accent)\s*/>")
RE_XML_SLIDE_START = re.compile(r'<slide\b[^>]*type="start"')
RE_HTML_TRACK = re.compile(r"<div class='track'>.*?(?=<div class='track'>|</body>)", re.S)
RE_HTML_MEASURE = re.compile(r"<span class='measure'>")
RE_HTML_ART = re.compile(r"<span class='artic'>([^<]*)</span>")

MIN_PIECES = 128          # 实测 130（+ edge/ 里能出谱的）
MIN_MARKED = 6            # 默认路真带演奏法记号的作品，实测 8
MIN_MARKS = 30            # 三端核过的落点数，实测 56（7 份 × 8 个）
MIN_BARS = 12             # 逐小节比过且至少一端有记号的小节数
MIN_PICKUP_CASES = 6      # --pickup 1 仍有记号的例数
MIN_TRANS_CASES = 6
MIN_DYN_OFF = 6           # --no-dynamics 原先带记号、现在三端全清的例数

OPTION_CASES = ("expression.mid", "sample.mid", "stray_events.mid",
                "track_conductor.mid", "track_empty.mid", "track_leak.mid",
                "track_leak_base.mid", "track_pedal.mid")


def canon(g):
    """滑音方向在 XML 里不编码，三端统一折成 slide。"""
    return "slide" if g in ("↗", "↘") else g


def kind(g):
    """声明口径：断音/重音 vs 滑音/颤音。"""
    return "bend" if g in BEND or g == "slide" else "stacc"


# ---------------------------------------------------------------- 文本谱 ----

def text_arts(s):
    """→ (Counter{(小节, 记号): 个数}, [记号], (断音数, 滑音数) 或 None)。

    轨段头重置小节序号；行内 `|` 累加（打印折行不是音乐小节）。先剥掉
    `[...]` 标记，否则段名 `[Intro]` 里的 tr、注入样例里的 `<C>` 会被
    当成演奏法（这是探针第一版误报的来源）。
    """
    bars = Counter()
    labels = []
    decl = None
    bar = 0
    for line in s.splitlines():
        if decl is None and ("断音/重音" in line or "滑音/颤音" in line):
            a = RE_DECL_STACC.search(line)
            b = RE_DECL_BEND.search(line)
            decl = (int(a.group(1)) if a else 0, int(b.group(1)) if b else 0)
        if RE_TRACK_HEAD.match(line):
            bar = 0
            continue
        if "|" not in line:
            continue
        segs = line.split("|")
        for i, seg in enumerate(segs):
            seg = re.sub(r"\[[^\]]*\]", "", seg)
            for m in RE_GLYPH.finditer(seg):
                lab = canon(m.group(0))
                bars[(bar, lab)] += 1
                labels.append(lab)
            if i != len(segs) - 1:
                bar += 1
    return bars, labels, decl


# --------------------------------------------------------------- MusicXML ---

def xml_arts(s):
    """→ (Counter{(小节, 记号): 个数}, [记号])；每个 part 从 0 数小节。"""
    bars = Counter()
    labels = []
    for part in RE_XML_PART.findall(s):
        for bi, meas in enumerate(RE_XML_MEASURE.findall(part)):
            for note in RE_XML_NOTE.findall(meas):
                found = [XML_GLYPH[x] for x in RE_XML_ART.findall(note)]
                if "<trill-mark" in note:
                    found.append("tr")
                if RE_XML_SLIDE_START.search(note):
                    found.append("slide")
                for lab in found:
                    bars[(bi, lab)] += 1
                    labels.append(lab)
    return bars, labels


# ------------------------------------------------------------------- HTML ---

def html_arts(s):
    """→ [记号]；只数 <body> 之后的，CSS 里也有 .artic 规则。"""
    i = s.find("<body")
    body = s[i:] if i >= 0 else s
    labels = []
    for tr in RE_HTML_TRACK.findall(body):
        for chunk in RE_HTML_MEASURE.split(tr)[1:]:
            for raw in RE_HTML_ART.findall(chunk):
                for m in RE_GLYPH.finditer(html.unescape(raw)):
                    labels.append(canon(m.group(0)))
    return labels


# ---------------------------------------------------------------- 判据本体 --

def vocab_errors(label, names):
    bad = sorted({n for n in names if n not in GLYPHS and n != "slide"})
    if not bad:
        return []
    return ["%s：出现词表认不出的演奏法记号 %s——要么产品多印了字形，"
            "要么独立词表过期，先归因再谈三端一致（#27）"
            % (label, "、".join(bad))]


def mark_errors(label, tb, tl, xb, xl, hl):
    """A + B：三端同批、逐小节对位。"""
    errs = []
    tc, xc, hc = Counter(tl), Counter(xl), Counter(hl)
    if tc != xc or tc != hc:
        errs.append("%s：三端记号不同批——文本 %s / MusicXML %s / HTML %s"
                    % (label, dict(tc), dict(xc), dict(hc)))
    bad = []
    for key in sorted(set(tb) | set(xb)):
        a, b = tb.get(key, 0), xb.get(key, 0)
        if a != b:
            bad.append("第 %d 小节 %s：文本/XML = %d/%d"
                       % (key[0], key[1], a, b))
    if bad:
        errs.append("%s：逐小节对不上——%s" % (label, "、".join(bad[:8])))
    return errs


def declaration_errors(label, decl, labels):
    """D：页眉声明按事件数数，两端有/无必须一致。"""
    if decl is None and not labels:
        return []
    errs = []
    got = (sum(kind(n) == "stacc" for n in labels),
           sum(kind(n) == "bend" for n in labels))
    want = decl if decl is not None else (0, 0)
    for i, name in enumerate(("断音/重音", "滑音/颤音")):
        if want[i] != got[i]:
            errs.append("%s：页眉声明「%s %d」但三端只印出 %d 个——"
                        "声明数与实印数必须同口径（事件数），不是不同名数"
                        % (label, name, want[i], got[i]))
    return errs


def coverage_errors(st):
    out = []
    for key, lo, what in (
            ("pieces", MIN_PIECES, "核到的作品"),
            ("marked", MIN_MARKED, "真带演奏法记号的作品"),
            ("marks", MIN_MARKS, "核过的落点"),
            ("bars_cmp", MIN_BARS, "逐小节比过且至少一端有记号的小节"),
            ("pickup", MIN_PICKUP_CASES, "--pickup 1 有记号的例"),
            ("trans", MIN_TRANS_CASES, "--transpose +2 有记号的例"),
            ("dyn_off", MIN_DYN_OFF, "--no-dynamics 清零的例")):
        if st[key] < lo:
            out.append("%s只有 %d，少于下限 %d（判据在空转）" % (what, st[key], lo))
    return out


# ------------------------------------------------------------------ 主流程 --

def run(exe, mid, td, extra=()):
    p = os.path.join(td, "o.txt")
    h = os.path.join(td, "o.html")
    x = os.path.join(td, "o.xml")
    r = subprocess.run([exe, mid, "--output", p, "--html", h, "--musicxml", x]
                       + list(extra), capture_output=True, timeout=180)
    return r, p, h, x


def read(path):
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "replace")


def check_case(exe, mid, td, extra, label, st):
    r, p, h, x = run(exe, mid, td, extra)
    if r.returncode != 0:
        return [], False
    tb, tl, decl = text_arts(read(p))
    xb, xl = xml_arts(read(x))
    hl = html_arts(read(h))
    errs = []
    if not (tl or xl or hl):
        return [], False
    st["marked"] += 1
    st["marks"] += len(tl)
    st["bars_cmp"] += len({k[0] for k in set(tb) | set(xb)})
    errs.extend(mark_errors(label, tb, tl, xb, xl, hl))
    errs.extend(vocab_errors(label, tl + xl + hl))
    errs.extend(declaration_errors(label, decl, tl))
    return errs, True


def audit(exe, only=None):
    if not os.path.exists(exe):
        print("找不到 CLI：", exe)
        return 2
    errs = []
    st = {"pieces": 0, "marked": 0, "marks": 0, "bars_cmp": 0,
          "pickup": 0, "trans": 0, "dyn_off": 0}
    files = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    if only:
        files = [os.path.join(FIX, only)]
    else:
        files += sorted(glob.glob(os.path.join(EDGE, "*.mid")))
    with tempfile.TemporaryDirectory() as td:
        for mid in files:
            r, p, h, x = run(exe, mid, td)
            if r.returncode != 0:
                continue
            st["pieces"] += 1
            e, _ = check_case(exe, mid, td, (), os.path.basename(mid), st)
            errs.extend(e)
        # 三条选项路：改谱面结构也不许三端分叉。
        for opt, key in ((("--pickup", "1"), "pickup"),
                         (("--transpose", "+2"), "trans")):
            for name in OPTION_CASES:
                e, had = check_case(exe, os.path.join(FIX, name), td, opt,
                                    "%s %s" % (name, " ".join(opt)), st)
                errs.extend(e)
                if had:
                    st[key] += 1
        for name in OPTION_CASES:
            r, p, h, x = run(exe, os.path.join(FIX, name), td, ("--no-dynamics",))
            if r.returncode != 0:
                continue
            tl = text_arts(read(p))[1]
            xl = xml_arts(read(x))[1]
            hl = html_arts(read(h))
            if any((tl, xl, hl)):
                errs.append("%s --no-dynamics 后还有记号：文本 %d / XML %d / "
                            "HTML %d——三端必须一起清零"
                            % (name, len(tl), len(xl), len(hl)))
            else:
                st["dyn_off"] += 1

    if only:
        print("--fixture 单份模式：只核这一份，覆盖面下限不参与（CI 走全量）")
    else:
        errs.extend(coverage_errors(st))
    print("演奏法记号三端对账：核过 %d 份（%d 份带记号）、%d 个落点、"
          "%d 个小节；pickup %d / transpose %d / no-dynamics 清零 %d 例"
          % (st["pieces"], st["marked"], st["marks"], st["bars_cmp"],
             st["pickup"], st["trans"], st["dyn_off"]))
    if errs:
        for e in errs[:40]:
            print("[FAIL]", e)
        if len(errs) > 40:
            print("... 另有 %d 条" % (len(errs) - 40))
        return 1
    print("PASS：三端同批、逐小节对位、声明与实印一致、三条选项路全绿")
    return 0


# ---------------------------------------------------------------- 自测 ------

def self_test():
    n = [0]
    bad = [0]

    def ok(cond, msg):
        n[0] += 1
        if not cond:
            bad[0] += 1
            print("[SELF-FAIL]", msg)

    t = ("[Vocal] (4 音符)\n"
         "[CHORD] [Intro] 1▼ 2> 3↗ 4tr  |\n"
         "[Other] 1 2 3 4  |\n")
    bars, labels, decl = text_arts(t)
    ok(labels == ["▼", ">", "slide", "tr"], "文本词表：段名 [Intro] 不算记号")
    ok(bars[(0, "▼")] == 1 and bars[(0, "slide")] == 1 and
       bars[(1, "▼")] == 0, "小节号按 | 递增")
    ok(decl is None, "没有页眉声明时返回 None")
    _, _, decl2 = text_arts("1=C    断音/重音 2 · 滑音/颤音 1\n" + t)
    ok(decl2 == (2, 1), "页眉两个声明各自解析")

    x = ('<part id="P1"><measure number="1">'
         '<note><notations><articulations><staccatissimo/>'
         '<accent/></articulations><ornaments><trill-mark/></ornaments>'
         '<slide type="start"/><slide type="stop"/></notations></note>'
         '</measure><measure number="2"><note><notations>'
         '<articulations><staccato/></articulations></notations></note>'
         '</measure></part>')
    xb, xl = xml_arts(x)
    ok(Counter(xl) == Counter({"▼": 1, ">": 1, "tr": 1,
                               "slide": 1, "·": 1}),
       "XML：slide 一对算一个，其余按标签映射")
    ok(xb[(0, "tr")] == 1 and xb[(1, "·")] == 1, "XML 小节号按 part 从 0 起")

    h = ("<style>.artic{...}</style><body><div class='track'>"
         "<span class='measure'><span class='artic'>&gt;↗</span>"
         "<span class='artic'>tr</span></span>"
         "<span class='measure'></span></div></body>")
    hl = html_arts(h)
    ok(Counter(hl) == Counter({">": 1, "slide": 1, "tr": 1}),
       "HTML：只取 body、&gt; 反转义、CSS 不算")

    ok(vocab_errors("t", ["▼", "slide"]) == [], "词表内不报")
    ok(any("词表认不出" in e for e in vocab_errors("t", ["§"])),
       "词表外的字形点名")
    ok(mark_errors("t", Counter(), ["▼"], Counter(), ["▼"], ["▼"]) == [],
       "三端同批不报")
    ok(any("三端记号不同批" in e for e in
           mark_errors("t", Counter(), ["▼"], Counter(), ["▼"], [])),
       "HTML 少一个当场报")
    ok(any("逐小节对不上" in e for e in
           mark_errors("t", Counter({(1, "▼"): 1}), ["▼"],
                       Counter({(2, "▼"): 1}), ["▼"], ["▼"])),
       "总数相同、小节平移也报")
    ok(declaration_errors("t", (2, 1), ["▼", ">", "↗"]) == [],
       "声明 2/1、实印 2/1 不报")
    ok(any("断音/重音" in e for e in
           declaration_errors("t", (3, 1), ["▼", "↗"])),
       "断音声明多报")
    ok(any("滑音/颤音" in e for e in
           declaration_errors("t", (1, 2), ["▼", "↗"])),
       "滑音声明多报")
    ok(declaration_errors("t", None, []) == [], "两端都无声明无记号不报")
    ok(any("声明" in e for e in
           declaration_errors("t", None, ["▼"])), "无声明却印了记号要报")
    st = {"pieces": 130, "marked": 8, "marks": 56, "bars_cmp": 16,
          "pickup": 8, "trans": 8, "dyn_off": 8}
    ok(coverage_errors(st) == [], "覆盖够了不报")
    for key in st:
        less = dict(st); less[key] = 0
        ok(bool(coverage_errors(less)),
           "覆盖下限 %s 丢了要报（unready=%s）" % (key, key))
    ok(canon("↘") == "slide" and kind("tr") == "bend" and
       kind("▼") == "stacc", "归一与声明分桶")
    ok(text_arts("1 2 3 4 |\n") == (Counter(), [], None),
       "没有记号也没有声明时三元组干净")
    print("演奏法记号守卫自测：共 %d 项，失败 %d 项" % (n[0], bad[0]))
    return 1 if bad[0] else 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(self_test())
    exe = EXE
    if not os.path.exists(exe):
        # CI 在 Ubuntu 上由 CMake 产出无扩展名的 build/midi2jianpu；
        # 与 check_chord_marks / check_dyn_marks 同一套回退，别让判据
        # 在跨平台时把自己的「找不到 CLI」报成产品回归（rc=2）。
        exe = os.path.join(ROOT, "build", "midi2jianpu")
    only = None
    if "--exe" in sys.argv:
        exe = os.path.abspath(sys.argv[sys.argv.index("--exe") + 1])
    if "--fixture" in sys.argv:
        only = sys.argv[sys.argv.index("--fixture") + 1]
    sys.exit(audit(exe, only))
