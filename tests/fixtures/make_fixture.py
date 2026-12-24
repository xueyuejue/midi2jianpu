#!/usr/bin/env python3
"""生成 midi2jianpu 的回归测试素材（标准 MIDI 文件，format 1）。

不依赖任何第三方库，只输出很小的 .mid 和 .lrc，便于在 CI / 新机器上
随时重建素材、复现问题。共生成 99 份 .mid 素材：sample / humanized / drums /
melisma / harmony / pickup / karaoke / meter / modulation / pentatonic /
tempolrc / expression / parts / chords / tempo_ramp / long_tie / polyphony /
smpte / format2 / aftertouch / retrigger / dangling / twolyrics /
pedal / allnotesoff / cc7volume / pedal_channels / pedal_hysteresis /
sostenuto / dyn_channels / wedge_tracks / oversized_len / voice_trio /
bendrange_channels / bendrange_timeline / bendrange_crosstrack /
running_meta / running_sysex / running_realtime / running_standard /
port_pedal / port_bend / port_prefix / port_prefix_base / port_standard /
sysex_gs_drum / sysex_xg_drum / sysex_gs_normal / sysex_gs_reset /
sysex_gm_reset / sysex_xg_reset / sysex_conductor / sysex_ch9_normal /
sysex_ch9_drum / sysex_unknown / sysex_port_drum / gate_gap / poly_gap / poly_gate /
rest_split / rest_midbar / beam_levels / beam_hooks / staff_switch / xml_structure /
grand_staff_wedge / grand_lyric / dense_lyric / utf8_marker / legacy_gbk / legacy_sjis / legacy_utf8（另配 3 份 LRC 歌词）。
xml_structure 把三连音 / 和弦 / 多声部 backup / 变拍号 / 跨小节长音
叠进一份文件，供 check_xml_structure.py 审逐小节逐声部时值守恒。
staff_switch 是大谱表的换谱表压力样本：同一个声部在四个小节里分别
落在上行谱 / 下行谱 / 上行谱 / 前后各半，逼出「方向记号按小节与拍位
跟随音符所在谱表」这条口径。grand_staff_wedge 在大谱表上放一条跨谱表的
渐强楔形：起点在上行谱、终点落在下行谱，逼出「同一条 wedge 起止必须落
同一谱表」这条口径。beam_hooks 是钩形梁压力样本：同一梁组里孤立的十六分 / 三十二分音符，
次级梁既连不成段也不能整层丢掉，必须写 forward/backward hook。
beam_levels 是连梁的「压力样本」：4/4 四小节分别放全十六分、混合时值、
次级梁不连续、附点十六分，再变拍号到 6/8 两小节放三音连梁——在它之前
88 份素材里一个十六分音符都没有，MusicXML 的二级梁与 continue 状态只能靠
单测和临时探针覆盖，CI 从未在真实素材上审到。
meter 是把变拍号、变速、鼓轨、内置歌词、伴奏和弦混在一起的「压力样本」，
modulation 是中途转调（1=C → 1=D → 1=F），pentatonic 则是中国五声调式
（C 宫、G 徵调式，故意不写 0x59 逼自动猜调暴露宫音判错），tempo_ramp 用
每半拍一个 set_tempo 复刻 DAW 的渐快 / 渐慢曲线，long_tie 则是 6 拍 / 10 拍
长音跨小节，外加一条每小节一个 4 拍柱式和弦的钢琴轨，polyphony 则把钢琴
左右手放进同一个轨，测「同拍不同值不是和弦而是两个声部」。smpte 是
SMPTE 时间基准（0xE728 = 25fps×40），smpte_tempo0 再在曲首放两条不同速度的
set_tempo（后写 120BPM 必须覆盖先写 60BPM），pitch0 则把四个合法 MIDI 音高
0~3 放在曲首，锁住 HTML 不再把 pitch 0 当休止符吞掉歌词，format2 则是两条
互不相干的独立序列。
aftertouch 在每个音中间插 0xA0（3 字节事件，读错就整轨崩），retrigger 是同音
还没抬手又按下，dangling 是轨尾只按不抬的悬挂音，twolyrics 则把两段词放在两条
轨上（错开半拍，合并成一行就是乱码）。pedal 是踩着踏板只按 1/4 拍的钢琴和弦，
allnotesoff 用 CC123 代替 note-off，cc7volume 只写 CC7 主音量做渐强，
pedal_channels 则验证踏板不会给没踩的通道补时值。bendrange_channels 让通道 0
设 ±12 半音、通道 1 保持默认 ±2，bendrange_timeline 在同一通道中途把 ±12 改回
±2，bendrange_crosstrack 把 RPN 单独放在文件末尾的 setup 轨——三份都是弯音
范围「每通道、且随时间变化」的回归闸门。running_meta / running_sysex 让歌词
meta、SysEx 之后仍省略状态字节，running_realtime 在音符流里插 0xF8 时钟
（规范不改变 running status），running_standard 则是重写状态字节的规范基线：
四份都应读出 C4、D4 两个八分音符，少一个就说明事件流又错位了。
port_pedal 让 port 0 ch0 踩踏板、port 1 ch0 不踩，第三条轨不写端口（验证
端口不跨轨继承）；port_bend 让两个端口的 ch0 分别用 ±12 / ±2 弯音范围，
两份都是 FF 21 端口隔离的回归闸门。port_prefix 与 port_prefix_base 是同一首
曲子写 / 不写 FF 20（按规范 FF 20 只作用于 meta / SysEx，不重定向通道消息，
两份输出应逐字节一致），port_standard 则完全不写端口声明，锁住零回归。sysex_gs_drum / sysex_xg_drum
用 Roland GS / Yamaha XG 的 SysEx 把 ch0 指定为鼓，鼓件音高 36/38/42 不该
变成简谱里的低音；sysex_gs_normal 是 mode=0 的对照，一个音都不能丢；
sysex_gs_reset / sysex_gm_reset / sysex_xg_reset 在 tick 960 发三种 Reset，
前半段的鼓设定应被撤销；sysex_conductor 把 SysEx 放到文件最后一条轨，
锁住「解析顺序不能决定时间顺序」；sysex_ch9_normal 把通道 10 改回普通
钢琴，sysex_ch9_drum 则显式设回鼓；sysex_unknown 是不相干的 SysEx，
必须零回归；sysex_port_drum 验证鼓模式同样按 FF 21 端口隔离。bank_xg_drum /
bank_normal / bank_switch_back / bank_conductor / bank_port / bank_reset /
bank_ch9_plain / bank_no_program / program_timeline 覆盖 CC0/CC32 Bank Select
与 Program Change 的时间轴。diag_consistency 把中途换音色与 XG 鼓组放进同一首，
锁住 --list-tracks 诊断的乐器名与鼓轨标记必须和真实谱面一致。
track_pedal / track_rpn_setup / track_conductor /
track_leak / track_leak_base / track_empty / track_fmt2 是 --track 按轨隔离的
回归闸门：踏板、CC11/CC7、歌词、弯音写在别的轨上时不许串进选中轨，而
RPN、速度、拍号、调号、Marker 这些全局设定仍要按整份文件生效。truncated 是
「下载到一半」的损坏文件：MTrk 长度字段仍写着原值，轨尾只剩半个 note-on，
正确行为是只输出前两个真音并提示数据不完整，不能越过 buffer 末尾读幻影音符。
dyn_channels 让旋律(ch0)渐弱、伴奏(ch1)渐强，锁住渐强渐弱记号按通道归属：
伴奏的 cresc. 不该印到旋律谱上，全局段落名 marker 则仍要照常显示。
wedge_tracks 把渐弱旋律(ch0)与渐强伴奏(ch1)放进两条独立轨：旧版三端都
只输出第一轨的 dim.，第二轨的 cresc. 被「只印第一声部」的门控吞掉；修复后
文本 / HTML 两行谱各印自己的渐变，MusicXML 两个 part 各写一份 wedge，
而全局段落名 Verse 仍只出现一次。
soft_pedal 在 [1200, 2000) 踩 CC67 软踏板，两处强音里只有踏板内的那一处
力度被衰减（110→77），谱面的 '>' 从 2 个变成 1 个，时值完全不变。
chunk_resync 同时放一个 DAW 私有 chunk（XFIH）和少写 4 字节的 conductor
长度字段：旧解析器直接判「未提取到音符」，修复后应照常读出 4 个旋律音。
oversized_len 把首轨长度字段写成 0x00010000（越过整份文件），但第二轨
完整存在：旧实现把整份文件当成一轨的截断残片，误报「文件数据不完整」、
两轨并成一轨、--track 1 拿不到旋律；修复后按 EOT 锚点切开，两轨各归各位，
页眉只报「重同步 1 条轨道边界」。
voice_trio 把三个通道、三条反向 CC11 曲线塞进同一条轨（8 个四分音符 /
2 个二分音符 / 1 个全小节长音），逼 splitVoices 拆出 3 个 <voice>：锁住
MusicXML 每个声部各写自己的力度与楔形、direction 带 <voice> 归属、wedge
number 递增到 3，而全局段落名 Verse 仍只写一次。
rest_split 故意留下 3.75 拍 / 1.75 拍 / 1.25 拍三段 DAW 常见的不规则休止，
外加一段 3 拍附点二分休止作精确对照：休止符必须拆成标准时值之和，
每个 <note><rest/> 的 <duration> 与 <type>/<dot/> 严格一致，小节总时长不变。
前两小节文本谱照样守恒 4 拍；第三小节的 1.75 / 1.25 拍间隙在 v1.59.0
之前也按最近档记成 0. / 0，读出 3.5 拍（不是末小节惯例，是同一缺陷），
现在拆成 0. -= / 0 -= 后同样守恒 4 拍。
rest_midbar 把这两段不规则间隙挪到小节中间，专门守护「后面紧跟音头时
休止符也不许按最近档吸附」：旧版第一小节读 3.5 拍，修复后两小节都 4 拍。
html_dots 专测 HTML 谱面的附点：0.375 / 0.75 / 1.5 拍的单音、休止符与
和弦都必须在数字右侧画一个点，而 3 拍靠延音线表达（不画点）、三连音
不画点、和弦列只画一次点（挂在最低音那个 tone 上）。

用法：
    python tests/fixtures/make_fixture.py            # 写入本目录 sample.mid / sample.lrc
    python tests/fixtures/make_fixture.py out.mid    # 指定输出文件

素材内容（C 大调，4/4，120BPM，共 4 小节）：
    轨道 0  Conductor：速度/拍号/调号/标记
    轨道 1  Vocal    ：四个四分音符、二分音符、同音重复（应合并成延音）、
                       三连音、休止符，并带 p / ff / mf 三次力度变化
    轨道 2  Piano    ：C - F - C/G - F 的和弦进行，用于和弦检测
    轨道 3  Pad      ：两个跨越小节线的长音，用于验证 MusicXML 的切分与 <tie>
"""
import os
import struct
import sys

DIV = 480
BAR = DIV * 4

# utf8_marker 用到的三个段落名：19 汉字（57B）/ 50 汉字（150B）/ 45 ASCII。
# 单测与冒烟都按这个口径断言「40 个字符，不是 40 字节」。
MARK_SHORT_CN = "副歌第一段从这里开始进入主歌的过渡段落"
MARK_LONG_CN = ("超长中文段落名称" * 10)[:50]
MARK_LONG_ASCII = ("ABCDEFGHIJ" * 10)[:45]

# 老编码素材：GBK / Shift-JIS / UTF-8 三份内容等价，只差文本字节编码。
# GBK 歌词特意含「水」(CB AE) 与「平」(C6 BD) —— 这两对字节恰好也是
# 合法的 2 字节 UTF-8，逐条探测会漏，必须整份文件一次判定。
LEGACY_GBK = ("主旋律 钢琴", "副歌段落", "春江潮水连海平", "gbk")
LEGACY_SJIS = ("主旋律 ピアノ", "サビ段落", "春の江潮水連海平", "shift_jis")
LEGACY_UTF8 = ("主旋律 钢琴", "副歌段落", "春江潮水连海平", "utf-8")

# v1.122.0 的「恶意轨名」：0x03 是任意字节，没有「必须可见」这一说。
# 换行 / 双引号 / 反斜杠 / ANSI 转义序列（ESC[31m 让终端变红）/ 0x01 / DEL，
# 外加一条 80 个汉字的超长名字（超过诊断的 40 字符上限）。
HOSTILE_NAME = b'Line\nBreak "Q" \\ \x1b[31mRED\x1b[0m \x01END\x7f'
LONG_NAME = ("长" * 80).encode("utf-8")


def vlq(n: int) -> bytes:
    out = bytearray([n & 0x7F])
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))


def meta(kind: int, data: bytes) -> bytes:
    return b"\xFF" + bytes([kind]) + vlq(len(data)) + data


class Track:
    def __init__(self) -> None:
        self.ev = []
        self._order = 0

    def add(self, tick: int, raw: bytes) -> None:
        self.ev.append((tick, self._order, raw))
        self._order += 1

    def note(self, ch: int, pitch: int, vel: int, start: int, dur: int) -> None:
        self.add(start, bytes([0x90 | ch, pitch, vel]))
        self.add(start + dur, bytes([0x80 | ch, pitch, 0x40]))

    def cc(self, ch: int, ctrl: int, val: int, tick: int) -> None:
        self.add(tick, bytes([0xB0 | ch, ctrl, val]))

    def bend(self, ch: int, value: int, tick: int) -> None:
        """弯音轮事件（14 位值，8192 居中，16383 为推到顶）。"""
        self.add(tick, bytes([0xE0 | ch, value & 0x7F, (value >> 7) & 0x7F]))

    def bend_range(self, ch: int, semitones: int, tick: int, cents=None) -> None:
        """RPN 0x0000 弯音灵敏度；cents 为可选的 CC38 音分微调。"""
        self.cc(ch, 101, 0, tick)
        self.cc(ch, 100, 0, tick)
        self.cc(ch, 6, semitones, tick)
        if cents is not None:
            self.cc(ch, 38, cents, tick)
        self.cc(ch, 101, 127, tick)   # 退出 RPN 状态（真实导出器常见写法）
        self.cc(ch, 100, 127, tick)

    def program(self, ch: int, prog: int, tick: int) -> None:
        self.add(tick, bytes([0xC0 | ch, prog]))

    def render(self) -> bytes:
        out = bytearray()
        last = 0
        for tick, _, raw in sorted(self.ev, key=lambda x: (x[0], x[1])):
            out += vlq(tick - last) + raw
            last = tick
        out += vlq(0) + meta(0x2F, b"")
        return b"MTrk" + struct.pack(">I", len(out)) + bytes(out)


def build() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # 0 升降号 -> C 大调
    t0.add(0, meta(0x06, b"Intro"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)
    t1.cc(0, 11, 30, 0)        # p
    t1.cc(0, 11, 100, 3840)    # ff
    t1.cc(0, 11, 70, 5760)     # mf
    melody = [
        (60, 480, 0), (62, 480, 480), (64, 480, 960), (65, 480, 1440),
        (67, 960, 1920), (69, 480, 2880), (71, 480, 3360),
        (72, 480, 3840), (72, 480, 4320), (76, 960, 4800),      # 同音重复 -> 延音
        (67, 160, 5760), (67, 160, 5920), (67, 160, 6080),      # 三连音
        (69, 480, 6720), (71, 480, 7200),                       # 前面留 480 休止
    ]
    for pitch, dur, start in melody:
        t1.note(0, pitch, 90, start, dur)

    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    for p in (48, 52, 55):   # C
        t2.note(1, p, 70, 0, BAR)
    for p in (53, 57, 60):   # F
        t2.note(1, p, 70, BAR, BAR)
    for p in (48, 52, 55):   # C
        t2.note(1, p, 70, BAR * 2, 960)
    for p in (55, 59, 62):   # G
        t2.note(1, p, 70, BAR * 2 + 960, 960)
    for p in (53, 57, 60):   # F
        t2.note(1, p, 70, BAR * 3, BAR)

    # 轨道 3  Pad：专门覆盖「音符跨小节线」这个最容易出错的场景。
    # MIDI 允许一个音符跨越小节线，但 MusicXML 必须把它切开、段间加 <tie>，
    # 否则该小节的 duration 会超出拍号规定值，MuseScore 会报错或强行排乱。
    t3 = Track()
    t3.add(0, meta(0x03, b"Pad"))
    t3.program(2, 89, 0)
    t3.note(2, 48, 70, BAR * 0 + 1440, 960)    # m1 第 4 拍 -> m2 第 1 拍（短跨）
    t3.note(2, 60, 70, BAR * 1 + 960, 2880)    # m2 第 3 拍 -> m3 末（跨 5 拍，拆 half + whole）

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 4, DIV)
    return header + t0.render() + t1.render() + t2.render() + t3.render()


LRC = """[ti:测试]
[ar:xueyuejue]
[00:00.00]风霜染尽客行袍
[00:02.00]江湖夜雨十年灯
[00:04.00]桃李春风一杯酒
[00:06.00]江湖夜雨十年灯
"""


# ---------------------------------------------------------------------------
# 第二份素材：模拟"真实录音转出的 MIDI"，专门覆盖时值量化与调性判定。
#
# 真实录音 MIDI 有两个特征会让朴素的记谱实现出错：
#   1) note-off 早于下一个音头（门限时间，DAW 默认常见 85%），
#      于是八分音符的时长是 0.425 拍而不是 0.5 拍；
#   2) 旋律是五声/六声的，缺某几个音级，K-S 调性识别容易判偏。
#
# 这里用 A 羽调式（音级 A B C D E G，没有 F / F#）、八分音符、85% 门限，
# 终止音落在 A。正确结果应是 1=C（a 小调，主音=6），且时值全部是八分音符。
# ---------------------------------------------------------------------------
HUMAN_PITCHES = [69, 67, 64, 67, 69, 72, 69, 67,   # A G E G A C A G
                 64, 67, 69, 67, 64, 62, 60, 62]   # E G A G E D C D
HUMAN_DIV = 960
HUMAN_GATE = 0.85          # 门限：实际时长 = 音头间隔 × 0.85
HUMAN_UNIT = 480           # 八分音符 = 480 tick
HUMAN_LEAD = 4 * 4 * HUMAN_DIV   # 开头空 4 小节，复现"前几小节全是休止"的情况


def build_humanized() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x51, (833333).to_bytes(3, "big")))      # 72 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x03, b"Conductor"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 53, 0)
    for i, p in enumerate(HUMAN_PITCHES):
        start = HUMAN_LEAD + i * HUMAN_UNIT
        dur = int(HUMAN_UNIT * HUMAN_GATE)                  # 408 tick
        t1.note(0, p, 90, start, dur)
    # 终止音拉长，落在 A 上（羽调式的终止）
    last = HUMAN_LEAD + len(HUMAN_PITCHES) * HUMAN_UNIT
    t1.note(0, 69, 90, last, int(HUMAN_DIV * 2 * HUMAN_GATE))   # 二分音符，1360 tick

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, HUMAN_DIV)
    return header + t0.render() + t1.render()


# ---------------------------------------------------------------------------
# 第三份素材：带打击乐轨的编曲工程（几乎每首歌的 MIDI 都是这个形状）。
#
# 通道 10（index 9）是 GM 规定的打击乐通道，音高是鼓件编号不是音级。这份素材
# 里鼓的音符数（192）远超旋律（8），旧实现会把鼓当成"旋律轨"，谱面变成
# `1,, #4,, #6,,` 的垃圾，和弦标记和歌词也跟着挂错地方。
#
# 正确结果：鼓音符全被丢弃、旋律轨判给单声部的 Vocal、Piano 仍是伴奏。
# ---------------------------------------------------------------------------
DRUM_BARS = 8


def build_drums() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))    # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))         # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))                # C 大调

    # 旋律：单声部，8 个四分音符
    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)
    for i, p in enumerate([60, 62, 64, 65, 67, 69, 71, 72]):
        t1.note(0, p, 90, i * BAR, BAR)

    # 钢琴：柱式和弦，每小节 3 个音（复音数 3，明显不是旋律）
    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    for bar in range(DRUM_BARS):
        for p in (48, 52, 55):
            t2.note(1, p, 70, bar * BAR, BAR)

    # 鼓：通道 9，十六分音符踩镲 + 底鼓 + 军鼓，音符数远超旋律
    t3 = Track()
    t3.add(0, meta(0x03, b"Drums"))
    t3.program(9, 0, 0)
    for bar in range(DRUM_BARS):
        for k in range(16):
            st = bar * BAR + k * 120
            t3.note(9, 42 if k % 2 == 0 else 46, 100, st, 60)   # 踩镲
            if k % 4 == 0:
                t3.note(9, 36, 110, st, 120)                    # 底鼓
            if k % 4 == 2:
                t3.note(9, 38, 110, st, 120)                    # 军鼓

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 4, DIV)
    return header + t0.render() + t1.render() + t2.render() + t3.render()


# ---------------------------------------------------------------------------
# 第四份素材：一行歌词跨两小节，而旋律音数多于字数。
#
# 这是真实歌曲的常态（衬腔、走句、一字多音）：LRC 一行 4 个字，旋律在两小节里
# 唱 8 个音。早先按「第 k 个音领第 k 个字」顺序发，4 个字全被第一小节吃完，
# 第二小节一个词都没有——看上去像漏词。正确行为是按行内音数铺开，两小节都
# 应该有字。
# ---------------------------------------------------------------------------
MELISMA_LRC = """[ti:一字多音]
[ar:xueyuejue]
[00:00.00]一二三四
[00:04.00]五六七八
"""


def build_melisma() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))    # 120BPM，一小节 2 秒
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))         # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))                # C 大调

    # 每小节 4 个四分音符，两小节 8 个音；歌词一行只有 4 个字
    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)
    for i, p in enumerate([60, 62, 64, 65, 67, 69, 71, 72]):
        t1.note(0, p, 90, i * (BAR // 4), BAR // 4)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


# ---------------------------------------------------------------------------
# 第五份素材：一小节两个和弦 + 中途变速。
#
# 两件事都是真实流行歌的常态，也都曾被实现漏掉：
#   1) `| C  Am | F  G |` 一小节换两次和弦。按小节汇总伴奏音只会得到一个和弦，
#      后半小节的和声在谱面上根本不存在；
#   2) 副歌提速（120 → 90 这里反过来是降速），页眉只写第一个速度，
#      照着唱就会把后半首唱快。
#
# 正确结果：8 个小节，每小节一个起点和弦（标记行）+ 一个第三拍和弦（音符上方），
# 页眉写成 "♩=120 → 90(第5小节)"，第 5 小节上有 ♩=90 的速度标记。
# ---------------------------------------------------------------------------
HARMONY_BARS = 8
HARMONY_MEL = [72, 71, 69, 67]        # 1' 7 6 5
# (小节奇数, 前半小节和弦, 后半小节和弦)
HARMONY_PROG = [((48, 52, 55), (45, 48, 52)),    # C  -> Am
                ((41, 45, 48), (43, 47, 50))]    # F  -> G


def build_harmony() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))            # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))                 # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))                        # C 大调
    t0.add(4 * BAR, meta(0x51, bytes([0x0A, 0x2C, 0x2B])))      # 第 5 小节起 90BPM

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)
    for bar in range(HARMONY_BARS):
        for b, p in enumerate(HARMONY_MEL):
            t1.note(0, p, 90, bar * BAR + b * DIV, DIV)

    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    for bar in range(HARMONY_BARS):
        first, second = HARMONY_PROG[bar % 2]
        for p in first:
            t2.note(1, p, 70, bar * BAR, 2 * DIV)
        for p in second:
            t2.note(1, p, 70, bar * BAR + 2 * DIV, 2 * DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + t1.render() + t2.render()


# ---------------------------------------------------------------------------
# 第六份素材：弱起（anacrusis）。
#
# 歌本里大量曲子是从弱拍进唱的：`| 5 | 1' 7 6 5 |`。MIDI 里这个 5 就从 tick 0
# 开始，于是第一小节天然不满四拍。若照 `tick / 小节长` 划小节线，整条网格会
# 整体左移一拍——谱面上每一小节的重音都落到第 4 拍，小节线全部错位。
#
# 正确结果：首小节单独成一栏且不编号（弱起 1 拍），后面两个完整小节编号 1、2；
# 和弦也要按新网格切窗，弱起小节是 G，第一个完整小节才是 C。
# ---------------------------------------------------------------------------
PICKUP_BARS = 2


def build_pickup() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))    # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))         # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))                # C 大调

    # 旋律：弱起 1 拍（G5），然后两个完整小节的四分音符，末音正好收在小节线上
    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)
    t1.note(0, 67, 90, 0, DIV)                                   # 弱起：5
    off = DIV
    for p in (72, 71, 69, 67, 64, 65, 67, 72):                   # 1' 7 6 5 | 3 4 5 1'
        t1.note(0, p, 90, off, DIV)
        off += DIV

    # 伴奏：弱起小节配属和弦 G，第一个完整小节才是主和弦 C —— 弱起进主和弦
    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    for p in (43, 47, 50):                                        # G
        t2.note(1, p, 70, 0, DIV)
    for p in (48, 52, 55):                                        # C
        t2.note(1, p, 70, DIV, 2 * DIV)
    for p in (45, 48, 52):                                        # Am
        t2.note(1, p, 70, DIV + 2 * DIV, 2 * DIV)
    for p in (41, 45, 48):                                        # F
        t2.note(1, p, 70, BAR + DIV, 2 * DIV)
    for p in (43, 47, 50):                                        # G
        t2.note(1, p, 70, BAR + 3 * DIV, 2 * DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + t1.render() + t2.render()


def build_karaoke() -> bytes:
    """带 MIDI 内置歌词（0x05 lyric meta）的卡拉 OK 文件。

    真实 .mid 里的歌词事件比「一个事件一个汉字」脏得多，这份素材把常见写法
    一次塞齐，用来锁住规整规则：
      - @KMIDI / @TITLE 之类的文件元数据
      - "-" / "_" 表示一字多音的延续（不产生新音节，前一个字自然拖长）
      - "/" 换行、"+" 续行前缀
      - 中文标点、英文单词、尾随空格
    伴奏是柱式和弦（音符多、复音率高），歌词事件全在 Vocal 轨上 —— 顺便
    验证「歌词所在轨」能把旋律轨判对。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 54, 0)                     # Voice Oohs
    # 两小节、8 个四分音符；歌词事件的 tick 与这些音头一致
    for i, pitch in enumerate((60, 62, 64, 65, 67, 69, 71, 72)):
        t1.note(0, pitch, 90, i * 480, 480)

    def lyric(tick: int, text: str) -> None:
        t1.add(tick, meta(0x05, text.encode("utf-8")))

    lyric(0, "@KMIDI KARAOKE FILE")   # 元数据，跳过
    lyric(0, "你")
    lyric(480, "-")                  # 延续 -> 「你」拖两个音
    lyric(960, "好，")                # 中文标点不占音节
    lyric(1440, "_")                 # 延续 -> 「好」拖两个音
    lyric(1920, "/")                 # 换行
    lyric(1920, "+世界")              # 续行前缀；两个字共享 [1920,2880)
    lyric(2880, "Hello ")            # 英文单词是一个音节，尾空格要 trim
    lyric(3360, "-")                 # 延续 -> Hello 拖两个音

    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    for bar, chord in ((0, (48, 52, 55)), (BAR, (53, 57, 60))):
        for p in chord:
            t2.note(1, p, 70, bar, BAR)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + t1.render() + t2.render()


def build_meter() -> bytes:
    """中途变拍号 + 变速 + 鼓轨 + 内置歌词 + 伴奏和弦的「混合压力」素材。

    真实编曲工程导出的 .mid 往往同时带着这些特征，分开测都过、混在一起就
    互相带偏（拍号取最后一个 -> 弱起误判 -> 网格平移 -> 歌词与和弦全错位）。
    时间轴（division=480）：

        4/4 × 2 小节 : 0    ~ 3840   (每小节 1920)
        3/4 × 2 小节 : 3840 ~ 6720   (每小节 1440)
        6/8 × 2 小节 : 6720 ~ 9600   (每小节 1440，6 个八分音符)

    另外故意在伴奏轨重复声明同样的 0x58，验证多轨重复拍号不会被当成变拍号；
    通道 10 放几个鼓点，验证打击乐不会污染旋律轨判定。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))    # 120 BPM
    t0.add(3840, meta(0x51, bytes([0x0A, 0x2C, 0x2A])))  # 666666us -> 90 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))          # 4/4
    t0.add(3840, meta(0x58, bytes([3, 2, 24, 8])))       # 3/4
    t0.add(6720, meta(0x58, bytes([6, 3, 24, 8])))       # 6/8
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 54, 0)
    # 4/4：每小节 4 个四分音符
    for bar in range(2):
        for b in range(4):
            t1.note(0, 60 + b, 90, bar * 1920 + b * 480, 480)
    # 3/4：每小节 3 个四分音符
    for bar in range(2):
        for b in range(3):
            t1.note(0, 64 + b, 90, 3840 + bar * 1440 + b * 480, 480)
    # 6/8：每小节 6 个八分音符
    for bar in range(2):
        for b in range(6):
            t1.note(0, 67 + b, 90, 6720 + bar * 1440 + b * 240, 240)

    def lyric(tick: int, text: str) -> None:
        t1.add(tick, meta(0x05, text.encode("utf-8")))

    # 真实卡拉 OK 的写法：每个旋律音头一个事件，一字多音用 "-" 延续。
    # 只有 480 与 4320 两处延续，所以应当恰好产生 2 组连音线。
    onsets = [0, 480, 960, 1440, 1920, 2400, 2880, 3360,
              3840, 4320, 4800, 5280, 5760, 6240,
              6720, 6960, 7200, 7440, 7680, 7920,
              8160, 8400, 8640, 8880, 9120, 9360]
    words = "春风又绿江南岸明月何时照我还归去来兮风雪夜归人归"
    wi = 0
    for tick in onsets:
        if tick in (480, 4320):
            lyric(tick, "-")
        else:
            lyric(tick, words[wi])
            wi += 1

    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    # 多轨重复声明同一拍号：不该被算成「变拍号」
    t2.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t2.add(3840, meta(0x58, bytes([3, 2, 24, 8])))
    bars = [
        (0,    1920, (48, 52, 55)),   # C
        (1920, 1920, (53, 57, 60)),   # F
        (3840, 1440, (55, 59, 62)),   # G
        (5280, 1440, (48, 52, 55)),   # C
        (6720, 1440, (53, 57, 60)),   # F
        (8160, 1440, (55, 59, 62)),   # G
    ]
    for start, length, chord in bars:
        for p in chord:
            t2.note(1, p, 70, start, length)

    t3 = Track()
    t3.add(0, meta(0x03, b"Drums"))
    for bar_start in (0, 1920, 3840, 5280, 6720, 8160):
        t3.note(9, 36, 100, bar_start, 120)   # channel index 9 = MIDI 通道 10

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 4, DIV)
    return header + t0.render() + t1.render() + t2.render() + t3.render()


