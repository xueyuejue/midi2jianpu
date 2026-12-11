#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""产品自检报告的分桶：通过的小节是**怎么**通过的，报告必须说得出、判据必须量得着。

`--verify` 对每一小节只有两条出路：精确守恒，或者进三个「近似」桶之一。
三个桶的判据强度不同，报告给用户的措辞也不同：

  approxHole   差额与模型算出的期望偏差**逐 tick 相等**（印不出来的空档、
               档位表里没有的音长向上取整）。判据最严，三连音小节也敢放
               进来。
  approxGrid   差额只是**方向对上、量级不超**：模型说这一节会少印 240 tick，
               谱面只少了 120 tick——比模型说的还接近正确。**这一桶在真实
               产物上必须是空的**：谱面是同一套 writer 照着同一份输入产出
               的，不该比模型算出的偏差更小；一旦非空，说明模型与 writer
               分叉，而报告会把它说成「记谱精度本身的极限，不是缺陷」——
               那是给用户一个假的安慰（#21：未核不写成通过）。
  approx       差额与上面两种成因都对不上账（只在 --no-quantize 下出现，
               不进 issues）。这是「算不出应有偏差」的自认，也必须为空。

只比「两端是否相同」的跨端守卫看不见这一层：CLI 与网页可以一起把某个小节
放进错误的桶、逐字节仍然全等。只比退出码的拍数守卫也看不见：进哪个桶都不
影响 ok()。所以这里读的是报告本身的措辞。

顺带钉两件只有这里看得见的事：

  * **记账守恒**：通过行「N 小节精确守恒 + M 小节只能近似记谱」必须等于这次
    真判了的小节数，M 必须等于三条提示的条数之和。三桶之间任意搬迁都不破坏
    这条（和不变），所以它**不能替代**空桶判据——两条各管一头。
  * **默认路径的洞必须与拍数守卫同一份名单**：产品侧说「哪些素材的小节印少
    了」，`check_bar_beats.py` 的 `OFFGRID_FIXTURES` 就登记了哪些素材的上界。
    一边多一边少都要报——多了说明有新的默认路径缺口没登记，少了说明登记的
    上界已经过期（那一节不再短，上界白留）。两张名单分开维护就一定会漂。

用法：
    python tests/check_verify_buckets.py [--exe PATH]
        全部 fixture × 两条路径（默认 / --no-quantize）跑 --verify，逐份查记账。
    python tests/check_verify_buckets.py --self-test
        纯逻辑自测，不调用可执行文件。
    python tests/check_verify_buckets.py --report <path>
        只解析这一份报告文本并跑报告级判据（负向验证用：喂一份把空档写成
        approxGrid 的报告，它必须点名）。

