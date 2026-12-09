#!/usr/bin/env python3
"""跨端音高一致性守卫（v1.214.0）。

同一首曲子会被画成三样东西：文本谱、HTML、MusicXML。其中 **谱面**（MusicXML 的
`<pitch>`）与 **试听**（HTML 播放器的 PLAY JSON）是两条完全独立的代码路径：

  * MusicXML 走 `renderMusicXml()`，音高由 `<step>/<alter>/<octave>` 三个字段
    共同表达，读谱软件按「(octave+1)*12 + 音级 + alter」换算回音高；
  * 试听走 `renderHtml()` 的 `M2J_PLAY.notes`，第 3 位直接是 MIDI 音号，
    播放器按 `440 * 2^((pitch-69)/12)` 合成。

两条路径各自都对、合起来却可能不一致：v1.213.0 的倚音缺陷就是这样——谱面写的是
弯音修正后的 E4，试听按倚音自己的窗口播 D4，**同一颗音在两个地方是两个音高**，
而当时没有任何常驻守护在看这件事，是靠人眼比对 `--grace-bend-after` 的输出才发现的。

本脚本把这条不变量钉死：**同一份文件，MusicXML 里每个音的起点的音高多重集，
必须等于 PLAY JSON 的音高多重集**。

v1.250.0 起同一条腿上看**第二列**：PLAY 的 `[起点 tick, 时值 tick]` 与 MusicXML
每个音的 `<duration>`（连音线续段合成一段后）必须逐个相等。两列分开记实测量、
分开报未核——音高对了不等于时值对了，反过来也一样。

两处必须绕开的「看起来像不一致、其实是设计」（时值那一列还有第三处，见下文）：

  1. **连音线续段**：一个跨小节的长音会被写成「`<tie type="start">` 的正段 +
     `<tie type="stop">` 的续段」，续段是同一个音的后半截，不是新音。不跳过它，
     `absurd_meter.mid` 的 5 个音会变成 260 个 `<pitch>`，看起来像谱面凭空多音。
  2. **整八度折回**（v1.96 / v1.204 / v1.210）：低于 C0、或弯音修正后越出 MIDI
     0~127 的音，按整八度折回记谱（音级不变），谱面与试听的八度因此不同。这类
     差只允许出现在 `OCTAVE_FOLD_ALLOWED` 里点名的素材上——**不按形状放行**，
     否则以后真的八度分叉也会被这条规则吞掉；新素材若是设计内的折回，把名字加
     进放行表并把理由写清楚。

用法：
  python tests/check_xml_player_pitch.py                # 校验全部 fixture
  python tests/check_xml_player_pitch.py --self-test    # 纯逻辑自测（不需要 exe）
  python tests/check_xml_player_pitch.py --exe PATH     # 指定可执行文件
"""
import collections
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

# 音级 → 半音偏移（C=0 … B=11）
STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}

# 整八度折回属设计（见文件头注释）。只认名字，不认形状。
OCTAVE_FOLD_ALLOWED = {"bend_octave.mid", "pitch0.mid"}

# 顶层素材的规模硬约束（edge/ 另算）。空清单时「0 份一致 / 0 份未核」
# 两边都为空，比较本身成立却什么都没核——v1.230 起直接报未核（#33）。
MIN_FIXTURES = 130

# 时值那一列的下限（v1.250.0）：130 份里 5 份带倚音不核（口径不同，见上文），
# 实测 125 份 / 1832 颗。下限留出余量，但必须挡住「一份都没核也照样通过」。
MIN_TIMING_PIECES = 120
MIN_TIMING_NOTES = 1750

NOTE_RE = re.compile(r"<note(?:\s[^>]*)?>(.*?)</note>", re.S)
PITCH_RE = re.compile(r"<pitch>(.*?)</pitch>", re.S)
STEP_RE = re.compile(r"<step>([A-G])</step>")
ALTER_RE = re.compile(r"<alter>(-?\d+(?:\.\d+)?)</alter>")
OCTAVE_RE = re.compile(r"<octave>(-?\d+)</octave>")
TIE_STOP_RE = re.compile(r'<tie[^>]*\btype="stop"')
PLAY_RE = re.compile(r"var M2J_PLAY = (\{.*?\});", re.S)


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


def fmt_pitches(counter, limit=6):
    """把音高多重集印成「60×2, 62」这种短串（只印前几项，够定位就行）。"""
    items = counter.most_common(limit)
    if not items:
        return "无"
    return ", ".join("%d%s" % (k, "×%d" % v if v > 1 else "") for k, v in items)


def xml_pitches(text):
    """MusicXML 里「每个音的起点」的音高多重集（MIDI 音号）→ (Counter, errors)。

    休止符（无 `<pitch>`）与连音线续段（`<tie type="stop">`）不计。
    """
    counter = collections.Counter()
    errs = []
    for body in NOTE_RE.findall(text):
        pm = PITCH_RE.search(body)
        if not pm:
            continue                                  # 休止符，不是音
        if TIE_STOP_RE.search(body):
            continue                                  # 连音线续段，不是新音
        blk = pm.group(1)
        ms, mo = STEP_RE.search(blk), OCTAVE_RE.search(blk)
        if not ms or not mo:
            errs.append("<pitch> 缺 <step> 或 <octave>：%s" % blk.strip()[:60])
            continue
        ma = ALTER_RE.search(blk)
        alter = ma.group(1) if ma else "0"
        if "." in alter:
            # 微分音在这里没法换算成整数 MIDI 音号，报出来而不是悄悄丢掉。
            errs.append("非整数 <alter>（换算不成 MIDI 音号）：%s" % blk.strip()[:60])
            continue
        octave = int(mo.group(1))
        if not 0 <= octave <= 9:
            errs.append("<octave> 越出 0~9：%d" % octave)
            continue
        counter[(octave + 1) * 12 + STEP[ms.group(1)] + int(alter)] += 1
    return counter, errs


