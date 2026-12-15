#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""逐行标记（变拍号 / 转调）三端对账：文本谱的 `[3/4]` / `[转1=D]`、MusicXML
的 `<time>` / `<key>`、HTML 的 `.meter` / `.keychg` 必须是同一批、落同一小节，
并且**每一条谱行都要有**。

为什么需要这条判据（v1.271.0）：

  * 变拍号与转调都是「全局」标记，但它们的全局性和段落名不是一回事：
      - 段落名说的是「从这里开始是一段新的」，与哪一行无关 → 整份一次（v1.270.0
        已经钉死在旋律行上）；
      - 变拍号说的是「这一行每小节有几拍」，转调说的是「这一行每个数字读作
        什么」——都是**逐行生效**的，只看伴奏那一块也得知道。
  * 旧实现把这两条都写在 `if (chords && ...)` 里（`chords` 只给旋律行），
    HTML 的 `.meter` 又门控在 `showTempo`（第一行谱）上。于是同一份谱里：
    文本谱伴奏行、HTML 伴奏行都没有任何变拍号 / 转调标记，而 MusicXML 每个
    part 都重写了 `<key>` / `<time>`（格式要求，也符合语义）。
  * 可观察的错误输出（`modulation.mid`）：文本谱 `[Piano]` 行第 9 小节起是
    `1,+3,+5, - - -  |`，与第 1 小节逐字相同，但一个是 C 大三和弦、一个是
    F 大三和弦（转 1=F 后 1=F 3=A 5=C），行内没有任何 `[转1=F]`；同一份文件
    的 HTML `Piano` 块却标了两次「转 1=F」。按伴奏行弹琴的人会把 F 和弦弹成
    C 和弦。语料里的 `meter.mid` / `xml_structure.mid` 同型（伴奏行 0 个标记）。
  * 这条判据对「多谱行 + 中段变速/转调」有牙，语料里这种形状只有几份，所以
    另有一份内存样本 `tests/fixtures/make_fixture.build_row_marks()`：两条
    发声轨、中段同时变拍号与转调、同小节还有一个段落名（#28 零样本不是通过）。

判据（逐素材）：

  A 逐行同批（文本 ↔ HTML）：同一条谱行、同一个小节上的标记集合与取值必须
    相等。旧版红的正是这一条（文本缺、HTML 有，或 HTML 的 `.meter` 缺）。
  B 每行都有（三端各自）：某个 (小节, 类别) 只要在任一谱行上出现，那么**所有
    印到了这一小节**的谱行都必须有它。这条是本判据的核心，防「只标第一行」。
  C 位置一致：小节序在文本按 `|` 累计、HTML 按 `class='measure'` 数、XML 按
    `<measure>` 数——三端同一 (行, 小节, 类别) 必须指同一处（由 A/B 共同保证，
    C 单独报出「位置对不上」的细节）。
  D MusicXML 逐 part：每个 part 都要重写 `<key>` / `<time>`；`<beats>` /
    `<beat-type>` 的字面值与文本谱拍号相同；各 part 的 `<fifths>` 序列相同。
  E 关得掉才对：`--no-dynamics` 关的是力度 / 断音 / 滑音 / 段落，**不该**把
    变拍号 / 转调关掉——两种运行下的逐行标记必须一模一样。
  F 内存样本的形状：两条谱行、旋律不是第一行、两种标记两行都有、段落名仍只有
    一个且只在旋律行（成对落点，防这次修改把段落名也改成逐行复制）。
  G 选项路：`--transpose +2` / `--pickup 1` / `--track 2` 三路仍逐行同批。
  H 覆盖：核过份数、带转调 / 带变拍号素材数、标记数、逐行核过的行数、样本与
    路径例数都要够（#32 数不出项数就是空转）。
  I 曲尾之后：末小节之后的变拍 / 转调没有谱行承载，页眉与三端正文都不许出现
    （v1.283.0）。
  J 同小节往返：C→G→C 两次转调吸附到小节线后终值落回曲首调，三端实印 0 处，
    CLI 诊断也不许按原始 0x59 事件报「转调 2 处」（v1.284.0）。

行数对不齐时（文本按声部拆行、MusicXML 把多声部收进同一个 `<part>`）A/C 退回
「未核」并在通过行单列，不写成通过（#35 三种「没有」分开）。判定用的段落名
一律先从 MIDI 里独立读出（0x06），文本谱里同形的 `[名字]` 不会被当成拍号或
转调（#27 独立词表）。

用法：
    python tests/check_row_marks.py [--exe PATH] [--fixture NAME]
    python tests/check_row_marks.py --self-test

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
RE_TEXT_METER = re.compile(r"^(\d+)/(\d+)$")
RE_TEXT_KEY = re.compile(r"^转1=([A-G][#b]?)$")

RE_HTML_TRACK = re.compile(r"<div class='track'>(.*?)(?=<div class='track'>|</body>)", re.S)
RE_HTML_H3 = re.compile(r"<h3>([^<]*)")
RE_HTML_MEASURE = re.compile(r"<span class='measure'>")
RE_HTML_METER = re.compile(r"class='meter'>([^<]*)")
RE_HTML_KEY = re.compile(r"class='keychg'>转\s*1=([A-G][#b]?)")

