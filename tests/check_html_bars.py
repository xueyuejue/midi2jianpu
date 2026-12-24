#!/usr/bin/env python3
"""HTML 逐小节列连续性校验。

简谱的每一列都「接在上一列后面」：休止列把游标推到下一列该在的位置，音符列
按自己的时值推进。所以只要某一列被漏掉，它后面所有列的起点就会整体前移——
这一小节读出来的拍数就少了，小节线也跟着提前。

HTML 曾经在两条路径上漏列：
  * v1.61.0 休止符按最近档近似（已修）；
  * v1.144.0 倚音分支直接 `continue`，把小节开启与「倚音前面那段空拍」一起跳过，
    parts.mid 的 2 拍弱起只画 1 拍、overfull.mid 第 3 小节少 1 拍。

本脚本用「MusicXML 的小节起点」当标尺：HTML 每小节从该小节起点开始累计列时值，
每个带 data-t 的音符列都必须落在累计位置上。判据只看「列起点」，不看小节末尾，
所以文本谱 / HTML 都不补的尾部休止（MusicXML 必须补）不会误报。

v1.222.0 起带覆盖硬约束：判据能成立的前提是「真有列被比过」。HTML 端不再输出
`<span class='measure'>` 时每段只拿到 0 个小节，zip 一次都不进，`errors` 为空
——旧版照样印「通过」。现在 `coverage_errors()` 要求核过小节数 > 0、带 data-t
的列 > 0，且「时值样式认不出」的列必须为 0（认不出就整小节静默放过，等于没核）。
延音线条数也改成线性换算（`--n:N` 的二分/全音符 = N+1 拍），longbar.mid 的
`--n:11/7/15` 不再算「认不出」。

用法：
  python tests/check_html_bars.py                # 全量审计
  python tests/check_html_bars.py --self-test    # 纯逻辑自测
  python tests/check_html_bars.py --exe PATH     # 指定可执行文件
  python tests/check_html_bars.py --regress OLD  # 拿旧版跑，本轮应报出修复前的问题
"""
import glob
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

# 与 src/html_writer.cpp 的列样式同源（单位：拍）
BASE = {"thirtysecond": 0.125, "sixteenth": 0.25, "eighth": 0.5,
        "quarter": 1.0, "half": 2.0, "whole": 4.0}
# 延音线条数与拍数是线性的：`--n:N` 的二分/全音符就是 N+1 拍（二分 1 条 = 2 拍、
# 附点二分 2 条 = 3 拍、全音符 3 条 = 4 拍、5 条 = 6 拍、15 条 = 16 拍）。
# v1.222.0 之前这里只硬编码了 4 个点（half 1/2、whole 3/5），longbar.mid 的
# `whole --n:11/7/15`（12/8/16 拍）直接认不出来，`bar_errors()` 便在首列
# `return errs` 把整小节静默放过——本来算得出来的时值被记成了「认不出」。
EXT_BASE = ("half", "whole")
NOTE_OPEN = "<span class='note "
DIV_RE = re.compile(r"<divisions>(\d+)</divisions>")


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


def take_span(s, start):
    """从 start（指向 '<span'）起返回配对的整段 span。"""
    i = start
    depth = 0
    while True:
        nxt_open = s.find("<span", i)
        nxt_close = s.find("</span>", i)
        if nxt_close < 0:
            return s[start:]
        if 0 <= nxt_open < nxt_close:
            depth += 1
            i = nxt_open + 5
        else:
            depth -= 1
            i = nxt_close + 7
            if depth == 0:
                return s[start:i]


def columns(frag):
    """一段小节 HTML -> [(data-t 或 None, 拍数)]，按出现顺序。"""
    out = []
    i = 0
    while True:
        j = frag.find(NOTE_OPEN, i)
        if j < 0:
            break
        col = take_span(frag, j)
        m = re.match(r"<span class='note ([^']*)'([^>]*)>", col)
        cls, attrs = m.group(1), m.group(2)
        mt = re.search(r"data-t='(\d+)'", attrs)
        tick = int(mt.group(1)) if mt else None
        out.append((tick, col_beats(cls, attrs, col)))
        i = j + len(col)
    return out


