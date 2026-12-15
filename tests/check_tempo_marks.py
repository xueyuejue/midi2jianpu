#!/usr/bin/env python3
"""速度记号三端对账：页眉链 / HTML 标记行 / MusicXML 速度方向块。

为什么需要它（v1.272.0）：

  速度记号是记号家族里最后一个没被三端逐份量过的——力度、和弦、演奏法、
  楔形、段落名、变拍号/转调、歌词各有自己的守卫，`check_xml_tempo.py`
  只核「开 / 关表情两份速度块序列逐字相同」，从不比三端、也不比小节。

  分叉点在「同一小节内多次变速」。MIDI 的 tempo map 完全允许一小节里变
  几次速；产品自带 midtempo.mid 第 1 小节就是 120（tick 0）→ 90（tick 480）
  → 60（tick 1440）。旧版 HTML 的 `tempoAtBar` 是 `map<long,size_t>`，
  每小节只留第一个记号，于是标记行只印 ♩=120，中途两次变速整条消失；
  而页眉链列全 4 个记号、MusicXML 在 measure 1 写 3 个 <metronome>，
  照 HTML 唱的人从头到尾按 120，与另外两端完全相反。

判据：

  A **值序列同批**：页眉链（文本 / HTML 两份）、HTML 标记行三处列出的
    记号值序列必须一致（阶跃记 BPM、渐变记 `rit. A→B` / `accel. A→B`）。
  B **MusicXML 对账**：XML 的速度方向块（<metronome> 的 per-minute 与
    <words>rit./accel.</words> 的起止 BPM）与页眉链同批；渐变在 XML 里
    是「起点 words + 落定 sound」两块，按节拍成一条记号。
  C **小节位置**：HTML 标记行每条记号所在小节、XML 每个速度块所在 measure
    必须与页眉链标的「第 N 小节」对上。
  D **页眉声明 == 实印**：页眉列出的记号数等于 HTML 标记行实印数。
  E **同小节不吞**：内存样本第 1 小节三次变速，HTML 必须印三条、XML 三个
    块、页眉三个小节号；旧版只印一条，牙口正对缺陷。
  E2 **空小节不吞**：另一份内存样本把变速放在完全没有音符的第 2 小节；
    HTML 的补齐空小节路径旧版根本不印速度，页眉 / XML 却都有，这里要求
    三端第 2 小节各有一条。
  E3 **相邻两拍各变一次速不许并簇**（v1.282.0）：第三份内存样本第 1 小节
    120（拍 1）→ 140（拍 2）→ 120（拍 3）→ 140（拍 4），相邻两次正好相隔
    一拍（480 tick）。旧版 `tempoMarksOf` 的聚簇条件写的是「间隔 <= 1 拍」，
    把后三次并成一个 3 点簇；簇内不单调又不是渐变（n>=3 且单调），掉进
    「抖动取末值」分支，只剩最后那个 140——中间两档整条消失，页眉 / HTML /
    XML 三端**一致地错**（A~D 全都看不出来），这里另用「四档必须全在」
    的独立期望钉住。
  E4 **曲尾之后的变速不进摘要**（v1.283.0）：第四份内存样本只有第 1 小节
    4 个四分音符，tempo 90 落在 tick 1920（第 2 小节线）。三端谱面只画到
    第 1 小节，页眉链却旧会写 `♩=120 → 90(第2小节)`——独立期望是页眉 /
    HTML / XML 都只剩曲首 `♩=120` 一条。
  F **选项路**：--transpose / --pickup / --track 各路三端仍同批。
  G **--no-dynamics**：速度不在表情关闭范围内，三端一个不少。
  H **覆盖率下限**：核过份数、带变速份数、同小节多次变速的样本数、负向
    与路径样本数都要够，判据不许在空集上空转（#28 / #32）。

用法：
  python tests/check_tempo_marks.py                 # 全量审计
  python tests/check_tempo_marks.py --self-test     # 纯逻辑自测
  python tests/check_tempo_marks.py --exe PATH      # 指定可执行文件
  python tests/check_tempo_marks.py --fixture X.mid # 只核一份素材
"""
import glob
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")
EDGE = os.path.join(FIX, "edge")