RE_XML_SCORE_PART = re.compile(
    r"<score-part id=\"([^\"]+)\">\s*<part-name>([^<]*)</part-name>")
RE_XML_PART = re.compile(r"<part id=\"([^\"]+)\">(.*?)</part>", re.S)
RE_XML_MEASURE = re.compile(r"<measure\b.*?</measure>", re.S)
RE_XML_FIFTHS = re.compile(r"<fifths>(-?\d+)</fifths>")
RE_XML_BEATS = re.compile(r"<beats>(\d+)</beats>")
RE_XML_BEATTYPE = re.compile(r"<beat-type>(\d+)</beat-type>")

# 下限（按实测留余量）。全量实测见通过行。
MIN_PIECES = 128          # 与其它守卫一致：130 份 + edge/ 里能出谱的
MIN_MARK_PIECES = 8       # 其中真的带变拍号 / 转调的（判据有样本可咬）
MIN_MOD_PIECES = 2        # 带中途转调的（modulation.mid / transpose_key.mid）
MIN_METER_PIECES = 6      # 带中途变拍号的
MIN_MARKS = 20            # 三端合计的标记条数
MIN_ROWS = 6              # 逐行核过的谱行数（A/C 真正比对过的行）
MIN_SAMPLE_MARKS = 2      # 内存样本上每种标记的最少条数
MIN_PATH_CASES = 3
MIN_NEG = 1
MIN_TAIL_CASES = 1    # 曲尾之后的变拍/转调样本（v1.283.0）
MIN_ROUNDTRIP_CASES = 1  # 同小节 C→G→C 往返转调样本（v1.284.0）

PATHS = (("--transpose", "+2"), ("--pickup", "1"), ("--track", "2"))

SMF_MARKER = 0x06


def canon(name):
    return re.sub(r"\s+", " ", name.replace("[", "［").replace("]", "］")).strip()


def varlen(b, i):
    v = 0
    while i < len(b):
        c = b[i]
        i += 1
        v = (v << 7) | (c & 0x7F)
        if not c & 0x80:
            break
    return v, i


def midi_markers(path):
    """独立解析 SMF，返回 0x06 标记文本列表（用来把段落名从 `[...]` 里摘出去）。"""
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
                    if kind == SMF_MARKER:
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
                    return out
            i = end
            if i % 2:
                i += 1
    except (IndexError, ValueError):
        return out
    return out


# ---------------------------------------------------------------- 文本谱 ----


def text_marks(s, section_names=()):
    """文本谱 -> [{name, bars, marks:[(小节序, 类别, 值)]}]。

    小节序按 `|` 累计（打印折行与音乐小节不是一回事，数竖线不数行）。
    段落名先由调用方从 MIDI 里独立读出，同形的 `[名字]` 直接跳过——否则一个
    叫「3/4」的段落名会被当成变拍号（#27）。
    """
    rows = []
    cur = None
    base = 0
    for line in s.splitlines():
        m = RE_TRACK_HEAD.match(line)
        if m:
            if cur is not None:
                rows.append(cur)
            cur = {"name": canon(m.group(1).split(" · ")[0]), "bars": 0, "marks": []}
            base = 0
            continue
        if cur is None or "|" not in line:
            continue
        for t in RE_TOKEN.finditer(line):
            tok = t.group(1).strip()
            if canon(tok) in section_names:
                continue
            bar = base + line[:t.start()].count("|")
            mm = RE_TEXT_METER.match(tok)
            if mm:
                cur["marks"].append((bar, "meter", "%s/%s" % (mm.group(1), mm.group(2))))
                continue
            mk = RE_TEXT_KEY.match(tok)
            if mk:
                cur["marks"].append((bar, "key", "1=" + mk.group(1)))
        base += line.count("|")
        cur["bars"] = base
    if cur is not None:
        rows.append(cur)
    return rows


# ------------------------------------------------------------------- HTML ---


def html_tracks(s):
    i = s.find("<body")
    return RE_HTML_TRACK.findall(s[i:] if i >= 0 else s)


def html_marks(s):
    """HTML -> [{name, bars, marks:[(小节序, 类别, 值)]}]。

    小节序 = 该记号之前的 `class='measure'` 个数 - 1（记号落在自己的小节里）。
    """
    rows = []
    for block in html_tracks(s):
        h = RE_HTML_H3.search(block)
        row = {"name": canon(htmllib.unescape(h.group(1))) if h else "?", "bars": 0,
               "marks": []}
        for t in RE_HTML_METER.finditer(block):
            bar = len(RE_HTML_MEASURE.findall(block[:t.start()])) - 1
            row["marks"].append((bar, "meter", htmllib.unescape(t.group(1)).strip()))
        for t in RE_HTML_KEY.finditer(block):
            bar = len(RE_HTML_MEASURE.findall(block[:t.start()])) - 1
            row["marks"].append((bar, "key", "1=" + t.group(1)))
        row["bars"] = len(RE_HTML_MEASURE.findall(block))
        rows.append(row)
    return rows


# --------------------------------------------------------------- MusicXML ---


