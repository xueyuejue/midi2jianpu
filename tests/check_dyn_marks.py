#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""力度记号三端对账：文本谱印出的记号、MusicXML 的 <dynamics>、HTML 的
`.dyn` / `.dynx` 必须是同一批记号，而且落在同一个小节里。

为什么需要这条判据（v1.266.0）：

  * 三端里只有**力度记号**从没被数过。歌词有 `check_lyric_sync.py` 逐音对位，
    音高有 `check_pitch_truth.py` 三端互量，休止与附点有 `check_html_rests /
    dots`，小节结构有 `check_three_way`；而 `grep -rn '<dynamics>' tests/` 在
    v1.265.0 的仓库里一条都不命中——`<dynamics>` 与 `.dyn` 出现在 130 份素材
    的产物里，却没有任何判据看见过。
  * 力度记号的来路是一条改过 bug 的路径：`ExpressionMap::dynamicStepsInside()`
    负责「小节中途换档」。`html_writer.cpp` 里写着旧实现只在 openBar 取一次
    `dynamicAt`，中途换档会整体丢——修完之后，靠的就是肉眼与几条 smoke 断言。
  * HTML 侧有**两个类名**：`dyn`（小节起点，印在 `marks` 里）与 `dynx`（音符
    粒度，绝对定位在音头旁边）。只看一种就会漏掉另一半，而"漏掉一半"在
    "总数和三端都少一半"时看不出来——所以本脚本两种都数，并断言两种都真的
    出现过（只数到一种 = 判据在空转，#28）。

判据（逐素材）：

  A 三端同批：文本谱印出的记号多重集 == MusicXML <dynamics> == HTML（dyn +
    dynx）。任何一端多一个少一个都报。
  B 逐小节对位：按小节序号聚合的直方图，文本谱 与 MusicXML 必须逐节相等。
    总数相等而小节错位（整体前移一节、两节互换）只有这一条抓得到（#72）。
  C 词汇表不过期：产物里出现的每一个记号名都必须在 DYN_LABELS 里。产品将来
    多印一个新档位而本脚本不认识，文本谱那侧就会静默少数，A 报出来的却是
    "三端不一致"——那样归因就错了，所以单列一条。
  D 声明与实印：页眉「力度 N」字段存在 **当且仅当** 谱面真印出至少一处记号。
    不断言 N 等于实印数——一份双声部共用同一通道时，同一个事件在两条谱表上
    各印一次（`xml_structure.mid` 声明 3、实印 6），而一个 crescendo 的中间档
    会让 N 大于实印（`dyn_channels.mid` 声明 11、实印 4）。两种都合法，
    「同一个数 ≠ 同一个含义」（#70），所以这里只钉"有没有"，不钉"等不等"。
  E 关得掉：`--no-dynamics` 时三端必须一个记号都没有、页眉也不再声明力度。
    这是"尺子有牙"的证据——一个无论开关都对得上的判据等于没量。
  F 单轨选择：`--track 0/1/2` 时三端仍须同批（页眉统计按选中的轨算，而三端
    铺轨方式各不相同，这条路上最容易分叉），并断言选择真会减记号——否则
    「部分输出」这一路的判据在空转。
  G 没有音头的两条支路（v1.268.0）：换档落在**整小节休止**或**长音内部**时，
    两条支路都不经过音头。130 份素材里的换档全落在音头上，这条路径于是从没
    被核过——判据的取值域就是判据的强度（#74）。这里用
    `make_fixture.build_dyn_inside()` 在内存里造一份（不落盘），要求四个档位
    一个不少、且两处中间换档都在；`--no-dynamics` 也要把它清零。
    旧实现在这里把休止里的换档推到下一小节开头、把长音里的换档整条丢掉。
  H 第三条支路（v1.269.0）：换档落在**同小节内**一颗长音的延长线上。这条支路
    在文本谱里由一次 `emitDurationTokens()` 一口气画完（`1 - - -`），HTML 也是
    「一列画到底」，记号既没有音头可挂、也没有切点可落——旧实现推到下一列，
    曲子结束在那里就整条丢掉。样本 `make_fixture.build_marks_in_bar()`：第 2
    小节旋律一颗整小节长音，伴奏第 3 拍换和弦、旋律第 4 拍换档，要求记号仍在
    这一小节、`--verify` 拍数守恒，`--no-dynamics` 也要清零。
    同一形状再跑一份奇数 division（425）并把换档点挪到小节头过 20 tick：
    切点凑不出「两段各自正好一档」时，记号只能退到这一段的开头印——那一版
    「按原 tick 直切」会把 20 tick 的小段印成 1/32 拍，整小节印成 4.125 拍，
    产品用 `--verify` 判自己「拍数不守恒」。随机突变趟先撞到过这个形状，
    但随机样本不该是唯一的尺子，所以补一份确定性的、走 `--verify` 的。
  I 第四条支路（v1.274.0）：力度档位落在**整小节静默**处。上一版（v1.273.0）
    发现速度记号在这一路整条丢失时，同族清点发现力度也是：小节起点的档位
    只在 openBar 里印，补齐空小节路径漏了。样本
    `make_fixture.build_empty_bar_dyn()`：三小节、第 2 小节全空，CC11 在三条
    小节线分别给 f / p / ff，要求三小节各一条、HTML 第 2 小节也有 `.dyn`。
    `dynamicStepsInside` 按设计排除小节线换档，dynx 那一路盖不到这里。
  J 第五条支路（v1.275.0）：换档正好落在**休止段起点**。G 是把换档放在第 3 拍
    （休止内部），切点两侧都是整拍，切得开就印得出；真实 MIDI 里 CC11 采样点
    常画在音符收尾处，那一 tick 正好是休止段的起点——既不在段内部、也不在小节
    线上，`dynamicStepsInside` 的 `tick == from` 排除把它整条吃掉，最后被下一
    小节的 `switchToBar()` 顶出来。样本 `make_fixture.build_rest_dyn()`：第 1
    小节第 2 拍 ff→p、第 3 小节第 3 拍 p→f，要求文本谱记号落在第 0/2 小节
    （第 1/3 小节出现记号 = 又被推到下一行行首），HTML 对应小节有 `.dynx`。
  K 静默小节的**内部**换档（v1.276.0）：I 修的是「档位落在小节线上」，K 是
    同一条补齐路径的另一个格子——档位落在**没有音头的那个小节内部**。HTML
    的补齐路径只按和弦 tick 拆列，力度用 `dynMarkFor(bend - 1)` 一次吞掉整
    小节的档位、只留最后一档贴在第一列：一小节换两次档时中间那档整条消失
    （文本谱与 MusicXML 各两条，HTML 只剩一条），换一次档时位置也落在第一列
    而不是出事那一拍。样本 `make_fixture.build_empty_bar_dyn_steps()`：第 2
    小节全空、第 3 拍换 p（单档考位置），第 4 小节全空、第 2 拍 ff + 第 4 拍
    mp（两档考「中间那档会不会被吞」）。判据要求 HTML 逐列对位：第 2 小节
    `[[], ['p']]`、第 4 小节 `[[], ['ff'], ['mp']]`，XML `<offset>` 960 /
    480+1440——「贴在第一列」与「落在出事那一拍」在这里分得开。
  K2 静默小节里的**非整拍**换档（v1.277.0）：K 的样本两条都落在整拍上，
    `pickMarkCut` 交得出合格切点，`cut == 0` 那条退路一次都没被走到。切点
    两侧若有一侧凑不出精确时值（1.5 拍的切点后面接 2.5 拍），旧判据把切点
    整批拒掉——而发射器早就会把 2.5 拍拆成 2 + 0.5 两列。判据与发射器严了
    一档，后果是记号退回段头，且 `cut == 0` 那条退路整段 `break`，同段后面
    那条记号连扫描机会都没有。样本 `build_empty_bar_offbeat_dyn()`。
  K3 一段里**挤着三条**换档（v1.278.0）：K2 只把「两条」放进一个空小节，且
    都切得开。真实的 CC11 是连续控制量，三档挨着来、前两条落在 +7 / +50 tick
    这种折算不出精确时值的位置是常态——旧版扫描循环体末尾**无条件 break**，
    只看第一条：第一条退到段头印、整段画完就收工，后两条被下一小节
    `switchToBar()` 顶到行首（跨小节就整行挪位）。样本
    `build_dyn_multi_in_rest()`，要求三档全在第 2 小节、HTML 三列、XML 三条
    `<offset>`（7 / 50 / 720）。页眉「力度 N」跟着实印降，只有逐小节对位能抓。
  K4 跨小节长音的**首**小节内部换档（v1.278.0）：G 修的是休止与「长音内部」，
    v1.268/H 修的是同小节长音那一支；跨小节长音的后续小节在 v1.268 也补了，
    唯独**首小节**那一段仍由一次 `emitDurationTokens` 直画到底——中间的换档
    既没有音头可挂、也没有切点可落，整条消失，再被下一小节顶着印出来。
    样本 `build_dyn_in_held_head()`：第 2 小节一颗 8 拍长音，第 2 拍 ff、
    第 4 拍 mp，要求两条都落在第 2 小节（#86：一族内部要按 `if` 分支清点，
    「有一条已经修过」不等于另一条也修过）。
  K5 同小节长音里**挤着三条**换档（v1.279.0）：H 与 K4 修的是跨小节延长线
    与首小节，第三条「没有音头」的支路——同小节内一颗全音符——还是 v1.269
    那套「只看 firstMark 的第一条」：第一条 +7t 切不开就印段头、整颗画完，
    mf 被顶到下一小节、mp 整条被同名去重吞掉。样本
    `build_dyn_multi_in_bar_note()`，要求三档全在第 2 小节、HTML 三列、
    XML `<offset>` 7 / 50 / 1440；页眉「力度 4」跟着实印降到 3。
  K6 同上但**上一列留下洞**（v1.279.0）：`printShift != 0` 时旧实现连
    `firstMark` 都不调，三档全被推迟到下一小节音头。样本
    `build_dyn_multi_in_bar_note_hole()`，要求三档仍落在第 2 小节、HTML 三列、
    XML `<offset>` 14 / 57 / 1447（补洞后整颗长音前移 7 tick，所以三个
    offset 都比 K5 多 7）。这是「退路粒度」之外的另一条独立支路：只修
    K5 的扫描循环，K6 仍会把整段记号推走。
  K7 整小节休止里档位**往返**（v1.280.0）：K3 的一段挤三条是单调换档，
    段头队列按条攒、同名去重拿 lastDyn 比还没事；一旦 f→ff→f，回返的
    f 与段首 f 同名被跳过（lastDyn 要等出循环才跟着队列更新），文本谱
    丢档或把 f 顶到下一小节音头，HTML 三列 / XML 三条 <offset> 都在
    原小节。样本 `build_dyn_roundtrip_in_rest()`：第 2 小节全静默，
    +50t→ff、+240t→f、+720t→ff，要求三档全在第 2 小节、HTML 三列、
    XML offset 50 / 240 / 720。
  K8 四分音符列里的档位**三次往返**（v1.281.0）：HTML writer 的
    dynMarkFor / planLongColumn 拿入口时那把过期的 lastDyn 做同名去重，
    f→ff→f→ff→f 时回返档与入口同名被跳过——文本谱 / XML 五档都在原
    小节，HTML 只剩三档。样本 `build_dyn_roundtrip_in_note()`：第 2
    小节四个四分音符，+50t→ff、+240t→f、+480t→ff、+720t→f，要求
    五档全在第 2 小节、HTML 四列、XML offset 50 / 240 / 480 / 720。
  K9 长音段头附近两档挤在一个记谱网格里（v1.281.0）：emitMarkedSpan
    在 pickMarkCut 找到切点后把 markFrom 直接跳到 cut（+7t 的 ff 切到
    +60t），落在中间的 +50t 回返 f 被整条吞掉；文本谱两档、HTML /
    XML 四档。样本 `build_dyn_roundtrip_in_held_head()`：第 2 小节一颗
    全音符，+7t→ff、+50t→f、+480t→ff，要求四档全在第 2 小节、
    HTML 三列、XML offset 7 / 50 / 480。