不依赖第三方库；失败返回非 0，可直接用于 CI。
"""
import glob
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_bar_beats as BB  # noqa: E402


# 真实产物上必须有样本的空桶。上限是 0，不是「小于多少」——这一桶的判据
# （方向对上、量级不超）本来就比 approxHole 松，只要数值不为零就说明模型
# 算出的偏差比 writer 实际吃掉的偏差更大，两边对不上。
MAX_APPROX_GRID = 0
MAX_APPROX = 0

# 全部素材 × 两条路径。少跑一份就等于少核一份而报告照样印「0 处」。
MIN_FIXTURES = 133
MIN_RUNS = 266
# 报告自己说「真判了」的小节合计下限（两条路径各 577）。这个数只为防
# 「所有素材都掉进未核通道、判据在空样本上说通过」（#28）。
MIN_JUDGED_BARS = 570
# --no-quantize 路径上的洞合计下限（实测 20 处；量化侧另有 5 处，由下面
# 的两张名单对表管，不在这里重复计数）。空档这一桶在正常语料上一定有样本，
# 凑不到就说明提示语形状变了、正则悄悄失效。
MIN_HOLE_PLACES = 20

# 空谱（CLI 返回 3、不产文本谱）的素材：它的守护在冒烟 [184] 组与跨端
# 守卫里，本判据拿不到输入，逐个登记而不是 glob 到哪算哪（#31）。
REJECT_FIXTURES = ("stray_lead.mid",)

# --no-quantize 路径上「印不出来的空档」按素材登记处数。量化路径上大多数洞
# 会被吸附吃掉，所以两条路径的名单天然不同，分开登记（#18：一计数器一成因）。
# 这份名单只登记 noq 侧：量化侧那一份由拍数守卫的 OFFGRID_FIXTURES 定义，
# 这里做的是两边对表，不另抄一份。
NOQ_HOLES = {
    "expression.mid": 7,
    "gate_gap.mid": 1,
    "grace_bend_after.mid": 1,
    "grace_hole_dev.mid": 2,
    "humanized.mid": 2,
    "lyric_chord.mid": 2,
    "poly_gap.mid": 1,
    "poly_gate.mid": 2,
    "rest_hole_nextbar.mid": 1,
    "soft_pedal.mid": 1,
}

# 三条提示的首句形状各不相同，必须分开取：只按「处小节」写一条正则会同时
# 命中三条，三桶的数目会串成一片（.probe/v1263 第一版就是这么错的）。
PAT = {
    "approxGrid": re.compile(r"提示：(\d+) 处小节拍数不满——MIDI 里的音头"),
    "approx": re.compile(r"提示：(\d+) 处小节拍数不满，差额与另外两种成因"),
    "approxHole": re.compile(r"提示：(\d+) 处小节的拍数与拍号之差"),
}
RE_HEAD = re.compile(r"文本谱核对 (\d+) 行 / (\d+) 小节")
RE_EXACT_LOOSE = re.compile(r"，(\d+) 小节拍数精确守恒，(\d+) 小节只能近似记谱")
RE_CONSERVED = re.compile(r"，(\d+) 小节拍数守恒")
RE_CONSERVED_EACH = re.compile(r"，每小节拍数守恒")
RE_UNCHECKED = re.compile(r"另有 (\d+) 小节本次未核")
RE_NOCOMP = re.compile(r"没有可比对的小节，本次未做拍数核对")
RE_FAIL = re.compile(r"文本谱拍数不守恒 (\d+) 处")


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


def parse_report(text):
    """把一份 --verify 报告读成记账用的字典；读不出的字段留 None。

    读不出与等于零是两件事（#35/#36）：`bars is None` 表示这一份报告根本没
    有核对行，不能当成「0 小节通过」。
    """
    r = {"bars": None, "exact": None, "loose": None, "unchecked": 0,
         "nocomp": False, "fail": None, "buckets": {}}
    m = RE_HEAD.search(text)
    if m:
        r["bars"] = int(m.group(2))
    m = RE_FAIL.search(text)
    if m:
        r["fail"] = int(m.group(1))
    if RE_NOCOMP.search(text):
        r["nocomp"] = True
    m = RE_EXACT_LOOSE.search(text)
    if m:
        r["exact"] = int(m.group(1))
        r["loose"] = int(m.group(2))
    else:
        m = RE_CONSERVED.search(text)
        if m:
            r["exact"] = int(m.group(1))
            r["loose"] = 0
        elif RE_CONSERVED_EACH.search(text):
            # 「每小节拍数守恒」是「全部精确、一处近似都没有」的另一种说法，
            # 精确数就是核过的小节数。
            r["exact"] = r["bars"]
            r["loose"] = 0
    m = RE_UNCHECKED.search(text)
    if m:
        r["unchecked"] = int(m.group(1))
    for k, pat in PAT.items():
        m = pat.search(text)
        if m:
            r["buckets"][k] = int(m.group(1))
    return r


def accounting_errors(label, r):
    """同一份报告里的几句话必须对得上账（#37：同报告两句别相反）。"""
    if r["bars"] is None:
        return ["%s：报告里读不出「文本谱核对 N 行 / M 小节」——自检没真跑" % label]
    errs = []
    total = sum(r["buckets"].values())
    if r["fail"] is not None:
        errs.append("%s：报告写着「文本谱拍数不守恒 %d 处」，这一份不该算通过"
                    % (label, r["fail"]))
    if r["nocomp"]:
        # 一个小节都没真判：这时不许有任何近似提示，也不许报出核过小节数。
        if r["bars"] != 0:
            errs.append("%s：说「没有可比对的小节」，却又报核过 %d 小节"
                        % (label, r["bars"]))
        if total:
            errs.append("%s：说「没有可比对的小节」，又给出 %d 处近似提示（%s）"
                        % (label, total, dict(r["buckets"])))
        if r["unchecked"]:
            errs.append("%s：说「没有可比对的小节」，又报 %d 小节未核"
                        % (label, r["unchecked"]))
        return errs
    if r["unchecked"] > 0:
        # 这一支只印「N 小节拍数守恒，另有 M 小节本次未核」，不印精确/近似
        # 之分——所以三桶必须为空，否则报告少说了一句。
        if r["exact"] != r["bars"]:
            errs.append("%s：有 %d 小节未核，却说只有 %s 小节守恒（核过 %d）"
                        % (label, r["unchecked"], r["exact"], r["bars"]))
        if total:
            errs.append("%s：有 %d 小节未核，却同时给出 %d 处近似提示（%s）"
                        % (label, r["unchecked"], total, dict(r["buckets"])))
        return errs
    if r["loose"] is None:
        errs.append("%s：通过行既没写「精确守恒 / 只能近似记谱」，也没写"
                    "「每小节拍数守恒」——读不出这一份的结论" % label)
        return errs
    if r["exact"] + r["loose"] != r["bars"]:
        errs.append("%s：精确 %d + 近似 %d != 核过 %d 小节"
                    % (label, r["exact"], r["loose"], r["bars"]))
    if r["loose"] != total:
        errs.append("%s：通过行说 %d 小节只能近似记谱，三条提示加起来 %d 处"
                    "（%s）" % (label, r["loose"], total, dict(r["buckets"])))
    return errs


