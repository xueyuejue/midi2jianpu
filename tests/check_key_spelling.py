#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""调名自洽校验：用户写的调名、谱面页眉的「1=X」、MusicXML 的 <fifths>
必须说的是同一个调。

为什么需要这条判据：v1.260 及以前三条判据各自都绿，可它们互相矛盾——

  * `--key C#` 印出「1=Db 大调」，用户的 C# 大调（七个升号）变成了 Db（五降）；
  * `--key Ebm` 页眉写「1=Gb」（六降，Eb 小调的关系大调），`<fifths>` 却写 -3
    （三个降号 = c 小调）——MuseScore 打开整首挂临时记号；
  * `--key A#m` 连根音名都被换掉，印成「Bb小调」。

跨端守卫看不见这些：CLI 与网页只要一起错，逐字节比对仍然全等。所以这里
不比两端，而是拿三条各自独立的尺子量同一份产物：

  A 调号自洽：<fifths> 换算出的音级 == 该调的关系大调主音音级
    （五度圈 pc = (7*f) mod 12，表在脚本里手写，不引用被测代码）；
  B 页眉自洽：页眉「1=X」里的 X 音级 == A 的那个音级；
  C 字面自洽：页眉印的根音名 == 用户写的名字。

三条里 A、B 是「能不能读」，C 是「有没有把用户的话换掉」。D#/G#/A# 三个大调
要 9/8/10 个升号，记谱法里没有这种调号，按等音写作 Eb/Ab/Bb 是**设计**而不是
缺陷——它们登记在 ENHARMONIC_SPIN 里，登记项必须「只在 C 判据上失败」，
多一个、少一个都报红。

用法：
    python tests/check_key_spelling.py [--exe PATH] [--fixture NAME]
    python tests/check_key_spelling.py --self-test

不依赖第三方库；失败返回非 0，可直接用于 CI。
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

# 与 cli_args.hpp 的 names[] / flatNames[] 同集合，但这里手写一份：判据不许
# include 被测代码的表，否则表写错了两边一起错（#27 同口径独立实现）。
SHARP_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLAT_NAMES = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
NAME_PC = {}
for _i, _n in enumerate(SHARP_NAMES):
    NAME_PC[_n] = _i
for _i, _n in enumerate(FLAT_NAMES):
    NAME_PC.setdefault(_n, _i)

# 记谱法写不出来的那一侧：调号要多于七个升降号，或者本工具的调名表根本没有
# 那个字形（Cb/Fb）。这些写法按等音记谱，页眉印出来的根音名会与用户写的不同
# ——登记为设计边界，每条写明成因；登记项必须「只在 C 判据上失败」，
# 多一个、少一个都报红。
ENHARMONIC_SPIN = {
    "D#": "D# 大调九个升号，记谱法里没有这种调号 → 等音写作 Eb",
    "G#": "G# 大调八个升号 → 等音写作 Ab",
    "A#": "A# 大调十个升号 → 等音写作 Bb",
    "Dbm": "关系大调 Fb 八个降号 → 等音写作 C# 小调",
    "Gbm": "关系大调 Bbb 九个降号 → 等音写作 F# 小调",
    "Abm": "关系大调 Cb 七个降号，调名表没有 Cb 字形 → 等音写作 G# 小调",
}

MIN_SPELLINGS = 34      # 34 种写法（48 种组合去重后）
MIN_CHECKED = 34

HEADER_RE = re.compile(r"^1=([A-Ga-g][#b]?)")
FIFTHS_RE = re.compile(r"<fifths>(-?\d+)</fifths>")


def spellings():
    """全部 34 种 CLI 接受的写法：12 音级 × 大小调，两侧写法去重。"""
    out = []
    for base in (SHARP_NAMES, FLAT_NAMES):
        for n in base:
            for suffix in ("", "m"):
                s = n + suffix
                if s not in out:
                    out.append(s)
    return out


def split_spelling(s):
    """'Ebm' -> ('Eb', False, 3)；'C#' -> ('C#', True, 1)。"""
    is_major = not s.endswith("m")
    name = s if is_major else s[:-1]
    return name, is_major, NAME_PC[name]