用法：
    python tests/check_dyn_marks.py [--exe PATH] [--fixture NAME]
    python tests/check_dyn_marks.py --self-test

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

# 没有音头的那几条支路（休止内部 / 长音内部 / 长音首小节 / 一段多条换档）
# 在 130 份素材里没有形状，由构造器在内存里生成（不落盘：素材份数不动，
# 派生计数也不用跟着改）。
sys.path.insert(0, FIX)
import make_fixture  # noqa: E402

# 产品的力度档位名。手写一份：判据不许 include 被测代码的表，否则表写错了两边
# 一起错（#27 同口径独立实现）。C 判据专门盯「产品多了一个本表不认识的档位」。
DYN_LABELS = ("ppp", "pp", "p", "mp", "mf", "f", "ff", "fff", "sfz", "fp")

RE_TRACK_HEAD = re.compile(r"^\[[^\]]+\] \(\d+ 音符\)")
RE_TEXT_MARK = re.compile(r"\[([a-z]{1,3})\]")
RE_XML_PART = re.compile(r"<part\b.*?</part>", re.S)
RE_XML_MEASURE = re.compile(r"<measure\b.*?</measure>", re.S)
RE_XML_DYN = re.compile(r"<dynamics><([a-z]+)/></dynamics>")
RE_HTML_DYN = re.compile(r"class='dyn(?:x)?(?: pair)?'>([a-z]+)<")
RE_HTML_BODY = re.compile(r"<body")
RE_STAT_DYN = re.compile(r"力度 (\d+)")

# 下限（都按实测值留出余量，各自能红）。
MIN_PIECES = 140      # 实测 146（130 份素材 + edge/ 3 份里的 2 份 + 内存生成 14 份）
MIN_BARS = 40         # 带记号的小节下界（0 对 0 的空小节不算核过），实测 55
MIN_MARKS = 72        # 记号总数下界（v1.279.0 又加 K5/K6 各四条 → 实测 87）
MIN_DYNX = 1          # HTML 的 `dynx`（音符粒度换档）必须真出现过
MIN_DYN_CLASS = 1     # HTML 的 `dyn`（小节起点记号）必须真出现过
MIN_TRACK_CASES = 6   # --track 单轨选择下核到的例数下界（实测 7：轨道号不存在的不算）

# 单轨选择：这条路上三端最容易分叉——页眉统计按「选中的轨」算，
# 而三端各自铺轨的方式不同。挑的都是带记号的素材。
TRACK_CASES = ("sample.mid", "dyn_channels.mid", "dyn_step.mid",
               "voice_trio.mid", "xml_structure.mid", "staff_switch.mid")


# ---------------------------------------------------------------- 文本谱 ----

def text_marks_text(s):
    """文本谱 → (Counter{小节序号: 记号数}, [(小节序号, 记号名)])。

    轨段落头 `[Vocal] (14 音符)` 起新一轨，小节序号从 0 重新数；行内的 `|`
    一个小节结束。累计 `|` 而不是数行——打印折行与音乐小节无关，用行号当小节
    号会在折行处整体错位。
    """
    per_bar = Counter()
    marks = []
    bar = 0
    for line in s.splitlines():
        if RE_TRACK_HEAD.match(line):
            bar = 0
            continue
        if "|" not in line:
            continue
        segs = line.split("|")
        for i, seg in enumerate(segs):
            for name in RE_TEXT_MARK.findall(seg):
                if name in DYN_LABELS:
                    per_bar[bar] += 1
                    marks.append((bar, name))
            if i != len(segs) - 1:
                bar += 1
    return per_bar, marks


def text_header_dyn(s):
    """页眉里声明的力度数（没有这个字段时返回 None）。

    定位方式按**页眉行的形状**，不按行号：`1=X` 开头的那一行就是谱面页眉。
    早先版本按「含 ♩=」找，漏掉了没有速度记号的素材（`track_leak.mid` 没有
    tempo 事件，页眉是 `1=G 大调    4/4    声部：…    力度 1 · 断音/重音 7`），
    于是「有记号却没声明」被误报成产品缺陷——判据自己认错了行，比漏判更糟
    （#21 的反面：失败信号不能指向错的地方）。
    """
    for line in s.splitlines():
        if line.startswith("1="):
            m = RE_STAT_DYN.search(line)
            return int(m.group(1)) if m else None
    return None


# --------------------------------------------------------------- MusicXML ---

def xml_marks_text(s):
    """MusicXML → (Counter{小节序号: <dynamics> 数}, [(小节, 名)], 名集合)。

    各 part 各自从 0 数小节；按小节序号聚合（各 part 等长是产品自身的不变量，
    由 `check_xml_parts.py` 守）。聚合而不分 part：文本谱的"轨"与 MusicXML 的
    "part"不是同一件事（多声部收进同一个 part 的 <voice> 里），分 part 比会
    把格式表达差异当成缺陷（`check_three_way.py` 已经讲清这一点）。
    """
    per_bar = Counter()
    marks = []
    for part in RE_XML_PART.findall(s):
        for bi, meas in enumerate(RE_XML_MEASURE.findall(part)):
            for name in RE_XML_DYN.findall(meas):
                per_bar[bi] += 1
                marks.append((bi, name))
    return per_bar, marks


# ------------------------------------------------------------------- HTML ---

RE_XML_NUMBERED = re.compile(r"<measure number=\"(\d+)\">(.*?)</measure>", re.S)
RE_HTML_MEASURE_SEG = re.compile(
    r"<span class='measure'>(.*?)(?=<span class='measure'>|</div></div></div>)",
    re.S)


def html_measure_columns(s):
    """HTML → [(小节序号, [每列的记号名, ...]), ...]。

    列由 `<span class='note` 划界；`.dyn`（小节标记行）不在任何音符列里，
    所以这里读到的只有 `.dynx`。断言「第几列」是 K 判据的核心：只数总数时
    「贴在第一列」与「落在出事那一拍」一模一样（#70 / #87）。
    """
    m = RE_HTML_BODY.search(s)
    body = s[m.start():] if m else s
    out = []
    for bi, meas in enumerate(RE_HTML_MEASURE_SEG.findall(body)):
        cols = re.split(r"(?=<span class='note )", meas)[1:]
        out.append((bi, [RE_HTML_DYN.findall(c) for c in cols]))
    return out


def xml_dyn_offsets(s):
    """MusicXML → {小节序号: [<offset>, ...]}（没有 offset 的档位不计）。"""
    out = {}
    for num, bod in RE_XML_NUMBERED.findall(s):
        offs = [int(o) for o in re.findall(r"<offset>(\d+)</offset>", bod)]
        if offs:
            out.setdefault(int(num) - 1, []).extend(offs)
    return out