def bucket_errors(rows):
    """空桶判据：approxGrid 与 approx 必须一处都没有，破了两条都点名。"""
    errs = []
    grid = [(x["name"], x["tag"], x["r"]["buckets"]["approxGrid"])
            for x in rows if x["r"] and x["r"]["buckets"].get("approxGrid")]
    loose = [(x["name"], x["tag"], x["r"]["buckets"]["approx"])
             for x in rows if x["r"] and x["r"]["buckets"].get("approx")]
    total_grid = sum(n for _, _, n in grid)
    total_loose = sum(n for _, _, n in loose)
    if total_grid > MAX_APPROX_GRID:
        errs.append(
            "approxGrid 不该有样本：%d 处（%s）——这一桶只比「方向对上、量级不超」，"
            "非零说明模型算出的偏差比 writer 实际吃掉的更大，两边已经分叉；"
            "报告却会对用户说「这是记谱精度本身的极限，不是缺陷」"
            % (total_grid, "、".join("%s/%s %d 处" % g for g in grid[:6])))
    if total_loose > MAX_APPROX:
        errs.append(
            "approx 不该有样本：%d 处（%s）——这一桶是「差额与两种成因都对不上账」，"
            "非零说明有归不了因的近似小节，报告却只说「本程序算不出应有的偏差」"
            % (total_loose, "、".join("%s/%s %d 处" % g for g in loose[:6])))
    return errs


def hole_registry_errors(quant_names, noq_counts):
    """两张名单对表，两个方向都报。

    quant_names: 默认路径上报告有洞的素材名集合。
    noq_counts:  --no-quantize 路径上 {素材名: 处数}，只含真跑出洞的那些。
    """
    errs = []
    reg = set(BB.OFFGRID_FIXTURES)
    if not reg:
        errs.append("拍数守卫的 OFFGRID_FIXTURES 是空的——对表没有对象，"
                    "这条判据会空转（#32）")
    missing = sorted(quant_names - reg)
    stale = sorted(reg - quant_names)
    for n in missing:
        errs.append("%s：默认路径上有洞，但拍数守卫没登记它的上界——"
                    "两张名单已经漂了（要么登记，要么查明为什么不再短）" % n)
    for n in stale:
        errs.append("%s：拍数守卫登记了上界，产品侧却不再报洞——"
                    "上界过期了，该从 OFFGRID_FIXTURES 删掉" % n)
    if not NOQ_HOLES:
        errs.append("NOQ_HOLES 是空的——noq 侧的洞没有登记，等于没判")
    for n, want in sorted(NOQ_HOLES.items()):
        got = noq_counts.get(n, 0)
        if got != want:
            errs.append("%s：noq 路径登记 %d 处洞，实测 %d 处"
                        % (n, want, got))
    for n, got in sorted(noq_counts.items()):
        if n not in NOQ_HOLES:
            errs.append("%s：noq 路径新出现 %d 处洞，没登记（要么是真缺口，"
                        "要么是新的记谱极限，两条都要写成因）" % (n, got))
    total = sum(noq_counts.values())
    if total < MIN_HOLE_PLACES:
        errs.append("noq 路径的洞只有 %d 处（下限 %d）：提示语形状可能变了，"
                    "这一桶在空样本上「通过」说明不了任何事（#28）"
                    % (total, MIN_HOLE_PLACES))
    return errs


