#!/usr/bin/env python3
"""源音高守卫：谱面上的音高必须来自源 MIDI 文件（v1.233.0）。

`check_xml_player_pitch.py` 比的是 MusicXML 与网页播放器的 PLAY JSON——两条
**都从同一份解析结果长出来**的代码路径。它们一致只能说明两个 writer 没分叉，
说明不了「谱面上的音就是文件里的那颗音」：解析层若把音高读错（音号 / 音域 /
调号 / 弯音 / 移调），三端会一起错，那道守卫一声不响。

这里换一把尺子：自带一个纯标准库的 SMF 读入器，从**源文件字节**数出音高多重集，
与 MusicXML 的 `<pitch>` 多重集对账。判据两条：

  1. **谱面不许凭空多音**：谱面音高多重集 ⊆ 源音高多重集（按个数）；
  2. **源文件里的音不许凭空消失**：源音符数 − 谱面音符数 == 产品**自己声明**的
     丢弃数（`--list-tracks` 里的「鼓件音 N」/「跳过 N 鼓件音」、结构提示里的
     「已截断 N 个音符」、format 2 的「只转换轨 0」）。

第 2 条用「产品自己的声明」当扣减项，是为了不把产品的音乐判断再写一遍（鼓件
音要不要收进谱面是产品的事，读入器只负责数音）。声明与实际不符时这条会红，
所以它同时钉住「声明数 == 实际丢弃数」这件事。

判据管不到、必须按名字跳过的只有 `SKIP_BY_NAME` 里点名的那几份，理由写在旁边。

v1.234.0 起弯音素材也进判据（此前整类「未核」）：读入器把 0xE0 事件连同 RPN 0
解出的范围一起记下，按产品的模型算「这颗音该记成什么音高」再与谱面对账。模型
三条——① 端口隔离：`FF 21` 声明的端口把通道号换成 port*16+ch，与解析层同口径；
② 弯音是**电平**不是脉冲：区间内有事件取平均，没有就回落到音头之前最后一条的
保持值（v1.234.0 修的就是这里，旧实现返回 0）；③ 写端口径：`<octave>` 下界夹到
0，所以音高 0~11 读回来要 +12。弯音把音推出 0~127 时按整八度折回，与
`foldBendPitch()` 同一条规则。
"""
import collections
import glob
import os
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
TOP_LEVEL_MIN = 130          # 顶层素材下限（edge/ 另算）
MIN_CHECKED = 115            # 真核过的份数下限：少核一半要报出来（实测 119）
MIN_NOTES = 2100             # 源侧真数出来的音符数下限（实测 2213）
MIN_BEND_CHECKED = 10        # 含弯音素材的真核份数下限（实测 11）
MIN_BEND_NOTES = 100         # 弯音素材真算出来的音符数下限（实测 105）

# 按名字跳过：只认名字、不认形状，理由逐条写清。
SKIP_BY_NAME = {
    "chunk_resync.mid": "chunk 长度坏掉的样本：产品按下一处 MTrk 重同步救回 4 个音，"
                        "独立读入器没有重同步能力，读不出这些音（这是文件损坏，"
                        "不是音高分叉）",
    "oversized_len.mid": "同上：MTrk 长度字段越界，产品靠重同步救回音符",
}

# 整八度折回属设计（<octave> 只允许 0~9，音高 0~11 记不了）：这类文件只比
# 「音数 + 音级分布」，不比音号。只认名字、不认形状，理由写清。
FOLD_BY_NAME = {
    "pitch0.mid": "音高 0~11 在 MusicXML 里记不出来（<octave> 只允许 0~9），"
                  "writer 按整八度折回记谱，音级不变",
}

NOTE_RE = re.compile(r"<note(?:\s[^>]*)?>(.*?)</note>", re.S)
PITCH_RE = re.compile(r"<pitch>(.*?)</pitch>", re.S)
STEP_RE = re.compile(r"<step>([A-G])</step>")
OCTAVE_RE = re.compile(r"<octave>(-?\d+)</octave>")
ALTER_RE = re.compile(r"<alter>(-?\d+(?:\.\d+)?)</alter>")
TIE_STOP_RE = re.compile(r'<tie[^>]*\btype="stop"')

DRUM_RE = re.compile(r"鼓件音 (\d+)")
DRUM_SKIP_RE = re.compile(r"跳过 (\d+) 鼓件音")
TRUNC_RE = re.compile(r"已截断 (\d+) 个音符")
FORMAT2_RE = re.compile(r"format 2.*?只转换轨 (\d+)")


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


# ---------------------------------------------------------------------------
# 独立 SMF 读入器（纯标准库，不用 products 的任何代码）
# ---------------------------------------------------------------------------
def read_vlq(d, p):
    v = 0
    for _ in range(4):
        if p >= len(d):
            return None, p
        b = d[p]
        p += 1
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            return v, p
    return None, p