MIN_PIECES = 128              # 与其它守卫一致：130 份 + edge/ 里能出谱的
MIN_TEMPO_PIECES = 5          # 带变速的素材（实测 6 份）
MIN_MULTI_BAR = 1             # 同小节内多次变速的素材（midtempo.mid）
MIN_MARKS = 12                # 全量速度记号条数下限（实测 20+）
MIN_NEG = 1                   # 负向样本
MIN_PATH_CASES = 3            # 三条选项路
MIN_SAMPLE_MARKS = 3          # 内存样本第 1 小节的记号数
MIN_EMPTY_MARKS = 1           # 空小节样本第 2 小节必须有的记号数
MIN_ROUNDTRIP_MARKS = 4       # 相邻两拍各变一次速样本第 1 小节必须四档全在
MIN_TAIL_MARKS = 1            # 尾后样本页眉/HTML/XML 都只剩曲首这一条


PATHS = (("--transpose", "+2"), ("--pickup", "1"), ("--track", "2"))

# 页眉链：整行 `♩=120 → 90(第1小节) → accel. 100→140(第2小节) → …`
# 用 ` → `（两侧空格）作分隔符，渐变内部的 `100→140` 没有空格，不会切错。
CHAIN_HEAD = re.compile(r"♩=([^\s]+)")
CHAIN_ITEM = re.compile(r"^(♩=)?([0-9]+)(?:\.([0-9]+))?$")
CHAIN_BAR = re.compile(r"\(第([0-9]+)小节\)")

# HTML 标记行 span（"<body>" 之后才算，页眉那条速度链不算）
RE_BODY = re.compile(r"<body")
RE_HTML_MARK = re.compile(r"<span class='tempo(?: ramp)?'>([^<]*)</span>")
RE_HTML_MEASURE = re.compile(r"<span class='measure'>")
RE_HTML_BARNOTES = re.compile(r"<span class='barno'>(\d+)</span>")
RE_RAMP = re.compile(r"^(rit\.|accel\.)\s+([0-9]+)→([0-9]+)$")
RE_STEP = re.compile(r"^♩=([0-9]+)$")

# MusicXML：按 measure 聚合，-<direction> 内含 <metronome> 或 <words>rit./accel.
RE_MEASURE = re.compile(r'<measure[^>]*number="([0-9]+)"[^>]*>(.*?)</measure>', re.S)
RE_DIRECTION = re.compile(r"<direction\b[^>]*>.*?</direction>", re.S)
RE_PERMIN = re.compile(r"<per-minute>([0-9]+)</per-minute>")
RE_SOUND = re.compile(r'<sound tempo="([0-9]+)"\s*/>')
RE_WORD = re.compile(r"<words>([^<]*)</words>")
RE_OFFSET = re.compile(r"<offset>([0-9]+)</offset>")


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


# ------------------------------------------------------------------ 归一 --

def norm_mark(s):
    """把页眉链的一段、HTML 的一个 span 折成同一个记号键。

    `♩=90` / `90` → `('step', 90)`
    `rit. 120→60` → `('rit', 120, 60)`
    读不出的段 → None（不折进通过）。
    """
    s = s.strip()
    m = RE_RAMP.match(s)
    if m:
        kind = "rit" if m.group(1).startswith("rit") else "accel"
        return (kind, int(m.group(2)), int(m.group(3)))
    m = RE_STEP.match(s)
    if m:
        return ("step", int(m.group(1)))
    m = CHAIN_ITEM.match(s)
    if m:
        # CHAIN_ITEM = (♩=)?([0-9]+)(\.([0-9]+))?，BPM 恒是第 2 组
        return ("step", int(m.group(2)))
    return None


def chain_marks(line):
    """解析页眉速度链，返回 [(记号键, 第几小节或 None), ...]。"""
    if "♩=" not in line:
        return []
    # 入参应已经是 speed_chain() 截出的纯链；这里仍兜底剥离前置文字。
    i = line.find("♩=")
    head = line[i:] if i >= 0 else line
    segs = [x.strip() for x in head.split(" → ") if x.strip()]
    out = []
    for seg in segs:
        bm = CHAIN_BAR.search(seg)
        bar = int(bm.group(1)) if bm else None
        key = norm_mark(CHAIN_BAR.sub("", seg).strip())
        if key is not None:
            out.append((key, bar))
    return out


