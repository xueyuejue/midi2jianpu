#!/usr/bin/env python3
"""文本谱拍数守恒校验：一小节印出来的拍数必须等于拍号。

这是简谱最硬的约束：读者按 token 数拍子，休止符一旦按最近档吸附（1.75
拍记成 0. = 1.5 拍、1.25 拍记成 0 = 1 拍），后面的音头位置是定死的，
整小节就读少了拍，谱子没法照着唱。

用法：
    python tests/check_bar_beats.py [--exe PATH]
        对全部 fixture 跑文本谱，逐个非末小节核对拍数。
    python tests/check_bar_beats.py --self-test
        纯逻辑自测，不调用可执行文件。
    python tests/check_bar_beats.py --regress <旧版exe> [--exe <新版exe>]
        结构性零回归：修真实缺陷必然改动个别素材的文本谱，这里逐份证明
        「只插入了休止续写 token，没有删改任何旧 token」且「新版拍数守恒」。

不依赖第三方库；失败返回非 0，可直接用于 CI。
"""
import difflib
import glob
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import regress_skip  # noqa: E402

sys.path.insert(0, FIX)
import make_fixture  # noqa: E402

SUF = {"": 1.0, "_": 0.5, ".": 1.5, "_.": 0.75,
       "=": 0.25, "=.": 0.375, "%%": 0.125}
ART = "\u25bc\u00b7>\u2197\u2198tr,"
NOTE = re.compile(r"^([#b]?)([0-7]|-+)([',]*)(_\.|=\.|%%|_|=|\.)?(.*)$")


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


def bar_beats(bar, trip_unit=1.0 / 3):
    """折算一小节印出来的拍数；认不出来的 token 返回 None。

    trip_unit 是三连音组里每个音的名义拍数：八分三连音 1/3 拍、四分三连音
    2/3 拍。文本谱两者都写成 `3(1 1 1 )`，字形上分不出来，所以调用方两种
    都算一遍，能与拍号对上的那种才算数。
    """
    toks = re.sub(r"\[[^\]]*\]", " ", bar).split()
    tot = 0.0
    trip = False
    for t in toks:
        if t == ")":
            trip = False
            continue
        while t.startswith("3("):
            trip = True
            t = t[2:]
        # 倚音前缀：本调内的 (3) 与带升降号的 (#1)/(b7) 都必须剥掉，
        # 否则 bar_beats 返回 None，violations 里 `None - meter` 直接崩。
        t = re.sub(r"^\([#b]?[0-7][',#b]*\)", "", t)
        if not t:
            continue
        if "+" in t:                                  # 和弦整格只算一次
            t = t.split("+")[-1]
            if not re.match(r"^[#b]?[0-7][',#b]*", t):
                return None
        m = NOTE.match(t)
        if not m:
            return None
        core, suf, rest = m.group(2), m.group(4) or "", m.group(5)
        if rest and rest.strip(ART).strip("'"):
            return None
        if core.startswith("-"):
            # 「-<后缀>」是续写前缀：时值由后缀给出（-_. = 0.75 拍），
            # 没有后缀时一条横线才是一拍。
            tot += SUF[suf] if suf else len(core)
        elif trip:
            tot += trip_unit
        else:
            if suf not in SUF:
                return None
            tot += SUF[suf]
    return tot


def parse_meters(lines):
    """从页眉摘要里抓初始拍号与转拍号表 {小节号: 拍数}。"""
    base = 4.0
    changes = {}
    for l in lines[:12]:
        m = re.search(r"拍号=(\d+)/(\d+)", l)
        if m:
            base = int(m.group(1)) * 4.0 / int(m.group(2))
        for num, den, at in re.findall(r"(\d+)/(\d+)\(第(\d+)小节\)", l):
            changes[int(at)] = int(num) * 4.0 / int(den)
    pickup = 0.0
    has_pickup = False
    for l in lines[:12]:
        if "弱起" in l:
            has_pickup = True
        m = re.search(r"弱起\s*([\d.]+)\s*拍", l)
        if m:
            pickup = float(m.group(1))
    return base, changes, pickup, has_pickup