def parse_midi(path):
    """独立解析：返回 dict(format, division, notes, spans, bends, ranges, err)。

    notes 只留 (轨号, 通道, 音高)——音高多重集就是判据要的东西，时值不在判据里
    （门限 / 吸附 / 量化都是产品的设计判断，不该由读入器重算）。时值只用来判
    「这颗音到底响没响」：note-on 与 note-off 同一 tick、或 All Notes Off 落在
    音头上时那一颗音长度为零，不是音。

    `spans` 是同一批音的 (轨号, 通道, 音高, 起始 tick, 结束 tick)——弯音判据要
    用它的发声区间；通道按 `FF 21` 的端口声明换成 port*16+ch（与解析层同口径，
    否则两个端口上同号的通道会被当成同一个通道，「RPN 设在 port0 ch0、弯音发在
    port1 ch0」这种形状就解释不了）。

    `bends` 是 (tick, 通道, 原始值, 文件序)，`ranges` 是 RPN 0 的
    (tick, 通道, 半音数, 文件序)，`resets` 是 CC121 归中的 (tick, 通道)。
    归中是复位信号不是一条 0xE0：只在区间内没有真实弯音时供保持值回退读取，
    不参与区间均值（与 `MidiData::bendResets` 同口径）。范围怎么落到每条弯音上是产品的事
    （`resolveBendRanges()`：取 tick 不晚于它的最后一条、越界落回默认），
    这里只负责把字节读出来。
    """
    d = open(path, "rb").read()
    if len(d) < 14 or d[:4] != b"MThd":
        return {"format": 0, "division": 0, "notes": [], "spans": [],
                "bends": [], "ranges": [], "resets": [],
                "err": "不是 MThd 开头"}
    hlen = struct.unpack(">I", d[4:8])[0]
    if hlen < 6 or 8 + hlen > len(d):
        return {"format": 0, "division": 0, "notes": [], "spans": [],
                "bends": [], "ranges": [], "resets": [],
                "err": "MThd 长度非法"}
    fmt, ntrk, div = struct.unpack(">HHH", d[8:14])
    notes, spans, bends, ranges, resets = [], [], [], [], []
    seq = [0]
    p = 8 + hlen
    for t in range(ntrk):
        if p + 8 > len(d) or d[p:p + 4] != b"MTrk":
            break
        clen = struct.unpack(">I", d[p + 4:p + 8])[0]
        body = d[p + 8:p + 8 + clen]
        p += 8 + clen
        q = tick = 0
        status = 0
        port = 0                      # FF 21 是轨内上下文，每条轨重置为 0
        active = {}
        rpn_msb, rpn_lsb, rpn_data, rpn_last = {}, {}, {}, {}
        while q < len(body):
            dt, q2 = read_vlq(body, q)
            if dt is None:
                break
            tick += dt
            q = q2
            if q >= len(body):
                break
            b = body[q]
            if b & 0x80:
                if b < 0xF0:                 # 只有通道消息建立 running status
                    status = b
                q += 1
            st = status & 0xF0
            ch = port * 16 + (status & 0x0F)
            if b >= 0xF0:
                # 系统消息：realtime 无数据；F0/F7 有长度；FF 是 meta
                if b in (0xF0, 0xF7):
                    ln, q = read_vlq(body, q)
                    if ln is None:
                        break
                    q += ln
                elif b == 0xFF:
                    mtype = body[q] if q < len(body) else 0
                    if q < len(body):
                        q += 1                   # meta 类型
                    ln, q = read_vlq(body, q)
                    if ln is None:
                        break
                    if mtype == 0x21 and ln >= 1 and q < len(body):
                        port = body[q]           # MIDI Port / Cable Number
                    q += ln
                continue
            if st in (0x80, 0x90, 0xA0, 0xB0, 0xE0):
                if q + 1 >= len(body):
                    break
                d1, d2 = body[q], body[q + 1]
                q += 2
                key = (ch, d1)
                if st == 0x90 and d2 > 0:
                    # 重复触键：前一个音在此刻收尾（同一 tick 再按下则长度为零，
                    # 不算一颗音），新的一颗从这里开始
                    s = active.get(key)
                    if s is not None and tick > s:
                        notes.append((t, ch, d1))
                        spans.append((t, ch, d1, s, tick))
                    active[key] = tick
                elif st == 0x80 or (st == 0x90 and d2 == 0):
                    s = active.pop(key, None)
                    if s is not None and tick > s:
                        notes.append((t, ch, d1))
                        spans.append((t, ch, d1, s, tick))
                elif st == 0xE0:
                    bends.append((tick, ch, (d2 << 7) | d1, seq[0]))
                    seq[0] += 1
                elif st == 0xB0 and d1 in (120, 123):
                    # All Sound Off / All Notes Off：此刻按住的全收
                    for k in list(active):
                        s = active.pop(k)
                        if tick > s:
                            notes.append((t, k[0], k[1]))
                            spans.append((t, k[0], k[1], s, tick))
                elif st == 0xB0:
                    if d1 == 0x79:               # CC121 Reset All Controllers
                        # MIDI 1.0 / RP-015：弯音轮归中，RPN 选择器置空但
                        # **已存参数值不变**（弯音范围仍生效）。
                        # 归中是**复位信号**不是一条 0xE0：产品的 bendResets
                        # 表只被保持值回退读取，同 tick 有真实弯音时不能
                        # 参与区间均值；独立模型这里也分开记。
                        resets.append((tick, ch))
                        rpn_msb[ch] = 127
                        rpn_lsb[ch] = 127
                    elif d1 in (0x63, 0x62):     # NRPN 选择器：本通道 RPN 作废
                        rpn_msb[ch] = 127
                        rpn_lsb[ch] = 127
                    elif d1 == 0x65:
                        rpn_msb[ch] = d2
                    elif d1 == 0x64:
                        rpn_lsb[ch] = d2
                    elif d1 == 0x06 and rpn_msb.get(ch) == 0 and rpn_lsb.get(ch) == 0:
                        rpn_data[ch] = d2
                        rpn_last[ch] = seq[0]
                        ranges.append((tick, ch, float(d2), seq[0]))
                        seq[0] += 1
                    elif (d1 == 0x26 and rpn_msb.get(ch) == 0 and rpn_lsb.get(ch) == 0
                          and ch in rpn_last and rpn_data.get(ch, -1) >= 0):
                        # CC38 把上一次 CC6 精修到音分（100 音分 = 1 半音）
                        for k, rp in enumerate(ranges):
                            if rp[3] == rpn_last[ch]:
                                ranges[k] = (rp[0], rp[1],
                                             rpn_data[ch] + d2 / 100.0, rp[3])
                                break
            elif st in (0xC0, 0xD0):
                q += 1
            else:
                q += 1
        for key, s in active.items():
            # 悬空的 note-on（没有 note-off）：产品按轨尾收，长度为零就不算音
            if tick > s:
                notes.append((t, key[0], key[1]))
                spans.append((t, key[0], key[1], s, tick))
    return {"format": fmt, "division": div, "notes": notes, "spans": spans,
            "bends": bends, "ranges": ranges, "resets": resets, "err": ""}