def html_marks(html):
    """返回 HTML 标记行的 [(记号键, 第几小节), ...]（不含页眉速度链）。"""
    i = RE_BODY.search(html)
    body = html[i.end():] if i else html
    out = []
    for mo in RE_HTML_MEASURE.finditer(body):
        # 每个 measure 从它自己到下一个 measure 之间取标记行
        end = body.find("<span class='measure'>", mo.end())
        seg = body[mo.start():end if end >= 0 else len(body)]
        marks_text = seg.split("<span class='marks'>", 1)
        if len(marks_text) < 2:
            continue
        marks = marks_text[1].split("</span><span class='notes'>", 1)[0]
        bn = RE_HTML_BARNOTES.search(marks)
        # 第 1 小节不写 barno，就是 1；其余 barno 的值即小节号
        bar = int(bn.group(1)) if bn else 1
        for raw in RE_HTML_MARK.findall(marks):
            key = norm_mark(raw)
            if key is not None:
                out.append((key, bar))
    return out


def xml_marks(xml):
    """返回 MusicXML 的 [(记号键, measure 号), ...]。

    XML 里一条渐变占两块：起点 `<words>rit.|accel.</words> + <sound tempo=起点>`
    （无 offset），落定 `<metronome> + <offset>N</offset> + <sound tempo=终点>`。
    配成一条 (kind, 起点, 终点, 起点 measure)；阶跃每块一条。终点取不到时
    记 (kind, 起点, 起点) 并留着，由小节判据报出来。
    """
    out = []
    blocks = []
    for mm in RE_MEASURE.finditer(xml):
        measure = int(mm.group(1))
        for b in RE_DIRECTION.findall(mm.group(2)):
            if "<metronome>" not in b and not RE_SOUND.search(b) and not RE_WORD.search(b):
                continue
            word = RE_WORD.search(b)
            permin = RE_PERMIN.search(b)
            sound = RE_SOUND.search(b)
            has_off = bool(RE_OFFSET.search(b))
            blocks.append({
                "bar": measure,
                "word": word.group(1).strip() if word else "",
                "bpm": int(permin.group(1)) if permin else (
                    int(sound.group(1)) if sound else None),
                "off": has_off,
            })

    i = 0
    while i < len(blocks):
        b = blocks[i]
        if b["word"] in ("rit.", "accel."):
            kind = "rit" if b["word"].startswith("rit") else "accel"
            start_bpm = b["bpm"]
            end_bpm = start_bpm
            # 落定块：下一块，带 offset、无 words、有 BPM
            if (i + 1 < len(blocks) and blocks[i + 1]["off"]
                    and not blocks[i + 1]["word"] and blocks[i + 1]["bpm"] is not None):
                end_bpm = blocks[i + 1]["bpm"]
                i += 2
            else:
                i += 1
            out.append(((kind, start_bpm, end_bpm), b["bar"]))
            continue
        if b["bpm"] is not None:
            out.append((("step", b["bpm"]), b["bar"]))
        i += 1
    return out


def speed_chain(line):
    """从整行页眉里只截出速度链（从 ♩= 起，到双空格 / ｜ 止）。

    页眉整行形如 `1=C 大调 → 1=D(第5小节)    4/4    ♩=120 → 90(第1小节)`
    或 `♩=120 → 90(第1小节) ｜ 声部：…`。只取 ♩= 之后的那一段，调号链、
    拍号链、声部尾注都不算速度。
    """
    i = line.find("♩=")
    if i < 0:
        return ""
    tail = line[i:]
    cut = re.search(r"\s{2,}|｜", tail)
    return (tail[:cut.start()] if cut else tail).strip()


def text_header(lines):
    """从文本谱里取「变速」页眉链（≥2 个记号）；单一速度不算变速。"""
    for line in lines.split("\n"):
        ch = speed_chain(line)
        if "→" in ch:
            return ch
    return ""


def html_header(html):
    """从 HTML 里取速度链（<body> 之前的页眉，去掉尾部的 ｜）。"""
    i = RE_BODY.search(html)
    head = html[:i.start()] if i else html
    m = re.search(r"♩=[^\n<]{3,120}", head)
    return speed_chain(m.group(0)) if m else ""


# ------------------------------------------------------------------ 判据 --

def seq_errors(label, tc, hc, xc):
    """A + B：三端速度记号的值序列同批。"""
    tv = [k for k, _ in tc]
    hv = [k for k, _ in hc]
    xv = [k for k, _ in xc]
    if tv == hv == xv:
        return []
    return ["%s：速度记号序列不同批——页眉 %s / HTML %s / XML %s"
            % (label, tv, hv, xv)]