def score_bars(lines):
    """返回每个小节的 {meter, text, beats, last, bar, track}；一行可以有多个小节。"""
    base, changes, pickup, has_pickup = parse_meters(lines)
    track_bars = []
    for l in lines:
        if re.search(r"^\[[^\]]*\] \(\d+ 音符", l):
            track_bars.append([])
            continue
        if "|" not in l or not track_bars:
            continue
        for s in l.split("|")[:-1]:
            track_bars[-1].append(s)
    out = []
    for ti, bars in enumerate(track_bars):
        n = 0 if has_pickup else 1
        for i, s in enumerate(bars):
            meter = pickup if (n == 0 and pickup > 0) else base
            for at in sorted(changes):
                if n >= at:
                    meter = changes[at]
            out.append({"meter": meter, "text": s.strip(),
                        "beats": bar_beats(s),
                        "beats_alt": bar_beats(s, 2.0 / 3),
                        "last": i == len(bars) - 1,
                        "bar": n, "track": ti})
            n += 1
    return out


# 记谱精度的极限（v1.158.0）：MIDI 里的音头不在 1/8 拍网格上时（1780 tick
# 这种位置，人性化演奏与晚进声部都很常见），简谱最小只记到 1/8 拍，余下
# 不足 1/8 拍的部分**印不出来**，这一小节必然比拍号短一截。产品侧
# `--verify` 对此有精确判据（按模型算出允许的洞，印多了、或差得比上界还多
# 照样报缺陷），而这里只拿得到文本谱、看不到 MIDI，只能按素材登记 + 上界
# 放行：只允许**短**、不允许长，且差值不得超过登记的上界。
#
# v1.263.0 起这张表还多一个读者：`tests/check_verify_buckets.py` 拿它跟产品侧
# `--verify` 报的洞对表（默认路径上哪些素材的小节印少了），两边名单必须逐个
# 相同——多了说明有新的默认路径缺口没登记，少了说明这里的上界已经过期。
OFFGRID_FIXTURES = {"offgrid_rest.mid": 0.13,
                    "rest_hole_nextbar.mid": 0.13,
                    # 倚音整列不占字形：每拍 30 tick 倚音 + 30 tick 空隙 +
                    # 420 tick 主音印成 `(#1)2_.`（0.75 拍），一小节 4 列
                    # 只印 3 拍。这是简谱无法表达倚音所占时间的精度极限；
                    # 产品侧 --verify 按 grace 的 c.dur 精确判为「只能近似
                    # 记谱」，这里看不到 MIDI，只能登记上界。
                    "grace_hole_dev.mid": 1.01,
                    # v1.254.0（edge/ 子目录，见 EDGE_FIXTURES）：第 1 小节
                    # `(2)2 0_. #4 5` 印 3.75 拍，差 0.25 拍。成因同上一份的
                    # 倚音精度极限——倚音 `(2)` 占 40 tick 却不占字形，加上
                    # `0_.` 附点休止按最近档吸附。**上界是实测值**，不是抄来
                    # 的：产品侧 --verify 把这一节归进「印不出来的空档」
                    # （tickExact，差 120 tick = 0.25 拍），两边口径一致。
                    "grace_bend_after.mid": 0.25}


# edge/ 子目录里放的是「不参与全量守卫常规谱面假设」的边界素材
# （tests/fixtures/make_fixture.py 的注释写了三份的来历）。本判据只挑其中
# **能正常渲染、且偏差成因已查明**的那些，逐个登记——不扫整个目录：
#   * stray_lead.mid    是空谱，CLI 返回 3、不产出文本谱（本判据拿不到输入）；
#   * short_meter.mid   的 1/16 空首小节按设计不印，文本谱 40 行对不上模型
#                       41 节，`score_bars()` 的「一行一小节」假设不成立
#                       （|差| 3.75 拍，成因是排版跳节而不是印错，冒烟
#                       [184] 组专门钉住它「本次未核」的报告文字）；
#   * grace_bend_after.mid 能正常渲染（三端结构判据 0 处问题），第 1 小节
#                       印少 0.25 拍，成因是倚音不占字形——可以判。
# 那两份不在这里判，不等于没人管：它们的守护在 smoke.py [184] 组、
# wasm_smoke.mjs 与 test_basic.cpp 里，强度不打折。这里是 #31 的落地：
# 跳过通道要么整段全吃、要么逐个登记，不许「glob 到哪算哪」。
EDGE_FIXTURES = ("grace_bend_after.mid",)

