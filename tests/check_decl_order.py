#!/usr/bin/env python3
"""声明表顺序校验：同 tick 多轨重复声明拍号 / 速度时，取文件里后写的那条。

format 1 里 conductor 轨和乐器轨常常各自写一遍 0x58 / 0x51。解析层收齐后
要「同 tick 后写覆盖」，所以排序必须是稳定的（`stable_sort`）：只比 tick 的
不稳定 `std::sort` 在 MSVC 与 libstdc++ 下会把同 tick 的两条按不同顺序排，
于是同一份 MIDI 在两版 STL 下取到不同拍号 / 不同速度（v1.251 的 #61 是
音符排序的同款教训，v1.252 把它延伸到声明表）。

本守卫合成「同 tick 两条不同值」的双轨 MIDI，逐个出口核对：
  * 文本谱页眉「拍号=N/M」「♩=BPM」取后写；
  * MusicXML 的 `<time>` / `<per-minute>` 取后写；
  * PLAY JSON 的 `tempo` 表按文件先后排列，且与源 SMF 的 FF 51 序列一致；
  * 反过来写（先慢后快 / 先 3/4 后 4/4）也必须取后写——排除「固定取某一端」
    的假通过。

素材里这种形状极少（130 份只有 1 份 SMPTE 素材有同 tick 不同速度），所以
判据靠**合成的真实 SMF 字节**，不由生成器代写结论（#47）。

用法：
  python tests/check_decl_order.py                  # 全量审计
  python tests/check_decl_order.py --self-test      # 纯逻辑自测
  python tests/check_decl_order.py --exe PATH       # 指定可执行文件
"""
import os
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def default_exe():
    """CI（Linux）编译产物无 .exe 后缀，与其他守卫同口径做 fallback。"""
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


EXE = default_exe()

BEATS = {  # 拍号 → (numerator, denominator-power)
    (4, 4): bytes([4, 2, 24, 8]),
    (3, 4): bytes([3, 2, 24, 8]),
}
TEMPO = {  # BPM → 3 字节 microseconds/quarter
    120: bytes([0x07, 0xA1, 0x20]),
    60: bytes([0x0F, 0x42, 0x40]),
}

# 覆盖下限：必须真造出同 tick 不同值的样本，且每个样本真的核到出口，
# 否则空转也算通过（#28 / #32）。
MIN_PIECES = 3
MIN_DECISIONS = 9


def new_stats():
    return {"pieces": 0, "decisions": 0}


def coverage_errors(stats):
    errs = []
    if stats.get("pieces", 0) < MIN_PIECES:
        errs.append("声明顺序只核过 %d 份（下限 %d）：同 tick 多声明的形状没造够"
                    % (stats.get("pieces", 0), MIN_PIECES))
    if stats.get("decisions", 0) < MIN_DECISIONS:
        errs.append("声明顺序只核到 %d 个出口（下限 %d）"
                    % (stats.get("decisions", 0), MIN_DECISIONS))
    return errs


def vlq(v):
    out = bytearray([v & 0x7F])
    v >>= 7
    while v:
        out.insert(0, (v & 0x7F) | 0x80)
        v >>= 7
    return bytes(out)


def meta(typ, data):
    return b"\xff" + bytes([typ]) + vlq(len(data)) + bytes(data)


def track(events):
    body = b"".join(vlq(dt) + ev for dt, ev in events)
    body += vlq(0) + b"\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(body)) + body


def make_midi(sig_a, bpm_a, sig_b, bpm_b):
    """轨0 在前、轨1 在后，两条轨都在 tick 0 各写一组拍号 / 速度。"""
    n_on = b"\x90\x3c\x64"
    n_off = b"\x80\x3c\x00"
    t0 = track([(0, meta(0x58, BEATS[sig_a])),
                (0, meta(0x51, TEMPO[bpm_a])),
                (0, n_on), (480, n_off)])
    t1 = track([(0, meta(0x58, BEATS[sig_b])),
                (0, meta(0x51, TEMPO[bpm_b]))])
    return (b"MThd" + struct.pack(">IHHH", 6, 1, 2, 480) + t0 + t1)


def render(exe, mid, td, slot, *extra):
    """一次跑三个出口；返回 (文本, HTML, XML, rc)。"""
    p = {}
    for key, flag, suffix in (("txt", "--output", "txt"),
                              ("html", "--html", "html"),
                              ("xml", "--musicxml", "xml")):
        p[key] = os.path.join(td, "%s_%s.%s" % (slot, key, suffix))
    cmd = [exe, mid, "--output", p["txt"], "--html", p["html"],
           "--musicxml", p["xml"], "--player"] + list(extra)
    r = subprocess.run(cmd, capture_output=True, timeout=60)
    if r.returncode != 0:
        return "", "", "", r.returncode
    return (open(p["txt"], encoding="utf-8").read(),
            open(p["html"], encoding="utf-8").read(),
            open(p["xml"], encoding="utf-8").read(), 0)


