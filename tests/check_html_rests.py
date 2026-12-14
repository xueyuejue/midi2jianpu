#!/usr/bin/env python3
"""HTML 休止符时值精确性校验（v1.61.0）。

文本谱 v1.59.0 的 exactRest 与 MusicXML v1.58.0 的 splitRestDuration()
都已把不规则间隙拆成标准时值之和，HTML 却仍用 durStyleOf(restBeats)
取「最近档」画一个 0 列 —— 1.75 拍画成 1.5 拍、1.25 拍画成 1 拍，
同一份谱三端读出的拍数不一致。

v1.61.0 让 HTML 也按精确档位之和拆列。本脚本守护三件事：
  1. 拆分逻辑（与 src/html_writer.cpp::kExactRestSteps 同源）自测；
  2. 全部 fixture 的 HTML 休止段与 MusicXML 真实段逐段核对；
  3. 跨版本结构性零回归：差异只能是插入合法的 0 列，txt/xml 不许变。

判据说明：HTML 把跨小节长间隙按小节切开、MusicXML 却合并成一段，这类
既有分段口径差异会让 HTML 段值小于 XML 段值很多（>=1 拍）；而「按最近档
吸附」的特征是少 0~0.5 拍。只对后者报错，既不误伤既有差异，也不会漏掉
真正的近似写法。

v1.158.0 起把 0~1/8 拍这一段单独划开：MIDI 的音头不在 1/8 拍网格上时
（1780 tick 这种位置），简谱最小只记到 1/8 拍，HTML 与文本谱都只能把
余下那点丢掉——差不到 1/8 拍是记谱精度本身的下限，不是吸附 bug。真正的
吸附 bug（1.75 拍画成 1.5 拍）差 0.25 拍，照样报。

用法：
  python tests/check_html_rests.py                     # 校验全部 fixture
  python tests/check_html_rests.py --self-test        # 纯逻辑自测
  python tests/check_html_rests.py --regress OLD      # 对旧版做结构性零回归
  python tests/check_html_rests.py --exe PATH         # 指定可执行文件
"""
import glob
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

# 顶层素材规模硬约束（v1.230）：空清单 / 全无休止列时循环 0 次，
# 旧版「fixtures 0 / 休止段 0 / 全量审计通过」是没有宾语的结论（#33）。
MIN_FIXTURES = 130


def coverage_errors(files, segs=None):
    """清单缩水或一段休止都没核到时报未核，segs=None 只核清单。"""
    errs = []
    if len(files) < MIN_FIXTURES:
        errs.append("素材清单只有 %d 份（至少 %d 份），本次未核"
                    % (len(files), MIN_FIXTURES))
    if segs is not None and segs == 0:
        errs.append("HTML 里一段休止都没核到，本次未核")
    return errs


# v1.68.0 起 <direction> 的 <staff> 会按小节 / 拍位换谱表；该维度由
# check_xml_staff.py 单独守护，这里的跨版本逐字节比对先把它摘掉。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xml_norm import (strip_direction_staff, strip_print_block,
                      normalize_timeline_notice, normalize_beam_oct_css)
import regress_skip

sys.path.insert(0, FIX)
import make_fixture  # noqa: E402

# 与 src/html_writer.cpp::kExactRestSteps 同源：units = 拍数 * 16。
# 只包含 durStyleOf() 能精确还原的档位，否则拆出来的列又会被取最近档。
EXACT_STEPS = (
    (96, 6.0), (64, 4.0), (48, 3.0), (32, 2.0), (24, 1.5),
    (16, 1.0), (12, 0.75), (8, 0.5), (6, 0.375), (4, 0.25), (2, 0.125),
)
BASE = {"thirtysecond": 0.125, "sixteenth": 0.25, "eighth": 0.5,
        "quarter": 1.0, "half": 2.0, "whole": 4.0}
EXT = {"half": {1: 2.0, 2: 3.0}, "whole": {3: 4.0, 5: 6.0}}

COL_RE = re.compile(r"<span class='note ([^']*)'([^>]*)>(.*?)</span></span>", re.S)
# 不带和弦 / 力度 / 断音 / 倚音标记的完整 0 列：restColumns 拆出来的续列
# 都是这种固定模板，用它做跨版本的结构性比对，避免字符级 difflib 把
# 两个完全相同的列串对齐到列中间。
# v1.149.0：八度点容器在 3 个点起会带 style='height:NNpx'（见 html_writer.cpp
# 的 OctSpace）。0 列本身没有点，但同一行里每一列都要拿到同一个容器高度，
# 否则「0」会和数字错开基线——所以这里的模板必须容忍这个属性。
REST_COL_RE = re.compile(
    r"<span class='note ([^']*)'([^>]*)><span class='oct'[^>]*></span>"
    r"<span class='core'><span class='num'>0</span>"
    r"(?:<span class='exts'>.*?</span>)?</span>"
    r"<span class='oct low'[^>]*></span><span class='lyric'></span></span>", re.S)