def pc_of_fifths(f):
    """五度圈上 f 个升号对应的大调主音音级（独立换算，不问引擎）。"""
    return ((7 * f) % 12 + 12) % 12


def name_of_fifths(f):
    """<fifths> 这个调号「应该」印成哪个名字：降号侧取降号名，升号侧取升号名。

    只比音级不够：Gb(-6) 与 F#(+6) 音级相同，页眉印成 F# 时调号却写着 -6，
    谱面就会在一个六降的调里按升号记谱——同一侧才算一致。
    """
    pc = pc_of_fifths(f)
    return FLAT_NAMES[pc] if f < 0 else SHARP_NAMES[pc]


def judge(spelling, header, fifths):
    """返回问题清单：空列表 = 三条判据都过。header/fifths 允许为 None。"""
    name, is_major, root_pc = split_spelling(spelling)
    want_pc = (root_pc + (0 if is_major else 3)) % 12
    problems = []
    if fifths is None:
        problems.append("A: 没有 <fifths>")
    else:
        got_pc = pc_of_fifths(fifths)
        if got_pc != want_pc:
            problems.append("A: <fifths>%d 是 pc%d，这个调的关系大调是 pc%d"
                            % (fifths, got_pc, want_pc))
    m = HEADER_RE.match(header or "")
    if not m:
        problems.append("B: 页眉没有 1=X")
    elif fifths is not None:
        hname = m.group(1)
        want_name = name_of_fifths(fifths)
        if hname not in NAME_PC:
            problems.append("B: 页眉 1=%s 不是合法音名" % hname)
        elif hname != want_name:
            problems.append("B: 页眉 1=%s，而 <fifths>%d 是 %s 那一侧（应印 1=%s）"
                            % (hname, fifths, "降号" if fifths < 0 else "升号", want_name))
    # C 只问「根音名有没有被换掉」，与 A/B 是两件事
    if is_major:
        if not m or m.group(1) != name:
            problems.append("C: 写 %s 却印 %s" % (name, m.group(1) if m else "?"))
    else:
        want = "%s小调" % name
        got = (header or "")[:40]
        if want not in got:
            problems.append("C: 写 %s 却印 %s" % (want, got.strip() or "?"))
    return problems


def registry_errors(spins, results):
    """登记表防呆，双向判据。

    spins: {写法: 成因}；results: {写法: (problems, 判据字母集合)}，只含实测结果。
    """
    errs = []
    if not spins:
        errs.append("登记表为空：没有一个写法该被等音替换，这张表就该删掉")
    names = set(spellings())
    for s, why in spins.items():
        if s not in names:
            errs.append("登记表里的 %s 不是合法写法（拼错了？）" % s)
        if not (why or "").strip():
            errs.append("登记项 %s 没写成因——登记不写成因就是把真缺陷折进通过" % s)
    for s in spins:
        got = results.get(s)
        if got is None:
            errs.append("登记项 %s 没跑出结果，登记等于没登记" % s)
            continue
        problems, kinds = got
        if kinds != {"C"}:
            errs.append("登记项 %s 只该在 C（字面）上失败，实际失败 %s"
                        % (s, "、".join(sorted(kinds)) or "无"))
    for s, (problems, kinds) in sorted(results.items()):
        if "C" in kinds and s not in spins:
            errs.append("%s 的根音名被换掉了却没登记：%s（要么修，要么登记成因）"
                        % (s, "；".join(problems)))
    return errs


