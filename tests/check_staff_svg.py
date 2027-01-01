#!/usr/bin/env python3
"""SVG 五线谱产物对账（v1.299.0）。

五线谱 SVG 只从 renderMusicXml() 的产物再渲染一次。这个守卫把两边都当
判据来源，逐份数 SVG 元素：

  * 符头 == XML <pitch>
  * 休止符 == XML <rest/>
  * 歌词 == XML <lyric>（含 extend 的破折号也算一格）
  * 和弦名 == XML <harmony>、方向记号 == XML <direction> 的 words / tempo /
    dynamics（楔形按起音计，stop 不落笔）
  * 连梁段：按 XML <beam> 的 begin/continue/end 成组还原每条梁线（v1.312.0，
    不再按 <beam> 元素个数一一对应，见 #124）
  * 延音线 == XML <tie type="stop">（跨谱行的行末续接段另计，见 #123）
  * 谱线 == 每小节 × 每谱表 5 行；谱号 == 每小节 × 每谱表 1 把

另外核三件容易「各自正确、合起来说谎」的事：加 --svg 不改 MusicXML 一个
字节；同一输入两次导出逐字节同；SVG 能严格解析且不含 <script>。

v1.301.0 起增加「符干方向」关系判据（#112：数对了不等于画对了）：
每颗符头相对本谱表中线（staffY+20）的位置决定符干朝向——中线以上朝下、
以下朝上。判据从 XML 的 (part, measure, sys) 精确算出 sy，不用「最近谱线」
猜系统（极低音的 cy 会掉到别的 part 区域）。大谱表 staff 归属是独立问题，
本判据只覆盖单谱表素材。

v1.302.0 起增加「符头落位」关系判据（#114）：每颗符头的 cy 必须等于
「本谱表 staffY + 40 - (音级 - 该谱表底线音级) × 半格」，其中 staffY 由
XML 的 <staff> 元素决定（不是 <note> 属性！）。这条直接抓住 v1.301 的
bug：SVG 读取器把 <staff> 当属性读，恒取缺省 1，大谱表下行谱所有音被
当上行谱画在 treble 映射位置，低音越低的音偏得越远。#112 的符干判据
只查朝向、不查绝对落位，所以漏掉了它；本判据按渲染顺序逐颗核对 cy。

v1.303.0 起增加「休止符落位」关系判据（#115）：休止符没有 pitch，SVG
早先却让它按默认 step=""/octave=4 走音高映射，高音谱表算到 staffY+50
（谱表下方）、低音谱表算到 staffY-10（谱表上方）——同一个符号随谱号上下
翻转，没有一个画在谱表内。判据从 XML 的 (part, measure, sys, staff) 精确
还原 sy，按 SVG path 的起点 y 加类型偏移回推中心，逐颗对账；#114 的符头
判据跳过休止符，所以漏掉了它。

v1.304.0 曾修正判据本身的一刀切：五线谱规范里全休止符挂第四线下方、二分
休止符坐在第三线上。但当时把「第四线」误当成 staffY+30，画到第二间；而且
二分休止符压跨在中线上。v1.307.0 按规范重钉几何（#119）：线从下往上数，
全休止符挂在第 4 线下方（treble 第 4 线 = sy+10，矩形 10..17），二分休止符
坐在第 3 线（中线 sy+20）上方（矩形 13..20），其余以中线为中心。判据直接
对休止符矩形相对本谱表几何的起点/贴线关系，不再用「大约中心」。

v1.305.0 起增加「调号落位」关系判据（#117）：drawKey 早先按 i%3 把升降号
排成一条螺旋（偏移 20/42/54/35…），3 个降号时第 2 个就掉出谱表底线；
低音谱表也照搬高音谱表的线间位置。调号此前连数量都没被核过。现在按
(part, measure, sys, staff, clef, fifths) 还原每个升降号应落的线/间，
逐颗核对符号与绝对 y 坐标。

v1.306.0 起增加「加线」关系判据（#118）：符头悬在谱表外第一间（高音谱表
G5=sy-5、D4=sy+45）并不压任何加线，不该补线；v1.305 的循环把「盖住符头」
写成 y-5 / y+5 的余量，118 份素材共多画 374 条假加线（漏画 0 条）。期望值
按每颗符头的 (staff, clef, pitch) 推出的 sy/cy 逐条生成，SVG 侧按 notehead
文档顺序归属 ledger，逐颗对账。

v1.307.0 起增加「附点」关系判据（#119）：附点整族此前没有任何判据——带附点
的休止符在 drawRest() 里完全不画（26 份素材 71 颗丢点），带附点的音符固定
画在 cy=y-3（在间的音偏 3px、在线上的音偏 2px，而规范要求附点落在间里：
线上音取上方一间 y-5、间中音取同间 y；休止符附点统一在第三间 sy+15）。
判据从 XML 的 (part, measure, sys, staff, type, pitch) 还原每颗附点应有的
cy，并按符号顺序核对附点数、附点与符号的横向 14px 关系。

v1.308.0 起增加「演奏法记号」关系判据（#120）：SVG 的 artic 此前把
MusicXML 元素名当文字印出（谱面上写着 "staccatissimo"），且 SvgNote 只有
单个 string、后一个记号覆盖前一个；tests/ 里没有任何判据看过 SVG artic。
判据按 XML 的 (note 顺序, notations 内顺序) 还原每颗符头应挂的记号，再按
SVG 的 notehead → artic 文档归属逐颗核对记名/顺序/data-mark、符号形态
（圆点/楔形/短横/折线/tr 文本）与落位（符干对侧、距符头 9..30px、横向
<=26px、同头多记号 y 齐平且 x 间距 >=10px）。

v1.309.0 起增加「符尾」关系判据（#121）：SVG 一直只画符干不画符尾，143 颗
无连梁的八分/十六分/三十二分音符在谱面上与四分音符长得一样，时值只靠符尾
区分、丢了就读不出来；tests/ 里也没有任何判据看过 flag。判据按 XML 的
(type, 有无 <beam>) 算出每颗音应挂几条符尾，再逐颗核对 data-flags / data-type、
路径子段数、起点是否在符干末端、逐条间距 8px、朝符头方向排开、且始终在符干
右侧并朝符头弯（不随符干镜像到左侧）。

v1.310.0 起增加「连音线 slur」关系判据（#122）：旧版 slur 固定画在符头上方
y-20、控制点只按起音 y1 往上 36，不看符干方向也不认 placement（7 处素材起音
符干全朝上，弧线从符干中间穿过）；已开列表只按 voice 当键，同声部 number 不同
的两条嵌套 slur 互相覆盖，外圈退化成 nx-24 的幽灵弧；换谱行就清空，跨行 slur
同样只剩幽灵弧。判据镜像布局口径（谱行 → part → 小节 → 音，x 按声部已走时值
占比）还原每段弧的起止音头，逐段核对端点外移 20px、控制点居中且再外移 16px、
落侧为符干对侧（起音带歌词一律上方、placement 显式指定优先）；跨行续接按
12px 离边分段，孤立 stop 不画幽灵弧。

v1.311.0 起增加「延音线 tie」关系判据（#123）：旧版 tie 固定画在符头上方
y-14、控制点只按起音 y1-28（130 份素材里 37 对延音线符干朝上，弧线从符干
中间穿过）；起止只存两个 bool，已开列表按 voice 单键且每换谱行就清空，跨行
延音线（68 段）在下一行只剩 nx-24 的幽灵短线；和弦同声部多颗音共用 voice，
后一颗把前一颗的起音顶掉（16 对）。判据镜像布局口径（谱行 → part → 小节 →
音）按 (voice, number, staff, 音高) 配对还原每段弧，逐段核对端点外移 14px、
控制点按两端更外一侧再外移 14px、落侧为符干对侧（带歌词一律上方、placement
显式指定优先）；跨行按 12px 离边续接，孤立 stop 不画幽灵弧。

v1.312.0 起增加「连梁 beam」关系判据（#124）：旧版把每个 <beam> 元素画成
一条固定 [nx, nx+22] 的水平短线——579 个 beam 元素画成 579 条等长短线，
同组各音互不相连、多级梁（十六/三十二分）全叠在同一条 y、钩形梁与 forward/
backward hook 不认、和弦重复写的 beam 叠画、混向组里梁落在符干另一侧。
判据镜像布局口径按 (staff, voice) 的 level-1 begin..end 成组：组内所有音统一
符干方向（离中线最远者决定、平手取先出现），符干伸到梁线；梁线横跨组首尾
符干末端、首尾高差线性倾斜，组内任何音更高/更低时整条梁外移让开；第 L 级梁
向符头方向偏 (L-1)*8px；forward/backward hook 从该音符干向组内邻音伸出
min(12, 邻距/2)（下限 4）；每颗音的和弦重复 beam 合并为一个事件，不重复画段。

v1.313.0 起增加「歌词落位」与「注记落位/避让」关系判据（#125）：歌词此前
只在 compare_counts 数个数，不看是否挂在对应音符正下方；一个音多条
<lyric>（多段歌词）只留最后一条；休止符上的歌词丢失。和弦名与方向记号
更糟：<harmony> 只存字符串、<direction> 的 <offset> 读了就丢，所有注记按
「本节第几个」排固定格位（方向 x+62+(i%4)*34、和弦 x+62+hi*40），小节中途
的和弦名/变速记号被画到小节头、offset 完全失效、四个以上注记叠在谱表顶端
甚至画到页面外，楔形记号一律画成 18px 水平短线且 stop 也落笔、渐弱与 stop
不可分。现在判据镜像小节游标（<note> 走 duration、<backup>/<forward> 增减、
注记 tick = 游标 + <offset>）、两套行带（和弦名占贴近谱表的行带、方向记号
在其上）的贪心分行与 14px 行距，逐条核对 class / data-kind / data-tick /
data-offset / data-row / data-staff / 文字 / x / y（楔形按两段斜线 path），
并核同行不叠画（间距 >= 宽度 + 3px）；歌词逐条核对挂在对应符头下方
（文字 x-6、extend 独占补位「—」x-4、基线 staffY+62、多段按 number 分行
每行下移 14px）；第 4 行起系统整体下移 (rows-1)*14 - 29px 的留白也一并核。

v1.314.0 起增加「调号横排 / 拍号落位」与「临时记号作用域与落位」判据（#126）：
drawKey 此前把每个调号符号都画在同一条 x 上（x 不前进），多个升降号按线间
纵向 5px 间距叠成一列压字，而拍号公式早已按「每枚 9px」预留宽度；现在逐枚
右移 9px 横排、拍号接在其后 12px，判据逐枚核对符号、x、y。临时记号整族此前
只按 alter==±1 在 x-20 画 #/b：调号已经表达的升降号重复印、同小节同音高第二
次再印、该印还原号的地方不画、重升重降丢失、和弦同 x 的两枚叠在一起；现在
镜像 layoutAccidentals()（状态键 谱表/八度/音名、缺省取本小节有效调号、alter
与状态不同才印并更新、同 x 纵向会叠左移 9px），逐条核对坐标、字形、data-acc
与文档顺序。

用法：
    python3 tests/check_staff_svg.py [exe]
    python3 tests/check_staff_svg.py --self-test
"""
import glob
import os
import re
import subprocess
import math
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
EXE = os.path.join(ROOT, "build", "midi2jianpu.exe" if os.name == "nt" else "midi2jianpu")

# 连梁不在这里按元素个数对账：一个 <beam> 是组内一个音符的状态，SVG 一条梁线
# 横跨整组（见 #124 与 beam_position_errors）；其余四类按符号个数一一对应。
PAIRS = [
    ("pitch", "notehead"),
    ("rest", "rest"),
    ("lyric", "lyric"),
    ("harmony", "harmony"),
]
MIN_PIECES = 130


BARS_PER_SYSTEM = 4
# 与 staff_svg.cpp 的布局常量保持一致（符干/落位判据据此还原 sy）
_STAFF_TOP, _PART_H, _SYS_GAP, _STAFF_GAP, _LINE_STEP = 40, 150, 40, 64, 10
_STEP_INDEX = {c: i for i, c in enumerate("CDEFGAB")}
# drawRest() 各类休止符 path 起点 y 相对谱表顶线 sy 的偏移（见 staff_svg.cpp）：
# whole 挂第 4 线（sy+10）下方 → 起点 sy+10；half 坐第 3 线（sy+20）上方 →
# 矩形 7px 高，起点 sy+13；其余以中线 sy+20 为中心 → 起点 sy+6（y-14）。
_REST_TOP_OFFSET = {"whole": 10, "half": 13}
# 调号升降号相对谱表顶线 sy 的偏移（见 staff_svg.cpp 的 keyOffsets）：
# 升序 F C G D A E B，降序 B E A D G C F；符号中心在对应线/间上，
# label 基线再加 _KEY_BASELINE（与临时记号同口径的 +5）。
_KEY_OFFSETS = {
    ("G", 1): (0, 15, -5, 10, 25, 5, 20),
    ("G", -1): (20, 5, 25, 10, 30, 15, 35),
    ("F", 1): (10, 25, 5, 20, 35, 15, 30),
    ("F", -1): (30, 15, 35, 20, 40, 25, 45),
}
_KEY_BASELINE = 5
# 调号 / 临时记号的横向几何（v1.314.0，与 staff_svg.cpp 同口径）：调号首枚
# 相对小节左缘 44px、逐枚右移 9px；拍号接在调号宽度后 12px；临时记号左缘
# 离符头 19px、估算字宽 9px、同 x 纵向叠置时左移 9px。
_KEY_X, _KEY_STEP = 44, 9
_TS_GAP = 12
_ACC_OFF, _ACC_W, _ACC_STEP = 19, 9, 9
# 头部占位（#145，v1.333.0，与 staff_svg.cpp 的 render 同口径）：本小节画头
# 部时谱号 / 调号 / 拍号占住的右缘；临时记号默认位置 x < 头部右缘时右移到右缘。
# 谱号占位 = x+10 + (谱号线==4 ? 19 : 16)；拍号数字占位宽按位数算
# （#146：一位数沿用 #145 的 10px 余量，两位数起每位 8px，与 timeSigWidth 同口径）。
_TS_DIGIT_W = 10

def _ts_digit_w(beats, beat_type):
    digits = max(len(str(beats)), len(str(beat_type)))
    return max(_TS_DIGIT_W, digits * 8)
# 演奏法记号的独立形态表（#120）：图形记号不得用文字冒充，trill-mark 惯例写 tr。
# 未列出的记号按 text 兜底（产品须保留原名并带 data-mark，检查器不静默吞）。
_ARTIC_SHAPE = {
    "staccato": "circle",
    "staccatissimo": "polygon",
    "tenuto": "line",
    "accent": "polyline",
    "strong-accent": "polyline",
    "marcato": "polyline",
    "trill-mark": "text",
}
_ARTIC_ORNAMENT_SKIP = ("wavy-line", "accidental-mark")
# 符尾条数（#121）：名义时值决定条数，三连音只缩时长不改条数；带 <beam> 由连梁代替。
_FLAG_COUNT = {"eighth": 1, "16th": 2, "32nd": 3, "64th": 4, "128th": 5}
_FLAG_STEP = 8
# 连音线几何（#122，见 staff_svg.cpp 的 SLUR_GAP / SLUR_ARCH / SLUR_EDGE）：
# 端点离符头 20px，控制点在两端更外一侧再外移 16px，跨行续接离小节边 12px。
_LEFT, _LABEL, _MEAS_W = 40, 110, 210
# 谱名标签可用宽度与省略号宽度（v1.315.0，与 staff_svg.cpp 同口径）
_PART_NAME_MAX = _LABEL - 8
_ELLIPSIS_W = 7
_SLUR_GAP, _SLUR_ARCH, _SLUR_EDGE = 20, 16, 12
# 演奏法记号几何（#142，v1.330.0）：中心离符头外侧 16px（符干对侧），各符号
# 从中心向外的最大外伸见 _artic_extent；延音线-记号避让的保守外推量 = TIE_GAP +
# TIE_ARCH/2 + 3 + ext - _ART_GAP。
_ART_GAP = 16
_ART_EXT = {"staccato": 2, "tenuto": 1, "staccatissimo": 4, "accent": 4,
            "strong-accent": 4, "marcato": 4}
# 延音线几何（#123，见 staff_svg.cpp 的 TIE_GAP / TIE_ARCH / TIE_EDGE）：
# 端点离符头 14px，控制点在两端更外一侧再外移 14px，跨行续接离小节边 12px。
_TIE_GAP, _TIE_ARCH, _TIE_EDGE = 14, 14, 12
# 连梁几何（#124，见 staff_svg.cpp 的 BEAM_STEM / BEAM_STEP / BEAM_HOOK）：
# 符干默认 34px，多级梁每层朝符头偏 8px，钩形梁取邻距一半并夹在 4..12px。
_BEAM_STEM, _BEAM_STEP, _BEAM_HOOK, _BEAM_HOOK_MIN = 34, 8, 12, 4
# 歌词 / 注记几何（#125，见 staff_svg.cpp 的 LYRIC_* / ANN_* / WEDGE_*）：
# 歌词第一行基线离谱表顶线 62px、每多一段下移 14px；注记第 0 行基线离谱
# 表顶线 22px、每多一行上移 14px；同行最小间隙 3px、行右边界 = 小节宽 - 2；
# 楔形记号宽 18px、开口半高 5px（中线在基线 -4px）；系统上方 60px 只够 3 行，
# 第 4 行起整系统下移 (rows-1)*14 + 22 + 9 - 60。
_LYRIC_BASE, _LYRIC_ROW_STEP = 62, 14
# 歌词墨迹与避让间隙（#132，v1.320.0）：13px 字顶约在基线 -12、底约 +2；
# 与符头 (±5) / 加线 (±1) / 符干 (描边 ±1) 的实际盒不得重叠。
_LYRIC_INK_TOP, _LYRIC_INK_BOT, _LYRIC_CLEAR = 12, 2, 3
# 歌词可用宽度由 _MEAS_W 派生：歌词从符头下方 x-6 起排，小节点右边界
# MEAS_W-2，可用总宽 = MEAS_W-2-6 = 362px；超宽按同一把 utf8Width 尺子
# 截断补 …（#130，v1.318.0）。
_ANN_BASE, _ANN_ROW_STEP, _ANN_GAP, _ANN_RIGHT = 22, 14, 3, _MEAS_W - 2
_WEDGE_W, _WEDGE_H = 18, 5
_ANN_TOP_ROOM = 60


def _clef_state_by_part(xml_root):
    """每 part 每 measure 的 (staves, clef1) 累积状态（attributes 只在变化时写）。"""
    state = []
    for part in xml_root.findall("part"):
        staves, clef1 = 1, "G"
        arr = []
        for meas in part.findall("measure"):
            at = meas.find("attributes")
            if at is not None:
                s = at.find("staves")
                if s is not None and s.text and int(s.text) > 0:
                    staves = int(s.text)
                for cf in at.findall("clef"):
                    sg = cf.find("sign")
                    if sg is None or cf.get("number") == "2":
                        continue
                    clef1 = sg.text
            arr.append((staves, clef1))
        state.append(arr)
    return state


def notehead_position_errors(xml_root, svg_root):
    """返回 [(说明, 期望cy, 实际cy)]：每颗符头是否落在 XML 音高+staff 指定的位置。

    渲染顺序是 sys → part → measure(col) → note，与 staff_svg.cpp 的 render()
    一致。符头 cy 由谱表底线和音级差算出：staffY+40-(dia-bottom)*5。
    大谱表下行谱（staff==2）与低音谱表单谱表（clef1=='F'）底线都是 G2。
    SVG 的 <staff> 一旦被当成属性误读，下行谱音会算成 staff=1、落在
    treble 位置，本判据逐颗比对 cy 即可抓出（#114）。
    """
    parts = xml_root.findall("part")
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    max_bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (max_bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    state = _clef_state_by_part(xml_root)

    expected = []
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                staves, clef1 = state[pi][mi]
                for note in measures[mi].findall("note"):
                    if note.find("rest") is not None:
                        continue
                    pit = note.find("pitch")
                    if pit is None:
                        continue
                    step = pit.findtext("step", "C")
                    octave = int(pit.findtext("octave", "4"))
                    stel = note.find("staff")
                    staff = int(stel.text) if stel is not None and stel.text else 1
                    dia = octave * 7 + _STEP_INDEX.get(step, 0)
                    bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                    sy = y_top + (staff - 1) * gap[sys][pi]
                    expected.append(sy + 40 - (dia - bottom) * (_LINE_STEP // 2))

    heads = [float(e.get("cy")) for e in svg_root.iter()
             if e.get("class") == "notehead" and e.get("cy") is not None]
    if not heads:
        return []       # 合成 SVG 无符头：本判据只管真实产物的落位
    if len(expected) != len(heads):
        return [("符头/音高配对数", len(expected), len(heads))]
    errs = []
    for want, got in zip(expected, heads):
        if abs(want - got) > 0.01:
            errs.append(("符头落位 cy=%d" % round(got), round(want), round(got)))
    return errs


def rest_position_errors(xml_root, svg_root):
    """返回 [(说明, 期望 path 起点 y, 实际 path 起点 y)]：休止符是否按规范落位。

    休止符没有 pitch，渲染器早先让它按默认 step=""/octave=4 走音高映射，
    高音谱表算到 staffY+50、低音谱表算到 staffY-10，随谱号上下翻转（#115）。
    期望 sy 从 XML 的 (part, measure, sys, staff) 精确还原；实际起点 y 从 SVG
    rest path 的起点读取。按渲染顺序逐颗对账。

    v1.304 把全休止符的「第四线」误当成 staffY+30（画到第二间），二分休止符
    也跨在中线上；v1.307 起按规范钉几何（#119）：全休止符矩形挂第 4 线下方
    （起点 sy+10，矩形 10..17），二分休止符矩形坐第 3 线（起点 sy+13，
    矩形 13..20），其余以中线 sy+20 为中心（起点 sy+6，zigzag 中心 ny）。
    """
    parts = xml_root.findall("part")
    if not parts:
        return []
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    max_bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (max_bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)

    expected = []
    for sys in range(systems):
        for pi, part in enumerate(parts):
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            measures = part.findall("measure")
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                for note in measures[mi].findall("note"):
                    if note.find("rest") is None:
                        continue
                    stel = note.find("staff")
                    staff = int(stel.text) if stel is not None and stel.text else 1
                    sy = y_top + (staff - 1) * gap[sys][pi]
                    ty = note.findtext("type", "quarter")
                    expected.append((sy + _REST_TOP_OFFSET.get(ty, 6), ty))

    import re
    rests = []
    for e in svg_root.iter():
        if e.get("class") == "rest":
            m = re.search(r"M-?\d+\s+(-?\d+)", e.get("d", ""))
            if m:
                rests.append((int(m.group(1)), e.get("type", "quarter")))
    if not rests:
        return []       # 合成 SVG 无休止符：本判据只管真实产物的落位
    if len(expected) != len(rests):
        return [("休止符配对数", len(expected), len(rests))]
    errs = []
    for (want, ty), (y0, _rty) in zip(expected, rests):
        if abs(want - y0) > 1:
            errs.append(("休止符起点 y=%d" % y0, want, y0))
    return errs


def dot_position_errors(xml_root, svg_root):
    """返回 [(说明, 期望 (cx-基准, cy), 实际 (cx-基准, cy))]：附点数量与落位。

    v1.307 前附点整族没有判据（#119）：带附点的休止符完全不画（drawRest 不认
    dot），带附点音符固定 cy=y-3，在间/线上都偏 2~3px。期望值从 XML 的
    (part, measure, sys, staff, type, pitch) 还原：
      * 休止符：附点落在第三间 sy+15，横向 x+14（与休止符中心差 14px）；
      * 音符：符头在线上（相对谱线偏移 0）→ 上方一间 cy-5；在间中 → 同间 cy。
    横向基准：音符取前一颗 notehead 的 cx；休止符取 path 起点 + 7（whole/half
    矩形）或 +5（zigzag）。按文档顺序逐颗对账，数量不符先报配对数。
    """
    parts = xml_root.findall("part")
    if not parts:
        return []
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    max_bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (max_bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    state = _clef_state_by_part(xml_root)

    expected = []
    for sys in range(systems):
        for pi, part in enumerate(parts):
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            measures = part.findall("measure")
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                staves, clef1 = state[pi][mi]
                for note in measures[mi].findall("note"):
                    if note.find("dot") is None:
                        continue
                    stel = note.find("staff")
                    staff = int(stel.text) if stel is not None and stel.text else 1
                    sy = y_top + (staff - 1) * gap[sys][pi]
                    if note.find("rest") is not None:
                        expected.append((14, sy + 15))
                        continue
                    pit = note.find("pitch")
                    if pit is None:
                        continue
                    step = pit.findtext("step", "C")
                    octave = int(pit.findtext("octave", "4"))
                    dia = octave * 7 + _STEP_INDEX.get(step, 0)
                    bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                    ny = sy + 40 - (dia - bottom) * (_LINE_STEP // 2)
                    rel = (ny - sy) % _LINE_STEP
                    expected.append((14, ny - 5 if rel == 0 else ny))

    import re
    dots = []
    anchor_x = None
    for el in svg_root.iter():
        cls = el.get("class")
        if cls == "notehead" and el.get("cx") is not None:
            anchor_x = int(round(float(el.get("cx"))))
        elif cls == "rest":
            d = el.get("d", "")
            m = re.search(r"M(-?\d+)\s+", d)
            if m:
                anchor_x = int(m.group(1)) + (7 if "h14v7h-14z" in d else 5)
        elif cls == "dot" and el.get("cx") is not None:
            cx = int(round(float(el.get("cx"))))
            cy = int(round(float(el.get("cy"))))
            dx = cx - anchor_x if anchor_x is not None else 9999
            dots.append((dx, cy))
    if not dots and not expected:
        return []       # 两边都无附点：本判据只管真实产物的附点
    if len(expected) != len(dots):
        return [("附点配对数", len(expected), len(dots))]
    errs = []
    for (wdx, wcy), (gdx, gcy) in zip(expected, dots):
        if wdx != gdx or wcy != gcy:
            errs.append(("附点 dx=%d cy=%d" % (gdx, gcy), (wdx, wcy), (gdx, gcy)))
    return errs


def _xml_articulations(note):
    """按 MusicXML 文档顺序列出该 note 的演奏法记号名。"""
    marks = []
    for no in note.findall("notations"):
        for ar in no.findall("articulations"):
            for k in ar:
                marks.append(k.tag)
        for orn in no.findall("ornaments"):
            for k in orn:
                if k.tag not in _ARTIC_ORNAMENT_SKIP:
                    marks.append(k.tag)
    return marks


def _artic_center(el):
    """从元素自身几何取记号中心（不读产品自报坐标）。text 的 y 是基线，-3 估中心。"""
    tag = el.tag.rsplit("}", 1)[-1]
    try:
        if tag == "circle":
            return float(el.get("cx")), float(el.get("cy"))
        if tag == "line":
            return ((float(el.get("x1")) + float(el.get("x2"))) / 2.0,
                    (float(el.get("y1")) + float(el.get("y2"))) / 2.0)
        if tag in ("polygon", "polyline"):
            nums = [float(v) for v in
                    re.findall(r"-?\d+(?:\.\d+)?", el.get("points", ""))]
            if len(nums) >= 4 and len(nums) % 2 == 0:
                xs, ys = nums[0::2], nums[1::2]
                return (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
            return None, None
        if tag == "text":
            return float(el.get("x")), float(el.get("y")) - 3.0
    except (TypeError, ValueError):
        return None, None
    return None, None


def _ordered_artic_notes(xml_root):
    """按 SVG 的文档顺序（谱行 → part → 行内小节 → 音）列出非休止音符记号。

    SVG 每行 4 小节，一行内先画完一个 part 再画下一个；不能直接按 XML 全局
    note 顺序配对——多 part 素材的第 1 行会把 Piano 的音插在 Vocal 第 5 小
    节之前（v1.308 首版判据就在 expression.mid 上错位 4 颗，误报旧版丢记号）。
    每项为 (记号名列表, push_up, push_down)：push 取 _art_push_by_note 的
    同小节同音镜像（含 rest 占位对齐），供落位判据按 ART_GAP+push 精确
    预期纵向距离（#158：弧线避让把记号推过 30px 是 artPushFor 的设计回退，
    固定 9..30 带会误报——seed 50635 双 tie 夹缝里的 accent dy=33）。
    """
    # #159：落位预期按绘制侧（最终 gap）外推量，预算侧只服务布局。
    ap_all = _art_push_draw_by_note(xml_root)
    parts = []
    for pi, part in enumerate(xml_root.findall("part")):
        measures = []
        for mi, m in enumerate(part.findall("measure")):
            aps = ap_all.get((mi // BARS_PER_SYSTEM, pi, mi), [])
            items = []
            for ni, note in enumerate(m.findall("note")):
                if note.find("rest") is not None:
                    continue
                ap_up, ap_down = aps[ni] if ni < len(aps) else (0, 0)
                items.append((_xml_articulations(note), ap_up, ap_down))
            measures.append(items)
        if measures:
            parts.append(measures)
    bars = max([len(ms) for ms in parts] or [0])
    systems = (bars + 3) // 4
    out = []
    for sys in range(systems):
        for ms in parts:
            for col in range(4):
                mi = sys * 4 + col
                if mi < len(ms):
                    out.extend(ms[mi])
    return out


def artic_position_errors(xml_root, svg_root):
    """演奏法记号（#120）：配对数、记名/顺序、符号形态与落位。

    A 每个非休止符头的记号数与 XML 相同；
    B 每个记号 data-mark 与 XML 名一致（缺 data-mark 的旧式文本直接点名）；
    C 形态与记号匹配（圆点/楔形/短横/折线/tr 文本），文字冒充符号要报；
    D 落位：记号在符干对侧（无符干才不限侧），距符头中心 9..30px、横向
      <=26px，同头多记号 y 齐平（<=1px）、x 间距 >=10px（不叠在一起）。
    """
    expected = _ordered_artic_notes(xml_root)
    heads = []
    cur = None
    for el in svg_root.iter():
        cls = el.get("class")
        if cls == "notehead":
            try:
                cx = float(el.get("cx"))
                cy = float(el.get("cy"))
            except (TypeError, ValueError):
                cx = cy = None
            cur = {"cx": cx, "cy": cy, "stem": None, "marks": []}
            heads.append(cur)
        elif cls == "stem" and cur is not None and cur["stem"] is None:
            try:
                cur["stem"] = (float(el.get("y1")), float(el.get("y2")))
            except (TypeError, ValueError):
                cur["stem"] = None
        elif cls == "artic" and cur is not None:
            cur["marks"].append(el)
    if not any(w for w, _, _ in expected) and not any(h["marks"] for h in heads):
        return []      # 合成 SVG 无演奏法记号：本判据只管有记号的产物
    if len(expected) != len(heads):
        return [("演奏法符头配对数", len(expected), len(heads))]
    errs = []
    for i, ((want, ap_up, ap_down), h) in enumerate(zip(expected, heads)):
        idx = i + 1
        have = h["marks"]
        if len(want) != len(have):
            errs.append(("第 %d 颗符头记号数" % idx, len(want), len(have)))
            continue
        if not want:
            continue
        geom = []
        for j, (name, el) in enumerate(zip(want, have)):
            tag = el.tag.rsplit("}", 1)[-1]
            got = el.get("data-mark")
            if got is None:
                errs.append(("第 %d 颗第 %d 个记号缺 data-mark" % (idx, j + 1),
                             name, (el.text or "?").strip() or "?"))
                continue
            if got != name:
                errs.append(("第 %d 颗第 %d 个记号名" % (idx, j + 1), name, got))
                continue
            shape = _ARTIC_SHAPE.get(name, "text")
            if tag != shape:
                errs.append(("第 %d 颗 %s 形态" % (idx, name), shape, tag))
                continue
            if name == "trill-mark" and (el.text or "").strip() != "tr":
                errs.append(("第 %d 颗颤音记号文本" % idx, "tr",
                             (el.text or "").strip() or "空"))
                continue
            mx, my = _artic_center(el)
            if mx is None or my is None:
                errs.append(("第 %d 颗 %s 无可读几何" % (idx, name), "坐标", "缺失"))
                continue
            geom.append((name, mx, my))
        if h["cy"] is None or h["cx"] is None:
            errs.append(("第 %d 颗符头坐标" % idx, "可读", "缺失"))
            continue
        cy, hx = h["cy"], h["cx"]
        down = None
        if h["stem"] is not None:
            down = h["stem"][1] > h["stem"][0]      # 符干朝下（向下延伸）
        for name, mx, my in geom:
            dy = my - cy
            # #158：纵向距离按模型精确预期 ART_GAP + push（记号画在哪侧就
            # 用哪侧的外推量）——弧线避让的 artPushFor 无解回退会保留最小
            # 碰撞外推、dy 可以超过 30（seed 50635 双 tie 夹缝 accent
            # dy=33 是设计行为），固定 9..30 带会误报。tol 1px 容纳几何
            # 取整。
            ap = ap_up if dy < 0 else ap_down
            want_dy = _ART_GAP + ap
            if abs(abs(dy) - want_dy) > 1:
                errs.append(("第 %d 颗 %s 纵向距离" % (idx, name),
                             str(want_dy), round(dy, 1)))
                continue
            if down is True and dy > -9:
                errs.append(("第 %d 颗 %s 落位" % (idx, name),
                             "符干朝下应在上方", round(dy, 1)))
            elif down is False and dy < 9:
                errs.append(("第 %d 颗 %s 落位" % (idx, name),
                             "符干朝上应在下方", round(dy, 1)))
            if abs(mx - hx) > 26:
                errs.append(("第 %d 颗 %s 横向距离" % (idx, name),
                             "<=26", round(mx - hx, 1)))
        if len(geom) > 1:
            ys = [g[2] for g in geom]
            xs = sorted(g[1] for g in geom)
            if max(ys) - min(ys) > 1.0:
                errs.append(("第 %d 颗多记号纵齐平" % idx,
                             "<=1", round(max(ys) - min(ys), 1)))
            for a, b in zip(xs, xs[1:]):
                if b - a < 10.0:
                    errs.append(("第 %d 颗多记号横向间距" % idx,
                                 ">=10", round(b - a, 1)))
                    break
    return errs


def _ordered_flag_notes(xml_root):
    """按 SVG 渲染顺序（谱行 → part → 行内小节 → 音）列出非休止音符的 (type, 应画符尾数)。"""
    parts = []
    for part in xml_root.findall("part"):
        measures = []
        for m in part.findall("measure"):
            items = []
            for note in m.findall("note"):
                if note.find("rest") is not None:
                    continue
                typ = note.findtext("type") or ""
                beamed = note.find("beam") is not None
                want = 0 if beamed else _FLAG_COUNT.get(typ, 0)
                items.append((typ, want))
            measures.append(items)
        if measures:
            parts.append(measures)
    bars = max([len(ms) for ms in parts] or [0])
    systems = (bars + 3) // 4
    out = []
    for sys in range(systems):
        for ms in parts:
            for col in range(4):
                mi = sys * 4 + col
                if mi < len(ms):
                    out.extend(ms[mi])
    return out


def _flag_segments(d):
    """把符尾路径解析成 [(起点x, 起点y, 控制x, 控制y, 终点x, 终点y)]，只认 M..q.. 子段。"""
    out = []
    for m in re.finditer(
            r"M\s*(-?\d+)\s+(-?\d+)\s*q\s*(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)",
            d or ""):
        out.append(tuple(int(v) for v in m.groups()))
    return out


def flag_position_errors(xml_root, svg_root):
    """符尾（#121）：条数、挂点、排布方向与右侧朝向。

    A 每颗应挂符尾的音恰有 1 个 flag 元素，带 data-flags == 条数、data-type == 时值名；
      不该挂的（四分、带 <beam>）一个都不许有；
    B 路径子段数 == 条数，第一个起点在符干末端（stem 离符头远的那一端）；
    C 多条符尾沿符干每条朝符头方向挪 8px（不叠在同一点）；
    D 符尾永远在符干右侧（终点比起点靠右 >=5px），且朝符头方向弯（符干朝上朝下弯、
      朝下朝上弯）——不随符干镜像到左侧。
    """
    expected = _ordered_flag_notes(xml_root)
    heads = []
    cur = None
    for el in svg_root.iter():
        cls = el.get("class")
        if cls == "notehead":
            try:
                cx = float(el.get("cx"))
                cy = float(el.get("cy"))
            except (TypeError, ValueError):
                cx = cy = None
            cur = {"cx": cx, "cy": cy, "stem": None, "flags": []}
            heads.append(cur)
        elif cls == "stem" and cur is not None and cur["stem"] is None:
            try:
                cur["stem"] = (float(el.get("x1")), float(el.get("y1")),
                               float(el.get("y2")))
            except (TypeError, ValueError):
                cur["stem"] = None
        elif cls == "flag" and cur is not None:
            cur["flags"].append(el)
    if not any(w for _, w in expected) and not any(h["flags"] for h in heads):
        return []      # 合成 SVG 无符尾：本判据只管有符尾的产物
    if len(expected) != len(heads):
        return [("符尾符头配对数", len(expected), len(heads))]
    errs = []
    for i, ((typ, want), h) in enumerate(zip(expected, heads)):
        idx = i + 1
        have = h["flags"]
        if want == 0:
            if have:
                errs.append(("第 %d 颗（%s）不该有符尾" % (idx, typ or "?"),
                             0, len(have)))
            continue
        if len(have) != 1:
            errs.append(("第 %d 颗（%s）符尾元素数" % (idx, typ), 1, len(have)))
            continue
        el = have[0]
        got_n = el.get("data-flags")
        if got_n != str(want):
            errs.append(("第 %d 颗（%s）data-flags" % (idx, typ), want, got_n))
            continue
        if (el.get("data-type") or "") != typ:
            errs.append(("第 %d 颗符尾 data-type" % idx, typ, el.get("data-type")))
            continue
        segs = _flag_segments(el.get("d", ""))
        if len(segs) != want or (el.get("d", "").count("M") != want):
            errs.append(("第 %d 颗（%s）符尾子段数" % (idx, typ), want, len(segs)))
            continue
        if h["cy"] is None or h["cx"] is None:
            errs.append(("第 %d 颗符头坐标" % idx, "可读", "缺失"))
            continue
        if h["stem"] is None:
            errs.append(("第 %d 颗（%s）符干缺失" % (idx, typ), "有符干", "无"))
            continue
        sx_stem, y1, y2 = h["stem"]
        # 符干末端 = 离符头远的那一端；朝符头方向 = 由末端指向符头。
        tip = y1 if abs(y1 - h["cy"]) >= abs(y2 - h["cy"]) else y2
        to_head = 1 if h["cy"] > tip else -1
        for k, (sx, sy, qx, qy, ex, ey) in enumerate(segs):
            if abs(sx - sx_stem) > 1.0:
                errs.append(("第 %d 颗副符尾 %d 起点横坐标" % (idx, k + 1),
                             round(sx_stem, 1), sx))
                continue
            want_sy = tip + to_head * _FLAG_STEP * k
            if abs(sy - want_sy) > 1.0:
                errs.append(("第 %d 颗符尾 %d 挂点纵坐标" % (idx, k + 1),
                             want_sy, sy))
                continue
            if ex < 5 or qx <= 0:
                errs.append(("第 %d 颗符尾 %d 须在符干右侧" % (idx, k + 1),
                             "终点右移>=5", "qdx=%d ex=%d" % (qx, ex)))
                continue
            if ey * to_head <= 0:
                errs.append(("第 %d 颗符尾 %d 须朝符头方向弯" % (idx, k + 1),
                             "ey 与符头反向", ey))
                continue
            if qy * to_head <= 0:
                errs.append(("第 %d 颗符尾 %d 控制点方向" % (idx, k + 1),
                             "qdy 与符头反向", qy))
                continue
    return errs


def _note_voice(note):
    v = note.findtext("voice")
    try:
        iv = int(v) if v else 1
    except ValueError:
        iv = 1
    return iv if iv > 0 else 1


def _measure_ticks(meas):
    """与 staff_svg.cpp 的 measureTicks 同口径：各声部非和弦音 duration 之和取最大。"""
    by_voice = {}
    for note in meas.findall("note"):
        if note.find("chord") is not None:
            continue
        try:
            dur = int(note.findtext("duration", "0") or 0)
        except ValueError:
            dur = 0
        v = _note_voice(note)
        by_voice[v] = by_voice.get(v, 0) + dur
    best = max(by_voice.values()) if by_voice else 0
    return best if best > 0 else 1


def _slur_events(note):
    """该音符首个 <notations> 下的 slur 事件（文档顺序）：[(type, number, placement)]。"""
    no = note.find("notations")
    if no is None:
        return []
    ev = []
    for sl in no.findall("slur"):
        typ = sl.get("type") or ""
        if not typ:
            continue
        try:
            num = int(sl.get("number") or 1)
        except ValueError:
            num = 1
        ev.append((typ, num, sl.get("placement") or ""))
    return ev


def _slur_side(note, ny, sy, placement):
    """弧线落侧：-1 上方 / +1 下方。placement 显式指定优先；起音带 <lyric>
    （正文或 extend 都在它下面）时下侧被歌词占住、一律上方；否则符干对侧
    （符干朝下即 ny<=sy+20 → 上方；朝上 → 下方）。"""
    if placement == "above":
        return -1
    if placement == "below":
        return 1
    if note.find("lyric") is not None:
        return -1
    return -1 if ny <= sy + 20 else 1


def _slur_geom(x1, y1, x2, y2, side):
    """一段弧的六个输出值 (x1, y1, qx, qy, x2, y2)：两端各离符头 20px，控制点
    按两端外移后更外的一侧再外移 16px，横向取两端中点（起止不等高也居中）。"""
    ay = y1 + side * _SLUR_GAP
    by = y2 + side * _SLUR_GAP
    qx = int((x1 + x2) / 2)
    qy = (min(ay, by) - _SLUR_ARCH) if side < 0 else (max(ay, by) + _SLUR_ARCH)
    return (x1, ay, qx, qy, x2, by)


def _expected_slurs(xml_root):
    """按渲染顺序（谱行 → part → 行内小节 → 音）还原每段弧：
    (kind, x1, y1, x2, y2, side)，kind ∈ pair/out。

    与 staff_svg.cpp 同口径：每行 4 小节；音符 x = 小节原点 x+96 + 声部已走
    时值占 (MEAS_W-110) 的比例（和弦沿用同声部上一颗的 x）；弧线按
    (voice, number) 配对，同一颗音先消费 stop 再登记 start；行末仍未闭合的
    弧线画到本行右边界（离边 12px），下一行从记谱区左端（x+96-12）续上、
    高度按相对本谱表顶线的偏移还原；无起音的孤立 stop 不画幽灵弧。
    """
    parts = xml_root.findall("part")
    if not parts:
        return []
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    max_bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (max_bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    state = _clef_state_by_part(xml_root)
    out = []
    open_sl = [dict() for _ in parts]
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            sl = open_sl[pi]
            for st in sl.values():
                st["lx"] = _LEFT + _LABEL + 96 - _SLUR_EDGE
                st["ly"] = (y_top + (st["staff"] - 1) * gap[sys][pi] + st["rel"])
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                staves, clef1 = state[pi][mi]
                x0 = _LEFT + _LABEL + col * _MEAS_W
                total = _measure_ticks(meas)
                usable = _MEAS_W - 110
                pen, last_x = {}, {}
                for note in meas.findall("note"):
                    voice = _note_voice(note)
                    is_chord = note.find("chord") is not None
                    try:
                        dur = int(note.findtext("duration", "0") or 0)
                    except ValueError:
                        dur = 0
                    if is_chord:
                        nx = last_x.get(voice, x0 + 96)
                    else:
                        nx = x0 + 96 + int(pen.get(voice, 0) * usable / total)
                        pen[voice] = pen.get(voice, 0) + dur
                        last_x[voice] = nx
                    stel = note.find("staff")
                    staff = int(stel.text) if stel is not None and stel.text else 1
                    if staff < 1:
                        staff = 1
                    sy = y_top + (staff - 1) * gap[sys][pi]
                    if note.find("rest") is not None:
                        ty = note.findtext("type", "quarter") or "quarter"
                        ny = sy + {"whole": 18, "half": 16}.get(ty, 20)
                    else:
                        pit = note.find("pitch")
                        step = pit.findtext("step", "C") if pit is not None else "C"
                        try:
                            octv = int(pit.findtext("octave", "4") or 4) if pit is not None else 4
                        except ValueError:
                            octv = 4
                        dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
                        bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                        ny = sy + 40 - (dia - bottom) * (_LINE_STEP // 2)
                    events = _slur_events(note)
                    for typ, num, place in events:
                        if typ != "stop":
                            continue
                        st = sl.pop((voice, num), None)
                        if st is None:
                            continue        # 孤立 stop 不编造幽灵弧
                        out.append(("pair", st["lx"], st["ly"], nx, ny, st["side"]))
                    for typ, num, place in events:
                        if typ != "start":
                            continue
                        sl[(voice, num)] = {
                            "side": _slur_side(note, ny, sy, place),
                            "staff": staff,
                            "lx": nx, "ly": ny, "rel": ny - sy,
                        }
            cols_here = min(BARS_PER_SYSTEM, max(0, len(measures) - sys * BARS_PER_SYSTEM))
            if cols_here > 0:
                edge_x = _LEFT + _LABEL + cols_here * _MEAS_W - _SLUR_EDGE
                for key in sorted(sl):
                    st = sl[key]
                    out.append(("out", st["lx"], st["ly"], edge_x, st["ly"], st["side"]))
                    st["lx"] = edge_x
                    st["rel"] = st["ly"] - (y_top + (st["staff"] - 1) * gap[sys][pi])
    return out


def slur_position_errors(xml_root, svg_root):
    """连音线（#122）：段数、每段端点、控制点弧顶与落侧。

    A 段数与按 XML 语义推出的段数相同（嵌套 number、跨小节、跨谱行续接全算；
      孤立 stop 不画）；
    B 端点恰好是起/止符头坐标各外移 20px（再按落侧翻到上方或下方）；
    C 控制点横向在两端正中、纵向在两端更外一侧再外移 16px（不再只按起音
      高度、也不再固定画在符头上方穿过符干）；
    D 落侧：placement 显式指定优先；起音带歌词一律上方；否则符干对侧。
    """
    expected = _expected_slurs(xml_root)
    actual = []
    bad_paths = []
    for el in svg_root.iter():
        if el.get("class") != "slur":
            continue
        d = (el.get("d") or "").strip()
        m = re.fullmatch(r"M(-?\d+) (-?\d+) Q(-?\d+) (-?\d+) (-?\d+) (-?\d+)", d)
        if m is None:
            bad_paths.append(d)
        else:
            actual.append(tuple(int(v) for v in m.groups()))
    if not expected and not actual and not bad_paths:
        return []       # 合成 SVG 无连音线：本判据只管有连音线的产物
    if len(expected) != len(actual) + len(bad_paths):
        return [("连音线段数", len(expected), len(actual) + len(bad_paths))]
    if bad_paths:
        return [("连音线路径格式 M x y Q qx qy x2 y2", "六整数",
                 bad_paths[0][:40])]
    errs = []
    for i, ((kind, x1, y1, x2, y2, side), got) in enumerate(zip(expected, actual)):
        want = _slur_geom(x1, y1, x2, y2, side)
        if got != want:
            errs.append(("连音线第 %d 段（%s，%s）" % (
                i + 1, kind, "上方" if side < 0 else "下方"), want, got))
    return errs


def _tie_events(note):
    """该音符的延音线事件（文档顺序）：[(type, number, placement)]。

    <notations>/<tied> 是记谱层面的弧线（可带 number/placement），优先取；
    本文产物两者成对写出，没有 <tied> 时才退回音符直属的 <tie>。
    """
    ev = []
    no = note.find("notations")
    if no is not None:
        for td in no.findall("tied"):
            typ = td.get("type") or ""
            if not typ:
                continue
            try:
                num = int(td.get("number") or 1)
            except ValueError:
                num = 1
            ev.append((typ, num, td.get("placement") or ""))
    if ev:
        return ev
    for ti in note.findall("tie"):
        typ = ti.get("type") or ""
        if not typ:
            continue
        try:
            num = int(ti.get("number") or 1)
        except ValueError:
            num = 1
        ev.append((typ, num, ti.get("placement") or ""))
    return ev


def _tie_key(note, voice, num, staff):
    """配对键 (voice, number, staff, step, alter, octave)：和弦同声部多颗音
    共用 voice，只按 voice 配会把前一颗的起音顶掉、张冠李戴；缺 pitch 的
    按空音名（休止符不参与延音线）。"""
    step, alter, octv = "", 0, 4
    pit = note.find("pitch")
    if pit is not None:
        step = pit.findtext("step", "") or ""
        try:
            alter = int(pit.findtext("alter", "0") or 0)
        except ValueError:
            alter = 0
        try:
            octv = int(pit.findtext("octave", "0") or 0)
        except ValueError:
            octv = 0
    return (voice, num, staff, step, alter, octv)


def _tie_geom(x1, y1, x2, y2, side):
    """一段延音线的六个输出值 (x1, y1, qx, qy, x2, y2)：两端各离符头 14px，
    控制点按两端外移后更外的一侧再外移 14px，横向取两端中点。"""
    ay = y1 + side * _TIE_GAP
    by = y2 + side * _TIE_GAP
    qx = int((x1 + x2) / 2)
    qy = (min(ay, by) - _TIE_ARCH) if side < 0 else (max(ay, by) + _TIE_ARCH)
    return (x1, ay, qx, qy, x2, by)


def _expected_ties(xml_root):
    """按渲染顺序（谱行 → part → 行内小节 → 音）还原每段延音线：
    (kind, x1, y1, x2, y2, side)，kind ∈ pair/out。

    布局与 _expected_slurs 同口径：每行 4 小节；音符 x 按声部已走时值占
    (MEAS_W-110) 的比例（和弦沿用同声部上一颗的 x）；按
    (voice, number, staff, 音高) 配对，同一颗音先消费 stop 再登记 start；
    行末未闭合的延音线画到本行右边界（离边 12px），下一行从记谱区左端
    （x+96-12）续上、高度按相对本谱表顶线的偏移还原；落侧与 slur 同规则
    （placement 显式指定优先、起音带歌词一律上方、否则符干对侧）；无起音
    的孤立 stop 不画幽灵弧。
    """
    parts = xml_root.findall("part")
    if not parts:
        return []
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    max_bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (max_bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    state = _clef_state_by_part(xml_root)
    out = []
    open_t = [dict() for _ in parts]
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            tt = open_t[pi]
            for st in tt.values():
                st["lx"] = _LEFT + _LABEL + 96 - _TIE_EDGE
                st["ly"] = (y_top + (st["staff"] - 1) * gap[sys][pi] + st["rel"])
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                staves, clef1 = state[pi][mi]
                x0 = _LEFT + _LABEL + col * _MEAS_W
                total = _measure_ticks(meas)
                usable = _MEAS_W - 110
                pen, last_x = {}, {}
                for note in meas.findall("note"):
                    voice = _note_voice(note)
                    is_chord = note.find("chord") is not None
                    try:
                        dur = int(note.findtext("duration", "0") or 0)
                    except ValueError:
                        dur = 0
                    if is_chord:
                        nx = last_x.get(voice, x0 + 96)
                    else:
                        nx = x0 + 96 + int(pen.get(voice, 0) * usable / total)
                        pen[voice] = pen.get(voice, 0) + dur
                        last_x[voice] = nx
                    stel = note.find("staff")
                    staff = int(stel.text) if stel is not None and stel.text else 1
                    if staff < 1:
                        staff = 1
                    sy = y_top + (staff - 1) * gap[sys][pi]
                    if note.find("rest") is not None:
                        ty = note.findtext("type", "quarter") or "quarter"
                        ny = sy + {"whole": 18, "half": 16}.get(ty, 20)
                    else:
                        pit = note.find("pitch")
                        step = pit.findtext("step", "C") if pit is not None else "C"
                        try:
                            octv = int(pit.findtext("octave", "4") or 4) if pit is not None else 4
                        except ValueError:
                            octv = 4
                        dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
                        bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                        ny = sy + 40 - (dia - bottom) * (_LINE_STEP // 2)
                    events = _tie_events(note)
                    for typ, num, place in events:
                        if typ != "stop":
                            continue
                        st = tt.pop(_tie_key(note, voice, num, staff), None)
                        if st is None:
                            continue        # 孤立 stop 不画幽灵弧
                        out.append(("pair", st["lx"], st["ly"], nx, ny, st["side"]))
                    for typ, num, place in events:
                        if typ != "start":
                            continue
                        tt[_tie_key(note, voice, num, staff)] = {
                            "side": _slur_side(note, ny, sy, place),
                            "staff": staff,
                            "lx": nx, "ly": ny, "rel": ny - sy,
                        }
            cols_here = min(BARS_PER_SYSTEM, max(0, len(measures) - sys * BARS_PER_SYSTEM))
            if cols_here > 0:
                edge_x = _LEFT + _LABEL + cols_here * _MEAS_W - _TIE_EDGE
                for key in sorted(tt):
                    st = tt[key]
                    out.append(("out", st["lx"], st["ly"], edge_x, st["ly"], st["side"]))
                    st["lx"] = edge_x
                    st["rel"] = st["ly"] - (y_top + (st["staff"] - 1) * gap[sys][pi])
    return out


def tie_position_errors(xml_root, svg_root):
    """延音线（#123）：段数、每段端点、控制点弧顶与落侧。

    A 段数与按 XML 语义推出的段数相同（按音高配对、跨小节、跨谱行续接全算；
      孤立 stop 不画）；
    B 端点恰好是起/止符头坐标各外移 14px（按落侧翻到上方或下方）；
    C 控制点横向在两端正中、纵向在两端更外一侧再外移 14px（起止不等高时
      弧顶仍按更高/更低那头，不只看起音）；
    D 落侧：与 slur 同规则——placement 显式优先、起音带歌词一律上方、否则
      符干对侧（符干朝下→上方）。旧版一律画上方，符干朝上的音弧线压符干。
    """
    expected = _expected_ties(xml_root)
    actual = []
    bad_paths = []
    for el in svg_root.iter():
        if el.get("class") != "tie":
            continue
        d = (el.get("d") or "").strip()
        m = re.fullmatch(r"M(-?\d+) (-?\d+) Q(-?\d+) (-?\d+) (-?\d+) (-?\d+)", d)
        if m is None:
            bad_paths.append(d)
        else:
            actual.append(tuple(int(v) for v in m.groups()))
    if not expected and not actual and not bad_paths:
        return []       # 合成 SVG 无延音线：本判据只管有延音线的产物
    if len(expected) != len(actual) + len(bad_paths):
        return [("延音线段数", len(expected), len(actual) + len(bad_paths))]
    if bad_paths:
        return [("延音线路径格式 M x y Q qx qy x2 y2", "六整数",
                 bad_paths[0][:40])]
    errs = []
    for i, ((kind, x1, y1, x2, y2, side), got) in enumerate(zip(expected, actual)):
        want = _tie_geom(x1, y1, x2, y2, side)
        if got != want:
            errs.append(("延音线第 %d 段（%s，%s）" % (
                i + 1, kind, "上方" if side < 0 else "下方"), want, got))
    return errs


def _tdiv(a, b):
    """向零截断整数除法（与 C++ 的 int 除法一致）。"""
    if b == 0:
        return 0
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q


def _beam_state(rec, level):
    for num, st in rec["beams"]:
        if num == level:
            return st
    return ""


def _beam_analysis(xml_root):
    """按布局口径还原连梁（#124）：返回 (segments, dirs)。

    segments 每项 (level, role, x1, y1, x2, y2)：
      同一 (staff, voice) 内 level-1 的 begin..end 连成一组；组内符干统一朝
      离中线最远的那颗音（平手取先出现者）；符干在 nb.x±6，长度至少 34px，
      梁线取组首尾符干末端连线，组内更远音让整条梁外移；第 L 级梁朝符头方向
      偏 (L-1)*8px；forward/backward hook 从该音符干向组内邻音伸出
      min(12, 邻距/2)（下限 4）。和弦成员重复写的 <beam> 合并进主音事件。
    dirs: {id(note): +1 朝下 / -1 朝上}，供符干方向判据覆盖连梁组。
    """
    parts = xml_root.findall("part")
    if not parts:
        return [], {}
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    max_bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (max_bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    state = _clef_state_by_part(xml_root)
    segs, dirs = [], {}
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                staves, clef1 = state[pi][mi]
                x0 = _LEFT + _LABEL + col * _MEAS_W
                total = _measure_ticks(meas)
                usable = _MEAS_W - 110
                pen, last_x = {}, {}
                notes = []
                for note in meas.findall("note"):
                    voice = _note_voice(note)
                    is_chord = note.find("chord") is not None
                    try:
                        dur = int(note.findtext("duration", "0") or 0)
                    except ValueError:
                        dur = 0
                    if is_chord:
                        nx = last_x.get(voice, x0 + 96)
                    else:
                        nx = x0 + 96 + int(pen.get(voice, 0) * usable / total)
                        pen[voice] = pen.get(voice, 0) + dur
                        last_x[voice] = nx
                    stel = note.find("staff")
                    try:
                        staff = int(stel.text) if stel is not None and stel.text else 1
                    except ValueError:
                        staff = 1
                    if staff < 1:
                        staff = 1
                    sy = y_top + (staff - 1) * gap[sys][pi]
                    rest = note.find("rest") is not None
                    if rest:
                        ty = note.findtext("type", "quarter") or "quarter"
                        ny = sy + {"whole": 18, "half": 16}.get(ty, 20)
                    else:
                        pit = note.find("pitch")
                        step = pit.findtext("step", "C") if pit is not None else "C"
                        try:
                            octv = int(pit.findtext("octave", "4") or 4) if pit is not None else 4
                        except ValueError:
                            octv = 4
                        dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
                        bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                        ny = sy + 40 - (dia - bottom) * (_LINE_STEP // 2)
                    beams = []
                    for b in note.findall("beam"):
                        try:
                            num = int(b.get("number") or 1)
                        except ValueError:
                            num = 1
                        st = (b.text or "").strip()
                        if st:
                            beams.append((num, st))
                    notes.append({"note": note, "voice": voice, "chord": is_chord,
                                  "staff": staff, "rest": rest, "x": nx, "y": ny,
                                  "sy": sy, "beams": beams})
                ev = [i for i, r in enumerate(notes)
                      if not r["chord"] and r["beams"]]
                e = 0
                while e < len(ev):
                    a = ev[e]
                    if _beam_state(notes[a], 1) != "begin":
                        e += 1
                        continue
                    grp = [a]
                    j = e + 1
                    gv, gst = notes[a]["voice"], notes[a]["staff"]
                    while j < len(ev):
                        k = ev[j]
                        if notes[k]["voice"] != gv or notes[k]["staff"] != gst:
                            break
                        grp.append(k)
                        if _beam_state(notes[k], 1) == "end":
                            j += 1
                            break
                        j += 1
                    e = j
                    sy = notes[grp[0]]["sy"]
                    mid = sy + 20
                    best, bestd = 0, abs(notes[grp[0]]["y"] - mid)
                    for t in range(1, len(grp)):
                        d = abs(notes[grp[t]]["y"] - mid)
                        if d > bestd:
                            bestd, best = d, t
                    down = notes[grp[best]]["y"] <= mid

                    def stem_x(t):
                        return notes[grp[t]]["x"] + (6 if down else -6)

                    tips = [notes[k]["y"] + (_BEAM_STEM if down else -_BEAM_STEM)
                            for k in grp]
                    x_first, x_last = stem_x(0), stem_x(len(grp) - 1)
                    span = x_last - x_first

                    def raw(x):
                        if span <= 0:
                            return tips[0]
                        return tips[0] + _tdiv((tips[-1] - tips[0]) * (x - x_first), span)

                    beam_shift = 0
                    for t in range(len(grp)):
                        x = stem_x(t)
                        if down:
                            need = (notes[grp[t]]["y"] + _BEAM_STEM) - raw(x)
                        else:
                            need = raw(x) - (notes[grp[t]]["y"] - _BEAM_STEM)
                        if need > beam_shift:
                            beam_shift = need

                    def base(x):
                        return raw(x) + (beam_shift if down else -beam_shift)

                    def y_level(L, x):
                        return base(x) + (-(L - 1) * _BEAM_STEP if down
                                          else (L - 1) * _BEAM_STEP)

                    max_l = 0
                    for k in grp:
                        dirs[id(notes[k]["note"])] = 1 if down else -1
                        for num, _ in notes[k]["beams"]:
                            if num > max_l:
                                max_l = num
                    for L in range(1, max_l + 1):
                        t = 0
                        while t < len(grp):
                            st = _beam_state(notes[grp[t]], L)
                            if st == "begin":
                                u = t
                                while (u < len(grp) and
                                       _beam_state(notes[grp[u]], L) != "end"):
                                    u += 1
                                if u >= len(grp):
                                    u = len(grp) - 1
                                xa, xb = stem_x(t), stem_x(u)
                                x1, x2 = (xa, xb) if xa <= xb else (xb, xa)
                                segs.append((L, "run", x1, y_level(L, x1),
                                             x2, y_level(L, x2)))
                                t = u + 1
                            elif st in ("forward hook", "backward hook"):
                                fwd = st == "forward hook"
                                hook_gap = _BEAM_HOOK
                                if fwd and t + 1 < len(grp):
                                    hook_gap = abs(stem_x(t + 1) - stem_x(t))
                                elif (not fwd) and t > 0:
                                    hook_gap = abs(stem_x(t) - stem_x(t - 1))
                                ln = hook_gap // 2
                                if ln < _BEAM_HOOK_MIN:
                                    ln = _BEAM_HOOK_MIN
                                if ln > _BEAM_HOOK:
                                    ln = _BEAM_HOOK
                                xa = stem_x(t)
                                xb = xa + (ln if fwd else -ln)
                                x1, x2 = (xa, xb) if xa <= xb else (xb, xa)
                                segs.append((L, st, x1, y_level(L, x1),
                                             x2, y_level(L, x2)))
                                t += 1
                            else:
                                t += 1
    return segs, dirs


def beam_position_errors(xml_root, svg_root):
    """连梁（#124）：段数、层级、钩形角色与每条梁线两端坐标。

    A 每个 <beam> 的 begin..end 只画一条横跨全组的梁线（和弦重复 beam 合并），
      级数 L 从 1 到组内最大层；每段带 data-level / data-role；
    B 梁线两端是组首尾符干末端（nb.x±6）；纵向按统一符干方向（离中线最远
      音决定、平手取先出现者）、首尾连线倾斜，组内更远音把整条梁整体外移；
    C 第 L 级梁朝符头方向偏 (L-1)*8px；
    D 钩形梁：forward 朝后一个音、backward 朝前一个音，长度 min(12, 邻距/2)
      且 >=4px；孤立 begin 不编造不存在的结束音（画到组末）。
    """
    expected, _ = _beam_analysis(xml_root)
    actual, bad = [], []
    for el in svg_root.iter():
        if el.get("class") != "beam":
            continue
        try:
            lvl = int(el.get("data-level"))
            role = el.get("data-role") or ""
            x1 = int(el.get("x1"))
            y1 = int(el.get("y1"))
            x2 = int(el.get("x2"))
            y2 = int(el.get("y2"))
        except (TypeError, ValueError):
            bad.append((el.get("x1"), el.get("y1"), el.get("x2"), el.get("y2")))
            continue
        actual.append((lvl, role, x1, y1, x2, y2))
    if not expected and not actual and not bad:
        return []       # 合成 SVG 无连梁：本判据只管有梁的产物
    if bad:
        return [("连梁几何属性", "data-level/data-role/x1..y2 四整数",
                 str(bad[0])[:40])]
    if len(expected) != len(actual):
        return [("连梁段数", len(expected), len(actual))]
    errs = []
    for i, (want, got) in enumerate(zip(expected, actual)):
        if want != got:
            errs.append(("连梁第 %d 段（L%d %s）" % (i + 1, want[0], want[1]),
                         want, got))
    return errs


def stem_direction_errors(xml_root, svg_root):
    """返回 [(说明, 期望, 实际)]：单谱表素材里符干方向与音高位置是否矛盾。

    stem 与紧邻其前的 notehead 配对（whole 音符只有符头没有符干）。
    每颗符头的 sy 由它在 XML 的 (part, measure, sys) 位置精确还原，
    而不是拿 cy 去猜最近谱线——后者会把极低音错判成下一系统的音。
    """
    parts = xml_root.findall("part")
    # 大谱表（staves>1）的 staff 归属另案处理，跳过
    for part in parts:
        for meas in part.findall("measure"):
            for at in meas.findall("attributes"):
                sv = at.find("staves")
                if sv is not None and sv.text and int(sv.text) > 1:
                    return []
    pairs = []
    pending = None
    for el in svg_root.iter():
        cls = el.get("class")
        if cls == "notehead":
            cy = el.get("cy")
            pending = float(cy) if cy is not None else None
        elif cls == "stem" and pending is not None:
            pairs.append((pending, float(el.get("y1")), float(el.get("y2"))))
            pending = None
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    max_bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (max_bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    sy_list, note_list = [], []
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            for mi in range(sys * BARS_PER_SYSTEM,
                            min((sys + 1) * BARS_PER_SYSTEM, len(measures))):
                y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
                for note in measures[mi].findall("note"):
                    if note.find("rest") is not None:
                        continue
                    ty = note.find("type")
                    if ty is not None and ty.text == "whole":
                        continue
                    sy_list.append(y_top)
                    note_list.append(note)
    if not pairs:
        return []       # 合成 SVG 无符头：本判据只管真实产物的符干
    if len(sy_list) != len(pairs):
        return [("符干/符头配对数", len(sy_list), len(pairs))]
    errs = []
    _, beam_dirs = _beam_analysis(xml_root)
    for (cy, y1, y2), sy, note in zip(pairs, sy_list, note_list):
        mid = sy + 20
        forced = beam_dirs.get(id(note))
        if forced is not None:
            want_down = forced > 0      # 连梁组统一方向（#124）
        else:
            if abs(cy - mid) <= 5:  # 中线音，方向由惯例决定，不强制
                continue
            want_down = cy < mid
        actual_down = y2 > y1
        if want_down != actual_down:
            errs.append(("符干方向 cy=%d sy=%d" % (round(cy), sy),
                         "down" if want_down else "up",
                         "down" if actual_down else "up"))
    return errs


def expected_staff_lines(xml_root):
    """(谱线数, 谱号数, 拍号数字数)。

    谱线按每小节有效 staves（缺省 1）× 5 算；谱号 / 调号 / 拍号按乐谱
    惯例只在「本行首小节」与「记号变化的小节」画，不能按小节数一刀切。
    XML 的 attributes 只在变化时写，这里先累积出每小节的实际签名再数。
    """
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    lines = 0
    clefs = 0
    timesigs = 0
    for part in parts:
        measures = part.findall("measure")
        staves = 1
        fifths = 0
        beats = 0
        beat_type = 0
        clef1 = "G"
        clef2 = "G"
        eff = []
        for measure in measures:
            attrs = measure.find("attributes")
            if attrs is not None:
                node = attrs.find("staves")
                if node is not None and node.text and int(node.text) > 0:
                    staves = int(node.text)
                key = attrs.find("key")
                if key is not None and key.find("fifths") is not None:
                    fifths = int(key.find("fifths").text)
                tm = attrs.find("time")
                if tm is not None:
                    if tm.find("beats") is not None:
                        beats = int(tm.find("beats").text)
                    if tm.find("beat-type") is not None:
                        beat_type = int(tm.find("beat-type").text)
                for cf in attrs.findall("clef"):
                    sg = cf.find("sign")
                    if sg is None:
                        continue
                    if cf.get("number") == "2":
                        clef2 = sg.text
                    else:
                        clef1 = sg.text
            eff.append((staves, fifths, beats, beat_type, clef1, clef2))
            lines += 5 * staves
        for sys in range(systems):
            at_line_start = True
            last = None
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(eff):
                    continue
                st, fi, be, bt, c1, c2 = eff[mi]
                changed = last is None or fi != last[0] or be != last[1] or \
                    bt != last[2] or c1 != last[3] or (st > 1 and c2 != last[4])
                if at_line_start or changed:
                    clefs += st
                    timesigs += 2 * st  # 分子 / 分母各一条 <text>
                at_line_start = False
                last = (fi, be, bt, c1, c2)
    return lines, clefs, timesigs


def _effective_measure_state(part):
    """逐小节累积出 (staves, fifths, beats, beat_type, clef1, clef2)。"""
    staves, fifths, beats, beat_type, clef1, clef2 = 1, 0, 4, 4, "G", "F"
    eff = []
    for measure in part.findall("measure"):
        attrs = measure.find("attributes")
        if attrs is not None:
            node = attrs.find("staves")
            if node is not None and node.text and int(node.text) > 0:
                staves = int(node.text)
            key = attrs.find("key")
            if key is not None and key.find("fifths") is not None:
                fifths = int(key.find("fifths").text)
            tm = attrs.find("time")
            if tm is not None:
                if tm.find("beats") is not None:
                    beats = int(tm.find("beats").text)
                if tm.find("beat-type") is not None:
                    beat_type = int(tm.find("beat-type").text)
            for cf in attrs.findall("clef"):
                sg = cf.find("sign")
                if sg is None:
                    continue
                if cf.get("number") == "2":
                    clef2 = sg.text
                else:
                    clef1 = sg.text
        eff.append((staves, fifths, beats, beat_type, clef1, clef2))
    return eff


def expected_key_sigs(xml_root):
    """返回 [(符号, x, 基线 y)]：按渲染顺序列出每个调号升降号应画的位置。

    行首与记号变化处（调号 / 拍号 / 谱号 / 谱表数）会重画调号，与
    staff_svg.cpp 的 header 口径一致；大谱表两行各按自己的谱号落位。
    v1.314.0：第 i 枚从 x0+44 起逐枚右移 9px 横排（旧版 x 不前进全叠一列）。
    """
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    effs = [_effective_measure_state(p) for p in parts]
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    out = []
    for sys in range(systems):
        for pi, eff in enumerate(effs):
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            at_line_start = True
            last = None
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(eff):
                    continue
                st, fi, be, bt, c1, c2 = eff[mi]
                header = (at_line_start or last is None or fi != last[0]
                          or be != last[1] or bt != last[2]
                          or c1 != last[3] or (st > 1 and c2 != last[4]))
                if header and fi != 0:
                    x0 = _LEFT + _LABEL + col * _MEAS_W
                    for staff in range(1, st + 1):
                        clef = c1 if staff == 1 else c2
                        sy = y_top + (staff - 1) * gap[sys][pi]
                        offs = _KEY_OFFSETS[(clef if clef in ("G", "F") else "G",
                                             1 if fi > 0 else -1)]
                        for i in range(min(abs(fi), 7)):
                            out.append(("#" if fi > 0 else "b",
                                        x0 + _KEY_X + i * _KEY_STEP,
                                        sy + offs[i] + _KEY_BASELINE))
                at_line_start = False
                last = (fi, be, bt, c1, c2)
    return out


def keysig_position_errors(xml_root, svg_root):
    """调号数量、横向排开与线间落位（#117 / #126）。

    v1.314.0 补 x：旧版多枚符号全叠在同一列（x 不前进），线间 5px 间距
    互相压字；现在从 x0+44 起逐枚右移 9px，按渲染顺序核对符号、x、y。
    """
    exp = expected_key_sigs(xml_root)
    got = []
    for e in svg_root.iter():
        if e.get("class") == "keysig":
            got.append(((e.text or "").strip(),
                        int(round(float(e.get("x", "0")))),
                        int(round(float(e.get("y", "0"))))))
    if not exp and not got:
        return []
    if len(exp) != len(got):
        return [("调号符号数", len(exp), len(got))]
    errs = []
    for (wsign, wx, wy), (gsign, gx, gy) in zip(exp, got):
        if wsign != gsign or wx != gx or wy != gy:
            errs.append(("调号落位 x=%d y=%d %s" % (gx, gy, gsign),
                         (wx, wy), (gx, gy)))
    return errs


def expected_timesigs(xml_root):
    """按渲染顺序列出拍号数字 (x, y, text)。

    x = x0 + 44 + 9*|fifths| + 12（接在调号实际宽度之后）；
    y = sy+20（分子）/ sy+38（分母）。
    """
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    effs = [_effective_measure_state(p) for p in parts]
    shift = _sys_extra(xml_root)
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    out = []
    for sys in range(systems):
        for pi, eff in enumerate(effs):
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            at_line_start = True
            last = None
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(eff):
                    continue
                x0 = _LEFT + _LABEL + col * _MEAS_W
                st, fi, be, bt, c1, c2 = eff[mi]
                header = (at_line_start or last is None or fi != last[0]
                          or be != last[1] or bt != last[2]
                          or c1 != last[3] or (st > 1 and c2 != last[4]))
                if header:
                    tsx = x0 + _KEY_X + abs(fi) * _KEY_STEP + _TS_GAP
                    for staff in range(1, st + 1):
                        sy = y_top + (staff - 1) * gap[sys][pi]
                        out.append((tsx, sy + 20, str(be)))
                        out.append((tsx, sy + 38, str(bt)))
                at_line_start = False
                last = (fi, be, bt, c1, c2)
    return out


def timesig_position_errors(xml_root, svg_root):
    """拍号数字的坐标、数字与文档顺序（#126）。"""
    exp = expected_timesigs(xml_root)
    got = [el for el in svg_root.iter()
           if (el.get("class") or "") == "timesig"]
    errs = []
    for i in range(max(len(exp), len(got))):
        if i >= len(exp):
            errs.append(("多出的拍号数字",
                         (got[i].get("x"), got[i].get("y")),
                         (got[i].text or "").strip()))
            continue
        if i >= len(got):
            errs.append(("第 %d 个拍号数字漏画" % (i + 1),
                         (exp[i][0], exp[i][1]), exp[i][2]))
            continue
        ex, ey, et = exp[i]
        el = got[i]
        if el.get("x") != str(ex) or el.get("y") != str(ey):
            errs.append(("第 %d 个拍号坐标" % (i + 1), (ex, ey),
                         (el.get("x"), el.get("y"))))
        if (el.text or "").strip() != et:
            errs.append(("第 %d 个拍号数字" % (i + 1), et,
                         (el.text or "").strip()))
    return errs


def ledger_position_errors(xml_root, svg_root):
    """返回 [(说明, 期望加线 ys, 实际加线 ys)]：加线是否只画到符头压住为止。

    音符悬在谱表外第一间（高音谱表 G5=sy-5、D4=sy+45）不压任何加线，不需要
    补线；只有符头压到加线或更远，才把范围内每条加线都画出来。v1.305 的
    循环用 y-5 / y+5 的余量当「盖住符头」，118 份素材共多画 374 条假加线
    （#118）。期望值从 XML 的 (part, measure, sys, staff, clef, pitch) 还原
    sy 与 cy 后逐条推导；SVG 侧按 notehead 文档顺序归属 ledger，逐颗对账。
    """
    parts = xml_root.findall("part")
    if not parts:
        return []
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    max_bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (max_bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    state = _clef_state_by_part(xml_root)

    expected = []
    for sys in range(systems):
        for pi, part in enumerate(parts):
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            measures = part.findall("measure")
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                staves, clef1 = state[pi][mi]
                for note in measures[mi].findall("note"):
                    if note.find("rest") is not None:
                        continue
                    pit = note.find("pitch")
                    if pit is None:
                        continue
                    step = pit.findtext("step", "C")
                    octave = int(pit.findtext("octave", "4"))
                    stel = note.find("staff")
                    staff = int(stel.text) if stel is not None and stel.text else 1
                    dia = octave * 7 + _STEP_INDEX.get(step, 0)
                    bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                    sy = y_top + (staff - 1) * gap[sys][pi]
                    cy = sy + 40 - (dia - bottom) * (_LINE_STEP // 2)
                    ys = []
                    ly = sy - _LINE_STEP
                    while ly >= cy:
                        ys.append(ly)
                        ly -= _LINE_STEP
                    ly = sy + 50
                    while ly <= cy:
                        ys.append(ly)
                        ly += _LINE_STEP
                    expected.append(ys)

    got = []
    for el in svg_root.iter():
        cls = el.get("class")
        if cls == "notehead" and el.get("cy") is not None:
            got.append([])
        elif cls == "ledger" and got:
            got[-1].append(int(float(el.get("y1"))))
    if not got:
        return []       # 合成 SVG 无带 cy 的符头：本判据只管真实产物的加线
    if len(expected) != len(got):
        return [("加线/符头配对数", len(expected), len(got))]
    errs = []
    for i, (want, have) in enumerate(zip(expected, got)):
        if sorted(want) != sorted(have):
            errs.append(("第 %d 颗符头加线" % (i + 1), want, have))
    return errs


def _int_child(node, tag, fallback=0):
    v = node.findtext(tag)
    if v is None or v == "":
        return fallback
    try:
        return int(v)
    except ValueError:
        return fallback


def _attr_int(node, key, fallback=0):
    v = node.get(key)
    if v is None or v == "":
        return fallback
    try:
        return int(v)
    except ValueError:
        return fallback


def _staff_of(node):
    """<staff> 子元素：缺省 1，非数字 / <=0 也退回 1（与 staff_svg.cpp 同口径）。"""
    v = _int_child(node, "staff", 1)
    return v if v > 0 else 1


def _dur_text(node, tag="duration"):
    v = node.findtext(tag)
    if v is None or v == "":
        return 0
    try:
        return int(v)
    except ValueError:
        return 0


def _utf8_width(s):
    """与 staff_svg.cpp 的 utf8Width 同口径：码点 >= U+2E80 每字 11px，其余 7px。"""
    w = 0
    for ch in s:
        w += 11 if ord(ch) >= 0x2E80 else 7
    return w


def _fold_svg_text(s):
    """SVG <text> 的显示口径（v1.316.0）：控制字符折成空格，与 staff_svg.cpp
    的 foldControlChars() 同口径；XML 原文仍是原样，判据只核画出来的文本。"""
    return ''.join(' ' if ord(ch) < 0x20 or ord(ch) == 0x7F else ch for ch in s)


def _harmony_text(h):
    """与 staff_svg.cpp 的 harmonyText 同口径：根音 + 升降号 + kind（有
    text 属性优先，否则「 空格 + kind 元素文本」）+ /低音（含低音升降号）。"""
    out = ""
    root = h.find("root")
    if root is not None:
        st = root.find("root-step")
        if st is not None:
            out += st.text or ""
        al = root.find("root-alter")
        if al is not None and al.text == "1":
            out += "#"
        elif al is not None and al.text == "-1":
            out += "b"
    kind = h.find("kind")
    if kind is not None:
        t = kind.get("text")
        if t:
            out += t
        else:
            out += " " + (kind.text or "")
    bass = h.find("bass")
    if bass is not None:
        bs = bass.find("bass-step")
        if bs is not None:
            out += "/" + (bs.text or "")
        ba = bass.find("bass-alter")
        if ba is not None and ba.text == "1":
            out += "#"
        elif ba is not None and ba.text == "-1":
            out += "b"
    return out


def _measure_anns(meas):
    """按 XML 文档顺序还原小节注记（与 staff_svg.cpp 的解析同口径）。
    tick = 小节游标 + <offset>：游标随非和弦非倚音 <note> 走过 duration，
    <backup> 倒退（不低于 0）、<forward> 前进；<direction> 的每个
    <direction-type> 子元素各出一条（words / metronome / dynamics / wedge，
    楔形带 type 与 number），<harmony> 取 harmonyText。"""
    cur = 0
    anns = []

    def push(d):
        d["tick"] = max(0, d["tick"])
        d["order"] = len(anns)
        anns.append(d)

    for el in list(meas):
        tag = el.tag
        if tag == "note":
            if el.find("chord") is None and el.find("grace") is None:
                cur += _dur_text(el)
        elif tag == "backup":
            cur = max(0, cur - max(0, _dur_text(el)))
        elif tag == "forward":
            cur += max(0, _dur_text(el))
        elif tag == "harmony":
            off = _dur_text(el, "offset")
            push(dict(kind="harmony", tick=cur + off, offset=off,
                      staff=_staff_of(el), text=_harmony_text(el)))
        elif tag == "direction":
            off = _dur_text(el, "offset")
            staff = _staff_of(el)
            for dt in el.findall("direction-type"):
                for c in list(dt):
                    d = None
                    if c.tag == "words":
                        d = dict(kind="words", text=c.text or "")
                    elif c.tag == "metronome":
                        pm = c.findtext("per-minute")
                        d = dict(kind="tempo", text="♩=" + (pm or ""))
                    elif c.tag == "dynamics":
                        for k in list(c):
                            d = dict(kind="dynamics", text=k.tag)
                            break
                    elif c.tag == "wedge":
                        typ = c.get("type") or ""
                        if typ:
                            d = dict(kind="wedge", text="", wedge_type=typ,
                                     number=_attr_int(c, "number", 1))
                    if d is None:
                        continue
                    d.update(tick=cur + off, offset=off, staff=staff)
                    push(d)
    return anns


def _ann_width(a):
    if a["kind"] == "wedge":
        return _WEDGE_W
    return _utf8_width(a["text"])


def _layout_measure(meas):
    """镜像 staff_svg.cpp 的 layoutMeasure：返回 (places, rows)。
    places 与 _measure_anns 同序（dict(row, xrel, width)，row=-1 是不画的
    楔形 stop）。两套独立行带：和弦名占贴近谱表的下方行带，方向记号在其上；
    行内从左到右摆：锚点 = 96 + min(tick, total)*100//total，与同行已占右
    边界冲突时右移到 right + 3，超过行右边界（_ANN_RIGHT）换下一行；新行
    首个注记从自己的锚点起排（锚点贴右缘、注定放不下也留在本行）。"""
    anns = _measure_anns(meas)
    total = _measure_ticks(meas)
    places = [dict(row=-1, xrel=0, width=_ann_width(a),
                   text=_fold_svg_text(a["text"])) for a in anns]

    def run_lane(harmony, base):
        right = {}
        top = base
        for i, a in enumerate(anns):
            if (a["kind"] == "harmony") != harmony:
                continue
            if a["kind"] == "wedge" and a.get("wedge_type") == "stop":
                continue
            tk = min(a["tick"], total)
            anchor = 96 + (tk * (_MEAS_W - 110)) // total
            w = places[i]["width"]
            r = base
            while True:
                if r not in right:
                    x = anchor
                    break
                x = max(anchor, right[r] + _ANN_GAP)
                if x + w <= _ANN_RIGHT:
                    break
                r += 1
            if a["kind"] != "wedge" and x + w > _ANN_RIGHT:
                if w <= _ANN_RIGHT - 96:
                    x = _ANN_RIGHT - w
                else:
                    places[i]["text"] = _fit_text_to_width(
                        places[i]["text"], _ANN_RIGHT - x)
                    w = _display_width(places[i]["text"])
            right[r] = x + w
            if r + 1 > top:
                top = r + 1
            places[i]["row"] = r
            places[i]["xrel"] = x
            places[i]["width"] = w
        return top

    h_rows = run_lane(True, 0)
    d_rows = run_lane(False, h_rows)
    return places, max(h_rows, d_rows)


_SYS_EXTRA_CACHE = {}
_TOP_INK_CACHE = {}
_LIFT_BY_PART_CACHE = {}
_ART_PUSH_CACHE = {}
_ART_PUSH_DRAW_CACHE = {}
_ART_DX_CACHE = {}


def _arc_up_by_part(xml_root, gap, downward=False, with_staff=False,
                    own_staff=False):
    """系统上方（或 downward=True 时下方）连音线 / 延音线弧顶切片（按 part
    拆分，#151；#154 加 downward）：staff_svg.cpp 的 planArcs + arcUpInk /
    arcDownInk 镜像。只依赖传入的 gap，不碰 _lyric_layout / _sys_extra，
    避免与 _lyric_layout 的跨声部避让互相递归。返回 dict (sys, pi) ->
    [(x1, x2, top或bot)]，x 为绝对坐标、y 相对本 part 的 yTop；只留越出
    顶线（top<0）或底线（bot>0）的 8 段切片。"""
    parts = xml_root.findall("part")
    systems = len(gap)
    state = _clef_state_by_part(xml_root)
    out = {}

    def sample_arc(tie, x1, y1, x2, y2, side):
        if downward and side <= 0:
            return []
        if not downward and side >= 0:
            return []
        g = (_tie_geom if tie else _slur_geom)(x1, y1, x2, y2, side)
        slices = []
        for i in range(8):
            t0, t1 = i / 8, (i + 1) / 8
            xs, ys = [], []
            for k in range(5):
                t = t0 + (t1 - t0) * k / 4
                u = 1 - t
                xx = u * u * g[0] + 2 * u * t * g[2] + t * t * g[4]
                yy = u * u * g[1] + 2 * u * t * g[3] + t * t * g[5]
                xs.append(int(xx + 0.5) if xx >= 0 else int(xx - 0.5))
                ys.append(int(yy + 0.5) if yy >= 0 else int(yy - 0.5))
            val = max(ys) if downward else min(ys)
            slices.append((min(xs), max(xs), val))
        return slices

    def emit(key, tie, lx, ly, rx, ry, side, staff):
        for x1, x2, val in sample_arc(tie, lx, ly, rx, ry, side):
            # #155：own_staff=True 时换算到弧所属谱表顶线（相对 yTop 的
            # 切片可能被滤掉，而相对本谱表顶线却越出顶线）。
            if own_staff:
                val -= (staff - 1) * gap[key[0]][key[1]]
            if (downward and val <= 0) or (not downward and val >= 0):
                continue
            out.setdefault(key, []).append((x1, x2, val, staff) if with_staff
                                           else (x1, x2, val))

    sl_by_part = [{} for _ in parts]
    tt_by_part = [{} for _ in parts]
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            g = gap[sys][pi]
            sl, tt = sl_by_part[pi], tt_by_part[pi]
            for kv in sl.values():
                kv["lx"] = _LEFT + _LABEL + 96 - _SLUR_EDGE
                kv["ly"] = (kv["staff"] - 1) * g + kv["rel"]
            for kv in tt.values():
                kv["lx"] = _LEFT + _LABEL + 96 - _TIE_EDGE
                kv["ly"] = (kv["staff"] - 1) * g + kv["rel"]
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                mleft = _LEFT + _LABEL + col * _MEAS_W
                total = _measure_ticks(meas)
                usable = _MEAS_W - 110
                pen, last_x = {}, {}
                notes = meas.findall("note")
                for note in notes:
                    voice = _note_voice(note)
                    is_chord = note.find("chord") is not None
                    if is_chord:
                        nx = last_x.get(voice, mleft + 96)
                    else:
                        nx = mleft + 96 + int(pen.get(voice, 0) * usable / total)
                        pen[voice] = pen.get(voice, 0) + _dur_text(note)
                        last_x[voice] = nx
                    staves, clef1 = state[pi][mi]
                    staff = _staff_of(note)
                    sy = (staff - 1) * g
                    if note.find("rest") is not None:
                        ty = note.findtext("type", "quarter") or "quarter"
                        ny = {"whole": 18, "half": 16}.get(ty, 20)
                    else:
                        pit = note.find("pitch")
                        step = pit.findtext("step", "C") if pit is not None else "C"
                        octv = _int_child(pit, "octave", 4) if pit is not None else 4
                        dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
                        bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                        ny = 40 - (dia - bottom) * (_LINE_STEP // 2)
                    for typ, num, place in _tie_events(note):
                        if typ == "stop":
                            st = tt.pop(_tie_key(note, voice, num, staff), None)
                            if st is not None:
                                emit((sys, pi), True, st["lx"], st["ly"],
                                     nx, sy + ny, st["side"],
                                     max(st["staff"], staff))
                        elif typ == "start":
                            # #154：ny 相对本谱表顶线，侧别要按 rel<=20 判，
                            # 故 sy 传 0（与产品 stemDown(nyRel, staffOff)
                            # 及 _art_push_by_note 同口径；旧版传 staffOff
                            # 会把第 2 谱表的下方弧误判成上方）。
                            tt[_tie_key(note, voice, num, staff)] = {
                                "side": _slur_side(note, ny, 0, place),
                                "staff": staff, "lx": nx, "ly": sy + ny, "rel": ny}
                    for typ, num, place in _slur_events(note):
                        if typ == "stop":
                            st = sl.pop((voice, num), None)
                            if st is not None:
                                emit((sys, pi), False, st["lx"], st["ly"],
                                     nx, sy + ny, st["side"],
                                     max(st["staff"], staff))
                        elif typ == "start":
                            sl[(voice, num)] = {
                                "side": _slur_side(note, ny, 0, place),
                                "staff": staff, "lx": nx, "ly": sy + ny, "rel": ny}
            cols_here = min(BARS_PER_SYSTEM, max(0, len(measures) - sys * BARS_PER_SYSTEM))
            if cols_here > 0:
                edge_x = _LEFT + _LABEL + cols_here * _MEAS_W - _SLUR_EDGE
                for st in sl.values():
                    emit((sys, pi), False, st["lx"], st["ly"],
                         edge_x, st["ly"], st["side"], st["staff"])
                    st["lx"] = edge_x
                    st["rel"] = st["ly"] - (st["staff"] - 1) * g
                for st in tt.values():
                    emit((sys, pi), True, st["lx"], st["ly"],
                         edge_x, st["ly"], st["side"], st["staff"])
                    st["lx"] = edge_x
                    st["rel"] = st["ly"] - (st["staff"] - 1) * g
    return out


_ARC_UP_STAFF_CACHE = {}


def _arc_up_by_staff(xml_root):
    """#155：按 (sys, pi, staff) 分组的「越过本谱表顶线」的上方弧线切片，
    与 staff_svg.cpp 的 arcUpStaff 镜像。用初始 _STAFF_GAP 规划一次，弧面相对
    本谱表顶线的形状与最终 gap 无关；返回 (x1, x2, top) 的 x 为绝对坐标、
    top 相对本谱表顶线（只留 top<0）。"""
    key = id(xml_root)
    hit = _ARC_UP_STAFF_CACHE.get(key)
    if hit is not None and hit[0] is xml_root:
        return hit[1]
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    g0 = [[_STAFF_GAP] * len(parts) for _ in range(systems)]
    raw = _arc_up_by_part(xml_root, g0, with_staff=True, own_staff=True)
    out = {}
    for (sys, pi), slices in raw.items():
        for x1, x2, top, staff in slices:
            out.setdefault((sys, pi, staff), []).append((x1, x2, top))
    _ARC_UP_STAFF_CACHE[key] = (xml_root, out)
    return out


def _arc_up_slices(xml_root):
    """系统上方连音线 / 延音线弧顶切片（#141，v1.329.0）：返回按系统的
    [(x1, x2, top)]，top 已加本 part 的 partOffset 统一到「系统顶谱表 yTop」
    基准。按 part 的切片由 _arc_up_by_part 算（#151 抽出，供跨声部避让复用）。"""
    drop, gap, part_h, block_h, block_start = _lyric_layout(xml_root)
    by_part = _arc_up_by_part(xml_root, gap)
    out = [[] for _ in range(len(part_h))]
    for sys in range(len(part_h)):
        for pi in range(len(part_h[sys])):
            part_offset = sum(part_h[sys][:pi])
            for x1, x2, top in by_part.get((sys, pi), ()):
                out[sys].append((x1, x2, top + part_offset))
    return out

def _sys_top_ink(xml_root):
    """系统顶谱表最高上沿与注记抬升量（#140，v1.328.0；#152 起按 part）：
    staff_svg.cpp 的 sysTopInk / annLiftPi 镜像。用 _up_ink（#138 的
    staffUpInk 镜像）按本系统已撑开的 gap 换算到相对 yTop 的上伸量，再按
    x 区间逐对判注记是否真与「本 part 自己」的向上墨迹或本 part 上方弧线
    交叠；返回 (top_ink, lift)：top_ink 为按系统（各 part 取最大，供系统
    上方留白），lift 为按系统的注记抬升上界（各 part 的最大值），按 part
    的抬升见 _ann_lift_by_part。"""
    drop, gap, part_h, block_h, block_start = _lyric_layout(xml_root)
    up_by_part, n_ink_by, lift = _sys_top_ink_impl(xml_root, gap, len(part_h))
    # top_ink（#158）：staffUpInk 镜像切片与渲染器 sysTopInk 的 staffUpInk
    # 段同式、不加 partOffset；弧线切片相对本 part 的 yTop，必须加
    # partOffset（sum(part_h[sys][:pi])）才是相对系统顶 yTop 的量——渲染器
    # #152 的 arcInkPi 段同式。缺它会把后继 part 自己顶线上方的弧（距系统
    # 顶还差几百 px）误判成越出系统顶，整张谱多余下移 5px（seed 50728，
    # 系统 1 起全体 y 偏 -5、121 项判据错）。
    top_ink = [0] * len(part_h)
    for (sys, pi), up in up_by_part.items():
        n_ink = n_ink_by.get((sys, pi), 0)
        off = sum(part_h[sys][:pi])
        for kind, (_x1, _x2, top) in enumerate(up):
            cand = -top if kind < n_ink else -(top + off)
            if cand > top_ink[sys]:
                top_ink[sys] = cand
    return top_ink, lift


def _sys_top_ink_impl(xml_root, gap, systems):
    """_sys_top_ink 的实体：gap 由调用方给定，供 _lyric_layout 内的跨声部
    注记避让（#154）复用，避免与 _lyric_layout 互相递归。缓存按 part 相对
    量纲的墨迹切片与注记抬升；top_ink（系统顶上伸量）在 _sys_top_ink 里
    用最终 part_h 补 partOffset 后再算（#158）——弧线切片相对本 part 的
    yTop，pi≥1 的弧顶必须加 partOffset 才是相对系统顶 yTop 的量（渲染器
    #152 同式），缺它会把后继 part 自己顶线上方的弧误判成越出系统顶。
    staffUpInk 镜像切片与渲染器 sysTopInk 的 staffUpInk 段同式、不加
    partOffset（两侧同口径）。"""
    key = id(xml_root)
    hit = _TOP_INK_CACHE.get(key)
    if hit is not None and hit[0] is xml_root:
        return hit[1]
    parts = xml_root.findall("part")
    state = _clef_state_by_part(xml_root)
    arc_by_part = _arc_up_by_part(xml_root, gap)
    art_push = _art_push_by_note(xml_root)
    # 先按 part 汇总本 part 的向上墨迹切片（x 绝对、top 相对本 part yTop）。
    # n_ink_by 记录每 (sys, pi) 的 staffUpInk 镜像切片数：切片列表前段是
    # 墨迹、后段是弧线（_arc_up_by_part），wrapper 算 top_ink 时两段换算
    # 不同（弧线要加 partOffset，#158）。
    up_by_part = {}
    n_ink_by = {}
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            g = gap[sys][pi]
            up = []
            n_ink = 0
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                staves, clef1 = state[pi][mi]
                mleft = _LEFT + _LABEL + col * _MEAS_W
                ap_map = art_push.get((sys, pi, mi), ())
                for st in range(1, staves + 1):
                    for x1, x2, top in _up_ink(meas, staves, clef1, st, ap_map):
                        rel_top = (st - 1) * g + top
                        if rel_top >= 0:
                            continue
                        up.append((mleft + x1, mleft + x2, rel_top))
                        n_ink += 1
            up.extend(arc_by_part.get((sys, pi), ()))
            if up:
                up_by_part[(sys, pi)] = up
                n_ink_by[(sys, pi)] = n_ink
    lift_by_part = {}
    for sys in range(systems):
        for pi, part in enumerate(parts):
            up = up_by_part.get((sys, pi))
            if not up:
                lift_by_part[(sys, pi)] = 0
                continue
            ptop = 0
            for _x1, _x2, top in up:
                if -top > ptop:
                    ptop = -top
            plift = 0
            measures = part.findall("measure")
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                mleft = _LEFT + _LABEL + col * _MEAS_W
                places, _ = _layout_measure(meas)
                for pl in places:
                    if pl["row"] < 0:
                        continue
                    ay_bottom = -_ANN_BASE - pl["row"] * _ANN_ROW_STEP + 2
                    ax1, ax2 = mleft + pl["xrel"], mleft + pl["xrel"] + pl["width"]
                    for ix1, ix2, top in up:
                        # #148：闭区间相交（端点相接也算压住，判据 80 点采样）
                        if ax1 > ix2 or ax2 < ix1:
                            continue
                        if ay_bottom > top:
                            plift = ptop
                            break
                    if plift:
                        break
                if plift:
                    break
            lift_by_part[(sys, pi)] = plift
    lift = [0] * systems
    for (sys, _pi), lv in lift_by_part.items():
        if lv > lift[sys]:
            lift[sys] = lv
    _LIFT_BY_PART_CACHE[key] = (xml_root, lift_by_part)
    val = (up_by_part, n_ink_by, lift)
    _TOP_INK_CACHE[key] = (xml_root, val)
    return val


def _ann_lift_by_part(xml_root):
    """按 part 的注记抬升量（#152）：_sys_top_ink 顺带填入的缓存。"""
    _sys_top_ink(xml_root)
    hit = _LIFT_BY_PART_CACHE.get(id(xml_root))
    if hit is not None and hit[0] is xml_root:
        return hit[1]
    return {}


def _sys_extra(xml_root):
    """每个系统为注记带与顶谱表上墨迹额外下移的像素（含累计值，#140）。
    第 r 行基线 = yTop - lift - 22 - r*14，11px 字顶约再上 9px；系统上方
    可用 20 + 40 = 60px，总需求 = max(注记带 + lift, inkTop+4)。"""
    key = id(xml_root)
    hit = _SYS_EXTRA_CACHE.get(key)
    if hit is not None and hit[0] is xml_root:
        return hit[1]
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    rows = [0] * systems
    for part in parts:
        for mi, meas in enumerate(part.findall("measure")):
            sys = mi // BARS_PER_SYSTEM
            if sys >= systems:
                continue
            _, r = _layout_measure(meas)
            if r > rows[sys]:
                rows[sys] = r
    top_ink, lift = _sys_top_ink(xml_root)
    shift = []
    acc = 0
    for s in range(systems):
        ann_need = ((rows[s] - 1) * _ANN_ROW_STEP + _ANN_BASE + 9) if rows[s] > 0 else 0
        need = max(ann_need + lift[s], top_ink[s] + 4)
        acc += max(0, need - _ANN_TOP_ROOM)
        shift.append(acc)
    _SYS_EXTRA_CACHE[key] = (xml_root, shift)
    return shift


def _expected_annotations(xml_root):
    """按渲染顺序（谱行 → part → 行内小节 → 注记文档顺序）还原每个落笔的
    注记：dict(cls, kind, wedge_type, tick, offset, row, staff, x, y, width,
    text, group)。cls ∈ harmony / direction / wedge；楔形 stop 不落笔。"""
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    lift_by_part = _ann_lift_by_part(xml_root)
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    out = []
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                x0 = _LEFT + _LABEL + col * _MEAS_W
                places, _ = _layout_measure(meas)
                for a, pl in zip(_measure_anns(meas), places):
                    if pl["row"] < 0:
                        continue
                    cls = ("harmony" if a["kind"] == "harmony"
                           else ("wedge" if a["kind"] == "wedge" else "direction"))
                    out.append(dict(
                        cls=cls, kind=a["kind"], wedge_type=a.get("wedge_type", ""),
                        tick=a["tick"], offset=a["offset"], row=pl["row"],
                        staff=a["staff"], x=x0 + pl["xrel"],
                        y=y_top - lift_by_part.get((sys, pi), 0) - _ANN_BASE
                        - pl["row"] * _ANN_ROW_STEP,
                        width=pl["width"], text=pl["text"],
                        group=(sys, pi, mi)))
    return out


def _wedge_d(e):
    """楔形记号的 path d：中轴 = y - 4；渐强「<」左窄右宽、其余左宽右窄。"""
    x, my = e["x"], e["y"] - 4
    if e["wedge_type"] == "crescendo":
        return "M%d %d L%d %d M%d %d L%d %d" % (
            x, my, x + _WEDGE_W, my - _WEDGE_H, x, my, x + _WEDGE_W, my + _WEDGE_H)
    return "M%d %d L%d %d M%d %d L%d %d" % (
        x, my - _WEDGE_H, x + _WEDGE_W, my, x, my + _WEDGE_H, x + _WEDGE_W, my)


_ATTR_ENTITY = re.compile(r"&(amp|lt|gt|quot|apos|#\d+|#x[0-9A-Fa-f]+);")


def _scan_svg_attrs(svg_text):
    """在原文上逐条扫 `data-*="..."`：ET 已经把 &lt; 解回 <，解析结果看不出
    属性里有没有裸的定界符/裸 &；这里对引号定界的属性值逐条核——不得含裸
    `<`、`"`、控制字符，裸 `&` 只允许是合法实体引用。返回
    [(属性名, 值, 原因)]。"""
    errs = []
    # 属性名必须紧跟「属性间空白」（上一个字节是空白），不能是标识符中间：
    # `"a<b"` 里的 `b` 前面是 `<`（非法标记），`a<b` 会被 `<` 断成新标签。
    # 代价是值里真含裸 `<` 的旧式输出可能漏记（`data-wedge="a<b&c"` 会先被
    # 解析成标签开始）——这一种交给 _scan_svg_attrs_xml 严格解析点名，两把
    # 尺子互补：本函数守裸 `&`/实体/空串，另一个守 `<`/控制字符。
    # 值里可能真含裸 `<`（旧式未转义输出）：`"([^"<>]*)"` 会跳过它，所以值
    # 用 `([^"]*)` 先取到下一个引号（不含引号字符本身），裸 `<` 留在值里。
    # 含定界符 `"` 的强情形由 _scan_svg_attrs_xml 的「含 < 就补引号」兜住。
    for m in re.finditer(r'(?<=\s)([A-Za-z_][A-Za-z0-9_.:-]*)="([^"]*)"', svg_text):
        key, val = m.group(1), m.group(2)
        if not key.startswith("data-"):
            continue
        bad = None
        if re.search(r"&#(?:9|10|13);", val):
            bad = "制表/换行/回车未按 XML 属性值归一折空格"
        for ch in val:
            if ch == "<":
                bad = "含裸 <"
            elif ord(ch) < 0x20 or ord(ch) == 0x7F:
                bad = "含控制字符"
            if bad:
                break
        if bad is None:
            if "&" in _ATTR_ENTITY.sub("", val):
                bad = "含裸 &"
        if bad is None and val == "":
            bad = "空串"
        if bad:
            errs.append((key, val, bad))
    return errs


def _scan_svg_attrs_xml(svg_text):
    """向上文同一把尺子的独立复核：对原文里每个 `data-x="..."` 交给严格
    XML 解析器单独解析一遍；旧版未转义的 `data-wedge="a<b&c>"d"` 会在这里
    被 ET 直接点名（ParseError），不靠正则自证。"""
    errs = []
    # 只认「空白 + 属性名」的写法（`(?<=[\s<])`）；`([^"]*)` 会把 `data-x="1">`
    # 的 `"` 与下一个 `"` 之间整段（含 `>` 标签结束）吞成值，裸 `>` 是合法
    # XML 非法的值当值再解析就永远报错——所以值在第一个 `<`/`>` 前截止。
    for m in re.finditer(r'(?<=[\s<])([A-Za-z_][A-Za-z0-9_.:-]*)="([^"]*)"',
                         svg_text):
        key, raw = m.group(1), m.group(2)
        if not key.startswith("data-"):
            continue
        # 属性值里混进定界符 `"` 时，下一次扫描会在该引号处断句；这里按
        # 原始串补回被截掉的那部分到下一个 `"` 再交给解析器。只补「值里含
        # 非法字符（< & 裸控制字符）」这种情形——值本身干净时下一个 `"` 是
        # 另一个属性的开引号，补进去反而会把后面整段吞成值。
        has_bad = ("<" in raw or any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw)
                   or "&" in _ATTR_ENTITY.sub("", raw))
        if has_bad:
            rest = svg_text[m.end():]
            q = rest.find('"')
            if q >= 0:
                raw = raw + rest[:q]
        try:
            ET.fromstring('<r a="%s"/>' % raw)
        except ET.ParseError:
            errs.append((key, raw, "属性值不是合法 XML"))
    return errs


def annotation_position_errors(xml_root, svg_root):
    """和弦名 / 方向记号的落位与避让判据（#125，v1.313.0）。
    逐条核对：文档顺序、class、data-kind / data-tick / data-offset /
    data-row / data-staff、x / y（楔形按两段斜线 path 的 d）、文字内容；
    同行相邻注记间距 >= 宽度 + 3px（不叠画）；楔形 stop 不落笔；
    每条注记的画出宽度不得越过小节右边界（超宽按同一尺子截断补 …）。"""
    exp = _expected_annotations(xml_root)
    got = [el for el in svg_root.iter()
           if (el.get("class") or "") in ("harmony", "direction", "wedge")]
    errs = []
    # 独立尺子（#129）：不靠期望自证，按 SVG 里实际画出的 x 与文字宽度
    # 核小节点边界（楔形取固定宽），旧版原样印长文字会在这里被点名。
    for i, el in enumerate(got):
        if i >= len(exp):
            continue
        e = exp[i]
        x0 = _LEFT + _LABEL + (e["group"][2] % 4) * _MEAS_W
        if e["cls"] == "wedge":
            d = el.get("d") or ""
            if not d.startswith("M"):
                continue
            try:
                x = int(d.split()[0][1:])
            except (ValueError, IndexError):
                continue
            w = _WEDGE_W
        else:
            try:
                x = int(el.get("x"))
            except (TypeError, ValueError):
                continue
            w = _display_width(_fold_svg_text(el.text or ""))
        if x + w > x0 + _MEAS_W:
            errs.append(("注记越过小节右边界", el.text or "",
                         x + w - (x0 + _MEAS_W)))
    for i in range(max(len(exp), len(got))):
        if i >= len(exp):
            errs.append(("多出的注记", got[i].get("x") or got[i].get("d"),
                         "XML 无对应"))
            continue
        if i >= len(got):
            errs.append(("第 %d 条注记漏画" % (i + 1), exp[i]["kind"],
                         exp[i]["text"]))
            continue
        e, el = exp[i], got[i]
        if (el.get("class") or "") != e["cls"]:
            errs.append(("第 %d 条注记类别" % (i + 1), e["cls"], el.get("class")))
            continue
        if el.get("data-kind") != e["kind"]:
            errs.append(("第 %d 条注记 data-kind" % (i + 1), e["kind"],
                         el.get("data-kind")))
        for attr, want in (("data-tick", e["tick"]), ("data-offset", e["offset"]),
                           ("data-row", e["row"]), ("data-staff", e["staff"])):
            if el.get(attr) != str(want):
                errs.append(("第 %d 条注记 %s" % (i + 1, attr), want,
                             el.get(attr)))
        if e["cls"] == "wedge":
            if el.get("data-wedge") != e["wedge_type"]:
                errs.append(("第 %d 条楔形方向" % (i + 1), e["wedge_type"],
                             el.get("data-wedge")))
            if el.get("d") != _wedge_d(e):
                errs.append(("第 %d 条楔形坐标" % (i + 1), _wedge_d(e),
                             el.get("d")))
        else:
            if el.get("x") != str(e["x"]) or el.get("y") != str(e["y"]):
                errs.append(("第 %d 条注记坐标" % (i + 1), (e["x"], e["y"]),
                             (el.get("x"), el.get("y"))))
            if (el.text or "") != e["text"]:
                errs.append(("第 %d 条注记文字" % (i + 1), e["text"],
                             el.text or ""))
    # 同行不叠画：按实际画出的元素坐标核——同一小节同一行相邻注记的间距
    # 必须 >= 前一条宽度 + 3px（宽度取该位置期望注记的估算宽度）。
    by_row = {}
    for i, e in enumerate(exp):
        if i >= len(got):
            break
        el = got[i]
        x = None
        if e["cls"] == "wedge":
            d = el.get("d") or ""
            if d.startswith("M"):
                try:
                    x = int(d.split()[0][1:])
                except (ValueError, IndexError):
                    x = None
        else:
            try:
                x = int(el.get("x"))
            except (TypeError, ValueError):
                x = None
        if x is None:
            continue
        by_row.setdefault((e["group"], e["row"]), []).append(
            (x, e["width"], e["text"]))
    for items in by_row.values():
        for a, b in zip(items, items[1:]):
            if b[0] < a[0] + a[1] + _ANN_GAP:
                errs.append(("同行注记重叠", (a[2], a[0], a[1]), (b[2], b[0])))
    return errs


_GLYPH_LAYOUT_CACHE = {}


def _glyph_layout(xml_root):
    """判据端统一的谱面块布局（v1.323.0，#135 连带修正）：渲染端 v1.320.0 起
    会按歌词的实际墨迹撑开 staffGapSys / partHSys（大谱表第二谱表下移、块变高），
    判据此前仍按固定 _PART_H / _STAFF_GAP 推算 y，只在歌词把谱表间距顶开的
    新素材（grand_lyric.mid：staff1 歌词把 gap 从 64 撑到 71）上才对不上。
    复用 _lyric_layout 的预排结果，返回 (block_h, part_h, gap, block_start, shift)。
    默认情况下与旧常量逐位相同（不对既有素材产生任何字节影响）。
    """
    key = id(xml_root)
    hit = _GLYPH_LAYOUT_CACHE.get(key)
    if hit is not None and hit[0] is xml_root:
        return hit[1]
    drop, gap, part_h, block_h, block_start = _lyric_layout(xml_root)
    shift = _sys_extra(xml_root)
    val = (block_h, part_h, gap, block_start, shift)
    _GLYPH_LAYOUT_CACHE[key] = (xml_root, val)
    return val


def _beam_dirs_tips(notes):
    """与 staff_svg.cpp 的 planBeams 同口径求 (dirs, tips)。"""
    # 与 _lyric_layout 同一套 planBeams 口径求 dir / tipY（相对顶线）
    dirs, tips = {}, {}
    ev = [i for i, r in enumerate(notes) if not r["chord"] and r["beams"]]
    e = 0
    while e < len(ev):
        a = ev[e]
        if _beam_state(notes[a], 1) != "begin":
            e += 1
            continue
        grp = [a]
        j = e + 1
        gv, gst = notes[a]["voice"], notes[a]["staff"]
        while j < len(ev):
            k = ev[j]
            if notes[k]["voice"] != gv or notes[k]["staff"] != gst:
                break
            grp.append(k)
            if _beam_state(notes[k], 1) == "end":
                j += 1
                break
            j += 1
        e = j
        # #156：中钱取本组自己的谱表中钱 sy+20（C++ planBeams 的 midY 同式）。
        # notes 的 y 可能是绝对量（含 (staff-1)*gap 偏移，_art_push_by_note），
        # 也可能是相对顶线的量（_up_ink / staffLowestInk 镜像，无 "sy" 键按 0）。
        # 旧版一律 mid=20，staff≥2 的绝对 y 全部 >20，整组被判朝上——
        # staff2 低音连梁组朝下的 accent 被镜像放到符头下方，漏掉与上方 tie
        # 的真实碰撞，gap 模型少撑 9px（seed 50284 系统块墨迹越底 + 全体
        # 纵坐标整体偏 9px，共 73 项判据错）。
        mid = notes[grp[0]].get("sy", 0) + 20
        best, bestd = 0, abs(notes[grp[0]]["y"] - mid)
        for t in range(1, len(grp)):
            d = abs(notes[grp[t]]["y"] - mid)
            if d > bestd:
                bestd, best = d, t
        down = notes[grp[best]]["y"] <= mid

        def stem_x(t):
            return notes[grp[t]]["x"] + (6 if down else -6)

        tips0 = [notes[k]["y"] + (_BEAM_STEM if down else -_BEAM_STEM)
                 for k in grp]
        x_first, x_last = stem_x(0), stem_x(len(grp) - 1)
        span = x_last - x_first

        def raw(x):
            if span <= 0:
                return tips0[0]
            return tips0[0] + _tdiv((tips0[-1] - tips0[0]) * (x - x_first), span)

        shift = 0
        for t in range(len(grp)):
            x = stem_x(t)
            need = ((notes[grp[t]]["y"] + _BEAM_STEM) - raw(x) if down
                    else raw(x) - (notes[grp[t]]["y"] - _BEAM_STEM))
            if need > shift:
                shift = need

        def base(x):
            return raw(x) + (shift if down else -shift)

        for t, k in enumerate(grp):
            dirs[k] = 1 if down else -1
            tips[k] = base(stem_x(t))

    return dirs, tips

def _up_ink(meas, staves, clef1, staff, push=()):
    """下一行谱表向上越出顶线的墨迹（#138，v1.326.0）：staff_svg.cpp 的
    staffUpInk 镜像——只取 <staff> 等于 staff 的音，按 x 列返回 (x1, x2,
    top)，top 为相对本谱表顶线的最高（最小）上缘。朝上符干 -1、符头上缘
    -5、上方加线 -1（最靠上那条恒为 -10）。"""
    total = _measure_ticks(meas)
    usable = _MEAS_W - 110
    pen, last_x = {}, {}
    notes = []
    for note in meas.findall("note"):
        voice = _note_voice(note)
        is_chord = note.find("chord") is not None
        dur = _dur_text(note)
        if is_chord:
            nx = last_x.get(voice, 96)
        else:
            nx = 96 + int(pen.get(voice, 0) * usable / total)
            pen[voice] = pen.get(voice, 0) + dur
            last_x[voice] = nx
        st = _staff_of(note)
        rest = note.find("rest") is not None
        if rest:
            ty = note.findtext("type", "quarter") or "quarter"
            ny = {"whole": 18, "half": 16}.get(ty, 20)
        else:
            pit = note.find("pitch")
            step = pit.findtext("step", "C") if pit is not None else "C"
            octv = _int_child(pit, "octave", 4) if pit is not None else 4
            dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
            bottom = 18 if (clef1 == "F" or (staves > 1 and st == 2)) else 30
            ny = 40 - (dia - bottom) * (_LINE_STEP // 2)
        notes.append({"note": note, "voice": voice, "chord": is_chord,
                      "staff": st,
                      "rest": rest, "x": nx, "y": ny,
                      "type": note.findtext("type", "") or "",
                      "beams": [(_attr_int(b, "number", 1),
                                 (b.text or "").strip())
                                for b in note.findall("beam")
                                if (b.text or "").strip()]})
    dirs, tips = _beam_dirs_tips(notes)
    out = []
    for ni, r in enumerate(notes):
        if r["rest"] or r["staff"] != staff:
            continue
        ny = r["y"]
        col_top = ny - 5
        if ny <= -_LINE_STEP:
            col_top = min(col_top, -_LINE_STEP - 1)
        dn = (dirs[ni] > 0) if ni in dirs else (ny <= 20)
        if r["type"] != "whole":
            if not dn:
                tip = tips[ni] if ni in tips else ny - _BEAM_STEM
                col_top = min(col_top, tip - 1)
        # 演奏法记号落符头上方（符干朝下）时计入向上墨迹（#142/#147）
        if dn:
            marks = _xml_articulations(r["note"])
            if marks:
                ap = push[ni][0] if ni < len(push) else 0
                col_top = min(col_top, ny - _ART_GAP - ap -
                              _artic_extent(marks))
        if col_top < 0:
            out.append((r["x"] - 10, r["x"] + 10, col_top))
    return out


def _xml_artic_boxes(note, nx):
    """演奏法记号在 SVG 上实际画出的盒（#154）：与 staff_svg.cpp 的
    artBoxes 同口径，返回 [(x1, x2, y1, y2)]，y 相对记号中心 ay。"""
    marks = _xml_articulations(note)
    if not marks:
        return []
    cnt = len(marks)
    start = nx - ((cnt - 1) * 14) // 2
    out = []
    for i, name in enumerate(marks):
        cx = start + i * 14
        if name == "staccato":
            out.append((cx - 2, cx + 2, -2, 2))
        elif name == "tenuto":
            out.append((cx - 6, cx + 6, -1, 1))
        elif name == "staccatissimo":
            out.append((cx - 3, cx + 3, -4, 4))
        elif name in ("accent", "strong-accent", "marcato"):
            out.append((cx - 5, cx + 5, -4, 4))
        else:
            shown = "tr" if name == "trill-mark" else name
            out.append((cx, cx + _display_width(shown), -6, 5))
    return out


def _down_ink(meas, staves, clef1, staff, push=()):
    """一行谱表向下伸出的墨迹列（#154）：staff_svg.cpp 的 staffDownInk
    镜像，x 相对小节左缘、bot 相对本谱表顶线。按判据 system_top_errors
    的四类墨迹盒同口径——符头 (x±6, y+5)、下方加线 (x±10, lastLedger+1)、
    朝下符干 (x+5..x+7, tip+1)、下方演奏法记号按 _xml_artic_boxes 的真盒。"""
    total = _measure_ticks(meas)
    usable = _MEAS_W - 110
    pen, last_x = {}, {}
    notes = []
    for note in meas.findall("note"):
        voice = _note_voice(note)
        is_chord = note.find("chord") is not None
        dur = _dur_text(note)
        if is_chord:
            nx = last_x.get(voice, 96)
        else:
            nx = 96 + int(pen.get(voice, 0) * usable / total)
            pen[voice] = pen.get(voice, 0) + dur
            last_x[voice] = nx
        st = _staff_of(note)
        rest = note.find("rest") is not None
        if rest:
            ty = note.findtext("type", "quarter") or "quarter"
            ny = {"whole": 18, "half": 16}.get(ty, 20)
        else:
            pit = note.find("pitch")
            step = pit.findtext("step", "C") if pit is not None else "C"
            octv = _int_child(pit, "octave", 4) if pit is not None else 4
            dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
            bottom = 18 if (clef1 == "F" or (staves > 1 and st == 2)) else 30
            ny = 40 - (dia - bottom) * (_LINE_STEP // 2)
        notes.append({"note": note, "voice": voice, "chord": is_chord,
                      "staff": st, "rest": rest, "x": nx, "y": ny,
                      "type": note.findtext("type", "") or "",
                      "beams": [(_attr_int(b, "number", 1),
                                 (b.text or "").strip())
                                for b in note.findall("beam")
                                if (b.text or "").strip()]})
    dirs, tips = _beam_dirs_tips(notes)
    out = []
    for ni, r in enumerate(notes):
        if r["rest"] or r["staff"] != staff:
            continue
        nx, ny = r["x"], r["y"]
        out.append((nx - 6, nx + 6, ny + 5))
        if ny >= 50:
            last_ledger = 50 + ((ny - 50) // _LINE_STEP) * _LINE_STEP
            out.append((nx - 10, nx + 10, last_ledger + 1))
        dn = (dirs[ni] > 0) if ni in dirs else (ny <= 20)
        if r["type"] != "whole" and dn:
            tip = tips[ni] if ni in tips else ny + _BEAM_STEM
            out.append((nx + 5, nx + 7, tip + 1))
        if not dn:
            ap = push[ni][1] if ni < len(push) else 0
            ay = ny + _ART_GAP + ap
            for x1, x2, _y1, y2 in _xml_artic_boxes(r["note"], nx):
                out.append((x1, x2, ay + y2))
    return out


def _artic_extent(marks):
    """演奏法记号从中心向外的最大外伸（#142）：圆点 2、tenuto 线 1、多边形类 4、
    文字类 5（基线 +3 再留 2px 字底）。与 staff_svg.cpp 的 articExtent 同口径。"""
    ext = 0
    for name in marks:
        e = _ART_EXT.get(name, 6)
        if e > ext:
            ext = e
    return ext


def _svg_artic_box(el):
    """演奏法记号在 SVG 上实际画出的几何盒（#142）：圆点 ±2、tenuto 线 ±1、
    多边形 / 折线取顶点极值、文字按显示宽度 + 基线上 9 下 2。轻壳 / 未知
    形状返回 None。"""
    tag = el.tag.split("}")[-1]
    try:
        if tag == "circle":
            cx, cy = float(el.get("cx")), float(el.get("cy"))
            return (cx - 2, cx + 2, cy - 2, cy + 2)
        if tag == "line":
            x1, x2 = float(el.get("x1")), float(el.get("x2"))
            y1, y2 = float(el.get("y1")), float(el.get("y2"))
            return (min(x1, x2) - 1, max(x1, x2) + 1,
                    min(y1, y2) - 1, max(y1, y2) + 1)
        if tag in ("polygon", "polyline"):
            import re
            nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?",
                                                 el.get("points", ""))]
            if len(nums) < 4:
                return None
            xs, ys = nums[0::2], nums[1::2]
            return (min(xs), max(xs), min(ys), max(ys))
        if tag == "text":
            x, y = float(el.get("x")), float(el.get("y"))
            w = _display_width(_fold_svg_text(el.text or ""))
            if w <= 0:
                return None
            return (x, x + w, y - 9, y + 2)
    except (TypeError, ValueError):
        return None
    return None


def _lyric_boxes(meas, measure_left):
    """小节内每条歌词的字盒 (x1, x2, row, staff)（#138，v1.326.0）：
    staff_svg.cpp 的 lyricBoxes 镜像，复刻 placeLyric 的避让/截断/换行。"""
    total = _measure_ticks(meas)
    usable = _MEAS_W - 110
    right = measure_left + _MEAS_W - 2
    max_left = right - _lyric_max_width()
    pen, last_x = {}, {}
    nxv = []
    for note in meas.findall("note"):
        voice = _note_voice(note)
        is_chord = note.find("chord") is not None
        dur = _dur_text(note)
        if is_chord:
            nx = last_x.get(voice, measure_left + 96)
        else:
            nx = measure_left + 96 + (pen.get(voice, 0) * usable) // total
            pen[voice] = pen.get(voice, 0) + dur
            last_x[voice] = nx
        nxv.append((note, nx))
    out = []
    ranges = {}
    verse_row = {}
    for note, nx in nxv:
        st = _staff_of(note)
        for ly in note.findall("lyric"):
            txt = ly.findtext("text") or ""
            ext = ly.find("extend") is not None
            if not txt and not ext:
                continue
            num = _attr_int(ly, "number", 1)
            vr = verse_row.setdefault(st, {})
            if num not in vr:
                vr[num] = len(vr)
            row0 = vr[num]
            shown = _fold_svg_text(txt if txt else "\u2014")
            dash = (not txt) and ext
            lx0 = nx - (4 if dash else 6)
            placed = None
            for ovf in range(33):
                r = row0 + ovf
                got = _place_lyric(shown, ext, lx0, right, max_left,
                                   ranges.get((st, r), []))
                if got is not None:
                    placed = (r, got[0], got[1])
                    break
            if placed is None:
                placed = (row0, lx0, "")
            row, lx, shown = placed
            ranges.setdefault((st, row), []).append(
                (lx, lx + _display_width(shown)))
            out.append((lx, lx + _display_width(shown), row, st))
    return out


def _arc_y_at(tie, x1, y1, x2, y2, side, x0, gap, arch):
    """staff_svg.cpp 的 arcYAt：弧在 x0 处的二次贝塞尔 y（相对 yTop）。"""
    cy = int(min(y1, y2) + side * gap - arch) if side < 0 else \
         int(max(y1, y2) + side * gap + arch)
    span = x2 - x1
    if span == 0:
        return y1 + side * gap + side * arch / 2.0
    t = max(0.0, min(1.0, (x0 - x1) / span))
    u = 1.0 - t
    return u * u * (y1 + side * gap) + 2 * u * t * cy + \
           t * t * (y2 + side * gap)


def _arc_y_extent(tie, x1, y1, x2, y2, side, xl, xr, gap, arch):
    """staff_svg.cpp 的 arcYExtent 镜像（#164）：弧在 [xl,xr] 上的精确上下沿。
    端点 + 二次贝塞尔顶点 t*=-b/2a，不再按 8 等分采样——短弧的峰顶会落在
    采样点之间（seed 56139 的 8px 短 tie 峰顶 46.0 被采成 45.97，外推少 1px）。"""
    e1 = y1 + side * gap
    e2 = y2 + side * gap
    c = int(min(y1, y2) + side * gap - arch) if side < 0 else \
        int(max(y1, y2) + side * gap + arch)
    ys = [_arc_y_at(tie, x1, y1, x2, y2, side, xl, gap, arch),
          _arc_y_at(tie, x1, y1, x2, y2, side, xr, gap, arch)]
    span = x2 - x1
    if span != 0:
        qa = e1 - 2.0 * c + e2
        qb = 2.0 * (c - e1)
        if qa != 0.0:
            t = -qb / (2.0 * qa)
            if 0.0 < t < 1.0:
                xv = x1 + t * span
                if xl < xv < xr:
                    ys.append(_arc_y_at(tie, x1, y1, x2, y2, side, xv, gap, arch))
    return min(ys), max(ys)


def _art_boxes(marks, nx, dx=0):
    """staff_svg.cpp 的 artBoxes 镜像（#149）：按实际 SVG 几何画盒。
    圆点 ±2、tenuto 线 ±1（线宽 1）、staccatissimo ±3、楔形 ±5、
    文字 [cx, cx+display_width] × [ay-6, ay+5]。"""
    cnt = len(marks)
    start = nx + dx - ((cnt - 1) * 14) // 2
    out = []
    for i, name in enumerate(marks):
        cx = start + i * 14
        if name == "staccato":
            out.append((cx - 2, cx + 2, -2, 2))
        elif name == "tenuto":
            out.append((cx - 6, cx + 6, -1, 1))
        elif name == "staccatissimo":
            out.append((cx - 3, cx + 3, -4, 4))
        elif name in ("accent", "strong-accent", "marcato"):
            out.append((cx - 5, cx + 5, -4, 4))
        else:
            w = _display_width("tr" if name == "trill-mark" else name)
            out.append((cx, cx + w, -6, 5))
    return out


def _art_box_need(rigs, side, ny, boxes):
    """staff_svg.cpp 的 artPushNeed 镜像（#148 真实贝塞尔 + 不动点，#149 精确盒）。"""
    push = 0
    for _ in range(16):
        before = push
        for bx1, bx2, by1, by2 in boxes:
            for tie, x1, y1, x2, y2, rside in rigs:
                # #155：不按 rside 过滤——低音上的上方弧会扫过高音下方的
                # 演奏法记号（seed 50127），按真实弧面与记号盒求交即可。
                ax1, ax2 = min(x1, x2), max(x1, x2)
                if bx2 < ax1 or bx1 > ax2:
                    continue
                agap = _TIE_GAP if tie else _SLUR_GAP
                arch = _TIE_ARCH if tie else _SLUR_ARCH
                xl = max(ax1, bx1)
                xr = min(ax2, bx2)
                if xl > xr:
                    continue
                ylo, yhi = _arc_y_extent(tie, x1, y1, x2, y2, rside,
                                         xl, xr, agap, arch)
                ay = ny + side * (_ART_GAP + push)
                if ay + by2 < ylo or ay + by1 > yhi:
                    continue
                need = (math.ceil(yhi - ny - _ART_GAP - by1 + 3.0) if side > 0
                        else math.ceil(ny - ylo - _ART_GAP + by2 + 3.0))
                if need > 0 and need > push:
                    push = int(need)
        if push == before:
            break
    return push


_ART_PUSH_MAX = 14       # #149：ART_MAX_DY 30 - ART_GAP 16
_ART_SHIFT_MAX = 20
_ART_SHIFT_STEP = 2


def _art_push_for(rigs, side, ny, marks, nx):
    """staff_svg.cpp 的 artPushFor 镜像（#149）：纵向外推超过 14px 时按
    |dx| 递增试小幅横向让位，保证记号中心距符头 <=30px。"""
    p0 = _art_box_need(rigs, side, ny, _art_boxes(marks, nx))
    if p0 <= _ART_PUSH_MAX:
        return 0, p0
    for d in range(_ART_SHIFT_STEP, _ART_SHIFT_MAX + 1, _ART_SHIFT_STEP):
        for sgn in (-1, 1):
            dx = sgn * d
            p = _art_box_need(rigs, side, ny, _art_boxes(marks, nx, dx))
            if p <= _ART_PUSH_MAX:
                return dx, p
    return 0, p0


def _art_push_by_note(xml_root, gaps=None):
    """每小节每颗音的 #142/#148 外推量镜像：与 staff_svg.cpp 的
    artPushFor / planArtPush 同口径——按 planArcs + buildArcRigs 摊平同小节
    同谱表所有 stop 段的真实二次贝塞尔几何，迭代到不动点；返回
    {(sys, pi, mi): [(push_up, push_down), ...]}。

    #159：gaps 缺省 None 按初始 _STAFF_GAP 规划（与 C++ preArcs 预算同口径，
    _lyric_layout 的块高/间距预算用）；传 {(sys, pi): gap} 时按最终谱表间距
    规划（与 C++ drawRigs 同口径，#158 纵向距离的落位预期用）——谱表间距被
    撑大后 staff>=2 的弧线 y 随 (staff-1)*gap 下移，弧面与演奏法的真实碰撞
    关系跟着变，两个阶段必须各用各的量纲（seed 50613：预算期推 13、绘制期
    弧已下移不碰撞，落位预期若仍按预算期就假红）。"""
    cache = _ART_PUSH_CACHE if gaps is None else _ART_PUSH_DRAW_CACHE
    # 键用 gaps 的内容而不是 id(gaps)：gaps 常是调用点现造的临时 dict，
    # 表达式结束即回收，下一个调用点的 dict 可能复用同一 id，两个不同
    # 量纲的结果就会串缓存（v1.346.0 CI 实测：乙检查先传 {..: 96} 再走
    # _art_push_draw_by_note，绘制侧命中预算侧 gap=96 的旧值而假红）。
    key = (id(xml_root), 0 if gaps is None else tuple(sorted(gaps.items())))
    hit = cache.get(key)
    if hit is not None and hit[0] is xml_root:
        return hit[1]
    dx_map = {}
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    state = _clef_state_by_part(xml_root)
    # 1) planArcs（初始谱表间距 _STAFF_GAP，与 C++ preArcs 同口径）
    sl_by_part = [{} for _ in parts]
    tt_by_part = [{} for _ in parts]
    pend = [[{} for _ in range(systems * BARS_PER_SYSTEM)] for _ in parts]
    stops = [[] for _ in range(systems)]  # [sys] -> (pi, tie, x1,y1,x2,y2,side,staff)
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            g = gaps[(sys, pi)] if gaps else _STAFF_GAP
            sl, tt = sl_by_part[pi], tt_by_part[pi]
            for kv in sl.values():
                kv["lx"] = _LEFT + _LABEL + 96 - _SLUR_EDGE
                kv["ly"] = (kv["staff"] - 1) * g + kv["rel"]
            for kv in tt.values():
                kv["lx"] = _LEFT + _LABEL + 96 - _TIE_EDGE
                kv["ly"] = (kv["staff"] - 1) * g + kv["rel"]
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                staves, clef1 = state[pi][mi]
                mleft = _LEFT + _LABEL + col * _MEAS_W
                total = _measure_ticks(meas)
                usable = _MEAS_W - 110
                pen, last_x = {}, {}
                pmap = pend[pi][sys * BARS_PER_SYSTEM + col]
                for note in meas.findall("note"):
                    voice = _note_voice(note)
                    staff = _staff_of(note)
                    is_chord = note.find("chord") is not None
                    if is_chord:
                        nx = last_x.get(voice, mleft + 96)
                    else:
                        nx = mleft + 96 + int(pen.get(voice, 0) * usable / total)
                        pen[voice] = pen.get(voice, 0) + _dur_text(note)
                        last_x[voice] = nx
                    sy = (staff - 1) * g
                    pit = note.find("pitch")
                    step = pit.findtext("step", "C") if pit is not None else "C"
                    octv = _int_child(pit, "octave", 4) if pit is not None else 4
                    dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
                    bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                    ny = sy + 40 - (dia - bottom) * (_LINE_STEP // 2)
                    ties = _tie_events(note)
                    slurs = _slur_events(note)
                    for typ, num, place in ties:
                        if typ != "stop":
                            continue
                        tk = _tie_key(note, voice, num, staff)
                        st = tt.pop(tk, None)
                        if st is not None:
                            stops[sys].append((pi, True, st["lx"], st["ly"], nx, ny,
                                               st["side"], max(st["staff"], staff)))
                        pmap.pop(tk, None)
                    # #148：跨小节 / 跨系统续接段也登记成 stop 事件
                    for typ, num, place in ties:
                        if typ != "stop":
                            continue
                        pit_p = pmap.pop(_tie_key(note, voice, num, staff), None)
                        if pit_p is None:
                            continue
                        crossed, o = pit_p
                        x1 = o["lx"]
                        if crossed > 0 and x1 >= nx:
                            x1 = _LEFT + _LABEL + col * _MEAS_W + 96 - _TIE_EDGE
                        stops[sys].append((pi, True, x1, o["ly"], nx, ny,
                                           o["side"], max(o["staff"], staff)))
                    for typ, num, place in ties:
                        if typ != "start":
                            continue
                        side = _slur_side(note, ny, sy, place)
                        tt[_tie_key(note, voice, num, staff)] = {
                            "side": side, "staff": staff, "lx": nx, "ly": ny,
                            "rel": ny - sy}
                    for typ, num, place in slurs:
                        if typ != "stop":
                            continue
                        st = sl.pop((voice, num), None)
                        if st is not None:
                            stops[sys].append((pi, False, st["lx"], st["ly"], nx, ny,
                                               st["side"], max(st["staff"], staff)))
                    for typ, num, place in slurs:
                        if typ != "start":
                            continue
                        side = _slur_side(note, ny, sy, place)
                        sl[(voice, num)] = {
                            "side": side, "staff": staff, "lx": nx, "ly": ny,
                            "rel": ny - sy}
            cols_here = min(BARS_PER_SYSTEM, max(0, len(measures) - sys * BARS_PER_SYSTEM))
            if cols_here > 0:
                edge_x = _LEFT + _LABEL + cols_here * _MEAS_W - _SLUR_EDGE
                for st in sl.values():
                    stops[sys].append((pi, False, st["lx"], st["ly"], edge_x, st["ly"],
                                       st["side"], st["staff"]))
                    st["lx"] = edge_x
                    st["rel"] = st["ly"] - (st["staff"] - 1) * g
                for k, st in tt.items():
                    stops[sys].append((pi, True, st["lx"], st["ly"], edge_x, st["ly"],
                                       st["side"], st["staff"]))
                    if sys * BARS_PER_SYSTEM + cols_here < systems * BARS_PER_SYSTEM:
                        o = dict(st)
                        o["lx"] = edge_x
                        slot = pend[pi][sys * BARS_PER_SYSTEM + cols_here]
                        prev = slot.get(k, (0, None))[0]
                        slot[k] = (prev + 1, o)
                    st["lx"] = edge_x
                    st["rel"] = st["ly"] - (st["staff"] - 1) * g
    # 2) buildArcRigs -> rigs[sys][pi][col][staff]
    rigs = [[[{} for _ in range(BARS_PER_SYSTEM)] for _ in parts]
            for _ in range(systems)]
    for sys in range(systems):
        for pi, tie, x1, y1, x2, y2, side, staff in stops[sys]:
            if staff < 1:
                continue
            xa, xb = min(x1, x2), max(x1, x2)
            for col in range(BARS_PER_SYSTEM):
                left = _LEFT + _LABEL + col * _MEAS_W
                right = left + _MEAS_W
                if xb < left - 2 or xa > right + 2:
                    continue
                rigs[sys][pi][col].setdefault(staff, []).append(
                    (tie, x1 - left, y1, x2 - left, y2, side))
    # 3) 逐小节逐音算 (push_up, push_down)
    out = {}
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            g = gaps[(sys, pi)] if gaps else _STAFF_GAP
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                staves, clef1 = state[pi][mi]
                total = _measure_ticks(meas)
                usable = _MEAS_W - 110
                pen, last_x = {}, {}
                notes = []
                for note in meas.findall("note"):
                    voice = _note_voice(note)
                    is_chord = note.find("chord") is not None
                    dur = _dur_text(note)
                    if is_chord:
                        nx = last_x.get(voice, 96)
                    else:
                        nx = 96 + int(pen.get(voice, 0) * usable / total)
                        pen[voice] = pen.get(voice, 0) + dur
                        last_x[voice] = nx
                    staff = _staff_of(note)
                    sy = (staff - 1) * g
                    rest = note.find("rest") is not None
                    if rest:
                        ty = note.findtext("type", "quarter") or "quarter"
                        ny_rel = {"whole": 18, "half": 16}.get(ty, 20)
                    else:
                        pit = note.find("pitch")
                        step = pit.findtext("step", "C") if pit is not None else "C"
                        octv = _int_child(pit, "octave", 4) if pit is not None else 4
                        dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
                        bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                        ny_rel = 40 - (dia - bottom) * (_LINE_STEP // 2)
                    notes.append({"note": note, "voice": voice, "chord": is_chord,
                                  "staff": staff, "rest": rest, "x": nx,
                                  "y": sy + ny_rel, "y_rel": ny_rel, "sy": sy,
                                  "type": note.findtext("type", "") or "",
                                  "beams": [(_attr_int(b, "number", 1),
                                             (b.text or "").strip())
                                            for b in note.findall("beam")
                                            if (b.text or "").strip()]})
                # 与 _up_ink 同一套 planBeams 口径求符干方向
                dirs, _ = _beam_dirs_tips(notes)
                pushes = []
                dxs = []
                for ni, r in enumerate(notes):
                    marks = _xml_articulations(r["note"])
                    ext = _artic_extent(marks) if (marks and not r["rest"]) else 0
                    if not ext:
                        pushes.append((0, 0))
                        dxs.append(0)
                        continue
                    dn = (dirs[ni] > 0) if ni in dirs else (r["y"] <= r["sy"] + 20)
                    side = -1 if dn else 1
                    # #159：跨谱表弧合并进视野（ev.y 已含 (staff-1)*gap 偏移，
                    # 纯拼接无需换算）——staff1 下挂延音线要被 staff2 音符
                    # 上方的演奏法看见（seed 50839）。
                    rr = [rig for stv in rigs[sys][pi][col].values()
                          for rig in stv]
                    dx, push = _art_push_for(rr, side, r["y"], marks, r["x"])
                    pushes.append((push, 0) if side < 0 else (0, push))
                    dxs.append(dx)
                out[(sys, pi, mi)] = pushes
                dx_map[(sys, pi, mi)] = dxs
    cache[key] = (xml_root, out)
    # #161：dx 按 key（含 gaps 内容）无条件缓存——绘制侧 dx 也要能取。
    _ART_DX_CACHE[key] = (xml_root, dx_map)
    return out


def _art_dx_by_note(xml_root, gaps=None):
    """#155：与 _art_push_by_note 同源的横向让位 dx（#149）。
    gaps=None 取预算口径（初始 _STAFF_GAP 规划），传 {(sys, pi): gap} 取
    该 gap 表规划弧线后的绘制口径（#161 第二遍起用）。"""
    _art_push_by_note(xml_root, gaps)
    key = (id(xml_root), 0 if gaps is None else tuple(sorted(gaps.items())))
    return _ART_DX_CACHE[key][1]


def _art_push_draw_by_note(xml_root):
    """#159：绘制侧外推量镜像——按最终谱表间距规划弧线（与 C++ drawRigs
    同口径）。谱表间距被歌词/弧线避让撑大后，staff>=2 的弧线真实 y 随
    (staff-1)*gap 下移，演奏法与弧面的碰撞关系以最终位置为准；预算期
    （初始 gap）只服务块高/间距，落位判据 (#158) 必须用这一份。"""
    gaps = {}
    _, gtab, _, _, _ = _lyric_layout(xml_root)
    for sys in range(len(gtab)):
        for pi in range(len(gtab[sys])):
            gaps[(sys, pi)] = gtab[sys][pi]
    return _art_push_by_note(xml_root, gaps)


def _arc_down_ink(xml_root):
    """向下弧线最低墨迹镜像（#143，v1.331.0）：与 staff_svg.cpp 的
    preArcs + arcDownDepth 同口径。用默认谱表间距（_STAFF_GAP）规划一次
    弧线，只收 side>0（弧在谱表下方）的 stop 段与行末续接段；最低点上界取
    「两端较低者 + GAP + ARCH//2」（延音线 21、连音线 28），换算到弧所属
    谱表（两端取较低谱表）相对顶线的量。返回 {(sys, part_idx, staff): bottom}。
    """
    parts = xml_root.findall("part")
    if not parts:
        return {}
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    state = _clef_state_by_part(xml_root)
    gap = _STAFF_GAP
    out = {}
    open_sl = [dict() for _ in parts]
    open_t = [dict() for _ in parts]
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            sl, tt = open_sl[pi], open_t[pi]
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                staves, clef1 = state[pi][mi]
                x0 = _LEFT + _LABEL + col * _MEAS_W
                total = _measure_ticks(meas)
                usable = _MEAS_W - 110
                pen, last_x = {}, {}
                for note in meas.findall("note"):
                    voice = _note_voice(note)
                    is_chord = note.find("chord") is not None
                    try:
                        dur = int(note.findtext("duration", "0") or 0)
                    except ValueError:
                        dur = 0
                    if is_chord:
                        nx = last_x.get(voice, x0 + 96)
                    else:
                        nx = x0 + 96 + int(pen.get(voice, 0) * usable / total)
                        pen[voice] = pen.get(voice, 0) + dur
                        last_x[voice] = nx
                    stel = note.find("staff")
                    staff = int(stel.text) if stel is not None and stel.text else 1
                    if staff < 1:
                        staff = 1
                    if note.find("rest") is not None:
                        ty = note.findtext("type", "quarter") or "quarter"
                        ny_rel = {"whole": 18, "half": 16}.get(ty, 20)
                    else:
                        pit = note.find("pitch")
                        step = pit.findtext("step", "C") if pit is not None else "C"
                        try:
                            octv = int(pit.findtext("octave", "4") or 4) if pit is not None else 4
                        except ValueError:
                            octv = 4
                        dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
                        bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                        ny_rel = 40 - (dia - bottom) * (_LINE_STEP // 2)

                    def mark(st1, rel1, st2, rel2, depth):
                        s_lo = max(st1, st2)
                        top = max((st1 - 1) * gap + rel1,
                                  (st2 - 1) * gap + rel2)
                        bot = top + depth - (s_lo - 1) * gap
                        k = (sys, pi, s_lo)
                        if k not in out or bot > out[k]:
                            out[k] = bot

                    # 延音线：先 stop 再 start（与 planArcs 同序）
                    for typ, num, place in _tie_events(note):
                        if typ == "stop":
                            st = tt.pop(_tie_key(note, voice, num, staff), None)
                            if st is not None and st["side"] > 0:
                                mark(st["staff"], st["rel"], staff, ny_rel,
                                     _TIE_GAP + _TIE_ARCH // 2)
                    for typ, num, place in _tie_events(note):
                        if typ == "start":
                            tt[_tie_key(note, voice, num, staff)] = {
                                "side": _slur_side(note, ny_rel, 0, place),
                                "staff": staff, "rel": ny_rel,
                            }
                    # 连音线：先 stop 再 start
                    for typ, num, place in _slur_events(note):
                        if typ == "stop":
                            st = sl.pop((voice, num), None)
                            if st is not None and st["side"] > 0:
                                mark(st["staff"], st["rel"], staff, ny_rel,
                                     _SLUR_GAP + _SLUR_ARCH // 2)
                    for typ, num, place in _slur_events(note):
                        if typ == "start":
                            sl[(voice, num)] = {
                                "side": _slur_side(note, ny_rel, 0, place),
                                "staff": staff, "rel": ny_rel,
                            }
            cols_here = min(BARS_PER_SYSTEM,
                            max(0, len(measures) - sys * BARS_PER_SYSTEM))
            if cols_here > 0:
                for st in tt.values():
                    if st["side"] > 0:
                        k = (sys, pi, st["staff"])
                        bot = st["rel"] + _TIE_GAP + _TIE_ARCH // 2
                        if k not in out or bot > out[k]:
                            out[k] = bot
                for st in sl.values():
                    if st["side"] > 0:
                        k = (sys, pi, st["staff"])
                        bot = st["rel"] + _SLUR_GAP + _SLUR_ARCH // 2
                        if k not in out or bot > out[k]:
                            out[k] = bot
    return out


def _lyric_layout(xml_root):
    """歌词基线避让镜像（#132，v1.320.0）：与 staff_svg.cpp 的
    staffLowestInk / maxLyricRows / render 预排同口径——按系统×声部×谱表
    求最低墨迹（符头 +5、下方加线 +1、朝下符干末端 +1，含连梁统一后的梁线），
    歌词基线整体下移 max(0, lowest + 3 + 12 - 62)，必要时局部撑开谱表间距
    与块高。返回 (drop, gap, part_h, block_h, block_start)。
    """
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    state = _clef_state_by_part(xml_root)
    gap = [[_STAFF_GAP] * len(parts) for _ in range(systems)]
    part_h = [[_PART_H] * len(parts) for _ in range(systems)]
    drop = {}
    # #161：这个名字只给「本谱表下方弧线的最低墨迹」用（dict of dict）；
    # 下方跨声部块会把 arc_down 重赋值成 part 级列表，第一版共用一名时
    # 收敛循环第二遍会在这里撞 list.items()（seed 51398）。
    arc_down_low = {}
    for (asys, api, ast), abot in _arc_down_ink(xml_root).items():
        arc_down_low.setdefault((asys, api), {})[ast] = abot
    art_push = _art_push_by_note(xml_root)
    art_dx = _art_dx_by_note(xml_root)
    arc_up_staff = _arc_up_by_staff(xml_root)
    down_arts = {}
    # #161：gap 被撑大后弧线随 (staff-1)*gap 下移，跨谱表 rig 与演奏法
    # 记号的碰撞关系跟着变（seed 51398：预算期 staff1 的弧贴着 staff2 的
    # accent 走横移让位、纵推 0；绘制期弧已远离，同谱表 tie 让 accent 纵推
    # 12 落进上一谱表歌词带）。与 staff_svg.cpp 的 solveBands 同构：第一遍
    # 按预算外推量解布局，之后每遍按当前 gap 重取绘制侧外推量再解，gap
    # 不再变化即收口（max 语义下只增不减，通常一两遍收敛）。
    for _pass in range(4):
        if _pass:
            gaps_now = {(s, p): gap[s][p]
                        for s in range(systems) for p in range(len(parts))}
            art_push = _art_push_by_note(xml_root, gaps_now)
            art_dx = _art_dx_by_note(xml_root, gaps_now)
        down_arts = {}
        gap_before = [row[:] for row in gap]
        for sys in range(systems):
            for pi, part in enumerate(parts):
                measures = part.findall("measure")
                lowest, rows = {}, {}
                for mi in range(sys * BARS_PER_SYSTEM,
                                min(len(measures), (sys + 1) * BARS_PER_SYSTEM)):
                    meas = measures[mi]
                    staves, clef1 = state[pi][mi]
                    total = _measure_ticks(meas)
                    usable = _MEAS_W - 110
                    pen, last_x = {}, {}
                    notes = []
                    for note in meas.findall("note"):
                        voice = _note_voice(note)
                        is_chord = note.find("chord") is not None
                        dur = _dur_text(note)
                        if is_chord:
                            nx = last_x.get(voice, 96)
                        else:
                            nx = 96 + int(pen.get(voice, 0) * usable / total)
                            pen[voice] = pen.get(voice, 0) + dur
                            last_x[voice] = nx
                        staff = _staff_of(note)
                        rest = note.find("rest") is not None
                        if rest:
                            ty = note.findtext("type", "quarter") or "quarter"
                            ny = {"whole": 18, "half": 16}.get(ty, 20)
                        else:
                            pit = note.find("pitch")
                            step = pit.findtext("step", "C") if pit is not None else "C"
                            octv = _int_child(pit, "octave", 4) if pit is not None else 4
                            dia = octv * 7 + _STEP_INDEX.get(step or "C", 0)
                            bottom = 18 if (clef1 == "F" or (staves > 1 and staff == 2)) else 30
                            ny = 40 - (dia - bottom) * (_LINE_STEP // 2)
                        beams = []
                        for b in note.findall("beam"):
                            try:
                                num = int(b.get("number") or 1)
                            except ValueError:
                                num = 1
                            st = (b.text or "").strip()
                            if st:
                                beams.append((num, st))
                        notes.append({"note": note, "voice": voice, "chord": is_chord,
                                      "staff": staff, "rest": rest, "x": nx, "y": ny,
                                      "type": note.findtext("type", "") or "",
                                      "beams": beams})
                    # 连梁方向与符干末端（与 planBeams 同口径，仅取 dir / tipY）
                    dirs, tips = {}, {}
                    ev = [i for i, r in enumerate(notes)
                          if not r["chord"] and r["beams"]]
                    e = 0
                    while e < len(ev):
                        a = ev[e]
                        if _beam_state(notes[a], 1) != "begin":
                            e += 1
                            continue
                        grp = [a]
                        j = e + 1
                        gv, gst = notes[a]["voice"], notes[a]["staff"]
                        while j < len(ev):
                            k = ev[j]
                            if notes[k]["voice"] != gv or notes[k]["staff"] != gst:
                                break
                            grp.append(k)
                            if _beam_state(notes[k], 1) == "end":
                                j += 1
                                break
                            j += 1
                        e = j
                        mid = 20
                        best, bestd = 0, abs(notes[grp[0]]["y"] - mid)
                        for t in range(1, len(grp)):
                            d = abs(notes[grp[t]]["y"] - mid)
                            if d > bestd:
                                bestd, best = d, t
                        down = notes[grp[best]]["y"] <= mid

                        def stem_x(t):
                            return notes[grp[t]]["x"] + (6 if down else -6)

                        tips0 = [notes[k]["y"] + (_BEAM_STEM if down else -_BEAM_STEM)
                                 for k in grp]
                        x_first, x_last = stem_x(0), stem_x(len(grp) - 1)
                        span = x_last - x_first

                        def raw(x):
                            if span <= 0:
                                return tips0[0]
                            return tips0[0] + _tdiv((tips0[-1] - tips0[0]) * (x - x_first), span)

                        shift = 0
                        for t in range(len(grp)):
                            x = stem_x(t)
                            need = ((notes[grp[t]]["y"] + _BEAM_STEM) - raw(x) if down
                                    else raw(x) - (notes[grp[t]]["y"] - _BEAM_STEM))
                            if need > shift:
                                shift = need

                        def base(x):
                            return raw(x) + (shift if down else -shift)

                        for t, k in enumerate(grp):
                            dirs[k] = 1 if down else -1
                            tips[k] = base(stem_x(t))
                    ap_map = art_push.get((sys, pi, mi), ())
                    for ni, r in enumerate(notes):
                        st = r["staff"]
                        ny = r["y"]
                        bot = 0
                        if not r["rest"]:
                            bot = max(bot, ny + 5)
                            if ny >= 50:
                                bot = max(bot, 50 + ((ny - 50) // _LINE_STEP) * _LINE_STEP + 1)
                            dn = (dirs[ni] > 0) if ni in dirs else (ny <= 20)
                            if r["type"] != "whole":
                                tip = tips[ni] if ni in tips else ny + (_BEAM_STEM if dn else -_BEAM_STEM)
                                if dn:
                                    bot = max(bot, tip + 1)
                            # 演奏法记号落符头下方（符干朝上）时计入向下墨迹（#142/#147）
                            if not dn:
                                marks = _xml_articulations(r["note"])
                                if marks:
                                    ap = ap_map[ni][1] if ni < len(ap_map) else 0
                                    bot = max(bot, ny + _ART_GAP + ap +
                                              _artic_extent(marks))
                                    # #155：与绘制同源的记号精确盒（含横向让位 dx），
                                    # 供「下一谱表上方弧线 vs 本谱表下方记号」避让。
                                    mleft0 = _LEFT + _LABEL + (mi % BARS_PER_SYSTEM) * _MEAS_W
                                    dx = art_dx.get((sys, pi, mi), ())[ni] if ni < len(art_dx.get((sys, pi, mi), ())) else 0
                                    ay0 = ny + _ART_GAP + ap
                                    for bx1, bx2, _by1, by2 in _art_boxes(marks, mleft0 + r["x"], dx):
                                        down_arts.setdefault((sys, pi, mi), []).append(
                                            (bx1, bx2, ay0 + by2, st))
                        lowest[st] = max(lowest.get(st, 0), bot)
                    # 歌词视觉行数（#150）：与 staff_svg.cpp 的 lyricVisualRows 同口径——
                    # 多段词按 number 分行之外，超宽同行避让 / 换行（placeLyric 的 shift）
                    # 产生的额外视觉行也要计入 rows，否则 gap 与块高会比产品少算行数。
                    mleft = _LEFT + _LABEL + (mi % BARS_PER_SYSTEM) * _MEAS_W
                    for _bx1, _bx2, _row, _bst in _lyric_boxes(meas, mleft):
                        rows[_bst] = max(rows.get(_bst, 0), _row + 1)
                for ast, abot in arc_down_low.get((sys, pi), {}).items():
                    lowest[ast] = max(lowest.get(ast, 0), abot)
                # 本系统本 part 的谱表数取所有小节的 staves（#138/#150）：不能用
                # max_staves（有歌词的谱表里最大编号），外部 LRC 或换行多段词全挂
                # 在第一谱表时 max_staves=1，向下撑 gap 与跨谱表避让都会整段跳过。
                staff_count = 1
                for mi in range(sys * BARS_PER_SYSTEM,
                                min(len(measures), (sys + 1) * BARS_PER_SYSTEM)):
                    staff_count = max(staff_count, state[pi][mi][0])
                max_staves = max([1] + list(rows.keys()))
                for st in range(1, max_staves + 1):
                    if rows.get(st, 0) <= 0:
                        drop[(sys, pi, st)] = 0
                        continue
                    d = max(0, lowest.get(st, 0) + _LYRIC_CLEAR +
                            _LYRIC_INK_TOP - _LYRIC_BASE)
                    drop[(sys, pi, st)] = d
                    if st < staff_count:
                        rb = _LYRIC_BASE + d + (rows[st] - 1) * _LYRIC_ROW_STEP + _LYRIC_INK_BOT
                        gap[sys][pi] = max(gap[sys][pi], rb + 4)
                # 跨谱表避让（#138，v1.326.0）：上一行谱表的歌词带 vs 下一行谱表
                # 向上越出顶线的墨迹，与 staff_svg.cpp 的 render 预排同口径——
                # 只在 x 区间有交叠且当前 gap 下真的被压住时才撑。
                for st in range(1, staff_count):
                    if rows.get(st, 0) <= 0:
                        continue
                    for mi in range(sys * BARS_PER_SYSTEM,
                                    min(len(measures), (sys + 1) * BARS_PER_SYSTEM)):
                        meas = measures[mi]
                        staves, clef1 = state[pi][mi]
                        if staves <= st:
                            continue
                        up = _up_ink(meas, staves, clef1, st + 1,
                                     art_push.get((sys, pi, mi), ()))
                        mleft = _LEFT + _LABEL + (mi % BARS_PER_SYSTEM) * _MEAS_W
                        if up:
                            for (bx1, bx2, _row, bst) in _lyric_boxes(meas, mleft):
                                if bst != st:
                                    continue
                                lx1, lx2 = bx1 - mleft, bx2 - mleft
                                # #151：按本字盒自己的视觉行算带底（旧版拿本谱表末行
                                # rows[st]-1 一刀切，让 50005 的 row-0 字盒被多顶 14px）。
                                box_band = (_LYRIC_BASE + drop.get((sys, pi, st), 0) +
                                            _row * _LYRIC_ROW_STEP + _LYRIC_INK_BOT)
                                for (ix1, ix2, itop) in up:
                                    if lx1 >= ix2 or lx2 <= ix1:
                                        continue
                                    if box_band + _LYRIC_CLEAR <= gap[sys][pi] + itop:
                                        continue
                                    gap[sys][pi] = max(gap[sys][pi],
                                                       box_band + _LYRIC_CLEAR - itop)
                        # #155：下一谱表越过顶线的上方弧线也可能钻进上一谱表歌词带，
                        # 判据为字盒与弧面零相交（闭区间），故留 1px 净空。
                        for ix1, ix2, itop in arc_up_staff.get((sys, pi, st + 1), ()):
                            if ix2 < mleft or ix1 > mleft + _MEAS_W:
                                continue
                            for (bx1, bx2, _row, bst) in _lyric_boxes(meas, mleft):
                                # #157：弧面闭区间零相交，端点相接也算压住。
                                if bst != st or bx1 > ix2 or bx2 < ix1:
                                    continue
                                box_band = (_LYRIC_BASE + drop.get((sys, pi, st), 0) +
                                            _row * _LYRIC_ROW_STEP + _LYRIC_INK_BOT)
                                need = box_band + 1 - itop
                                if need > gap[sys][pi]:
                                    gap[sys][pi] = need
                # #155：下一谱表越过顶线的上方弧线也不得压住上一谱表符头下方的
                # 演奏法记号（seed 50104），与 staff_svg.cpp 同口径逐对判 x 交叠。
                for st in range(1, staff_count):
                    local = arc_up_staff.get((sys, pi, st + 1), ())
                    if not local:
                        continue
                    for mi in range(sys * BARS_PER_SYSTEM,
                                    min(len(measures), (sys + 1) * BARS_PER_SYSTEM)):
                        mleft = _LEFT + _LABEL + (mi % BARS_PER_SYSTEM) * _MEAS_W
                        arcs = [a for a in local
                                if a[1] >= mleft and a[0] <= mleft + _MEAS_W]
                        if not arcs:
                            continue
                        for bx1, bx2, bbot, bst in down_arts.get((sys, pi, mi), ()):
                            if bst != st:
                                continue
                            for ix1, ix2, itop in arcs:
                                # #157：弧面闭区间零相交，端点相接也算压住。
                                if bx1 > ix2 or bx2 < ix1:
                                    continue
                                need = bbot + 1 - itop
                                if need > gap[sys][pi]:
                                    gap[sys][pi] = need
                # 块高必须兜住最底下一行谱表的墨迹（#139，v1.327.0）：与
                # staff_svg.cpp 同口径——按 staff_count 与底部谱表真实下沿
                # （最低墨迹、有歌词时取歌词带下沿的较大者）算一次，取 max
                # 保留默认 _PART_H 的余量。
                bottom_ext = lowest.get(staff_count, 0)
                if rows.get(staff_count, 0) > 0:
                    rb = (_LYRIC_BASE + drop.get((sys, pi, staff_count), 0) +
                          (rows[staff_count] - 1) * _LYRIC_ROW_STEP + _LYRIC_INK_BOT)
                    bottom_ext = max(bottom_ext, rb)
                part_h[sys][pi] = max(
                    part_h[sys][pi],
                    20 + (staff_count - 1) * gap[sys][pi] + bottom_ext + 4)
        # 跨声部避让（#151，v1.339.0）：与 staff_svg.cpp 的跨声部预排同口径——
        # 上一 part 的歌词带不得压住下一 part 顶谱表向上伸出的墨迹（符头 / 加线 /
        # 朝上符干 / 演奏法 / 上方弧线）。#138 只管同一 part 内的相邻谱表；
        # part 与 part 之间此前只有 part_h 的固定算式。逐对 x 交叠才撑，撑法是把
        # 上一 part 的块高提到 need，下一 part 及其后整体下移。
        if len(parts) > 1:
            arc_up = _arc_up_by_part(xml_root, gap)
            for sys in range(systems):
                for pi in range(1, len(parts)):
                    nmeas = parts[pi].findall("measure")
                    pmeas = parts[pi - 1].findall("measure")
                    gap_prev = gap[sys][pi - 1]
                    gap_next = gap[sys][pi]
                    up = []
                    for col in range(BARS_PER_SYSTEM):
                        mi = sys * BARS_PER_SYSTEM + col
                        if mi >= len(nmeas):
                            continue
                        meas = nmeas[mi]
                        staves, clef1 = state[pi][mi]
                        mleft = _LEFT + _LABEL + col * _MEAS_W
                        for st in range(1, staves + 1):
                            for ux1, ux2, utop in _up_ink(
                                    meas, staves, clef1, st,
                                    art_push.get((sys, pi, mi), ())):
                                up.append((mleft + ux1, mleft + ux2,
                                           (st - 1) * gap_next + utop))
                    up.extend(arc_up.get((sys, pi), ()))
                    if not up:
                        continue
                    for col in range(BARS_PER_SYSTEM):
                        mi = sys * BARS_PER_SYSTEM + col
                        if mi >= len(pmeas):
                            continue
                        meas = pmeas[mi]
                        mleft = _LEFT + _LABEL + col * _MEAS_W
                        for bx1, bx2, brow, bst in _lyric_boxes(meas, mleft):
                            band = ((bst - 1) * gap_prev + _LYRIC_BASE +
                                    drop.get((sys, pi - 1, bst), 0) +
                                    brow * _LYRIC_ROW_STEP + _LYRIC_INK_BOT)
                            for ix1, ix2, itop in up:
                                # #157：弧面闭区间零相交，端点相接也算压住。
                                if bx1 > ix2 or bx2 < ix1:
                                    continue
                                need = band + _LYRIC_CLEAR - itop
                                if need > part_h[sys][pi - 1]:
                                    part_h[sys][pi - 1] = need
        # 跨声部注记避让（#154，v1.341.0）：与 staff_svg.cpp 同口径——下一 part
        # 的注记带不得压住上一 part 底部谱表向下伸出的墨迹（符头 / 下加线 /
        # 朝下符干 / 演奏法）。#151 管的是反向（上一 part 歌词 vs 下一 part 向上
        # 墨迹），逐对 x 交叠才撑，撑法是把上一 part 块高提到 need。
        if len(parts) > 1:
            _sys_top_ink_impl(xml_root, gap, systems)
            _lh = _LIFT_BY_PART_CACHE.get(id(xml_root))
            lift_by_part = _lh[1] if _lh is not None and _lh[0] is xml_root else {}
            arc_down = _arc_up_by_part(xml_root, gap, downward=True)
            ann_clear = _LYRIC_CLEAR
            for sys in range(systems):
                for pi in range(1, len(parts)):
                    pmeas = parts[pi - 1].findall("measure")
                    nmeas = parts[pi].findall("measure")
                    gap_prev = gap[sys][pi - 1]
                    lift = lift_by_part.get((sys, pi), 0)
                    # 按系统聚合上一 part 的向下墨迹与弧线：跨小节的延音线 stop
                    # 落在后一小节，按列配对会漏掉前一小节的注记（seed 50116）。
                    down = []
                    for col in range(BARS_PER_SYSTEM):
                        mi = sys * BARS_PER_SYSTEM + col
                        if mi < len(pmeas):
                            pst, pclef = state[pi - 1][mi]
                            mleft = _LEFT + _LABEL + col * _MEAS_W
                            for st in range(1, pst + 1):
                                for x1, x2, bot in _down_ink(
                                        pmeas[mi], pst, pclef, st,
                                        art_push.get((sys, pi - 1, mi), ())):
                                    down.append((mleft + x1, mleft + x2,
                                                 (st - 1) * gap_prev + bot))
                    down.extend(arc_down.get((sys, pi - 1), ()))
                    if not down:
                        continue
                    for col in range(BARS_PER_SYSTEM):
                        mi = sys * BARS_PER_SYSTEM + col
                        if mi >= len(nmeas):
                            continue
                        mleft = _LEFT + _LABEL + col * _MEAS_W
                        places, _ = _layout_measure(nmeas[mi])
                        for pl in places:
                            if pl["row"] < 0:
                                continue
                            ax1 = mleft + pl["xrel"]
                            ax2 = ax1 + pl["width"]
                            ann_top = -_ANN_BASE - pl["row"] * _ANN_ROW_STEP - 9 - lift
                            for ix1, ix2, bot in down:
                                if ax1 > ix2 or ax2 < ix1:
                                    continue
                                need = bot + ann_clear - ann_top
                                if need > part_h[sys][pi - 1]:
                                    part_h[sys][pi - 1] = need
        # 跨声部避让（#159，v1.346.0）：与 staff_svg.cpp 同口径——上一 part 底部
        # 伸出的墨迹（符头 / 加线 / 符干 / 演奏法 / 向下弧线）不得压住下一 part
        # 顶谱表向上伸出的墨迹（符头 / 加线 / 朝上符干 / 演奏法 / 上方弧线）。
        # #151 只管上一 part 的歌词带、#154 只管下一 part 的注记带——seed 50992
        # 的 part0 staff2 accent 压住 part1 staff1 和弦上挂延音线，两侧都没人管
        # （演奏法上方是本 part 自己的符头、纵向推不动，只有撑开 part 边界）。
        # 逐对 x 交叠才撑，撑法是把上一 part 块高提到 need。
        if len(parts) > 1:
            for sys in range(systems):
                for pi in range(1, len(parts)):
                    nmeas = parts[pi].findall("measure")
                    pmeas = parts[pi - 1].findall("measure")
                    gap_prev = gap[sys][pi - 1]
                    gap_next = gap[sys][pi]
                    up = []
                    for col in range(BARS_PER_SYSTEM):
                        mi = sys * BARS_PER_SYSTEM + col
                        if mi >= len(nmeas):
                            continue
                        meas = nmeas[mi]
                        staves, clef1 = state[pi][mi]
                        mleft = _LEFT + _LABEL + col * _MEAS_W
                        for st in range(1, staves + 1):
                            for ux1, ux2, utop in _up_ink(
                                    meas, staves, clef1, st,
                                    art_push.get((sys, pi, mi), ())):
                                up.append((mleft + ux1, mleft + ux2,
                                           (st - 1) * gap_next + utop))
                    up.extend(arc_up.get((sys, pi), ()))
                    if not up:
                        continue
                    down = []
                    for col in range(BARS_PER_SYSTEM):
                        mi = sys * BARS_PER_SYSTEM + col
                        if mi < len(pmeas):
                            pst, pclef = state[pi - 1][mi]
                            mleft = _LEFT + _LABEL + col * _MEAS_W
                            for st in range(1, pst + 1):
                                for x1, x2, bot in _down_ink(
                                        pmeas[mi], pst, pclef, st,
                                        art_push.get((sys, pi - 1, mi), ())):
                                    down.append((mleft + x1, mleft + x2,
                                                 (st - 1) * gap_prev + bot))
                    down.extend(arc_down.get((sys, pi - 1), ()))
                    for ix1, ix2, itop in up:
                        for dx1, dx2, dbot in down:
                            # #157：闭区间口径，端点相接也算压住。
                            if dx1 > ix2 or dx2 < ix1:
                                continue
                            need = dbot + _LYRIC_CLEAR - itop
                            if need > part_h[sys][pi - 1]:
                                part_h[sys][pi - 1] = need
        # gap 不再变化即收口：此时外推量与最终 gap 同源，布局与画笔一致。
        if gap == gap_before:
            break
    block_h = [sum(part_h[sys]) + _SYS_GAP for sys in range(systems)]
    block_start = [0] * systems
    for sys in range(1, systems):
        block_start[sys] = block_start[sys - 1] + block_h[sys - 1]
    return drop, gap, part_h, block_h, block_start


def _expected_lyrics(xml_root):
    """按渲染顺序（谱行 → part → 行内小节 → 音）还原每个歌词元素：
    dict(x, y, verse, row, text, group)。文字在符头下方偏左 6px（x-6），
    <extend/> 独占的延音补位画「—」偏左 4px（x-4）；第一行基线 staffY+62，
    多段 <lyric> 按 number 在本小节首次出现的顺序分行、每行下移 14px。"""
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    shift = _sys_extra(xml_root)
    drop, gap, part_h, block_h, block_start = _lyric_layout(xml_root)
    out = []
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            part_off = sum(part_h[sys][:pi])
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + part_off + 20
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                x0 = _LEFT + _LABEL + col * _MEAS_W
                total = _measure_ticks(meas)
                usable = _MEAS_W - 110
                pen, last_x = {}, {}
                verse_row = {}
                ranges = {}
                for note in meas.findall("note"):
                    vnode = note.find("voice")
                    if vnode is None:
                        voice = 1
                    else:
                        try:
                            voice = int(vnode.text) if vnode.text else 0
                        except ValueError:
                            voice = 0
                    dur = _dur_text(note)
                    if note.find("chord") is not None:
                        nx = last_x.get(voice, x0 + 96)
                    else:
                        nx = x0 + 96 + (pen.get(voice, 0) * usable) // total
                        pen[voice] = pen.get(voice, 0) + dur
                        last_x[voice] = nx
                    staff = _staff_of(note)
                    sy = y_top + (staff - 1) * gap[sys][pi]
                    for ly in note.findall("lyric"):
                        txt = ly.findtext("text") or ""
                        ext = ly.find("extend") is not None
                        if not txt and not ext:
                            continue
                        num = _attr_int(ly, "number", 1)
                        vr = verse_row.setdefault(staff, {})
                        if num not in vr:
                            vr[num] = len(vr)
                        row0 = vr[num]
                        shown = _fold_svg_text(txt if txt else "—")
                        lx0 = nx - (6 if txt else 4)
                        right = x0 + _MEAS_W - 2
                        max_left = right - _lyric_max_width()
                        placed = None
                        for ovf in range(33):
                            r = row0 + ovf
                            # 避让容器按 (staff, row) 键（#135，v1.323.0）：
                            # 大谱表两行歌词 y 不同，不共用一个 row 容器。
                            got = _place_lyric(shown, ext, lx0, right,
                                               max_left, ranges.get((staff, r), []))
                            if got is not None:
                                placed = (r, got[0], got[1])
                                break
                        if placed is None:
                            placed = (row0, lx0, "")
                        row, lx, shown = placed
                        y = sy + _LYRIC_BASE + drop[(sys, pi, staff)] + row * _LYRIC_ROW_STEP
                        ranges.setdefault((staff, row), []).append(
                            (lx, lx + _display_width(shown)))
                        out.append(dict(
                            x=lx, y=y, verse=num, row=row, staff=staff,
                            text=shown, group=(sys, pi, mi), left=lx, raw=shown))
    return out


def lyric_position_errors(xml_root, svg_root):
    """歌词落位判据（#125，v1.313.0）：每条歌词必须挂在对应音符正下方，
    核对坐标、文字、data-verse / data-row 与文档顺序（多一段分一行）。"""
    exp = _expected_lyrics(xml_root)
    got = [el for el in svg_root.iter()
           if (el.get("class") or "") == "lyric"]
    errs = []
    for i in range(max(len(exp), len(got))):
        if i >= len(exp):
            errs.append(("多出的歌词", (got[i].get("x"), got[i].get("y")),
                         got[i].text or ""))
            continue
        if i >= len(got):
            errs.append(("第 %d 条歌词漏画" % (i + 1), exp[i]["text"],
                         exp[i]["x"]))
            continue
        e, el = exp[i], got[i]
        if el.get("x") != str(e["x"]) or el.get("y") != str(e["y"]):
            errs.append(("第 %d 条歌词坐标" % (i + 1), (e["x"], e["y"]),
                         (el.get("x"), el.get("y"))))
        if (el.text or "") != e["text"]:
            errs.append(("第 %d 条歌词文字" % (i + 1), e["text"], el.text or ""))
        if el.get("data-verse") != str(e["verse"]):
            errs.append(("第 %d 条歌词 data-verse" % (i + 1), e["verse"],
                         el.get("data-verse")))
        if el.get("data-row") != str(e["row"]):
            errs.append(("第 %d 条歌词 data-row" % (i + 1), e["row"],
                         el.get("data-row")))
    # 独立尺子（#130）：不靠期望自证，按 SVG 实际画出的 x 与文字宽度核小节
    # 右边界（旧版长音节一路画到小节外）；同一小节同一行相邻歌词不得叠字。
    by_row = {}
    for i, el in enumerate(got):
        if i >= len(exp):
            break
        e = exp[i]
        try:
            x = int(el.get("x"))
        except (TypeError, ValueError):
            continue
        w = _display_width(_fold_svg_text(el.text or ""))
        x0 = _LEFT + _LABEL + (e["group"][2] % 4) * _MEAS_W
        if x + w > x0 + _MEAS_W - 2:
            errs.append(("歌词越过小节右边界", el.text or "",
                         x + w - (x0 + _MEAS_W - 2)))
        # 分组带 staff（#135）：大谱表两行歌词 y 不同，不是「同行」。
        by_row.setdefault((e["group"], e.get("staff", 1), el.get("data-row")),
                          []).append((x, w, el.text or ""))
    for items in by_row.values():
        # 按 x 排序再比相邻：同一视觉行里可能有多声部，文档顺序不保证 x 递增
        # （#135：第二声部的词从左边重新开始，直接按文档顺序比会把「不相叠」
        # 的邻居也报成叠字）。
        for a, b in zip(sorted(items, key=lambda t: t[0]),
                        sorted(items, key=lambda t: t[0])[1:]):
            if b[0] < a[0] + a[1]:
                errs.append(("同行歌词叠字", (a[2], a[0], a[1]), (b[2], b[0])))
    errs.extend(lyric_collision_errors(svg_root))
    return errs


def lyric_collision_errors(svg_root):
    """歌词与符头/加线/符干的几何碰撞（#132，v1.320.0）：独立于基线期望，
    直接从 SVG 实际画出的墨迹盒核——歌词 13px 字顶约 -12、底约 +2；
    符头 ±5、加线 ±1、符干描边 ±1。横向与纵向都重叠即报红。"""
    shapes = [el for el in svg_root.iter()
              if (el.get("class") or "") in ("notehead", "ledger", "stem",
                                             "artic")]
    errs = []
    for el in svg_root.iter():
        if (el.get("class") or "") != "lyric":
            continue
        try:
            x0, y0 = int(el.get("x")), int(el.get("y"))
        except (TypeError, ValueError):
            continue
        w = _display_width(_fold_svg_text(el.text or ""))
        if w <= 0:
            continue
        box = (x0, x0 + w, y0 - _LYRIC_INK_TOP, y0 + _LYRIC_INK_BOT)
        for e in shapes:
            cl = e.get("class")
            try:
                if cl == "artic":
                    eb = _svg_artic_box(e)
                    if eb is None:
                        continue
                elif cl == "notehead":
                    cx, cy = float(e.get("cx")), float(e.get("cy"))
                    eb = (cx - 6, cx + 6, cy - 5, cy + 5)
                elif cl == "ledger":
                    yy = float(e.get("y1"))
                    eb = (float(e.get("x1")), float(e.get("x2")), yy - 1, yy + 1)
                else:
                    y1, y2 = float(e.get("y1")), float(e.get("y2"))
                    eb = (float(e.get("x1")) - 1, float(e.get("x2")) + 1,
                          min(y1, y2) - 1, max(y1, y2) + 1)
            except (TypeError, ValueError):
                continue  # 轻壳自测不写坐标，无法核几何
            if (max(box[0], eb[0]) < min(box[1], eb[1]) and
                    max(box[2], eb[2]) < min(box[3], eb[3])):
                errs.append(("歌词压住" + cl, el.text or "", (x0, y0), eb))
    return errs


def lyric_arc_errors(svg_root):
    """歌词与延音线 / 连音线不得相交（#143，v1.331.0）：独立几何尺子，从
    SVG 实际画出的歌词字盒（纵向 y-12..y+2）与弧线 80 点贝塞尔采样核，
    不读实现里的 drop 或弧线下沿公式。轻壳无坐标时返回 []。"""
    lyrs, arcs = [], []
    positioned = 0
    for el in svg_root.iter():
        cl = el.get("class") or ""
        if cl == "lyric":
            try:
                x0, y0 = float(el.get("x")), float(el.get("y"))
            except (TypeError, ValueError):
                continue
            w = _display_width(_fold_svg_text(el.text or ""))
            if w <= 0:
                continue
            lyrs.append((el.text or "", (x0, x0 + w, y0 - _LYRIC_INK_TOP,
                                         y0 + _LYRIC_INK_BOT)))
            positioned += 1
        elif cl in ("slur", "tie"):
            import re
            m = re.fullmatch(
                r"M(-?\d+) (-?\d+) Q(-?\d+) (-?\d+) (-?\d+) (-?\d+)",
                (el.get("d") or "").strip())
            if m is None:
                continue
            v = [float(z) for z in m.groups()]
            pts = []
            for i in range(81):
                t = i / 80
                u = 1 - t
                pts.append((u * u * v[0] + 2 * u * t * v[2] + t * t * v[4],
                            u * u * v[1] + 2 * u * t * v[3] + t * t * v[5]))
            arcs.append((cl, el.get("d", ""), pts))
            positioned += 1
    if positioned == 0:
        return []
    errs = []
    for txt, b in lyrs:
        for acl, d, pts in arcs:
            for x, y in pts:
                if b[0] <= x <= b[1] and b[2] <= y <= b[3]:
                    errs.append(("歌词压住" + acl, txt, b, (x, y, d)))
                    break
    return errs



def system_block_errors(xml_root, svg_root):
    """系统块高必须兜住本系统的全部墨迹（#139，v1.327.0）。

    背景：#138 为「上一行歌词带 vs 下一行向上墨迹」撑开 staff gap 后，底部
    谱表整块随 gap 下移；若底部谱表自己没有歌词（外部 LRC 全挂 staff 1），
    part_h 仍是默认 150，低音 C2 的下加线掉到块底之外、压进 SYSTEM_GAP，
    下一系统上方有注记行就会撞上。

    判据不读实现里的 lowest：按 SVG 文档顺序，每个系统从「首part首小节
    第一条谱线（x1 = 小节左缘，y1 = 该系统的 yTop）」起切一片，在这一片里
    取实际画出的墨迹下沿（符头 +5 / 加线 +1 / 符干 +1 / 歌词 +2），核它不得
    越过本系统块底（blockY + part_h，由 _lyric_layout 给出）。
    """
    drop, gap, part_h, block_h, block_start = _lyric_layout(xml_root)
    shift = _sys_extra(xml_root)
    systems = len(part_h)
    ytops, limits = [], []
    for s in range(systems):
        y0 = _STAFF_TOP + block_start[s] + shift[s]
        ytops.append(y0 + 20)
        limits.append(y0 + sum(part_h[s]))
    marks = {}
    positioned = 0
    for i, e in enumerate(svg_root.iter()):
        if (e.get("class") or "") != "staff":
            continue
        try:
            x1, y1 = int(e.get("x1", -1)), int(e.get("y1", -2))
        except (TypeError, ValueError):
            continue
        if x1 < 0:
            continue  # 轻壳自测不写坐标：无法核几何，整条判据不出声
        positioned += 1
        if x1 != _LEFT + _LABEL:
            continue
        for s, yt in enumerate(ytops):
            if s not in marks and y1 == yt:
                marks[s] = i
    if positioned == 0:
        return []
    if len(marks) != systems:
        return [("系统块切片不齐", systems, sorted(marks.keys()))]
    order = sorted(marks.items(), key=lambda kv: kv[1])
    bounds = [kv[1] for kv in order] + [10 ** 9]
    errs = []
    for s in range(systems):
        lo, hi = bounds[s], bounds[s + 1]
        worst = None
        for i, e in enumerate(svg_root.iter()):
            if i < lo or i >= hi:
                continue
            cl = e.get("class") or ""
            try:
                if cl == "notehead":
                    y = float(e.get("cy")) + 5
                elif cl == "ledger":
                    y = float(e.get("y1")) + 1
                elif cl == "stem":
                    y = max(float(e.get("y1")), float(e.get("y2"))) + 1
                elif cl == "lyric":
                    y = float(e.get("y")) + 2
                elif cl == "artic":
                    eb = _svg_artic_box(e)
                    if eb is None:
                        continue
                    y = eb[3]
                elif cl in ("slur", "tie"):
                    import re
                    m = re.fullmatch(
                        r"M(-?\d+) (-?\d+) Q(-?\d+) (-?\d+) (-?\d+) (-?\d+)",
                        (e.get("d") or "").strip())
                    if m is None:
                        continue
                    v = [float(z) for z in m.groups()]
                    y = max((1 - t) ** 2 * v[1] + 2 * (1 - t) * t * v[3] +
                            t * t * v[5] for t in (i / 80 for i in range(81)))
                else:
                    continue
            except (TypeError, ValueError):
                continue
            if worst is None or y > worst[0]:
                worst = (y, cl)
        if worst is None:
            continue
        if worst[0] > limits[s]:
            errs.append(("系统 %d 墨迹越过块底" % s, worst[0], limits[s]))
    return errs


def system_top_errors(xml_root, svg_root):
    """系统上方注记与顶谱表高音墨迹必须互不侵犯且不越出画布（#140，v1.328.0）。

    独立几何尺子：不看实现里的 sysTopInk / annLift，直接从 SVG 实际画出的
    坐标取墨迹盒（符头 ±6×±5 / 加线 ±1 / 符干 ±1）、注记盒（direction /
    harmony 文本按显示宽度、wedge 两段斜线）与弧线（slur/tie 的二次贝塞尔
    80 点采样，#141），核三项：
      1. 任何墨迹 / 弧线上沿不得越过画布顶部 y=0（viewBox 会直接裁掉）；
      2. 任何注记盒不得与墨迹盒横纵同时相交；
      3. 任何注记盒不得与连音线 / 延音线曲线相交。
    轻壳自测不写坐标时 positioned==0，直接返回 []。
    """
    inks, anns, arcs = [], [], []
    positioned = 0
    for el in svg_root.iter():
        cl = el.get("class") or ""
        try:
            if cl == "notehead":
                cx, cy = float(el.get("cx")), float(el.get("cy"))
                box = (cx - 6, cx + 6, cy - 5, cy + 5)
            elif cl == "ledger":
                yy = float(el.get("y1"))
                box = (float(el.get("x1")), float(el.get("x2")), yy - 1, yy + 1)
            elif cl == "stem":
                x = float(el.get("x1"))
                y1, y2 = float(el.get("y1")), float(el.get("y2"))
                box = (x - 1, x + 1, min(y1, y2) - 1, max(y1, y2) + 1)
            elif cl == "artic":
                box = _svg_artic_box(el)
                if box is None:
                    continue
            elif cl in ("direction", "harmony"):
                x, y = float(el.get("x")), float(el.get("y"))
                w = _display_width(_fold_svg_text(el.text or ""))
                if w <= 0:
                    continue
                box = (x, x + w, y - 9, y + 2)
                anns.append((cl, el.text or "", box))
                positioned += 1
                continue
            elif cl == "wedge":
                import re
                nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", el.get("d", ""))]
                if len(nums) < 6:
                    continue
                xs, ys = nums[0::2], nums[1::2]
                box = (min(xs), max(xs), min(ys) - 2, max(ys) + 2)
                anns.append((cl, el.get("data-wedge", ""), box))
                positioned += 1
                continue
            elif cl in ("slur", "tie"):
                import re
                m = re.fullmatch(
                    r"M(-?\d+) (-?\d+) Q(-?\d+) (-?\d+) (-?\d+) (-?\d+)",
                    (el.get("d") or "").strip())
                if m is None:
                    continue
                v = [float(z) for z in m.groups()]
                pts = []
                for i in range(81):
                    t = i / 80
                    u = 1 - t
                    pts.append((u * u * v[0] + 2 * u * t * v[2] + t * t * v[4],
                                u * u * v[1] + 2 * u * t * v[3] + t * t * v[5]))
                arcs.append((cl, el.get("d", ""), pts))
                positioned += 1
                continue
            else:
                continue
        except (TypeError, ValueError):
            continue
        inks.append((cl, box))
        positioned += 1
    if positioned == 0:
        return []
    errs = []
    for cl, box in inks:
        if box[2] < 0:
            errs.append(("墨迹越出画布顶部", cl, box[2], box))
    for cl, d, pts in arcs:
        for x, y in pts:
            if y < 0:
                errs.append(("弧线越出画布顶部", cl, y, d))
                break
    for cl, text, ab in anns:
        for icl, ib in inks:
            if (max(ab[0], ib[0]) < min(ab[1], ib[1]) and
                    max(ab[2], ib[2]) < min(ab[3], ib[3])):
                errs.append(("注记压住" + icl, text, ab, ib))
        for acl, d, pts in arcs:
            for x, y in pts:
                if ab[0] <= x <= ab[1] and ab[2] <= y <= ab[3]:
                    errs.append(("注记压住" + acl, text, ab, (x, y, d)))
                    break
    return errs


def artic_arc_errors(svg_root):
    """演奏法记号与延音线 / 连音线不得相交（#142，v1.330.0）：独立几何尺子，
    从 SVG 实际画出的记号盒与弧线 80 点贝塞尔采样核，不读实现里的外推量。
    轻壳无坐标时返回 []。"""
    arts, arcs = [], []
    positioned = 0
    for el in svg_root.iter():
        cl = el.get("class") or ""
        if cl == "artic":
            b = _svg_artic_box(el)
            if b is not None:
                arts.append((el.get("data-mark") or "", b))
                positioned += 1
        elif cl in ("slur", "tie"):
            import re
            m = re.fullmatch(
                r"M(-?\d+) (-?\d+) Q(-?\d+) (-?\d+) (-?\d+) (-?\d+)",
                (el.get("d") or "").strip())
            if m is None:
                continue
            v = [float(z) for z in m.groups()]
            pts = []
            for i in range(81):
                t = i / 80
                u = 1 - t
                pts.append((u * u * v[0] + 2 * u * t * v[2] + t * t * v[4],
                            u * u * v[1] + 2 * u * t * v[3] + t * t * v[5]))
            arcs.append((cl, el.get("d", ""), pts))
            positioned += 1
    if positioned == 0:
        return []
    errs = []
    for mark, b in arts:
        for acl, d, pts in arcs:
            for x, y in pts:
                if b[0] <= x <= b[1] and b[2] <= y <= b[3]:
                    errs.append(("演奏法压住" + acl, mark, b, (x, y, d)))
                    break
    return errs


def _key_alter(fifths, step):
    sh, fl = "FCGDAEB", "BEADGCF"
    n = min(abs(fifths), 7)
    if fifths > 0:
        return 1 if step in sh[:n] else 0
    if fifths < 0:
        return -1 if step in fl[:n] else 0
    return 0


def _acc_name(alt):
    if alt >= 2:
        return "double-sharp"
    if alt == 1:
        return "sharp"
    if alt == 0:
        return "natural"
    if alt == -1:
        return "flat"
    return "double-flat"


def _acc_glyph(alt):
    if alt >= 2:
        return "\U0001D12A"
    if alt == 1:
        return "#"
    if alt == 0:
        return "\u266E"
    if alt == -1:
        return "b"
    return "\U0001D12B"


def _expected_accidentals(xml_root):
    """按渲染顺序还原临时记号 dict(x, y, acc, text, group)。

    v1.314.0 镜像 layoutAccidentals()：状态键 (staff, octave, step)，
    缺省取本小节有效调号的隐含 alteration；alter 与当前状态不同才印并
    更新状态（0 印还原号、±2 印重升/重降），相同则省；同小节已排记号在
    同一 x 上纵向会叠（字宽 9、纵向 [y-10, y+2]）就左移 9px。
    """
    parts = xml_root.findall("part")
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    shift = _sys_extra(xml_root)
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    effs = [_effective_measure_state(p) for p in parts]
    out = []
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            eff = effs[pi]
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            at_line_start = True
            last = None
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                meas = measures[mi]
                staves, fifths, be, bt, c1, c2 = eff[mi]
                x0 = _LEFT + _LABEL + col * _MEAS_W
                total = _measure_ticks(meas)
                usable = _MEAS_W - 110
                # header 判定与 expected_key_sigs 同口径（行首或记号变化）。
                fi = fifths
                if at_line_start or last is None or fi != last[0] \
                        or be != last[1] or bt != last[2] or c1 != last[3] \
                        or (staves > 1 and c2 != last[4]):
                    header = True
                else:
                    header = False
                at_line_start = False
                last = (fi, be, bt, c1, c2)
                header_right = {}
                if header:
                    for hst in range(1, staves + 1):
                        # 与 staff_svg.cpp 的 headerRightByStaff 同口径：谱号占位 +
                        # 调号最右一枚 + 拍号（tsx + 数字宽 10）。C++ 侧 render 只要
                        # header 为真就画三族，这里不再按「缺哪族」清零。
                        hline = 2 if hst == 1 else 4
                        hr = x0 + 10 + (19 if hline == 4 else 16)
                        if fi != 0:
                            hr = max(hr, x0 + _KEY_X + (min(abs(fi), 7) - 1) * _KEY_STEP
                                     + _ACC_W)
                        hr = max(hr, x0 + _KEY_X + abs(fi) * _KEY_STEP
                                 + _TS_GAP + _ts_digit_w(be, bt))
                        header_right[hst] = hr
                pen, last_x, state, placed = {}, {}, {}, []
                for note in meas.findall("note"):
                    vnode = note.find("voice")
                    if vnode is None:
                        voice = 1
                    else:
                        try:
                            voice = int(vnode.text) if vnode.text else 0
                        except ValueError:
                            voice = 0
                    dur = _dur_text(note)
                    if note.find("chord") is not None:
                        nx = last_x.get(voice, x0 + 96)
                    else:
                        nx = x0 + 96 + (pen.get(voice, 0) * usable) // total
                        pen[voice] = pen.get(voice, 0) + dur
                        last_x[voice] = nx
                    if note.find("rest") is not None:
                        continue
                    pitch = note.find("pitch")
                    if pitch is None:
                        continue
                    step = pitch.findtext("step") or ""
                    alter = _int_child(pitch, "alter", 0)
                    octave = _int_child(pitch, "octave", 4)
                    staff = _staff_of(note)
                    bass = c1 == "F" or (staves > 1 and staff == 2)
                    bottom_dia = 2 * 7 + 4 if bass else 4 * 7 + 2
                    dia = octave * 7 + _STEP_INDEX.get(step, 0)
                    sy = y_top + (staff - 1) * gap[sys][pi]
                    ny = sy + 40 - (dia - bottom_dia) * (_LINE_STEP // 2)
                    key = (staff, octave, step)
                    implied = _key_alter(fifths, step)
                    cur = state.get(key, implied)
                    if alter == cur:
                        continue
                    state[key] = alter
                    x = nx - _ACC_OFF
                    y = ny + 5
                    while True:
                        hit = False
                        for px, py in placed:
                            if (x < px + _ACC_W and x + _ACC_W > px and
                                    y - 10 < py + 2 and y + 2 > py - 10):
                                x -= _ACC_STEP
                                hit = True
                                break
                        if not hit:
                            break
                    hrst = header_right.get(staff, 0)
                    if hrst and x < hrst:
                        x = hrst
                    placed.append((x, y))
                    out.append(dict(x=x, y=y, acc=_acc_name(alter),
                                    text=_acc_glyph(alter),
                                    group=(sys, pi, mi)))
    return out


def accidental_position_errors(xml_root, svg_root):
    """临时记号判据（#126，v1.314.0）：数量、坐标、字形、data-acc、顺序。"""
    exp = _expected_accidentals(xml_root)
    got = [el for el in svg_root.iter()
           if (el.get("class") or "") == "accidental"]
    errs = []
    for i in range(max(len(exp), len(got))):
        if i >= len(exp):
            errs.append(("多出的临时记号",
                         (got[i].get("x"), got[i].get("y")),
                         got[i].text or ""))
            continue
        if i >= len(got):
            errs.append(("第 %d 个临时记号漏画" % (i + 1),
                         exp[i]["text"], exp[i]["x"]))
            continue
        e, el = exp[i], got[i]
        if el.get("x") != str(e["x"]) or el.get("y") != str(e["y"]):
            errs.append(("第 %d 个临时记号坐标" % (i + 1),
                         (e["x"], e["y"]), (el.get("x"), el.get("y"))))
        if (el.text or "") != e["text"]:
            errs.append(("第 %d 个临时记号字形" % (i + 1),
                         e["text"], el.text or ""))
        if el.get("data-acc") != e["acc"]:
            errs.append(("第 %d 个临时记号 data-acc" % (i + 1),
                         e["acc"], el.get("data-acc")))
    return errs


def _text_box(el):
    """SVG <text> 字盒：x 起、按 utf8Width 近似宽（CJK 1em、其余 0.55em），
    纵向 [y - 0.8*fs, y + 0.2*fs]。只读 SVG，不碰期望模型。"""
    try:
        x = float(el.get("x"))
        y = float(el.get("y"))
        fs = float(el.get("font-size") or 12)
    except (TypeError, ValueError):
        return None
    txt = el.text or ""
    w = sum(1.0 if ord(ch) > 0x2E7F else 0.55 for ch in txt) * fs
    if (el.get("class") or "") == "clef":
        w = fs * 0.8
    return (x, y - fs * 0.8, x + w, y + fs * 0.2)


def accidental_header_overlap_errors(svg_root):
    """独立尺子（#145，v1.333.0）：临时记号字盒不得与头部元素
    （谱号 / 调号 / 拍号 / 小节号）字盒交叠。只读 SVG 的实际坐标，
    不读期望模型——所以对「期望模型本身写错」也仍有独立约束力。
    轻壳无坐标时返回 []。"""
    texts, accs = [], []
    positioned = 0
    for el in svg_root.iter():
        if not el.tag.endswith("text"):
            continue
        cls = el.get("class") or ""
        b = _text_box(el)
        if b is None:
            continue
        if cls == "accidental":
            accs.append((el.text or "", b))
            positioned += 1
        elif cls in ("timesig", "keysig", "clef", "measureno"):
            texts.append((cls, el.text or "", b))
    if positioned == 0:
        return []
    errs = []
    for atxt, ab in accs:
        for cls, txt, tb in texts:
            if (max(ab[0], tb[0]) < min(ab[2], tb[2]) and
                    max(ab[1], tb[1]) < min(ab[3], tb[3])):
                errs.append(("临时记号压住" + cls, atxt, txt, ab, tb))
    return errs


def _display_width(s):
    """与 staff_svg.cpp 的 utf8Width 同口径：CJK/全角 11px，其余 7px。"""
    return sum(11 if ord(ch) >= 0x2E80 else 7 for ch in s)


def _fit_text_to_width(s, max_width):
    """共用截断尺子：按 utf8Width 口径逐字装到预算，超宽补 …。"""
    if _display_width(s) <= max_width:
        return s
    budget = max_width - _ELLIPSIS_W
    out = ''
    for ch in s:
        if _display_width(out) + (11 if ord(ch) >= 0x2E80 else 7) > budget:
            break
        out += ch
    return out + '…'


def _lyric_max_width():
    """歌词可用总宽（#130，v1.318.0）：MEAS_W - 2 - 6，与 staff_svg.cpp LYRIC_MAX 同口径。"""
    return _MEAS_W - 8


def _place_lyric(text, extend, base_x, right, max_left, ranges_row):
    """单条歌词在给定视觉行的期望左缘与显示文本（#130/#133）。与
    staff_svg.cpp placeLyric 逐步同口径：先把越界文字夹回可用区间左缘并
    截断补 …，再与同行已占区间避让（右移放得下整条才右移，否则夹回左缘；
    夹回后若仍与前段重叠，即 max_left < b，则截断到前段右缘之后，lx=b+1）。
    若连省略号都放不下（会产出空串丢字）返回 None，由调用方换到下一视觉行；
    成功时由调用方把 (lx, lx+w) 追加进 ranges_row。"""
    shown = text if text else "—"
    lx = base_x
    w = _display_width(shown)
    if lx + w > right:
        if lx > max_left:
            lx = max_left
        shown = _fit_text_to_width(shown, right - lx)
        w = _display_width(shown)
        # 剩余宽度仍小于省略号（右缘仅余数 px）：整条退到可用区间左缘截断。
        if lx + w > right:
            lx = max_left
            shown = _fit_text_to_width(shown, right - lx)
            w = _display_width(shown)
    # v1.324.0（#136）：右移后的新位置仍可能撞上别的已占区间，反复扫完整张
    # 表直到收敛（与 staff_svg.cpp placeLyric 同口径）；放不下返回 None。
    for _pass in range(len(ranges_row) + 2):
        moved = False
        for a, b in ranges_row:
            if lx >= b or lx + w <= a:
                continue
            if b + 1 + w <= right:
                lx = b + 1
                moved = True
                continue
            lx = max_left
            if lx < b:
                shown = _fit_text_to_width(shown, right - (b + 1))
                lx = b + 1
                w = _display_width(shown)
                # 前段右缘之后只剩数 px、连省略号都放不下：本行放不下。
                if lx + w > right:
                    return None
            moved = True
        if not moved:
            break
        if lx + w > right:
            return None
    return lx, shown


def _display_name(s):
    """页眉谱名显示口径（v1.322.0，#134，与 notation.cpp 的 displayName 同源）：
    丢控制字符（C0 除 \\t\\n\\r 与 DEL），再把任意空白串压成一个空格并去首尾。"""
    s = ''.join(ch for ch in s if not (ord(ch) < 0x20 and ch not in '\t\n\r')
                and ord(ch) != 0x7F)
    return re.sub(r'[ \t\n\r]+', ' ', s).strip()


def _fit_part_name(s):
    """谱名显示文本（#134 起与文本谱 / HTML / MusicXML 同源）：先 _display_name，
    超宽再按 utf8Width 口径截断并补 …。"""
    return _fit_text_to_width(_display_name(s), _PART_NAME_MAX)


def _expected_framework(xml_root):
    """按渲染顺序还原谱名 / 小节号 / 小节线三族的坐标与文本。

    谱名与小节号来自 <part-name> / <measure number>，小节线来自小节边界；
    纵向 y 从 XML 的 part/measure/sys 与注记留白（_sys_extra）还原，不靠
    最近谱线猜系统。最终小节画粗线并在左侧 5px 补一条细线（终止双线）。
    """
    parts = xml_root.findall("part")
    names = {}
    for sp in xml_root.findall(".//score-part"):
        pn = sp.find("part-name")
        names[sp.get("id", "")] = (pn.text or "") if pn is not None else ""
    states = _clef_state_by_part(xml_root)
    bars = max((len(p.findall("measure")) for p in parts), default=0)
    systems = max(1, (bars + BARS_PER_SYSTEM - 1) // BARS_PER_SYSTEM)
    shift = _sys_extra(xml_root)
    block_h, part_h, gap, block_start, shift = _glyph_layout(xml_root)
    out = {"partname": [], "measureno": [], "barline": []}
    for sys in range(systems):
        for pi, part in enumerate(parts):
            measures = part.findall("measure")
            y_top = _STAFF_TOP + block_start[sys] + shift[sys] + sum(part_h[sys][:pi]) + 20
            out["partname"].append(dict(
                x=_LEFT, y=y_top + 6,
                text=_fit_part_name(names.get(part.get("id", ""), "")),
                group=(sys, pi)))
            for col in range(BARS_PER_SYSTEM):
                mi = sys * BARS_PER_SYSTEM + col
                if mi >= len(measures):
                    continue
                x0 = _LEFT + _LABEL + col * _MEAS_W
                out["measureno"].append(dict(
                    x=x0 + 4, y=y_top - 8, text=measures[mi].get("number", ""),
                    group=(sys, pi, mi)))
                staves = states[pi][mi][0]
                bottom = y_top + (staves - 1) * gap[sys][pi] + 40
                final = (mi + 1 == len(measures))
                out["barline"].append(dict(
                    x=x0 + _MEAS_W, y1=y_top, y2=bottom,
                    width=3 if final else 1, group=(sys, pi, mi)))
                if final:
                    out["barline"].append(dict(
                        x=x0 + _MEAS_W - 5, y1=y_top, y2=bottom,
                        width=1, group=(sys, pi, mi)))
    return out


def framework_position_errors(xml_root, svg_root):
    """谱名 / 小节号 / 小节线逐条核对（#127，v1.315.0）。

    谱名核显示文本（截断与控制字符折叠）、x/y；小节号核文本与 x/y；
    小节线核 x、上下端 y、线宽与终止双线；按 SVG 文档顺序逐条对齐。
    """
    exp = _expected_framework(xml_root)
    errs = []
    specs = (
        ("partname", "text", lambda e: (int(e.get("x", -1)), int(e.get("y", -1)),
                                        e.text or "")),
        ("measureno", "measureno", lambda e: (int(e.get("x", -1)), int(e.get("y", -1)),
                                              e.text or "")),
        ("barline", "barline", lambda e: (int(e.get("x1", -1)), int(e.get("y1", -1)),
                                          int(e.get("y2", -1)),
                                          int(e.get("stroke-width", -1)))),
    )
    for cls, title, take in specs:
        got = [e for e in svg_root.iter() if (e.get("class") or "") == cls]
        want = exp[cls]
        for i in range(max(len(want), len(got))):
            if i >= len(want):
                errs.append(("多出的" + title, take(got[i]), "XML 无对应"))
                continue
            if i >= len(got):
                errs.append(("缺少" + title, (want[i]["group"],), "SVG 无此元素"))
                continue
            w = want[i]
            if cls == "partname":
                wx = (w["x"], w["y"], w["text"])
                label = "谱名 x=%d y=%d %s" % wx
            elif cls == "measureno":
                wx = (w["x"], w["y"], w["text"])
                label = "小节号 x=%d y=%d %s" % wx
            else:
                wx = (w["x"], w["y1"], w["y2"], w["width"])
                label = "小节线 x=%d y=%d..%d w=%d" % wx
            if take(got[i]) != wx:
                errs.append((label, wx, take(got[i])))
    return errs


def compare_counts(xml_root, svg_root):
    """返回 [(项目, XML 数, SVG 数)]，只列不一致的。"""
    errs = []
    for xtag, cls in PAIRS:
        a = len(xml_root.findall(".//" + xtag))
        b = len(svg_root.findall('.//*[@class="%s"]' % cls))
        if a != b:
            errs.append((xtag + "/" + cls, a, b))
    tie = len([t for t in xml_root.findall(".//tie") if t.get("type") == "stop"])
    # 跨谱行未闭合的延音线在行末多画一段续接弧（与 slur 同口径，每段扫到
    # 行末仍开着的延音线各算一段），它不对应任何 <tie type="stop">。
    tie += sum(1 for e in _expected_ties(xml_root) if e[0] == "out")
    got = len(svg_root.findall('.//*[@class="tie"]'))
    if tie != got:
        errs.append(("tie", tie, got))
    exp_beams, _ = _beam_analysis(xml_root)
    got_beams = len(svg_root.findall('.//*[@class="beam"]'))
    if len(exp_beams) != got_beams:
        errs.append(("beam", len(exp_beams), got_beams))
    lines, clefs, timesigs = expected_staff_lines(xml_root)
    for label, want, cls in (("staff", lines, "staff"), ("clef", clefs, "clef"),
                             ("timesig", timesigs, "timesig")):
        got = len(svg_root.findall('.//*[@class="%s"]' % cls))
        if want != got:
            errs.append((label, want, got))
    errs.extend(stem_direction_errors(xml_root, svg_root))
    errs.extend(notehead_position_errors(xml_root, svg_root))
    errs.extend(rest_position_errors(xml_root, svg_root))
    errs.extend(keysig_position_errors(xml_root, svg_root))
    errs.extend(timesig_position_errors(xml_root, svg_root))
    errs.extend(accidental_position_errors(xml_root, svg_root))
    errs.extend(accidental_header_overlap_errors(svg_root))
    errs.extend(framework_position_errors(xml_root, svg_root))
    errs.extend(ledger_position_errors(xml_root, svg_root))
    errs.extend(dot_position_errors(xml_root, svg_root))
    errs.extend(artic_position_errors(xml_root, svg_root))
    errs.extend(flag_position_errors(xml_root, svg_root))
    errs.extend(slur_position_errors(xml_root, svg_root))
    errs.extend(beam_position_errors(xml_root, svg_root))
    errs.extend(lyric_position_errors(xml_root, svg_root))
    errs.extend(artic_arc_errors(svg_root))
    errs.extend(lyric_arc_errors(svg_root))
    errs.extend(system_block_errors(xml_root, svg_root))
    errs.extend(system_top_errors(xml_root, svg_root))
    errs.extend(annotation_position_errors(xml_root, svg_root))
    # 方向记号（words / tempo / dynamics）与楔形记号不属 PAIRS：一个
    # <direction> 可带多个 <direction-type>，楔形 stop 只收束不落笔。
    anns = _expected_annotations(xml_root)
    for cls in ("direction", "wedge"):
        want = sum(1 for e in anns if e["cls"] == cls)
        got = len(svg_root.findall('.//*[@class="%s"]' % cls))
        if want != got:
            errs.append((cls, want, got))
    return errs


def self_test():
    total = failed = 0

    def check(cond, label):
        nonlocal total, failed
        total += 1
        if cond:
            print("  [PASS] " + label)
        else:
            failed += 1
            print("  [FAIL] " + label)

    xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><staves>1</staves></attributes>'
        '<note><pitch><step>C</step><octave>4</octave></pitch>'
        '<lyric number="1"><text>春</text></lyric></note>'
        '<note><rest/></note><harmony/>'
        '<tie type="stop"/>'
        "</measure></part></score-partwise>")
    good = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<g><ellipse class="notehead"/><path class="rest"/>'
        '<text class="harmony" x="246" y="38" font-size="11" data-kind="harmony"'
        ' data-tick="0" data-offset="0" data-row="0" data-staff="1"></text>'
        '<path class="tie"/>'
        '<text class="lyric" x="240" y="130" font-size="13" data-verse="1"'
        ' data-row="0">春</text>'
        '<line class="staff"/><line class="staff"/>'
        '<line class="staff"/><line class="staff"/><line class="staff"/>'
        '<text class="clef"/>'
        '<text class="timesig" x="206" y="80" font-size="13">4</text>'
        '<text class="timesig" x="206" y="98" font-size="13">4</text>'
        '<text class="partname" x="40" y="66" font-size="13"></text>'
        '<text class="measureno" x="154" y="52" font-size="10">1</text>'
        '<line class="barline" x1="360" y1="60" x2="360" y2="100" stroke-width="3"/>'
        '<line class="barline" x1="355" y1="60" x2="355" y2="100" stroke-width="1"/>'
        '</g></svg>')
    check(compare_counts(xml, good) == [], "符号齐全时对账通过")
    missing = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<ellipse class="notehead"/><path class="rest"/>'
        '<text class="harmony"/>'
        '<text class="lyric"/><line class="staff"/><line class="staff"/>'
        '<line class="staff"/><line class="staff"/><line class="staff"/>'
        '<text class="clef"/><text class="timesig"/><text class="timesig"/>'
        '</g></svg>')
    check(any(x[0] == "tie" for x in compare_counts(xml, missing)),
          "少一条延音线被点名，不放过")
    blank = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg"><g/></svg>')
    # 4 类 PAIRS + tie / staff / clef / timesig 4 项 + 拍号 2 项 + 歌词/注记 2 项
    # + 谱名 1 / 小节号 1 / 小节线 2 项 = 16
    check(len(compare_counts(xml, blank)) == len(PAIRS) + 12,
          "空 SVG 的每一类符号都报缺失（不空转）")
    # 符干方向关系判据：单 part 单小节时 sy = TOP+0+0+20 = 60，
    # 中线 = sy+20 = 80。cy=70（中线上方）应朝下 y2>y1；
    # cy=90（下方）应朝上 y2<y1。
    def make_svg(cy, y1, y2):
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>'
            '<ellipse class="notehead" cy="%d"/><line class="stem" y1="%s" y2="%s"/>'
            '</g></svg>' % (cy, y1, y2))
    one = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<type>quarter</type></note></measure></part></score-partwise>')
    check(stem_direction_errors(one, make_svg(70, 70, 104)) == [],
          "中线以上符干朝下（y 增大）算对")
    check(len(stem_direction_errors(one, make_svg(70, 70, 36))) == 1,
          "中线以上却朝上被点名（不放过反向）")
    check(stem_direction_errors(one, make_svg(90, 90, 56)) == [],
          "中线以下符干朝上（y 减小）算对")
    low = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><staves>2</staves></attributes>'
        '<note><pitch><step>C</step><octave>4</octave></pitch>'
        '<type>quarter</type></note></measure></part></score-partwise>')
    check(stem_direction_errors(low, make_svg(90, 90, 56)) == [],
          "大谱表跳过符干判据（staff 归属另案）")
    # 符头落位关系判据（#114）：单 part 单小节 sy=60，treble 底线音级 E4=30。
    # C5 音级 35 → cy=60+40-(35-30)*5=75；C4 音级 28 → cy=110。
    def head_svg(cy):
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>'
            '<ellipse class="notehead" cx="246" cy="%d"/>'
            '</g></svg>' % cy)
    mono = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<type>quarter</type></note></measure></part></score-partwise>')
    check(notehead_position_errors(mono, head_svg(75)) == [],
          "单谱表符头落在 treble 映射位置算对")
    check(len(notehead_position_errors(mono, head_svg(76))) == 1,
          "单谱表符头错一格被点名（不放过偏位）")
    # 大谱表下行谱 C2：staff=2 → sy=60+64=124，bass 底线音级 G2=18，
    # 音级 14 → cy=124+40-(14-18)*5=184。若 <staff> 被误读成 1，则按
    # treble 映射算成 cy=180——这正是 v1.301 的 bug，必须被点名。
    grand = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><staves>2</staves>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef>'
        '</attributes>'
        '<note><pitch><step>C</step><octave>2</octave></pitch>'
        '<type>quarter</type><staff>2</staff></note>'
        '</measure></part></score-partwise>')
    check(notehead_position_errors(grand, head_svg(184)) == [],
          "大谱表 staff=2 落在 bass 映射位置算对")
    check(len(notehead_position_errors(grand, head_svg(180))) == 1,
          "大谱表下行谱被画到 treble 位置（<staff>误读）被点名")
    # 休止符落位关系判据（#115/#119）：单 part 单小节 sy=60，谱线 60/70/80/90/100。
    # quarter rest 的 path 起点 y = 80-14 = 66；half 矩形坐第 3 线（底边 80）
    # → 起点 73；whole 矩形挂第 4 线（顶边 70）→ 起点 70。
    def rest_svg(y0):
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>'
            '<path class="rest" d="M246 %d l9 7-8 7 8 7"/>'
            '</g></svg>' % y0)
    one_rest = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<note><rest/><type>quarter</type></note>'
        '</measure></part></score-partwise>')
    check(rest_position_errors(one_rest, rest_svg(66)) == [],
          "休止符画在本谱表中线（quarter path y=66）算对")
    check(len(rest_position_errors(one_rest, rest_svg(96)) ) == 1,
          "休止符画到谱表下方（旧高音谱表 bug，y=96）被点名")
    half_rest = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<note><rest/><type>half</type></note>'
        '</measure></part></score-partwise>')
    check(rest_position_errors(half_rest, rest_svg(73)) == [],
          "二分休止符坐在第三线上（path y=73，矩形 73..80）算对")
    check(len(rest_position_errors(half_rest, rest_svg(77))) == 1,
          "二分休止符跨在第三线上（旧版 y=77，矩形 77..84）被点名")
    # 全休止符（#119）：sy=60，第 4 线（从下数）在 70，矩形挂在它下方 70..77。
    # v1.304 误把第 4 线当 sy+30=90、画成起点 82（落进第二间）；v1.303 起点 72
    # 虽在第三间但离第 4 线 2px，一并按规范钉到 70。
    whole_rest = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<note><rest/><type>whole</type></note>'
        '</measure></part></score-partwise>')
    check(rest_position_errors(whole_rest, rest_svg(70)) == [],
          "全休止符挂第 4 线下方（path y=70，矩形 70..77 在第三间）算对")
    check(len(rest_position_errors(whole_rest, rest_svg(82))) == 1,
          "全休止符挂到第二间（v1.304 的 y=82）被点名")
    # 低音谱表同一个休止符也必须落在中线（不随谱号翻转）
    bass_rest = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><clef><sign>F</sign><line>4</line></clef></attributes>'
        '<note><rest/><type>quarter</type></note>'
        '</measure></part></score-partwise>')
    check(rest_position_errors(bass_rest, rest_svg(66)) == [],
          "低音谱表休止符同样落在谱表中线（不随谱号翻转）")
    # 附点关系判据（#119）：sy=60。C5 在间中（ny=75）→ 附点同间 75；
    # F5 压顶线（ny=60）→ 附点放上方一间 55；带附点的四分休止符 → 附点第三间 75。
    # 横向都是符号中心 x + 14。
    dots_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<type>quarter</type><dot/></note>'
        '<note><pitch><step>F</step><octave>5</octave></pitch>'
        '<type>quarter</type><dot/></note>'
        '<note><rest/><type>quarter</type><dot/></note>'
        '</measure></part></score-partwise>')

    def dots_svg(items):
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>' % items)
    dots_good = (
        '<ellipse class="notehead" cx="246" cy="75"/>'
        '<circle class="dot" cx="260" cy="75" r="2"/>'
        '<ellipse class="notehead" cx="300" cy="60"/>'
        '<circle class="dot" cx="314" cy="55" r="2"/>'
        '<path class="rest" d="M341 66l9 7-8 7 8 7"/>'
        '<circle class="dot" cx="360" cy="75" r="2"/>')
    check(dot_position_errors(dots_xml, dots_svg(dots_good)) == [],
          "附点落在间里（线上音取上方 55、间中音取同间 75、休止符第三间 75）算对")
    dots_old = (
        '<ellipse class="notehead" cx="246" cy="75"/>'
        '<circle class="dot" cx="260" cy="72" r="2"/>'
        '<ellipse class="notehead" cx="300" cy="60"/>'
        '<circle class="dot" cx="314" cy="57" r="2"/>'
        '<path class="rest" d="M341 66l9 7-8 7 8 7"/>'
        '<circle class="dot" cx="360" cy="72" r="2"/>')
    old_dot_errs = dot_position_errors(dots_xml, dots_svg(dots_old))
    check(len(old_dot_errs) == 3,
          "旧版一律 cy=y-3（72/57/72）三个附点全被点名")
    dots_missing_rest = (
        '<ellipse class="notehead" cx="246" cy="75"/>'
        '<circle class="dot" cx="260" cy="75" r="2"/>'
        '<ellipse class="notehead" cx="300" cy="60"/>'
        '<circle class="dot" cx="314" cy="55" r="2"/>'
        '<path class="rest" d="M341 66l9 7-8 7 8 7"/>')
    miss_dot = dot_position_errors(dots_xml, dots_svg(dots_missing_rest))
    check(len(miss_dot) == 1 and miss_dot[0][0] == "附点配对数",
          "带附点的休止符丢点按配对数点名（不静默跳过）")
    dots_on_line = dots_good.replace('cx="314" cy="55"', 'cx="314" cy="60"')
    check(len(dot_position_errors(dots_xml, dots_svg(dots_on_line))) == 1,
          "附点压在线上（F5 附点放 60 而非上方一间 55）被点名")
    dots_far = dots_good.replace('cx="360" cy="75"', 'cx="364" cy="75"')
    check(len(dot_position_errors(dots_xml, dots_svg(dots_far))) == 1,
          "附点离符号过远（横向 dx=18 而非 14）被点名")
    # 调号落位关系判据（#117）：单 part 单小节 sy=60，treble 升号 F5/C5
    # 偏移 0/15 → 基线 y=65/80；旧版螺旋把 2 个升号画到 80/102（掉出谱表）。
    def key_svg(items):
        body = "".join('<text class="keysig" x="%d" y="%d">%s</text>'
                       % (194 + 9 * i, y, s)
                       for i, (y, s) in enumerate(items))
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>' % body)
    treble2 = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><key><fifths>2</fifths></key>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        '</measure></part></score-partwise>')
    check(keysig_position_errors(treble2, key_svg([(65, "#"), (80, "#")])) == [],
          "高音谱表 2 个升号落在 F5/C5 线间上算对")
    check(len(keysig_position_errors(treble2, key_svg([(80, "#"), (102, "#")]))) == 2,
          "2 个升号照旧螺旋排到 80/102（掉出谱表）被点名")
    bass3 = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><key><fifths>-3</fifths></key>'
        '<clef><sign>F</sign><line>4</line></clef></attributes>'
        '</measure></part></score-partwise>')
    check(keysig_position_errors(bass3, key_svg([(95, "b"), (80, "b"), (100, "b")])) == [],
          "低音谱表 3 个降号按低音线间（95/80/100）落位算对")
    check(len(keysig_position_errors(bass3, key_svg([(80, "b"), (102, "b"), (114, "b")]))) == 3,
          "低音谱表照搬高音螺旋位置被点名")
    check(keysig_position_errors(treble2, key_svg([(65, "#")]))[0][0] == "调号符号数",
          "少画一个调号按数量不符点名（不静默跳过）")
    grand_key = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><staves>2</staves><key><fifths>1</fifths></key>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        '</measure></part></score-partwise>')
    grand_key_svg = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="keysig" x="194" y="65">#</text>'
        '<text class="keysig" x="194" y="139">#</text>'
        '</g></svg>')
    check(keysig_position_errors(grand_key, grand_key_svg) == [],
          "大谱表两行调号各按本行谱号落位（treble 65 / bass 139）")
    # 加线关系判据（#118）：单 part 单小节 sy=60，treble 底线 E4=100。
    # G5 悬在顶线上方第一间（cy=55）不压线 → 0 条；D4 悬在底线下第一间
    # （cy=105）同样 0 条；A5（cy=50）压上线一条 y=50；C4（cy=110）压线
    # 一条 y=110；C6（cy=40）要两条 y=50/40。
    def ledger_svg(cy, ys):
        body = '<ellipse class="notehead" cx="246" cy="%d"/>' % cy
        for y in ys:
            body += '<line class="ledger" x1="236" y1="%d" x2="256" y2="%d"/>' % (y, y)
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>' % body)

    def one_pitch(step, octave):
        return ET.fromstring(
            '<score-partwise><part id="P1"><measure number="1">'
            '<note><pitch><step>%s</step><octave>%d</octave></pitch>'
            '<type>quarter</type></note></measure></part></score-partwise>'
            % (step, octave))

    check(ledger_position_errors(one_pitch("G", 5), ledger_svg(55, [])) == [],
          "G5 悬在顶线上方第一间，不画加线算对")
    check(len(ledger_position_errors(one_pitch("G", 5), ledger_svg(55, [50]))) == 1,
          "G5 多画一条顶线外假加线（旧版 y-5 余量）被点名")
    check(ledger_position_errors(one_pitch("D", 4), ledger_svg(105, [])) == [],
          "D4 悬在底线下第一间，不画加线算对")
    check(len(ledger_position_errors(one_pitch("D", 4), ledger_svg(105, [110]))) == 1,
          "D4 多画一条底线外假加线（旧版 y+5 余量）被点名")
    check(ledger_position_errors(one_pitch("A", 5), ledger_svg(50, [50])) == [],
          "压在加线上的 A5 保留一条加线（y=50）算对")
    check(ledger_position_errors(one_pitch("C", 6), ledger_svg(40, [50, 40])) == [],
          "C6 两条加线（y=50/40）都画对")
    two = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><staves>2</staves></attributes></measure>'
        "</part></score-partwise>")
    check(expected_staff_lines(two) == (10, 2, 4), "大谱表两行各算 5 行谱线")
    varying = ET.fromstring(
        '<score-partwise><part id="P1">'
        '<measure number="1"><attributes><time><beats>4</beats>'
        '<beat-type>4</beat-type></time></attributes></measure>'
        '<measure number="2"><attributes><time><beats>3</beats>'
        '<beat-type>4</beat-type></time></attributes></measure>'
        "</part></score-partwise>")
    check(expected_staff_lines(varying) == (10, 2, 4),
          "变拍号小节补画谱号与拍号，不是每小节重复画")
    five = ET.fromstring(
        '<score-partwise><part id="P1">'
        + "".join('<measure number="%d"/>' % i for i in range(1, 6))
        + "</part></score-partwise>")
    check(expected_staff_lines(five)[1] == 2,
          "五行跨两行谱，每行首小节各画一次谱号")
    try:
        ET.fromstring("<svg><g>")
        bad_parse = False
    except ET.ParseError:
        bad_parse = True
    check(bad_parse, "未闭合 SVG 会被严格解析挡住")
    # 演奏法记号（#120）：三颗音各挂记号——朝下符干带 staccatissimo（上方）、
    # 朝上符干带 accent（下方）、无符干 whole 带 trill（上方文本 tr）。
    artic_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<note><pitch><step>C</step><octave>5</octave></pitch><type>quarter</type>'
        '<notations><articulations><staccatissimo/></articulations></notations></note>'
        '<note><pitch><step>F</step><octave>4</octave></pitch><type>quarter</type>'
        '<notations><articulations><accent/></articulations></notations></note>'
        '<note><pitch><step>A</step><octave>5</octave></pitch><type>whole</type>'
        '<notations><ornaments><trill-mark/></ornaments></notations></note>'
        '</measure></part></score-partwise>')
    artic_head = (
        '<ellipse class="notehead" cx="246" cy="75"/>'
        '<line class="stem" x1="252" y1="75" x2="252" y2="109"/>%s'
        '<ellipse class="notehead" cx="336" cy="110"/>'
        '<line class="stem" x1="330" y1="110" x2="330" y2="76"/>%s'
        '<ellipse class="notehead" cx="426" cy="40"/>%s')
    good_art = (
        '<polygon class="artic" data-mark="staccatissimo" points="243,55 249,55 246,63"/>',
        '<polyline class="artic" data-mark="accent" fill="none" points="331,122 341,126 331,130"/>',
        '<text class="artic" data-mark="trill-mark" x="426" y="27" font-size="11">tr</text>')
    artic_good = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>'
        % (artic_head % good_art))
    check(artic_position_errors(artic_xml, artic_good) == [],
          "演奏法记号：图形符号、对侧落位与 tr 文本都算对")
    old_word = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>'
        % (artic_head % (
            good_art[0].replace(
                '<polygon class="artic" data-mark="staccatissimo" points="243,55 249,55 246,63"/>',
                '<text class="artic" x="246" y="34" font-size="10">staccatissimo</text>'),
            good_art[1], good_art[2])))
    old_errs = artic_position_errors(artic_xml, old_word)
    check(len(old_errs) == 1 and "缺 data-mark" in old_errs[0][0],
          "旧版把元素名当文字印（无 data-mark）被点名")
    wrong_side = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>'
        % (artic_head % (
            '<polygon class="artic" data-mark="staccatissimo" points="243,88 249,88 246,96"/>',
            good_art[1], good_art[2])))
    check(len(artic_position_errors(artic_xml, wrong_side)) == 1,
          "符干朝下却把记号放到符头下方被点名")
    on_head = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>'
        % (artic_head % (
            '<polygon class="artic" data-mark="staccatissimo" points="243,71 249,71 246,79"/>',
            good_art[1], good_art[2])))
    check(len(artic_position_errors(artic_xml, on_head)) == 1,
          "记号压在符头上（纵向距离不足 9px）被点名")
    wrong_shape = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>'
        % (artic_head % (
            '<circle class="artic" data-mark="staccatissimo" cx="246" cy="58" r="2"/>',
            good_art[1], good_art[2])))
    check(len(artic_position_errors(artic_xml, wrong_shape)) == 1,
          "staccatissimo 用圆点冒充（形态不符）被点名")
    word_trill = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>'
        % (artic_head % (
            good_art[0], good_art[1],
            '<text class="artic" data-mark="trill-mark" x="426" y="27" font-size="11">trill-mark</text>')))
    check(len(artic_position_errors(artic_xml, word_trill)) == 1,
          "颤音仍印英文原名而非 tr 被点名")
    multi_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<note><pitch><step>C</step><octave>5</octave></pitch><type>quarter</type>'
        '<notations><articulations><staccato/><tenuto/></articulations></notations></note>'
        '</measure></part></score-partwise>')
    one_head = '<ellipse class="notehead" cx="246" cy="75"/>' \
               '<line class="stem" x1="252" y1="75" x2="252" y2="109"/>%s'
    multi_good = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>' % (one_head % (
            '<circle class="artic" data-mark="staccato" cx="239" cy="59" r="2"/>'
            '<line class="artic" data-mark="tenuto" x1="248" y1="59" x2="258" y2="59" stroke-width="2"/>')))
    check(artic_position_errors(multi_xml, multi_good) == [],
          "同音两个记号并排且顺序一致算对")
    multi_lost = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>' % (one_head % (
            '<line class="artic" data-mark="tenuto" x1="241" y1="59" x2="251" y2="59" stroke-width="2"/>')))
    check(len(artic_position_errors(multi_xml, multi_lost)) == 1 and
          "记号数" in artic_position_errors(multi_xml, multi_lost)[0][0],
          "后一个记号覆盖前一个（单字段只留最后一个）被点名")
    multi_rev = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>' % (one_head % (
            '<line class="artic" data-mark="tenuto" x1="234" y1="59" x2="244" y2="59" stroke-width="2"/>'
            '<circle class="artic" data-mark="staccato" cx="253" cy="59" r="2"/>')))
    rev_errs = artic_position_errors(multi_xml, multi_rev)
    check(len(rev_errs) == 2 and all("记号名" in e[0] for e in rev_errs),
          "同音两个记号顺序颠倒被点名")
    multi_stack = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>' % (one_head % (
            '<circle class="artic" data-mark="staccato" cx="246" cy="59" r="2"/>'
            '<line class="artic" data-mark="tenuto" x1="241" y1="59" x2="251" y2="59" stroke-width="2"/>')))
    stacked = artic_position_errors(multi_xml, multi_stack)
    check(len(stacked) == 1 and "横向间距" in stacked[0][0],
          "同音两个记号叠在同一 x（间距不足 10px）被点名")
    # 符尾（#121）：符干朝上（cy=90 → 符干 x=240、末端 y=56），朝符头方向为 +y。
    def flag_xml(typ, beamed=False):
        beam = '<beam number="1">begin</beam>' if beamed else ''
        return ET.fromstring(
            '<score-partwise><part id="P1"><measure number="1">'
            '<note><pitch><step>C</step><octave>5</octave></pitch><type>%s</type>%s'
            '</note></measure></part></score-partwise>' % (typ, beam))

    def flag_svg(body, cy=90, stem=('240', '90', '56')):
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>'
            '<ellipse class="notehead" cx="246" cy="%d"/>'
            '<line class="stem" x1="%s" y1="%s" x2="%s" y2="%s"/>%s</g></svg>'
            % (cy, stem[0], stem[1], stem[0], stem[2], body))

    one = '<path class="flag" data-flags="1" data-type="eighth" d="M240 56q12 5 7 13"/>'
    check(flag_position_errors(flag_xml("eighth"), flag_svg(one)) == [],
          "八分音符一条符尾挂在符干末端且朝右弯算对")
    two = ('<path class="flag" data-flags="2" data-type="16th" '
           'd="M240 56q12 5 7 13 M240 64q12 5 7 13"/>')
    check(flag_position_errors(flag_xml("16th"), flag_svg(two)) == [],
          "十六分音符两条符尾沿符干朝符头方向每条挪 8px 算对")
    three = ('<path class="flag" data-flags="3" data-type="32nd" '
             'd="M240 56q12 5 7 13 M240 64q12 5 7 13 M240 72q12 5 7 13"/>')
    check(flag_position_errors(flag_xml("32nd"), flag_svg(three)) == [],
          "三十二分音符三条符尾排开算对")
    check(len(flag_position_errors(flag_xml("eighth"), flag_svg(""))) == 1,
          "旧版只画符干不画符尾（八分音符少一条符尾）被点名")
    bad_n = ('<path class="flag" data-flags="1" data-type="16th" d="M240 56q12 5 7 13"/>')
    e = flag_position_errors(flag_xml("16th"), flag_svg(bad_n))
    check(len(e) == 1 and "data-flags" in e[0][0],
          "十六分音符只报 1 条（data-flags 不符）被点名")
    e = flag_position_errors(flag_xml("16th"), flag_svg(two.replace("8", "8", 1).replace(
        'M240 64', 'M240 56')))
    check(len(e) == 1 and "挂点" in e[0][0],
          "两条符尾叠在同一挂点（没按 8px 排开）被点名")
    e = flag_position_errors(
        flag_xml("16th"),
        flag_svg('<path class="flag" data-flags="2" data-type="16th" '
                 'd="M240 56q12 5 7 13"/>'))
    check(len(e) == 1 and "子段数" in e[0][0],
          "data-flags 写 2 但路径只有 1 段（只报数不画）被点名")
    e = flag_position_errors(
        flag_xml("eighth"),
        flag_svg('<path class="flag" data-flags="1" data-type="eighth" '
                 'd="M234 56q12 5 7 13"/>'))
    check(len(e) == 1 and "起点横坐标" in e[0][0],
          "符尾没挂在符干上（横坐标偏出符干）被点名")
    e = flag_position_errors(
        flag_xml("eighth"),
        flag_svg('<path class="flag" data-flags="1" data-type="eighth" '
                 'd="M240 90q12 5 7 13"/>'))
    check(len(e) == 1 and "挂点纵坐标" in e[0][0],
          "符尾画在符头那端而不是符干末端被点名")
    e = flag_position_errors(
        flag_xml("eighth"),
        flag_svg('<path class="flag" data-flags="1" data-type="eighth" '
                 'd="M240 56q12 -5 7 -13"/>'))
    check(len(e) == 1 and "朝符头方向弯" in e[0][0],
          "符干朝上却把符尾朝上弯（弯反方向）被点名")
    e = flag_position_errors(
        flag_xml("eighth"),
        flag_svg('<path class="flag" data-flags="1" data-type="eighth" '
                 'd="M240 56q-12 5 -7 13"/>'))
    check(len(e) == 1 and "右侧" in e[0][0],
          "符尾镜像到符干左侧被点名")
    e = flag_position_errors(flag_xml("quarter"), flag_svg(one))
    check(len(e) == 1 and "不该有符尾" in e[0][0],
          "四分音符多画符尾被点名")
    e = flag_position_errors(flag_xml("eighth", beamed=True), flag_svg(one))
    check(len(e) == 1 and "不该有符尾" in e[0][0],
          "带连梁的八分音符多画符尾被点名")
    down_svg = flag_svg(
        '<path class="flag" data-flags="1" data-type="eighth" '
        'd="M252 104q12 -5 7 -13"/>', cy=70, stem=("252", "70", "104"))
    check(flag_position_errors(flag_xml("eighth"), down_svg) == [],
          "符干朝下时符尾挂在下方末端、朝右上弯也算对")
    # 连音线（#122）。合成素材按布局口径手算坐标：一行 4 小节、谱表顶线
    # y_top=60（_STAFF_TOP 40 + 20），高音谱表底线 E4=sy+40，每音级 5px；
    # C4=110、D4=105、E4=100、F4=95、C5=75、D5=70。一小节两颗四分音（各 480、
    # total 960、可用 100px）→ x=246、296；四颗 → x=246、271、296、321。
    def slur_xml(body, parts_body=None):
        return ET.fromstring(
            '<score-partwise><part id="P1">%s</part></score-partwise>'
            % (body if parts_body is None else parts_body))

    def slur_meas(inner, num="1"):
        return ('<measure number="%s"><attributes><staves>1</staves>'
                '<clef><sign>G</sign><line>2</line></clef></attributes>%s'
                '</measure>' % (num, inner))

    def slur_note(step, octv, dur, slur="", lyric="", typ="quarter"):
        sl = "<notations>%s</notations>" % slur if slur else ""
        return ("<note><pitch><step>%s</step><octave>%s</octave></pitch>"
                "<duration>%s</duration><voice>1</voice><type>%s</type>%s%s"
                "</note>" % (step, octv, dur, typ, lyric, sl))

    def slur_svg(paths):
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>'
            % "".join('<path class="slur" d="%s"/>' % d for d in paths))

    lyr_a = "<lyric><syllabic>begin</syllabic><text>a</text></lyric>"
    lyr_x = "<lyric><extend/></lyric>"
    c4_lyr = slur_xml(slur_meas(
        slur_note("C", 4, 480, '<slur type="start" number="1"/>', lyr_a) +
        slur_note("D", 4, 480, '<slur type="stop" number="1"/>', lyr_x)))
    good_up = "M246 90 Q271 69 296 85"
    check(slur_position_errors(c4_lyr, slur_svg([good_up])) == [],
          "带歌词起音的连音线一律在符头上方 20px、弧顶再外移 16px 且居中")
    old_fix = "M246 90 Q271 74 296 85"
    e = slur_position_errors(c4_lyr, slur_svg([old_fix]))
    check(len(e) == 1 and "第 1 段" in e[0][0] and "上方" in e[0][0],
          "旧版固定控制点 y=起音 y-36（不随止音高度、弧顶偏高）被点名")
    check(len(slur_position_errors(c4_lyr, slur_svg([]))) == 1,
          "整条连音线漏画（段数 1/0）被点名")
    old_above_cross = "M246 90 Q271 74 296 85"
    two_lyr = slur_xml(slur_meas(
        slur_note("C", 4, 480, '<slur type="start" number="1"/>', lyr_a) +
        slur_note("D", 4, 480, '<slur type="stop" number="1"/>')))
    two_good = slur_svg(["M246 90 Q271 69 296 85"])
    check(slur_position_errors(two_lyr, two_good) == [],
          "歌词起音在上方且弧顶落在两端更低一侧（止音 D4 更高→控制点按 D4）")
    check(len(slur_position_errors(two_lyr, slur_svg([old_above_cross]))) == 1,
          "旧版两音弧仍用起音高度定弧顶、压到符干被点名")
    c4_nolyr = slur_xml(slur_meas(
        slur_note("C", 4, 480, '<slur type="start" number="1"/>') +
        slur_note("D", 4, 480, '<slur type="stop" number="1"/>')))
    below_good = "M246 130 Q271 146 296 125"
    check(slur_position_errors(c4_nolyr, slur_svg([below_good])) == [],
          "无歌词、符干朝上（C4=110>80）→ 连音线落在符头下方，弧顶再往下 16px")
    e = slur_position_errors(c4_nolyr, slur_svg([good_up]))
    check(len(e) == 1 and "下方" in e[0][0],
          "符干朝上却把弧线画在上方（压住符干）被点名")
    c5_nolyr = slur_xml(slur_meas(
        slur_note("C", 5, 480, '<slur type="start" number="1"/>') +
        slur_note("D", 5, 480, '<slur type="stop" number="1"/>')))
    check(slur_position_errors(c5_nolyr, slur_svg(["M246 55 Q271 34 296 50"])) == [],
          "符干朝下（C5=75<=80）无歌词 → 连音线在上方")
    below_force = slur_xml(slur_meas(
        slur_note("C", 4, 480, '<slur type="start" number="1" placement="below"/>', lyr_a) +
        slur_note("D", 4, 480, '<slur type="stop" number="1"/>', lyr_x)))
    check(slur_position_errors(below_force, slur_svg([below_good])) == [],
          "placement=below 压过「带歌词一律上方」，弧线落在下方")
    above_force = slur_xml(slur_meas(
        slur_note("C", 4, 480, '<slur type="start" number="1" placement="above"/>') +
        slur_note("D", 4, 480, '<slur type="stop" number="1"/>')))
    check(slur_position_errors(above_force, slur_svg([good_up])) == [],
          "placement=above 压过符干对侧，符干朝上也画在上方")
    nest_xml = slur_xml(slur_meas(
        slur_note("C", 4, 480, '<slur type="start" number="1"/>') +
        slur_note("D", 4, 480, '<slur type="start" number="2"/>') +
        slur_note("E", 4, 480, '<slur type="stop" number="2"/>') +
        slur_note("F", 4, 480, '<slur type="stop" number="1"/>')))
    nest_good = ["M271 125 Q283 141 296 120", "M246 130 Q283 146 321 115"]
    check(slur_position_errors(nest_xml, slur_svg(nest_good)) == [],
          "同声部两条嵌套连音线（number 1/2）按号配对、内圈先合拢")
    e = slur_position_errors(nest_xml, slur_svg([nest_good[0]]))
    check(len(e) == 1 and "段数" in e[0][0],
          "只按 voice 当键让外圈（number 1）被覆盖丢段，被段数点名")
    e = slur_position_errors(nest_xml, slur_svg([nest_good[1], nest_good[0]]))
    check(len(e) == 2,
          "嵌套两段输出顺序颠倒（外圈先于内圈）被逐段点名")
    orphan = slur_xml(slur_meas(
        slur_note("D", 4, 480, '<slur type="stop" number="1"/>')))
    check(slur_position_errors(orphan, slur_svg([])) == [],
          "孤立 stop（无起音）按规范不画幽灵弧")
    e = slur_position_errors(orphan, slur_svg(["M222 85 Q234 69 246 85"]))
    check(len(e) == 1 and "段数" in e[0][0],
          "旧版对孤立 stop 编造的 nx-24 短弧被段数点名")
    cross_meas = slur_xml(slur_meas(
        slur_note("C", 4, 480, '<slur type="start" number="1"/>'), "1") +
        slur_meas(slur_note("D", 4, 480, '<slur type="stop" number="1"/>'), "2"))
    check(slur_position_errors(cross_meas, slur_svg(["M246 130 Q351 146 456 125"])) == [],
          "跨小节连音线按第二小节符头 x=456 收尾、弧顶仍在正中")
    five = "".join(slur_meas(slur_note("C", 4, 1920, typ="whole"), str(i)) for i in range(1, 4))
    five += slur_meas(slur_note("C", 4, 480, '<slur type="start" number="1"/>'), "4")
    five2 = slur_meas(slur_note("D", 4, 480, '<slur type="stop" number="1"/>'), "5")
    cross_sys = slur_xml(five + five2)
    xs_good = ["M876 130 Q927 146 978 130", "M234 320 Q240 336 246 315"]
    check(slur_position_errors(cross_sys, slur_svg(xs_good)) == [],
          "跨谱行连音线：行末画到右边界 12px 内、下一行从记谱区左端续上按谱表相对高度还原")
    e = slur_position_errors(cross_sys, slur_svg(["M222 275 Q234 259 246 275"]))
    check(len(e) == 1 and "段数" in e[0][0],
          "旧版换行清空列表只画 nx-24 幽灵弧（段数 2/1）被点名")
    nine = "".join(slur_meas(slur_note("C", 4, 1920, typ="whole"), str(i)) for i in range(1, 4))
    nine += slur_meas(slur_note("C", 4, 480, '<slur type="start" number="1"/>'), "4")
    nine += "".join(slur_meas(slur_note("C", 4, 1920, typ="whole"), str(i))
                    for i in range(5, 9))
    nine += slur_meas(slur_note("D", 4, 480, '<slur type="stop" number="1"/>'), "9")
    three_sys = slur_xml(nine)
    ts_good = ["M876 130 Q927 146 978 130",
               "M234 320 Q606 336 978 320",
               "M234 510 Q240 526 246 505"]
    check(slur_position_errors(three_sys, slur_svg(ts_good)) == [],
          "跨三行连音线：中间行整段续接（左端到右边界）、末行落到止音符头")
    e = slur_position_errors(three_sys, slur_svg([ts_good[0], ts_good[2]]))
    check(len(e) == 1 and "段数" in e[0][0],
          "跨三行少画中间续接段（段数 3/2）被点名")
    # 延音线（#123）。同一布局口径（y_top=60，C4=110、E4=100、C5=75、D5=70，
    # 一小节两颗四分音 x=246/296、跨小节 x=456），端点外移 14px、弧顶再外移
    # 14px；落侧与 slur 同规则，但配对键带音高（和弦各音不互相顶掉）。
    def tie_note(step, octv, dur, ev, lyric="", chord=False, typ="quarter"):
        # ev: [(type, placement)] -> 同时写 <tie> 与 <notations><tied>
        ties = "".join('<tie type="%s"/>' % t for t, _ in ev)
        tied = "".join('<tied type="%s"%s/>' % (
            t, (' placement="%s"' % p) if p else "") for t, p in ev)
        no = "<notations>%s</notations>" % tied if tied else ""
        ch = "<chord/>" if chord else ""
        return ("<note>%s<pitch><step>%s</step><octave>%s</octave></pitch>"
                "<duration>%s</duration><voice>1</voice><type>%s</type>%s%s%s"
                "</note>" % (ch, step, octv, dur, typ, lyric, ties, no))

    def tie_svg(paths):
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>'
            % "".join('<path class="tie" d="%s"/>' % d for d in paths))

    t_c4_pair = slur_xml(
        slur_meas(tie_note("C", 4, 480, [("start", "")]), "1") +
        slur_meas(tie_note("C", 4, 480, [("stop", "")]), "2"))
    t_below = "M246 124 Q351 138 456 124"
    check(tie_position_errors(t_c4_pair, tie_svg([t_below])) == [],
          "符干朝上的延音线落在符头下方 14px、弧顶再外移 14px 且居中")
    t_old_above = "M246 96 Q351 82 456 96"
    e = tie_position_errors(t_c4_pair, tie_svg([t_old_above]))
    check(len(e) == 1 and "第 1 段" in e[0][0] and "下方" in e[0][0],
          "旧版一律画上方（符干朝上时压住符干）被点名")
    check(len(tie_position_errors(t_c4_pair, tie_svg([]))) == 1,
          "整条延音线漏画（段数 1/0）被点名")
    t_lyr = slur_xml(
        slur_meas(tie_note("C", 4, 480, [("start", "")], lyric=lyr_a), "1") +
        slur_meas(tie_note("C", 4, 480, [("stop", "")]), "2"))
    check(tie_position_errors(t_lyr, tie_svg([t_old_above])) == [],
          "起音带歌词（下侧被歌词占住）→ 延音线一律上方，即使符干朝上")
    t_force = slur_xml(
        slur_meas(tie_note("C", 4, 480, [("start", "above")]), "1") +
        slur_meas(tie_note("C", 4, 480, [("stop", "below")]), "2"))
    # 落侧取起音的 placement：起音 C4 显式 above → 上方（96/82），
    # 止音上的 below 不参与（一条延音线的落侧由起音定）
    check(tie_position_errors(t_force, tie_svg([t_old_above])) == [],
          "placement 显式指定优先于符干对侧")
    t_down = slur_xml(
        slur_meas(tie_note("C", 5, 480, [("start", "below")]), "1") +
        slur_meas(tie_note("C", 5, 480, [("stop", "")]), "2"))
    check(tie_position_errors(t_down, tie_svg(["M246 89 Q351 103 456 89"])) == [],
          "符干朝下（C5=75<=80）时默认在上方，placement=below 可压到下方")
    # 和声：同声部同小节 C4 与 E4 两颗 chord，各带一条延音线（同 voice 1）。
    t_chord = slur_xml(
        slur_meas(tie_note("C", 4, 480, [("start", "")]) +
                  tie_note("E", 4, 480, [("start", "")], chord=True), "1") +
        slur_meas(tie_note("C", 4, 480, [("stop", "")]) +
                  tie_note("E", 4, 480, [("stop", "")], chord=True), "2"))
    chord_good = ["M246 124 Q351 138 456 124", "M246 114 Q351 128 456 114"]
    check(tie_position_errors(t_chord, tie_svg(chord_good)) == [],
          "和弦同声部两颗音各按音高配对成一条弧，终点高度各归各的")
    chord_old = ["M246 86 Q351 72 456 96", "M432 86 Q444 72 456 86"]
    e = tie_position_errors(t_chord, tie_svg(chord_old))
    check(len(e) == 2 and "第 2 段" in e[1][0],
          "旧版只按 voice 配对：前一颗的起音被后一颗顶掉、后一颗退化成幽灵短弧，被逐段点名")
    # 跨谱行：第 4 小节 C4 起、第 5 小节 C4 止（第二行 y_top=250，C4=300）。
    t_cross = slur_xml(
        slur_meas(tie_note("C", 4, 1920, [], typ="whole"), "1") +
        slur_meas(tie_note("C", 4, 1920, [], typ="whole"), "2") +
        slur_meas(tie_note("C", 4, 1920, [], typ="whole"), "3") +
        slur_meas(tie_note("C", 4, 480, [("start", "")]), "4") +
        slur_meas(tie_note("C", 4, 480, [("stop", "")]), "5"))
    cross_good = ["M876 124 Q927 138 978 124", "M234 314 Q240 328 246 314"]
    check(tie_position_errors(t_cross, tie_svg(cross_good)) == [],
          "跨谱行延音线：行末画到右边界 12px 内、下一行从记谱区左端续接成第二段")
    t_cross_old = "M222 286 Q234 272 246 286"
    e = tie_position_errors(t_cross, tie_svg([t_cross_old]))
    check(len(e) == 1 and "段数" in e[0][0],
          "旧版换行清空列表只画 nx-24 幽灵短线（段数 2/1）被点名")
    t_orphan = slur_xml(slur_meas(tie_note("C", 4, 480, [("stop", "")])))
    check(tie_position_errors(t_orphan, tie_svg([])) == [],
          "孤立 stop（无起音）按规范不画幽灵弧")
    e = tie_position_errors(t_orphan, tie_svg([t_cross_old]))
    check(len(e) == 1 and "段数" in e[0][0],
          "旧版对孤立 stop 编造的 nx-24 短弧被段数点名")
    # 只有 <tie>（无 <notations>/<tied>）的外部 XML：退回 <tie> 成立。
    t_only = ET.fromstring(
        '<score-partwise><part id="P1">'
        '<measure number="1"><attributes><staves>1</staves>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        '<note><pitch><step>C</step><octave>4</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<tie type="start"/></note></measure>'
        '<measure number="2">'
        '<note><pitch><step>C</step><octave>4</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<tie type="stop"/></note></measure>'
        '</part></score-partwise>')
    check(tie_position_errors(t_only, tie_svg([t_below])) == [],
          "没有 <tied> 时退回音符直属 <tie> 仍能配对并核对几何")
    # 连梁（#124）：坐标按布局口径手算（单 part 单行 y_top=60、sy=60；
    # 小节原点 x0=150，音 x=246+int(已走时值/小节总时值*100)；符干朝上时
    # 符干 x=音 x-6、末端 y=ny-34）。C4=110、D4=105、G4=90、A4=85、C5=75。
    def beam_xml(body):
        return ET.fromstring(
            '<score-partwise><part id="P1">%s</part></score-partwise>' % body)

    def beam_note(step, octv, dur, beams, chord=False):
        bs = "".join('<beam number="%d">%s</beam>' % (num, st)
                     for num, st in beams)
        ch = "<chord/>" if chord else ""
        return ('<note>%s<pitch><step>%s</step><octave>%s</octave></pitch>'
                '<duration>%s</duration><voice>1</voice><type>eighth</type>%s'
                '</note>' % (ch, step, octv, dur, bs))

    def beam_svg(segs, raw_old=False):
        if raw_old:
            body = "".join(
                '<line class="beam" x1="%s" y1="%s" x2="%s" y2="%s" '
                'stroke-width="4"/>' % (a, b, c, d)
                for a, b, c, d in segs)
        else:
            body = "".join(
                '<line class="beam" data-level="%d" data-role="%s" '
                'x1="%d" y1="%d" x2="%d" y2="%d" stroke-width="4"/>' % seg
                for seg in segs)
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>' % body)

    # ① 三个八分音 C4-C4-D4 一组（时值 240 各）：x=246/279/312，
    #    符干 x=240/306，末端 76/76/71；中间音 raw=74 仍在符干末端上方。
    beam_grp = beam_xml(slur_meas(
        beam_note("C", 4, 240, [(1, "begin")]) +
        beam_note("C", 4, 240, [(1, "continue")]) +
        beam_note("D", 4, 240, [(1, "end")]), "1"))
    seg_grp = [(1, "run", 240, 76, 306, 71)]
    check(_beam_analysis(beam_grp)[0] == seg_grp,
          "同一组 3 个 <beam> 状态只还原成 1 条横跨组首尾符干的斜梁")
    check(beam_position_errors(beam_grp, beam_svg(seg_grp)) == [],
          "连梁几何：端点落在组首尾符干末端、按首尾高差倾斜算对")
    e = beam_position_errors(beam_grp, beam_svg(
        [(1, "run", 246, 76, 268, 76)]))
    check(len(e) == 1 and "第 1 段" in e[0][0],
          "旧版固定 22px 短线（从符头 x 起、同高）被逐段点名")
    e = beam_position_errors(beam_grp, beam_svg(
        [(1, "run", 246, 76, 268, 76)] * 3))
    check(len(e) == 1 and "段数" in e[0][0],
          "旧版每个 <beam> 画一段（3 条短线而非 1 条长梁）按段数点名")
    e = beam_position_errors(beam_grp, beam_svg(
        [(246, 76, 268, 76), (279, 76, 301, 76), (312, 71, 334, 71)],
        raw_old=True))
    check(len(e) == 1 and "几何属性" in e[0][0],
          "旧版连梁缺 data-level / data-role 被点名")
    check(len(beam_position_errors(beam_grp, beam_svg([]))) == 1,
          "整组连梁漏画（段数 1/0）被点名")
    # ② 两个十六分音：第 1 级梁 + 第 2 级梁向符头方向偏 8px（符干朝上→+8）。
    beam_x2 = beam_xml(slur_meas(
        beam_note("C", 4, 120, [(1, "begin"), (2, "begin")]) +
        beam_note("D", 4, 120, [(1, "end"), (2, "end")]), "1"))
    seg_x2 = [(1, "run", 240, 76, 290, 71),
              (2, "run", 240, 84, 290, 79)]
    check(beam_position_errors(beam_x2, beam_svg(seg_x2)) == [],
          "十六分音符两条梁：第 2 级梁向符头方向偏 8px 且与第 1 级同斜率")
    e = beam_position_errors(beam_x2, beam_svg(
        [(1, "run", 240, 76, 290, 71), (2, "run", 240, 76, 290, 71)]))
    check(len(e) == 1 and "第 2 段" in e[0][0],
          "旧版把第 2 级梁叠在第 1 级同一 y（十六分看起来像八分）被点名")
    # ③ 16-8-16：次梁两端各成钩形；16 分 x=246/271/321，符干 x=240/265/315。
    beam_hk = beam_xml(slur_meas(
        beam_note("C", 4, 120, [(1, "begin"), (2, "forward hook")]) +
        beam_note("C", 4, 240, [(1, "continue")]) +
        beam_note("C", 4, 120, [(1, "end"), (2, "backward hook")]), "1"))
    seg_hk = [(1, "run", 240, 76, 315, 76),
              (2, "forward hook", 240, 84, 252, 84),
              (2, "backward hook", 303, 84, 315, 84)]
    check(beam_position_errors(beam_hk, beam_svg(seg_hk)) == [],
          "forward hook 向组内后一个音、backward hook 向前一个音各伸 12px 算对")
    old_hk = beam_svg([(246, 76, 268, 76), (271, 76, 293, 76),
                       (321, 76, 343, 76)], raw_old=True)
    e = beam_position_errors(beam_hk, old_hk)
    check(len(e) == 1 and "几何属性" in e[0][0],
          "旧版不识钩形梁（16-8-16 全画成长 22px 的直梁）被点名")
    # ④ 混向组 A4+C5：离中线都 5px 平手 → 取先出现的 A4 → 都朝上。
    #    A4 末端 51、C5 末端 41（C5 虽然单独看应朝下，但同组必须朝上）。
    beam_mx = beam_xml(slur_meas(
        beam_note("A", 4, 240, [(1, "begin")]) +
        beam_note("C", 5, 240, [(1, "end")]), "1"))
    seg_mx = [(1, "run", 240, 51, 290, 41)]
    check(_beam_analysis(beam_mx)[0] == seg_mx,
          "符干朝向不统一的组按离中线最远者统一（平手取先出现 A4→朝上）")
    stem_mx_good = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<ellipse class="notehead" cx="246" cy="85"/>'
        '<line class="stem" x1="240" y1="85" x2="240" y2="51"/>'
        '<ellipse class="notehead" cx="296" cy="75"/>'
        '<line class="stem" x1="290" y1="75" x2="290" y2="41"/>'
        '</g></svg>')
    check(stem_direction_errors(beam_mx, stem_mx_good) == [],
          "连梁组强制统一符干方向后，C5 单独看该朝下的音朝上也算对")
    stem_mx_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<ellipse class="notehead" cx="246" cy="85"/>'
        '<line class="stem" x1="240" y1="85" x2="240" y2="51"/>'
        '<ellipse class="notehead" cx="296" cy="75"/>'
        '<line class="stem" x1="290" y1="75" x2="290" y2="109"/>'
        '</g></svg>')
    e = stem_direction_errors(beam_mx, stem_mx_bad)
    check(len(e) == 1 and "cy=75" in e[0][0],
          "同组里 C5 符干单独朝下（梁线另一侧）被符干方向判据点名")
    # ⑤ 组内中间音 G4 更高：首尾 C4 末端都是 76，中间 G4 末端 56，
    #    整条梁抬到 y=56 让开它（x=246/279/312，符干 x=240/273/306）。
    beam_cl = beam_xml(slur_meas(
        beam_note("C", 4, 240, [(1, "begin")]) +
        beam_note("G", 4, 240, [(1, "continue")]) +
        beam_note("C", 4, 240, [(1, "end")]), "1"))
    seg_cl = [(1, "run", 240, 56, 306, 56)]
    check(beam_position_errors(beam_cl, beam_svg(seg_cl)) == [],
          "组内中间音更高时整条梁整体外移到该音符干末端（y=56）不穿头")
    e = beam_position_errors(beam_cl, beam_svg(
        [(1, "run", 240, 76, 306, 76)]))
    check(len(e) == 1 and "第 1 段" in e[0][0],
          "梁线停在首尾高度（y=76）从 G4 符干中间穿过被点名")
    # ⑥ 和弦重复 beam：C4 与 E4 同音头各写 begin、D4 写 end，只算一个组、
    #    画一条梁（x=246/296 → 符干 240/290，末端 76/71）。
    beam_ch = beam_xml(slur_meas(
        beam_note("C", 4, 240, [(1, "begin")]) +
        beam_note("E", 4, 240, [(1, "begin")], chord=True) +
        beam_note("D", 4, 240, [(1, "end")]), "1"))
    seg_ch = [(1, "run", 240, 76, 290, 71)]
    check(beam_position_errors(beam_ch, beam_svg(seg_ch)) == [],
          "和弦成员重复写的 <beam> 合并成一个事件、只画一条梁")
    check(len(beam_position_errors(beam_ch, beam_svg(
        [(1, "run", 240, 76, 290, 71), (1, "run", 240, 76, 290, 71)]))) == 1,
          "旧版按 3 个 <beam> 元素叠画 3 条梁被段数点名")
    # ---- v1.313.0：歌词落位（#125）----
    # 4/4 两颗四分音 C4/D4：y_top=60、符头 x=246/271；文字「春」x=240、
    # extend 独占补位「—」x=267（均 x 偏左对齐），基线 staffY+62=122。
    def qn_xml(step, extra=""):
        # 高八度只为让这些歌词落位自测不触发 #132 的低音避让下移
        return ('<note><pitch><step>%s</step><octave>6</octave></pitch>'
                '<duration>480</duration><voice>1</voice><type>quarter</type>%s'
                '</note>' % (step, extra))

    def qn5_xml(step, extra=""):
        # 注记落位自测用中音区（C5~F5）：C6 的上加线会触发 #140 的注记抬升，
        # 那不是这几条注记坐标断言要测的形状（#140 另有独立自测）。
        return qn_xml(step, extra).replace("<octave>6</octave>",
                                           "<octave>5</octave>")
    ly_head = ('<score-partwise><part id="P1"><measure number="1">'
               '<attributes><divisions>480</divisions></attributes>')

    def lyr_svg(items):
        body = "".join(
            '<text class="lyric" x="%s" y="%s" font-size="13" data-verse="%s"'
            ' data-row="%s">%s</text>' % it for it in items)
        return ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg"><g>' +
                             body + '</g></svg>')

    ly_xml = ET.fromstring(
        ly_head + qn_xml("C", '<lyric number="1"><text>春</text></lyric>') +
        qn_xml("D", '<lyric number="1"><extend/></lyric>') +
        "</measure></part></score-partwise>")
    check(lyric_position_errors(ly_xml, lyr_svg([
        ("240", "122", "1", "0", "春"), ("292", "122", "1", "0", "—")])) == [],
        "歌词挂在对应符头正下方：文字 x-6、extend 补位「—」x-4、基线 staffY+62")
    check(len(lyric_position_errors(ly_xml, lyr_svg([
        ("246", "122", "1", "0", "春"), ("292", "122", "1", "0", "—")]))) == 1,
        "歌词不在符头正下方（x 错位）被点名")
    check(len(lyric_position_errors(ly_xml, lyr_svg([
        ("240", "102", "1", "0", "春"), ("292", "122", "1", "0", "—")]))) == 1,
        "歌词基线不在 staffY+62 被点名")
    check(len(lyric_position_errors(ly_xml, lyr_svg([
        ("240", "122", "1", "0", "春"), ("290", "122", "1", "0", "—")]))) == 1,
        "延音补位「—」按文字口径画成 x-6 被点名")
    check(len(lyric_position_errors(ly_xml, lyr_svg([
        ("240", "122", "1", "0", "春")]))) == 1,
        "漏画一条延音补位被点名")
    lv_xml = ET.fromstring(
        ly_head + qn_xml("C", '<lyric number="1"><text>春</text></lyric>'
                              '<lyric number="2"><text>spring</text></lyric>') +
        "</measure></part></score-partwise>")
    check(lyric_position_errors(lv_xml, lyr_svg([
        ("240", "122", "1", "0", "春"),
        ("240", "136", "2", "1", "spring")])) == [],
        "同音两段歌词按 number 各占一行（第二行下移 14px）")
    check(len(lyric_position_errors(lv_xml, lyr_svg([
        ("240", "122", "1", "0", "春"),
        ("240", "122", "2", "0", "spring")]))) >= 1,
        "两段歌词挤在同一行（旧版只留最后一条）被点名")
    # ---- v1.327.0：系统块高兜住墨迹（#139）----
    # ly_xml 是 1 系统 1 谱表无低音素材：part_h 仍是默认 150 → 块底 40+150=190，
    # yTop=60。谱线 y1=60 用来切系统片，符头 cy+5 是墨迹下沿。
    def blk_svg(cy):
        return ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>'
            '<line class="staff" x1="150" y1="60" x2="360" y2="60"/>'
            '<line class="staff" x1="150" y1="100" x2="360" y2="100"/>'
            '<ellipse class="notehead" cx="246" cy="%d" rx="6" ry="4"/>'
            '</g></svg>' % cy)
    check(system_block_errors(ly_xml, blk_svg(100)) == [],
          "墨迹下沿（cy+5=105）在块底 190 之内时不报错")
    check(len(system_block_errors(ly_xml, blk_svg(190))) == 1,
          "墨迹下沿（cy+5=195）越过块底 190 被点名")
    check(len(system_block_errors(ly_xml, ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<line class="staff" x1="150" y1="70" x2="360" y2="70"/>'
        '</g></svg>'))) == 1,
          "谱线不在 yTop=60 上、切不出系统片时被点名（不静默放过）")
    # ---- v1.313.0：和弦名 / 方向记号落位与避让（#125）----
    # 4/4 四颗四分音（x0=150，tick 0/480/960/1920 → 锚点 x=246/271/296/346）：
    # C major(49) 占 246..295；G major 锚点 271 冲突右移到 298..347；A minor
    # 带 offset 960（tick 1920）锚点 346 冲突（350+49 > 358）换第 1 行 x=346。
    ha_xml = ET.fromstring(
        ly_head +
        '<harmony><root><root-step>C</root-step></root><kind>major</kind></harmony>' +
        qn5_xml("C") +
        '<harmony><root><root-step>G</root-step></root><kind>major</kind></harmony>' +
        qn5_xml("D") +
        '<harmony><root><root-step>A</root-step></root>'
        '<kind>minor</kind><offset>960</offset></harmony>' +
        qn5_xml("E") + qn5_xml("F") +
        "</measure></part></score-partwise>")
    ha_exp = _expected_annotations(ha_xml)
    check([(e["text"], e["x"], e["y"], e["row"], e["tick"], e["offset"])
           for e in ha_exp] ==
          [("C major", 246, 38, 0, 0, 0), ("G major", 298, 38, 0, 480, 0),
           ("A minor", 309, 24, 1, 1920, 960)],
          "和弦名按 tick 落 x：锚点冲突右移 3px、offset 计入 tick、行尾换行的长名左移保留全文")

    def anns_to_svg(exp, tweak=None):
        body = []
        for i, e in enumerate(exp):
            e = dict(e)
            if tweak:
                tweak(i, e)
            if e["cls"] == "wedge":
                body.append(
                    '<path class="wedge" fill="none" d="%s" data-kind="wedge"'
                    ' data-wedge="%s" data-tick="%d" data-offset="%d"'
                    ' data-row="%d" data-staff="%d"/>' % (
                        _wedge_d(e),
                        str(e["wedge_type"]).replace("&", "&amp;").replace(
                            "<", "&lt;").replace(">", "&gt;").replace(
                            '"', "&quot;"),
                        e["tick"], e["offset"], e["row"], e["staff"]))
            else:
                txt = (e["text"].replace("&", "&amp;").replace("<", "&lt;")
                       .replace(">", "&gt;"))
                body.append(
                    '<text class="%s" x="%d" y="%d" font-size="11"'
                    ' data-kind="%s" data-tick="%d" data-offset="%d"'
                    ' data-row="%d" data-staff="%d">%s</text>' % (
                        e["cls"], e["x"], e["y"], e["kind"], e["tick"],
                        e["offset"], e["row"], e["staff"], txt))
        return ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg"><g>' +
                             "".join(body) + "</g></svg>")

    check(annotation_position_errors(ha_xml, anns_to_svg(ha_exp)) == [],
          "和弦名按拍位落位、冲突右移、行尾换行全套坐标与属性对账通过")
    check(len(annotation_position_errors(ha_xml, anns_to_svg(
        ha_exp, lambda i, e: e.update(x=212 + i * 40) if i >= 0 else None))) >= 3,
        "旧版固定格位 x=212+i*40 被逐条点名（不同拍位同一格）")
    check(len(annotation_position_errors(ha_xml, anns_to_svg(
        ha_exp, lambda i, e: e.update(x=296) if i == 2 else None))) >= 1,
        "忽略 <offset>（A minor 画到 tick 960 的 x=296）被点名")
    check(len(annotation_position_errors(ha_xml, anns_to_svg(
        ha_exp, lambda i, e: e.update(tick=960) if i == 2 else None))) >= 1,
        "data-tick 与 XML 拍位不符被点名")
    check(len(annotation_position_errors(ha_xml, anns_to_svg(
        ha_exp, lambda i, e: e.update(x=246) if i == 1 else None))) >= 2,
        "两条注记叠在同一 x（未避让）被坐标与重叠双点名")
    check(len(annotation_position_errors(ha_xml, anns_to_svg(
        ha_exp, lambda i, e: e.update(y=38) if i == 2 else None))) >= 1,
        "换行注记仍在第 0 行 y（未向上错行）被点名")
    # 方向记号：词 / 速度 / 力度按 tick 落位，楔形按起音落「<」/「>」、stop 不落笔。
    # 序列：tempo(0)、wedge crescendo(0)、wedge stop(0)、note C、dynamics p
    # 带 offset 480（tick 960）、note D、words Outro（tick 960）、note E/F。
    wd_xml = ET.fromstring(
        ly_head +
        '<direction placement="above"><direction-type><metronome>'
        '<beat-unit>quarter</beat-unit><per-minute>120</per-minute></metronome>'
        '</direction-type><sound tempo="120"/></direction>'
        '<direction placement="above"><direction-type>'
        '<wedge type="crescendo" number="1"/></direction-type></direction>'
        '<direction placement="above"><direction-type>'
        '<wedge type="stop" number="1"/></direction-type></direction>' +
        qn5_xml("C") +
        '<direction placement="above"><direction-type><dynamics><p/></dynamics>'
        '</direction-type><offset>480</offset></direction>' +
        qn5_xml("D") +
        '<direction placement="above"><direction-type><words>Outro</words>'
        '</direction-type></direction>' +
        qn5_xml("E") + qn5_xml("F") +
        "</measure></part></score-partwise>")
    wd_exp = _expected_annotations(wd_xml)
    check([(e["cls"], e["kind"], e["tick"], e["offset"], e["x"], e["y"], e["text"])
           for e in wd_exp] ==
          [("direction", "tempo", 0, 0, 246, 38, "♩=120"),
           ("wedge", "wedge", 0, 0, 284, 38, ""),
           ("direction", "dynamics", 960, 480, 305, 38, "p"),
           ("direction", "words", 960, 0, 315, 38, "Outro")],
          "方向记号按拍位落位：速度/楔形/力度(offset)/词依次避让成一行，楔形 stop 不落笔")
    check(annotation_position_errors(wd_xml, anns_to_svg(wd_exp)) == [],
          "方向记号（含楔形两段斜线）全套坐标与属性对账通过")
    check(_wedge_d(wd_exp[1]) == "M284 34 L302 29 M284 34 L302 39",
          "渐强记号是左窄右宽的两段斜线（宽 18、开口半高 5、中线在基线 -4）")
    check(len(annotation_position_errors(wd_xml, anns_to_svg(
        wd_exp, lambda i, e: e.update(x=212 + i * 34) if i >= 0 else None))) >= 4,
        "旧版方向固定格位 x=212+i*34 被逐条点名")
    check(len(annotation_position_errors(wd_xml, anns_to_svg(
        wd_exp, lambda i, e: e.update(x=271) if i == 2 else None))) >= 1,
        "力度记号忽略 <offset>（画到 tick 480 的 x=271）被点名")
    bad_stop = anns_to_svg(wd_exp)
    bad_stop[0].append(ET.fromstring(
        '<text class="direction" x="212" y="40" font-size="11">stop</text>'))
    check(len(annotation_position_errors(wd_xml, bad_stop)) >= 1,
        "楔形 stop 也落笔（旧版画成「>」水平线）被条数点名")
    # 大谱表第二谱表的方向记号保留 data-staff 归属。
    st2_xml = ET.fromstring(
        ly_head + '<direction placement="above"><direction-type><dynamics>'
        '<ff/></dynamics></direction-type><staff>2</staff></direction>' +
        qn_xml("C") + "</measure></part></score-partwise>")
    st2_exp = _expected_annotations(st2_xml)
    check(len(st2_exp) == 1 and st2_exp[0]["staff"] == 2 and
          st2_exp[0]["x"] == 246,
          "大谱表第二谱表的方向记号保留 <staff> 归属（data-staff=2）")
    # 四行注记：每行一个字宽 18*7=126 > 小节可用宽度 112，各占一行（行 0..3）；
    # 系统整体下移 13px（y_top=73），行 y = 51 / 37 / 23 / 9（字顶贴页面顶）。
    wide = ('<direction placement="above"><direction-type><words>%s</words>'
            '</direction-type></direction>')
    rh_xml = ET.fromstring(
        ly_head + wide % ("A" * 18) + wide % ("B" * 18) + wide % ("C" * 18) +
        wide % ("D" * 18) + qn5_xml("C") +
        "</measure></part></score-partwise>")
    rh_exp = _expected_annotations(rh_xml)
    check(_sys_extra(rh_xml) == [13] and
          [(e["row"], e["y"]) for e in rh_exp] ==
          [(0, 51), (1, 37), (2, 23), (3, 9)],
          "四行注记把系统整体下移 13px（字顶贴页面顶不裁切），行号向上递增")
    check(annotation_position_errors(rh_xml, anns_to_svg(rh_exp)) == [],
          "四行注记避让坐标与系统留白新口径一致")
    check(len(annotation_position_errors(rh_xml, anns_to_svg(
        rh_exp, lambda i, e: e.update(y=e["y"] + 13)))) >= 4,
        "仍按旧版 y（不下移留白）画四行注记被逐条点名")
    # ---- v1.314.0: 调号横排 / 拍号落位 / 临时记号 ----
    stk = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="keysig" x="194" y="65">#</text>'
        '<text class="keysig" x="194" y="80">#</text>'
        '</g></svg>')
    check(len(keysig_position_errors(treble2, stk)) == 1,
          "调号两枚挤在同一列 x=194（旧版 x 不前进）被点名")
    stk3 = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="keysig" x="194" y="95">b</text>'
        '<text class="keysig" x="194" y="80">b</text>'
        '<text class="keysig" x="194" y="100">b</text>'
        '</g></svg>')
    check(len(keysig_position_errors(bass3, stk3)) == 2,
          "低音 3 个降号也叠同一列被点名")
    ts_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><key><fifths>2</fifths></key>'
        '<time><beats>3</beats><beat-type>4</beat-type></time></attributes>'
        '</measure></part></score-partwise>')

    def ts_svg(items):
        body = "".join(
            '<text class="timesig" x="%s" y="%s" font-size="13">%s</text>' % it
            for it in items)
        return ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg"><g>' +
                             body + '</g></svg>')

    check(timesig_position_errors(ts_xml, ts_svg([
        ("224", "80", "3"), ("224", "98", "4")])) == [],
        "拍号接在调号后（x=224）、分子分母在 80/98 算对")
    check(len(timesig_position_errors(ts_xml, ts_svg([
        ("206", "80", "3"), ("206", "98", "4")]))) == 2,
        "拍号不接调号宽度（仍 x=206 压到调号）被点名")
    check(len(timesig_position_errors(ts_xml, ts_svg([
        ("224", "80", "4"), ("224", "98", "4")]))) == 1,
        "拍号分子数字不符被点名")
    check(len(timesig_position_errors(ts_xml, ts_svg([
        ("224", "80", "3"), ("224", "92", "4")]))) == 1,
        "拍号分母基线错位被点名")

    def acc_xml(body, fifths=0):
        key = ('<key><fifths>%d</fifths></key>' % fifths) if fifths else ''
        return ET.fromstring(
            '<score-partwise><part id="P1"><measure number="1">'
            '<attributes>%s</attributes>%s</measure></part></score-partwise>'
            % (key, body))

    def acc_note(step, alter, dur=480, extra=''):
        al = '' if alter is None else '<alter>%d</alter>' % alter
        return ('<note><pitch><step>%s</step>%s<octave>4</octave></pitch>'
                '<duration>%d</duration><voice>1</voice><type>quarter</type>%s'
                '</note>' % (step, al, dur, extra))

    def acc_svg(items):
        body = "".join(
            '<text class="accidental" x="%s" y="%s" font-size="15"'
            ' data-acc="%s">%s</text>' % it for it in items)
        return ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg"><g>' +
                             body + '</g></svg>')

    acc_x1 = acc_xml(acc_note("C", 1) + acc_note("C", 0))
    check(accidental_position_errors(acc_x1, acc_svg([
        ("227", "115", "sharp", "#"),
        ("277", "115", "natural", "\u266E")])) == [],
        "同小节 C# 后回 C 自然：升号 + 还原号（x-19）")
    check(len(accidental_position_errors(acc_x1, acc_svg([
        ("227", "115", "sharp", "#"),
        ("277", "115", "sharp", "#")]))) >= 1,
        "还原号画成升号被点名")
    check(len(accidental_position_errors(acc_x1, acc_svg([
        ("226", "115", "sharp", "#"),
        ("277", "115", "natural", "\u266E")]))) >= 1,
        "临时记号按旧版 x-20 画被点名")
    check(len(accidental_position_errors(acc_x1, acc_svg([
        ("227", "115", "sharp", "#")]))) == 1,
        "漏画还原号（旧版 alter==0 不画）被点名")
    acc_x2 = acc_xml(acc_note("C", 1) + acc_note("C", 1))
    check(accidental_position_errors(acc_x2, acc_svg([
        ("227", "115", "sharp", "#")])) == [],
        "同小节第二个 C# 不重复印（状态已升）")
    check(len(accidental_position_errors(acc_x2, acc_svg([
        ("227", "115", "sharp", "#"),
        ("277", "115", "sharp", "#")]))) == 1,
        "同小节重复印第二个升号被点名")
    # #145（v1.333.0）：带 <attributes> 的合成 XML 首小节是行首 header
    # （谱号 + 调号 + 拍号都在画），临时记号不得退回压进头部区——头部右缘
    # = max(谱号占位, 调号右缘, tsx + 数字宽 10)；G 谱号行首 = 150+14=164，
    # tsx = 150+44 = 194 → 右缘 206，于是 nx-19 = 227 落到 227（不变）；
    # 后面用例里 Eb 的 tsx = 150+44+3*9 = 221 → 右缘 243，还原号落 243。
    acc_x3 = acc_xml(acc_note("E", -1), fifths=-3)
    check(accidental_position_errors(acc_x3, acc_svg([])) == [],
        "调号已含的降 E 不再重复印 b")
    check(len(accidental_position_errors(acc_x3, acc_svg([
        ("243", "105", "flat", "b")]))) == 1,
        "调号已含的降音仍印 b 被点名")
    acc_x4 = acc_xml(acc_note("E", 0), fifths=-3)
    check(accidental_position_errors(acc_x4, acc_svg([
        ("243", "105", "natural", "\u266E")])) == [],
        "Eb 调里 E 自然要印还原号（旧版不画）")
    check(len(accidental_position_errors(acc_x4, acc_svg([
        ("227", "105", "natural", "\u266E")]))) == 1,
        "Eb 首音还原号退回 x=227 压住拍号被点名")
    acc_x5 = acc_xml(acc_note("C", 2) + acc_note("D", -2))
    check(accidental_position_errors(acc_x5, acc_svg([
        ("227", "115", "double-sharp", "\U0001D12A"),
        ("277", "110", "double-flat", "\U0001D12B")])) == [],
        "重升 / 重降按 x-19 与专用字形、data-acc 落位")
    check(len(accidental_position_errors(acc_x5, acc_svg([
        ("227", "115", "sharp", "#"),
        ("277", "110", "flat", "b")]))) >= 2,
        "重升 / 重降画成普通升 / 降被点名")
    acc_x6 = acc_xml(acc_note("C", 1) +
                     acc_note("D", 1, extra='<chord/>'))
    check(accidental_position_errors(acc_x6, acc_svg([
        ("227", "115", "sharp", "#"),
        ("218", "110", "sharp", "#")])) == [],
        "和弦同 x 两枚临时记号：后一枚左移 9px 让开")
    check(len(accidental_position_errors(acc_x6, acc_svg([
        ("227", "115", "sharp", "#"),
        ("227", "110", "sharp", "#")]))) >= 1,
        "和弦两枚叠在同一 x（未让开）被点名")
    # #145 新判据：头部右缘（谱号 + 调号 + 拍号）与临时记号不得字盒交叠。
    # 用 G 谱号 1 枚升号 + 3/4 的合成 XML：tsx = 150+44+9 = 203，右缘 = 203+12+10
    # = 225；首音 C5 的 nx = 150+96 = 246 → x = 227 ≥ 225 不触发。
    # 降 B 调（fifths=-2）首音 E 自然：tsx = 150+44+18 = 212 → 右缘 234，
    # nx-19 = 227 < 234 → 夹到 234。
    acc_x7 = acc_xml(acc_note("E", 0), fifths=-2)
    check(accidental_position_errors(acc_x7, acc_svg([
        ("234", "105", "natural", "\u266E")])) == [],
        "Bb 调首音还原号被头部右缘夹到 x=234（不压拍号）")
    check(len(accidental_position_errors(acc_x7, acc_svg([
        ("227", "105", "natural", "\u266E")]))) == 1,
        "Bb 调首音还原号停 x=227 压进头部区被点名")
    # 基线行为：无 <attributes> 时头部右缘为 0（不夹），x 保持 227。
    acc_x8 = acc_xml(acc_note("C", 1), fifths=0)
    check(accidental_position_errors(acc_x8, acc_svg([
        ("227", "115", "sharp", "#")])) == [],
        "无调号 / 拍号时头部右缘为 0，临时记号不被夹")
    # 独立尺子：抓「accidental 与 timesig 字盒交叠」——只读 SVG，不依赖期望模型。
    # 轻壳（无坐标 / 只有头元素没 accidental）不得空转成报错。
    acc_only = acc_svg([("227", "105", "natural", "\u266E")])
    check(accidental_header_overlap_errors(acc_only) == [],
          "独立尺子：SVG 只有 accidental 元素时零报错（不空转）")
    hdr_svg_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="timesig" x="233" y="80" font-size="13">4</text>'
        '<text class="accidental" x="227" y="80" font-size="15" '
        'data-acc="natural">\u266E</text></g></svg>')
    hdr_svg_ok = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="timesig" x="233" y="80" font-size="13">4</text>'
        '<text class="accidental" x="243" y="80" font-size="15" '
        'data-acc="natural">\u266E</text></g></svg>')
    check(len(accidental_header_overlap_errors(hdr_svg_bad)) == 1,
          "独立尺子抓出临时记号压住拍号字盒")
    check(accidental_header_overlap_errors(hdr_svg_ok) == [],
          "临时记号右移到拍号右侧后独立尺子零报错")
    # #146（v1.334.0）：#145 把拍号宽度写死成 10px，固定素材全是一位数拍号
    # 所以全绿；随机小曲的 12/8 里「12」占 2*0.55*13=14.3px，临时记号退回
    # tsx+10 正好压住它（200 份随机小曲 34 处）。按位数算：一位沿用 10，
    # 两位起每位 8px（> 7.15px）。-5 调号 tsx=150+44+5*9+12=251 → 右缘 267。
    check(_ts_digit_w(4, 4) == 10 and _ts_digit_w(12, 8) == 16,
          "拍号占位宽：一位数沿用 10px，两位数按每位 8px")
    acc_x9 = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><key><fifths>-5</fifths></key>'
        '<time><beats>12</beats><beat-type>8</beat-type></time>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        + acc_note("E", 0) + '</measure></part></score-partwise>')
    check(accidental_position_errors(acc_x9, acc_svg([
        ("267", "105", "natural", "\u266E")])) == [],
        "12/8 五位降号首音还原号按两位拍号宽夹到 x=267")
    check(len(accidental_position_errors(acc_x9, acc_svg([
        ("261", "105", "natural", "\u266E")]))) == 1,
        "12/8 首音还原号停在 x=261（旧版写死 10px 压「12」）被点名")
    hdr_svg_146_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="timesig" x="251" y="80" font-size="13">12</text>'
        '<text class="timesig" x="251" y="98" font-size="13">8</text>'
        '<text class="accidental" x="261" y="80" font-size="15" '
        'data-acc="natural">\u266E</text></g></svg>')
    hdr_svg_146_ok = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="timesig" x="251" y="80" font-size="13">12</text>'
        '<text class="timesig" x="251" y="98" font-size="13">8</text>'
        '<text class="accidental" x="267" y="80" font-size="15" '
        'data-acc="natural">\u266E</text></g></svg>')
    check(len(accidental_header_overlap_errors(hdr_svg_146_bad)) == 1,
          "独立尺子抓出两位数拍号「12」被临时记号压住")
    check(accidental_header_overlap_errors(hdr_svg_146_ok) == [],
          "两位数拍号右侧留出 16px 后独立尺子零报错")
    # #147（v1.335.0）：#142 演奏法外推必须与块高/歌词/上墨迹预算同尺。
    # 旧版外推只在绘制里算，块高预算仍按未外推的 ART_GAP+ext：
    # seed 18010 低音谱表下方 trill-mark 被推出块底（墨迹 384 > 块底 380）。
    def art147_xml(tie, step="C", octave=2, staves=2):
        clefs = ('<staves>2</staves>'
                 '<clef number="1"><sign>G</sign><line>2</line></clef>'
                 '<clef number="2"><sign>F</sign><line>4</line></clef>') if staves > 1 else \
                '<clef number="1"><sign>G</sign><line>2</line></clef>'
        st = "<staff>2</staff>" if staves > 1 else ""
        # #148：外推按真实弧段几何算，故必须有 stop 段；这里用同小节两颗
        # 同音延音线，第二颗带 trill-mark 并做 stop，弧端恰压到记号盒。
        t1 = '<tie type="start"/>' if tie else ''
        n1 = '<tied type="start"/>' if tie else ''
        t2 = '<tie type="stop"/>' if tie else ''
        n2 = '<tied type="stop"/>' if tie else ''
        return ET.fromstring(
            '<score-partwise><part id="P1"><measure number="1">'
            '<attributes><divisions>480</divisions><time><beats>4</beats>'
            '<beat-type>4</beat-type></time>%s</attributes>'
            '<note><pitch><step>%s</step><octave>%d</octave></pitch>'
            '<duration>480</duration><voice>1</voice>%s<type>quarter</type>%s'
            '<notations>%s</notations></note>'
            '<note><pitch><step>%s</step><octave>%d</octave></pitch>'
            '<duration>480</duration><voice>1</voice>%s<type>quarter</type>%s'
            '<notations>%s<ornaments><trill-mark/></ornaments></notations>'
            '</note></measure></part></score-partwise>'
            % (clefs, step, octave, t1, st, n1,
               step, octave, t2, st, n2))
    art147_lo = art147_xml(True)
    art147_lo0 = art147_xml(False)
    check(_art_push_by_note(art147_lo)[(0, 0, 0)][1] == (0, 7) and
          _art_push_by_note(art147_lo0)[(0, 0, 0)][1] == (0, 0),
          "下方延音线按 #149 精确文字盒外推 7px（[cx,cx+14]×[ay-6,ay+5]），无弧线为 0")
    check(_lyric_layout(art147_lo)[2][0][0] ==
          _lyric_layout(art147_lo0)[2][0][0] + 7,
          "块高预算并入 #142/#148/#149 外推量（旧版少 7px 让 trill-mark 越出块底）")
    art147_hi = art147_xml(True, "C", 6, 1)
    art147_hi0 = art147_xml(False, "C", 6, 1)
    check(_art_push_by_note(art147_hi)[(0, 0, 0)][1] == (6, 0) and
          _up_ink(art147_hi.find("part").find("measure"), 1, "G", 1,
                  _art_push_by_note(art147_hi)[(0, 0, 0)])[1][2] ==
          _up_ink(art147_hi0.find("part").find("measure"), 1, "G", 1,
                  _art_push_by_note(art147_hi0)[(0, 0, 0)])[1][2] - 6,
          "上方延音线的 trill-mark 同步计入向上墨迹（#149 精确盒外推 6px）")
    # ---- #149：精确记号盒 + 外推上限 14 + 横向让位 ----
    check(_art_boxes(["trill-mark"], 876) == [(876, 890, -6, 5)] and
          _art_boxes(["accent"], 246) == [(241, 251, -4, 4)],
          "精确记号盒与 _svg_artic_box 同源：文字向右占 14px、楔形 ±5")
    rig149 = [(True, 876, 130, 916, 130, 1), (True, 876, 155, 956, 155, 1)]
    dx149, p149 = _art_push_for(rig149, 1, 125, ["trill-mark"], 876)
    check(dx149 != 0 and p149 <= _ART_PUSH_MAX,
          "纵向外推超 14px 时改走横向让位，记号不脱离符头 30px")
    # 第二谱表向上弧必须计入 (staff-1)*gap，否则被镜像误当成越过系统顶
    grand149 = ET.fromstring(
        '<score-partwise><part id="P1">'
        '<measure number="1"><attributes><divisions>480</divisions>'
        '<staves>2</staves><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        '<note><pitch><step>B</step><octave>3</octave></pitch><duration>480</duration>'
        '<voice>3</voice><type>quarter</type><staff>2</staff>'
        '<notations><tied type="start"/></notations></note>'
        '<note><pitch><step>B</step><octave>4</octave></pitch><duration>480</duration>'
        '<voice>1</voice><type>quarter</type><staff>1</staff></note>'
        '</measure><measure number="2"><attributes><divisions>480</divisions></attributes>'
        '<note><pitch><step>B</step><octave>3</octave></pitch><duration>480</duration>'
        '<voice>3</voice><type>quarter</type><staff>2</staff>'
        '<notations><tied type="stop"/></notations></note>'
        '<note><pitch><step>B</step><octave>4</octave></pitch><duration>480</duration>'
        '<voice>1</voice><type>quarter</type><staff>1</staff></note>'
        '</measure></part></score-partwise>')
    check(all(top >= 0 for _x1, _x2, top in _arc_up_slices(grand149)[0]) and
          _sys_top_ink(grand149)[1] == [0],
          "_arc_up_slices 计入第二谱表偏移，不把 staff2 弧误抬注记（seed 18447）")
    # ---- v1.315.0: 谱名截断 / 小节号 / 小节线（框架族） ----
    check(_fit_part_name("Vocal") == "Vocal",
          "短谱名原样显示，不做无谓截断")
    check(_fit_part_name("Aftertouch Vocal").endswith("…") and
          _display_width(_fit_part_name("Aftertouch Vocal")) <= _PART_NAME_MAX,
          "超宽英文谱名按 7px/字符截断并补省略号（不压第一小节）")
    check(_fit_part_name("长" * 80).endswith("…") and
          _display_width(_fit_part_name("长" * 80)) <= _PART_NAME_MAX,
          "超宽中文谱名按 11px/字截断并补省略号")
    check("\n" not in _fit_part_name("Line\nBreak") and
          " " in _fit_part_name("Line\nBreak"),
          "谱名中的换行折成空格，不在 SVG <text> 中拆行")
    check(_fit_part_name("Line\nBreak") == "Line Break",
          "谱名空白压成单空格并去首尾（与文本谱页眉 / HTML <h3> / MusicXML 同源）")
    check(_display_name("  A\t\tB\n C  ") == "A B C",
          "连续 TAB / 换行 / 首尾空格压成单空格")
    check(_display_name("A\x01B\x7f C") == "AB C",
          "控制字符与 DEL 被丢掉（不把噪声塞进三端谱名）")
    fr_xml = ET.fromstring(
        '<score-partwise><part-list><score-part id="P1">'
        '<part-name>Aftertouch Vocal</part-name></score-part></part-list>'
        '<part id="P1"><measure number="1"><attributes><staves>1</staves>'
        '</attributes></measure></part></score-partwise>')
    fr_exp = _expected_framework(fr_xml)
    check([(e["text"], e["x"], e["y"]) for e in fr_exp["partname"]] ==
          [(_fit_part_name("Aftertouch Vocal"), 40, 66)],
          "谱名期望按截断后的显示文本落 x=40 y=66")
    check([(e["text"], e["x"], e["y"]) for e in fr_exp["measureno"]] ==
          [("1", 154, 52)],
          "小节号期望取自 XML <measure number> 并落 x=154 y=52")
    check([(e["x"], e["y1"], e["y2"], e["width"]) for e in fr_exp["barline"]] ==
          [(360, 60, 100, 3), (355, 60, 100, 1)],
          "终线期望为粗线 x=360 加左侧细线 x=355")

    def fw_svg(mut=None):
        el = []
        for e in fr_exp["partname"]:
            el.append('<text class="partname" x="%d" y="%d" font-size="13">%s</text>'
                      % (e["x"], e["y"], e["text"]))
        for e in fr_exp["measureno"]:
            el.append('<text class="measureno" x="%d" y="%d" font-size="10">%s</text>'
                      % (e["x"], e["y"], e["text"]))
        for e in fr_exp["barline"]:
            el.append('<line class="barline" x1="%d" y1="%d" x2="%d" y2="%d" '
                      'stroke-width="%d"/>' % (e["x"], e["y1"], e["x"], e["y2"], e["width"]))
        root = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg"><g>'
                             + "".join(el) + '</g></svg>')
        if mut:
            mut(root)
        return root

    def set_pn_text(r):
        r.find('.//*[@class="partname"]').text = "Aftertouch Vocal"

    def set_pn_y(r):
        r.find('.//*[@class="partname"]').set("y", "70")

    def set_mn_x(r):
        r.find('.//*[@class="measureno"]').set("x", "150")

    def set_mn_text(r):
        r.find('.//*[@class="measureno"]').text = "2"

    def thin_final(r):
        for e in r.findall('.//*[@class="barline"]'):
            e.set("stroke-width", "1")

    def short_bar(r):
        r.findall('.//*[@class="barline"]')[0].set("y2", "90")

    def drop_thin_final(r):
        r[0].remove(r.findall('.//*[@class="barline"]')[1])

    check(framework_position_errors(fr_xml, fw_svg()) == [],
          "谱名/小节号/小节线三族全套坐标对账通过")
    check(len(framework_position_errors(fr_xml, fw_svg(set_pn_text))) >= 1,
          "旧版印完整长谱名（压住第一小节）被点名")
    check(len(framework_position_errors(fr_xml, fw_svg(set_pn_y))) >= 1,
          "谱名 y 挪到谱表内被点名")
    check(len(framework_position_errors(fr_xml, fw_svg(set_mn_x))) >= 1,
          "小节号按旧版 x=150（贴小节左边界而非右移 4px）被点名")
    check(len(framework_position_errors(fr_xml, fw_svg(set_mn_text))) >= 1,
          "小节号文本与 XML measure number 不符被点名")
    check(len(framework_position_errors(fr_xml, fw_svg(thin_final))) >= 1,
          "终线画成普通单线（少粗线）被点名")
    check(len(framework_position_errors(fr_xml, fw_svg(short_bar))) >= 1,
          "小节线下端没盖住整个谱表被点名")
    check(len(framework_position_errors(fr_xml, fw_svg(drop_thin_final))) >= 1,
          "终线少了左侧细线（终止双线缺一条）被点名")
    # ---- v1.316.0：SVG 文本族控制字符折叠 ----
    ctl_ly_xml = ET.fromstring(
        ly_head + qn_xml("C", '<lyric number="1"><text>A\nB\tC\x7fD</text></lyric>') +
        "</measure></part></score-partwise>")
    check(lyric_position_errors(ctl_ly_xml, lyr_svg([
        ("240", "122", "1", "0", "A B C D")])) == [],
        "歌词里的换行/TAB/DEL 折成空格，与 SVG 显示口径一致")
    check(len(lyric_position_errors(ctl_ly_xml, lyr_svg([
        ("240", "122", "1", "0", "A\nB\tC\x7fD")]))) >= 1,
        "旧版把歌词控制字符原样塞进 SVG <text> 被点名")
    ctl_wd_xml = ET.fromstring(
        ly_head + '<direction placement="above"><direction-type><words>'
        'Sec\nA\tB</words></direction-type></direction>' +
        qn_xml("C") + "</measure></part></score-partwise>")
    check(annotation_position_errors(ctl_wd_xml, anns_to_svg(
        _expected_annotations(ctl_wd_xml))) == [],
        "方向记词的换行/TAB 折成空格后落位与文字均对账通过")
    check(len(annotation_position_errors(ctl_wd_xml, anns_to_svg(
        _expected_annotations(ctl_wd_xml),
        lambda i, e: e.update(text="Sec\nA\tB")))) >= 1,
        "旧版方向记词原样嵌入换行/TAB 被点名")
    ctl_ha_xml = ET.fromstring(
        ly_head + '<harmony><root><root-step>D</root-step></root>'
        '<kind text="\r7">major</kind></harmony>' +
        qn_xml("C") + "</measure></part></score-partwise>")
    check(_expected_annotations(ctl_ha_xml)[0]["text"] == "D 7",
          "和弦名 kind 属性里的控制字符同样折成空格")
    check(len(annotation_position_errors(ctl_ha_xml, anns_to_svg(
        _expected_annotations(ctl_ha_xml),
        lambda i, e: e.update(text="D\r7")))) >= 1,
        "旧版和弦名原样嵌入回车被点名")
    # ---- v1.317.0：长注记按小节右边界截断（与谱名同尺子，#129）----
    check(_fit_text_to_width("Outro", _ANN_RIGHT - 96) == "Outro",
          "短注记维持原文，不无谓补省略号")
    check(_fit_text_to_width("Csus4/G", 37) == "Csus…"
          and _display_width(_fit_text_to_width("Csus4/G", 37)) <= 37,
          "和弦名按可用宽度 37px 截断补省略号（Csus…）")
    check(_fit_text_to_width("超长中文段落名称" * 5, 112).endswith("…")
          and _display_width(_fit_text_to_width("超长中文段落名称" * 5, 112)) <= 112,
          "中文长段落按 112px 上限截断补省略号")
    long_words = "超长中文段落名称" * 5
    long_xml = ET.fromstring(
        ly_head + '<direction placement="above"><direction-type><words>%s'
        '</words></direction-type></direction>' % long_words +
        qn_xml("C") + "</measure></part></score-partwise>")
    long_exp = _expected_annotations(long_xml)
    check(len(long_exp) == 1 and long_exp[0]["text"] == _fit_text_to_width(long_words, 112)
          and long_exp[0]["x"] + long_exp[0]["width"] <= 150 + _MEAS_W,
          "长方向记词从锚点 96 起按小节右边界截断，不再越出第 1 小节")
    check(annotation_position_errors(long_xml, anns_to_svg(long_exp)) == [],
          "截断后的长注记全套坐标/文字/宽度对账通过")
    check(len(annotation_position_errors(long_xml, anns_to_svg(
        long_exp, lambda i, e: e.update(text=long_words,
                                        width=_display_width(long_words))))) >= 2,
          "旧版把长段落原样印出（越过小节右边界）被文字与几何双点名")
    check(_fit_part_name("Aftertouch Vocal") == _fit_text_to_width(
        "Aftertouch Vocal", _PART_NAME_MAX),
        "谱名与注记共用同一截断函数，不再各写一套")
    # 四行注记仍各占一行（不因截断而合并），只是文字补 … 且展示宽度收敛。
    check(len(rh_exp) == 4 and all(e["text"].endswith("…") for e in rh_exp)
          and all(e["width"] <= _ANN_RIGHT - 96 for e in rh_exp),
          "四行超宽注记仍分四行，文字按同尺子截断、展示宽度不越界")
    # ---- v1.318.0：歌词超宽按小节可用宽度截断并避让（#130）----
    check(_fit_text_to_width("春", _lyric_max_width()) == "春",
          "短歌词维持原文，不无谓补省略号")
    fat = "A" * 60
    fat_xml = ET.fromstring(
        ly_head + qn_xml("C", '<lyric number="1"><text>%s</text></lyric>' % fat) +
        "</measure></part></score-partwise>")
    fat_exp = _expected_lyrics(fat_xml)
    fat_show = _fit_text_to_width(fat, _lyric_max_width())
    check(len(fat_exp) == 1 and fat_exp[0]["text"] == fat_show
          and fat_exp[0]["x"] == 150 + _MEAS_W - 2 - _lyric_max_width()
          and fat_exp[0]["x"] + _display_width(fat_exp[0]["text"]) <= 150 + _MEAS_W - 2,
          "60 个 A 的长音节左缘夹到 156 再按 202px 截断补省略号")
    check(lyric_position_errors(fat_xml, lyr_svg([
        (str(fat_exp[0]["x"]), "122", "1", "0", fat_exp[0]["text"])])) == [],
          "截断后的长歌词坐标/文字对账通过")
    check(len(lyric_position_errors(fat_xml, lyr_svg([
        ("240", "122", "1", "0", fat)]))) >= 2,
          "旧版原样印 60 个 A（越过小节右边界）被文字与几何双点名")
    many = "超长歌词" * 30
    many_xml = ET.fromstring(
        ly_head + qn_xml("C", '<lyric number="1"><text>%s</text></lyric>' % many) +
        "</measure></part></score-partwise>")
    many_exp = _expected_lyrics(many_xml)
    check(len(many_exp) == 1
          and many_exp[0]["x"] == 156
          and _display_width(many_exp[0]["text"]) <= _lyric_max_width()
          and many_exp[0]["text"].endswith("…"),
          "中文超长歌词夹回 156 后按 202px 可用总宽截断并补省略号")
    two_xml = ET.fromstring(
        ly_head + qn_xml("A", '<lyric number="1"><text>%s</text></lyric>' % ("a" * 40)) +
        qn_xml("B", '<lyric number="1"><text>%s</text></lyric>' % ("b" * 40)) +
        "</measure></part></score-partwise>")
    two_exp = _expected_lyrics(two_xml)
    t40 = _fit_text_to_width("a" * 40, _lyric_max_width())
    t40b = _fit_text_to_width("b" * 40, _lyric_max_width())
    # 次条夹回 156 后仍与前段 [156,352) 重叠（max_left < b），截断到前段右缘 +1
    # 即 x=353，剩余 5px 连省略号（7px）都放不下 → 溢出换到下一视觉行（#133），
    # 独占可用宽度 202px，不再输出空串吞掉整条歌词。
    check(len(two_exp) == 2
          and two_exp[0]["x"] == 156 and two_exp[0]["row"] == 0
          and two_exp[0]["text"] == t40
          and two_exp[1]["x"] == 156 and two_exp[1]["row"] == 1
          and two_exp[1]["text"] == t40b
          and two_exp[1]["y"] == two_exp[0]["y"] + _LYRIC_ROW_STEP
          and two_exp[1]["x"] + _display_width(two_exp[1]["text"]) <= 358,
          "两条 280px 长歌词：首条夹回 156 截断，次条溢出换到下一行并印出文字")
    check(lyric_position_errors(two_xml, lyr_svg([
        (str(two_exp[0]["x"]), "122", "1", "0", two_exp[0]["text"]),
        (str(two_exp[1]["x"]), "136", "1", "1", two_exp[1]["text"])])) == [],
          "两条长歌词换行后不再叠字、几何对账通过")
    t40c = _fit_text_to_width("b" * 40, _lyric_max_width())
    e_two = lyric_position_errors(two_xml, lyr_svg([
        ("156", "122", "1", "0", t40), ("156", "122", "1", "0", t40c)]))
    check(any("同行歌词叠字" in e[0] for e in e_two),
          "两条 202px 歌词夹到同一左缘后叠字被独立几何尺子点名")
    # 单独验证避让：前段短（Hello 宽 35，区间 [240,275)），后段 280px 长歌词宽 280
    # 右移放不下（275+1+280 > 358）→ 夹回 156 撞前段 → 截断到 276，余宽 82px
    # → 10 个 w + …。
    hello_xml2 = ET.fromstring(
        ly_head + qn_xml("C", '<lyric number="1"><text>Hello</text></lyric>') +
        qn_xml("D", '<lyric number="1"><text>%s</text></lyric>' % ("w" * 40)) +
        "</measure></part></score-partwise>")
    hello_exp2 = _expected_lyrics(hello_xml2)
    check(len(hello_exp2) == 2 and hello_exp2[0]["x"] == 240
          and hello_exp2[0]["text"] == "Hello"
          and hello_exp2[1]["x"] == 276
          and hello_exp2[1]["text"] == "w" * 10 + "…"
          and 276 + _display_width(hello_exp2[1]["text"]) <= 358,
          "前段 Hello 不动，后段 280px 长歌词截断到前段右缘 +1 后按剩余宽度补省略号")
    check(len(lyric_position_errors(two_xml, lyr_svg([
        ("240", "122", "1", "0", "a" * 40), ("265", "122", "1", "0", "b" * 40)]))) >= 2,
          "旧版两条长歌词越界叠在一起被点名")
    # karaoke 场景：前段窄、后段长且右移放不下 → 夹回可用区间左缘
    hello_xml = ET.fromstring(
        ly_head + qn_xml("C", '<lyric number="1"><text>Hello</text></lyric>') +
        qn_xml("D", '<lyric number="1"><text>%s</text></lyric>' % ("w" * 40)) +
        "</measure></part></score-partwise>")
    hello_exp = _expected_lyrics(hello_xml)
    check(len(hello_exp) == 2 and hello_exp[0]["x"] == 240
          and hello_exp[0]["text"] == "Hello"
          and hello_exp[1]["x"] == 276
          and hello_exp[1]["text"] == _fit_text_to_width("w" * 40, 358 - 276),
          "前段 Hello 在原位，后段 280px 长歌词起笔 276→夹回 156 后截断不与前段叠字")
    check(lyric_position_errors(hello_xml, lyr_svg([
        ("240", "122", "1", "0", "Hello"),
        (str(hello_exp[1]["x"]), "122", "1", "0", hello_exp[1]["text"])])) == [],
          "夹回后的长歌词与前段互不叠字")
    last_xml = ET.fromstring(
        ly_head + qn_xml("C") + qn_xml("D") + qn_xml("E") +
        qn_xml("F", '<lyric number="1"><text>%s</text></lyric>' % ("z" * 30)) +
        "</measure></part></score-partwise>")
    last_exp = _expected_lyrics(last_xml)
    check(len(last_exp) == 1 and last_exp[0]["x"] == 156
          and last_exp[0]["text"] == _fit_text_to_width("z" * 30, _lyric_max_width())
          and last_exp[0]["x"] + _display_width(last_exp[0]["text"]) <= 150 + _MEAS_W - 2,
          "符头贴右缘的 210px 歌词夹到 156 再按 202px 截断补省略号")
    check(lyric_position_errors(last_xml, lyr_svg([
        (str(last_exp[0]["x"]), "122", "1", "0", last_exp[0]["text"])])) == [],
          "右缘夹回后的长歌词坐标/文字对账通过")
    check(len(lyric_position_errors(last_xml, lyr_svg([
        ("340", "122", "1", "0", "z" * 30)]))) >= 2,
          "旧版贴右缘歌词原样起笔越界被点名")
    check(PAIRS[0][0] == "pitch" and len(PAIRS) == 4,
          "计数判据表本身非空且覆盖四类逐元素符号（连梁另按语义段数核）")
    # ---- v1.319.0: SVG 属性值统一转义（data-wedge 等来自 MusicXML 字符串）----
    zw_xml = ET.fromstring(
        ly_head +
        '<direction placement="above"><direction-type>'
        '<wedge type="a&lt;b&amp;c&gt;&quot;d" number="1"/></direction-type>'
        '</direction>' + qn_xml("C") + "</measure></part></score-partwise>")
    zw_exp = _expected_annotations(zw_xml)
    zw_svg = anns_to_svg(zw_exp)
    check(zw_svg.find(".//*[@class=\"wedge\"]").get("data-wedge") ==
          zw_exp[0]["wedge_type"] == 'a<b&c>"d',
          "data-wedge 属性解码回原字符串（不同写法/转义不丢）")
    # 把整棵注记 SVG 序列化回原文（本库产出同样带实体转义），原文扫描应干净
    zw_text = ET.tostring(zw_svg, encoding="unicode")
    check(_scan_svg_attrs(zw_text) == [] and _scan_svg_attrs_xml(zw_text) == [],
          "注记 SVG 原文里 data-* 属性值无裸 < & 控制字符（原文扫描 + 逐属性严格解析双尺子）")
    # 旧版产出（data-wedge 原样拼入史）：含裸 < 的属性值必须被两把尺子点名。
    # 这里按旧版代码逐字节重建：'data-wedge="' + a.wedgeType + '"'
    old_bad = ('<svg xmlns="http://www.w3.org/2000/svg"><g>'
               '<path class="wedge" data-wedge="a<b&c" data-tick="0" d="M246 29"/></g></svg>')
    check(len(_scan_svg_attrs(old_bad)) == 1 and
          _scan_svg_attrs(old_bad)[0][0] == "data-wedge" and
          len(_scan_svg_attrs_xml(old_bad)) == 1,
          "旧版 data-wedge 属性值原样拼入（含裸 <）被原文扫描与严格解析双点名")
    old_bad2 = ('<svg xmlns="http://www.w3.org/2000/svg"><g>'
                '<path class="wedge" data-wedge="a&b" d="M246 29"/></g></svg>')
    check(len(_scan_svg_attrs(old_bad2)) == 1 and
          _scan_svg_attrs(old_bad2)[0][2] == "含裸 &",
          "旧版属性值裸 & 被点名（且不会被 &amp; 误伤）")
    old_bad3 = ('<svg xmlns="http://www.w3.org/2000/svg"><g>'
                '<path class="wedge" data-wedge="a&#1;b" d="M246 29"/></g></svg>')
    check(len(_scan_svg_attrs_xml(old_bad3)) == 1,
          "属性值里的控制字符（&#1;）同样不是合法 XML 属性值")
    tab_attr = ('<svg xmlns="http://www.w3.org/2000/svg"><g>'
                '<path class="wedge" data-wedge="a&#9;b" d="M246 29"/></g></svg>')
    check(len(_scan_svg_attrs(tab_attr)) == 1 and
          _scan_svg_attrs(tab_attr)[0][2].startswith("制表"),
          "属性值里的制表/换行/回车实体被点名（别的解析器一律折空格，值会漂）")
    old_bad4 = ('<svg xmlns="http://www.w3.org/2000/svg"><g>'
                '<path class="wedge" data-wedge="a<b&c>"d" data-tick="0" '
                'd="M246 29"/></g></svg>')
    check(len(_scan_svg_attrs_xml(old_bad4)) == 1,
          "属性值里带定界符 \" 的旧式输出也被严格解析点名（不被引号断句躲过）")
    ar_svg = ('<svg xmlns="http://www.w3.org/2000/svg"><g>'
              '<text class="artic" data-mark="x-a" x="246" y="129" font-size="11">x-a</text>'
              '<path class="flag" data-type="16th" d="M0 0"/></g></svg>')
    check(_scan_svg_attrs(ar_svg) == [] and _scan_svg_attrs_xml(ar_svg) == [],
          "演奏法 data-mark 与符尾 data-type 合法值不误报")

    # #132（v1.320.0）：歌词基线避让 + 独立几何碰撞尺子
    def _ly_svg(body):
        return ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg">' + body + '</svg>')

    old_hit = _ly_svg('<line class="ledger" x1="236" y1="110" x2="256" y2="110"/>'
                      '<ellipse class="notehead" cx="246" cy="110" rx="6" ry="4"/>'
                      '<text class="lyric" x="240" y="122" font-size="13">你</text>')
    e_old = lyric_collision_errors(old_hit)
    check(len(e_old) == 2 and any("歌词压住notehead" in x[0] for x in e_old)
          and any("歌词压住ledger" in x[0] for x in e_old),
          "旧式 C4 歌词压住符头/加线要报红：%s" % e_old)
    new_ok = _ly_svg('<line class="ledger" x1="236" y1="110" x2="256" y2="110"/>'
                     '<ellipse class="notehead" cx="246" cy="110" rx="6" ry="4"/>'
                     '<text class="lyric" x="240" y="130" font-size="13">你</text>')
    check(lyric_collision_errors(new_ok) == [], "下移 8px 后歌词不再压符头")
    stem_hit = _ly_svg('<line class="stem" x1="511" y1="79" x2="511" y2="115"/>'
                       '<text class="lyric" x="500" y="122" font-size="13">Hello</text>')
    e_stem = lyric_collision_errors(stem_hit)
    check(len(e_stem) == 1 and "歌词压住stem" in e_stem[0][0],
          "朝下符干压住长歌词要报红：%s" % e_stem)
    ledg_hit = _ly_svg('<line class="ledger" x1="236" y1="110" x2="256" y2="110"/>'
                       '<text class="lyric" x="240" y="122" font-size="13">你</text>')
    e_ledg = lyric_collision_errors(ledg_hit)
    check(len(e_ledg) == 1 and "歌词压住ledger" in e_ledg[0][0],
          "加线单独压住歌词也要报红：%s" % e_ledg)
    edge_ok = _ly_svg('<line class="ledger" x1="236" y1="110" x2="256" y2="110"/>'
                      '<text class="lyric" x="240" y="125" font-size="13">你</text>')
    check(lyric_collision_errors(edge_ok) == [], "歌词字顶与加线留 2px 不报红")

    def _low_xml(step, octv, with_lyric=True):
        ly = '<lyric number="1"><text>低</text></lyric>' if with_lyric else ''
        return ET.fromstring(
            '<score-partwise><part id="P1"><measure number="1">'
            '<attributes><divisions>480</divisions></attributes>'
            '<note><pitch><step>%s</step><octave>%d</octave></pitch>'
            '<duration>1920</duration><voice>1</voice><type>quarter</type>%s</note>'
            '</measure></part></score-partwise>' % (step, octv, ly))

    c4_xml, a3_xml = _low_xml('C', 4), _low_xml('A', 3)
    d_c4, g_c4, ph_c4, bh_c4, bs_c4 = _lyric_layout(c4_xml)
    check(d_c4[(0, 0, 1)] == 8 and g_c4[0][0] == _STAFF_GAP and ph_c4[0][0] == _PART_H,
          "C4 低音歌词下移 8px 且不撑开默认版式：%s" % d_c4)
    d_a3, _, _, _, _ = _lyric_layout(a3_xml)
    check(d_a3[(0, 0, 1)] == 18, "A3 低音多两条加线，歌词下移 18px：%s" % d_a3)
    e_c4 = _expected_lyrics(c4_xml)
    check(len(e_c4) == 1 and e_c4[0]["y"] == _STAFF_TOP + 20 + _LYRIC_BASE + 8,
          "C4 歌词期望基线 staffY+130：%s" % e_c4)
    no_ly = _low_xml('A', 3, False)
    d_no, g_no, ph_no, _, _ = _lyric_layout(no_ly)
    check(d_no == {(0, 0, 1): 0} and g_no[0][0] == _STAFF_GAP and ph_no[0][0] == _PART_H,
          "没有歌词的低音不下移、不撑开版式")

    # ---- v1.321.0：超宽歌词溢出换行，不再空串占位丢字（#133）----
    check(_place_lyric("b" * 40, False, 240, 358, 156, [(156, 352)]) is None,
          "同行余宽不足省略号时判定该视觉行放不下")
    check(_place_lyric("b" * 40, False, 240, 358, 156, []) is not None,
          "空行仍能排下超宽歌词，不误判换行")
    old_two = lyric_position_errors(two_xml, lyr_svg([
        ("156", "122", "1", "0", t40), ("353", "122", "1", "0", "")]))
    check(any("第 2 条歌词" in e[0] for e in old_two),
          "旧版次条空串占位在换行判据下被点名")
    three_xml = ET.fromstring(
        ly_head + qn_xml("A", '<lyric number="1"><text>%s</text></lyric>' % ("c" * 40)) +
        qn_xml("B", '<lyric number="1"><text>%s</text></lyric>' % ("d" * 40)) +
        qn_xml("C", '<lyric number="1"><text>%s</text></lyric>' % ("e" * 40)) +
        "</measure></part></score-partwise>")
    three_exp = _expected_lyrics(three_xml)
    check(len(three_exp) == 3
          and [e["row"] for e in three_exp] == [0, 1, 2]
          and all(e["text"].endswith("…") for e in three_exp),
          "三条超宽歌词依次落到三个视觉行，条条印出省略号")
    check(lyric_position_errors(three_xml, lyr_svg([
        (str(e["x"]), str(e["y"]), "1", str(e["row"]), e["text"])
        for e in three_exp])) == [],
          "三行溢出换行逐条对账通过")

    # ---- v1.323.0：同行避让的两处修正（#135）----
    # 甲：同一谱表同视觉行已占多段区间时，不重叠要「继续查更早的区间」，
    #     不能 break（旧版只看最后一段，第二声部的词叠在第一声部词上）。
    check(_place_lyric("甲", False, 240, 358, 156,
                       [(315, 326), (240, 251), (265, 276)])[0] == 252,
          "同行多段已占区间：与更早区间重叠要避让到 252（旧版 early-break 留在 240）")
    check(_place_lyric("甲", False, 240, 358, 156, [(315, 326)])[0] == 240,
          "只有更远处一段时不重叠就不动（保持原 x）")
    # 乙：大谱表两行歌词各自 row 0、各自避让（ranges 键带 staff），不互相顶到 252。
    def _two_staff_xml():
        return ET.fromstring(
            '<score-partwise><part id="P1"><measure number="1">'
            '<attributes><divisions>480</divisions><staves>2</staves>'
            '<clef number="1"><sign>G</sign><line>2</line></clef>'
            '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
            '<note><pitch><step>C</step><octave>5</octave></pitch><duration>480</duration>'
            '<voice>1</voice><type>quarter</type><staff>1</staff>'
            '<lyric number="1"><text>春</text></lyric></note>'
            '<note><pitch><step>D</step><octave>5</octave></pitch><duration>480</duration>'
            '<voice>1</voice><type>quarter</type><staff>1</staff>'
            '<lyric number="1"><text>夏</text></lyric></note>'
            '<note><pitch><step>E</step><octave>5</octave></pitch><duration>480</duration>'
            '<voice>1</voice><type>quarter</type><staff>1</staff>'
            '<lyric number="1"><text>秋</text></lyric></note>'
            '<note><pitch><step>F</step><octave>5</octave></pitch><duration>480</duration>'
            '<voice>1</voice><type>quarter</type><staff>1</staff>'
            '<lyric number="1"><text>冬</text></lyric></note>'
            '<backup><duration>1920</duration></backup>'
            '<note><pitch><step>C</step><octave>2</octave></pitch><duration>480</duration>'
            '<voice>2</voice><type>quarter</type><staff>2</staff>'
            '<lyric number="1"><text>甲</text></lyric></note>'
            '<note><pitch><step>D</step><octave>2</octave></pitch><duration>480</duration>'
            '<voice>2</voice><type>quarter</type><staff>2</staff>'
            '<lyric number="1"><text>乙</text></lyric></note>'
            '<note><pitch><step>E</step><octave>2</octave></pitch><duration>480</duration>'
            '<voice>2</voice><type>quarter</type><staff>2</staff>'
            '<lyric number="1"><text>丙</text></lyric></note>'
            '<note><pitch><step>G</step><octave>2</octave></pitch><duration>480</duration>'
            '<voice>2</voice><type>quarter</type><staff>2</staff>'
            '<lyric number="1"><text>丁</text></lyric></note>'
            '</measure></part></score-partwise>')
    ts_xml = _two_staff_xml()
    ts_exp = _expected_lyrics(ts_xml)
    check(len(ts_exp) == 8
          and [e["staff"] for e in ts_exp] == [1, 1, 1, 1, 2, 2, 2, 2]
          and [e["row"] for e in ts_exp] == [0, 0, 0, 0, 0, 0, 0, 0],
          "大谱表两行歌词各自 row 0：期望按 (staff,row) 分开、不共用容器")
    check(all(e["x"] == x for e, x in zip(ts_exp, (240, 265, 290, 315, 240, 265, 290, 315))),
          "大谱表两行歌词各自从 240 起排（不被另一行的占位挤到 252）")
    # v1.324.0（#136）：右移后复检所有已占区间，直到不重叠。
    rr = [(240, 251), (252, 263), (264, 275)]
    got = _place_lyric("\u4e00", False, 240, 358, 156, rr)
    check(got is not None and got[0] == 276 and got[1] == "\u4e00",
          "密集已占区间右移后复检：越过三段已占区间落到 276，不撞中段")
    got2 = _place_lyric("\u4e00\u4e8c", False, 240, 358, 156,
                        [(240, 251), (252, 263), (264, 275)])
    check(got2 is None or got2[0] + _display_width(got2[1]) <= 358,
          "密集已占区间截断后仍不越小节右边界")
    dense_xml = ET.fromstring(
        '<score-partwise version="4.0"><part-list><score-part id="P1">'
        '<part-name>G</part-name></score-part></part-list>'
        '<part id="P1"><measure number="1"><attributes><divisions>480</divisions>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<time><beats>4</beats><beat-type>4</beat-type></time></attributes>'
        + ''.join(
            '<note><pitch><step>%s</step><octave>5</octave></pitch>'
            '<duration>120</duration><voice>1</voice><type>16th</type>'
            '<staff>1</staff><lyric number="1"><text>%s</text></lyric></note>'
            % (st, txt)
            for st, txt in zip('CDEFGABC', '\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b'))
        + '<backup><duration>960</duration></backup>'
        + ''.join(
            '<note><pitch><step>%s</step><octave>4</octave></pitch>'
            '<duration>120</duration><voice>2</voice><type>16th</type>'
            '<staff>1</staff><lyric number="1"><text>%s</text></lyric></note>'
            % (st, txt)
            for st, txt in zip('CDEFGABC', '\u5b50\u4e11\u5bc5\u536f\u8fb0\u5df3\u5348\u672a'))
        + '</measure></part></score-partwise>')
    d_exp = _expected_lyrics(dense_xml)
    d_rows = {}
    for e in d_exp:
        d_rows.setdefault((e["group"], e.get("staff", 1), e["row"]), []).append(
            (e["x"], e["x"] + _display_width(e["text"]), e["text"]))
    d_overlap = 0
    for items in d_rows.values():
        for a, b in zip(sorted(items), sorted(items)[1:]):
            if b[0] < a[1]:
                d_overlap += 1
    check(len(d_exp) == 16 and all(e["text"] for e in d_exp) and d_overlap == 0,
          "密集双声部期望 16 字全非空的、按 (staff,row) 分组零叠字")
    d_svg = ET.Element("svg")
    for e in d_exp:
        ET.SubElement(d_svg, "text", {"class": "lyric", "x": str(e["x"]),
                                      "y": str(e["y"]), "data-verse": "1",
                                      "data-row": str(e["row"])}).text = e["text"]
    d_bad = ET.fromstring(ET.tostring(d_svg, encoding="unicode"))
    # 直接改第 5 条期望 SVG 的 x 与第 4 条相同，独立尺子必须报「同行歌词叠字」
    els = [el for el in d_bad.iter() if (el.get("class") or "") == "lyric"]
    els[4].set("x", els[3].get("x"))
    d_errs = lyric_position_errors(dense_xml, d_bad)
    check(any(e[0] == "同行歌词叠字" for e in d_errs),
          "独立尺子能抓出密集双声部右移后的同行叠字（旧版 6 处）")
    # ---- v1.326.0：跨谱表避让（#138）----
    # 甲：上一行谱表歌词带与下一行谱表向上伸出顶线的墨迹（低音谱表朝上
    #     符干 / 符头）横向交叠时，gap 必须撑到墨迹顶在歌词带下沿之外。
    xs_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions><staves>2</staves>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        '<note><pitch><step>C</step><octave>5</octave></pitch><duration>480</duration>'
        '<voice>1</voice><type>quarter</type><staff>1</staff>'
        '<lyric number="1"><text>五</text></lyric></note>'
        '<backup><duration>480</duration></backup>'
        '<note><pitch><step>C</step><octave>3</octave></pitch><duration>480</duration>'
        '<voice>2</voice><type>quarter</type><staff>2</staff></note>'
        '</measure></part></score-partwise>')
    _, g_xs, _, _, _ = _lyric_layout(xs_xml)
    check(g_xs[0][0] > _STAFF_GAP,
          "下一谱表朝上符干压到上一谱表歌词带时撑开 gap：%s" % g_xs[0][0])
    # 乙：下一谱表没有向上越出顶线的墨迹时，不再由碰撞撑 gap；但 #150 起
    # 歌词自己带 drop（C5 符干朝下，drop=3）时仍按歌词带下沿 +4 撑到 71
    # （旧版 maxStaves=1 跳过，停在 64，歌词底 67 已压线）。
    xs2_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions><staves>2</staves>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        '<note><pitch><step>C</step><octave>5</octave></pitch><duration>480</duration>'
        '<voice>1</voice><type>quarter</type><staff>1</staff>'
        '<lyric number="1"><text>五</text></lyric></note>'
        '<backup><duration>480</duration></backup>'
        '<note><pitch><step>C</step><octave>2</octave></pitch><duration>480</duration>'
        '<voice>2</voice><type>quarter</type><staff>2</staff></note>'
        '</measure></part></score-partwise>')
    _, g_xs2, _, _, _ = _lyric_layout(xs2_xml)
    check(g_xs2[0][0] == _LYRIC_BASE + 3 + _LYRIC_INK_BOT + 4,
          "没有向上墨迹时 gap 按歌词带下沿 +4 撑到 71（旧版停在 64）：%s" % g_xs2[0][0])
    # ---- v1.338.0：大谱表里多视觉行歌词撑开 gap（#150）----
    # staff1 四个音：第一音挂 20 字长词占满 row 0，后三音被同行避让挤到
    # row 1（视觉行 2 行）；staff2 没有歌词。旧版 `drop > 0 && st < maxStaves`
    # 因 maxStaves=1 整段跳过，gap 停在 64；新版按 staffCount=2 撑到
    # LYRIC_BASE + 14 + LYRIC_INK_BOT + 4 = 82。无歌词对照保持 64。
    def _gl150(lyr):
        notes = "".join(
            '<note><pitch><step>G</step><octave>4</octave></pitch><duration>480</duration>'
            '<voice>1</voice><type>quarter</type><staff>1</staff>'
            + ('<lyric number="1"><text>%s</text></lyric>' % t if t else '')
            + '</note>' for t in lyr)
        return ET.fromstring(
            '<score-partwise><part id="P1"><measure number="1">'
            '<attributes><divisions>480</divisions><staves>2</staves>'
            '<clef number="1"><sign>G</sign><line>2</line></clef>'
            '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
            + notes +
            '<backup><duration>1920</duration></backup>'
            '<note><pitch><step>C</step><octave>3</octave></pitch><duration>1920</duration>'
            '<voice>2</voice><type>whole</type><staff>2</staff></note>'
            '</measure></part></score-partwise>')
    _gl2_xml = _gl150(["超长的歌词句子用来把歌词带撑到特别宽看看",
                       "二", "三", "四"])
    _, g_gl2, _, _, _ = _lyric_layout(_gl2_xml)
    check(g_gl2[0][0] == _LYRIC_BASE + _LYRIC_ROW_STEP + _LYRIC_INK_BOT + 4,
          "大谱表 staff1 两视觉行歌词撑开 gap=82（旧版 maxStaves=1 不撑）：%s" % g_gl2[0][0])
    _, g_gl0, _, _, _ = _lyric_layout(_gl150(["", "", "", ""]))
    check(g_gl0[0][0] == _STAFF_GAP,
          "大谱表无歌词对照 gap 保持 64：%s" % g_gl0[0][0])
    # ---- v1.339.0：跨声部歌词避让（#151）与 #138 判据方向 ----
    # 上一 part 歌词带 vs 下一 part 向上墨迹：#138 只管同一 part 内相邻谱表，
    # part 之间旧版没有避让（seed 50031/50007/50029）。低音谱 C0 带歌词的
    # 上一 part 块高 176（歌词带底 152 + 4）；下一 part 高音 C6 全音符向上
    # 墨迹顶 -25 → 块高须提到 152 + 3 + 25 = 180（下一 part 顶线下移 4px）。
    def _cp_parts(p2step, p2oct, lyr=True):
        p1 = ('<part id="P1"><measure number="1"><attributes>'
              '<divisions>480</divisions>'
              '<clef number="1"><sign>F</sign><line>4</line></clef></attributes>'
              '<note><pitch><step>C</step><octave>0</octave></pitch>'
              '<duration>480</duration><voice>1</voice><type>quarter</type>'
              '<staff>1</staff>'
              + ('<lyric number="1"><text>五</text></lyric>' if lyr else '')
              + '</note></measure></part>')
        p2 = ('<part id="P2"><measure number="1"><attributes>'
              '<divisions>480</divisions>'
              '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
              '<note><pitch><step>%s</step><octave>%d</octave></pitch>'
              '<duration>480</duration><voice>1</voice><type>whole</type>'
              '<staff>1</staff></note></measure></part>' % (p2step, p2oct))
        return ET.fromstring(
            '<score-partwise><part-list>'
            '<score-part id="P1"><part-name>A</part-name></score-part>'
            '<score-part id="P2"><part-name>B</part-name></score-part>'
            '</part-list>' + p1 + p2 + '</score-partwise>')
    _, _, g_cp_pos, _, _ = _lyric_layout(_cp_parts("C", 6))
    check(g_cp_pos[0][0] == 152 + _LYRIC_CLEAR + 25,
          "跨声部：下一 part 高音 C6 向上墨迹把上一 part 块高撑到 180（旧版 176）：%s" % g_cp_pos[0][0])
    _, _, g_cp_ctl, _, _ = _lyric_layout(_cp_parts("C", 4))
    check(g_cp_ctl[0][0] == 20 + 152 + 4,
          "跨声部对照：下一 part 低音 C4 无向上墨迹，块高保持 176 不误撑：%s" % g_cp_ctl[0][0])
    _, _, g_cp_no, _, _ = _lyric_layout(_cp_parts("C", 6, lyr=False))
    # #159：无歌词时上一 part 的向下墨迹（C0 符头下缘 135）与下一 part 的
    # 向上墨迹（C6 全音符顶 -25）在旧块高 159 下本来就重叠 1px（135 > 159
    # - 25 = 134），旧判据没有这把尺子；#159 提到 163（135 + 3 + 25）。
    check(g_cp_no[0][0] == 163,
          "跨声部无歌词对照：低音墨迹 vs 高音墨迹也兜住（#159 块高 163）：%s"
          % g_cp_no[0][0])
    # #138 判据方向：歌词带下沿 + CLEAR <= 墨迹顶才跳过；旧版写成
    # lyricBottom <= inkTop + CLEAR（允许 3px 重叠仍跳过）。第 1 小节两视觉行
    # 歌词撑到 gap=85；第 2 小节低音谱 A3（全音符顶 -5）与末行带底 81 只差
    # CLEAR → 应撑到 81 + 3 + 5 = 89（旧版停在 85）。
    _sg_xml = ET.fromstring(
        '<score-partwise><part id="P1">'
        '<measure number="1"><attributes><divisions>480</divisions>'
        '<time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef>'
        '<staves>2</staves></attributes>'
        + ''.join(
            '<note><pitch><step>C</step><octave>5</octave></pitch>'
            '<duration>480</duration><voice>1</voice><type>quarter</type>'
            '<staff>1</staff><lyric number="1"><text>春</text></lyric>'
            '<lyric number="2"><text>风</text></lyric></note>'
            for _ in range(4))
        + '<backup><duration>1920</duration></backup>'
        '<note><pitch><step>C</step><octave>3</octave></pitch>'
        '<duration>1920</duration><voice>2</voice><type>whole</type>'
        '<staff>2</staff></note></measure>'
        '<measure number="2"><attributes><divisions>480</divisions></attributes>'
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<staff>1</staff><lyric number="1"><text>月</text></lyric>'
        '<lyric number="2"><text>风</text></lyric></note>'
        '<forward><duration>1440</duration></forward>'
        '<backup><duration>1920</duration></backup>'
        '<note><pitch><step>A</step><octave>3</octave></pitch>'
        '<duration>1920</duration><voice>2</voice><type>whole</type>'
        '<staff>2</staff></note></measure></part></score-partwise>')
    _, g_sg, _, _, _ = _lyric_layout(_sg_xml)
    check(g_sg[0][0] == 81 + _LYRIC_CLEAR + 5,
          "#138 判据方向：带底 81 与 A3 顶 -5 只差 CLEAR 时撑到 gap=89（旧版 85）：%s" % g_sg[0][0])
    # ---- v1.340.0：注记抬升按 part 自身墨迹（#152）----
    # 旧版 annLift 是整系统一把尺子（sysTopInk 取所有 part 向上墨迹的 max）：
    # 只要系统里任一 part 有高音越出顶线，每个 part 的注记都被按它抬走。
    # seed 50031 的 part1 自己的上沿只有 -20（C5 顶 -12 未与 ff 字盒底 -20
    # 相交），却被 part0 的高音抬到 y=230 压住自己的符头/加线；seed 50037
    # 的 part1 被自己的弧顶 -36 抬走 36 压住 tie。新版按 part 汇总各自的向上
    # 墨迹与上方弧线，只有本 part 的墨迹与注记真交叠才抬本 part 的注记。
    def _ann_parts(p1note, p2note, p2dir=None):
        def dirstr(t):
            return ('' if not t else
                    '<direction placement="above"><direction-type><words>%s</words>'
                    '</direction-type></direction>' % t)
        return ET.fromstring(
            '<score-partwise><part-list>'
            '<score-part id="P1"><part-name>A</part-name></score-part>'
            '<score-part id="P2"><part-name>B</part-name></score-part>'
            '</part-list>'
            '<part id="P1"><measure number="1"><attributes>'
            '<divisions>480</divisions>'
            '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
            + p1note + '</measure></part>'
            '<part id="P2"><measure number="1"><attributes>'
            '<divisions>480</divisions>'
            '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
            + dirstr(p2dir) + p2note + '</measure></part></score-partwise>')

    def _whole(st, oc):
        return ('<note><pitch><step>%s</step><octave>%d</octave></pitch>'
                '<duration>1920</duration><voice>1</voice><type>whole</type>'
                '<staff>1</staff></note>' % (st, oc))

    # 对照：part0 高音 C7 把系统顶墨迹抬到 60，part1 的 ff 在 x=246 与 part1
    # 自己的 C5（顶 -12）不相交（字盒底 -20 不低于 -12）→ part1 不抬，y=192。
    x_hi_ff = _ann_parts(_whole('C', 7), _whole('C', 5), 'ff')
    ti_hi_ff, lf_hi_ff = _sys_top_ink(x_hi_ff)
    check(ti_hi_ff == [60] and lf_hi_ff == [0] and
          _ann_lift_by_part(x_hi_ff) == {(0, 0): 0, (0, 1): 0},
          "#152 对照：part0 高音 C7 撑系统顶墨迹到 60，但 part1 注记不受它抬（lift=0）：%s %s"
          % (ti_hi_ff, _ann_lift_by_part(x_hi_ff)))
    ann_hi_ff = _expected_annotations(x_hi_ff)
    check(any(a["text"] == "ff" and a["y"] == 192 for a in ann_hi_ff),
          "#152 对照：part1 的 ff 落 y=192（不随 part0 高音抬）")
    # 自己的高音 C7 与 ff 真相交（顶 -60 低于字盒底 -20）→ part1 抬 60，y=159。
    x_self_hi = _ann_parts(_whole('C', 5), _whole('C', 7), 'ff')
    check(_ann_lift_by_part(x_self_hi) == {(0, 0): 0, (0, 1): 60} and
          _sys_top_ink(x_self_hi) == ([60], [60]),
          "#152：part1 自己的 C7（上伸 60）与 ff 相交 → 按 part 抬 60：%s %s"
          % (_sys_top_ink(x_self_hi), _ann_lift_by_part(x_self_hi)))
    check(any(a["text"] == "ff" and a["y"] == 159
              for a in _expected_annotations(x_self_hi)),
          "#152：part1 抬 60 后的 ff 基线 y=159")
    # 两边都有高音：part0 C8（-95）、part1 C7（-60）→ 系统 topInk 仍取最大 95，
    # 但 part1 的 lift 只按自己的 60（旧版整系统 95 把它多抬 35px）。
    x_both = _ann_parts(_whole('C', 8), _whole('C', 7), 'ff')
    check(_sys_top_ink(x_both) == ([95], [60]) and
          _ann_lift_by_part(x_both) == {(0, 0): 0, (0, 1): 60},
          "#152：两边都有高音时 topInk=95（系统）而 lift=60（按 part，旧版 95）：%s %s"
          % (_sys_top_ink(x_both), _ann_lift_by_part(x_both)))
    check(any(a["text"] == "ff" and a["y"] == 167
              for a in _expected_annotations(x_both)),
          "#152：两边高音不把 part1 的 ff 多抬 35px（旧版整系统 95）")
    # part0 高音 + part1 低音 C4（顶 +12，无向上墨迹）：part1 完全不抬，y=192。
    x_p0hi = _ann_parts(_whole('C', 7), _whole('C', 4), 'ff')
    check(_ann_lift_by_part(x_p0hi) == {(0, 0): 0, (0, 1): 0} and
          _sys_top_ink(x_p0hi) == ([60], [0]),
          "#152 对照：part1 自己的音符不高（C4）时即便 part0 高音也不抬：%s %s"
          % (_sys_top_ink(x_p0hi), _ann_lift_by_part(x_p0hi)))
    # ---- v1.340.1：注记抬升按 part 自身弧线（#153，v1.340.0 回归）----
    # v1.340.0 把上方弧线混进系统级 arcInk[sys]（top 已加 partOffset），
    # 注记抬升段又按 part 去迭代、把它减回 partOffset：part1 的弧顶（绝对
    # 位）被 part2 的 partOffset 减成 -166，pTop 暴涨、系统整块下移 137px
    # （seed 50041，281 处坐标错）。现在按 (sys, pi) 分开存，判注记只看本
    # part 自己的弧；弧顶统一到系统基准只给 sysTopInk 用。
    def _arc_part_xml(p1notes, p2body):
        return ET.fromstring(
            '<score-partwise><part-list>'
            '<score-part id="P1"><part-name>A</part-name></score-part>'
            '<score-part id="P2"><part-name>B</part-name></score-part>'
            '</part-list>'
            '<part id="P1"><measure number="1"><attributes>'
            '<divisions>480</divisions>'
            '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
            + p1notes + '</measure></part>'
            '<part id="P2"><measure number="1"><attributes>'
            '<divisions>480</divisions>'
            '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
            + p2body + '</measure></part></score-partwise>')

    def _half_tie(step, oc, typ):
        return ('<note><pitch><step>%s</step><octave>%d</octave></pitch>'
                '<duration>960</duration><voice>1</voice><type>half</type>'
                '<staff>1</staff><stem>up</stem>'
                '<tie type="%s"/><notations><tied type="%s"/></notations>'
                '</note>' % (step, oc, typ, typ))

    # part1 两个 C7 半音上行 tie（朝上弧顶 -76 越出顶线）；part2 的 ff
    # 在 x=296 与弧 [246,296] 相接：本 part 自己 C5 顶 -12 不低于字盒底
    # -20 → 不抬本 part；part1 的弧计入 sysTopInk（76）。旧版会把 part1
    # 的弧顶（绝对位 -76+0）拿 part2 的 partOffset 去减成 -232 当 pTop。
    x_arc = _arc_part_xml(
        _half_tie('C', 7, 'start') + _half_tie('C', 7, 'stop'),
        '<direction placement="above"><direction-type><words>ff</words>'
        '</direction-type></direction>'
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<duration>960</duration><voice>1</voice><type>half</type>'
        '<staff>1</staff><stem>up</stem></note>'
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<duration>960</duration><voice>1</voice><type>half</type>'
        '<staff>1</staff><stem>up</stem></note>')
    _ti_arc, _lf_arc = _sys_top_ink(x_arc)
    check(_lf_arc == [0] and _ann_lift_by_part(x_arc) == {(0, 0): 0, (0, 1): 0},
          "#153：part1 的上方弧不把 part2 的 ff 抬走（lift=0）：%s %s"
          % (_ti_arc, _ann_lift_by_part(x_arc)))
    check(_ti_arc == [76],
          "#153：系统顶墨迹仍按 part1 弧顶 + partOffset 计入（topInk=76）：%s" % _ti_arc)
    check(any(a["text"] == "ff" and a["y"] == 208
              for a in _expected_annotations(x_arc)),
          "#153：part2 的 ff 落回 y=208（旧版被抬成 159）")
    # 对照：part2 自己也有一条越顶线的圆滑线（C7 与 C7 之间的 slur）→
    # 只按 part2 自己的弧顶抬 part2 的注记（lift=4，与 part1 无关）。
    x_self_arc = _arc_part_xml(
        _half_tie('C', 7, 'start') + _half_tie('C', 7, 'stop'),
        '<direction placement="above"><direction-type><words>ff</words>'
        '</direction-type></direction>'
        '<note><pitch><step>C</step><octave>7</octave></pitch>'
        '<duration>960</duration><voice>1</voice><type>half</type>'
        '<staff>1</staff><stem>up</stem>'
        '<notations><slur type="start" number="1"/></notations></note>'
        '<note><pitch><step>C</step><octave>7</octave></pitch>'
        '<duration>960</duration><voice>1</voice><type>half</type>'
        '<staff>1</staff><stem>up</stem>'
        '<notations><slur type="stop" number="1"/></notations></note>')
    _ti_self, _lf_self = _sys_top_ink(x_self_arc)
    check(_lf_self == [83] and _ann_lift_by_part(x_self_arc) == {(0, 0): 0, (0, 1): 83},
          "#153：part2 自己的 C7 与 ff 相交 → 只按本 part 的 pTop 抬 83：%s %s"
          % (_ti_self, _ann_lift_by_part(x_self_arc)))
    # ---- v1.341.0：下一 part 注记带避开上一 part 向下墨迹（#154）----
    # 最小场景：part0 大谱表低音 C2（符头 [240,252] 底 129、下加线底 115，
    # 相对顶谱表顶线），part1 有 harmony（row 0）+ ff（row 1）在 x=246。
    # 旧版 part_h[0][0]=153，ff 落在 y=177（盒 168..179）压住下加线，
    # 和弦名落在 y=191（盒 182..193）压住符头与加线共 3 处；#154 按
    # need = bot + LYRIC_CLEAR + ANN_BASE + row*14 + 9 撑到 177。
    x_down = ET.fromstring(
        '<score-partwise version="4.0"><part-list>'
        '<score-part id="P1"><part-name>Piano</part-name></score-part>'
        '<score-part id="P2"><part-name>Chorus</part-name></score-part>'
        '</part-list>'
        '<part id="P1"><measure number="1"><attributes><divisions>480</divisions>'
        '<time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        '<note><rest/><duration>1920</duration><voice>1</voice>'
        '<type>whole</type><staff>1</staff></note>'
        '<note><pitch><step>C</step><octave>2</octave></pitch>'
        '<duration>1920</duration><voice>2</voice><type>whole</type>'
        '<staff>2</staff></note></measure></part>'
        '<part id="P2"><measure number="1"><attributes><divisions>480</divisions>'
        '<time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
        '<harmony><root><step>C</step></root><kind>major</kind></harmony>'
        '<direction placement="above"><direction-type><words>ff</words>'
        '</direction-type></direction>'
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<duration>1920</duration><voice>1</voice><type>whole</type>'
        '<staff>1</staff></note></measure></part></score-partwise>')
    _d_boxes = _down_ink(x_down.find('part/measure'), 2, 'F', 2)
    check((90, 102, 65) in _d_boxes and (86, 106, 61) in _d_boxes,
          "#154：_down_ink 按符头 / 下加线真实盒给出下沿：%s" % (_d_boxes,))
    _dd, _dg, _dp, _db, _ds = _lyric_layout(x_down)
    check(_dp == [[177, 150]] and
          [(a["text"], a["y"], a["row"]) for a in _expected_annotations(x_down)
           if a["group"][1] == 1] == [(" major", 215, 0), ("ff", 201, 1)],
          "#154：下一 part 注记带把上一 part 块高撑到 177（ff y=201）：%s" % (_dp,))
    _old_svg = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<ellipse class="notehead" cx="246" cy="184" rx="6" ry="4"/>'
        '<line class="ledger" x1="236" y1="174" x2="256" y2="174"/>'
        '<line class="ledger" x1="236" y1="184" x2="256" y2="184"/>'
        '<text class="harmony" x="246" y="191"> major</text>'
        '<text class="direction" x="246" y="177">ff</text></svg>')
    _new_svg = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<ellipse class="notehead" cx="246" cy="184" rx="6" ry="4"/>'
        '<line class="ledger" x1="236" y1="174" x2="256" y2="174"/>'
        '<line class="ledger" x1="236" y1="184" x2="256" y2="184"/>'
        '<text class="harmony" x="246" y="215"> major</text>'
        '<text class="direction" x="246" y="201">ff</text></svg>')
    check(len(system_top_errors(x_down, _old_svg)) == 3 and
          system_top_errors(x_down, _new_svg) == [],
          "#154：独立几何尺子抓出旧位 3 处压墨迹、新位 0 处")
    # 向下弧线切片（#154）：第 2 谱表的下方延音线要按向下落侧收，
    # 旧版 _arc_up_by_part 把相对本谱表的 ny 与含 staffOff 的 sy 比较，
    # 误把第 2 谱表下方弧判成上方，两种方向都漏slice。
    x_arc_down = ET.fromstring(
        '<score-partwise><part-list><score-part id="P1"><part-name>A</part-name>'
        '</score-part><score-part id="P2"><part-name>B</part-name></score-part>'
        '</part-list>'
        '<part id="P1"><measure number="1"><attributes><divisions>480</divisions>'
        '<staves>2</staves><clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        '<note><pitch><step>C</step><octave>3</octave></pitch><duration>960</duration>'
        '<voice>1</voice><type>half</type><staff>2</staff>'
        '<tie type="start"/><notations><tied type="start"/></notations></note>'
        '<note><pitch><step>C</step><octave>3</octave></pitch><duration>960</duration>'
        '<voice>1</voice><type>half</type><staff>2</staff>'
        '<tie type="stop"/><notations><tied type="stop"/></notations></note>'
        '</measure></part>'
        '<part id="P2"><measure number="1"><attributes><divisions>480</divisions>'
        '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
        '<note><pitch><step>C</step><octave>5</octave></pitch><duration>1920</duration>'
        '<voice>1</voice><type>whole</type><staff>1</staff></note>'
        '</measure></part></score-partwise>')
    _ad = _arc_up_by_part(x_arc_down, _lyric_layout(x_arc_down)[1], downward=True)
    check(len(_ad.get((0, 0), ())) == 8 and
          all(bot > 0 for _x1, _x2, bot in _ad[(0, 0)]),
          "#154：第 2 谱表下方延音线给出 8 段向下切片：%s" % (_ad.get((0, 0), ())[:2],))
    # ---- v1.342.0：跨谱表 / 反向侧上方弧线避让（#155）----
    _hdr155 = ('<score-partwise version="4.0"><part-list><score-part id="P1">'
               '<part-name>Piano</part-name></score-part></part-list>'
               '<part id="P1"><measure number="1"><attributes>'
               '<divisions>480</divisions>'
               '<time><beats>4</beats><beat-type>4</beat-type></time>')
    _grand155 = ('<staves>2</staves>'
                 '<clef number="1"><sign>G</sign><line>2</line></clef>'
                 '<clef number="2"><sign>F</sign><line>4</line></clef>')
    _g155 = '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
    _tail155 = '</measure></part></score-partwise>'

    def _n155(step, octv, dur, ty, voice, st, extra=''):
        return ('<note><pitch><step>%s</step><octave>%d</octave></pitch>'
                '<duration>%d</duration><voice>%d</voice><type>%s</type>'
                '<staff>%d</staff>%s</note>') % (step, octv, dur, voice,
                                                ty, st, extra)

    _tieUp155 = '<notations><tied type="start" placement="above"/></notations>'
    _tieStop155 = '<notations><tied type="stop"/></notations>'
    # 甲：staff2 F3 上方 tie 越过本谱表顶线（top<0，相对 yTop 却 >0），
    # 钻进 staff1 歌词「春」字盒；gap 76 → 80（旧版停在 76）。
    _x155a = ET.fromstring(
        _hdr155 + _grand155 + '</attributes>' +
        _n155('C', 4, 1920, 'whole', 1, 1,
              '<lyric number="1"><syllabic>single</syllabic><text>春</text></lyric>') +
        _n155('F', 3, 960, 'half', 2, 2, _tieUp155) +
        _n155('F', 3, 960, 'half', 2, 2, _tieStop155) + _tail155)
    _s155a = _arc_up_by_staff(_x155a)
    check(len(_s155a.get((0, 0, 2), ())) == 8 and
          all(top < 0 for _x1, _x2, top in _s155a[(0, 0, 2)]) and
          _lyric_layout(_x155a)[1] == [[80]],
          "#155：_arc_up_by_staff 收 relative-to-staff 越顶弧并按歌词带撑 gap=80：%s"
          % (_lyric_layout(_x155a)[1],))
    # 乙：staff1 C4 下方 accent 被 staff2 E3 上方 tie 穿过；gap 72 → 79。
    # #159：外推量按合并后的跨谱表弧算（同小节全部谱表），accent 让位时
    # 把 staff2 的 tie 也算进视野，外推比旧版多 6px，gap 相应撑到 79。
    _x155b = ET.fromstring(
        _hdr155 + _grand155 + '</attributes>' +
        _n155('C', 4, 1920, 'whole', 1, 1,
              '<notations><articulations><accent/></articulations></notations>') +
        _n155('E', 3, 960, 'half', 2, 2, _tieUp155) +
        _n155('E', 3, 960, 'half', 2, 2, _tieStop155) + _tail155)
    check(_lyric_layout(_x155b)[1] == [[79]],
          "#155：跨谱表上方 tie 按记号精确盒撑 gap=79（#159 合并跨谱表弧）：%s"
          % (_lyric_layout(_x155b)[1],))
    # 丙：同谱表低音 E3 的上方 tie（side<0）扫过同 x 和弦高音 D4 的下方
    # accent（side>0）；_art_box_need 不按 rside 过滤，外推 7px。
    _x155c = ET.fromstring(
        _hdr155 + _g155 +
        _n155('E', 3, 960, 'half', 1, 1, _tieUp155) +
        _n155('E', 3, 960, 'half', 1, 1, _tieStop155) +
        '<note><chord/><pitch><step>D</step><octave>4</octave></pitch>'
        '<duration>960</duration><voice>1</voice><type>half</type>'
        '<staff>1</staff><notations><articulations><accent/>'
        '</articulations></notations></note>' + _tail155)
    check(_art_push_by_note(_x155c)[(0, 0, 0)][2] == (0, 7),
          "#155：反向侧弧线也计入记号外推（push_down=7）：%s"
          % (_art_push_by_note(_x155c)[(0, 0, 0)],))
    # 丁：独立几何尺子抓出甲/乙的旧位红、新位绿（与产品同形）。
    _old155a = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<text class="lyric" x="240" y="130">春</text>'
        '<path class="tie" d="M246 132 Q271 118 296 132"/></svg>')
    _new155a = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<text class="lyric" x="240" y="130">春</text>'
        '<path class="tie" d="M246 136 Q271 122 296 136"/></svg>')
    _old155b = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<polyline class="artic" data-mark="accent" fill="none" '
        'points="241,122 251,126 241,130"/>'
        '<path class="tie" d="M246 125 Q271 111 296 125"/></svg>')
    _new155b = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<polyline class="artic" data-mark="accent" fill="none" '
        'points="241,122 251,126 241,130"/>'
        '<path class="tie" d="M246 134 Q271 120 296 134"/></svg>')
    check(len(lyric_arc_errors(_old155a)) == 1 and
          lyric_arc_errors(_new155a) == [] and
          len(artic_arc_errors(_old155b)) == 1 and
          artic_arc_errors(_new155b) == [],
          "#155：独立几何尺子抓出旧位 2 处压弧、新位 0 处")
    # ---- v1.328.0：系统块顶兜住高音墨迹与注记（#140）----
    hi_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>'
        '<direction placement="above"><direction-type><metronome>'
        '<beat-unit>quarter</beat-unit><per-minute>120</per-minute></metronome>'
        '</direction-type><sound tempo="120"/></direction>'
        '<note><pitch><step>C</step><octave>8</octave></pitch><duration>1920</duration>'
        '<voice>1</voice><type>whole</type></note>'
        '</measure></part></score-partwise>')
    hi_top, hi_lift = _sys_top_ink(hi_xml)
    hi_ann = _expected_annotations(hi_xml)
    check(hi_top[0] > 60 and hi_lift[0] == hi_top[0] and
          hi_ann[0]["y"] == _STAFF_TOP + _sys_extra(hi_xml)[0] + 20
          - hi_lift[0] - _ANN_BASE,
          "C8 的上方加线撑开系统并抬起注记：inkTop=%s lift=%s" % (hi_top[0], hi_lift[0]))
    top_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<ellipse class="notehead" cx="246" cy="-65" rx="6" ry="4"/>'
        '<line class="ledger" x1="236" y1="-70" x2="256" y2="-70"/>'
        '<line class="ledger" x1="236" y1="38" x2="256" y2="38"/>'
        '<text class="direction" x="246" y="38" font-size="11">♩=120</text>'
        '</g></svg>')
    top_errs = system_top_errors(hi_xml, top_bad)
    check(any("越出画布顶部" in e[0] for e in top_errs) and
          any("注记压住" in e[0] for e in top_errs),
          "独立尺子抓出负坐标墨迹与注记压墨迹（%d 处）" % len(top_errs))
    top_good = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<ellipse class="notehead" cx="246" cy="85" rx="6" ry="4"/>'
        '<line class="ledger" x1="236" y1="80" x2="256" y2="80"/>'
        '<text class="direction" x="246" y="28" font-size="11">♩=120</text>'
        '</g></svg>')
    check(system_top_errors(hi_xml, top_good) == [],
          "墨迹入画布且注记在其上方时独立尺子零报错")
    check(system_top_errors(hi_xml, ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<line class="staff"/><text class="direction">x</text></g></svg>')) == [],
        "轻壳自测（无坐标）不空转系统顶判据")
    # ---- v1.329.0：系统上方避让纳入连音线 / 延音线弧顶（#141）----
    arc_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>'
        '<direction placement="above"><direction-type><words>ff</words>'
        '</direction-type></direction>'
        '<note><pitch><step>C</step><octave>8</octave></pitch><duration>960</duration>'
        '<voice>1</voice><type>quarter</type>'
        '<notations><slur type="start"/></notations></note>'
        '<note><pitch><step>C</step><octave>8</octave></pitch><duration>960</duration>'
        '<voice>1</voice><type>quarter</type>'
        '<notations><slur type="stop"/></notations></note>'
        '</measure></part></score-partwise>')
    arc_slices = _arc_up_slices(arc_xml)
    check(any(top < 0 for _s in arc_slices for _x1, _x2, top in _s),
          "弧顶越过顶线时镜像产出上沿切片（%d 段）" %
          sum(len(s) for s in arc_slices))
    arc_hit = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="direction" x="246" y="40" font-size="11">ff</text>'
        '<path class="slur" d="M246 50 Q258 24 271 40"/>'
        '</g></svg>')
    check(any("注记压住slur" in e[0] for e in system_top_errors(arc_xml, arc_hit)),
          "独立尺子抓出连音线弧顶穿过注记")
    arc_clear = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="direction" x="246" y="40" font-size="11">ff</text>'
        '<path class="slur" d="M246 90 Q258 64 271 80"/>'
        '</g></svg>')
    check(system_top_errors(arc_xml, arc_clear) == [],
          "弧线避开注记带时独立尺子零报错")
    arc_neg = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<path class="tie" d="M246 -10 Q258 -30 271 -10"/>'
        '</g></svg>')
    check(any("弧线越出画布顶部" in e[0]
              for e in system_top_errors(arc_xml, arc_neg)),
          "独立尺子抓出延音线越出画布顶")
    # ---- v1.330.0：演奏法记号纳入四向墨迹预算与避让（#142）----
    art_note = ('<note><pitch><step>%s</step><octave>%d</octave></pitch>'
                '<duration>480</duration><voice>1</voice><type>quarter</type>%s'
                '</note>')
    art_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>' +
        art_note % ("E", 4,
                    '<notations><articulations><staccatissimo/></articulations>'
                    '</notations><lyric number="1"><text>一</text></lyric>') +
        '</measure></part></score-partwise>')
    noart_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>' +
        art_note % ("E", 4,
                    '<lyric number="1"><text>一</text></lyric>') +
        '</measure></part></score-partwise>')
    d_art, _, _, _, _ = _lyric_layout(art_xml)
    d_no, _, _, _, _ = _lyric_layout(noart_xml)
    check(d_art[(0, 0, 1)] == 13 and d_no[(0, 0, 1)] == 0,
          "符干朝上的 staccatissimo 计入向下墨迹并下推歌词：drop=%s→%s" %
          (d_no[(0, 0, 1)], d_art[(0, 0, 1)]))
    hi_art = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>' +
        art_note % ("C", 6,
                    '<notations><articulations><accent/></articulations>'
                    '</notations>') +
        '</measure></part></score-partwise>')
    hi_noart = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>' +
        art_note % ("C", 6, '') +
        '</measure></part></score-partwise>')
    up_art = _up_ink(hi_art.find("part").find("measure"), 1, "G", 1)
    up_no = _up_ink(hi_noart.find("part").find("measure"), 1, "G", 1)
    check(bool(up_art) and bool(up_no) and up_art[0][2] == -40 and
          up_no[0][2] == -25,
          "符干朝下的 accent 计入向上墨迹：top=%s→%s" %
          (up_no[0][2] if up_no else None, up_art[0][2] if up_art else None))
    art_ly_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="lyric" x="267" y="130" font-size="13" data-verse="1"'
        ' data-row="0">一</text>'
        '<polygon class="artic" data-mark="staccatissimo"'
        ' points="264,124 270,124 267,116"/>'
        '</g></svg>')
    check(any("歌词压住artic" in e[0] for e in lyric_collision_errors(art_ly_bad)),
          "独立尺子抓出歌词压住演奏法记号")
    art_arc_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<polygon class="artic" data-mark="staccatissimo"'
        ' points="243,130 249,130 246,122"/>'
        '<path class="tie" d="M246 124 Q351 138 456 124"/>'
        '</g></svg>')
    art_arc_ok = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<polygon class="artic" data-mark="staccatissimo"'
        ' points="243,130 249,130 246,122"/>'
        '<path class="tie" d="M246 160 Q351 174 456 160"/>'
        '</g></svg>')
    check(any("演奏法压住tie" in e[0] for e in artic_arc_errors(art_arc_bad)) and
          artic_arc_errors(art_arc_ok) == [],
          "独立尺子抓出演奏法压住延音线，错开后零报错")
    # #162：lyric_collision_errors / artic_arc_errors 是经 lyric_position_errors
    # 与 compare_counts 间接汇入 keeper 132 素材对账与探针的——这条聚合链
    # 一旦被改断，CI 与常规探针会静默漏掉整类碰撞（seed 51398 型）。钉住
    # 「compare_counts 必须报得出这两类」，不只钉独立尺子本身。
    _empty_xml = ET.fromstring("<score-partwise/>")
    check(any("歌词压住artic" in e[0]
              for e in compare_counts(_empty_xml, art_ly_bad)) and
          any("演奏法压住tie" in e[0]
              for e in compare_counts(_empty_xml, art_arc_bad)),
          "compare_counts 聚合链覆盖歌词压artic与演奏法压tie（keeper/探针守护）")
    blk_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>'
        '<note><pitch><step>C</step><octave>4</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type></note>'
        '</measure></part></score-partwise>')
    blk_art_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<line class="staff" x1="150" y1="60" x2="400" y2="60"/>'
        '<polygon class="artic" data-mark="staccatissimo"'
        ' points="243,198 249,198 246,190"/>'
        '</g></svg>')
    blk_art_ok = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<line class="staff" x1="150" y1="60" x2="400" y2="60"/>'
        '<polygon class="artic" data-mark="staccatissimo"'
        ' points="243,186 249,186 246,178"/>'
        '</g></svg>')
    check(any("墨迹越过块底" in e[0] for e in system_block_errors(blk_xml, blk_art_bad)) and
          system_block_errors(blk_xml, blk_art_ok) == [],
          "独立尺子按演奏法记号核块底：越界报错、块内零报错")
    top_art_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<line class="staff" x1="150" y1="60" x2="400" y2="60"/>'
        '<polygon class="artic" data-mark="accent"'
        ' points="243,-2 249,2 243,6"/>'
        '<text class="direction" x="246" y="38" font-size="11">ff</text>'
        '</g></svg>')
    check(any("墨迹越出画布顶部" in e[0]
              for e in system_top_errors(blk_xml, top_art_bad)) and
          any("注记压住artic" in e[0]
              for e in system_top_errors(blk_xml, ET.fromstring(
                  '<svg xmlns="http://www.w3.org/2000/svg"><g>'
                  '<line class="staff" x1="150" y1="60" x2="400" y2="60"/>'
                  '<polygon class="artic" data-mark="accent"'
                  ' points="243,32 249,36 243,40"/>'
                  '<text class="direction" x="246" y="38" font-size="11">ff</text>'
                  '</g></svg>'))),
          "独立尺子按演奏法记号核画布顶与注记避让")
    check(artic_arc_errors(ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<circle class="artic" data-mark="staccato"/></g></svg>')) == [] and
          _svg_artic_box(ET.fromstring(
              '<svg xmlns="http://www.w3.org/2000/svg"><g>'
              '<circle class="artic"/></g></svg>')) is None,
          "轻壳自测（无坐标）不空转演奏法判据")
    # ---- v1.331.0：歌词基线避让纳入向下弧线（#143）----
    tie_low_start = (
        '<note><pitch><step>E</step><octave>4</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<tie type="start"/><notations><tied type="start"/></notations></note>')
    tie_low_stop = (
        '<note><pitch><step>E</step><octave>4</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<tie type="stop"/><notations><tied type="stop"/></notations>'
        '<lyric number="1"><text>一</text></lyric></note>')
    tie_plain = (
        '<note><pitch><step>E</step><octave>4</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<lyric number="1"><text>一</text></lyric></note>')
    ly_tie_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>' +
        tie_low_start + tie_low_stop + '</measure></part></score-partwise>')
    ly_none_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>' +
        tie_plain + '</measure></part></score-partwise>')
    d_tie, _, _, _, _ = _lyric_layout(ly_tie_xml)
    d_none, _, _, _, _ = _lyric_layout(ly_none_xml)
    check(d_tie[(0, 0, 1)] == 14 and d_none[(0, 0, 1)] == 0 and
          _arc_down_ink(ly_tie_xml) == {(0, 0, 1): 61},
          "向下延音线计入最低墨迹并下推歌词：drop=%s→%s，弧底=%s" %
          (d_none[(0, 0, 1)], d_tie[(0, 0, 1)], _arc_down_ink(ly_tie_xml)))
    slur_low_start = (
        '<note><pitch><step>E</step><octave>4</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<notations><slur type="start"/></notations></note>')
    slur_low_stop = (
        '<note><pitch><step>E</step><octave>4</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<notations><slur type="stop"/></notations>'
        '<lyric number="1"><text>一</text></lyric></note>')
    ly_slur_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>' +
        slur_low_start + slur_low_stop + '</measure></part></score-partwise>')
    d_slur, _, _, _, _ = _lyric_layout(ly_slur_xml)
    check(d_slur[(0, 0, 1)] == 21 and
          _arc_down_ink(ly_slur_xml) == {(0, 0, 1): 68},
          "向下连音线计入最低墨迹并下推歌词：drop=%s，弧底=%s" %
          (d_slur[(0, 0, 1)], _arc_down_ink(ly_slur_xml)))
    tie_up_start = (
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<tie type="start"/><notations><tied type="start"/></notations></note>')
    tie_up_stop = (
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<tie type="stop"/><notations><tied type="stop"/></notations>'
        '<lyric number="1"><text>一</text></lyric></note>')
    tie_up_plain = (
        '<note><pitch><step>C</step><octave>5</octave></pitch>'
        '<duration>480</duration><voice>1</voice><type>quarter</type>'
        '<lyric number="1"><text>一</text></lyric></note>')
    ly_up_xml = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>' +
        tie_up_start + tie_up_stop + '</measure></part></score-partwise>')
    ly_up_plain = ET.fromstring(
        '<score-partwise><part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions></attributes>' +
        tie_up_plain + '</measure></part></score-partwise>')
    d_up, _, _, _, _ = _lyric_layout(ly_up_xml)
    d_up0, _, _, _, _ = _lyric_layout(ly_up_plain)
    check(_arc_down_ink(ly_up_xml) == {} and d_up == d_up0,
          "向上延音线不改变歌词下移量：drop=%s" % d_up.get((0, 0, 1)))
    ly_arc_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="lyric" x="240" y="152" font-size="13" data-verse="1"'
        ' data-row="0">一</text>'
        '<path class="tie" d="M246 146 Q258 160 271 146"/>'
        '</g></svg>')
    ly_arc_ok = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="lyric" x="240" y="172" font-size="13" data-verse="1"'
        ' data-row="0">一</text>'
        '<path class="tie" d="M246 146 Q258 160 271 146"/>'
        '</g></svg>')
    check(any("歌词压住tie" in e[0] for e in lyric_arc_errors(ly_arc_bad)) and
          lyric_arc_errors(ly_arc_ok) == [],
          "独立尺子抓出歌词压住延音线，下移后零报错")
    blk_arc_bad = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<line class="staff" x1="150" y1="60" x2="400" y2="60"/>'
        '<path class="tie" d="M246 196 Q351 216 456 196"/>'
        '</g></svg>')
    blk_arc_ok = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<line class="staff" x1="150" y1="60" x2="400" y2="60"/>'
        '<path class="tie" d="M246 170 Q351 190 456 170"/>'
        '</g></svg>')
    check(any("墨迹越过块底" in e[0]
              for e in system_block_errors(blk_xml, blk_arc_bad)) and
          system_block_errors(blk_xml, blk_arc_ok) == [],
          "独立尺子按延音线核块底：越界报错、块内零报错")
    check(lyric_arc_errors(ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="lyric">一</text><path class="tie"/></g></svg>')) == [],
        "轻壳自测（无坐标）不空转歌词弧线判据")
    # ---- v1.344.0：弧面闭区间端点相接（#157）----
    # tie 终点 x=271 恰落在歌词「春」字盒左缘 271 上。旧开区间
    # （bx1 >= ix2）当作横向分离跳过，gap 停在 76；对账判据
    # lyric_arc_errors 是闭区间零相交 → 模型按闭区间撑到 80。
    _x157d = ET.fromstring(
        _hdr155 + _grand155 + '</attributes>' +
        _n155('C', 4, 1200, 'quarter', 1, 1) +
        _n155('D', 4, 2640, 'half', 1, 1,
              '<lyric number="1"><syllabic>single</syllabic><text>春</text></lyric>') +
        _n155('F', 3, 960, 'half', 2, 2, _tieUp155) +
        _n155('F', 3, 960, 'half', 2, 2, _tieStop155) + _tail155)
    _bb157 = _lyric_boxes(_x157d.find('part').find('measure'), _LEFT + _LABEL)
    check(any(b[0] == _LEFT + _LABEL + 121 for b in _bb157),
          "#157：歌词字盒左缘构造到 x=%d（tie 终点 x=%d）"
          % (_LEFT + _LABEL + 121, _LEFT + _LABEL + 121))
    check(_lyric_layout(_x157d)[1] == [[80]],
          "#157：弧面端点与字盒相接也撑 gap=80（旧开区间停在 76）：%s"
          % (_lyric_layout(_x157d)[1],))
    # ---- v1.345.0：系统顶墨迹弧线的 partOffset（#158）----
    # part1 的上方 slur 顶到本 part 顶线上方 87px 处，但 part0 的块高
    # 150 足够深：弧顶距系统顶 yTop 还差 150-87=63px，不应计入系统顶
    # 墨迹。旧版把 pi>=1 的弧顶直接当系统顶量纲（缺 #152 的 partOffset
    # 换算），top_ink=87 → 系统整体多下移 31px（seed 50728 全体 y 偏
    # -5、121 项判据错）。pi1 自己的符头/加线墨迹（-60/-65）与渲染器
    # staffUpInk 段同口径、不加 partOffset，仍计 65。
    _x158a = ET.fromstring(
        '<score-partwise version="4.0"><part-list>'
        '<score-part id="P1"><part-name>A</part-name></score-part>'
        '<score-part id="P2"><part-name>B</part-name></score-part>'
        '</part-list>'
        '<part id="P1"><measure number="1">'
        '<attributes><divisions>480</divisions>'
        '<time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
        '<note><pitch><step>C</step><octave>4</octave></pitch><duration>1920'
        '</duration><voice>1</voice><type>whole</type></note>'
        '</measure></part>'
        '<part id="P2"><measure number="1">'
        '<attributes><divisions>480</divisions>'
        '<time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
        '<note><pitch><step>C</step><octave>7</octave></pitch><duration>960'
        '</duration><voice>1</voice><type>quarter</type>'
        '<notations><slur type="start" placement="above"/></notations></note>'
        '<note><pitch><step>D</step><octave>7</octave></pitch><duration>960'
        '</duration><voice>1</voice><type>quarter</type>'
        '<notations><slur type="stop"/></notations></note>'
        '</measure></part></score-partwise>')
    check(_sys_top_ink(_x158a)[0] == [65],
          "#158：pi1 弧顶按 partOffset 换算后不计入系统顶墨迹（旧 87）：%s"
          % (_sys_top_ink(_x158a)[0],))
    check(_sys_extra(_x158a) == [9],
          "#158：pi1 弧不再把系统顶撑出 31px（extra 只剩符头墨迹的 9）：%s"
          % (_sys_extra(_x158a),))

    # ---- v1.345.0：演奏法纵向距离按模型外推精确预期（#158）----
    # 双声部 tie 链在 accent 下方叠两层：artPushFor 先撑开上层 tie 又落到
    # 下层 tie，横向让位无解时按设计保留最小碰撞外推（push 21 > 上限 14），
    # dy=16+21=37 超过旧的固定 9..30 带（seed 50635 accent dy=33 被误报）。
    # 落位判据改按 ART_GAP+push 精确预期，tol 1px。
    _xml158b = ET.fromstring(
        '<score-partwise version="4.0"><part-list>'
        '<score-part id="P1"><part-name>A</part-name></score-part></part-list>'
        '<part id="P1"><measure number="1"><attributes><divisions>480</divisions><time><beats>4</beats><beat-type>4</beat-type></time><clef number="1"><sign>G</sign><line>2</line></clef></attributes><note><pitch><step>D</step><octave>4</octave></pitch><duration>60</duration><voice>1</voice><type>32nd</type></note><note><pitch><step>D</step><alter>1</alter><octave>4</octave></pitch><duration>720</duration><tie type="start" /><voice>1</voice><type>quarter</type><dot /><notations><tied type="start" /></notations></note><note><chord /><pitch><step>F</step><alter>1</alter><octave>4</octave></pitch><duration>720</duration><tie type="start" /><voice>1</voice><type>quarter</type><dot /><notations><tied type="start" /></notations></note><note><pitch><step>D</step><alter>1</alter><octave>4</octave></pitch><duration>180</duration><tie type="stop" /><tie type="start" /><voice>1</voice><type>16th</type><dot /><notations><tied type="stop" /><tied type="start" /></notations></note><note><chord /><pitch><step>F</step><alter>1</alter><octave>4</octave></pitch><duration>180</duration><tie type="stop" /><tie type="start" /><voice>1</voice><type>16th</type><dot /><notations><tied type="stop" /><tied type="start" /></notations></note><backup><duration>960</duration></backup><note><rest /><duration>240</duration><voice>2</voice><type>eighth</type></note><note><rest /><duration>60</duration><voice>2</voice><type>32nd</type></note><note><pitch><step>F</step><octave>4</octave></pitch><duration>480</duration><voice>2</voice><type>quarter</type><notations><articulations><accent /></articulations></notations></note><note><pitch><step>F</step><octave>4</octave></pitch><duration>120</duration><voice>2</voice><type>16th</type><beam number="1">begin</beam><beam number="2">begin</beam><notations><articulations><accent /></articulations></notations></note><note><pitch><step>F</step><octave>4</octave></pitch><duration>60</duration><tie type="start" /><voice>2</voice><type>32nd</type><beam number="1">end</beam><beam number="2">end</beam><beam number="3">backward hook</beam><notations><tied type="start" /></notations></note>    </measure></part></score-partwise>')
    _ap158 = _art_push_by_note(_xml158b)[(0, 0, 0)][8]
    check(_ap158 == (0, 21),
          "#158：双链夹缝 accent 的最小碰撞外推 push_down=21（超上限 14）：%s"
          % (_ap158,))

    def _svg158b(d6):
        heads = []
        for i in range(8):
            cx = 200 + i * 40
            heads.append('<ellipse class="notehead" cx="%d" cy="100"/>' % cx)
            heads.append('<line class="stem" x1="%d" y1="100" x2="%d" y2="66"/>'
                         % (cx + 6, cx + 6))
            if i in (5, 6):
                yy = 100 + (16 if i == 5 else d6)
                heads.append('<polyline class="artic" data-mark="accent" fill="none" '
                             'points="%d,%d %d,%d %d,%d"/>'
                             % (cx - 5, yy - 4, cx + 5, yy, cx - 5, yy + 4))
        return ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg"><g>%s</g></svg>'
                             % ''.join(heads))

    check(artic_position_errors(_xml158b, _svg158b(37)) == [],
          "#158：accent 无解回退 dy=37（>30）按模型预期放行：%s"
          % (artic_position_errors(_xml158b, _svg158b(37)),))
    check(len(artic_position_errors(_xml158b, _svg158b(16))) == 1 and
          "纵向距离" in artic_position_errors(_xml158b, _svg158b(16))[0][0],
          "#158：未避让的 accent dy=16 与模型预期 37 不符被点名")

    # ---- v1.346.0：跨谱表 rigs 合并 / 两阶段外推量纲 / 跨 part 块高（#159）----
    # 甲（seed 50839 同构）：staff1 深音 E2 下挂延音线（弧腹 64..71 落到
    # staff2 顶线附近），staff2 D3 音符上方的 accent（盒 64..72）被弧腹压住。
    # 旧 rigs 按 staff 分键，staff2 的音查不到 staff1 的弧（push 0）；
    # #159 合并同小节全部谱表后外推 11（ev.y 已含 (staff-1)*gap 偏移，
    # 纯拼接无需换算）。
    _xml159a = ET.fromstring(
        '<score-partwise version="4.0"><part-list><score-part id="P1">'
        '<part-name>Piano</part-name></score-part></part-list>'
        '<part id="P1"><measure number="1"><attributes><divisions>480</divisions>'
        '<time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>'
        '<clef number="1"><sign>F</sign><line>4</line></clef>'
        '<clef number="2"><sign>G</sign><line>2</line></clef></attributes>'
        '<note><pitch><step>E</step><octave>2</octave></pitch><duration>960</duration>'
        '<voice>1</voice><type>half</type><staff>1</staff>'
        '<notations><tied type="start" placement="below"/></notations></note>'
        '<note><pitch><step>E</step><octave>2</octave></pitch><duration>960</duration>'
        '<voice>1</voice><type>half</type><staff>1</staff>'
        '<notations><tied type="stop"/></notations></note>'
        '<note><rest/><duration>96</duration><voice>2</voice>'
        '<type>16th</type><staff>2</staff></note>'
        '<note><pitch><step>D</step><octave>3</octave></pitch><duration>1824</duration>'
        '<voice>2</voice><type>half</type><staff>2</staff>'
        '<notations><articulations><accent/></articulations></notations></note>'
        '</measure></part></score-partwise>')
    check(_art_push_by_note(_xml159a)[(0, 0, 0)][3] == (11, 0),
          "#159：staff1 下挂延音线计入 staff2 accent 视野（合并 rigs，push_up=11）：%s"
          % (_art_push_by_note(_xml159a)[(0, 0, 0)],))
    # 乙：同一形状按最终 gap=96 规划时 accent 随 (staff-1)*gap 下移、弧腹
    # 不再相交——预算期（初始 _STAFF_GAP，只服务块高/间距）与绘制期（最终
    # gap，#158 落位预期用）各用各的量纲，外推必须分开算；绘制侧镜像与
    # 预算镜像在 gap 未被撑大时同值。
    check(_art_push_by_note(_xml159a, {(0, 0): 96})[(0, 0, 0)][3] == (0, 0) and
          _art_push_draw_by_note(_xml159a) == _art_push_by_note(_xml159a),
          "#159：预算/绘制两阶段外推量纲分开（gap=96 时弧腹已让开、push 归零）")
    # 丙（seed 50992 同构）：part0 staff2 C2 下方 accent（演奏法上方是本
    # part 自己的符头、纵向推不动）vs part1 staff1 A5 上挂延音线——只有
    # 撑开 part 边界一条路。无歌词无注记，四级块高全部出自 #159 跨 part 块：
    # 裸 153 -> 上挂 tie 161 -> 下方 accent 168 -> 双全 174。
    _p0159 = ('<part id="P1"><measure number="1"><attributes><divisions>480</divisions>'
              '<time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>'
              '<clef number="1"><sign>F</sign><line>4</line></clef>'
              '<clef number="2"><sign>G</sign><line>2</line></clef></attributes>'
              '<note><rest/><duration>1920</duration><voice>1</voice>'
              '<type>whole</type><staff>1</staff></note>'
              '<note><pitch><step>C</step><octave>2</octave></pitch>'
              '<duration>1920</duration><voice>2</voice><type>whole</type>'
              '<staff>2</staff>%s</note></measure></part>')
    _p1159 = ('<part id="P2"><measure number="1"><attributes><divisions>480</divisions>'
              '<time><beats>4</beats><beat-type>4</beat-type></time>'
              '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>%s'
              '</measure></part>')
    _acc159 = '<notations><articulations><accent/></articulations></notations>'
    _a5tie159 = ('<note><pitch><step>A</step><octave>5</octave></pitch>'
                 '<duration>960</duration><voice>1</voice><type>half</type>'
                 '<notations><tied type="start" placement="above"/></notations></note>'
                 '<note><pitch><step>A</step><octave>5</octave></pitch>'
                 '<duration>960</duration><voice>1</voice><type>half</type>'
                 '<notations><tied type="stop"/></notations></note>')
    _hdr159 = ('<score-partwise version="4.0"><part-list>'
               '<score-part id="P1"><part-name>Piano</part-name></score-part>'
               '<score-part id="P2"><part-name>Flute</part-name></score-part>'
               '</part-list>')
    _xml159c = ET.fromstring(_hdr159 + (_p0159 % _acc159) +
                             (_p1159 % _a5tie159) + '</score-partwise>')
    _xml159c_notie = ET.fromstring(_hdr159 + (_p0159 % _acc159) +
                                   (_p1159 % ('<note><rest/><duration>1920</duration>'
                                              '<voice>1</voice><type>whole</type>'
                                              '</note>')) + '</score-partwise>')
    check(_lyric_layout(_xml159c)[2] == [[174, 150]] and
          _lyric_layout(_xml159c_notie)[2] == [[168, 150]],
          "#159：part1 上挂弧把 part0 块高撑到 174（无 tie 对照 168）：%s"
          % (_lyric_layout(_xml159c)[2],))

    # ---- v1.343.0：连梁方向中钱带谱表偏移（#156）----
    # notes 用绝对 y（sy=64，staff 2），组内 y=59/64（全部在中钱 sy+20=84
    # 上方）——C++ planBeams 判朝下；旧版 mid=20 把整组判朝上。两组同形
    # 只有 sy 不同：staff 1 组 mid=20 判朝上不变，staff 2 组必须判朝下。
    def _bm(y):
        return {"note": None, "voice": 1, "chord": False, "staff": 2,
                "rest": False, "x": 96, "y": y, "type": "eighth",
                "beams": [(1, "begin" if y == 59 else "end")]}
    _g2 = [_bm(59), _bm(64)]
    _g2[0]["sy"], _g2[1]["sy"] = 64, 64
    _d2, _ = _beam_dirs_tips(_g2)
    check(_d2[0] == 1 and _d2[1] == 1,
          "#156：绝对 y 的 staff2 连梁组按 sy+20 中钱判朝下：%s" % _d2)
    _g1 = [dict(_bm(35)), _bm(40)]
    _g1[0]["beams"], _g1[1]["beams"] = [(1, "begin")], [(1, "end")]
    _d1, _ = _beam_dirs_tips(_g1)
    check(_d1[0] == -1 and _d1[1] == -1,
          "#156：相对 y 的 staff1 连梁组 mid=20 判朝上不变：%s" % _d1)
    print("自测 %d 项，失败 %d 项" % (total, failed))
    return 1 if failed else 0


def run(exe, mid, extra, tmp):
    xmlp = os.path.join(tmp, "a.xml")
    svgp = os.path.join(tmp, "a.svg")
    for p in (xmlp, svgp):
        if os.path.exists(p):
            os.remove(p)
    r = subprocess.run([exe, mid] + extra, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=60)
    return (r.returncode, open(xmlp, encoding="utf-8").read() if os.path.exists(xmlp) else "",
            open(svgp, encoding="utf-8").read() if os.path.exists(svgp) else "")


def main():
    if "--self-test" in sys.argv:
        return self_test()
    exe = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else EXE
    if not os.path.exists(exe):
        print("X 找不到可执行文件: " + exe)
        return 1
    pieces = sorted(glob.glob(os.path.join(FIXTURES, "*.mid")))
    if len(pieces) < MIN_PIECES:
        print("X 素材不足 %d 份（实测 %d），本次未核" % (MIN_PIECES, len(pieces)))
        return 1
    lrc = os.path.join(FIXTURES, "melisma.lrc")
    if not os.path.exists(lrc):
        print("X 缺少外部歌词素材: " + lrc)
        return 1
    bad = []
    with tempfile.TemporaryDirectory(prefix="m2j_staff_") as tmp:
        for mid in pieces:
            name = os.path.basename(mid)
            rc, xml_text, svg_text = run(exe, mid,
                                         ["--musicxml", os.path.join(tmp, "a.xml"),
                                          "--svg", os.path.join(tmp, "a.svg")], tmp)
            if rc != 0 or not xml_text or not svg_text:
                bad.append((name, "导出失败", "rc=%d" % rc))
                continue
            try:
                xr = ET.fromstring(xml_text)
                sr = ET.fromstring(svg_text)
            except ET.ParseError as e:
                bad.append((name, "严格解析", str(e)))
                continue
            for item in compare_counts(xr, sr):
                bad.append((name, item[0], "%s/%s" % (item[1], item[2])))
            for item in tie_position_errors(xr, sr):
                bad.append((name, item[0], "%s/%s" % (item[1], item[2])))
            for item in _scan_svg_attrs(svg_text) + _scan_svg_attrs_xml(svg_text):
                bad.append((name, "属性值 " + item[0],
                            "%s（%s）" % (item[1], item[2])))
            if "<script" in svg_text or 'xmlns="http://www.w3.org/2000/svg"' not in svg_text:
                bad.append((name, "SVG 自包含", "含脚本或缺命名空间"))
            rc2, xml_plain, svg_again = run(exe, mid,
                                            ["--musicxml", os.path.join(tmp, "a.xml")], tmp)
            if rc2 != 0 or xml_plain != xml_text:
                bad.append((name, "加 --svg 不改 XML", "rc=%d" % rc2))
            rc3, _, svg_2 = run(exe, mid, ["--svg", os.path.join(tmp, "a.svg")], tmp)
            if rc3 != 0 or svg_2 != svg_text:
                bad.append((name, "SVG 逐字节重跑", "rc=%d" % rc3))
            # 外部 LRC 路径（#138，v1.326.0）：之前主循环只跑默认（内置歌词），
            # 外部歌词全挂在第一谱表时上一行谱表歌词被下一谱表朝上符干 /
            # 符头穿过去的碰撞（grand_staff.mid / xml_structure.mid）就漏了。
            # 注意 run() 固定读 tmp/a.xml 与 tmp/a.svg，输出路径也必须写这两个，
            # 否则读不到文件（实测报成「外部 LRC 导出失败 rc=0」）。
            rc4, xml_lrc, svg_lrc = run(
                exe, mid, ["--musicxml", os.path.join(tmp, "a.xml"),
                           "--svg", os.path.join(tmp, "a.svg"),
                           "--lyrics", lrc], tmp)
            if rc4 != 0 or not xml_lrc or not svg_lrc:
                bad.append((name, "外部 LRC 导出失败", "rc=%d" % rc4))
                continue
            try:
                xr2 = ET.fromstring(xml_lrc)
                sr2 = ET.fromstring(svg_lrc)
            except ET.ParseError as e:
                bad.append((name, "外部 LRC 严格解析", str(e)))
                continue
            for item in lyric_position_errors(xr2, sr2):
                bad.append((name, "外部 LRC " + item[0], "%s/%s" % (item[1], item[2])))
    if bad:
        print("X SVG 五线谱对账失败 %d 处：" % len(bad))
        for row in bad[:25]:
            print("  - %s %s %s" % row)
        return 1
    print("OK SVG 五线谱对账：%d 份素材，符头/休止/歌词/和弦/方向记号/连梁/延音线/"
          "谱线/谱号/调号/拍号/临时记号逐份与 MusicXML 相同（歌词与注记按拍位落位、"
          "分行避让；调号横排、临时记号按小节作用域落位；谱名超宽截断避让、小节号与小节线逐条对账；"
          "SVG 文本族控制字符折空格、长注记按小节右边界截断补省略号、歌词超宽截断不越界；SVG 属性族统一转义/折控制字符；歌词与符头/加线/符干避让；超宽歌词溢出换行不丢字）；"
          "XML 不被 --svg 改写；SVG 逐字节可重现" % len(pieces))
    return 0


if __name__ == "__main__":
    sys.exit(main())