def play_pitches(text):
    """网页 PLAY JSON 的音高多重集 → (Counter 或 None, errors)。"""
    m = PLAY_RE.search(text)
    if not m:
        return None, ["网页里找不到 M2J_PLAY 播放数据（--player 没生效？）"]
    try:
        data = json.loads(m.group(1))
    except ValueError as e:
        return None, ["M2J_PLAY 解析失败：%s" % e]
    notes = data.get("notes") or []
    if not notes:
        return None, ["PLAY 的 notes 为空（点播放会没声音）"]
    counter = collections.Counter()
    errs = []
    for n in notes:
        if not isinstance(n, list) or len(n) < 3 or not isinstance(n[2], int):
            errs.append("播放数据里有缺音高的音：%r" % (n,))
            continue
        counter[n[2]] += 1
    return counter, errs


# ---------------------------------------------------------------------------
# 时值那一列（v1.250.0）：谱面每个音的「起点 + 时值」vs 试听 PLAY 的 [起点, 时值]
#
# 音高那一列已经钉住了「唱哪个音」，但 PLAY 的第 1、2 位（起点 tick / 时值 tick）
# 一直没有尺子：它们与 MusicXML 的 `<duration>` 是同一次量化结果的两个出口，
# 一处改了另一处没改（跨小节拆段、门限还原、小节末补齐、同轨分声部），谱面照样
# 好看、听起来却与谱上写的不是一回事。判据是**逐个相等**，口径三条：
#
#   * **连音线合成一段**：跨小节的长音被写成「正段 + tie stop 续段」，试听是
#     一整颗；不合成的话每颗长音都差一截。
#   * **音高只按音级参与**：整八度折回（低于 C0 / 弯音越界）会改音高但不改
#     起点与时值，而绝对值那一轴由同一条腿的音高判据管——一条判据只管一件事
#     （#57）。所以配对键是 (起点, 时值, 音高 % 12)。
#   * **带倚音的份不核**：倚音在谱面上画在主音位置（`<grace/>` 没有
#     `<duration>`），试听按它自己的音头播（差 1/24 拍），两条口径本来就不同
#     ——这不是缺陷，是记谱表达与发声时刻的差别（#59）。跳过的份数与原因要
#     单独报，不能混进「通过」（#36）。
# ---------------------------------------------------------------------------
MEASURE_RE = re.compile(r"<measure\b[^>]*>(.*?)</measure>", re.S)
PART_RE = re.compile(r"<part\b[^>]*>(.*?)</part>", re.S)
DURATION_RE = re.compile(r"<duration>([^<]+)</duration>")
DIVISIONS_RE = re.compile(r"<divisions>([^<]+)</divisions>")
VOICE_RE = re.compile(r"<voice>([^<]+)</voice>")
MEAS_TOKEN_RE = re.compile(
    r"<note(?:\s[^>]*)?>(.*?)</note>|<backup>(.*?)</backup>|<forward>(.*?)</forward>",
    re.S)


def decimal(text):
    """MusicXML 的十进制数（`<duration>` / `<divisions>` 可能是 "480.0"）。"""
    try:
        return float(text.strip())
    except (TypeError, ValueError):
        return None


def xml_spans(text):
    """MusicXML → (spans, divisions, errors)。

    spans 的每一项是 (起点 tick, 时值 tick, MIDI 音高, tie_start, tie_stop,
    grace, voice)。voice 是第 7 位：连音线按声部配对，缺 <voice> 的片段用空串。
    起点是**绝对** tick：按 `<measure>` 逐小节累加，小节内按文档顺序走时间游标
    （`<chord/>` 不推进、`<grace/>` 不推进、`<backup>` 回退、`<forward>` 前进）。
    小节长度取这个小节游标到达的**最大值**——多声部用 `<backup>` 回到小节头，
    终值才是真长度。

    两处**必须**按文档顺序、按 part 分开算（v1.250 取证时各错了一版）：
      * `<backup>` 不能在「先把所有 `<note>` 加起来」之后再减，那样每遇到
        一次 backup 就多算一整段，后面的小节起点整段前移；
      * 每个 `<part>` 的小节起点各自从 0 开始：MusicXML 是并行声部，不是
        接续的曲子，混在一起算第二轨会整段偏移。
    """
    dm = DIVISIONS_RE.search(text)
    divisions = decimal(dm.group(1)) if dm else None
    spans, errs = [], []
    bodies = PART_RE.findall(text) or [text]
    for pbody in bodies:
        base = 0
        for mbody in MEASURE_RE.findall(pbody):
            cur = 0
            last_onset = 0
            maxcur = 0
            for m in MEAS_TOKEN_RE.finditer(mbody):
                body = m.group(1)
                if body is None:
                    inner = m.group(2) if m.group(2) is not None else m.group(3)
                    dd = DURATION_RE.search(inner)
                    step = decimal(dd.group(1)) if dd else None
                    if step is None:
                        errs.append("<backup>/<forward> 缺 <duration>：%s"
                                    % inner.strip()[:40])
                        continue
                    cur += -step if m.group(2) is not None else step
                    maxcur = max(maxcur, cur)
                    continue
                dd = DURATION_RE.search(body)
                grace = "<grace" in body
                if dd is None and not grace:
                    errs.append("音缺 <duration> 也不是倚音：%s" % body.strip()[:60])
                    continue
                dur = 0.0 if dd is None else decimal(dd.group(1))
                if dur is None:
                    errs.append("<duration> 不是十进制数：%s" % dd.group(1)[:20])
                    continue
                pm = PITCH_RE.search(body)
                if "<chord/>" in body:
                    onset = last_onset
                else:
                    onset = cur
                    if not grace:
                        cur += dur
                    last_onset = onset
                maxcur = max(maxcur, cur)
                if not pm:
                    continue                     # 休止符，不是音
                blk = pm.group(1)
                ms, mo = STEP_RE.search(blk), OCTAVE_RE.search(blk)
                if not ms or not mo:
                    errs.append("<pitch> 缺 <step> 或 <octave>：%s" % blk.strip()[:60])
                    continue
                ma = ALTER_RE.search(blk)
                alter = ma.group(1) if ma else "0"
                if "." in alter:
                    errs.append("非整数 <alter>（换算不成 MIDI 音号）：%s"
                                % blk.strip()[:60])
                    continue
                octave = int(mo.group(1))
                if not 0 <= octave <= 9:
                    errs.append("<octave> 越出 0~9：%d" % octave)
                    continue
                pitch = (octave + 1) * 12 + STEP[ms.group(1)] + int(alter)
                vm = VOICE_RE.search(body)
                spans.append((base + onset, dur, pitch,
                              '<tie type="start"/>' in body,
                              '<tie type="stop"/>' in body, grace,
                              vm.group(1).strip() if vm else ""))
            base += maxcur
    return spans, divisions, errs