def html_marks_text(s):
    """HTML → ([(标记名)], dyn 个数, dynx 个数)。

    只数 <body> 之后的：CSS 里也有 `.dyn` / `.dynx` 规则，把样式表算进记号
    个数会让每一份都凭空多几个。
    """
    i = RE_HTML_BODY.search(s)
    body = s[i.start():] if i else s
    names = RE_HTML_DYN.findall(body)
    n_dyn = len(re.findall(r"class='dyn'>", body))
    n_dynx = len(re.findall(r"class='dynx(?: pair)?'>", body))
    return names, n_dyn, n_dynx


# ---------------------------------------------------------------- 判据本体 ---

def mark_errors(label, tb, tm, xb, xm, hn):
    """A + B：三端同批、逐小节对位。"""
    errs = []
    if Counter(n for _, n in tm) != Counter(n for _, n in xm) or \
            Counter(n for _, n in tm) != Counter(hn):
        errs.append("%s：三端记号不同批——文本谱 %s、MusicXML %s、HTML %s"
                    % (label, dict(Counter(n for _, n in tm)),
                       dict(Counter(n for _, n in xm)),
                       dict(Counter(hn))))
    if tb != xb:
        keys = sorted(set(tb) | set(xb))
        def fmt(kv):
            return "%d:%d/%d" % (kv, tb.get(kv, 0), xb.get(kv, 0))
        bad = ["第 " + fmt(k) + " 小节（文本/XML）" for k in keys
               if tb.get(k, 0) != xb.get(k, 0)]
        errs.append("%s：逐小节对不上——%s" % (label, "、".join(bad)))
    return errs


def vocab_errors(label, names):
    """C：词汇表不过期。"""
    unknown = sorted({n for n in names if n not in DYN_LABELS})
    if not unknown:
        return []
    return ["%s：出现了本脚本不认识的力度记号 %s——要么产品多印了档位，"
            "要么 DYN_LABELS 过期了；不修这里，A 会把它报成「三端不一致」"
            "（归因错）" % (label, "、".join(unknown))]


def declare_errors(label, declared, printed):
    """D：页眉声明与谱面实印互不矛盾。"""
    errs = []
    if declared is None and printed:
        errs.append("%s：谱面印了 %d 处力度记号，页眉却没有「力度 N」字段"
                    % (label, printed))
    elif declared is not None and not printed:
        errs.append("%s：页眉声明「力度 %d」，谱面一处记号都没印出来"
                    % (label, declared))
    elif declared is not None and declared < 1:
        errs.append("%s：页眉声明「力度 %d」，而它有记号要印" % (label, declared))
    return errs