def xml_marks(s, with_values=False):
    """MusicXML -> [{name, bars, marks:[(小节序, 类别, 值)]}]。

    值一律取**变化后**的值：第一个 `<key>` / `<time>` 是曲首声明，不算变化；
    之后每次字面值不同即一次变化（`4/4 → 4/4` 的重复声明不算）。
    with_values=True 时 key 的值给 `<fifths>` 的整数，否则只做「有没有」判定
    （调名文字由文本 ↔ HTML 那一侧负责，免得在这里重写一份等音归一表）。
    """
    rows = []
    names_by_id = {pid: canon(htmllib.unescape(nm))
                   for pid, nm in RE_XML_SCORE_PART.findall(s)}
    for pm in RE_XML_PART.finditer(s):
        block = pm.group(2)
        meas = RE_XML_MEASURE.findall(block)
        row = {"name": names_by_id.get(pm.group(1), "?"), "bars": len(meas),
               "marks": [], "fifths": []}
        last_key = None
        last_time = None
        for bi, m in enumerate(meas):
            f = RE_XML_FIFTHS.search(m)
            if f:
                v = int(f.group(1))
                row["fifths"].append(v)
                if last_key is not None and v != last_key:
                    row["marks"].append((bi, "key", v if with_values else "1=?"))
                last_key = v
            b = RE_XML_BEATS.search(m)
            bt = RE_XML_BEATTYPE.search(m)
            if b and bt:
                v = "%s/%s" % (b.group(1), bt.group(1))
                if last_time is not None and v != last_time:
                    row["marks"].append((bi, "meter", v))
                last_time = v
        rows.append(row)
    return rows


# ---------------------------------------------------------------- 判据本体 ---


def mark_set(marks):
    return set((b, k) for b, k, _v in marks)


def mark_val(marks):
    return {(b, k): v for b, k, v in marks}


def per_row_errors(label, rows):
    """B 判据：某 (小节, 类别) 在任一谱行上有，则所有印到这一小节的谱行都得有。"""
    errs = []
    if not rows:
        return ["%s: 一条谱行都没解析出来，这份没核到" % label]
    union = set()
    for r in rows:
        union |= mark_set(r["marks"])
    for i, r in enumerate(rows):
        got = mark_set(r["marks"])
        for (bar, kind) in sorted(union):
            if bar >= r["bars"]:
                continue          # 这一行没有印到这一小节（提前收尾），豁免
            if (bar, kind) not in got:
                errs.append("%s: 第 %d 行「%s」第 %d 小节缺 %s 标记（其它谱行都有）"
                            % (label, i + 1, r["name"], bar,
                               "变拍号" if kind == "meter" else "转调"))
    return errs


def per_part_errors(label, parts):
    """D 判据的「每个 part 都重写」：并集来自所有 part，再逐个 part 点名。"""
    errs = []
    union = set()
    for r in parts:
        union |= mark_set(r["marks"])
    for i, r in enumerate(parts):
        got = mark_set(r["marks"])
        for (bar, kind) in sorted(union):
            if bar >= r["bars"]:
                continue
            if (bar, kind) not in got:
                errs.append("%s: 第 %d 个 part「%s」第 %d 小节缺 %s（其它 part 都重写了）"
                            % (label, i + 1, r["name"], bar,
                               "变拍号" if kind == "meter" else "转调"))
    return errs


def cross_errors(label, tr, hr):
    """A/C 判据：文本 ↔ HTML 逐行同批、同位置、同取值。"""
    if len(tr) != len(hr):
        return [], "%s: 文本 %d 行 / HTML %d 行，行数对不齐" % (label, len(tr), len(hr))
    errs = []
    for i, (t, h) in enumerate(zip(tr, hr)):
        if t["bars"] != h["bars"]:
            return [], "%s: 第 %d 行「%s」小节数不等（文本 %d / HTML %d）" % (
                label, i + 1, t["name"], t["bars"], h["bars"])
        if t["name"] != h["name"]:
            errs.append("%s: 第 %d 行名不一致（文本「%s」/ HTML「%s」）"
                        % (label, i + 1, t["name"], h["name"]))
        ts, hs = mark_set(t["marks"]), mark_set(h["marks"])
        for (bar, kind) in sorted(ts - hs):
            errs.append("%s: 第 %d 行「%s」第 %d 小节文本有%s、HTML 没有"
                        % (label, i + 1, t["name"], bar,
                           "变拍号" if kind == "meter" else "转调"))
        for (bar, kind) in sorted(hs - ts):
            errs.append("%s: 第 %d 行「%s」第 %d 小节 HTML 有%s、文本没有"
                        % (label, i + 1, t["name"], bar,
                           "变拍号" if kind == "meter" else "转调"))
        tv, hv = mark_val(t["marks"]), mark_val(h["marks"])
        for key in sorted(ts & hs):
            if tv[key] != hv[key]:
                errs.append("%s: 第 %d 行「%s」第 %d 小节取值不一致（文本 %s / HTML %s）"
                            % (label, i + 1, t["name"], key[0], tv[key], hv[key]))
    return errs, ""