# edge/ 里登记的素材至少要核到这么多小节，否则「登记了名字但没真读到」
# 也算通过（#47：docstring 的覆盖面不算覆盖）。
MIN_EDGE_BARS = 2


def violations(lines, lenient=0.0):
    """非末小节不守恒的项；最后一小节按惯例允许尾上休止不满。

    变拍号截断小节豁免：0x58 落在小节中途时，barGridOf() **有意**在当前
    小节中间截断，让新拍号从事件 tick 起生效（导出器把拍号写歪很常见），
    于是这一小节比自己的拍号短——那是设计结果，不是漏拍。判据收紧到三条
    同时成立：紧跟其后的同轨小节拍号不同、这一小节比拍号**短**、并且不是
    末小节。别处的短小节仍然一律算错（素材 midbar_meter.mid 守卫这一条）。
    """
    bars = score_bars(lines)
    out = []
    for i, b in enumerate(bars):
        if b["last"]:
            continue
        if b["beats"] is not None and abs(b["beats"] - b["meter"]) <= 0.01:
            continue
        # 四分三连音的单位在字形上看不出来，换 2/3 拍再对一次。
        if abs(b.get("beats_alt", 0.0) - b["meter"]) <= 0.01:
            continue
        if (lenient > 0.0 and b["beats"] is not None
                and 0.0 <= b["meter"] - b["beats"] <= lenient + 1e-9):
            continue        # 登记过的近似小节：只允许短、不允许长
        nxt = bars[i + 1] if i + 1 < len(bars) else None
        if (nxt is not None and nxt["track"] == b["track"]
                and abs(nxt["meter"] - b["meter"]) > 0.01
                and b["beats"] is not None and b["beats"] < b["meter"]):
            continue
        out.append(b)
    return out


def all_bar_beats(lines):
    return [(b["bar"], b["beats"], b["meter"]) for b in score_bars(lines)]


def bad_bars(lines):
    """含末小节在内，所有印出来与拍号不符的小节（末小节按惯例可不满）。"""
    return [(b["bar"], b["beats"], b["meter"], b["last"])
            for b in score_bars(lines)
            if b["beats"] is not None
            and abs(b["beats"] - b["meter"]) > 0.01
            and abs(b.get("beats_alt", 0.0) - b["meter"]) > 0.01]


def fixtures_with_edge():
    """顶层 130 份 + `EDGE_FIXTURES` 登记的那几份：返回 [(完整路径, 名字)]。

    名字取 basename：两张登记表（上界表 / edge 表）都按名字作键，而读文件
    必须用带 `edge/` 前缀的路径。顶层与 edge 目前没有重名，这里仍逐项校验
    （`coverage_errors` 里那条）——将来真撞名时要立刻报出来，而不是让后一份
    静默覆盖前一份的上界。
    """
    items = [(p, os.path.basename(p))
             for p in sorted(glob.glob(os.path.join(FIX, "*.mid")))]
    seen = {name for _p, name in items}
    for name in EDGE_FIXTURES:
        items.append((os.path.join(FIX, "edge", name), name))
        if name in seen:
            continue
        seen.add(name)
    return items


def render_lines(exe, mid, td, tag):
    out = os.path.join(td, tag + ".txt")
    subprocess.run([exe, mid, "--output", out], capture_output=True,
                   timeout=120, check=True)
    return open(out, encoding="utf-8", errors="replace").read().splitlines()


def score_tokens(lines):
    """把谱面行拆成 token 序列，'|' 作为小节边界一并保留。"""
    toks = []
    seen_track = False
    for l in lines:
        if re.search(r"^\[[^\]]*\] \(\d+ 音符", l):
            seen_track = True
            continue
        if seen_track and "|" in l:
            toks.extend(l.split())
    return toks