def merge_spans(spans):
    """把 tie start → stop 合成一段：时值相加，只留起点。

    配对键是 **(voice, 音高, 期望结束 tick)**——连音线首尾相接，stop 的起点必须
    等于某个开着的段的终点。只按音高配对不够：同轨双声部里同一个低音可能同时
    开着两条 tie（比如「7200 起 1440」与「9000 起 720」），而续段在文档里可能
    晚于后一条，按音高只存一个下标就会把续段加到错的那一段上（v1.250 取证时
    实测两份样本因此报假红）。

    v1.251 再补 voice：两条**不同声部**的 tie 链可能同音高、且恰好在同一 tick
    收尾（CI 的 poly p016：声部 1 的 344/136 → 480/144 → 624/8 与声部 3 的
    504/96 → 600/24 → 624/12 都在 624 收尾）。不带 voice 的键会让后开的那条
    覆盖先开的，前一条的续段无人认领——谱面凭空多一颗短音，判据报假红。
    没有 <voice> 的合成片段用空串，老用例的形状不变。
    """
    merged, open_at = [], {}
    for span in spans:
        onset, dur, pitch, ts, te, grace = span[:6]
        voice = span[6] if len(span) > 6 else ""
        key = (voice, pitch, onset)
        if te and key in open_at:
            idx = open_at.pop(key)
            merged[idx][1] += dur
            if ts:
                open_at[(voice, pitch, onset + dur)] = idx
            continue
        merged.append([onset, dur, pitch])
        if ts:
            open_at[(voice, pitch, onset + dur)] = len(merged) - 1
    return merged


def play_notes(text):
    """网页 PLAY JSON 的音 → (list 或 None, divisions, errors)。

    每一项留 [起点 tick, 时值 tick, 音高]。`play_pitches()` 只关心第 3 位；
    时值判据要前两位，所以两处共用同一段 JSON 校验，不各写一份（#21）。
    """
    m = PLAY_RE.search(text)
    if not m:
        return None, None, ["网页里找不到 M2J_PLAY 播放数据（--player 没生效？）"]
    try:
        data = json.loads(m.group(1))
    except ValueError as e:
        return None, None, ["M2J_PLAY 解析失败：%s" % e]
    notes = data.get("notes") or []
    if not notes:
        return None, None, ["PLAY 的 notes 为空（点播放会没声音）"]
    div = data.get("division")
    if not isinstance(div, int) or div <= 0:
        div = None
    errs, out = [], []
    for n in notes:
        if not isinstance(n, list) or len(n) < 3 or not isinstance(n[2], int):
            errs.append("播放数据里有缺音高的音：%r" % (n,))
            continue
        if not isinstance(n[0], int) or not isinstance(n[1], int):
            errs.append("播放数据里的起点 / 时值不是整数 tick：%r" % (n,))
            continue
        out.append([n[0], n[1], n[2]])
    return out, div, errs


def fmt_spans(items, limit=3):
    """把 (起点, 时值, 音级) 印成短串，够定位就行。"""
    shown = sorted(items)[:limit]
    if not shown:
        return "无"
    return ", ".join("起%d/值%d/级%d" % (o, d, p) for (o, d, p) in shown)