def pos_errors(label, tc, hc, xc):
    """C：三端的小节位置一致（页眉链标的第 N 小节 vs HTML/XML 所在小节）。"""
    # 页眉链的曲首不写小节号，HTML / XML 都落在第 1 小节，比较时对齐
    as_bar = lambda b: 1 if b is None else b
    tp = [(k, as_bar(b)) for k, b in tc]
    if not tp:
        return []
    if [(k, as_bar(b)) for k, b in hc] == tp and [(k, as_bar(b)) for k, b in xc] == tp:
        return []
    return ["%s：速度记号小节位置不一致——页眉 %s / HTML %s / XML %s"
            % (label, tp, hc, xc)]


def declare_errors(label, tdecl, hdecl, printed):
    """D：两份页眉链相等，且条数 == HTML 实印数。"""
    errs = []
    if tdecl and hdecl and tdecl != hdecl:
        errs.append("%s：文本页眉速度链与 HTML 页眉速度链不一致——%s / %s"
                    % (label, tdecl, hdecl))
    if printed and not (tdecl or hdecl):
        errs.append("%s：谱面印了 %d 条速度记号，页眉却没有速度链"
                    % (label, printed))
    if tdecl and len(chain_marks(tdecl)) != printed:
        errs.append("%s：页眉链 %d 条与 HTML 实印 %d 条不等"
                    % (label, len(chain_marks(tdecl)), printed))
    return errs


def sample_errors(label, tc, hc, xc):
    """E：同小节三次变速的专项——第 1 小节必须三条都在。"""
    errs = []
    if not tc:
        return ["%s：页眉读不到速度链（样本失效）" % label]
    first_marks = [k for k, b in tc if (1 if b is None else b) == 1]
    if len(first_marks) < MIN_SAMPLE_MARKS:
        errs.append("%s：页眉第 1 小节只列出 %d 条速度（应 >= %d）"
                    % (label, len(first_marks), MIN_SAMPLE_MARKS))
    h_first = [k for k, b in hc if b == 1]
    if len(h_first) < MIN_SAMPLE_MARKS:
        errs.append("%s：HTML 第 1 小节只印 %d 条速度（旧版只 1 条，吞掉两次变速）"
                    % (label, len(h_first)))
    x_first = [k for k, b in xc if b == 1]
    if len(x_first) < MIN_SAMPLE_MARKS:
        errs.append("%s：XML measure 1 只有 %d 个速度块"
                    % (label, len(x_first)))
    return errs


def empty_bar_errors(label, tc, hc, xc):
    """E2：变速落在没有音符的小节时，补齐路径也必须印出来。"""
    errs = []
    want = [k for k, b in tc if (1 if b is None else b) == 2]
    if len(want) < MIN_EMPTY_MARKS:
        errs.append("%s：页眉第 2 小节没有变速（样本失效）" % label)
    got_h = [k for k, b in hc if b == 2]
    got_x = [k for k, b in xc if b == 2]
    if len(got_h) < MIN_EMPTY_MARKS:
        errs.append("%s：HTML 空小节第 2 小节只印 %d 条速度（旧版一条都没有）"
                    % (label, len(got_h)))
    if len(got_x) < MIN_EMPTY_MARKS:
        errs.append("%s：XML measure 2 只有 %d 个速度块"
                    % (label, len(got_x)))
    return errs


def roundtrip_errors(label, tc, hc, xc):
    """E3：相邻两拍各变一次速（间隔正好一拍）时四档必须全在，不许并簇吞档。"""
    want = [(("step", 120), None), (("step", 140), 1),
            (("step", 120), 1), (("step", 140), 1)]
    want_bar = [(k, 1) for k, _ in want]
    errs = []
    if tc != want:
        errs.append("%s：页眉速度链应为 %r，实际 %r（相邻两拍各变一次速时"
                    "中间档被并进同一簇吞掉）" % (label, want, tc))
    if hc != want_bar:
        errs.append("%s：HTML 第 1 小节应印 4 条速度 %r，实际 %r"
                    % (label, want_bar, hc))
    if xc != want_bar:
        errs.append("%s：XML measure 1 应有 4 个速度块 %r，实际 %r"
                    % (label, want_bar, xc))
    return errs


