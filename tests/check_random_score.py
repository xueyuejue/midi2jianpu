#!/usr/bin/env python3
"""随机合法小曲守卫（v1.232.0）。

和 `fuzz_parse.py` 的分工：那边打**敌对字节**（会不会崩、会不会越界），这边
打**合法乐句**（记谱对不对）。素材目录里那 130 份是手写的，拍号 / 时值 /
division 的分布由人挑；本脚本用固定种子现场生成一批「规整但多样」的小曲：

  - 14 种拍号（分母 2/4/8，含 5/8、7/8、9/8、12/8 与极短的 2/8、3/8），
    途中可变拍号，每段 1~3 小节；
  - 时值取全 / 附点二分 / 二分 / 附点四分 / 四分 / 八分 / 十六分，另有
    **三连音**（一拍三等分，只在 division 能被 3 整除时生成）；
  - 弱起（小节开头留空）、跨小节长音、和弦（同拍多音，**另开一条轨**）、
    同轨双声部（v1.242.0 起：左右手挤进同一条轨，与旋律交叠）；跨小节长音直到
    v1.239.0 才真造出来：此前音长被 `min(dur, bar_end - at)` 夹在小节线内，
    实测 200 份 / 4680 个音 / **0 颗**（`.probe/v1239/scan_tie.py`），docstring
    写着覆盖、判据其实空转（#33）；
  - 半数素材加「人类化」扰动：音头**只许晚到** 0~15 tick、时值 0.85
    门限（gate）——提前与叠音是探针自己造的病，不是真实演奏的形状；
  - division 覆盖 96 / 192 / 240 / 384 / 480 / 960 / 1024。

每份小曲跑一次 CLI，拿三端产物（文本谱 / HTML / MusicXML），核四件事：

  1. `--verify` 的报告**真跑过**：通过行必须出现（`输出自检通过` 与
     `文本谱核对` 两行缺一不可），报告里不许有 `[FAIL]`，rc 必须 0，
     `共提取 N 个音符` 的 N 必须 > 0——「没核到」与「核过没问题」长得一样，
     这是 v1.230 / v1.231 反复踩过的那条线。
  2. 三端结构判据：直接调 `check_three_way.compare_outputs()`，用的是**同一份**
     判据（轨数 / 逐轨小节数 / 全局与逐小节名义拍号），不另写一份——
     同一事实写两处必然漂（#21）。
  3. 选项只改「表达」不改音乐：`--bars / --bar-numbers / --transpose /
     --no-quantize / --no-key-changes / --no-dynamics / --gong /
     --no-pentatonic / --no-pickup / --soft-pedal-scale` 随机组合。
  4. 音高真值（v1.246.0）：报告里那句「共提取 N 个音符」是**产品自报**的数，
     第 1 条只管它读得出来，管不了它对不对。这里换一把尺子——
     `check_pitch_truth` 那套独立 SMF 读入器数出**源文件**的音高多重集，与
     MusicXML 的 `<pitch>` 多重集逐个对账（凭空多音是错，静默少音也是错）。
     `--transpose N` 的样本把源侧按 N 平移后再比（两边必须同一口径，#21），
     推出 0~127 的音两侧一起剔除并单独计数，不藏在「相等」里。

通过行印的是**实测量**（份数 / 音符 / 小节 / 三端比过几处 / 三连音组数 /
选项实参个数），并由 `coverage_errors()` 卡下限：本脚本任一实测量掉到 0 或
掉到下限以下，一律报「未核」，不印「通过」（#33 / #39）。

用法：
  python tests/check_random_score.py                 # 默认 5 个种子 × 8 份
  python tests/check_random_score.py --self-test     # 纯逻辑自测（不调 CLI）
  python tests/check_random_score.py --count 40 --seed 7
  python tests/check_random_score.py --exe PATH      # 指定可执行文件
  python tests/check_random_score.py --keep          # 保留失败样本目录
"""
import collections
import json
import os
import random
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "tests", "fixtures"))

import check_three_way as CT  # noqa: E402
import check_pitch_truth as PT  # noqa: E402
import check_xml_player_pitch as PP  # noqa: E402
import make_fixture as MF  # noqa: E402

# 固定种子：跑两次必须逐字节相同（确定性是本守卫能被当回归测试的前提）。
# 106 是 v1.238.0 的取证种子：它的第 5 份（idx=4）正是「晚到的下一小节把上一
# 小节音尾拉过小节线」那个形状（div=384，上一小节 3.583 拍）。种子集就是判据
# 的一部分——只留「跑得通」的种子，等于让守卫看不见这一类缺陷（#33）。
# 175 是 v1.245.0 的取证种子：扩扫 161~360 才发现它——第 12 份（idx=11）
# 的三连音小节里有「倚音压在主音头上」，旧版把整颗倚音时值都记成期望偏差，
# 多记了 div/24，三连音小节要求逐 tick 相等，于是判成拍数不守恒、退出码 5。
# 这个种子留在主趟里，那条路径就每次 CI 都跑得到；只靠「离线扩扫跑过」
# 等于没覆盖（#47）。
SEEDS = (20261208, 1, 2, 106, 175)
PER_SEED = 8

# 下限按实测值往下留余量（v1.245.0：5 个种子 × 8 份 = 40 份主趟 + 40 份同轨
# 双声部，实测 80 份 / 3167 音符 / 760 小节守恒 / 365 组三连音 / 136 颗跨小节
# 长音 / 190 个同轨低音 / 483 个小节 / 344 个选项实参）。份数是确定的
# （种子数 × 8），少跑一份就报——「跑了几份」本身也是判据。种子集从 4 个加到
# 5 个之后，其它下限按同一比例抬高，不是凭感觉改数字。
MIN_PIECES = 40
MIN_NOTES = 1125
MIN_BARS = 300
MIN_TRIPLET_GROUPS = 110
MIN_OPTION_ARGS = 150
MIN_THREE_WAY_METER_CMP = 130
# 跨小节长音（v1.239.0 起才真造）：v1.245.0 的 40 份实测 136 颗，下限留余量。
MIN_CROSSBAR = 50
# 报告侧「印不出来的空档」（v1.263.0 起才数）：下限按实测留余量。
# 这一桶有样本才说明三条提示的正则还在原位——空桶那句「一处都没有」在空
# 样本上说不了任何事（#28）。
#
# v1.277.0 实测从 **560 → 292**（同一批 160 份、同 5 个种子）。掉下来的不是
# 记账路径：整小节休止落不进任何一档时（5/8 = 2.5 拍、7/8 = 3.5 拍——随机
# 语料里这类拍号占多数），旧 writer 按最近档吸附成 2 / 3 拍、把差的那半拍
# 记成「印不出来的空档」；现在改成一列一列精确拆开（`0 - -_` = 2 + 0.5），
# 那半拍不再存在，`--verify` 也不再需要解释它。下限跟着实测走，不许写成
# 「一处都没有就算通过」（#28）。
MIN_HOLE_PLACES = 240
# 同轨双声部（v1.242.0 起才真造）：另跑一趟同样 5 个种子 × 8 份，下限按实测留余量。
MIN_POLY_PIECES = 40
MIN_POLY_BASS = 75
# 音高真值（v1.246.0 起）：两趟共 80 份都过这把尺子，实测谱面 3167 个音高；
# `--transpose` 由 random_opts 以四成概率给出（实测 32 份），下限留余量。
MIN_PITCH_PIECES = 72
MIN_PITCH_NOTES = 2800
MIN_PITCH_TRANSPOSED = 12
# 文本谱那一腿（v1.247.0）：简谱数字 → 绝对音高，与同一份 MusicXML 的
# `<pitch>` 对账。下限按实测定，掉下去就是「这一轴本次没核到」。
MIN_TEXT_PIECES = 72
MIN_TEXT_NOTES = 3000
# 试听那一腿（v1.248.0）：网页 PLAY JSON 的音高必须与同一份 MusicXML 的
# `<pitch>` 逐个相等。两趟共 80 份，实测谱面 3167 音 == 试听 3167 音，下限
# 按实测留余量（主趟 40 份实测 1555 音，同轨双声部 40 份 1612 音）。
MIN_PLAYER_PIECES = 72
MIN_PLAYER_NOTES = 2800
# 弯音那一趟（v1.249.0）：主趟与同轨双声部那趟里一颗 0xE0 都没有，弯音修正
# 后的音高在随机样本上从没核过。第三趟专造弯音，判据是「模型算出的谱面音高
# 多重集 == `<pitch>` 多重集」（`check_pitch_truth.audit_bend`，比不弯那类更严：
# 既不许凭空多、也不许少）。下限按实测定。
MIN_BEND_PIECES = 32
MIN_BEND_NOTES = 900
# 深侧调号那一趟（v1.264.0）：生成器默认只在 fifths ∈ [-3,+3] 上写调号 meta
# （`SHALLOW` 一侧 14 种），深侧（±4..±7）从来没进过任何随机判据——固定素材
# 里虽有这些调，但那是 16 份取样、固定谱面，没有「调号 × 拍号 × 三连音 ×
# 弱起 × 抖动」的交叉。这一趟**按 8 个 sf 值轮转**（不靠随机抽签：40 份里
# 漏一个的概率约 3.7%，偶发红会把「覆盖到了」讲成运气），下限钉在 8 种上；
# 份数下限按实测留余量（40 份 → 8 种各 5 份）。深侧 8 个大调名里 -7 要 Cb、
# +7 要 C#，调名表没有 Cb 字形（v1.261 折到 +5 = B），所以这一趟同时守着
# 「折回之后页眉的 1=X、<fifths>、根音名仍是同一个调」（#70 / #73）。
KEY_DEEP = (-7, -6, -5, -4, 4, 5, 6, 7)
MIN_DEEP_PIECES = 32
MIN_DEEP_FIFTHS = 8