def text_claims(text):
    """从文本谱取 (拍号, BPM)。页眉摘要与「拍号=N/M」两处都认。"""
    m_sig = (re.search(r"拍号=(\d+)/(\d+)", text)
             or re.search(r"(?:大调|小调)\s+(\d+)/(\d+)", text))
    m_bpm = re.search(r"♩=(\d+)", text)
    sig = (int(m_sig.group(1)), int(m_sig.group(2))) if m_sig else None
    bpm = int(m_bpm.group(1)) if m_bpm else None
    return sig, bpm


def xml_claims(xml):
    """从 MusicXML 取 (拍号, BPM)。"""
    m_sig = re.search(r"<time><beats>(\d+)</beats><beat-type>(\d+)</beat-type></time>", xml)
    m_bpm = re.search(r"<per-minute>([\d.]+)</per-minute>", xml)
    sig = (int(m_sig.group(1)), int(m_sig.group(2))) if m_sig else None
    bpm = int(float(m_bpm.group(1))) if m_bpm else None
    return sig, bpm


def play_tempo(html):
    m = re.search(r"var M2J_PLAY = (\{.*?\});", html, re.S)
    if not m:
        return None
    try:
        import json
        return json.loads(m.group(1)).get("tempo")
    except (ValueError, AttributeError):
        return None


def smf_tempo_order(data):
    """独立读入器：按文件先后取 FF 51 的 usec 序列（不做任何排序）。"""
    out = []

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

    hlen = struct.unpack(">I", data[4:8])[0]
    ntrk = struct.unpack(">H", data[10:12])[0]
    p = 8 + hlen
    for _ in range(ntrk):
        if p + 8 > len(data) or data[p:p + 4] != b"MTrk":
            break
        clen = struct.unpack(">I", data[p + 4:p + 8])[0]
        body = data[p + 8:p + 8 + clen]
        p += 8 + clen
        q = 0
        while q < len(body):
            dt, q2 = read_vlq(body, q)
            if dt is None:
                break
            q = q2
            if q >= len(body):
                break
            b = body[q]
            if b == 0xFF:
                q += 1
                if q >= len(body):
                    break
                typ = body[q]
                q += 1
                ln, q2 = read_vlq(body, q)
                if ln is None:
                    break
                q = q2
                ev = body[q:q + ln]
                q += ln
                if typ == 0x51 and ln == 3:
                    out.append((ev[0] << 16) | (ev[1] << 8) | ev[2])
                elif typ == 0x2F:
                    break
                continue
            if b in (0xF0, 0xF7):
                q += 1
                ln, q2 = read_vlq(body, q)
                if ln is None:
                    break
                q = q2 + ln
                continue
            st = b if b & 0x80 else 0
            if b & 0x80:
                q += 1
            q += 1 if (st & 0xF0) in (0xC0, 0xD0) else 2
    return out


def audit(exe, verbose=True, stats=None):
    """合成三组双轨声明，逐个出口核对「取后写」。"""
    st = stats if stats is not None else new_stats()
    cases = [
        # (轨0 拍号, 轨0 BPM, 轨1 拍号, 轨1 BPM) —— 轨1 后写应赢
        ((4, 4), 120, (3, 4), 60),
        ((3, 4), 60, (4, 4), 120),   # 反过来写，排除固定取一端
        ((4, 4), 60, (3, 4), 120),   # 拍号与速度后写方向相反
    ]
    errors = []
    with tempfile.TemporaryDirectory() as td:
        for i, (sig_a, bpm_a, sig_b, bpm_b) in enumerate(cases):
            data = make_midi(sig_a, bpm_a, sig_b, bpm_b)
            mid = os.path.join(td, "decl_%d.mid" % i)
            with open(mid, "wb") as f:
                f.write(data)
            text, html, xml, rc = render(exe, mid, td, "c%d" % i)
            name = "第%d组(先%s/♩%d 后%s/♩%d)" % (i + 1, sig_a, bpm_a, sig_b, bpm_b)
            if rc != 0:
                errors.append("%s: 渲染失败（rc=%d）" % (name, rc))
                continue
            st["pieces"] += 1
            # 三个出口 × 两个字段（拍号 / 速度）
            tsig, tbpm = text_claims(text)
            xsig, xbpm = xml_claims(xml)
            tempo = play_tempo(html)
            if tsig != sig_b:
                errors.append("%s: 文本谱拍号取 %s，应取后写 %s" % (name, tsig, sig_b))
            if tbpm != bpm_b:
                errors.append("%s: 文本谱速度取 ♩%s，应取后写 ♩%d" % (name, tbpm, bpm_b))
            if xsig != sig_b:
                errors.append("%s: MusicXML 拍号取 %s，应取后写 %s" % (name, xsig, sig_b))
            if xbpm != bpm_b:
                errors.append("%s: MusicXML 速度取 ♩%s，应取后写 ♩%d" % (name, xbpm, bpm_b))
            st["decisions"] += 4
            # PLAY 速度表：源 SMF 的文件序 usec，逐个相等（含顺序）
            want = [[0, (ev[0] << 16) | (ev[1] << 8) | ev[2]]
                    for ev in (TEMPO[bpm_a], TEMPO[bpm_b])]
            if tempo != want:
                errors.append("%s: PLAY 速度表 %r，应按源 SMF 文件序 %r"
                              % (name, tempo, want))
            st["decisions"] += 1
            # 源字节里的顺序也核一遍——排除生成器写反了还自洽
            order = smf_tempo_order(data)
            if order != [w[1] for w in want]:
                errors.append("%s: 源 SMF 速度声明顺序 %r，期待 %r"
                              % (name, order, [w[1] for w in want]))
            st["decisions"] += 1
    errors.extend(coverage_errors(st))
    if verbose:
        print("声明顺序：合成 %d 份 / 核到 %d 个出口（拍号+速度文本/XML、PLAY 表、源字节序）"
              % (st["pieces"], st["decisions"]))
        for e in errors[:20]:
            print("  [FAIL] " + e)
        print("同 tick 多声明取后写: %s（%d 项问题）"
              % ("通过" if not errors else "失败", len(errors)))
    return errors