def audit(exe):
    """跑全部素材 × 两条路径，返回 (行, 报告级错误, 素材数, 拒绝份数, 核过小节)。"""
    files = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    files += sorted(glob.glob(os.path.join(FIX, "edge", "*.mid")))
    rows = []
    errs = []
    rejected = 0
    judged_bars = 0
    for path in files:
        name = os.path.basename(path)
        for tag, extra in (("quant", []), ("noq", ["--no-quantize"])):
            p = subprocess.run([exe, path, "--verify"] + extra, capture_output=True)
            # 产品往管道里写的是 UTF-8（与终端代码页无关）：按 UTF-8 解，
            # 别用 text=True 让 Python 去猜 locale 编码（cp936 会把中文拆坏，
            # 三条提示一条都 match 不上，#19）。
            text = ((p.stdout or b"") + (p.stderr or b"")).decode("utf-8", "replace")
            if p.returncode != 0:
                if p.returncode == 3 and name in REJECT_FIXTURES:
                    rejected += 1
                    continue
                errs.append("%s/%s：退出码 %d（只有 %s 允许 rc=3）"
                            % (name, tag, p.returncode, "/".join(REJECT_FIXTURES)))
                continue
            r = parse_report(text)
            rows.append({"name": name, "tag": tag, "r": r})
            judged_bars += r["bars"] or 0
            errs += accounting_errors("%s/%s" % (name, tag), r)
    return rows, errs, len(files), rejected, judged_bars


def corpus_errors(rows, files, rejected, judged_bars):
    """语料级判据：跑够份数、核过够小节、空桶、两张名单。"""
    errs = []
    if files < MIN_FIXTURES:
        errs.append("只扫到 %d 份素材（下限 %d）" % (files, MIN_FIXTURES))
    runs = len(rows) + rejected
    if runs < MIN_RUNS:
        errs.append("只跑了 %d 次（下限 %d）：有素材被静默跳过" % (runs, MIN_RUNS))
    if judged_bars < MIN_JUDGED_BARS:
        errs.append("报告合计只判了 %d 小节（下限 %d）——判据在空样本上没有意义"
                    % (judged_bars, MIN_JUDGED_BARS))
    errs += bucket_errors(rows)
    quant = set()
    noq = {}
    for x in rows:
        n = x["r"]["buckets"].get("approxHole", 0)
        if not n:
            continue
        if x["tag"] == "quant":
            quant.add(x["name"])
        else:
            noq[x["name"]] = n
    errs += hole_registry_errors(quant, noq)
    return errs