# 试听时值那一列（v1.250.0）：120 份里带倚音的份不核（谱面画在主音上、试听按
# 自己的音头，两条口径不同），实测 115 份 / 4254 颗。下限挡住「一份都没核也通过」。
MIN_TIMING_PIECES = 100
MIN_TIMING_NOTES = 3500

# ---- 已知边界登记册（v1.241.0 立，v1.243.0 清空）----
#
# 立册时的边界是 div=192 下「小节线前那颗写不出字形的碎屑音头」：64 tick 与
# 8 tick 都不是能记的档（最近档 72 / 24），末小节的几列各上取整一次，攒起来
# 就把 4/8 小节顶成 2.125 拍。v1.241 试过「按小节记印出量、给每列设预算」，
# 1920 份里红从 1 涨到 42（超拍 18 行 / 少拍 67 行），已整体回滚（#49）。
#
# v1.243.0 换了个方向才修好：不动每列的取整，而是把**音头**从「小节线前不足
# 1/8 拍」的位置挪到小节线上（音尾不动），上一颗收在同一点上的音补满到小节线。
# 1920 份（seed 112~159）重扫 **0 处红**，于是这条登记按双向判据必须删掉。
#
# 登记册机制留着（空名单）：下一处修不动的边界仍按同一套记法登记，判据依旧
# 双向——名单外的红 = 回归（判失败）；名单里的不再红 = 已修好（也判失败，
# 提示把这条删掉）。这样边界既不会被悄悄放大，也不会修好了还赖在名单里。
#
# seed 121 的这 40 份现在是**常驻回归锚点**：名单空了也照跑，用来盯住 v1.243
# 修好的那一份不许再红（它就是 1920 份里当初唯一的那处）。跑一次约 6 秒。
KNOWN_BAD_SEED = 121
KNOWN_BAD_PIECES = 40
KNOWN_BAD = {}

METERS = [(2, 4), (3, 4), (4, 4), (5, 4), (2, 2), (3, 2),
          (5, 8), (6, 8), (7, 8), (9, 8), (12, 8), (3, 8), (2, 8), (4, 8)]

# 三端自检报告里必须出现的两条通过行（缺一 = 自检没真跑）。
REQUIRED_REPORT_LINES = ("输出自检通过", "文本谱核对")


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