# ---------------------------------------------------------------------------
# 弯音修正模型（产品的口径，按上面读出来的事件重算一遍）
# ---------------------------------------------------------------------------
DEFAULT_BEND_RANGE = 2.0


def resolve_bend_ranges(sc, default=DEFAULT_BEND_RANGE):
    """每条弯音拿到自己生效的范围：tick 不晚于它的最后一条同通道 RPN 值。

    与 `src/midifile.cpp::resolveBendRanges()` 同口径（含「0 / 48 以上落回默认」）。
    """
    pts = sorted(sc["ranges"], key=lambda x: (x[0], x[3]))
    out = []
    for (tick, ch, raw, s) in sc["bends"]:
        rng = default
        for rp in pts:
            if rp[0] > tick:
                break
            if rp[1] == ch:
                rng = rp[2]
        if not (rng > 0.0) or rng > 48.0:
            rng = default
        out.append((tick, ch, (raw - 8192) / 8192.0 * rng, s))
    return out


def bend_offset(bends, ch, start, end, resets=()):
    """这颗音的有效偏移：区间内有事件取平均，没有就回落到音头之前最后一条。

    「没有事件」不等于「没有弯音」——0xE0 是电平，一条消息一直保持到同通道的
    下一条消息。旧实现（v1.233.0 及以前）在这里返回 0，于是按住不放的弯音在
    谱面上等于没发生。
    """
    vals = [o for (tk, c, o, _s) in bends if c == ch and start <= tk <= end]
    if vals:
        return sum(vals) / len(vals)
    held, best = 0.0, -1
    for (tk, c, o, _s) in bends:
        if c != ch or tk >= start:
            continue
        if tk >= best:
            best, held = tk, o
    # CC121 归中不是 0xE0，不进上面的均值；只在回退时盖掉保持值。
    for (tk, c) in resets:
        if c != ch or tk >= start or tk < best:
            continue
        best, held = tk, 0.0
    return held


def fold_bend_pitch(pitch, off):
    """与 `foldBendPitch()` 同规则：不足半音不动，越出 0~127 按整八度折回。"""
    if not (abs(off) >= 0.5):
        return pitch
    q = pitch + int(round(off))
    while q > 127:
        q -= 12
    while q < 0:
        q += 12
    return q


