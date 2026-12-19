#!/usr/bin/env python3
"""SVG 五线谱产物对账（v1.299.0）。

五线谱 SVG 只从 renderMusicXml() 的产物再渲染一次。这个守卫把两边都当
判据来源，逐份数 SVG 元素：

  * 符头 == XML <pitch>
  * 休止符 == XML <rest/>
  * 歌词 == XML <lyric>（含 extend 的破折号也算一格）
  * 和弦名 == XML <harmony>
  * 连梁段 == XML <beam>
  * 延音线 == XML <tie type="stop">
  * 谱线 == 每小节 × 每谱表 5 行；谱号 == 每小节 × 每谱表 1 把

另外核三件容易「各自正确、合起来说谎」的事：加 --svg 不改 MusicXML 一个
字节；同一输入两次导出逐字节同；SVG 能严格解析且不含 <script>。

用法：
    python3 tests/check_staff_svg.py [exe]
    python3 tests/check_staff_svg.py --self-test
"""
import glob
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
EXE = os.path.join(ROOT, "build", "midi2jianpu.exe" if os.name == "nt" else "midi2jianpu")

PAIRS = [
    ("pitch", "notehead"),
    ("rest", "rest"),
    ("lyric", "lyric"),
    ("harmony", "harmony"),
    ("beam", "beam"),
]
MIN_PIECES = 130


BARS_PER_SYSTEM = 4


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


def compare_counts(xml_root, svg_root):
    """返回 [(项目, XML 数, SVG 数)]，只列不一致的。"""
    errs = []
    for xtag, cls in PAIRS:
        a = len(xml_root.findall(".//" + xtag))
        b = len(svg_root.findall('.//*[@class="%s"]' % cls))
        if a != b:
            errs.append((xtag + "/" + cls, a, b))
    tie = len([t for t in xml_root.findall(".//tie") if t.get("type") == "stop"])
    got = len(svg_root.findall('.//*[@class="tie"]'))
    if tie != got:
        errs.append(("tie", tie, got))
    lines, clefs, timesigs = expected_staff_lines(xml_root)
    for label, want, cls in (("staff", lines, "staff"), ("clef", clefs, "clef"),
                             ("timesig", timesigs, "timesig")):
        got = len(svg_root.findall('.//*[@class="%s"]' % cls))
        if want != got:
            errs.append((label, want, got))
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
        '<note><pitch><step>C</step><octave>4</octave></pitch></note>'
        '<note><rest/></note><harmony/><beam number="1">begin</beam>'
        '<tie type="stop"/><lyric><text>春</text></lyric>'
        "</measure></part></score-partwise>")
    good = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<g><ellipse class="notehead"/><path class="rest"/>'
        '<text class="harmony"/><line class="beam"/><path class="tie"/>'
        '<text class="lyric"/><line class="staff"/><line class="staff"/>'
        '<line class="staff"/><line class="staff"/><line class="staff"/>'
        '<text class="clef"/><text class="timesig"/><text class="timesig"/>'
        '</g></svg>')
    check(compare_counts(xml, good) == [], "符号齐全时对账通过")
    missing = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<ellipse class="notehead"/><path class="rest"/>'
        '<text class="harmony"/><line class="beam"/>'
        '<text class="lyric"/><line class="staff"/><line class="staff"/>'
        '<line class="staff"/><line class="staff"/><line class="staff"/>'
        '<text class="clef"/><text class="timesig"/><text class="timesig"/>'
        '</g></svg>')
    check(any(x[0] == "tie" for x in compare_counts(xml, missing)),
          "少一条延音线被点名，不放过")
    blank = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg"><g/></svg>')
    check(len(compare_counts(xml, blank)) == len(PAIRS) + 4,
          "空 SVG 的每一类符号都报缺失（不空转）")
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
    check(PAIRS[0][0] == "pitch" and len(PAIRS) == 5,
          "判据表本身非空且覆盖五类符号")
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
                bad.append((name, item[0], "%d/%d" % (item[1], item[2])))
            if "<script" in svg_text or 'xmlns="http://www.w3.org/2000/svg"' not in svg_text:
                bad.append((name, "SVG 自包含", "含脚本或缺命名空间"))
            rc2, xml_plain, svg_again = run(exe, mid,
                                            ["--musicxml", os.path.join(tmp, "a.xml")], tmp)
            if rc2 != 0 or xml_plain != xml_text:
                bad.append((name, "加 --svg 不改 XML", "rc=%d" % rc2))
            rc3, _, svg_2 = run(exe, mid, ["--svg", os.path.join(tmp, "a.svg")], tmp)
            if rc3 != 0 or svg_2 != svg_text:
                bad.append((name, "SVG 逐字节重跑", "rc=%d" % rc3))
    if bad:
        print("X SVG 五线谱对账失败 %d 处：" % len(bad))
        for row in bad[:25]:
            print("  - %s %s %s" % row)
        return 1
    print("OK SVG 五线谱对账：%d 份素材，符头/休止/歌词/和弦/连梁/延音线/谱线/谱号"
          "逐份与 MusicXML 相同；XML 不被 --svg 改写；SVG 逐字节可重现" % len(pieces))
    return 0


if __name__ == "__main__":
    sys.exit(main())