def timing_pair(name, xml_text, html_text, stats=None):
    """谱面的「起点 + 时值」vs 试听的「起点 + 时值」→ (错误列表, 未核原因)。

    未核原因不是错误：它是「这一份的两条口径本来就不同，判据不该在这里下结论」。
    调用方要把它单独报出来，并让覆盖率判据看见（否则全都没核也照样印通过）。
    """
    errs = []
    spans, divisions, xe = xml_spans(xml_text)
    errs.extend("%s: %s" % (name, e) for e in xe)
    notes, pdiv, he = play_notes(html_text)
    errs.extend("%s: %s" % (name, e) for e in he)
    if notes is None:
        return errs, None
    if divisions is None:
        errs.append("%s: MusicXML 没有 <divisions>，谱面时值的单位不明" % name)
        return errs, None
    if pdiv is not None and abs(pdiv - divisions) > 1e-9:
        errs.append("%s: division 不一致（谱面 %s / 试听 %s），两份的时间单位不同，"
                    "时值不可比" % (name, divisions, pdiv))
        return errs, None
    graces = [s for s in spans if s[5]]
    if graces:
        return errs, "带 %d 颗倚音（谱面画在主音上、试听按自己的音头，两条口径不同）" \
            % len(graces)
    want = [(int(round(o)), int(round(d)), int(p) % 12)
            for (o, d, p) in merge_spans(spans)]
    got = [(n[0], n[1], n[2] % 12) for n in notes]
    if stats is not None:
        stats["timing_notes"] = stats.get("timing_notes", 0) + len(want)
    if sorted(want) == sorted(got):
        if stats is not None:
            stats["timing_pieces"] = stats.get("timing_pieces", 0) + 1
        return errs, None
    a, b = collections.Counter(want), collections.Counter(got)
    errs.append("%s: 试听与谱面的起点 / 时值不一致（谱面 %d 颗 / 试听 %d 颗）；"
                "只在谱面 %s；只在试听 %s"
                % (name, len(want), len(got), fmt_spans((a - b).elements()),
                   fmt_spans((b - a).elements())))
    return errs, None


def pitch_classes(counter):
    return collections.Counter(k % 12 for k in counter.elements())


def is_octave_fold(notated, sounding):
    """只差整八度：音数相同、每个音级的个数也相同。"""
    return (sum(notated.values()) == sum(sounding.values())
            and pitch_classes(notated) == pitch_classes(sounding))


def new_stats():
    """真核过多少颗音：通过行与空转判据都按这个数说话。

    `timing_*` 是 v1.250.0 加的那一列（起点 / 时值），与音高那两格分开计——
    同一份文件的两条判据各有各的实测量，混在一个计数器里归因就会错（#18）。
    """
    return {"xml_notes": 0, "sounding_notes": 0,
            "timing_pieces": 0, "timing_notes": 0, "timing_skipped": 0}


def coverage_errors(files, checked, skipped, stats=None):
    """零样本 / 清单缩水时报未核，不许用「0 份一致」冒充通过。"""
    errs = []
    if len(files) < MIN_FIXTURES:
        errs.append("素材清单只有 %d 份（至少 %d 份），本次未核"
                    % (len(files), MIN_FIXTURES))
    if not checked:
        errs.append("没有核过任何素材（未核 %d 份），本次未核" % len(skipped))
    if stats is not None:
        if stats.get("xml_notes", 0) == 0:
            errs.append("MusicXML 里一颗可换算的音都没有，本次未核音高")
        if stats.get("timing_pieces", 0) < MIN_TIMING_PIECES:
            errs.append("时值只核过 %d 份（下限 %d）：起点 / 时值这一列本次未覆盖"
                        % (stats.get("timing_pieces", 0), MIN_TIMING_PIECES))
        if stats.get("timing_notes", 0) < MIN_TIMING_NOTES:
            errs.append("时值只核到 %d 颗音（下限 %d）"
                        % (stats.get("timing_notes", 0), MIN_TIMING_NOTES))
    return errs


def audit_pair(name, xml_text, html_text, stats=None, allow_fold=None):
    """比对一份文件的谱面与试听，返回错误列表（空 = 一致）。

    `allow_fold` 决定「只差整八度」怎么办，两种调用方各有一条口径：

      * `None`（默认，fixture 口径）：按名字查 `OCTAVE_FOLD_ALLOWED`。素材是
        手写的，谁需要折回、为什么需要，人说得清，所以只放行点名的那些；
      * `False`（随机小曲口径）：一律不放行。那边的音域由生成器圈定（旋律
        60~72、低音根音再低两个八度），**够不到**低于 C0 或越界折回的条件，
        真出现整八度差就只能是三端分叉——这时候给「把它加进放行表」的建议是
        错的，会把一处真分叉糊成设计。
    """
    errs = []
    notated, xe = xml_pitches(xml_text)
    sounding, he = play_pitches(html_text)
    if stats is not None:
        stats["xml_notes"] += sum(notated.values())
        stats["sounding_notes"] += sum(sounding.values()) if sounding else 0
    errs.extend("%s: %s" % (name, e) for e in xe)
    errs.extend("%s: %s" % (name, e) for e in he)
    if sounding is None:
        return errs
    if notated == sounding:
        return errs
    if is_octave_fold(notated, sounding):
        if allow_fold is None and name in OCTAVE_FOLD_ALLOWED:
            return errs                              # 设计内：整八度折回
        if allow_fold is False:
            errs.append("%s: 谱面与试听只差整八度（%d 音）。这一份是生成出来的"
                        "小曲，音域由生成器圈定、够不到折回的条件，只差整八度"
                        "就是三端音高分叉" % (name, sum(notated.values())))
        else:
            errs.append("%s: 谱面与试听只差整八度（%d 音）。整八度折回本身是设计"
                        "（低于 C0 / 弯音修正越界按整八度记谱），但这份素材不在"
                        "放行表里——确属设计就把名字加进 OCTAVE_FOLD_ALLOWED 并"
                        "写清理由，否则这就是三端音高分叉"
                        % (name, sum(notated.values())))
        return errs
    errs.append("%s: 音高多重集不一致（谱面 %d 音 / 试听 %d 音）；只在谱面有 %s；"
                "只在试听有 %s"
                % (name, sum(notated.values()), sum(sounding.values()),
                   fmt_pitches(notated - sounding), fmt_pitches(sounding - notated)))
    return errs