NOTE_RE = re.compile(r"<note>(.*?)</note>", re.S)
DUR_RE = re.compile(r"<duration>(\d+)</duration>")
DIV_RE = re.compile(r"<divisions>(\d+)</divisions>")
# HTML 页脚内嵌 M2J_VERSION，跨版本比对必须先归一化（与 regress.py 同口径）。
VER_RE = re.compile(r"midi2jianpu v\d+\.\d+\.\d+")
EPS = 1e-6
GAP_TOL = 0.5          # 「最近档吸附」最多少 0.5 拍
FLOOR_TOL = 0.125      # 小于 1/8 拍的差是记谱精度下限（不是吸附 bug）


OCT_PX_RE = re.compile(
    r"(<span class='oct(?: low)?') style='height:[0-9]+px'")


def strip_oct_px(html):
    """摘掉八度点容器的内联高度（v1.149.0 起 3 个点以上才有这个属性）。"""
    return OCT_PX_RE.sub(r"\1", html)


def norm_html(html):
    # 页脚版本号与 @media print 块都不参与结构：前者每版必变，后者
    # 只决定纸面观感（v1.78.0 压深了 .barno/.footer 的打印色）。
    # v1.87.0：页眉时间轴诊断的计数也不参与结构（数字由专项回归精确断言）。
    return normalize_beam_oct_css(normalize_timeline_notice(
        strip_print_block(VER_RE.sub("midi2jianpu vX.Y.Z", html))))


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


def split_rest_beats(gap_ticks, division):
    """C++ splitRestBeats 的等价实现。返回精确档拍数列表；[] 表示拆不干净。"""
    if gap_ticks <= 0 or division <= 0:
        return []
    scaled = gap_ticks * 16
    if scaled % division != 0:
        return []                      # 不是 1/16 拍的整数倍，旧兜底
    rem = scaled // division
    out = []
    while rem > 0:
        picked = False
        for units, beats in EXACT_STEPS:
            if units <= rem:
                out.append(beats)
                rem -= units
                picked = True
                break
        if not picked:
            return []                  # 余量不足 1/8 拍，旧兜底
    return out


def col_rest_beats(cls, attrs, body):
    """一个 .note 列若为休止符，返回它画出来的拍数；否则 None。"""
    if "class='stack'" in body or "<span class='num'>0" not in body:
        return None
    parts = cls.split()
    base = next((p for p in parts if p in BASE), None)
    if base is None:
        return None
    m = re.search(r"--n:(\d+)", attrs)
    n = int(m.group(1)) if m else 0
    if n:
        return EXT.get(base, {}).get(n)
    return BASE[base] * (1.5 if "dotted" in parts else 1.0)


def html_rest_segments(html):
    """把 HTML 里连续的 0 列合并成一段，返回各段总拍数。"""
    segs, cur = [], 0.0
    for cls, attrs, body in COL_RE.findall(html):
        b = col_rest_beats(cls, attrs, body)
        if b is None:
            if cur:
                segs.append(cur)
                cur = 0.0
        else:
            cur += b
    if cur:
        segs.append(cur)
    return segs


def xml_rest_segments_ex(xml):
    """[(拍数, 是否整小节休止, 是否本 part 的尾段), ...]。

    给「反向核对」用：HTML 按设计**不画**尾段休止与整小节休止，这两种段
    不能算成漏画。必须**按 part 分别**判尾段——两个 part 的尾节时长不同，
    全局看会误把 P1 的尾段当成中间段（bank_no_program.mid 就踩这条）。
    没有 <part> 的合成串按单 part 处理，供自测使用。
    """
    m = DIV_RE.search(xml)
    div = int(m.group(1)) if m else 480
    bodies = re.findall(r"<part\b[^>]*>(.*?)</part>", xml, re.S) or [xml]
    out = []
    for body in bodies:
        segs, cur, whole = [], 0, False
        for nb in NOTE_RE.findall(body):
            if "<rest" in nb:
                du = DUR_RE.search(nb)
                if du:
                    cur += int(du.group(1))
                whole = whole or '<rest measure="yes"' in nb
            else:
                if cur:
                    segs.append((cur / div, whole, False))
                    cur, whole = 0, False
        if cur:
            segs.append((cur / div, whole, True))
        out.extend(segs)
    return out


def xml_rest_segments(xml):
    """各段真实拍数（原接口，跨 part 合并；保留给 find_approx 与既有自测）。"""
    m = DIV_RE.search(xml)
    div = int(m.group(1)) if m else 480
    segs, cur = [], 0
    for nb in NOTE_RE.findall(xml):
        if "<rest" in nb:
            du = DUR_RE.search(nb)
            if du:
                cur += int(du.group(1))
        else:
            if cur:
                segs.append(cur / div)
                cur = 0
    if cur:
        segs.append(cur / div)
    return segs


