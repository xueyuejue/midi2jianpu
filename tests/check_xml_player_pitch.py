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

两处必须绕开的「看起来像不一致、其实是设计」：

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


def pitch_classes(counter):
    return collections.Counter(k % 12 for k in counter.elements())


def is_octave_fold(notated, sounding):
    """只差整八度：音数相同、每个音级的个数也相同。"""
    return (sum(notated.values()) == sum(sounding.values())
            and pitch_classes(notated) == pitch_classes(sounding))


def new_stats():
    """真核过多少颗音：通过行与空转判据都按这个数说话。"""
    return {"xml_notes": 0, "sounding_notes": 0}


def coverage_errors(files, checked, skipped, stats=None):
    """零样本 / 清单缩水时报未核，不许用「0 份一致」冒充通过。"""
    errs = []
    if len(files) < MIN_FIXTURES:
        errs.append("素材清单只有 %d 份（至少 %d 份），本次未核"
                    % (len(files), MIN_FIXTURES))
    if not checked:
        errs.append("没有核过任何素材（未核 %d 份），本次未核" % len(skipped))
    if stats is not None and stats.get("xml_notes", 0) == 0:
        errs.append("MusicXML 里一颗可换算的音都没有，本次未核音高")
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
    """返回 (errors, checked, skipped)；stats 记两侧真核到的音数。"""
    errors, checked, skipped = [], [], []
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
        checked.append(name)
    return errors, checked, skipped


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
    st = new_stats()
    ck(len(coverage_errors([], [], [], st)) == 3,
       "空清单 / 零核过 / 零音高都报未核: %r" % (coverage_errors([], [], [], st),))
    ck(coverage_errors(["x.mid"] * MIN_FIXTURES, ["x.mid"], [], st),
       "谱面一颗音都没有时报未核")
    st["xml_notes"] = 1
    st["sounding_notes"] = 1
    ck(coverage_errors(["x.mid"] * MIN_FIXTURES, ["x.mid"], [], st) == [],
       "有样本且清单足量时 coverage 不误报")
    ck(coverage_errors(["x.mid"] * (MIN_FIXTURES - 1), ["x.mid"], [], st),
       "素材清单缩水到阈值以下报未核")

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
    errors, checked, skipped = audit(exe, stats)
    coverage = coverage_errors(fixtures(), checked, skipped, stats)
    for line in skipped:
        print("[未核] " + line)
    for line in coverage:
        print("[未核] " + line)
    for line in errors:
        print("[FAIL] " + line)
    if errors or coverage:
        print("跨端音高不一致 / 未核：%d 处（核过 %d 份素材 / %d 个谱面音，"
              "未核 %d 份）" % (len(errors) + len(coverage), len(checked),
                              stats["xml_notes"], len(skipped)))
        return 1
    print("跨端音高一致：核过 %d 份素材 / %d 个谱面音（<pitch> 多重集 == 试听 "
          "PLAY 音高多重集），未核 %d 份" % (len(checked), stats["xml_notes"],
                                        len(skipped)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
