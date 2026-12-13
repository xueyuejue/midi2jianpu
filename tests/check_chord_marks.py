#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""和弦记号三端对账：文本谱的 `[C]` / `[Bm7b5]`、MusicXML 的 `<harmony>`、
HTML 的 `.chordx` 必须是同一批记号，落在同一个小节，且小标题声明的
「和弦: N 个」必须等于这一条谱行真印出来的不同和弦名数。

为什么需要它（v1.266.0）：

  * 力度记号在 v1.266 维护提交里刚被 `check_dyn_marks.py` 收进判据，而和弦
    同样从三个入口各印一遍，却没有任何守卫逐份量过：`<harmony>` / `.chordx`
    在 `tests/` 里此前只出现在几个 smoke 断言中，不是逐素材判据。
  * 这不只是「补一条空判据」。`grep -rn '<harmony>' tests/` 找不到东西的
    时候，产品正好有一条真缺陷：`long_tie.mid --pickup 1` 的旋律轨有一颗
    长音跨三小节，Bdim / F / C 三个换和弦落在长音**内部**——MusicXML 按 tick
    写出、HTML 按 tick 挂列，只有文本谱的 `emitHeld()` 一路画 '-' 不查和弦，
    于是文本 6 个、另两端 9 个，而小标题还声明 5 个（读者只数得到 4 个）。
    三端同批这一条在当时就能红；本脚本把它变成每次 CI 都跑的判据。
  * 和弦名必须自己写一份独立词表（#27）：products 的 11 种品质写在
    `notation.cpp` 里，判据若去 import 它，产品多印一种品质时两边一起少
    数，A 报出来的却是「三端不一致」——归因就错了。C 判据单列「未知记号」，
    让它点名产品多出来的档位。

判据（逐素材）：

  A 三端同批：文本谱记号多重集 == MusicXML `<harmony>` == HTML `.chordx`。
  B 逐小节对位：按小节序号聚合的直方图，文本谱与 MusicXML 逐节相等。
    总数相等而整体挪一小节只有这条抓得到（#72）；且只数「至少一端有记号」
    的小节，两端都空的小节比的是 0 == 0，不算核过（#39）。
  C 词汇表闭合：三端出现的每个名字都必须能被独立词表解析。段名 `[Chorus]`、
    UTF-8 样例 `[ABCDEFG…]` 不是和弦——只按首字母 `[A-G` 宽匹配会把它们
    当成和弦，A 就会误报三端不一致。
  D 声明与实印：每个带「· 和弦: N 个」的谱行，N 必须等于这一行真印出的
    **不同**和弦名数（不是总落点数：`harmony.mid` 声明 4、实印 16）。
    这与力度相反：力度声明数按事件数记，和弦声明数按绘制方回报的
    `usedChords.size()` 记，两者口径不同，不能互相抄（#70）。
  E 选项路：`--transpose +2` 与 `--pickup 1` 下三端仍须同批，且至少一例
    记号真的变了——「无论开关都对得上」的判据等于没量。
  F 同小节长音内部换和弦（v1.269.0）：`parts.mid` 第 4 行 `1' 3' - [Csus4/G] 2'`
    的和弦实际换在第 3 拍，旧版印在第 4 列——逐小节对位只看得见「这一小节有
    没有」、看不见一列之差，所以一直是绿的。这里用内存样本把位置也钉住：
    第 2 小节旋律一颗整小节长音，伴奏前半 Am、后半 F，要求两端都在。

用法：
    python tests/check_chord_marks.py [--exe PATH] [--fixture NAME]
    python tests/check_chord_marks.py --self-test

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
EDGE = os.path.join(ROOT, "tests", "fixtures", "edge")

sys.path.insert(0, FIX)
import make_fixture  # noqa: E402  (F 判据的内存素材构造器)

# 产品会印的 11 种品质，长后缀在前，避免 m 先吃掉 m7b5。手写一份，
# 不 import 产品代码（#27 同口径独立实现）。
SUFFIXES = ("m7b5", "maj7", "sus4", "sus2", "7sus4", "m7", "dim", "aug",
            "m", "7", "")