# 记谱精度边界：30 tick 倚音空隙印不出来，HTML 没有 0 列是设计如此。
# 登记时写清原因，别按「形状」放行（与 check_bar_beats.OFFGRID_FIXTURES 同口径）。
PRECISION_FIXTURES = {
    "grace_hole_dev.mid": "30 tick 倚音空隙小于 1/8 拍，HTML 按记谱精度不画",
    # 下面两份的休止在 XML 里带 voice/staff，HTML 按设计不画成 0 列：
    "onset_grace.mid": "同 tick 极短音 + 长音，休止在 voice 2（v1.194 记谱边界）",
    "staff_switch.mid": "大谱表两节休止分别带 staff=1/2，HTML 不按 0 列画",
}


# 「不足 1/8 拍的部分印不出来」的素材登记 + 上界放行：HTML 休止段允许比
# MusicXML 真值短，但差值不得超过登记的上界（与 check_bar_beats 的
# OFFGRID_FIXTURES 同一口径）。产品侧 --verify 有精确判据兜底，这里只防
# HTML 与文本谱口径分叉。
APPROX_FIXTURES = {"rest_hole_nextbar.mid": 0.13}


def find_approx(html_segs, xml_segs, tol=0.0):
    """返回「按最近档吸附」的问题描述列表。

    HTML 段值若与某个 XML 段相等 -> 精确，通过。
    若比某 XML 段少 0~0.5 拍 -> 最近档吸附，报错。
    差得更多 -> HTML/XML 分段口径差异（跨小节长间隙），豁免。
    tol > 0 时（登记素材），差值在上界内的近似放行。
    """
    out = []
    for g in html_segs:
        if any(abs(g - s) < EPS for s in xml_segs):
            continue
        near = [s for s in xml_segs
                if FLOOR_TOL - EPS <= s - g <= GAP_TOL + EPS]
        if near:
            s = min(near)
            if s - g <= tol:
                continue
            out.append("HTML 休止段 %.3f 拍比 MusicXML 真实段 %.3f 拍少 %.3f 拍"
                       "（按最近档近似）" % (g, s, s - g))
    return out


def missing_rest_segments(html_segs, xml_segs_ex, fixture=""):
    """HTML 一段休止都没画、XML 却有「必须画出」的段时报错。

    find_approx() 只从 HTML 侧出发：html_segs 为空时循环零次，返回 []。
    于是 writer 把 0 列整段吞掉（v1.63 修过的同类回归）时，三道守卫同时
    放行——HTML 小节数没变，文本谱/MusicXML 的休止也没变。v1.219 补这条
    反向核对，只堵「全丢」这个最严重的口子；部分丢失仍由 find_approx
    按既有分段口径处理，避免把合法的跨小节分段差异误判成漏画。

    「必须画出」= 非本 part 尾段 + 非整小节休止 + 不小于 1/8 拍 + 不在
    登记过的边界表里。130 份素材实测 17 份 HTML 无休止段：15 份是尾段 /
    整小节 / 小于 1/8 拍，另 2 份的休止在 voice 2 或带 staff，按登记理由
    放行，补判据零误报。
    """
    if html_segs:
        return []
    must = [b for b, whole, tail in xml_segs_ex
            if not tail and not whole and b >= FLOOR_TOL - EPS]
    if fixture in PRECISION_FIXTURES and must:
        must = []
    if not must:
        return []
    return ["HTML 没有画出任何休止列，而 MusicXML 有 %d 段必须画出的休止"
            "（共 %.3f 拍）" % (len(must), sum(must))]


def html_measure_rest_beats(html):
    """逐小节把休止列的拍数加起来（0 起算的列表）。

    整小节没有音头时，HTML 走的是「补齐空小节」那一条支路：那些列同样带
    `.note`，但**不带 `data-t`**，而 `check_html_bars.py` 只核带 `data-t` 的
    列——这条路径的列长于是从来没被任何判据量过。v1.277.0 实测：5/8 的空
    小节 HTML 读 2 拍、MusicXML 是 1200 tick，短半拍没人报（#79 语料形状
    盲区 + #39 核到 vs 核对）。

    只按 `<span class='measure'` 切块，块内把 `col_rest_beats()` 认得的列
    加起来；小节里有音头时它照样返回「那一小节里休止列的总拍数」，所以
    判据要拿它跟「同一小节的非休止列」一起看，不能单独当小节时长。
    """
    out = []
    for chunk in html.split("<span class='measure'")[1:]:
        tot = 0.0
        for cls, attrs, body in COL_RE.findall(chunk):
            b = col_rest_beats(cls, attrs, body)
            if b is not None:
                tot += b
        out.append(tot)
    return out


