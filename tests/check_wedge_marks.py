#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""渐强渐弱楔形三端对账：文本谱的 `[cresc.]` / `[dim.]`、MusicXML 的
`<wedge type="crescendo|diminuendo">`、HTML 的 `.wedge` 必须是同一批记号、
同一个方向，并且页眉声明「渐强 N · 渐弱 M」与实印对得上。

为什么需要这条判据（v1.268.0）：

  * 记号家族里力度、和弦、演奏法各有三端对账守卫（`check_dyn_marks /
    check_chord_marks / check_artic_marks`），**唯独楔形没有**——wedge 只有
    `check_xml_staff.py` 的「起止同谱表」内部判据，那是一条 XML 单端的
    语义检查，看不见三端是否同批。`grep -rn 'wedge' tests/` 此前只命中
    staff 脚本与 smoke 里的点状断言（#76：三端里唯一没被数过的那种东西）。
  * 楔形是最容易回归的记号族：CHANGELOG 里 v1.40（通道归属）、v1.43（三端
    口径）、v1.45（同轨 voice）、v1.70（跨谱表 hairpin）连续修过四次真缺陷，
    每一次都是「某端整条消失」。这条判据把已经修好的口径固化成守卫。

判据（逐素材）：

  A 三端方向同批：文本 {cresc,dim} 多重集 == XML == HTML。任何一端多一个、
    少一个、方向翻一个都报（楔形 `stop` 不算方向记号：三端对停点的表达
    不同——文本/HTML 不印停点、XML 印 `<wedge type="stop">`——停点的
    谱表归属由 `check_xml_staff.py` 另守，不在这里硬比，#64）。
  B 有楔形的小节数一致：文本按 `|` 段序、XML 按 measure 各自数「至少含一个
    方向记号的小节」，两者必须相等。不比小节号——打印折行与音乐小节不是
    一回事，按号比会把口径差异报成缺陷（取证时证实 #76）。
  C 页眉声明与实印：页眉「渐强 N」「渐弱 M」字段存在 **当且仅当** 谱面印出
    对应方向的记号，且 N/M 恰好等于该方向的三端实印数。楔形没有力度那种
    「crescendo 中间档」混淆，实测声明数 == 实印数（`dyn_channels.mid`
    1==1、`voice_trio.mid` 2/1==2/1），所以钉相等而非只钉「有⇔有」（#70）。
  D 覆盖率：核过作品数、带楔形素材数、方向记号总数、各路径样例数都够，
    不许在零样本上冒充通过（#28 / #32）。

  E 关得掉：`--no-dynamics` 时三端方向记号清零、页眉不再声明楔形。
  F 路径一致：`--pickup 1` / `--transpose +2` / `--track 1` 三端仍同批
    （选项改变分节与选轨，是记号最容易分叉的三条路）。

用法：
    python tests/check_wedge_marks.py [--exe PATH] [--fixture NAME]
    python tests/check_wedge_marks.py --self-test

不依赖第三方库；失败返回非 0，可直接用于 CI。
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
EDGE = os.path.join(ROOT, "tests", "fixtures", "edge")

# 方向名：独立一份词表（#27 同口径独立实现）。HTML 用小写英文词，
# 文本谱用 `[cresc.]` / `[dim.]`，XML 用 type 属性，归一到 cresc / dim。
DIRECTIONS = ("cresc", "dim")

RE_TRACK_HEAD = re.compile(r"^\[[^\]]+\] \(\d+ 音符\)")
RE_TEXT_WEDGE = re.compile(r"\[(cresc|dim)\.\]")
RE_XML_MEASURE = re.compile(r"<measure\b.*?</measure>", re.S)
RE_XML_WEDGE = re.compile(r'<wedge type="(crescendo|diminuendo)"')
RE_HTML_WEDGE = re.compile(r"class='wedge'>(cresc|dim)\.")
RE_HTML_BODY = re.compile(r"<body")
RE_DECL_CREC = re.compile(r"渐强 (\d+)")
RE_DECL_DIM = re.compile(r"渐弱 (\d+)")