# MusicXML 的 <kind> 标准值 → 显示后缀；`7sus4` 与 `sus4` 共用
# suspended-fourth，靠 kind 的 text 属性区分，缺属性时按 sus4。
KIND_SUFFIX = {
    "major": "", "minor": "m", "dominant": "7", "minor-seventh": "m7",
    "major-seventh": "maj7", "diminished": "dim", "augmented": "aug",
    "suspended-fourth": "sus4", "suspended-second": "sus2",
    "half-diminished": "m7b5",
}
ROOT_RE = r"[A-G](?:#|b)?"
CHORD_BODY = (ROOT_RE + "(?:" + "|".join(re.escape(s) for s in SUFFIXES if s)
              + r")?(?:/" + ROOT_RE + r")?")
RE_TEXT_CHORD = re.compile(r"\[(" + CHORD_BODY + r")\]")
RE_CHORD_NAME = re.compile(CHORD_BODY)
RE_TRACK_HEAD = re.compile(r"^\[[^\]]+\] \(\d+ 音符\)(?: · 和弦: (\d+) 个)?$")
RE_XML_PART = re.compile(r"<part\b.*?</part>", re.S)
RE_XML_MEASURE = re.compile(r"<measure\b.*?</measure>", re.S)
RE_XML_HARMONY = re.compile(r"<harmony>(.*?)</harmony>", re.S)
RE_HTML_CHORD = re.compile(r"class='chordx(?: pair)?'>([^<]*)<")
RE_HTML_BODY = re.compile(r"<body")
RE_XML_ALTER = re.compile(r"<([a-z]+)-alter>(-?\d+)</\1-alter>")
RE_XML_KIND_TEXT = re.compile(r'<kind text="([^"]*)"')
RE_XML_KIND = re.compile(r"<kind[^>]*>([^<]*)</kind>")

MIN_PIECES = 128        # 实测 130（+ edge/ 里能出谱的）
MIN_CHORD_PIECES = 14   # 默认路径上真带和弦的作品，实测 16
MIN_MARKS = 80          # 三端核过的和弦落点数，实测 85
MIN_BARS = 20           # 带记号的小节数下界，按实测校准
MIN_TRANS_CHANGED = 10  # --transpose 真改了记号的例数下界（实测 16）
MIN_PICKUP_CASES = 16   # --pickup 1 仍出谱的例数下界（实测 16）

# 全部 16 份默认路径真带和弦的素材；两条选项路都逐份跑，不抽签（#74）。
OPTION_CASES = ("beam_octave.mid", "chords.mid", "drums.mid", "expression.mid",
                "harmony.mid", "karaoke.mid", "long_tie.mid", "lyric_chord.mid",
                "lyric_track.mid", "meter.mid", "modulation.mid", "parts.mid",
                "pentatonic.mid", "pickup.mid", "poly_triplet.mid", "sample.mid")


# ---------------------------------------------------------------- 文本谱 ----

def text_chords(s):
    """文本谱 → (Counter{小节序号: 落点数}, [(小节, 名字)], [(轨名, 声明N, 不同名集)])。

    轨段落头重置小节号，行内 `|` 累加——打印折行与音乐小节无关。段名
    `[Chorus]` / UTF-8 样例 `[ABCDEFG…]` 由 RE_TEXT_CHORD 的词表排除。
    """
    per_bar = Counter()
    marks = []
    heads = []
    cur = None
    bar = 0
    for line in s.splitlines():
        m = RE_TRACK_HEAD.match(line)
        if m:
            if cur is not None:
                heads.append((cur[0], cur[1], set(cur[2])))
            cur = (line[1:line.index("]")], int(m.group(1)) if m.group(1) else None, [])
            bar = 0
            continue
        if "|" not in line:
            continue
        segs = line.split("|")
        for i, seg in enumerate(segs):
            for name in RE_TEXT_CHORD.findall(seg):
                per_bar[bar] += 1
                marks.append((bar, name))
                if cur is not None:
                    cur[2].append(name)
            if i != len(segs) - 1:
                bar += 1
    if cur is not None:
        heads.append((cur[0], cur[1], set(cur[2])))
    return per_bar, marks, heads


def declaration_errors(label, heads):
    """D：每条带声明的谱行，声明数 == 该行印出的不同和弦名数。"""
    errs = []
    for name, declared, printed in heads:
        if declared is None:
            continue
        if declared != len(printed):
            errs.append("%s [%s]：小标题声明「和弦 %d 个」，这一行只印出 %d 个"
                        "不同和弦名（%s）——声明数由绘制方回报，两者必须相等"
                        % (label, name, declared, len(printed),
                           "/".join(sorted(printed))))
        elif declared < 1:
            errs.append("%s [%s]：声明「和弦 0 个」却带了和弦字段" % (label, name))
    return errs