def fixtures():
    """顶层素材 + edge/ 边界素材（两套语料都参与）。"""
    top = sorted(glob.glob(os.path.join(FIX, "*.mid")))
    edge = sorted(glob.glob(os.path.join(FIX, "edge", "*.mid")))
    return top + edge


def render(exe, mid, tmp, tag):
    """导出 MusicXML 与带播放器的 HTML，返回 (xml 文本, html 文本, rc) 或 None。"""
    xml_path = os.path.join(tmp, tag + ".xml")
    html_path = os.path.join(tmp, tag + ".html")
    r = subprocess.run([exe, mid, "--musicxml", xml_path, "--html", html_path, "--player"],
                       capture_output=True)
    if r.returncode != 0:
        return None, None, r.returncode
    try:
        with open(xml_path, encoding="utf-8", errors="replace") as f:
            xml_text = f.read()
        with open(html_path, encoding="utf-8", errors="replace") as f:
            html_text = f.read()
    except OSError as e:
        return None, None, "读不出来：%s" % e
    return xml_text, html_text, 0


def audit(exe, stats=None):
    """返回 (errors, checked, skipped, timing_skipped)。

    `skipped` 是整份未核（没提取到音符 / 导出失败）；`timing_skipped` 只表示
    **时值那一列**未核——音高还是核过的，两种情况不能混成一句话（#36）。
    """
    errors, checked, skipped, timing_skipped = [], [], [], []
    stats = new_stats() if stats is None else stats
    tmp = tempfile.mkdtemp(prefix="m2j-pitch-")
    files = fixtures()
    for i, path in enumerate(files):
        name = os.path.basename(path)
        xml_text, html_text, rc = render(exe, path, tmp, "f%d" % i)
        if rc == 3:
            # rc=3 是「未提取到音符」（退化 MIDI），没有音自然没有音高可比。
            skipped.append("%s: 未提取到音符（rc=3）" % name)
            continue
        if rc != 0:
            errors.append("%s: 导出失败（rc=%r）" % (name, rc))
            continue
        errors.extend(audit_pair(name, xml_text, html_text, stats))
        terr, tskip = timing_pair(name, xml_text, html_text, stats)
        errors.extend(terr)
        if tskip:
            stats["timing_skipped"] += 1
            timing_skipped.append("%s: 时值未核——%s" % (name, tskip))
        checked.append(name)
    return errors, checked, skipped, timing_skipped