def is_rest_token(tok):
    return bool(re.match(r"^(0|-)[^\s]*$", tok))


def rest_insert_only(old_lines, new_lines):
    """结构性约束：新版只在旧版里插入休止符/续写 token，不删不改任何旧 token。

    返回 (ok, 说明)。修「休止符按最近档记」只会把 `0. 4=` 变成
    `0. -= 4=`，正是纯插入；任何音符 token 的增删改都说明修错了地方。
    """
    a, b = score_tokens(old_lines), score_tokens(new_lines)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    inserted = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag != "insert":
            return False, "出现删除或替换: %s %r -> %r" % (tag, a[i1:i2], b[j1:j2])
        inserted.extend(b[j1:j2])
    if not inserted:
        return False, "没有插入任何休止续写 token"
    bad = [t for t in inserted if not is_rest_token(t)]
    if bad:
        return False, "插入了非休止 token: %r" % bad[:4]
    return True, "插入 %d 个休止续写 token: %s" % (len(inserted), " ".join(inserted))


def audit_synthetic(exe):
    """磁盘语料里没有的拍号形状：整小节休止落不进任何一档时值（v1.277.0）。

    130 份素材的拍号只有 2/4 / 3/4 / 4/4 / 6/8 这几类，整小节休止正好是
    1 / 1.5 / 2 / 3 拍，全在档位表里；「5/8 空小节 = 2.5 拍」这种形状一份
    都没有，于是 `0 - -_`（2 + 0.5）与 `0 -`（2 拍）的差别从来没被拍数守恒
    判据量过——语料没形状就是判据盲区（#79）。这里在内存里造一份 5/8、
    第 2 小节全空，要求它读 2.5 拍，与磁盘语料无关。

    返回 (不守恒项, 核过小节数)；项的形状与 audit_fixtures 一致，都是
    `(名字, 小节号, 印出拍数, 拍号, 谱面片段)`。
    """
    name = "build_empty_bar_span_rest(内存生成)"
    try:
        data = make_fixture.build_empty_bar_span_rest()
    except Exception as exc:            # 生成器坏了不许静默跳过（#28）
        return [(name, 0, 0.0, 0.0, "构造失败：%r" % (exc,))], 0
    try:
        with tempfile.TemporaryDirectory() as td:
            mid = os.path.join(td, "span_rest.mid")
            with open(mid, "wb") as f:
                f.write(data)
            lines = render_lines(exe, mid, td, "syn")
    except Exception as exc:            # CLI 不存在 / 渲染失败：报未核，不许崩栈
        return [(name, 0, 0.0, 0.0, "渲染失败：%r" % (exc,))], 0
    sb = score_bars(lines)
    if not sb:
        return [(name, 0, 0.0, 0.0, "渲染出 0 个小节")], 0
    bad = [(name, b["bar"], b["beats"], b["meter"], b["text"][:46])
           for b in violations(lines)]
    return bad, len(sb)


def audit_fixtures(exe):
    """返回 (不守恒项, 核过素材数, 核过小节数, 渲染出零小节的素材名, 实测量)。

    v1.229：旧版只回 bad 列表。素材目录为空、或 CLI 把谱渲染成 0 行 /
    只有页眉没有谱行时，violations() 对 0 小节返回 []，于是「全部 fixture
    0 处不守恒」照印——#33 那种不带宾语的结论，同时容得下「130 份都核过」
    与「一份都没核到」。三个实测量必须与 bad 一起返回，报告才说得出核过几个。

    v1.254.0：实测量再加一格 `edge`——`edge/` 子目录里登记的那几份单独计数。
    顶层与 edge 是两套语料（make_fixture.py 的注释），混成一个数说不清
    「130 份里有几份是边界的」；而只报总数又会让人以为 edge 也被扫了。
    """
    bad = []
    files = bars = edge_bars = 0
    empty = []
    edge = set(EDGE_FIXTURES)
    for p, name in fixtures_with_edge():
        if not os.path.exists(p):
            # 登记表写了个不存在的名字：直接 `continue`，不调 CLI。
            # 调了会抛 CalledProcessError、整份脚本崩成 traceback，读者
            # 只看到栈、看不到「哪一份没核」。名单完整性由 coverage_errors
            # 单独报（它读同一张登记表），两处职责分开（v1.254.0 负向验证
            # 实测：清空登记表 / 改错名字 / 上界改 0 三种注入各有各的话）。
            continue
        with tempfile.TemporaryDirectory() as td:
            lines = render_lines(exe, p, td, "new")
        sb = score_bars(lines)
        if not sb:
            empty.append(name)
            continue
        files += 1
        bars += len(sb)
        if name in edge:
            edge_bars += len(sb)
        tol = OFFGRID_FIXTURES.get(name, 0.0)
        for b in violations(lines, tol):
            bad.append((name, b["bar"], b["beats"], b["meter"],
                        b["text"][:46]))
    syn_bad, syn_bars = audit_synthetic(exe)
    bad.extend(syn_bad)
    return bad, files, bars, empty, edge_bars, syn_bars