def xml_measure_rest_beats(xml):
    """逐小节把**休止**的时值加起来（拍），只取第一个 <part>。

    与 `html_measure_rest_beats()` 同一把尺子：只数休止，不数音符。拿整小节
    总时长去比会把「有音头的小节」（HTML 侧休止合计 0）误判成少印整小节，
    v1.277.0 第一版判据就是这么误报的，改法是把两侧都限制在休止上。

    单声部样本（本判据用的那几份）才准：多声部的小节里有 `<backup>`，把
    各 `<note>` 的 <duration> 直接相加会把时间轴重复计一遍。
    """
    m = DIV_RE.search(xml)
    div = int(m.group(1)) if m else 480
    body = re.findall(r"<part\b[^>]*>(.*?)</part>", xml, re.S)
    body = body[0] if body else xml
    out = []
    for meas in re.findall(r"<measure\b[^>]*>(.*?)</measure>", body, re.S):
        tot = 0
        for nb in NOTE_RE.findall(meas):
            if "<rest" not in nb:
                continue            # 音符不算：HTML 那边也只数 0 列
            du = DUR_RE.search(nb)
            if du:
                tot += int(du.group(1))
        out.append(tot / div if div else 0.0)
    return out


def audit_synthetic(exe):
    """磁盘语料里没有的拍号形状：整小节休止落不进任何一档时值（v1.277.0）。

    130 份素材的拍号只有 2/4 / 3/4 / 4/4 / 6/8 这几类，整小节休止正好是
    1 / 1.5 / 2 / 3 拍，全在档位表里——「补出来的那一列画不出一档」这条
    路径因此从来没被列长判据量过。这里在内存里造一份 5/8、第 2 小节全空
    （2.5 拍，档位表里没有），写临时目录再核三件事：

      * 逐小节：HTML 的休止列合计 == MusicXML 的小节时长；
      * `--verify` 退出码 0（这份样本本应完全守恒）；
      * `--verify` 判「每小节拍数守恒」，而不是把少印的半拍记成「印不出来的
        空档」放过——空档模型与写谱实现同源时，判据会跟着缺陷一起漂。

    返回 (问题列表, 核过份数)。
    """
    try:
        data = make_fixture.build_empty_bar_span_rest()
    except Exception as exc:            # 生成器坏了不许静默跳过（#28）
        return ["内存素材 build_empty_bar_span_rest 构造失败：%r" % (exc,)], 0
    errs = []
    with tempfile.TemporaryDirectory() as td:
        mid = os.path.join(td, "span_rest.mid")
        with open(mid, "wb") as f:
            f.write(data)
        r = render(exe, mid, td, "span")
        hs = html_measure_rest_beats(r["html"].decode("utf-8", "replace"))
        xs = xml_measure_rest_beats(r["xml"].decode("utf-8", "replace"))
        if len(hs) != 3 or len(xs) != 3:
            errs.append("span_rest：HTML 数到 %d 小节 / MusicXML 数到 %d 小节，"
                        "本应各 3 小节（解析器坏掉时判据会退化成空转）"
                        % (len(hs), len(xs)))
        else:
            for i, (h, x) in enumerate(zip(hs, xs), 1):
                if abs(h - x) > EPS:
                    errs.append("span_rest：第 %d 小节 HTML 休止列合计 %.3f 拍，"
                                "MusicXML 的休止是 %.3f 拍——整小节休止被吸附到"
                                "更短的档位，这一小节凭空少 %.3f 拍"
                                % (i, h, x, x - h))
            if abs(xs[1] - 2.5) > EPS:
                errs.append("span_rest：第 2 小节 MusicXML 是 %.3f 拍，应 2.5 拍"
                            "（5/8）：样本本身不对，判据失去参照" % xs[1])
        v = subprocess.run([exe, mid, "--verify"], capture_output=True, timeout=120)
        vout = v.stdout.decode("utf-8", "replace")
        if v.returncode != 0:
            errs.append("span_rest：--verify 退出码 %d（这份样本本应完全守恒）"
                        % v.returncode)
        if "只能近似记谱" in vout:
            errs.append("span_rest：--verify 把少印的半拍判成「只能近似记谱」"
                        "——空档模型与写谱实现用的是同一把尺子，判据跟着缺陷"
                        "一起漂，抓不到这类少拍")
        elif "每小节拍数守恒" not in vout:
            errs.append("span_rest：--verify 没给出「每小节拍数守恒」的结论"
                        "（话术变了要同步判据，不能默认通过）")
    return errs, 1


def render(exe, mid, td, tag):
    out = {}
    for flag, ext in (("--output", "txt"), ("--html", "html"),
                      ("--musicxml", "xml")):
        p = os.path.join(td, tag + "." + ext)
        subprocess.run([exe, mid, flag, p], capture_output=True)
        with open(p, "rb") as f:
            out[ext] = f.read()
    return out


def fixtures():
    return sorted(glob.glob(os.path.join(FIX, "*.mid")))