# ---------------------------------------------------------------------------
# 纯逻辑自测：不需要 exe，用合成的 MusicXML / PLAY 片段覆盖判据的每个分支。
# ---------------------------------------------------------------------------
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

    def xnote(step, octave, alter=None, tie=None, chord=False):
        inner = "<chord/>" if chord else ""
        inner += "<pitch><step>%s</step>" % step
        if alter is not None:
            inner += "<alter>%s</alter>" % alter
        inner += "<octave>%d</octave></pitch><duration>1</duration>" % octave
        if tie == "start":
            inner += '<tie type="start"/>'
        elif tie == "stop":
            inner += '<tie type="stop"/>'
        return "<note>%s</note>" % inner

    def xrest():
        return "<note><rest/><duration>1</duration></note>"

    def xml(*notes):
        return ("<?xml version=\"1.0\"?><score-partwise><part id=\"P1\">"
                "<measure number=\"1\">" + "".join(notes) +
                "</measure></part></score-partwise>")

    def html(*pitches):
        notes = [[0, 1, p, 0, 96] for p in pitches]
        return ('<script>var M2J_PLAY = {"notes": %s, "tempo": []};</script>'
                % json.dumps(notes))

    # ① 基本换算：C4 = 60，黑键靠 <alter> 抬高
    c, e = xml_pitches(xml(xnote("C", 4), xnote("C", 4, 1), xnote("B", 3), xnote("C", 0)))
    ck(not e, "合法 <pitch> 不报错: %r" % (e,))
    ck(sorted(c) == [12, 59, 60, 61] and all(v == 1 for v in c.values()),
       "C0=12 / B3=59 / C4=60 / #C4=61，实际: %r" % (dict(c),))

    # ② 休止符不进多重集
    c, e = xml_pitches(xml(xnote("C", 4), xrest()))
    ck(dict(c) == {60: 1} and not e, "休止符不计入音高: %r" % (dict(c),))

    # ③ 连音线续段不算新音（absurd_meter.mid 的 5 音变 260 个 <pitch> 就是这个坑）
    c, e = xml_pitches(xml(xnote("C", 4, tie="start"), xnote("C", 4, tie="stop"),
                           xnote("C", 4, tie="stop")))
    ck(dict(c) == {60: 1}, "连音线续段（tie stop）只算一次: %r" % (dict(c),))

    # ④ 同音重复（非连音线）照数，和弦各音照数
    c, e = xml_pitches(xml(xnote("C", 4), xnote("C", 4),
                           xnote("E", 4, chord=True), xnote("G", 4, chord=True)))
    ck(dict(c) == {60: 2, 64: 1, 67: 1}, "重复同音与和弦逐音计数: %r" % (dict(c),))

    # ⑤ 坏 <pitch> 要报出来，不许悄悄跳过
    c, e = xml_pitches(xml("<note><pitch><step>C</step></pitch></note>"))
    ck(any("缺 <step> 或 <octave>" in x for x in e), "缺 <octave> 报错: %r" % (e,))
    c, e = xml_pitches(xml(xnote("C", 4, alter="0.5")))
    ck(any("非整数 <alter>" in x for x in e), "微分音 <alter> 报错: %r" % (e,))
    c, e = xml_pitches(xml(xnote("C", 12)))
    ck(any("越出 0~9" in x for x in e), "<octave> 越界报错: %r" % (e,))

    # ⑥ PLAY 侧：正常、缺音高、无 JSON、空 notes
    c, e = play_pitches(html(60, 62, 62))
    ck(dict(c) == {60: 1, 62: 2} and not e, "PLAY 音高逐音计数: %r" % (dict(c),))
    c, e = play_pitches('<script>var M2J_PLAY = {"notes": [[0, 1], [0, 1, "60"]]};</script>')
    ck(len(e) == 2, "PLAY 里缺音高 / 非整数音高各报一条: %r" % (e,))
    # 音高 0 是合法值（pitch0.mid），不能被「假值」判据误杀。
    c, e = play_pitches(html(0, 127))
    ck(dict(c) == {0: 1, 127: 1} and not e, "音高 0 / 127 是合法值: %r" % (dict(c),))
    c, e = play_pitches("<html>没有播放器</html>")
    ck(c is None and any("找不到 M2J_PLAY" in x for x in e),
       "缺 M2J_PLAY 报错: %r" % (e,))
    c, e = play_pitches('<script>var M2J_PLAY = {"notes": []};</script>')
    ck(c is None and any("notes 为空" in x for x in e), "空 notes 报错: %r" % (e,))

    # ⑦ 整八度折回：形状判定 + 只放行点名素材
    a = collections.Counter({48: 1, 55: 1})
    b = collections.Counter({60: 1, 67: 1})
    ck(is_octave_fold(a, b), "整八度不同判为折回")
    ck(not is_octave_fold(a, collections.Counter({60: 1, 68: 1})), "音级不同不算折回")
    ck(not is_octave_fold(a, collections.Counter({60: 1})), "音数不同不算折回")

    # ⑧ 完整比对：一致 / 折回（放行与不放行）/ 真实分叉
    ck(not audit_pair("x.mid", xml(xnote("C", 4)), html(60)), "一致时不报错")
    ck(not audit_pair("pitch0.mid", xml(xnote("C", 4)), html(48)),
       "放行表里的素材差整八度不报错")
    errs = audit_pair("new.mid", xml(xnote("C", 4)), html(48))
    ck(len(errs) == 1 and "只差整八度" in errs[0] and "OCTAVE_FOLD_ALLOWED" in errs[0],
       "不在放行表里差整八度要报错，且给出放行办法: %r" % (errs,))
    errs = audit_pair("x.mid", xml(xnote("C", 4), xnote("E", 4)), html(60, 65))
    ck(len(errs) == 1 and "音高多重集不一致" in errs[0] and "只在试听有 65" in errs[0],
       "真实分叉要指出多出来的是哪个音: %r" % (errs,))
    # v1.248.0：随机小曲口径（allow_fold=False）连点名素材也不放行，且不给
    # 「把它加进放行表」的建议——那边的音域由生成器圈定，折回不可能是设计。
    errs = audit_pair("pitch0.mid", xml(xnote("C", 4)), html(48), allow_fold=False)
    ck(len(errs) == 1 and "只差整八度" in errs[0] and "OCTAVE_FOLD_ALLOWED" not in errs[0],
       "不放行口径下点名素材差整八度也要报错，且不提放行表: %r" % (errs,))
    ck(not audit_pair("pitch0.mid", xml(xnote("C", 4)), html(60), allow_fold=False),
       "不放行口径不影响真正一致的样本")

    # ⑨ 素材清单：顶层 + edge/ 都要在，且放行表里的名字真的存在
    names = {os.path.basename(p) for p in fixtures()}
    ck(len(names) >= 130, "素材清单至少 130 份（%d）" % len(names))
    missing = OCTAVE_FOLD_ALLOWED - names
    ck(not missing, "放行表里的素材名都真实存在（缺: %r）" % (missing,))

    # ⑩ v1.230：零样本不能算通过。空清单 / 空核过 / 两侧一个音都没有。
    # v1.250 起时值那一列各有两条下限，空统计要报 3 + 2 = 5 条——判据加了，
    # 这个数也得跟着加，否则「空统计」那条判据就少报两条还照样绿（#57 的教训）。
    st = new_stats()
    empty = coverage_errors([], [], [], st)
    ck(len(empty) == 5,
       "空清单 / 零核过 / 零音高 / 时值两条下限都报未核，实报 %d 条: %r"
       % (len(empty), empty))
    ck(any("时值只核过" in e for e in empty) and any("时值只核到" in e for e in empty),
       "空统计里时值那两条要在（不能只说音高）: %r" % (empty,))
    ck(coverage_errors(["x.mid"] * MIN_FIXTURES, ["x.mid"], [], st),
       "谱面一颗音都没有时报未核")
    st["xml_notes"] = 1
    st["sounding_notes"] = 1
    st["timing_pieces"] = MIN_TIMING_PIECES
    st["timing_notes"] = MIN_TIMING_NOTES
    ck(coverage_errors(["x.mid"] * MIN_FIXTURES, ["x.mid"], [], st) == [],
       "有样本且清单足量时 coverage 不误报")
    ck(coverage_errors(["x.mid"] * (MIN_FIXTURES - 1), ["x.mid"], [], st),
       "素材清单缩水到阈值以下报未核")
    short = dict(st)
    short["timing_pieces"] = MIN_TIMING_PIECES - 1
    ck(any("时值只核过" in e for e in coverage_errors(
        ["x.mid"] * MIN_FIXTURES, ["x.mid"], [], short)),
       "时值核过的份数掉到下限以下要报未核，不许用音高那列的成绩冒充")

    # ⑪ v1.250.0：时值那一列（起点 / 时值）。上面 ①~⑩ 都只看音高。
    def mx(*notes):
        """一份单声部谱（divisions 与 duration 由调用方写死）。"""
        return ("<?xml version=\"1.0\"?><score-partwise><part id=\"P1\">"
                "<measure number=\"1\"><attributes><divisions>480</divisions>"
                "</attributes>" + "".join(notes) +
                "</measure></part></score-partwise>")

    def nt(step, octave, dur, tie=None, chord=False, grace=False, voice=None):
        inner = "<grace/>" if grace else ""
        inner += "<chord/>" if chord else ""
        inner += "<pitch><step>%s</step><octave>%d</octave></pitch>" % (step, octave)
        if voice is not None:
            inner += "<voice>%d</voice>" % voice
        if not grace:
            inner += "<duration>%d</duration>" % dur
        if tie == "start":
            inner += '<tie type="start"/>'
        elif tie == "stop":
            inner += '<tie type="stop"/>'
        return "<note>%s</note>" % inner

    def rest(dur):
        return "<note><rest/><duration>%d</duration></note>" % dur

    def playn(*items, division=480):
        return ('<script>var M2J_PLAY = {"division": %d, "notes": %s, "tempo": []};'
                '</script>' % (division, json.dumps([list(i) for i in items])))

    # ⑪-1 多声部靠 <backup> 回小节头：第二声部的起点必须回到小节开头
    sp, div, e = xml_spans(mx(nt("C", 5, 480), "<backup><duration>480</duration></backup>",
                              nt("C", 3, 480)))
    ck(not e and sorted((s[0], s[2]) for s in sp) == [(0, 48), (0, 72)],
       "<backup> 之后第二声部回到小节头（起点都是 0）: %r" % ([s[:3] for s in sp],))

    # ⑪-2 和弦不推进游标（小节长度按游标最大值算，不是各音时值相加）
    sp, _d, _e = xml_spans(mx(nt("C", 5, 480), nt("E", 5, 480, chord=True),
                              rest(480)))
    ck(sorted((s[0], s[1]) for s in sp) == [(0, 480), (0, 480)]
       and sp[0][0] == sp[1][0],
       "和弦两个音同起点、小节长度 480（不按 960 算）: %r" % ([s[:3] for s in sp],))

    # ⑪-3 倚音不占时值、不推进游标，且被标出来（判据要靠这个标记跳过整份）
    sp, _d, _e = xml_spans(mx(nt("C", 5, 480, grace=True), nt("D", 5, 480)))
    ck(len(sp) == 2 and sp[0][1] == 0 and sp[0][5] and sp[1][0] == 0,
       "倚音时值 0、不推进游标、带 grace 标记: %r" % ([s[:3] + (s[5],) for s in sp],))

    # ⑪-4 连音线：和弦里两条 tie 交错（C start、E start、C stop、E stop）也要各自合成
    two = ("<?xml version=\"1.0\"?><score-partwise><part id=\"P1\">"
           "<measure number=\"1\">" + nt("C", 4, 480, tie="start") +
           nt("E", 4, 480, tie="start", chord=True) + "</measure>"
           "<measure number=\"2\">" + nt("C", 4, 480, tie="stop") +
           nt("E", 4, 480, tie="stop", chord=True) + "</measure>"
           "</part></score-partwise>")
    sp, _d, _e = xml_spans(two)
    ck(sorted((o, int(d), p) for (o, d, p) in merge_spans(sp))
       == [(0, 960, 60), (0, 960, 64)],
       "和弦里交错的连音线各自合到 960: %r"
       % (sorted((o, int(d), p) for (o, d, p) in merge_spans(sp)),))

    # ⑪-5 同音高两条 tie 交错（同轨双声部里实测到的形状）：续段要按「终点 == 起点」
    # 配对，不能按音高只存一个下标——那样续段会被加到后开的那一条上。
    # 这里直接在 span 层构造：真实产物的文档顺序不是按时间排的（续段可能晚于
    # 同音高的另一条起段），用 XML 拼不出这个形状——拼出来的反而是合法连音线。
    ov = [(0, 480, 60, True, False, False),
          (600, 120, 60, True, False, False),        # 同音高、后开，文档里在前
          (480, 120, 60, False, True, False)]        # 续段：终点接第一段
    ck(sorted((o, int(d), p) for (o, d, p) in merge_spans(ov))
       == [(0, 600, 60), (600, 120, 60)],
       "同音高两条 tie 交错时续段按终点配对: %r"
       % (sorted((o, int(d), p) for (o, d, p) in merge_spans(ov)),))

    # ⑪-5b v1.251：两条不同声部的 tie 链，同音高、在同一 tick 收尾。
    # CI 的 poly p016 就是这个形状（声部 1 与 3 都是 A5，都在 624 接上续段）；
    # 只按 (音高, 终点) 配对时后开的那条会顶掉前一条，前一条的续段变成一颗
    # 凭空多出来的短音。这里用带 <voice> 的 XML 走完整 xml_spans → merge_spans。
    def ntv(dur, voice, ties=""):
        inner = "<pitch><step>A</step><octave>5</octave></pitch>"
        inner += "<voice>%d</voice><duration>%d</duration>" % (voice, dur)
        for t in ties.split("+"):
            if t:
                inner += '<tie type="%s"/>' % t
        return "<note>%s</note>" % inner

    two_voices = (
        "<?xml version=\"1.0\"?><score-partwise><part id=\"P1\">"
        "<measure number=\"1\"><attributes><divisions>96</divisions></attributes>"
        + ntv(144, 1, "start") + "<backup><duration>144</duration></backup>"
        + ntv(96, 3, "start") + ntv(48, 3, "stop+start") +
        "</measure><measure number=\"2\">"
        + ntv(48, 1, "stop") + "<backup><duration>48</duration></backup>"
        + ntv(24, 3, "stop") +
        "</measure></part></score-partwise>")
    sp, _d, _e = xml_spans(two_voices)
    ck(sorted((o, int(d), p) for (o, d, p) in merge_spans(sp))
       == [(0, 168, 81), (0, 192, 81)],
       "同音高、同收尾 tick 的两条声部连音线各自合成: %r"
       % (sorted((o, int(d), p) for (o, d, p) in merge_spans(sp)),))

    # ⑪-6 一致时不报错，且实测量真的加上了（否则覆盖率判据看不出空转）
    st2 = new_stats()
    ok_xml = mx(nt("C", 5, 480), nt("D", 5, 480))
    errs, skip = timing_pair("x.mid", ok_xml, playn([0, 480, 72], [480, 480, 74]), st2)
    ck(not errs and skip is None and st2["timing_pieces"] == 1
       and st2["timing_notes"] == 2,
       "起点与时值逐个相等时不报错并计入实测量: %r / %r" % (errs, st2))

    # ⑪-7 时值被改：要报出来，且指出是哪一颗（起点/时值/音级）
    errs, _s = timing_pair("x.mid", ok_xml, playn([0, 480, 72], [480, 240, 74]))
    ck(len(errs) == 1 and "起点 / 时值不一致" in errs[0] and "值240" in errs[0],
       "时值被改要报错并指出那一颗: %r" % (errs,))

    # ⑪-8 起点被改：同样报错（音高没动，音高判据看不出来），这一条只有本判据能抓
    errs, _s = timing_pair("x.mid", ok_xml, playn([0, 480, 72], [720, 480, 74]))
    ck(len(errs) == 1 and "起720" in errs[0],
       "起点被改要报错（音高一致时这是唯一会红的判据）: %r" % (errs,))

    # ⑪-9 带倚音：返回「未核」而不是错误，也不许计入核过的份数
    st3 = new_stats()
    errs, skip = timing_pair("x.mid", mx(nt("C", 5, 480, grace=True), nt("D", 5, 480)),
                             playn([0, 40, 72], [0, 480, 74]), st3)
    ck(not errs and skip and "倚音" in skip and st3["timing_pieces"] == 0,
       "带倚音的份报未核、不当错误、不计入核过: %r / %r" % (errs, skip))

    # ⑪-10 division 不同 / 缺 divisions：时值不可比，要说清是哪一种
    errs, _s = timing_pair("x.mid", ok_xml, playn([0, 480, 72], [480, 480, 74],
                                                  division=960))
    ck(len(errs) == 1 and "division 不一致" in errs[0],
       "division 不同要报不可比: %r" % (errs,))
    no_div = ok_xml.replace("<divisions>480</divisions>", "")
    errs, _s = timing_pair("x.mid", no_div, playn([0, 480, 72], [480, 480, 74]))
    ck(len(errs) == 1 and "没有 <divisions>" in errs[0],
       "缺 <divisions> 要报未核而不是当成 0: %r" % (errs,))

    # ⑪-11 PLAY 里起点/时值不是整数 tick：单独报，不许当成 0 参与比较
    _n, _d, e = play_notes('<script>var M2J_PLAY = {"division":480,"notes":'
                           '[[0.5, 480, 72]]};</script>')
    ck(len(e) == 1 and "不是整数 tick" in e[0],
       "PLAY 起点不是整数 tick 要报错: %r" % (e,))

    print("自测 %d 项，失败 %d 项" % (total, fails))
    return fails