def coverage_errors(files, bars, empty, edge_bars=None):
    """0 样本不是通过：没素材 / 没小节 / 有素材渲染成空谱都单独报。

    v1.254.0：再加一层——`EDGE_FIXTURES` 里登记的名字必须**真的读得到**。
    登记了名字、`glob` 却读不到（改名 / 移走 / 目录写错），本判据就会静默
    少核一份，而报告照样印「0 处不守恒」。这正是 #47 那条：docstring 里写的
    覆盖面不算覆盖，得证明它真扫到了。`edge_bars` 传 None 表示「只核名单」
    （结构性零回归那条路径不统计 edge 小节数）。
    """
    errs = []
    if files == 0:
        errs.append("素材目录里没有可核的 .mid（0 份，本次未核）")
    if bars == 0:
        errs.append("没有核到任何小节（本次未核拍数守恒）")
    for name in empty[:20]:
        errs.append("%s 渲染出 0 个小节，本次未核" % name)
    if len(empty) > 20:
        errs.append("另有 %d 份素材渲染出 0 个小节，本次未核" % (len(empty) - 20))
    if not EDGE_FIXTURES:
        errs.append("edge 登记表是空的：边界素材一份都没进本判据（不是通过）")
    for name in EDGE_FIXTURES:
        p = os.path.join(FIX, "edge", name)
        if not os.path.exists(p):
            errs.append("edge 登记表里的 %s 不存在（%s）：这一份本次未核"
                        % (name, p))
        elif name in empty:
            errs.append("edge 登记表里的 %s 渲染出 0 个小节：这一份本次未核"
                        % name)
    if edge_bars is not None and EDGE_FIXTURES and edge_bars < MIN_EDGE_BARS:
        errs.append("edge 只核到 %d 个小节（下限 %d）：登记的素材没真读到，"
                    "不能据此说边界素材核过" % (edge_bars, MIN_EDGE_BARS))
    return errs


def structural_regress(old_exe, new_exe):
    changed, errors = [], []
    with tempfile.TemporaryDirectory() as td:
        line = regress_skip.note()
        if line:
            print(line)
        for p, name in fixtures_with_edge():
            if regress_skip.ignore(p):
                continue        # 本轮新增素材：旧版没有它，不算回归
            new_lines = render_lines(new_exe, p, td, "new")
            old_lines = render_lines(old_exe, p, td, "old")
            # 与全量审计同一口径：登记过的「记谱极限近似」素材按各自上界
            # 放行。v1.158 给 violations() 加了 lenient 参数后，全量审计
            # （line ~251）就带着 OFFGRID_FIXTURES 的上界调用，唯独这里的
            # 结构性回归漏传，导致基线跟自己比也报红（两个素材从 v1.160
            # 起撤出 NEW_FIXTURES 后暴露）。补上同一个 tol，不掩盖真实
            # 回归：任何素材的偏差超过登记上界仍会报出来。
            tol = OFFGRID_FIXTURES.get(name, 0.0)
            nv = violations(new_lines, tol)
            if nv:
                errors.append("%s: 新版仍有 %d 处非末小节拍数不守恒" % (name, len(nv)))
            if new_lines == old_lines:
                continue
            changed.append(name)
            ok, why = rest_insert_only(old_lines, new_lines)
            if not ok:
                errors.append("%s: %s" % (name, why))
            # 净效果必须是不守恒小节严格减少；末小节本来允许不满，所以
            # 比较的是「含末小节在内的全部小节」，而不是只看 violations。
            ob, nb = bad_bars(old_lines), bad_bars(new_lines)
            if not (len(nb) < len(ob) and all(x in ob for x in nb)):
                errors.append("%s: 不守恒小节没有严格减少 (旧 %d / 新 %d)"
                              % (name, len(ob), len(nb)))
    return changed, errors