def written_pitch(pitch, off):
    """写进 `<pitch>` 的读数：`<octave>` 下界夹到 0，音高 0~11 读回来要 +12。"""
    q = fold_bend_pitch(pitch, off)
    return q if q >= 12 else q + 12


def bend_pitches(sc):
    """按产品模型算出来的谱面音高 Counter（弯音素材专用）。"""
    bends = resolve_bend_ranges(sc)
    counter = collections.Counter()
    for (_t, ch, pitch, start, end) in sc["spans"]:
        counter[written_pitch(pitch,
                              bend_offset(bends, ch, start, end,
                                          sc.get("resets", ())))] += 1
    return counter



def xml_pitches(text):
    """MusicXML 每个音的起点 → Counter（与 check_xml_player_pitch 同口径）。"""
    counter = collections.Counter()
    for body in NOTE_RE.findall(text):
        pm = PITCH_RE.search(body)
        if not pm:
            continue
        if TIE_STOP_RE.search(body):
            continue
        blk = pm.group(1)
        ms, mo = STEP_RE.search(blk), OCTAVE_RE.search(blk)
        if not ms or not mo:
            continue
        ma = ALTER_RE.search(blk)
        alter = float(ma.group(1)) if ma else 0.0
        counter[(int(mo.group(1)) + 1) * 12 + STEP[ms.group(1)]
                + int(round(alter))] += 1
    return counter


def declared_drops(tracks_out, conv_out=""):
    """产品自己声明的丢弃数：`--list-tracks` 的鼓件音 + 转换时的截断。

    两个来源分开传：鼓件计数只在 `--list-tracks` 里印，截断提示只在转换时印。
    混成一个串也能跑，但将来某个提示两处都印时就会重复扣减——分开传，
    这条口径就没法悄悄算两遍。
    """
    drops = 0
    for m in DRUM_SKIP_RE.finditer(tracks_out):
        drops += int(m.group(1))
    for m in DRUM_RE.finditer(tracks_out):
        drops += int(m.group(1))
    for m in TRUNC_RE.finditer(conv_out):
        drops += int(m.group(1))
    return drops


def pitch_classes(counter):
    """音级分布（丢掉八度）：整八度折回不改变它。"""
    return collections.Counter(k % 12 for k in counter.elements())


def fmt_counter(counter, limit=6):
    items = counter.most_common(limit)
    if not items:
        return "无"
    return ", ".join("%d%s" % (k, "×%d" % v if v > 1 else "") for k, v in items)


def new_stats():
    return {"pieces": 0, "src_notes": 0, "xml_notes": 0, "drum_drops": 0,
            "skipped": 0, "fold": 0, "bend_pieces": 0, "bend_notes": 0,
            "skip_name": 0, "rc3": 0}


def coverage_errors(stats):
    """零样本 / 少核一半都要报未核，不许用「0 处不一致」冒充通过。"""
    errs = []
    if stats.get("pieces", 0) < MIN_CHECKED:
        errs.append("真核过的素材只有 %d 份（至少 %d 份），本次未核"
                    % (stats.get("pieces", 0), MIN_CHECKED))
    if stats.get("src_notes", 0) < MIN_NOTES:
        errs.append("源侧只数出 %d 个音符（至少 %d 个），本次未核音高"
                    % (stats.get("src_notes", 0), MIN_NOTES))
    # 弯音那一类是 v1.234.0 才进判据的：整类退回「未核」也要报出来，否则
    # 「通过」这句话又能同时容下「核过 11 份弯音」与「一份都没核到」（#33）。
    if stats.get("bend_pieces", 0) < MIN_BEND_CHECKED:
        errs.append("含弯音的真核素材只有 %d 份（至少 %d 份），本次未核弯音音高"
                    % (stats.get("bend_pieces", 0), MIN_BEND_CHECKED))
    if stats.get("bend_notes", 0) < MIN_BEND_NOTES:
        errs.append("弯音素材只算出 %d 个音（至少 %d 个），本次未核弯音音高"
                    % (stats.get("bend_notes", 0), MIN_BEND_NOTES))
    return errs


def audit_bend(name, sc, xml_text, tracks_out, stats, conv_out=""):
    """弯音素材：按产品模型算出「该记成什么音高」，与谱面**逐个对账**。

    这一类直到 v1.233.0 都整类「未核」（谱面记的是弯音修正后的音高，音号本来
    就不等于源文件的音号）。能核的前提是模型独立可算：端口隔离 → RPN 范围 →
    区间均值/保持值回落 → 整八度折回 → `<octave>` 下界口径。模型算出来的多重集
    与谱面必须**完全相等**（既不许凭空多，也不许少），这比不弯那一类更严。
    """
    errs = []
    sub = dict(sc)
    if sc["format"] == 2:
        sub = dict(sc, spans=[s for s in sc["spans"] if s[0] == 0])
    pred = bend_pitches(sub)
    score = xml_pitches(xml_text)
    stats["bend_pieces"] += 1
    stats["bend_notes"] += sum(pred.values())
    if pred == score:
        return errs
    only_pred = pred - score
    only_score = score - pred
    errs.append("%s: 弯音修正后的音高对不上源文件：模型算 %d 个 / 谱面 %d 个，"
                "谱面少的 %s、多的 %s"
                % (name, sum(pred.values()), sum(score.values()),
                   fmt_counter(only_pred), fmt_counter(only_score)))
    return errs