def build_modulation() -> bytes:
    """中途转调（1=C → 1=D → 1=F）的混合压力素材，12 小节 4/4。

    时间轴（division=480，每小节 1920）：
        第 1~4 小节  0     ~ 7680   C 大调 (0x59 sf=0)
        第 5~8 小节  7680  ~ 15360  D 大调 (0x59 sf=+2)，同时降速到 90 BPM
        第 9~12 小节 15360 ~ 23040  F 大调 (0x59 sf=-1)

    验证要点：
      * 同一个绝对音高 C4=60 在三段里应分别记作 1 / #6 / 5 —— 三段旋律
        每小节第一个音都故意放 C4，唱名不随调变就是没生效；
      * 伴奏在 F 段放 Bb 三和弦，降号调里应写 Bb 而不是 A#；
      * 转调点与变速点同落在第 5 小节，两种 attributes 要合进一个块；
      * 伴奏轨重复声明 0x59 不算转调；鼓轨、内置歌词、melisma 全部叠加，
        确认转调不会把歌词/和弦/时值带偏。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))     # 120 BPM
    t0.add(7680, meta(0x51, bytes([0x0A, 0x2C, 0x2A])))  # 666666us -> 90 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))                  # C 大调
    t0.add(7680, meta(0x59, bytes([2, 0])))                # D 大调
    t0.add(15360, meta(0x59, bytes([(-1) & 0xFF, 0])))     # F 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 54, 0)
    # 每段四个小节，每小节 4 个四分音符；每小节第一个音都是 C4=60。
    scales = [
        (60, 62, 64, 65),   # C 段：C D E F
        (60, 62, 64, 66),   # D 段：C D E F#
        (60, 65, 67, 69),   # F 段：C F G A
    ]
    words = "春风又绿江南岸明月何时照我还归去来兮风雪夜归人田园将芜胡不归既自以心为形役奚惆怅而独悲悟已往之不谏知来者之可追实迷途其未远觉今是而昨非"
    wi = 0
    onsets = []
    for seg in range(3):
        for bar in range(4):
            base = seg * 4 * 1920 + bar * 1920
            for beat in range(4):
                tick = base + beat * 480
                t1.note(0, scales[seg][beat], 90, tick, 480)
                onsets.append(tick)
    # 每个音头一个 0x05 事件；两处用 "-" 延续，应恰好产生 2 组连音线。
    for tick in onsets:
        if tick in (480, 8160):
            t1.add(tick, meta(0x05, b"-"))
        else:
            t1.add(tick, meta(0x05, words[wi % len(words)].encode("utf-8")))
            wi += 1

    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    # 多轨重复声明调号：归一化时同 tick 去重，不能算成额外转调
    t2.add(0, meta(0x59, bytes([0, 0])))
    t2.add(7680, meta(0x59, bytes([2, 0])))
    chords = [
        (48, 52, 55),   # C
        (53, 57, 60),   # F
        (50, 54, 57),   # D
        (55, 59, 62),   # G
        (53, 57, 60),   # F
        (46, 50, 53),   # Bb —— 降号调里应写作 Bb 而非 A#
    ]
    for seg in range(3):
        for bar in range(4):
            start = seg * 4 * 1920 + bar * 1920
            chord = chords[seg * 2 + (bar % 2)]
            for p in chord:
                t2.note(1, p, 70, start, 1920)

    t3 = Track()
    t3.add(0, meta(0x03, b"Drums"))
    for bar in range(12):
        t3.note(9, 36, 100, bar * 1920, 120)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 4, DIV)
    return header + t0.render() + t1.render() + t2.render() + t3.render()


def build_transpose_key() -> bytes:
    """--transpose 的调号素材：1=Bb（降号调）起步，第 5 小节转到 1=D（升号调）。

    8 小节 4/4，division=480：
        第 1~4 小节  0    ~ 7680   Bb 大调 (0x59 sf=-2)
        第 5~8 小节  7680 ~ 15360  D  大调 (0x59 sf=+2)

    验证要点：
      * 不带 --transpose 时页眉是「1=Bb 大调 → 1=D(第5小节)」，两段唱名
        都是 1 2 3 4 —— 调号已经换过，唱名不该跟着绝对音高走；
      * --transpose +2 后调号必须整体上移一个全音（「1=C → 1=E」），而不是
        只把音符移走、页眉还写着 1=Bb（那样唱名会变成 2 3 4 5）；
      * --transpose +1 要落到「1=B → 1=Eb」：跨出零点时取升降号最少的等价
        写法（Bb+1 是 5 个升号的 B，不是 7 个降号的 Cb）；
      * --transpose +12 只换八度，调号一个字都不许变。
      * 每段用足 7 个音级，避免被五声调式判定（那会改掉 do 的位置）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))        # 500000us -> 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))             # 4/4
    t0.add(0, meta(0x59, bytes([(-2) & 0xFF, 0])))          # Bb 大调
    t0.add(7680, meta(0x59, bytes([2, 0])))                 # D 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 73, 0)                                    # Flute
    # Bb 段（Bb C D Eb / F G A Bb 上下行），D 段（D E F# G / A B C# D）。
    bb = [70, 72, 74, 75, 77, 79, 81, 82, 82, 81, 79, 77, 75, 74, 72, 70]
    dd = [62, 64, 66, 67, 69, 71, 73, 74, 74, 73, 71, 69, 67, 66, 64, 62]
    for bar in range(8):
        scale = bb if bar < 4 else dd
        for beat in range(4):
            t1.note(0, scale[(bar % 4) * 4 + beat], 88,
                    bar * 1920 + beat * 480, 480)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_poly_gate() -> bytes:
    """复调轨的门限因子按声部估（v1.56.0）。

    钢琴双手：左手是每 240 tick 一个的八分连奏音（dur == ioi == 240，不
    携带门限信息），右手是 DAW 门限 70% 的四分音符（只响 336 tick、
    间隔 480）。整轨音头因此每 240 tick 一个，第一遍估门限时右手的
    dur/ioi = 336/240 = 1.4 被当成无效样本丢掉，左手 240/240 = 1.0 灌满
    样本，全局 gate 落到 1.0 —— 右手 12 个四分音符全被写成附点八分
    （1_. 2_. 3_. 4_.），MusicXML 补出 12 个 16 分休止，HTML 印出 12 个
    附点八分，三端拍数各不相同。

    正确行为：只对「整轨音头挡在本声部下一音头前面」的音另按本声部口径
    估一个 laneGate（这里 0.7）并还原；左手连奏音与末音都不套用还原。
    右手回到 1 2 3 4，左手 24 个八分音一字不改。末音收在小节线上，免得
    被判弱起。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    for i in range(24):                         # 左手：24 个八分连奏音
        t1.note(0, 48 + (i % 3), 70, i * 240, 240)
    scale = [60, 62, 64, 65, 67, 69, 71, 72, 71, 69, 67, 65]
    for i, p in enumerate(scale):               # 右手：门限 70% 的四分音符
        t1.note(0, p, 90, i * DIV, 336 if i < 11 else DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_poly_gap() -> bytes:
    """复调轨按声部补空档（v1.55.0）。

    钢琴双手：左手每小节按住一个全音符，右手是 DAW 门限 85% 的四分音符
    （只响 400 tick、间隔 480）。整轨因此被判成复调（monophonic=false），
    v1.54.0 的「空档并进前一个音」被整轨开关一刀切掉：右手 4/4 一小节
    只剩 3 拍（1_. 2_. 3_. 4_.），MusicXML 却按原始时值补出 7 个 16 分
    休止，HTML 也印出 7 个附点八分——三端拍数各不相同。

    正确行为是按声部各自算「下一个音头」：右手补成四个四分音符，左手
    全音符仍单独成声部、时值一字不改。末音收在小节线上，免得被判弱起。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    for bar in range(2):                       # 左手：两个全音符
        t1.note(0, 48, 70, bar * 4 * DIV, 4 * DIV)
    for i, p in enumerate([60, 62, 64, 65, 67, 69, 71]):
        t1.note(0, p, 90, i * DIV, DIV - 80)   # 右手：只响 400 tick
    t1.note(0, 72, 90, 7 * DIV, DIV)           # 末音收在小节线

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_rest_split() -> bytes:
    """v1.58.0：不规则休止间隙必须拆成标准时值之和。

    4/4 三小节，非标准间隙都放在小节末尾，前两小节文本谱仍守恒 4 拍：
      小节 1  0 起十六分(120)      -> 小节末剩 1800(3.75 拍)
      小节 2  1920 起四分(480)     -> 小节末剩 1440(3 拍，附点二分，精确对照)
      小节 3  3840 起十六分(120)、4800 起十六分、5520 起八分
              -> 间隙 840(1.75 拍)、600(1.25 拍)，最后一小节按惯例允许
                 尾上休止不满
    旧版把三段分别写成 whole / half / quarter 休止，<duration> 精确但
    <type> 只是 durTypeDot() 兜底猜的近似值；修复后应拆成
    (附点二分 + 附点八分) / (附点四分 + 16 分) / (四分 + 16 分)。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"rest_split"))
    t0.add(0, meta(0x51, struct.pack(">I", 500000)[1:]))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t = Track()
    t.add(0, meta(0x03, b"Vocal"))
    t.note(0, 60, 100, 0, 120)
    t.note(0, 62, 100, BAR, 480)
    t.note(0, 64, 100, BAR * 2, 120)
    t.note(0, 65, 100, BAR * 2 + 960, 120)
    t.note(0, 67, 100, BAR * 2 + 1680, 240)
    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t.render()


def build_rest_midbar() -> bytes:
    """v1.59.0：小节中间的不规则休止必须精确拆段，拍数守恒。

    4/4 两小节：
      小节 1  0 起十六分(120) -> 960 起十六分 -> 1680 起八分(240)
              间隙 840(1.75 拍) 与 600(1.25 拍) 都夹在小节中间
      小节 2  四个四分音符（保证第 1 小节不是最后一行，拍数校验会查它）
    旧版把两段按最近档记成 0.(1.5 拍) / 0(1 拍)，一小节只读出 3.5 拍；
    修复后写成 0. -= / 0 -=，两小节都正好 4 拍。
html_rests 是 v1.61.0 的 HTML 休止符拆列样本：1.75 / 1.25 / 2.5 / 2.25 拍
四段不规则间隙分别拆成 1.5+0.25 / 1.0+0.25 / 2.0+0.5 / 2.0+0.25 两列，
另留 0.75 / 1.0 拍两个精确档作对照（单列，不许碎片化）；所有间隙与后音头
都落在小节内，避开 HTML 不补跨小节间隙的既有门控。HTML 里每个 0 列
画出来的拍数之和必须与文本谱、MusicXML 一致。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"rest_midbar"))
    t0.add(0, meta(0x51, struct.pack(">I", 500000)[1:]))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t = Track()
    t.add(0, meta(0x03, b"Vocal"))
    t.note(0, 60, 100, 0, 120)
    t.note(0, 62, 100, 960, 120)
    t.note(0, 64, 100, 1680, 240)
    t.note(0, 65, 100, BAR + 0, 480)
    t.note(0, 67, 100, BAR + 480, 480)
    t.note(0, 69, 100, BAR + 960, 480)
    t.note(0, 71, 100, BAR + 1440, 480)
    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t.render()




def build_html_rests() -> bytes:
    """v1.61.0：HTML 休止符按精确档位之和拆列，与文本谱 / MusicXML 对齐。

    4/4 四小节，DIV=480、BAR=1920。每段间隙后面都紧跟一个音头（触发
    exactRest），且间隙与后音头都落在同一小节内 —— HTML 的 openBar 会
    重置 prevEnd，音头若正好在小节起点，跨小节的间隙就不补休止符了。
      小节 1  0.25 音 + 840(1.75) + 0.25 音 + 600(1.25) + 0.5 音
      小节 2  0.25 音 + 360(0.75 精确档) + 0.25 音 + 1200(2.5) + 0.25 音
      小节 3  0.25 音 + 1080(2.25) + 0.25 音 + 480(1.0 精确档) + 0.25 音
      小节 4  四个四分音符（保证前三小节都不是末小节）
    旧版 HTML 把 1.75 / 1.25 / 2.5 / 2.25 拍按最近档画成 1.5 / 1 / 2 /
    2 拍；修复后拆成 quarter dotted+sixteenth / quarter+sixteenth /
    half+eighth / half+sixteenth，拍数守恒。0.75 与 1.0 拍是精确档，
    必须保持单列，不许碎片化。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"html_rests"))
    t0.add(0, meta(0x51, struct.pack(">I", 500000)[1:]))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t = Track()
    t.add(0, meta(0x03, b"Vocal"))
    # 小节 1：1.75 拍 + 1.25 拍
    t.note(0, 60, 100, 0, 120)
    t.note(0, 62, 100, 960, 120)
    t.note(0, 64, 100, 1680, 240)
    # 小节 2：0.75 拍精确档 + 2.5 拍
    t.note(0, 65, 100, BAR + 0, 120)
    t.note(0, 67, 100, BAR + 480, 120)
    t.note(0, 69, 100, BAR + 1800, 120)
    # 小节 3：2.25 拍 + 1.0 拍精确档
    t.note(0, 71, 100, BAR * 2 + 0, 120)
    t.note(0, 72, 100, BAR * 2 + 1200, 120)
    t.note(0, 74, 100, BAR * 2 + 1800, 120)
    # 小节 4：四个四分音符收尾
    for k in range(4):
        t.note(0, 69 + k, 100, BAR * 3 + k * 480, 480)
    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t.render()


def build_html_dots() -> bytes:
    """v1.60.0：HTML 附点标记的三端一致性素材。

    4/4 四小节，DIV=480：
      小节 1  0.75 / 0.375 / 0.375 / 1.5 / 1.0 拍的单音（首尾相接，不留空档）
      小节 2  0.75 拍单音 + 0.75 拍附点八分休止 + 1.5 拍单音 + 1.0 拍单音
              （首尾填满 1920 tick，不留不足半拍的尾休止）
      小节 3  两串 0.75 拍柱式和弦 + 一串 1.5 拍和弦 + 1.0 拍单音
      小节 4  3.0 拍长音（简谱 5 - -，靠延音线表达，不该画附点）+ 1.0 拍单音
    文本谱的附点后缀与 MusicXML 的 <dot/> 是既有的真值，HTML 必须跟上。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"html_dots"))
    t0.add(0, meta(0x51, struct.pack(">I", 500000)[1:]))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t = Track()
    t.add(0, meta(0x03, b"Vocal"))
    # 小节 1：四种附点档位都不留空档，避免时值量化把它们拉长
    t.note(0, 60, 100, 0, 360)        # 0.75  附点八分
    t.note(0, 62, 100, 360, 180)      # 0.375 附点十六分
    t.note(0, 64, 100, 540, 180)      # 0.375 附点十六分
    t.note(0, 65, 100, 720, 720)      # 1.5   附点四分
    t.note(0, 67, 100, 1440, 480)     # 1.0   四分（精确档，不画点）
    # 小节 2：0.75 拍附点八分单音 + 0.75 拍附点八分休止 + 1.5 拍附点四分
    # + 1.0 拍四分，正好填满 1920 tick；不留 0.25 拍尾休止（不足半拍门槛
    # 会被吞掉，check_bar_beats.py 会报这一小节只有 3.75 拍）。
    t.note(0, 69, 100, 1920, 360)
    t.note(0, 71, 100, 2640, 720)     # 前面 2280..2640 留 360 附点八分休止
    t.note(0, 72, 100, 3360, 480)
    # 小节 3：柱式和弦走 chordColumn，附点只能画一次
    for p in (60, 64, 67):
        t.note(1, p, 90, 3840, 360)
    for p in (62, 65, 69):
        t.note(1, p, 90, 4200, 360)
    for p in (59, 62, 67):
        t.note(1, p, 90, 4560, 720)
    t.note(0, 74, 100, 5280, 480)
    # 小节 4：3 拍长音靠延音线表达，不该画附点
    t.note(0, 72, 100, 5760, 1440)
    t.note(0, 71, 100, 7200, 480)
    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t.render()


def build_gate_gap() -> bytes:
    """门限衰减留下的空档必须并进前一个音（v1.54.0）。

    真实演奏的 note-off 普遍早于下一个音头（DAW 的门限默认值多在 85%~90%），
    所以四分音符常常只响 400 tick、间隔 480。谱面照原样记就是「附点八分 +
    看不见的十六分休止」：文本谱一小节只剩 3 拍，MusicXML 却单独补出一串
    16 分休止，三端对不上。正确行为是把「写不出休止符」的空档并进前一个音，
    一小节就是四个四分音符。

    第 2 小节留一个真正的四分休止（空档 480 tick）作反向对照：合并只针对
    不足半拍、且不到音长三分之一的空档，真休止一个都不能丢。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    for i, p in enumerate([60, 62, 64, 65]):   # 第 1 小节：门限四分音符
        t1.note(0, p, 90, i * DIV, DIV - 80)   # 只响 400 tick
    t1.note(0, 67, 90, 4 * DIV, DIV)           # 第 2 小节：四分音符 + 四分休止
    t1.note(0, 69, 90, 6 * DIV, DIV - 80)      # 再一个门限音
    t1.note(0, 71, 90, 7 * DIV, DIV)           # 末音收在小节线（免被判成弱起）

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_overfull() -> bytes:
    """时值折算不许把小节撑过拍号；倚音不许吞掉前面的休止（v1.53.0）。

    3 小节 4/4，division=480（末音收在小节线上，不会被误判成弱起）：
        第 1 小节  0    ~ 1920   四个四分音符，把小节填满
        第 2 小节  1920 ~ 3840   16 分音符 + 3.75 拍休止
        第 3 小节  3840 ~ 5760   四分音符 + 1 拍休止 + 倚音 D5 + 二分音符

    两个缺陷：
      * durationSuffix() 把表外时值吸附到最近档，3.75 拍落在 3 与 4 之间时
        向上取整成 4 拍（`0 - - -`）——那一小节读成 4.25 拍，后面每小节的
        拍位整体错位。修复后拆成 `0 - -` + `-_.`，正好 3.75 拍。
      * 倚音整颗跳过时把前面的空白一起跳过（先跳倚音再算 gap），第 3 小节
        那 1 拍休止会整块消失，`0 (2')5'` 被印成 `(2')5'`，小节少一拍。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 73, 0)                               # Flute
    # 第 1 小节铺满，开头就不留白，弱起判定不会把网格整体平移
    for i, pitch in enumerate([72, 76, 79, 84]):
        t1.note(0, pitch, 88, i * 480, 480)
    # 第 2 小节：16 分音符之后空 3.75 拍（休止撑爆的路径）
    t1.note(0, 72, 88, 1920, 120)
    # 第 3 小节：四分音符 + 1 拍休止，随后是紧贴主音的倚音
    t1.note(0, 72, 88, 3840, 480)
    t1.note(0, 74, 90, 4770, 14)                       # 倚音 D5（极短，紧跟 G5）
    t1.note(0, 79, 88, 4800, 960)                      # 主音 G5，二分音符

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_pentatonic() -> bytes:
    """中国五声调式压力素材：C 宫五声、终止音 G 的「G 徵调式」。

    故意不写 0x59 调号，逼 estimateKey 走自动猜调：Krumhansl-Schmuckler
    的七声大/小调轮廓会把这首判成 G 大调（1=G），整份谱子的唱名全错。
    正确结果应按宫音记成 1=C，终止音 G 记作 5，页眉标「G 徵调式」。

    8 小节 4/4，旋律只使用 C D E G A 五个音级；叠加同样只用五声音的钢琴
    伴奏、鼓轨和 0x05 内置歌词，确认调式判定不会被伴奏/歌词/鼓轨带偏。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    # 关键：这里不写 0x59，自动猜调链路才会被走到
    t0.add(0, meta(0x06, b"Pentatonic"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 54, 0)
    melody = [
        60, 62, 64, 67,   69, 67, 64, 62,
        60, 62, 64, 67,   69, 67, 64, 60,
        67, 69, 72, 74,   76, 74, 72, 67,
        60, 62, 64, 67,   69, 67, 64, 67,   # 末音 G = 终止音（徵）
    ]
    words = "春江潮水连海平海上明月共潮生滟滟随波千万里何处春江无月明江流宛转绕芳甸月照花林皆似霰"
    for i, pitch in enumerate(melody):
        tick = i * 480
        t1.note(0, pitch, 90, tick, 480)
        t1.add(tick, meta(0x05, words[i % len(words)].encode("utf-8")))

    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    # 低音与和弦音都取 C D E G A，不引入偏音
    chords = [
        (48, 55, 64), (50, 57, 62), (52, 55, 60), (50, 57, 64),
        (48, 55, 64), (50, 57, 62), (48, 55, 60), (43, 55, 62),
    ]
    for bar, chord in enumerate(chords):
        for p in chord:
            t2.note(1, p, 70, bar * 1920, 1920)

    t3 = Track()
    t3.add(0, meta(0x03, b"Drums"))
    for bar in range(8):
        t3.note(9, 36, 100, bar * 1920, 120)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 4, DIV)
    return header + t0.render() + t1.render() + t2.render() + t3.render()


# ---- LRC × tempo map 素材 ----
# 8 小节 4/4：前 4 小节 120 BPM（每小节 2 秒），第 5 小节起 60 BPM
# （每小节 4 秒）。每小节 4 个四分音符，LRC 每行 4 个字，时间戳写的是
# **真实秒**，正好落在各小节起点：0 / 2 / 4 / 6 / 8 / 12 / 16 / 20 秒。
#
# 旧解析器按曲首 120 BPM 一把换算：12 秒被算成 tick 11520（应为 9600，
# 整整差一小节），16 / 20 秒甚至超出曲终，后半段歌词直接消失。
# 所以这份素材能一眼看出「tempo map 到底接没接上」。
TEMPOLRC_LINES = [
    (0.0, "春风又绿"), (2.0, "江南岸边"),
    (4.0, "明月何时"), (6.0, "照我还乡"),
    (8.0, "小楼昨夜"), (12.0, "又东风起"),
    (16.0, "故国不堪"), (20.0, "回首月中"),
]


def _fmt_lrc_ts(sec: float) -> str:
    mm = int(sec // 60)
    rest = sec - mm * 60
    return f"[{mm:02d}:{rest:05.2f}]"


def build_tempolrc_lrc() -> str:
    return "\n".join(_fmt_lrc_ts(s) + w for s, w in TEMPOLRC_LINES) + "\n"


def build_tempolrc_offset_lrc() -> str:
    # 每个时间戳 +2 秒、再用 [offset:-2000] 拉回来，产物必须与主 LRC 等价。
    # 负 offset、大小写、元数据混排都在这一份里覆盖。
    head = "[ti:变速歌词]\n[OFFSET:-2000]\n"
    return head + "\n".join(_fmt_lrc_ts(s + 2.0) + w
                            for s, w in TEMPOLRC_LINES) + "\n"


def build_tempolrc_multi_lrc() -> str:
    # 一行两个时间戳：同一句词在 0 秒和 8 秒各出现一次（副歌重复）。
    return ("[00:00.00][00:08.00]重复一句\n"
            "[00:02.00]第二段词\n")


def build_enhanced_lrc() -> str:
    # 增强型 LRC（Enhanced LRC / A2 扩展）：行内 <mm:ss.xx> 标每个字时刻。
    # 这些标签不是歌词字——旧版会把它拆成 "<" "0" ":" 等字符印进谱面。
    return ("[ti:增强型歌词]\n"
            "[00:00.00]<00:00.00>一<00:00.30>二<00:00.60>三<00:00.90>四\n"
            "[00:02.00]<00:02.00>五<00:02.30>六<00:02.60>七<00:02.90>八\n")


def build_tempolrc() -> bytes:
    """8 小节 4/4，tick 7680（第 5 小节）把 120 BPM 降到 60 BPM。"""
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # 0 升降号 -> C 大调
    t0.add(4 * BAR, meta(0x51, bytes([0x0F, 0x42, 0x40])))  # 1000000us -> 60BPM
    t0.add(4 * BAR, meta(0x06, b"Ritardando"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 54, 0)
    scale = [60, 62, 64, 65, 67, 69, 71, 72]
    for i in range(32):                 # 8 小节 × 4 个四分音符
        t1.note(0, scale[i % len(scale)], 90, i * DIV, DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_expression() -> bytes:
    """演奏表情压力素材：CC11 渐强/渐弱、note-on 力度重音、断奏、
    弯音上滑/下滑/颤音、0x06 段落标记，全部混在同一条旋律上。

    旋律刻意做成 32 个**等间隔四分音符**：MIDI 没有显式 staccato 事件，
    短 note-off 既可能是断奏也可能是「短音符 + 休止」，只有在没有休止的
    等间隔音符流里才能唯一判定，这正是 ExpressionMap 的判据前提。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调，避免五声校正干扰
    t0.add(0, meta(0x06, b"Verse"))
    t0.add(4 * BAR, meta(0x06, b"Chorus"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 54, 0)
    # CC11：第 1~2 小节渐强，第 5~6 小节渐弱；2400 的 95 把两段断开，
    # 否则会被算法连成一整条单调链。
    for tick, val in ((0, 30), (480, 45), (960, 60), (1440, 80), (1920, 100),
                      (2400, 95),
                      (7680, 110), (8160, 90), (8640, 70), (9120, 50), (9600, 25)):
        t1.cc(0, 11, val, tick)

    def bend(tick: int, value: int) -> None:
        # 0xE0 的数据是 14 位：低 7 位在前、高 7 位在后
        t1.add(tick, bytes([0xE0, value & 0x7F, (value >> 7) & 0x7F]))

    # 上滑 / 下滑 / 颤音分别落在第 11、13、15 个音（tick 4800/5760/6720）
    # 的发声区间内；回中事件刻意放到区间之外，免得把单调链折断。
    for tick, v in ((4800, 8192), (4900, 9000), (5000, 10000), (5100, 11000)):
        bend(tick, v)
    bend(5250, 8192)
    for tick, v in ((5760, 8192), (5860, 7400), (5960, 6600), (6060, 5800)):
        bend(tick, v)
    bend(6220, 8192)
    for tick, v in ((6720, 8192), (6800, 10000), (6880, 6500),
                    (6960, 10500), (7040, 6200), (7120, 10000)):
        bend(tick, v)
    bend(7250, 8192)

    scale = ([60, 62, 64, 65, 67, 69, 71, 72,
              72, 71, 69, 67, 65, 64, 62, 60] * 2)
    for i, pitch in enumerate(scale):
        tick = i * 480
        vel = 120 if i % 8 == 3 else 80      # 每 8 个音一个重音
        raw = 413                           # 0.86 门限，DAW 常见默认值
        if i == 1:
            raw = 120                       # 极短 -> 断奏（staccatissimo）
        elif i == 2:
            raw = 210                       # 偏短 -> 断奏（staccato）
        t1.note(0, pitch, vel, tick, raw)

    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    chords = [(48, 52, 55), (53, 57, 60), (55, 59, 62), (53, 57, 60)] * 2
    for bar, chord in enumerate(chords):
        for p in chord:
            t2.note(1, p, 70, bar * BAR, BAR)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + t1.render() + t2.render()


# ---------------------------------------------------------------------------
# 声部 / 乐器标注 + 倚音（装饰音）的混合素材。
#
# 三条含音符的声部，各带不同的 GM 音色号（长笛 / 钢琴 / 原声贝斯），用来验证：
#   1) 页眉的「声部：Vocal·长笛, Piano·钢琴, Bass·原声贝斯」标注；
#   2) MusicXML 的 <score-instrument> 写了对应乐器名；
#   3) 旋律轨（单声部的长笛）被正确判定为主旋律，柱式和弦的钢琴、低音贝斯
#      仍是伴奏，不会抢走旋律身份。
# 旋律第一拍前放一个极短的装饰音（B4，14 tick），紧跟 C5 长音 —— 既验证倚音被
# 判定（渲染成主音前的小字装饰音），又验证它不会被误判成断奏或独立占一格。
# ---------------------------------------------------------------------------
def build_parts() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    # 旋律：单声部长笛（GM 73 -> 长笛），第 1 拍前带一个极短倚音 B4->C5
    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 73, 0)
    t1.note(0, 59, 90, 460, 14)                         # 倚音 B4（极短，紧跟 C5）
    melody = [
        (60, 480, 480), (62, 480, 960), (64, 480, 1440), (65, 480, 1920),
        (67, 960, 2400), (69, 480, 3360), (71, 480, 3840),
        (72, 480, 4320), (72, 480, 4800), (76, 960, 5280),
        (74, 480, 6240), (72, 480, 6720), (71, 480, 7200), (69, 960, 7680),
    ]
    for pitch, dur, start in melody:
        t1.note(0, pitch, 90, start, dur)

    # 钢琴：每小节一个柱式和弦（复音数 3，明显不是旋律），GM 0 -> 钢琴
    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    for bar, chord in enumerate([(48, 52, 55), (53, 57, 60),
                                 (48, 52, 55), (53, 57, 60)]):
        for p in chord:
            t2.note(1, p, 70, bar * BAR, BAR)

    # 贝斯：每小节两个长音的单声部低音线，GM 32 -> 原声贝斯
    t3 = Track()
    t3.add(0, meta(0x03, b"Bass"))
    t3.program(2, 32, 0)
    bass = [(48, 0), (48, 960), (43, 1920), (43, 2880),
            (48, 3840), (48, 4800), (43, 5760), (43, 6720)]
    for p, start in bass:
        t3.note(2, p, 80, start, 960)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 4, DIV)
    return header + t0.render() + t1.render() + t2.render() + t3.render()


# ---------------------------------------------------------------------------
# 和弦转位 + 七和弦扩充素材。
#
# 四小节各放一个和声窗（960 tick 一个），刻意只改「低音」和「特征音」，
# 让谱面上能一眼看出转位与和弦类型的区别：
#   第 1 窗  C/E      —— 音级仍是 C E G，但 E 在低音，必须写斜杠
#   第 2 窗  Bm7b5    —— 半减七（B D F A），旧版会只标 Bdim 或干脆不标
#   第 3 窗  G7sus4   —— 挂四七（G C D F），旧版会标成 C sus4 或 G7
#   第 4 窗  C        —— 原位三和弦，用来验证「低音=根音时不写斜杠」
# 旋律用八个上行四分音符（单声部、音域宽），保证旋律轨判定选中它，
# 和弦音全部落在伴奏轨上，不被当成旋律。
# ---------------------------------------------------------------------------
def build_chords() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    # 旋律：C5 起的上行音阶，8 个四分音符 = 2 小节
    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)
    for i, p in enumerate((72, 74, 76, 77, 79, 81, 83, 84)):
        t1.note(0, p, 90, i * DIV, DIV)

    # 伴奏：四窗各一个和弦，窗长 960 tick（4/4 的半小节）
    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    windows = [
        (0,    (52, 55, 60)),        # C/E   —— E3 在低音
        (960,  (47, 50, 53, 57)),    # Bm7b5 —— B D F A
        (1920, (43, 48, 50, 53)),    # G7sus4—— G C D F
        (2880, (48, 52, 55)),        # C     —— 原位
    ]
    for start, chord in windows:
        for p in chord:
            t2.note(1, p, 70, start, 960)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + t1.render() + t2.render()