# 下限（按实测留余量；7 份素材 / 12 个方向记号 / 三路各 7 份）。
MIN_PIECES = 128      # 与力度守卫一致：130 + edge/ 里能出谱的
MIN_WEDGE_PIECES = 5  # 带楔形的素材数下界，实测 7
MIN_MARKS = 10        # 方向记号总数下界，实测 12
MIN_BARS = 6          # 含楔形的小节数下界（两路合计），实测见通过行
MIN_NEG = 2           # --no-dynamics 负向例数
MIN_PATH_CASES = 12   # 三路合计带楔形样例数下界（三路各 7 = 21）
MIN_TAIL_CASES = 1    # 曲尾之后的 CC11 楔形样本（v1.283.0）

PATHS = (("--pickup", "1"), ("--transpose", "+2"), ("--track", "1"))


def norm_xml(name):
    return {"crescendo": "cresc", "diminuendo": "dim"}[name]


# ---------------------------------------------------------------- 文本谱 ----

def text_wedges(s):
    """文本谱 → (Counter{段序: 记号数}, Counter{方向: 个数}, 页眉声明或 None)。

    轨段落头 `[Vocal] (14 音符)` 起新轨，段序从 0 重新数；行内的 `|`
    一个小节结束。累计 `|` 而不是数行——打印折行与音乐小节无关（#76）。
    """
    per_bar = Counter()
    dirs = Counter()
    seg_i = 0
    for line in s.splitlines():
        if RE_TRACK_HEAD.match(line):
            seg_i = 0
            continue
        if "|" not in line:
            continue
        segs = line.split("|")
        for i, seg in enumerate(segs):
            for name in RE_TEXT_WEDGE.findall(seg):
                per_bar[seg_i] += 1
                dirs[name] += 1
            if i != len(segs) - 1:
                seg_i += 1
    return per_bar, dirs, text_header_wedge(s)


def text_header_wedge(s):
    """页眉的楔形声明 (渐强 N, 渐弱 M)；没有字段时对应项为 None。"""
    for line in s.splitlines():
        if line.startswith("1="):
            a = RE_DECL_CREC.search(line)
            b = RE_DECL_DIM.search(line)
            return (int(a.group(1)) if a else None,
                    int(b.group(1)) if b else None)
    return None


# --------------------------------------------------------------- MusicXML ---

def xml_wedges(s):
    """MusicXML → (Counter{measure 序: 记号数}, Counter{方向: 个数})。

    各 part 从 0 数 measure，按序号聚合（聚合而非分 part：文本谱的「轨」与
    MusicXML 的「part」不是同一件事，见 check_dyn_marks 的同款说明）。
    同一小节里多条楔形（`dyn_channels.mid` 的 dim + cresc）都算进该小节。
    """
    per_bar = Counter()
    dirs = Counter()
    for part in re.findall(r"<part\b.*?</part>", s, re.S):
        for bi, meas in enumerate(RE_XML_MEASURE.findall(part)):
            for name in RE_XML_WEDGE.findall(meas):
                dirs[norm_xml(name)] += 1
                per_bar[bi] += 1
    return per_bar, dirs


# ------------------------------------------------------------------- HTML ---

def html_wedges(s):
    """HTML → Counter{方向: 个数}。只数 <body> 之后（CSS 里有 .wedge 规则）。"""
    i = RE_HTML_BODY.search(s)
    body = s[i.start():] if i else s
    dirs = Counter()
    for name in RE_HTML_WEDGE.findall(body):
        dirs[name] += 1
    return dirs


# ---------------------------------------------------------------- 判据本体 ---

def dirs_of(counter):
    return Counter({d: counter.get(d, 0) for d in DIRECTIONS})