def xml_errors(label, tr, xr):
    """D 判据：每个 part 都重写、拍号字面相同、各 part 的 <fifths> 序列相同。"""
    errs = []
    if not xr:
        return ["%s: MusicXML 里一个 <part> 都没读出来" % label]
    # <fifths> 序列：各 part 必须一致（转调点落在哪一小节，哪个调）
    seqs = [tuple(r["fifths"]) for r in xr]
    if len(set(seqs)) > 1:
        errs.append("%s: 各 part 的 <fifths> 序列不同（%s）" % (label, seqs))
    # 逐 part 的「都有」判据
    errs.extend(per_part_errors(label + "（MusicXML）", xr))
    # 拍号字面值：用文本谱做尺子（XML 自己只说 4/4 这种字面，不需要换算）
    tval = set(v for r in tr for (_b, k, v) in r["marks"] if k == "meter")
    xval = set(v for r in xr for (_b, k, v) in r["marks"] if k == "meter")
    for v in sorted(xval - tval):
        errs.append("%s: MusicXML 的拍号 %s 在文本谱里没有对应标记" % (label, v))
    for v in sorted(tval - xval):
        errs.append("%s: 文本谱的拍号 %s 在 MusicXML 里没有重写" % (label, v))
    return errs


def tail_header_errors(label, ts, hs, xs):
    """I：曲尾之后的变拍 / 转调没有谱行承载，页眉与三端正文都不许出现。"""
    errs = []
    hdr = next((l for l in ts.splitlines() if "1=" in l and "♩=" in l), "")
    if "→" in hdr:
        errs.append("%s：文本页眉把曲尾之后的转调/变拍写成变化链——%s"
                    % (label, hdr.strip()))
    m = re.search(r'<div class="meta">(.*?)</div>', hs, re.S)
    meta = m.group(1) if m else ""
    if "→" in meta:
        errs.append("%s：HTML 页眉把曲尾之后的转调/变拍写成变化链——%s"
                    % (label, meta))
    if "[转1=" in ts or re.search(r"\[\d+/\d+\]", ts):
        errs.append("%s：文本谱正文出现曲尾之后的变拍/转调标记" % label)
    if "class='meter'" in hs or "class='keychg'" in hs:
        errs.append("%s：HTML 正文出现曲尾之后的变拍/转调标记" % label)
    fifth = re.findall(r"<fifths>(-?\d+)</fifths>", xs)
    beats = re.findall(r"<beats>(\d+)</beats>", xs)
    if any(v != "0" for v in fifth):
        errs.append("%s：MusicXML 出现曲尾之后的转调 <fifths> %r" % (label, fifth))
    if any(v != "4" for v in beats):
        errs.append("%s：MusicXML 出现曲尾之后的变拍 <beats> %r" % (label, beats))
    return errs


def roundtrip_errors(label, stdout, ts, hs, xs):
    """J：同小节 C→G→C 吸附后实印 0 处转调，诊断不许按原始事件报数。"""
    errs = []
    if re.search(r"转调 \d+ 处", stdout) or re.search(r"拍号变化 \d+ 处", stdout):
        errs.append("%s：谱面没有实印转调/变拍，诊断却报了计数——%s"
                    % (label, stdout.strip().replace("\n", " / ")[:120]))
    hdr = next((l for l in ts.splitlines() if "1=" in l and "♩=" in l), "")
    if "→" in hdr:
        errs.append("%s：同小节往返转调吸附后摘要仍写出变化链——%s"
                    % (label, hdr.strip()))
    m = re.search(r'<div class="meta">(.*?)</div>', hs, re.S)
    meta = m.group(1) if m else ""
    if "→" in meta:
        errs.append("%s：HTML 页眉仍写出变化链——%s" % (label, meta))
    if "[转1=" in ts:
        errs.append("%s：文本谱正文出现转调标记" % label)
    if "class='keychg'" in hs:
        errs.append("%s：HTML 正文出现转调标记" % label)
    fifth = re.findall(r"<fifths>(-?\d+)</fifths>", xs)
    if any(v != "0" for v in fifth):
        errs.append("%s：MusicXML 出现转调 <fifths> %r" % (label, fifth))
    return errs


def coverage_errors(st):
    errs = []
    checks = (
        ("核过份数", st.get("audited", 0), MIN_PIECES),
        ("带标记素材", st.get("pieces", 0), MIN_MARK_PIECES),
        ("带转调素材", st.get("mod_pieces", 0), MIN_MOD_PIECES),
        ("带变拍号素材", st.get("meter_pieces", 0), MIN_METER_PIECES),
        ("标记条数", st.get("marks", 0), MIN_MARKS),
        ("逐行核过的行数", st.get("rows_checked", 0), MIN_ROWS),
        ("内存样本标记", st.get("sample_marks", 0), MIN_SAMPLE_MARKS),
        ("选项路例数", st.get("path_cases", 0), MIN_PATH_CASES),
        ("负向例数", st.get("neg_cases", 0), MIN_NEG),
        ("尾后例数", st.get("tail_cases", 0), MIN_TAIL_CASES),
        ("往返转调样本", st.get("roundtrip_cases", 0), MIN_ROUNDTRIP_CASES),
    )
    for name, got, want in checks:
        if got < want:
            errs.append("覆盖不足：%s %d < %d（判据在空转）" % (name, got, want))
    return errs