# ---------------------------------------------------------------------------
# 渐快 / 渐慢（tempo ramp）素材。
#
# DAW 里的 rit. 不是一条曲线，而是几十个连续的 set_tempo 事件。这份素材就是
# 按 DAW 的真实写法造的：每半拍一个自动化节点，一段 accel. 13 个点、一段
# rit. 13 个点，中间夹一段恒定速度，最后阶跃回到 120。
#
#   tick        事件
#   0           ♩=100            曲首速度
#   1920..4800  accel 100→140    每 240 tick 一个点（13 个）
#   4800..5760  停留在 140
#   5760..8640  rit 140→80       每 240 tick 一个点（13 个）
#   8640..13440 停留在 80
#   13440       ♩=120            a tempo（阶跃，不是渐变）
#
# 期望：叠成 4 个记号（♩=100 / accel. 100→140 / rit. 140→80 / ♩=120）。
# 旧版会把 28 个点全当变速列出来，页眉挤满「(第2小节) → (第2小节) → …」。
# ---------------------------------------------------------------------------
def build_tempo_ramp() -> bytes:
    def us(bpm: float) -> bytes:
        micro = int(round(60000000.0 / bpm))
        return bytes([(micro >> 16) & 0xFF, (micro >> 8) & 0xFF, micro & 0xFF])

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    def ramp(start: int, end: int, bpm_from: float, bpm_to: float) -> None:
        """每半拍一个自动化节点，与 DAW 画速度曲线时写出的东西一致。"""
        steps = (end - start) // 240
        for k in range(steps + 1):
            bpm = bpm_from + (bpm_to - bpm_from) * k / steps
            t0.add(start + k * 240, meta(0x51, us(bpm)))

    t0.add(0, meta(0x51, us(100)))                     # 曲首 100
    ramp(1920, 4800, 100.0, 140.0)                     # 渐快
    ramp(5760, 8640, 140.0, 80.0)                      # 渐慢
    t0.add(13440, meta(0x51, us(120)))                 # a tempo（阶跃）

    # 旋律：32 个四分音符（8 小节），C 大调音阶往返，便于肉眼核对小节号
    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 73, 0)
    scale = [60, 62, 64, 65, 67, 69, 71, 72]
    for i in range(32):
        oct_up = 12 if (i // 8) % 2 else 0
        t1.note(0, scale[i % 8] + oct_up, 90, i * DIV, DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


# ---------------------------------------------------------------------------
# 长音跨小节（延音线）素材。
#
# 简谱的 `-` 是「延长一拍」，跨过小节线就必须在新的一小节继续写 `-`，
# 也就是靠延音线分写。一个 6 拍长音的正确写法是：
#     | 3 - - - | - - 4 5 |
# 而不是「4 拍 + 2 拍休止」。可量化阶段曾把超过全音符的时值钳到 4 拍，
# 长音被截断、剩下的时间变成末尾休止符，谱面上凭空多出一段静音。
#
#   bar  0  1234      四个四分音符
#   bar  1  5671'     四个四分音符
#   bar  2  1' 7 6 -  两拍后接二分
#   bar  3  3 起 6 拍 —— 跨到 bar4 第 2 拍（1 个延音段）
#   bar  4  - - 4 5   前两拍由上一小节的延音线占满
#   bar  5  6 7 1' 2'
#   bar  6  1' 起 10 拍 —— 跨到 bar8 第 2 拍（2 个延音段）
#   bar  7  - - - -
#   bar  8  - - 7 6
#
# 另配一条钢琴柱式和弦轨（每小节一个 4 拍三和弦）：复调轨没有「响到下一
# 音头」兜底，门限还原若作用在 4 拍的和弦上会把它放成 4.75 拍，整段小节线
# 错位。两条轨一起才锁得住「长音不截断 + 长音不放大」。
# ---------------------------------------------------------------------------
def build_long_tie() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # 明确 C 大调，唱名可预期

    BAR = DIV * 4
    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 73, 0)                               # 长笛
    for i, p in enumerate((60, 62, 64, 65)):
        t1.note(0, p, 90, i * DIV, DIV)                # bar0
    for i, p in enumerate((67, 69, 71, 72)):
        t1.note(0, p, 90, BAR + i * DIV, DIV)          # bar1
    t1.note(0, 72, 90, 2 * BAR, DIV)                   # bar2
    t1.note(0, 71, 90, 2 * BAR + DIV, DIV)
    t1.note(0, 69, 90, 2 * BAR + 2 * DIV, 2 * DIV)
    t1.note(0, 64, 90, 3 * BAR, 6 * DIV)               # bar3 起 6 拍，跨到 bar4
    t1.note(0, 65, 90, 4 * BAR + 2 * DIV, DIV)         # bar4 第 3 拍
    t1.note(0, 67, 90, 4 * BAR + 3 * DIV, DIV)
    for i, p in enumerate((69, 71, 72, 74)):
        t1.note(0, p, 90, 5 * BAR + i * DIV, DIV)      # bar5
    t1.note(0, 72, 90, 6 * BAR, 10 * DIV)              # bar6 起 10 拍，跨两小节
    t1.note(0, 71, 90, 8 * BAR + 2 * DIV, DIV)         # bar8 第 3 拍
    t1.note(0, 69, 90, 8 * BAR + 3 * DIV, DIV)

    # 钢琴：每小节一个 4 拍柱式和弦（复调，用来验证长音不被门限放大）
    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    triads = [
        (48, 52, 55), (53, 57, 60), (55, 59, 62), (57, 60, 64), (59, 62, 65),
        (55, 59, 62), (57, 60, 64), (53, 57, 60), (48, 52, 55),
    ]
    for bar, chord in enumerate(triads):
        for p in chord:
            t2.note(1, p, 70, bar * BAR, 4 * DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + t1.render() + t2.render()


# ---------------------------------------------------------------------------
# 同轨复调（一条轨里两个声部）素材。
#
# 钢琴 MIDI 最常见的形态就是左右手写进同一个轨：右手旋律、左手长音铺底，
# 两边同时发声、时值还各不相同。若不分声部，长音和短音会被当成「同一拍的
# 和弦」塞进一格，而 <chord/> 的成员时值不等，小节总时值直接溢出
# （4/4 写成 8 拍），导出的 MusicXML 是有问题的文件。
#
#   bar 0  右手 5 6 7 1'   左手 1,（全音符）
#   bar 1  右手 2' 3' 4' 5'  左手 2,
#   bar 2  右手 6'(2) 5'(2)   左手 3, 从第 3 拍起 4 拍，跨到 bar3 第 2 拍
#   bar 3  - - 4' 3'        左手 5, 从第 3 拍起 2 拍
#
# bar2 那个跨小节音同时锁两件事：声部内延音线（<tie>）、以及换声部时的
# <backup> 不能把上一声部的尾巴吃掉。
# ---------------------------------------------------------------------------
def build_polyphony() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    BAR = DIV * 4
    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.program(0, 0, 0)                                # 钢琴
    # 右手（高音声部）
    for i, p in enumerate((72, 74, 76, 77)):
        t1.note(0, p, 90, i * DIV, DIV)                # bar0
    for i, p in enumerate((79, 81, 83, 84)):
        t1.note(0, p, 90, BAR + i * DIV, DIV)          # bar1
    t1.note(0, 86, 90, 2 * BAR, 2 * DIV)               # bar2
    t1.note(0, 84, 90, 2 * BAR + 2 * DIV, 2 * DIV)
    t1.note(0, 83, 90, 3 * BAR + 2 * DIV, DIV)         # bar3 第 3 拍
    t1.note(0, 81, 90, 3 * BAR + 3 * DIV, DIV)
    # 左手（低音声部，与右手同时进行）
    t1.note(0, 48, 70, 0, 4 * DIV)                     # bar0 全音符
    t1.note(0, 50, 70, BAR, 4 * DIV)                   # bar1
    t1.note(0, 52, 70, 2 * BAR + 2 * DIV, 4 * DIV)     # bar2 第 3 拍起 4 拍（跨小节）
    t1.note(0, 55, 70, 3 * BAR + 2 * DIV, 2 * DIV)     # bar3 第 3 拍

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


SMPTE_TEMPO0_LRC = """[ti:SMPTE 同拍速度]
[00:00.00]一
[00:00.50]二
[00:01.00]三
[00:01.50]四
"""

PITCH0_LRC = """[ti:MIDI 音高 0 也是真音]
[00:00.00]甲
[00:00.50]乙
[00:01.00]丙
[00:01.50]丁
"""


def build_smpte() -> bytes:
    """SMPTE 时间基准（division 高字节为负）的素材。

    25 fps x 40 tick = 1000 tick/秒；曲首 120BPM 时一拍正好 500 tick。
    旧实现把 0xE728 当无符号读成 59176，16 拍会被压进 1 小节。
    第 9 拍另插一个 set_tempo 400BPM：SMPTE 下 tempo 不改变绝对时间，
    解析层必须把它归一掉，否则后半程的秒数会被二次缩放。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    TPB = 500                                          # 每拍 500 tick
    t1 = Track()
    t1.add(0, meta(0x03, b"Smpte Vocal"))
    t1.add(8 * TPB, meta(0x51, bytes([0x02, 0x49, 0xF0])))   # 150000us -> 400BPM
    for i, p in enumerate((60, 62, 64, 65, 67, 69, 71, 72,
                           72, 71, 69, 67, 65, 64, 62, 60)):
        t1.note(0, p, 96, i * TPB, TPB)

    # 0xE7 = -25 fps，0x28 = 40 tick/frame
    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, 0xE728)
    return header + t0.render() + t1.render()


def build_smpte_tempo0() -> bytes:
    """SMPTE 文件里曲首有两个 set_tempo，必须取后写覆盖的那个。

    25 fps × 40 tick = 1000 tick/秒。Conductor 轨先写 60BPM，Vocal 轨在
    同一 tick 0 后写 120BPM；按 MIDI 的「同 tick 后写覆盖」口径，折算后的
    division 应是 500 tick/拍（120BPM 一拍 0.5 秒）。旧实现取排序后的首项，
    拿先写的 60BPM 折成 1000 tick/拍，于是 500 tick 的一个音被印成八分音符，
    与等价 PPQ 文件（division=500）的三端输出都不一致。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x0F, 0x42, 0x40])))   # 1000000us -> 60BPM（先写）
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM（后写）
    for i, p in enumerate((60, 62, 64, 65)):
        t1.note(0, p, 96, i * 500, 500)                # 120BPM 下每音正好一拍

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, 0xE728)
    return header + t0.render() + t1.render()