def dir_errors(label, td, xd, hd):
    """A：三端方向同批。"""
    t, x, h = dirs_of(td), dirs_of(xd), dirs_of(hd)
    if t == x == h:
        return []
    return ["%s：三端楔形不同批——文本 %s / XML %s / HTML %s"
            % (label, dict(t), dict(x), dict(h))]


def bar_errors(label, tb, xb):
    """B：含楔形的小节数一致（不比小节号，见模块说明）。"""
    nb_t = len([k for k, v in tb.items() if v])
    nb_x = len([k for k, v in xb.items() if v])
    if nb_t == nb_x:
        return []
    return ["%s：含楔形的小节数对不上——文本 %d / XML %d（小节号口径不同，"
            "只比个数）" % (label, nb_t, nb_x)]


def declare_errors(label, declared, printed):
    """C：页眉声明数 == 三端实印方向数（楔形可以钉相等）。

    declared = (渐强 N 或 None, 渐弱 M 或 None)；None 表示字段没写。
    字段写了但 N=0 也是一种声明：谱面若印了该方向的楔形，就矛盾。
    """
    n_decl_c, n_decl_d = declared
    errs = []
    for d, n_decl, decl_name in (("cresc", n_decl_c, "渐强"),
                                 ("dim", n_decl_d, "渐弱")):
        n_print = printed.get(d, 0)
        if n_decl is None:
            if n_print:
                errs.append("%s：谱面印了 %d 处「%s」楔形，页眉却没有"
                            "「%s N」声明" % (label, n_print, d, decl_name))
        elif n_decl != n_print:
            errs.append("%s：页眉「%s %d」与实印 %d 不符"
                        % (label, decl_name, n_decl, n_print))
    return errs