def audit(exe, verbose=True):
    errors = []
    total_segs = 0
    total_beats = 0.0
    mids = fixtures()
    with tempfile.TemporaryDirectory() as td:
        for mid in mids:
            stem = os.path.splitext(os.path.basename(mid))[0]
            r = render(exe, mid, td, "a")
            hs = html_rest_segments(r["html"].decode("utf-8", "replace"))
            xml_text = r["xml"].decode("utf-8", "replace")
            xs_ex = xml_rest_segments_ex(xml_text)
            xs = xml_rest_segments(xml_text)
            total_segs += len(hs)
            total_beats += sum(hs)
            for msg in find_approx(hs, xs,
                                   APPROX_FIXTURES.get(
                                       os.path.basename(mid), 0.0)):
                errors.append("%s: %s" % (stem, msg))
            for msg in missing_rest_segments(hs, xs_ex, os.path.basename(mid)):
                errors.append("%s: %s" % (stem, msg))
    syn_errs, syn_n = audit_synthetic(exe)
    errors.extend(syn_errs)
    if syn_n == 0:
        errors.append("合成样本一份都没跑成功（5/8 空小节那条路径本次未核）")
    errors.extend(coverage_errors(mids, total_segs))
    if verbose:
        print("fixtures %d / HTML 休止段 %d / 总拍数 %.3f / 合成样本 %d 份"
              % (len(mids), total_segs, total_beats, syn_n))
        for e in errors:
            print("  [FAIL] " + e)
        print("全量审计: %s (%d 项问题)" % ("通过" if not errors else "失败",
                                          len(errors)))
    return errors


def pure_rest_columns(html):
    """返回 [(完整列 HTML, 该列拍数)]：不带标记的完整 0 列。"""
    # 这个正则本身已经锁定 num=0，body 传一个等价字面量给 col_rest_beats 即可。
    return [(m.group(0), col_rest_beats(m.group(1), m.group(2),
                                        "<span class='num'>0</span>"))
            for m in REST_COL_RE.finditer(html)]


def strip_pure_rest_columns(html):
    """抹掉所有不带标记的完整 0 列；剩下的字节跨版本必须逐字节一致。"""
    return REST_COL_RE.sub("", html)


def strip_beam_groups(html):
    """把 <span class='bgrp...'>…</span> 这层外壳整体摘掉，只留里面的音符列。

    减时线分组是 v1.65.0 的主题：复拍子（6/8 / 9/8 / 12/8）改为按附点拍
    分组，bgrp 的包裹范围因此变化（12 个单音壳收敛成 4 个三音壳）。跨版本
    逐字节比对前先摘掉这层外壳，与 check_html_dots 剥 ` dotted` 同一思路：
    只放开本轮该变的维度，其余字节仍要求逐字节一致。
    外壳内部嵌着音符列自己的 <span>，所以必须按 <span> 计数找到配对的
    </span>，非贪婪匹配到第一个 </span> 是错的。
    """
    out = []
    i = 0
    n = len(html)
    mark = "<span class='bgrp"
    while i < n:
        k = html.find(mark, i)
        if k < 0:
            out.append(html[i:])
            break
        out.append(html[i:k])
        body = html.index(">", k) + 1          # 跳过 bgrp 开标签
        depth = 1
        j = body
        while j < n:
            ns = html.find("<span", j)
            ne = html.find("</span>", j)
            if ne < 0:
                j = n
                break
            if 0 <= ns < ne:
                depth += 1
                j = html.index(">", ns) + 1
            else:
                depth -= 1
                if depth == 0:
                    out.append(html[body:ne])
                    j = ne + len("</span>")
                    break
                j = ne + len("</span>")
        i = j
    return "".join(out)


# v1.64.0 起 MusicXML 会写 <beam> 连梁。本脚本只管 HTML 休止维度，
# XML 只要求「除连梁外逐字节一致」，否则每份有八分音符的素材都会假报。
BEAM_RE = re.compile(rb'<beam number="\d">[^<]+</beam>')


def strip_beams(xml):
    return BEAM_RE.sub(b"", xml)


def exact_beats(value):
    return value is not None and any(abs(value - b) < EPS
                                    for _, b in EXACT_STEPS)