def durs(div):
    """时值网格：全 / 附点二分 / 二分 / 附点四分 / 四分 / 八分 / 十六分。

    按全音符几分之几算，与 division 无关——写死 tick 值的话 div=96 时会算出 0，
    循环原地打转（v1.231 探针踩过）。
    """
    whole = 4 * div
    return [whole, whole * 3 // 4, whole // 2, whole * 3 // 8, whole // 4,
            max(1, whole // 8), max(1, whole // 16)]


def bar_ticks(num, den, whole):
    return num * whole // den


def key_meta(sharps, minor):
    return MF.meta(0x59, bytes([sharps & 0xFF, 1 if minor else 0]))


def build_piece(rng, div, jitter=0, poly=False, bend=False,
                fifths_range=(-3, 3), fifths_fixed=None):
    """生成一份随机小曲，返回 (SMF 字节, 统计字典)。

    统计字典记的是**生成侧**的事实（小节数 / 三连音组数 / 拍号种类 / division），
    与 CLI 输出侧的「共提取 N 个音符」分开计——两者不是同一件事，混在一个
    计数器里归因就会错（#18）。

    `fifths_range` 是调号的取值范围（默认 -3..+3，即 14 种「浅侧」调号 × 大/小调）。
    `fifths_fixed` 给定时直接用该值、不消耗随机数——深侧调号那一趟按 8 个 sf
    值轮转，就是为了让「覆盖到几种」是算出来的，不是抽出来的。
    """
    whole = 4 * div
    grid = durs(div)
    unit = max(1, div // 16)
    triplet_len = div // 3 if div % 3 == 0 else 0

    sections = []
    total = 0
    for _ in range(rng.randint(2, 4)):
        num, den = rng.choice(METERS)
        bars = rng.randint(1, 3)
        sections.append((num, den, bars, total))
        total += bar_ticks(num, den, whole) * bars

    t0 = MF.Track()
    t0.add(0, MF.meta(0x03, b"Conductor"))
    t0.add(0, MF.meta(0x51, rng.choice([500000, 600000, 400000, 750000,
                                        333333]).to_bytes(3, "big")))
    num, den = sections[0][0], sections[0][1]
    t0.add(0, MF.meta(0x58, bytes([num, den.bit_length() - 1, 24, 8])))
    sf = rng.randint(*fifths_range) if fifths_fixed is None else fifths_fixed
    sf_minor = rng.random() < 0.5
    t0.add(0, key_meta(sf, sf_minor))
    for num, den, _bars, start in sections[1:]:
        t0.add(start, MF.meta(0x58, bytes([num, den.bit_length() - 1, 24, 8])))
        if rng.random() < 0.5:
            t0.add(start, MF.meta(0x51, rng.choice(
                [500000, 600000, 750000, 428571]).to_bytes(3, "big")))

    stats = {"bars": 0, "triplets": 0, "meters": set(), "notes_made": 0,
             "crossbar": 0, "poly_bass": 0, "bends": 0,
             "fifths": {(sf, sf_minor)}}
    t1 = MF.Track()
    t1.add(0, MF.meta(0x03, b"Lead"))
    t1.program(0, rng.choice([0, 40, 73, 19]), 0)
    pitch = rng.randint(60, 72)
    tick = 0
    prevEnd = 0
    made = []          # (起点, 时长, 音高)：弯音那一趟要按音符区间挂事件
    for num, den, bars, _start in sections:
        bt = bar_ticks(num, den, whole)
        stats["meters"].add((num, den))
        for _b in range(bars):
            stats["bars"] += 1
            bar_end = tick + bt
            if rng.random() < 0.12:           # 弱起：小节开头留一点空
                gap = rng.choice([unit, unit * 2])
                if gap < bt // 2:
                    tick += gap
            # 同轨双声部（v1.242.0）：**在同一条轨里**压一条左手低音。六种
            # 形状都是真实钢琴织体，不是探针自造的病态输入：
            #   1 半小节 / 整小节的低音压在本小节拍头上（长音叠短音）
            #   2 低音从半小节处起、尾巴越过下一条小节线（踩延音踏板）
            #   3 低音错拍后进（切分低音，与右手不同步）
            #   4 与右手同拍同起、时值不同（真和弦，<chord/> 时值不一致）
            #   5 低音跨两小节（尾巴撞上再下一条小节线）
            #   6 三声部同起（低音 + 五度 + 右手旋律）
            # 只有 poly=True 才抽这些随机数：默认路径逐字节不变。
            if poly and rng.random() < 0.7:
                bar_at = tick
                shape = rng.randint(1, 6)
                bp = 40 + rng.choice([0, 3, 5, 7])
                if shape == 1:
                    at, bd = bar_at, rng.choice([bt // 2, bt])
                elif shape == 2:
                    at, bd = bar_at + bt // 2, bt // 2 + bt
                elif shape == 3:
                    at, bd = bar_at + bt // 4, rng.choice([bt // 4, bt // 2])
                elif shape == 4:
                    at, bd = bar_at, bt // 2
                    bp -= 12
                elif shape == 5:
                    at, bd = bar_at, bt * 2
                else:
                    at, bd = bar_at, bt
                    if at + bt // 2 <= bar_end:
                        t1.note(0, bp + 7, rng.randint(50, 90), at, bt // 2)
                        stats["poly_bass"] += 1
                if at < bar_end:
                    t1.note(0, bp, rng.randint(50, 90), at, bd)
                    stats["poly_bass"] += 1
            while tick < bar_end:
                remain = bar_end - tick
                # 三连音：一拍三等分，凑得下的概率约三成。整组不许跨小节线
                # （起点要按 prevEnd 算：前面那个音被抖动推迟后，本组可能已经
                # 挤到小节线外——跨线的三连音组会被拆成两截，是另一条轴上的
                # 已知边界，见 .probe/v1232/probe_trip_cross.py）。
                if (triplet_len and rng.random() < 0.3 and
                        bar_end - max(prevEnd, tick) >= triplet_len * 3):
                    for _k in range(3):
                        pitch = max(48, min(84, pitch + rng.choice(
                            [-2, -1, 0, 1, 2])))
                        at = max(prevEnd, tick)
                        t1.note(0, pitch, rng.randint(60, 110), at,
                                max(1, triplet_len))
                        made.append((at, max(1, triplet_len), pitch))
                        prevEnd = at + triplet_len
                        tick += triplet_len
                    stats["triplets"] += 1
                    continue
                fit = [d for d in grid if d <= remain]
                dur = rng.choice(fit) if fit else remain
                pitch = max(48, min(84, pitch + rng.choice([-4, -2, -1, 0, 1, 2, 4])))
                # 人性化抖动只许「晚到」，且不许压到前一个音上；同时把音长
                # 夹在本小节线内。真实演奏里同一轨是先后发音，不会整颗叠在
                # 一起——越界/叠出来的短短几 tick 会同时踩到「不足半拍写不出
                # 休止符」「跨小节续写」两条边界，那时测的就不再是乐句，而是
                # 探针自己造出来的病态输入（v1.232 第一版实测：24 份里 5 份
                # 的失败全是这种叠音，换成延音线写法后同一批素材逐个通过）。
                #
                # 抖动还要**留得下**：推迟后若已顶到小节线，就退回不抖动；
                # 连不抖动都挤出去（前一个音被推迟后正好收在小节线上）就让
                # 本小节收尾——不硬塞一颗 1 tick 的音，那也是病态输入。
                j = rng.randint(0, jitter) if jitter else 0
                if prevEnd > tick:
                    # 上一颗音跨过了本小节线：本小节第一颗音从长音尾巴之后
                    # 再晚到 j——这就是「上一小节带长音 + 下一小节晚到」的
                    # 形状，v1.238 的小节线归位判据正是冲它来的。不许退到
                    # 线内，否则跨小节长音刚造出来就被自己抹平。
                    at = prevEnd + j
                    if at >= bar_end:
                        at = prevEnd
                else:
                    at = max(prevEnd, tick + j)
                    if at > bar_end - unit:
                        at = max(prevEnd, tick)
                if at >= bar_end:
                    break
                # 跨小节长音：docstring 从 v1.232 起就写着「跨小节长音」，但
                # 音长一直被 `min(dur, bar_end - at)` 夹在小节线内——实测 200
                # 份 / 4680 个音 / **0 颗**（.probe/v1239/scan_tie.py）。这一族
                # 只有真出现在样本里才算覆盖，所以按概率造：尾巴落在下一小节
                # 内，最多跨一条线，长度取「写得出休止符」与「写不出」两档。
                cross = 0
                if at + unit <= bar_end and rng.random() < 0.10:
                    # 三档：1/16 拍与 1/8 拍写不出休止符（只能归位或忽略），
                    # 1/4 拍写得出（谱面该用一个八分休止符如实表达）。刻意不取
                    # 1/12 拍——那一档同时落在三连音判据的 TERNARY 集合里，会
                    # 造出「单颗 1/12 拍被判成三连音组」的病态形状，测的就不再
                    # 是跨小节长音而是三连音判据的已知边界（#40）。
                    cross = rng.choice([div // 16, div // 8, div // 4])
                if cross:
                    dur = min(bar_end - at + cross, 2 * div)
                    stats["crossbar"] += 1
                else:
                    dur = max(unit, min(dur, bar_end - at))
                t1.note(0, pitch, rng.randint(60, 110), at, dur)
                made.append((at, dur, pitch))
                prevEnd = at + dur
                stats["notes_made"] += 1
                tick += dur
            tick = bar_end

    # 弯音（v1.249.0）。主趟造出来的 80 份里一颗 0xE0 都没有，于是「弯音修正
    # 后的音高」这条路径在随机样本上从没跑过——130 份素材里带弯音的只有 11 份
    # （105 颗音），全是手写的小样本。#47 说的就是这件事：docstring 里写着覆盖
    # 不算覆盖，生成器真造出来才算。
    #
    # 造法按「产品模型能算准」的形状来（不是照着产品实现反推，而是照着真实
    # 演奏会出现的形状）：
    #   * 每颗音**至多一条** 0xE0，落在音符内部（起点往后 1/4 处），不落在
    #     音符边界上——`bend_offset()` 的区间是 [start, end]，正好落在 end 上
    #     的那条会被前后两颗音各算一次，测的就不再是弯音而是边界约定；
    #   * 偏移取整数半音（±1 / ±2），远在 0.5 半音门槛之外，不测「刚好卡在
    #     门槛上」这种模型与产品可以各说各话的边界（#40：探针只造真实形状）；
    #   * 范围用 RPN 0x0000 显式给（2 或 12 半音），不给就走默认 2；
    #   * 只在值变化时发事件——0xE0 是电平，一条消息保持到下一条，这正是
    #     「没有事件 ≠ 没有弯音」那条判据要覆盖的形状。
    if bend:
        bend_range = rng.choice([2, 12])
        t1.bend_range(0, bend_range, 0)
        cur = 8192
        for (at, dur, _p) in made:
            if rng.random() < 0.45:
                semis = rng.choice([1, -1] if bend_range <= 2 else [1, -1, 2, -2])
                target = 8192 + int(round(8192.0 * semis / bend_range))
                target = max(0, min(16383, target))
            else:
                target = 8192
            if target == cur:
                continue
            off = min(max(1, dur // 4), max(1, dur - 1))
            t1.bend(0, target, at + off)
            cur = target
            stats["bends"] += 1

    tracks = [t0, t1]
    if rng.random() < 0.45:                   # 和弦轨（同拍多音）
        t2 = MF.Track()
        t2.add(0, MF.meta(0x03, b"Piano"))
        t2.program(1, 0, 0)
        for num, den, bars, start in sections:
            bt = bar_ticks(num, den, whole)
            for b in range(bars):
                if rng.random() < 0.55:
                    root = rng.choice([48, 50, 53, 55, 57, 60])
                    at = start + b * bt
                    for iv in (0, rng.choice([3, 4]), 7):
                        t2.note(1, root + iv, rng.randint(50, 90), at,
                                rng.choice([bt // 2, bt // 4]))
                        stats["notes_made"] += 1
        tracks.append(t2)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), div)
    return header + b"".join(t.render() for t in tracks), stats


def random_opts(rng):
    """随机选项组合：每条都只改「表达」，不改音乐内容本身。"""
    opts = []
    if rng.random() < 0.5:
        opts += ["--bars", str(rng.choice([1, 2, 3, 4, 5, 6]))]
    if rng.random() < 0.4:
        opts.append("--bar-numbers")
    if rng.random() < 0.4:
        opts += ["--transpose", rng.choice(["+1", "+2", "+5", "-2", "-7", "+12"])]
    if rng.random() < 0.3:
        opts.append("--no-quantize")
    if rng.random() < 0.3:
        opts.append("--no-key-changes")
    if rng.random() < 0.3:
        opts.append("--no-dynamics")
    if rng.random() < 0.3:
        opts += ["--gong", rng.choice(["C", "D", "F", "G", "A"])]
    if rng.random() < 0.3:
        opts.append("--no-pentatonic")
    if rng.random() < 0.3:
        opts.append("--no-pickup")
    if rng.random() < 0.2:
        opts += ["--soft-pedal-scale", rng.choice(["0.4", "0.55", "0.7", "1.0"])]
    return opts


def report_errors(rc, report):
    """`--verify` 报告本身的判据（与三端结构判据分开，各自说各自的话）。"""
    errs = []
    if rc != 0:
        errs.append("退出码 %d" % rc)
    for need in REQUIRED_REPORT_LINES:
        if need not in report:
            errs.append("报告缺「%s」——自检没真跑" % need)
    for ln in report.splitlines():
        if "[FAIL]" in ln:
            errs.append("报告出现失败行：%s" % ln.strip())
    return errs


def transpose_of(opts):
    """从选项列表里取出 `--transpose N` 的 N（没有则 0）。

    独立读入器数出来的是**源文件**的音高，产物里的是**移调之后**的音高；
    两边口径不一致时对账必然全红。平移量从选项里读——那是这一份样本真实的
    输入参数，不是「大概等于哪几个数」（#21：同一事实只用一份口径）。
    """
    for i, o in enumerate(opts or ()):
        if o == "--transpose" and i + 1 < len(opts):
            try:
                return int(opts[i + 1])
            except ValueError:
                return 0
    return 0


def shifted_pitches(counter, n, stats=None):
    """把源音高多重集平移 n 个半音；越过 0~127 的音两侧一起剔除。

    写端口径里音高只能落在 0~127，移调把音推出这个范围时产物那一侧也就不
    存在这颗音了。剔掉的个数单独记进 `pitch_clipped`——不记的话它就悄悄
    消失在「相等」两个字里（#35：三种「没有」要分开报）。
    """
    out = {}
    for p, c in counter.items():
        q = p + n
        if 0 <= q <= 127:
            out[q] = out.get(q, 0) + c
        elif stats is not None:
            stats["pitch_clipped"] += c
    return out


def pitch_truth_errors(tag, mid, xml_text, opts, stats):
    """源音高多重集 vs MusicXML `<pitch>` 多重集（与 check_pitch_truth 同源）。

    判据：两边**逐个相等**。只判「谱面 ⊆ 源」（不许凭空多音）会放过静默丢
    音符；只判总数会放过「丢一颗、多一颗」。两把都上，缺一不可。
    """
    try:
        sc = PT.parse_midi(mid)
    except OSError as e:
        return ["%s: 独立读入器打不开源文件（%s）" % (tag, e)]
    if sc["err"]:
        return ["%s: 独立读入器读不出（%s）" % (tag, sc["err"])]
    src = {}
    for _t, _c, p in sc["notes"]:
        src[p] = src.get(p, 0) + 1
    n = transpose_of(opts)
    want = shifted_pitches(src, n, stats)
    got = dict(PT.xml_pitches(xml_text))
    stats["pitch_pieces"] += 1
    stats["pitch_notes"] += sum(got.values())
    if n:
        stats["pitch_transposed"] += 1
    if got == want:
        return []
    extra = {q: c for q, c in got.items() if c > want.get(q, 0)}
    miss = {q: c - got.get(q, 0) for q, c in want.items() if c > got.get(q, 0)}
    return ["%s: 音高多重集与源文件对不上（移调 %+d）：源 %d 音 / 谱面 %d 音，"
            "多 %r 少 %r" % (tag, n, sum(want.values()), sum(got.values()),
                             extra, miss)]


def bend_pitch_errors(tag, mid, xml_text, stats):
    """弯音那一趟的音高对账（v1.249.0）：模型算的谱面音高 == `<pitch>`。

    判据整份复用 `check_pitch_truth.audit_bend()`：那一条从 v1.233.0 起就在
    130 份素材上守着「端口隔离 → RPN 范围 → 区间均值 / 保持值回落 → 整八度
    折回 → `<octave>` 下界」这一串推导，随机小曲没有理由另写一份（#21：同一
    事实两处必然漂）。这里只负责把「独立读入结果」递过去。
    """
    try:
        sc = PT.parse_midi(mid)
    except OSError as e:
        return ["%s: 独立读入器打不开源文件（%s）" % (tag, e)]
    if sc["err"]:
        return ["%s: 独立读入器读不出（%s）" % (tag, sc["err"])]
    return PT.audit_bend(tag, sc, xml_text, "", stats)


def player_pitch_errors(tag, xml_text, html_text, stats):
    """试听那一腿（v1.248.0）：网页 PLAY JSON 的音高 == 同一份 MusicXML 的 `<pitch>`。

    判据整份复用 `check_xml_player_pitch.audit_pair`（连音线续段只算一次、
    音高按「(octave+1)*12 + 音级 + alter」换算、坏 `<pitch>` 单独报），不在这里
    另写一份——同一事实两处必然漂（#21）。唯一的差别是 `allow_fold=False`：
    随机小曲的音域由生成器圈定（旋律 60~72、低音根音再低两个八度），够不到
    「低于 C0 / 弯音修正越界」这两条折回条件，只差整八度就只能是三端分叉。

    `player_pieces` 只在**真读出音高**时才加一：读不到 PLAY 的份数进不了
    「核过几份」，否则 parse 全挂时下限照样满足（#39：核到几项才是实测量）。
    """
    ps = PP.new_stats()
    errs = PP.audit_pair(tag, xml_text, html_text, ps, allow_fold=False)
    if ps["sounding_notes"] > 0:
        stats["player_pieces"] += 1
        stats["player_notes"] += ps["sounding_notes"]
    return errs


def player_timing_errors(tag, xml_text, html_text, stats):
    """试听那一腿的第二列（v1.250.0）：PLAY 的 [起点, 时值] == 谱面的起始 / 时值。

    判据整份复用 `check_xml_player_pitch.timing_pair`（连音线续段合成一段、音高
    只按音级参与、division 不同就报不可比），不在这里另写一份（#21）。

    返回的是错误；「未核」由 stats 单独记（带倚音的份两条口径本来就不同，
    判据不该在那里下结论，#36）——但份数下限照样管着，不然全都没核也印通过。
    """
    errs, skip = PP.timing_pair(tag, xml_text, html_text, stats)
    if skip:
        stats["timing_grace"] += 1
    return errs


def measure_report(report, stats):
    """从报告里取输出侧实测量：音符数、守恒小节数。"""
    m = re.search(r"共提取 (\d+) 个音符", report)
    if m and int(m.group(1)) > 0:
        stats["notes"] += int(m.group(1))
    else:
        return ["读不出「共提取 N 个音符」——记谱层空转"]
    bars = sum(int(x) for x in re.findall(r"、(\d+) 小节时值守恒", report))
    stats["bars_checked"] = stats.get("bars_checked", 0) + bars
    # v1.263.0：通过的小节是**怎么**通过的。`--verify` 只有两条出路——精确
    # 守恒，或者进三个「近似」桶；三桶判据强度不同，措辞也不同：
    #   approxHole  差额与模型算出的期望偏差逐 tick 相等（正常，一定有样本）
    #   approxGrid  差额只是「方向对上、量级不超」——真实产物上必须是空的：
    #               谱面是同一套 writer 产的，不该比模型算出的偏差更小；非零
    #               就是模型与 writer 分叉，而报告会说「这是记谱精度本身的
    #               极限，不是缺陷」，那是给用户一个假的安慰
    #   approx      差额与两种成因都对不上账，也必须为空
    # 三条提示的首句形状不同，必须分开取；只按「处小节」写一条正则会同时
    # 命中三条，三桶数目会串成一片。
    grid = sum(int(x) for x in re.findall(
        r"提示：(\d+) 处小节拍数不满——MIDI 里的音头", report))
    apr = sum(int(x) for x in re.findall(
        r"提示：(\d+) 处小节拍数不满，差额与另外两种成因", report))
    hole = sum(int(x) for x in re.findall(
        r"提示：(\d+) 处小节的拍数与拍号之差", report))
    stats["hole_places"] = stats.get("hole_places", 0) + hole
    out = []
    if grid:
        out.append("approxGrid 不该有样本：%d 处（模型说少印多少，谱面就该少印"
                   "多少；非零说明两边分叉，报告却会说「不是缺陷」）" % grid)
    if apr:
        out.append("approx 不该有样本：%d 处（差额与两种成因都对不上账，"
                   "说明有归不了因的近似小节）" % apr)
    return out


def new_stats():
    return {"pieces": 0, "fixtures": 0, "notes": 0, "bars_checked": 0,
            "bars": 0, "triplets": 0, "crossbar": 0, "option_args": 0,
            "pieces_with_opts": 0, "poly_pieces": 0, "poly_bass": 0,
            "pitch_pieces": 0, "pitch_notes": 0, "pitch_transposed": 0,
            "pitch_clipped": 0, "text_pieces": 0, "text_notes": 0,
            "text_skip": 0, "player_pieces": 0, "player_notes": 0,
            "bend_pieces": 0, "bend_notes": 0, "bends_made": 0,
            "timing_pieces": 0, "timing_notes": 0, "timing_grace": 0,
            "divisions": set(), "meters": set(), "html_tracks": 0,
            "hole_places": 0, "deep_pieces": 0, "deep_fifths": set(),
            "meter_cmp": 0, "meter_candidates": 0, "xml_tracks": 0}


def coverage_errors(stats):
    """通过前先回答「这次核到了几个样本」（#33 / #39）。

    三端那三条判据直接问 `check_three_way.coverage_errors()`——同一套判据只写
    一份，别在这里再写一遍（#21）。
    """
    out = list(CT.coverage_errors(stats))
    if stats.get("pieces", 0) < MIN_PIECES:
        out.append("小曲只有 %d 份（下限 %d）：样本太少，不印通过"
                   % (stats.get("pieces", 0), MIN_PIECES))
    if stats.get("notes", 0) < MIN_NOTES:
        out.append("报告侧只核到 %d 个音符（下限 %d）"
                   % (stats.get("notes", 0), MIN_NOTES))
    if stats.get("bars_checked", 0) < MIN_BARS:
        out.append("报告侧只有 %d 小节拍了守恒（下限 %d）"
                   % (stats.get("bars_checked", 0), MIN_BARS))
    if stats.get("triplets", 0) < MIN_TRIPLET_GROUPS:
        out.append("三连音组只有 %d 组（下限 %d）：三连音这一轴本次未覆盖"
                   % (stats.get("triplets", 0), MIN_TRIPLET_GROUPS))
    if stats.get("option_args", 0) < MIN_OPTION_ARGS:
        out.append("选项实参只有 %d 个（下限 %d）：选项轴本次未覆盖"
                   % (stats.get("option_args", 0), MIN_OPTION_ARGS))
    if stats.get("meter_cmp", 0) < MIN_THREE_WAY_METER_CMP:
        out.append("逐小节名义拍号只比过 %d 处（下限 %d）"
                   % (stats.get("meter_cmp", 0), MIN_THREE_WAY_METER_CMP))
    if stats.get("crossbar", 0) < MIN_CROSSBAR:
        out.append("跨小节长音只有 %d 颗（下限 %d）：音尾越线这一族本次未覆盖"
                   % (stats.get("crossbar", 0), MIN_CROSSBAR))
    if stats.get("poly_pieces", 0) < MIN_POLY_PIECES:
        out.append("同轨双声部只有 %d 份（下限 %d）：同轨叠音这一族本次未覆盖"
                   % (stats.get("poly_pieces", 0), MIN_POLY_PIECES))
    if stats.get("poly_bass", 0) < MIN_POLY_BASS:
        out.append("同轨低音只有 %d 颗（下限 %d）：叠音这一族本次未造出来"
                   % (stats.get("poly_bass", 0), MIN_POLY_BASS))
    if stats.get("pitch_pieces", 0) < MIN_PITCH_PIECES:
        out.append("音高真值只核过 %d 份（下限 %d）：源侧对账这一轴本次未覆盖"
                   % (stats.get("pitch_pieces", 0), MIN_PITCH_PIECES))
    if stats.get("pitch_notes", 0) < MIN_PITCH_NOTES:
        out.append("谱面音高只核到 %d 颗（下限 %d）"
                   % (stats.get("pitch_notes", 0), MIN_PITCH_NOTES))
    if stats.get("text_pieces", 0) < MIN_TEXT_PIECES:
        out.append("文本谱音高只核过 %d 份（下限 %d）：简谱音高这一轴本次未覆盖"
                   % (stats.get("text_pieces", 0), MIN_TEXT_PIECES))
    if stats.get("text_notes", 0) < MIN_TEXT_NOTES:
        out.append("文本谱只读出 %d 个音高（下限 %d）"
                   % (stats.get("text_notes", 0), MIN_TEXT_NOTES))
    if stats.get("text_skip", 0):
        out.append("有 %d 份文本谱因各声部小节数不一致且谱中有转调而未核"
                   % stats["text_skip"])
    if stats.get("player_pieces", 0) < MIN_PLAYER_PIECES:
        out.append("试听 PLAY 音高只核过 %d 份（下限 %d）：网页试听这一轴本次未覆盖"
                   % (stats.get("player_pieces", 0), MIN_PLAYER_PIECES))
    if stats.get("player_notes", 0) < MIN_PLAYER_NOTES:
        out.append("试听 PLAY 只读出 %d 个音高（下限 %d）"
                   % (stats.get("player_notes", 0), MIN_PLAYER_NOTES))
    if stats.get("bend_pieces", 0) < MIN_BEND_PIECES:
        out.append("弯音素材只核过 %d 份（下限 %d）：弯音修正这一轴本次未覆盖"
                   % (stats.get("bend_pieces", 0), MIN_BEND_PIECES))
    if stats.get("bend_notes", 0) < MIN_BEND_NOTES:
        out.append("弯音素材只核到 %d 颗音（下限 %d）"
                   % (stats.get("bend_notes", 0), MIN_BEND_NOTES))
    if stats.get("bends_made", 0) <= 0:
        out.append("这一趟一颗 0xE0 都没造出来：样本里没有弯音，判据在空转")
    if stats.get("deep_pieces", 0) < MIN_DEEP_PIECES:
        out.append("深侧调号只核过 %d 份（下限 %d）：±4..±7 这一轴本次未覆盖"
                   % (stats.get("deep_pieces", 0), MIN_DEEP_PIECES))
    if len(stats.get("deep_fifths", ())) < MIN_DEEP_FIFTHS:
        out.append("深侧调号只造出 %d 种（下限 %d）：有 sf 值没进样本"
                   % (len(stats.get("deep_fifths", ())), MIN_DEEP_FIFTHS))
    if stats.get("timing_pieces", 0) < MIN_TIMING_PIECES:
        out.append("试听时值只核过 %d 份（下限 %d）：起点 / 时值这一列本次未覆盖"
                   % (stats.get("timing_pieces", 0), MIN_TIMING_PIECES))
    if stats.get("timing_notes", 0) < MIN_TIMING_NOTES:
        out.append("试听时值只核到 %d 颗音（下限 %d）"
                   % (stats.get("timing_notes", 0), MIN_TIMING_NOTES))
    if stats.get("pitch_transposed", 0) < MIN_PITCH_TRANSPOSED:
        out.append("带 --transpose 的样本只有 %d 份（下限 %d）"
                   % (stats.get("pitch_transposed", 0), MIN_PITCH_TRANSPOSED))
    if len(stats.get("divisions", ())) < 2:
        out.append("division 只出现过 %d 种（下限 2）"
                   % len(stats.get("divisions", ())))
    return out


def render_player_html(exe, mid, opts):
    """只渲染一份**带播放数据**的 HTML（`--player`）。

    三端那次刻意不带 `--player`：主趟的 HTML 要逐字节保持原样，新加的判据
    不许改变已有判据看到的产物（#50：新的一趟不混进主趟）。这份产物只服务
    「试听音高」这一条判据，跑一次约 0.1 秒。
    """
    with tempfile.TemporaryDirectory() as td:
        h = os.path.join(td, "h.html")
        subprocess.run([exe, mid, "--html", h, "--player"] + list(opts),
                       capture_output=True, timeout=120, check=True)
        return open(h, encoding="utf-8", errors="replace").read()


def audit(exe, count=None, seed=None, keep=False, stats=None, known=(),
          poly=False, bend=False, fifths_range=(-3, 3), deep=False):
    """跑若干份随机小曲，返回 (违规列表, 统计, 保留目录或 None)。

    `known` 是「已知边界」的 (seed, 份内序号) 集合：命中的那一份仍然进违规
    列表（判据归判据），但**不打印成 [FAIL]**——同一份报告里不能一句说
    「已知边界」、另一句冒充「失败」（#37）。
    """
    stats = new_stats() if stats is None else stats
    bad = []
    td = tempfile.mkdtemp(prefix="m2j-rand-")
    runs = ([(seed, count)] if seed is not None
            else [(s, PER_SEED if count is None else count) for s in SEEDS])
    idx = 0
    for sd, n in runs:
        rng = random.Random(sd)
        for k in range(n):
            div = 480 if rng.random() < 0.75 else rng.choice(
                [96, 192, 240, 384, 960, 1024])
            # 半数素材加人性化抖动：只晚到 0~15 tick（真实演奏的提前量）。
            # 深侧调号那一趟按 8 个 sf 值轮转：覆盖到几种由 k 算出来，不靠抽签。
            fixed = KEY_DEEP[k % len(KEY_DEEP)] if deep else None
            data, gen = build_piece(rng, div,
                                    jitter=15 if rng.random() < 0.5 else 0,
                                    poly=poly, bend=bend,
                                    fifths_range=fifths_range,
                                    fifths_fixed=fixed)
            # 弯音那一趟固定用默认选项：`--transpose` 会把音高整体平移，而源侧
            # 的弯音模型（`bend_pitches`）算的是「原调 + 弯音修正」，两者叠在
            # 一起时先平移还是先修正由产品内部的先后决定——那是另一条轴，不该
            # 混进「弯音修正对不对」这条判据里（#18：一计数器一成因）。
            # 弯音 / 深侧调号两趟都固定默认选项：`--transpose` 会把调号整体平移，
            # 混进来就分不清红的是「调号」还是「移调」（#18 一计数器一成因）。
            opts = [] if (bend or deep) else random_opts(rng)
            stats["divisions"].add(div)
            stats["bars"] += gen["bars"]
            stats["triplets"] += gen["triplets"]
            stats["crossbar"] += gen["crossbar"]
            stats["poly_bass"] += gen["poly_bass"]
            stats["bends_made"] += gen["bends"]
            bends_here = gen["bends"]
            if poly:
                stats["poly_pieces"] += 1
            if bend:
                stats["bend_pieces"] += 1
            stats["meters"] |= gen["meters"]
            if deep:
                stats["deep_pieces"] += 1
                stats["deep_fifths"] |= gen["fifths"]
            stats["option_args"] += len(opts)
            if opts:
                stats["pieces_with_opts"] += 1
            mid = os.path.join(td, "p%03d.mid" % idx)
            with open(mid, "wb") as f:
                f.write(data)
            tag = "p%03d (div=%d%s)" % (idx, div,
                                        " " + " ".join(opts) if opts else "")
            try:
                tl, hh, xx = CT.render_three_ends(exe, mid, opts)
            except subprocess.CalledProcessError as e:
                bad.append("%s: CLI 失败 %s" % (tag, e))
                idx += 1
                continue
            # --verify 单独再跑一次：三端产物那次为了让 options 生效没带 --verify
            p = subprocess.run([exe, mid, "--verify", "--no-midi-lyrics"] + opts,
                               capture_output=True, text=True, errors="replace")
            report = (p.stdout or "") + (p.stderr or "")
            errs = report_errors(p.returncode, report)
            errs += measure_report(report, stats)
            if bend and bends_here <= 0:
                errs.append("%s: 这一份一颗弯音都没造出来——判据在空样本上"
                            "「通过」说明不了任何事（#28）" % tag)
            errs += ["%s / %s" % b
                     for b in CT.compare_outputs(os.path.basename(mid),
                                                 tl, hh, xx, stats)]
            # v1.246.0：音高真值。用的是同一批产物里的 MusicXML 文本，不另
            # 外多跑一次 CLI——判据换尺子，不是换样本。
            #
            # v1.249.0：弯音那一趟换成 `audit_bend`。谱面记的是**弯音修正后**的
            # 音高，音号本来就不等于源文件的音号，拿原始音高去比必然全红；模型
            # 独立可算（端口隔离 → RPN 范围 → 区间均值/保持值回落 → 整八度折回），
            # 所以这一类的要求比不弯那类更严：**逐个相等**，不许凭空多也不许少。
            if bend:
                errs += bend_pitch_errors(tag, mid, xx, stats)
            else:
                errs += pitch_truth_errors(tag, mid, xx, opts, stats)
            # v1.247.0：文本谱那一腿。`tl` 是同一批产物里的文本谱，不另跑一次
            # CLI——判据换尺子，不是换样本。颗数不比（同音合并 + 量化两级会让
            # 颗数变化），比的是音高多重集方向、音高集合、以及小标题声明数。
            terrs, tskip = PT.text_pitch_errors(tag, "\n".join(tl), xx, stats)
            errs += terrs
            if tskip:
                stats["text_skip"] += 1
                errs.append("%s: 文本谱未核（%s）" % (tag, tskip))
            # v1.248.0：试听那一腿。网页 PLAY JSON 的音高与同一份 MusicXML
            # 的 `<pitch>` 逐个对账——三条路径（文本谱 / 谱面 / 试听）都从同一
            # 份解析结果长出来，但分摊在两套 writer 里，分叉只有逐条比才看得见。
            try:
                ph = render_player_html(exe, mid, opts)
            except subprocess.CalledProcessError as e:
                errs.append("%s: --player 渲染失败 %s" % (tag, e))
            else:
                errs += player_pitch_errors(tag, xx, ph, stats)
                # v1.250.0：同一条腿的第二列（起点 / 时值）。两份产物都已经在手，
                # 判据只多读几个字段——不另跑 CLI，也不改主趟看到的产物（#50）。
                errs += player_timing_errors(tag, xx, ph, stats)
            stats["pieces"] += 1
            stats["fixtures"] += 1
            if errs:
                bad.append("%s: %s" % (tag, "；".join(errs[:4])))
                stats.setdefault("bad_keys", set()).add((sd, k))
                if (sd, k) in known:
                    print("   [已知边界] %s —— %s" % (tag, KNOWN_BAD[(sd, k)]))
                else:
                    for ln in errs[:6]:
                        print("   [FAIL] " + ln)
            idx += 1
    return bad, stats, (td if keep or bad else None)


def known_boundary_errors(bad_keys, registry=None):
    """已知边界登记册的双向判据，返回违规列表。

    名单外的红是回归；名单里的不再红说明已经修好，必须把那条从 KNOWN_BAD
    删掉——否则下一处真回归会被一条过期的「已知边界」挡住。

    registry 只为自测存在：真名单现在是空的，不自测就没法构造非空名单，
    三条判据会全部空转（#32：数不出项数 = 判据空转）。
    """
    got = set(bad_keys)
    reg = set(KNOWN_BAD) if registry is None else set(registry)
    out = []
    for sd, k in sorted(got - reg):
        out.append("回归：seed %d 第 %d 份变红，不在已知边界名单里" % (sd, k))
    for sd, k in sorted(reg - got):
        out.append("已知边界不再复现：seed %d 第 %d 份——修好了就从 KNOWN_BAD 删掉这条"
                   % (sd, k))
    return out


def self_test():
    # 自测只验本脚本自己的判据与生成器，不调 CLI（CI 里单独跑全量）。
    n = 0
    failed = []

    def ck(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            failed.append(msg)

    # 1) 生成器确定性：同种子逐字节相同，跨种子不同
    a, sa = build_piece(random.Random(7), 480)
    b, sb = build_piece(random.Random(7), 480)
    c, _ = build_piece(random.Random(8), 480)
    ck(a == b, "同种子必须逐字节相同（确定性是回归测试的前提）")
    ck(a != c, "不同种子必须生成不同的小曲")
    ck(a[:4] == b"MThd" and a[8:10] == b"\x00\x01", "SMF 头：MThd + format 1")
    ck(struct.unpack(">H", a[10:12])[0] == struct.unpack(">H", a[10:12])[0],
       "轨数可读")
    ck(struct.unpack(">H", a[12:14])[0] == 480, "division 写进头里 = 480")

    # 2) 生成器覆盖：三连音只在 div%3==0 时出现；拍号 / 小节数可统计
    ck(sa["bars"] >= 2, "至少 2 小节：%r" % sa["bars"])
    ck(sa["notes_made"] > 0, "至少发过一个音：%r" % sa["notes_made"])
    _, s1024 = build_piece(random.Random(7), 1024)
    ck(s1024["triplets"] == 0, "div=1024 不能被 3 整除，不许有三连音")
    _, s960 = build_piece(random.Random(11), 960)
    ck(isinstance(s960["triplets"], int) and s960["triplets"] >= 0,
       "三连音计数是真数出来的")
    # 跨小节长音：docstring 从 v1.232 起就写着，实现直到 v1.239 才真造
    # （夹在小节线内 → 200 份 0 颗）。生成器一旦又把它关掉，这里先红。
    cross_total = sum(build_piece(random.Random(k), 480)[1]["crossbar"]
                      for k in range(20))
    ck(cross_total >= 5,
       "20 份里必须真造出跨小节长音，实测 %d 颗" % cross_total)

    # 同轨双声部：poly=False 时一颗都不许有（默认路径的样本要逐字节稳定，
    # 已知边界登记册认的就是那几份的具体字节）；poly=True 时必须真叠上。
    plain_bass = sum(build_piece(random.Random(k), 480)[1]["poly_bass"]
                     for k in range(20))
    ck(plain_bass == 0,
       "poly=False 时不许造同轨低音（默认样本必须逐字节不变），实测 %d 颗"
       % plain_bass)
    poly_bass = sum(build_piece(random.Random(k), 480, poly=True)[1]["poly_bass"]
                    for k in range(20))
    ck(poly_bass >= 20,
       "poly=True 时 20 份里必须真造出同轨叠音，实测 %d 颗" % poly_bass)

    # 深侧调号那一趟（v1.264.0）：清单定义 / 轮转覆盖 / 默认一侧不许被悄悄扩。
    # 第四条是防空转的：把默认范围改成 -7..+7 会让主趟 120 份的产物全变，
    # 已知边界登记册（按 seed+序号认具体字节）当场失效，而且「深侧」这个
    # 判据会变成「顺带抽到就覆盖」，回到没判据的状态（#32）。
    ck(len(set(KEY_DEEP)) == 8 and all(abs(f) >= 4 for f in KEY_DEEP),
       "深侧调号清单必须是 8 个 |sf|>=4 的值：%r" % (KEY_DEEP,))
    seen = set()
    for k in range(len(KEY_DEEP) * 3):
        _, g = build_piece(random.Random(k), 480,
                           fifths_fixed=KEY_DEEP[k % len(KEY_DEEP)])
        seen |= {f for f, _m in g["fifths"]}
    ck(seen == set(KEY_DEEP), "深侧轮转必须每个 sf 都造到：%r" % (seen,))
    _, gfix = build_piece(random.Random(3), 480, fifths_fixed=-5)
    ck({f for f, _m in gfix["fifths"]} == {-5},
       "fifths_fixed 必须真的压住随机取值：%r" % (gfix["fifths"],))
    shallow = set()
    for k in range(20):
        shallow |= {f for f, _m in
                    build_piece(random.Random(100 + k), 480)[1]["fifths"]}
    ck(all(-3 <= f <= 3 for f in shallow) and len(shallow) >= 5,
       "默认路径仍是 -3..+3（主趟产物必须逐字节不变），实测 %r" % (shallow,))

    # 3) 报告判据：缺行 / 有 FAIL / 非零 rc 都必须报错
    good = "x.mid: 输出自检通过：1 个 part × 2 小节\nx.mid: 文本谱核对 1 行 / 2 小节"
    ck(report_errors(0, good) == [], "完整报告 + rc=0 应无错：%r"
       % (report_errors(0, good),))
    ck(len(report_errors(1, good)) == 1, "rc!=0 要报")
    ck(len(report_errors(0, good.replace("输出自检通过", "自检略"))) == 1,
       "缺「输出自检通过」要报")
    ck(len(report_errors(0, good.replace("文本谱核对", "文本谱略"))) == 1,
       "缺「文本谱核对」要报")
    ck(len(report_errors(0, good + "\n  [FAIL] 第 1 行谱 第 2 小节")) == 1,
       "报告里的 [FAIL] 要报")

    # 4) 报告侧实测量：读不出音符数 = 没核到，不许当通过
    st = new_stats()
    ck(measure_report(good, st) != [], "没有「共提取 N 个音符」要报未核")
    ck(measure_report("共提取 0 个音符、3 小节时值守恒", st) != [],
       "音符数 0 要报未核")
    ck(measure_report("共提取 12 个音符、3 小节时值守恒、4 小节时值守恒",
                      st) == [], "正常报告不报错")
    ck(st["notes"] == 12 and st["bars_checked"] == 7,
       "实测量按报告里的数累加：音符 %r / 小节 %r"
       % (st["notes"], st["bars_checked"]))

    # 5) 覆盖判据：每种实测量掉到 0 都要报未核；齐全时不报
    full = new_stats()
    full.update(pieces=MIN_PIECES, fixtures=MIN_PIECES, notes=MIN_NOTES,
                bars_checked=MIN_BARS, triplets=MIN_TRIPLET_GROUPS,
                option_args=MIN_OPTION_ARGS, meter_cmp=MIN_THREE_WAY_METER_CMP,
                crossbar=MIN_CROSSBAR, poly_pieces=MIN_POLY_PIECES,
                poly_bass=MIN_POLY_BASS, pitch_pieces=MIN_PITCH_PIECES,
                pitch_notes=MIN_PITCH_NOTES,
                text_pieces=MIN_TEXT_PIECES, text_notes=MIN_TEXT_NOTES,
                player_pieces=MIN_PLAYER_PIECES, player_notes=MIN_PLAYER_NOTES,
                bend_pieces=MIN_BEND_PIECES, bend_notes=MIN_BEND_NOTES,
                bends_made=MIN_BEND_PIECES,
                deep_pieces=MIN_DEEP_PIECES,
                deep_fifths={(f, False) for f in KEY_DEEP},
                timing_pieces=MIN_TIMING_PIECES, timing_notes=MIN_TIMING_NOTES,
                pitch_transposed=MIN_PITCH_TRANSPOSED,
                html_tracks=10, divisions={480, 960}, meters={(4, 4)})
    ck(coverage_errors(full) == [], "覆盖齐全时不许报未核：%r"
       % (coverage_errors(full),))
    for key in ("pieces", "notes", "bars_checked", "triplets", "option_args",
                "html_tracks", "meter_cmp", "crossbar", "poly_pieces",
                "poly_bass", "pitch_pieces", "pitch_notes",
                "text_pieces", "text_notes", "pitch_transposed",
                "player_pieces", "player_notes",
                "bend_pieces", "bend_notes", "bends_made", "deep_pieces",
                "timing_pieces", "timing_notes"):
        broke = dict(full)
        broke[key] = 0
        ck(len(coverage_errors(broke)) >= 1, "%s=0 必须报未核" % key)
    # deep_fifths 是集合，不是计数：掉到 7 种就要报（「8 个 sf 值有一个没进样本」）
    few = dict(full)
    few["deep_fifths"] = {(f, False) for f in KEY_DEEP[:7]}
    ck(any("深侧调号只造出 7 种" in e for e in coverage_errors(few)),
       "深侧调号少一种必须报：%r" % (coverage_errors(few),))
    # 空统计必须把**每一条**判据都报出来，所以这里数的是确切条数而不是
    # 「六条以上」：v1.247 给这道守卫加了文本谱音高的两条下限，原来那句
    # 「六条以上」照旧成立、`full` 里却没补这两项，于是「覆盖齐全时不许
    # 报未核」当场红——判据加了、自测的名单没跟着加，自测就成了空转
    # （#32：数不出项数就是判据空转）。确切条数还会在下次加判据时红一次，
    # 那正是提醒：新判据要连同它的负向用例一起进来。
    # 18 条 = 本趟自己的 15 条 + 从 check_three_way 借来的三条（素材 / 文本谱
    # ↔HTML / 逐小节名义拍号候选），同源不各写一份（#22）。
    # v1.248.0 加了试听音高的两条下限，18 → 20（#57 的教训：判据加了，这个数
    # 也得跟着加，否则「空统计」那条判据就少报两条还照样绿）。
    # v1.249.0 又加了弯音那一趟的三条（份数 / 颗数 / 一条 0xE0 都没造出来），
    # 20 → 23；三条都是「这一轴本次未覆盖」的不同说法，缺一条就等于默认
    # 「弯音那趟没跑也算通过」。
    # v1.250.0 又加了试听时值的两条（份数 / 颗数），23 → 25。
    # v1.264.0 又加深侧调号的两条（份数 / 造出几种 sf），25 → 27。
    EMPTY_ERR_ITEMS = 27
    ck(len(coverage_errors(new_stats())) == EMPTY_ERR_ITEMS,
       "空统计必须把 %d 条判据全部报出来，实报 %d 条：%r"
       % (EMPTY_ERR_ITEMS, len(coverage_errors(new_stats())),
          coverage_errors(new_stats())))
    # 转调跳过是「未核」不是「通过」(#36)：只要有一份被跳过就要说一声
    skipped = dict(full)
    skipped["text_skip"] = 1
    ck(any("转调" in e for e in coverage_errors(skipped)),
       "有一份文本谱因转调未核时必须报：%r" % (coverage_errors(skipped),))
    ck(not any("转调" in e for e in coverage_errors(full)),
       "一份都没跳过时不许报转调：%r" % (coverage_errors(full),))
    # 三端那三条判据必须来自 check_three_way（同源，不是各写一份）
    only_tw = dict(full)
    only_tw["fixtures"] = 0
    ck(any("三端" in e for e in coverage_errors(only_tw)),
       "fixtures=0 时要用 check_three_way 的判据报未核：%r"
       % (coverage_errors(only_tw),))
    # division 单一是「轴没覆盖」，不是失败样本
    one_div = dict(full)
    one_div["divisions"] = {480}
    ck(any("division" in e for e in coverage_errors(one_div)),
       "division 只有一种要报未核：%r" % (coverage_errors(one_div),))

    # 5b) 试听那一腿（v1.248.0）：判据本身在 check_xml_player_pitch（同源，
    # 那边有 28 项自测守着），这里只核**接线**——统计口径与「读不到 PLAY 就
    # 不算核过一份」这两件事，正是新判据最容易空转的地方（#39）。
    xml1 = ('<score-partwise><part id="P1"><measure number="1">'
            '<note><pitch><step>C</step><octave>4</octave></pitch>'
            '<duration>1</duration></note>'
            '<note><pitch><step>E</step><octave>4</octave></pitch>'
            '<duration>1</duration></note>'
            '</measure></part></score-partwise>')

    def play(*ps):
        return ('<script>var M2J_PLAY = {"notes": %s};</script>'
                % json.dumps([[0, 1, p, 0, 96] for p in ps]))

    st3 = new_stats()
    ck(player_pitch_errors("p000", xml1, play(60, 64), st3) == [],
       "谱面与试听一致时不报错")
    ck(st3["player_pieces"] == 1 and st3["player_notes"] == 2,
       "试听实测量按谱面条数累加：%r" % ({k: st3[k] for k in
                                        ("player_pieces", "player_notes")},))
    errs = player_pitch_errors("p000", xml1, play(60, 65), new_stats())
    ck(len(errs) == 1 and "音高多重集不一致" in errs[0],
       "试听听错一颗要报出来：%r" % (errs,))
    st4 = new_stats()
    ck(player_pitch_errors("p000", xml1, "<html>没有播放器</html>", st4) != []
       and st4["player_pieces"] == 0,
       "读不到 PLAY 数据时不算「核过一份」：%r" % (st4["player_pieces"],))

    # 5c) 试听时值那一列（v1.250.0）：同样只核接线——判据本身在
    # check_xml_player_pitch（那边 42 项自测），这里核「统计怎么走」与
    # 「带倚音的份算未核、不算核过」这两件最容易空转的事（#36 / #39）。
    xml2 = ('<score-partwise><part id="P1"><measure number="1">'
            '<attributes><divisions>480</divisions></attributes>'
            '<note><pitch><step>C</step><octave>5</octave></pitch>'
            '<duration>480</duration></note>'
            '<note><pitch><step>D</step><octave>5</octave></pitch>'
            '<duration>480</duration></note>'
            '</measure></part></score-partwise>')

    def play2(*items, div=480):
        return ('<script>var M2J_PLAY = {"division": %d, "notes": %s};</script>'
                % (div, json.dumps([list(i) for i in items])))

    st5 = new_stats()
    ck(player_timing_errors("p000", xml2, play2([0, 480, 72], [480, 480, 74]),
                            st5) == [],
       "起点与时值逐个相等时不报错")
    ck(st5["timing_pieces"] == 1 and st5["timing_notes"] == 2
       and st5["timing_grace"] == 0,
       "时值实测量按谱面颗数累加：%r"
       % ({k: st5[k] for k in ("timing_pieces", "timing_notes", "timing_grace")},))
    # 音高没动、只挪起点：音高判据看不出来，这一条必须红（否则这一列等于没接）
    errs = player_timing_errors("p000", xml2, play2([0, 480, 72], [720, 480, 74]),
                                new_stats())
    ck(len(errs) == 1 and "起点 / 时值不一致" in errs[0],
       "只挪起点也要报出来：%r" % (errs,))
    st6 = new_stats()
    grace_xml = xml2.replace(
        '<note><pitch><step>C</step><octave>5</octave></pitch><duration>480</duration></note>',
        '<note><grace/><pitch><step>C</step><octave>5</octave></pitch></note>')
    errs = player_timing_errors("p000", grace_xml,
                                play2([0, 40, 72], [0, 480, 74]), st6)
    ck(errs == [] and st6["timing_pieces"] == 0 and st6["timing_grace"] == 1,
       "带倚音的份报未核（不当错误、不计入核过）：%r / %r"
       % (errs, {k: st6[k] for k in ("timing_pieces", "timing_grace")},))

    # 6) 三端判据真的会响：同一份谱把 HTML 拍号改掉，compare_outputs 必须报
    tl = ["拍号=4/4", "[Lead] (4 音符)", "1 2 3 4  |", "5 6 7 1  |",
          "2 3 4 5  |"]
    xx = ('<?xml version="1.0"?><score-partwise version="4.0"><part-list>'
          '<score-part id="P1"><part-name>Lead</part-name></score-part>'
          '</part-list><part id="P1"><measure number="1"><attributes>'
          '<time><beats>4</beats><beat-type>4</beat-type></time></attributes>'
          '</measure><measure number="2"/><measure number="3"/></part>'
          '</score-partwise>')
    # 注意：HTML 全局拍号取自 `<div class="meta">`（双引号是 writer 的真实写法，
    # 也是 check_three_way.html_global_meter 的判据形状），别用单引号构造样本。
    hh_ok = ('<div class="m2j"><div class="meta">4/4</div>'
             "<div class='track'><span class='measure'></span>"
             "<span class='measure'></span><span class='measure'></span>"
             "</div></div>")
    hh_bad = hh_ok.replace("4/4", "3/4")
    st2 = {}
    flat = ["\t".join(tl)]
    ck(CT.compare_outputs("t1", tl, hh_ok, xx, st2) == [],
       "三端一致时不许报错：%r" % (CT.compare_outputs("t1", tl, hh_ok, xx),))
    ck(CT.compare_outputs("t1", tl, hh_bad, xx) != [],
       "HTML 拍号被改掉必须报错（负向验证）")

    # 7) 已知边界登记册：名单外的红要报回归，名单里的不再红要报「已修好」
    #
    # 用合成名单（{7: 3}）而不是真名单：v1.243.0 把真名单清空之后，
    # 拿真名单跑这三条全是空转（空集合减空集合永远是空）——判据看着还在，
    # 其实一个方向都判不出来了（#32）。
    SYNTH = {(7, 3)}
    ck(known_boundary_errors(SYNTH, SYNTH) == [],
       "名单内全红时不报错：%r" % (known_boundary_errors(SYNTH, SYNTH),))
    ck(len(known_boundary_errors(SYNTH | {(7, 4)}, SYNTH)) == 1,
       "名单外新增一处红必须报回归")
    ck(len(known_boundary_errors(set(), SYNTH)) == 1,
       "名单里的那一份不再红时必须提示删掉这条（否则过期条目会挡住真回归）")
    # 空名单 + 空名单不许报错（真名单现在是空的，这条是它的常态）
    ck(known_boundary_errors(set(), set()) == [], "空名单不报错")
    # 真名单为空时，任何红都必须是回归而不是「已知边界」
    ck(len(known_boundary_errors({(121, 38)})) == 1 if not KNOWN_BAD else True,
       "真名单为空时 seed 121 第 38 份再红就是回归")

    # 8) 音高真值（v1.246.0）：平移量从选项里读、越界两侧一起剔、
    #    多一颗少一颗都要报。三条都只吃内存里的数据，不调 CLI。
    ck(transpose_of(["--bars", "2", "--transpose", "+5"]) == 5,
       "移调量从选项里读出来")
    ck(transpose_of(["--transpose", "-7"]) == -7, "负移调要读成负数")
    ck(transpose_of([]) == 0 and transpose_of(["--gong", "C"]) == 0,
       "没有 --transpose 时是 0，不许默认成别的数")
    # 「--transpose」是最后一个元素（缺实参）时不许崩，也不许瞎猜
    ck(transpose_of(["--transpose"]) == 0, "选项缺实参时退回 0，不抛异常")
    ck(shifted_pitches({60: 2, 61: 1}, 5) == {65: 2, 66: 1},
       "平移就是把整张多重集搬过去")
    st_clip = new_stats()
    ck(shifted_pitches({125: 3}, 5, st_clip) == {} and
       st_clip["pitch_clipped"] == 3,
       "推出 0~127 的音两侧一起剔除，并单独记账（不许悄悄消失）")
    # 判据的两头都要响：多一颗、少一颗。用改写过的 XML 文本构造，
    # 走的是同一个 pitch_truth_errors（不另写一份比较逻辑，#21）。
    ck(pitch_truth_errors("t", "no-such-file.mid", "", [], new_stats()) != [],
       "源文件打不开时必须报未核，不许当通过")
    mid_one = os.path.join(tempfile.mkdtemp(prefix="m2j-st-"), "one.mid")
    t1 = MF.Track()
    t1.add(0, MF.meta(0x58, bytes([4, 2, 24, 8])))
    t1.note(0, 60, 80, 0, 480)
    open(mid_one, "wb").write(
        b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + t1.render())

    def xnote(step, octv):
        return ("<note><pitch><step>%s</step><octave>%d</octave></pitch>"
                "</note>" % (step, octv))

    xml_one = "<score-partwise><part id=\"P1\">" + xnote("C", 4) + "</part>"
    st_p = new_stats()
    ck(pitch_truth_errors("t", mid_one, xml_one, [], st_p) == [],
       "谱面与源文件逐个相等时不许报错")
    ck(st_p["pitch_pieces"] == 1 and st_p["pitch_notes"] == 1,
       "核过多少份 / 多少颗音，按实数记账：%r" % (st_p,))
    ck(pitch_truth_errors("t", mid_one, xml_one + xnote("D", 4), [],
                          new_stats()) != [],
       "谱面凭空多一颗音必须报（多音）")
    ck(pitch_truth_errors("t", mid_one, "<score-partwise></score-partwise>",
                          [], new_stats()) != [],
       "源文件里的音静默消失必须报（少音）")
    # 移调：源 60 号音，谱面 65 号音 + --transpose +5 时必须判相等
    ck(pitch_truth_errors("t", mid_one,
                          xml_one.replace("<step>C</step>", "<step>F</step>"),
                          ["--transpose", "+5"], new_stats()) == [],
       "移调样本按选项里的 N 平移后再比（两侧同一口径）")
    # v1.263.0：报告分桶。空桶判据必须点名，正常空档只计数不报错；
    # 三条提示共用一个前缀，必须各取各的不串。
    HOLE = "提示：2 处小节的拍数与拍号之差，正好等于「印不出来的空档」"
    GRID = "提示：1 处小节拍数不满——MIDI 里的音头 / 时值不在 1/8 拍网格上"
    APR = "提示：3 处小节拍数不满，差额与另外两种成因（档位吸附、印不出来的空档）都对不上账"
    head = "共提取 10 个音符 (division=480, 拍号=4/4)\n、4 小节时值守恒\n"
    st = new_stats()
    ck(measure_report(head + HOLE, st) == [],
       "只有空档时零错误（这一桶正常一定有样本）")
    ck(st["hole_places"] == 2, "空档处数计进统计（实测 %d）" % st["hole_places"])
    e = measure_report(head + GRID, new_stats())
    ck(any("approxGrid 不该有样本" in x for x in e),
       "approxGrid 非空不许放行（报告会说「不是缺陷」）：%s" % e)
    e = measure_report(head + APR, new_stats())
    ck(any("approx 不该有样本" in x for x in e), "approx 非空不许放行：%s" % e)
    st3 = new_stats()
    e = measure_report(head + HOLE + "\n" + GRID + "\n" + APR, st3)
    ck(len(e) == 2 and st3["hole_places"] == 2,
       "三条提示同时出现时各取各的（空档 %d 处、报错 %d 条，应为 2 / 2）"
       % (st3["hole_places"], len(e)))
    ck(measure_report(head, new_stats()) == [] and MIN_HOLE_PLACES > 0,
       "没有提示行时只计数不报错（下限另判）")

    print("check_random_score self-test: %d 项，%d 失败" % (n, len(failed)))
    for f in failed:
        print("  [FAIL] " + f)
    return 0 if not failed else 1


def main():
    if "--self-test" in sys.argv:
        return self_test()

    exe = default_exe()
    if "--exe" in sys.argv:
        exe = sys.argv[sys.argv.index("--exe") + 1]
    count = None
    seed = None
    if "--count" in sys.argv:
        count = int(sys.argv[sys.argv.index("--count") + 1])
    if "--seed" in sys.argv:
        seed = int(sys.argv[sys.argv.index("--seed") + 1])

    bad, stats, keep_dir = audit(exe, count, seed, "--keep" in sys.argv)
    for line in bad:
        print("[FAIL] " + line)

    # 第二趟：同一批种子，但旋律轨里压一条左手低音（同轨双声部，v1.242.0）。
    # 单独一趟而不是混进主趟，是因为主趟的样本要逐字节稳定——已知边界登记册
    # 认的就是那几份的具体字节（#49 的登记册是双向判据，样本一变就整册失效）。
    #
    # 趟次跟着 --seed / --count 走：取证时用 `--count 40 --seed 7` 也要求这一趟
    # 有样本，否则覆盖判据会把「探针用法」判成未核。
    poly_bad, _, _ = audit(exe, count, seed, False, stats, (), poly=True)
    for line in poly_bad:
        print("[FAIL] " + line)

    # 第三趟（v1.249.0）：同一条旋律轨上挂弯音（0xE0 + RPN 范围）。单独一趟、
    # 且只用默认选项——弯音修正与 `--transpose` 的先后是另一条轴，混进来就
    # 分不清红的是哪一条（与同轨双声部那趟同一个理由）。
    bend_bad, _, _ = audit(exe, count, seed, False, stats, (), bend=True)
    for line in bend_bad:
        print("[FAIL] " + line)

    # 第四趟（v1.264.0）：深侧调号（±4..±7）。生成器默认只在 -3..+3 上写调号
    # meta，深侧从来没进过随机判据；这一趟固定默认选项、按 8 个 sf 值轮转，
    # 判据与主趟完全相同（三端 + --verify），变化的只有「调号落在哪一侧」——
    # 所以红的是调号这一轴，不是选项或节奏（#18）。
    deep_bad, _, _ = audit(exe, count, seed, False, stats, (), deep=True)
    for line in deep_bad:
        print("[FAIL] " + line)
    if keep_dir:
        print("失败/保留样本目录：" + keep_dir)

    # 全量跑（没指定 --seed / --count）时补一趟已知边界：只跑取证用的那 40 份，
    # 判据是双向的（见 known_boundary_errors）。单独指定 seed 时不带这趟，
    # 免得探针用法被登记册判红。
    kb = []
    if seed is None and count is None:
        _kb_bad, kb_stats, _ = audit(exe, KNOWN_BAD_PIECES, KNOWN_BAD_SEED,
                                     known=set(KNOWN_BAD))
        kb = known_boundary_errors(kb_stats.get("bad_keys", set()))
        for line in kb:
            print("[FAIL] " + line)

    cov = coverage_errors(stats)
    for c in cov:
        print("[未核] " + c)
    hole_low = stats.get("hole_places", 0) < MIN_HOLE_PLACES
    if hole_low:
        print("[FAIL] 报告侧只核到 %d 处「印不出来的空档」（下限 %d）——三条"
              "提示的形状可能变了，空桶判据在空样本上「通过」说明不了任何事"
              % (stats.get("hole_places", 0), MIN_HOLE_PLACES))
    if bad or poly_bad or bend_bad or deep_bad or kb or hole_low:
        print("随机小曲自检失败：%d 份（核过 %d 份 / %d 个音符）"
              % (len(bad) + len(poly_bad) + len(bend_bad) + len(deep_bad)
                 + len(kb),
                 stats["pieces"], stats["notes"]))
        return 1
    if cov:
        print("随机小曲守卫未核：%s" % "；".join(cov))
        return 1
    print("随机小曲守卫通过：核过 %d 份 / %d 个音符 / %d 小节拍数守恒 / "
          "%d 处逐小节拍号 / %d 组三连音 / %d 颗跨小节长音 / %d 个同轨低音 / "
          "%d 份同轨双声部 / %d 个小节 / %d 个选项实参 / %d 种 division / "
          "%d 种拍号 / 音高对账 %d 份 %d 颗（其中 %d 份带移调、%d 颗越界剔除）/ "
          "文本谱音高 %d 份 %d 颗 / 试听音高 %d 份 %d 颗 / "
          "试听时值 %d 份 %d 颗（%d 份带倚音未核）/ "
          "弯音 %d 份 %d 颗（挂了 %d 条 0xE0）/ 深侧调号 %d 份 %d 种（%s）/ "
          "报告分桶：空档 %d 处、approxGrid 0 处、归不了因 0 处"
          % (stats["pieces"], stats["notes"], stats["bars_checked"],
             stats["meter_cmp"], stats["triplets"], stats["crossbar"],
             stats["poly_bass"], stats["poly_pieces"], stats["bars"],
             stats["option_args"], len(stats["divisions"]),
             len(stats["meters"]), stats["pitch_pieces"],
             stats["pitch_notes"], stats["pitch_transposed"],
             stats["pitch_clipped"], stats["text_pieces"], stats["text_notes"],
             stats["player_pieces"], stats["player_notes"],
             stats["timing_pieces"], stats["timing_notes"], stats["timing_grace"],
             stats["bend_pieces"], stats["bend_notes"], stats["bends_made"],
             stats["deep_pieces"], len({f for f, _m in stats["deep_fifths"]}),
             ",".join("%+d" % f for f in sorted({f for f, _m in
                                                 stats["deep_fifths"]})),
             stats.get("hole_places", 0)))
    if KNOWN_BAD:
        print("已知边界登记：%d 处（seed %d 的 %d 份里）——判据是双向的，"
              "名单外新增红即回归，名单内不再红即已修好"
              % (len(KNOWN_BAD), KNOWN_BAD_SEED, KNOWN_BAD_PIECES))
    else:
        print("已知边界登记：0 处（名单为空）——seed %d 的 %d 份照跑，"
              "作为 v1.243.0 修好那一处的常驻回归锚点，一处红都不许有"
              % (KNOWN_BAD_SEED, KNOWN_BAD_PIECES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