def audit_pair(name, src_notes, xml_text, tracks_out, stats, conv_out=""):
    errs = []
    score = xml_pitches(xml_text)
    src = collections.Counter(p for _, _, p in src_notes)
    drops = declared_drops(tracks_out, conv_out)
    stats["src_notes"] += sum(src.values())
    stats["xml_notes"] += sum(score.values())
    stats["drum_drops"] += drops
    expect = sum(src.values()) - drops
    got = sum(score.values())
    if name in FOLD_BY_NAME:
        # 整八度折回属设计（<octave> 只允许 0~9）：这时不比音号，比「音数」与
        # 「音级分布」——折回只改八度，音级分布必须一模一样。
        stats["fold"] += 1
        if got != expect:
            errs.append("%s: 音符数对不上：源 %d − 声明丢弃 %d = 应 %d，谱面 %d"
                        % (name, sum(src.values()), drops, expect, got))
        elif pitch_classes(score) != pitch_classes(src):
            errs.append("%s: 整八度折回后音级分布变了（谱面 %s / 源 %s）"
                        % (name, fmt_counter(pitch_classes(score)),
                           fmt_counter(pitch_classes(src))))
        return errs
    if not score <= src:
        errs.append("%s: 谱面凭空多出源文件里没有的音：%s"
                    % (name, fmt_counter(score - src)))
        return errs
    if got != expect:
        errs.append("%s: 音符数对不上：源 %d − 声明丢弃 %d = 应 %d，谱面 %d；"
                    "少掉的是 %s"
                    % (name, sum(src.values()), drops, expect, got,
                       fmt_counter(src - score)))
    return errs


def fixtures():
    top = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    edge = sorted(glob.glob(os.path.join(FIX, "edge", "*.mid")))
    return top, edge