def coverage_errors(st):
    """D：覆盖不足 = 未核，不许冒充通过（#28 / #32）。"""
    out = []
    for key, lo in (("pieces", MIN_PIECES), ("wedge_pieces", MIN_WEDGE_PIECES),
                    ("marks", MIN_MARKS), ("bars", MIN_BARS),
                    ("neg_cases", MIN_NEG), ("path_cases", MIN_PATH_CASES),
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
    st = {"pieces": 0, "wedge_pieces": 0, "marks": 0, "bars": 0,
          "neg_cases": 0, "path_cases": 0, "tail_cases": 0, "rejected": []}
    files = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    if only:
        files = [os.path.join(FIX, only)]
    else:
        files += sorted(glob.glob(os.path.join(EDGE, "*.mid")))

    wedge_files = []
    with tempfile.TemporaryDirectory() as td:
        for mid in files:
            name = os.path.basename(mid)
            r, p, h, x = run(exe, mid, td)
            if r.returncode != 0:
                st["rejected"].append((name, r.returncode))
                continue
            st["pieces"] += 1
            ts, xs, hs = read(p), read(x), read(h)
            tb, td_dirs, decl = text_wedges(ts)
            xb, xd = xml_wedges(xs)
            hd = html_wedges(hs)
            if sum(td_dirs.values()) or sum(xd.values()) or sum(hd.values()):
                st["wedge_pieces"] += 1
                wedge_files.append(mid)
            st["marks"] += sum(td_dirs.values())
            st["bars"] += len([k for k, v in tb.items() if v])
            errs.extend(dir_errors(name, td_dirs, xd, hd))
            errs.extend(bar_errors(name, tb, xb))
            errs.extend(declare_errors(name, decl, td_dirs))

        # E：关得掉 —— 至少两份真带楔形的素材上三端清零。
        for mid in wedge_files[:2]:
            name = os.path.basename(mid)
            r, p, h, x = run(exe, mid, td, ["--no-dynamics"])
            if r.returncode != 0:
                errs.append("%s [--no-dynamics]：退出码 %d" % (name,
                                                              r.returncode))
                continue
            st["neg_cases"] += 1
            ts, xs, hs = read(p), read(x), read(h)
            left = (sum(text_wedges(ts)[1].values()) +
                    sum(xml_wedges(xs)[1].values()) +
                    sum(html_wedges(hs).values()))
            if left:
                errs.append("%s [--no-dynamics]：三端还剩 %d 个楔形记号"
                            % (name, left))
            decl = text_header_wedge(ts)
            if decl != (None, None):
                errs.append("%s [--no-dynamics]：页眉仍在声明楔形 %r"
                            % (name, decl))

        # F：三条选项路 —— 三端仍须同批。
        for opt in PATHS:
            for mid in wedge_files:
                r, p, h, x = run(exe, mid, td, opt)
                if r.returncode != 0:
                    continue
                ts, xs, hs = read(p), read(x), read(h)
                _, td_dirs, _ = text_wedges(ts)
                _, xd = xml_wedges(xs)
                hd = html_wedges(hs)
                if not (sum(td_dirs.values()) or sum(xd.values()) or
                        sum(hd.values())):
                    continue
                st["path_cases"] += 1
                tag = "%s [%s %s]" % (os.path.basename(mid), opt[0], opt[1])
                errs.extend(dir_errors(tag, td_dirs, xd, hd))

        # G：曲尾之后的 CC11 楔形不进声明（v1.283.0）。只有第 1 小节有音，
        # CC11 渐强三连点全在 tick 1920 之后：三端谱面一个楔形都没有，旧版
        # 页眉却写「力度 3 · 渐强 1」。
        sys.path.insert(0, FIX)
        import make_fixture
        tail = os.path.join(td, "tail_marks.mid")
        with open(tail, "wb") as f:
            f.write(make_fixture.build_tail_marks())
        r, p, h, x = run(exe, tail, td)
        if r.returncode != 0:
            errs.append("tail_marks.mid：退出码 %d（样本必须能出谱）"
                        % r.returncode)
        else:
            st["tail_cases"] = 1
            ts, xs, hs = read(p), read(x), read(h)
            _, td_dirs, decl = text_wedges(ts)
            _, xd = xml_wedges(xs)
            hd = html_wedges(hs)
            tag = "tail_marks.mid"
            errs.extend(dir_errors(tag, td_dirs, xd, hd))
            errs.extend(declare_errors(tag, decl, td_dirs))
            if decl != (None, None):
                errs.append("%s：页眉仍声明曲尾之后的楔形 %r" % (tag, decl))

    if only:
        print("--fixture 单份模式：只核这一份，覆盖面下限不参与（CI 走全量）")
    else:
        errs.extend(coverage_errors(st))
    print("核过 %d 份作品：其中 %d 份带楔形，数到 %d 个方向记号、"
          "含楔形小节 %d 个" % (st["pieces"], st["wedge_pieces"],
                             st["marks"], st["bars"]))
    print("按设计不出谱（rc≠0，不是缺陷）：%d 份%s"
          % (len(st["rejected"]),
             "".join(" %s(rc=%d)" % r for r in st["rejected"])))
    print("负向 --no-dynamics：%d 例三端清零；选项路：%d 例三端仍同批；"
          "尾后样本：%d 例" % (st["neg_cases"], st["path_cases"],
                              st["tail_cases"]))
    if errs:
        for e in errs:
            print("  [FAIL] " + e)
        print("楔形记号三端对账：%d 处问题（核过 %d 份）"
              % (len(errs), st["pieces"]))
        return 1
    print("楔形记号三端对账：A 三端方向同批 / B 含楔形小节数 / C 声明与实印"
          " / D 覆盖 / E 关得掉 / F 路径一致，全部通过")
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

    # 文本谱解析：段序按 `|` 累计、轨段落头重置、段名/和弦不是楔形。
    t1 = ("[Vocal] (2 音符)\n[Intro] [cresc.] 1 2 3 4  |\n[dim.] 5 6 7 1'  |\n"
          "[Piano] (1 音符)\n[C] [cresc.] 1,+3,+5 - - -  |\n")
    tb1, td1, _ = text_wedges(t1)
    ck(tb1 == Counter({0: 2, 1: 1}),
       "两条轨各自从第 0 段起、按段序聚合：%r" % (tb1,))
    ck(td1 == Counter({"cresc": 2, "dim": 1}),
       "楔形方向应按条数读出（段名/和弦不算）：%r" % (td1,))

    # 页眉声明。
    ck(text_header_wedge("1=C 大调  4/4  ♩=120  力度 11 · 渐强 1 · 渐弱 1\n")
       == (1, 1), "带力度字段时也要读出渐强/渐弱")
    ck(text_header_wedge("1=C 大调  4/4  ♩=120  力度 3\n") == (None, None),
       "没有楔形字段时返回 (None, None)")
    ck(text_header_wedge("1=C 大调  4/4  ♩=120  渐强 2\n") == (2, None),
       "只写渐强时渐弱为 None")

    # XML 解析：按 part 逐 measure 聚合，同小节多条都算。
    x1 = ('<part id="P1"><measure number="1"><direction><direction-type>'
          '<wedge type="diminuendo"/></direction-type></direction>'
          '<direction><direction-type><wedge type="crescendo"/>'
          '</direction-type></direction></measure></part>')
    xb1, xd1 = xml_wedges(x1)
    ck(xb1 == Counter({0: 2}), "同一小节两条楔形都算进该小节：%r" % (xb1,))
    ck(xd1 == Counter({"cresc": 1, "dim": 1}), "XML 方向归一后读出：%r" % (xd1,))

    # HTML 解析：样式表不算。
    h1 = ("<style>.wedge{color:#999}</style><body>"
          "<span class='wedge'>cresc.</span><span class='wedge'>dim.</span>"
          "</body>")
    ck(html_wedges(h1) == Counter({"cresc": 1, "dim": 1}),
       "HTML 只读 body 内的楔形：%r" % (html_wedges(h1),))

    # A：方向不同批要报（含方向翻转）。
    ck(dir_errors("t", {"cresc": 1}, {"cresc": 1}, {"cresc": 1}) == [],
       "三端同批不许报")
    ck(dir_errors("t", {"cresc": 1}, {"cresc": 1}, {"dim": 1}) != [],
       "HTML 方向翻转必须报")
    ck(dir_errors("t", {"cresc": 1}, {"cresc": 1, "dim": 1},
                  {"cresc": 1}) != [], "XML 多一条必须报")

    # B：小节数对不上要报。
    ck(bar_errors("t", Counter({0: 1}), Counter({0: 1})) == [],
       "小节数相同不许报")
    ck(bar_errors("t", Counter({0: 1, 1: 1}), Counter({0: 1})) != [],
       "文本多一个含楔形小节必须报")

    # C：声明与实印。
    ck(declare_errors("t", (1, 1), {"cresc": 1, "dim": 1}) == [],
       "声明数 == 实印数不许报")
    ck(declare_errors("t", (2, 1), {"cresc": 1, "dim": 1}) != [],
       "声明多于实印必须报")
    ck(declare_errors("t", (None, None), {"cresc": 1}) != [],
       "有楔形却没声明必须报")
    ck(declare_errors("t", (None, None), {}) == [],
       "双空不算缺陷（#30）")
    ck(declare_errors("t", (1, None), {}) != [],
       "尾后楔形被页眉声明成 1、实印 0 必须报")

    # D：覆盖不足要报未核。
    full = {"pieces": MIN_PIECES, "wedge_pieces": MIN_WEDGE_PIECES,
            "marks": MIN_MARKS, "bars": MIN_BARS, "neg_cases": MIN_NEG,
            "path_cases": MIN_PATH_CASES, "tail_cases": MIN_TAIL_CASES}
    ck(coverage_errors(full) == [], "齐备时不许报未核")
    for key in full:
        broke = dict(full)
        broke[key] = 0
        ck(coverage_errors(broke) != [], "%s=0 必须报未核" % key)

    print("check_wedge_marks self-test: %d 项，%d 失败" % (n, len(failed)))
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