def run_cli(exe, fixture, spelling, outdir):
    txt = os.path.join(outdir, "k_%s.txt" % spelling.replace("#", "s"))
    xml = os.path.join(outdir, "k_%s.xml" % spelling.replace("#", "s"))
    for p in (txt, xml):
        if os.path.exists(p):
            os.remove(p)
    r = subprocess.run([exe, fixture, "--key", spelling,
                        "--output", txt, "--musicxml", xml],
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return None, None, "rc=%d %s" % (r.returncode,
                                         (r.stderr or r.stdout).strip()[:120])
    header = None
    if os.path.exists(txt):
        with open(txt, encoding="utf-8", errors="replace") as f:
            for line in f:
                if HEADER_RE.match(line):
                    header = line.rstrip("\r\n")
                    break
    fifths = None
    if os.path.exists(xml):
        with open(xml, encoding="utf-8", errors="replace") as f:
            m = FIFTHS_RE.search(f.read())
        if m:
            fifths = int(m.group(1))
    return header, fifths, None


def audit(exe, fixture):
    if not os.path.exists(exe):
        print("找不到 CLI：", exe)
        return 2
    if not os.path.exists(fixture):
        print("找不到素材：", fixture)
        return 2
    results, rejected, rows = {}, [], []
    with tempfile.TemporaryDirectory() as tmp:
        for s in spellings():
            header, fifths, err = run_cli(exe, fixture, s, tmp)
            if err is not None:
                rejected.append((s, err))
                rows.append((s, "-", "-", "CLI 拒绝：" + err, "skip"))
                continue
            problems = judge(s, header, fifths)
            kinds = {p.split(":")[0] for p in problems}
            results[s] = (problems, kinds)
            rows.append((s, header or "-", "-" if fifths is None else str(fifths),
                         "；".join(problems) or "-",
                         "FAIL" if problems else "OK"))

    print("%-6s %-34s %-8s %s" % ("写法", "页眉", "fifths", "判定"))
    for s, header, fifths, note, state in rows:
        print("%-6s %-34s %-8s [%s] %s" % (s, header[:34], fifths, state, note))

    errs = []
    if len(rows) < MIN_SPELLINGS:
        errs.append("只有 %d 种写法，少于下限 %d（判据没覆盖到位）"
                    % (len(rows), MIN_SPELLINGS))
    if len(results) < MIN_CHECKED:
        errs.append("只核到 %d 种，少于下限 %d" % (len(results), MIN_CHECKED))
    if rejected:
        errs.append("%d 种写法被 CLI 拒绝：%s"
                    % (len(rejected), "、".join("%s(%s)" % r for r in rejected)))
    errs.extend(registry_errors(ENHARMONIC_SPIN, results))

    hard = {s: p for s, (p, _) in results.items()
            if p and s not in ENHARMONIC_SPIN}
    print()
    print("写法 %d 种：核到 %d、拒绝 %d、登记等音 %d、真失败 %d"
          % (len(rows), len(results), len(rejected), len(ENHARMONIC_SPIN), len(hard)))
    for s in ENHARMONIC_SPIN:
        if s in results:
            print("  [登记] %s：%s" % (s, ENHARMONIC_SPIN[s]))
            print("         实测 %s" % ("；".join(results[s][0]) or "（没失败，登记该删）"))
    for e in errs:
        print("  [FAIL]", e)
    for s, p in sorted(hard.items()):
        print("  [FAIL] %s: %s" % (s, "；".join(p)))
    return 0 if not errs and not hard else 1


def self_test():
    failed = []
    n = 0

    def ck(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            failed.append(msg)

    # 1) 五度圈换算：-7..7 逐个钉住，重点在 -7(Cb)/-6(Gb)/-5(Db)/0(C)/7(C#)
    expect = {-7: 11, -6: 6, -5: 1, -4: 8, -3: 3, -2: 10, -1: 5,
              0: 0, 1: 7, 2: 2, 3: 9, 4: 4, 5: 11, 6: 6, 7: 1}
    for f, pc in expect.items():
        ck(pc_of_fifths(f) == pc, "五度圈 %d 应落在 pc%d" % (f, pc))

    # 2) 写法拆解：大小调与根音名
    ck(split_spelling("Ebm") == ("Eb", False, 3), "Ebm -> Eb 小调 pc3")
    ck(split_spelling("C#") == ("C#", True, 1), "C# -> C# 大调 pc1")
    ck(split_spelling("Bb") == ("Bb", True, 10), "Bb -> Bb 大调 pc10")
    ck(split_spelling("Am") == ("A", False, 9), "Am -> a 小调 pc9")

    # 3) 三条判据各自能报红：各造一条「只有它错」的
    p = judge("D#", "1=Eb 大调", -3)
    ck([x.split(":")[0] for x in p] == ["C"], "只换根音名时只该报 C：%s" % p)
    p = judge("Ebm", "1=Eb (Eb小调, 主音=6)", -3)
    ck([x.split(":")[0] for x in p] == ["A"], "调号写成主音侧时只该报 A：%s" % p)
    p = judge("Ebm", "1=F# (Eb小调, 主音=6)", -6)
    ck([x.split(":")[0] for x in p] == ["B"], "页眉与调号不同侧时只该报 B：%s" % p)
    ck(judge("Ebm", "1=Gb (Eb小调, 主音=6)", -6) == [],
       "Ebm 修复后：页眉 1=Gb、<fifths>-6、根音名保留 -> 三条全过")
    ck(judge("C#", "1=C# 大调", 7) == [], "C# 修复后：七升 + 页眉 1=C# -> 全过")
    ck(judge("Dbm", "1=E (C#小调, 主音=6)", 4) ==
       ["C: 写 Db小调 却印 1=E (C#小调, 主音=6)"],
       "Db 小调的关系大调 Fb 写不出来，落到 E 时只该在字面上失败（登记项）")

    # 4) 缺失输入要报，不许当成通过（#28 零样本不是通过）
    ck(judge("C", "", None) != [], "页眉与调号都缺时必须报红")
    ck(any("没有 1=X" in x for x in judge("C", "", 0)), "缺页眉要点名")
    ck(any("没有 <fifths>" in x for x in judge("C", "1=C 大调", None)),
       "缺 <fifths> 要点名")

    # 5) 登记表防呆：拼错名、缺成因、少登记、多登记、登记项不失败，五种都要报
    ck(registry_errors({}, {"C#": ([], set())}) != [], "空登记表要报")
    ck(registry_errors({"X#": "编的"}, {}) != [], "不存在的写法要报")
    ck(any("没写成因" in x for x in registry_errors({"D#": "  "}, {})),
       "登记不写成因要报")
    e = registry_errors({"D#": "九个升号"}, {})
    ck(any("没跑出结果" in x for x in e), "登记了但没核到要报")
    e = registry_errors({}, {"D#": (["C: 写 D# 却印 Eb"], {"C"})})
    ck(any("没登记" in x for x in e), "有写法被换名却没登记要报")
    e = registry_errors({"D#": "九个升号"}, {"D#": (["C: 写 D# 却印 Eb"], {"C"})})
    ck(e == [], "登记项只错 C 时放行：%s" % e)
    e = registry_errors({"D#": "九个升号"},
                        {"D#": (["A: 调号不符", "C: 写 D# 却印 Eb"], {"A", "C"})})
    ck(any("只该在 C" in x for x in e), "登记项连 A 一起错时不许放行")
    e = registry_errors({"D#": "九个升号"}, {"D#": ([], set())})
    ck(any("只该在 C" in x for x in e), "登记项修好了要提醒删登记（双向判据）")

    # 6) 每一笔登记都要写清成因，且成因不许是占位符（防「登记了但说不清为什么」）
    ck(all(len(v) >= 8 for v in ENHARMONIC_SPIN.values()),
       "每条登记都要有可读的成因（不少于 8 字）")

    # 7) 下限不许把空清单读成通过
    ck(MIN_SPELLINGS == len(spellings()),
       "下限 %d 应等于实际写法数 %d" % (MIN_SPELLINGS, len(spellings())))

    print("check_key_spelling self-test: %d 项，%d 失败" % (n, len(failed)))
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
    fixture = os.path.join(FIX, "meter.mid")
    if "--fixture" in args:
        fixture = args[args.index("--fixture") + 1]
    return audit(exe, fixture)


if __name__ == "__main__":
    sys.exit(main())