# ------------------------------------------------------------------ 主流程 --


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


def run(exe, mid, td, extra=()):
    stem = os.path.join(td, "o")
    for ext in (".txt", ".html", ".xml"):
        if os.path.exists(stem + ext):
            os.remove(stem + ext)
    cmd = [exe, mid, "--output", stem + ".txt", "--html", stem + ".html",
           "--musicxml", stem + ".xml"] + list(extra)
    cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        check=False, text=True, encoding="utf-8", errors="replace")
    out = {"stdout": cp.stdout or ""}
    for ext in (".txt", ".html", ".xml"):
        p = stem + ext
        out[ext] = open(p, encoding="utf-8", errors="replace").read() \
            if os.path.exists(p) else ""
    return out


def ends_of(o, section_names):
    return (text_marks(o[".txt"], section_names),
            html_marks(o[".html"]),
            xml_marks(o[".xml"]))


def audit(exe, only=None):
    files = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    if os.path.isdir(EDGE):
        files += sorted(glob.glob(os.path.join(EDGE, "*.mid")))
    if only:
        files = [f for f in files if only in os.path.basename(f)]
    st = Counter()
    errs = []
    unaligned = []
    with tempfile.TemporaryDirectory() as td:
        for mid in files:
            name = os.path.basename(mid)
            o = run(exe, mid, td)
            if not o[".txt"]:
                continue
            st["audited"] += 1
            names = set(canon(n) for n in midi_markers(mid))
            tr, hr, xr = ends_of(o, names)
            union = set()
            for r in tr:
                union |= mark_set(r["marks"])
            if not union:
                continue
            st["pieces"] += 1
            if any(k == "key" for (_b, k) in union):
                st["mod_pieces"] += 1
            if any(k == "meter" for (_b, k) in union):
                st["meter_pieces"] += 1
            st["marks"] += sum(len(r["marks"]) for r in tr)

            errs.extend(per_row_errors(name, tr))
            errs.extend(per_row_errors(name + "（HTML）", hr))
            errs.extend(xml_errors(name, tr, xr))
            sub, why = cross_errors(name, tr, hr)
            if why:
                unaligned.append(why)
            else:
                errs.extend(sub)
                st["rows_checked"] += len(tr)

            # E 判据：关表情不该把这些标记关掉
            off = run(exe, mid, td, ("--no-dynamics",))
            tr2, hr2, _xr2 = ends_of(off, names)
            if [mark_set(r["marks"]) for r in tr2] != [mark_set(r["marks"]) for r in tr]:
                errs.append("%s: --no-dynamics 改动了文本谱的变拍号 / 转调标记" % name)
            if [mark_set(r["marks"]) for r in hr2] != [mark_set(r["marks"]) for r in hr]:
                errs.append("%s: --no-dynamics 改动了 HTML 的变拍号 / 转调标记" % name)
            st["neg_cases"] += 1

            # G 判据：三条选项路仍逐行同批
            for path in PATHS:
                po = run(exe, mid, td, path)
                ptr, phr, pxr = ends_of(po, names)
                if not any(mark_set(r["marks"]) for r in ptr):
                    continue
                sub, why = cross_errors("%s %s" % (name, " ".join(path)), ptr, phr)
                if why:
                    continue
                if sub:
                    errs.extend(sub)
                    continue
                xerrs = per_part_errors("%s %s（MusicXML）" % (name, " ".join(path)), pxr)
                if xerrs:
                    errs.extend(xerrs)
                    continue
                st["path_cases"] += 1

        # F 判据：内存样本的形状
        sys.path.insert(0, os.path.join(ROOT, "tests", "fixtures"))
        try:
            import make_fixture
        finally:
            sys.path.pop(0)
        sample = os.path.join(td, "row_marks.mid")
        open(sample, "wb").write(make_fixture.build_row_marks())
        so = run(exe, sample, td)
        names = set(canon(n) for n in midi_markers(sample))
        str_, shr, sxr = ends_of(so, names)
        if len(str_) < 2:
            errs.append("样本：只解析出 %d 条谱行，判据在语料上会自转空转" % len(str_))
        else:
            st["sample_marks"] = len(str_[0]["marks"]) + len(str_[1]["marks"])
            for r in str_:
                got = mark_set(r["marks"])
                for bar, kind in ((4, "meter"), (4, "key")):
                    if (bar, kind) not in got:
                        errs.append("样本：第「%s」行第 %d 小节缺 %s 标记"
                                    % (r["name"], bar,
                                       "变拍号" if kind == "meter" else "转调"))
            # 成对落点：段落名只有一个，且在旋律行
            if so[".txt"].count("[Chorus]") != 1:
                errs.append("样本：段落名印了 %d 次（应只有 1 次，不许跟着逐行复制）"
                            % so[".txt"].count("[Chorus]"))
            txt = so[".txt"]
            i_pad = txt.find("[Pad]")
            i_voc = txt.find("[Vocal]")
            if i_pad < 0 or i_voc < 0:
                errs.append("样本：文本谱里找不到 [Pad] / [Vocal] 小标题")
            else:
                if i_voc < i_pad:
                    errs.append("样本：旋律行不是第二条（样本形状变了，判据失去牙口）")
                if "[Chorus]" in txt[i_pad:i_voc]:
                    errs.append("样本：段落名落到伴奏行（v1.270.0 修的就是这个）")
                if "[Chorus]" not in txt[i_voc:]:
                    errs.append("样本：段落名没有落在旋律行")
            if so[".html"].count("class='section'") != 1:
                errs.append("样本：HTML 段落名 %d 个（应只有 1 个）"
                            % so[".html"].count("class='section'"))
            for (bar, kind) in ((4, "meter"), (4, "key")):
                if not any((bar, kind) in mark_set(r["marks"]) for r in shr):
                    errs.append("样本：HTML 缺第 %d 小节的 %s" % (bar, kind))
                if not any((bar, kind) in mark_set(r["marks"]) for r in sxr):
                    errs.append("样本：MusicXML 缺第 %d 小节的 %s" % (bar, kind))

        # I 判据：曲尾之后的变拍 / 转调（v1.283.0）
        tail = os.path.join(td, "tail_marks.mid")
        open(tail, "wb").write(make_fixture.build_tail_marks())
        to = run(exe, tail, td)
        if not to[".txt"]:
            errs.append("tail_marks.mid：样本没有出谱")
        else:
            st["tail_cases"] = 1
            errs.extend(tail_header_errors("tail_marks.mid", to[".txt"],
                                           to[".html"], to[".xml"]))

        # J 判据：同小节 C→G→C 往返（v1.284.0）
        rt = os.path.join(td, "samebar_key_roundtrip.mid")
        open(rt, "wb").write(make_fixture.build_samebar_key_roundtrip())
        ro = run(exe, rt, td)
        if not ro[".txt"]:
            errs.append("samebar_key_roundtrip.mid：样本没有出谱")
        else:
            st["roundtrip_cases"] = 1
            errs.extend(roundtrip_errors("samebar_key_roundtrip.mid",
                                         ro.get("stdout", ""),
                                         ro[".txt"], ro[".html"], ro[".xml"]))

    errs.extend(coverage_errors(st))
    return errs, unaligned, st


