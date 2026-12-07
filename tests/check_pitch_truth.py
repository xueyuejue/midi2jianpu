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
    """独立解析：返回 dict(format, division, notes, has_bend, err)。

    notes 只留 (轨号, 通道, 音高)——音高多重集就是判据要的东西，时值不在判据里
    （门限 / 吸附 / 量化都是产品的设计判断，不该由读入器重算）。时值只用来判
    「这颗音到底响没响」：note-on 与 note-off 同一 tick、或 All Notes Off 落在
    音头上时那一颗音长度为零，不是音。

    `has_bend` 记的是**解析出来的** 0xE0 事件（不是字节里碰巧出现的 0xE0）：
    谱面按弯音修正后的音高记谱，这类文件的音高本来就不等于源文件的音号。
    """
    d = open(path, "rb").read()
    if len(d) < 14 or d[:4] != b"MThd":
        return {"format": 0, "division": 0, "notes": [], "has_bend": False,
                "err": "不是 MThd 开头"}
    hlen = struct.unpack(">I", d[4:8])[0]
    if hlen < 6 or 8 + hlen > len(d):
        return {"format": 0, "division": 0, "notes": [], "has_bend": False,
                "err": "MThd 长度非法"}
    fmt, ntrk, div = struct.unpack(">HHH", d[8:14])
    notes = []
    has_bend = [False]
    p = 8 + hlen
    for t in range(ntrk):
        if p + 8 > len(d) or d[p:p + 4] != b"MTrk":
            break
        clen = struct.unpack(">I", d[p + 4:p + 8])[0]
        body = d[p + 8:p + 8 + clen]
        p += 8 + clen
        q = tick = 0
        status = 0
        active = {}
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
            ch = status & 0x0F
            if b >= 0xF0:
                # 系统消息：realtime 无数据；F0/F7 有长度；FF 是 meta
                if b in (0xF0, 0xF7):
                    ln, q = read_vlq(body, q)
                    if ln is None:
                        break
                    q += ln
                elif b == 0xFF:
                    if q < len(body):
                        q += 1                   # meta 类型
                    ln, q = read_vlq(body, q)
                    if ln is None:
                        break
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
                    active[key] = tick
                elif st == 0x80 or (st == 0x90 and d2 == 0):
                    s = active.pop(key, None)
                    if s is not None and tick > s:
                        notes.append((t, ch, d1))
                elif st == 0xE0:
                    has_bend[0] = True
                elif st == 0xB0 and d1 in (120, 123):
                    # All Sound Off / All Notes Off：此刻按住的全收
                    for k in list(active):
                        s = active.pop(k)
                        if tick > s:
                            notes.append((t, k[0], k[1]))
            elif st in (0xC0, 0xD0):
                q += 1
            else:
                q += 1
        for key, s in active.items():
            # 悬空的 note-on（没有 note-off）：产品按轨尾收，长度为零就不算音
            if tick > s:
                notes.append((t, key[0], key[1]))
    return {"format": fmt, "division": div, "notes": notes,
            "has_bend": has_bend[0], "err": ""}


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
            "skipped": 0, "fold": 0, "bend": 0, "skip_name": 0, "rc3": 0}


def coverage_errors(stats):
    """零样本 / 少核一半都要报未核，不许用「0 处不一致」冒充通过。"""
    errs = []
    if stats.get("pieces", 0) < MIN_CHECKED:
        errs.append("真核过的素材只有 %d 份（至少 %d 份），本次未核"
                    % (stats.get("pieces", 0), MIN_CHECKED))
    if stats.get("src_notes", 0) < MIN_NOTES:
        errs.append("源侧只数出 %d 个音符（至少 %d 个），本次未核音高"
                    % (stats.get("src_notes", 0), MIN_NOTES))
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
        if sc["has_bend"]:
            # 谱面按弯音修正后的音高记谱（v1.210 起的 bendApplyPitch）：
            # 这时音号本来就不该等于源文件里的音号，本判据不覆盖这一类。
            skipped.append("%s: 含弯音事件，谱面记的是弯音修正后的音高（设计）"
                           % name)
            stats["skipped"] += 1
            stats["bend"] += 1
            continue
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
          "未核 %d 份（含弯音 %d · 损坏 chunk %d · 无音符 %d）"
          % (stats["pieces"], stats["src_notes"], stats["xml_notes"],
             stats["drum_drops"], stats["fold"], stats["skipped"],
             stats["bend"], stats["skip_name"], stats["rc3"]))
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
    ck(len(sc["notes"]) == 2 and not sc["has_bend"],
       "读入器：重触键拆成两颗音（%r）" % (sc["notes"],))
    sc = parsed([(0, b"\x90\x3c\x64"), (0, b"\xb0\x7b\x00"),
                 (480, b"\x80\x3c\x00")])
    ck(not sc["notes"], "读入器：All Notes Off 落在音头上，长度为零不算音")
    sc = parsed([(0, b"\x90\x3c\x64"), (0, b"\xe0\x00\x40"),
                 (480, b"\x80\x3c\x00")])
    ck(sc["has_bend"] and len(sc["notes"]) == 1,
       "读入器：弯音事件被认出（音高判据据此不覆盖这份文件）")

    print("  自测：共 %d 项，失败 %d 项" % (total, fails))
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
