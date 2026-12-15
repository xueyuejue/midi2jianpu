#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""段落名（0x06 marker）三端对账：文本谱的 `[副歌]`、MusicXML 的
`<direction><words>`、HTML 的 `.section` 必须是同一批名字、落在同一条谱行、
同一小节，且页眉「段落 N」与实印数相等。

为什么需要这条判据（v1.270.0）：

  * 记号家族里力度、和弦、演奏法、楔形各有三端守卫，**段落名没有**。它看着
    只是一段文字，三端都从同一份 `ExpressionMap` 取，似乎不会分叉；分叉的
    不是文字，是**画在哪一行**。
  * 文本谱把段落名印在旋律行（`formatJianpu` 只把和弦表传给 `isMain` 那一行，
    段落名走同一段代码），HTML 用 `showTempo`（= 第一行谱）门控，MusicXML
    挂在 `partIdx == 1` 上。130 份素材里每一份的旋律恰好都是第一条轨，
    三种口径因此一直等价——直到旋律在第二条轨（DAW 导出常见：第 1 轨钢琴、
    第 2 轨人声）。实测 `.probe/v1270/mk_section_part.py` 的样本：文本谱印在
    `[Vocal]` 行，HTML / MusicXML 印在 `Pad` 行（#79 语料没有的形状就是盲区）。
  * 这条判据只对「旋律不在第一条轨」有牙，语料里没有这份形状，所以样本由
    `tests/fixtures/make_fixture.build_section_part()` 在内存里造（#28 零样本
    不是通过：样本必须真的有两个段落名、两条谱行、且旋律不是第一行）。

判据（逐素材）：

  A 三端名字同批：文本 / XML / HTML 的段落名多重集必须相等。
  B 归属行一致：每个段落名在哪一条谱行（文本小标题 / HTML `<h3>` / XML
    `<part-name>`）三端必须相同——这是本判据的核心，旧版红的正是这一条。
  C 位置一致：段落名落在第几小节（文本按 `|` 累计段序、HTML 按
    `<span class='measure'>` 计数、XML 按 measure 序号）三端必相同。
  D 页眉声明：文本与 HTML 页眉的「段落 N」相等，且等于三端实印数。
  E 关得掉：`--no-dynamics` 时三端段落名清零、页眉不再声明（段落名在
    文档划定的关闭范围内）。
  F 内存样本的形状：两个名字各一次、全部落在 `Vocal` 行、`Pad` 行 0 个，
    且 `Vocal` 不是第一条谱行（否则判据在语料上自动空转，见模块说明）。
  G 选项路：`--transpose +2` / `--pickup 1` / `--track 2` 三路仍同批同位置。
  H 覆盖：核过份数、带段落素材数、名字总数、带段落谱行数、负向与路径例数
    都要够（#32 数不出项数就是空转）。

名字比较前一律过 `canon()`：文本谱把 `[` `]` `|` 与换行换成全角 / 空格
（`escapeForTextScore`），XML / HTML 原样保留，三端本来就不同形——判据比的是
「同一个名字」，不是转义写法（转义归 `check_utf8.py` 管，#64 入口不对等先实测）。
非 UTF-8（GBK / SJIS）文件的名字在本判据里读不出来，这些文件只核
XML ↔ HTML 与页眉声明，并在通过行单列「名字读不出 N 份」，不许写成通过。

用法：
    python tests/check_section_marks.py [--exe PATH] [--fixture NAME]
    python tests/check_section_marks.py --self-test