# ------------------------------------------------------------------- 自测 ----

SAMPLE_TXT = """\
1=C 大调 → 1=D(第3小节)    4/4 → 3/4(第3小节)    ♩=120

[Pad] (8 音符)
1,+3,+5, - - -  |
1,+3,+5, - - -  |
[3/4] [转1=D] #6,,+2,+4, - -  |
[Vocal] (8 音符) · 和弦: 1 个
[C] 1 2 3 4  |
[C] 1 2 3 4  |
[3/4] [转1=D] [Chorus] 1 2 3  |
"""

SAMPLE_HTML = """\
<body>
<div class='track'><h3>Pad</h3>
<span class='measure'><span class='marks'></span><span class='notes'></span></span>
<span class='measure'><span class='marks'></span><span class='notes'></span></span>
<span class='measure'><span class='marks'><span class='meter'>3/4</span>\
<span class='keychg'>转 1=D</span></span><span class='notes'></span></span>
</div>
<div class='track'><h3>Vocal</h3>
<span class='measure'><span class='marks'></span><span class='notes'></span></span>
<span class='measure'><span class='marks'></span><span class='notes'></span></span>
<span class='measure'><span class='marks'><span class='meter'>3/4</span>\
<span class='keychg'>转 1=D</span></span><span class='notes'></span></span>
</div>
</body>
"""

SAMPLE_XML = """\
<score-part id="P1"><part-name>Pad</part-name></score-part>
<score-part id="P2"><part-name>Vocal</part-name></score-part>
<part id="P1">
<measure number="1"><attributes><key><fifths>0</fifths></key>\
<time><beats>4</beats><beat-type>4</beat-type></time></attributes></measure>
<measure number="2"></measure>
<measure number="3"><attributes><key><fifths>2</fifths></key>\
<time><beats>3</beats><beat-type>4</beat-type></time></attributes></measure>
</part>
<part id="P2">
<measure number="1"><attributes><key><fifths>0</fifths></key>\
<time><beats>4</beats><beat-type>4</beat-type></time></attributes></measure>
<measure number="2"></measure>
<measure number="3"><attributes><key><fifths>2</fifths></key>\
<time><beats>3</beats><beat-type>4</beat-type></time></attributes></measure>
</part>
"""