def self_test():
    print("check_verify_buckets 自测")
    ok = [0, 0]

    def ck(cond, msg, extra=None):
        if cond:
            ok[0] += 1
        else:
            ok[1] += 1
            print("  [FAIL] " + msg)
            if extra:
                print("         " + str(extra))

    HOLE = ("提示：2 处小节的拍数与拍号之差，正好等于「印不出来的空档」")
    GRID = ("提示：1 处小节拍数不满——MIDI 里的音头 / 时值不在 1/8 拍网格上")
    APPROX = ("提示：3 处小节拍数不满，差额与另外两种成因（档位吸附、印不出来"
              "的空档）都对不上账")

    # 1) 三条提示共用一个前缀，必须各取各的不串
    both = "文本谱核对 1 行 / 6 小节，2 小节拍数精确守恒，4 小节只能近似记谱（见提示）\n" \
        + HOLE + "\n" + GRID + "\n" + APPROX
    r = parse_report(both)
    ck(r["buckets"] == {"approxHole": 2, "approxGrid": 1, "approx": 3},
       "三条提示分别取值（1/2/3），不串成一片", r["buckets"])
    ck(r["bars"] == 6 and r["exact"] == 2 and r["loose"] == 4,
       "通过行的核过 / 精确 / 近似三个数都读得出", r)
    ck(accounting_errors("t", r) != [],
       "精确 2 + 近似 4 = 6 但提示只有 6 处里对不上、近似 4 != 1+2+3 要报")
    r2 = parse_report("文本谱核对 1 行 / 6 小节，2 小节拍数精确守恒，"
                      "4 小节只能近似记谱（见提示）\n" + HOLE.replace("2 处", "4 处"))
    ck(accounting_errors("t", r2) == [], "近似数与提示条数对上时零错误",
       accounting_errors("t", r2))

    # 2) 另外三种通过行
    r3 = parse_report("文本谱核对 1 行 / 4 小节，每小节拍数守恒")
    ck(r3["exact"] == 4 and r3["loose"] == 0 and r3["buckets"] == {},
       "「每小节拍数守恒」读成 4 精确 / 0 近似", r3)
    ck(accounting_errors("t", r3) == [], "全精确时零错误")
    r4 = parse_report("文本谱核对 1 行 / 0 小节：没有可比对的小节，本次未做拍数核对")
    ck(r4["nocomp"] and r4["bars"] == 0, "「没有可比对的小节」读得出来", r4)
    ck(accounting_errors("t", r4) == [], "0 小节未核时零错误")
    r5 = parse_report("文本谱核对 1 行 / 0 小节：没有可比对的小节，本次未做拍数核对\n"
                      + GRID)
    ck(accounting_errors("t", r5) != [], "说没核却又给近似提示要报")
    r6 = parse_report("文本谱核对 3 行 / 40 小节，40 小节拍数守恒，另有 5 小节本次未核"
                      "（成因见提示）")
    ck(r6["exact"] == 40 and r6["unchecked"] == 5, "未核那一支读得出 40 / 5", r6)
    ck(accounting_errors("t", r6) == [], "未核 5 小节、三桶为空时零错误")
    r7 = parse_report("文本谱核对 3 行 / 40 小节，35 小节拍数守恒，另有 5 小节本次未核\n"
                      + HOLE)
    ck(accounting_errors("t", r7) != [], "未核那一支带三桶要报")
    r8 = parse_report("文本谱核对 1 行 / 2 小节，每小节拍数守恒")
    r8["bars"] = 3
    ck(accounting_errors("t", r8) != [], "精确 + 近似 != 核过小节数要报")
    r9 = parse_report("文本谱核对 1 行 / 2 小节，每小节拍数守恒") 
    ck(r9["bars"] == 2, "核过小节数取自报告头，不取自通过行", r9)
    ck(accounting_errors("t", parse_report("文本谱拍数不守恒 3 处：")) != [],
       "带「不守恒 N 处」的报告不许算通过")
    ck(accounting_errors("t", parse_report("")) != [],
       "空报告读不出核对行，必须报（不能当成 0 小节通过）")

    # 3) 空桶判据：造行验点名
    row = lambda name, tag, **b: {"name": name, "tag": tag,
                                  "r": {"buckets": dict(b)}}
    ck(bucket_errors([row("a.mid", "quant"), row("b.mid", "noq", approxHole=2)]) == [],
       "空桶 + 正常空档时零错误")
    e = bucket_errors([row("a.mid", "quant", approxGrid=2)])
    ck(any("approxGrid 不该有样本" in x and "a.mid/quant 2 处" in x for x in e),
       "approxGrid 非空要点名素材与处数", e)
    ck(any("假的安慰" not in x for x in e) and any("记谱精度本身的极限" in x for x in e),
       "报错要指出报告会给出的那句假安慰", e)
    e = bucket_errors([row("a.mid", "noq", approx=3)])
    ck(any("approx 不该有样本" in x and "a.mid/noq 3 处" in x for x in e),
       "approx 非空要点名", e)

    # 4) 两张名单对表：多登记 / 少登记 / 处数不符 / 空表，四种都报
    reg = set(BB.OFFGRID_FIXTURES)
    ck(reg, "拍数守卫的 OFFGRID_FIXTURES 非空（否则对表空转）")
    one = sorted(reg)[0]
    e = hole_registry_errors(reg, dict(NOQ_HOLES))
    ck(e == [] or all("下限" not in x for x in e),
       "两张名单一致时不该报漂移", e)
    e = hole_registry_errors(reg | {"ghost.mid"}, dict(NOQ_HOLES))
    ck(any("ghost.mid" in x and "没登记它的上界" in x for x in e),
       "默认路径多出一份洞、登记表没有，要报", e)
    e = hole_registry_errors(reg - {one}, dict(NOQ_HOLES))
    ck(any(one in x and "上界过期" in x for x in e),
       "登记了但产品侧不再报洞，要报（双向判据）", e)
    bad = dict(NOQ_HOLES)
    bad[one] = bad[one] + 1
    e = hole_registry_errors(reg, bad)
    ck(any(("登记 %d 处洞，实测 %d 处" % (NOQ_HOLES[one], bad[one])) in x for x in e),
       "noq 处数与登记不符，要报（登记数与实测数都要印出来）", e)
    e = hole_registry_errors(reg, {"mystery.mid": 4})
    ck(any("mystery.mid" in x and "没登记" in x for x in e),
       "noq 出现未登记的洞，要报", e)
    ck(sum(NOQ_HOLES.values()) == MIN_HOLE_PLACES,
       "noq 登记处数合计应等于下限 %d（改一处就要改下限）" % MIN_HOLE_PLACES,
       sum(NOQ_HOLES.values()))
    ck(all(v > 0 for v in NOQ_HOLES.values()),
       "登记项必须是正数（登记 0 处等于没登记）", NOQ_HOLES)
    ck(set(NOQ_HOLES) & reg,
       "同一份素材两条路径都可能报洞：两份名单有重叠，不是互为补集",
       sorted(set(NOQ_HOLES) & reg))

    # 这句的形状要能让 check_doc_counts 数出来（P_SELFTEST_OUT 的「自测：共 N 项」）。
    print("  自测：共 %d 项，失败 %d 项" % (sum(ok), ok[1]))
    return 0 if ok[1] == 0 else 1