def structural_regress(old_exe, new_exe):
    errors = []
    mids = fixtures()
    errors.extend(coverage_errors(mids))   # 空清单的「零回归」什么都没比
    changed = []
    added_cols = 0
    added_beats = 0.0
    approx_before = 0
    approx_after = 0
    with tempfile.TemporaryDirectory() as td:
        line = regress_skip.note()
        if line:
            print(line)
        hline = regress_skip.html_note()
        if hline:
            print(hline)
        for mid in mids:
            stem = os.path.splitext(os.path.basename(mid))[0]
            if regress_skip.ignore(mid):
                continue        # 本轮新增素材：旧版没有它，不算回归
            a = render(old_exe, mid, td, "old")
            b = render(new_exe, mid, td, "new")
            for ext in ("txt", "xml"):
                if a[ext] != b[ext]:
                    if (ext == "xml" and
                            strip_direction_staff(strip_beams(a[ext])) ==
                            strip_direction_staff(strip_beams(b[ext]))):
                        continue          # 只多了 <beam>，属 v1.64.0 的预期变化
                    errors.append("%s: %s 发生变化（本轮只应改 HTML）" % (stem, ext))
            if regress_skip.html_skip(mid):
                # 本轮 HTML 时值档位有意变化（跨小节续段 quarter→eighth），
                # 这份守卫只在乎纯 0 列的增减，整份 HTML 放行；文本/XML 上面
                # 已经逐字节比过，本素材照样参与。
                continue
            raw_old = norm_html(a["html"].decode("utf-8", "replace"))
            raw_new = norm_html(b["html"].decode("utf-8", "replace"))
            if regress_skip.html_changed(mid):
                # v1.149.0 的八度点容器高度：这两份素材本来就有 3 个以上的
                # 点，高度属性必然出现。摘掉它再比，本条守卫要看的 0 列结构
                # 仍然逐字节核（而不是整份放过）。
                raw_old, raw_new = strip_oct_px(raw_old), strip_oct_px(raw_new)
            xs = xml_rest_segments(b["xml"].decode("utf-8", "replace"))
            approx_before += len(find_approx(html_rest_segments(raw_old), xs))
            approx_after += len(find_approx(html_rest_segments(raw_new), xs))
            # 减时线组的包裹范围归 v1.65.0 的复拍子分组管，逐字节比对前先摘壳。
            old_html = strip_beam_groups(raw_old)
            new_html = strip_beam_groups(raw_new)
            if old_html == new_html:
                continue
            changed.append(stem)
            old_pure = pure_rest_columns(old_html)
            new_pure = pure_rest_columns(new_html)
            if strip_pure_rest_columns(old_html) != strip_pure_rest_columns(new_html):
                errors.append("%s: HTML 差异超出纯 0 列区域" % stem)
            added = len(new_pure) - len(old_pure)
            if added <= 0:
                errors.append("%s: 没有新增 0 列" % stem)
            added_cols += max(added, 0)
            delta = (sum(v or 0 for _, v in new_pure)
                     - sum(v or 0 for _, v in old_pure))
            added_beats += delta
            if delta <= 0:
                errors.append("%s: 补回拍数不为正（%+.3f）" % (stem, delta))
            for _, v in new_pure:
                if not exact_beats(v):
                    errors.append("%s: 新增列不是精确档 %r" % (stem, v))
    # 跨版本零回归判据：HTML 变化只能是「纯休止列新增」——txt/xml 字节不变、
    # 其余 HTML 字节不变、新增列都是精确档、补回拍数为正、近似问题不增加。
    # 无论这是精度提升（1.61.0：少画的近似档改精确）还是正确性修复
    # （1.63.0：补回被吞掉的跨小节尾休止），都满足本判据；反过来，若新版
    # 把休止列删掉（补回拍数为负）或近似问题变多，一定会被上面的几条抓住。
    print("变化素材 %d 份 / 插入 0 列 %d 个 / 补回 %.3f 拍: %s"
          % (len(changed), added_cols, added_beats, ", ".join(changed)))
    print("近似问题: 旧版 %d 项 -> 新版 %d 项" % (approx_before, approx_after))
    if approx_after > approx_before:
        errors.append("新版近似问题反而变多（%d -> %d）"
                      % (approx_before, approx_after))
    return errors