def self_test():
    fails, total = 0, 0

    def ck(cond, msg):
        nonlocal fails, total
        total += 1
        if not cond:
            fails += 1
            print("  [FAIL] " + msg)

    # 1. 拍号 / 速度字节表是真值，不是占位
    ck(BEATS[(4, 4)] == bytes([4, 2, 24, 8]), "4/4 的 FF 58 字节")
    ck(BEATS[(3, 4)] == bytes([3, 2, 24, 8]), "3/4 的 FF 58 字节")
    ck(TEMPO[120] == bytes([0x07, 0xA1, 0x20]), "120 BPM 的 FF 51 字节")
    ck(TEMPO[60] == bytes([0x0F, 0x42, 0x40]), "60 BPM 的 FF 51 字节")

    # 2. 合成 SMF 头与双轨结构
    data = make_midi((4, 4), 120, (3, 4), 60)
    ck(data[:4] == b"MThd" and data[9:10] == b"\x01", "SMF 头：MThd + format 1")
    ck(data.count(b"MTrk") == 2, "双轨各一个 MTrk")

    # 3. 独立读入器按文件先后取到两条速度，未排序
    order = smf_tempo_order(data)
    ck(order == [500000, 1000000], "源 SMF 速度按文件序取到 [120,60] 的 usec")

    # 4. 文本 / XML / PLAY 三个提取器
    text = "1=C 大调    3/4    ♩=60    声部：轨 0\n"
    ck(text_claims(text) == ((3, 4), 60), "文本谱提取拍号与速度")
    xml = ('<score-partwise><time><beats>3</beats><beat-type>4</beat-type></time>'
           '<direction><sound tempo="60"/><metronome><per-minute>60'
           '</per-minute></metronome></direction></score-partwise>')
    ck(xml_claims(xml) == ((3, 4), 60), "MusicXML 提取拍号与速度")
    html = ('var M2J_PLAY = {"division":480,"tempo":[[0,500000],[0,1000000]],'
            '"notes":[[0,480,60,0,100]]};')
    ck(play_tempo(html) == [[0, 500000], [0, 1000000]], "PLAY 速度表提取")
    ck(play_tempo("没有 PLAY") is None, "没有 PLAY 时报告未核")

    # 5. 覆盖率判据：空统计与零值都要报未核，满统计不报
    full = {"pieces": 3, "decisions": 18}
    ck(coverage_errors(full) == [], "覆盖齐全时不报未核")
    ck(len(coverage_errors(new_stats())) == 2, "空统计里两条覆盖判据都在")
    ck(len(coverage_errors({"pieces": 0, "decisions": 0})) == 2,
       "零值遍历：两条判据都在")
    for key in ("pieces", "decisions"):
        z = dict(full)
        z[key] = 0
        ck(any(key in x or "只核" in x for x in coverage_errors(z)),
           "覆盖判据 %s 归零后要报未核" % key)

    print("自测 %d 项，失败 %d 项" % (total, fails))
    return fails


def main():
    if "--self-test" in sys.argv:
        return 1 if self_test() else 0
    exe = EXE
    if "--exe" in sys.argv:
        exe = sys.argv[sys.argv.index("--exe") + 1]
    return 1 if audit(exe) else 0


if __name__ == "__main__":
    sys.exit(main())