def tail_errors(label, tc, hc, xc):
    """E4：曲尾（末小节线）之后的变速没有谱行承载，不许出现在摘要里。"""
    want_t = [(("step", 120), None)]
    want_b = [(("step", 120), 1)]
    errs = []
    if tc != want_t:
        errs.append("%s：页眉链应只有曲首 ♩=120，实际 %r（曲尾之后的变速"
                    "被页眉摘要成第 2 小节）" % (label, tc))
    if hc != want_b:
        errs.append("%s：HTML 应只有第 1 小节一条 ♩=120，实际 %r"
                    % (label, hc))
    if xc != want_b:
        errs.append("%s：XML 应只有 measure 1 一条速度块，实际 %r"
                    % (label, xc))
    return errs


def coverage_errors(st):
    """H：覆盖不足 = 未核，不许冒充通过。"""
    out = []
    for key, lo in (("pieces", MIN_PIECES), ("tempo_pieces", MIN_TEMPO_PIECES),
                    ("multi_pieces", MIN_MULTI_BAR), ("marks", MIN_MARKS),
                    ("neg_cases", MIN_NEG), ("path_cases", MIN_PATH_CASES),
                    ("sample_marks", MIN_SAMPLE_MARKS),
                    ("empty_marks", MIN_EMPTY_MARKS),
                    ("roundtrip_marks", MIN_ROUNDTRIP_MARKS),
                    ("tail_marks", MIN_TAIL_MARKS)):
        if st.get(key, 0) < lo:
            out.append("%s 只核到 %d，少于下限 %d（判据在空转）"
                       % (key, st.get(key, 0), lo))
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
    st = {"pieces": 0, "tempo_pieces": 0, "multi_pieces": 0, "marks": 0,
          "neg_cases": 0, "path_cases": 0, "sample_marks": 0,
          "empty_marks": 0, "roundtrip_marks": 0, "tail_marks": 0}

    files = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    if only:
        files = [os.path.join(FIX, only)]
    else:
        files += sorted(glob.glob(os.path.join(EDGE, "*.mid")))

    with tempfile.TemporaryDirectory() as td:
        # ---- 内存样本：同小节三次变速 ----
        sys.path.insert(0, FIX)
        import make_fixture
        sample = os.path.join(td, "bar_tempo.mid")
        with open(sample, "wb") as f:
            f.write(make_fixture.build_bar_tempo())
        r, p, h, x = run(exe, sample, td)
        if r.returncode != 0:
            errs.append("bar_tempo.mid：退出码 %d（样本必须能出谱）" % r.returncode)
        else:
            ts, hs, xs = read(p), read(h), read(x)
            tc = chain_marks(text_header(ts))
            hc = html_marks(hs)
            xc = xml_marks(xs)
            st["sample_marks"] = len([k for k, b in hc if b == 1])
            errs.extend(sample_errors("bar_tempo.mid", tc, hc, xc))

        # ---- 内存样本：变速落在没有音符的第 2 小节 ----
        empty = os.path.join(td, "empty_tempo.mid")
        with open(empty, "wb") as f:
            f.write(make_fixture.build_empty_bar_tempo())
        r, p, h, x = run(exe, empty, td)
        if r.returncode != 0:
            errs.append("empty_tempo.mid：退出码 %d（样本必须能出谱）"
                        % r.returncode)
        else:
            ts, hs, xs = read(p), read(h), read(x)
            tc = chain_marks(text_header(ts))
            hc = html_marks(hs)
            xc = xml_marks(xs)
            st["empty_marks"] = len([k for k, b in hc if b == 2])
            errs.extend(empty_bar_errors("empty_tempo.mid", tc, hc, xc))

        # ---- 内存样本：相邻两拍各变一次速（临界簇边界，v1.282.0） ----
        rt_sample = os.path.join(td, "bar_tempo_roundtrip.mid")
        with open(rt_sample, "wb") as f:
            f.write(make_fixture.build_bar_tempo_roundtrip())
        r, p, h, x = run(exe, rt_sample, td)
        if r.returncode != 0:
            errs.append("bar_tempo_roundtrip.mid：退出码 %d（样本必须能出谱）"
                        % r.returncode)
        else:
            ts, hs, xs = read(p), read(h), read(x)
            tc = chain_marks(text_header(ts))
            hc = html_marks(hs)
            xc = xml_marks(xs)
            st["roundtrip_marks"] = len([k for k, b in hc if b == 1])
            errs.extend(roundtrip_errors("bar_tempo_roundtrip.mid", tc, hc, xc))

        # ---- 内存样本：曲尾之后的变速（v1.283.0） ----
        tail_sample = os.path.join(td, "tail_marks.mid")
        with open(tail_sample, "wb") as f:
            f.write(make_fixture.build_tail_marks())
        r, p, h, x = run(exe, tail_sample, td)
        if r.returncode != 0:
            errs.append("tail_marks.mid：退出码 %d（样本必须能出谱）"
                        % r.returncode)
        else:
            ts, hs, xs = read(p), read(h), read(x)
            hdr = next((l for l in ts.split("\n") if "♩=" in l), "")
            tc = chain_marks(speed_chain(hdr))
            hc = html_marks(hs)
            xc = xml_marks(xs)
            st["tail_marks"] = len(hc)
            errs.extend(tail_errors("tail_marks.mid", tc, hc, xc))

        # ---- 逐份素材 ----
        for mid in files:
            name = os.path.basename(mid)
            r, p, h, x = run(exe, mid, td)
            if r.returncode != 0:
                continue                  # 拒绝出谱的文件由别的守卫管
            st["pieces"] += 1
            ts, hs, xs = read(p), read(h), read(x)
            tc = chain_marks(text_header(ts))
            if not tc:
                continue                  # 单一速度：页眉无链可核
            st["tempo_pieces"] += 1
            hc = html_marks(hs)
            xc = xml_marks(xs)
            st["marks"] += len(hc)
            # 同小节多次变速的素材：把 bar=None 的曲首归到第 1 小节后，
            # 第 1 小节有两个以上记号（midtempo.mid 就是 120/90/60）。
            first_bar = [k for k, b in tc if (1 if b is None else b) == 1]
            if len(first_bar) >= 2:
                st["multi_pieces"] += 1
            errs.extend(seq_errors(name, tc, hc, xc))
            errs.extend(pos_errors(name, tc, hc, xc))
            errs.extend(declare_errors(name, text_header(ts), html_header(hs), len(hc)))

        # ---- 选项路 ----
        # --track 2 需要至少两条轨：midtempo.mid 只有一条，换用 meter.mid。
        path_cases = (("--transpose", "+2"), ("--pickup", "1"),
                      ("--track", "2"))
        for path, name in zip(path_cases, ("midtempo.mid", "midtempo.mid",
                                           "meter.mid")):
            r, p, h, x = run(exe, os.path.join(FIX, name), td, path)
            if r.returncode != 0:
                continue
            tc = chain_marks(text_header(read(p)))
            hc = html_marks(read(h))
            xc = xml_marks(read(x))
            if tc and seq_errors("%s %s" % (name, " ".join(path)), tc, hc, xc):
                errs.extend(seq_errors("%s %s" % (name, " ".join(path)),
                                       tc, hc, xc))
                continue
            st["path_cases"] += 1

        # ---- --no-dynamics：速度一个不少 ----
        r0, p0, h0, x0 = run(exe, os.path.join(FIX, "tempo_ramp.mid"), td)
        r1, p1, h1, x1 = run(exe, os.path.join(FIX, "tempo_ramp.mid"), td,
                            ("--no-dynamics",))
        if r0.returncode == 0 and r1.returncode == 0:
            on = html_marks(read(h0))
            off = html_marks(read(h1))
            if on == off and on:
                st["neg_cases"] = 1
            else:
                errs.append("tempo_ramp.mid：--no-dynamics 后速度记号变了——%s / %s"
                            % (on, off))

    errs.extend(coverage_errors(st))
    print("速度记号三端对账：核过 %d 份 / 带变速 %d 份 / 同小节多次 %d 份 / "
          "标记 %d 条 / 样本 %d 条 / 空小节 %d 条 / 相邻拍 %d 条 / 尾后 %d 条 / "
          "负向 %d / 路径 %d"
          % (st["pieces"], st["tempo_pieces"], st["multi_pieces"],
             st["marks"], st["sample_marks"], st["empty_marks"],
             st["roundtrip_marks"], st["tail_marks"], st["neg_cases"],
             st["path_cases"]))
    if errs:
        for e in errs:
            print("  [FAIL]", e)
        print("速度记号三端对账：%d 项问题" % len(errs))
        return 1
    print("速度记号三端对账：通过（0 项问题）")
    return 0