def self_test():
    n = 0

    def ck(cond, label):
        nonlocal n
        n += 1
        if not cond:
            raise AssertionError("self-test #%d: %s" % (n, label))

    exact = [
        (120, 0.25), (240, 0.5), (360, 0.75), (480, 1.0),
        (720, 1.5), (960, 2.0), (1440, 3.0), (1920, 4.0), (2880, 6.0),
    ]
    for ticks, beats in exact:
        parts = split_rest_beats(ticks, 480)
        ck(len(parts) == 1 and abs(parts[0] - beats) < EPS,
           "精确档 %g 拍不拆列" % beats)

    cases = [
        (840, [1.5, 0.25]),
        (600, [1.0, 0.25]),
        (1800, [3.0, 0.75]),
        (1200, [2.0, 0.5]),
        (1080, [2.0, 0.25]),
        (2400, [4.0, 1.0]),
        (1320, [2.0, 0.75]),
    ]
    for ticks, want in cases:
        parts = split_rest_beats(ticks, 480)
        ck(len(parts) == len(want) and all(abs(a - b) < EPS for a, b in zip(parts, want)),
           "%d tick 拆成 %s" % (ticks, want))
        ck(abs(sum(parts) - ticks / 480.0) < EPS,
           "%d tick 拆分后总拍数守恒" % ticks)

    ck(split_rest_beats(460, 480) == [], "0.958 拍（非 1/16 拍整数倍）走旧兜底")
    ck(split_rest_beats(0, 480) == [], "零间隙不拆")
    ck(split_rest_beats(480, 0) == [], "division 非法时走旧兜底")
    ck(split_rest_beats(1, 480) == [], "余量不足 1/8 拍走旧兜底")

    # 所有可拆档位两两组合都必须守恒
    for u1, b1 in EXACT_STEPS[:6]:
        for u2, b2 in EXACT_STEPS[-4:]:
            ticks = (u1 + u2) * 30          # units * division/16 = units * 30
            parts = split_rest_beats(ticks, 480)
            ck(abs(sum(parts) - (b1 + b2)) < EPS,
               "%g + %g 拍组合守恒" % (b1, b2))

    # HTML 列解析
    col = lambda cls, style="": ("<span class='note %s'%s><span class='oct'></span>"
                                 "<span class='core'><span class='num'>0</span></span>"
                                 "<span class='oct low'></span>"
                                 "<span class='lyric'></span></span>" % (cls, style))
    ck(col_rest_beats("quarter dotted", "", col("quarter dotted")) == 1.5,
       "quarter dotted = 1.5 拍")
    ck(col_rest_beats("sixteenth", "", col("sixteenth")) == 0.25,
       "sixteenth = 0.25 拍")
    ck(col_rest_beats("half", " style='--n:1'", col("half")) == 2.0,
       "half --n:1 = 2 拍")
    ck(col_rest_beats("whole", " style='--n:3'", col("whole")) == 4.0,
       "whole --n:3 = 4 拍")
    ck(col_rest_beats("quarter", "", col("quarter").replace(">0<", ">5<")) is None,
       "音符列不算休止")
    ck(html_rest_segments(col("quarter dotted") + col("sixteenth")) == [1.75],
       "连续两个 0 列合并成 1.75 拍一段")
    note_col = col("quarter").replace("<span class='num'>0</span>",
                                      "<span class='num'>5</span>")
    ck(html_rest_segments(col("quarter") + note_col + col("quarter")) == [1.0, 1.0],
       "音符列把休止段切断")

    # 逐小节列长解析（v1.277.0）：空小节的列也不带 data-t，靠这条判据核
    meas = lambda inner: "<span class='measure'>" + inner + "</span>"
    two = meas(col("half", " style='--n:1'") + col("eighth")) + meas(note_col)
    ck(html_measure_rest_beats(two) == [2.5, 0.0],
       "逐小节列长：第 1 小节 2 + 0.5 = 2.5 拍、第 2 小节有音头算 0")
    ck(html_measure_rest_beats("") == [], "没有小节时返回空表（不是 [0]）")
    ck(xml_measure_rest_beats(
        "<divisions>480</divisions><part><measure number='1'>"
        "<note><rest measure='yes'/><duration>1200</duration></note>"
        "</measure><measure number='2'>"
        "<note><pitch><step>C</step></pitch><duration>480</duration></note>"
        "</measure></part>") == [2.5, 0.0],
       "逐小节休止合计：整小节休止 1200 tick = 2.5 拍、有音头的小节算 0")

    # XML 段解析
    x = ("<divisions>480</divisions>"
         "<note><rest/><duration>720</duration></note>"
         "<note><rest/><duration>120</duration></note>"
         "<note><pitch><step>C</step></pitch><duration>480</duration></note>"
         "<note><rest/><duration>240</duration></note>")
    ck(xml_rest_segments(x) == [1.75, 0.5], "XML 连续 rest note 合并成段")

    # 审计判据
    ck(find_approx([1.5, 1.0], [1.75, 1.25]), "1.5 / 1.0 拍近似写法必须报错")
    ck(not find_approx([1.75, 1.25], [1.75, 1.25]), "精确拆列通过")
    ck(not find_approx([2.0], [5.0, 1.0]), "跨小节分段差异（差 3 拍）豁免")
    ck(not find_approx([4.0, 4.0], [8.0]), "整小节切开（差 4 拍）豁免")
    ck(find_approx([2.0], [2.5]), "2.5 拍画成 2 拍（差 0.5）必须报错")
    # find_approx 是单向的：HTML 段全丢时它返回空表，这件事由下面新增的
    # missing_rest_segments 反向核对守，不能在这里把零样本写成「通过」。
    ck(not find_approx([], [1.75]), "find_approx 只从 HTML 段出发，空表返回空表")
    ck(not find_approx([3.625], [3.708]),
       "差不到 1/8 拍是记谱精度下限（1780 tick 的晚进声部），不报")
    ck(find_approx([3.5], [3.708]), "差 0.208 拍超过 1/8 拍，仍要报")

    # ---- v1.219：休止列全丢不能再算通过 ----
    xex = [(1.75, False, False), (0.5, False, True)]
    ck(xml_rest_segments_ex(
        "<divisions>480</divisions>"
        "<note><rest/><duration>840</duration></note>"
        "<note><pitch><step>C</step></pitch><duration>480</duration></note>"
        "<note><rest/><duration>240</duration></note>") == xex,
       "XML 休止段要标出整小节与尾段")
    ck(xml_rest_segments_ex(
        "<divisions>480</divisions>"
        '<note><rest measure="yes"/><duration>1920</duration></note>'
        "<note><pitch><step>C</step></pitch><duration>480</duration></note>")
       == [(4.0, True, False)],
       "measure=yes 的段必须标成整小节休止")
    ck(bool(missing_rest_segments([], xex)),
       "HTML 零段但 XML 有非尾休止段必须报错")
    ck(not missing_rest_segments([], [(4.0, False, True)]),
       "只有尾段休止时 HTML 不画是合法的")
    ck(not missing_rest_segments([], [(4.0, True, False)]),
       "只有整小节休止时 HTML 不画是合法的")
    ck(not missing_rest_segments([], [(0.04, False, False)]),
       "小于 1/8 拍的精度边界段不要求 HTML 画出")
    ck(not missing_rest_segments([], xex, "grace_hole_dev.mid"),
       "登记过的倚音精度边界素材放行")
    ck(not missing_rest_segments([], xex, "staff_switch.mid"),
       "登记过的带 staff 大谱表素材放行")
    ck(not missing_rest_segments([1.75], xex),
       "HTML 有段时仍走 find_approx，反向核对不重复判定")
    ck(bool(missing_rest_segments(html_rest_segments(""), xex)),
       "真实零列输入经过 html_rest_segments 后必须被反向核对抓到")

    ck(norm_html("midi2jianpu v1.60.0") == "midi2jianpu vX.Y.Z",
       "页脚版本号归一化")
    ck(norm_html("midi2jianpu v1.61.0") == norm_html("midi2jianpu v1.60.0"),
       "两个版本的 HTML 归一化后一致")

    # 结构性零回归的列级判据
    old_h = "ABC" + col("quarter") + "DEF"
    new_h = "ABC" + col("quarter") + col("sixteenth") + "DEF"
    ck(strip_pure_rest_columns(old_h) == strip_pure_rest_columns(new_h),
       "插入 0 列不改变其余字节")
    ck(len(pure_rest_columns(new_h)) == len(pure_rest_columns(old_h)) + 1,
       "新版多一个纯 0 列")
    ck(exact_beats(0.25) and not exact_beats(0.3), "精确档白名单")
    repl = "ABC" + col("eighth") + "DEF"
    ck(len(pure_rest_columns(repl)) == len(pure_rest_columns(old_h)),
       "替换旧列不会新增 0 列（结构判据据此报错）")
    ck(sum(v or 0 for _, v in pure_rest_columns(repl))
       < sum(v or 0 for _, v in pure_rest_columns(old_h)),
       "替换成更短时值会让补回拍数变负")

    # v1.65.0：复拍子的减时线分组由「每个八分自成一组」改成「三个八分一组」，
    # bgrp 外壳的包裹范围随之变化。摘壳后其余字节必须逐字节一致，这正是
    # 跨版本零回归的判据；外壳内部嵌着 num 那个 <span>，配对扫描必须按
    # 深度找到真正的闭合标签。
    def note_col(v):
        return "<span class='note eighth'><span class='num'>%s</span></span>" % v

    def shell(inner, cls="bgrp"):
        return "<span class='%s'>%s</span>" % (cls, inner)

    six = [note_col(i) for i in range(6)]
    old_six = "".join(shell(c) for c in six)                  # 6 个单音壳
    new_six = shell("".join(six[:3])) + shell("".join(six[3:]))  # 2 个三音壳
    ck(strip_beam_groups(old_six) == strip_beam_groups(new_six),
       "单音壳与三音壳摘壳后逐字节一致")
    ck(strip_beam_groups(old_six) == "".join(six),
       "摘壳后只剩各音自己的音符列")
    ck(strip_beam_groups(shell(note_col(1), "bgrp b2")) == note_col(1),
       "带次级梁层级的壳同样能摘")
    ck(strip_beam_groups("A" + shell(note_col(1) + note_col(2)) + "B")
       == "A" + note_col(1) + note_col(2) + "B", "壳外字节原样保留")
    ck(strip_beam_groups("<span class='note'>7</span>")
       == "<span class='note'>7</span>", "没有 bgrp 时原样返回")

    # v1.230：空素材清单 / 0 段休止不再算通过。
    ck(coverage_errors(["x.mid"] * MIN_FIXTURES, 103) == [],
       "素材足量且有休止段时不报未核")
    ck(len(coverage_errors([], 103)) == 1, "空素材清单报未核")
    ck(len(coverage_errors(["x.mid"] * MIN_FIXTURES, 0)) == 1,
       "0 段休止报未核")
    ck(len(coverage_errors([], 0)) == 2, "清单与休止段同时为 0 报两条未核")
    print("自测通过：%d 项" % n)
    return n


def main():
    args = sys.argv[1:]
    if "--self-test" in args:
        self_test()
        return 0
    exe = default_exe()
    if "--exe" in args:
        exe = args[args.index("--exe") + 1]
    if "--regress" in args:
        old = args[args.index("--regress") + 1]
        errs = structural_regress(old, exe)
        for e in errs:
            print("  [FAIL] " + e)
        print("结构性零回归: %s (%d 项问题)" % ("通过" if not errs else "失败",
                                            len(errs)))
        return 1 if errs else 0
    errs = audit(exe)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