def build_pitch0() -> bytes:
    """合法 MIDI 音高 0（C-1）必须和别的音一样挂歌词。

    早期 HTML 渲染器用 `pitch == 0` 当作「休止符占位」来跳过歌词，现代实现
    的休止符早已由 restColumns() 单独成列，pitch 0 只是 C-1。四个音取
    0/1/2/3，避免同音合并掩盖丢词：命令行报「挂上 4 字」、MusicXML 写满
    四个 <text> 时，HTML 也必须印出甲乙丙丁。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)
    for i, p in enumerate((0, 1, 2, 3)):
        t1.note(0, p, 96, i * 480, 480)                # 120BPM 下一个音半秒

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, 480)
    return header + t0.render() + t1.render()


def build_format2() -> bytes:
    """format 2 素材：两条轨是两段互相独立的音乐，不是同一首的两个声部。

    SongA 4 小节 16 个四分音符，SongB 只有 2 小节 8 个音。旧实现把它们并到
    同一条时间轴上，两段小节线对不齐；现在只转 SongA，其余轨丢弃。
    """
    a = Track()
    a.add(0, meta(0x03, b"SongA"))
    for i, p in enumerate((60, 62, 64, 65, 67, 69, 71, 72,
                           72, 71, 69, 67, 65, 64, 62, 60)):
        a.note(0, p, 96, i * DIV, DIV)

    b = Track()
    b.add(0, meta(0x03, b"SongB"))
    for i, p in enumerate((72, 71, 69, 67, 65, 64, 62, 60)):
        b.note(0, p, 96, i * DIV, DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 2, 2, DIV)
    return header + a.render() + b.render()


MELODY = (60, 62, 64, 65, 67, 69, 71, 72, 72, 71, 69, 67, 65, 64, 62, 60)


def build_aftertouch() -> bytes:
    """复音触后（0xA0）素材：每个音中间插一个 3 字节的触后事件。

    0xA0 是「状态 + 音高 + 压力」，旧实现落到兜底分支只跳 1 字节，遇到第一个
    触后事件就和事件流错位，16 个音的轨最后连一个音都提不出来（连「只有鼓轨」
    的误报都不是，直接报「未提取到音符」）。1000 tick 一个音，4 小节 4/4。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4

    t1 = Track()
    t1.add(0, meta(0x03, b"Aftertouch Vocal"))
    for i, p in enumerate(MELODY):
        t1.note(0, p, 96, i * DIV, DIV)
        t1.add(i * DIV + DIV // 2, bytes([0xA0, p, 0x50]))

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_retrigger() -> bytes:
    """同音重触发素材：一个键还没抬手就又按下。

    第 1 拍按下 C4 之后，第 2 拍又按了一次 C4（前一个音没有 note-off），
    直到第 3 拍才抬手。旧实现用 active[key] 覆盖，第一个 C4 凭空消失，
    8 个音只剩 7 个；现在前一个音在重触发点收尾，两个音都在。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Retrig Vocal"))
    t1.add(0, bytes([0x90, 60, 96]))
    t1.add(DIV, bytes([0x90, 60, 64]))            # 重触发，前一个音没有 note-off
    t1.add(DIV * 2, bytes([0x80, 60, 0x40]))
    for i, p in enumerate((64, 65, 67, 69, 71, 72)):
        t1.note(0, p, 96, (i + 2) * DIV, DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_dangling() -> bytes:
    """轨尾悬挂音素材：最后一个音只按不抬，轨就结束了。

    旧实现把还按着的音整条丢掉：16 个音的 C 大调音阶只剩 15 个，少掉的那个
    C 还让调性被猜成 F / D 小调。现在按本轨最后一个事件补收。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    # 故意不写 0x59 调号：少掉的那个音过去会把自动猜调带偏成 F / D 小调，
    # 写了调号就掩盖了这个问题。

    t1 = Track()
    t1.add(0, meta(0x03, b"Dangling Vocal"))
    for i in range(15):
        t1.note(0, MELODY[i], 96, i * DIV, DIV)
    t1.add(15 * DIV, bytes([0x90, MELODY[15], 96]))    # 只按不抬
    t1.add(16 * DIV, meta(0x01, b"end"))               # 轨尾，没有 note-off

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_twolyrics() -> bytes:
    """双歌词轨素材：第一段词、第二段词各占一条轨。

    第二段词错开半拍（卡拉 OK 文件里两段词的时间本来就不重合）。旧实现按 tick
    把所有轨的 0x05 合并成一行，得到「春夜来风雨声花落」这种交错乱码，音节数
    也从 10 变成 20。现在只取音节最多的那条轨，其余整轨忽略。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    for i, p in enumerate(MELODY[:8]):
        t1.note(0, p, 96, i * DIV, DIV)
    for i, ch in enumerate("春眠不觉晓处处闻啼鸟"):
        t1.add(i * DIV, meta(0x05, ch.encode("utf-8")))

    t2 = Track()
    t2.add(0, meta(0x03, b"Lyric2"))
    for i, ch in enumerate("夜来风雨声花落知多少"):
        t2.add(i * DIV + DIV // 2, meta(0x05, ch.encode("utf-8")))

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + t1.render() + t2.render()


def build_pedal() -> bytes:
    """CC64 延音踏板素材：琴键只按 1/4 拍，踏板一直踩到第 8 拍。

    钢琴 MIDI 里非常常见的写法——DAW 把 note-off 紧贴 note-on 导出，真正的
    音响长度由踏板决定。旧实现只看按键时长，得到「1= 3= 5= 0 - - -」：
    三个十六分音符加一长串休止，完全不是听感。现在把每个音补到踏板抬起
    （或同键重新击打，本素材第 4 拍正好重按一次），两小节各成一个
    4 拍的持续和弦。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.cc(0, 64, 127, 0)                     # 踩下
    t1.cc(0, 64, 0, 8 * DIV)                 # 第 8 拍抬起
    for bar in range(2):
        for pitch in (60, 64, 67):           # C 大三和弦
            t1.note(0, pitch, 96, bar * 4 * DIV, DIV // 4)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_allnotesoff() -> bytes:
    """CC123 All Notes Off 素材：导出器用清音代替 note-off。

    第一个音只按不抬，tick=480 写一条 CC123 强制清音。旧实现不认这个控制器，
    那个音会被轨尾补收成横跨整首曲子的幽灵长音，还因此把谱面拆成两个假声部。
    现在把它截到 CC123 所在 tick（正好 1 拍）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.add(0, bytes([0x90, 60, 96]))         # 只按不抬
    t1.cc(0, 123, 0, DIV)                    # All Notes Off
    for i, pitch in enumerate((62, 64, 65, 67, 69, 71)):
        t1.note(0, pitch, 96, (i + 2) * DIV, DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_cc7volume() -> bytes:
    """CC7 主音量素材：整首渐强，一个 CC11 都不写。

    GM 里 CC7 是主音量、CC11 是表情，两者都是强弱来源，但旧实现只认
    CC11 —— 这类文件转出来一个力度记号都没有。现在 CC7 并入力度表，
    同一 (tick, 通道) 若 CC11 也在则让位给表情（避免凭空多一档）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Strings"))
    scale = (60, 62, 64, 65, 67, 69, 71, 72)
    for i, pitch in enumerate(scale):
        t1.cc(0, 7, 20 + i * 14, i * DIV)   # 20 → 118，跨好几档
        t1.note(0, pitch, 96, i * DIV, DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_pedal_channels() -> bytes:
    """踏板按通道隔离素材：通道 0 踩踏板，通道 1 从头到尾没踩。

    踏板是通道级控制器，不能一踩就给全曲所有乐器补时值。同时验证
    「踏板抬起之后才松键的音」不该被补长。
    预期四个音的时值：1920 / 120 / 120 / 120 tick。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.cc(0, 64, 127, 0)
    t1.cc(0, 64, 0, 4 * DIV)
    t1.note(0, 60, 96, 0, DIV // 4)          # 踏板内抬手 → 补到 4 拍
    t1.note(0, 64, 96, 4 * DIV, DIV // 4)    # 抬踏板之后松键 → 保持 1/4 拍

    t2 = Track()
    t2.add(0, meta(0x03, b"Bass"))
    t2.note(1, 48, 96, 2 * DIV, DIV // 4)    # 通道 1 没踩踏板 → 保持 1/4 拍
    t2.note(1, 55, 96, 6 * DIV, DIV // 4)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + t1.render() + t2.render()


def build_pedal_hysteresis() -> bytes:
    """CC64 踏板迟滞素材：连续踏板包络 127 → 50 → 0。

    真实踏板（尤其连续量输出）松开时不会一步从 127 蹦到 0，而是在中间值
    停留——50 恰好落在迟滞死区 33..63。旧实现用二值 value>=64 判定，50 一出现
    就当「抬起」，音符只延到 1 拍；正确的迟滞判定让 50 保持踩下、音延到真正的
    释放点 0（第 2 拍）。一个音 C4 只按 1/4 拍，踏板 0 踩、480 半踩、960 松。
    预期：补长 1 个音（3 个踏板事件）、音符时值 960 tick（2 拍）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.cc(0, 64, 127, 0)                     # 踩下
    t1.cc(0, 64, 50, DIV)                    # 死区中间值：迟滞后仍算踩着
    t1.cc(0, 64, 0, 2 * DIV)                 # 第 2 拍真正松开
    t1.note(0, 60, 96, 0, DIV // 4)          # C4 只按 1/4 拍

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_bendrange_channels() -> bytes:
    """RPN 弯音范围按通道隔离：通道 0 设 ±12，通道 1 仍是默认 ±2。

    两个通道都把弯音轮推到顶（16383）。旧实现把范围压成一个全局量，
    「最后一个 RPN 覆盖全曲」，通道 1 的 2 半音颤音被放大成 12 半音滑音。
    预期 MusicXML 音高：C5（通道 0）、D4（通道 1）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    lead = Track()
    lead.add(0, meta(0x03, b"Lead"))
    lead.bend_range(0, 12, 0)
    lead.note(0, 60, 96, 0, DIV)
    lead.bend(0, 16383, 0)
    lead.bend(0, 8192, DIV + 1)

    flute = Track()
    flute.add(0, meta(0x03, b"Flute"))
    flute.note(1, 60, 96, 2 * DIV, DIV)
    flute.bend(1, 16383, 2 * DIV)
    flute.bend(1, 8192, 3 * DIV + 1)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + lead.render() + flute.render()


def build_bendrange_timeline() -> bytes:
    """同一通道中途改范围：0 tick 设 ±12，960 tick 改回 ±2。

    旧实现只存最终值 2，会把它之前的那个音也算成 +2 半音（倒灌）。
    预期 MusicXML 音高：C5（前）、D4（后）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    lead = Track()
    lead.add(0, meta(0x03, b"Lead"))
    lead.bend_range(0, 12, 0)
    lead.note(0, 60, 96, 0, DIV)
    lead.bend(0, 16383, 0)
    lead.bend(0, 8192, DIV + 1)
    lead.bend_range(0, 2, 2 * DIV)
    lead.note(0, 60, 96, 2 * DIV, DIV)
    lead.bend(0, 16383, 2 * DIV)
    lead.bend(0, 8192, 3 * DIV + 1)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + lead.render()


def build_bendrange_crosstrack() -> bytes:
    """RPN 写在文件顺序靠后的 setup 轨上，弯音写在最前面的旋律轨里。

    真实工程常把控制器集中在 setup / conductor 轨；按解析顺序即时套用
    （或让 RPN 状态每轨重置）都会漏掉它。预期 MusicXML 音高仍为 C5。
    """
    lead = Track()
    lead.add(0, meta(0x03, b"Lead"))
    lead.note(0, 60, 96, 0, DIV)
    lead.bend(0, 16383, 0)
    lead.bend(0, 8192, DIV + 1)

    setup = Track()
    setup.add(0, meta(0x03, b"Setup"))
    setup.bend_range(0, 12, 0)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + lead.render() + setup.render()


def build_bend_octave() -> bytes:
    """弯音范围 48 半音（RPN 规范上限）+ 高音，修正后的音高越出 MIDI 音域。

    C8(108) + 48 = 156：既不在 MIDI 的 0~127 里，也不在 MusicXML
    `<octave>` 的 0~9 里。旧实现把「原始音高 + 弯音偏移」直接交给三端，
    于是文本谱写出 8 个八度点（`1''''''''`）、MusicXML 写出
    `<octave>12</octave>`（XSD 判整份文件非法，严格校验的导入器直接拒收），
    而 `--verify` 自己的 `<octave>` 判据当场报红——**默认参数就能触发**，
    不需要 `--transpose`。现在按整八度折回（音级不变）：156 -> 120 = C9，
    谱面写 5 个八度点、`<octave>9</octave>`，页眉与控制台如实报告折回。

    同一份素材里再放一个「低音 + 向下弯音」的音：C2(36) - 48 = -12，
    折回后是 C0(12)（不是负音高，也不会掉进 `<octave>-1`）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    high = Track()
    high.add(0, meta(0x03, b"High"))
    high.bend_range(0, 48, 0)
    high.note(0, 108, 96, 0, DIV)          # C8
    high.bend(0, 16383, 0)                 # 弯音轮推到顶 = +48
    high.bend(0, 8192, DIV + 1)

    low = Track()
    low.add(0, meta(0x03, b"Low"))
    low.bend_range(1, 48, 0)
    low.note(1, 36, 96, 2 * DIV, DIV)      # C2
    low.bend(1, 0, 2 * DIV)                # 弯音轮压到底 = -48
    low.bend(1, 8192, 3 * DIV + 1)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + high.render() + low.render()


def build_vlq3byte() -> bytes:
    """跨 3 字节 VLQ 边界的合法 delta（v1.212.0）。

    `tests/wasm_smoke.mjs` 曾有 5 处手写 VLQ 编码器把续位标打在低字节上：
    vlq(480) 解成 12291、vlq(16384) 解成 1，只有 0~127 和 16383 碰巧对。
    网页冒烟里的自定义 MIDI 因此全都带着错误的时间轴，断言又不查时间，
    这个错一直没露馅；跨 3 字节边界的真实 delta 也从未进过 WASM 守护。

    本素材 4/4、division=480、120 BPM：
      * C4 在 tick 0（第 1 小节第 1 拍），note-off 在 480；
      * D4 在 tick 19200 = 40 拍 = 第 11 小节第 1 拍，与 C4 的 note-off
        相隔 18720 tick，delta 是 3 字节 VLQ `81 92 20`（旧的错误编码器
        会把它解成 3 tick → D4 落在第 1 小节末尾）；
      * E4 在 tick 20160，与 D4 的 note-off 相隔 480 = 2 字节 VLQ `83 60`。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Long"))
    t1.program(0, 0, 0)
    t1.note(0, 60, 96, 0, DIV)             # C4 在 0
    t1.note(0, 62, 96, 40 * DIV, DIV)      # D4 在 19200（3 字节 VLQ）
    t1.note(0, 64, 96, 42 * DIV, DIV)      # E4 在 20160（2 字节 VLQ delta）
    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def _running_melody(middle: bytes, tail_full_status: bool = False) -> Track:
    """C4 八分 → 中间系统事件 → D4 八分；后半段刻意省略状态字节。

    Track.add 原样写 raw，不做任何状态补全，所以这里能造出真实导出器
    才会写的「省略 status」字节流。
    """
    t = Track()
    t.add(0, meta(0x03, b"Vocal"))
    t.add(0, bytes([0x90, 60, 100]))               # C4 on，完整 status
    t.add(DIV // 2, bytes([60, 0]))                 # C4 off，省略 status
    t.add(DIV // 2, middle)                         # 同 tick 插入系统事件
    t.add(DIV, bytes([0x90, 62, 100]) if tail_full_status else bytes([62, 100]))
    t.add(DIV + DIV // 2,
          bytes([0x90, 62, 0]) if tail_full_status else bytes([62, 0]))
    return t


def _running_smf(t: Track) -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t.render()


def build_running_meta() -> bytes:
    """歌词 meta 之后仍省略状态字节。旧实现把 0xFF 当成 running status，
    把 D4 的音高 62 读成 meta 类型、力度 100 读成 meta 长度，整段音符丢失。"""
    return _running_smf(_running_melody(meta(0x05, b"a")))


def build_running_sysex() -> bytes:
    """SysEx（0xF0 … 0xF7）之后省略状态字节，同样按上一条通道状态补回。"""
    return _running_smf(_running_melody(b"\xF0\x05\x7E\x7F\x09\x01\xF7"))


def build_running_realtime() -> bytes:
    """0xF8 MIDI clock 插在音符流中间：规范明确不改变 running status，
    后面的音符无需补回也应正常读到。"""
    return _running_smf(_running_melody(b"\xF8"))


def build_running_standard() -> bytes:
    """零回归基线：meta 之后规规矩矩重写完整状态字节的规范写法。"""
    return _running_smf(_running_melody(meta(0x05, b"a"), tail_full_status=True))


# ---- MIDI Port（FF 21）与 Channel Prefix（FF 20）----
# 端口是 (port, channel) 二元组的一半：port 0 ch0 与 port 1 ch0 是两台设备
# 上的两件乐器。旧实现只读低 4 位通道号，踏板 / 弯音范围 / 力度 / 音色全串。
def _port_smf(tracks) -> bytes:
    return (b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), DIV)
            + b"".join(t.render() for t in tracks))


def _port_conductor() -> Track:
    t = Track()
    t.add(0, meta(0x03, b"Conductor"))
    t.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t.add(0, meta(0x59, bytes([0, 0])))
    return t


def build_port_pedal() -> bytes:
    """port 0 ch0 踩踏板；port 1 ch0 不踩；第三条轨不写端口（应重置回 0）。

    三个音错开一拍、音高各不同，都在踏板区间 [0, 4 拍) 内。
    正确：C4 补长到 4 拍、D4 保持 1 拍、E4 补长到踏板抬起；
    错误：三个音全被补长（全被当成 channel 0）。
    """
    p0 = Track()
    p0.add(0, meta(0x21, bytes([0])))
    p0.add(0, meta(0x03, b"Piano port 0"))
    p0.cc(0, 64, 127, 0)
    p0.note(0, 60, 96, 0, DIV)
    p0.cc(0, 64, 0, 4 * DIV)

    p1 = Track()
    p1.add(0, meta(0x21, bytes([1])))
    p1.add(0, meta(0x03, b"Flute port 1"))
    p1.note(0, 62, 96, DIV, DIV)

    inherited = Track()
    inherited.add(0, meta(0x03, b"Pad no port meta"))
    inherited.note(0, 64, 96, 2 * DIV, DIV)
    return _port_smf([_port_conductor(), p0, p1, inherited])


def build_port_bend() -> bytes:
    """port 0 ch0 设 RPN ±12 半音；port 1 ch0 用默认 ±2，两者都推满弯音轮。

    正确：C4 -> C5、D4 -> E4；错误：两者都按 ±12 变成 C5 / D5。
    """
    p0 = Track()
    p0.add(0, meta(0x21, bytes([0])))
    p0.add(0, meta(0x03, b"Lead port 0"))
    p0.bend_range(0, 12, 0)
    p0.note(0, 60, 96, 0, DIV)
    p0.bend(0, 16383, 0)
    p0.bend(0, 8192, DIV + 1)

    p1 = Track()
    p1.add(0, meta(0x21, bytes([1])))
    p1.add(0, meta(0x03, b"Flute port 1"))
    p1.note(0, 62, 96, 2 * DIV, DIV)
    p1.bend(0, 16383, 2 * DIV)
    p1.bend(0, 8192, 3 * DIV + 1)
    return _port_smf([_port_conductor(), p0, p1])


def _port_prefix(with_prefix: bool) -> bytes:
    t = Track()
    if with_prefix:
        t.add(0, meta(0x20, bytes([2])))
    t.add(0, meta(0x03, b"Prefix"))
    t.cc(0, 11, 40, 0)
    t.note(0, 60, 96, 0, DIV)
    t.note(0, 62, 96, DIV, DIV)
    return _port_smf([_port_conductor(), t])


def build_port_prefix() -> bytes:
    """FF 20 按规范只作用于后续 meta / SysEx，不能把 ch0 音重定向到 ch2。"""
    return _port_prefix(True)


def build_port_prefix_base() -> bytes:
    """同一份音乐但不写 FF 20：两份输出应逐字节一致。"""
    return _port_prefix(False)


def build_port_standard() -> bytes:
    """全程不写端口声明的单通道踏板：行为必须与旧版逐字节一致。"""
    t = Track()
    t.add(0, meta(0x03, b"Piano"))
    t.cc(0, 64, 127, 0)
    t.note(0, 60, 96, 0, DIV)
    t.cc(0, 64, 0, 4 * DIV)
    t.note(0, 62, 96, DIV, DIV)
    return _port_smf([_port_conductor(), t])



# ---- SysEx 鼓模式（Roland GS / Yamaha XG）----
# GS/XG 可以用 0xF0 SysEx 把任意 part 指定为节奏声部（鼓），也可以把通道 10
# 改回普通乐器；GM/GS/XG Reset 则恢复「只有通道 10 是鼓」的默认设定。旧实现
# 把 SysEx 整段跳过、只按「通道 9 是鼓」硬判定，于是 GS/XG 文件里被设成鼓的
# 通道会输出一串 `1,, 2,, #4,,` 假旋律，还会因为音符最多抢走旋律轨身份。
def sysex(payload: bytes) -> bytes:
    """把完整 SysEx（F0 ... F7）包成 SMF 的 F0 <len> <payload> 事件。"""
    return b"\xF0" + vlq(len(payload)) + payload


def _gs_checksum(addr_data) -> int:
    return (128 - (sum(addr_data) & 0x7F)) & 0x7F


def gs_part_mode(ch: int, mode: int) -> bytes:
    """F0 41 10 42 12 40 1n 15 mm cs F7 : GS 'Use for Rhythm Part'。"""
    addr = [0x40, 0x10 + (ch & 0x0F), 0x15]
    return sysex(bytes([0xF0, 0x41, 0x10, 0x42, 0x12] + addr +
                       [mode & 0x7F, _gs_checksum(addr + [mode & 0x7F]), 0xF7]))


def xg_part_mode(ch: int, mode: int) -> bytes:
    """F0 43 10 4C 08 pp 07 mm F7 : XG 'Part Mode' 参数变更。"""
    return sysex(bytes([0xF0, 0x43, 0x10, 0x4C, 0x08, ch & 0x0F,
                        0x07, mode & 0x7F, 0xF7]))


GS_RESET = sysex(bytes([0xF0, 0x41, 0x10, 0x42, 0x12,
                        0x40, 0x00, 0x7F, 0x00, 0x41, 0xF7]))
XG_RESET = sysex(bytes([0xF0, 0x43, 0x10, 0x4C, 0x00, 0x00, 0x7E, 0x00, 0xF7]))
GM_RESET = sysex(bytes([0xF0, 0x7E, 0x7F, 0x09, 0x01, 0xF7]))
OTHER_SYSEX = sysex(bytes([0xF0, 0x7D, 0x01, 0x02, 0x03, 0xF7]))


def _sysex_conductor(*events) -> Track:
    t = _port_conductor()
    for tick, raw in events:
        t.add(tick, raw)
    return t


def _sysex_drums(ch: int = 0) -> Track:
    """36 底鼓 / 38 军鼓 / 42 闭镲：当旋律转出来就是一串低音垃圾。"""
    t = Track()
    t.add(0, meta(0x03, b"Drums"))
    for i, p in enumerate([36, 38, 42, 36, 38, 42, 36, 38]):
        t.note(ch, p, 100, i * (DIV // 2), DIV // 4)
    return t


def _sysex_melody(ch: int = 1) -> Track:
    t = Track()
    t.add(0, meta(0x03, b"Melody"))
    for i, p in enumerate([60, 62, 64, 65, 67, 65, 64, 62]):
        t.note(ch, p, 90, i * (DIV // 2), DIV // 2 - 20)
    return t


def _sysex_ch9_melody() -> Track:
    t = Track()
    t.add(0, meta(0x03, b"Ch9 Piano"))
    for i, p in enumerate([60, 62, 64, 65, 67, 65, 64, 62]):
        t.note(9, p, 90, i * (DIV // 2), DIV // 2 - 20)
    return t


def build_sysex_gs_drum() -> bytes:
    """GS 把 ch0 设成鼓：8 个鼓件音必须丢，8 个旋律音必须留。"""
    return _port_smf([_sysex_conductor((0, gs_part_mode(0, 1))),
                      _sysex_drums(0), _sysex_melody(1)])


def build_sysex_xg_drum() -> bytes:
    """同一首曲子改用 Yamaha XG 的 Part Mode 设定，结果应完全一致。"""
    return _port_smf([_sysex_conductor((0, xg_part_mode(0, 1))),
                      _sysex_drums(0), _sysex_melody(1)])


def build_sysex_gs_normal() -> bytes:
    """mode=0 是「普通乐器」：对照基线，16 个音一个都不能少。"""
    return _port_smf([_sysex_conductor((0, gs_part_mode(0, 0))),
                      _sysex_drums(0), _sysex_melody(1)])


def build_sysex_gs_reset() -> bytes:
    """tick 960 发 GS Reset：前 4 个鼓件音丢、后 4 个恢复成普通乐器。"""
    return _port_smf([_sysex_conductor((0, gs_part_mode(0, 1)),
                                       (2 * DIV, GS_RESET)),
                      _sysex_drums(0), _sysex_melody(1)])


def build_sysex_gm_reset() -> bytes:
    """GM System On 同样把音源恢复默认。"""
    return _port_smf([_sysex_conductor((0, gs_part_mode(0, 1)),
                                       (2 * DIV, GM_RESET)),
                      _sysex_drums(0), _sysex_melody(1)])


def build_sysex_xg_reset() -> bytes:
    """XG System On 同样把音源恢复默认。"""
    return _port_smf([_sysex_conductor((0, gs_part_mode(0, 1)),
                                       (2 * DIV, XG_RESET)),
                      _sysex_drums(0), _sysex_melody(1)])


def build_sysex_conductor() -> bytes:
    """SysEx 写在文件最后一条轨（tick 仍是 0）：解析顺序不能决定时间顺序。"""
    return _port_smf([_sysex_drums(0), _sysex_melody(1),
                      _sysex_conductor((0, gs_part_mode(0, 1)))])


def build_sysex_ch9_normal() -> bytes:
    """GS 把通道 10 改回普通钢琴：ch9 上的 8 个旋律音必须全部留下。"""
    return _port_smf([_sysex_conductor((0, gs_part_mode(9, 0))),
                      _sysex_ch9_melody(), _sysex_melody(1)])


def build_sysex_ch9_drum() -> bytes:
    """显式把通道 10 设为鼓：与默认判定一致，8 个音仍应丢掉。"""
    return _port_smf([_sysex_conductor((0, gs_part_mode(9, 1))),
                      _sysex_ch9_melody(), _sysex_melody(1)])


def build_sysex_unknown() -> bytes:
    """无关 SysEx 零回归：识别不了就不能改动任何音符。"""
    return _port_smf([_sysex_conductor((0, OTHER_SYSEX)),
                      _sysex_drums(0), _sysex_melody(1)])


def build_sysex_port_drum() -> bytes:
    """port 1 的 ch0 设鼓，port 0 的 ch0 仍是旋律：鼓模式也按端口隔离。"""
    p0 = Track()
    p0.add(0, meta(0x03, b"Port0 Melody"))
    for i, p in enumerate([60, 62, 64, 65]):
        p0.note(0, p, 90, i * DIV, DIV - 80)
    p1 = Track()
    p1.add(0, meta(0x03, b"Port1 Drums"))
    p1.add(0, meta(0x21, bytes([1])))
    p1.add(0, gs_part_mode(0, 1))
    for i, p in enumerate([36, 38, 42, 36]):
        p1.note(0, p, 100, i * DIV, 200)
    return _port_smf([_port_conductor(), p0, p1])



# ---- Bank Select / Program Change 时间轴（Yamaha XG 鼓组库）----
# CC0 Bank MSB = 127 是 XG 的鼓组库：任意 part 都能被切成节奏声部，和
# GS/XG SysEx 的 Part Mode 是并列的两条路径。旧实现把 CC0 / CC32 当普通
# 两字节跳过，鼓件音高就变成了 `1,, 2,, #4,,` 假旋律。0xC0 过去也只往
# channelProgram 写最后一个音色号，中途换乐器时前半首的声部会被错标。
def _bank_events(track: Track, tick: int, ch: int, msb: int,
                 lsb: int = 0, program: int = 0) -> None:
    """CC0 + CC32 + 0xC0 三个独立 SMF 事件，每个都自带 delta-time。"""
    track.cc(ch, 0, msb, tick)
    track.cc(ch, 32, lsb, tick)
    track.program(ch, program, tick)


def _bank_setup(tick: int, ch: int, msb: int, name: bytes = b"XG Setup") -> Track:
    t = Track()
    t.add(0, meta(0x03, name))
    _bank_events(t, tick, ch, msb)
    return t


def _bank_piano_ch0() -> Track:
    t = Track()
    t.add(0, meta(0x03, b"Ch0 Piano"))
    for i, p in enumerate([60, 62, 64, 65, 67, 65, 64, 62]):
        t.note(0, p, 90, i * (DIV // 2), DIV // 2 - 20)
    return t


def build_bank_xg_drum() -> bytes:
    """CC0=127 把 ch0 设成 XG 鼓组：8 个鼓件音丢，8 个旋律音留。"""
    return _port_smf([_port_conductor(), _bank_setup(0, 0, 0x7F),
                      _sysex_drums(0), _sysex_melody(1)])


def build_bank_normal() -> bytes:
    """CC0=0 的普通音色库：对照基线，16 个音一个都不能少。"""
    return _port_smf([_port_conductor(), _bank_setup(0, 0, 0x00, b"GM Setup"),
                      _bank_piano_ch0(), _sysex_melody(1)])


def build_bank_switch_back() -> bytes:
    """tick 960 把 CC0 改回 0：前半鼓件丢，后半 4 个旋律音留。"""
    setup = Track()
    setup.add(0, meta(0x03, b"Bank Switch"))
    _bank_events(setup, 0, 0, 0x7F)
    _bank_events(setup, 2 * DIV, 0, 0x00)
    t = Track()
    t.add(0, meta(0x03, b"Ch0 Split"))
    for i, p in enumerate([36, 38, 42, 36]):
        t.note(0, p, 100, i * (DIV // 2), DIV // 4)
    for i, p in enumerate([60, 62, 64, 65]):
        t.note(0, p, 90, 2 * DIV + i * (DIV // 2), DIV // 2 - 20)
    return _port_smf([_port_conductor(), setup, t, _sysex_melody(1)])


def build_bank_conductor() -> bytes:
    """Bank 设定写在文件最后一条轨（tick 0）：解析顺序不能压过时间顺序。"""
    return _port_smf([_port_conductor(), _sysex_drums(0), _sysex_melody(1),
                      _bank_setup(0, 0, 0x7F, b"Late Setup")])


def build_bank_port() -> bytes:
    """FF 21 port 1 的 ch0 设鼓组，port 0 的 ch0 仍是旋律。"""
    p0 = Track()
    p0.add(0, meta(0x03, b"Port0 Ch0"))
    for i, p in enumerate([60, 62, 64, 65, 67, 65, 64, 62]):
        p0.note(0, p, 90, i * (DIV // 2), DIV // 2 - 20)
    p1 = Track()
    p1.add(0, meta(0x03, b"Port1 Ch0"))
    p1.add(0, meta(0x21, bytes([1])))
    for i, p in enumerate([36, 38, 42, 36, 38, 42, 36, 38]):
        p1.note(0, p, 100, i * (DIV // 2), DIV // 4)
    late = Track()
    late.add(0, meta(0x21, bytes([1])))
    _bank_events(late, 0, 0, 0x7F)
    return _port_smf([_port_conductor(), p0, p1, late])


def build_bank_reset() -> bytes:
    """GM Reset 撤销鼓组：只有 Reset 之前的 2 个鼓件音该丢。"""
    setup = Track()
    setup.add(0, meta(0x03, b"Reset Setup"))
    _bank_events(setup, 0, 0, 0x7F)
    setup.add(DIV, GM_RESET)
    return _port_smf([_port_conductor(), setup, _bank_piano_ch0(),
                      _sysex_melody(1)])


def build_bank_ch9_plain() -> bytes:
    """通道 10 发普通 Bank Select + 0xC0：默认鼓通道不能被改回旋律。"""
    t = Track()
    t.add(0, meta(0x03, b"Ch9 Drums"))
    _bank_events(t, 0, 9, 0x00)
    for i, p in enumerate([36, 38, 42, 36]):
        t.note(9, p, 100, i * (DIV // 2), DIV // 4)
    return _port_smf([_port_conductor(), t, _sysex_melody(1)])


def build_bank_no_program() -> bytes:
    """只有 CC0=127、没有随后的 0xC0：Bank Select 只是预备状态，不切鼓。"""
    t = Track()
    t.add(0, meta(0x03, b"No Program"))
    t.cc(0, 0, 0x7F, 0)
    for i, p in enumerate([60, 62, 64, 65]):
        t.note(0, p, 90, i * (DIV // 2), DIV // 2 - 20)
    return _port_smf([_port_conductor(), t, _sysex_melody(1)])


def build_program_timeline() -> bytes:
    """ch0 前半钢琴 prog 0、后半小提琴 prog 40：声部乐器名按首音时刻取。"""
    tl = Track()
    tl.add(0, meta(0x03, b"Lead"))
    tl.program(0, 0, 0)
    for i, p in enumerate([60, 62, 64, 65]):
        tl.note(0, p, 90, i * (DIV // 2), DIV // 2 - 20)
    tl.program(0, 40, 2 * DIV)
    for i, p in enumerate([67, 69, 71, 72]):
        tl.note(0, p, 90, 2 * DIV + i * (DIV // 2), DIV // 2 - 20)
    return _port_smf([_port_conductor(), tl, _sysex_melody(1)])


def build_diag_consistency() -> bytes:
    """--list-tracks 诊断一致性：中途换音色 + XG 鼓组同曲（v1.37.0）。

    Lead 轨 ch1 前半钢琴(prog 0)、后半小提琴(prog 40)：诊断与谱面都必须
    标「钢琴」，旧实现读 channelProgram 末值会报「小提琴」。
    XG Part Mode 把 ch0 设成鼓组，Drums 轨 8 个鼓件音必须被标成「鼓轨
    (跳过 8 鼓件音)」，旧实现漏记按轨鼓件音、只显示「旋律 0 音」。
    """
    lead = Track()
    lead.add(0, meta(0x03, b"Lead"))
    lead.program(1, 0, 0)
    for i, p in enumerate([60, 62, 64, 65]):
        lead.note(1, p, 90, i * (DIV // 2), DIV // 2 - 20)
    lead.program(1, 40, 4 * DIV)
    for i, p in enumerate([67, 69, 71, 72]):
        lead.note(1, p, 90, 4 * DIV + i * (DIV // 2), DIV // 2 - 20)
    return _port_smf([_sysex_conductor((0, xg_part_mode(0, 1))),
                      _sysex_drums(0), lead, _sysex_melody(2)])



def build_sostenuto() -> bytes:
    """CC66 持音踏板：只保持踩下那一刻正按着的键（v1.39.0）。

    真钢琴的中踏板（Sostenuto）与右踏板（CC64）语义相反：CC64 是「抬手时
    踩着就延长」，会把踩下之后新弹的音也留住；CC66 是「踩下时已按着的键
    被保持」，之后新弹的音照常结束。旧实现把 0xB0 里的 CC66 当普通两字节
    跳过，和弦音只写 1 拍，谱面缺掉整个持续声部。

    结构：C4/E4/G4 在 tick 0 按下 -> tick 240 踩 CC66 -> tick 480 抬手，
    同 tick 新弹 D4（tick 960 抬手）-> tick 1920 抬 CC66。
    预期：三个和弦音 1920 tick（whole），D4 仍是 480 tick（quarter）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    for pit in (60, 64, 67):
        t1.add(0, bytes([0x90, pit, 96]))          # 和弦先按下
    t1.cc(0, 66, 127, 240)                        # 踩下 Sostenuto
    for pit in (60, 64, 67):
        t1.add(480, bytes([0x80, pit, 0x40]))     # 琴键抬手
    t1.note(0, 62, 96, 480, 480)                  # 之后新弹的音，不该被保持
    t1.cc(0, 66, 0, 1920)                         # 抬起 Sostenuto

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_dyn_channels() -> bytes:
    """CC11 渐强渐弱记号的通道归属（v1.40.0）。

    旧实现把 CC11 渐变按通道分组识别，却把生成的 ExpressionMark 挤进
    一条不区分通道的 marks_：同 tick 的「旋律渐弱」与「伴奏渐强」合并时
    后写覆盖先写，谱面于是印 [cresc.]，同一行力度却写 [ff]→[pp]。
    正确行为：旋律谱只印 [dim.]，全局段落名 [Verse] 照常显示；页眉的
    「渐强 1 · 渐弱 1」是整份文件的检测统计，两条都应保留。

    结构：2 小节，ch0 八个四分音符 + CC11 120→10，ch1 两个全音符 +
    CC11 20→127，conductor 轨写一个 0x06 段落名。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    t0.add(0, meta(0x06, b"Verse"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    for i in range(8):
        t1.note(0, 60 + (i % 4), 96, i * DIV, DIV)
    t1.note(1, 48, 64, 0, BAR)
    t1.note(1, 48, 64, BAR, BAR)

    down = (120, 100, 80, 60, 40, 20, 10)
    up = (20, 40, 60, 80, 100, 120, 127)
    for i in range(7):
        t1.cc(0, 11, down[i], i * 240)
        t1.cc(1, 11, up[i], i * 240)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_wedge_tracks() -> bytes:
    """通道级 wedge 不再只印第一声部（v1.43.0）。

    v1.40.0 已让 ExpressionMark 带 channel，但三个输出层仍把 wedge 与全局
    段落名一起塞进「只印第一声部」的门控：文本谱 if (chords)、HTML
    if (showTempo)、MusicXML if (partIdx == 1)。于是第二条轨（乃至同轨的
    第二声部）自己的 cresc. 连同 wedge stop 一起消失，和注释写的「按通道
    各自写」正好相反。正确行为：两行谱 / 两个 part 各写自己的渐变，Verse
    这种全局 marker 仍只写一次。

    结构：2 小节；conductor 轨写 0x06 段落名 Verse；Vocal 轨 ch0 八个四分
    音符 + CC11 120→10（渐弱）；Pad 轨 ch1 两个全音符 + CC11 20→127（渐强）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    t0.add(0, meta(0x06, b"Verse"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    for i in range(8):
        t1.note(0, 60 + (i % 4), 96, i * DIV, DIV)
    down = (120, 100, 80, 60, 40, 20, 10)
    for i, v in enumerate(down):
        t1.cc(0, 11, v, i * 240)

    t2 = Track()
    t2.add(0, meta(0x03, b"Pad"))
    t2.note(1, 48, 64, 0, BAR)
    t2.note(1, 48, 64, BAR, BAR)
    up = (20, 40, 60, 80, 100, 120, 127)
    for i, v in enumerate(up):
        t2.cc(1, 11, v, i * 240)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
    return header + t0.render() + t1.render() + t2.render()


def build_soft_pedal() -> bytes:
    """CC67 软踏板只衰减踩下期间起音音符的力度（v1.41.0）。

    旧实现把 CC67 当普通控制器跳过：踩不踩软踏板，谱面逐字节相同。
    真钢琴踩左踏板是击弦变轻，按键时长不变，所以正确行为是只改 velocity：
    重音记号、力度变化分析、网页播放用的音符 JSON 都会跟着变，时值不动。

    结构：2 小节 8 个四分音符，力度 60/110/60/110/60/60/60/60 —— 两处
    110 本该各印一个 '>'。软踏板只在 [1200, 2000) 踩下，第 4 个音
    (tick 1440, vel 110) 与第 5 个音 (tick 1920, vel 60) 落在区间内，
    110→77、60→42，于是第 2 个 '>' 消失，谱面只剩 1 个。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    vels = (60, 110, 60, 110, 60, 60, 60, 60)
    for i, v in enumerate(vels):
        t1.note(0, 60 + i, v, i * DIV, 400)
    t1.cc(0, 67, 127, 1200)
    t1.cc(0, 67, 0, 2000)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_truncated() -> bytes:
    """MTrk 声明长度越过文件末尾，轨尾只剩半个 note-on（v1.38.0）。

    旧解析器的通道消息分支直接 d[pos++] 不检查边界，越过文件末尾后会把
    堆里相邻内存当成 delta / 状态字节继续解析：这份 2 音素材曾读出 10 个
    幻影音符，调性也被带偏。修复后应只读出 2 个音并提示「文件数据不完整」。
    """
    t = Track()
    t.add(0, meta(0x03, b"Vocal"))
    t.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t.note(0, 60, 90, 0, DIV)
    t.note(0, 62, 90, DIV, DIV)
    blob = bytearray(b"MThd" + struct.pack(">IHHH", 6, 0, 1, DIV) + t.render())
    # MThd 固定 14 字节，第一轨的 MTrk 长度字段在 offset 18。
    declared = struct.unpack(">I", bytes(blob[18:22]))[0] + 200
    blob[18:22] = struct.pack(">I", declared)
    blob += bytes([0x00, 0x90, 0x3C])   # delta 0 + note-on + 音高，缺 velocity
    return bytes(blob)


# ---- --track / 网页段落选择：按轨隔离的回归素材 ----
#
# 旧实现只在 main.cpp 末尾按 track 丢音符，歌词 / CC11 / CC7 / 踏板 / 清音 /
# 弯音事件表仍来自全部轨，而且踏板等语义修正在解析阶段就改过时值了。
# 下面几份素材分别把「该隔离的」放到别的轨、把「必须保留的」放到别的轨。
_TRACK_MELODY = (60, 62, 64, 65, 67, 65, 64, 62)


def _track_melody(ch=0, name=b"Vocal", count=8, dur=120) -> Track:
    t = Track()
    t.add(0, meta(0x03, name))
    for i in range(count):
        t.note(ch, _TRACK_MELODY[i % 8], 90, i * DIV, dur)
    return t


def build_track_pedal() -> bytes:
    """CC64 踏板写在轨 1、且与旋律**同一通道**：--track 0 不该补长任何音。"""
    ped = Track()
    ped.add(0, meta(0x03, b"Pedal"))
    ped.cc(0, 64, 127, 0)
    ped.cc(0, 64, 0, 8 * DIV)
    return _port_smf([_track_melody(), ped])


def build_track_rpn_setup() -> bytes:
    """RPN 弯音范围写在轨 0 的 setup 上：--track 1 仍要读到 ±12 半音。"""
    setup = Track()
    setup.add(0, meta(0x03, b"Setup"))
    setup.bend_range(0, 12, 0)
    voc = Track()
    voc.add(0, meta(0x03, b"Vocal"))
    voc.bend(0, 16383, 0)
    for i in range(4):
        voc.note(0, 60 + 2 * i, 90, i * DIV, DIV - 40)
    return _port_smf([setup, voc])


def build_track_conductor() -> bytes:
    """速度 / 拍号 / 调号 / Marker 全在轨 0：--track 1 必须照常生效。"""
    c = Track()
    c.add(0, meta(0x03, b"Conductor"))
    c.add(0, meta(0x51, bytes([0x0A, 0x2C, 0x2A])))   # 666666us -> 90 BPM
    c.add(0, meta(0x58, bytes([3, 2, 24, 8])))        # 3/4
    c.add(0, meta(0x59, bytes([2, 0])))               # D 大调
    c.add(0, meta(0x06, b"Verse"))
    return _port_smf([c, _track_melody()])


def build_track_leak() -> bytes:
    """歌词 / CC11 / CC7 / 弯音 / 8 个音符全在轨 1：--track 0 一个都不许串。"""
    other = Track()
    other.add(0, meta(0x03, b"Guitar"))
    for i in range(8):
        other.note(1, 48 + i, 60, i * DIV, DIV - 40)
        other.cc(1, 11, 20, i * DIV)
        other.cc(1, 7, 20, i * DIV)
        other.add(i * DIV, meta(0x05, ("伴%d" % i).encode()))
    other.bend(1, 16383, 0)
    return _port_smf([_track_melody(), other])


def build_track_leak_base() -> bytes:
    """只含轨 0 的基线：--track 0 的谱面应与它逐行一致。"""
    return _port_smf([_track_melody()])


def build_track_empty() -> bytes:
    """轨 0 只有 meta 没有音符：--track 0 应明确报「轨道 0 无音符」。"""
    empty = Track()
    empty.add(0, meta(0x03, b"Empty"))
    return _port_smf([empty, _track_melody()])


def build_track_fmt2() -> bytes:
    """format 2 两段：选第 2 段时「共 2 段」的提示不能因为只剩一轨而消失。"""
    a = Track()
    a.add(0, meta(0x03, b"SongA"))
    for i in range(4):
        a.note(0, 60 + i, 90, i * DIV, DIV - 40)
    b = Track()
    b.add(0, meta(0x03, b"SongB"))
    for i in range(4):
        b.note(1, 67 - i, 90, i * DIV, DIV - 40)
        b.add(i * DIV, meta(0x05, ("乙%d" % i).encode()))
    return (b"MThd" + struct.pack(">IHHH", 6, 2, 2, DIV)
            + a.render() + b.render())


def build_chunk_resync() -> bytes:
    """SMF chunk 级边界重同步（v1.42.0）。

    两个真实损坏形态叠在一份文件里：
      1) MThd 之后夹一个 DAW 私有扩展块 XFIH（规范允许，旧实现要求每个
         chunk 都必须是 MTrk，遇到就停掉整个循环）；
      2) conductor 轨的 MTrk 长度字段少写 4 字节（旧实现下一轮循环在
         EOT 处读不到 "MTrk"，旋律轨整条丢失，CLI 退出码 3）。
    修复后应跳过 XFIH、按 EOT 锚点把 conductor 边界补回，仍读出 4 个音，
    并在页眉写明「跳过 1 个非 MTrk 扩展块、重同步 1 条轨道边界」。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    for i in range(4):
        t1.note(0, 60 + i, 96, i * DIV, 400)

    cond = bytearray(t0.render())
    declared = struct.unpack(">I", bytes(cond[4:8]))[0] - 4
    cond[4:8] = struct.pack(">I", declared)

    private = b"XFIH" + struct.pack(">I", 8) + b"DAWv1.0\x00"
    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + private + bytes(cond) + t1.render()


def build_oversized_len() -> bytes:
    # MTrk 声明长度越过文件末尾，但后续轨完整（v1.44.0）。
    # v1.42 的重同步只在 trkEnd <= size 时生效，遇到这种「长度字段写坏」
    # 会整份跳过，硬当成 v1.38 的真·截断文件：两轨并成一轨、--track 1
    # 选不到旋律、页眉误报数据不完整。修复后应按 EOT 锚点切开，读出 4 个音。
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    for i in range(4):
        t1.note(0, 60 + i, 96, i * DIV, 400)

    cond = bytearray(t0.render())
    cond[4:8] = struct.pack(">I", 0x00010000)
    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + bytes(cond) + t1.render())


def build_voice_trio() -> bytes:
    # 同轨三声部的 MusicXML direction 归属（v1.45.0）。
    # 旧实现整份 part 只取一个主导通道，第二 / 第三声部的 crescendo 与
    # p→ff 力度档位整条丢失；修复后每个 <voice> 各写一份，wedge number
    # 按声部递增，direction 用 <voice> 标明归属。
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x06, b"Verse"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    for i in range(8):
        t1.note(0, 76 + (i % 4), 96, i * DIV, DIV)
    t1.note(1, 60, 80, 0, BAR)
    t1.note(1, 62, 80, BAR, BAR)
    t1.note(2, 48, 64, 0, BAR * 2)

    up = (20, 40, 60, 80, 100, 120, 127)
    down = (120, 100, 80, 60, 40, 20, 10)
    mid_up = (30, 45, 60, 75, 90, 105, 120)
    for i in range(7):
        t1.cc(0, 11, up[i], i * 240)
        t1.cc(1, 11, down[i], i * 240)
        t1.cc(2, 11, mid_up[i], i * 240)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_grand_staff() -> bytes:
    # 键盘大谱表（v1.47.0）。
    # 单条钢琴轨（program 0）音域从 C2(36) 到 C6(84)，跨度 48 半音且跨中音 C，
    # 旧实现整份 part 只挑一个谱号，右手旋律被塞进低音谱号（或左手被塞进高音
    # 谱号）满屏加线。修复后自动排成上下两行谱：中音 C 及以上进上行谱（G 谱
    # 号），以下进下行谱（F 谱号），小节内用 <backup> 在两行谱之间切游标。
    # 第 1 小节两手同时进入，专门压「上行谱写满后补休止再退回小节开头写下行
    # 谱」这条路径；第 2 小节留空，覆盖大谱表的整小节双休止。
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.program(0, 0, 0)                                # Acoustic Grand Piano

    # 右手：高音谱号区域
    for i, p in enumerate((72, 74, 76, 77)):           # C5 D5 E5 F5
        t1.note(0, p, 88, i * DIV, DIV)
    for i, p in enumerate((79, 81, 83, 84)):           # G5 A5 B5 C6
        t1.note(0, p, 96, 2 * BAR + i * DIV, DIV)

    # 左手：低音谱号区域，与右手同时发声（迫使 splitVoices 分出第二声部）
    t1.note(0, 36, 64, 0, DIV * 2)                     # C2
    t1.note(0, 43, 64, DIV * 2, DIV * 2)               # G2
    t1.note(0, 48, 72, 2 * BAR, DIV * 2)               # C3
    t1.note(0, 55, 72, 2 * BAR + DIV * 2, DIV * 2)     # G3

    # 力度档位：p -> ff，验证大谱表下 direction 也带 <staff> 归属
    t1.cc(0, 11, 30, 0)
    t1.cc(0, 11, 100, 2 * BAR)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_xml_structure() -> bytes:
    """结构性守卫压力样本（v1.69.0）。

    把最容易让「逐小节逐声部时值求和」失真的几种机制叠进同一份文件：
    三连音（160 tick x 3 占一拍）、同拍和弦（<chord/> 成员不占时长）、
    同拍不同时值（splitVoices 拆 <voice> + <backup>）、跨小节长音（<tie>
    切段）、休止间隙、4/4 -> 6/8 变拍号。守卫按 <backup> 切时间线、跳过
    <chord/> 成员、跨小节继承拍号，每条时间线都应恰好等于该小节长度。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x06, b"Bridge"))                   # 全局段落名
    t0.add(3 * BAR, meta(0x58, bytes([6, 3, 24, 8])))  # 第 4 小节起 6/8

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.program(0, 0, 0)

    # 小节 1：三连音一拍 + 同值和弦一拍 + 长音/短音同起点（拆两声部）
    for i, p in enumerate((60, 62, 64)):
        t1.note(0, p, 88, i * 160, 160)
    for p in (67, 71, 74):
        t1.note(0, p, 84, 480, 480)
    t1.note(0, 48, 70, 960, 960)
    t1.note(0, 72, 92, 960, 480)

    # 小节 2：整小节长音与四个四分同时进入（再拆一次声部）
    t1.note(0, 36, 66, BAR, BAR)
    for i, p in enumerate((72, 74, 76, 77)):
        t1.note(0, p, 90, BAR + i * DIV, DIV)

    # 小节 3：先留一拍休止，再三个四分，末尾一个跨小节长音
    for i, p in enumerate((69, 71, 72)):
        t1.note(0, p, 90, 2 * BAR + DIV + i * DIV, DIV)
    t1.note(0, 55, 72, 2 * BAR + 3 * DIV, 2 * DIV)   # 5280 -> 6240，跨到 6/8

    # 小节 4（6/8 = 1440 tick）：长音延续段 480 + 四个八分 240 x 4
    for i, p in enumerate((79, 81, 83, 84)):
        t1.note(0, p, 92, 3 * BAR + DIV + i * (DIV // 2), DIV // 2)

    # 力度换档与段落名，让 <direction> 也进审计范围
    t1.cc(0, 11, 40, 0)
    t1.cc(0, 11, 110, BAR)
    t1.cc(0, 11, 60, 2 * BAR)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_staff_switch() -> bytes:
    """大谱表同一声部跨小节换谱表（v1.68.0）。

    单条钢琴轨（program 0）音域 C2(36) ~ C6(84)，跨度 48 半音且跨中音 C，
    触发 <staves>2</staves>；四个小节都是单声部：
      第 1 小节全在上行谱(1)，第 2 小节全在下行谱(2)，
      第 3 小节回到上行谱，第 4 小节前半上行 / 后半下行。
    高音 10 个、低音 6 个，全曲多数侧是上行谱。旧实现给 <direction> 的
    <staff> 用这个全曲多数侧，于是第 2 小节的 ff 与渐弱楔形被印到空白的
    上行谱，真正发声的下行谱看不到力度。修复后每条记号按自己的拍位找
    最近音头：第 4 小节第 3 拍换档那条带 <offset> 的 direction 也该落在
    后半小节的低音谱表。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.program(0, 0, 0)                                # Acoustic Grand Piano

    bars = (
        (72, 74, 76, 77),   # 第 1 小节：全在上行谱
        (36, 40, 43, 48),   # 第 2 小节：全在下行谱
        (79, 81, 83, 84),   # 第 3 小节：又回到上行谱
        (72, 74, 43, 48),   # 第 4 小节：前半上行、后半下行
    )
    for b, pitches in enumerate(bars):
        for i, p in enumerate(pitches):
            t1.note(0, p, 90, b * BAR + i * DIV, DIV)

    # 每小节开头换档；第 2 小节叠一段 CC11 渐弱斜坡（楔形）；第 4 小节
    # 第 3 拍再换一次档，逼出带 <offset> 的 direction。
    t1.cc(0, 11, 30, 0)                     # p
    t1.cc(0, 11, 100, BAR)                  # ff
    for i, v in enumerate((100, 80, 60, 40, 20)):
        t1.cc(0, 11, v, BAR + i * (BAR // 8))
    t1.cc(0, 11, 70, 2 * BAR)               # mf
    t1.cc(0, 11, 110, 3 * BAR + 2 * DIV)    # 第 4 小节中途 -> <offset>

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_grand_staff_wedge() -> bytes:
    """大谱表跨谱表渐强楔形（v1.70.0）。

    单条钢琴轨（program 0）音域 F2(34) ~ F5(77)，跨度 43 半音且跨中音 C，
    触发 <staves>2</staves>。一条 CC11 斜坡把整段写成一个 crescendo：
      第 1 小节全在上行谱(1)：72 74 76 77，CC11 30->55->100 起点在 tick 0；
      第 2 小节全在下行谱(2)：34 38 43 48，楔形终点落在 tick 960。
    旧实现每条 <direction> 的 <staff> 按各自拍位取：crescendo 起在 <staff>1</staff>、
    stop 落在 <staff>2</staff>，一条 hairpin 被拆到两个谱表，MuseScore 渲染成
    断裂的楔形。修复后同一条 wedge 以起点谱表为锚，stop 复用同一 <staff>。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C major

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.program(0, 0, 0)                                # Acoustic Grand Piano

    # 第 1 小节：上行谱
    for i, p in enumerate((72, 74, 76, 77)):
        t1.note(0, p, 80, i * DIV, DIV)
    # 第 2 小节：下行谱
    for i, p in enumerate((34, 38, 43, 48)):
        t1.note(0, p, 80, BAR + i * DIV, DIV)

    # CC11 斜坡 30->55->100：>=3 点、总变化 >=24 -> 一个 crescendo（起点 0、终点 960）
    t1.cc(0, 11, 30, 0)
    t1.cc(0, 11, 55, DIV // 2)
    t1.cc(0, 11, 100, BAR)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_grand_lyric() -> bytes:
    """大谱表两行歌词（v1.323.0，#135）。

    单条钢琴轨（program 0）走大谱表（<staves>2</staves>）：高音 C5 D5 E5 F5
    G5 A5 B5 C6 在 staff 1，低音 C2 G2 x4 在 staff 2，并写 16 个 MIDI 内置
    歌词字（0x05，逐四分音符一字）。旧实现 ranges / verseRow 都只按视觉行号
    分组：两行歌词各自从 row 0 起，却在对方已经占过的区间里找空位，低音谱
    行被高音谱行顶到 259 一格；新版按 (staff, row) 分组，两行都从 240 起各自
    排开，低音的 x 是 240/265/290/315。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # key sig C

    t1 = Track()
    t1.add(0, meta(0x03, b"Grand Lyric"))
    t1.program(0, 0, 0)                                # Acoustic Grand Piano

    hi = (72, 74, 76, 77, 79, 81, 83, 84)              # C5 D5 E5 F5 G5 A5 B5 C6
    lo = (36, 43, 36, 43, 36, 43, 36, 43)              # C2 G2 x4
    for i, p in enumerate(hi):
        t1.note(0, p, 90, i * DIV, DIV)
    for i, p in enumerate(lo):
        t1.note(0, p, 70, i * DIV, DIV)
    words = "上下行歌词甲乙丙丁戊己庚辛"
    for i in range(8):
        t1.add(i * DIV, meta(0x05, words[i].encode("utf-8")))

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_dense_lyric() -> bytes:
    """密集双声部歌词右移后复检（v1.324.0，#136）。

    单轨 16 个十六分音符（每声部 8 个、按通道交替，同小节内每字仅隔 6px），
    每音挂一个汉字 MIDI 内置歌词（0x05）。旧版 placeLyric 右移到前段右缘 +1
    后直接退出，新位置撞上下一段已占区间却不再检查：本素材真叠字 6 处。
    新版反复扫完整张区间表直到不重叠，16 字全印且同视觉行零叠字。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # key sig C

    t1 = Track()
    t1.add(0, meta(0x03, b"Dense Lyric"))
    t1.program(0, 0, 0)                                # Acoustic Grand Piano
    words1 = "\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b"
    words2 = "\u5b50\u4e11\u5bc5\u536f\u8fb0\u5df3\u5348\u672a"
    for i in range(8):
        tick = i * 240
        t1.note(0, 72 + (i % 3), 85, tick, 120)
        t1.add(tick, meta(0x05, words1[i].encode("utf-8")))
        tick2 = i * 240 + 120
        t1.note(1, 60 + (i % 3), 75, tick2, 120)
        t1.add(tick2, meta(0x05, words2[i].encode("utf-8")))
    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_midtempo() -> bytes:
    # 小节中途变速（v1.48.0）。
    # 旧实现把速度记号按小节归并成 map<bar, mark>：同一小节的多个阶跃只留
    # 最后一个，且一律写在小节开头——第 1 小节 120→90(第2拍)→60(第4拍) 会被
    # 吞成「整小节 60」，MuseScore 从第一拍就按 60 播放。修复后每个阶跃各写
    # 一条 <direction>，落点用 <offset> 标回小节内位置；正好落在小节线上的
    # 第 3 小节 120 不写 <offset>，保持旧排版。
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(DIV, meta(0x51, bytes([0x0A, 0x2C, 0x2B])))  # 666667us -> 90BPM（正第 2 拍）
    t0.add(1440, meta(0x51, bytes([0x0F, 0x42, 0x40])))  # 1000000us -> 60BPM（第 4 拍）
    t0.add(2 * BAR, meta(0x51, bytes([0x07, 0xA1, 0x20])))  # 回到 120BPM（第 3 小节线）

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 73, 0)                               # Flute
    for i in range(12):
        t1.note(0, 72 + (i % 4), 96, i * DIV, DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_dyn_step() -> bytes:
    # 小节中途换力度档（v1.49.0）。
    # 旧实现只在每小节开头取 dynamicAt(barStart)：第 1 小节第 2 拍 ff→p、
    # 第 4 拍 p→f 都被推到下一小节才印出来，整条力度标记晚了三拍，MuseScore
    # 播放与谱面对不上。修复后中途换档按真实 tick 写 <offset>。
    # 四个档位刻意两两反向（100→20→80→60），不会被渐变检测误判成楔形，
    # 因此每处都必须是独立的力度记号。
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4

    t1 = Track()
    t1.add(0, meta(0x03, b"Piano"))
    t1.program(0, 0, 0)                                # Acoustic Grand
    t1.cc(0, 11, 100, 0)                               # ff（第 1 小节头）
    t1.cc(0, 11, 20, DIV)                              # p（第 1 小节第 2 拍）
    t1.cc(0, 11, 80, 3 * DIV)                          # f（第 1 小节第 4 拍）
    t1.cc(0, 11, 50, 2 * BAR)                          # mp（第 3 小节线）
    for i in range(12):
        t1.note(0, 60 + (i % 4), 96, i * DIV, DIV)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_dyn_inside(division: int = DIV, mark_offset: int = 0) -> bytes:
    """休止 / 长音**内部**的换力度档（v1.268.0 回归闸门）。

    `dyn_step` 守的是「小节中途换档落在音头上」：那些换档都有音头可挂，
    文本谱在主循环里按 tick 补印即可。这份素材守的是另外两条支路——
    换档落点**没有音头**：

        第 2 小节  Vocal(ch0) 整小节休止，第 3 拍 ff→mp
        第 4 小节  Piano(ch1) 一颗 8 拍长音（跨第 3~4 小节）的内部，第 3 拍 ff→p

    旧实现里 `emitRestUntil()` 只按和弦 tick 切休止、`emitHeld()` 只画 `-`，
    力度换档于是被推迟到下一个音头：Vocal 的 mp 从第 2 小节跑到第 3 小节
    开头（整整晚一行），Piano 的 p 更因为后面没有音头而**整条消失**，
    页眉却照样声明「力度 4」。MusicXML 用 `<offset>`、HTML 用 `.dynx`
    都标在原小节——同一份谱三端不同批，靠「记号总数」这一把尺子看不出来
    （Vocal 那条总数还是对的），只有逐小节对位才抓得到。

    两条换档刻意分在不同通道：同一通道连续两次同向跳变会被渐变检测
    认成一条楔形，两个档位就都被「中间档位由楔形表达」吞掉。

    **不落盘**：`tests/check_dyn_marks.py` 在内存里调这个构造函数、写到临时
    目录再核，所以 `tests/fixtures` 的素材份数不变（这份形状只服务一条判据，
    不值得动到 README / BUILD / ci.yml 里 60 多处「N 份素材」与几处派生计数）。

    `division` 可换成非 24 倍数的奇数（判据另跑一份 425）：那样 1/8 拍网格
    不是整 tick，切点两侧凑不出「都能精确记出来」的时值，记号只能退到这一
    段的开头印。再让 `mark_offset` 偏离拍点 20 tick，切出来的两段就都是
    「差一点点」的时值——直接按原 tick 切，两段各自向最近档上取整，
    这一小节会印成 4 拍多一点（产品自判「拍数不守恒」）。退路必须同时
    保住两件事：记号不被吞、这一小节不被印超拍。
    """
    bar = division * 4
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)
    t1.cc(0, 11, 100, 0)                               # ff（第 1 小节头）
    for i, pitch in enumerate((60, 62, 64, 65)):
        t1.note(0, pitch, 96, i * division, division)  # 第 1 小节四个四分音符
    # mark_offset=0 时换档落在第 3 拍（记号的常规位置）；非 0 时改落到
    # 「小节头过 mark_offset 个 tick」——那是切出来最短的那一段（20 tick），
    # 直接按原 tick 切就会把它折算成 1/32 拍印出去，这一小节被撑爆。
    m1 = bar + (mark_offset if mark_offset else 2 * division)
    m2 = 3 * bar + (mark_offset if mark_offset else 2 * division)
    t1.cc(0, 11, 60, m1)                               # mp：第 2 小节（整小节休止）
    for i, pitch in enumerate((67, 69, 71, 72)):
        t1.note(0, pitch, 96, 2 * bar + i * division, division)  # 第 3 小节

    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    t2.cc(1, 11, 100, 0)                               # ff（第 1 小节头，先落在休止行上）
    t2.note(1, 48, 80, 2 * bar, 2 * bar)               # 第 3~4 小节一颗 8 拍长音
    t2.cc(1, 11, 40, m2)                               # p：长音内部第 4 小节

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, division)
    return bytes(header + t0.render() + t1.render() + t2.render())


def build_marks_in_bar(division: int = DIV) -> bytes:
    """同小节内一颗长音的延长线里面换和弦 / 换力度档（v1.269.0 回归闸门）。

    「没有音头」的支路一共三条，前两条已有出口：整小节休止（v1.196 换和弦、
    v1.268 换力度档）、跨小节延长线（v1.266 / v1.268）。第三条是**同小节内
    一颗长音的延长线**——它在文本谱里由一次 `emitDurationTokens()` 一口气画完
    （`1 - - -`），中间没有音头可挂，旧实现把记号推到下一列；跨过多个记号时
    只剩最后一个，曲子结束在那里就整条丢掉。HTML 同样是「一列画到底」，
    `chordMarkFor` / `dynMarkFor` 只能把记号挂到下一列。

        第 1 小节  旋律四个四分音符，伴奏 C
        第 2 小节  旋律**一颗整小节长音**，伴奏前半 Am、后半 F
                   旋律通道第 4 拍 ff→mp（长音内部，和弦换完的下一拍）
                   伴奏通道第 3 拍 ff→f（与换和弦同一 tick，两条支路撞一起）
        第 3 小节  旋律四个四分音符，伴奏 C

    期望：三端在第 2 小节都印出 Am / F 两个和弦；`[mf]` 落在第 2 小节第 4 拍，
    不是被推到第 3 小节开头；`--verify` 拍数守恒（切列不许把小节撑爆）。

    **不落盘**：`tests/check_chord_marks.py` 与 `tests/check_dyn_marks.py` 在
    内存里调它、写临时目录再核，素材份数不变（#79 推论④）。
    """
    bar = division * 4
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)
    t1.cc(0, 11, 100, 0)                               # ff（第 1 小节头）
    for i, pitch in enumerate((60, 62, 64, 65)):
        t1.note(0, pitch, 96, i * division, division)  # 第 1 小节四个四分音符
    t1.note(0, 67, 96, bar, bar)                       # 第 2 小节：整小节一颗长音
    t1.cc(0, 11, 60, bar + 3 * division)               # mp：长音内部第 4 拍
    for i, pitch in enumerate((69, 71, 72, 74)):
        t1.note(0, pitch, 96, 2 * bar + i * division, division)  # 第 3 小节

    t2 = Track()
    t2.add(0, meta(0x03, b"Piano"))
    t2.program(1, 0, 0)
    t2.cc(1, 11, 100, 0)                               # ff
    for pitch in (60, 64, 67):                         # 第 1 小节 C
        t2.note(1, pitch, 80, 0, bar)
    for pitch in (57, 60, 64):                         # 第 2 小节前半 Am
        t2.note(1, pitch, 80, bar, 2 * division)
    for pitch in (53, 57, 60):                         # 第 2 小节后半 F
        t2.note(1, pitch, 80, bar + 2 * division, 2 * division)
    t2.cc(1, 11, 70, bar + 2 * division)               # f：与换和弦同一 tick
    for pitch in (60, 64, 67):                         # 第 3 小节 C
        t2.note(1, pitch, 80, 2 * bar, bar)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, division)
    return bytes(header + t0.render() + t1.render() + t2.render())


def build_beam_levels() -> bytes:
    """v1.66.0：连梁压力样本，让 CI 在真实素材上覆盖二级梁与复拍子。

    DIV=480，前四小节 4/4（每小节 1920 tick），后两小节变拍号到 6/8
    （每小节 1440 tick）：

        小节 1  16 个十六分（120 tick）         -> 一级 + 二级梁各 4 组
        小节 2  [十六 十六 八分] x2 + [八分 十六 十六] x2
                                              -> 二级梁只盖相邻两个十六分
        小节 3  [十六 八分 十六] x2 + 八分 八分 四分
                                              -> 二级梁参与者不连续，不画
        小节 4  附点十六分 x4 + 附点八分 x2 + 四分
                                              -> 0.375 / 0.75 拍附点档
        小节 5-6  6/8 各 6 个八分             -> 两组三音连梁（begin/continue/end）

    一级梁的 continue 状态、二级梁（number="2"）、以及 6/8 的附点拍分组，
    在新增这份素材之前都只有单测覆盖；check_xml_beams.py 的覆盖硬约束会
    盯着这几个维度，缺一个就报错。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(7680, meta(0x58, bytes([6, 3, 24, 8])))     # 小节 5 起 6/8
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)

    def fill(offset, pattern, length):
        cur = offset
        for i, dur in enumerate(pattern):
            t1.note(0, 60 + (i % 7), 96, cur, dur)
            cur += dur
        assert cur - offset == length, (offset, cur - offset)

    fill(0,     [120] * 16, BAR)
    fill(BAR,   [120, 120, 240] * 2 + [240, 120, 120] * 2, BAR)
    fill(2*BAR, [120, 240, 120] * 2 + [240, 240, 480], BAR)
    fill(3*BAR, [180, 180, 180, 180, 360, 360, 480], BAR)
    for b in range(2):
        fill(4*BAR + b * 1440, [240] * 6, 1440)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def build_beam_hooks() -> bytes:
    """v1.67.0：钩形梁压力样本，让 CI 在真实素材上审到 forward/backward hook。

    DIV=480，前两小节 4/4（每小节 1920 tick），后两小节变拍号到 6/8
    （每小节 1440 tick，梁组边长 720 tick = 附点四分）：

        小节 1 拍 1  [十六 八分 十六]       -> 二级梁两颗孤立项：
                                              组首 forward hook、组尾 backward hook
              拍 2  [十六 十六 八分]       -> 二级梁正常 begin/end（对照组）
              拍 3  [八分 八分]            -> 一级梁成对
              拍 4  [四分]                 -> 长音截断梁组
        小节 2 拍 1  [32 32 十六 八分]     -> 三级梁连续段（无需 hook）
              拍 2  [32 十六 32 八分]     -> 三级梁两颗孤立项（level 3 hook）
              拍 3/4 同上小节
        小节 3-4  6/8 各 [十六 八分 十六 八分] x2
                                          -> 每颗十六分都是孤立项，
                                             组首 forward、组内 backward hook

    在它之前，混合时值下的孤立短音符只由单测和临时探针覆盖；少了 hook，
    MusicXML 里十六分音符会被显示成八分，而 HTML 端仍按自身时值画两条减时线。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(2 * BAR, meta(0x58, bytes([6, 3, 24, 8])))  # 小节 3 起 6/8
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 0, 0)

    def fill(offset, pattern, length):
        cur = offset
        for i, dur in enumerate(pattern):
            t1.note(0, 60 + (i % 7), 96, cur, dur)
            cur += dur
        assert cur - offset == length, (offset, cur - offset)

    # 16th=120, eighth=240, quarter=480, 32nd=60
    fill(0, [120, 240, 120, 120, 120, 240, 240, 240, 480], BAR)
    fill(BAR, [60, 60, 120, 240, 60, 120, 60, 240, 240, 240, 480], BAR)
    for b in range(2):
        fill(2 * BAR + b * 1440, [120, 240, 120, 240] * 2, 1440)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return bytes(header + t0.render() + t1.render())


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    mid = sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "sample.mid")
    with open(mid, "wb") as f:
        data = build()
        f.write(data)
    lrc = os.path.splitext(mid)[0] + ".lrc"
    with open(lrc, "w", encoding="utf-8") as f:
        f.write(LRC)
    print(f"wrote {mid} ({len(data)} bytes)")
    print(f"wrote {lrc}")

    # 量化用的素材与 sample.mid 同目录，文件名固定
    hmid = os.path.join(here, "humanized.mid")
    with open(hmid, "wb") as f:
        hdata = build_humanized()
        f.write(hdata)
    print(f"wrote {hmid} ({len(hdata)} bytes)")

    # 带打击乐轨的素材
    dmid = os.path.join(here, "drums.mid")
    with open(dmid, "wb") as f:
        ddata = build_drums()
        f.write(ddata)
    print(f"wrote {dmid} ({len(ddata)} bytes)")

    # 一字多音（歌词跨小节分配）的素材
    mmid = os.path.join(here, "melisma.mid")
    with open(mmid, "wb") as f:
        mdata = build_melisma()
        f.write(mdata)
    mlrc = os.path.join(here, "melisma.lrc")
    with open(mlrc, "w", encoding="utf-8") as f:
        f.write(MELISMA_LRC)
    print(f"wrote {mmid} ({len(mdata)} bytes)")
    print(f"wrote {mlrc}")

    # 小节内换和弦 + 中途变速的素材
    hmid2 = os.path.join(here, "harmony.mid")
    with open(hmid2, "wb") as f:
        hdata2 = build_harmony()
        f.write(hdata2)
    print(f"wrote {hmid2} ({len(hdata2)} bytes)")

    # 弱起（第一小节不满）的素材
    pmid = os.path.join(here, "pickup.mid")
    with open(pmid, "wb") as f:
        pdata = build_pickup()
        f.write(pdata)
    print(f"wrote {pmid} ({len(pdata)} bytes)")

    # 带 MIDI 内置歌词（0x05）的卡拉 OK 素材
    kmid = os.path.join(here, "karaoke.mid")
    with open(kmid, "wb") as f:
        kdata = build_karaoke()
        f.write(kdata)
    print(f"wrote {kmid} ({len(kdata)} bytes)")

    # 中途变拍号 + 变速 + 鼓轨 + 内置歌词的混合压力素材
    metmid = os.path.join(here, "meter.mid")
    with open(metmid, "wb") as f:
        metdata = build_meter()
        f.write(metdata)
    print(f"wrote {metmid} ({len(metdata)} bytes)")

    # 中途转调 1=C → 1=D → 1=F 的混合压力素材
    modmid = os.path.join(here, "modulation.mid")
    with open(modmid, "wb") as f:
        moddata = build_modulation()
        f.write(moddata)
    print(f"wrote {modmid} ({len(moddata)} bytes)")

    # 中国五声调式（C 宫 / G 徵），故意不写 0x59 的自动猜调素材
    pentmid = os.path.join(here, "pentatonic.mid")
    with open(pentmid, "wb") as f:
        pentdata = build_pentatonic()
        f.write(pentdata)
    print(f"wrote {pentmid} ({len(pentdata)} bytes)")

    # LRC 时间轴 × tempo map：一份 .mid 配三份 .lrc
    tlmid = os.path.join(here, "tempolrc.mid")
    with open(tlmid, "wb") as f:
        tldata = build_tempolrc()
        f.write(tldata)
    print(f"wrote {tlmid} ({len(tldata)} bytes)")
    for name, content in (
        ("tempolrc.lrc", build_tempolrc_lrc()),
        ("tempolrc_offset.lrc", build_tempolrc_offset_lrc()),
        ("tempolrc_multi.lrc", build_tempolrc_multi_lrc()),
        ("enhanced.lrc", build_enhanced_lrc()),
    ):
        path = os.path.join(here, name)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        print(f"wrote {path}")

    # 力度 / 渐强渐弱 / 断奏 / 重音 / 滑音 / 颤音 / 段落标记混合压力素材
    exmid = os.path.join(here, "expression.mid")
    with open(exmid, "wb") as f:
        exdata = build_expression()
        f.write(exdata)
    print(f"wrote {exmid} ({len(exdata)} bytes)")

    # 声部 / 乐器标注 + 倚音（装饰音）的混合素材
    pmid2 = os.path.join(here, "parts.mid")
    with open(pmid2, "wb") as f:
        pdata2 = build_parts()
        f.write(pdata2)
    print(f"wrote {pmid2} ({len(pdata2)} bytes)")

    # 和弦转位 / 七和弦扩充素材
    cmid = os.path.join(here, "chords.mid")
    with open(cmid, "wb") as f:
        cdata = build_chords()
        f.write(cdata)
    print(f"wrote {cmid} ({len(cdata)} bytes)")

    # 渐快 / 渐慢（连续 set_tempo 折叠）素材
    rmid = os.path.join(here, "tempo_ramp.mid")
    with open(rmid, "wb") as f:
        rdata = build_tempo_ramp()
        f.write(rdata)
    print(f"wrote {rmid} ({len(rdata)} bytes)")

    # 长音跨小节（延音线）素材
    tlmid = os.path.join(here, "long_tie.mid")
    with open(tlmid, "wb") as f:
        tldata = build_long_tie()
        f.write(tldata)
    print(f"wrote {tlmid} ({len(tldata)} bytes)")

    # 同轨复调（双声部）素材
    tpmid = os.path.join(here, "polyphony.mid")
    with open(tpmid, "wb") as f:
        tpdata = build_polyphony()
        f.write(tpdata)
    print(f"wrote {tpmid} ({len(tpdata)} bytes)")

    # SMPTE 时间基准素材
    smid = os.path.join(here, "smpte.mid")
    with open(smid, "wb") as f:
        sdata = build_smpte()
        f.write(sdata)
    print(f"wrote {smid} ({len(sdata)} bytes)")

    # SMPTE 曲首重复 set_tempo：同 tick 后写覆盖
    s0mid = os.path.join(here, "smpte_tempo0.mid")
    with open(s0mid, "wb") as f:
        s0data = build_smpte_tempo0()
        f.write(s0data)
    s0lrc = os.path.join(here, "smpte_tempo0.lrc")
    with open(s0lrc, "w", encoding="utf-8") as f:
        f.write(SMPTE_TEMPO0_LRC)
    print(f"wrote {s0mid} ({len(s0data)} bytes)")
    print(f"wrote {s0lrc}")

    # 合法 MIDI 音高 0~3：HTML 不得把 pitch 0 当休止符吞掉歌词
    p0mid = os.path.join(here, "pitch0.mid")
    with open(p0mid, "wb") as f:
        p0data = build_pitch0()
        f.write(p0data)
    p0lrc = os.path.join(here, "pitch0.lrc")
    with open(p0lrc, "w", encoding="utf-8") as f:
        f.write(PITCH0_LRC)
    print(f"wrote {p0mid} ({len(p0data)} bytes)")
    print(f"wrote {p0lrc}")

    # 八度点 3/4/5 个：高低两端各一条，各留一处中途休止
    oemid = os.path.join(here, "octave_extremes.mid")
    with open(oemid, "wb") as f:
        oedata = build_octave_extremes()
        f.write(oedata)
    print(f"wrote {oemid} ({len(oedata)} bytes)")

    # 连减时线随撑高的八度点下移：高八度点八分音符 + 普通八分音符对照
    bamid = os.path.join(here, "beam_octave.mid")
    with open(bamid, "wb") as f:
        badata = build_beam_octave()
        f.write(badata)
    print(f"wrote {bamid} ({len(badata)} bytes)")

    # 大拍号整小节长音：HTML 不能再把 12 拍吸附成 6 拍（三端时值分叉）
    lgmid = os.path.join(here, "longbar.mid")
    with open(lgmid, "wb") as f:
        lgdata = build_longbar()
        f.write(lgdata)
    print(f"wrote {lgmid} ({len(lgdata)} bytes)")

    # 段落名含文本谱结构字符（| ] [ 换行）：不得造出伪小节线
    semid = os.path.join(here, "section_struct.mid")
    with open(semid, "wb") as f:
        sedata = build_section_struct()
        f.write(sedata)
    print(f"wrote {semid} ({len(sedata)} bytes)")

    # 倚音 + MIDI 内置歌词：第一个字不许挂在倚音上
    glmid = os.path.join(here, "midi_lyric_grace.mid")
    with open(glmid, "wb") as f:
        gldata = build_midi_lyric_grace()
        f.write(gldata)
    print(f"wrote {glmid} ({len(gldata)} bytes)")

    # 奇数拍号 + 切分音：1.25 / 1.75 / 2.5 / 4.5 拍不许被吸走半拍
    ommid = os.path.join(here, "odd_meter.mid")
    with open(ommid, "wb") as f:
        omdata = build_odd_meter()
        f.write(omdata)
    print(f"wrote {ommid} ({len(omdata)} bytes)")

    # 四分三连音（每个 2/3 拍）与 1.25 拍切分同处一小节
    qtmid = os.path.join(here, "triplet_quarter.mid")
    with open(qtmid, "wb") as f:
        qtdata = build_triplet_quarter()
        f.write(qtdata)
    print(f"wrote {qtmid} ({len(qtdata)} bytes)")

    # 0x58 写在小节线前 1 tick：必须吸附到小节线
    momid = os.path.join(here, "meter_offset.mid")
    with open(momid, "wb") as f:
        modata = build_meter_offset()
        f.write(modata)
    print(f"wrote {momid} ({len(modata)} bytes)")

    # 晚进声部：非 1/8 拍网格上的音头（休止符只能近似记谱）
    ogmid = os.path.join(here, "offgrid_rest.mid")
    with open(ogmid, "wb") as f:
        ogdata = build_offgrid_rest()
        f.write(ogdata)
    print(f"wrote {ogmid} ({len(ogdata)} bytes)")

    # 跨小节休止的洞记本小节（缩基器最小化复现，字节流含双 FF 2F）
    rhmid = os.path.join(here, "rest_hole_nextbar.mid")
    with open(rhmid, "wb") as f:
        rhdata = build_rest_hole_nextbar()
        f.write(rhdata)
    print(f"wrote {rhmid} ({len(rhdata)} bytes)")

    # 连续三连音跨小节：每组 3 音各自 3(...) 开合（v1.160 回归闸门）
    tcpath = os.path.join(here, "triplet_crossbar.mid")
    with open(tcpath, "wb") as f:
        tcdata = build_triplet_crossbar()
        f.write(tcdata)
    print(f"wrote {tcpath} ({len(tcdata)} bytes)")

    # 同轨复调三连音：副声部音头插进三连音组，MusicXML 逐声部检测（v1.190）
    ptpath = os.path.join(here, "poly_triplet.mid")
    with open(ptpath, "wb") as f:
        ptdata = build_poly_triplet()
        f.write(ptdata)
    print(f"wrote {ptpath} ({len(ptdata)} bytes)")

    # 倚音时值计入 --verify 期望偏差（v1.160 回归闸门）
    ghpath = os.path.join(here, "grace_hole_dev.mid")
    with open(ghpath, "wb") as f:
        ghdata = build_grace_hole_dev()
        f.write(ghdata)
    print(f"wrote {ghpath} ({len(ghdata)} bytes)")

    # 外部歌词改选时律时徣轨（v1.183 回归闸杆）
    ltmid = os.path.join(here, "lyric_track.mid")
    with open(ltmid, "wb") as f:
        ltdata = build_lyric_track()
        f.write(ltdata)
    print(f"wrote {ltmid} ({len(ltdata)} bytes)")
    ltlrc = os.path.join(here, "lyric_track.lrc")
    with open(ltlrc, "w", encoding="utf-8") as f:
        f.write(LYRIC_TRACK_LRC)
    print(f"wrote {ltlrc}")

    # 同音不同字：文本谱的合并闸门必须读歌词归属（v1.185 回归闸门）
    spmid = os.path.join(here, "same_pitch_lyric.mid")
    with open(spmid, "wb") as f:
        spdata = build_same_pitch_lyric()
        f.write(spdata)
    print(f"wrote {spmid} ({len(spdata)} bytes)")

    # 倚音带弯音：文本 / HTML 与 XML / 试听同音高（v1.185 回归闸门）
    gbmid = os.path.join(here, "grace_bend.mid")
    with open(gbmid, "wb") as f:
        gbdata = build_grace_bend()
        f.write(gbdata)
    print(f"wrote {gbmid} ({len(gbdata)} bytes)")

    # 倚音放完后才落下的弯音不算在倚音头上（v1.213.0 回归闸门）
    gabmid = os.path.join(here, "edge", "grace_bend_after.mid")
    with open(gabmid, "wb") as f:
        gabdata = build_grace_bend_after()
        f.write(gabdata)
    print(f"wrote {gabmid} ({len(gabdata)} bytes)")

    # 同 tick 极短音不是倚音、长音不许被吞（v1.194.0 回归闸门）
    ogmid = os.path.join(here, "onset_grace.mid")
    with open(ogmid, "wb") as f:
        ogdata = build_onset_grace()
        f.write(ogdata)
    print(f"wrote {ogmid} ({len(ogdata)} bytes)")

    # 外部歌词改选旋律轨后，和弦检测同步排除人声（v1.186 回归闸门）
    lcmid = os.path.join(here, "lyric_chord.mid")
    with open(lcmid, "wb") as f:
        lcdata = build_lyric_chord()
        f.write(lcdata)
    print(f"wrote {lcmid} ({len(lcdata)} bytes)")
    lclrc = os.path.join(here, "lyric_chord.lrc")
    with open(lclrc, "w", encoding="utf-8") as f:
        f.write(LYRIC_CHORD_LRC)
    print(f"wrote {lclrc}")

    # 量化合并音头后的歌词体检（v1.187.0）
    qlmid = os.path.join(here, "quant_lyric.mid")
    with open(qlmid, "wb") as f:
        qldata = build_quant_lyric()
        f.write(qldata)
    print(f"wrote {qlmid} ({len(qldata)} bytes)")
    qllrc = os.path.join(here, "quant_lyric.lrc")
    with open(qllrc, "w", encoding="utf-8") as f:
        f.write(QUANT_LYRIC_LRC)
    print(f"wrote {qllrc}")

    # format 2（多个独立序列）素材
    f2mid = os.path.join(here, "format2.mid")
    with open(f2mid, "wb") as f:
        f2data = build_format2()
        f.write(f2data)
    print(f"wrote {f2mid} ({len(f2data)} bytes)")

    # 复音触后（0xA0）素材
    atmid = os.path.join(here, "aftertouch.mid")
    with open(atmid, "wb") as f:
        atdata = build_aftertouch()
        f.write(atdata)
    print(f"wrote {atmid} ({len(atdata)} bytes)")

    # 同音重触发素材
    rtmid = os.path.join(here, "retrigger.mid")
    with open(rtmid, "wb") as f:
        rtdata = build_retrigger()
        f.write(rtdata)
    print(f"wrote {rtmid} ({len(rtdata)} bytes)")

    # 轨尾悬挂音素材
    dgmid = os.path.join(here, "dangling.mid")
    with open(dgmid, "wb") as f:
        dgdata = build_dangling()
        f.write(dgdata)
    print(f"wrote {dgmid} ({len(dgdata)} bytes)")

    # 双歌词轨素材
    tlmid = os.path.join(here, "twolyrics.mid")
    with open(tlmid, "wb") as f:
        tldata = build_twolyrics()
        f.write(tldata)
    print(f"wrote {tlmid} ({len(tldata)} bytes)")

    # RPN 弯音范围素材（按通道隔离 / 中途改范围 / 跨轨设定 / 修正后越界）
    for name, builder in (
        ("bendrange_channels", build_bendrange_channels),
        ("bendrange_timeline", build_bendrange_timeline),
        ("bendrange_crosstrack", build_bendrange_crosstrack),
        ("bend_octave", build_bend_octave),
        ("vlq3byte", build_vlq3byte),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 控制器语义素材（CC64 / CC123 / CC7）
    for name, builder in (
        ("pedal", build_pedal),
        ("allnotesoff", build_allnotesoff),
        ("cc7volume", build_cc7volume),
        ("pedal_channels", build_pedal_channels),
        ("pedal_hysteresis", build_pedal_hysteresis),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # running status 生命周期素材（meta / SysEx / 实时消息 / 规范基线）
    for name, builder in (
        ("running_meta", build_running_meta),
        ("running_sysex", build_running_sysex),
        ("running_realtime", build_running_realtime),
        ("running_standard", build_running_standard),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # MIDI Port / Channel Prefix 素材（端口隔离 / 弯音范围 / 前缀 / 两份基线）
    for name, builder in (
        ("port_pedal", build_port_pedal),
        ("port_bend", build_port_bend),
        ("port_prefix", build_port_prefix),
        ("port_prefix_base", build_port_prefix_base),
        ("port_standard", build_port_standard),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # SysEx 鼓模式素材（GS/XG 指定鼓通道 / 三种 Reset / 端口隔离 / 零回归）
    for name, builder in (
        ("sysex_gs_drum", build_sysex_gs_drum),
        ("sysex_xg_drum", build_sysex_xg_drum),
        ("sysex_gs_normal", build_sysex_gs_normal),
        ("sysex_gs_reset", build_sysex_gs_reset),
        ("sysex_gm_reset", build_sysex_gm_reset),
        ("sysex_xg_reset", build_sysex_xg_reset),
        ("sysex_conductor", build_sysex_conductor),
        ("sysex_ch9_normal", build_sysex_ch9_normal),
        ("sysex_ch9_drum", build_sysex_ch9_drum),
        ("sysex_unknown", build_sysex_unknown),
        ("sysex_port_drum", build_sysex_port_drum),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # Bank Select / Program Change 素材（XG 鼓组 / 时间轴 / 端口 / 零回归对照）
    for name, builder in (
        ("bank_xg_drum", build_bank_xg_drum),
        ("bank_normal", build_bank_normal),
        ("bank_switch_back", build_bank_switch_back),
        ("bank_conductor", build_bank_conductor),
        ("bank_port", build_bank_port),
        ("bank_reset", build_bank_reset),
        ("bank_ch9_plain", build_bank_ch9_plain),
        ("bank_no_program", build_bank_no_program),
        ("program_timeline", build_program_timeline),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # --list-tracks 诊断一致性素材（中途换音色 + XG 鼓组同曲）
    for name, builder in (
        ("diag_consistency", build_diag_consistency),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 截断 / 损坏文件：解析必须停在 buffer 末尾，不产生幻影音符
    for name, builder in (
        ("truncated", build_truncated),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # CC66 持音踏板：踩下瞬间正按着的键被保持，之后新弹的音不受影响
    for name, builder in (
        ("sostenuto", build_sostenuto),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # CC11 渐强渐弱按通道归属：伴奏的 cresc. 不能印到旋律谱上
    for name, builder in (
        ("dyn_channels", build_dyn_channels),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # CC67 软踏板：只改 velocity，不改时值，也不动 CC11 / CC7 力度表
    for name, builder in (
        ("soft_pedal", build_soft_pedal),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # SMF chunk 边界：私有扩展块 + 长度字段失准，不再整份报废
    for name, builder in (
        ("chunk_resync", build_chunk_resync),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 通道级 wedge：两条独立轨各写自己的渐强渐弱，全局段落名只写一次
    for name, builder in (
        ("wedge_tracks", build_wedge_tracks),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 长度字段越过文件末尾、后续轨仍完整：按锚点重同步，不再误报截断
    for name, builder in (
        ("oversized_len", build_oversized_len),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 同轨三声部：MusicXML 按 <voice> 各写自己的力度与渐变
    for name, builder in (
        ("voice_trio", build_voice_trio),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # --track / 网页段落选择素材（演奏事件隔离 + 全局设定保留）
    for name, builder in (
        ("track_pedal", build_track_pedal),
        ("track_rpn_setup", build_track_rpn_setup),
        ("track_conductor", build_track_conductor),
        ("track_leak", build_track_leak),
        ("track_leak_base", build_track_leak_base),
        ("track_empty", build_track_empty),
        ("track_fmt2", build_track_fmt2),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")
    # 键盘大谱表：宽音域钢琴轨排成上下两行谱（高音 + 低音谱号）
    for name, builder in (
        ("grand_staff", build_grand_staff),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 结构守卫压力样本：三连音 / 和弦 / backup / 变拍号 / 跨小节长音
    for name, builder in (
        ("xml_structure", build_xml_structure),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 大谱表换谱表：方向记号的 <staff> 按小节 / 拍位跟随实际音符
    for name, builder in (
        ("staff_switch", build_staff_switch),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 大谱表跨谱表渐强楔形：同一条 wedge 起止必须落同一谱表
    for name, builder in (
        ("grand_staff_wedge", build_grand_staff_wedge),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 大谱表两行歌词：两行各自 row 0 起排，不互相挤压（#135）
    for name, builder in (
        ("grand_lyric", build_grand_lyric),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 密集双声部歌词：右移后复检已占区间，不再叠字（#136）
    for name, builder in (
        ("dense_lyric", build_dense_lyric),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 小节中途变速：多个阶跃各带 <offset>，不再被吸附到小节开头
    for name, builder in (
        ("midtempo", build_midtempo),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 小节中途换力度档：每处换档各带 <offset>，不再被推迟到下一小节
    for name, builder in (
        ("dyn_step", build_dyn_step),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 移调素材：降号调 (1=Bb) 起步、中途转到升号调 (1=D)，锁住 --transpose
    # 把 MIDI 调号一起平移（只移音不移调号会让唱名与调号分叉）
    for name, builder in (
        ("transpose_key", build_transpose_key),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 门限因子按声部估：左手连奏链不再把右手的门限锁死在 1.0
    for name, builder in (
        ("poly_gate", build_poly_gate),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 复调轨按声部补空档：左手全音符不再挡住右手补整拍
    for name, builder in (
        ("poly_gap", build_poly_gap),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 门限衰减的空档并进前一个音：4/4 一小节不再只剩 3 拍
    for name, builder in (
        ("gate_gap", build_gate_gap),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 时值折算不许把小节撑过拍号（3.75 拍记成 4 拍），倚音也不许吞掉
    # 它前面的休止
    for name, builder in (
        ("overfull", build_overfull),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 不规则休止间隙：MusicXML 拆成标准时值之和、文本谱拍数守恒
    for name, builder in (
        ("rest_split", build_rest_split),
        ("rest_midbar", build_rest_midbar),
        ("html_dots", build_html_dots),
        ("html_rests", build_html_rests),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")


    # 连梁压力样本：十六分音符的二级梁 / continue / 6/8 三音连梁
    for name, builder in (
        ("beam_levels", build_beam_levels),
        ("beam_hooks", build_beam_hooks),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 段落名截断落在 UTF-8 字符边界上：三端都不许出现非法字节
    for name, builder in (
        ("utf8_marker", build_utf8_marker),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = builder()
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # 旧编码 MIDI：三端都不许出现非法 UTF-8 / U+FFFD
    for name, spec in (
        ("legacy_gbk", LEGACY_GBK),
        ("legacy_sjis", LEGACY_SJIS),
        ("legacy_utf8", LEGACY_UTF8),
    ):
        path = os.path.join(here, name + ".mid")
        with open(path, "wb") as f:
            blob = build_legacy_encoding(spec)
            f.write(blob)
        print(f"wrote {path} ({len(blob)} bytes)")

    # v1.84.0：GBK 扩展区生僻字（镕喆堃淼鑫）
    gext = os.path.join(here, "gbk_ext.mid")
    with open(gext, "wb") as f:
        gdata = build_gbk_ext()
        f.write(gdata)
    print(f"wrote {gext} ({len(gdata)} bytes)")

    # v1.85.0：坏 delta-time 造成的巨额 tick（时间轴跨度保护）
    hmid = os.path.join(here, "huge_delta.mid")
    with open(hmid, "wb") as f:
        hdata = build_huge_delta()
        f.write(hdata)
    print(f"wrote {hmid} ({len(hdata)} bytes)")

    # v1.86.0：越界的非音符事件（点事件也必须过时间轴闸）
    smid = os.path.join(here, "stray_events.mid")
    with open(smid, "wb") as f:
        sdata = build_stray_events()
        f.write(sdata)
    print(f"wrote {smid} ({len(sdata)} bytes)")

    # v1.87.0：解析期消费的事件（踏板 / SysEx / FF21 / CC7 / Bank）
    for name, builder in (("stray_pedal.mid", build_stray_pedal),
                          ("stray_diag.mid", build_stray_diag)):
        path = os.path.join(here, name)
        with open(path, "wb") as f:
            data = builder()
            f.write(data)
        print(f"wrote {path} ({len(data)} bytes)")

    # v1.88.0：时间轴护栏收口（合法极晚长音 / 空谱点事件）
    lpath = os.path.join(here, "late_note.mid")
    with open(lpath, "wb") as f:
        data = build_late_note()
        f.write(data)
    print(f"wrote {lpath} ({len(data)} bytes)")

    # edge/ 放的是「不参与全量守卫常规谱面假设」的边界素材：
    #   * stray_lead.mid 是空谱，CLI 返回 3、不产出谱面文件，10 个全量守卫
    #     按「每份 .mid 必须能渲染三端」遍历顶层，放顶层会让其中 8 个炸；
    #   * short_meter.mid 的 1/16 首小节是空的，输出层跳过它、文本谱第 1
    #     行直接打 [4/4] 标签，而拍数守卫按页眉认定第 1 小节应是 0.25 拍。
    # 两者都由冒烟、WASM 冒烟与 C++ 单测直接读子目录守护，强度不打折；
    # edge/ 仍受 CI 的 git status 零 diff 检查。
    edge = os.path.join(here, "edge")
    os.makedirs(edge, exist_ok=True)
    for name, builder in (("stray_lead.mid", build_stray_lead),
                          ("short_meter.mid", build_short_meter)):
        epath = os.path.join(edge, name)
        with open(epath, "wb") as f:
            data = builder()
            f.write(data)
        print(f"wrote {epath} ({len(data)} bytes)")

    # v1.89.0：离谱拍号放大（顶层，10 个全量守卫照常覆盖）
    apath = os.path.join(here, "absurd_meter.mid")
    with open(apath, "wb") as f:
        data = build_absurd_meter()
        f.write(data)
    print(f"wrote {apath} ({len(data)} bytes)")

    # v1.90.0：HTML 页眉转义（顶层，10 个全量守卫照常覆盖）
    ipath = os.path.join(here, "html_meta_inject.mid")
    with open(ipath, "wb") as f:
        data = build_html_meta_inject()
        f.write(data)
    print(f"wrote {ipath} ({len(data)} bytes)")

    # v1.122.0：轨名里的控制字符（终端转义注入 / 诊断表被换行撕开）
    hpath = os.path.join(here, "hostile_name.mid")
    with open(hpath, "wb") as f:
        hdata = build_hostile_name()
        f.write(hdata)
    print(f"wrote {hpath} ({len(hdata)} bytes)")

    # v1.134.0：拍号落在小节中途（截短小节必须标 implicit）
    mmpath = os.path.join(here, "midbar_meter.mid")
    with open(mmpath, "wb") as f:
        mmdata = build_midbar_meter()
        f.write(mmdata)
    print(f"wrote {mmpath} ({len(mmdata)} bytes)")

def build_utf8_marker() -> bytes:
    """段落名截断必须落在 UTF-8 字符边界上（v1.79.0）。

    三个 0x06 marker 放在 4/4 的 6 小节里（division=480，第 1/3/5 小节开头）：
        第 1 小节  19 个汉字  57 字节 —— 旧版按字节切 40，只剩 13 个字 + 半个字
        第 3 小节  50 个汉字 150 字节 —— 截到 40 个字符（不是 40 字节）
        第 5 小节  45 个 ASCII 字符   —— 截到 40 个字符，与旧版一致

    旧写法 `text.substr(0, 40)` 是**按字节**下刀，40 不是 3 的倍数，最后一个汉字
    被劈成半截，剩下的孤立续字节（0x80..0xBF）让整份 HTML / MusicXML 变成非法
    UTF-8。XML 更致命：解析器在第一个非法字节就报错，MuseScore 会拒绝打开整份
    谱面，而不是只丢一个段落名。三份输出（文本谱 / HTML / MusicXML）都必须能
    严格 UTF-8 解码，且第 1 小节那个 19 字段落名必须**一个字都不少**。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 500000us -> 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    t1.add(0, meta(0x06, MARK_SHORT_CN.encode("utf-8")))
    t1.add(4 * DIV, meta(0x06, MARK_LONG_CN.encode("utf-8")))
    t1.add(8 * DIV, meta(0x06, MARK_LONG_ASCII.encode("utf-8")))
    # 24 个四分音符铺满 6 小节，末音收在小节线上（不会被误判成弱起）
    for i in range(24):
        t1.note(0, [60, 62, 64, 65, 67, 69][i % 6], 88, i * 480, 480)

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_gbk_ext() -> bytes:
    """v1.84.0：GBK 扩展区生僻字（镕喆堃淼鑫）正确解码。

    轨名 / 段落名 / 逐音歌词里放进 GBK 扩展区生僻字，三端都必须解成正确的
    UTF-8（不再整对折叠成 Latin-1 乱码）。这些字的字节落在常用区之外：
        镕 E9 46 / 喆 86 B4 / 堃 88 D2 / 淼 ED B5 / 鑫 F6 CE
    其中 淼/鑫 在 GBK 常用区（lead/trail 都在 0xA1..0xFE），其余在扩展区
    （lead 0x81..0xA0 或 trail 不在 0xA1..0xFE）。
    """
    chars = "镕喆堃淼鑫"
    name = ("主旋律 " + chars).encode("gbk")
    mark = (chars + "五声").encode("gbk")
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    t1 = Track()
    t1.add(0, meta(0x03, name))
    t1.add(0, meta(0x06, mark))
    t1.program(0, 0, 0)
    for i, c in enumerate(chars):
        t1.add(i * DIV, meta(0x05, c.encode("gbk")))
        t1.note(0, 60 + i, 88, i * DIV, DIV - 10)
    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()


def build_legacy_encoding(spec) -> bytes:
    """旧编码 MIDI：轨名 / 段落名 / 歌词全是裸字节，没有编码声明。

    legacy_gbk.mid  : GBK（老中文 MIDI 最常见）
    legacy_sjis.mid : Shift-JIS（老日文 MIDI）
    legacy_utf8.mid : 与 legacy_gbk 内容完全相同、只是文本用 UTF-8，
                      作为「解码后应当逐字节一致」的对照基准。
    """
    name, mark, syl, codec = spec
    enc = lambda text: text.encode(codec)
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    t1 = Track()
    t1.add(0, meta(0x03, enc(name)))
    t1.add(0, meta(0x06, enc(mark)))
    t1.program(0, 0, 0)
    pitches = [60, 62, 64, 65, 67, 69, 71, 72]
    for i in range(8):
        t1.add(i * DIV, meta(0x05, enc(syl[i % len(syl)])))
        t1.note(0, pitches[i], 88, i * DIV, DIV - 10)
    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
    return header + t0.render() + t1.render()

def build_huge_delta() -> bytes:
    """v1.85.0 时间轴跨度保护：坏 delta-time 把 note-on 拉到 3000 万 tick 之外。

    SMF 单条 VLQ delta 的合法上限是 2^28-1（约 2.68 亿 tick），多轨累计还能更大。
    一段坏 delta 把 note-on 与 note-off 拉到两端，就拼出一条「幽灵长音」：旧版
    下游按小节切分、补空小节都是 O(小节数)，一份几百字节的文件也能让 HTML 生成
    卡到十余秒、产出上百 MB，网页版（WASM）整页冻结。

    本素材 4/4、division=480：
      * 第 1 小节 4 个四分音符 —— 正常音，截断后应保留；
      * 第 2 小节之后一条 delta = 3000 万 tick 的坏跳变，note-on 落在 3000 万
        tick（约 15625 小节，远超 512 小节上限），其 note-off 再 +480。
    新版在解析末尾按「512 小节」截断：越界幽灵音丢弃、页眉提示
    「时间轴跨度异常」，剩余 4 个正常音照常出谱，且 HTML 体积有界。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调
    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    for i, b in enumerate((0, 480, 960, 1440)):
        t1.note(0, 60 + i, 90, b, 480)
    # 坏 delta：note-on 落在 3000 万 tick（单条 VLQ 仍合法，属「合法但荒谬」）
    jump = 30000000
    t1.add(1920 + jump, bytes([0x90, 72, 90]))
    t1.add(1920 + jump + 480, bytes([0x80, 72, 0x40]))
    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_stray_events() -> bytes:
    """v1.86.0：音符全在正常范围，但点事件被坏 delta 推到 3000 万 tick。

    v1.85 的 boundTimeline() 只夹 out.notes，marker / 歌词 / 文本 / CC11 /
    变速 / 变拍号 / 转调 / 弯音 / RPN / 0xC0 这 10 张事件表里的巨额 tick
    原样留着。于是这份「1 小节 4 个音」的谱子被旧版谎报成：

        拍号=4/4 → 3/4(第11小节)
        ♩=120 → 256(第11小节)
        1=C 大调 → 1=D(第11小节)
        声部：Melody·小提琴      （越界 0xC0 的末值污染 channelProgram）
        段落 2 / 力度 1          （越界 marker / CC11 被统计进谱面）

    barIndex 的 8 格外推封顶把 3000 万 tick 伪装成「第 11 小节」，比显示
    真实小节号更容易骗过人。HTML 播放器的 tempo 表也会混入巨额 tick。

    素材结构（4/4、division=480、2 轨）：
      * conductor 轨 tick 0：120BPM / 4/4 / C 大调 / 段落 Intro；
      * melody 轨：4 个四分音符，**故意不写 0xC0**，逼出 channelProgram
        末值回退这条路径；
      * conductor 轨 tick 3000 万（一条坏 delta）：11 类点事件各放一份，
        覆盖 MidiData 里全部 10 张非音符事件表。

    新版按同一个 512 小节上限把这些点事件一并丢弃：页眉回到
    「拍号=4/4 / ♩=120 / 1=C 大调 / 声部：Melody」，并如实提示
    「已丢弃 N 个越界事件」，4 个正常音一个不少。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调
    t0.add(0, meta(0x06, b"Intro"))                    # 界内的正常段落名

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    for i, b in enumerate((0, 480, 960, 1440)):
        t1.note(0, 60 + i, 90, b, 480)

    # 一条合法但荒谬的 delta：3000 万 tick ≈ 15625 小节，远超 512 小节闸。
    far = 30000000
    t0.add(far, meta(0x06, b"Ghost Verse"))            # markers
    t0.add(far, meta(0x01, b"Ghost text"))             # textEvents
    t0.add(far, meta(0x05, "幽".encode("utf-8")))       # midiLyrics
    t0.add(far, meta(0x51, bytes([0x03, 0x93, 0x87])))  # tempoChanges -> 256 BPM
    t0.add(far, meta(0x58, bytes([3, 2, 24, 8])))       # timeSigChanges -> 3/4
    t0.add(far, meta(0x59, bytes([2, 0])))              # keySigChanges -> D 大调
    t0.cc(0, 11, 100, far)                             # dynamics（CC11 -> ff）
    t0.cc(0, 64, 127, far)                             # 踏板（解析期消费，不留存）
    t0.bend(0, 16383, far)                             # pitchBends
    t0.bend_range(0, 12, far)                          # bendRanges（RPN 四个 CC）
    t0.cc(0, 0, 0, far)                                # programTimeline（Bank MSB）
    t0.program(0, 40, far)                             # programTimeline + channelProgram 末值

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_stray_pedal() -> bytes:
    """v1.87.0：巨额 tick 上的「抬踏板」把 1 小节补成幽灵长音。

    CC64 在 tick 0 踩下、在 3000 万 tick 抬起。applyControllerSemantics()
    跑在 boundTimeline() 之前，buildPedalRanges() 会把这一对配成横跨
    15625 小节的区间，4 个四分音符全被补长到世界尽头；boundTimeline()
    事后再夹只能夹到 256 小节，HTML 仍要铺 256 个空小节（约 615 KB），
    页眉还谎报「已截断 4 个越界音符」「弱起 3 拍」。

    新版在语义消费之前就把越界的抬起丢掉：踩下按「到曲尾没抬」收束到
    最后一个音符的结尾，谱面仍是 1 小节 4 个音，HTML 约 12 KB。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调
    t0.cc(0, 64, 127, 0)                              # 界内真实踩下
    far = 30000000
    t0.cc(0, 64, 0, far)                               # 坏 delta 把抬起推到世界尽头

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    for i, b in enumerate((0, 480, 960, 1440)):
        t1.note(0, 60 + i, 90, b, 480)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_stray_diag() -> bytes:
    """v1.87.0：解析期直接 ++ 的诊断计数同样要过时间轴闸。

    v1.86 的 dropStrayEvents() 只清理 out 里的事件表；SysEx 鼓模式、
    FF21 MIDI Port、FF20 通道前缀、CC7 与 CC0/CC32 却在解析循环里就被
    消费掉，只留下一个 int 计数器或 parseBuffer 的局部 vector。把她们
    全推到 3000 万 tick，旧版页眉会凭空报出：

        SysEx 鼓模式：1 处 GS/XG 设定，1 条鼓通道
        MIDI Port：1 处声明，共 2 个端口（0～1）
        通道前缀：1 处
        CC7 主音量：补入 1 个力度点
        音色库/音色设定：2 处 Bank Select，1 次 Program Change

    界内还写了一次 0xC0 0（钢琴），越界的 0xC0 40 用于守住
    channelProgram 末值重建：提前过滤 rawProgramEvents 后 programTimeline
    不再「变小」，v1.86 那个按差值重建的分支不触发，得由 boundTimeline()
    末尾补一次，否则声部会被越界处标成小提琴。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)                                # 界内：钢琴
    for i, b in enumerate((0, 480, 960, 1440)):
        t1.note(0, 60 + i, 90, b, 480)

    far = 30000000
    t0.add(far, gs_part_mode(1, 1))                    # 通道 1 设鼓（无音符）
    t0.cc(0, 7, 100, far)                              # CC7 幽灵力度点
    t0.cc(0, 0, 0, far)                                # Bank MSB
    t0.cc(0, 32, 0, far)                               # Bank LSB
    t0.program(0, 40, far)                             # 越界换成小提琴
    t0.add(far, meta(0x20, bytes([3])))                # Channel Prefix
    t0.add(far, meta(0x21, bytes([1])))                # MIDI Port（放最后，不改前面事件的端口）

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_late_note() -> bytes:
    """v1.88.0：一个「完全合法」的极晚长音不再让三端铺出 6000 个空小节。

    delta-time 是单条 VLQ 就能表示的 5900 小节，既不是坏 delta 也不是
    损坏文件。v1.87 的时间轴上限是 6000 小节，于是这个音被当作本曲内容
    保留（时值夹到 256 小节）；barGridOf() 按 songEnd 逐小节铺边界表，
    HTML 立刻涨到 2.46 MB / XML 888 KB，网页版跟着卡。而且旧版
    timelineClamped 对同一个音加两次，页眉写「已截断 2 个越界音符」。

    新版把上限收到 512 小节：极晚音整条丢弃、如实提示「已截断 1 个」，
    4 个界内四分音符照常出谱（HTML 约 11 KB）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    for i, b in enumerate((0, 480, 960, 1440)):
        t1.note(0, 60 + i, 90, b, 480)

    late = 5900 * BAR                                  # 旧 6000 小节闸之内
    t1.note(0, 72, 90, late, 400 * BAR)                # 合法 VLQ，无畸形 delta

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_stray_lead() -> bytes:
    """v1.88.0：空谱文件的点事件同样要过时间轴闸。

    整份文件一个音符都没有，只有 conductor 设定与落在 3000 万 tick 的
    歌词 / marker / CC11 / 0xC0。空谱会在 main.cpp 里 return 3 不出谱，
    但 --list-tracks 在 return 3 之前执行，读的正是 out.midiLyrics 等表。
    旧版 boundTimeline() 一见 notes.empty() 就整函数早退，于是
    --list-tracks 凭空报出「歌词 1 字」；新版点事件照常清理，只留下
    界内那条 Intro 段落。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    t0.add(0, meta(0x06, b"Intro"))                    # 界内 marker，不许误丢

    far = 30000000
    t0.add(far, meta(0x05, b"A"))                      # 越界歌词 -> 幽灵「歌词 1 字」
    t0.add(far, meta(0x06, b"Ghost"))                  # 越界 marker
    t0.cc(0, 11, 100, far)                            # 越界 CC11 力度点
    t0.program(0, 40, far)                            # 越界换音色

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))                    # 只有轨名，没有音符

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_short_meter() -> bytes:
    """v1.89.0：曲首短拍号不再把正常 4/4 长曲砍掉一半。

    delta-time 与 0x58 都完全合法：第 1 小节标 1/16，第 2 小节起回到 4/4，
    后面是 40 小节共 160 个四分音符。v1.88 的 timelineCap() 用曲首拍号算
    「512 小节」，1/16 下只有 61440 tick（32 个 4/4 小节），于是后面 8 小节
    32 个正常音符被整条丢弃，页眉还谎报「疑似损坏的 delta-time」。
    新版按 4/4 基准小节算 cap，160 个音一个不少。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([1, 4, 24, 8])))        # 1/16，合法的短拍号
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调
    t0.add(120, meta(0x58, bytes([4, 2, 24, 8])))      # 第 2 小节起 4/4

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    for b in range(40):
        for i, p in enumerate((60, 62, 64, 65)):
            # 从 120 tick（4/4 段起点）起唱：1/16 首小节留空，避免把一个
            # 四分音符切成短附点，撞上 HTML 附点渲染的既有几何取舍。
            t1.note(0, p, 90, 120 + b * BAR + i * DIV, DIV)  # 40 小节 × 4 个四分音符

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_absurd_meter() -> bytes:
    """v1.89.0：离谱拍号不再让网页端铺出 49 MB 谱面。

    0x58 的分子/分母指数各占 1 字节，坏文件能写出 255/1 与 1/256 这种
    音乐上不存在的拍号。旧版：曲首 255/1 把 barLen 撑到 489600 tick
    （每小节铺 15 列）、cap 拉到 2.5 亿 tick；再变 1/256 后每 8 tick 铺
    一小节，撞上 20000 上限 → HTML 49.5 MB / XML 5.35 MB / 4.19s。
    全部事件都是合法 VLQ，不是畸形 delta。

    新版：两条离谱拍号都不进 timeSigChanges（回退 4/4），cap 固定按
    4/4 基准小节算，长音夹到 256 小节 → 255 小节、约 211 KB。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([255, 0, 24, 8])))      # 255/1
    t0.add(0, meta(0x59, bytes([0, 0])))
    t0.add(489600, meta(0x58, bytes([1, 8, 24, 8])))   # 1/256

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    for i, p in enumerate((60, 62, 64, 65)):
        t1.note(0, p, 90, i * DIV, DIV)                # 界内 4 个正常音
    t1.note(0, 72, 90, 0, 250000000)                  # 合法 VLQ 的极长音

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_html_meta_inject() -> bytes:
    """v1.90.0：合法的 0x03 轨名不能再往 HTML 页眉注入可执行脚本。

    MIDI 的 track name / marker / text / lyric 都是文件内容，不是可信
    字面量。旧版 html_writer.cpp 的页眉 meta 行只给 keys.summary() 单独
    转义，其余片段（partSummary / trackLabel / lyricLabel / expr.summary）
    全裸拼进 <div class="meta">：把轨名写成 <script>alert(1)</script>
    就能让生成的 HTML 多出一个可执行 <script>（Pages 在线版直接受影响）；
    轨名里的 A&B、<C> 还会把页眉文字吞掉一段。谱面主体（<h1> / <h3> /
    <span class='section'> / <span class='lyric'>）本来就有 htmlEscape，
    只有页眉这一行漏了。

    新版逐段转义：页眉与 <h3> 完全一致，文本谱（纯文本）保留原文，
    MusicXML 仍可被严格解析。全部事件合法，谱面是 4/4 八个四分音符。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    t0.add(0, meta(0x06, b"MARK <b>&</b>"))
    t0.add(0, meta(0x01, b"TEXT & <tag>"))

    t1 = Track()
    t1.add(0, meta(0x03, b'<script>alert(1)</script> A&B <C> "Q"'))
    for i, p in enumerate((60, 62, 64, 65, 67, 69, 71, 72)):
        t1.add(i * DIV, meta(0x05, b"LY & <x>"))
        t1.note(0, p, 90, i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_hostile_name() -> bytes:
    """v1.122.0：轨名里的控制字符不再原样打到终端 / 网页。

    0x03 轨名是**文件内容**：MIDI 规范只说它是一串字节，没说必须可见。
    旧版三端各错一处，同一份文件三种口径：
      * 命令行 --list-tracks：`"` 让外层引号配错对，`\\n` 把「一行一轨」
        的诊断表撕成两行，`ESC[31m` 到终端上会真的变红（终端转义注入），
        80 个汉字的名字再把整行撑到 160 列。
      * 文本谱 / HTML 页眉：同样原样带出 ESC 与 0x01（HTML 里不可见，
        但页面源码就是脏了）。
      * MusicXML 早就在丢 C0 —— 只有它是对的。
    新版：文档输出丢控制字符（dropControlChars），诊断输出转成看得见的写法
    并按 40 个字符截断（escapeForTerminal）。两轨各有 4 个四分音符。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, HOSTILE_NAME))
    t1.program(0, 0, 0)
    for i, p in enumerate((60, 62, 64, 65)):
        t1.note(0, p, 90, i * DIV, DIV)

    t2 = Track()
    t2.add(0, meta(0x03, LONG_NAME))
    t2.program(1, 40, 0)          # 小提琴，顺便确认两轨乐器名互不串
    for i, p in enumerate((67, 69, 71, 72)):
        t2.note(1, p, 90, i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV) + t0.render() + t1.render() + t2.render()


def build_midbar_meter() -> bytes:
    """拍号落点不在小节线上（v1.134.0）。

    4/4 起，第 2880 tick 换成 6/8 —— 第 2 小节是 [1920, 3840)，2880 落在
    它第 3 拍，于是这一小节只剩 2 拍（960 tick）。barGridOf() 有意在当前
    小节中间截断，让新拍号从事件 tick 起生效（导出器把拍号写歪很常见），
    文本谱 / HTML 按截短后的小节长排版，三端的小节线因此对齐。

    问题在 MusicXML 这一端：<measure> 里的时值总和（960）对不上它声明的
    拍号（4/4 = 1920），而旧版只给「弱起小节」标 implicit="yes"，这种被
    拍号截断的小节没标 —— 导入器会按 4/4 补两拍休止把小节撑满，MuseScore
    里听到的节奏就和屏幕上的简谱不是一回事。本项目自己的
    tests/check_xml_structure.py（「逐声部时值 == 拍号长度」）也能当场判它
    非法，只是素材库里从来没有这种文件，守卫一直在盲区里。

    小节布局（division=480，末音收在小节线上）：
        第 1 小节  0    ~ 1920  4/4，四个四分音符，铺满
        第 2 小节  1920 ~ 2880  4/4 但只有 2 拍（被 6/8 截断）→ implicit
        第 3 小节  2880 ~ 4320  6/8，三个四分音符
        第 4 小节  4320 ~ 5760  6/8，三个四分音符，收在小节线上
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))    # 500000us -> 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))         # 4/4
    t0.add(2880, meta(0x58, bytes([6, 3, 24, 8])))      # 6/8，落在第 2 小节第 3 拍
    t0.add(0, meta(0x59, bytes([0, 0])))                # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 73, 0)                                # Flute
    for i, p in enumerate((72, 74, 76, 77)):            # 第 1 小节：4/4 铺满
        t1.note(0, p, 90, i * DIV, DIV)
    for i, p in enumerate((79, 81)):                    # 第 2 小节：只有 2 拍
        t1.note(0, p, 90, 1920 + i * DIV, DIV)
    for i, p in enumerate((83, 84, 86)):                # 第 3 小节：6/8
        t1.note(0, p, 90, 2880 + i * DIV, DIV)
    for i, p in enumerate((88, 89, 91)):                # 第 4 小节：6/8
        t1.note(0, p, 90, 4320 + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_octave_extremes() -> bytes:
    """八度点 3/4/5 个：高音侧 bar1-4、低音侧 bar5-8，各留一处中途休止。

    CSS 的 .oct 固定 12px，只够两个点。这份素材要钉住三件事：

      1. 3 个以上点的容器必须撑高（否则点被 flex 压成亚像素薄片，八度记号
         等于被抹掉，读谱的人会把高八度当原八度唱）；
      2. 撑高之后同一行里每一列（含休止符的 0）拿到的是同一个高度，数字仍
         落在同一条基线上；
      3. 高点是 3/4/5 三种档位都出现（96/108/120/127 对应 3/4/5 个点），
         低点是 3/4 个（24/12），两端都不过界——音高 0~11 会写出 MusicXML
         的 <octave>-1</octave>，那是另一个话题，不混进这份素材。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调，do=C4(60)

    t1 = Track()
    t1.add(0, meta(0x03, b"Extremes"))

    def bar(b, pitches):
        """一小节四个四分音符；None 表示这一拍空着（会补成休止列）。"""
        for i, p in enumerate(pitches):
            if p is not None:
                t1.note(0, p, 90, (b * 4 + i) * DIV, DIV)

    bar(0, (96, 100, 103, 108))     # 3 3 3 4 个上点
    bar(1, (115, 120, 127, 120))    # 4 5 5 5 个上点
    bar(2, (108, None, None, None))  # 4 个上点 + 三拍休止
    bar(3, (103, 108, 115, 120))    # 3 4 4 5 个上点
    bar(4, (24, 12, 24, 36))        # 3 4 3 2 个下点
    bar(5, (12, 24, 36, 48))        # 4 3 2 1 个下点
    bar(6, (24, None, None, None))  # 3 个下点 + 三拍休止
    bar(7, (36, 24, 12, 24))        # 2 3 4 3 个下点

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_beam_octave() -> bytes:
    """连减时线（bgrp）要随撑高的八度点下移，不能再停在数字上方。

    两个声部做正反对照，各自形成一拍两个八分的连减时线：

      - HiBeam：音高 120/108/127/115（C 大调下 5/4/5/4 个上点）。v1.149
        把 .oct 撑到 33px，数字随之下移；bgrp 的减时线若还按 CSS 默认
        12px 定位，就会浮到数字上方、画进八度点区——高音区快速乐句读错
        节奏。修复后 bgrp 带 style='--oct-h:33px'，减时线跟着下移。
      - LoBeam：音高 60/64/67/62（0 个上点）。highPx=0，bgrp 不写
        --oct-h，走 CSS 默认 12px，逐字节零回归。

    两轨同拍发声但分属不同声部，各自渲染成独立行，不会并成一列。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调 do=C4(60)

    t1 = Track()
    t1.add(0, meta(0x03, b"HiBeam"))
    for i, p in enumerate([120, 108, 127, 115] * 2):
        t1.note(0, p, 90, i * 240, 240)  # 八分音符首尾相接，一拍两条连线

    t2 = Track()
    t2.add(0, meta(0x03, b"LoBeam"))
    for i, p in enumerate([60, 64, 67, 62] * 2):
        t2.note(0, p, 90, i * 240, 240)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
            + t0.render() + t1.render() + t2.render())


def build_longbar() -> bytes:
    """大拍号（12/4）整小节不切分长音：三端时值记号必须一致。

    HTML 的 durStyleOf() 时值表最大只到 6 拍，旧版把一个 12 拍的长音吸附
    到 6 拍档，只画 5 条延长线；文本谱 durationSuffix() 用 lround(beats)-1
    = 11 条线记 12 拍，MusicXML 用精确 <duration>=5760，三端口径分叉——
    读者在网页上数出的时值只有真实值的一半。v1.152.0 让 HTML 也按
    lround(beats)-1 条延长线输出，三端一致。

    素材：12/4 拍，第一小节一个 12 拍长音（pitch 72），随后两小节各一个
    四分音符作时值基准。另外把 8/4 与 16/4 也各放一小节长音，覆盖表边界
    内外多个档位；三段之间用 0x58 换拍号。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x58, bytes([12, 2, 24, 8])))       # 12/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"LongBar"))
    # 12/4：整小节 12 拍长音
    t1.note(0, 72, 90, 0, 12 * DIV)
    t = 12 * DIV
    # 8/4：换拍号后整小节 8 拍长音
    t0.add(t, meta(0x58, bytes([8, 2, 24, 8])))
    t1.note(0, 74, 90, t, 8 * DIV)
    t += 8 * DIV
    # 16/4：换拍号后整小节 16 拍长音
    t0.add(t, meta(0x58, bytes([16, 2, 24, 8])))
    t1.note(0, 76, 90, t, 16 * DIV)
    t += 16 * DIV
    # 收尾两小节正常四分，作为时值基准
    t1.note(0, 77, 90, t, DIV)
    t1.note(0, 79, 90, t + DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_section_struct() -> bytes:
    """段落名（MIDI 0x06 marker）含文本谱结构字符：| ] [ 与换行。

    '|' 是文本谱的小节线、'[' ']' 是行内标记定界符、换行是行分隔。段落名
    来自文件、可以含这些字符（DAW 里 "Verse|Chorus" 很常见）。修复前文本谱
    把它原样写进 `[Verse|Chorus]`，自检按小节线切开后两段都认不出，于是
    「核对 0 小节却宣布守恒」的假通过，读谱人也会把它当真的小节线。
    四个 marker 分四小节，各覆盖一种结构字符；每小节 4 个四分音符，尾部再
    补一小节让含 marker 的小节不是末小节（末小节按设计不判）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"StructMark"))
    marks = [(0, b"Verse|Chorus"), (4 * DIV, b"Verse]Chorus"),
             (8 * DIV, b"Verse\nChorus"), (12 * DIV, b"[Verse")]
    for tick, name in marks:
        t1.add(tick, meta(0x06, name))
    for i in range(20):                                 # 5 小节 × 4 拍
        t1.note(0, 72 + i % 5, 90, i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_midi_lyric_grace() -> bytes:
    """倚音 + MIDI 内置歌词：第一个字不许挂在倚音上。

    倚音是主音前面的装饰，三个输出层都写成小字上标、不占一列。旧版
    assignMidiLyrics 的音头表没跳过它，第一个字挂到倚音的音头上——谱面里
    那个字谁也印不出来，整句词从这里往后错开一个音，而命令行仍报「全部
    挂上」（分母分子都是 4，看不出问题）。对照 assignLyrics，v1.139.0 起
    那边就有这行过滤，两个入口口径不一致。

    主音必须够长（>= DIV/4）且是倚音的 4 倍以上，gap 落在 [-DIV/8, DIV/16]，
    才被 ExpressionMap 认作倚音——这几个数照它的判定条件摆的。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"GraceLyric"))
    # 单声部、单小节：倚音 10 tick 起手，主音依次从 10 / 490 / 970 开始。
    # 不用「倚音夹在小节中间」那种写法——倚音紧贴主音，前一个音就必然在
    # 非网格处收尾，量化会把尾巴拉长到与倚音重叠、拆出复调来，反而把要验
    # 的歌词错位淹掉。小节只有一个，按设计是「末小节」不参与拍数核对，
    # 本素材只负责歌词落位。
    t1.note(0, 60, 90, 0, 10)                          # 倚音（小字上标，不占列）
    t1.note(0, 64, 90, 10, DIV)                        # 3
    t1.note(0, 67, 90, 490, DIV)                       # 5
    t1.note(0, 69, 90, 970, DIV)                       # 6
    # 第一个字故意落在倚音的 tick 上——DAW 导出的卡拉 OK 轨就是这样：字跟着
    # 「发声那一刻」，而那一下正好是倚音。
    for tick, word in [(0, "春"), (490, "秋"), (970, "冬")]:
        t1.add(tick, meta(0x05, word.encode("utf-8")))

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_odd_meter() -> bytes:
    """奇数拍号 + 切分音：时值表装不下的档位不许被吸走半拍。

    5/16 一拍半的小节（1.25 拍）、7/16（1.75 拍）、9/8（4.5 拍）各三小节，
    每小节整小节只有一个音；最后两小节 4/4 放 1.25 + 0.75 + 1.75 + 0.25
    的切分。这五个时值单一符号都写不出来（1.25 不是 2^k×{1,1.5,1.75}，
    2.5 / 4.5 超出延长线能加的整拍数），旧版量化时把它们吸成
    1 / 1.5 / 2 / 4 拍，谱面每小节凭空少 0.25~0.5 拍，`--verify` 只能
    报「拍数不守恒」——自检说了真话，但谱子是错的。

    v1.155.0 起量化保住原值，三端按可记谱档位拆段：文本 `1 -=` / `1. -=` /
    `1 - _` / `1 - - _` / `1 - - - _`，HTML 同形的续列，MusicXML `<tie>`
    连起来的 quarter+16th / whole+eighth。段相加必须回到原时值。

    变拍号边界的小节按设计不参与拍数核对，所以每种拍号写三小节，
    中间那节是可判的。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    # 每段：(分子, 分母, 小节 tick, 段首 tick, 音高列表)
    segs = [
        (5, 16, DIV * 5 // 4, 0,      [60, 62, 64]),
        (7, 16, DIV * 7 // 4, DIV * 15 // 4, [65, 67, 69]),
        (9, 8, DIV * 9 // 2, DIV * 9,  [72, 71, 69]),
    ]
    t1 = Track()
    t1.add(0, meta(0x03, b"OddMeter"))
    for num, den, bar, base, pitches in segs:
        t1.add(base, meta(0x58, bytes([num, {8: 3, 16: 4}[den], 24, 8])))
        for i, p in enumerate(pitches):
            t1.note(0, p, 90, base + i * bar, bar)

    # 4/4 切分：1.25 + 0.75 + 1.75 + 0.25 = 4 拍，两小节
    split_base = DIV * 9 + DIV * 9 // 2 * 3
    t1.add(split_base, meta(0x58, bytes([4, 2, 24, 8])))
    for bar in range(2):
        b = split_base + bar * DIV * 4
        t1.note(0, 60 + bar, 90, b, DIV * 5 // 4)
        t1.note(0, 62 + bar, 90, b + DIV * 5 // 4, DIV * 3 // 4)
        t1.note(0, 64 + bar, 90, b + DIV * 2, DIV * 7 // 4)
        t1.note(0, 65 + bar, 90, b + DIV * 2 + DIV * 7 // 4, DIV // 4)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_offgrid_rest() -> bytes:
    """晚进声部：第 2 小节 3.708 拍（1780 tick）才进来。

    4/4、division=480，第 1 小节整小节空，第 3 小节八个八分收在小节线上
    （免得被弱起判定当成煞尾）。第 2 小节那 1780 tick 的休止在时值表里没有
    对应档位：旧版按最近档印成 `0 - - -`（4 拍），这一小节读出 4.25 拍，
    后面的音头整体被推后一位。简谱最小只记到 1/8 拍，余下不足 1/8 拍的部分
    印不出来——修好之后这一小节印 3.875 拍，`--verify` 把它记成「只能近似
    记谱」并给出原因，而不是把整份文件判成缺陷（v1.158.0）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"LateEntry"))
    t1.note(0, 60, 90, DIV * 4 + 1780, 140)            # 3.708 拍才进声部
    for i, p in enumerate([62, 64, 65, 67, 69, 71, 72, 74]):
        t1.note(0, p, 90, DIV * 8 + i * 240, 240)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_rest_hole_nextbar() -> bytes:
    """跨小节休止的洞留在产生它的那一小节（v1.159.0）。

    3/2、division=120、两个音（D5 约 1 拍、C#5 约 0.8 拍，音头压着
    4103 tick 这种远离 1/8 拍网格的位置）：音头之间的 720 tick 空档按
    最近档印不满，余下的洞旧版漏给**下一小节**吸收——下一小节的音头
    补偿让它凭空多印一截，末小节多出一列 `-%%`，两头小节都不守恒。修为
    洞记在产生它的段所属小节后，洞只压短本小节，`--verify` 如实报
    「只能近似记谱」。字节流是缩基器（最小化复现）的产物：两条轨各写了
    两个 FF 2F 结尾、第二个音的 note-off 落在第一个 FF 2F 之后——生成器
    逐字节复刻这份结构，保证与仓库里的素材一致。
    """
    conductor = (
        b"\x00\xff\x03\x09Conductor"
        b"\x00\xff\x51\x03\x0a\x37\xef"       # 668911us/beat -> 印作 ♩=90
        b"\x00\xff\x58\x04\x03\x01\x18\x08"   # 3/2
        b"\x00\xff\x59\x02\x04\x00"             # E 大调
        b"\x00\xff\x2f\x00"                       # 缩基器留下的第一个结尾
        b"\x00\xff\x2f\x00"
    )
    mel = (
        b"\x00\xc0\x46"                            # 大管
        b"\x00\xff\x03\x04Mel0"
        b"\xa0\x07\x90\x4a\x5a"                  # +4103 tick: D5 on (vel 90)
        b"\x78\x80\x4a\x00"                       # +120 tick: off
        b"\x85\x50\x90\x49\x5a"                  # +720 tick: C#5 on (vel 90)
        b"\x61\xff\x2f\x00"                       # +97 tick: 缩基器留下的第一个结尾
        b"\x00\x80\x49\x00"                       # off
        b"\x00\xff\x2f\x00"
    )
    return (b"MThd" + struct.pack(">IHHH", 6, 1, 2, 120)
            + b"MTrk" + struct.pack(">I", len(conductor)) + conductor
            + b"MTrk" + struct.pack(">I", len(mel)) + mel)


def build_triplet_quarter() -> bytes:
    """四分三连音 + 1.25 拍切分同处一小节。

    四分三连音每个占 2/3 拍（320 tick @DIV=480）。旧版的三连音判据只认
    1/3 体系，这组音落不进任何一项，被当成附点八分记出去：一小节四拍印成
    4.25 拍，`--verify` 报「印出 4.25 拍 / 拍号应 4 拍」。

    第 1 小节：3×320（两拍）+ 600（1.25 拍）+ 240 + 120 = 4 拍
    第 2 小节：8 个八分，收在小节线上，免得被弱起判定当成煞尾。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"QuarterTriplet"))
    for i, p in enumerate([60, 62, 64]):
        t1.note(0, p, 90, i * 320, 320)
    t1.note(0, 65, 90, 960, DIV * 5 // 4)              # 1.25 拍
    t1.note(0, 67, 90, 960 + DIV * 5 // 4, 240)        # 0.5 拍
    t1.note(0, 69, 90, 960 + DIV * 5 // 4 + 240, 120)  # 0.25 拍
    for i, p in enumerate([60, 62, 64, 65, 67, 69, 71, 72]):
        t1.note(0, p, 90, DIV * 4 + i * 240, 240)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_meter_offset() -> bytes:
    """0x58 写在小节线前 1 tick：拍号必须吸附到小节线。

    3839 而不是 3840——导出器写早一个 tick 极常见。旧版照单全收，把第 2 小节
    截成 1919 tick 的半小节，后面每一小节都从 3839 起算；跨在那 1 tick 上的
    音符被量化器拆出「整段 + 40 tick 残片」，文本谱打出 `-%%`，
    `--verify` 报「印出 1.125 拍 / 拍号应 1.25 拍」。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"MeterOffset"))
    for i, p in enumerate([60, 62, 64, 65]):
        t1.note(0, p, 90, i * DIV, DIV)
    t1.note(0, 67, 90, DIV * 4, DIV)
    # 5/16 写在 3839（差 1 tick 就是第 3 小节线）
    t1.add(DIV * 8 - 1, meta(0x58, bytes([5, 4, 24, 8])))
    for i, p in enumerate([69, 71, 72, 74, 76]):
        t1.note(0, p, 90, DIV * 8 + i * DIV * 5 // 4, DIV * 5 // 4)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_triplet_crossbar() -> bytes:
    """连续八分三连音跨小节：每组 3 个音必须各自 3(...) 开合。

    36 个 1/3 拍音（160 tick @DIV=480）连成 12 组，跨 3 小节、写在同一行。
    旧版只用一个 bool inTriplet，整行共用一个巨型 `3(...)`：第 2 行换行后
    丢掉左括号，`--verify` 按行段解析把 12 个音当普通 1 拍音，报
    「印出 12 拍 / 拍号应 4 拍」。修复后每组独立开合，行首总能看到 `3(`。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"C"))
    t0.add(0, meta(0x51, bytes([0x0A, 0x37, 0xEF])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))       # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))              # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Mel"))
    t1.add(0, bytes([0xC0, 0x00]))
    for i in range(36):
        tick = i * 160
        pitch = (0x3C, 0x3D, 0x3E)[i % 3]
        # 直接写 note-off velocity 0x00，与最小化样本逐字节一致
        t1.add(tick, bytes([0x90, pitch, 0x5A]))
        t1.add(tick + 160, bytes([0x80, pitch, 0x00]))

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 2, 480)
            + t0.render() + t1.render())


def build_poly_triplet() -> bytes:
    """同轨复调：副声部长音音头插进三连音音头之间，MusicXML 不能漏标（v1.190）。

    detectTriplets 靠「三音首尾相接」判组。单声部时三颗 160 tick 三连音首尾
    相连，整轨与逐声部检测结果一致；但同轨再叠一个声部、其长音音头恰好落在
    三连音的音头 tick 上时，整轨序列里相邻三音不再首尾相接，MusicXML 过去对
    整轨 ns 检测，第一组就被漏标成附点十六分（type=16th + dot，无
    time-modification），MuseScore 读成附点节奏；文本谱 / HTML 走逐声部
    PartView，各自连续所以一直标对。修复后 MusicXML 也逐声部检测再映射回
    ns 序，三端一致。

    第 1 小节：声部 A 三连音 t=0/160/320，声部 B 长音 t=0/320/640（音头 320
    插进三连音组）；第 3 小节 t=1440 起一组干净三连音作对照。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调

    mel = Track()
    mel.add(0, meta(0x03, b"Vocal"))
    mel.add(0, bytes([0xC0, 0x00]))
    # 声部 A（ch0）：第一组三连音，音头被声部 B 打断
    mel.note(0, 72, 0x5A, 0, 160)
    mel.note(0, 74, 0x5A, 160, 160)
    mel.note(0, 76, 0x5A, 320, 160)
    # 声部 B（ch1）：长音音头 0 / 320 / 640，320 插进上面的三连音组
    mel.note(1, 60, 0x50, 0, 480)
    mel.note(1, 62, 0x50, 320, 480)
    mel.note(1, 64, 0x50, 640, 480)
    # 对照：第 3 小节一组干净三连音（无交错声部）
    mel.note(0, 77, 0x5A, DIV * 3, 160)
    mel.note(0, 79, 0x5A, DIV * 3 + 160, 160)
    mel.note(0, 81, 0x5A, DIV * 3 + 320, 160)

    acc = Track()
    acc.add(0, meta(0x03, b"Piano"))
    acc.add(0, bytes([0xC0, 0x00]))
    for base in (0, DIV * 4):
        for p in (48, 52, 55):
            acc.note(0, p, 0x46, base, DIV * 4)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
            + t0.render() + mel.render() + acc.render())


def build_grace_hole_dev() -> bytes:
    """倚音自身占用的 tick 必须计入 --verify 的期望偏差。

    第 1 小节 4 个整拍 C4；第 2~4 小节每拍一组：30 tick 的 C#4 倚音 +
    30 tick 空隙 + 420 tick 的 D4 主音。倚音满足 detectGraceNotes() 的
    「前短后长、紧贴主音头部」判据，文本谱只印一列 `(#1)2_.`。
    旧版 verifier 对 grace 列只 doRest、不记 c.dur，4 列主音累计被读成
    3 拍，报「印出 3 拍 / 拍号应 4 拍」；修复后补 addDev(c.dur)，归入
    「只能近似记谱」桶，不再误判为程序缺陷。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"C"))
    t0.add(0, meta(0x51, bytes([0x0A, 0x37, 0xEF])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))       # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))              # C 大调

    t1 = Track()
    t1.add(0, meta(0x03, b"Mel"))
    t1.add(0, bytes([0xC0, 0x00]))
    for k in range(4):
        tick = k * 480
        t1.add(tick, bytes([0x90, 0x3C, 0x5A]))
        t1.add(tick + 480, bytes([0x80, 0x3C, 0x00]))
    for k in range(12):
        base = 1920 + k * 480
        t1.add(base,       bytes([0x90, 0x3D, 0x5A]))  # 30 tick 倚音
        t1.add(base + 30,  bytes([0x80, 0x3D, 0x00]))
        t1.add(base + 60,  bytes([0x90, 0x3E, 0x5A]))  # 420 tick 主音
        t1.add(base + 480, bytes([0x80, 0x3E, 0x00]))

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 2, 480)
            + t0.render() + t1.render())


LYRIC_TRACK_LRC = (
    "[00:00.00]春\n[00:00.50]夏\n[00:01.00]秋\n"
    "[00:01.50]冬\n[00:02.00]风\n[00:02.50]雨\n"
)


LYRIC_CHORD_LRC = (
    "[00:00.00]词\n[00:00.50]词\n[00:01.00]词\n"
    "[00:01.50]词\n[00:02.00]词\n[00:02.50]词\n"
)


def build_lyric_chord() -> bytes:
    """外部歌词改选旋律轨后，和弦检测也要排除人声轨（v1.186.0）。

    Acc 24 个 C/E/G 音从第 3 小节才进；Vox 六个 F# 与 LRC 行首对齐；
    Piano 是 C / F / G / C 四个柱式和弦。无歌词时 old 旋律轨是 Acc，
    和弦只受 Vox F# 污染出现 F#dim；贴 LRC 后旋律轨改 Vox，和弦检测
    必须同步排除 Vox，结果变回 C / F。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    acc = Track()
    acc.add(0, meta(0x03, b"Acc"))
    acc.add(0, bytes([0xC0, 0x00]))
    for i in range(24):
        acc.note(0, (60, 64, 67)[i % 3], 80, 4800 + i * 240, 200)

    vox = Track()
    vox.add(0, meta(0x03, b"Vox"))
    vox.add(0, bytes([0xC0, 0x01]))
    for i in range(6):
        vox.note(0, 66, 90, i * DIV, 400)

    piano = Track()
    piano.add(0, meta(0x03, b"Piano"))
    piano.add(0, bytes([0xC0, 0x00]))
    for base, chord in ((0, (60, 64, 67)), (960, (65, 69, 72)),
                        (1920, (55, 59, 62)), (2880, (60, 64, 67))):
        for p in chord:
            piano.note(0, p, 0x50, base, 480)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 4, DIV)
            + t0.render() + acc.render() + vox.render() + piano.render())


QUANT_LYRIC_LRC = "[00:00.00]一二三四五六\n"


def build_quant_lyric() -> bytes:
    """量化会把两个几乎同起的音头并成一个，歌词体检必须跟着变（v1.187.0）。

    Vox 轨六个音头：0 / 240 / 246 / 480 / 720 / 960。246 与 240 只差 6 tick
    （12.5ms，真实录音里两只手同时下键的常见错位），量化网格是 div/24 = 20
    tick，两者一起落到 240 —— 量化后唯一音头从 6 个变 5 个。

    LRC 一行六个字，正好用满未量化的六个音头；量化后第五个字起就没有音头
    可挂了。网页的歌词体检过去只调 applyRenderOptions()、不调 applyQuantize()，
    于是默认开着量化时它按「6 个音头」报「挂上 6 字」，而同页 HTML 只有 5 个。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    vox = Track()
    vox.add(0, meta(0x03, b"Vox"))
    vox.add(0, bytes([0xC0, 0x00]))
    for tick, pitch, dur in ((0, 60, 240), (240, 64, 240), (246, 67, 234),
                             (480, 62, 240), (720, 65, 240), (960, 69, 960)):
        vox.note(0, pitch, 0x5A, tick, dur)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
            + t0.render() + vox.render())


def build_lyric_track() -> bytes:
    """外部 LRC 把和弦词选成人声轨\u3002

    Acc 音符多且出在后面（无歌词对齐），Vox 只六个音
    但音头与 LRC 行首精确对齐\u3002不给歌词时三端都把和弦
    标在 Acc；给 LRC 后 HTML/XML 改标在 Vox，文本谱也必须跟上002
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    acc = Track()
    acc.add(0, meta(0x03, b"Acc"))
    acc.add(0, bytes([0xC0, 0x00]))
    for i in range(24):
        tick = 4800 + i * 240
        acc.note(0, (60, 62, 64, 65, 67, 69)[i % 6], 0x5A, tick, 220)

    vox = Track()
    vox.add(0, meta(0x03, b"Vox"))
    vox.add(0, bytes([0xC0, 0x01]))
    for i, pitch in enumerate((72, 74, 76, 74, 72, 71)):
        vox.note(0, pitch, 0x5A, i * DIV, 440)

    piano = Track()
    piano.add(0, meta(0x03, b"Piano"))
    piano.add(0, bytes([0xC0, 0x00]))
    for base, chord in ((0, (60, 64, 67)),
                        (960, (55, 59, 62)),
                        (1920, (57, 60, 64))):
        for p in chord:
            piano.note(0, p, 0x50, base, 480)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 4, DIV)
            + t0.render() + acc.render() + vox.render() + piano.render())


def build_same_pitch_lyric() -> bytes:
    """同音相邻但各带一个字的两次起音（v1.185.0 回归闸门）。

    第 1 小节头两颗都是 C4，各自带 0x05 内置歌词「甲」「乙」；后六颗把
    两小节填满，避免自动弱起把音头挪位。HTML 早在 v1.138 就不合并带词的
    同音，XML 本就逐音写；文本谱过去没有歌词归属信息，并成一颗长音，
    第二个字在文本侧无处可放。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    vox = Track()
    vox.add(0, meta(0x03, b"Vox"))
    vox.add(0, bytes([0xC0, 0x00]))
    notes = ((60, "甲"), (60, "乙"), (62, "丙"), (64, "丁"),
             (65, "戊"), (67, "己"), (69, "庚"), (71, "辛"))
    for i, (pitch, word) in enumerate(notes):
        tick = i * DIV
        vox.add(tick, meta(0x05, word.encode("utf-8")))
        vox.note(0, pitch, 0x5A, tick, DIV)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
            + t0.render() + vox.render())


def build_grace_bend() -> bytes:
    """倚音带满弯音时谱面音高必须和 XML / 试听一致（v1.185.0）。

    RPN 0 设 ±2 半音，tick 20 把弯音推满；tick 20 的 40 tick D4 被判为
    tick 41 主音 C4 的倚音。弯后倚音是 E4：XML 与试听早写 E4，文本/HTML
    过去印裸 MIDI 音号 D，差一个全音。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Mel"))
    t1.add(0, bytes([0xC0, 0x00]))
    t1.bend_range(0, 2, 0)
    t1.bend(0, 16383, 20)
    t1.note(0, 62, 0x5A, 20, 40)    # D4 倚音
    t1.note(0, 60, 0x5A, 41, 480)   # C4 主音，弯后 D4
    for i, pitch in enumerate((64, 65, 67, 69, 71, 72), start=2):
        t1.note(0, pitch, 0x5A, i * DIV, DIV)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
            + t0.render() + t1.render())


def build_grace_bend_after() -> bytes:
    """倚音结束之后才落下的弯音不属于倚音（v1.213.0 回归闸门）。

    与 build_grace_bend() 只差弯音时刻：这里 tick 65 才推满弯音，而 D4 倚音
    在 tick 20~60 已经放完，C4 主音在 tick 70 才起。旧版拿主音前的窗口
    [70-30, 70] 猜倚音弯音，把 65 那次算进来，三端谱面写 E4（3），而试听
    按倚音自己的区间算仍是 D4（2）——同一份文件耳朵与眼睛差一个全音。
    弯音在 65，主音 70 起，因此主音自己也不弯：这一份同时守住「倚音不借
    主音窗口」和「主音不倒吃倚音前的弯音」。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Mel"))
    t1.add(0, bytes([0xC0, 0x00]))
    t1.bend_range(0, 2, 0)
    t1.bend(0, 16383, 65)           # 倚音放完（60）之后、主音（70）之前
    t1.note(0, 62, 0x5A, 20, 40)    # D4 倚音
    t1.note(0, 60, 0x5A, 70, 480)   # C4 主音，gap = 10 < 1/16 拍
    for i, pitch in enumerate((64, 65, 67, 69, 71, 72), start=2):
        t1.note(0, pitch, 0x5A, i * DIV, DIV)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
            + t0.render() + t1.render())


def build_onset_grace() -> bytes:
    """同 tick 的极短音不是倚音，长音不许被吞掉（v1.194.0 回归闸门）。

    第 1 小节 tick 0 上有两颗音：F4 只有 55 tick（< 1/8 拍，落在倚音判据的
    「前导音极短」里），G4 是 1920 tick 的长音。旧判据只要「前一音极短 +
    后一音够长 + 尾部紧贴」，同 tick 时 gap = -55 也落在容差内，于是 F4 被
    当成 G4 的倚音；而三个输出层遇到倚音是「整组同 tick 音一起跳过」——
    G4 跟着消失，第 1 小节只剩 `0 - - -`（整小节休止），MusicXML 第 1 小节
    一个音都没有，而 --verify 照样报「自检通过、每小节拍数守恒」（休止填满
    小节也是守恒）。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Mel"))
    t1.add(0, bytes([0xC0, 0x00]))
    t1.note(0, 65, 0x5A, 0, 55)      # 极短 F4，与 G4 同一个音头
    t1.note(0, 67, 0x5A, 0, 1920)    # 同 tick 长音 G4（旧版被一起跳过）
    t1.note(0, 69, 0x5A, 1920, 1920)  # A4
    t1.note(0, 71, 0x5A, 3840, 1920)  # B4

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV)
            + t0.render() + t1.render())


# ---------------------------------------------------------------------------
# 段落名（0x06）与「旋律不在第一条轨」的组合（v1.270.0）。
#
# 轨 1 Pad 每小节一个整小节柱式和弦（音符少），轨 2 Vocal 每拍一个八分音符
# （音符多 -> 旋律轨），两个段落名写在 conductor 轨上（DAW 常见写法）。
# 文本谱一直把段落名印在旋律行、伴奏行一个都没有；MusicXML / HTML 旧版按
# 「第一个 part / 第一行谱」落笔，旋律不在第一条轨时就挂到伴奏行——三端
# 不同批，而 130 份素材里每一份的旋律都恰好是第一条轨，判据看不见（#79）。
# 8 小节是为了让打印折行（每行 4 小节）与小节序号能分开核：Intro 在第 1 行、
# Chorus 在第 2 行，位置错一位也能看出来。
# ---------------------------------------------------------------------------
def build_section_part() -> bytes:
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))   # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))        # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))               # C 大调
    t0.add(0, meta(0x06, b"Intro"))
    t0.add(4 * BAR, meta(0x06, b"Chorus"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Pad"))
    t1.program(0, 0, 0)
    for bar in range(8):
        for p in (48, 52, 55):
            t1.note(0, p, 70, bar * BAR, BAR)

    t2 = Track()
    t2.add(0, meta(0x03, b"Vocal"))
    t2.program(1, 54, 0)
    scale = [60, 62, 64, 65, 67, 69, 71, 72]
    for i in range(64):
        t2.note(1, scale[i % 8], 90, i * DIV // 2, DIV // 2)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
            + t0.render() + t1.render() + t2.render())



def build_row_marks() -> bytes:
    """逐行标记素材（v1.271.0）：中段既变拍号又转调，还带一个段落名。

    三种「全局标记」的落点各不相同，本样本把三者放进同一个小节，
    好让判据一次比出差别：

      * 变拍号 4/4 → 3/4（第 5 小节起）——改变「这一行每小节有几拍」，每行都要标；
      * 转调   1=C → 1=D（同一小节）  ——改变「这一行每个数字读作什么」，每行都要标；
      * 段落名 `Chorus`（同一小节）   ——只是「从这里开始是新段落」，整份一次、
        只标旋律行（v1.270.0 的口径）。

    两条发声轨：Pad 每小节一个整小节柱式和弦（音符少，不是旋律），
    Vocal 每拍一个四分音符（音符多，旋律在**第二条轨**——DAW 导出最常见）。
    """
    def bar_start(i):
        return i * BAR if i < 4 else 4 * BAR + (i - 4) * (DIV * 3)

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, bytes([0x07, 0xA1, 0x20])))    # 120 BPM
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))         # 4/4
    t0.add(0, meta(0x59, bytes([0, 0])))                # C 大调
    t0.add(bar_start(4), meta(0x58, bytes([3, 2, 24, 8])))   # 3/4
    t0.add(bar_start(4), meta(0x59, bytes([2, 0])))          # 1=D（两个升号）
    t0.add(bar_start(4), meta(0x06, b"Chorus"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Pad"))
    t1.program(0, 0, 0)
    for i in range(8):
        length = BAR if i < 4 else DIV * 3
        for p in (48, 52, 55):
            t1.note(0, p, 70, bar_start(i), length)

    t2 = Track()
    t2.add(0, meta(0x03, b"Vocal"))
    t2.program(1, 54, 0)
    scale = [60, 62, 64, 65, 67, 69, 71, 72]
    k = 0
    for i in range(8):
        beats = 4 if i < 4 else 3
        for _ in range(beats * 2):      # 每拍两个八分音符：音符数远多于 Pad，
            t2.note(1, scale[k % 8], 90, bar_start(i) + (k % (beats * 2)) * DIV // 2, DIV // 2)
            k += 1

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
            + t0.render() + t1.render() + t2.render())


def build_bar_tempo() -> bytes:
    """同一小节内三次变速的内存样本（v1.272.0）。

    MIDI 的 tempo map 允许一小节内变几次速。第 1 小节（0~1920 tick）里
    120（tick 0）→ 90（tick 480）→ 60（tick 1440），第 4 小节起回 120。
    产品自带 midtempo.mid 就是这个形状，但守卫要能独立造、不依赖素材。
    两条轨：Pad 柱式和弦（伴奏）、Vocal 每拍一音（旋律在第二条轨）。
    """
    def us(bpm):
        return round(60_000_000 / bpm).to_bytes(3, "big")

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, us(120)))
    t0.add(DIV, meta(0x51, us(90)))
    t0.add(3 * DIV, meta(0x51, us(60)))
    t0.add(12 * DIV, meta(0x51, us(120)))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Pad"))
    t1.program(0, 0, 0)
    for bar in range(4):
        for p in (48, 52, 55):
            t1.note(0, p, 70, bar * BAR, BAR)

    t2 = Track()
    t2.add(0, meta(0x03, b"Vocal"))
    t2.program(1, 54, 0)
    for i in range(16):
        t2.note(1, 62 + (i % 4), 90, i * DIV, DIV)

    return (b"MThd" + struct.pack(">IHHH", 6, 1, 3, DIV)
            + t0.render() + t1.render() + t2.render())


def build_tail_marks() -> bytes:
    """末小节之后的记号样本（v1.283.0）。

    只有第 1 小节 4 个四分音符，其余事件全在 tick 1920（第 2 小节线）：
    tempo 90 / 调号 G / 拍号 3/4 / 段落名 Tail / CC11 渐强三连点。
    三端谱面只画到最后一个音所在的小节，这些记号在任何一端都没有栏位；
    旧版页眉摘要与诊断却按整份 MIDI 的网格算小节号，写出
    「1=C → 1=G(第2小节)」「4/4 → 3/4(第2小节)」「♩=120 → 90(第2小节)」
    「力度 3 · 渐强 1 · 段落 2」以及「拍号变化 1 处 / 转调 1 处」。
    """
    def us(bpm):
        return round(60_000_000 / bpm).to_bytes(3, "big")

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, us(120)))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    t0.add(0, meta(0x06, b"Intro"))
    t0.add(BAR, meta(0x51, us(90)))
    t0.add(BAR, meta(0x59, bytes([1, 0])))
    t0.add(BAR, meta(0x58, bytes([3, 2, 24, 8])))
    t0.add(BAR, meta(0x06, b"Tail"))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    for i in range(4):
        t1.note(0, 60 + i, 90, i * DIV, DIV)
    t1.add(BAR, bytes([0xB0, 0x0B, 60]))
    t1.add(BAR + 240, bytes([0xB0, 0x0B, 90]))
    t1.add(BAR + 480, bytes([0xB0, 0x0B, 110]))

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_samebar_key_roundtrip() -> bytes:
    """同小节 C→G→C 往返转调的内存样本（v1.284.0）。

    4/4 第 1 小节 4 个四分音符；0x59 在 0 写 C、tick 960 写 G、tick 1440 写 C。
    两次转调都吸附到第 1 小节线，终值落回曲首调——页眉转调链与三端谱面的
    「转 1=X」一处都没有；旧版 CLI 诊断与网页提示却按原始 0x59 事件数报
    「转调 2 处」。要求计数为 0 且三端产物不出现转调标记。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, round(60_000_000 / 120).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    t0.add(960, meta(0x59, bytes([1, 0])))
    t0.add(1440, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    for i in range(4):
        t1.note(0, 60 + i, 90, i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_tail_ramp() -> bytes:
    """末小节之后的一段渐慢（v1.284.0）。

    第 1 小节 4 个四分音符；小节内 90@960 是真实变速；从 tick 1920（第 2 小节
    线）起连续 8 个 set_tempo 节点（100→60）构成一段 rit.。三端只画 1 小节，
    谱面只有 `♩=120 → 90(第1小节)`，旧版网页「其中 N 处渐快渐慢」把尾后那段
    也算进去，声称谱面有 rit./accel. 而三端一处都没有。要求渐变计数为 0、
    变速计数仍为 1（小节内那一次），且三端不出现 rit./accel.。
    """
    def us(bpm):
        return round(60_000_000 / bpm).to_bytes(3, "big")

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, us(120)))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))
    t0.add(960, meta(0x51, us(90)))
    for k, bpm in enumerate((100, 95, 90, 85, 80, 75, 70, 65, 60)):
        t0.add(BAR + k * 120, meta(0x51, us(bpm)))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    for i in range(4):
        t1.note(0, 60 + i, 90, i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_bar_tempo_roundtrip() -> bytes:
    """相邻两拍各变一次速的内存样本（v1.282.0）。

    MIDI tempo map 里 120（拍 1）→ 140（拍 2）→ 120（拍 3）→ 140（拍 4），
    相邻两次相隔正好一拍（480 tick）。旧版 tempoMarksOf 的聚簇条件写的
    是「相邻间隔 <= 1 拍」，把后三次并成一个 3 点簇；簇内不单调、又不算
    渐变（n>=3 且单调），落进「抖动取末值」分支，只留最后那个 140——
    中间的 140/120 两档整条消失，页眉 / HTML / XML 三端一致地错；四步
    每拍一变只剩首尾两档。要求四档全在第 1 小节、三端同批。
    """
    def us(bpm):
        return round(60_000_000 / bpm).to_bytes(3, "big")

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, us(120)))        # 拍 1
    t0.add(DIV, meta(0x51, us(140)))      # 拍 2
    t0.add(2 * DIV, meta(0x51, us(120)))  # 拍 3
    t0.add(3 * DIV, meta(0x51, us(140)))  # 拍 4
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    for i in range(8):
        t1.note(0, 60 + (i % 8), 90, i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()

def build_empty_bar_tempo() -> bytes:
    """变速落在整小节静默处的内存样本（v1.273.0）。

    第 2 小节没有任何音符，但 tempo map 在第 2 小节线把 120 改成 90。
    页眉链写 `♩=120 → 90(第2小节)`，MusicXML 在 measure 2 写
    `<metronome>90` + 整小节休止；HTML 的补齐空小节路径旧版只印
    小节号 / 拍号 / 段落 / 楔形 / 和弦 / 力度，唯独漏了速度，
    于是三端里只有 HTML 少一条。
    """
    def us(bpm):
        return round(60_000_000 / bpm).to_bytes(3, "big")

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, us(120)))
    t0.add(BAR, meta(0x51, us(90)))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    for bar in (0, 2, 3):
        for i, p in enumerate((60, 62, 64, 65)):
            t1.note(0, p, 90, bar * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_empty_bar_dyn() -> bytes:
    """力度档位落在整小节静默处的内存样本（v1.274.0）。

    第 2 小节没有任何音符，但 CC11 在小节线把力度从 f 改成 p，第 3 小节
    再改成 ff。文本谱在静默小节印 `[p] 0 - - -`、MusicXML 在 measure 2
    写 `<dynamics><p/>`；HTML 的补齐空小节路径旧版只印小节号 / 拍号 /
    段落 / 楔形 / 和弦 / 速度，唯独漏了小节起点力度，于是三端里只有
    HTML 少一条。中途换档的 dynx 由 dynamicStepsInside 处理（它按设计
    排除落在小节线上的换档），盖不到这一条。

    与 build_empty_bar_tempo 同族：都是「变速/换档恰好落在没有音头的
    小节」这一语料盲区（#79 / #85）。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])   # CC11 Expression，通道 0

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    # f=90 / p=20 / ff=110，都落在小节线（dynamicAt 的取样点）
    t1.add(0, cc(90))
    t1.add(BAR, cc(20))
    t1.add(2 * BAR, cc(110))
    for bar in (0, 2):
        for i, p in enumerate((60, 62, 64, 65)):
            t1.note(0, p, 90, bar * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_rest_dyn() -> bytes:
    """换档正好落在**休止段起点**的内存样本（v1.275.0）。

    `build_dyn_inside` 把换档放在第 3 拍——严格落在休止**内部**，切点两侧
    都是整拍，文本谱按 `pickMarkCut` 切开就印得出来。真实 MIDI 里 CC11 的
    采样点常常画在音符收尾处：那一 tick 正好是休止段的起点，既不在休止段内
    部、也不在小节线上。`dynamicStepsInside()` 按「from 是小节线」的口径把
    `tick == from` 排除掉，于是这一档整条消失，最后被下一小节的
    `switchToBar()` 顶出来——文本谱晚一整行，而 HTML 的 `.dynx`、
    MusicXML 的 `<offset>` 都在本小节原位。

    样本四小节：
        第 1 小节  一个四分音符 + 三拍休止，CC11 在**休止段起点**（第 2 拍）ff→p
        第 2 小节  四个四分音符（用来暴露「p 跑到下一小节行首」）
        第 3 小节  一颗二分音符 + 两拍休止，CC11 在**休止段起点**（第 3 拍）p→f
        第 4 小节  四个四分音符

    两条换档都落在「音符收尾 = 休止段起点」这一 tick 上，是同一个缺陷的
    两个不同拍位（第 2 拍 / 第 3 拍），只补一条会漏掉「from 在拍中间」的另一半。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])   # CC11 Expression，通道 0

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)

    # 第 1 小节：ff，四分音符之后休止；第 2 拍（= 音符收尾）换 p
    t1.add(0, cc(100))
    t1.note(0, 60, 90, 0, DIV)
    t1.add(DIV, cc(20))

    # 第 2 小节：四个四分音符，力度保持 p（不许在行首重印）
    for i, p in enumerate((62, 64, 65, 67)):
        t1.note(0, p, 90, BAR + i * DIV, DIV)

    # 第 3 小节：二分音符之后休止；第 3 拍（= 音符收尾）换 f
    t1.note(0, 69, 90, 2 * BAR, 2 * DIV)
    t1.add(2 * BAR + 2 * DIV, cc(90))

    # 第 4 小节：四个四分音符，力度保持 f
    for i, p in enumerate((72, 71, 69, 67)):
        t1.note(0, p, 90, 3 * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_empty_bar_dyn_steps() -> bytes:
    """整小节静默 + 小节**内部**换档的复合样本（v1.276.0）。

    `build_empty_bar_dyn()` 把换档放在小节线上，修好的是「小节起点」那一条；
    落在静默小节**内部**的档位是另一条支路：HTML 的补齐路径只按和弦 tick
    拆列，力度用 `dynMarkFor(bend - 1)` 一次吞掉整小节的档位、只留最后一档
    贴在第一列——一小节换两次档时中间那档整条消失（文本谱与 MusicXML 各有
    两条），换一次档时位置也落在第一列而不是出事那一拍。

    五小节，第 2、4 小节全空：
        第 1 小节  四个四分音符，CC11 在曲首给 f
        第 2 小节  全空，CC11 在**第 3 拍**给 p（单档：只考位置）
        第 3 小节  四个四分音符，保持 p
        第 4 小节  全空，CC11 在**第 2 拍**给 ff、**第 4 拍**给 mp
                   （两档：既考位置，也考中间那档会不会被吞掉）
        第 5 小节  四个四分音符，保持 mp

    期望三端逐列对位：
        文本谱  第 2 小节 `0 - [p] 0 -`，第 4 小节 `0 [ff] 0 - [mp] 0`
        HTML    第 2 小节两列（p 在第二列）、第 4 小节三列（ff 第二列、
                mp 第三列）——「第一列」与「出事那一拍」在这里分得开
        XML     第 2 小节 `<offset>960</offset>`，第 4 小节 480 / 1440
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])   # CC11 Expression，通道 0

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)

    t1.add(0, cc(90))                               # f
    for i, p in enumerate((60, 62, 64, 65)):        # 第 1 小节
        t1.note(0, p, 90, i * DIV, DIV)
    t1.add(BAR + 2 * DIV, cc(20))                   # 第 2 小节第 3 拍 -> p
    for i, p in enumerate((67, 65, 64, 62)):        # 第 3 小节
        t1.note(0, p, 90, 2 * BAR + i * DIV, DIV)
    t1.add(3 * BAR + DIV, cc(110))                  # 第 4 小节第 2 拍 -> ff
    t1.add(3 * BAR + 3 * DIV, cc(50))               # 第 4 小节第 4 拍 -> mp
    for i, p in enumerate((60, 64, 67, 72)):        # 第 5 小节
        t1.note(0, p, 90, 4 * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_empty_bar_span_rest() -> bytes:
    """5/8 的空小节：整小节休止 2.5 拍（v1.277.0）。

    5/8 一小节是 1200 tick = 2.5 拍，而时值档位表里没有 2.5 这一档
    （1 / 1.5 / 2 / 3 / 4 / 6 拍都在，2.5 不在）。两端都按「取最近档画一列」
    的旧口径处理：HTML 的补齐路径把 raw 2.5 直接交给 noteColumn，durStyleOf
    吸附到半个音符 = 2 拍；文本谱的整小节休止带 mayFillBar，也不拆段。
    于是一整个小节凭空短半拍——HTML 读 2 拍、文本谱读 2 拍、MusicXML 却是
    1200 tick，而 --verify 的空档模型用同一把尺子把这半拍记成「印不出来的
    空档」放过（判据与实现同源，见 #89）。

    三小节，第 2 小节全空：
        第 1 / 3 小节  2 拍 + 0.5 拍两个音（都落在 1/8 拍网格上）
        第 2 小节      全空 -> 必须画成 `0 - -_`（2 + 0.5），合计 2.5 拍
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([5, 3, 24, 8])))     # 5/8
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    bar = 5 * (DIV * 4 // 8)                        # 1200 tick
    for base, pitches in ((0, (60, 62)), (2 * bar, (64, 65))):
        t1.note(0, pitches[0], 90, base, 2 * DIV)   # 2 拍
        t1.note(0, pitches[1], 90, base + 2 * DIV, DIV // 2)   # 0.5 拍

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_empty_bar_offbeat_dyn() -> bytes:
    """4/4 的空小节里两处**非整拍**换档（v1.277.0）。

    pickMarkCut 要求切点两侧各自「正好是一档时值」，而 emitDurationTokens
    早就会把 2.5 / 3.5 拍拆成两段。判据比发射器严一档，后果成对出现：
    `1.5 拍` 的切点被拒 -> 记号退回段头，而 `emitRestUntil` 在 cut==0 时整段
    break，同一段里后面那条 `3.5 拍` 的记号连扫描都没有机会——文本谱只剩
    `[p] 0 - - -`，ff 被下一小节的 switchToBar 顶到行首，而 MusicXML 两个
    <offset>（720 / 1680）都在第 2 小节里。

    三小节，第 2 小节全空：
        第 1 小节  四个四分音符
        第 2 小节  全空，CC11 在**第 1.5 拍**给 p、**第 3.5 拍**给 ff
        第 3 小节  四个四分音符，保持 ff

    期望三端：文本谱 `0. [p] 0 - [ff] 0_`（1.5 + 1 + 1 + 0.5 = 4 拍）；
    HTML 三列（p 第二列、ff 第三列）；XML <offset> 720 / 1680。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])             # CC11 Expression，通道 0

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    t1.add(0, cc(90))                               # 曲首 f
    for i, p in enumerate((60, 62, 64, 65)):        # 第 1 小节
        t1.note(0, p, 90, i * DIV, DIV)
    t1.add(BAR + DIV + DIV // 2, cc(20))            # 第 2 小节 1.5 拍 -> p
    t1.add(BAR + 3 * DIV + DIV // 2, cc(110))       # 第 2 小节 3.5 拍 -> ff
    for i, p in enumerate((67, 65, 64, 62)):        # 第 3 小节
        t1.note(0, p, 90, 2 * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_dyn_multi_in_rest() -> bytes:
    """整小节休止里挤三档，前两条折算不出精确时值（v1.278.0）。

    缺陷：`emitRestUntil` 扫记号的 for 循环体末尾**无条件 break**，只处理
    `dynamicStepsInside` 返回的第一条。第一条若 `pickMarkCut` 交不出合格切点
    （本样本 +7 / +50 tick，折算不出「两侧各自精确可记」的时值），它退到段头
    印、整段画完就收工——同一段后面的档位一次都没被看，被下一小节
    `switchToBar` 顶到行首（跨小节就整行挪位），结局是「丢一条 + 位置错一条」。
    页眉那个「力度 N」跟着实印降，看不出来（#70 同数不等于同义）。

    四小节，第 2 小节全空：
        第 1 / 3 小节  四个四分音符
        第 2 小节      CC11 在 +7t → p、+50t → mf、+720t（1.5 拍）→ mp

    三端期望：文本谱 `[p] [mf] 0. [mp] 0 - -_`（段头两档按 tick 顺序 + 切点
    那一档），三端各 3 条；HTML 三列；MusicXML `<offset>` 7 / 50 / 720 全在
    第 2 小节。拍数必须守恒（0.25 + 1.25 + 2.5 = 4）。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])             # CC11 Expression，通道 0

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    t1.add(0, cc(90))                               # 曲首 f
    for i, p in enumerate((60, 62, 64, 65)):        # 第 1 小节
        t1.note(0, p, 90, i * DIV, DIV)
    t1.add(BAR + 7, cc(20))                         # 第 2 小节 +7t  -> p
    t1.add(BAR + 50, cc(70))                        # 第 2 小节 +50t -> mf
    t1.add(BAR + DIV + DIV // 2, cc(50))            # 第 2 小节 1.5 拍 -> mp
    for i, p in enumerate((67, 65, 64, 62)):        # 第 3 小节
        t1.note(0, p, 90, 2 * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_dyn_in_held_head() -> bytes:
    """跨小节长音的**首**小节内部换档（v1.278.0）。

    缺陷：v1.268 修的是「延长线的后续小节」（第 2 小节起），首小节那一段由
    一次 `emitDurationTokens` 直画到底——中间的换档既没有音头可挂、也没有切点
    可落，整条消失；`switchToBar` 又只在小节线取样，于是它被推迟到下一小节
    行首才印出来。文本谱晚一整行，HTML 的 `.dynx` 与 MusicXML 的 `<offset>`
    都在原位（#86：一族内部要分「小节线换档 vs 小节内换档」两条子路，
    「有一条已经修过」不等于另一条也修过）。

    五小节：
        第 1 小节  四个四分音符（曲首 f）
        第 2~3 小节 一颗 8 拍长音，第 2 小节第 2 拍 ff、第 4 拍 mp
        第 4 小节  四个四分音符（保持 mp）
        第 5 小节  四个四分音符（收在小节线上，免得被弱起判定当煞尾）

    三端期望：文本谱 `5 [ff] - - [mp] -`，三端各 2 条都在第 2 小节；
    MusicXML `<offset>` 480 / 1440。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])             # CC11 Expression，通道 0

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    t1.add(0, cc(90))                               # 曲首 f
    for i, p in enumerate((60, 62, 64, 65)):        # 第 1 小节
        t1.note(0, p, 90, i * DIV, DIV)
    t1.note(0, 67, 90, BAR, 2 * BAR)                # 第 2~3 小节：8 拍长音
    t1.add(BAR + DIV, cc(110))                      # 首小节第 2 拍 -> ff
    t1.add(BAR + 3 * DIV, cc(50))                   # 首小节第 4 拍 -> mp
    for i, p in enumerate((60, 62, 64, 65)):        # 第 4 小节
        t1.note(0, p, 90, 4 * BAR + i * DIV, DIV)
    for i, p in enumerate((67, 65, 64, 62)):        # 第 5 小节
        t1.note(0, p, 90, 5 * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_dyn_multi_in_bar_note() -> bytes:
    """同小节长音里挤三档，前两条切不开（v1.279.0）。

    缺陷：v1.269.0 给第三条「没有音头」的支路（同小节长音）加的记号处理只
    看 firstMark() 交回的**第一条**；第一条切不开就印段头、整颗按一次
    emitDurationTokens 画完，后两条被下一小节的音头顶出来（其中一条整条
    消失）。另一族的两条支路已在 v1.278.0 改成扫到底，这里仍是一次直画
    （#86：一族内部按 if 分支清点）。

    四小节：第 1 小节四个四分音符；第 2 小节一颗 4 拍全音符，内部 CC11
    在 +7t → p、+50t → mf、+1440t（第 4 拍）→ mp；第 3/4 小节四个四分音符。

    三端期望：文本谱 `[p] [mf] 5 - - [mp] -`（前两条退段头、第三档切在
    1.5 拍）、HTML 第 2 小节三列、MusicXML `<offset>` 7 / 50 / 1440。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    t1.add(0, cc(90))                               # 曲首 f
    for i, p in enumerate((60, 62, 64, 65)):        # 第 1 小节
        t1.note(0, p, 90, i * DIV, DIV)
    t1.note(0, 67, 90, BAR, BAR)                    # 第 2 小节：一颗全音符
    t1.add(BAR + 7, cc(20))                         # +7t   -> p
    t1.add(BAR + 50, cc(70))                        # +50t  -> mf
    t1.add(BAR + 3 * DIV, cc(50))                    # +1440 -> mp
    for i, p in enumerate((60, 62, 64, 65)):        # 第 3 小节
        t1.note(0, p, 90, 2 * BAR + i * DIV, DIV)
    for i, p in enumerate((67, 65, 64, 62)):        # 第 4 小节
        t1.note(0, p, 90, 3 * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_dyn_multi_in_bar_note_hole() -> bytes:
    """同上，但上一列留了 7 tick 的洞、洞要补进长音的第一列（v1.279.0）。

    旧实现只要 `printShift != 0` 就**连 firstMark 都不调**（避免洞补偿与
    切点同时生效时算错位置），整颗长音里的三档全被推迟到下一小节音头，
    其中一档与上一档同名时还会被去重吞掉。样本第 2 小节长音起点 1927：
    第 1 小节第 1 拍一个音，后面 3 拍 +7 tick 的休止在发射器里留下 7 tick
    洞；长音时值取 BAR - 7，补上洞正好一整拍网格。

    三端期望：文本谱 `[p] [mf] 5 - - [mp] -`，HTML 第 2 小节三列，XML
    `<offset>` 14 / 57 / 1447（记号跟着补洞后的长音一起前移 7 tick）。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    t1.add(0, cc(90))
    t1.note(0, 60, 90, 0, DIV)                      # 第 1 小节第 1 拍
    start = BAR + 7                                 # 休止 7 tick 吸短留下洞
    t1.note(0, 67, 90, start, BAR - 7)              # 第 2 小节整小节长音
    t1.add(start + 7, cc(20))
    t1.add(start + 50, cc(70))
    t1.add(start + 3 * DIV, cc(50))
    for i, p in enumerate((60, 62, 64, 65)):        # 第 3 小节
        t1.note(0, p, 90, 2 * BAR + i * DIV, DIV)
    for i, p in enumerate((67, 65, 64, 62)):        # 第 4 小节
        t1.note(0, p, 90, 3 * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_dyn_roundtrip_in_rest() -> bytes:
    """整小节休止里力度档位往返（v1.280.0）。

    缺陷：v1.278.0 的段头队列按条攒记号，但同名去重用的一直是 lastDyn——
    那要等出循环才跟着队列更新。一段里 f→ff→f→ff 时，回返的 f 与段首
    f 同名被跳过，尽管中间已经攒了一个 ff；文本谱丢档，HTML 与 XML
    按真实 tick 写出全部三档。

    四小节：第 2 小节全休止，CC11 在 +50t→ff、+240t→f、+720t→ff。
    三端期望：文本谱三档全留在第 2 小节，HTML 第 2 小节三列，
    MusicXML <offset> 50 / 240 / 720。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    t1.add(0, cc(90))                           # 曲首 f
    for i, p in enumerate((60, 62, 64, 65)):    # 第 1 小节
        t1.note(0, p, 90, i * DIV, DIV)
    # 第 2 小节整小节静默：换档只能走段头队列那条支路
    t1.add(BAR + 50, cc(110))                   # ff
    t1.add(BAR + 240, cc(90))                   # f（回到段首那一档）
    t1.add(BAR + 720, cc(110))                  # ff
    for i, p in enumerate((60, 62, 64, 65)):    # 第 3 小节
        t1.note(0, p, 90, 2 * BAR + i * DIV, DIV)
    for i, p in enumerate((67, 65, 64, 62)):    # 第 4 小节
        t1.note(0, p, 90, 3 * BAR + i * DIV, DIV)

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_dyn_roundtrip_in_note() -> bytes:
    """四分音符列里的力度档位往返（v1.281.0）。

    缺陷：HTML writer 的 dynMarkFor / planLongColumn 拿入口时那把过期的
    lastDyn 做同名去重。三次往返 f→ff→f→ff→f 时，回返档与入口同名被
    跳过——文本谱 / XML 五档都在原小节，HTML 只剩三档。

    四小节：第 2 小节四个四分音符，CC11 在 +50t→ff、+240t→f、
    +480t→ff、+720t→f。三端期望：五档（含曲首 f）全在第 2 小节，
    HTML 第 2 小节四列、XML <offset> 50 / 240 / 480 / 720。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    t1.add(0, cc(90))                           # 曲首 f
    t1.note(0, 60, 90, 0, DIV)                  # 第 1 小节
    for i, p in enumerate((60, 62, 64, 65)):    # 第 2 小节四个四分音符
        t1.note(0, p, 90, BAR + i * DIV, DIV)
    for i, p in enumerate((67, 65, 64, 62)):    # 第 3 小节
        t1.note(0, p, 90, 2 * BAR + i * DIV, DIV)
    t1.add(BAR + 50, cc(110))                   # ff
    t1.add(BAR + 240, cc(90))                   # f（回到曲首那一档）
    t1.add(BAR + 480, cc(110))                  # ff
    t1.add(BAR + 720, cc(90))                   # f

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_dyn_roundtrip_in_held_head() -> bytes:
    """长音段头附近两档挤在一个记谱网格里（v1.281.0）。

    缺陷：emitMarkedSpan 在 pickMarkCut 找到切点后把 markFrom 直接跳到
    cut（+7t 的 ff 切到 +60t），落在中间的 +50t 回返档被整条吞掉；
    文本谱两档、HTML / XML 四档，三端不同批。

    四小节：第 2 小节四个四分音符，CC11 在 +7t→ff、+50t→f、
    +480t→ff。三端期望四档（含曲首 f）全在第 2 小节，HTML 三列、
    XML <offset> 7 / 50 / 480。
    """
    def cc(val):
        return bytes([0xB0, 0x0B, val])

    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Melody"))
    t1.program(0, 0, 0)
    t1.add(0, cc(90))                           # 曲首 f
    t1.note(0, 60, 90, 0, DIV)                  # 第 1 小节
    for i, p in enumerate((60, 62, 64, 65)):    # 第 2 小节四个四分音符
        t1.note(0, p, 90, BAR + i * DIV, DIV)
    for i, p in enumerate((67, 65, 64, 62)):    # 第 3 小节
        t1.note(0, p, 90, 2 * BAR + i * DIV, DIV)
    t1.add(BAR + 7, cc(110))                    # ff
    t1.add(BAR + 50, cc(90))                    # f（回返档）
    t1.add(BAR + 480, cc(110))                  # ff

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_midi_lyric_tail() -> bytes:
    """内置歌词末字落在末音之后的内存样本（v1.285.0）。

    4 个四分音符（末音 tick 1440+480=1920 结束），5 个音节，第 5 字在
    tick 2400——曲终之后没有音头可挂。旧版页眉只说「MIDI 内置（5 音节）」、
    网页提示栏只说「自带 5 个歌词音节」，谱面只印 4 个字却一字不提；现在
    两处都要写「挂上 4 字，1 字没有音头可挂」，与 CLI stderr 警告同源。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 54, 0)
    for i in range(4):
        t1.note(0, 60 + i, 90, i * DIV, DIV)
    for tick, text in ((0, "\u6625"), (480, "\u7720"), (960, "\u4e0d"),
                       (1440, "\u89c9"), (2400, "\u6653")):
        t1.add(tick, meta(0x05, text.encode("utf-8")))

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


def build_midi_lyric_quant() -> bytes:
    """量化把两个相邻音头并成一个、挂词数变少的内存样本（v1.285.0）。

    两个音头差 6 tick（量化网格 20 tick），各带一字；默认量化后并成一个，
    4 个字只挂上 3 个，页眉须写「挂上 3 字，1 字没有音头可挂」；--no-quantize
    仍是 4 个音头、4 个字全挂上，页眉维持原句不追加挂上数。
    """
    t0 = Track()
    t0.add(0, meta(0x03, b"Conductor"))
    t0.add(0, meta(0x51, (500000).to_bytes(3, "big")))
    t0.add(0, meta(0x58, bytes([4, 2, 24, 8])))
    t0.add(0, meta(0x59, bytes([0, 0])))

    t1 = Track()
    t1.add(0, meta(0x03, b"Vocal"))
    t1.program(0, 54, 0)
    for pitch, start, dur in ((60, 0, 470), (62, 6, 474),
                              (64, 480, 480), (65, 960, 480)):
        t1.note(0, pitch, 90, start, dur)
    for tick, text in ((0, "\u7532"), (6, "\u4e59"),
                       (480, "\u4e19"), (960, "\u4e01")):
        t1.add(tick, meta(0x05, text.encode("utf-8")))

    return b"MThd" + struct.pack(">IHHH", 6, 1, 2, DIV) + t0.render() + t1.render()


if __name__ == "__main__":
    main()