def self_test():
    total = 0
    bad = 0

    def ck(cond, msg):
        nonlocal total, bad
        total += 1
        if not cond:
            bad += 1
            print("  [FAIL] %s" % msg)

    names = {"Chorus"}
    tr = text_marks(SAMPLE_TXT, names)
    ck(len(tr) == 2 and tr[0]["name"] == "Pad" and tr[1]["name"] == "Vocal",
       "文本谱按小标题切出两条谱行")
    ck(tr[0]["bars"] == 3 and tr[1]["bars"] == 3, "小节数按 | 累计（含变拍号那一小节）")
    ck(mark_set(tr[0]["marks"]) == {(2, "meter"), (2, "key")},
       "伴奏行的变拍号与转调都读到了（小节序 0-based）")
    ck(mark_val(tr[0]["marks"])[(2, "meter")] == "3/4", "拍号取值读成 3/4")
    ck(mark_val(tr[0]["marks"])[(2, "key")] == "1=D", "转调取值读成 1=D")
    ck(len(tr[1]["marks"]) == 2, "段落名 [Chorus] 没被当成拍号或转调")

    collide = "[A] (2 音符)\n[3/4] 1 2 | [C] 3 4 |\n"
    ck(len(text_marks(collide, {"3/4"})[0]["marks"]) == 0,
       "段落名恰好叫 3/4 时，按 0x06 独立读出的名字表能把它摘出去")
    ck(len(text_marks(collide)[0]["marks"]) == 1,
       "不传名字表时同形段落名会被当成变拍号（所以必须先独立读 0x06）")

    # 行首没有 | 的续行、以及一行里的多个小节
    one = text_marks("[A] (2 音符)\n[C] 1 2 | 3 4 | [3/4] 5 6 |\n")
    ck(mark_set(one[0]["marks"]) == {(2, "meter")}, "一行多小节时小节序按竖线累计")
    ck(one[0]["bars"] == 3, "一行多小节也把 bars 数对")

    hr = html_marks(SAMPLE_HTML)
    ck(len(hr) == 2 and hr[1]["name"] == "Vocal", "HTML 按 track 块切行")
    ck(mark_set(hr[0]["marks"]) == {(2, "meter"), (2, "key")},
       "HTML 小节序 = 记号前的小节 span 数 - 1")
    ck(mark_val(hr[0]["marks"])[(2, "key")] == "1=D", "HTML 的「转 1=D」读成 1=D")
    ck(hr[0]["bars"] == 3, "HTML 的 bars 是小节 span 总数")

    xr = xml_marks(SAMPLE_XML)
    ck(len(xr) == 2 and xr[0]["name"] == "Pad" and xr[1]["name"] == "Vocal",
       "XML 用 <score-part> 的 <part-name> 认行名")
    ck(mark_set(xr[0]["marks"]) == {(2, "meter"), (2, "key")},
       "XML 第一个 <key>/<time> 是曲首声明，不算变化")
    ck(mark_val(xr[0]["marks"])[(2, "meter")] == "3/4", "XML 拍号字面读成 3/4")
    ck(xr[0]["fifths"] == [0, 2] and xr[1]["fifths"] == [0, 2],
       "各 part 的 <fifths> 序列都读到了")

    # A 判据：两端同批时无错
    ok, why = cross_errors("t", tr, hr)
    ck(not ok and not why, "文本与 HTML 同批时 A 判据无错")

    # A 判据：文本缺一条（旧版缺陷形状）
    short = [dict(r) for r in tr]
    short[0] = {"name": short[0]["name"], "bars": short[0]["bars"], "marks": []}
    err, why = cross_errors("t", short, hr)
    ck(any("文本有" not in e and "HTML 有" in e and "转调" in e for e in err),
       "HTML 有转调、文本没有时报错并指名转调")
    ck(not why, "行数相等时不退化成未核")

    # A 判据：行数对不齐 -> 未核，不是通过
    err, why = cross_errors("t", tr, hr[:1])
    ck(not err and why and "行数对不齐" in why, "行数不等时返回未核原因")

    # A 判据：取值不一致
    bad_val = [dict(r) for r in hr]
    bad_val[0] = {"name": hr[0]["name"], "bars": hr[0]["bars"],
                  "marks": [(2, "meter", "6/8"), (2, "key", "1=D")]}
    err, _w = cross_errors("t", tr, bad_val)
    ck(any("取值不一致" in e for e in err), "拍号取值不一致时报错")

    # B 判据：伴奏行缺（旧版缺陷形状）
    errs = per_row_errors("t", short)
    ck(any("第 1 行「Pad」第 2 小节缺" in e for e in errs),
       "B 判据指名副伴奏行与第几小节")
    ck(len(errs) == 2, "缺变拍号 + 缺转调各报一条")

    # B 判据：短行（提前收尾）豁免
    shortrow = [dict(tr[0]), {"name": "Tail", "bars": 1, "marks": []}]
    ck(not per_row_errors("t", shortrow), "没印到该小节的短行豁免，不硬报")

    # B 判据：一条谱行都没解析出来 -> 未核
    ck(any("没核到" in e for e in per_row_errors("t", [])),
       "零谱行时明说没核到（#28）")

    # D 判据：XML 拍号字面与文本不符
    badx = xml_marks(SAMPLE_XML.replace("<beats>3</beats><beat-type>4</beat-type>",
                                        "<beats>6</beats><beat-type>8</beat-type>"))
    errs = xml_errors("t", tr, badx)
    ck(any("6/8" in e and "没有对应" in e for e in errs),
       "XML 拍号与文本不符时报错")
    ck(any("3/4" in e and "没有重写" in e for e in errs),
       "文本有 3/4 而 XML 没重写时报错")

    # D 判据：某个 part 少了变化（只保留第一个 <key>）
    lost = SAMPLE_XML.split("<part id=\"P2\">")[0] + "<part id=\"P2\">" + \
        "<measure number=\"1\"><attributes><key><fifths>0</fifths></key>\
<time><beats>4</beats><beat-type>4</beat-type></time></attributes></measure>\
<measure number=\"2\"></measure><measure number=\"3\"></measure></part>"
    errs = xml_errors("t", tr, xml_marks(lost))
    ck(any("第 2 个 part「Vocal」" in e and "缺" in e for e in errs),
       "某个 part 没重写变拍号/转调时报错，并点名第几个 part")

    # D 判据：各 part 的 <fifths> 序列不同
    diff = SAMPLE_XML.replace("<key><fifths>2</fifths></key>\
<time><beats>3</beats><beat-type>4</beat-type></time>",
                              "<key><fifths>-1</fifths></key>\
<time><beats>3</beats><beat-type>4</beat-type></time>", 1)
    errs = xml_errors("t", tr, xml_marks(diff))
    ck(any("<fifths> 序列不同" in e for e in errs), "各 part 的 <fifths> 序列必须相同")

    # 覆盖判据
    good_t = "1=C 大调    4/4    ♩=120    声部：Melody\n"
    good_h = "<div class=\"meta\">1=C 大调 ｜ 4/4 ｜ ♩=120</div>\n"
    good_x = "<fifths>0</fifths><beats>4</beats>\n"
    ck(tail_header_errors("t", good_t, good_h, good_x) == [],
       "曲尾之后没有标记时不许报")
    ck(tail_header_errors("t",
                          "1=C 大调 → 1=G(第2小节)    4/4    ♩=120\n",
                          good_h, good_x) != [],
       "页眉写曲尾之后的转调必须报")
    ck(roundtrip_errors("t", "", good_t, good_h, good_x) == [],
       "同小节往返后页眉/正文无转调、诊断无计数时不许报")
    ck(roundtrip_errors("t", "转调 2 处，唱名已按各段调号分别换算\n",
                        good_t, good_h, good_x) != [],
       "同小节往返没有实印转调却报「转调 2 处」必须报")
    full = Counter(audited=MIN_PIECES, pieces=MIN_MARK_PIECES,
                   mod_pieces=MIN_MOD_PIECES,
                   meter_pieces=MIN_METER_PIECES, marks=MIN_MARKS,
                   rows_checked=MIN_ROWS, sample_marks=MIN_SAMPLE_MARKS,
                   path_cases=MIN_PATH_CASES, neg_cases=MIN_NEG,
                   tail_cases=MIN_TAIL_CASES,
                   roundtrip_cases=MIN_ROUNDTRIP_CASES)
    ck(not coverage_errors(full), "覆盖达标时无错")
    empty = Counter(audited=MIN_PIECES - 1)
    ck(any("核过份数" in e for e in coverage_errors(empty)),
       "核过份数不足要报（零样本不是通过）")
    ck(any("带转调素材" in e for e in coverage_errors(Counter(audited=MIN_PIECES))),
       "带转调素材为零要报，否则判据空转")
    ck(any("带标记素材" in e for e in coverage_errors(Counter(audited=MIN_PIECES))),
       "带标记素材不足要报（语料里没有这种形状就是盲区）")
    ck(any("逐行核过的行数" in e for e in coverage_errors(empty)),
       "逐行核过的行数为零要报")
    ck(any("往返转调样本" in e
           for e in coverage_errors(Counter(audited=MIN_PIECES))),
       "同小节往返样本为零要报，否则判据空转")

    print("check_row_marks self-test: %d 项，%d 失败" % (total, bad))
    return bad