不依赖第三方库；失败返回非 0，可直接用于 CI。
"""
import glob
import html as htmllib
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")
EDGE = os.path.join(ROOT, "tests", "fixtures", "edge")

RE_TRACK_HEAD = re.compile(r"^\[([^\]]+)\] \((\d+) 音符\)")
RE_TOKEN = re.compile(r"\[([^\]]*)\]")
RE_DECL = re.compile(r"段落 (\d+)")
RE_HTML_TRACK = re.compile(r"<div class='track'>(.*?)(?=<div class='track'>|</body>)", re.S)
RE_HTML_H3 = re.compile(r"<h3>([^<]*)")
RE_HTML_MEASURE = re.compile(r"<span class='measure'>")
RE_HTML_SECTION = re.compile(r"class='section'>([^<]*)")
RE_XML_SCORE_PART = re.compile(
    r"<score-part id=\"([^\"]+)\">\s*<part-name>([^<]*)</part-name>")
RE_XML_PART = re.compile(r"<part id=\"([^\"]+)\">(.*?)</part>", re.S)
RE_XML_MEASURE = re.compile(r"<measure\b.*?</measure>", re.S)
RE_XML_WORDS = re.compile(r"<words>([^<]*)</words>")

# 下限（按实测留余量）。全量实测见通过行。
MIN_PIECES = 128      # 与其它守卫一致：130 份 + edge/ 里能出谱的
MIN_SECTION_PIECES = 3
MIN_MARKS = 4
MIN_ROWS = 3
MIN_NEG = 1
MIN_PATH_CASES = 3
MIN_SAMPLE_MARKS = 2
MIN_TAIL_CASES = 1   # 曲尾之后的段落名样本（v1.283.0）

PATHS = (("--transpose", "+2"), ("--pickup", "1"), ("--track", "2"))

# 文本谱里 `[...]` 是四种记号共用的语法（#8）。这里不靠词表猜，而是先用
# 一份独立实现从 MIDI 里读出 0x06 的真实文本，再逐端只数这些名字——
# 和弦 / 拍号 / 力度 / 转调即使同形也不会被误认（#27 独立词表）。
SMF_TEXT_PREFIX = 0x06

# 段落名里能出现在 `<words>`、但不是段落名的固定词：速度渐变（`rit.` /
# `accel.`）和五声调式标注（`G 徵调式（宫音 C）`）。`<words>` 是纯文字元素的
# 共用通道，判据要按来源认领（#70 同一个数不等于同一个含义）。
NON_SECTION_WORDS = {"rit.", "accel."}


def is_section_word(w):
    if w.strip() in NON_SECTION_WORDS:
        return False
    return "调式" not in w and "宫音" not in w


def canon(name):
    """把三端各不相同的写法归一到同一个名字。

    文本谱对 `[` `]` `|` 与换行做了替换（否则会把 `[名字]` 语法撑破），
    XML / HTML 保留原字符；这里把三者折成同一形再比。
    """
    flat = (name.replace("[", "［").replace("]", "］").replace("|", "｜"))
    return re.sub(r"\s+", " ", flat).strip()


def varlen(b, i):
    """读一个 VLQ，返回 (值, 新下标)。"""
    v = 0
    while i < len(b):
        c = b[i]
        i += 1
        v = (v << 7) | (c & 0x7F)
        if not c & 0x80:
            break
    return v, i


def midi_sections(path):
    """独立解析 SMF，返回段落名列表（按文件顺序）。

    只认 0x06 marker；跑 running status、跳过 SysEx / meta / 其它事件。
    解析失败一律返回空表——有缺陷的文件由别的守卫管，这里不重复定罪。
    """
    try:
        data = open(path, "rb").read()
    except OSError:
        return []
    if data[:4] != b"MThd":
        return []
    out = []
    try:
        ntrk = int.from_bytes(data[10:12], "big")
        i = 14
        for _ in range(ntrk):
            if data[i:i + 4] != b"MTrk":
                break
            length = int.from_bytes(data[i + 4:i + 8], "big")
            j = i + 8
            end = min(j + length, len(data))
            status = 0
            while j < end:
                _, j = varlen(data, j)
                if j >= end:
                    break
                b0 = data[j]
                if b0 & 0x80:
                    status = b0
                    j += 1
                else:
                    b0 = status
                if b0 == 0xFF:
                    kind = data[j]
                    j += 1
                    ln, j = varlen(data, j)
                    payload = data[j:j + ln]
                    j += ln
                    if kind == SMF_TEXT_PREFIX:
                        out.append(payload.decode("utf-8", "replace"))
                    if kind == 0x2F:
                        break
                    status = 0
                elif b0 in (0xF0, 0xF7):
                    ln, j = varlen(data, j)
                    j += ln
                    status = 0
                elif b0 & 0xF0 in (0xC0, 0xD0):
                    j += 1
                elif b0 & 0xF0 in (0x80, 0x90, 0xA0, 0xB0, 0xE0):
                    j += 2
                else:
                    # 未知状态字节：放弃这份文件，别在这里制造幻影段落名
                    return out
            i = end
            if i % 2:
                i += 1
    except (IndexError, ValueError):
        return out
    return out


# ---------------------------------------------------------------- 文本谱 ----

def text_sections(s, names):
    """文本谱 -> (Counter{(行名, 名字)}, Counter{名字}, Counter{(名字, 小节序)})。

    行名取小标题 `[Vocal] (64 音符) · 和弦: 1 个` 里的 Vocal（去掉
    「 · 声部2」这类后缀）。小节序按 `|` 累计——打印折行与音乐小节不是一
    回事（#76），所以数竖线而不是数行。
    """
    rows, total, pos = Counter(), Counter(), Counter()
    row = None
    base = 0
    for line in s.splitlines():
        m = RE_TRACK_HEAD.match(line)
        if m:
            row = canon(m.group(1).split(" · ")[0])
            base = 0
            continue
        if row is None or "|" not in line:
            continue
        for t in RE_TOKEN.finditer(line):
            name = canon(t.group(1))
            if name not in names:
                continue
            bar = base + line[:t.start()].count("|")
            rows[(row, name)] += 1
            total[name] += 1
            pos[(name, bar)] += 1
        base += line.count("|")
    return rows, total, pos


def text_declared(s):
    """文本谱页眉的「段落 N」；没有字段时 None。"""
    for line in s.splitlines():
        if line.startswith("1="):
            m = RE_DECL.search(line)
            return int(m.group(1)) if m else None
    return None


def html_declared(s):
    """HTML 页眉的「段落 N」。页眉是一整行，不能按行首匹配。"""
    m = RE_DECL.search(s)
    return int(m.group(1)) if m else None


# ------------------------------------------------------------------- HTML ---

def html_sections(s, names):
    """HTML -> (Counter{(行名, 名字)}, Counter{名字}, Counter{(名字, 小节序)})。

    只读 <body> 之后的 `<div class='track'>` 块；行名取 `<h3>` 的首段。
    小节序 = 该记号之前的小节 span 数 - 1（记号在自己的小节 span 里）。
    """
    i = s.find("<body")
    body = s[i:] if i >= 0 else s
    rows, total, pos = Counter(), Counter(), Counter()
    for m in RE_HTML_TRACK.finditer(body):
        block = m.group(1)
        h = RE_HTML_H3.search(block)
        row = canon(htmllib.unescape(h.group(1) if h else "?"))
        for t in RE_HTML_SECTION.finditer(block):
            name = canon(htmllib.unescape(t.group(1)))
            if name not in names:
                continue
            bar = len(RE_HTML_MEASURE.findall(block[:t.start()])) - 1
            rows[(row, name)] += 1
            total[name] += 1
            pos[(name, bar)] += 1
    return rows, total, pos


def html_rows(s):
    """HTML 全部谱行名（按出现顺序）。"""
    i = s.find("<body")
    body = s[i:] if i >= 0 else s
    out = []
    for m in RE_HTML_TRACK.finditer(body):
        h = RE_HTML_H3.search(m.group(1))
        if h:
            out.append(canon(htmllib.unescape(h.group(1))))
    return out


def html_section_count(s):
    """HTML 全量 `.section` 个数（未过滤名字，用于页眉声明对账）。"""
    i = s.find("<body")
    body = s[i:] if i >= 0 else s
    return len(RE_HTML_SECTION.findall(body))


# --------------------------------------------------------------- MusicXML ---

def xml_sections(s, names):
    """MusicXML -> (Counter{(part 名, 名字)}, Counter{名字}, Counter{(名字, 小节序)})。"""
    rows, total, pos = Counter(), Counter(), Counter()
    # <part-name> 在 <part-list> 里，<part id> 才带乐谱内容——两处按 id 对上，
    # 否则只能读到「第几个 part」，读不出它是哪一行（这正是本判据的关键）。
    names_by_id = {pid: canon(htmllib.unescape(nm))
                   for pid, nm in RE_XML_SCORE_PART.findall(s)}
    for pm in RE_XML_PART.finditer(s):
        block = pm.group(2)
        row = names_by_id.get(pm.group(1), "?")
        for bi, meas in enumerate(RE_XML_MEASURE.findall(block)):
            for w in RE_XML_WORDS.findall(meas):
                name = canon(htmllib.unescape(w))
                if name not in names:
                    continue
                rows[(row, name)] += 1
                total[name] += 1
                pos[(name, bi)] += 1
    return rows, total, pos


def xml_word_count(s):
    """XML 全量段落名个数（排除 rit. / accel. 两个速度词）。"""
    return len([w for w in RE_XML_WORDS.findall(s) if is_section_word(w)])


# ---------------------------------------------------------------- 判据本体 ---

def name_errors(label, tt, xt, ht):
    """A：三端名字同批。"""
    if tt == xt == ht:
        return []
    return ["%s：三端段落名不同批——文本 %s / XML %s / HTML %s"
            % (label, dict(tt), dict(xt), dict(ht))]


def row_errors(label, tr, xr, hr):
    """B：每个段落名落在哪条谱行，三端必须一致（本判据的核心）。"""
    if tr == xr == hr:
        return []
    def by_row(c):
        out = {}
        for (row, name), n in sorted(c.items()):
            out.setdefault(name, []).append("%s×%d" % (row, n))
        return out
    return ["%s：段落名归属谱行不一致——文本 %s / XML %s / HTML %s"
            % (label, by_row(tr), by_row(xr), by_row(hr))]


def pos_errors(label, tp, xp, hp):
    """C：段落名落在第几小节，三端必须一致。"""
    if tp == xp == hp:
        return []
    def by_name(c):
        out = {}
        for (name, bar), n in sorted(c.items()):
            out.setdefault(name, []).append("%d小节×%d" % (bar, n))
        return out
    return ["%s：段落名小节位置不一致——文本 %s / XML %s / HTML %s"
            % (label, by_name(tp), by_name(xp), by_name(hp))]


def declare_errors(label, tdecl, hdecl, n_printed):
    """D：页眉声明（文本与 HTML 各一份）相等，且等于实印数。"""
    errs = []
    if tdecl is not None and hdecl is not None and tdecl != hdecl:
        errs.append("%s：文本页眉「段落 %d」与 HTML 页眉「段落 %d」不一致"
                    % (label, tdecl, hdecl))
    decl = tdecl if tdecl is not None else hdecl
    if decl is None:
        if n_printed:
            errs.append("%s：三端印了 %d 个段落名，页眉却没有「段落 N」声明"
                        % (label, n_printed))
    elif decl != n_printed:
        errs.append("%s：页眉声明段落 %d，三端实印 %d 个"
                    % (label, decl, n_printed))
    return errs


def coverage_errors(st):
    """H：覆盖不足 = 未核，不许冒充通过（#28 / #32）。"""
    out = []
    for key, lo in (("pieces", MIN_PIECES), ("section_pieces", MIN_SECTION_PIECES),
                    ("marks", MIN_MARKS), ("rows", MIN_ROWS),
                    ("neg_cases", MIN_NEG), ("path_cases", MIN_PATH_CASES),
                    ("sample_marks", MIN_SAMPLE_MARKS),
                    ("tail_cases", MIN_TAIL_CASES)):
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
    st = {"pieces": 0, "section_pieces": 0, "marks": 0, "rows": 0,
          "neg_cases": 0, "path_cases": 0, "sample_marks": 0,
          "unreadable": 0, "rejected": [], "tail_cases": 0}

    files = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    if only:
        files = [os.path.join(FIX, only)]
    else:
        files += sorted(glob.glob(os.path.join(EDGE, "*.mid")))

    with tempfile.TemporaryDirectory() as td:
        # ---- 内存样本（旋律不在第一条轨）----
        sys.path.insert(0, FIX)
        import make_fixture
        sample = os.path.join(td, "section_part.mid")
        with open(sample, "wb") as f:
            f.write(make_fixture.build_section_part())
        names = {"Intro", "Chorus"}
        r, p, h, x = run(exe, sample, td)
        if r.returncode != 0:
            errs.append("section_part.mid：退出码 %d（这份样本必须能出谱）"
                        % r.returncode)
        else:
            ts, xs, hs = read(p), read(x), read(h)
            tr, tt, tp = text_sections(ts, names)
            xr, xt, xp = xml_sections(xs, names)
            hr, ht, hp = html_sections(hs, names)
            st["sample_marks"] = sum(tt.values())
            tag = "section_part.mid"
            errs.extend(name_errors(tag, tt, xt, ht))
            errs.extend(row_errors(tag, tr, xr, hr))
            errs.extend(pos_errors(tag, tp, xp, hp))
            errs.extend(declare_errors(tag, text_declared(ts),
                                       html_declared(hs), xml_word_count(xs)))
            # F：形状本身要成立，否则判据在语料上自动空转。
            all_rows = html_rows(hs)
            if len(all_rows) < 2:
                errs.append("%s：样本只有 %d 条谱行（必须两条才能核归属）"
                            % (tag, len(all_rows)))
            elif all_rows[0] == "Vocal":
                errs.append("%s：样本的旋律行就是第一条谱行，判据会与"
                            "「第一行」口径重合而失效" % tag)
            for (row, name), _n in tr.items():
                if row != "Vocal":
                    errs.append("%s：段落名「%s」印在「%s」行，应只印在旋律行"
                                "「Vocal」" % (tag, name, row))

            # G：三条选项路仍同批同位置。
            for opt in PATHS:
                ro, po, ho, xo = run(exe, sample, td, opt)
                if ro.returncode != 0:
                    errs.append("%s [%s %s]：退出码 %d"
                                % (tag, opt[0], opt[1], ro.returncode))
                    continue
                st["path_cases"] += 1
                ot, oxt, oht = read(po), read(xo), read(ho)
                _, t2, tp2 = text_sections(ot, names)
                _, x2, xp2 = xml_sections(oxt, names)
                _, h2, hp2 = html_sections(oht, names)
                ptag = "%s [%s %s]" % (tag, opt[0], opt[1])
                errs.extend(name_errors(ptag, t2, x2, h2))
                errs.extend(pos_errors(ptag, tp2, xp2, hp2))

            # E：关得掉。
            rn, pn, hn, xn = run(exe, sample, td, ["--no-dynamics"])
            if rn.returncode != 0:
                errs.append("%s [--no-dynamics]：退出码 %d" % (tag, rn.returncode))
            else:
                st["neg_cases"] += 1
                left = (sum(text_sections(read(pn), names)[1].values()) +
                        xml_word_count(read(xn)) +
                        html_section_count(read(hn)))
                if left:
                    errs.append("%s [--no-dynamics]：三端还剩 %d 个段落名"
                                % (tag, left))
                d1 = text_declared(read(pn))
                d2 = html_declared(read(hn))
                if d1 is not None or d2 is not None:
                    errs.append("%s [--no-dynamics]：页眉仍在声明段落 %r/%r"
                                % (tag, d1, d2))

        # ---- 内存样本：曲尾之后的段落名（v1.283.0） ----
        # 只有第 1 小节有音，段落名 Tail 与 Intro 在 tick 1920（第 2 小节线）。
        # 三端只画到第 1 小节，Tail 不印；旧版页眉仍写「段落 2」。
        tail = os.path.join(td, "tail_marks.mid")
        with open(tail, "wb") as f:
            f.write(make_fixture.build_tail_marks())
        r, p, h, x = run(exe, tail, td)
        if r.returncode != 0:
            errs.append("tail_marks.mid：退出码 %d（样本必须能出谱）"
                        % r.returncode)
        else:
            ts, xs, hs = read(p), read(x), read(h)
            tnames = {"Intro", "Tail"}
            _, tt, _ = text_sections(ts, tnames)
            _, xt, _ = xml_sections(xs, tnames)
            _, ht, _ = html_sections(hs, tnames)
            tag2 = "tail_marks.mid"
            st["tail_cases"] = 1
            if "Tail" in tt or "Tail" in xt or "Tail" in ht:
                errs.append("%s：曲尾之后的段落名 Tail 被印出来了" % tag2)
            errs.extend(name_errors(tag2, tt, xt, ht))
            errs.extend(declare_errors(tag2, text_declared(ts),
                                       html_declared(hs), xml_word_count(xs)))

        # ---- 全量素材 ----
        for mid in files:
            name = os.path.basename(mid)
            r, p, h, x = run(exe, mid, td)
            if r.returncode != 0:
                st["rejected"].append((name, r.returncode))
                continue
            st["pieces"] += 1
            ts, xs, hs = read(p), read(x), read(h)
            raw = [t for t in midi_sections(mid) if t]
            # 产品把段落名截到 40 个字符（truncateUtf8Chars(..., 40)），判据按
            # 同一口径截断再比。GBK / SJIS 的字节在这里解不出来（U+FFFD），
            # 那些文件只核 XML ↔ HTML 与页眉声明，并在通过行单列。
            secs = {canon(t[:40]) for t in raw}
            readable = all("\ufffd" not in n for n in secs)
            if not secs:
                if text_declared(ts) is not None or html_declared(hs) is not None:
                    errs.append("%s：文件没有 0x06 段落标记，页眉却声明了段落"
                                % name)
                continue
            xr, xt, xp = xml_sections(xs, secs)
            hr, ht, hp = html_sections(hs, secs)
            tr, tt, tp = text_sections(ts, secs)
            if xml_word_count(xs) or html_section_count(hs):
                st["section_pieces"] += 1
            st["marks"] += len([n for n in xt])
            st["rows"] += len({row for (row, _n) in xr})
            if readable:
                errs.extend(name_errors(name, tt, xt, ht))
                errs.extend(row_errors(name, tr, xr, hr))
                errs.extend(pos_errors(name, tp, xp, hp))
            else:
                st["unreadable"] += 1
                if sum(xt.values()) != sum(ht.values()):
                    errs.append("%s：XML 与 HTML 段落名数不同（%d vs %d）"
                                % (name, sum(xt.values()), sum(ht.values())))
            errs.extend(declare_errors(name, text_declared(ts),
                                       html_declared(hs), xml_word_count(xs)))

    if only:
        print("--fixture 单份模式：只核这一份，覆盖面下限不参与（CI 走全量）")
    else:
        errs.extend(coverage_errors(st))
    print("核过 %d 份作品：其中 %d 份带段落名，数到 %d 个名字、%d 条带段落谱行"
          % (st["pieces"], st["section_pieces"], st["marks"], st["rows"]))
    print("按设计不出谱（rc≠0，不是缺陷）：%d 份%s"
          % (len(st["rejected"]),
             "".join(" %s(rc=%d)" % r for r in st["rejected"])))
    print("名字读不出（非 UTF-8，只核 XML↔HTML）：%d 份" % st["unreadable"])
    print("内存样本 section_part.mid：%d 个段落名；尾后样本 %d 例；"
          "负向 --no-dynamics %d 例；选项路 %d 例"
          % (st["sample_marks"], st["tail_cases"], st["neg_cases"],
             st["path_cases"]))
    if errs:
        for e in errs:
            print("  [FAIL] " + e)
        print("段落名三端对账：%d 处问题（核过 %d 份）" % (len(errs), st["pieces"]))
        return 1
    print("段落名三端对账：A 名字同批 / B 归属行一致 / C 小节位置 / D 声明与实印"
          " / E 关得掉 / F 样本形状 / G 选项路 / H 覆盖，全部通过")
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

    # ---- canon：三端不同写法归一到同一形 ----
    ck(canon("[Verse]") == canon("［Verse］"), "全角/半角括号归一")
    ck(canon("Verse|Chorus") == canon("Verse｜Chorus"), "竖线归一")
    ck(canon("Verse\nChorus") == canon("Verse Chorus"), "换行折成空格")
    ck(canon(" Intro ") == "Intro", "去首尾空白")
    ck(canon("Verse\r\nChorus") == canon("Verse\nChorus"),
       "CRLF 与 LF 归一到同一形")

    # ---- SMF 段落名（独立解析）----
    sample = os.path.join(FIX, "sample.mid")
    ck(midi_sections(sample) == ["Intro"], "SMF 解析读出 sample.mid 的段落名")
    ck(midi_sections(os.path.join(FIX, "no_such_file.mid")) == [],
       "读不到的文件返回空表")

    # ---- 文本谱 ----
    t1 = ("1=C 大调  4/4  ♩=120  段落 2\n"
          "[Pad] (3 音符)\n1,+3,+5 - - -  |\n"
          "[Vocal] (8 音符)\n[Intro] [C] 1 2 3 4  |\n[Chorus] 5 6 7 1'  |\n")
    tr, tt, tp = text_sections(t1, {"Intro", "Chorus"})
    ck(tt == Counter({"Intro": 1, "Chorus": 1}),
       "文本只数段落名，[C] 不算：%r" % (tt,))
    ck(tr == Counter({("Vocal", "Intro"): 1, ("Vocal", "Chorus"): 1}),
       "文本归属行按小标题取：%r" % (tr,))
    ck(tp == Counter({("Intro", 0): 1, ("Chorus", 1): 1}),
       "文本小节序按 | 累计：%r" % (tp,))
    ck(text_declared(t1) == 2, "页眉段落数读出 2")
    ck(text_declared("1=C 大调  4/4  ♩=120\n") is None, "没有字段时返回 None")
    tr2, _, _ = text_sections("[Vocal] (8 音符) · 声部2\n[Intro] 1 2 3 4  |\n",
                              {"Intro"})
    ck(list(tr2)[0][0] == "Vocal", "小标题的「· 声部2」后缀不算进行名")

    # ---- HTML ----
    h1 = ("<body><div class='track'><h3>Pad <small>(3 音符)</small></h3>"
          "<div class='row'><span class='measure'><span class='marks'></span>"
          "<span class='notes'>1</span></span></div></div>"
          "<div class='track'><h3>Vocal <small>(8 音符)</small></h3>"
          "<div class='row'><span class='measure'><span class='marks'>"
          "<span class='section'>Intro</span></span><span class='notes'>1"
          "</span></span><span class='measure'><span class='marks'>"
          "<span class='section'>Chorus</span></span><span class='notes'>2"
          "</span></span></div></div></body>")
    hr, ht, hp = html_sections(h1, {"Intro", "Chorus"})
    ck(ht == Counter({"Intro": 1, "Chorus": 1}), "HTML 读出两个段落名：%r" % (ht,))
    ck(hr == Counter({("Vocal", "Intro"): 1, ("Vocal", "Chorus"): 1}),
       "HTML 归属行取 <h3>：%r" % (hr,))
    ck(hp == Counter({("Intro", 0): 1, ("Chorus", 1): 1}),
       "HTML 小节序按 measure span 计数：%r" % (hp,))
    ck(html_sections("<style>.section{color:red}</style><body></body>",
                     {"Intro"})[1] == Counter(), "CSS 里的 .section 不算")
    ck(html_rows(h1) == ["Pad", "Vocal"], "HTML 行名按出现顺序：%r" % (html_rows(h1),))
    ck(html_section_count(h1) == 2, "HTML 全量 .section 计数 2")
    ck(html_declared("<body><p>1=C ｜ 段落 3</p></body>") == 3,
       "HTML 页眉段落数读出 3")

    # ---- MusicXML ----
    x1 = ('<score-partwise><part-list><score-part id="P1"><part-name>Pad'
          '</part-name></score-part><score-part id="P2"><part-name>Vocal'
          '</part-name></score-part></part-list>'
          '<part id="P1"><measure number="1"><direction><direction-type>'
          '<words>Intro</words></direction-type></direction><note/></measure>'
          '<measure number="2"><note/></measure></part>'
          '<part id="P2"><measure number="1"><note/></measure>'
          '<measure number="2"><note/></measure></part></score-partwise>')
    xr, xt, xp = xml_sections(x1, {"Intro"})
    ck(xt == Counter({"Intro": 1}), "XML 只数 <words>：%r" % (xt,))
    ck(xr == Counter({("Pad", "Intro"): 1}),
       "XML 归属行取 <part-name>（旧版把段落名写在第一个 part）：%r" % (xr,))
    ck(xp == Counter({("Intro", 0): 1}), "XML 小节序取 measure 序号：%r" % (xp,))
    ck(xml_sections("<score-partwise></score-partwise>", {"Intro"})[1] == Counter(),
       "空谱读出零个段落名")
    x2 = ('<part id="P1"><measure><direction><direction-type><words>rit.'
          '</words></direction-type></direction></measure></part>')
    ck(xml_word_count(x2) == 0, "rit. 不算段落名")
    x3 = ('<part id="P1"><measure><direction><direction-type><words>G 徵调式'
          '（宫音 C）</words></direction-type></direction></measure></part>')
    ck(xml_word_count(x3) == 0, "五声调式标注不算段落名")
    ck(xml_word_count(x1) == 1, "段落名计入 xml_word_count")

    # ---- A / B / C / D ----
    ck(name_errors("t", {"Intro": 1}, {"Intro": 1}, {"Intro": 1}) == [],
       "三端名字相同不许报")
    ck(name_errors("t", {"Intro": 1}, {"Intro": 1}, {}) != [],
       "HTML 少一个必须报")
    ck(row_errors("t", Counter({("Vocal", "Intro"): 1}),
                  Counter({("Pad", "Intro"): 1}),
                  Counter({("Pad", "Intro"): 1})) != [],
       "段落名落在伴奏行（旧版形状）必须报")
    ck(row_errors("t", Counter({("Vocal", "Intro"): 1}),
                  Counter({("Vocal", "Intro"): 1}),
                  Counter({("Vocal", "Intro"): 1})) == [],
       "三端同行为旋律行不许报")
    ck(pos_errors("t", Counter({("Intro", 0): 1}), Counter({("Intro", 0): 1}),
                  Counter({("Intro", 0): 1})) == [], "小节位置相同不许报")
    ck(pos_errors("t", Counter({("Intro", 0): 1}), Counter({("Intro", 1): 1}),
                  Counter({("Intro", 0): 1})) != [], "XML 位置错一小节必须报")
    ck(declare_errors("t", 2, 2, 2) == [], "声明 2 == 实印 2 不许报")
    ck(declare_errors("t", 2, 1, 2) != [], "两端页眉不一致必须报")
    ck(declare_errors("t", 1, 1, 2) != [], "声明少于实印必须报")
    ck(declare_errors("t", None, None, 1) != [], "有段落名却没声明必须报")
    ck(declare_errors("t", 2, 2, 1) != [],
       "尾后段落被页眉声明成 2、实印 1 必须报")
    ck(declare_errors("t", None, None, 0) == [], "双空不算缺陷（#30）")

    # ---- H：覆盖不足要报未核 ----
    full = {"pieces": MIN_PIECES, "section_pieces": MIN_SECTION_PIECES,
            "marks": MIN_MARKS, "rows": MIN_ROWS, "neg_cases": MIN_NEG,
            "path_cases": MIN_PATH_CASES, "sample_marks": MIN_SAMPLE_MARKS,
            "tail_cases": MIN_TAIL_CASES}
    ck(coverage_errors(full) == [], "齐备时不许报未核")
    for key in full:
        broke = dict(full)
        broke[key] = 0
        ck(coverage_errors(broke) != [], "%s=0 必须报未核" % key)

    print("check_section_marks self-test: %d 项，%d 失败" % (n, len(failed)))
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