def self_test():
    n = 0
    failed = []

    def ck(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            failed.append(msg)

    # bar_beats：基础时值、附点、延续线、和弦、三连音、休止续写
    cases = [
        ("1 2 3 4", 4.0), ("1_ 2_ 3_ 4_", 2.0), ("1. 2_ 3_ 4_", 3.0),
        ("1 - -", 3.0), ("0 - - -", 4.0), ("1= 0. -= 2= 0 -= 3_", 4.0),
        ("0. ", 1.5), ("-_.", 0.75), ("0%%", 0.125), ("1=.", 0.375),
        ("1,+3,+5,", 1.0), ("3(1 2 3 )", 1.0), ("[C] 1 2 [Am] 3 4", 4.0),
        ("(3)5 1 2 3", 4.0),
        ("(#1)2_. (#1)2_. (#1)2_. (#1)2_.", 3.0),  # 带升降号的倚音前缀
    ]
    for text, want in cases:
        got = bar_beats(text)
        ck(got is not None and abs(got - want) < 1e-6,
           "bar_beats(%r) = %r, 期望 %r" % (text, got, want))
    ck(bar_beats("1?? 2") is None, "无法识别的 token 必须返回 None")

    # parse_meters：基础拍号、变拍号、弱起
    base, ch, pickup, has = parse_meters(["拍号=3/4"])
    ck(base == 3.0 and not ch and not has, "3/4 基础拍号")
    base, ch, pickup, has = parse_meters(["4/4 -> 3/4(第3小节)"])
    ck(base == 4.0 and ch == {3: 3.0}, "变拍号表解析")
    base, ch, pickup, has = parse_meters(["弱起 2 拍"])
    ck(has and pickup == 2.0, "弱起拍数解析")

    # rest_insert_only：只允许插入休止续写 token
    head = ["[Vocal] (7 音符)"]
    ok, _ = rest_insert_only(head + ["3= 0. 4= 0 5_  |"],
                             head + ["3= 0. -= 4= 0 -= 5_  |"])
    ck(ok, "纯插入休止续写 token 应通过")
    ok, _ = rest_insert_only(head + ["1 2 3 4  |"], head + ["1 2 3 4 5  |"])
    ck(not ok, "插入音符 token 应拒绝")
    ok, _ = rest_insert_only(head + ["1 2 3 4  |"], head + ["1 2 4  |"])
    ck(not ok, "删除旧 token 应拒绝")
    ok, _ = rest_insert_only(head + ["1 2 3 4  |"], head + ["1 2 3 5  |"])
    ck(not ok, "替换旧 token 应拒绝")
    ok, _ = rest_insert_only(head + ["1 2 3 4  |"], head + ["1 2 3 4  |"])
    ck(not ok, "没有插入任何 token 应拒绝")

    # score_bars / violations：末小节豁免、非末小节必须守恒
    lines = ["拍号=4/4", "[Vocal] (7 音符)", "1 2 3 4  |", "1 2 3  |"]
    bars = score_bars(lines)
    ck(len(bars) == 2 and bars[0]["bar"] == 1 and bars[1]["last"],
       "score_bars 小节编号与末小节标记")
    ck(violations(lines) == [], "末小节短一拍按惯例豁免")
    lines2 = ["拍号=4/4", "[Vocal] (7 音符)", "1 2 3  |", "1 2 3 4  |"]
    ck(len(violations(lines2)) == 1, "非末小节不守恒必须被抓到")
    # v1.134.0：变拍号截断小节。第 2 小节只有 2 拍（4/4），紧跟着第 3 小节
    # 换成 6/8 —— 这是 barGridOf 有意截断的结果，豁免；但同样短的第 4 小节
    # 后面没换拍号，照样算错。
    lines3 = ["拍号=4/4", "4/4 -> 6/8(第3小节)", "[Vocal] (9 音符)",
              "1 2 3 4  |", "1 2  |", "[6/8] 1 2 3  |"]
    ck(violations(lines3) == [], "变拍号截断小节按设计豁免")
    lines4 = lines3 + ["1 2  |", "1 2 3  |"]
    ck(len(violations(lines4)) == 1, "不换拍号处的短小节仍必须被抓到")

    # v1.229：通过行必须绑实测量。0 素材 / 0 小节 / 有素材渲染成空谱
    # 是三种「没核到」，不能与「核过且 0 处不守恒」共用一句通过。
    ck(coverage_errors(0, 0, []), "零素材目录必须报未核，不能印通过")
    ck(coverage_errors(130, 785, []) == [], "有素材有小节时无覆盖错误")
    ce = coverage_errors(129, 785, ["x.mid"])
    ck(any("x.mid" in e for e in ce), "渲染成空谱的素材逐名报未核")
    head_only = ["1=C 4/4", "[X] (8 音符)"]
    ck(score_bars(head_only) == [] and violations(head_only) == [],
       "只有页眉的 0 小节谱读不出小节（覆盖判据必须靠实测量拦）")
    old_fix, old_render = FIX, render_lines
    old_edge = EDGE_FIXTURES
    try:
        with tempfile.TemporaryDirectory() as td:
            open(os.path.join(td, "empty.mid"), "wb").close()
            globals()["FIX"] = td
            globals()["EDGE_FIXTURES"] = ()      # 这一段只测「空渲染」
            globals()["render_lines"] = lambda exe, mid, t, tag: []
            (bad_e, files_e, bars_e, empty_e, _edge_e,
             _syn_e) = audit_fixtures("unused")
            ck(files_e == 0 and bars_e == 0 and empty_e == ["empty.mid"],
               "空渲染计入未核覆盖，不当成通过")
            ck(bool(coverage_errors(files_e, bars_e, empty_e)),
               "空渲染的 coverage_errors 必须报错")
    finally:
        globals()["FIX"] = old_fix
        globals()["EDGE_FIXTURES"] = old_edge
        globals()["render_lines"] = old_render

    # v1.254.0：edge/ 里能渲染的那份边界素材也要进本判据。
    #
    # 为什么单独立这一段：素材清单以前是 `glob(FIX/*.mid)`，`edge/` 子目录
    # 整块被静默跳过——`grace_bend_after.mid` 的拍数守恒从来没被这条判据
    # 核过（#31：跳过通道会吃满全量）。现在逐个登记，并由自测钉住三件事：
    # 登记的名字真的读得到、上界真的放行、上界**不是随便写的宽值**。
    items = fixtures_with_edge()
    names_all = [n for _p, n in items]
    ck(EDGE_FIXTURES and all(n in names_all for n in EDGE_FIXTURES),
       "edge 登记表里的每一份都要真的进素材清单")
    ck(any(p.replace("\\", "/").endswith("/edge/" + n)
           for p, n in items if n in EDGE_FIXTURES[:1]),
       "edge 素材的路径必须带 edge/ 前缀（否则读到的是顶层同名文件）")
    ck(len(names_all) == len(set(names_all)), "素材清单不许重名")
    for nm in EDGE_FIXTURES:
        ck(os.path.exists(os.path.join(FIX, "edge", nm)),
           "登记的 edge 素材必须真的存在：%s" % nm)
    for nm in OFFGRID_FIXTURES:
        ck(os.path.exists(os.path.join(FIX, nm))
           or os.path.exists(os.path.join(FIX, "edge", nm)),
           "上界表里的名字必须对应真实素材：%s" % nm)
    ck(bool(coverage_errors(130, 785, [], 0)),
       "edge 一份小节都没核到时必须报未核")
    ck(coverage_errors(130, 785, [], MIN_EDGE_BARS) == [],
       "edge 核够下限时不该报错")
    ck(any(EDGE_FIXTURES[0] in e
           for e in coverage_errors(130, 785, [EDGE_FIXTURES[0]], 0)),
       "登记的 edge 素材渲染成空谱要单独报未核")
    # 登记了不存在的名字：audit 不许崩（负向验证实测过一次 traceback），
    # 必须由 coverage_errors 报「不存在」。
    try:
        with tempfile.TemporaryDirectory() as td2:
            old_f2, old_e2 = FIX, EDGE_FIXTURES
            globals()["FIX"] = td2
            globals()["EDGE_FIXTURES"] = ("nope.mid",)
            try:
                _b, f2, _n2, e2, edge2, _syn2 = audit_fixtures("unused")
                ck(f2 == 0 and e2 == [], "不存在的登记名不进「渲染成空」那一桶")
                ck(any("nope.mid" in e and "不存在" in e
                       for e in coverage_errors(f2, _n2, e2, edge2)),
                   "不存在的登记名必须报「不存在」，不许静默或崩栈")
            finally:
                globals()["FIX"] = old_f2
                globals()["EDGE_FIXTURES"] = old_e2
    except Exception as exc:      # 崩了就是判据没拦住，直接记失败
        ck(False, "登记不存在的名字不许抛异常：%s: %s"
           % (type(exc).__name__, exc))

    # 上界语义：0.0 报红、0.2 仍报红（紧）、0.25 放行（正好）。三条一起
    # 才能说明登记值不是「写个大数糊过去」（#49：收紧判据先量样本）。
    glines = ["1=C 大调    4/4    ♩=120    声部：Mel·钢琴", "[Mel] (8 音符)",
              "(2)2 0_. #4 5  |", "6 7 #1' 2'  |"]
    ck(len(violations(glines, 0.0)) == 1,
       "edge 素材不带上界时那 0.25 拍必须被抓到")
    ck(len(violations(glines, 0.2)) == 1,
       "上界比实测小一点仍要报红——登记值不许糊过去")
    ck(violations(glines, 0.25) == [],
       "上界正好等于实测偏差时放行")
    ck(len(violations(glines, 0.30)) == 0 and len(violations(glines, 0.0)) == 1,
       "上界只放宽这一份的已知偏差，不放宽别的")

    print("check_bar_beats self-test: %d 项，%d 失败" % (n, len(failed)))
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
    if "--regress" in args:
        old_exe = args[args.index("--regress") + 1]
        changed, errors = structural_regress(old_exe, exe)
        print("结构性零回归：%d 份素材的文本谱按预期变化（仅插入休止续写）"
              % len(changed))
        for c in changed:
            print("  ", c)
        for e in errors:
            print("  [FAIL]", e)
        return 0 if not errors else 1
    if not os.path.exists(exe):
        print("找不到 CLI：", exe)
        return 2
    bad, files, bars, empty, edge_bars, syn_bars = audit_fixtures(exe)
    errs = coverage_errors(files, bars, empty, edge_bars)
    if syn_bars == 0:
        errs.append("合成样本（5/8 空小节）一个小节都没核到，本次未核那条路径")
    if bad or errs:
        for e in errs:
            print("  [FAIL]", e)
        if bad:
            print("文本谱拍数不守恒：%d 处（核过 %d 份 / %d 小节）"
                  % (len(bad), files, bars))
            for name, bar, beats, meter, text in bad[:20]:
                print("  %s 第%d小节 印出 %s 拍 / 拍号 %s: %s" %
                      (name, bar, beats, meter, text))
        return 1
    print("文本谱拍数守恒：核过 %d 份素材 / %d 小节（其中 edge/ %d 份 %d 小节）"
          " + 合成样本 %d 小节，0 处不守恒"
          % (files, bars, len(EDGE_FIXTURES), edge_bars, syn_bars))
    return 0


if __name__ == "__main__":
    sys.exit(main())