def audit(exe, stats=None):
    stats = new_stats() if stats is None else stats
    errors, checked, skipped = [], [], []
    tmp = tempfile.mkdtemp(prefix="m2j-pitchtruth-")
    top, edge = fixtures()
    if len(top) < TOP_LEVEL_MIN:
        errors.append("顶层素材只有 %d 份（至少 %d 份），清单可能被清空了"
                      % (len(top), TOP_LEVEL_MIN))
    for i, path in enumerate(top + edge):
        name = os.path.basename(path)
        if name in SKIP_BY_NAME:
            skipped.append("%s: %s" % (name, SKIP_BY_NAME[name]))
            stats["skipped"] += 1
            stats["skip_name"] += 1
            continue
        sc = parse_midi(path)
        if sc["err"]:
            skipped.append("%s: 独立读入器读不出（%s）" % (name, sc["err"]))
            stats["skipped"] += 1
            continue
        src_notes = sc["notes"]
        if sc["format"] == 2:
            # format 2 是「多个独立序列」，产品只转换其中一段；比第一段
            src_notes = [n for n in src_notes if n[0] == 0]
        xml_path = os.path.join(tmp, "f%d.xml" % i)
        # 显式 utf-8：产品输出是 UTF-8，Windows 上按 locale(cp936) 解码会把
        # 「跳过 N 鼓件音」解成乱码，正则一条都匹配不到、扣减数变 0。
        r = subprocess.run([exe, path, "--musicxml", xml_path, "--no-dynamics"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        if r.returncode == 3:
            skipped.append("%s: 未提取到音符（rc=3）" % name)
            stats["skipped"] += 1
            stats["rc3"] += 1
            continue
        if r.returncode != 0:
            errors.append("%s: 导出失败（rc=%d）%s"
                          % (name, r.returncode, r.stderr.strip()[:80]))
            continue
        try:
            with open(xml_path, encoding="utf-8", errors="replace") as f:
                xml_text = f.read()
        except OSError as e:
            errors.append("%s: MusicXML 读不出来：%s" % (name, e))
            continue
        lr = subprocess.run([exe, path, "--list-tracks"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        stats["pieces"] += 1
        if sc["bends"]:
            errors.extend(audit_bend(name, sc, xml_text, lr.stdout, stats,
                                     r.stdout + r.stderr))
        else:
            errors.extend(audit_pair(name, src_notes, xml_text, lr.stdout, stats,
                                     r.stdout + r.stderr))
        checked.append(name)
    return errors, checked, skipped, stats


def main():
    argv = sys.argv[1:]
    if "--self-test" in argv:
        sys.exit(self_test())
    exe = default_exe()
    if "--exe" in argv:
        exe = argv[argv.index("--exe") + 1]
    errors, checked, skipped, stats = audit(exe)
    errors.extend(coverage_errors(stats))
    if errors:
        for e in errors:
            print("[FAIL] " + e)
        print("源音高守卫失败：%d 处" % len(errors))
        return 1
    print("源音高守卫通过：核过 %d 份 / 源侧 %d 个音符 / 谱面 %d 个音高 / "
          "按声明扣除 %d 个（鼓件音·截断）/ 整八度折回 %d 份 / "
          "弯音素材 %d 份 %d 个音逐颗对账 / "
          "未核 %d 份（损坏 chunk %d · 无音符 %d）"
          % (stats["pieces"], stats["src_notes"], stats["xml_notes"],
             stats["drum_drops"], stats["fold"], stats["bend_pieces"],
             stats["bend_notes"], stats["skipped"], stats["skip_name"],
             stats["rc3"]))
    for s in skipped:
        print("  未核：" + s)
    return 0


def self_test():
    total = fails = 0

    def ck(ok, label):
        nonlocal total, fails
        total += 1
        if not ok:
            fails += 1
            print("  [FAIL] " + label)
        else:
            print("  [PASS] " + label)

    def xnote(step, octave, alter=None):
        inner = "<pitch><step>%s</step>" % step
        if alter is not None:
            inner += "<alter>%s</alter>" % alter
        inner += "<octave>%d</octave></pitch><duration>1</duration>" % octave
        return "<note>%s</note>" % inner

    st = new_stats()
    # 1) 完全一致
    errs = audit_pair("t1", [(0, 0, 60), (0, 0, 64)],
                      "<part>" + xnote("C", 4) + xnote("E", 4) + "</part>",
                      "轨道列表 (format 1, 共 1 轨):\n", st)
    ck(not errs, "源与谱面一致时不报错：%r" % (errs,))
    # 2) 谱面多一个源文件没有的音
    errs = audit_pair("t2", [(0, 0, 60)],
                      "<part>" + xnote("C", 4) + xnote("D", 4) + "</part>", "", st)
    ck(any("凭空多出" in e for e in errs), "谱面多音必须报：%r" % (errs,))
    # 3) 源有两个音、谱面只有一个、且没有任何声明
    errs = audit_pair("t3", [(0, 0, 60), (0, 0, 64)],
                      "<part>" + xnote("C", 4) + "</part>", "", st)
    ck(any("音符数对不上" in e for e in errs), "少音且无声明必须报：%r" % (errs,))
    # 4) 声明了鼓件音，正好少那几个
    errs = audit_pair("t4", [(0, 0, 60), (1, 9, 36)],
                      "<part>" + xnote("C", 4) + "</part>",
                      "  #1  \"Drums\"   鼓轨 (跳过 1 鼓件音)\n", st)
    ck(not errs, "声明跳过鼓件音时按声明扣减：%r" % (errs,))
    # 5) 声明数与实际丢弃数不符
    errs = audit_pair("t5", [(0, 0, 60), (1, 9, 36), (1, 9, 38)],
                      "<part>" + xnote("C", 4) + "</part>",
                      "  #1  \"Drums\"   鼓轨 (跳过 1 鼓件音)\n", st)
    ck(any("音符数对不上" in e for e in errs),
       "声明数与实际丢弃数不符必须报：%r" % (errs,))
    # 6) alter 换算 + 连音线续段不算新音
    xml = ("<part>" + xnote("C", 4, alter=1)
           + "<note><pitch><step>D</step><octave>4</octave></pitch>"
             '<tie type="stop"/></note></part>')
    got = xml_pitches(xml)
    ck(dict(got) == {61: 1}, "alter 与 tie 续段的读法：%r" % (dict(got),))
    # 7) 空素材清单必须报未核（#33：0 份一致不是通过）
    empty = new_stats()
    ck(bool(coverage_errors(empty)), "零样本要报未核：%r" % (coverage_errors(empty),))
    # 8) 只有一两份也不算通过
    few = {"pieces": 3, "src_notes": 15}
    ck(bool(coverage_errors(few)), "少核一半要报未核：%r" % (coverage_errors(few),))
    # 9/10) 读入器本身也当产品代码验（#19）：重触键要分成两颗音，
    #        All Notes Off 落在音头上时那颗音长度为零、不算音。
    def vlq(v):
        out = bytearray([v & 0x7F])
        v >>= 7
        while v:
            out.insert(0, (v & 0x7F) | 0x80)
            v >>= 7
        return bytes(out)

    def smf0(events):
        body = b"".join(vlq(dt) + ev for dt, ev in events)
        body += vlq(0) + b"\xff\x2f\x00"
        return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) +
                b"MTrk" + struct.pack(">I", len(body)) + body)

    def parsed(events):
        fd, path = tempfile.mkstemp(suffix=".mid")
        os.close(fd)
        try:
            with open(path, "wb") as f:
                f.write(smf0(events))
            return parse_midi(path)
        finally:
            os.remove(path)

    sc = parsed([(0, b"\x90\x3c\x64"),     # C4 按下
                 (240, b"\x90\x3c\x64"),   # 没抬手又按下：前一颗在此收尾
                 (240, b"\x80\x3c\x00")])
    ck(len(sc["notes"]) == 2 and not sc["bends"],
       "读入器：重触键拆成两颗音（%r）" % (sc["notes"],))
    sc = parsed([(0, b"\x90\x3c\x64"), (0, b"\xb0\x7b\x00"),
                 (480, b"\x80\x3c\x00")])
    ck(not sc["notes"], "读入器：All Notes Off 落在音头上，长度为零不算音")
    sc = parsed([(0, b"\x90\x3c\x64"), (0, b"\xe0\x00\x40"),
                 (480, b"\x80\x3c\x00")])
    ck(len(sc["bends"]) == 1 and len(sc["notes"]) == 1,
       "读入器：弯音事件连值一起记下（音高判据据此按模型重算）")
    ck(sc["spans"] == [(0, 0, 60, 0, 480)],
       "读入器：记下发声区间（弯音按区间取平均要用）%r" % (sc["spans"],))

    # 11/12/13) 端口隔离与 RPN：这两件都决定「范围落到哪条弯音上」。
    sc = parsed([(0, b"\xff\x21\x01\x01"),    # MIDI Port = 1（meta 长度 1）
                 (0, b"\x90\x3c\x64"),
                 (0, b"\xe0\x00\x40"),
                 (480, b"\x80\x3c\x00")])
    ck([s[1] for s in sc["spans"]] == [16] and sc["bends"][0][1] == 16,
       "读入器：FF 21 端口把逻辑通道换成 port*16+ch（16）")
    sc = parsed([(0, b"\xb0\x65\x00"), (0, b"\xb0\x64\x00"),
                 (0, b"\xb0\x06\x0c"), (0, b"\x90\x3c\x64"),
                 (0, b"\xe0\x7f\x7f"), (480, b"\x80\x3c\x00")])
    ck(sc["ranges"] == [(0, 0, 12.0, 0)],
       "读入器：RPN 0 的 CC6 记成范围点（±12 半音）%r" % (sc["ranges"],))
    sc = parsed([(0, b"\xb0\x65\x00"), (0, b"\xb0\x64\x00"),
                 (0, b"\xb0\x06\x0c"), (0, b"\xb0\x26\x32"),
                 (0, b"\x90\x3c\x64"), (0, b"\xe0\x7f\x7f"),
                 (480, b"\x80\x3c\x00")])
    ck(abs(sc["ranges"][0][2] - 12.5) < 1e-9,
       "读入器：CC38 把范围精修到音分（12.5）%r" % (sc["ranges"],))

    # 14/15/16) 弯音模型：区间均值 / 保持值回落 / 重置到中心。
    evs = [(0, 0, 1.9998, 0), (100, 0, 0.0, 1)]
    ck(abs(bend_offset(evs, 0, 0, 200) - 0.9999) < 1e-6,
       "模型：区间内有两条事件取平均（+2 与 0 平均成 +1）")
    ck(abs(bend_offset(evs, 0, 100, 200)) < 1e-9,
       "模型：区间只罩住后一条时就是它的值（不是再回落）")
    ck(abs(bend_offset([(0, 0, 1.9998, 0)], 0, 480, 960) - 1.9998) < 1e-6,
       "模型：区间内没有事件时回落到音头之前的保持值（旧实现返回 0）")
    ck(bend_offset([(0, 0, 1.9998, 0), (1000, 0, 0.0, 1)], 0, 1200, 1440) == 0.0,
       "模型：重置到中心之后偏移为 0")
    ck(bend_offset([(0, 1, 1.9998, 0)], 0, 480, 960) == 0.0,
       "模型：别的通道的保持值不串台")

    # 21~25) CC121 把弯音轮归中（v1.235）：读入器、模型、判据三处都认得复位。
    sc = parsed([(0, b"\xb0\x65\x00"), (0, b"\xb0\x64\x00"),
                 (0, b"\xb0\x06\x0c"),          # RPN 0 = ±12
                 (0, b"\xe0\x7f\x7f"),          # 满弯 +12
                 (479, b"\xb0\x79\x00"),        # CC121 复位
                 (480, b"\x90\x3e\x64"), (960, b"\x80\x3e\x00")])
    ck([(t, v) for (t, c, v, s) in sc["bends"]] == [(0, 16383)] and
       sc["resets"] == [(479, 0)],
       "读入器：CC121 单独记成复位，不混进 0xE0 事件表 %r" % (sc["resets"],))
    evs = resolve_bend_ranges(sc)
    ck(abs(bend_offset(evs, 0, 0, 440) - 11.999) < 0.01 and
       abs(bend_offset(evs, 0, 480, 960, sc["resets"])) < 1e-9,
       "模型：CC121 前仍是 +12、之后归零（旧模型之后仍按满弯对账）")
    ck(bend_offset([(0, 0, 1.9998, 0)], 0, 0, 200, [(0, 0)]) == 1.9998,
       "模型：归中与弯音同 tick 时不参与区间均值（复位优先由回退处理）")
    sc = parsed([(0, b"\xe1\x7f\x7f"), (479, b"\xb0\x79\x00"),
                 (480, b"\x91\x3c\x64"), (960, b"\x81\x3c\x00")])
    evs = resolve_bend_ranges(sc)
    ck(abs(bend_offset(evs, 0, 480, 960, sc["resets"])) < 1e-9 and
       abs(bend_offset(evs, 1, 480, 960, sc["resets"]) - 1.9998) < 1e-4,
       "CC121 只归中本通道，另一通道的保持弯音还在")
    sc = parsed([(0, b"\xb0\x65\x00"), (0, b"\xb0\x64\x00"),
                 (0, b"\xb0\x79\x00"), (0, b"\xb0\x06\x0c"),
                 (0, b"\xe0\x7f\x7f"), (480, b"\x90\x3c\x64"),
                 (960, b"\x80\x3c\x00")])
    ck(not sc["ranges"] and
       abs(bend_offset(resolve_bend_ranges(sc), 0, 480, 960) - 1.9998) < 1e-4,
       "CC121 清空 RPN 选择器：孤立 CC6 不产生范围点，仍按默认 ±2")
    reset_sc = {"format": 1, "division": 480,
                "spans": [(0, 0, 60, 480, 960)],
                "bends": [(0, 0, 16383, 0)], "resets": [(479, 0)],
                "ranges": [(0, 0, 2.0, 0)], "notes": [(0, 0, 60)]}
    ck(not audit_bend("br1", reset_sc, "<part>" + xnote("C", 4) + "</part>",
                      "", new_stats()),
       "audit_bend：CC121 后归中，谱面记回 C4 时通过")
    ck(bool(audit_bend("br2", reset_sc, "<part>" + xnote("D", 4) + "</part>",
                       "", new_stats())),
       "audit_bend：CC121 后仍记 D4（旧行为）必须报错")

    # 17/18) 写端口径：`<octave>` 下界夹到 0，折回按整八度。
    ck(written_pitch(0, 0.0) == 12 and written_pitch(11, 0.0) == 23,
       "写端：音高 0~11 读回来要 +12（<octave> 夹在 0）")
    ck(fold_bend_pitch(108, 48.0) == 120 and fold_bend_pitch(36, -48.0) == 0,
       "写端：越出 0~127 按整八度折回（156→120 / −12→0）")
    ck(fold_bend_pitch(60, -0.4) == 60 and fold_bend_pitch(62, 1.9998) == 64,
       "写端：不足半音不动、够半音才修正")

    # 19) 弯音那一类退回「未核」要报出来（#33：通过行不许容下 0 份）。
    few_bend = {"pieces": 130, "src_notes": 2213, "bend_pieces": 0,
                "bend_notes": 0}
    ck(any("弯音" in e for e in coverage_errors(few_bend)),
       "弯音素材 0 份必须报未核：%r" % (coverage_errors(few_bend),))
    ok_bend = {"pieces": 130, "src_notes": 2213, "bend_pieces": 11,
               "bend_notes": 105}
    ck(not coverage_errors(ok_bend), "实测数达标时不报未核")

    # 20) audit_bend 的正反两面：模型与谱面相等才通过，差一颗就红。
    good = {"format": 1, "division": 480,
            "spans": [(0, 0, 60, 0, 480)], "bends": [(0, 0, 16383, 0)],
            "ranges": [(0, 0, 2.0, 0)], "notes": [(0, 0, 60)]}
    ck(not audit_bend("b1", good, "<part>" + xnote("D", 4) + "</part>", "",
                      new_stats()),
       "audit_bend：+2 保持弯音记成 D4 时通过")
    ck(bool(audit_bend("b2", good, "<part>" + xnote("C", 4) + "</part>", "",
                       new_stats())),
       "audit_bend：谱面漏了弯音修正必须报")

    print("  自测：共 %d 项，失败 %d 项" % (total, fails))
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