def main():
    if "--self-test" in sys.argv:
        return 1 if self_test() else 0
    exe = default_exe()
    only = None
    if "--exe" in sys.argv:
        exe = sys.argv[sys.argv.index("--exe") + 1]
    if "--fixture" in sys.argv:
        only = sys.argv[sys.argv.index("--fixture") + 1]
    if not os.path.exists(exe):
        print("[FAIL] 找不到可执行文件：%s" % exe)
        return 2
    errs, unaligned, st = audit(exe, only)
    for e in errs:
        print("[FAIL] %s" % e)
    for u in unaligned:
        print("[skip] %s" % u)
    print("逐行标记（变拍号 / 转调）三端对账：核过 %d 份 / 带标记 %d 份（转调 %d / "
          "变拍号 %d）/ 标记 %d 条 / 逐行核过 %d 行 / 负向 %d / 路径 %d / 尾后 %d / "
          "同小节往返 %d"
          % (st.get("audited", 0), st.get("pieces", 0), st.get("mod_pieces", 0),
             st.get("meter_pieces", 0),
             st.get("marks", 0), st.get("rows_checked", 0), st.get("neg_cases", 0),
             st.get("path_cases", 0), st.get("tail_cases", 0),
             st.get("roundtrip_cases", 0)))
    if unaligned:
        print("行数对不齐、退回未核 %d 份（不折进通过）" % len(unaligned))
    if errs:
        print("共 %d 处问题" % len(errs))
        return 1
    print("通过：三端逐行同批、每个谱行都标、MusicXML 每个 part 都重写")
    return 0


if __name__ == "__main__":
    sys.exit(main())