def col_beats(cls, attrs, frag=""):
    """一列画出来的拍数；认不出时基样式返回 None。"""
    parts = cls.split()
    base = next((p for p in parts if p in BASE), None)
    if base is None:
        return None
    m = re.search(r"--n:(\d+)", attrs)
    n = int(m.group(1)) if m else 0
    if n:
        # 延音线条数 -> 拍数：每多一条线加一拍（见 EXT_BASE 的注释）
        return float(n + 1) if base in EXT_BASE else None
    # 和弦列的附点挂在内部 .tone 上（整列只有最下面那个音画点），
    # 不在列 class 里，得看整段。
    dotted = "dotted" in parts or ("dotted" in frag and "chordcol" in parts)
    return BASE[base] * (1.5 if dotted else 1.0)


def html_tracks(html):
    """[(该段每小节的 [(tick, beats), ...], 是否含三连音), ...]。"""
    out = []
    for block in html.split("<div class='track'")[1:]:
        bars = []
        for m in block.split("<span class='measure'")[1:]:
            bars.append((columns(m), "class='trip'" in m))
        out.append(bars)
    return out


def xml_parts(xml):
    """[(该段每小节的 (起点 tick, division, 是否含小于门限的碎休止)), ...]。"""
    out = []
    for pm in re.findall(r'<part id="[^"]*"[^>]*>(.*?)</part>', xml, re.S):
        divm = DIV_RE.search(pm)
        div = int(divm.group(1)) if divm else 480
        gate = max(1, div // 2)             # 与 restGateTicks 同源
        bars = []
        t = 0
        for mb in re.findall(r'<measure number="[^"]*"[^>]*>(.*?)</measure>', pm, re.S):
            # 小节时长按「声部游标」逐事件推进（v1.323.0，#135 连带修正）：
            # 大谱表（<staves>2）的 MusicXML 是 voice1 写满后用 <backup> 回到
            # 小节头再写 voice2——旧版只把 <note> 的 duration 全加在一起，
            # 两个声部各 4 拍被算成 8 拍，后一小节的「起点」就翻倍（grand_lyric
            # 第 2 小节起点 3840 != 实际的 1920），列连续性误报。这里按
            # <backup>/<forward> 移动游标，小节总长取该小节游标达到的最大值。
            pos = 0
            tot = 0
            tiny = False
            for mv in re.finditer(
                    r"<note\b.*?</note>|<backup>.*?</backup>|<forward>.*?</forward>",
                    mb, re.S):
                tok = mv.group(0)
                if tok.startswith("<backup>"):
                    du = re.search(r"<duration>(\d+)</duration>", tok)
                    if du:
                        pos -= int(du.group(1))
                elif tok.startswith("<forward>"):
                    du = re.search(r"<duration>(\d+)</duration>", tok)
                    if du:
                        pos += int(du.group(1))
                    if pos > tot:
                        tot = pos
                else:
                    if "<chord/>" in tok or "<grace" in tok:
                        continue
                    du = re.search(r"<duration>(\d+)</duration>", tok)
                    d = int(du.group(1)) if du else 0
                    if "<rest" in tok and 0 < d < gate:
                        tiny = True
                    pos += d
                    if pos > tot:
                        tot = pos
            bars.append((t, div, tiny))
            t += tot
        out.append(bars)
    return out


def bar_errors(cols, bar_start, div, gate, stats=None):
    """一小节内列起点与累计位置的偏差；返回问题描述列表。

    stats 若给出则累计实测量：`checked`（认得出的列）/ `anchored`（带 data-t
    真比过的列）/ `unclassified`（时值样式认不出、整小节放过的列）。改判据
    输出时必须先能回答「这次核到了多少」——见 coverage_errors()。
    """
    errs = []
    t = bar_start
    for tick, beats in cols:
        if beats is None:
            if stats is not None:
                stats["unclassified"] = stats.get("unclassified", 0) + 1
            return errs                     # 认不出这一列，整小节放过
        if stats is not None:
            stats["checked"] = stats.get("checked", 0) + 1
            if tick is not None:
                stats["anchored"] = stats.get("anchored", 0) + 1
        if tick is not None and abs(tick - t) >= gate:
            errs.append("列起点 %d != 累计 %d" % (tick, t))
            return errs
        t += int(round(beats * div))
    return errs


def coverage_errors(stats):
    """本次到底核到了多少小节；0 个就是「没核」，不是「通过」（#24 / #30）。

    v1.222.0 之前 `audit()` 只把 `skipped` / `tripped` 印出来：HTML 端不再
    输出 `<span class='measure'>` 时每段都拿到 0 个小节，zip 一次都不进，
    `errors` 为空 → 「通过（0 项问题）」。`.probe/v1222/probe_guard_zero.py`
    把小节标记改名后实测旧版就是这个结果。
    """
    out = []
    if stats.get("fixtures", 0) <= 0:
        out.append("没有素材：HTML 列连续性守卫本次未核")
    if stats.get("measured", 0) <= 0:
        out.append("没有一个小节进入列比较：小节标记或列结构整块丢失（不是通过）")
    if stats.get("anchored", 0) <= 0:
        out.append("没有任何带 data-t 的列被核到：判据等于没比（不是通过）")
    if stats.get("unclassified", 0) > 0:
        out.append("有 %d 列时值样式认不出：整小节被静默放过，判据覆盖不全"
                   % stats["unclassified"])
    return out


def audit(exe, verbose=True):
    errors = []
    skipped = 0
    tripped = 0
    stats = dict(fixtures=0, measured=0, checked=0, anchored=0, unclassified=0)
    files = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    stats["fixtures"] = len(files)
    with tempfile.TemporaryDirectory() as td:
        for mid in files:
            name = os.path.basename(mid)
            h = os.path.join(td, "a.html")
            x = os.path.join(td, "a.xml")
            subprocess.run([exe, mid, "--html", h, "--musicxml", x, "--player"],
                           capture_output=True)
            try:
                hs = open(h, encoding="utf-8").read()
                xs = open(x, encoding="utf-8").read()
            except OSError:
                errors.append("%s: 渲染失败" % name)
                continue
            ht, xp = html_tracks(hs), xml_parts(xs)
            if len(ht) != len(xp):
                # HTML 把复调轨按声部拆成多行，MusicXML 仍是一个 part：
                # 两边小节没法一一对齐，这里放过（由歌词 / 声部守卫覆盖）。
                skipped += 1
                continue
            for pi, (hb, xb) in enumerate(zip(ht, xp)):
                # XML 允许比 HTML **多**尾节：score-partwise 要求各 part 等长，
                # 短轨的尾巴被补成整小节休止（v1.146.0），而 HTML 是独立谱块，
                # 尾部静音按设计不印。尾节里本来就没有音符列，按较短的一侧
                # 对齐即可；XML 比 HTML 少才是真的丢了小节。
                if len(xb) < len(hb):
                    errors.append("%s: 第 %d 段小节数 HTML %d > XML %d"
                                  % (name, pi, len(hb), len(xb)))
                    continue
                for bi, ((cols, trip), (start, div, tiny)) in enumerate(zip(hb, xb)):
                    if trip or tiny:
                        # 三连音列按 1/3 拍，样式档位还原不了；小于休止门限的
                        # 碎休止文本谱与 HTML 都按设计省略（MusicXML 必须写），
                        # 这两类小节不适用本判据。
                        tripped += 1
                        continue
                    gate = max(1, div // 2)     # 与 restGateTicks 同源
                    before = stats["checked"]
                    for msg in bar_errors(cols, start, div, gate, stats):
                        errors.append("%s: 第 %d 段第 %d 小节 %s"
                                      % (name, pi, bi, msg))
                    if stats["checked"] > before:
                        stats["measured"] += 1
    errors += coverage_errors(stats)
    if verbose:
        print("fixtures %d / 核过小节 %d / 带 data-t 列 %d / 认不出列 %d / "
              "跳过复调 %d / 跳过三连音与碎休止小节 %d"
              % (stats["fixtures"], stats["measured"], stats["anchored"],
                 stats["unclassified"], skipped, tripped))
        for e in errors[:20]:
            print("  [FAIL] " + e)
        print("HTML 列连续性: %s（%d 项问题）"
              % ("通过" if not errors else "失败", len(errors)))
    return errors


def self_test():
    fails = 0
    total = 0

    def ck(cond, msg):
        nonlocal fails, total
        total += 1
        if not cond:
            fails += 1
            print("  [FAIL] " + msg)

    # 1. 正常小节：休止 + 音符，累计对得上
    html = ("<span class='measure'><span class='notes'>"
            "<span class='note quarter'><span class='num'>0</span></span>"
            "<span class='note quarter' data-t='480'><span class='num'>1</span></span>"
            "</span></span>")
    cols = columns(html)
    ck(len(cols) == 2, "两列都解析出来（%d）" % len(cols))
    ck(bar_errors(cols, 0, 480, 240) == [], "休止 1 拍后音符落在 480")

    # 2. 漏掉开头的休止列：首列 480 出现在小节起点 0
    html2 = ("<span class='measure'><span class='notes'>"
             "<span class='note quarter' data-t='480'><span class='num'>1</span></span>"
             "</span></span>")
    errs = bar_errors(columns(html2), 0, 480, 240)
    ck(len(errs) == 1, "漏掉首列休止会被抓到（%d 项）" % len(errs))

    # 3. 漏掉中间的休止列：0.5 拍列后紧跟 1 拍后的音
    html3 = ("<span class='notes'>"
             "<span class='note eighth'><span class='num'>0</span></span>"
             "<span class='note quarter' data-t='480'><span class='num'>1</span></span>"
             "</span>")
    ck(len(bar_errors(columns(html3), 0, 480, 240)) == 1,
       "中间漏 0.5 拍休止会被抓到")

    # 4. 小于门限的空拍（0.25 拍）按设计不印，不报错
    html4 = ("<span class='notes'>"
             "<span class='note sixteenth' data-t='120'><span class='num'>1</span></span>"
             "</span>")
    ck(bar_errors(columns(html4), 0, 480, 240) == [],
       "小于休止门限的空拍不报错")

    # 5. 附点与延长线：half --n:1 = 2 拍、--n:2 = 3 拍
    ck(col_beats("half", " style='--n:1'") == 2.0, "--n:1 的二分音符算 2 拍")
    ck(col_beats("half", " style='--n:2'") == 3.0, "--n:2 的二分音符算 3 拍")
    ck(col_beats("quarter dotted", "") == 1.5, "附点四分音符算 1.5 拍")

    # 6. 和弦列的附点挂在 .tone 上，也要算进去
    frag = ("<span class='note chordcol eighth'><span class='core'>"
            "<span class='stack'><span class='tone dotted'><span class='num'>1</span>"
            "</span></span></span></span>")
    cols6 = columns(frag)
    ck(len(cols6) == 1 and abs(cols6[0][1] - 0.75) < 1e-9,
       "和弦列的附点被算进时值（%.3f）" % (cols6[0][1] if cols6 else -1))

    # 7. 小节切分：两个 measure 各自成段
    two = html + html
    ck(len(html_tracks("<div class='track'><h3>x</h3>" + two)[0]) == 2,
       "两个小节切成两段")

    # 8. 延音线条数 -> 拍数是线性的（longbar.mid 的 --n:11/7/15 = 12/8/16 拍）
    ck(col_beats("whole", " style='--n:15'") == 16.0, "全音符 15 条延长线 = 16 拍")
    ck(col_beats("whole", " style='--n:7'") == 8.0, "全音符 7 条延长线 = 8 拍")
    ck(col_beats("quarter", " style='--n:2'") is None,
       "四分音符不该有延长线，认不出就返回 None")

    # 9. 实测量：认得出的列计入 checked/anchored，认不出计入 unclassified
    st = dict(checked=0, anchored=0, unclassified=0)
    bar_errors(columns(html), 0, 480, 240, st)
    ck(st["checked"] == 2 and st["anchored"] == 1 and st["unclassified"] == 0,
       "统计口径：两列认得出、其中一列带 data-t（%r）" % (st,))
    st2 = dict(checked=0, anchored=0, unclassified=0)
    unknown = ("<span class='notes'>"
               "<span class='note breve' data-t='0'><span class='num'>1</span></span>"
               "</span>")
    bar_errors(columns(unknown), 0, 480, 240, st2)
    ck(st2["unclassified"] == 1 and st2["checked"] == 0,
       "认不出的列只进 unclassified，不算核过（%r）" % (st2,))

    # 9b. 大谱表双声部（<backup>）：两小节各 4 拍，小节起点应累计 4 拍/小节，
    #     旧版把 voice1 与 voice2 的 duration 加在一起，第 2 小节起点翻倍（#135）。
    two_voice = (
        '<score-partwise><part id="P1"><measure number="1"><attributes>'
        '<divisions>480</divisions></attributes>'
        '<note><pitch><step>C</step><octave>5</octave></pitch><duration>480</duration>'
        '<voice>1</voice><type>quarter</type><staff>1</staff></note>'
        '<note><pitch><step>D</step><octave>5</octave></pitch><duration>480</duration>'
        '<voice>1</voice><type>quarter</type><staff>1</staff></note>'
        '<note><pitch><step>E</step><octave>5</octave></pitch><duration>480</duration>'
        '<voice>1</voice><type>quarter</type><staff>1</staff></note>'
        '<note><pitch><step>F</step><octave>5</octave></pitch><duration>480</duration>'
        '<voice>1</voice><type>quarter</type><staff>1</staff></note>'
        '<backup><duration>1920</duration></backup>'
        '<note><pitch><step>C</step><octave>2</octave></pitch><duration>480</duration>'
        '<voice>2</voice><type>quarter</type><staff>2</staff></note>'
        '<note><pitch><step>G</step><octave>2</octave></pitch><duration>480</duration>'
        '<voice>2</voice><type>quarter</type><staff>2</staff></note>'
        '<note><pitch><step>C</step><octave>2</octave></pitch><duration>480</duration>'
        '<voice>2</voice><type>quarter</type><staff>2</staff></note>'
        '<note><pitch><step>G</step><octave>2</octave></pitch><duration>480</duration>'
        '<voice>2</voice><type>quarter</type><staff>2</staff></note>'
        '</measure><measure number="2"><note><pitch><step>G</step><octave>5</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>'
        '</measure></part></score-partwise>')
    xp_tv = xml_parts(two_voice)
    ck(len(xp_tv) == 1 and len(xp_tv[0]) == 2 and xp_tv[0][0][0] == 0
       and xp_tv[0][1][0] == 1920,
       "大谱表双声部 <backup>：第 2 小节起点 1920（不是 3840）")

    # 9c. <forward> 分支同样推进声部游标并计入小节总长：旧版只累加 <note>
    #     的 duration，<forward> 跳过的一段空拍被整节吞掉，后一小节起点前移。
    def _bar(m1):
        return ('<score-partwise><part id="P1"><measure number="1"><attributes>'
                '<divisions>480</divisions></attributes>' + m1 +
                '</measure><measure number="2"><note><pitch><step>G</step>'
                '<octave>5</octave></pitch><duration>480</duration>'
                '<voice>1</voice><type>quarter</type></note>'
                '</measure></part></score-partwise>')

    fwd_only = _bar('<forward><duration>1920</duration></forward>')
    xp_fwd = xml_parts(fwd_only)
    ck(len(xp_fwd) == 1 and len(xp_fwd[0]) == 2
       and xp_fwd[0][0][0] == 0 and xp_fwd[0][1][0] == 1920,
       "<forward> 独占小节：第 2 小节起点 1920（不是 0）")
    fwd_back = _bar(
        '<note><pitch><step>C</step><octave>5</octave></pitch><duration>480</duration>'
        '<voice>1</voice><type>quarter</type></note>'
        '<forward><duration>1440</duration></forward>'
        '<backup><duration>1920</duration></backup>'
        '<note><pitch><step>C</step><octave>2</octave></pitch><duration>1920</duration>'
        '<voice>2</voice><type>whole</type><staff>2</staff></note>')
    xp_fb = xml_parts(fwd_back)
    ck(len(xp_fb) == 1 and len(xp_fb[0]) == 2
       and xp_fb[0][0][0] == 0 and xp_fb[0][1][0] == 1920,
       "<forward> + <backup> 混合：第 2 小节起点 1920（不是 3840）")

    # 10. 零样本必须报「没核」，齐全时不报（#24 / #30）
    empty = dict(fixtures=0, measured=0, anchored=0, unclassified=0)
    ck(any("没有素材" in x for x in coverage_errors(empty)),
       "零素材报「本次未核」")
    no_bar = dict(fixtures=130, measured=0, anchored=0, unclassified=0)
    ck(any("没有一个小节" in x for x in coverage_errors(no_bar)),
       "一个小节都没比过时报「不是通过」")
    no_anchor = dict(fixtures=130, measured=700, anchored=0, unclassified=0)
    ck(any("data-t" in x for x in coverage_errors(no_anchor)),
       "没有带 data-t 的列时报「判据等于没比」")
    full = dict(fixtures=130, measured=700, anchored=1583, unclassified=0)
    ck(coverage_errors(full) == [], "核过量齐全时不报错（%r）"
       % (coverage_errors(full),))
    unk = dict(full, unclassified=3)
    ck(any("认不出" in x for x in coverage_errors(unk)),
       "有认不出的列必须报出来（%r）" % (coverage_errors(unk),))

    print("自测 %d 项，失败 %d 项" % (total, fails))
    return fails


def main():
    if "--self-test" in sys.argv:
        return 1 if self_test() else 0
    exe = default_exe()
    if "--exe" in sys.argv:
        exe = sys.argv[sys.argv.index("--exe") + 1]
    if "--regress" in sys.argv:
        exe = sys.argv[sys.argv.index("--regress") + 1]
        print("[回归] 旧版可执行文件：%s（本轮修复的问题应当在这里报出来）" % exe)
    return 1 if audit(exe) else 0


if __name__ == "__main__":
    sys.exit(main())