# --------------------------------------------------------------- MusicXML ---

def step_name(tag, meas, suffix):
    """root / bass 各自按 tag 找，不能拿一个宽匹配把 root 当成 bass。"""
    m = re.search(r"<%s-step>([A-G])</%s-step>" % (tag, tag), meas)
    if not m:
        return None
    a = RE_XML_ALTER.search(meas)
    alter = int(a.group(2)) if a and a.group(1) == tag else 0
    name = m.group(1) + ("#" if alter > 0 else "b" if alter < 0 else "")
    return name + suffix


def xml_chords(s):
    """MusicXML → (Counter{小节序号: <harmony> 数}, [(小节, 名字)])。

    各 part 各自从 0 数小节，按小节序号聚合：文本谱的「轨」与 MusicXML 的
    `part` 不是同一件事（多声部收进一个 part 的 <voice> 里），分 part 比会
    把格式表达差异当成缺陷（check_three_way.py 已讲清）。
    """
    per_bar = Counter()
    marks = []
    for part in RE_XML_PART.findall(s):
        for bi, meas in enumerate(RE_XML_MEASURE.findall(part)):
            for h in RE_XML_HARMONY.findall(meas):
                kt = RE_XML_KIND_TEXT.search(h)
                kd = RE_XML_KIND.search(h)
                suffix = (kt.group(1) if kt else
                          KIND_SUFFIX.get(kd.group(1) if kd else "major", ""))
                root = step_name("root", h, suffix)
                if root is None:
                    continue
                bass = step_name("bass", h, "")
                if bass is not None:
                    root += "/" + bass
                per_bar[bi] += 1
                marks.append((bi, root))
    return per_bar, marks


# ------------------------------------------------------------------- HTML ---

def html_chords(s):
    """HTML → 和弦名字表。只数 <body> 之后的：CSS 里也有 .chordx 规则。"""
    i = RE_HTML_BODY.search(s)
    body = s[i.start():] if i else s
    return [html.unescape(x) for x in RE_HTML_CHORD.findall(body)]


# ---------------------------------------------------------------- 判据本体 --

def vocab_errors(label, names):
    """C：三端任何一个名字都必须能被独立词表完整解析。"""
    bad = sorted({n for n in names if not RE_CHORD_NAME.fullmatch(n)})
    if not bad:
        return []
    return ["%s：出现了词表认不出的和弦记号 %s——要么产品多印了品质，"
            "要么 SUFFIXES 过期了；不修这里，A 会把它误报成「三端不一致」"
            "（归因错）" % (label, "、".join(bad))]


def mark_errors(label, tb, tm, xb, xm, hn):
    """A + B：三端同批、逐小节对位。"""
    errs = []
    tn = Counter(n for _, n in tm)
    xn = Counter(n for _, n in xm)
    hc = Counter(hn)
    if tn != xn or tn != hc:
        errs.append("%s：三端记号不同批——文本谱 %s、MusicXML %s、HTML %s"
                    % (label, dict(tn), dict(xn), dict(hc)))
    if tb != xb:
        def fmt(k, a, b):
            return "%d:%d/%d" % (k, a.get(k, 0), b.get(k, 0))
        bad = ["第 " + fmt(k, tb, xb) + " 小节（文本/XML）"
               for k in sorted(set(tb) | set(xb)) if tb.get(k, 0) != xb.get(k, 0)]
        errs.append("%s：逐小节对不上——%s" % (label, "、".join(bad)))
    return errs


def coverage_errors(st):
    """覆盖不足 = 未核，不许冒充通过（#28 / #32）。"""
    out = []
    if st["pieces"] < MIN_PIECES:
        out.append("只核到 %d 份作品，少于下限 %d" % (st["pieces"], MIN_PIECES))
    if st["chord_pieces"] < MIN_CHORD_PIECES:
        out.append("真带和弦的作品只有 %d 份，少于下限 %d（其余作品三端都空，"
                   "不算核过）" % (st["chord_pieces"], MIN_CHORD_PIECES))
    if st["marks"] < MIN_MARKS:
        out.append("三端核过的和弦落点只有 %d 个，少于下限 %d（判据在空转）"
                   % (st["marks"], MIN_MARKS))
    if st["bars_cmp"] < MIN_BARS:
        out.append("逐小节比过、且至少一端有记号的小节只有 %d 个，少于下限 %d"
                   % (st["bars_cmp"], MIN_BARS))
    if st["trans_cases"] < len(OPTION_CASES):
        out.append("--transpose 只核到 %d 例，少于 %d 例"
                   % (st["trans_cases"], len(OPTION_CASES)))
    if st["trans_changed"] < MIN_TRANS_CHANGED:
        out.append("--transpose 后记号一例都没变（%d 例）：判据在这一路空转"
                   % st["trans_changed"])
    if st["pickup_cases"] < MIN_PICKUP_CASES:
        out.append("--pickup 1 只核到 %d 例，少于下限 %d：长音内部换和弦"
                   "这一路没有样本" % (st["pickup_cases"], MIN_PICKUP_CASES))
    if st.get("in_bar_cases", 0) < 1:
        out.append("同小节长音内部换和弦的内存样本一份都没跑（F 判据空转）")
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