def main():
    if "--self-test" in sys.argv:
        return 1 if self_test() else 0
    if "--exe" in sys.argv:
        exe = sys.argv[sys.argv.index("--exe") + 1]
    else:
        exe = default_exe()
    if not os.path.exists(exe):
        print("找不到可执行文件：%s（先构建，或用 --exe 指定）" % exe)
        return 2
    stats = new_stats()
    errors, checked, skipped, timing_skipped = audit(exe, stats)
    coverage = coverage_errors(fixtures(), checked, skipped, stats)
    for line in skipped:
        print("[未核] " + line)
    for line in timing_skipped:
        print("[未核] " + line)
    for line in coverage:
        print("[未核] " + line)
    for line in errors:
        print("[FAIL] " + line)
    if errors or coverage:
        print("跨端音高 / 时值不一致或未核：%d 处（核过 %d 份素材 / %d 个谱面音，"
              "时值 %d 份 %d 颗，未核 %d 份 + %d 份时值）"
              % (len(errors) + len(coverage), len(checked), stats["xml_notes"],
                 stats["timing_pieces"], stats["timing_notes"], len(skipped),
                 len(timing_skipped)))
        return 1
    print("跨端音高一致：核过 %d 份素材 / %d 个谱面音（<pitch> 多重集 == 试听 "
          "PLAY 音高多重集），未核 %d 份；时值一致：核过 %d 份 / %d 颗"
          "（连音线合成后起点与时值逐个相等），因倚音未核 %d 份"
          % (len(checked), stats["xml_notes"], len(skipped),
             stats["timing_pieces"], stats["timing_notes"],
             len(timing_skipped)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