def main():
    args = sys.argv[1:]
    if "--self-test" in args:
        return self_test()
    if "--report" in args:
        # 取证入口：只解析给定的报告文本，跑报告级判据（负向验证用）。
        path = args[args.index("--report") + 1]
        with open(path, "rb") as f:
            text = f.read().decode("utf-8", "replace")
        r = parse_report(text)
        errs = accounting_errors(os.path.basename(path), r)
        errs += bucket_errors([{"name": os.path.basename(path), "tag": "injected",
                                "r": r}])
        if errs:
            for e in errs:
                print("  [FAIL] " + e)
            return 1
        print("报告级判据：0 处问题（核过 %d 小节 / 精确 %s / 近似 %s / 三桶 %s）"
              % (r["bars"] or 0, r["exact"], r["loose"], r["buckets"]))
        return 0
    exe = default_exe()
    if "--exe" in args:
        exe = args[args.index("--exe") + 1]
    if not os.path.exists(exe):
        print("找不到 CLI：", exe)
        return 2
    rows, errs, files, rejected, judged = audit(exe)
    errs += corpus_errors(rows, files, rejected, judged)
    if errs:
        for e in errs:
            print("  [FAIL] " + e)
        print("自检报告的分桶：%d 处问题（跑过 %d 份素材 / %d 次，报告合计判了 %d 小节）"
              % (len(errs), files, len(rows) + rejected, judged))
        return 1
    quant = sum(1 for x in rows if x["tag"] == "quant")
    holes = {x["tag"]: 0 for x in rows}
    for x in rows:
        holes[x["tag"]] += x["r"]["buckets"].get("approxHole", 0)
    print("自检报告的分桶：跑过 %d 份素材 / %d 次（含 %d 份一致拒绝），"
          "报告合计判了 %d 小节"
          % (files, len(rows) + rejected, rejected, judged))
    print("  空档（tickExact）%d 处 / 空桶 grid=%d approx=%d（上限 %d / %d），"
          "两张名单对表一致（quant %d 份、noq %d 份）"
          % (holes["quant"] + holes["noq"], 0, 0, MAX_APPROX_GRID, MAX_APPROX,
             len(BB.OFFGRID_FIXTURES), len(NOQ_HOLES)))
    print("  量化路径按设计不判的 %d 份素材里，报告写明「本次未做拍数核对」"
          "（单小节 / 全末小节），不计入上面的核过小节数"
          % sum(1 for x in rows if x["r"]["nocomp"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