def coverage_errors(st):
    """覆盖不足 = 未核，不许冒充通过（#28 / #32）。"""
    out = []
    if st.get("pieces", 0) < MIN_PIECES:
        out.append("只核到 %d 份作品，少于下限 %d" % (st.get("pieces", 0),
                                                    MIN_PIECES))
    if st.get("bars_cmp", 0) < MIN_BARS:
        out.append("逐小节比过、且至少一端有记号的小节只有 %d 个，少于下限 %d"
                   "（其余小节两侧都是 0，没有比较内容，不算核过）"
                   % (st.get("bars_cmp", 0), MIN_BARS))
    if st.get("marks", 0) < MIN_MARKS:
        out.append("数到的力度记号只有 %d 个，少于下限 %d（判据在空转）"
                   % (st.get("marks", 0), MIN_MARKS))
    if st.get("in_bar_cases", 0) < 1:
        out.append("同小节长音内部换档的内存样本一份都没跑（H 判据空转）")
    if st.get("silent_cases", 0) < 1:
        out.append("整小节静默处换档的内存样本一份都没跑（I 判据空转）")
    if st.get("rest_cases", 0) < 1:
        out.append("换档落在休止段起点的内存样本一份都没跑（J 判据空转）")
    if st.get("mid_bar_cases", 0) < 1:
        out.append("整小节静默、小节内部换档的内存样本一份都没跑"
                   "（K 判据空转）")
    if st.get("offbeat_cases", 0) < 1:
        out.append("整小节静默、换档落在非整拍的内存样本一份都没跑"
                   "（K2 判据空转）")
    if st.get("multi_rest_cases", 0) < 1:
        out.append("整小节静默、一段里挤三条换档的内存样本一份都没跑"
                   "（K3 判据空转：`cut == 0` 那条退路只在切不开时走到）")
    if st.get("held_head_cases", 0) < 1:
        out.append("跨小节长音**首**小节内部换档的内存样本一份都没跑"
                   "（K4 判据空转）")
    if st.get("bar_note_cases", 0) < 1:
        out.append("同小节长音里一段挤三条换档的内存样本一份都没跑"
                   "（K5 判据空转：第三条支路仍可能一次直画）")
    if st.get("bar_hole_cases", 0) < 1:
        out.append("带洞补位的同小节长音里挤三条换档的内存样本一份都没跑"
                   "（K6 判据空转：printShift != 0 会跳过整段记号）")
    if st.get("roundtrip_cases", 0) < 1:
        out.append("整小节静默里力度往返的内存样本一份都没跑"
                   "（K7 判据空转：段头队列的同名去重口径没量到）")
    if st.get("note_roundtrip_cases", 0) < 1:
        out.append("四分音符列里三次力度往返的内存样本一份都没跑"
                   "（K8 判据空转：HTML dynMarkFor / planLongColumn 的去重口径没量到）")
    if st.get("held_roundtrip_cases", 0) < 1:
        out.append("长音段头附近两档挤一个网格的内存样本一份都没跑"
                   "（K9 判据空转：切点之后 markFrom 跳到 cut 会不会吞档没量到）")
    if st.get("html_dyn", 0) < MIN_DYN_CLASS:
        out.append("HTML 的 `.dyn`（小节起点记号）一处都没数到：判据只量了"
                   "音符粒度那一半")
    if st.get("html_dynx", 0) < MIN_DYNX:
        out.append("HTML 的 `.dynx`（音符粒度换档）一处都没数到："
                   "小节中途换档这一路没有样本，判据只量了另一类")
    if st.get("neg_cases", 0) < 2:
        out.append("--no-dynamics 的负向只跑了 %d 例，少于 2 例"
                   % st.get("neg_cases", 0))
    if st.get("track_cases", 0) < MIN_TRACK_CASES:
        out.append("--track 单轨选择只核到 %d 例，少于下限 %d："
                   "「部分输出」这条路上三端是否仍同批，本次未核"
                   % (st.get("track_cases", 0), MIN_TRACK_CASES))
    if st.get("track_drops", 0) < 1:
        out.append("单轨选择后记号数一例都没比全程少（%d 例）：选择没生效，"
                   "或者这一路的判据在空转——这一路必须有至少一例真的"
                   "把记号选掉了，否则「部分输出」等于没量" % st.get("track_drops", 0))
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
    st = {"pieces": 0, "bars_cmp": 0, "marks": 0, "html_dyn": 0,
          "html_dynx": 0, "neg_cases": 0, "rejected": [], "events": 0,
          "track_cases": 0, "track_drops": 0, "track_drop_names": [],
          "in_bar_cases": 0, "silent_cases": 0, "rest_cases": 0,
          "mid_bar_cases": 0, "offbeat_cases": 0,
          "multi_rest_cases": 0, "held_head_cases": 0,
          "bar_note_cases": 0, "bar_hole_cases": 0,
          "roundtrip_cases": 0, "note_roundtrip_cases": 0,
          "held_roundtrip_cases": 0}
    files = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    if only:
        files = [os.path.join(FIX, only)]
    else:
        files += sorted(glob.glob(os.path.join(EDGE, "*.mid")))

    neg_from = []
    full_marks = {}
    with tempfile.TemporaryDirectory() as td:
        for mid in files:
            name = os.path.basename(mid)
            r, p, h, x = run(exe, mid, td)
            if r.returncode != 0:
                st["rejected"].append((name, r.returncode))
                continue
            st["pieces"] += 1
            ts, xs, hs = read(p), read(x), read(h)
            tb, tm = text_marks_text(ts)
            xb, xm = xml_marks_text(xs)
            hn, n_dyn, n_dynx = html_marks_text(hs)
            # 只数「至少一端有记号」的小节：两侧都空的小节比的是 0 == 0，
            # 那不是核过（#39 核到几项 vs 核对几项）。
            st["bars_cmp"] += len(set(tb) | set(xb))
            st["marks"] += len(tm)
            st["html_dyn"] += n_dyn
            st["html_dynx"] += n_dynx
            declared = text_header_dyn(ts)
            if declared is not None:
                st["events"] += declared
            if tm:
                neg_from.append(name)
            full_marks[name] = len(tm)
            errs.extend(mark_errors(name, tb, tm, xb, xm, hn))
            errs.extend(vocab_errors(name, [n for _, n in tm] +
                                     [n for _, n in xm] + hn))
            errs.extend(declare_errors(name, declared, len(tm)))

        # G：没有音头的两条支路（v1.268.0）。换档落在整小节休止、或落在一颗
        # 长音的内部时，两条绘制支路都不经过音头：旧实现把它们推到下一个音头
        # （跨小节就整条挪到下一行），后面没有音头时干脆消失。
        #
        # 同一形状跑两个 division：
        #   480  1/8 拍网格是整 tick，记号能切在它真正生效的那一栏；
        #   425  奇数（1/8 拍 = 53.125 tick），切点两侧凑不出「都能精确记出来」
        #        的时值，只能退到这一段的开头印。退路必须同时保住「记号不被吞」
        #        与「这一小节不被印超拍」——第一版切分在这条路上把一小节印成
        #        4.125 拍，产品自己报「拍数不守恒」（突变趟 seed 0x5EED 的
        #        `dyn_step.mid` flip_bit 那一例先撞出来的，随机样本不该是唯一
        #        的尺子），所以这里补一份确定性的形状，并要求 `--verify` 通过。
        for division, offset, extra, label in (
                (480, 0, (), "dyn_inside（内存生成：休止/长音内部换档）"),
                (425, 20, ("--verify",),
                 "dyn_inside_odd（内存生成：切点落在非网格 tick 上）")):
            synth = os.path.join(td, "dyn_inside%d.mid" % division)
            try:
                with open(synth, "wb") as f:
                    f.write(make_fixture.build_dyn_inside(division, offset))
            except Exception as exc:  # 生成器坏了不许静默跳过（否则判据空转）
                errs.append("内存素材 dyn_inside%d 构造失败：%r" % (division, exc))
                continue
            r, p, h, x = run(exe, synth, td, extra)
            if r.returncode != 0:
                errs.append("%s：退出码 %d（这份素材必须能出谱、拍数必须守恒；"
                            "rc=5 就是产品自己判自己「谱面写错」）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                # 形状本身必须真到位：两处中间换档（ff 之外的两档）都得印出来。
                # 少一处就说明「没有音头」这条支路根本没被走到，判据在空转
                # （#28 零样本不是通过）。
                inner = [n for _, n in tm if n != "ff"]
                if len(tm) != 4 or len(inner) != 2:
                    errs.append("%s：应印 4 个档位、其中 2 个是中间换档，实际 %s"
                                % (label, dict(Counter(n for _, n in tm))))
                # 本形状自己的负向：--no-dynamics 也必须清零
                r2, p2, h2, x2 = run(exe, synth, td, ["--no-dynamics"])
                if r2.returncode == 0:
                    st["neg_cases"] += 1
                    left = (len(text_marks_text(read(p2))[1]) +
                            len(xml_marks_text(read(x2))[1]) +
                            len(html_marks_text(read(h2))[0]))
                    if left:
                        errs.append("%s [--no-dynamics]：还剩 %d 个记号"
                                    % (label, left))

        # H：第三条「没有音头」的支路——**同小节内**一颗长音的延长线
        # （v1.269.0）。它在文本谱里由一次 emitDurationTokens 一口气画完
        # （`1 - - -`），中间没有音头可挂；HTML 同理，「一列画到底」。
        # 旧实现把换档推到下一列——曲子结束在那里就整条丢掉，页眉照样声明。
        # 样本第 2 小节旋律一颗整小节长音：伴奏第 3 拍换和弦（Am→F）、
        # 旋律通道第 4 拍换档，两个记号都必须落在这一小节里。
        synth = os.path.join(td, "marks_in_bar.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_marks_in_bar())
        except Exception as exc:      # 生成器坏了不许静默跳过（否则判据空转）
            errs.append("内存素材 marks_in_bar 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "marks_in_bar（内存生成：同小节长音内部换档）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（切列只许换列，不许把小节撑爆）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["in_bar_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                # 形状：第 2 小节（索引 1）必须有两个记号（旋律的 mp + 伴奏的 f）。
                # 少一个就说明换档又被推到第 3 小节开头了（#28）。
                if tb.get(1, 0) != 2 or tb.get(2, 0) != 0:
                    errs.append("%s：第 2 小节应有两个档位、第 3 小节应为 0，"
                                "文本谱实际 %s" % (label, dict(tb)))
                r2, p2, h2, x2 = run(exe, synth, td, ["--no-dynamics"])
                if r2.returncode == 0:
                    st["neg_cases"] += 1
                    left = (len(text_marks_text(read(p2))[1]) +
                            len(xml_marks_text(read(x2))[1]) +
                            len(html_marks_text(read(h2))[0]))
                    if left:
                        errs.append("%s [--no-dynamics]：还剩 %d 个记号"
                                    % (label, left))

        # I：第四条「没有音头」的支路——力度档位落在**整小节静默**处
        # （v1.274.0）。样本三小节：第 1、3 小节有音符，第 2 小节全空；
        # CC11 在三小节的小节线上分别给 f / p / ff。文本谱第 2 小节印
        # `[p] 0 - - -`、MusicXML measure 2 有 <dynamics><p/>，而 HTML
        # 的补齐空小节路径旧版只印小节号 / 拍号 / 段落 / 楔形 / 和弦 /
        # 速度，小节起点力度整条丢失（同 v1.273.0 的速度盲区，#79/#85）。
        # dynamicStepsInside 按设计排除小节线上的换档，盖不到这一条。
        synth = os.path.join(td, "empty_bar_dyn.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_empty_bar_dyn())
        except Exception as exc:      # 生成器坏了不许静默跳过（#28）
            errs.append("内存素材 empty_bar_dyn 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "empty_bar_dyn（内存生成：整小节静默处换档）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["silent_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                # 形状本身必须到位：三小节各一个档位，第 2 小节是 p。
                # HTML 侧按小节数 .dyn（排除 .dynx），少一条就说明补齐路径
                # 仍没走 emitBarStartDyn（#28 零样本不是通过）。
                if sorted(tm) != [(0, "f"), (1, "p"), (2, "ff")]:
                    errs.append("%s：三小节档位应为 f/p/ff，实际 %s"
                                % (label, sorted(tm)))
                hb = []
                hbody = hs[RE_HTML_BODY.search(hs).start():] \
                    if RE_HTML_BODY.search(hs) else hs
                for bi, meas in enumerate(
                        re.findall(r"<span class='measure'>(.*?)"
                                   r"(?=<span class='measure'>|</div></div></div>)",
                                   hbody, re.S)):
                    hb.append((bi, re.findall(r"class='dyn'>([a-z]+)<", meas)))
                if not any(bi == 1 and "p" in names for bi, names in hb):
                    errs.append("%s：HTML 第 2 小节（静默）没有 <span class='dyn'>p"
                                "——补齐路径漏了小节起点力度" % label)
                r2, p2, h2, x2 = run(exe, synth, td, ["--no-dynamics"])
                if r2.returncode == 0:
                    st["neg_cases"] += 1
                    left = (len(text_marks_text(read(p2))[1]) +
                            len(xml_marks_text(read(x2))[1]) +
                            len(html_marks_text(read(h2))[0]))
                    if left:
                        errs.append("%s [--no-dynamics]：还剩 %d 个记号"
                                    % (label, left))

        # J：第五条「没有音头」的支路——换档正好落在**休止段起点**
        # （v1.275.0）。G 的样本把换档放在第 3 拍：严格落在休止**内部**，
        # 切点两侧都是整拍，切得开也就印得出来。真实 MIDI 里 CC11 的采样点
        # 常画在音符收尾处，那一 tick 正好是休止段的起点——既不在段内部、
        # 也不在小节线上。`dynamicStepsInside()` 原来按「from 是小节线」的
        # 口径把 `tick == from` 排除掉，这一档于是整条消失，最后被下一小节的
        # `switchToBar()` 顶出来：文本谱晚一整行，而 HTML 的 `.dynx` 与
        # MusicXML 的 `<offset>` 都在本小节原位。
        # 样本第 1 小节第 2 拍、第 3 小节第 3 拍各一条——同一缺陷的两个拍位，
        # 只补一条会漏掉「from 落在拍中间」的另一半（#80 切点与发射器同一把尺）。
        synth = os.path.join(td, "rest_dyn.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_rest_dyn())
        except Exception as exc:      # 生成器坏了不许静默跳过（#28）
            errs.append("内存素材 rest_dyn 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "rest_dyn（内存生成：换档落在休止段起点）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["rest_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                # 形状本身必须到位：第 1 小节 ff + p（同小节两条），第 3 小节 f。
                # p 与 f 各自落在「休止段起点」上，旧版会把它们推到下一行行首，
                # 于是第 2、4 小节各多一条、第 1、3 小节各少一条——总数还是 3，
                # 只有逐小节对位（mark_errors）与这里的落点断言分得开（#39）。
                want = [(0, "ff"), (0, "p"), (2, "f")]
                if sorted(tm) != want:
                    errs.append("%s：档位应落在 %s，实际 %s"
                                "（第 2/4 小节出现记号 = 又被推到下一行行首）"
                                % (label, want, sorted(tm)))
                if any(bi in (1, 3) for bi, _ in tm):
                    errs.append("%s：第 2/4 小节不该有记号——换档被推迟到"
                                "下一小节行首了" % label)
                hb = []
                hbody = hs[RE_HTML_BODY.search(hs).start():] \
                    if RE_HTML_BODY.search(hs) else hs
                for bi, meas in enumerate(
                        re.findall(r"<span class='measure'>(.*?)"
                                   r"(?=<span class='measure'>|</div></div></div>)",
                                   hbody, re.S)):
                    hb.append((bi, re.findall(r"class='dyn(?:x)?'>([a-z]+)<", meas)))
                if not any(bi == 0 and "p" in names for bi, names in hb):
                    errs.append("%s：HTML 第 1 小节没有 p（.dynx 该在休止段起点）"
                                % label)
                if not any(bi == 2 and "f" in names for bi, names in hb):
                    errs.append("%s：HTML 第 3 小节没有 f（.dynx 该在休止段起点）"
                                % label)
                r2, p2, h2, x2 = run(exe, synth, td, ["--no-dynamics"])
                if r2.returncode == 0:
                    st["neg_cases"] += 1
                    left = (len(text_marks_text(read(p2))[1]) +
                            len(xml_marks_text(read(x2))[1]) +
                            len(html_marks_text(read(h2))[0]))
                    if left:
                        errs.append("%s [--no-dynamics]：还剩 %d 个记号"
                                    % (label, left))

        # K：整小节静默 + 换了**两次**档（v1.276.0）
        # I 判据的样本把换档放在小节线上，修好的是补齐路径的「小节起点」
        # 那一条；落在静默小节**内部**的档位是另一条：补齐路径只按和弦 tick
        # 拆列，力度用 dynMarkFor(bend - 1) 一次吞掉整小节、只留最后一档贴在
        # 第一列。样本五小节：第 2 小节全空、第 3 拍换 p（单档考位置），第 4
        # 小节全空、第 2 拍 ff + 第 4 拍 mp（两档考中间那档会不会被吞）。
        synth = os.path.join(td, "empty_bar_steps.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_empty_bar_dyn_steps())
        except Exception as exc:      # 生成器坏了不许静默跳过（#28）
            errs.append("内存素材 empty_bar_steps 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "empty_bar_steps（内存生成：静默小节内部换档）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["mid_bar_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                # 文本谱：第 2 小节 1 拍休止 + p + 2 拍休止；第 4 小节 ff 在
                # 第 2 拍、mp 在第 4 拍。档位被吞或被推走都会在这里现形。
                want = [(0, "f"), (1, "p"), (3, "ff"), (3, "mp")]
                if sorted(tm) != want:
                    errs.append("%s：档位应落在 %s，实际 %s"
                                % (label, want, sorted(tm)))
                # HTML 逐列：第 2 小节两列（p 在第二列，不是第一列），第 4
                # 小节三列（ff 第二列、mp 第三列）。只数总数分不开「贴在第
                # 一列」与「落在出事那一拍」（#70 / #87）。
                cols = dict(html_measure_columns(hs))
                if cols.get(1) != [[], ["p"]]:
                    errs.append("%s：HTML 第 2 小节逐列应为 [[], ['p']]，"
                                "实际 %r——p 贴在第一列说明补齐路径没按档位"
                                "拆列" % (label, cols.get(1)))
                if cols.get(3) != [[], ["ff"], ["mp"]]:
                    errs.append("%s：HTML 第 4 小节逐列应为 [[], ['ff'], "
                                "['mp']]，实际 %r——少一条说明中间那档被"
                                "dynMarkFor(bend - 1) 吞了"
                                % (label, cols.get(3)))
                # XML 的 <offset> 是原 tick 的尺子：960 / 480+1440。
                offs = xml_dyn_offsets(xs)
                if offs.get(1) != [960] or offs.get(3) != [480, 1440]:
                    errs.append("%s：XML offset 应为 {1: [960], 3: [480, 1440]}，"
                                "实际 %r" % (label, offs))
                r2, p2, h2, x2 = run(exe, synth, td, ["--no-dynamics"])
                if r2.returncode == 0:
                    st["neg_cases"] += 1
                    left = (len(text_marks_text(read(p2))[1]) +
                            len(xml_marks_text(read(x2))[1]) +
                            len(html_marks_text(read(h2))[0]))
                    if left:
                        errs.append("%s [--no-dynamics]：还剩 %d 个记号"
                                    % (label, left))

        # K2：整小节静默 + 换档落在**非整拍**（v1.277.0）
        # 1.5 / 3.5 拍的切点两侧各自都不是「正好一档」（1.5 是一档，2.5 不是），
        # 旧判据 `nearestNotatableTicks(p) == p` 于是把切点判成不合格：记号退回
        # 段头，而且 cut==0 那条路整段 break，同一段里**后面那条**记号连扫描
        # 都没有机会，被下一小节的 switchToBar 顶到行首。三把尺子分开量：
        # 文本谱的两条记号必须都落在第 2 小节（不许推到第 3 小节）、HTML 逐列
        # 对位、XML 的 <offset> 是原 tick。
        synth = os.path.join(td, "empty_bar_offbeat.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_empty_bar_offbeat_dyn())
        except Exception as exc:      # 生成器坏了不许静默跳过（#28）
            errs.append("内存素材 empty_bar_offbeat 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "empty_bar_offbeat（内存生成：静默小节非整拍换档）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["offbeat_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                # 文本谱：两条都必须落在第 2 小节（0 起算）。旧版 p 在第 2
                # 小节、ff 被顶到第 3 小节，总数仍是 2——只数总数看不见。
                want = [(0, "f"), (1, "ff"), (1, "p")]
                if sorted(tm) != want:
                    errs.append("%s：档位应落在 %s，实际 %s——ff 落在第 3 "
                                "小节说明同段后面那条记号被整段 break 丢掉"
                                % (label, want, sorted(tm)))
                # HTML 逐列：第 2 小节 1.5 + 2 + 0.5 三列，p 第二列、ff 第三列。
                cols = dict(html_measure_columns(hs))
                if cols.get(1) != [[], ["p"], ["ff"]]:
                    errs.append("%s：HTML 第 2 小节逐列应为 [[], ['p'], "
                                "['ff']]，实际 %r" % (label, cols.get(1)))
                # XML 的 <offset> 是原 tick 的尺子：720 / 1680。
                offs = xml_dyn_offsets(xs)
                if offs.get(1) != [720, 1680]:
                    errs.append("%s：XML offset 应为 {1: [720, 1680]}，"
                                "实际 %r" % (label, offs))

        # K3：整小节静默里**挤着三条**换档，前两条切不开（v1.278.0）
        # K2 的样本两条记号都落在整拍上，切点合格，`cut == 0` 那条退路一次都
        # 没被走到。真实的 CC11 是连续控制量：一个空小节里三档挨着来，前两条
        # 落在 +7 / +50 tick 这种折算不出精确时值的位置——`pickMarkCut` 交不出
        # 合格切点，旧版循环体末尾**无条件 break**，第一条退到段头印、整段画完
        # 就收工，后面两条一次都没被看。实测：文本谱只剩一条、另两条被下一小节
        # switchToBar 顶到行首（跨小节就整行挪位），HTML 3 列 / XML 3 条
        # <offset>；页眉「力度 N」跟着实印降，只有逐小节对位分得开。
        synth = os.path.join(td, "dyn_multi_in_rest.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_dyn_multi_in_rest())
        except Exception as exc:      # 生成器坏了不许静默跳过（#28）
            errs.append("内存素材 dyn_multi_in_rest 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "dyn_multi_in_rest（内存生成：静默小节里三条挤在一起）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["multi_rest_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                # 三档都必须在第 2 小节（0 起算）。旧版只剩一条、另两条跑到
                # 第 3 小节——总数从 3 掉到 2，而「声明==实印」抓不到它。
                want = [(0, "f"), (1, "mf"), (1, "mp"), (1, "p")]
                if sorted(tm) != want:
                    errs.append("%s：档位应落在 %s，实际 %s——后两条被推到"
                                "第 3 小节说明同段的记号只看了第一条"
                                % (label, want, sorted(tm)))
                # HTML 逐列：三条各占一列，位置与文本谱的段头 + 切点对得上。
                cols = dict(html_measure_columns(hs))
                got = [i for i, c in enumerate(cols.get(1) or []) if c]
                if got != [1, 2, 3]:
                    errs.append("%s：HTML 第 2 小节带记号的列应为 [1, 2, 3]，"
                                "实际 %r" % (label, got))
                offs = xml_dyn_offsets(xs)
                if offs.get(1) != [7, 50, 720]:
                    errs.append("%s：XML offset 应为 {1: [7, 50, 720]}，"
                                "实际 %r" % (label, offs))

        # K4：跨小节长音的**首**小节内部换档（v1.278.0）
        # v1.268 修的是延长线的后续小节（第二小节起）；首小节那一段由一次
        # emitDurationTokens 直画到底，中间的换档既没有音头可挂、也没有切点
        # 可落，整条消失，再被下一小节 switchToBar 顶到行首。样本第 2 小节
        # 一颗 8 拍长音：第 2 拍 ff、第 4 拍 mp，两条都在首小节内部。
        # 守护要靠「文本谱这两条必须落在第 2 小节」——只数总数时，丢一条与
        # 记成小节起点都能蒙过去（#70）。
        synth = os.path.join(td, "dyn_in_held_head.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_dyn_in_held_head())
        except Exception as exc:      # 生成器坏了不许静默跳过（#28）
            errs.append("内存素材 dyn_in_held_head 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "dyn_in_held_head（内存生成：跨小节长音首小节换档）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["held_head_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                want = [(0, "f"), (1, "ff"), (1, "mp")]
                if sorted(tm) != want:
                    errs.append("%s：档位应落在 %s，实际 %s——任一档跑到"
                                "第 3 小节说明首小节那一段又走回了直画"
                                % (label, want, sorted(tm)))
                cols = dict(html_measure_columns(hs))
                got = [i for i, c in enumerate(cols.get(1) or []) if c]
                if got != [1, 2]:
                    errs.append("%s：HTML 第 2 小节带记号的列应为 [1, 2]，"
                                "实际 %r" % (label, got))
                offs = xml_dyn_offsets(xs)
                if offs.get(1) != [480, 1440]:
                    errs.append("%s：XML offset 应为 {1: [480, 1440]}，"
                                "实际 %r" % (label, offs))

        # K5：同小节长音里挤三条，前两条切不开（v1.279.0）
        # 第三条「没有音头」的支路——noteEnd <= barEnd 那一支——还是
        # v1.269 的「只看 firstMark 交回的第一条」：第一条切不开就印段头、
        # 整颗一次画完，mf 被下一小节音头顶出来、mp 与上一档同名被吞。
        # 样本第 2 小节一颗全音符，CC11 +7 / +50 / +1440。
        synth = os.path.join(td, "dyn_multi_in_bar_note.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_dyn_multi_in_bar_note())
        except Exception as exc:      # 生成器坏了不许静默跳过（#28）
            errs.append("内存素材 dyn_multi_in_bar_note 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "dyn_multi_in_bar_note（内存生成：同小节长音里三条挤在一起）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["bar_note_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                want = [(0, "f"), (1, "mf"), (1, "mp"), (1, "p")]
                if sorted(tm) != want:
                    errs.append("%s：档位应落在 %s，实际 %s——后两条跑到第 3 "
                                "小节说明这条支路仍是一次直画、只看了第一条"
                                % (label, want, sorted(tm)))
                cols = dict(html_measure_columns(hs))
                got = [i for i, c in enumerate(cols.get(1) or []) if c]
                if got != [1, 2, 3]:
                    errs.append("%s：HTML 第 2 小节带记号的列应为 [1, 2, 3]，"
                                "实际 %r" % (label, got))
                offs = xml_dyn_offsets(xs)
                if offs.get(1) != [7, 50, 1440]:
                    errs.append("%s：XML offset 应为 {1: [7, 50, 1440]}，"
                                "实际 %r" % (label, offs))

        # K6：同上，但上一列留 7 tick 洞、补进长音第一列（v1.279.0）
        # 旧实现只要 printShift != 0 就连 firstMark 都不调——另一个独立
        # 分支，只修 K5 的扫描循环这里照样三档全被推到下一小节。三个
        # offset 比 K5 多 7，正好量出「补洞后整颗前移」有没有算错。
        synth = os.path.join(td, "dyn_multi_in_bar_note_hole.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_dyn_multi_in_bar_note_hole())
        except Exception as exc:      # 生成器坏了不许静默跳过（#28）
            errs.append("内存素材 dyn_multi_in_bar_note_hole 构造失败：%r"
                        % (exc,))
            synth = None
        if synth is not None:
            label = "dyn_multi_in_bar_note_hole（内存生成：补洞长音里三条挤在一起）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["bar_hole_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                want = [(0, "f"), (1, "mf"), (1, "mp"), (1, "p")]
                if sorted(tm) != want:
                    errs.append("%s：档位应落在 %s，实际 %s——补洞支路把段内"
                                "记号整段跳过了" % (label, want, sorted(tm)))
                cols = dict(html_measure_columns(hs))
                got = [i for i, c in enumerate(cols.get(1) or []) if c]
                if got != [1, 2, 3]:
                    errs.append("%s：HTML 第 2 小节带记号的列应为 [1, 2, 3]，"
                                "实际 %r" % (label, got))
                offs = xml_dyn_offsets(xs)
                if offs.get(1) != [14, 57, 1447]:
                    errs.append("%s：XML offset 应为 {1: [14, 57, 1447]}，"
                                "实际 %r" % (label, offs))

        # K7：整小节静默里档位往返（v1.280.0）。K3 的三档是单调换档，
        # 同一段里 f→ff→f 时回返的 f 与段首同名：旧版拿尚未更新的 lastDyn
        # 去重，把它整条跳过；HTML 与 XML 照 tick 写出三档，文本谱只剩 ff。
        synth = os.path.join(td, "dyn_roundtrip_in_rest.mid")
        try:
            with open(synth, "wb") as f:
                f.write(make_fixture.build_dyn_roundtrip_in_rest())
        except Exception as exc:      # 生成器坏了不许静默跳过（#28）
            errs.append("内存素材 dyn_roundtrip_in_rest 构造失败：%r" % (exc,))
            synth = None
        if synth is not None:
            label = "dyn_roundtrip_in_rest（内存生成：静默小节里力度往返）"
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
            else:
                st["pieces"] += 1
                st["roundtrip_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, n_dyn, n_dynx = html_marks_text(hs)
                st["bars_cmp"] += len(set(tb) | set(xb))
                st["marks"] += len(tm)
                st["html_dyn"] += n_dyn
                st["html_dynx"] += n_dynx
                declared = text_header_dyn(ts)
                if declared is not None:
                    st["events"] += declared
                errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
                errs.extend(vocab_errors(label, [n for _, n in tm] +
                                         [n for _, n in xm] + hn))
                errs.extend(declare_errors(label, declared, len(tm)))
                want = [(0, "f"), (1, "f"), (1, "ff"), (1, "ff")]
                if sorted(tm) != want:
                    errs.append("%s：档位应落在 %s，实际 %s——段头队列的同名"
                                "去重把往返的 f 吞了" % (label, want, sorted(tm)))
                cols = dict(html_measure_columns(hs))
                got = [i for i, c in enumerate(cols.get(1) or []) if c]
                if got != [1, 2, 3]:
                    errs.append("%s：HTML 第 2 小节带记号的列应为 [1, 2, 3]，"
                                "实际 %r" % (label, got))
                offs = xml_dyn_offsets(xs)
                if offs.get(1) != [50, 240, 720]:
                    errs.append("%s：XML offset 应为 {1: [50, 240, 720]}，"
                                "实际 %r" % (label, offs))
                r2, p2, h2, x2 = run(exe, synth, td, ("--no-dynamics",))
                if r2.returncode != 0:
                    errs.append("%s [--no-dynamics]：退出码 %d"
                                % (label, r2.returncode))
                else:
                    left = (len(text_marks_text(read(p2))[1]) +
                            len(xml_marks_text(read(x2))[1]) +
                            len(html_marks_text(read(h2))[0]))
                    if left:
                        errs.append("%s [--no-dynamics]：三端还剩 %d 个记号"
                                    % (label, left))

        # K8 / K9：两处往返（v1.281.0）。K7 是整小节**静默**里的往返，
        # 这两条分别钉「有音头的四分音符列」（HTML 两处 stale lastDyn）与
        # 「长音段头两档挤一个网格」（emitMarkedSpan 的 markFrom 跳到 cut）。
        for key, gen, label, want, cols, offs in (
            ("note_roundtrip_cases", make_fixture.build_dyn_roundtrip_in_note,
             "dyn_roundtrip_in_note（内存生成：四分音符列三次往返）",
             [(0, "f"), (1, "f"), (1, "f"), (1, "ff"), (1, "ff")],
             [0, 2, 3, 4], {1: [50, 240, 480, 720]}),
            ("held_roundtrip_cases", make_fixture.build_dyn_roundtrip_in_held_head,
             "dyn_roundtrip_in_held_head（内存生成：长音段头两档挤一个网格）",
             [(0, "f"), (1, "f"), (1, "ff"), (1, "ff")],
             [0, 1, 4], {1: [7, 50, 480]}),
        ):
            synth = os.path.join(td, key + ".mid")
            try:
                with open(synth, "wb") as f:
                    f.write(gen())
            except Exception as exc:
                errs.append("%s：内存素材构造失败：%r" % (label, exc))
                synth = None
            if synth is None:
                continue
            r, p, h, x = run(exe, synth, td, ("--verify",))
            if r.returncode != 0:
                errs.append("%s：退出码 %d（素材必须能出谱、拍数必须守恒）"
                            % (label, r.returncode))
                continue
            st["pieces"] += 1
            st[key] += 1
            ts, xs, hs = read(p), read(x), read(h)
            tb, tm = text_marks_text(ts)
            xb, xm = xml_marks_text(xs)
            hn, n_dyn, n_dynx = html_marks_text(hs)
            st["bars_cmp"] += len(set(tb) | set(xb))
            st["marks"] += len(tm)
            st["html_dyn"] += n_dyn
            st["html_dynx"] += n_dynx
            declared = text_header_dyn(ts)
            if declared is not None:
                st["events"] += declared
            errs.extend(mark_errors(label, tb, tm, xb, xm, hn))
            errs.extend(vocab_errors(label, [n for _, n in tm] +
                                     [n for _, n in xm] + hn))
            errs.extend(declare_errors(label, declared, len(tm)))
            if sorted(tm) != want:
                errs.append("%s：档位应落在 %s，实际 %s" % (label, want, sorted(tm)))
            cols_got = dict(html_measure_columns(hs))
            got = [i for i, c in enumerate(cols_got.get(1) or []) if c]
            if got != cols:
                errs.append("%s：HTML 第 2 小节带记号的列应为 %s，实际 %r"
                            % (label, cols, got))
            offs_got = xml_dyn_offsets(xs)
            if offs_got.get(1) != offs[1]:
                errs.append("%s：XML offset 应为 %r，实际 %r"
                            % (label, offs, offs_got))
            r2, p2, h2, x2 = run(exe, synth, td, ("--no-dynamics",))
            if r2.returncode != 0:
                errs.append("%s [--no-dynamics]：退出码 %d" % (label, r2.returncode))
            else:
                left = (len(text_marks_text(read(p2))[1]) +
                        len(xml_marks_text(read(x2))[1]) +
                        len(html_marks_text(read(h2))[0]))
                if left:
                    errs.append("%s [--no-dynamics]：三端还剩 %d 个记号" % (label, left))

        # E：关得掉 —— 至少两份真带记号的素材上，三端必须清零
        for name in neg_from[:2]:
            mid = os.path.join(FIX, name)
            if not os.path.exists(mid):
                mid = os.path.join(EDGE, name)
            r, p, h, x = run(exe, mid, td, ["--no-dynamics"])
            if r.returncode != 0:
                errs.append("%s [--no-dynamics]：退出码 %d" % (name,
                                                              r.returncode))
                continue
            st["neg_cases"] += 1
            ts, xs, hs = read(p), read(x), read(h)
            left = (len(text_marks_text(ts)[1]) + len(xml_marks_text(xs)[1]) +
                    len(html_marks_text(hs)[0]))
            if left:
                errs.append("%s [--no-dynamics]：三端还剩 %d 个记号"
                            "（关不掉的记号 = 开关没走到底）" % (name, left))
            if text_header_dyn(ts) is not None:
                errs.append("%s [--no-dynamics]：页眉仍在声明「力度 N」" % name)

        # F：单轨选择 —— 部分输出这条路上三端必须仍同批，且选择真会减记号
        for name in TRACK_CASES:
            mid = os.path.join(FIX, name)
            if not os.path.exists(mid):
                continue
            full = full_marks.get(name)
            for t in (0, 1, 2):
                r, p, h, x = run(exe, mid, td, ["--track", str(t)])
                if r.returncode != 0:
                    continue
                st["track_cases"] += 1
                ts, xs, hs = read(p), read(x), read(h)
                tb, tm = text_marks_text(ts)
                xb, xm = xml_marks_text(xs)
                hn, _, _ = html_marks_text(hs)
                tag = "%s [--track %d]" % (name, t)
                errs.extend(mark_errors(tag, tb, tm, xb, xm, hn))
                errs.extend(declare_errors(tag, text_header_dyn(ts), len(tm)))
                if full is not None and len(tm) < full:
                    st["track_drops"] += 1
                    if len(st["track_drop_names"]) < 3:
                        st["track_drop_names"].append("%s→%d（全程 %d）"
                                                      % (tag, len(tm), full))

    if only:
        # 单份模式是排障入口（只看这一份的 A~F），覆盖面下限对它没有意义：
        # 把它印出来而不是报红，否则「我只想看看这一份」会被四条"未核"淹没，
        # 而"未核"一旦变成噪声，真失败也会被当成噪声读过去（#57）。
        print("--fixture 单份模式：只核这一份，覆盖面下限不参与（CI 走全量）")
    else:
        errs.extend(coverage_errors(st))
    print("核过 %d 份作品：逐小节比过 %d 个小节、数到 %d 个力度记号"
          "（HTML 里 .dyn %d 个 / .dynx %d 个）；页眉声明合计 %d 个事件"
          % (st["pieces"], st["bars_cmp"], st["marks"], st["html_dyn"],
             st["html_dynx"], st["events"]))
    print("按设计不出谱（rc≠0，不是缺陷）：%d 份%s"
          % (len(st["rejected"]),
             "".join(" %s(rc=%d)" % r for r in st["rejected"])))
    print("负向 --no-dynamics：%d 例三端清零；单轨选择：%d 例三端仍同批，"
          "其中 %d 例记号数比全程少"
          % (st["neg_cases"], st["track_cases"], st["track_drops"]))
    for d in st["track_drop_names"]:
        print("  单轨把记号选掉了：%s" % d)
    if errs:
        for e in errs:
            print("  [FAIL] " + e)
        print("力度记号三端对账：%d 处问题（核过 %d 份）"
              % (len(errs), st["pieces"]))
        return 1
    print("力度记号三端对账：A 三端同批 / B 逐小节对位 / C 词汇表 / D 声明与实印"
          " / E 关得掉 / F 单轨选择 / "
          "G 休止与跨小节长音内部换档 / H 同小节长音内部换档 / "
          "I 整小节静默处换档 / J 休止段起点换档 / "
          "K 静默小节内部换档 / K2 静默小节非整拍换档 / "
          "K3 一段挤三条换档 / K4 长音首小节换档 / "
          "K5 同小节长音里三条挤在一起 / K6 补洞长音里三条挤在一起 / "
          "K7 静默小节里力度往返 / K8 四分音符列三次往返 / "
          "K9 长音段头两档挤一个网格，全部通过")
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

    # --- 文本谱解析：小节序号按 `|` 累计，轨段落头重置 ---
    t1 = ("[Vocal] (2 音符)\n[mf] 1 2 3 4  |\n[p] 5 6 7 1'  |\n"
          "[Piano] (1 音符)\n[ff] 1,+3,+5 - - -  |\n")
    tb1, tm1 = text_marks_text(t1)
    ck(tb1 == Counter({0: 2, 1: 1}),
       "两条轨各自从第 0 小节起、按小节序号聚合（第 0 节两处）：%r" % (tb1,))
    ck([n for _, n in tm1] == ["mf", "p", "ff"],
       "文本谱记号名单应逐条读出：%r" % (tm1,))

    # 折行不许影响小节序号（打印折行与音乐小节无关）
    t2 = "[Vocal] (2 音符)\n[mf] 1 2 3 4  |\n5 6 7 1'  |\n"
    tb2, _ = text_marks_text(t2)
    ck(tb2 == Counter({0: 1}), "只有一个小节带记号，另一小节为空：%r" % (tb2,))

    # 和弦名 / 段落名不是力度记号（大小写与词汇表两道闸）
    t3 = "[Vocal] (1 音符)\n[Intro] [C] [mf] 1 2 3 4  |\n"
    _, tm3 = text_marks_text(t3)
    ck([n for _, n in tm3] == ["mf"],
       "和弦 [C] 与段落 [Intro] 不许当成力度记号：%r" % (tm3,))

    # 页眉声明：有字段才返回数，没有返回 None
    ck(text_header_dyn("1=C 大调    4/4    ♩=120    声部：X    力度 4\n") == 4,
       "页眉声明读不出 4")
    ck(text_header_dyn("1=C 大调    4/4    ♩=120    声部：X    力度 4 · 段落 1\n")
       == 4, "带「段落」字段时也要读出 4")
    ck(text_header_dyn("1=C 大调    4/4    ♩=120    声部：X\n") is None,
       "没有力度字段时应返回 None")

    # --- MusicXML 解析：按 part 各自数小节，聚合 ---
    x1 = ("<part id='P1'><measure number='1'><direction><dynamics><mf/>"
          "</dynamics></direction></measure><measure number='2'><direction>"
          "<dynamics><p/></dynamics></direction></measure></part>"
          "<part id='P2'><measure number='1'></measure><measure number='2'>"
          "<direction><dynamics><p/></dynamics></direction></measure></part>")
    xb1, xm1 = xml_marks_text(x1)
    ck(xb1 == Counter({0: 1, 1: 2}),
       "两个 part 按小节序号聚合应是 1 / 2：%r" % (xb1,))
    ck(sorted(n for _, n in xm1) == ["mf", "p", "p"],
       "MusicXML 记号名单应逐条读出：%r" % (xm1,))

    # --- HTML 解析：两种类名都数，样式表不算 ---
    h1 = ("<style>.dyn{color:#999}.dynx{position:absolute}</style><body>"
          "<span class='dyn'>mf</span><span class='dynx'>p</span>"
          "<span class='dynx pair'>f</span></body>")
    hn1, d1, dx1 = html_marks_text(h1)
    ck(sorted(hn1) == ["f", "mf", "p"], "HTML 应读出三个记号：%r" % (hn1,))
    ck((d1, dx1) == (1, 2), "dyn 1 个 / dynx 2 个，实际 %r" % ((d1, dx1),))

    # --- A：三端不同批要报 ---
    tb = Counter({0: 1})
    xb = Counter({0: 1})
    ck(mark_errors("t", tb, [(0, "mf")], xb, [(0, "mf")], ["mf"]) == [],
       "三端同批时不许报")
    ck(mark_errors("t", tb, [(0, "mf")], xb, [(0, "mf")], ["mf", "p"]) != [],
       "HTML 多一个记号必须报")
    ck(mark_errors("t", tb, [(0, "mf")], xb, [(0, "p")], ["mf"]) != [],
       "同一小节换了档位名也必须报（只比个数会漏）")

    # --- B：总数相等但小节错位，只有逐小节那条抓得到 ---
    tb2b = Counter({0: 1, 1: 0})
    xb2b = Counter({0: 0, 1: 1})
    same_total = (sum(tb2b.values()) == sum(xb2b.values()))
    e = mark_errors("t", tb2b, [(0, "mf")], xb2b, [(1, "mf")], ["mf"])
    ck(same_total and e != [],
       "记号整体前移一个小节：总数相同，必须靠逐小节对位抓到（#72）")

    # --- C：词汇表过期要报 ---
    ck(vocab_errors("t", ["mf", "p"]) == [], "认得的档位不许报")
    ck(vocab_errors("t", ["mf", "zzz"]) != [], "不认得的档位必须报")

    # --- D：声明与实印 ---
    ck(declare_errors("t", 3, 6) == [],
       "双声部共用通道时声明 3 实印 6 是合法的（不许报）")
    ck(declare_errors("t", 11, 4) == [],
       "crescendo 中间档让声明大于实印也是合法的（不许报）")
    ck(declare_errors("t", None, 2) != [], "有记号却没声明必须报")
    ck(declare_errors("t", 2, 0) != [], "声明了却一处没印必须报")
    ck(declare_errors("t", 0, 3) != [], "声明 0 却有记号必须报")

    # --- E：覆盖不足必须报未核 ---
    full = {"pieces": MIN_PIECES, "bars_cmp": MIN_BARS, "marks": MIN_MARKS,
            "html_dyn": MIN_DYN_CLASS, "html_dynx": MIN_DYNX, "neg_cases": 2,
            "track_cases": MIN_TRACK_CASES, "track_drops": 1,
            "in_bar_cases": 1, "silent_cases": 1, "rest_cases": 1,
            "mid_bar_cases": 1, "offbeat_cases": 1,
            "multi_rest_cases": 1, "held_head_cases": 1,
            "bar_note_cases": 1, "bar_hole_cases": 1,
            "roundtrip_cases": 1, "note_roundtrip_cases": 1,
            "held_roundtrip_cases": 1}
    ck(coverage_errors(full) == [], "齐备时不许报未核")
    ck(any("K2" in e for e in coverage_errors(dict(full, offbeat_cases=0))),
       "非整拍换档的内存样本一份没跑时必须报未核（K2 判据空转）")
    ck(any("K3" in e for e in coverage_errors(dict(full, multi_rest_cases=0))),
       "一段挤三条换档的样本没跑时必须报未核（K3 判据空转）")
    ck(any("K4" in e for e in coverage_errors(dict(full, held_head_cases=0))),
       "长音首小节换档的样本没跑时必须报未核（K4 判据空转）")
    ck(any("K5" in e for e in coverage_errors(dict(full, bar_note_cases=0))),
       "同小节长音三条挤在一起没跑时必须报未核（K5 判据空转）")
    ck(any("K6" in e for e in coverage_errors(dict(full, bar_hole_cases=0))),
       "补洞长音三条挤在一起没跑时必须报未核（K6 判据空转）")
    ck(any("K7" in e for e in coverage_errors(dict(full, roundtrip_cases=0))),
       "静默小节力度往返没跑时必须报未核（K7 判据空转）")
    ck(any("K8" in e for e in coverage_errors(dict(full, note_roundtrip_cases=0))),
       "四分音符列三次往返没跑时必须报未核（K8 判据空转）")
    ck(any("K9" in e for e in coverage_errors(dict(full, held_roundtrip_cases=0))),
       "长音段头挤档没跑时必须报未核（K9 判据空转）")
    for key in ("pieces", "bars_cmp", "marks", "html_dyn", "html_dynx",
                "neg_cases", "track_cases", "in_bar_cases", "silent_cases",
                "rest_cases", "mid_bar_cases"):
        broke = dict(full)
        broke[key] = 0
        ck(coverage_errors(broke) != [], "%s=0 必须报未核" % key)

    # G：内存构造器必须真能造出素材（造不出来时 G 会静默空转）
    blob = make_fixture.build_dyn_inside()
    ck(len(blob) > 100 and blob[:4] == b"MThd",
       "内存素材构造器产出了合法 SMF 头（%d 字节）" % len(blob))
    # 奇数 division 那一份也要真造得出来：它守的是「切点不合格 → 退到段头
    # 印」，构造器认了 division 参数却没生效的话，两份素材会一模一样，这条
    # 判据就退化成重复核同一份（#70 同数≠同义）。
    blob_odd = make_fixture.build_dyn_inside(425)
    ck(len(blob_odd) > 100 and blob_odd[:4] == b"MThd" and blob_odd != blob,
       "奇数 division（425）的构造器另造出一份不同素材（%d 字节）"
       % len(blob_odd))

    # K5/K6：两份内存构造器必须真造出**不同**素材——只写 K5 的循环、
    # printShift 那条支路要是空转，两份样本就会退化成同一份（#70）。
    b5 = make_fixture.build_dyn_multi_in_bar_note()
    b6 = make_fixture.build_dyn_multi_in_bar_note_hole()
    ck(len(b5) > 100 and b5[:4] == b"MThd",
       "内存素材 build_dyn_multi_in_bar_note 造出了合法 SMF")
    ck(len(b6) > 100 and b6[:4] == b"MThd" and b6 != b5,
       "补洞样本 build_dyn_multi_in_bar_note_hole 造出了另一份 SMF")
    b7 = make_fixture.build_dyn_roundtrip_in_rest()
    ck(len(b7) > 100 and b7[:4] == b"MThd" and b7 != b5 and b7 != b6,
       "往返样本 build_dyn_roundtrip_in_rest 造出了第三份 SMF")
    b8 = make_fixture.build_dyn_roundtrip_in_note()
    b9 = make_fixture.build_dyn_roundtrip_in_held_head()
    ck(len(b8) > 100 and b8[:4] == b"MThd" and b8 not in (b5, b6, b7),
       "三次往返样本 build_dyn_roundtrip_in_note 造出了第四份 SMF")
    ck(len(b9) > 100 and b9[:4] == b"MThd" and b9 not in (b5, b6, b7, b8),
       "长音段头样本 build_dyn_roundtrip_in_held_head 造出了第五份 SMF")

    # I：HTML 逐小节 .dyn 解析——静默小节缺一条必须被看见
    hsample = ("<body><span class='measure'><span class='marks'>"
               "<span class='dyn'>f</span></span><span class='notes'>1</span></span>"
               "<span class='measure'><span class='marks'>"
               "<span class='barno'>2</span></span><span class='notes'>0</span></span>"
               "<span class='measure'><span class='marks'>"
               "<span class='barno'>3</span><span class='dyn'>ff</span>"
               "</span><span class='notes'>1</span></span></div></div></div>")
    hb = []
    hbody = hsample[RE_HTML_BODY.search(hsample).start():]
    for bi, meas in enumerate(
            re.findall(r"<span class='measure'>(.*?)"
                       r"(?=<span class='measure'>|</div></div></div>)",
                       hbody, re.S)):
        hb.append((bi, re.findall(r"class='dyn'>([a-z]+)<", meas)))
    ck(hb == [(0, ["f"]), (1, []), (2, ["ff"])],
       "HTML 逐小节 .dyn 解析（缺静默小节那条要看得见）：%r" % (hb,))
    ck(not any(bi == 1 and "p" in names for bi, names in hb),
       "缺了静默小节那条时断言必须报")
    blob_silent = make_fixture.build_empty_bar_dyn()
    ck(len(blob_silent) > 100 and blob_silent[:4] == b"MThd",
       "内存素材 build_empty_bar_dyn 造出了合法 SMF")

    # K：HTML 逐列解析——「第几列」必须真的读得出来，否则 K 的断言退化成
    # 「数总数」，而总数相同正是「贴在第一列」与「落在出事那一拍」的差别（#70）
    hcol = ("<body><span class='measure'><span class='marks'>"
            "<span class='dyn'>f</span></span><span class='notes'>"
            "<span class='note half'><span class='dynx'>p</span>0</span>"
            "<span class='note half'>0</span></span></span>"
            "</div></div></div>")
    ck(html_measure_columns(hcol) == [(0, [["p"], []])],
       "HTML 逐列解析应读成 [[p], []]：%r" % (html_measure_columns(hcol),))
    hcol2 = ("<body><span class='measure'><span class='marks'>"
             "<span class='barno'>2</span></span><span class='notes'>"
             "<span class='note quarter'>0</span>"
             "<span class='note half'><span class='dynx'>ff</span>0</span>"
             "<span class='note quarter'><span class='dynx'>mp</span>0</span>"
             "</span></span></div></div></div>")
    ck(html_measure_columns(hcol2) == [(0, [[], ["ff"], ["mp"]])],
       "两档的逐列位置必须读得出来：%r" % (html_measure_columns(hcol2),))
    xoff = ('<measure number="2"><direction><offset>960</offset></direction>'
            '</measure><measure number="4"><offset>480</offset>'
            '<offset>1440</offset></measure>')
    ck(xml_dyn_offsets(xoff) == {1: [960], 3: [480, 1440]},
       "XML offset 应按小节读成 {1: [960], 3: [480, 1440]}：%r"
       % (xml_dyn_offsets(xoff),))
    blob_steps = make_fixture.build_empty_bar_dyn_steps()
    ck(len(blob_steps) > 100 and blob_steps[:4] == b"MThd",
       "内存素材 build_empty_bar_dyn_steps 造出了合法 SMF")
    # 与 I 的样本必须是两份不同素材：同数不同义就退化成重复核同一份（#70）
    ck(blob_steps != blob_silent,
       "静默小节内部换档的样本不许与「小节线换档」那份逐字节相同")

    # F：单轨选择下「一例都没减记号」= 选择没生效，必须报
    broke = dict(full)
    broke["track_drops"] = 0
    ck(coverage_errors(broke) != [], "track_drops=0 必须报：选择没生效")

    print("check_dyn_marks self-test: %d 项，%d 失败" % (n, len(failed)))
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