# ------------------------------------------------------------------ 自测 --

def self_test():
    failed = []
    n = [0]

    def ck(cond, name):
        n[0] += 1
        if not cond:
            failed.append(name)

    line = "♩=120 → 90(第1小节) → 60(第1小节) → 120(第3小节)     声部：Vocal"
    tc = chain_marks(speed_chain(line))
    ck(len(tc) == 4, "页眉链解析出 4 条记号：%r" % (tc,))
    ck(tc[0] == (("step", 120), None), "曲首无小节号")
    ck(tc[1] == (("step", 90), 1), "第 2 条是 90/第1小节")
    ck(tc[3] == (("step", 120), 3), "末条是 120/第3小节")
    ck(norm_mark("♩=90") == ("step", 90), "阶跃记号归一")
    ck(norm_mark("90") == ("step", 90), "页眉链省略 ♩= 也归一")
    ck(norm_mark("rit. 120→60") == ("rit", 120, 60), "渐慢记号归一")
    ck(norm_mark("accel. 100→140") == ("accel", 100, 140), "渐快记号归一")
    ck(norm_mark("[C]") is None, "和弦记号不算速度")
    ck(norm_mark("") is None, "空串读不出")

    ramp = "♩=100 → accel. 100→140(第2小节) → rit. 140→80(第4小节) → 120(第8小节)"
    tr = chain_marks(speed_chain(ramp))
    ck(len(tr) == 4, "渐变链解析出 4 条（不是按 → 字符数）：%r" % (tr,))
    ck(tr[1][0] == ("accel", 100, 140), "渐快起止 BPM 正确")
    ck(tr[2][0] == ("rit", 140, 80), "渐慢起止 BPM 正确")

    h = ("<body><span class='measure'><span class='marks'>"
         "<span class='tempo'>♩=120</span><span class='tempo'>♩=90</span>"
         "<span class='tempo'>♩=60</span></span><span class='notes'></span></span>"
         "<span class='measure'><span class='marks'><span class='barno'>3</span>"
         "<span class='tempo'>♩=120</span></span><span class='notes'></span></span>")
    hc = html_marks(h)
    ck(len(hc) == 4, "HTML 标记行解析 4 条：%r" % (hc,))
    ck(hc[:3] == [(("step", 120), 1), (("step", 90), 1), (("step", 60), 1)],
       "第 1 小节三条都在")
    ck(hc[3] == ((("step", 120)), 3), "第 2 个 measure 的 barno=3 对上")

    x = ('<score-partwise><part id="P1">'
         '<measure number="1">'
         '<direction><direction-type><metronome><per-minute>120</per-minute>'
         '</metronome></direction-type><sound tempo="120"/></direction>'
         '<direction><direction-type><metronome><per-minute>90</per-minute>'
         '</metronome></direction-type><offset>480</offset>'
         '<sound tempo="90"/></direction>'
         '<direction><direction-type><metronome><per-minute>60</per-minute>'
         '</metronome></direction-type><offset>1440</offset>'
         '<sound tempo="60"/></direction>'
         '</measure>'
         '<measure number="3"><direction><direction-type><metronome>'
         '<per-minute>120</per-minute></metronome></direction-type>'
         '<sound tempo="120"/></direction></measure>'
         '</part></score-partwise>')
    xc = xml_marks(x)
    ck(len(xc) == 4, "XML 速度块解析 4 条：%r" % (xc,))
    ck(xc[:3] == [(("step", 120), 1), (("step", 90), 1), (("step", 60), 1)],
       "XML measure 1 三条都在")

    xr = ('<score-partwise><part id="P1"><measure number="2">'
          '<direction><direction-type><words>rit.</words></direction-type>'
          '<sound tempo="140"/></direction>'
          '<direction><direction-type><offset>960</offset>'
          '<sound tempo="80"/></direction>'
          '</measure></part></score-partwise>')
    xrc = xml_marks(xr)
    ck(xrc == [(("rit", 140, 80), 2)], "XML 渐变两块合成一条：%r" % (xrc,))

    ck(seq_errors("t", tc, tc, tc) == [], "三端序列相同不许报")
    ck(seq_errors("t", tc, tc[:2], tc) != [], "HTML 吞掉两条必须报")
    ck(pos_errors("t", tc, hc, xc) == [], "三端小节位置相同不许报")
    ck(pos_errors("t", tc, [(k, 2) for k, _ in hc], xc) != [],
       "HTML 小节位置错必须报")
    ck(declare_errors("t", speed_chain(line), speed_chain(line), 4) == [], "页眉 == 实印不许报")
    ck(declare_errors("t", speed_chain(line), speed_chain(line), 2) != [], "页眉 4 实印 2 必须报")
    ck(declare_errors("t", speed_chain(line), speed_chain(line).replace("120", "90"), 4) != [],
       "两份页眉不一致必须报")
    ck(sample_errors("t", tc, [(("step", 120), 1)] * 1, xc) != [],
       "样本第 1 小节只印一条必须报")
    ck(sample_errors("t", tc, hc, xc) == [], "样本三条齐全不许报")

    rt_line = "♩=120 → 140(第1小节) → 120(第1小节) → 140(第1小节)     声部：Melody"
    rt_tc = chain_marks(speed_chain(rt_line))
    ck(rt_tc == [(("step", 120), None), (("step", 140), 1),
                 (("step", 120), 1), (("step", 140), 1)],
       "页眉链相邻拍四档解析：%r" % (rt_tc,))
    rt_want = [(("step", 120), 1), (("step", 140), 1),
               (("step", 120), 1), (("step", 140), 1)]
    ck(roundtrip_errors("t", rt_tc, rt_want, rt_want) == [],
       "相邻拍四档齐全不许报")
    ck(roundtrip_errors("t", rt_tc[:2], rt_want[:2], rt_want[:2]) != [],
       "相邻拍并簇只剩两档必须报")

    etc = chain_marks("♩=120 → 90(第2小节)")
    ehc = [(("step", 120), 1), (("step", 90), 2)]
    exc = list(ehc)
    ck(empty_bar_errors("t", etc, ehc, exc) == [], "空小节三端齐全不许报")
    ck(empty_bar_errors("t", etc, ehc[:1], exc) != [], "HTML 空小节丢一条必须报")

    tail_tc = [((("step", 120)), None)]
    tail_want = [(("step", 120), 1)]
    ck(tail_errors("t", tail_tc, tail_want, tail_want) == [],
       "尾后样本只剩曲首一条不许报")
    ck(tail_errors("t", tail_tc + [("step", 90), 2],
                   tail_want, tail_want) != [],
       "尾后变速写进摘要必须报")

    if FIX not in sys.path:
        sys.path.insert(0, FIX)
    import make_fixture as _mf
    b_rt = _mf.build_bar_tempo_roundtrip()
    b_bar = _mf.build_bar_tempo()
    ck(len(b_rt) > 100 and b_rt[:4] == b"MThd" and b_rt != b_bar,
       "相邻拍样本 build_bar_tempo_roundtrip 造出了另一份 SMF")

    full = {"pieces": MIN_PIECES, "tempo_pieces": MIN_TEMPO_PIECES,
            "multi_pieces": MIN_MULTI_BAR, "marks": MIN_MARKS,
            "neg_cases": MIN_NEG, "path_cases": MIN_PATH_CASES,
            "sample_marks": MIN_SAMPLE_MARKS, "empty_marks": MIN_EMPTY_MARKS,
            "roundtrip_marks": MIN_ROUNDTRIP_MARKS,
            "tail_marks": MIN_TAIL_MARKS}
    ck(coverage_errors(full) == [], "齐备时不许报未核")
    for key in full:
        broke = dict(full)
        broke[key] = 0
        ck(coverage_errors(broke) != [], "%s=0 必须报未核" % key)

    print("check_tempo_marks self-test: %d 项，%d 失败" % (n[0], len(failed)))
    for f in failed:
        print("  [FAIL]", f)
    return 0 if not failed else 1


def main():
    args = sys.argv[1:]
    if "--self-test" in args:
        return self_test()
    exe = default_exe()
    if "--exe" in args:
        exe = args[args.index("--exe") + 1]
    only = None
    if "--fixture" in args:
        only = args[args.index("--fixture") + 1]
    return audit(exe, only)


if __name__ == "__main__":
    sys.exit(main())