def audit(exe, only=None):
    if not os.path.exists(exe):
        print("找不到 CLI：", exe)
        return 2
    errs = []
    st = {"pieces": 0, "chord_pieces": 0, "marks": 0, "bars_cmp": 0,
          "rejected": [], "trans_cases": 0, "trans_changed": 0,
          "pickup_cases": 0, "changed_names": [], "in_bar_cases": 0}
    files = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    if only:
        files = [os.path.join(FIX, only)]
    else:
        files += sorted(glob.glob(os.path.join(EDGE, "*.mid")))

    base = {}
    with tempfile.TemporaryDirectory() as td:
        for mid in files:
            name = os.path.basename(mid)
            r, p, h, x = run(exe, mid, td)
            if r.returncode != 0:
                st["rejected"].append((name, r.returncode))
                continue
            st["pieces"] += 1
            tb, tm, heads = text_chords(read(p))
            xb, xm = xml_chords(read(x))
            hn = html_chords(read(h))
            if not (tm or xm or hn):
                continue
            st["chord_pieces"] += 1
            st["marks"] += len(tm)
            st["bars_cmp"] += len(set(tb) | set(xb))
            base[name] = Counter(n for _, n in tm)
            errs.extend(mark_errors(name, tb, tm, xb, xm, hn))
            errs.extend(vocab_errors(name, [n for _, n in tm] +
                                     [n for _, n in xm] + hn))
            errs.extend(declaration_errors(name, heads))

        # E：两条选项路。它们都改谱面结构，但三端依旧必须同批。
        for opt, case_key, changed_key in (
                (("--transpose", "+2"), "trans_cases", "trans_changed"),
                (("--pickup", "1"), "pickup_cases", None)):
            for name in OPTION_CASES:
                mid = os.path.join(FIX, name)
                r, p, h, x = run(exe, mid, td, opt)
                if r.returncode != 0:
                    continue
                tb, tm, heads = text_chords(read(p))
                xb, xm = xml_chords(read(x))
                hn = html_chords(read(h))
                if not (tm or xm or hn):
                    continue
                st[case_key] += 1
                tag = "%s %s" % (name, " ".join(opt))
                errs.extend(mark_errors(tag, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(tag, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declaration_errors(tag, heads))
                if changed_key and name in base and \
                        Counter(n for _, n in tm) != base[name]:
                    st[changed_key] += 1
                    if len(st["changed_names"]) < 3:
                        st["changed_names"].append(tag)

        # F：同小节内一颗长音的延长线里换和弦（v1.269.0）。「没有音头」的
        # 三条支路里，整小节休止与跨小节延长线先后补过（v1.196 / v1.266），
        # 只有这条一直把记号推到下一列。`parts.mid` 第 4 行正好有这种形状
        # （`1' 3' - [Csus4/G] 2'`，和弦实际换在第 3 拍，旧版印在第 4 列），
        # 可逐小节对位只看得见「这一小节有没有」、看不见一列之差，所以一直
        # 是绿的。这里用内存样本把位置也钉住：第 2 小节旋律一颗整小节长音，
        # 伴奏前半 Am、后半 F，旧版会把 F 推给下一个和弦、直接被 C 顶掉。
        synth = os.path.join(td, "marks_in_bar.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_marks_in_bar())
        except Exception as exc:      # 生成器坏了不许静默跳过（否则判据空转）
            errs.append("内存素材 marks_in_bar 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "marks_in_bar（内存生成：同小节长音内部换和弦）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（切列只许换列，不许把小节撑爆）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["in_bar_cases"] += 1
                tb, tm, heads = text_chords(read(p))
                xb, xm = xml_chords(read(x))
                hn = html_chords(read(h))
                st["marks"] += len(tm)
                st["bars_cmp"] += len(set(tb) | set(xb))
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declaration_errors(label, heads))
                # 形状本身必须真到位：第 2 小节（索引 1）两个和弦都还在。
                # 少一个说明记号又被推到下一列、被下一个和弦顶掉了（#28）。
                got = Counter(n for b, n in xm if b == 1)
                if got != Counter({"Am": 1, "F": 1}):
                    errs.append("%s：第 2 小节应印 Am / F 各一次，"
                                "MusicXML 实际 %s" % (label, dict(got)))
                if len(set(n for _, n in xm)) < 3:
                    errs.append("%s：整份应出现 3 种和弦（C / Am / F），实际 %s"
                                % (label, sorted(set(n for _, n in xm))))

    if only:
        print("--fixture 单份模式：只核这一份，覆盖面下限不参与（CI 走全量）")
    else:
        errs.extend(coverage_errors(st))
    print("核过 %d 份作品，其中 %d 份带和弦：逐小节比过 %d 个小节、"
          "三端同批的和弦落点 %d 个" % (st["pieces"], st["chord_pieces"],
                                   st["bars_cmp"], st["marks"]))
    print("按设计不出谱（rc≠0，不是缺陷）：%d 份%s"
          % (len(st["rejected"]),
             "".join(" %s(rc=%d)" % r for r in st["rejected"])))
    print("选项路：--transpose %d 例（%d 例记号真变了）、--pickup 1 %d 例；"
          "变号样本：%s" % (st["trans_cases"], st["trans_changed"],
                          st["pickup_cases"], "、".join(st["changed_names"]) or "无"))
    if errs:
        for e in errs:
            print("  [FAIL] " + e)
        print("和弦记号三端对账：%d 处问题（核过 %d 份）"
              % (len(errs), st["pieces"]))
        return 1
    print("和弦记号三端对账：A 三端同批 / B 逐小节对位 / C 词表闭合 / "
          "D 声明与实印 / E 选项路 / F 同小节长音内部换和弦，全部通过")
    return 0


# ------------------------------------------------------------------- 自测 ----

def self_test():
    n = 0
    failed = []

    def ck(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            failed.append(msg)

    # --- 文本谱：词表排除段名与 UTF-8 样例，轨头声明单独读 ---
    t1 = ("[Vocal] (4 音符) · 和弦: 3 个\n"
          "[C] 1 2 [Am] 3 4  |\n"
          "[Chorus] [G7sus4] 5 6 7 1'  |\n"
          "[Piano] (2 音符)\n"
          "[ABCDEFGHIJ] 1,+3,+5 - - -  |\n")
    tb, tm, heads = text_chords(t1)
    ck([x for _, x in tm] == ["C", "Am", "G7sus4"],
       "段名与 UTF-8 样例不许当成和弦：%r" % ([x for _, x in tm],))
    ck(tb == Counter({0: 2, 1: 1}),
       "小节号按 `|` 累计、轨头重置（第 0 节两个）：%r" % (tb,))
    ck(heads == [("Vocal", 3, {"C", "Am", "G7sus4"}),
                 ("Piano", None, set())],
       "每轨声明数要单独读到：%r" % (heads,))

    # 折行不影响小节号（打印折行与音乐小节无关）
    t2 = "[Vocal] (2 音符)\n[C] 1 2 3 4  |\n5 6 7 1'  |\n"
    ck(text_chords(t2)[0] == Counter({0: 1}), "折行不该多算一个小节")

    # 声明数按不同名，不按落点数（harmony.mid 声明 4、实印 16）
    t3 = ("[Vocal] (8 音符) · 和弦: 2 个\n"
          "[C] 1 2 3 4  |\n[F] 5 6 7 1'  |\n")
    _, tm3, heads3 = text_chords(t3)
    ck(declaration_errors("t", heads3) == [] and len(tm3) == 2,
       "声明 2 个不同名、印 2 个落点不许报")
    bad_heads = [("Vocal", 3, {"C", "F"})]
    ck(declaration_errors("t", bad_heads) != [],
       "声明 3 个只印 2 个不同名必须报（名字不同不是个数问题）")

    # --- MusicXML：root/bass/kind 三段归一 ---
    x1 = ("<part id='P1'><measure number='1'>"
          "<harmony><root><root-step>A</root-step></root>"
          "<kind text=\"m\">minor</kind></harmony>"
          "<harmony><root><root-step>B</root-step><root-alter>-1</root-alter></root>"
          "<kind>major</kind><bass><bass-step>G</bass-step></bass></harmony>"
          "</measure><measure number='2'>"
          "<harmony><root><root-step>G</root-step></root>"
          "<kind text=\"7sus4\">suspended-fourth</kind></harmony>"
          "</measure></part>"
          "<part id='P2'><measure number='1'></measure>"
          "<measure number='2'><harmony><root><root-step>C</root-step></root>"
          "<kind>major</kind></harmony></measure></part>")
    xb1, xm1 = xml_chords(x1)
    ck(xb1 == Counter({0: 2, 1: 2}), "两个 part 按小节聚合应是 2/2：%r" % (xb1,))
    ck(sorted(n for _, n in xm1) == ["Am", "Bb/G", "C", "G7sus4"],
       "root-alter / bass / kind text 都要归一：%r" % (xm1,))

    # --- HTML：样式表里的 .chordx 不算 ---
    h1 = ("<style>.chordx{position:absolute}</style><body>"
          "<span class='chordx'>C</span>"
          "<span class='chordx pair'>Bm7b5</span></body>")
    ck(html_chords(h1) == ["C", "Bm7b5"], "HTML 两种类名都读、样式表不算：%r"
       % (html_chords(h1),))

    # --- A：三端不同批、换名、小节错位都要报 ---
    tb = Counter({0: 1})
    xb = Counter({0: 1})
    ck(mark_errors("t", tb, [(0, "C")], xb, [(0, "C")], ["C"]) == [],
       "三端同批时不许报")
    ck(mark_errors("t", tb, [(0, "C")], xb, [(0, "C")], ["C", "F"]) != [],
       "HTML 多一个和弦必须报")
    ck(mark_errors("t", tb, [(0, "C")], xb, [(0, "F")], ["C"]) != [],
       "同一小节换了和弦名也必须报（只比个数会漏）")
    tbm = Counter({0: 1, 1: 0})
    xbm = Counter({0: 0, 1: 1})
    ck(mark_errors("t", tbm, [(0, "C")], xbm, [(1, "C")], ["C"]) != [],
       "总数相同但整体挪一个小节，必须靠逐小节对位抓到（#72）")

    # --- C：词表闭合 ---
    ck(vocab_errors("t", ["C", "Bm7b5", "C/E"]) == [],
       "词表内的名字（含转位）不许报")
    for bad in ("Chorus", "Hmaj9", "C#m7b5/Gb/extra"):
        ck(vocab_errors("t", [bad]) != [], "词表外的 %s 必须报" % bad)

    # --- 覆盖下限：每一路塌了都要报未核 ---
    full = {"pieces": MIN_PIECES, "chord_pieces": MIN_CHORD_PIECES,
            "marks": MIN_MARKS, "bars_cmp": MIN_BARS,
            "trans_cases": len(OPTION_CASES), "trans_changed": MIN_TRANS_CHANGED,
            "pickup_cases": MIN_PICKUP_CASES, "in_bar_cases": 1}
    ck(coverage_errors(full) == [], "齐备时不许报未核")
    # F 的内存素材构造器必须真能造出材料（造不出来时 F 会静默空转）
    blob = make_fixture.build_marks_in_bar()
    ck(len(blob) > 100 and blob[:4] == b"MThd",
       "同小节长音样本构造器产出了合法 SMF 头（%d 字节）" % len(blob))
    for key in full:
        broke = dict(full)
        broke[key] = 0
        ck(coverage_errors(broke) != [], "%s=0 必须报未核" % key)

    print("check_chord_marks self-test: %d 项，%d 失败" % (n, len(failed)))
    for f in failed:
        print("  [FAIL]", f)
    return 0 if not failed else 1


def main():
    args = sys.argv[1:]
    if "--self-test" in args:
        return self_test()
    exe = os.path.join(ROOT, "build", "midi2jianpu.exe")
    if not os.path.exists(exe):
        exe = os.path.join(ROOT, "build", "midi2jianpu")
    if "--exe" in args:
        exe = args[args.index("--exe") + 1]
    only = None
    if "--fixture" in args:
        only = args[args.index("--fixture") + 1]
    return audit(exe, only)


if __name__ == "__main__":
    sys.exit(main())
