#!/usr/bin/env python3
"""命令行冒烟测试：跑一遍 README 里承诺的所有参数，并校验关键输出。

用法：
    python tests/smoke.py [可执行文件路径]
默认路径按平台猜测：build/midi2jianpu.exe（Windows）或 build/midi2jianpu。

不依赖第三方库；失败时返回非 0 退出码，可直接用于 CI。
"""
import glob
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import traceback
import xml.etree.ElementTree as ET

# ci_report 与 smoke.py 同目录；从仓库根执行 `python tests/smoke.py` 时
# sys.path[0] 已是 tests/，这里补一条是为了 `python -m tests.smoke` 也能跑。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ci_report
from check_staff_svg import stem_direction_errors  # v1.301 符干方向关系判据
from check_staff_svg import notehead_position_errors  # v1.302 符头落位判据
from check_staff_svg import rest_position_errors  # v1.303 休止符落位判据
from check_staff_svg import keysig_position_errors  # v1.305 调号落位判据
from check_staff_svg import ledger_position_errors  # v1.306 加线判据
from check_staff_svg import dot_position_errors  # v1.307 附点判据
from check_staff_svg import artic_position_errors  # v1.308 演奏法判据
from check_staff_svg import flag_position_errors  # v1.309 符尾判据
from check_staff_svg import slur_position_errors  # v1.310 连音线判据
from check_staff_svg import tie_position_errors  # v1.311 延音线判据
from check_staff_svg import beam_position_errors  # v1.312 连梁判据
from check_staff_svg import system_block_errors, artic_arc_errors  # v1.335 #147

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")

failures = []
current_section = ""


def group(title):
    """打印分组标题并记住组号，供失败注解定位。输出与旧的 print 完全一致。"""
    global current_section
    current_section = title
    print("\n" + title)


def check(cond, msg, extra=""):
    if cond:
        print(f"  [PASS] {msg}")
    else:
        print(f"  [FAIL] {msg}")
        if extra:
            print(f"         {extra}")
        failures.append((current_section, msg, extra))


def run(exe, *args):
    p = subprocess.run([exe, *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    return p.returncode, p.stdout or "", p.stderr or ""


def strip_write_logs(text):
    """剔除 CLI 的「XX 谱面已写入: <路径>」日志行，只留谱面正文。

    mkdtemp(prefix="m2j-smoke-") 的随机后缀可能恰好含 "tr"（v1.102.0 的
    CI 实测 "cozkatrj"），日志行混进 [Piano] 段会把「伴奏轨不继承弯音
    记号」的 "tr" not in piano 断言误判成失败。
    """
    return "\n".join(ln for ln in text.splitlines() if "写入" not in ln)


# 文本谱里一个时值后缀对应多少拍（与 src/notation.cpp 的 durationSuffix 同表）。
SUFFIX_BEATS = {"": 1.0, "_": 0.5, ".": 1.5, "_.": 0.75,
                "=": 0.25, "=.": 0.375, "%%": 0.125}
NOTE_RE = re.compile(r"^([#b]?)([0-7]|-+)([',]*)(_\.|=\.|%%|_|=|\.)?(.*)$")
ART_RE = re.compile(r"(\u25bc|\u00b7|>|\u2197|\u2198|tr)")


def bar_beats(bar):
    """折算一小节印出来的拍数，用来核对「拍数与拍号守恒」。

    `[C]` / `[转1=D]` / `[cresc.]` 之类的标记不计拍；和弦 token（`1+3+5`）
    只在最后一个音上带时值后缀，所以整格只算一次。认不出来时返回 None。
    """
    total = 0.0
    trip = False
    for t in re.sub(r"\[[^\]]*\]", " ", bar).split():
        if t == ")":
            trip = False
            continue
        while t.startswith("3("):
            trip = True
            t = t[2:]
        t = re.sub(r"^\([#b]?[0-7][',#b]*\)", "", t)  # 倚音前缀 (3) / (#1)
        if not t:
            continue
        if "+" in t:
            t = t.split("+")[-1]
        m = NOTE_RE.match(t)
        if not m:
            return None
        core, suf, rest = m.group(2), m.group(4) or "", m.group(5)
        if rest and ART_RE.sub("", rest).strip("'"):
            return None
        if core.startswith("-"):
            # 纯延音线逐条 1 拍；带后缀的（`-_`）是跨小节切出来的余量
            total += SUFFIX_BEATS[suf] if suf else len(core)
        elif trip:
            total += 1.0 / 3
        elif suf in SUFFIX_BEATS:
            total += SUFFIX_BEATS[suf]
        else:
            return None
    return total


def inner_span(html, marker):
    """取出 html 里第一个含 marker 的 <span> 的内部内容（按标签配平）。

    比正则可靠：span 是嵌套的，非贪婪正则会提前停在某个内层闭合处。
    """
    i = html.find(marker)
    if i < 0:
        return ""
    j = html.find(">", i) + 1
    depth, pos = 1, j
    while depth > 0 and pos < len(html):
        a = html.find("<span", pos)
        b = html.find("</span>", pos)
        if b < 0:
            return ""
        if 0 <= a < b:
            depth += 1
            pos = a + 5
        else:
            depth -= 1
            pos = b + 7
    return html[j:pos - 7]


def self_test():
    """CI 失败报告的纯逻辑自测：不加载 exe、不依赖 MIDI 素材。

    单独作为 CI 的一个 step 跑（python3 tests/smoke.py --self-test），
    保证「冒烟失败时能把失败项送到 annotations」这条通道本身可靠。
    """
    results = []

    def ok(cond, msg):
        results.append(bool(cond))
        print(("  [PASS] " if cond else "  [FAIL] ") + msg)

    print("\n[CI 报告自测] 注解转义、条数上限、摘要与非 CI 静默")
    ok(ci_report.escape_data("100%\r\n") == "100%25%0D%0A",
       "data 部分转义百分号 / CR / LF")
    ok(ci_report.escape_property("a:b,c%\r\n") == "a%3Ab%2Cc%25%0D%0A",
       "property 部分额外转义冒号与逗号")
    ok(ci_report.escape_data("1 2 3") == "1 2 3",
       "普通文本原样通过")

    demo = [("[78] 复调轨门限因子", "右手第 1 小节读作四个四分音符", "1_. 2_. 3_. 4_."),
            ("[10] --help / --version", "版本号正常", "")]
    lines = ci_report.annotation_lines(demo)
    ok(len(lines) == 2, "每条失败项对应一条 ::error 注解")
    ok(all(line.startswith("::error title=CLI 冒烟 ") for line in lines),
       "注解带可读的分组标题")
    ok("[78]" in lines[0] and "右手第 1 小节读作四个四分音符" in lines[0],
       "注解带组号与断言原文")
    ok("1_. 2_. 3_. 4_." in lines[0], "注解带断言的附加信息")
    ok(" | " not in lines[1], "没有附加信息时不拼多余的分隔符")

    tricky = [("[7] 导出", "百分比 100% 与换行", "a%b\r\nc")]
    ok("a%25b%0D%0Ac" in ci_report.annotation_lines(tricky)[0],
       "附加信息里的百分号 / CR / LF 已转义")

    many = [("[%d]" % i, "msg%d" % i, "")
            for i in range(ci_report.MAX_ANNOTATIONS + 3)]
    truncated = ci_report.annotation_lines(many)
    ok(len(truncated) == ci_report.MAX_ANNOTATIONS + 1,
       "超过 step 注解上限时截断并补一条汇总")
    ok("另有 3 项失败" in truncated[-1], "汇总写明被截掉的条数")
    md = ci_report.summary_markdown(many, {"ref": "refs/tags/v1.57.0",
                                           "exe": "build/midi2jianpu"})
    ok("## CLI 冒烟失败 %d 项" % len(many) in md, "摘要写明失败总数")
    ok("msg%d" % (ci_report.MAX_ANNOTATIONS + 2) in md,
       "摘要保留注解里被截掉的失败项")
    ok("refs/tags/v1.57.0" in md and "build/midi2jianpu" in md,
       "摘要记录触发 ref 与可执行文件路径")
    ok("a\\|b c" in ci_report.summary_markdown([("[1]", "a|b\nc", "")]),
       "摘要表格转义竖线、压平换行")

    saved = {key: os.environ.get(key)
             for key in ("GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY")}
    td = tempfile.mkdtemp(prefix="m2j-ci-report-")
    summary = os.path.join(td, "summary.md")
    try:
        os.environ.pop("GITHUB_ACTIONS", None)
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        ok(not ci_report.in_ci(), "没有 GITHUB_ACTIONS 时不认为在 CI")
        ok(ci_report.report_failures(demo) is False,
           "本地手工跑测试不输出注解、不写摘要（输出逐字节不变）")
        ok(not os.path.exists(summary), "本地不产生 summary 文件")

        os.environ["GITHUB_ACTIONS"] = "true"
        os.environ["GITHUB_STEP_SUMMARY"] = summary
        ok(ci_report.in_ci(), "GITHUB_ACTIONS=true 时识别为 CI")
        captured = []
        ok(ci_report.report_failures(demo, {"ref": "refs/tags/v1.57.0"},
                                     emit=captured.extend) is True,
           "CI 下确实输出注解并写摘要")
        ok(len(captured) == 2, "自测用 emit 捕获注解，不产生真实 ::error 行")
        body = open(summary, encoding="utf-8").read()
        ok("## CLI 冒烟失败 2 项" in body, "摘要落到 GITHUB_STEP_SUMMARY")
        ok("右手第 1 小节读作四个四分音符" in body, "摘要列出每条断言")
        ok("refs/tags/v1.57.0" in body, "摘要记录触发 ref")
        caught = []
        ok(ci_report.report_exception("Traceback (most recent call last):\n"
                                      "ValueError: boom\n",
                                      emit=caught.extend) is True,
           "未捕获异常也走同一条上报通道")
        ok(len(caught) == 1 and "ValueError: boom" in caught[0],
           "异常注解给出最后一行")
        ok("## CLI 冒烟异常中止" in open(summary, encoding="utf-8").read(),
           "异常把完整 traceback 写进摘要")
        ok(ci_report.report_failures([]) is False, "没有失败项时不产生任何注解")
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    print("\n" + "-" * 48)
    bad = results.count(False)
    if bad:
        print(f"CI 报告自测失败 {bad} 项")
        return 1
    print("CI 报告自测全部通过（%d 项）" % len(results))
    return 0


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        return self_test()

    exe = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        ROOT, "build",
        "midi2jianpu.exe" if os.name == "nt" else "midi2jianpu")
    if not os.path.exists(exe):
        print(f"找不到可执行文件: {exe}\n先构建：cmake -B build -S . && cmake --build build")
        return 2

    mid = os.path.join(FIXTURES, "sample.mid")
    lrc = os.path.join(FIXTURES, "sample.lrc")
    if not os.path.exists(mid):
        print("素材缺失，正在生成...")
        subprocess.run([sys.executable, os.path.join(FIXTURES, "make_fixture.py")],
                       check=True)
    tmp = tempfile.mkdtemp(prefix="m2j-smoke-")

    group("[1] 默认输出（自动识别调性）")
    rc, out, err = run(exe, mid)
    check(rc == 0, "退出码为 0", err)
    check("1=C 大调" in out, "识别出 C 大调", out[:200])
    check("[Vocal]" in out and "[Piano]" in out and "[Pad]" in out, "分离出三个轨道")
    check(re.search(r"5\s+-", out) is not None, "二分音符标出延长线（5 -）")
    check("3(5 5 5" in out, "三连音标记 3(5 5 5)")
    check("1' -" in out, "同音重复合并成延音（1' -）")
    check("[p]" in out and "[ff]" in out, "力度记号 p / ff")
    # C 和弦与紧接的 G 和弦共用一个 5：同音合并不该把分属两个和弦的 5 并掉
    check("1,+3,+5, - 5,+7,+2 -" in out,
          "分属两个和弦的同音不被误合并（m3 的 5, 同时出现在两个和弦里）")

    group("[2] 手动调性 --key G（八度基准回归）")
    rc, out, _ = run(exe, mid, "--key", "G")
    check(rc == 0 and "1=G 大调" in out, "输出 G 大调")
    vocal = [l for l in out.splitlines() if l.startswith("[C]") or l.startswith("[F]")]
    joined = " ".join(vocal)
    check("4'" not in joined, "G 大调里 C5 不再错误地带高八度点", joined)

    group("[3] 降号调 --key Bb")
    rc, out, _ = run(exe, mid, "--key", "Bb")
    check(rc == 0 and "1=Bb 大调" in out, "输出 Bb 大调")
    check("b" in out, "出现降号写法")

    group("[4] 非法调性应明确报错而不是降级成自动识别")
    rc, out, err = run(exe, mid, "--key", "H")
    check(rc == 1 and "--key" in err and "调名" in err,
          "非法调性不再悄悄改用自动识别", (rc, err[:160]))

    group("[5] --track 轨道过滤")
    rc, out, _ = run(exe, mid, "--track", "1")
    check(rc == 0 and "[Vocal]" in out
          and "[Piano]" not in out and "[Pad]" not in out, "只输出轨道 1")

    group("[6] --transpose 移调")
    rc, out, _ = run(exe, mid, "--key", "C", "--transpose", "2")
    check(rc == 0 and "移调: +2" in out, "提示移调幅度")

    group("[7] --musicxml 导出")
    xml = os.path.join(tmp, "out.xml")
    rc, out, _ = run(exe, mid, "--musicxml", xml)
    check(rc == 0 and os.path.exists(xml), "生成 XML 文件")
    body = open(xml, encoding="utf-8").read()
    check("<score-partwise" in body, "根元素为 score-partwise")
    check("<divisions>480</divisions>" in body, "divisions 与源文件一致")
    check(re.search(r"<duration>\d+</duration>", body) is not None, "duration 为整数")
    check("." not in re.sub(r"<\?xml[^>]*\?>", "",
                           "".join(re.findall(r"<duration>[^<]*<", body))),
          "没有非整数 duration")
    check("<chord/>" in body, "同时发声的音符标了 <chord/>")
    check(re.search(r"<measure number=\"1\">", body) is not None, "存在小节编号")

    # 结构化校验：这些是 MuseScore 能正确打开、不乱排的前提
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(body)
        parsed = True
    except ET.ParseError as e:
        check(False, "XML 可以被解析", str(e))
        parsed = False

    if parsed:
        div = int(root.find(".//divisions").text)
        ts = root.find(".//time")
        bar_len = int(ts.find("beats").text) * div * 4 // int(ts.find("beat-type").text)

        # 小节时长必须等于拍号规定值，否则 MuseScore 会报错或强行排乱
        bad = []
        for pi, part in enumerate(root.findall("part")):
            for m in part.findall("measure"):
                tot = sum(int(n.find("duration").text)
                          for n in m.findall("note") if n.find("chord") is None)
                if tot != bar_len:
                    bad.append(f"P{pi+1}m{m.get('number')}={tot}")
        check(not bad, f"每个小节时长都等于 {bar_len}", " ".join(bad[:6]))

        # 三连音的 <type> 必须是名义时值（eighth），不能写成实际时长对应的 16th
        trip_types = set()
        for n in root.iter("note"):
            if n.find("time-modification") is not None and n.find("type") is not None:
                trip_types.add(n.find("type").text)
        check(trip_types == {"eighth"},
              "三连音 <type> 为名义时值 eighth", str(trip_types))

        # 速度标记：MuseScore 导入后应能看到 BPM
        check(root.find(".//sound[@tempo]") is not None, "带速度标记 <sound tempo>")
        check(root.find(".//metronome") is not None, "带节拍器标记 <metronome>")

        # 谱号：低音轨应自动用 F 谱号，避免满屏加线
        clefs = [c.find("sign").text for c in root.iter("clef")]
        check(len(clefs) == len(root.findall("part")), "每个声部都有谱号")
        check("F" in clefs, "低音域轨道自动使用低音谱号")

        # 跨小节音符：必须切开并用 tie 首尾配对
        starts = len(list(root.iter("tie")))
        start_n = sum(1 for t in root.iter("tie") if t.get("type") == "start")
        stop_n = sum(1 for t in root.iter("tie") if t.get("type") == "stop")
        check(start_n > 0, "跨小节长音被切开并加了 <tie>", f"tie 总数={starts}")
        check(start_n == stop_n, "tie start/stop 数量配对",
              f"start={start_n} stop={stop_n}")
        check(len(list(root.iter("tied"))) == starts,
              "<tie> 与 <notations><tied> 数量一致")

    group("[8] --html + --lyrics 导出")
    html = os.path.join(tmp, "out.html")
    rc, out, _ = run(exe, mid, "--html", html, "--lyrics", lrc)
    check(rc == 0 and os.path.exists(html), "生成 HTML 文件")
    body = open(html, encoding="utf-8").read()
    check("<!DOCTYPE html>" in body, "带 DOCTYPE")
    check("class='note" in body, "含音符样式元素")
    check("歌词已加载" in out, "歌词加载成功")

    # 排版结构回归：这几条对应曾经真实出现过的排版事故
    check("class='exts'" in body, "延音线单独成层（不会掉到数字下一行）")
    check("class='oct'" in body, "八度点是独立层（不会压住歌词）")
    check("class='barno'" in body, "小节线旁标注小节号")
    check(re.search(r"class='note [a-z]+' style='--n:", body) is not None,
          "带延音线的音符预留了右侧空间")
    # 跨小节长音必须在小节线处断开，否则该小节时值溢出
    tracks = body.split("<div class='track'>")
    pad = next((t for t in tracks if "<h3>Pad" in t), "")
    check(pad.count("class='note") >= 2, "Pad 轨内容已渲染")
    # 歌词只能出现在旋律轨，伴奏轨出现歌词说明对齐逻辑串轨了
    piano = next((t for t in tracks if "<h3>Piano" in t), "")
    piano_chunk = piano.split("<div class='track'>")[0]
    check("风" not in piano_chunk and "江湖" not in piano_chunk,
          "伴奏轨不串入歌词")

    group("[9] --output 文本落盘")
    txt = os.path.join(tmp, "out.txt")
    rc, out, _ = run(exe, mid, "--output", txt)
    check(rc == 0 and os.path.exists(txt), "生成文本文件")
    check("1=C 大调" in open(txt, encoding="utf-8").read(), "文件内有调性行")

    group("[10] --help / --version")
    rc, out, _ = run(exe, "--help")
    check(rc == 0 and "--musicxml" in out, "帮助里列出了 --musicxml")
    rc, out, _ = run(exe, "--version")
    check(rc == 0 and re.search(r"\d+\.\d+\.\d+", out) is not None, "版本号正常")

    # ---- [11] 真实录音 MIDI：时值量化 + 首调调性 ----
    # humanized.mid 是 A 羽调式、八分音符、85% 门限（note-off 提前），
    # 这两点正是真实录音 MIDI 最容易让记谱出错的地方。
    group("[11] 真实录音 MIDI：时值量化与首调调性")
    human = os.path.join(FIXTURES, "humanized.mid")
    if not os.path.exists(human):
        check(False, "素材 humanized.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, human)
        check(rc == 0, "退出码为 0", err)
        # 五声音阶 + 终止音 A -> a 小调；首调记作 1=C，主音落在 6 上
        check("1=C" in out, "a 小调记为 1=C（首调）", out[:160])
        check("小调" in out and "主音=6" in out, "调性描述标出主音=6")
        # 门限 0.425 拍的音若不做量化，会被判成附点十六分 "=."
        check("=." not in out, "八分音符未被误判成附点十六分", out[:400])
        check(re.search(r"6_\s+5_\s+3_\s+5_", out) is not None,
              "音符 A G E G 都记成八分音符", out[:400])
        check(re.search(r"6\s+-", out) is not None, "终止音 A 为二分音符（6 -）", out[-80:])

        # --no-quantize 应保留原始时长（此时就会出现非八分音符）
        rc2, out2, _ = run(exe, human, "--no-quantize")
        check(rc2 == 0 and out2 != out, "关闭量化后输出与量化版不同")

        # MusicXML 必须带 attributes，否则 MuseScore 打不开
        hx = os.path.join(tmp, "h.xml")
        rc3, _, _ = run(exe, human, "--musicxml", hx)
        body = open(hx, encoding="utf-8").read()
        check(rc3 == 0 and "<divisions>960</divisions>" in body,
              "开头全是休止时仍写出 <divisions>")
        check("<mode>minor</mode>" in body, "调式写成 minor")
        check("<time><beats>4</beats>" in body, "拍号已写出")

    group("[12] 打击乐轨（MIDI 通道 10）")
    drums = os.path.join(FIXTURES, "drums.mid")
    if not os.path.exists(drums):
        check(False, "素材 drums.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, drums)
        check(rc == 0, "带鼓轨的文件能正常转换", err)
        check("192 个打击乐音符" in out, "提示跳过了 192 个打击乐音符", out[:200])
        check("[Drums]" not in out, "谱面里没有鼓轨")
        # 鼓的最低音是底鼓 36 -> 简谱 1,, ；旋律最低是 C4 -> 1，
        # 出现 1,, 就说明鼓的音高混进谱面了
        check("1,," not in out, "鼓的音高没有混进简谱")
        # 旋律轨必须是单声部的 Vocal，而不是音符更多的 Piano 或鼓
        check("[Vocal] (8 音符) · 和弦" in out,
              "旋律轨判给单声部的 Vocal（而不是音符更多的伴奏/鼓）", out[:400])
        # 和弦标记：连续同一和弦只标一次，8 小节全是 C 时只出现一次
        check(out.count("[C]") == 1,
              f"连续相同和弦只标一次，实际出现 {out.count('[C]')} 次")

        hx = os.path.join(tmp, "drums.html")
        rc2, _, _ = run(exe, drums, "--html", hx)
        html = open(hx, encoding="utf-8").read()
        check(rc2 == 0 and "已跳过鼓轨" in html, "HTML 页眉标注已跳过鼓轨")
        check("Drums" not in html, "HTML 里没有鼓轨")
        # 鼓的音高若漏进来，会以极低八度的 1,, 形式出现
        check("1,,</span>" not in html, "HTML 里没有鼓的音高")

    group("[13] 减时线连通与歌词跨小节")
    # 同一拍里的八分/十六分音符，减时线应连成一条，而不是每个音各画一小段。
    # 三连音尤其明显：1/3 拍的三连八分必须是「一条线 + 一个 3」，
    # 早先按时值表取最近档位会画成附点十六分——两条线外加一个附点。
    bh = os.path.join(tmp, "beam.html")
    rc, _, err = run(exe, os.path.join(FIXTURES, "sample.mid"), "--html", bh,
                     "--lyrics", os.path.join(FIXTURES, "sample.lrc"))
    html = open(bh, encoding="utf-8").read()
    check(rc == 0, "示例文件能导出 HTML", err)
    check("class='bgrp'" in html, "同一拍的音符共用一个减时线组")
    tip = html.find("class='trip'")
    check(tip > 0, "三连音标记仍在")
    if tip > 0:
        grp = inner_span(html[tip:], "class='bgrp'")
        check(grp.count("class='note eighth'") == 3, "三连八分用一条减时线（eighth）",
              grp[:300])
        check("dotted" not in grp, "三连音没有多余的附点", grp[:300])
        check(grp.count("class='note") == 3, "三个音共用一个减时线组", grp[:300])

    # 一字多音：一行词跨两小节、音数多于字数时，两小节都应该有词。
    # 早先按「第 k 个音领第 k 个字」顺序发，四个字会被第一小节一次吃完。
    mel = os.path.join(FIXTURES, "melisma.mid")
    if not os.path.exists(mel):
        check(False, "素材 melisma.mid 存在（先跑 make_fixture.py）")
    else:
        mh = os.path.join(tmp, "melisma.html")
        rc, _, err = run(exe, mel, "--html", mh,
                         "--lyrics", os.path.join(FIXTURES, "melisma.lrc"))
        mhtml = open(mh, encoding="utf-8").read()
        measures = mhtml.split("<span class='measure'>")[1:]
        per_bar = []
        for seg in measures:
            per_bar.append([x for x in re.findall(r"<span class='lyric'>([^<]*)</span>", seg) if x])
        check(rc == 0 and len(per_bar) == 2, "素材渲染成两小节", err)
        check(all(len(b) > 0 for b in per_bar), "两小节都有歌词（不再全挤在第一小节）",
              str(per_bar))
        check(sum(len(b) for b in per_bar) == 4, "四个字一个不丢", str(per_bar))

    group("[14] 一小节两个和弦 + 中途变速")
    hm = os.path.join(FIXTURES, "harmony.mid")
    rc, out, err = run(exe, hm)
    check(rc == 0, "带小节内换和弦的文件能正常转换", err)
    # 每小节一个起点和弦 + 一个第三拍和弦，8 小节共 4 种和弦
    check("和弦: 4 个" in out, "识别出 4 种和弦", out[:300])
    check("[C] 1' 7 [Am] 6 5" in out,
          "同一小节里标出 C -> Am（第三拍换和弦）", out[:400])
    check("[F] 1' 7 [G] 6 5" in out,
          "同一小节里标出 F -> G", out[:400])
    # 每个和弦都只标一次：8 小节 x 2
    check(out.count("[C]") == 4 and out.count("[Am]") == 4,
          "C / Am 各标 4 次，实际 %d / %d" % (out.count("[C]"), out.count("[Am]")))
    check("♩=120 → 90(第5小节)" in out,
          "页眉写出变速（不是只印第一个速度）", out[:300])

    hh = os.path.join(tmp, "harmony.html")
    rc2, _, _ = run(exe, hm, "--html", hh)
    html = open(hh, encoding="utf-8").read()
    check(rc2 == 0, "HTML 导出成功")
    # 和弦一律浮在它所管的那个音符上方（标记行是从左往右排的，写在那里
    # 会被速度标记顶右移，和第 3 拍的和弦糊成一团），8 小节 x 2 = 16 个
    check(html.count("class='chordx'") == 16,
          "16 个和弦全部挂在音符上方，实际 %d" % html.count("class='chordx'"))
    check(html.count("class='tempo'") == 2,
          "速度标记只印 2 个（第1、5小节），不是每轨各印一遍，实际 %d"
          % html.count("class='tempo'"))
    check("♩=90" in html, "第 5 小节标出了 ♩=90")

    group("[15] 弱起（anacrusis）小节")
    # 歌本里大量曲子从弱拍进唱：`| 5 | 1' 7 6 5 |`。MIDI 里这个 5 就在 tick 0，
    # 第一小节天然不满四拍。照 `tick / 小节长` 划小节线会让整条网格左移一拍，
    # 谱面上每个小节的重音都落到第 4 拍，和弦也跟着错（G 会被算成 Cmaj7）。
    pk = os.path.join(FIXTURES, "pickup.mid")
    if not os.path.exists(pk):
        check(False, "素材 pickup.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, pk)
        check(rc == 0, "弱起文件能正常转换", err)
        check("弱起 1 拍" in out, "判出 1 拍弱起", out[:200])
        # 弱起小节自成一行，之后才是编号 1、2 的完整小节
        check("5  |\n" in out.split("[Vocal]")[1].split("[Piano]")[0],
              "弱起小节单独成栏（没有和后面的音挤在一起）", out[:400])
        check("[C] 1' 7 [Am] 6 5" in out,
              "第一个完整小节的音符与和弦都对", out[:400])
        # 弱起小节的和弦是 G（属和弦），不是把弱起的 5 并进 C 得到的 Cmaj7
        check("[G] 5  |" in out, "弱起小节标 G 而不是 Cmaj7", out[:400])
        check("Cmaj7" not in out, "没有把弱起的音的并进主和弦")

        # 关掉弱起应立即回到旧行为（方便用户对照/回退）
        rc2, out2, _ = run(exe, pk, "--no-pickup")
        check(rc2 == 0 and "弱起" not in out2, "--no-pickup 关闭弱起判定")
        check("5 1'" in out2, "关闭后第一小节变成「5 1' …」（网格未平移）", out2[:400])

        # 手动指定长度优先
        rc3, out3, _ = run(exe, pk, "--pickup", "2")
        check(rc3 == 0 and "弱起 2 拍" in out3, "--pickup 2 手动指定生效")

        # 超大拍数（v1.214.0）：旧版 CLI 这侧只有下界，--pickup 1e19 会一路走到
        # formatBeatCount() 的 llround（超出 long long 是未定义行为），溢出成 0 后
        # 报出「弱起 0 拍不小于整小节 4 拍」——拿 0 去说「不小于」。
        # 现在入口就按 64 拍上界拒绝，且与「写错了」分开报。
        rc7, _, err7 = run(exe, pk, "--pickup", "1e19")
        check(rc7 == 1 and "拍数过大" in err7,
              "--pickup 1e19 报「拍数过大」而不是「0 拍不小于 4 拍」", err7)
        rc8, _, err8 = run(exe, pk, "--pickup", "9223372036854775807")
        check(rc8 == 1 and "拍数过大" in err8, "--pickup 最大 long long 同样被拒", err8)
        # 上界之内仍按老口径判「不小于整小节」：64 拍能过参数关，栽在拍号关。
        rc9, _, err9 = run(exe, pk, "--pickup", "64")
        check(rc9 == 1 and "不小于整小节" in err9,
              "--pickup 64 仍报「不小于整小节」（上界没把两条成因并成一条）", err9)

        # 没有弱起的曲子不能被误判
        rc4, out4, _ = run(exe, os.path.join(FIXTURES, "sample.mid"))
        check(rc4 == 0 and "弱起" not in out4, "普通曲子不误判弱起", out4[:300])

        ph = os.path.join(tmp, "pickup.html")
        rc5, _, _ = run(exe, pk, "--html", ph)
        phtml = open(ph, encoding="utf-8").read()
        check(rc5 == 0 and "弱起 1 拍" in phtml, "HTML 页眉标注弱起")
        vocal = phtml.split("<h3>Vocal")[1].split("<h3>")[0]   # 两条轨各 3 栏
        measures = vocal.split("<span class='measure'>")[1:]
        check(len(measures) == 3, f"旋律轨渲染成 3 栏（弱起 + 2 小节），实际 {len(measures)}")
        check("class='barno'" not in measures[0], "弱起小节不印小节号")
        check("class='barno'>1<" in measures[1] and "class='barno'>2<" in measures[2],
              "第一个完整小节编号为 1、第二个为 2")

        px = os.path.join(tmp, "pickup.xml")
        rc6, _, _ = run(exe, pk, "--musicxml", px)
        body = open(px, encoding="utf-8").read()
        check(rc6 == 0 and 'number="0" implicit="yes"' in body,
              "弱起小节写成 number=0 implicit=yes")
        import xml.etree.ElementTree as ET2
        proot = ET2.fromstring(body)
        durs = []
        for part in proot.findall("part"):
            durs.append([(m.get("number"), sum(int(n.find("duration").text)
                                               for n in m.findall("note")
                                               if n.find("chord") is None))
                         for m in part.findall("measure")])
        check(all(d[0] == ("0", 480) for d in durs),
              "弱起小节时长是 1 拍（不补满 4 拍）", str(durs[:1]))
        check(all(all(x[1] == 1920 for x in d[1:]) for d in durs),
              "之后的完整小节仍是 4 拍", str(durs[:1]))

    group("[16] 一字多音：HTML 连音线 + MusicXML 歌词")
    # 8 个音、一行 4 个字 -> 每个字拖两个音。HTML 要给每个字画一条弧线，
    # MusicXML 要写 syllabic=begin/end 加成对的 <slur>；两边共用 assignLyrics。
    mel = os.path.join(FIXTURES, "melisma.mid")
    mlrc = os.path.join(FIXTURES, "melisma.lrc")
    if not os.path.exists(mel) or not os.path.exists(mlrc):
        check(False, "素材 melisma.mid / melisma.lrc 存在")
    else:
        mh = os.path.join(tmp, "melisma_slur.html")
        mx = os.path.join(tmp, "melisma_lyric.xml")
        rc, _, err = run(exe, mel, "--html", mh, "--musicxml", mx, "--lyrics", mlrc)
        h = open(mh, encoding="utf-8").read()
        x = open(mx, encoding="utf-8").read()
        check(rc == 0, "HTML 与 MusicXML 同一次导出都成功", err)
        check("class='staff hasslur'" in h, "有连音线时旋律轨抬高和弦带")
        check(h.count("class='sgrp'") == 4, "四个字各一条连音线弧线",
              str(h.count("class='sgrp'")))

        # 每条弧线必须正好圈住两个音符，不能只圈一个、也不能把整小节圈进去
        sizes, pos = [], 0
        while True:
            i = h.find("class='sgrp'", pos)
            if i < 0:
                break
            sizes.append(inner_span(h[i:], "class='sgrp'").count("class='note "))
            pos = i + 1
        check(sizes == [2, 2, 2, 2], "每条弧线正好跨两个音符", str(sizes))

        import xml.etree.ElementTree as ET3
        root = ET3.fromstring(x)      # 顺便验证 XML 良构
        texts = [n.findtext("lyric/text") for n in root.iter("note")
                 if n.find("lyric") is not None and n.findtext("lyric/text")]
        check("".join(texts) == "一二三四", "MusicXML 歌词完整且顺序正确", str(texts))
        # XSD 把 <lyric> 写成 <xs:choice>：<extend/> 独占时不能再带 <syllabic>。
        # 旧写法 <syllabic>end</syllabic><extend/> 两条分支都不占，MuseScore 能
        # 容忍，严格校验的导入器会拒收整份文件（v1.204.0 修）。
        lnotes = [n for n in root.iter("note") if n.find("lyric") is not None]
        syl = [n.findtext("lyric/syllabic") for n in lnotes]
        check(syl == ["begin", None] * 4,
              "首音写 syllabic=begin，延续音不再写 syllabic", str(syl))
        ext = [n.find("lyric/extend") is not None for n in lnotes]
        check(ext == [False, True] * 4,
              "延续音靠 <extend/> 表示拖腔（首音不写）", str(ext))
        stops = [n.find("lyric/extend").get("type") for n in lnotes
                 if n.find("lyric/extend") is not None]
        check(stops == ["stop"] * 4, "末尾音 extend 带 type=stop", str(stops))
        starts = len(root.findall(".//slur[@type='start']"))
        stops = len(root.findall(".//slur[@type='stop']"))
        check(starts == 4 and stops == 4, "slur 起止各 4 个且配对", f"{starts}/{stops}")
        first = next(iter(root.iter("note")), None)
        tags = [c.tag for c in first] if first is not None else []
        check("notations" in tags and "lyric" in tags
              and tags.index("notations") < tags.index("lyric"),
              "notations 写在 lyric 之前（MusicXML 子元素顺序）", str(tags))
        durs = [sum(int(n.find("duration").text) for n in m.findall("note")
                    if n.find("chord") is None)
                for m in root.iter("measure")]
        check(all(v == 1920 for v in durs), "带歌词后每小节仍是 4 拍", str(durs))

        # 不给 --lyrics 要完全回到旧格式
        mx0 = os.path.join(tmp, "melisma_nolyric.xml")
        run(exe, mel, "--musicxml", mx0)
        x0 = open(mx0, encoding="utf-8").read()
        check("<lyric" not in x0 and "<slur" not in x0,
              "不带 --lyrics 的 MusicXML 保持旧格式")

    # ---- 17. MIDI 内置歌词（0x05 lyric meta） ----
    # 卡拉 OK .mid 自带精确 tick 的歌词流，不需要另外找 LRC。事件流里混着
    # @ 元数据、-/_ 延续符、/ 换行、+ 续行前缀、中文标点、英文单词。
    group("[17] MIDI 内置歌词（0x05 lyric meta）")
    kar = os.path.join(FIXTURES, "karaoke.mid")
    if not os.path.exists(kar):
        check(False, "素材 karaoke.mid 存在（先跑 make_fixture.py）")
    else:
        kh = os.path.join(tmp, "karaoke.html")
        kx = os.path.join(tmp, "karaoke.xml")
        rc, out, err = run(exe, kar, "--html", kh, "--musicxml", kx)
        check(rc == 0, "带内置歌词的 MIDI 能正常转换", err)
        check("MIDI 内置歌词: 5 个音节" in out, "控制台提示已自动加载内置歌词")
        h = open(kh, encoding="utf-8").read()
        check("歌词：MIDI 内置（5 音节）" in h, "页眉标注歌词来源")
        words = [w for w in re.findall(r"<span class='lyric'>([^<]*)</span>", h) if w]
        check(words == ["你", "好", "世", "界", "Hello"],
              "五个音节（含英文单词）按 tick 精确落位", str(words))
        check(h.count("class='sgrp'") == 3,
              "3 条连音线（你/好/Hello 各拖两个音）", str(h.count("class='sgrp'")))

        import xml.etree.ElementTree as ET4
        root = ET4.fromstring(open(kx, encoding="utf-8").read())
        texts = [n.findtext("lyric/text") for n in root.iter("note")
                 if n.find("lyric") is not None and n.findtext("lyric/text")]
        check("".join(texts) == "你好世界Hello", "MusicXML 歌词完整且顺序正确", str(texts))
        syl = [n.findtext("lyric/syllabic") for n in root.iter("note")
               if n.find("lyric") is not None]
        check(syl == ["begin", None, "begin", None, "single", "single",
                      "begin", None],
              "一字多音只有首音写 begin，一音一字写 single", str(syl))
        st = len(root.findall(".//slur[@type='start']"))
        sp = len(root.findall(".//slur[@type='stop']"))
        check(st == 3 and sp == 3, "3 对 slur 起止配对", f"{st}/{sp}")
        durs = [sum(int(n.find("duration").text) for n in mm.findall("note")
                    if n.find("chord") is None) for mm in root.iter("measure")]
        check(all(v == 1920 for v in durs), "带内置歌词后每小节仍是 4 拍", str(durs))

        koff = os.path.join(tmp, "karaoke_off.html")
        rc2, out2, _ = run(exe, kar, "--no-midi-lyrics", "--html", koff)
        hoff = open(koff, encoding="utf-8").read()
        check(rc2 == 0 and "已忽略 MIDI 内置歌词" in out2, "--no-midi-lyrics 生效")
        check(not [w for w in re.findall(r"<span class='lyric'>([^<]*)</span>", hoff) if w]
              and "歌词：MIDI 内置" not in hoff,
              "关掉后没有任何歌词字，页眉也不再标注来源")

        kext = os.path.join(tmp, "karaoke_ext.html")
        rc3, out3, _ = run(exe, kar, "--html", kext,
                           "--lyrics", os.path.join(FIXTURES, "melisma.lrc"))
        hext = open(kext, encoding="utf-8").read()
        check(rc3 == 0 and "外部歌词优先" in out3, "显式 LRC 时控制台说明优先级")
        check("歌词：外部 LRC（8 字，挂上 4 字，4 字没有音头可挂）" in hext
              and "<span class='lyric'>一</span>" in hext
              and "<span class='lyric'>你</span>" not in hext,
              "谱面用的是外部 LRC 而不是内置歌词，且页眉报出挂上 4 字")

        # v1.286.0：外部 JSON 歌词页眉曾被写成「外部 LRC」（同页提示栏
        # lyric_info 早按 detectLyricFormat 分格式说「按 JSON 解析」）；
        # 外部歌词丢字时页眉也没有挂上数。两种格式、丢字与全挂上各核一次。
        jlp = os.path.join(tmp, "ext_ten.json")
        with open(jlp, "w", encoding="utf-8") as f:
            f.write("[" + ",".join(
                '{"start_beat":%d,"text":"%s"}' % (i, chr(0x4E00 + i))
                for i in range(10)) + "]")
        kj = os.path.join(tmp, "karaoke_json.html")
        rcj, outj, errj = run(exe, kar, "--html", kj, "--lyrics", jlp)
        hj = open(kj, encoding="utf-8").read()
        jspans = [t for t in re.findall(r"<span class='lyric'>([^<]*)</span>", hj)
                  if t]
        check(rcj == 0 and "歌词已加载: 10 字" in outj,
              "外部 JSON 歌词按「字」计数加载", (rcj, outj[:120], errj[:120]))
        check("歌词：外部 JSON（10 字，挂上 8 字，2 字没有音头可挂）" in hj,
              "页眉把 JSON 外部歌词标成 JSON 并报挂上 8 字",
              (re.search(r"歌词：[^｜<]*", hj) or [""])[0])
        check(len(jspans) == 8, "JSON 外部歌词 HTML 实印 8 字", str(len(jspans)))
        check("2 个歌词字没有音头可挂（共 10 字，挂上 8 字）" in errj,
              "命令行警告与页眉同组", errj[:200])

        j3p = os.path.join(tmp, "ext_three.json")
        with open(j3p, "w", encoding="utf-8") as f:
            f.write('[{"start_beat":0,"text":"甲"},{"start_beat":1,"text":"乙"},'
                    '{"start_beat":2,"text":"丙"}]')
        kj3 = os.path.join(tmp, "karaoke_json3.html")
        rcj3, _, _ = run(exe, kar, "--html", kj3, "--lyrics", j3p)
        hj3 = open(kj3, encoding="utf-8").read()
        check(rcj3 == 0 and "歌词：外部 JSON" in hj3
              and "歌词：外部 JSON（" not in hj3 and "歌词：外部 LRC" not in hj3,
              "JSON 全挂上时页眉只换格式名、不追加挂上数",
              (re.search(r"歌词：[^｜<]*", hj3) or [""])[0])

        snoly = os.path.join(tmp, "sample_nolyrics.xml")
        run(exe, os.path.join(FIXTURES, "sample.mid"), "--musicxml", snoly)
        xs = open(snoly, encoding="utf-8").read()
        check("<lyric" not in xs and "<slur" not in xs,
              "无内置歌词的素材仍导出无词 MusicXML")

    group("[18] 中途变拍号 + 变速 + 鼓轨 + 内置歌词（混合压力素材）")
    import xml.etree.ElementTree as ET
    meter = os.path.join(FIXTURES, "meter.mid")
    if not os.path.exists(meter):
        check(False, "素材 meter.mid 存在（先跑 make_fixture.py）")
    else:
        mh = os.path.join(tmp, "meter.html")
        mx = os.path.join(tmp, "meter.xml")
        rc, out, err = run(exe, meter, "--html", mh, "--musicxml", mx)
        check(rc == 0, "混合素材能正常转换", err)
        check("拍号=4/4 → 3/4(第3小节) → 6/8(第5小节)" in out,
              "控制台报出完整拍号摘要，而不是只报最后一个 6/8")
        check("拍号变化 2 处" in out, "控制台提示按段划分小节线")
        check("弱起" not in out and "弱起" not in open(mh, encoding="utf-8").read(),
              "不再误判出「弱起 4 拍」")
        check("已跳过 6 个打击乐音符" in out, "鼓轨仍被正确丢弃")

        txt = out
        check("[3/4]" in txt and "[6/8]" in txt,
              "文本谱在变化小节印出新拍号")
        check(txt.count("|") >= 6, "谱面按 6 个小节划分", str(txt.count("|")))

        h = open(mh, encoding="utf-8").read()
        check("4/4 → 3/4(第3小节) → 6/8(第5小节)" in h, "HTML 页眉写出拍号摘要")
        # 变拍号是「逐行生效」的标记（v1.271.0）：这一份有两条谱行，
        # 每行各标一次 3/4 与 6/8，所以是 4 个而不是 2 个。
        check(h.count("class='meter'>") == 4 and
              h.count("class='meter'>3/4") == 2 and
              h.count("class='meter'>6/8") == 2,
              "HTML 两条谱行各标两个拍号标签（逐行生效）")
        check(h.count("class='tempo'>") == 2, "变速标记与拍号标记共存")
        check(h.count("<span class='measure'>") == 12,
              "两条轨各 6 小节，没有跳号或补错", str(h.count("<span class='measure'>")))
        check(h.count("歌词：MIDI 内置（24 音节）") == 1 and h.count("class='sgrp'") == 2,
              "变拍号下内置歌词仍能对齐，且只有 2 组一字多音")

        root = ET.parse(mx).getroot()
        parts = root.findall("part")
        check(len(parts) == 2, "MusicXML 两个声部（鼓轨已丢弃）", str(len(parts)))
        p1 = parts[0].findall("measure")
        check(len(p1) == 6, "6 个小节", str(len(p1)))
        durs = [sum(int(n.find("duration").text) for n in m.findall("note")
                    if n.find("chord") is None) for m in p1]
        check(durs == [1920, 1920, 1440, 1440, 1440, 1440],
              "每小节时长跟着拍号变（4/4=1920、3/4=6/8=1440）", str(durs))
        times = [(m.get("number"),
                  (m.find("attributes/time").findtext("beats") + "/" +
                   m.find("attributes/time").findtext("beat-type"))
                  if m.find("attributes/time") is not None else None)
                 for m in p1]
        check([t for _, t in times if t] == ["4/4", "3/4", "6/8"] and
              [n for n, t in times if t] == ["1", "3", "5"],
              "只在第 1/3/5 小节重写 <time>，值分别是 4/4、3/4、6/8", str(times))
        lyr = "".join(n.findtext("lyric/text") or ""
                      for n in p1[0].iter("note") if n.find("lyric") is not None)
        check(lyr == "春风又", "MusicXML 第一小节歌词正确", lyr)
        sl = [x.get("type") for x in parts[0].iter("slur")]
        check(sl.count("start") == 2 and sl.count("stop") == 2,
              "2 对 slur 起止配对", str(sl))

        # 单拍号素材不受影响
        sh = os.path.join(tmp, "sample_meter_reg.html")
        sx = os.path.join(tmp, "sample_meter_reg.xml")
        run(exe, os.path.join(FIXTURES, "sample.mid"), "--html", sh, "--musicxml", sx)
        shs = open(sh, encoding="utf-8").read()
        check("class='meter'>" not in shs and "拍号变化" not in shs,
              "单拍号素材不出现拍号标签")
        sroot = ET.parse(sx).getroot()
        per_part = [sum(1 for m in p.findall("measure")
                        if m.find("attributes/time") is not None)
                    for p in sroot.findall("part")]
        check(per_part and all(v == 1 for v in per_part),
              "单拍号 MusicXML 每个声部只写一次 <time>", str(per_part))

    group("[19] 中途转调 1=C → 1=D → 1=F（调号 map 全链路）")
    mod = os.path.join(FIXTURES, "modulation.mid")
    if not os.path.exists(mod):
        check(False, "素材 modulation.mid 存在（先跑 make_fixture.py）")
    else:
        mh = os.path.join(tmp, "modulation.html")
        mx = os.path.join(tmp, "modulation.xml")
        rc, out, err = run(exe, mod, "--html", mh, "--musicxml", mx)
        check(rc == 0, "转调素材能正常转换", err)
        check("1=C 大调 → 1=D(第5小节) → 1=F(第9小节)" in out,
              "文本谱页眉写出完整转调链")
        check("转调 2 处" in out, "控制台提示唱名按各段调号换算")
        check("[转1=D]" in out and "[转1=F]" in out,
              "文本谱在第 5 / 第 9 小节标注转调")
        # 三段旋律每小节第一个音都是 C4，唱名必须各不相同
        check("1 2 3 4" in out and "#6, 1 2 3" in out and "5, 1 2 3" in out,
              "同一个 C4 在三段分别记作 1 / #6, / 5,")
        check("[Bb]" in out and "[A#]" not in out,
              "降号调里 Bb 和弦不写成 A#")

        h = open(mh, encoding="utf-8").read()
        check("1=C 大调 → 1=D(第5小节) → 1=F(第9小节)" in h,
              "HTML 页眉写出完整转调链")
        check(h.count("class='keychg'>") == 4,
              "两条轨各 2 个转调标签", str(h.count("class='keychg'>")))
        check("class='keychg'>转 1=D" in h and "class='keychg'>转 1=F" in h,
              "转调标签内容正确")
        check(".keychg{" in h, "转调标签有独立样式")
        check(h.count("<span class='measure'>") == 24,
              "两条轨各 12 小节，没有跳号", str(h.count("<span class='measure'>")))
        check(h.count("歌词：MIDI 内置（46 音节）") == 1 and h.count("class='sgrp'") == 2,
              "转调下内置歌词与一字多音弧线不受影响")

        root = ET.parse(mx).getroot()
        for idx, p in enumerate(root.findall("part")):
            fifths = [k.findtext("fifths") for k in p.iter("key")]
            modes = [k.findtext("mode") for k in p.iter("key")]
            check(fifths == ["0", "2", "-1"],
                  f"声部{idx + 1} 依次写出 C / D / F 三个调号", str(fifths))
            check(modes == ["major", "major", "major"],
                  f"声部{idx + 1} 的 mode 跟着调号走", str(modes))
            measures = p.findall("measure")
            check(len(measures) == 12, f"声部{idx + 1} 仍是 12 小节",
                  str(len(measures)))
            durs = [sum(int(n.find("duration").text) for n in m.findall("note")
                        if n.find("chord") is None) for m in measures]
            check(all(v == 1920 for v in durs),
                  f"声部{idx + 1} 转调不改变小节时长", str(durs))
            # attributes 子元素顺序固定：key 必须排在 time/divisions 之后、
            # clef 之前；本素材没有变拍号，变化小节只应出现一个 <key>
            ks = [m.get("number") for m in measures if m.find("attributes/key") is not None]
            check(ks == ["1", "5", "9"],
                  f"声部{idx + 1} 只在第 1/5/9 小节写 <key>", str(ks))
            ts = [m.get("number") for m in measures if m.find("attributes/time") is not None]
            check(ts == ["1"], f"声部{idx + 1} 没变拍号就只写一次 <time>", str(ts))
        check(len(root.findall("part")) == 2, "鼓轨仍被丢弃，只剩两个声部")
        sl = [x.get("type") for x in root.iter("slur")]
        check(sl.count("start") == 2 and sl.count("stop") == 2,
              "2 对 slur 起止配对", str(sl))

        # --key 手工覆盖：转调是相对量，整条链跟着平移
        rc2, out2, _ = run(exe, mod, "--key", "G")
        check(rc2 == 0 and "1=G 大调 → 1=A(第5小节) → 1=C(第9小节)" in out2,
              "--key G 时转调链整体平移，没有跳回 MIDI 绝对调号")
        rc3, out3, _ = run(exe, mod, "--key", "Em")
        check("1=G (E小调, 主音=6) → 1=A(第5小节) → 1=C(第9小节)" in out3,
              "小调按首调 1=关系大调 参与转调")

        # --no-key-changes：全曲一个调，XML 也只写一次 <key>
        oh = os.path.join(tmp, "modulation_off.html")
        ox = os.path.join(tmp, "modulation_off.xml")
        run(exe, mod, "--no-key-changes", "--html", oh, "--musicxml", ox)
        rc4, out4, _ = run(exe, mod, "--no-key-changes")
        check("1=C 大调    4/4" in out4 and "→ 1=D" not in out4,
              "--no-key-changes 后页眉只有曲首调性")
        check("转调" not in out4, "--no-key-changes 后不再提示转调")
        check("class='keychg'>" not in open(oh, encoding="utf-8").read(),
              "关闭后 HTML 没有转调标签")
        oroot = ET.parse(ox).getroot()
        off_fifths = [k.findtext("fifths") for k in oroot.iter("key")]
        check(off_fifths == ["0", "0"],
              "关闭后每个声部只写一次曲首调号", str(off_fifths))

        # 只有一个 0x59 的普通素材：行为与旧版完全一致
        sh = os.path.join(tmp, "sample_key_reg.html")
        run(exe, os.path.join(FIXTURES, "sample.mid"), "--html", sh)
        check("class='keychg'>" not in open(sh, encoding="utf-8").read() and
              "→ 1=" not in open(sh, encoding="utf-8").read(),
              "单调号素材不出现任何转调标记")

    # ---- [20] 五声调式：宫音校正 ----
    # pentatonic.mid 故意不写 0x59，KS 七声轮廓会把它判成 G 大调（1=G），
    # 但它是 C 宫系统的 G 徵调式，正确记法应是 1=C。
    group("[20] 五声调式宫音校正（C 宫 / G 徵）")
    pent = os.path.join(FIXTURES, "pentatonic.mid")
    if not os.path.exists(pent):
        check(False, "素材 pentatonic.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, pent)
        check(rc == 0, "五声素材正常转换", err)
        check("1=C 大调 · G 徵调式（宫音 C）" in out,
              "自动猜调按宫音校正为 1=C 并标出调式", out[:260])
        check("[C] 1 2 3 5" in out,
              "C D E G 记作 1 2 3 5（终止音 G 不是 1）", out[:400])
        check("五声调式: G 徵调式（宫音 C）" in out, "控制台提示调式判定")

        rc2, off, _ = run(exe, pent, "--no-pentatonic")
        check("1=G 大调    4/4" in off and "调式" not in off,
              "--no-pentatonic 回到 KS 的 1=G 且无调式标注", off[:260])
        check("[C] 4, 5, 6, 1" in off,
              "关闭后 G 被记成 1（对照，证明校正确实生效）", off[:400])

        rc3, gong, _ = run(exe, pent, "--gong", "F")
        check("1=F 大调 · G 商调式（宫音 F）" in gong,
              "--gong F 手工指定宫音并按终止音推调式", gong[:260])
        rc4, manual, _ = run(exe, pent, "--key", "C")
        check("1=C 大调    4/4" in manual and "调式" not in manual,
              "--key 手工指定时不附加调式标注", manual[:260])
        rc5, helpout, _ = run(exe, "--help")
        check("--gong" in helpout and "--no-pentatonic" in helpout,
              "帮助列出五声调式参数")

        ph = os.path.join(tmp, "pentatonic.html")
        px = os.path.join(tmp, "pentatonic.xml")
        rc6, _, _ = run(exe, pent, "--html", ph, "--musicxml", px)
        check(rc6 == 0, "导出五声素材的 HTML / MusicXML")
        body = open(ph, encoding="utf-8").read()
        check("G 徵调式（宫音 C）" in body and "五声宫音校正" in body,
              "HTML 页眉写出调式名与识别来源")
        xroot = ET.parse(px).getroot()
        fifths = [k.findtext("fifths") for k in xroot.iter("key")]
        check(fifths == ["0", "0"],
              "XML 按宫音写 C 大调调号（每个声部一次）", str(fifths))
        words = [w.text for w in xroot.iter("words")]
        # v1.20 起 0x06 marker 也写成 <words>，所以这里不再要求列表只剩一项
        check("G 徵调式（宫音 C）" in words and "Pentatonic" in words,
              "XML 谱头写出调式文字标记与 0x06 段落名", str(words))
        m1 = xroot.find("part/measure")
        tags = [c.tag for c in m1]
        check("direction" in tags and tags.index("attributes") < tags.index("direction"),
              "direction 排在 attributes 之后", str(tags))
        # --gong 是硬指定宫音，曲子未必落在那支五声上。落音 G 在 12 个宫音
        # 里只有 5 个是正音（C 徵 / Eb 角 / F 商 / G 宫 / Bb 羽），另外 7 个
        # G 是偏音。旧版对那 7 个照样写「G 宫调式（宫音 D）」——宫调式的主音
        # 必须就是宫音，这句自相矛盾，用户会以为程序判对了调式。
        # 判据不能是「落音 == 宫音」——那是因为宫调式才成立。真正的约束是
        # 「落音 − 宫音」必须落在五声音级上，且调式名与这个音程一致。
        SEMI = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4,
                "F": 5, "F#": 6, "Gb": 6, "G": 7, "G#": 8, "Ab": 8,
                "A": 9, "A#": 10, "Bb": 10, "B": 11}
        PENTA = {0: "宫", 2: "商", 4: "角", 7: "徵", 9: "羽"}
        bad_gong, mode_reported = [], []
        for g in ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"):
            _rc, gout, _ = run(exe, pent, "--gong", g)
            m = re.search(r"五声调式: (.+?)，首调 1=", gout)
            lbl = m.group(1) if m else ""
            mm = re.match(r"^(\S+) (宫|商|角|徵|羽)调式（宫音 (\S+)）$", lbl)
            if not mm:
                continue
            mode_reported.append(g)
            final_name, mode_name, gong_name = mm.groups()
            rel = (SEMI[final_name] - SEMI[gong_name]) % 12
            if PENTA.get(rel) != mode_name:
                bad_gong.append(g + ":" + lbl)
        check(not bad_gong,
              "12 个宫音：报出的调式名都与「落音−宫音」的音程对得上", str(bad_gong))
        # 落音是 G：只有 C 徵 / Eb 角 / F 商 / G 宫 / Bb 羽这 5 个宫音能让 G 当正音
        check(mode_reported == ["C", "D#", "F", "G", "A#"],
              "12 个宫音里只有落音是正音的 5 个才报调式名", str(mode_reported))

        rc7, gd, _ = run(exe, pent, "--gong", "D")
        check("宫音 D（落音 G 是清角，不在五声内）" in gd and
              "G 宫调式（宫音 D）" not in gd,
              "--gong D：落音是清角时给实话，不再谎称宫调式", gd[:260])
        check("1=D 大调" in gd, "宫音仍是 1 的位置（1=D 不变）", gd[:260])

        gdh = os.path.join(tmp, "pentatonic_gongd.html")
        gdx = os.path.join(tmp, "pentatonic_gongd.xml")
        run(exe, pent, "--gong", "D", "--html", gdh, "--musicxml", gdx)
        gdbody = open(gdh, encoding="utf-8").read()
        check("宫音 D（落音 G 是清角，不在五声内）" in gdbody,
              "HTML 页眉同样给实话")
        gdwords = [w.text for w in ET.parse(gdx).getroot().iter("words")]
        check("宫音 D（落音 G 是清角，不在五声内）" in gdwords,
              "MusicXML 谱头同样给实话", str(gdwords))

    # ---- [21] LRC × tempo map：变速曲目的歌词不能整体错位 ----
    # tempolrc.mid 前 4 小节 120BPM、后 4 小节 60BPM，LRC 时间戳写真实秒。
    # 旧解析器按曲首 120BPM 换算：12 秒 -> tick 11520（差一整小节），
    # 16 / 20 秒甚至超出曲终，后半段歌词直接消失。
    group("[21] LRC 时间轴按 tempo map 分段对齐")
    import xml.etree.ElementTree as ETlrc
    tlm = os.path.join(FIXTURES, "tempolrc.mid")
    tll = os.path.join(FIXTURES, "tempolrc.lrc")
    if not (os.path.exists(tlm) and os.path.exists(tll)):
        check(False, "素材 tempolrc.mid / tempolrc.lrc 存在（先跑 make_fixture.py）")
    else:
        expect = ["春风又绿", "江南岸边", "明月何时", "照我还乡",
                  "小楼昨夜", "又东风起", "故国不堪", "回首月中"]

        def bar_lyrics(exe, mid, lrc, tag):
            xmlp = os.path.join(tmp, f"tl_{tag}.xml")
            rc, out, err = run(exe, mid, "--musicxml", xmlp, "--lyrics", lrc)
            if rc != 0:
                return [], out, err
            root = ETlrc.parse(xmlp).getroot()
            return [''.join((ly.findtext("text") or "")
                            for ly in m.iter("lyric"))
                    for m in root.find("part").findall("measure")], out, err

        bars, out, err = bar_lyrics(exe, tlm, tll, "main")
        check(len(bars) == 8, "MusicXML 导出 8 个小节", str(len(bars)))
        check(bars == expect,
              "8 小节歌词逐节落在正确位置（后半段没有跑偏/丢失）", str(bars))
        check("LRC 时间轴: 检测到 1 处变速" in out,
              "控制台提示歌词秒数已按 tempo map 分段换算", out[:300])
        check("♩=120 → 60(第5小节)" in out, "页眉写出变速摘要", out[:300])

        ob = os.path.join(FIXTURES, "tempolrc_offset.lrc")
        bars_off, _, _ = bar_lyrics(exe, tlm, ob, "offset")
        check(bars_off == expect,
              "[offset:-2000] + 大写 OFFSET/元数据 与主 LRC 等价", str(bars_off))

        mb = os.path.join(FIXTURES, "tempolrc_multi.lrc")
        bars_multi, _, _ = bar_lyrics(exe, tlm, mb, "multi")
        check(len(bars_multi) == 8 and bars_multi[0] == "重复一句"
              and bars_multi[4].startswith("重"),
              "一行两个时间戳时，副歌重复句在 0 秒与 8 秒各出现一次",
              str(bars_multi))

        th = os.path.join(tmp, "tempolrc.html")
        run(exe, tlm, "--html", th, "--lyrics", tll)
        body = open(th, encoding="utf-8").read()
        # HTML 里每个字是独立的 <span class='lyric'>，整句不会连成字符串
        words = re.findall(r"class='lyric'>([^<]*)<", body)
        check(''.join(words) == ''.join(expect),
              "HTML 谱面逐字写出变速后的完整 32 个歌词字", ''.join(words))

        # 单调速素材零回归：sample.mid 的 LRC 行为不能因为换了解析器而变
        bars_plain, _, _ = bar_lyrics(
            exe, os.path.join(FIXTURES, "sample.mid"),
            os.path.join(FIXTURES, "sample.lrc"), "plain")
        check(any(b for b in bars_plain),
              "单调速素材的 LRC 仍能正常出词", str(bars_plain))

    # ---- [22] 演奏表情：解析层早就有的数据要真正落到三个输出层 ----
    # expression.mid 把 CC11 渐强/渐弱、note-on 力度重音、等间隔断奏、
    # 弯音上滑/下滑/颤音、0x06 段落标记全混在一条等间隔旋律上。
    group("[22] 力度与演奏法三层输出同步")
    import xml.etree.ElementTree as ETex
    exm = os.path.join(FIXTURES, "expression.mid")
    if not os.path.exists(exm):
        check(False, "素材 expression.mid 存在（先跑 make_fixture.py）")
    else:
        exh = os.path.join(tmp, "expression.html")
        exx = os.path.join(tmp, "expression.xml")
        rc, out, err = run(exe, exm, "--html", exh, "--musicxml", exx)
        check(rc == 0, "导出表情素材的 HTML / MusicXML", err[:200])
        check("演奏表情: 力度 11" in out and "渐强 1" in out and
              "渐弱 1" in out and "滑音/颤音 3" in out and "段落 2" in out,
              "CLI 汇总各类表情计数", out[:300])
        check("[Verse]" in out and "[Chorus]" in out and
              "[cresc.]" in out and "[dim.]" in out,
              "文本谱写出段落名与渐强渐弱")
        check("▼" in out and "·" in out and "↗" in out and
              "↘" in out and "tr" in out and "4>" in out,
              "文本谱写出断奏/重音/上滑/下滑/颤音")
        piano = strip_write_logs(out.split("[Piano]")[-1]) if "[Piano]" in out else ""
        check("↘" not in piano and "↗" not in piano and "tr" not in piano,
              "伴奏轨不继承旋律的弯音记号（按通道索引）", piano[:200])
        check("tr" not in strip_write_logs(
            "[Piano] (24 音符)\n1,+3,+5, - - -  |\n"
            "HTML 谱面已写入: /tmp/m2j-smoke-cozkatrj/expression.html\n"),
            "写入日志里随机路径含 tr 也不污染伴奏轨记号断言")

        body = open(exh, encoding="utf-8").read()
        for cls, label in (("section", "段落名"), ("wedge", "渐强渐弱"),
                           ("dyn", "力度"), ("artic", "演奏法")):
            check(f"class='{cls}'>" in body, f"HTML 写出{label}标记")
        check("Verse" in body and "Chorus" in body, "HTML 段落名内容正确")
        check("渐强 1" in body and "段落 2" in body, "HTML 页眉写出表情摘要")
        check(body.count("class='artic'>") == 9,
              "HTML 演奏法记号共 9 处（4 重音 + 2 断奏 + 3 弯音）",
              str(body.count("class='artic'>")))

        root = ETex.parse(exx).getroot()
        dyns = [c.tag for d in root.iter("dynamics") for c in d]
        check("p" in dyns and "ff" in dyns, "MusicXML 写出 <dynamics>")
        check([w.get("type") for w in root.iter("wedge")] ==
              ["crescendo", "stop", "diminuendo", "stop"],
              "MusicXML 渐强渐弱的 start/stop 成对")
        words = [w.text for w in root.iter("words")]
        check("Verse" in words and "Chorus" in words, "MusicXML 写出段落名")
        arts = [c.tag for a in root.iter("articulations") for c in a]
        check("staccatissimo" in arts and "staccato" in arts and
              arts.count("accent") == 4, "MusicXML 断奏与 4 个重音", str(arts))
        check(len(list(root.iter("slide"))) == 4 and
              len(list(root.iter("trill-mark"))) == 1,
              "MusicXML 上滑/下滑用 slide 成对，颤音用 trill-mark")
        sounds = [s.get("dynamics") for s in root.iter("sound")
                  if s.get("dynamics")]
        check(bool(sounds) and all(0 < int(s) <= 100 for s in sounds),
              "MusicXML 试听力度百分比合法", str(sounds))

        # 关掉开关后三层必须一起静默，不能只关掉其中一两个
        oh = os.path.join(tmp, "ex_off.html")
        ox = os.path.join(tmp, "ex_off.xml")
        rc2, out2, _ = run(exe, exm, "--no-dynamics", "--html", oh, "--musicxml", ox)
        offbody = open(oh, encoding="utf-8").read()
        offroot = ETex.parse(ox).getroot()
        check(rc2 == 0 and "演奏表情:" not in out2,
              "--no-dynamics 关闭控制台摘要")
        check("class='section'" not in offbody and "class='artic'" not in offbody
              and "class='wedge'" not in offbody,
              "--no-dynamics 的 HTML 无表情标记")
        check(not list(offroot.iter("dynamics")) and
              not list(offroot.iter("wedge")) and
              not list(offroot.iter("articulations")),
              "--no-dynamics 的 MusicXML 无表情元素")
        _, help_out, _ = run(exe, "--help")
        check("--no-dynamics" in help_out, "帮助列出 --no-dynamics")

    # ---- [23] 声部乐器标注 + 倚音（装饰音） ----
    # parts.mid：Vocal=长笛(73) 带一个 B3->C4 倚音、Piano=钢琴(0) 柱式和弦、
    # Bass=原声贝斯(32) 低音线。验证「已解析未使用」的 0xC0 / 0x51 数据
    # 真正落到谱面，倚音识别按通道收紧、不误判快速经过音。
    group("[23] 声部乐器标注 + 倚音（装饰音）")
    import xml.etree.ElementTree as ETpart
    parts = os.path.join(FIXTURES, "parts.mid")
    if not os.path.exists(parts):
        check(False, "素材 parts.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, parts)
        check(rc == 0, "带声部标注的 MIDI 能正常转换", err[:200])
        check("声部：Vocal·长笛，Piano·钢琴，Bass·原声贝斯" in out,
              "文本谱页眉写出声部与 GM 乐器名", out[:300])
        # 倚音写成 (装饰音数字) 直接贴在主音前，例如 B3(7,) -> C4(1)
        check("(7,)1" in out,
              "文本谱写出倚音 B3->C4： (7,)1", out[:500])

        ph = os.path.join(tmp, "parts.html")
        px = os.path.join(tmp, "parts.xml")
        rc2, _, _ = run(exe, parts, "--html", ph, "--musicxml", px)
        check(rc2 == 0, "导出 parts.mid 的 HTML / MusicXML")
        hbody = open(ph, encoding="utf-8").read()
        check("声部：Vocal·长笛" in hbody, "HTML 页眉写出声部乐器标注")
        check("class='grace'>" in hbody, "HTML 写出倚音 <span class='grace'>")
        xroot = ETpart.parse(px).getroot()
        inst = [t.text for t in xroot.iter("instrument-name")]
        check("长笛" in inst and "钢琴" in inst and "原声贝斯" in inst,
              "MusicXML part-list 写出每个声部的 GM 乐器中文名", str(inst))
        n_grace = len(list(xroot.iter("grace")))
        check(n_grace == 1, "MusicXML 写出一个倚音 <grace/>", str(n_grace))

        # 真实曲目零回归：等间隔四分音符流（样本 / 真实录音）不应被误标成倚音。
        # 「已解析未使用」的字段（0xC0 音色号等）在无对应事件时不凭空产出标注，
        # 这一点由单元测试的构造样例锁死；这里用真实曲风样本做冒烟兜底。
        rc3, out3, _ = run(exe, os.path.join(FIXTURES, "sample.mid"))
        check("(7,)1" not in out3 and "(6,)1" not in out3,
              "普通等间隔旋律不被误标倚音", out3[:500])

    # ---- [24] 和弦转位 + 七和弦扩充 + MusicXML 和弦符号 ----
    # chords.mid 的四个和声窗：C/E（转位）、Bm7b5（半减七）、G7sus4（挂四七）、
    # 原位 C。转位只能由低音判定——音级集合完全相同，谱面却必须写 C/E。
    group("[24] 和弦转位 + 七和弦扩充 + MusicXML 和弦符号")
    import xml.etree.ElementTree as ETch
    cmid = os.path.join(FIXTURES, "chords.mid")
    if not os.path.exists(cmid):
        check(False, "素材 chords.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, cmid)
        check(rc == 0, "带转位和弦的 MIDI 能正常转换", err[:200])
        check("[C/E]" in out, "E 在低音时标出 C/E 转位", out[:400])
        check("[Bm7b5]" in out, "半减七标出 Bm7b5", out[:400])
        check("[G7sus4]" in out, "挂四七标出 G7sus4", out[:400])
        # 原位 C 不能带斜杠：整份谱里 "[C]" 只出现一次
        check(out.count("[C]") == 1,
              f"原位 C 不写斜杠，[C] 实际出现 {out.count('[C]')} 次")

        ch = os.path.join(tmp, "chords.html")
        cx = os.path.join(tmp, "chords.xml")
        rc2, _, err2 = run(exe, cmid, "--html", ch, "--musicxml", cx)
        check(rc2 == 0, "导出 chords.mid 的 HTML / MusicXML", err2[:200])
        hbody = open(ch, encoding="utf-8").read()
        check("C/E" in hbody and "Bm7b5" in hbody,
              "HTML 和弦带同步写出转位与半减七")

        xroot = ETch.parse(cx).getroot()
        harmonies = list(xroot.iter("harmony"))
        check(len(harmonies) == 4,
              f"MusicXML 写出 4 个 <harmony>，实际 {len(harmonies)}")
        bass = [b.text for b in xroot.iter("bass-step")]
        check(bass == ["E"], f"转位和弦写出 <bass-step>E</bass-step>，实际 {bass}")
        kinds = [k.get("text") for k in xroot.iter("kind")]
        check("m7b5" in kinds and "7sus4" in kinds,
              f"<kind text> 保留 m7b5 / 7sus4 显示后缀，实际 {kinds}")

    # ---- [25] 渐快 / 渐慢折叠 ----
    # tempo_ramp.mid 里 accel. 13 个节点、rit. 13 个节点，中间夹恒定速度，
    # 最后阶跃回 120。旧版会把 28 个点全当变速列进页眉（五条全指同一小节），
    # HTML 每小节采样一次速度，MusicXML 则因为节点不落在小节线上而整段丢失。
    group("[25] 渐快 / 渐慢：连续 set_tempo 收敛成 rit. / accel.")
    rmid = os.path.join(FIXTURES, "tempo_ramp.mid")
    if not os.path.exists(rmid):
        check(False, "素材 tempo_ramp.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, rmid)
        check(rc == 0, "带渐变速度的 MIDI 能正常转换", err[:200])
        head = out.split("----")[0]
        check("accel. 100→140" in head, "页眉写出渐快 accel. 100→140", head[:300])
        check("rit. 140→80" in head, "页眉写出渐慢 rit. 140→80", head[:300])
        check(head.count("第2小节") <= 1,
              f"页眉不再重复罗列同一小节，实际 {head.count('第2小节')} 次")
        # 28 个自动化节点不能逐点出现在页眉里：分隔符 " → " 只有 3 个
        # （渐变内部的 100→140 没有空格，不会误计）
        check(head.count(" → ") <= 4,
              f"页眉分隔符 <= 4（折叠生效），实际 {head.count(' → ')}")

        rh = os.path.join(tmp, "ramp.html")
        rx = os.path.join(tmp, "ramp.xml")
        rc2, _, err2 = run(exe, rmid, "--html", rh, "--musicxml", rx)
        check(rc2 == 0, "导出 tempo_ramp.mid 的 HTML / MusicXML", err2[:200])
        hbody = open(rh, encoding="utf-8").read()
        temples = re.findall(r"<span class='tempo[^']*'>([^<]*)</span>", hbody)
        check(len(temples) == 4,
              f"HTML 只有 4 个速度标记（曲首 + 渐快 + 渐慢 + a tempo），实际 {temples}")
        check(any("accel." in t for t in temples), "HTML 写出 accel. 记号")
        check(any("rit." in t for t in temples), "HTML 写出 rit. 记号")
        # 渐变段不再逐小节采样：谱面上只该有曲首 100 与 a tempo 120 两个
        # 具体 BPM，中间那些 116 / 108 之类的采样值一个都不该出现
        bpms = set(re.findall(r"♩=(\d+)", " ".join(temples)))
        check(bpms == {"100", "120"},
              f"HTML 只出现曲首与 a tempo 的具体 BPM，实际 {sorted(bpms)}")

        import xml.etree.ElementTree as ETt
        troot = ETt.parse(rx).getroot()
        words = [w.text or "" for w in troot.iter("words")]
        check("rit." in words, f"MusicXML 写出 <words>rit.</words>，实际 {words}")
        check("accel." in words, f"MusicXML 写出 <words>accel.</words>，实际 {words}")
        tempos = [(m.findtext("beat-unit"), m.findtext("per-minute"))
                  for m in troot.iter("metronome")]
        check(len(tempos) <= 6,
              f"<metronome> 不超过 6 个（不是逐节点），实际 {tempos}")
        check(("quarter", "100") in tempos and ("quarter", "120") in tempos,
              f"曲首与 a tempo 的阶跃速度仍在，实际 {tempos}")

        # 真实曲目零回归：单调速文件不应该冒出速度记号
        smid = os.path.join(FIXTURES, "sample.mid")
        rc3, sout, _ = run(exe, smid)
        check(rc3 == 0 and "rit." not in sout and "accel." not in sout,
              "单调速素材 sample.mid 不产生渐快渐慢记号")

    # ---- [26] 长音跨小节：延音线而不是休止符 ----
    # long_tie.mid 的旋律轨在第 4 小节放一个 6 拍长音、在第 7 小节放一个
    # 10 拍长音，钢琴轨每小节一个 4 拍柱式和弦（复调，用来验证长音不被门限放大）。
    # 旧版把超过全音符的时值钳到 4 拍，长音的余下时间变成休止符：
    #   | 3 - - - | 0 - 4 5 |     而不是     | 3 - - - | - - 4 5 |
    group("[26] 长音跨小节：延音线（- / <tie>）而不是休止符")
    lmid = os.path.join(FIXTURES, "long_tie.mid")
    if not os.path.exists(lmid):
        check(False, "素材 long_tie.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, lmid)
        check(rc == 0, "带跨小节长音的 MIDI 能正常转换", err[:200])
        # 只看旋律轨那一段
        sec = out.split("[Vocal]")[1].split("[Piano]")[0] if "[Vocal]" in out else out
        lines = [re.sub(r"\[[^\]]*\]\s*", "", ln).strip() for ln in sec.splitlines()]
        lines = [ln for ln in lines if ln and "|" in ln]
        check(len(lines) == 9, f"旋律轨共 9 小节，实际 {len(lines)}: {lines}")

        def barsig(i):
            return lines[i].replace("|", "").replace(" ", "")

        check(barsig(3) == "3---", f"6 拍长音首段写满一小节，实际 {lines[3]!r}")
        check(barsig(4).startswith("--45"),
              f"长音后段在下一小节续写「- -」，不是休止符，实际 {lines[4]!r}")
        check("0" not in barsig(4), f"延音段里不能出现休止符 0，实际 {lines[4]!r}")
        check(barsig(7) == "----", f"10 拍长音跨过整小节，实际 {lines[7]!r}")
        check(barsig(8).startswith("--76"),
              f"10 拍长音在第三小节收尾，实际 {lines[8]!r}")
        # 长音不该被门限放大：每个小节必须正好 4 拍。
        # 这份素材的音符全是四分及更长，所以「拍数 = token 数」。
        for i, ln in enumerate(lines):
            toks = re.sub(r"\[[^\]]*\]", "", ln).replace("|", " ").split()
            check(len(toks) == 4,
                  f"第 {i + 1} 小节正好 4 拍（长音没被放大），实际 {len(toks)}: {ln}")

        lh = os.path.join(tmp, "longtie.html")
        lx = os.path.join(tmp, "longtie.xml")
        rc2, _, err2 = run(exe, lmid, "--html", lh, "--musicxml", lx)
        check(rc2 == 0, "导出 long_tie.mid 的 HTML / MusicXML", err2[:200])

        hbody = open(lh, encoding="utf-8").read()
        dash_cells = hbody.count("<span class='num'>-</span>")
        check(dash_cells == 8,
              f"HTML 里单独写出的延音线共 8 个（6 拍 2 个 + 10 拍 6 个），实际 {dash_cells}")

        import xml.etree.ElementTree as ETl
        lroot = ETl.parse(lx).getroot()
        starts = len(lroot.findall(".//tie[@type='start']"))
        stops = len(lroot.findall(".//tie[@type='stop']"))
        check(starts == 3, f"MusicXML 写出 3 个 <tie type=start>，实际 {starts}")
        check(stops == 3, f"MusicXML 写出 3 个 <tie type=stop>，实际 {stops}")
        check(len(lroot.findall(".//tied[@type='start']")) == 3,
              "MusicXML 的 <tied> 与 <tie> 同步，记谱软件才画得出弧线")

        # 钢琴轨（复调）的 4 拍和弦不能被门限放大成 4.76 拍。
        # 柱式和弦在文本谱里并成一格 `1,+3,+5, - - -`（一格和弦 + 三条
        # 延音线 = 4 个 token），一旦被放大就会多出 `-.` 这类续接 token。
        psec = out.split("[Piano]")[1] if "[Piano]" in out else ""
        plines = [ln for ln in psec.splitlines() if "|" in ln]
        check(len(plines) == 9, f"钢琴轨 9 个柱式和弦各占一行，实际 {len(plines)}")
        bad = [ln for ln in plines
               if len(ln.replace("|", " ").split()) != 4
               or "0" in ln or "+" not in ln]
        check(not bad,
              f"复调轨的每个和弦正好 4 个 token（一格和弦 + 三条延音线），实际异常行 {bad[:2]}")

    # ---- [27] 同轨复调：一条轨里两个声部 ----
    # polyphony.mid 是钢琴左右手写进同一个轨：右手四分音符，左手长音铺底，
    # 时值各不相同、互相重叠。旧版把「同拍不同值」也当成和弦，长音叠短音
    # 写进同一格，4/4 的小节被撑成 8 拍（<chord/> 成员时值不等），
    # 导出的 MusicXML 是坏文件。现在按声部拆开、用 <backup> 回退游标。
    group("[27] 同轨复调（一条轨两个声部）")
    poly = os.path.join(FIXTURES, "polyphony.mid")
    rc, out, err = run(exe, poly)
    check(rc == 0, "解析 polyphony.mid", err[:200])

    check("[Piano · 声部1]" in out and "[Piano · 声部2]" in out,
          "文本谱按声部拆成两个谱行，实际:\n" + out[-400:])

    # 每个声部块里的每一行都必须是 4 拍：声部拆对了，小节线才对得上
    blocks = re.split(r"\[([^\]]*声部\d)\]", out)
    ok_rows = True
    bad_rows = []
    for i in range(1, len(blocks) - 1, 2):
        for ln in blocks[i + 1].splitlines():
            if "|" not in ln:
                continue
            toks = re.sub(r"\[[^\]]*\]", "", ln).replace("|", " ").split()
            if len(toks) != 4:
                ok_rows = False
                bad_rows.append(f"{blocks[i]}: {ln}")
    check(ok_rows, f"两个声部每小节都正好 4 个 token，实际异常 {bad_rows[:2]}")

    # 低声部在第 2 小节第 3 拍才进来，前面必须是休止而不是空白
    check(re.search(r"\[Piano · 声部2\].*?\n(0 - 3, -|0 - 3,)", out, re.S) is not None,
          "声部 2 的后半小节从休止起，位置正确")

    px = os.path.join(tmp, "poly.xml")
    ph = os.path.join(tmp, "poly.html")
    rc2, _, err2 = run(exe, poly, "--musicxml", px, "--html", ph)
    check(rc2 == 0, "导出 polyphony.mid 的 MusicXML / HTML", err2[:200])

    xml = open(px, encoding="utf-8").read()
    check(xml.count("<backup>") == 4,
          f"每个含第二声部的小节各一次 <backup>，实际 {xml.count(chr(60) + 'backup' + chr(62))}")
    check("<voice>2</voice>" in xml, "第二个声部写成 <voice>2</voice>")

    # 逐小节核对总时值：<chord/> 不推进时间，<backup> 回退
    div = int(re.search(r"<divisions>(\d+)</divisions>", xml).group(1))
    bad = []
    for body in re.findall(r"<measure [^>]*>(.*?)</measure>", xml, re.S):
        pos = mx = 0
        for frag in re.findall(
                r"<note>.*?</note>|<backup>.*?</backup>", body, re.S):
            d = re.search(r"<duration>(\d+)</duration>", frag)
            if not d:
                continue
            dur = int(d.group(1))
            if frag.startswith("<backup>"):
                pos -= dur
            elif "<chord/>" not in frag:
                pos += dur
                mx = max(mx, pos)
        if mx != 4 * div:
            bad.append((mx, 4 * div))
    check(not bad, f"每个小节正好 4 拍（声部叠加不溢出），实际 {bad[:3]}")

    check(xml.count('<tie type="start"') == 1 and xml.count('<tie type="stop"') == 1,
          "跨小节的低音在声部内写成一对延音线")

    html = open(ph, encoding="utf-8").read()
    check(html.count("<div class='staff") == 2,
          f"HTML 拆成两块谱面，实际 {html.count(chr(60) + 'div class=' + chr(39) + 'staff')}")
    check("voiceTag" in html and html.count("声部 2") >= 1,
          "HTML 标题标出声部号")

    # 单声部素材不该被拆：回归锁
    rc3, sample_out, _ = run(exe, os.path.join(FIXTURES, "sample.mid"))
    check("声部1" not in sample_out and "声部2" not in sample_out,
          "单声部素材不拆声部（不出现声部N 标签）")

    group("[28] SMPTE 时间基准：division 高字节为负")
    smpte = os.path.join(FIXTURES, "smpte.mid")
    rc, out, err = run(exe, smpte)
    check(rc == 0, "SMPTE 文件解析成功", err[:200])
    check("时间基准 SMPTE 25 fps × 40 tick → 500 tick/拍" in out,
          "报出 SMPTE 基准并折算成 500 tick/拍")
    check("division=500" in out, "division 已折算（不再是无符号的 59176）")
    check("division=59176" not in out, "不再把 0xE728 读成 59176")
    check("♩=120" in out and "→ 400" not in out,
          "中途 400BPM 的 set_tempo 被归一，页眉只报 ♩=120")
    check("声部2" not in out,
          "不再把量化错乱的音符拆成假声部")
    body = out.split("---")[-1]
    check(body.count("|") == 4, f"16 拍划成 4 小节，实际小节线 {body.count('|')}")

    sx = os.path.join(tmp, "smpte.xml")
    rc, _, err = run(exe, smpte, "--musicxml", sx)
    check(rc == 0, "SMPTE 文件导出 MusicXML", err[:200])
    sxml = open(sx, encoding="utf-8").read()
    sdiv = int(re.search(r"<divisions>(\d+)</divisions>", sxml).group(1))
    check(sdiv == 500, f"MusicXML divisions 用折算后的 500，实际 {sdiv}")
    check(sxml.count("<measure ") == 4,
          f"MusicXML 四个小节，实际 {sxml.count(chr(60) + 'measure ')}")
    sbad = []
    for mbody in re.findall(r"<measure [^>]*>(.*?)</measure>", sxml, re.S):
        tot = sum(int(d) for d in re.findall(r"<duration>(\d+)</duration>", mbody)
                  if "<chord/>" not in mbody)
        if tot != 4 * sdiv:
            sbad.append(tot)
    check(not sbad, f"每小节正好 4 拍 = {4 * sdiv} tick，实际 {sbad[:3]}")

    sh = os.path.join(tmp, "smpte.html")
    rc, _, err = run(exe, smpte, "--html", sh)
    check(rc == 0, "SMPTE 文件导出 HTML", err[:200])
    shtml = open(sh, encoding="utf-8").read()
    check("SMPTE 25 fps × 40 tick" in shtml, "HTML 页眉写有时间基准")

    group("[29] format 2：多条轨是互相独立的序列")
    f2 = os.path.join(FIXTURES, "format2.mid")
    rc, out, err = run(exe, f2)
    check(rc == 0, "format 2 文件解析成功", err[:200])
    check("format 2（多个独立序列）：共 2 段，只转换轨 0" in out,
          "说明只转了第 0 段")
    check("16 个音符" in out and "24 个音符" not in out,
          "只保留 SongA 的 16 个音符（不再把两段并成 24 个）")
    check("[SongA]" in out and "[SongB]" not in out,
          "另一段没有混进谱面")

    rc, out2, _ = run(exe, f2, "--track", "1")
    check(rc == 0 and "8 个音符" in out2 and "[SongB]" in out2,
          "--track 1 能取到第二段（SongB）")
    check("只转换轨 1" in out2, "--track 后提示跟着改口")

    fx = os.path.join(tmp, "format2.xml")
    rc, _, err = run(exe, f2, "--musicxml", fx)
    check(rc == 0, "format 2 导出 MusicXML", err[:200])
    fxml = open(fx, encoding="utf-8").read()
    fdiv = int(re.search(r"<divisions>(\d+)</divisions>", fxml).group(1))
    check(fxml.count("<measure ") == 4,
          f"只写 SongA 的 4 小节，实际 {fxml.count(chr(60) + 'measure ')}")
    fbad = []
    for mbody in re.findall(r"<measure [^>]*>(.*?)</measure>", fxml, re.S):
        tot = sum(int(d) for d in re.findall(r"<duration>(\d+)</duration>", mbody)
                  if "<chord/>" not in mbody)
        if tot != 4 * fdiv:
            fbad.append(tot)
    check(not fbad, f"每小节正好 4 拍，实际 {fbad[:3]}")

    group("[30] 复音触后 0xA0：3 字节事件不能读错")
    at = os.path.join(FIXTURES, "aftertouch.mid")
    if not os.path.exists(at):
        check(False, "素材 aftertouch.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, at)
        check(rc == 0, "含复音触后的文件能正常转换", err[:200])
        check("未提取到音符" not in out,
              "不再因为事件流错位报「未提取到音符」")
        check("16 个音符" in out, "16 个音符一个不少")
        body = out.split("---")[-1]
        check(body.count("|") == 4, f"16 拍划成 4 小节，实际小节线 {body.count('|')}")
        check("声部2" not in out, "时值没被吃掉，不会拆出假声部")

        ax = os.path.join(tmp, "aftertouch.xml")
        rc, _, err = run(exe, at, "--musicxml", ax)
        check(rc == 0, "含复音触后的文件导出 MusicXML", err[:200])
        axml = open(ax, encoding="utf-8").read()
        adiv = int(re.search(r"<divisions>(\d+)</divisions>", axml).group(1))
        check(axml.count("<measure ") == 4,
              f"MusicXML 四个小节，实际 {axml.count(chr(60) + 'measure ')}")
        abad = []
        for mbody in re.findall(r"<measure [^>]*>(.*?)</measure>", axml, re.S):
            tot = sum(int(d) for d in re.findall(r"<duration>(\d+)</duration>", mbody)
                      if "<chord/>" not in mbody)
            if tot != 4 * adiv:
                abad.append(tot)
        check(not abad, f"每小节正好 4 拍，实际 {abad[:3]}")

    group("[31] 同音重触发：一个键没抬手又按下")
    rt = os.path.join(FIXTURES, "retrigger.mid")
    if not os.path.exists(rt):
        check(False, "素材 retrigger.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, rt)
        check(rc == 0, "同音重触发的文件能正常转换", err[:200])
        check("8 个音符" in out and "7 个音符" not in out,
              "前一个音没被覆盖掉（8 个而不是 7 个）")
        body = out.split("---")[-1]
        # 两个 C4 首尾相接，谱面应写成「1 -」而不是只剩一个「1」
        check("1 - 3 4" in body, "重触发的两个 C4 合成延音（1 -），音高不丢",
              body.splitlines()[1] if len(body.splitlines()) > 1 else body)

        rx = os.path.join(tmp, "retrigger.xml")
        rc, _, err = run(exe, rt, "--musicxml", rx)
        check(rc == 0, "同音重触发导出 MusicXML", err[:200])
        rxml = open(rx, encoding="utf-8").read()
        # 重触发是两次发声，MusicXML 里就该是两个四分音符（简谱那一侧把相邻
        # 同音合并成「1 -」是显示上的简化，不代表只按了一次）
        cc4 = rxml.count("<step>C</step><octave>4</octave>")
        check(cc4 == 2, f"两个 C4 都写进了 MusicXML，实际 {cc4} 个")
        rdurs = [sum(int(d) for d in re.findall(r"<duration>(\d+)</duration>", mb))
                 for mb in re.findall(r"<measure [^>]*>(.*?)</measure>", rxml, re.S)]
        check(rdurs == [1920, 1920], f"每小节仍是 4 拍，实际 {rdurs}")
        check(rxml.count("<measure ") == 2,
              f"MusicXML 两个小节，实际 {rxml.count(chr(60) + 'measure ')}")

    group("[32] 轨尾悬挂音：只按不抬的音不能丢")
    dg = os.path.join(FIXTURES, "dangling.mid")
    if not os.path.exists(dg):
        check(False, "素材 dangling.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, dg)
        check(rc == 0, "悬挂音的文件能正常转换", err[:200])
        check("16 个音符" in out and "15 个音符" not in out,
              "轨尾悬挂音被补收（16 个而不是 15 个）")
        check("1=C 大调" in out, "少一个音不再把调性带偏成 F / D 小调")
        check("弱起" not in out, "也不再误判出「弱起 3 拍」")
        dx = os.path.join(tmp, "dangling.xml")
        rc, _, err = run(exe, dg, "--musicxml", dx)
        check(rc == 0, "悬挂音导出 MusicXML", err[:200])
        dxml = open(dx, encoding="utf-8").read()
        check(dxml.count("<measure ") == 4,
              f"MusicXML 四个小节，实际 {dxml.count(chr(60) + 'measure ')}")

    group("[33] 双歌词轨：只取音节最多的一条")
    tl = os.path.join(FIXTURES, "twolyrics.mid")
    if not os.path.exists(tl):
        check(False, "素材 twolyrics.mid 存在（先跑 make_fixture.py）")
    else:
        rc, out, err = run(exe, tl)
        check(rc == 0, "双歌词轨的文件能正常转换", err[:200])
        check("10 个音节" in out and "20 个音节" not in out,
              "只算被采信那条轨的 10 个音节")
        check("另 1 轨的 10 个音节已忽略" in out, "控制台说明忽略了另一条轨")
        tlh = os.path.join(tmp, "twolyrics.html")
        rc, _, err = run(exe, tl, "--html", tlh)
        check(rc == 0, "双歌词轨导出 HTML", err[:200])
        th = open(tlh, encoding="utf-8").read()
        check("歌词：MIDI 内置（10 音节，挂上 8 字，2 字没有音头可挂，"
              "另 1 轨的 10 个音节已忽略）" in th,
              "页眉的歌词来源带上忽略说明与挂上数（v1.285.0）")
        words = [w for w in re.findall(r"<span class='lyric'>([^<]*)</span>", th) if w]
        check(words == list("春眠不觉晓处处闻"),
              "只剩第一段词，没有和第二段交错", "".join(words))
        check("夜" not in "".join(words), "第二段词（夜来风雨声…）没混进来")

        tlx = os.path.join(tmp, "twolyrics.xml")
        rc, _, err = run(exe, tl, "--musicxml", tlx)
        check(rc == 0, "双歌词轨导出 MusicXML", err[:200])
        import xml.etree.ElementTree as ET5
        root5 = ET5.fromstring(open(tlx, encoding="utf-8").read())
        texts = [n.findtext("lyric/text") for n in root5.iter("note")
                 if n.find("lyric") is not None and n.findtext("lyric/text")]
        check("".join(texts) == "春眠不觉晓处处闻",
              "MusicXML 歌词同样只剩第一段", str(texts))

    import xml.etree.ElementTree as ETC

    group("[34] CC64 延音踏板：抬手不等于消音")
    ped = os.path.join(FIXTURES, "pedal.mid")
    rc, out, err = run(exe, ped)
    check(rc == 0, "踏板文件解析成功", err[:200])
    check("延音踏板：补长 6 个音（2 个踏板事件）" in out,
          "CLI 报出补长 6 个音")
    body = out.split("---")[-1]
    check("1= 3= 5=" not in body and "0 - - -" not in body,
          "不再是一串十六分音符加长休止")
    check("1+3+5 - - -" in body, "和弦音并成一格补成 4 拍全音符（1+3+5 - - -）")

    px = os.path.join(tmp, "pedal.xml")
    rc, _, err = run(exe, ped, "--musicxml", px)
    check(rc == 0, "踏板文件导出 MusicXML", err[:200])
    root_p = ETC.fromstring(open(px, encoding="utf-8").read())
    pdiv = int(root_p.findtext(".//divisions"))
    pm = list(root_p.iter("measure"))
    check(len(pm) == 2, f"两个小节，实际 {len(pm)}")
    pbad = []
    for m in pm:
        notes = [n for n in m.iter("note") if n.find("rest") is None]
        main = [n for n in notes if n.find("chord") is None]
        total = sum(int(n.findtext("duration")) for n in main)
        if total != 4 * pdiv or len(notes) != 3:
            pbad.append((total, len(notes)))
    check(not pbad, f"每小节 3 个和弦音共 4 拍（含 2 个 <chord/>），实际 {pbad}")

    ph = os.path.join(tmp, "pedal.html")
    rc, _, err = run(exe, ped, "--html", ph)
    check(rc == 0, "踏板文件导出 HTML", err[:200])
    check("延音踏板：补长 6 个音" in open(ph, encoding="utf-8").read(),
          "HTML 页眉写明踏板补长")

    group("[35] CC123 All Notes Off：清音要截在正确 tick")
    ao = os.path.join(FIXTURES, "allnotesoff.mid")
    rc, out, err = run(exe, ao)
    check(rc == 0, "清音文件解析成功", err[:200])
    check("强制清音：截尾 1 个音（1 个事件）" in out, "CLI 报出截尾 1 个音")
    check("共提取 7 个音符" in out, "7 个音符都在")
    check("声部2" not in out, "不再因幽灵长音拆出假声部")

    ax = os.path.join(tmp, "allnotesoff.xml")
    rc, _, err = run(exe, ao, "--musicxml", ax)
    check(rc == 0, "清音文件导出 MusicXML", err[:200])
    root_a = ETC.fromstring(open(ax, encoding="utf-8").read())
    adiv = int(root_a.findtext(".//divisions"))
    adurs = [int(n.findtext("duration")) for n in root_a.iter("note")
             if n.find("rest") is None]
    check(len(adurs) == 7 and all(d == adiv for d in adurs),
          f"7 个音符都是 1 拍，实际 {adurs}")
    # 小节 1 在 tick 480~960 本来就是休止（清音之后空了一拍），
    # 所以要把 rest 的时值一起算进来，只排除 <chord/> 的叠加音。
    abad = []
    for m in root_a.iter("measure"):
        main = [n for n in m.iter("note") if n.find("chord") is None]
        if sum(int(n.findtext("duration")) for n in main) != 4 * adiv:
            abad.append(m.get("number"))
    check(not abad, f"每小节音符 + 休止仍是 4 拍，异常小节 {abad}")

    group("[36] CC7 主音量：和 CC11 一样是强弱来源")
    cv = os.path.join(FIXTURES, "cc7volume.mid")
    rc, out, err = run(exe, cv)
    check(rc == 0, "CC7 文件解析成功", err[:200])
    check("CC7 主音量：补入 8 个力度点" in out, "CLI 报出补入 8 个力度点")
    check("演奏表情" in out and "渐强" in out, "识别出渐强与力度档位")
    check("[cresc.]" in out and "[p]" in out and "[mf]" in out,
          "谱面印出 cresc. / p / mf")

    ch = os.path.join(tmp, "cc7volume.html")
    rc, _, err = run(exe, cv, "--html", ch)
    check(rc == 0, "CC7 文件导出 HTML", err[:200])
    check("CC7 主音量：补入 8 个力度点" in open(ch, encoding="utf-8").read(),
          "HTML 页眉写明 CC7 力度点")

    cx = os.path.join(tmp, "cc7volume.xml")
    rc, _, err = run(exe, cv, "--musicxml", cx)
    check(rc == 0, "CC7 文件导出 MusicXML", err[:200])
    cxml = open(cx, encoding="utf-8").read()
    check("<dynamics" in cxml or "<other-dynamics" in cxml or "cresc" in cxml,
          "MusicXML 里也有力度 / 渐强方向")

    group("[37] 踏板按通道隔离：没踩的通道不补时值")
    pc = os.path.join(FIXTURES, "pedal_channels.mid")
    # 素材刻意稀疏，自动弱起判定会把小节网格左移；用 --no-pickup 固定网格，
    # 本组只关心四个音各自的时值。
    rc, out, err = run(exe, pc, "--no-pickup")
    check(rc == 0, "双通道踏板文件解析成功", err[:200])
    check("延音踏板：补长 1 个音（2 个踏板事件）" in out,
          "只补长通道 0 的那一个音")

    cpx = os.path.join(tmp, "pedal_channels.xml")
    rc, _, err = run(exe, pc, "--no-pickup", "--musicxml", cpx)
    check(rc == 0, "双通道踏板导出 MusicXML", err[:200])
    root_c = ETC.fromstring(open(cpx, encoding="utf-8").read())
    cdurs = sorted(int(n.findtext("duration")) for n in root_c.iter("note")
                   if n.find("rest") is None)
    check(cdurs == [120, 120, 120, 1920],
          f"时值 1920 / 120 / 120 / 120，实际 {cdurs}")

    def xml_pitches(path):
        root = ETC.fromstring(open(path, encoding="utf-8").read())
        return [(n.findtext("pitch/step"), n.findtext("pitch/octave"))
                for n in root.iter("note")
                if n.find("rest") is None and n.find("chord") is None
                and n.find("pitch") is not None]

    group("[38] RPN 弯音范围按通道隔离：不同通道不共用同一个 ±N")
    bc = os.path.join(FIXTURES, "bendrange_channels.mid")
    rc, out, err = run(exe, bc, "--no-pickup")
    check(rc == 0, "双通道弯音文件解析成功", err[:200])
    check("弯音范围：±12 半音，按通道与时间生效（1 处设定，1 条通道）" in out,
          "CLI 写明只有一条通道设过 RPN")
    bcx = os.path.join(tmp, "bendrange_channels.xml")
    rc, _, err = run(exe, bc, "--no-pickup", "--musicxml", bcx)
    check(rc == 0, "双通道弯音导出 MusicXML", err[:200])
    pb = xml_pitches(bcx)
    check(pb == [("C", "5"), ("D", "4")],
          f"通道 0 升到 C5、通道 1 只升到 D4，实际 {pb}")
    bch = os.path.join(tmp, "bendrange_channels.html")
    rc, _, err = run(exe, bc, "--html", bch)
    check(rc == 0, "双通道弯音导出 HTML", err[:200])
    check("弯音范围：±12 半音" in open(bch, encoding="utf-8").read(),
          "HTML 页眉写明弯音范围")

    group("[39] RPN 中途改范围：不倒灌到之前的音")
    bt = os.path.join(FIXTURES, "bendrange_timeline.mid")
    rc, out, err = run(exe, bt, "--no-pickup")
    check(rc == 0, "中途改范围文件解析成功", err[:200])
    check("±2 / ±12" in out and "2 处设定" in out, "CLI 列出两种范围与 2 处设定")
    btx = os.path.join(tmp, "bendrange_timeline.xml")
    rc, _, err = run(exe, bt, "--no-pickup", "--musicxml", btx)
    check(rc == 0, "中途改范围导出 MusicXML", err[:200])
    pt = xml_pitches(btx)
    check(pt == [("C", "5"), ("D", "4")],
          f"前一段 ±12（C5）、后一段 ±2（D4），实际 {pt}")

    group("[40] RPN 写在另一条轨：解析顺序不能决定时间顺序")
    bx = os.path.join(FIXTURES, "bendrange_crosstrack.mid")
    rc, out, err = run(exe, bx, "--no-pickup")
    check(rc == 0, "跨轨 RPN 文件解析成功", err[:200])
    check("弯音范围：±12 半音" in out, "跨轨 RPN 被识别")
    bxx = os.path.join(tmp, "bendrange_crosstrack.xml")
    rc, _, err = run(exe, bx, "--no-pickup", "--musicxml", bxx)
    check(rc == 0, "跨轨 RPN 导出 MusicXML", err[:200])
    px = xml_pitches(bxx)
    check(px == [("C", "5")], f"setup 轨的 ±12 仍然生效，实际 {px}")

    group("[41] 歌词 meta 之后省略状态字节：半首曲子不能凭空消失")
    rm = os.path.join(FIXTURES, "running_meta.mid")
    rc, out, err = run(exe, rm, "--no-pickup")
    check(rc == 0, "省略状态字节的 MIDI 解析成功", err[:200])
    check("补回 1 处" in out, "CLI 页眉写明补回处数")
    rmx = os.path.join(tmp, "running_meta.xml")
    rc, _, err = run(exe, rm, "--no-pickup", "--musicxml", rmx)
    check(rc == 0, "省略状态字节导出 MusicXML", err[:200])
    pm = xml_pitches(rmx)
    check(pm == [("C", "4"), ("D", "4")],
          f"歌词之后的 D4 还在，实际 {pm}")
    rmh = os.path.join(tmp, "running_meta.html")
    rc, _, err = run(exe, rm, "--html", rmh)
    check(rc == 0, "省略状态字节导出 HTML", err[:200])
    check("省略状态字节" in open(rmh, encoding="utf-8").read(),
          "HTML 页眉同步说明")

    group("[42] SysEx 取消 / 0xF8 实时消息不取消：两种都要读出两个音")
    for name, label, need_hint in (
        ("running_sysex.mid", "SysEx 后省略状态字节", True),
        ("running_realtime.mid", "0xF8 时钟后省略状态字节", False),
    ):
        p = os.path.join(FIXTURES, name)
        rc, out, err = run(exe, p, "--no-pickup")
        check(rc == 0, f"{label}：解析成功", err[:200])
        x = os.path.join(tmp, name + ".xml")
        rc, _, err = run(exe, p, "--no-pickup", "--musicxml", x)
        check(rc == 0, f"{label}：导出 MusicXML", err[:200])
        check(xml_pitches(x) == [("C", "4"), ("D", "4")],
              f"{label}：C4/D4 都在")
        if need_hint:
            check("补回 1 处" in out, f"{label}：补回提示存在")
        else:
            check("省略状态字节" not in out,
                  f"{label}：实时消息不改变 running status，无需补回")

    group("[43] 规范写法零回归：重写状态字节时不触发任何补回")
    rs = os.path.join(FIXTURES, "running_standard.mid")
    rc, out, err = run(exe, rs, "--no-pickup")
    check(rc == 0, "规范写法解析成功", err[:200])
    check("省略状态字节" not in out, "规范写法不输出补回提示")
    rsx = os.path.join(tmp, "running_standard.xml")
    rc, _, err = run(exe, rs, "--no-pickup", "--musicxml", rsx)
    check(rc == 0, "规范写法导出 MusicXML", err[:200])
    check(xml_pitches(rsx) == [("C", "4"), ("D", "4")],
          "规范写法仍是 C4/D4 两个八分音符")

    # ---- MIDI Port / Channel Prefix ----
    def xml_dur_by_pitch(path):
        root = ETC.fromstring(open(path, encoding="utf-8").read())
        out = {}
        for n in root.iter("note"):
            if n.find("rest") is not None or n.find("chord") is not None:
                continue
            p = n.find("pitch")
            if p is None:
                continue
            key = (p.findtext("step"), p.findtext("octave"))
            out[key] = out.get(key, 0) + int(n.findtext("duration") or 0)
        return out

    group("[44] MIDI Port：踏板按 (port, channel) 隔离，端口不跨轨继承")
    pp = os.path.join(FIXTURES, "port_pedal.mid")
    rc, out, err = run(exe, pp, "--no-pickup")
    check(rc == 0, "端口踏板素材解析成功", err[:200])
    check("MIDI Port：2 处声明，共 2 个端口（0～1）" in out,
          "CLI 页眉报出端口数与隔离说明")
    check("延音踏板：补长 2 个音" in out,
          "只有 port 0 的两个音被补长（旧版是 3 个）")
    ppx = os.path.join(tmp, "port_pedal.xml")
    rc, _, err = run(exe, pp, "--no-pickup", "--musicxml", ppx)
    check(rc == 0, "端口踏板导出 MusicXML", err[:200])
    pd = xml_dur_by_pitch(ppx)
    check(pd.get(("C", "4")) == 1920 and pd.get(("D", "4")) == 480
          and pd.get(("E", "4")) == 960,
          "C4=1920 / D4=480 / E4=960（D4 没被 port 0 的踏板串到）", str(pd))
    pph = os.path.join(tmp, "port_pedal.html")
    rc, _, err = run(exe, pp, "--no-pickup", "--html", pph)
    check(rc == 0, "端口踏板导出 HTML", err[:200])
    check("同通道号跨端口已隔离" in open(pph, encoding="utf-8").read(),
          "HTML 页眉同样写明端口隔离")

    group("[45] MIDI Port：弯音范围按端口独立；FF 20 不重定向通道消息")
    pb = os.path.join(FIXTURES, "port_bend.mid")
    rc, bout, err = run(exe, pb, "--no-pickup")
    check(rc == 0, "端口弯音素材解析成功", err[:200])
    check("弯音范围：±12 半音" in bout, "RPN ±12 只被记了一次")
    pbx = os.path.join(tmp, "port_bend.xml")
    rc, _, err = run(exe, pb, "--no-pickup", "--musicxml", pbx)
    check(rc == 0, "端口弯音导出 MusicXML", err[:200])
    check(xml_pitches(pbx) == [("C", "5"), ("E", "4")],
          "C4→C5（±12）、D4→E4（默认 ±2），不是两个都 ±12")
    pre = os.path.join(FIXTURES, "port_prefix.mid")
    base = os.path.join(FIXTURES, "port_prefix_base.mid")
    _, po, _ = run(exe, pre, "--no-pickup")
    _, bo, _ = run(exe, base, "--no-pickup")
    body = lambda s: s[s.find("1="):]
    check(body(po) == body(bo) and "1=" in po,
          "FF 20 前后谱面正文逐字符一致（没有把 ch0 重定向成 ch2）")
    check("通道前缀：1 处（按规范不影响通道消息）" in po,
          "CLI 页眉如实说明 FF 20 的作用域")
    check("通道前缀" not in bo, "不写 FF 20 的基线没有多余提示")

    group("[46] 无端口声明零回归：单通道踏板行为与旧版一致")
    ps = os.path.join(FIXTURES, "port_standard.mid")
    rc, sout, err = run(exe, ps, "--no-pickup")
    check(rc == 0, "无端口基线解析成功", err[:200])
    check("MIDI Port" not in sout and "通道前缀" not in sout,
          "没有 FF 21 / FF 20 时不输出任何端口提示")
    check("延音踏板：补长 2 个音" in sout, "单通道踏板照常补长两个音")
    psx = os.path.join(tmp, "port_standard.xml")
    rc, _, err = run(exe, ps, "--no-pickup", "--musicxml", psx)
    check(rc == 0, "无端口基线导出 MusicXML", err[:200])
    check(xml_dur_by_pitch(psx) == {("C", "4"): 1920, ("D", "4"): 1440},
          "无端口声明的时值与旧版完全相同")


    group("[47] SysEx 鼓模式：GS/XG 指定的鼓通道不能转成假旋律")
    for name in ("sysex_gs_drum", "sysex_xg_drum"):
        f = os.path.join(FIXTURES, name + ".mid")
        rc, out, err = run(exe, f, "--no-pickup")
        check(rc == 0, f"{name} 解析成功", err[:200])
        check("共提取 8 个音符" in out and "已跳过 8 个打击乐音符" in out,
              f"{name}：只留 8 个旋律音，8 个鼓件音被跳过")
        check("SysEx 鼓模式：1 处 GS/XG 设定，1 条鼓通道，已跳过 8 个鼓件音" in out,
              f"{name}：CLI 页眉说清鼓模式与跳过数量")
        check("#4,," not in out and "1,," not in out,
              f"{name}：谱面正文里没有鼓件音高转出的低音垃圾")
        x = os.path.join(tmp, name + ".xml")
        rc, _, err = run(exe, f, "--no-pickup", "--musicxml", x)
        check(rc == 0 and len(xml_pitches(x)) == 8,
              f"{name}：MusicXML 也只有 8 个旋律音", err[:200])
    _, gso, _ = run(exe, os.path.join(FIXTURES, "sysex_gs_drum.mid"), "--no-pickup")
    _, xgo, _ = run(exe, os.path.join(FIXTURES, "sysex_xg_drum.mid"), "--no-pickup")
    check(body(gso) == body(xgo) and "1=" in gso,
          "GS 与 XG 两种 SysEx 写法得到完全相同的谱面正文")
    gn = os.path.join(FIXTURES, "sysex_gs_normal.mid")
    _, no, _ = run(exe, gn, "--no-pickup")
    check("共提取 16 个音符" in no and "已跳过" not in no,
          "mode=0 对照：普通乐器一个音都不丢")
    check("1 条恢复普通乐器" in no, "mode=0：CLI 说明通道恢复普通乐器")

    group("[48] GM/GS/XG Reset 按时间撤销鼓设定；SysEx 写在末轨也生效")
    for name in ("sysex_gs_reset", "sysex_gm_reset", "sysex_xg_reset"):
        f = os.path.join(FIXTURES, name + ".mid")
        rc, out, err = run(exe, f, "--no-pickup")
        check(rc == 0 and "共提取 12 个音符" in out and "已跳过 4 个打击乐音符" in out,
              f"{name}：前 4 个鼓件音丢、后 4 个恢复成普通乐器", err[:200])
        check("1 处 GM/GS/XG Reset 恢复默认" in out,
              f"{name}：CLI 报出 Reset 恢复默认")
        x = os.path.join(tmp, name + ".xml")
        rc, _, err = run(exe, f, "--no-pickup", "--musicxml", x)
        check(rc == 0 and len(xml_pitches(x)) == 12,
              f"{name}：MusicXML 同样是 12 个音", err[:200])
    cd = os.path.join(FIXTURES, "sysex_conductor.mid")
    _, co, _ = run(exe, cd, "--no-pickup")
    check("共提取 8 个音符" in co and "已跳过 8 个打击乐音符" in co,
          "SysEx 在最后一条轨（tick 0）仍对前面的轨生效")
    cx = os.path.join(tmp, "sysex_conductor.xml")
    run(exe, cd, "--no-pickup", "--musicxml", cx)
    check(xml_pitches(cx) == xml_pitches(os.path.join(tmp, "sysex_gs_drum.xml")),
          "末轨 SysEx 与首轨 SysEx 的 MusicXML 音高序列一致")

    group("[49] 通道 10 改回普通乐器；无关 SysEx 零回归")
    ch9 = os.path.join(FIXTURES, "sysex_ch9_normal.mid")
    rc, c9, err = run(exe, ch9, "--no-pickup")
    check(rc == 0 and "共提取 16 个音符" in c9 and "已跳过" not in c9,
          "GS 把通道 10 改回钢琴：ch9 的 8 个旋律音全部留下", err[:200])
    check("1 条恢复普通乐器" in c9, "CLI 说明通道 10 恢复普通乐器")
    # v1.233：drumNotes 是「通道 10 上的音」这个分类数，不是丢弃数。GS 把通道
    # 10 改回普通乐器后，这 8 个音照样进谱面；旧版 --list-tracks 印「旋律 8 音,
    # 鼓件音 8」——同一批音数了两遍（看着像 16 音），网页下拉框更直接，写
    # 「跳过鼓件」。现在必须说成「鼓通道 8 音已按普通乐器转换」，且不许出现
    # 「鼓件音 8」「跳过」。
    rc, t9, err = run(exe, ch9, "--list-tracks")
    line9 = next((ln for ln in t9.splitlines() if '"Ch9 Piano"' in ln), "")
    check("鼓通道 8 音已按普通乐器转换" in line9 and "跳过" not in line9
          and "鼓件音 8" not in line9,
          "诊断按「丢弃数」说话：恢复成普通乐器的 ch9 音不算跳过", line9)
    check('"Ch9 Piano"   旋律 8 音（鼓通道 8 音已按普通乐器转换）' in line9,
          "音数与鼓通道数不再并列相加（8 + 8 = 16 的假象）", line9)
    c9x = os.path.join(tmp, "sysex_ch9_normal.xml")
    run(exe, ch9, "--no-pickup", "--musicxml", c9x)
    check(len(xml_pitches(c9x)) == 16, "MusicXML 同样有 16 个音")
    cd9 = os.path.join(FIXTURES, "sysex_ch9_drum.mid")
    _, c9d, _ = run(exe, cd9, "--no-pickup")
    check("共提取 8 个音符" in c9d and "已跳过 8 个打击乐音符" in c9d,
          "显式把通道 10 设回鼓：仍按鼓跳过")
    uk = os.path.join(FIXTURES, "sysex_unknown.mid")
    rc, uo, err = run(exe, uk, "--no-pickup")
    check(rc == 0 and "共提取 16 个音符" in uo and "SysEx 鼓模式" not in uo,
          "不相干的 SysEx 不触发任何鼓模式提示，也不丢音", err[:200])
    ux = os.path.join(tmp, "sysex_unknown.xml")
    run(exe, uk, "--no-pickup", "--musicxml", ux)
    gnh = os.path.join(tmp, "sysex_gs_normal.xml")
    run(exe, gn, "--no-pickup", "--musicxml", gnh)
    check(xml_pitches(ux) == xml_pitches(gnh) and len(xml_pitches(ux)) == 17,
          "无关 SysEx 的 MusicXML 音高序列与 mode=0 基线完全一致")

    group("[50] SysEx 鼓模式按端口隔离；HTML 页眉同样写明")
    sp = os.path.join(FIXTURES, "sysex_port_drum.mid")
    rc, so, err = run(exe, sp, "--no-pickup")
    check(rc == 0 and "共提取 4 个音符" in so and "已跳过 4 个打击乐音符" in so,
          "port 1 的 ch0 鼓件音被丢，port 0 的 ch0 旋律保留", err[:200])
    check("MIDI Port：1 处声明，共 2 个端口（0～1）" in so and
          "已跳过 4 个鼓件音" in so, "端口与鼓模式两条提示同时出现")
    sph = os.path.join(tmp, "sysex_port_drum.html")
    rc, _, err = run(exe, sp, "--no-pickup", "--html", sph)
    check(rc == 0 and "SysEx 鼓模式" in open(sph, encoding="utf-8").read(),
          "HTML 页眉同样写明 SysEx 鼓模式", err[:200])


    group("[51] Bank Select：XG 鼓组通道 / 普通音色库对照")
    bx = os.path.join(FIXTURES, "bank_xg_drum.mid")
    rc, bo, err = run(exe, bx, "--no-pickup")
    check(rc == 0 and "共提取 8 个音符" in bo and "已跳过 8 个打击乐音符" in bo,
          "XG Bank MSB 127 的 ch0 鼓件音被丢，8 个旋律音全留", err[:200])
    check("音色库/音色设定" in bo and "1 条 XG 鼓组通道" in bo and
          "SysEx 鼓模式" not in bo, "CLI 只报 Bank 提示，不误报 SysEx")
    bn = os.path.join(FIXTURES, "bank_normal.mid")
    rc, no, err = run(exe, bn, "--no-pickup")
    check(rc == 0 and "共提取 16 个音符" in no and "已跳过" not in no,
          "CC0=0 的普通音色库：16 个音一个不少", err[:200])
    bxm = os.path.join(tmp, "bank_xg_drum.xml")
    run(exe, bx, "--no-pickup", "--musicxml", bxm)
    check(len(xml_pitches(bxm)) == 8 and "<octave>2</octave>" not in open(bxm, encoding="utf-8").read(),
          "XG 鼓组的 MusicXML 只有 8 个旋律音，没有低八度鼓件")
    bh = os.path.join(tmp, "bank_xg_drum.html")
    run(exe, bx, "--no-pickup", "--html", bh)
    check("音色库/音色设定" in open(bh, encoding="utf-8").read(),
          "HTML 页眉同样写明 Bank Select")

    group("[52] Bank 时间轴：切回普通库 / 末尾 setup 轨 / GM Reset")
    bs = os.path.join(FIXTURES, "bank_switch_back.mid")
    rc, so, err = run(exe, bs, "--no-pickup")
    check(rc == 0 and "共提取 12 个音符" in so and "已跳过 4 个打击乐音符" in so,
          "CC0 从 127 改回 0 后，后半段 4 个旋律音恢复", err[:200])
    check("1 条通道中途换音色（乐器名按时间取）" in so,
          "CLI 说明同通道中途换音色已按时间轴取名")
    bc = os.path.join(FIXTURES, "bank_conductor.mid")
    _, co, _ = run(exe, bc, "--no-pickup")
    check("共提取 8 个音符" in co and "已跳过 8 个打击乐音符" in co,
          "Bank 设定写在最后一条 setup 轨（tick 0）仍生效")
    br = os.path.join(FIXTURES, "bank_reset.mid")
    _, ro, _ = run(exe, br, "--no-pickup")
    check("共提取 14 个音符" in ro and "已跳过 2 个打击乐音符" in ro,
          "GM Reset 只撤销它之前的 2 个鼓件音，之后 6 个旋律音全留")

    group("[53] Bank 鼓组按端口隔离；两个防御性对照")
    bp = os.path.join(FIXTURES, "bank_port.mid")
    rc, po, err = run(exe, bp, "--no-pickup")
    check(rc == 0 and "共提取 8 个音符" in po and "已跳过 8 个打击乐音符" in po,
          "port 1 的 ch0 鼓件音被丢，port 0 的 ch0 旋律保留", err[:200])
    b9 = os.path.join(FIXTURES, "bank_ch9_plain.mid")
    _, o9, _ = run(exe, b9, "--no-pickup")
    check("共提取 8 个音符" in o9 and "已跳过 4 个打击乐音符" in o9,
          "通道 10 的普通 Bank+Program 不能把它从鼓改回旋律")
    bp0 = os.path.join(FIXTURES, "bank_no_program.mid")
    _, o0, _ = run(exe, bp0, "--no-pickup")
    check("共提取 12 个音符" in o0 and "已跳过" not in o0,
          "只有 CC0=127、没有 Program Change 时不切鼓")

    group("[54] Program Change 时间轴：声部乐器名按首音时刻取")
    pt = os.path.join(FIXTURES, "program_timeline.mid")
    rc, to, err = run(exe, pt, "--no-pickup")
    check(rc == 0 and "共提取 16 个音符" in to, "中途换音色不改变音符数", err[:200])
    check("声部：Lead·钢琴" in to and "声部：Lead·小提琴" not in to,
          "前半首钢琴、后半首小提琴：声部标前半首真正的乐器")
    px = os.path.join(tmp, "program_timeline.xml")
    run(exe, pt, "--no-pickup", "--musicxml", px)
    pxtext = open(px, encoding="utf-8").read()
    check("<instrument-name>钢琴</instrument-name>" in pxtext and
          "<instrument-name>小提琴</instrument-name>" not in pxtext,
          "MusicXML 的 score-part 同样标钢琴")
    check("音色库/音色设定" not in to,
          "只有 0xC0、没有 Bank Select 的普通 GM 文件不显示新提示")

    group("[55] --track 按轨隔离：别轨歌词 / 力度不许串进选中轨")
    tl = os.path.join(FIXTURES, "track_leak.mid")
    tb = os.path.join(FIXTURES, "track_leak_base.mid")
    rc, lall, err = run(exe, tl, "--no-pickup")
    check(rc == 0 and "MIDI 内置歌词: 16 个音节" in lall and "力度 1" in lall,
          "不带 --track 时两轨的歌词 / 力度都在", err[:200])
    rc, l0, err = run(exe, tl, "--no-pickup", "--track", "0")
    _, base, _ = run(exe, tb, "--no-pickup")
    stripped0 = "".join(x for x in l0.splitlines(True)
                        if not x.startswith("按轨隔离："))
    check(rc == 0 and stripped0 == base,
          "--track 0 去掉新提示行后与单轨基线逐字节一致", err[:200])
    check("MIDI 内置歌词" not in l0 and "力度 1" not in l0,
          "--track 0 不再冒出别轨的内置歌词与力度记号")
    check("按轨隔离：只转换轨 0「Vocal」" in l0 and "另丢弃 8 个音符" in l0,
          "--track 0 的页眉写明隔离范围与丢弃的音符数")
    _, l1, _ = run(exe, tl, "--no-pickup", "--track", "1")
    check("MIDI 内置歌词: 16 个音节" in l1 and "力度 1" in l1 and
          "只转换轨 1「Guitar」" in l1,
          "--track 1 反过来保留该轨自己的歌词 / 力度")

    group("[56] 按轨隔离：踏板隔开，全局音源设定照常保留")
    tp = os.path.join(FIXTURES, "track_pedal.mid")
    _, pall, _ = run(exe, tp, "--no-pickup")
    _, p0, _ = run(exe, tp, "--no-pickup", "--track", "0")
    check("延音踏板：补长 8 个音" in pall,
          "全轨时别轨的 CC64 踏板确实补长了 8 个音")
    check("延音踏板" not in p0 and "按轨隔离" in p0,
          "--track 0 完全不受别轨踏板影响（踏板与旋律同通道）")
    tr = os.path.join(FIXTURES, "track_rpn_setup.mid")
    _, r1, _ = run(exe, tr, "--no-pickup", "--track", "1")
    check("弯音范围：±12 半音" in r1,
          "--track 1 仍读到别轨 setup 的 RPN ±12 半音")
    tc = os.path.join(FIXTURES, "track_conductor.mid")
    _, c1, _ = run(exe, tc, "--no-pickup", "--track", "1")
    check("拍号=3/4" in c1 and "1=D 大调" in c1 and "♩=90" in c1 and
          "[Verse]" in c1,
          "--track 1 仍读到别轨 conductor 的速度 / 拍号 / 调号 / Marker")

    group("[57] format 2 选段、空轨报错与默认零回归")
    tf = os.path.join(FIXTURES, "track_fmt2.mid")
    _, f1, _ = run(exe, tf, "--track", "1")
    check("共 2 段，只转换轨 1「SongB」" in f1 and "共提取 4 个音符" in f1 and
          "按轨隔离" in f1,
          "format 2 选第 2 段时段数提示不消失、只留该段 4 个音")
    te = os.path.join(FIXTURES, "track_empty.mid")
    rc, _, ee = run(exe, te, "--track", "0")
    check(rc == 4 and "轨道 0 无音符" in ee,
          "--track 指向只有 meta 的空轨时明确报错并返回 4")
    rc, _, e9 = run(exe, tf, "--track", "9")
    check(rc == 4 and "轨道 9 不存在" in e9 and "本文件实际只有 2 轨" in e9,
          "--track 越界时按真实轨数说明并返回 4")
    _, sm, _ = run(exe, os.path.join(FIXTURES, "sample.mid"))
    check("按轨隔离" not in sm,
          "不带 --track 的普通文件不显示按轨隔离提示（页眉零回归）")

    # ---- [58] --list-tracks：选 --track 前先看清轨道布局 ----
    # 纯诊断命令，不参与转换。验证它列出每条轨的序号/名称/音数/乐器/歌词，
    # 并能把鼓轨标出来；同时必须「只列不转」——不输出「共提取 N 个音符」。
    group("[58] --list-tracks 轨道列表（诊断）")
    # meter.mid 含 Conductor / Vocal / Piano / Drums 四条轨，正好覆盖各类。
    rc, out, err = run(exe, os.path.join(FIXTURES, "meter.mid"), "--list-tracks")
    check(rc == 0, "退出码为 0", err)
    check("轨道列表" in out and "format 1" in out, "打印轨道列表头")
    check("--track N 只取第 N 轨" in out, "提示默认转全部、可用 --track 选段")
    check(out.count("#") >= 4, "列出至少 4 条轨", str(out.count("#")))
    check('"Vocal"' in out and '"Piano"' in out, "写出轨名 Vocal / Piano")
    check("鼓轨" in out and "鼓件音" in out, "把鼓轨标出来")
    check("合成人声" in out or "钢琴" in out, "写出轨道的 GM 乐器名")
    check("共提取" not in out, "只列轨道、不参与转换（无「共提取」行）")

    # 空文件保护：--list-tracks 也走正常加载路径，非法文件仍报错
    bad = os.path.join(tmp, "not_a_midi.txt")
    open(bad, "w", encoding="utf-8").write("hello")
    rc2, _, err2 = run(exe, bad, "--list-tracks")
    check(rc2 != 0 and ("错误" in err2 or "无法" in err2),
          "对非法文件给出错误而非崩溃", err2)

    group("[59] CC64 踏板迟滞：死区中间值不提前抬起")
    # 连续踏板 127→50→0，50 落在迟滞死区 33..63：踩着不放，音延到真正的
    # 释放点 0（第 2 拍）；旧二值判定会在 50 处当成抬起，只延到 1 拍。
    ph = os.path.join(FIXTURES, "pedal_hysteresis.mid")
    rc, out, err = run(exe, ph)
    check(rc == 0, "迟滞踏板文件解析成功", err[:200])
    check("延音踏板：补长 1 个音（3 个踏板事件）" in out,
          "CLI 报出补长 1 个音 / 3 个踏板事件")
    body = out.split("---")[-1]
    check("1 -" in body,
          f"死区 50 不中断，音延到真正释放点（2 拍），实际: {body.strip()}")
    check("1  |" not in body, "不再是旧行为的 1 拍（在 50 处提前断开）")

    phx = os.path.join(tmp, "pedal_hysteresis.xml")
    rc, _, err = run(exe, ph, "--musicxml", phx)
    check(rc == 0, "迟滞踏板导出 MusicXML", err[:200])
    root_ph = ETC.fromstring(open(phx, encoding="utf-8").read())
    phnotes = [n for n in root_ph.iter("note") if n.find("rest") is None]
    phdurs = [int(n.findtext("duration")) for n in phnotes]
    phtypes = [n.findtext("type") for n in phnotes]
    check(phdurs == [960], f"音符时值 960 tick（2 拍），实际 {phdurs}")
    check(phtypes == ["half"], f"MusicXML 记为 half，实际 {phtypes}")

    group("[60] --list-tracks 诊断与谱面标注一致性")
    # 旧实现两处各算一套：乐器名读 channelProgram 末值（谱面读 programAt 首音），
    # 鼓件音只按默认通道 9 统计（GS/XG 切出来的鼓组漏标）。同一首曲子里，
    # 诊断说「小提琴 + 旋律 0 音」，谱面却是「钢琴 + 鼓轨」，选轨会被误导。
    dc = os.path.join(FIXTURES, "diag_consistency.mid")
    rc, lst, err = run(exe, dc, "--list-tracks")
    check(rc == 0, "诊断一致性素材解析成功", err[:200])
    _, score, _ = run(exe, dc)
    # A) 中途换音色：Lead 前半钢琴(0) / 后半小提琴(40)，诊断必须报首音乐器
    check("乐器: 钢琴" in lst and "乐器: 小提琴" not in lst,
          "诊断按首音报「钢琴」，不再读末值报「小提琴」")
    check("Lead·钢琴" in score,
          "谱面声部仍是 Lead·钢琴，诊断与谱面同源")
    # B) XG Part Mode 切出的鼓组：8 个鼓件音按轨补记，标成鼓轨
    drums_line = next((ln for ln in lst.splitlines() if '"Drums"' in ln), "")
    check("鼓轨 (跳过 8 鼓件音)" in drums_line,
          "XG 鼓组轨标成「鼓轨 (跳过 8 鼓件音)」", drums_line)
    check("旋律 0 音" not in drums_line,
          "不再把整条鼓轨显示成「旋律 0 音」", drums_line)
    # C) 纯诊断：不参与转换，也不碰既有谱面
    check("共提取" not in lst, "只列轨道、不参与转换（无「共提取」行）")
    check("Melody" in lst and "Lead" in lst, "旋律轨仍照常列出")

    # 既有素材零回归：meter.mid 的鼓轨与乐器名都不受改动影响
    rc2, lst2, _ = run(exe, os.path.join(FIXTURES, "meter.mid"), "--list-tracks")
    check(rc2 == 0 and "鼓轨 (跳过 6 鼓件音)" in lst2 and
          "乐器: 合成人声" in lst2 and "乐器: 钢琴" in lst2,
          "meter.mid 的鼓轨 / 乐器名逐字不变（零回归）")

    # Bank MSB 127 切出的鼓组同样要标鼓轨（与 SysEx 共用鼓模式时间轴）
    rc3, lst3, _ = run(exe, os.path.join(FIXTURES, "bank_xg_drum.mid"),
                       "--list-tracks")
    check(rc3 == 0 and "鼓轨 (跳过 8 鼓件音)" in lst3,
          "Bank MSB 127 的 XG 鼓组轨也标成鼓轨", lst3)

    group("[61] 截断 MIDI：不越过文件末尾读幻影音符与乱码歌词")
    # MTrk 长度字段写着原值、文件却只下载到一半，轨尾只剩半个 note-on。
    # 旧实现从 buffer 末尾继续读堆内存：2 音素材冒出 10 个幻影音符，调性
    # 也被带偏；被截断的 lyric meta 还会冒出 9 个乱码歌词音节。
    tm = os.path.join(FIXTURES, "truncated.mid")
    rc, out, err = run(exe, tm)
    check(rc == 0, "截断文件仍能按可用字节出谱", err[:200])
    check("共提取 2 个音符" in out, "只读出 2 个真音，不再冒出幻影音符", out[:300])
    check("文件数据不完整" in out and "丢弃" in out,
          "CLI 明确提示数据被截断、丢弃了不完整事件")
    check("MIDI 内置歌词" not in out, "截断的 meta 不产生乱码歌词")

    tmx = os.path.join(tmp, "truncated.xml")
    rc, _, err = run(exe, tm, "--musicxml", tmx)
    check(rc == 0, "截断文件导出 MusicXML", err[:200])
    root_t = ETC.fromstring(open(tmx, encoding="utf-8").read())
    pitched_t = [n for n in root_t.iter("note") if n.find("rest") is None]
    check(len(pitched_t) == 2, f"MusicXML 也只有 2 个实音，实际 {len(pitched_t)}")

    tmh = os.path.join(tmp, "truncated.html")
    rc, _, err = run(exe, tm, "--html", tmh)
    check(rc == 0, "截断文件导出 HTML", err[:200])
    html_t = open(tmh, encoding="utf-8").read()
    check("文件数据不完整" in html_t, "HTML 页眉也写明数据不完整")

    _, normal_out, _ = run(exe, os.path.join(FIXTURES, "sample.mid"))
    check("文件数据不完整" not in normal_out, "正常文件不出现截断提示（零回归）")

    group("[62] CC66 持音踏板：只保持踩下瞬间正按着的键")
    # 真钢琴中踏板：踩下时正按着的 C/E/G 延到抬起，之后新弹的 D4 不受影响。
    # 旧实现把 0xB0 里的 CC66 当普通两字节跳过，和弦只写 1 拍。
    so = os.path.join(FIXTURES, "sostenuto.mid")
    rc, out, err = run(exe, so)
    check(rc == 0, "持音踏板文件解析成功", err[:200])
    check("持音踏板：保持 3 个音（2 个事件）" in out,
          "CLI 报出保持 3 个音 / 2 个 CC66 事件")
    check("延音踏板" not in out, "纯 CC66 文件不误报 CC64 延音踏板")

    sox = os.path.join(tmp, "sostenuto.xml")
    rc, _, err = run(exe, so, "--musicxml", sox)
    check(rc == 0, "持音踏板导出 MusicXML", err[:200])
    root_so = ETC.fromstring(open(sox, encoding="utf-8").read())
    pitched_so = [n for n in root_so.iter("note") if n.find("rest") is None]
    so_durs = sorted(int(n.findtext("duration")) for n in pitched_so)
    so_types = [n.findtext("type") for n in pitched_so]
    check(so_durs == [480, 1920, 1920, 1920],
          f"3 个和弦音 1920 tick、新弹的音 480 tick，实际 {so_durs}")
    check(so_types.count("whole") == 3 and so_types.count("quarter") == 1,
          f"MusicXML 记为 3 个 whole + 1 个 quarter，实际 {so_types}")

    soh = os.path.join(tmp, "sostenuto.html")
    rc, _, err = run(exe, so, "--html", soh)
    check(rc == 0, "持音踏板导出 HTML", err[:200])
    html_so = open(soh, encoding="utf-8").read()
    check("持音踏板" in html_so, "HTML 页眉写明持音踏板")

    _, ph_out, _ = run(exe, os.path.join(FIXTURES, "pedal_hysteresis.mid"))
    check("持音踏板" not in ph_out, "CC64 素材不误报持音踏板（零回归）")


    group("[63] CC11 渐强渐弱按通道归属（v1.43.0 起逐声部输出）")
    # 旋律(ch0)渐弱、伴奏(ch1)渐强：v1.40.0 修好「两条 wedge 合并成一条」
    # 之后，三个输出层仍沿用「全局只印第一声部」的旧门控，伴奏声部的
    # cresc. 被整条吞掉。现在每个声部按自己的主导通道各印一次，段落名这类
    # 全局标记仍只印一次。
    dc = os.path.join(FIXTURES, "dyn_channels.mid")
    rc, out, err = run(exe, dc)
    check(rc == 0, "双通道力度素材解析成功", err[:200])
    rows_txt = re.split(r"\[Piano · 声部\d\]", out)
    check(len(rows_txt) == 3, "双通道素材拆成两个声部行", out[:300])
    mel_txt, acc_txt = rows_txt[1], rows_txt[2]
    check("[dim.]" in mel_txt and "[cresc.]" not in mel_txt,
          "旋律声部只印自己通道的渐弱", mel_txt[:200])
    check("[cresc.]" in acc_txt and "[dim.]" not in acc_txt,
          "伴奏声部补印自己通道的渐强", acc_txt[:200])
    check("[Verse]" in mel_txt and "[Verse]" not in acc_txt,
          "全局段落名只印一次，不跟着伴奏声部重复", acc_txt[:200])
    check("渐强 1" in out and "渐弱 1" in out,
          "页眉仍如实统计整份文件检测到的两类渐变", out[:300])

    dch = os.path.join(tmp, "dyn_channels.html")
    rc, _, err = run(exe, dc, "--html", dch)
    check(rc == 0, "双通道力度素材导出 HTML", err[:200])
    html_dc = open(dch, encoding="utf-8").read()
    rows_dc = re.split(r"<div class='track'>", html_dc)
    check(len(rows_dc) == 3, "HTML 分两行谱", html_dc[:200])
    check(">dim.<" in rows_dc[1] and ">cresc.<" not in rows_dc[1],
          "HTML 第一行只写旋律通道的渐弱")
    check(">cresc.<" in rows_dc[2] and ">dim.<" not in rows_dc[2],
          "HTML 第二行补写伴奏通道的渐强")
    check(rows_dc[1].count("class='section'") == 1 and
          "class='section'" not in rows_dc[2],
          "HTML 全局段落名只印一次")

    dcx = os.path.join(tmp, "dyn_channels.xml")
    rc, _, err = run(exe, dc, "--musicxml", dcx)
    check(rc == 0, "双通道力度素材导出 MusicXML", err[:200])
    xml_dc = open(dcx, encoding="utf-8").read()
    # v1.45.0 起一个 part 里的两个 <voice> 各按自己的主导通道写一份
    # direction：旋律 diminuendo、伴奏 crescendo，并各自带 <voice> 归属。
    check("diminuendo" in xml_dc and "crescendo" in xml_dc,
          "MusicXML 两个声部各写自己的渐弱 / 渐强", xml_dc[:300])
    check("        <voice>1</voice>" in xml_dc and
          "        <voice>2</voice>" in xml_dc,
          "MusicXML direction 标明 <voice> 归属", xml_dc[:300])
    check('number="1"' in xml_dc and 'number="2"' in xml_dc,
          "两条楔形用不同 number，不互相抢占")

    _, ex_out, _ = run(exe, os.path.join(FIXTURES, "expression.mid"))
    check("[cresc.]" in ex_out or "[dim.]" in ex_out,
          "单通道表情素材的渐变记号不受影响（零回归）")
    group("[64] CC67 软踏板只衰减力度、不改时值")
    # 8 个音里两处强音(110)本该各印一个 '>'；软踏板 [1200,2000) 把其中
    # 一处降到 77，重音记号从 2 个变成 1 个，时值与 CC11/CC7 力度表不动。
    sp = os.path.join(FIXTURES, "soft_pedal.mid")
    rc, out, err = run(exe, sp)
    check(rc == 0, "软踏板素材解析成功", err[:200])
    check("软踏板：衰减 2 个音的力度" in out,
          "页眉写明软踏板衰减的音符数", out[:300])
    score = "\n".join(l for l in out.splitlines() if "|" in l)
    n_acc = score.count(">")
    check(n_acc == 1, f"踏板内的重音被衰减，谱面只剩 1 个 >，实际 {n_acc}",
          score[:300])

    sph = os.path.join(tmp, "soft_pedal.html")
    rc, _, err = run(exe, sp, "--html", sph)
    check(rc == 0, "软踏板素材导出 HTML", err[:200])
    html_sp = open(sph, encoding="utf-8").read()
    check("软踏板" in html_sp, "HTML 页眉写明软踏板")

    spx = os.path.join(tmp, "soft_pedal.xml")
    rc, _, err = run(exe, sp, "--musicxml", spx)
    check(rc == 0, "软踏板素材导出 MusicXML", err[:200])
    xml_sp = open(spx, encoding="utf-8").read()
    n_xacc = xml_sp.count("<accent/>")
    check(n_xacc == 1, f"MusicXML 只剩 1 个重音记号，实际 {n_xacc}")

    _, ph_out, _ = run(exe, os.path.join(FIXTURES, "pedal_hysteresis.mid"))
    check("软踏板" not in ph_out, "CC64 素材不误报软踏板（零回归）")

    group("[64b] 软踏板系数可配：--soft-pedal-scale / --no-soft-pedal")
    # 默认 0.7 把两处 110 强音之一压到 77，谱面只剩 1 个 '>'；把系数调到 1 或
    # 直接关闭，被压暗的弱奏曲应当还原成 2 个重音，且页眉不再提软踏板。
    rc, out_s1, _ = run(exe, sp, "--soft-pedal-scale", "1")
    check(rc == 0, "scale=1 解析成功", out_s1[:200])
    check("软踏板" not in out_s1, "scale=1 不报软踏板衰减")
    score_s1 = "\n".join(l for l in out_s1.splitlines() if "|" in l)
    check(score_s1.count(">") == 2,
          f"scale=1 还原 2 个重音，实际 {score_s1.count('>')}", score_s1[:300])

    rc, out_no, _ = run(exe, sp, "--no-soft-pedal")
    check(rc == 0, "--no-soft-pedal 解析成功", out_no[:200])
    check("软踏板" not in out_no, "--no-soft-pedal 不报软踏板")
    score_no = "\n".join(l for l in out_no.splitlines() if "|" in l)
    check(score_no.count(">") == 2,
          f"--no-soft-pedal 也还原 2 个重音，实际 {score_no.count('>')}", score_no[:300])

    rc, out_half, _ = run(exe, sp, "--soft-pedal-scale", "0.5")
    check(rc == 0, "scale=0.5 解析成功", out_half[:200])
    check("软踏板：衰减 2 个音" in out_half, "scale=0.5 仍衰减 2 个音的力度")

    rc, out_bad, err_bad = run(exe, sp, "--soft-pedal-scale", "2")
    check(rc == 1, "scale 超范围(>1)报错退出", err_bad[:200])
    rc, out_bad2, err_bad2 = run(exe, sp, "--soft-pedal-scale", "abc")
    check(rc == 1, "scale 非法(非数字)报错退出", err_bad2[:200])

    group("[65] SMF chunk 边界重同步：私有块 + 长度字段失准不再整份报废")
    # 旧版遇到 MThd 后的 XFIH 直接停掉 chunk 循环，或首轨长度少写 4 字节
    # 后在 EOT 处读不到 MTrk —— 两种都会让整份文件判成「未提取到音符」。
    cr = os.path.join(FIXTURES, "chunk_resync.mid")
    rc, out, err = run(exe, cr)
    check(rc == 0, "chunk 边界损坏的素材解析成功", err[:200])
    check("共提取 4 个音符" in out, "私有块 + 长度失准仍读出 4 个旋律音",
          out[:300])
    check("文件结构提示" in out and "跳过 1 个非 MTrk 扩展块" in out and
          "重同步 1 条轨道边界" in out,
          "页眉同时写明跳过的扩展块与重同步的轨道", out[:300])

    crh = os.path.join(tmp, "chunk_resync.html")
    rc, _, err = run(exe, cr, "--html", crh)
    check(rc == 0, "chunk 边界素材导出 HTML", err[:200])
    html_cr = open(crh, encoding="utf-8").read()
    check("文件结构提示" in html_cr and "重同步 1 条轨道边界" in html_cr,
          "HTML 页眉写明 chunk 边界修复", html_cr[:300])

    crx = os.path.join(tmp, "chunk_resync.xml")
    rc, _, err = run(exe, cr, "--musicxml", crx)
    check(rc == 0, "chunk 边界素材导出 MusicXML", err[:200])
    xml_cr = open(crx, encoding="utf-8").read()
    # 每个 400 tick 的音后面都补了一个休止符，所以 <note> 共 8 个；
    # 数 <pitch> 才是真音个数。
    n_cr = xml_cr.count("<pitch>")
    check(n_cr == 4, f"MusicXML 只有 4 个真音，没有幻影音符，实际 {n_cr}")

    _, normal_out, _ = run(exe, os.path.join(FIXTURES, "expression.mid"))
    check("文件结构提示" not in normal_out,
          "合法 SMF 不误报结构异常（零回归）")

    group("[66] 多轨通道级楔形：三端都写出每个声部自己的渐强渐弱")
    # 旧版把 wedge 和全局段落名一起塞进「只写第一声部 / 第一个 part」的
    # 门控，第二条轨的 cresc. 连 wedge stop 一起消失。这次新素材锁住：
    # 文本 / HTML 两行谱各印自己的渐变，MusicXML 两个 part 各写一份，
    # 全局 Verse 仍只出现一次。
    wt = os.path.join(FIXTURES, "wedge_tracks.mid")
    rc, out, err = run(exe, wt)
    check(rc == 0, "双轨渐变素材解析成功", err[:200])
    rows_wt = re.split(r"\[(?:Vocal|Pad)\] \(\d+ 音符\)", out)
    check(len(rows_wt) == 3, "两条轨各占一行谱", out[:300])
    check("[dim.]" in rows_wt[1] and "[cresc.]" not in rows_wt[1],
          "文本谱 Vocal 行只印渐弱", rows_wt[1][:200])
    check("[cresc.]" in rows_wt[2] and "[dim.]" not in rows_wt[2],
          "文本谱 Pad 行补印渐强", rows_wt[2][:200])
    check(out.count("[Verse]") == 1, "文本谱全局段落名只印一次", out[:300])

    wth = os.path.join(tmp, "wedge_tracks.html")
    rc, _, err = run(exe, wt, "--html", wth)
    check(rc == 0, "双轨渐变素材导出 HTML", err[:200])
    html_wt = open(wth, encoding="utf-8").read()
    rows_wh = re.split(r"<div class='track'>", html_wt)
    check(len(rows_wh) == 3 and ">dim.<" in rows_wh[1] and
          ">cresc.<" in rows_wh[2] and ">cresc.<" not in rows_wh[1] and
          ">dim.<" not in rows_wh[2],
          "HTML 两行谱各写自己的渐变", html_wt[:200])
    check(html_wt.count("class='section'") == 1,
          "HTML 全局段落名只印一次")

    wtx = os.path.join(tmp, "wedge_tracks.xml")
    rc, _, err = run(exe, wt, "--musicxml", wtx)
    check(rc == 0, "双轨渐变素材导出 MusicXML", err[:200])
    xml_wt = open(wtx, encoding="utf-8").read()
    parts_wt = re.split(r'<part id="P\d">', xml_wt)
    check(len(parts_wt) == 3, "MusicXML 写成两个 part", xml_wt[:200])
    check("diminuendo" in parts_wt[1] and "crescendo" not in parts_wt[1],
          "MusicXML P1 只写旋律通道的渐弱")
    check("crescendo" in parts_wt[2] and "diminuendo" not in parts_wt[2],
          "MusicXML P2 补写伴奏通道的渐强")
    check(xml_wt.count("<words>Verse</words>") == 1,
          "MusicXML 全局段落名只写一次")

    group("[67] 长度字段越界但后续轨完整：按锚点重同步，不再误报数据截断")
    # 旧版把「声明长度越过文件末尾」一律当成 v1.38 的真·截断：两轨并成
    # 一轨、--track 1 选不到旋律、页眉误报「文件数据不完整」。新素材锁住
    # 三端口径一致，同时确认真·截断文件的告警没有被改坏。
    ol = os.path.join(FIXTURES, "oversized_len.mid")
    rc, out, err = run(exe, ol)
    check(rc == 0, "越界长度素材解析成功", err[:200])
    check("文件结构提示" in out and "重同步 1 条轨道边界" in out,
          "页眉报告轨道边界重同步", out[:300])
    check("文件数据不完整" not in out, "文件完整时不误报数据截断", out[:300])
    check("共提取 4 个音符" in out, "后续旋律轨 4 个音照常读出", out[:300])

    rc, lt, err = run(exe, ol, "--list-tracks")
    check(rc == 0 and '"Conductor"' in lt and '"Melody"' in lt,
          "轨道列表仍分两轨，没有合成一轨", lt[:300])
    rc, t1, err = run(exe, ol, "--track", "1")
    check(rc == 0 and "共提取 4 个音符" in t1 and "只转换轨 1" in t1,
          "--track 1 能选中真正的旋律轨", t1[:300])

    olh = os.path.join(tmp, "oversized_len.html")
    rc, _, err = run(exe, ol, "--html", olh)
    html_ol = open(olh, encoding="utf-8").read() if rc == 0 else ""
    check(rc == 0 and "文件结构提示" in html_ol and
          "文件数据不完整" not in html_ol,
          "HTML 页眉同步报告结构修复", html_ol[:200])

    rc, tr, err = run(exe, os.path.join(FIXTURES, "truncated.mid"))
    check(rc == 0 and "文件数据不完整" in tr and "文件结构提示" not in tr,
          "真·截断文件仍按 v1.38 只报数据不完整", tr[:200])

    group("[68] 同轨多声部：MusicXML 每个 <voice> 各写自己的力度与渐变")
    # 旧实现整个 part 只取一个主导通道，副声部的 crescendo / p→ff 全丢。
    # 修复后 direction 带 <voice> 归属、wedge number 按声部递增；单声部
    # part 仍逐字节保持旧版（direction 里不写多余的 <voice>）。
    vt = os.path.join(FIXTURES, "voice_trio.mid")
    vtx = os.path.join(tmp, "voice_trio.xml")
    rc, _, err = run(exe, vt, "--musicxml", vtx)
    check(rc == 0, "三声部素材导出 MusicXML", err[:200])
    xml_vt = open(vtx, encoding="utf-8").read() if rc == 0 else ""
    import xml.etree.ElementTree as ET68
    xerr = ""
    well_formed = True
    try:
        ET68.fromstring(open(vtx, "rb").read())
    except Exception as exc:
        well_formed = False
        xerr = str(exc)
    check(well_formed, "三声部 MusicXML 是合法 XML", xerr)
    check(xml_vt.count("crescendo") == 2 and xml_vt.count("diminuendo") == 1,
          "三个声部写出 2 个渐强 + 1 个渐弱", xml_vt[:200])
    check(all(('number="%d"' % k) in xml_vt for k in (1, 2, 3)),
          "wedge number 按声部递增到 3，不互相抢占")
    check(all(("<voice>%d</voice>" % k) in xml_vt for k in (1, 2, 3)),
          "direction 与音符都覆盖 <voice> 1/2/3")
    check(xml_vt.count("<words>Verse</words>") == 1,
          "全局段落名 Verse 仍只写一次")
    check("        <voice>3</voice>" in xml_vt,
          "direction 里带 <voice>3 归属（不只是音符）")

    wt145 = os.path.join(tmp, "wt_v145.xml")
    run(exe, os.path.join(FIXTURES, "wedge_tracks.mid"), "--musicxml", wt145)
    xml_single = open(wt145, encoding="utf-8").read()
    check("        <voice>" not in xml_single,
          "单声部 part 的 direction 保持旧版逐字节输出")

    dcx = os.path.join(tmp, "dc_v145.xml")
    run(exe, os.path.join(FIXTURES, "dyn_channels.mid"), "--musicxml", dcx)
    xml_dc = open(dcx, encoding="utf-8").read()
    check(xml_dc.count("crescendo") == 1 and xml_dc.count("diminuendo") == 1,
          "dyn_channels 的副声部 crescendo 补回")
    check("<dynamics><p/></dynamics>" in xml_dc and
          "<dynamics><ff/></dynamics>" in xml_dc,
          "dyn_channels 的副声部 p→ff 力度档位补回")

    group("[69] 键盘大谱表：宽音域钢琴声部排成上下两行谱")
    gsm = os.path.join(FIXTURES, "grand_staff.mid")
    gsx = os.path.join(tmp, "grand_staff.xml")
    rc, _, err = run(exe, gsm, "--musicxml", gsx)
    check(rc == 0, "大谱表素材导出 MusicXML", err[:200])
    xml_gs = open(gsx, encoding="utf-8").read() if rc == 0 else ""
    import xml.etree.ElementTree as ET69
    well69, xerr69 = True, ""
    try:
        ET69.fromstring(open(gsx, "rb").read())
    except Exception as exc:
        well69 = False
        xerr69 = str(exc)
    check(well69, "大谱表 MusicXML 是合法 XML", xerr69)
    check("<staves>2</staves>" in xml_gs, "声明两行谱 <staves>2</staves>")
    check('<clef number="1"><sign>G</sign><line>2</line></clef>' in xml_gs,
          "上行谱用高音谱号")
    check('<clef number="2"><sign>F</sign><line>4</line></clef>' in xml_gs,
          "下行谱用低音谱号")
    check(xml_gs.count("<staff>1</staff>") >= 8, "高音区音符标到上行谱")
    check(xml_gs.count("<staff>2</staff>") >= 5, "低音区音符标到下行谱")
    check(xml_gs.count("<backup>") >= 3, "小节内用 <backup> 在谱表/声部间切游标")
    check(xml_gs.count('<rest measure="yes"/>') == 2,
          "空小节在上下两行谱各写一条全小节休止")

    # 小节时值自洽：note duration 合计 - backup 合计 = 一个小节长度
    # （上下两行谱各写满一小节，中间退一次，净剩一行小节的时值）
    bar_ok, bar_msg = True, ""
    try:
        root69 = ET69.fromstring(open(gsx, "rb").read())
        for meas in root69.iter("measure"):
            total = 0
            for el in meas:
                if el.tag == "note" and el.find("chord") is None:
                    total += int(el.findtext("duration") or 0)
                elif el.tag == "backup":
                    total -= int(el.findtext("duration") or 0)
                elif el.tag == "forward":
                    total += int(el.findtext("duration") or 0)
            if total != 1920:
                bar_ok = False
                bar_msg = f"第 {meas.get('number')} 小节净时值 {total} != 1920"
                break
    except Exception as exc:
        bar_ok, bar_msg = False, str(exc)
    check(bar_ok, "每个小节的净时值等于一小节（双谱表退回正确）", bar_msg)

    # 反例：非键盘 / 音域窄的声部不能误判成大谱表
    smx = os.path.join(tmp, "sample_nogrand.xml")
    run(exe, os.path.join(FIXTURES, "sample.mid"), "--musicxml", smx)
    xml_s = open(smx, encoding="utf-8").read()
    check("<staves>" not in xml_s and "<staff>" not in xml_s,
          "普通旋律声部仍保持单谱表输出")

    group("[70] 小节中途变速：速度记号保留小节内位置")
    mtm = os.path.join(FIXTURES, "midtempo.mid")
    mtx = os.path.join(tmp, "midtempo.xml")
    rc, _, err = run(exe, mtm, "--musicxml", mtx)
    check(rc == 0, "中途变速素材导出 MusicXML", err[:200])
    xml_mt = open(mtx, encoding="utf-8").read() if rc == 0 else ""
    import xml.etree.ElementTree as ET70
    well70, xerr70 = True, ""
    try:
        ET70.fromstring(open(mtx, "rb").read())
    except Exception as exc:
        well70 = False
        xerr70 = str(exc)
    check(well70, "中途变速 MusicXML 是合法 XML", xerr70)
    check("<per-minute>90</per-minute>" in xml_mt and
          "<per-minute>60</per-minute>" in xml_mt,
          "同一小节的两个阶跃（90 / 60）都写出来，不再只留最后一个")
    p90 = xml_mt.find("<per-minute>90</per-minute>")
    p60 = xml_mt.find("<per-minute>60</per-minute>")
    check(p90 >= 0 and "<offset>480</offset>" in xml_mt[p90:p90 + 300],
          "90BPM 落在小节内第 2 拍（offset 480）")
    check(p60 >= 0 and "<offset>1440</offset>" in xml_mt[p60:p60 + 300],
          "60BPM 落在小节内第 4 拍（offset 1440）")
    check(xml_mt.count("<offset>") == 2,
          "只有中途变速的点写 <offset>，小节线上的速度不多写")

    group("[71] 小节中途换力度档：档位写到真实拍位")
    ds = os.path.join(FIXTURES, "dyn_step.mid")
    dsx = os.path.join(tmp, "dyn_step.xml")
    rc, _, err = run(exe, ds, "--musicxml", dsx)
    check(rc == 0, "中途换档素材导出 MusicXML", err[:200])
    xml_ds = open(dsx, encoding="utf-8").read() if rc == 0 else ""
    import xml.etree.ElementTree as ET71
    well71, xerr71 = True, ""
    try:
        ET71.fromstring(open(dsx, "rb").read())
    except Exception as exc:
        well71 = False
        xerr71 = str(exc)
    check(well71, "中途换档 MusicXML 是合法 XML", xerr71)
    for lv in ("ff", "p", "f", "mp"):
        check(f"<dynamics><{lv}/></dynamics>" in xml_ds,
              f"四个档位都写出来（{lv}），中途换档不再整条丢失")
    pp = xml_ds.find("<dynamics><p/></dynamics>")
    pf = xml_ds.find("<dynamics><f/></dynamics>")
    check(pp >= 0 and "<offset>480</offset>" in xml_ds[pp:pp + 300],
          "p 落在第 1 小节第 2 拍（offset 480）")
    check(pf >= 0 and "<offset>1440</offset>" in xml_ds[pf:pf + 300],
          "f 落在第 1 小节第 4 拍（offset 1440）")
    check(xml_ds.count("<offset>") == 2,
          "只有小节中途的换档写 <offset>，小节线上的力度不多写")
    # 旧实现把 f 挤到第 2 小节开头：第 2 小节里不该再有任何 <dynamics>。
    m2 = xml_ds.find('<measure number="2">')
    m3 = xml_ds.find('<measure number="3">')
    check(m2 >= 0 and m3 > m2 and "<dynamics>" not in xml_ds[m2:m3],
          "第 2 小节没有重复的力度记号，f 已回到第 1 小节")

    rmx = os.path.join(tmp, "tempo_ramp_offset.xml")
    run(exe, os.path.join(FIXTURES, "tempo_ramp.mid"), "--musicxml", rmx)
    xml_r = open(rmx, encoding="utf-8").read()
    check(xml_r.count("<offset>960</offset>") == 2,
          "渐快 / 渐慢的落定点回到该小节第 3 拍，而不是小节开头")

    group("[72] 文本谱 / HTML 的中途换档也落到真实拍位")
    rc, out, err = run(exe, ds)
    check(rc == 0, "文本谱输出中途换档素材", err[:200])
    note_lines = [ln for ln in out.splitlines() if "|" in ln]
    check(len(note_lines) >= 3, "文本谱至少三行小节")
    l1 = note_lines[0] if note_lines else ""
    check("[ff]" in l1 and "[p]" in l1 and "[f]" in l1,
          "第 1 小节把 ff / p / f 三档都印出来")
    check(l1.find("[ff]") < l1.find("[p]") < l1.find("[f]"),
          "三个档位按小节内先后排列，p 不再消失")
    check("[f]" not in note_lines[1] if len(note_lines) > 1 else False,
          "档位没变的第 2 小节不重复印 f")

    dh = os.path.join(tmp, "dyn_step.html")
    rc, _, err = run(exe, ds, "--html", dh)
    check(rc == 0, "HTML 输出中途换档素材", err[:200])
    html_ds = open(dh, encoding="utf-8").read() if rc == 0 else ""
    check(html_ds.count("class='dynx'>p<") == 1 and
          html_ds.count("class='dynx'>f<") == 1,
          "力度浮标挂在两个中途换档的音头上")
    check(".dynx{" in html_ds, "用到浮标时随页带 dynx 样式")
    # 没有中途换档的谱子不能凭空多出样式：内嵌 CSS 会让整份文件都变，
    # 既有素材的逐字节零回归全靠这条守住。
    ph = os.path.join(tmp, "no_dynx.html")
    rc, _, _ = run(exe, os.path.join(FIXTURES, "chords.mid"), "--html", ph)
    check(rc == 0 and "dynx" not in open(ph, encoding="utf-8").read(),
          "没有中途换档的谱子不输出 dynx 样式")

    group("[73] --transpose 把 MIDI 调号一起平移")
    tk = os.path.join(FIXTURES, "transpose_key.mid")
    # 素材本身：1=Bb 起步、第 5 小节转 1=D，两段唱名都该是 1 2 3 4。
    rc, out, err = run(exe, tk)
    check(rc == 0, "文本谱输出移调素材", err[:200])
    check("1=Bb 大调 → 1=D(第5小节)" in out,
          "不带 --transpose 时页眉读作 1=Bb → 1=D")
    check("1=Bb" in out and "(MIDI调号)" in out,
          "没移调时调号来源仍标 MIDI调号")

    rc, out, err = run(exe, tk, "--transpose", "+2")
    check(rc == 0, "移调 +2 输出", err[:200])
    # 只移音不移调号：页眉会停在 1=Bb，唱名变成 2 3 4 5。修复后应是 1=C。
    check("1=C 大调 → 1=E(第5小节)" in out,
          "移调 +2 后页眉变成 1=C → 1=E（调号跟着音高走）")
    check("1=Bb" not in out, "移调 +2 后不再出现旧的 1=Bb")
    check("2 3 4 5" not in out, "移调后唱名没有被重新数成 2 3 4 5")
    check("1 2 3 4" in out, "移调后第一小节仍读作 1 2 3 4")
    check("已随移调平移" in out, "页眉点明调号已随移调平移")

    # 跨零点取升降号最少的等价写法：Bb+1 是 5 个升号的 B，不是 7 个降号的 Cb。
    rc, out, _ = run(exe, tk, "--transpose", "+1")
    check("1=B 大调 → 1=Eb(第5小节)" in out,
          "移调 +1：Bb→B、D→Eb，都取升降号最少的写法")

    rc, out, _ = run(exe, tk, "--transpose", "-2")
    check("1=Ab 大调 → 1=C(第5小节)" in out,
          "移调 -2：Bb→Ab、D→C")

    # 整个八度只换音区，调号一个字都不能动，也不该谎报「已平移」。
    rc, out, _ = run(exe, tk, "--transpose", "+12")
    check("1=Bb 大调 → 1=D(第5小节)" in out,
          "移八度不改调号")
    check("已随移调平移" not in out, "移八度不谎报调号平移")

    # MusicXML 的 <fifths> 必须同步：否则 MuseScore 里整首挂临时记号。
    xp = os.path.join(tmp, "transpose_key.xml")
    rc, _, err = run(exe, tk, "--transpose", "+2", "--musicxml", xp)
    check(rc == 0, "输出移调 MusicXML", err[:200])
    xt = open(xp, encoding="utf-8").read() if rc == 0 else ""
    check("<fifths>0</fifths>" in xt and "<fifths>4</fifths>" in xt,
          "MusicXML 调号同步平移：1=C(0 个升号) → 1=E(4 个升号)")
    check("<fifths>-2</fifths>" not in xt,
          "移调后的 MusicXML 不再写着原来的 1=Bb(-2)")

    # 没有 0x59 的文件本来就靠音级分布定调，只移音、不凭空造调号。
    rc, out, _ = run(exe, os.path.join(FIXTURES, "pentatonic.mid"),
                     "--transpose", "+2")
    check(rc == 0 and "(自动猜测)" in out,
          "无调号文件移调后仍标自动猜测，不写「调号同步平移」")

    # 手动的 --key / --gong 给的是「原调」，移调后同样要一起走；否则
    # README 里那条 `--key C --transpose +2` 会产出「1=C 的 D 大调旋律」。
    rc, out, _ = run(exe, tk, "--key", "Bb", "--transpose", "+2")
    check(rc == 0 and "1=C 大调 → 1=E(第5小节)" in out and
          "已随移调平移" in out,
          "--key Bb +2：手动调性跟着平移到 1=C")
    pc = os.path.join(FIXTURES, "pentatonic.mid")
    rc, out, _ = run(exe, pc, "--key", "Am", "--transpose", "+3")
    check(rc == 0 and "1=Eb" in out,
          "--key Am +3：小调性质保持，记作 1=Eb（c 小调）")
    rc, out, _ = run(exe, pc, "--gong", "C", "--transpose", "+2")
    check(rc == 0 and "宫音 D" in out,
          "--gong C +2：宫音跟着移到 D，五声标签按新宫音重算")
    rc, out, _ = run(exe, tk, "--key", "Bb", "--transpose", "+12")
    check(rc == 0 and "1=Bb 大调" in out and "已随移调平移" not in out,
          "--key Bb +12：整八度移调不改调性")

    group("[74] 文本谱把同拍和弦并成一格：一小节不再凭空多出两拍")
    # sample.mid 的钢琴左手是 C-E-G 三个全音符（同一声部、同拍同值）。
    # 旧版一个音印一格，`1, - - - 3, - - - 5, - - -` 把 4/4 的一小节读成 12 拍。
    sp = os.path.join(FIXTURES, "sample.mid")
    rc, out, _ = run(exe, sp)
    check(rc == 0, "输出 sample.mid 文本谱", out[-200:] if rc else "")
    check("1,+3,+5, - - -" in out,
          "三个全音符并成一格 `1,+3,+5, - - -`（时值只写一次）")
    check("3, - - -" not in out,
          "和弦音不再各占一格、把小节撑成 12 拍")
    check("1,+3,+5, - 5,+7,+2 -" in out,
          "小节内两个和弦各占一半时值，位置跟着音头走")

    # 逐小节核对拍数：4/4 的谱面里任何一小节都不能超过 4 拍。
    over = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        for bar in line.split("|")[:-1]:
            b = bar_beats(bar)
            if b is not None and b > 4 + 1e-6:
                over.append((bar.strip(), round(b, 2)))
    check(not over, "sample.mid 全部小节不超过 4 拍", str(over[:3]))

    for name in ("drums.mid", "harmony.mid", "long_tie.mid", "modulation.mid"):
        rc, out, _ = run(exe, os.path.join(FIXTURES, name))
        bad = []
        for line in out.splitlines():
            if "|" not in line:
                continue
            for bar in line.split("|")[:-1]:
                b = bar_beats(bar)
                if b is not None and b > 4 + 1e-6:
                    bad.append((bar.strip(), round(b, 2)))
        check(rc == 0 and not bad and "+" in out,
              f"{name} 的柱式和弦并成一格且拍数守恒", str(bad[:3]))

    group("[75] 时值折算不把小节撑过拍号；倚音不吞掉前面的休止")
    # overfull.mid：第 2 小节是「16 分音符 + 3.75 拍休止」，第 3 小节是
    # 「四分音符 + 1 拍休止 + 倚音 + 二分音符」。旧版 durationSuffix() 把
    # 3.75 拍取整成 4 拍，小节读成 4.25 拍；倚音又把它前面的休止一起跳过。
    of = os.path.join(FIXTURES, "overfull.mid")
    rc, out, _ = run(exe, of)
    check(rc == 0, "输出 overfull.mid 文本谱", out[-200:] if rc else "")
    check("1'= 0 - - -_." in out,
          "3.75 拍休止拆成 `0 - -` + `-_.`，不再向上取整成 4 拍")
    check("0 - - -  |" not in out,
          "休止不再把小节撑过小节线（旧版第 2 小节读成 4.25 拍）")
    check("1' 0 (2')5' -" in out,
          "倚音前面的 1 拍休止照常印出来（旧版整块消失）")
    check("(2')5'" in out, "倚音仍挂在主音前面，主音时值不受影响")

    # 逐小节核对：任何一小节都不能超过拍号
    over = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        for bar in line.split("|")[:-1]:
            b = bar_beats(bar)
            if b is not None and b > 4 + 1e-6:
                over.append((bar.strip(), round(b, 2)))
    check(not over, "overfull.mid 全部小节不超过 4 拍", str(over[:3]))

    # 踏板补长出来的 3.75 拍休止（pedal_channels.mid 第 2 小节）同样拆段。
    rc, out, _ = run(exe, os.path.join(FIXTURES, "pedal_channels.mid"))
    check(rc == 0 and "1,= 0 - - -_." in out and "1,= 0 - - -  |" not in out,
          "踏板补长出来的 3.75 拍休止同样拆段记谱")

    # 反向约束：还没顶到小节线的零头照旧记最近档，不许碎片化；弱起小节
    # 开头的空白也不会再被倚音吞掉（parts.mid 第 1 小节从 1 拍回到 2 拍）。
    rc, out, _ = run(exe, os.path.join(FIXTURES, "parts.mid"))
    check(rc == 0 and "0_. -%%" not in out and "0 (7,)1" in out,
          "parts.mid 弱起小节补回首拍休止，零头仍记最近档")

    group("[76] 门限空档并进前一个音：4/4 一小节不再只剩 3 拍")
    # gate_gap.mid：四分音符只响 400 tick（DAW 门限 85% 的典型形状），
    # 空档 80 tick 在谱面上写不出休止符。旧版记成「附点八分 + 看不见的
    # 十六分休止」，一小节只剩 3 拍；MusicXML 另走一条路补出 16 分休止，
    # 三端就此分叉。第 2 小节留了一个真四分休止作反向对照。
    gp = os.path.join(FIXTURES, "gate_gap.mid")
    rc, out, _ = run(exe, gp)
    check(rc == 0, "输出 gate_gap.mid 文本谱", out[-200:] if rc else "")
    check("1 2 3 4  |" in out, "门限四分音符补成整拍，第 1 小节读作 4 拍")
    check("5 0 6 7  |" in out, "真四分休止照常保留，没有被一起并掉")
    check("1_. 2_. 3_. 4_." not in out, "不再写成「附点八分」串")

    bad = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        for bar in line.split("|")[:-1]:
            b = bar_beats(bar)
            if b is None or abs(b - 4) > 1e-6:
                bad.append((bar.strip(), b))
    check(not bad, "gate_gap.mid 每一小节都读作 4 拍", str(bad[:3]))

    # 三端一致：MusicXML 走同一份时值，不许再补出假的 16 分休止。
    with tempfile.TemporaryDirectory() as td:
        gx = os.path.join(td, "gate_gap.xml")
        gh = os.path.join(td, "gate_gap.html")
        rc2, _, _ = run(exe, gp, "--musicxml", gx, "--html", gh)
        xml = open(gx, encoding="utf-8").read() if os.path.exists(gx) else ""
        html = open(gh, encoding="utf-8").read() if os.path.exists(gh) else ""
    check(rc2 == 0 and "<type>16th</type>" not in xml,
          "MusicXML 里不再冒出一串 16 分休止")
    check("<note><rest/><duration>480</duration>" in xml,
          "MusicXML 保留真四分休止")
    check(html.count("class='note quarter'") == 8,
          "HTML 仍是 8 个四分音符列（7 音 + 1 休止），实际: "
          + str(html.count("class='note quarter'")))

    # --no-quantize 保留 MIDI 原始时长，因此仍写成附点八分：这是刻意的
    # 「不要替用户改时值」出口，不能被上面的合并带偏。
    rc, out, _ = run(exe, gp, "--no-quantize")
    check(rc == 0 and "1_. 2_. 3_. 4_." in out,
          "--no-quantize 仍按原始 400 tick 记谱")

    group("[77] 复调轨按声部补空档：左手全音符不再挡住右手补整拍")
    # poly_gap.mid：左手每小节按住一个全音符（整轨 monophonic=false），
    # 右手是 DAW 门限 85% 的四分音符（400 tick / 480 间隔）。v1.54.0 的
    # 空档合并被整轨开关一刀切掉，右手 4/4 一小节只剩 3 拍；MusicXML
    # 补出 7 个 16 分休止、HTML 印出 7 个附点八分，三端拍数各不相同。
    pg = os.path.join(FIXTURES, "poly_gap.mid")
    rc, out, _ = run(exe, pg)
    check(rc == 0, "输出 poly_gap.mid 文本谱", out[-200:] if rc else "")
    check("1 2 3 4  |" in out, "右手第 1 小节读作四个四分音符")
    check("5 6 7 1'  |" in out, "右手第 2 小节同样读作 4 拍")
    check("1_. 2_. 3_. 4_." not in out, "不再写成「附点八分」串")
    check("1, - - -  |" in out, "左手全音符仍单独成声部、时值一字不改")
    check(out.count("声部1") == 1 and out.count("声部2") == 1,
          "仍拆成两个声部，没有把左右手并成一轨")

    bad = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        for bar in line.split("|")[:-1]:
            b = bar_beats(bar)
            if b is None or abs(b - 4) > 1e-6:
                bad.append((bar.strip(), b))
    check(not bad, "poly_gap.mid 两个声部每一小节都读作 4 拍", str(bad[:3]))

    # 三端一致：MusicXML 不许再补出假的 16 分休止，HTML 是 8 个四分列。
    with tempfile.TemporaryDirectory() as td:
        px = os.path.join(td, "poly_gap.xml")
        ph = os.path.join(td, "poly_gap.html")
        rc2, _, _ = run(exe, pg, "--musicxml", px, "--html", ph)
        xml = open(px, encoding="utf-8").read() if os.path.exists(px) else ""
        html = open(ph, encoding="utf-8").read() if os.path.exists(ph) else ""
    check(rc2 == 0 and "<type>16th</type>" not in xml,
          "MusicXML 里不再补出一串假的 16 分休止")
    check("<rest/>" not in xml, "MusicXML 里不再补出任何假休止")
    check(html.count("class='note quarter'") == 8,
          "HTML 是 8 个四分音符列，实际: "
          + str(html.count("class='note quarter'")))
    check("class='note whole'" in html, "HTML 保留左手的全音符列")

    # --no-quantize 保留 MIDI 原始时长，仍写成附点八分：这是刻意的出口。
    rc, out, _ = run(exe, pg, "--no-quantize")
    check(rc == 0 and "1_. 2_. 3_. 4_." in out,
          "--no-quantize 仍按原始 400 tick 记谱")

    group("[78] 复调轨门限因子按声部估：连奏声部不再锁死全局门限")
    # poly_gate.mid：左手 24 个八分连奏音（dur == ioi == 240），右手是门限
    # 70% 的四分音符（336 tick / 480 间隔）。整轨音头每 240 tick，第一遍
    # 右手 336/240 = 1.4 被当无效样本丢、左手 240/240 = 1.0 灌满样本，
    # 全局 gate 落到 1.0，右手 12 个四分音符全被写成附点八分，MusicXML
    # 补出 12 个 16 分休止。修法只对这批被误丢的音另按本声部估 laneGate。
    pg = os.path.join(FIXTURES, "poly_gate.mid")
    rc, out, err = run(exe, pg)
    check(rc == 0, "输出 poly_gate.mid 文本谱", out[-200:] if rc else "")
    check("1 2 3 4  |" in out, "右手第 1 小节读作四个四分音符")
    check("5 6 7 1'  |" in out, "右手第 2 小节同样读作 4 拍")
    check("7 6 5 4  |" in out, "右手第 3 小节同样读作 4 拍")
    check("1_. 2_. 3_. 4_." not in out, "不再写成「附点八分」串")
    check("1,_ #1,_ 2,_" in out, "左手 24 个八分连奏音一字不改")
    check("-_  |" not in out and "-=  |" not in out,
          "末音不被虚增，谱面没有凭空多出第 4 小节")
    check(out.count("声部1") == 1 and out.count("声部2") == 1,
          "仍拆成两个声部，没有把左右手并成一轨")
    check("门限 1" in out and "本声部 0.7" in out,
          "量化报告同时给出全局门限与本声部门限", out[-160:])

    bad = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        for bar in line.split("|")[:-1]:
            b = bar_beats(bar)
            if b is None or abs(b - 4) > 1e-6:
                bad.append((bar.strip(), b))
    check(not bad, "poly_gate.mid 两个声部每一小节都读作 4 拍", str(bad[:3]))

    # 三端一致：MusicXML 不许再补出假的 16 分休止，HTML 是 12 四分 + 24 八分。
    with tempfile.TemporaryDirectory() as td:
        px = os.path.join(td, "poly_gate.xml")
        ph = os.path.join(td, "poly_gate.html")
        rc2, _, _ = run(exe, pg, "--musicxml", px, "--html", ph)
        xml = open(px, encoding="utf-8").read() if os.path.exists(px) else ""
        html = open(ph, encoding="utf-8").read() if os.path.exists(ph) else ""
    check(rc2 == 0 and "<type>16th</type>" not in xml,
          "MusicXML 里不再补出一串假的 16 分休止")
    check("<rest/>" not in xml, "MusicXML 里不再补出任何假休止")
    check(html.count("class='note quarter'") == 12,
          "HTML 是 12 个四分音符列，实际: "
          + str(html.count("class='note quarter'")))
    check(html.count("class='note eighth'") == 24,
          "HTML 是 24 个八分音符列，实际: "
          + str(html.count("class='note eighth'")))

    # --no-quantize 保留 MIDI 原始时长，仍写成附点八分：这是刻意的出口。
    rc, out, _ = run(exe, pg, "--no-quantize")
    check(rc == 0 and "1_. 2_. 3_. 4_." in out,
          "--no-quantize 仍按原始 336 tick 记谱")

    group("[79] MusicXML 休止符时值拆成标准时值：duration 与 type/dot 严格一致")
    # rest_split.mid 故意留下 1.75 / 1.25 / 3.75 拍三段 DAW 常见的不规则
    # 休止，外加一段 3 拍附点二分休止作精确对照。旧版把三段写成
    # half / quarter / whole，<duration> 精确而 <type> 只是近似值。
    rs = os.path.join(FIXTURES, "rest_split.mid")
    rc, out, err = run(exe, rs)
    check(rc == 0, "输出 rest_split.mid 文本谱", out[-200:] if rc else "")
    check("1= 0 - - -_.  |" in out and "2 0 - -  |" in out,
          "文本谱不受拆分影响：前两小节仍各守恒 4 拍")
    check("3= 0. -= 4= 0 -= 5_  |" in out,
          "最后一小节也按标准时值拆段并守恒 4 拍（v1.59.0）")

    with tempfile.TemporaryDirectory() as td:
        rx = os.path.join(td, "rest_split.xml")
        rr, _, _ = run(exe, rs, "--musicxml", rx)
        xml = open(rx, encoding="utf-8").read() if os.path.exists(rx) else ""
    check(rr == 0 and "<score-partwise" in xml, "导出 MusicXML")
    check("<duration>840</duration>" not in xml and
              "<duration>600</duration>" not in xml and
              "<duration>1800</duration>" not in xml,
          "三段不规则间隙不再各写成一个近似休止符")
    check("<note><rest/><duration>720</duration><voice>1</voice>"
              "<type>quarter</type><dot/></note>" in xml,
          "1.75 拍拆出附点四分休止 720")
    check("<note><rest/><duration>480</duration><voice>1</voice>"
              "<type>quarter</type></note>" in xml,
          "1.25 拍拆出四分休止 480")
    check("<note><rest/><duration>1440</duration><voice>1</voice>"
              "<type>half</type><dot/></note>" in xml and
              "<note><rest/><duration>360</duration><voice>1</voice>"
              "<type>eighth</type><dot/></note>" in xml,
          "3.75 拍拆成附点二分 1440 + 附点八分 360")
    check("<note><rest/><duration>120</duration><voice>1</voice>"
              "<type>16th</type></note>" in xml,
          "余下的十六分休止也单独成符")

    # 逐行核对每个休止符的 duration 与 type/dot，并确认小节时长守恒。
    tp = {"whole": 4.0, "half": 2.0, "quarter": 1.0, "eighth": 0.5,
          "16th": 0.25, "32nd": 0.125, "64th": 0.0625}
    bad, rest_rows = [], []
    for line in xml.splitlines():
        if "<note><rest/>" not in line:
            continue
        dm = re.search(r"<duration>(\d+)</duration>", line)
        tm = re.search(r"<type>([^<]+)</type>", line)
        if not dm or not tm:
            continue
        rest_rows.append(line)
        want = tp.get(tm.group(1), 1.0) * (1.5 if "<dot/>" in line else 1.0)
        if abs(int(dm.group(1)) / 480.0 - want) > 1e-6:
            bad.append(line.strip())
    check(not bad, "每个休止符的 duration 与 type/dot 严格一致", str(bad[:2]))
    check(len(rest_rows) == 7, "共 7 个休止符（三段拆成 6 个 + 一个精确对照）",
          str(len(rest_rows)))
    sums = [sum(int(x) for x in re.findall(r"<duration>(\d+)</duration>", m))
            for m in re.findall(r"<measure[^>]*>(.*?)</measure>", xml, re.S)]
    check(sums == [1920, 1920, 1920], "三个小节的总时长都守恒为 1920 tick",
          str(sums))

    # 全量素材 + 纯逻辑自测：把新增的守护也纳入 CLI 冒烟。
    audit = os.path.join(ROOT, "tests", "check_xml_durations.py")
    rc2, out2, _ = run(sys.executable, audit, "--self-test")
    check(rc2 == 0 and "0 失败" in out2, "MusicXML 时值校验自测通过",
          out2[-200:])
    rc3, out3, _ = run(sys.executable, audit)
    m3 = re.search(r"核过 ([1-9]\d*) 个音符的 duration/type（跳过 \d+，不一致 0）", out3)
    check(rc3 == 0 and m3 is not None,
          "全部 130 份素材的 MusicXML 时值一致性校验通过（核过 %s 个音符）"
          % (m3.group(1) if m3 else "0"), out3[-200:])

    group("[80] v1.59.0 小节中间休止符精确拆段：文本谱拍数守恒")
    # rest_midbar.mid 把 1.75 / 1.25 拍两段非标准间隙夹在小节中间，后面
    # 紧跟音头。旧版按最近档记成 0.(1.5 拍) / 0(1 拍)，一小节读 3.5 拍。
    rm = os.path.join(FIXTURES, "rest_midbar.mid")
    rc, out, err = run(exe, rm)
    check(rc == 0, "输出 rest_midbar.mid 文本谱", out[-200:] if rc else "")
    check("1= 0. -= 2= 0 -= 3_  |" in out,
          "两段不规则休止精确拆成 0. -= / 0 -=")
    check("1= 0. 2= 0 3_" not in out,
          "旧的按最近档近似写法不再出现")
    check("4 5 6 7  |" in out, "第 2 小节四个四分音符逐字节不变")
    bars = [b for l in out.splitlines() if "|" in l and re.search(r"[0-7]", l)
            for b in l.split("|")[:-1]]
    beats = [bar_beats(b) for b in bars]
    check(len(beats) == 2 and all(x is not None and abs(x - 4.0) < 1e-6
                                  for x in beats),
          "两个小节都正好读出 4 拍", str(beats))

    # --no-quantize 保留 MIDI 原始时值，休止符照样精确拆段。
    rc, out, _ = run(exe, rm, "--no-quantize")
    check(rc == 0 and "1= 0. -= 2= 0 -= 3_  |" in out,
          "--no-quantize 下休止符同样精确拆段")

    with tempfile.TemporaryDirectory() as td:
        mx = os.path.join(td, "rest_midbar.xml")
        rr, _, _ = run(exe, rm, "--musicxml", mx)
        xml = open(mx, encoding="utf-8").read() if os.path.exists(mx) else ""
    sums = [sum(int(x) for x in re.findall(r"<duration>(\d+)</duration>", m))
            for m in re.findall(r"<measure[^>]*>(.*?)</measure>", xml, re.S)]
    check(rr == 0 and sums == [1920, 1920],
          "MusicXML 两小节时长仍各为 1920 tick，三端一致", str(sums))

    # 全量拍数守恒 + 纯逻辑自测：把新增的守护也纳入 CLI 冒烟。
    audit = os.path.join(ROOT, "tests", "check_bar_beats.py")
    rc2, out2, _ = run(sys.executable, audit, "--self-test")
    check(rc2 == 0 and "0 失败" in out2, "拍数守恒校验自测通过",
          out2[-200:])
    rc3, out3, _ = run(sys.executable, audit)
    check(rc3 == 0 and "0 处不守恒" in out3,
          "全部 94 份素材的文本谱拍数守恒", out3[-200:])

    group("[81] v1.60.0 HTML 谱面附点标记：文本谱 / MusicXML / HTML 三端一致")
    # DurStyle::dotted 与 CSS 的 .dotted .num::after 一直都在，noteColumn()
    # 却没把 class 拼上去：0.75 拍画成八分、1.5 拍画成四分，读者数出来的
    # 拍数凭空少 1/3。html_dots.mid 把附点单音、附点休止、柱式和弦附点、
    # 3 拍延音线长音放在同一份素材里。
    hd = os.path.join(FIXTURES, "html_dots.mid")
    with tempfile.TemporaryDirectory() as td:
        hh = os.path.join(td, "html_dots.html")
        rc, _, err = run(exe, hd, "--html", hh)
        html = open(hh, encoding="utf-8").read() if os.path.exists(hh) else ""
        hx = os.path.join(td, "html_dots.xml")
        run(exe, hd, "--musicxml", hx)
        xml = open(hx, encoding="utf-8").read() if os.path.exists(hx) else ""
    check(rc == 0 and html, "导出 html_dots.mid 的 HTML 谱面", err[-200:])
    check(html.count("class='note eighth dotted'") == 3,
          "两处 0.75 拍单音与附点八分休止都画点")
    check(html.count("class='note sixteenth dotted'") == 2,
          "两个 0.375 拍都画附点十六分")
    check(html.count("class='note quarter dotted'") == 2,
          "1.5 拍单音与和弦都画附点四分")
    check(html.count("class='tone dotted'") == 3,
          "三串柱式和弦各只画一个点（挂在最低音）")
    check("class='note chordcol eighth dotted'" not in html,
          "和弦整列不挂 dotted，否则叠写的每个音会各画一个点")
    check("class='note half dotted'" not in html and
          "class='note whole dotted'" not in html,
          "3 拍 / 6 拍靠延音线表达，不画附点")
    check(xml.count("<dot/>") >= 16,
          "MusicXML 侧仍有 <dot/> 作真值，实际 %d 个" % xml.count("<dot/>"))
    rc, out, _ = run(exe, hd)
    check("1_. 2=. 3=. 4. 5  |" in out and "0_." in out,
          "文本谱的附点记号与 HTML 一一对应", out[-200:])

    # 新守护脚本：纯逻辑自测 + 全量审计 + 结构性零回归口径。
    audit2 = os.path.join(ROOT, "tests", "check_html_dots.py")
    rc2, out2, _ = run(sys.executable, audit2, "--self-test")
    check(rc2 == 0 and "失败 0 项" in out2, "HTML 附点校验自测通过",
          out2[-200:])
    rc3, out3, _ = run(sys.executable, audit2)
    m3 = re.search(r"XML 短附点 ([1-9]\d*)", out3)
    c3 = re.search(r"含附点素材 ([1-9]\d*)", out3)
    check(rc3 == 0 and m3 is not None and c3 is not None,
          "全部 130 份素材的 HTML 附点一致性通过（XML 短附点 %s / 含附点素材 %s）"
          % (m3.group(1) if m3 else "0", c3.group(1) if c3 else "0"),
          out3[-200:])

    group("[82] v1.61.0 HTML 休止符精确拆列：三端拍数一致")
    # 文本谱 v1.59.0 与 MusicXML v1.58.0 都已把不规则间隙精确拆段，
    # HTML 却仍用 durStyleOf() 的最近档画一个 0 列（1.75 -> 1.5 拍）。
    hr = os.path.join(FIXTURES, "html_rests.mid")
    with tempfile.TemporaryDirectory() as td:
        rh = os.path.join(td, "html_rests.html")
        rc, _, err = run(exe, hr, "--html", rh)
        html = open(rh, encoding="utf-8").read() if os.path.exists(rh) else ""
        rx = os.path.join(td, "html_rests.xml")
        run(exe, hr, "--musicxml", rx)
        xml = open(rx, encoding="utf-8").read() if os.path.exists(rx) else ""
    check(rc == 0 and html, "导出 html_rests.mid 的 HTML 谱面", err[-200:])
    check(html.count("<span class='num'>0</span>") == 10,
          "四段不规则间隙各拆两列 + 两个精确档，共 10 个 0 列",
          "实际 %d 个" % html.count("<span class='num'>0</span>"))
    rest16 = ("<span class='note sixteenth'><span class='oct'></span>"
              "<span class='core'><span class='num'>0</span>")
    rest8 = ("<span class='note eighth'><span class='oct'></span>"
             "<span class='core'><span class='num'>0</span>")
    check(html.count(rest16) == 3,
          "1.75 / 1.25 / 2.25 拍各补一个十六分休止续列",
          "实际 %d 个" % html.count(rest16))
    check(html.count(rest8) == 1,
          "2.5 拍的第二段是八分休止列", "实际 %d 个" % html.count(rest8))
    check(html.count("class='note quarter dotted'") == 1 and
          html.count("--n:1") == 2,
          "1.75 拍首段附点四分、2.5 / 2.25 拍首段二分休止都在")
    check(html.count("class='note eighth dotted'") == 1,
          "0.75 拍精确档仍是单列附点八分，不碎片化")
    check(xml.count("<rest") == 10,
          "MusicXML 也是 10 个 rest note，与 HTML 逐列对应",
          "实际 %d 个" % xml.count("<rest"))
    rc, out, _ = run(exe, hr)
    check("0. -= 2= 0 -= 3_  |" in out and "0 - -_ 6=" in out and
          "0 - -= 1'= 0 2'=" in out,
          "文本谱四段拆写法与 HTML 逐段对齐", out[-200:])

    audit3 = os.path.join(ROOT, "tests", "check_html_rests.py")
    rc4, out4, _ = run(sys.executable, audit3, "--self-test")
    check(rc4 == 0 and "自测通过" in out4,
          "HTML 休止符校验自测通过", out4[-200:])
    rc5, out5, _ = run(sys.executable, audit3)
    check(rc5 == 0 and "0 项问题" in out5,
          "全部 94 份素材的 HTML 休止符精确性通过", out5[-200:])

    group("[83] v1.70.0 大谱表跨谱表楔形：crescendo 起止落同一谱表")
    # 旧实现每条 <direction> 的 <staff> 各自按拍位取：渐强起点在上行谱、
    # 终点在下行谱，一条 hairpin 被拆到两个谱表，MuseScore 渲染成断裂的
    # 楔形。修复后以起点谱表为锚，stop 复用同一 <staff>。
    gsw = os.path.join(FIXTURES, "grand_staff_wedge.mid")
    gswx = os.path.join(tmp, "grand_staff_wedge.xml")
    rc, _, err = run(exe, gsw, "--musicxml", gswx)
    gxml = open(gswx, encoding="utf-8").read() if (rc == 0 and
                                                   os.path.exists(gswx)) else ""
    check(rc == 0 and "<staves>2</staves>" in gxml,
          "跨谱表楔形素材被判为大谱表", err[-200:])
    wstaff = []
    for blk in re.findall(r"<direction\b[^>]*>.*?</direction>", gxml, re.S):
        if "<wedge" in blk:
            m = re.search(r"<staff>(\d+)</staff>", blk)
            wstaff.append(m.group(1) if m else None)
    check(len(wstaff) == 2 and wstaff[0] == wstaff[1] == "1",
          "crescendo 起与 stop 止都落 staff 1（旧实现 stop 落 staff 2）",
          "实际 %s" % wstaff)

    group("[84] v1.71.0 参数与外部输入校验：静默失败改成明确报错")
    # 三处旧行为都属于「退出码 0、用户完全看不出参数被丢掉了」：
    #   --track -1   负数被当成内部「不过滤」哨兵，静默输出全曲；
    #   --pickup 4   等于整小节，被钳成 0（谱面无弱起），命令行却打出一行
    #                只剩后缀的「（手动指定）」；
    #   --lyrics <不存在>  读不到就是 0 行，仍报成功。
    smp = os.path.join(FIXTURES, "sample.mid")

    rc, _, err = run(exe, smp, "--track", "-1")
    check(rc != 0 and "非负整数" in err,
          "--track -1 明确报错（不再静默输出全曲）", (rc, err[-160:]))

    rc, _, err = run(exe, smp, "--track", "0", "--list-tracks")
    check("非负整数" not in err, "--list-tracks 与 --track 0 不受新校验影响",
          err[-160:])

    # 4/4 里 4 拍 = 整小节，弱起必须严格短于小节
    rc, out, err = run(exe, smp, "--pickup", "4")
    check(rc != 0 and "不小于整小节" in err,
          "--pickup 4 在 4/4 里被拒绝并说明原因", (rc, err[-160:]))
    check("（手动指定）" not in out,
          "拒绝时不再输出只剩后缀的「（手动指定）」空壳行", out[:200])

    # v1.214.0 起 64 拍以上在参数层就被拒（与网页 set_pickup 同域，报「拍数
    # 过大」）；上界之内仍按「不小于整小节」拒绝——两条成因分开报。
    rc, _, err = run(exe, smp, "--pickup", "99")
    check(rc != 0 and "拍数过大" in err, "--pickup 99 被参数上界拒绝", err[-160:])

    rc, _, err = run(exe, smp, "--pickup", "40")
    check(rc != 0 and "不小于整小节" in err,
          "--pickup 40 仍按「不小于整小节」拒绝（上界没把两条成因并成一条）",
          err[-160:])

    rc, _, err = run(exe, smp, "--pickup", "0")
    check(rc != 0 and "--no-pickup" in err,
          "--pickup 0 引导用户改用 --no-pickup", (rc, err[-160:]))

    rc, out, err = run(exe, smp, "--pickup", "3.5")
    check(rc == 0 and "弱起 3.5 拍（手动指定）" in out,
          "合法的 3.5 拍弱起照旧生效", (rc, out[:200], err[-160:]))

    missing = os.path.join(tmp, "no_such_lyrics.lrc")
    rc, _, err = run(exe, smp, "--html", os.path.join(tmp, "lyr1.html"),
                     "--lyrics", missing)
    check(rc != 0 and "无法打开歌词文件" in err,
          "--lyrics 指向不存在的文件时明确报错", (rc, err[-160:]))

    rc, out, err = run(exe, smp, "--lyrics", os.path.join(FIXTURES, "sample.lrc"))
    check(rc == 0 and "不会把歌词印进文本谱" in err and "只作用于" in err,
          "纯文本谱给 --lyrics 时如实说明词不印但会选轨", (rc, err[-200:]))
    check("歌词已加载" in out,
          "纯文本谱也解析歌词（用于选旋律轨）", out[:160])

    empty_lrc = os.path.join(tmp, "empty_lyrics.lrc")
    with open(empty_lrc, "w", encoding="utf-8") as f:
        f.write("[ti:没有时间戳]\n纯文本一行\n")
    rc, out, err = run(exe, smp, "--html", os.path.join(tmp, "lyr2.html"),
                       "--lyrics", empty_lrc)
    check(rc == 0 and "没有解析出任何歌词行" in err,
          "文件可读但解析不出歌词时给出警告（不再只有「0 行」）",
          (rc, out[-160:], err[-200:]))

    group("[85] v1.72.0 HTML 试听播放器（--player）：数据、高亮锚点、默认零回归")
    # 播放器是纯增量：不带开关时页面必须与旧版逐字节一致，带开关时
    # PLAY 数据里的音符数要与命令行报的「共提取 N 个音符」对齐。
    pl = os.path.join(tmp, "player.html")
    rc, out, err = run(exe, smp, "--html", pl, "--player")
    phtml = open(pl, encoding="utf-8").read() if (rc == 0 and os.path.exists(pl)) else ""
    check(rc == 0 and "id='playerbar'" in phtml and "<script>" in phtml,
          "--player 生成了播放器工具条与脚本", err[-200:])

    pm = re.search(r"var M2J_PLAY = (\{.*?\});", phtml, re.S)
    pdata = None
    if pm:
        try:
            pdata = json.loads(pm.group(1))
        except ValueError:
            pdata = None
    check(pdata is not None and isinstance(pdata.get("notes"), list),
          "内嵌播放数据是合法 JSON", (phtml[:0], (pm.group(1)[:120] if pm else "")))

    nm = re.search(r"共提取 (\d+) 个音符", out)
    want = int(nm.group(1)) if nm else -1
    got = len(pdata["notes"]) if pdata else -1
    check(want > 0 and got == want,
          "播放数据里的音符数与「共提取 N 个音符」一致", (want, got))

    anchors = len(re.findall(r"data-t='\d+'", phtml))
    check(anchors > 0 and anchors <= got,
          "每个音头都有高亮锚点 data-t（和弦并格后锚点数不多于音符数）",
          (anchors, got))

    check("data-t" in phtml and ".note.playing" in phtml,
          "页面带高亮样式与锚点", phtml.count("data-t"))

    plain = os.path.join(tmp, "plain.html")
    rc, _, _ = run(exe, smp, "--html", plain)
    pplain = open(plain, encoding="utf-8").read() if os.path.exists(plain) else ""
    check(rc == 0 and "<script" not in pplain and "data-t" not in pplain
          and "playerbar" not in pplain,
          "不带 --player 的页面不留任何播放器痕迹（零回归）")

    rc, _, err = run(exe, smp, "--player")
    check(rc == 0 and "只作用于 --html" in err,
          "--player 配纯文本输出时提示会被忽略", (rc, err[-160:]))

    group("[86] v1.73.0 播放器力度与点击定位：velocity 进数据、点谱面从该处起播")
    # note-on velocity 早就在解析层（演奏法判定要用），但以前只判重音、不送
    # 进播放层，于是重音和弱起听着一样响；这里锁死「每个音带自己的力度」。
    exp = os.path.join(FIXTURES, "expression.mid")
    ph2 = os.path.join(tmp, "player2.html")
    rc, out2, err = run(exe, exp, "--html", ph2, "--player")
    h2 = open(ph2, encoding="utf-8").read() if (rc == 0 and os.path.exists(ph2)) else ""
    m2 = re.search(r"var M2J_PLAY = (\{.*?\});", h2, re.S)
    d2 = None
    if m2:
        try:
            d2 = json.loads(m2.group(1))
        except ValueError:
            d2 = None
    check(rc == 0 and d2 is not None, "--player 在表情素材上渲染成功", err[-200:])
    notes2 = (d2 or {}).get("notes") or []
    check(notes2 and all(len(n) == 5 for n in notes2),
          "每个音都带第 5 位力度", [len(n) for n in notes2][:6])
    vels = [n[4] for n in notes2]
    check(vels and all(1 <= v <= 127 for v in vels),
          "力度都落在 1~127", (min(vels) if vels else None,
                              max(vels) if vels else None))
    check(vels and min(vels) < max(vels),
          "重音素材的力度不是一个常数（强弱真能听出来）",
          (min(vels) if vels else None, max(vels) if vels else None))
    check("document.addEventListener('click'" in h2
          and ".note[data-t]{cursor:pointer}" in h2
          and "点谱面上任一音符" in h2,
          "点击谱面任一音符可从该处起播（委托监听 + 手型光标 + 提示文案）")
    # 播放器只许「加数据与锚点」，谱面骨架（音符列数 / 小节数）必须与默认页一致。
    plain2 = os.path.join(tmp, "plain2.html")
    rc, _, _ = run(exe, exp, "--html", plain2)
    pp2 = open(plain2, encoding="utf-8").read() if os.path.exists(plain2) else ""
    check(rc == 0 and pp2.count("class='note") == h2.count("class='note")
          and pp2.count("class='measure") == h2.count("class='measure"),
          "带播放器不改变谱面骨架（音符列 / 小节数一致）",
          (pp2.count("class='note"), h2.count("class='note"),
           pp2.count("class='measure"), h2.count("class='measure")))

    group("[87] v1.74.0 每行小节数（--bars N）：排版可控、打印不撕行、越界报错")
    # 默认仍是「一行约 16 拍」自动折算；--bars 只改行边界，不改小节内容。
    preader = lambda: open(ph2, encoding="utf-8").read()
    rows_def = preader().count("<div class='row'>")
    bk = os.path.join(tmp, "bars2.html")
    rc, _, err = run(exe, exp, "--html", bk, "--bars", "2")
    bhtml = open(bk, encoding="utf-8").read() if (rc == 0 and os.path.exists(bk)) else ""
    check(rc == 0 and bhtml.count("<div class='row'>") > rows_def,
          "--bars 2 让行数变多（默认 %d 行）" % rows_def,
          (rc, bhtml.count("<div class='row'>")))
    check(bhtml.count("<span class='measure'>")
          == preader().count("<span class='measure'>"),
          "只改行边界，小节总数不变",
          (bhtml.count("<span class='measure'>"),
           preader().count("<span class='measure'>")))
    check(".row{break-inside:avoid" in bhtml
          and ".row{break-inside:avoid" not in preader(),
          "--bars 顺带加打印整行保护，默认页不加")
    rc, _, err = run(exe, exp, "--html", os.path.join(tmp, "x.html"), "--bars", "9")
    check(rc == 1 and "1~8" in err, "--bars 9 越界报错", (rc, err[-120:]))
    rc, _, err = run(exe, exp, "--html", os.path.join(tmp, "x.html"), "--bars", "0")
    check(rc == 1 and "1~8" in err, "--bars 0 越界报错", (rc, err[-120:]))
    rc, _, err = run(exe, exp, "--bars", "2")
    check(rc == 0 and "只作用于 --html" in err,
          "--bars 配纯文本输出时提示会被忽略", (rc, err[-160:]))

    group("[88] v1.76.0 六降号（Gb 大调）：页眉与 <fifths> 不再翻成升号侧")
    # 六降(-6) 与六升(+6) 是同一个音级，音级查表只会挑升号侧，于是文件里
    # 明写 -6 的曲子被印成 1=F#。这条链路要「文件说什么就印什么」。
    gb_mid = os.path.join(tmp, "flat6.mid")

    def _vlq(n):
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.insert(0, (n & 0x7F) | 0x80)
            n >>= 7
        return bytes(out)

    _trk = b""
    _trk += _vlq(0) + b"\xff\x59\x02" + struct.pack("bB", -6, 0)   # Gb 大调
    _trk += _vlq(0) + b"\xff\x58\x04" + bytes([4, 2, 24, 8])
    _trk += _vlq(0) + b"\xff\x51\x03" + bytes([0x07, 0xA1, 0x20])
    for _i, _p in enumerate((66, 68, 70, 71) * 4):
        _trk += _vlq(0 if _i == 0 else 480) + bytes([0x90, _p, 96])
        _trk += _vlq(480) + bytes([0x80, _p, 0])
    _trk += _vlq(0) + b"\xff\x2f\x00"
    with open(gb_mid, "wb") as _f:
        _f.write(b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480))
        _f.write(b"MTrk" + struct.pack(">I", len(_trk)) + _trk)

    gb_xml = os.path.join(tmp, "flat6.xml")
    rc, out, err = run(exe, gb_mid, "--musicxml", gb_xml)
    xml = open(gb_xml, encoding="utf-8").read() if (rc == 0 and os.path.exists(gb_xml)) else ""
    check(rc == 0 and "1=Gb 大调" in out,
          "MIDI 调号 -6 的页眉写 1=Gb（不是 1=F#）", (rc, out[:200], err[-120:]))
    check("<fifths>-6</fifths>" in xml, "MusicXML 写 <fifths>-6</fifths>")
    check("<fifths>6</fifths>" not in xml, "不再出现六个升号的 <fifths>6</fifths>")

    rc, out, _ = run(exe, gb_mid, "--key", "Gb")
    check(rc == 0 and "1=Gb 大调" in out,
          "--key Gb 保留用户写明的降号侧", out[:200])
    rc, out, _ = run(exe, gb_mid, "--key", "F#")
    check(rc == 0 and "1=F# 大调" in out, "--key F# 仍走升号侧", out[:200])

    rc, out, _ = run(exe, gb_mid, "--transpose", "12", "--musicxml", gb_xml)
    xml = open(gb_xml, encoding="utf-8").read() if rc == 0 else ""
    check("<fifths>-6</fifths>" in xml and "1=Gb" in out,
          "Gb 移一个八度仍是 Gb（-6），不翻成 F#", (out[:160], xml[:0]))
    rc, out, _ = run(exe, gb_mid, "--transpose", "2", "--musicxml", gb_xml)
    xml = open(gb_xml, encoding="utf-8").read() if rc == 0 else ""
    check("1=Ab" in out and "<fifths>-4</fifths>" in xml,
          "Gb 升两个半音落到 Ab（-4）", (out[:160], xml[:0]))

    gb_html = os.path.join(tmp, "flat6.html")
    rc, _, _ = run(exe, gb_mid, "--html", gb_html)
    h = open(gb_html, encoding="utf-8").read() if (rc == 0 and os.path.exists(gb_html)) else ""
    check("1=Gb" in h, "HTML 页眉同样写 1=Gb")

    group("[89] v1.77.0 文本谱小节号（--bar-numbers）：行首前缀、口径同 HTML")
    # 文本谱每小节一行、小节之间是 ` |`，长曲子打印出来很难报位置。这个开关
    # 给每行行首加 `[N] `；口径必须与 HTML 的 .barno 完全一致，否则同一份谱
    # 在两端说的「第几小节」会差一。
    nb_mid = os.path.join(tmp, "nb12.mid")
    _t2 = b""
    _t2 += _vlq(0) + b"\xff\x58\x04" + bytes([4, 2, 24, 8])
    for _i in range(12):
        _t2 += _vlq(0 if _i == 0 else 480) + bytes([0x90, 60, 96])
        _t2 += _vlq(480) + bytes([0x80, 60, 0])
    _t2 += _vlq(0) + b"\xff\x2f\x00"
    with open(nb_mid, "wb") as _f:
        _f.write(b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480))
        _f.write(b"MTrk" + struct.pack(">I", len(_t2)) + _t2)

    rc, plain, _ = run(exe, nb_mid)
    check(rc == 0 and "[2] " not in plain,
          "默认不标小节号（文本谱零回归）", plain[-200:])
    rc, num, _ = run(exe, nb_mid, "--bar-numbers")
    check("[2] " in num and "[3] " in num,
          "开启后从第 2 小节起逐行标号", num[-240:])
    check("[1] " not in num,
          "第 1 小节省号（与 HTML 的 .barno 同一口径）", num[-240:])
    check(num.count(" |\n") == plain.count(" |\n")
          and num.count("\n") == plain.count("\n"),
          "只加行首前缀，行数与小节线数一个不变",
          (num.count(" |\n"), plain.count(" |\n")))

    # 弱起：弱起小节不编号，第一个完整小节才是 [1]
    pk_mid = os.path.join(FIXTURES, "pickup.mid")
    rc, pkout, _ = run(exe, pk_mid, "--bar-numbers")
    first = [ln for ln in pkout.splitlines() if ln.endswith(" |")][:2]
    # 首行可能还有和弦标记（[G]），所以判的是「有没有 [数字] 前缀」。
    check(rc == 0 and len(first) == 2
          and re.match(r"^\[\d+\] ", first[0]) is None
          and first[1].startswith("[1] "),
          "弱起小节不编号，第一个完整小节标 [1]", first)

    # 与 HTML 对照：两边第一处小节号必须是同一个数字
    nb_html = os.path.join(tmp, "nb12.html")
    run(exe, nb_mid, "--html", nb_html)
    hh = open(nb_html, encoding="utf-8").read() if os.path.exists(nb_html) else ""
    m = re.search(r"<span class='barno'>(\d+)</span>", hh)
    check(m is not None and ("[%s] " % m.group(1)) in num,
          "文本谱与 HTML 的第一处小节号相同（%s）" % (m.group(1) if m else "缺"))

    group("[90] v1.77.0 未知参数不再吞掉后面的合法参数")
    # 旧实现遇到未知参数一律 ++i，于是 `--foo --html o.html` 会连 --html 一起
    # 跳过：打了警告，HTML 却静默不生成——比不警告还难查。现在只在下一个词
    # 「不像参数」（不以 - 开头）时才当它取值跳过。
    unk_html = os.path.join(tmp, "unk.html")
    if os.path.exists(unk_html):
        os.remove(unk_html)
    rc, _, err = run(exe, exp, "--foo", "--html", unk_html)
    check(rc == 0 and "未知参数 --foo" in err,
          "未知参数仍然报警告", (rc, err[:160]))
    check(os.path.exists(unk_html),
          "紧跟其后的 --html 没有被吞掉（文件已生成）",
          os.listdir(tmp)[:6])

    rc, out, err = run(exe, exp, "--foo", "4")
    check(rc == 0 and "未知参数 --foo" in err and "共提取" in out,
          "未知参数的取值仍被跳过，不会当成输入文件",
          (rc, err[:160], out[:80]))

    group("[91] v1.78.0 打印配色：小节号与页脚在白纸上不再是隐形灰")
    # 打印媒体的颜色是按屏幕配色调的：小节号 #ddd、页脚 #bbb，在白纸上的
    # 对比度不到 1.5:1，等于印不出来。判据不是「写了哪个色号」，而是
    # 「打印块里所有文字色的亮度都足够深」。
    pr_html = os.path.join(tmp, "printcolor.html")
    run(exe, exp, "--html", pr_html)
    ph = open(pr_html, encoding="utf-8").read() if os.path.exists(pr_html) else ""
    m = re.search(r"@media print\{(.*?)\n\}", ph, re.S)
    blk = m.group(1) if m else ""

    def _lum(h):
        h = h if len(h) == 6 else "".join(ch * 2 for ch in h)
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        return 0.299 * r + 0.587 * g + 0.114 * b

    check(m is not None, "存在 @media print 块", ph[-200:])
    check(".barno{color:#777}" in blk,
          "打印时小节号压到深灰 #777", blk[:240])
    check(".footer{color:#888}" in blk,
          "打印时页脚压到 #888（原来是 #bbb）", blk[:240])
    cols = re.findall(r"color:#([0-9a-fA-F]{3,6})", blk)
    check(bool(cols) and all(_lum(c) < 0xA0 for c in cols),
          "打印块内所有文字色亮度 < 0xA0（白纸上读得出）",
          [(c, round(_lum(c))) for c in cols])
    check(".barno{font-size:10px;color:#c9c9c9" in ph,
          "屏幕上的小节号配色保持不变（只改打印档位）")

    group("[92] v1.79.0 段落名截断落在 UTF-8 字符边界（三端都不许有非法字节）")
    # utf8_marker.mid 里有三个 0x06 段落名：19 字中文（57B）、50 字中文（150B）、
    # 45 个 ASCII。旧版按字节 substr(0, 40) 切，40 不是 3 的倍数，最后一个汉字
    # 被劈成半截——孤立的续字节让文本谱 / HTML / MusicXML 全是非法 UTF-8，
    # MuseScore 拿到 XML 直接拒绝打开整份谱。
    import xml.etree.ElementTree as ET

    um = os.path.join(FIXTURES, "utf8_marker.mid")
    cn19 = "副歌第一段从这里开始进入主歌的过渡段落"
    cn40 = "超长中文段落名称" * 5                      # 40 字 = 120 字节
    cn50 = cn40 + ("超长中文段落名称" * 5)[:10]        # 50 字，与素材一致
    cn41 = cn50[:41]
    ascii40 = "ABCDEFGHIJ" * 4
    ascii45 = ascii40 + "ABCDE"
    check(len(cn19.encode("utf-8")) == 57 and len(cn50) == 50 and
          len(ascii45) == 45, "素材口径：19 字 / 50 字 / 45 个 ASCII")

    ut = os.path.join(tmp, "utf8.txt")
    uh = os.path.join(tmp, "utf8.html")
    ux = os.path.join(tmp, "utf8.xml")
    check(run(exe, um, "--output", ut)[0] == 0, "导出文本谱")
    check(run(exe, um, "--html", uh)[0] == 0, "导出 HTML")
    check(run(exe, um, "--musicxml", ux)[0] == 0, "导出 MusicXML")
    for path, tag in ((ut, "文本谱"), (uh, "HTML"), (ux, "MusicXML")):
        blob = open(path, "rb").read()
        why = ""
        try:
            blob.decode("utf-8")
        except UnicodeDecodeError as e:
            why = "%s @%d" % (e.reason, e.start)
        check(not why, f"{tag} 是合法 UTF-8", why)
        check("\ufffd" not in blob.decode("utf-8", "replace"),
              f"{tag} 里没有替换字符 U+FFFD", path)

    # 用 errors="replace" 读：旧版这里本来就是非法字节，严格解码会在中途抛
    # UnicodeDecodeError，把后面几条断言全带走，失败清单反而不完整。
    jp = open(ut, encoding="utf-8", errors="replace").read()
    xm = open(ux, encoding="utf-8", errors="replace").read()
    check(cn19 in jp and cn19 in xm,
          "19 字中文段落名一个字都不少（旧版只剩 13 字 + 半个字）")
    check(cn40 in jp and cn41 not in jp,
          "50 字中文名截到 40 个字符，不是 40 字节")
    check(ascii40 in jp and ascii45 not in jp,
          "45 个 ASCII 字符同样截到 40 个字符")
    try:
        ET.parse(ux)
        check(True, "MusicXML 能被严格解析")
    except ET.ParseError as e:
        check(False, "MusicXML 能被严格解析", str(e))

    group("[93] v1.80.0 旧编码 MIDI：GBK / Shift-JIS 不再让 MusicXML 变成非法 UTF-8")
    # SMF 的文本 meta 是裸字节且没有编码声明。老中文 MIDI 用 GBK、老日文用
    # Shift-JIS、欧美用 CP1252；旧版原样输出，XML 解析器在第一个非法字节就
    # 报错，MuseScore 拒绝打开整份谱。三份素材内容同源，只差文本编码。
    import xml.etree.ElementTree as ET

    def _vlq2(n):
        out = bytearray([n & 0x7F]); n >>= 7
        while n:
            out.append((n & 0x7F) | 0x80); n >>= 7
        return bytes(reversed(out))

    def _meta(kind, raw):
        return b"\xFF" + bytes([kind]) + _vlq2(len(raw)) + raw

    def _smf_with_name(name_bytes):
        evs = [(0, _meta(0x03, name_bytes)), (0, b"\xC0\x00"),
               (0, b"\x90\x3C\x50"), (470, b"\x80\x3C\x40")]
        body = bytearray(); last = 0
        for tick, raw in evs:
            body += _vlq2(tick - last) + raw
            last = tick
        body += _vlq2(0) + _meta(0x2F, b"")
        return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) +
                b"MTrk" + struct.pack(">I", len(body)) + bytes(body))

    legacy = {}
    for stem in ("legacy_gbk", "legacy_sjis", "legacy_utf8"):
        mid = os.path.join(FIXTURES, stem + ".mid")
        for ext, flag in (("txt", "--output"), ("html", "--html"),
                          ("xml", "--musicxml")):
            p = os.path.join(tmp, stem + "." + ext)
            rc, _, err = run(exe, mid, flag, p)
            legacy[(stem, ext)] = p
            check(rc == 0, f"{stem} 导出 {ext} 成功", err[-160:])

    for stem in ("legacy_gbk", "legacy_sjis", "legacy_utf8"):
        for ext in ("txt", "html", "xml"):
            p = legacy[(stem, ext)]
            blob = open(p, "rb").read() if os.path.exists(p) else b""
            why = ""
            try:
                blob.decode("utf-8")
            except UnicodeDecodeError as e:
                why = "%s @%d" % (e.reason, e.start)
            check(bool(blob) and not why, f"{stem}.{ext} 是合法 UTF-8", why)
            check("\ufffd" not in blob.decode("utf-8", "replace"),
                  f"{stem}.{ext} 没有替换字符 U+FFFD")
        try:
            ET.parse(legacy[(stem, "xml")])
            check(True, f"{stem} 的 MusicXML 能被严格解析")
        except Exception as e:
            check(False, f"{stem} 的 MusicXML 能被严格解析", str(e))

    def _rd(key):
        return open(legacy[key], "rb").read()

    gx = _rd(("legacy_gbk", "xml")).decode("utf-8", "replace")
    sx = _rd(("legacy_sjis", "xml")).decode("utf-8", "replace")
    g_lyric = "".join(re.findall(r"<text>([^<]*)</text>", gx))
    s_lyric = "".join(re.findall(r"<text>([^<]*)</text>", sx))
    check("副歌段落" in gx and "主旋律 钢琴" in gx,
          "GBK 轨名与段落名都解成中文", gx[:160])
    # 「水」= CB AE、「平」= C6 BD 恰好也是合法的 2 字节 UTF-8：逐条探测
    # 会把它们当 U+02EE / U+01BD，只有整份文件一次判定才能解对。
    check(g_lyric == "春江潮水连海平春",
          "GBK 歌词逐字解码，含 CB AE「水」这个陷阱字", g_lyric)
    check("サビ段落" in sx and "ピアノ" in sx and "の" in s_lyric,
          "Shift-JIS 段落名 / 假名轨名 / 平假名歌词都解成日文", s_lyric)
    check(_rd(("legacy_gbk", "txt")) == _rd(("legacy_utf8", "txt")) and
          _rd(("legacy_gbk", "xml")) == _rd(("legacy_utf8", "xml")),
          "GBK 与同源 UTF-8 素材的文本谱 / MusicXML 逐字节一致")
    _gh = _rd(("legacy_gbk", "html")).decode("utf-8", "replace")
    _uh = _rd(("legacy_utf8", "html")).decode("utf-8", "replace")
    _norm = lambda s: s.replace("legacy_gbk", "X").replace("legacy_utf8", "X")
    check(_gh and _norm(_gh) == _norm(_uh),
          "HTML 除标题里的文件名外也逐字节一致")

    # 外部 --lyrics 走同一条归一化：老 LRC 常见 GBK
    lrc_text = "[00:00.00]春江潮水连海平\n[00:02.00]海上明月共潮生\n"
    for enc, tag in (("gbk", "gbklrc"), ("utf-8", "utf8lrc")):
        with open(os.path.join(tmp, tag + ".lrc"), "wb") as f:
            f.write(lrc_text.encode(enc))
    lx = {}
    for tag in ("gbklrc", "utf8lrc"):
        p = os.path.join(tmp, tag + ".xml")
        rc, _, err = run(exe, os.path.join(FIXTURES, "sample.mid"),
                         "--lyrics", os.path.join(tmp, tag + ".lrc"),
                         "--musicxml", p)
        check(rc == 0, f"{tag} 导出带外部歌词的 MusicXML 成功", err[-160:])
        lx[tag] = open(p, "rb").read() if os.path.exists(p) else b""
    check(bool(lx["gbklrc"]) and lx["gbklrc"] == lx["utf8lrc"],
          "GBK LRC 与 UTF-8 LRC 产出的 MusicXML 逐字节一致")

    # 第三分支：CP1252 / Latin-1 短串不猜 CJK，逐字节保真折叠
    cp_mid = os.path.join(tmp, "cp1252.mid")
    with open(cp_mid, "wb") as f:
        f.write(_smf_with_name(b"it\x92s Piano"))
    cp_xml = os.path.join(tmp, "cp1252.xml")
    rc, _, err = run(exe, cp_mid, "--musicxml", cp_xml)
    cp_blob = open(cp_xml, "rb").read() if os.path.exists(cp_xml) else b""
    cp_ok = True
    try:
        cp_blob.decode("utf-8")
    except UnicodeDecodeError:
        cp_ok = False
    check(rc == 0 and cp_ok and "\u2019" in cp_blob.decode("utf-8", "replace"),
          "Windows-1252 弯引号折叠成 U+2019（没有被误猜成 CJK 汉字）", err[-160:])

    group("[94] v1.81.0 CLI 参数校验：静默吞并一律改报错 + 拼错给建议")
    # 老实现把任何不以 "--" 开头的词都当输入文件，且后面的覆盖前面的：
    # -x / -q 被当成文件名（报「无法读取 MIDI」把参数拼错伪装成文件缺失）；
    # a.mid b.mid 只转后者；带值选项缺值时静默忽略，最糟的是
    # `--output --html o.html` 会把谱写进一个名叫 "--html" 的文件。
    rc, _, err = run(exe, "-x")
    check(rc == 1 and "未知参数 -x" in err and "无法读取" not in err,
          "未知短参数报「未知参数」而不是「找不到 MIDI 文件」", (rc, err[:160]))
    rc, _, err = run(exe, mid, "-q")
    check(rc == 1 and "未知参数 -q" in err,
          "短参数不再覆盖前面已给的合法输入文件", (rc, err[:160]))
    rc, _, err = run(exe, mid, mid)
    check(rc == 1 and "只能指定一个输入文件" in err,
          "两个输入文件明确报错，不再静默只转后一个", (rc, err[:160]))

    # 带值选项缺值：命令行末尾。
    for opt in ("--html", "--musicxml", "--output", "--key", "--gong",
                "--track", "--transpose", "--lyrics", "--pickup", "--bars",
                "--soft-pedal-scale"):
        rc, _, err = run(exe, mid, opt)
        check(rc == 1 and (opt + " 需要一个值") in err,
              "%s 缺值明确报错" % opt, (rc, err[:160]))
    # 值被下一个选项顶替：更隐蔽，旧版 rc=0 还把谱写到怪文件里。
    weird = os.path.join(tmp, "--html")
    # CI 传进来的 exe 是相对路径 build/midi2jianpu，而这里必须换到 tmp 里
    # 才能检查「有没有生成名为 --html 的文件」；不转绝对路径会 FileNotFoundError。
    # 本地默认用绝对路径，这个坑只在 CI 上冒出来。
    p94 = subprocess.run([os.path.abspath(exe), "--output", "--html", "o.html", mid],
                         cwd=tmp, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=120)
    check(p94.returncode == 1 and "--output 需要一个值" in (p94.stderr or "")
          and not os.path.exists(weird),
          "--output 的值被 --html 顶替时报错，且不再生成名为 --html 的文件",
          (p94.returncode, (p94.stderr or "")[:160]))
    rc, _, err = run(exe, mid, "--bars", "--html", "x.html")
    check(rc == 1 and "--bars 需要一个值" in err,
          "带值选项后面紧跟另一个选项时报错", (rc, err[:160]))
    rc, _, err = run(exe, "--key", "--transpose", "2", mid)
    check(rc == 1 and "--key 需要一个值" in err and "无法识别" not in err,
          "--key 的值被 --transpose 顶替时不再降级成自动识别", (rc, err[:160]))

    # 合法负数值不能被误判成选项（--transpose -2 是冒烟 [73] 的既有用法）。
    rc, out, err = run(exe, mid, "--transpose", "-2")
    check(rc == 0 and "移调: -2" in out,
          "负数合法取值仍可用，没有误判成「缺值」", (rc, err[:160]))
    rc, _, err = run(exe, mid, "--track", "-1")
    check(rc == 1 and "非负整数" in err,
          "--track -1 仍走原有的越界报错", (rc, err[:160]))
    rc, _, err = run(exe, mid, "--bars", "9")
    check(rc == 1 and "1~8" in err,
          "--bars 9 仍走原有的范围报错", (rc, err[:160]))

    # 新设想：拼错长选项给最接近的建议；v1.77 的「只警告不吞参」口径不变。
    rc, _, err = run(exe, mid, "--bar-number")
    check(rc == 0 and "--bar-numbers" in err and "是否想用" in err,
          "拼错 --bar-numbers 时给出最接近的合法选项", (rc, err[:160]))
    rc, _, err = run(exe, mid, "--musixml")
    check(rc == 0 and "--musicxml" in err,
          "拼错 --musicxml 时给出建议", (rc, err[:160]))
    rc, _, err = run(exe, mid, "--foo")
    check(rc == 0 and "未知参数 --foo" in err and "是否想用" not in err,
          "离所有选项都很远的 --foo 不乱给建议", (rc, err[:160]))
    unk94 = os.path.join(tmp, "v181_unk.html")
    rc, _, err = run(exe, mid, "--foo", "--html", unk94)
    check(rc == 0 and "未知参数 --foo" in err and os.path.exists(unk94),
          "v1.77 口径保持：未知长参数只警告，后面的 --html 仍生效",
          (rc, err[:160]))

    group("[95] v1.82.0 输出文件：写不进去不再假成功，也不许覆盖源 MIDI")
    import shutil

    # 旧版三端都用 ofstream 直接 <<，目录不存在 / 路径是目录 / 磁盘满时
    # 照样打印「已写入」并 rc=0；更糟的是 --output 指到输入 .mid 上会把
    # 原始文件覆盖成文本谱，用户拿不回源文件。
    dead = os.path.join(tmp, "v182_no_dir", "out")
    for opt, label, suffix in (("--output", "文本简谱", ".txt"),
                               ("--html", "HTML 谱面", ".html"),
                               ("--musicxml", "MusicXML", ".xml")):
        target = dead + suffix
        rc, out, err = run(exe, mid, opt, target)
        check(rc == 1 and "无法打开输出文件" in err and label in err
              and "已写入" not in out and not os.path.exists(target),
              "%s 目标目录不存在时明确报错，不再假报成功" % opt,
              (rc, err[:160]))

    as_dir = os.path.join(tmp, "v182_is_dir")
    os.makedirs(as_dir, exist_ok=True)
    rc, out, err = run(exe, mid, "--html", as_dir)
    check(rc == 1 and "无法打开输出文件" in err and "已写入" not in out,
          "--html 指向一个目录时明确报错", (rc, err[:160]))

    # 覆盖源文件：拿一份复制件当输入，输出指回同一个路径。
    src = os.path.join(tmp, "v182_source.mid")
    shutil.copyfile(mid, src)
    before = open(src, "rb").read()
    rc, out, err = run(exe, src, "--output", src)
    after = open(src, "rb").read()
    check(rc == 1 and "覆盖源文件" in err and before == after
          and "已写入" not in out,
          "--output 与输入 .mid 同路径时拒绝，源文件字节不变", (rc, err[:160]))
    dotted = os.path.join(os.path.dirname(src), ".", os.path.basename(src))
    rc, _, err = run(exe, src, "--musicxml", dotted)
    check(rc == 1 and "覆盖源文件" in err and open(src, "rb").read() == before,
          "带 ./ 的同一路径写法也能拦住", (rc, err[:160]))
    mixed = os.path.join(os.path.dirname(src), ".", "V182_SOURCE.MID")
    rc, _, err = run(exe, src, "--html", mixed)
    check(rc == 1 and "覆盖源文件" in err and open(src, "rb").read() == before,
          "反斜杠 / 大小写变体仍判为同一源文件", (rc, err[:160]))

    # 三端互相撞路径：旧版后写的把先写的盖掉，两次都打印「已写入」。
    for a, b in (("--output", "--html"), ("--output", "--musicxml"),
                 ("--html", "--musicxml")):
        same = os.path.join(tmp, "v182_same.out")
        if os.path.exists(same):
            os.remove(same)
        rc, out, err = run(exe, mid, a, same, b, same)
        check(rc == 1 and "指向同一文件" in err and "已写入" not in out
              and not os.path.exists(same),
              "%s 与 %s 同路径时拒绝，且不再生成半成品" % (a, b),
              (rc, err[:160]))
    same2 = os.path.join(tmp, "v182_same2.out")
    rc, _, err = run(exe, mid, "--output", same2,
                     "--html", same2 + "/../" + os.path.basename(same2))
    check(rc == 1 and "指向同一文件" in err,
          "带 .. 绕回同一路径仍判为撞车", (rc, err[:160]))

    rc, out, err = run(exe, mid, "--output", "")
    check(rc == 1 and "--output 需要一个值" in err and "已写入" not in out,
          "--output 空字符串明确报错，不再静默什么都不做", (rc, err[:160]))

    # 一个不可写 + 一个可写：fail-fast，不能只写一半还报成功。
    good = os.path.join(tmp, "v182_good.html")
    if os.path.exists(good):
        os.remove(good)
    rc, out, err = run(exe, mid, "--output", dead + ".txt", "--html", good)
    check(rc == 1 and out.count("已写入") == 0 and not os.path.exists(good),
          "一个输出失败时整体 rc=1，不再留下写了一半的结果", (rc, err[:160]))

    # 对照组：正常路径必须和旧版一样能同时产出三份文件。
    ok = [os.path.join(tmp, "v182_ok." + x) for x in ("txt", "html", "xml")]
    for f in ok:
        if os.path.exists(f):
            os.remove(f)
    rc, out, err = run(exe, mid, "--output", ok[0], "--html", ok[1],
                       "--musicxml", ok[2])
    check(rc == 0 and out.count("已写入") == 3
          and all(os.path.isfile(f) and os.path.getsize(f) > 0 for f in ok),
          "三个不同路径正常写入，行为与旧版一致", (rc, err[:160]))
    txt_bytes = open(ok[0], "rb").read()
    check((b"\n" in txt_bytes[:8] or b"\r\n" in txt_bytes[:8])
          and b"midi2jianpu" in open(ok[1], "rb").read()
          and b"<score-partwise" in open(ok[2], "rb").read(),
          "三份文件内容仍是文本谱 / HTML / MusicXML")

    group("[96] v1.83.0 输入校验收口：调名不再吞尾部、冲突开关与非有限浮点")
    # A. 旧版只取头 1~2 个字符，尾部垃圾一概吞掉：--key Cmaj7 会印出
    #    「1=Eb (C小调)」，用户写的其实是和弦名，谱面调性完全跑偏。
    for bad in ("Cfoo", "Amxxx", "Cmaj7", "C ", " C", "C#b", "Cmm", "H", "1"):
        rc, out, err = run(exe, mid, "--key", bad)
        check(rc == 1 and "--key" in err and "调名" in err,
              "--key %r 明确报错，不再被吞成某个合法调" % bad, (rc, err[:160]))
    rc, out, err = run(exe, mid, "--key", "Cmaj7")
    check("C小调" not in out and "1=Eb" not in out,
          "Cmaj7 不再曲解成 C 小调谱面", out[:120])

    # B. --gong 走同一个语法表，非法值旧版只打一行警告仍照常出谱。
    for bad in ("H", "Cfoo", "1", " C", "Cb"):
        rc, out, err = run(exe, mid, "--gong", bad)
        check(rc == 1 and "--gong" in err and "宫音" in err,
              "--gong %r 明确报错，不再降级成自动识别" % bad, (rc, err[:160]))
    rc, out, err = run(exe, mid, "--gong", "H")
    check("已改用自动识别" not in err,
          "非法宫音不再声称「已改用自动识别」", err[:160])

    # C. 两个「指定原调」的入口同时给：旧版 --gong 优先、--key 静默丢弃。
    for args in (("--key", "D", "--gong", "G"),
                 ("--gong", "G", "--key", "D")):
        rc, out, err = run(exe, mid, *args)
        check(rc == 1 and "不能同时使用" in err,
              "--key 与 --gong 冲突时明确报错（顺序无关）", (rc, err[:160]))
    rc, out, err = run(exe, mid, "--key", "D")
    check(rc == 0, "只给 --key 仍正常放行", (rc, err[:160]))
    rc, out, err = run(exe, mid, "--gong", "G")
    check(rc == 0, "只给 --gong 仍正常放行", (rc, err[:160]))

    # D. nan / inf 穿过 std::stod 的全串消费，NaN 又让所有范围比较为 false：
    #    --soft-pedal-scale nan 穿过 0~1 检查；--pickup nan 因 "nan >= 0"
    #    为 false 被当成「没指定」，用户给的弱起拍数无声消失。
    for bad in ("nan", "NaN", "inf", "-inf", "1e309"):
        rc, out, err = run(exe, mid, "--pickup", bad)
        check(rc == 1 and "--pickup 需要正数" in err,
              "--pickup %r 拒绝非有限值" % bad, (rc, err[:160]))
    for bad in ("nan", "NaN", "inf", "-inf", "1e309"):
        rc, out, err = run(exe, mid, "--soft-pedal-scale", bad)
        check(rc == 1 and "0~1 的系数" in err,
              "--soft-pedal-scale %r 拒绝非有限值" % bad, (rc, err[:160]))

    # E. 合法取值必须一个字节都不变（降号侧、小调、五声、移调、弱起、踏板）。
    rc, out, err = run(exe, mid, "--key", "Gb")
    check(rc == 0 and "1=Gb 大调" in out,
          "合法降号调 Gb 保留降号侧", (rc, out[:160]))
    rc, out, err = run(exe, mid, "--key", "F#")
    check(rc == 0 and "1=F# 大调" in out,
          "合法升号调 F# 仍走升号侧", (rc, out[:160]))
    rc, out, err = run(exe, mid, "--key", "am")
    check(rc == 0 and "小调" in out,
          "小写 a 小调写法仍可用", (rc, out[:160]))
    rc, out, err = run(exe, mid, "--gong", "F")
    check(rc == 0 and "五声调式" in out,
          "合法宫音 F 仍可用", (rc, out[:160]))
    rc, out, err = run(exe, mid, "--key", "C", "--transpose", "+2")
    check(rc == 0 and "移调: +2" in out,
          "--key C +2 组合不受影响", (rc, out[:160]))
    rc, out, err = run(exe, mid, "--pickup", "1")
    check(rc == 0, "合法 --pickup 1 仍可用", (rc, err[:160]))
    rc, out, err = run(exe, mid, "--soft-pedal-scale", "0.5")
    check(rc == 0, "合法软踏板系数 0.5 仍可用", (rc, err[:160]))

    group("[97] v1.84.0 GBK 扩展区生僻字：镕喆堃淼鑫 不再折叠成乱码")
    # 这五个字落在 GBK 常用区之外（镕 E9 46 / 喆 86 B4 / 堃 88 D2 / 淼 ED B5 /
    # 鑫 F6 CE），v1.83 及以前会整对折叠成 Latin-1 乱码。三端都必须解成正确
    # 的 UTF-8 且一个 U+FFFD 都不许有。
    gext = os.path.join(FIXTURES, "gbk_ext.mid")
    check(os.path.exists(gext), "gbk_ext.mid 素材存在", gext)
    rc, out, err = run(exe, gext)
    check(rc == 0, "文本谱退出码 0", err)
    for ch in ("镕", "喆", "堃", "淼", "鑫"):
        check(ch in out, "文本谱解出 %s" % ch, out[:200])
    check("\uFFFD" not in out, "文本谱无 U+FFFD", out[:200])
    check("镕喆堃淼鑫五声" in out, "段落名里的生僻字一并解对", out[:300])
    html = os.path.join(tmp, "gbk_ext.html")
    rc, _, err = run(exe, gext, "--html", html)
    check(rc == 0 and os.path.exists(html), "HTML 退出码 0 且生成文件", err)
    htm = open(html, encoding="utf-8").read()
    for ch in ("镕", "喆", "堃", "淼", "鑫"):
        check(ch in htm, "HTML 解出 %s" % ch, htm[:200])
    check("\uFFFD" not in htm, "HTML 无 U+FFFD", htm[:200])
    xml = os.path.join(tmp, "gbk_ext.xml")
    rc, _, err = run(exe, gext, "--musicxml", xml)
    check(rc == 0 and os.path.exists(xml), "MusicXML 退出码 0 且生成文件", err)
    xm = open(xml, encoding="utf-8").read()
    for ch in ("镕", "喆", "堃", "淼", "鑫"):
        check(ch in xm, "MusicXML 解出 %s" % ch, xm[:200])
    check("\uFFFD" not in xm, "MusicXML 无 U+FFFD", xm[:200])

    group("[98] v1.85.0 时间轴跨度保护：坏 delta-time 不再卡死 HTML 生成")
    # 一条 delta=3000 万 tick 的坏跳变把 note-on 拉到 15625 小节之外。旧版
    # 按小节切分 / 补空小节是 O(小节数)，HTML 会膨胀到数 MB 甚至卡死；新版
    # 在解析末尾按 512 小节截断，幽灵音丢弃、页眉提示，剩余正常音照常出谱。
    hmid = os.path.join(FIXTURES, "huge_delta.mid")
    check(os.path.exists(hmid), "huge_delta.mid 素材存在", hmid)
    rc, out, err = run(exe, hmid)
    check(rc == 0, "文本谱退出码 0（不崩、不卡死）", err)
    # v1.203 起按实测跨度分档：15626 小节是「长曲」，不再一口咬定文件损坏。
    # v1.205 起跨度带零头时报到 0.1 小节，这份素材恰是 15626.3。
    check("曲长超出谱面上限 512 小节" in out and "源文件约 15626.3 小节" in out,
          "页眉按实测跨度报长曲", out[:300])
    check("共提取 4 个音符" in out, "越界幽灵音被丢弃，只剩 4 个正常音", out[:300])
    hhtml = os.path.join(tmp, "huge_delta.html")
    rc, _, err = run(exe, hmid, "--html", hhtml)
    check(rc == 0 and os.path.exists(hhtml), "HTML 退出码 0 且生成文件", err)
    hsz = os.path.getsize(hhtml)
    check(hsz < 1024 * 1024, "HTML 体积有界（< 1MB），实际 %d 字节" % hsz)
    htm = open(hhtml, encoding="utf-8").read()
    check("曲长超出谱面上限 512 小节" in htm, "HTML 页眉同样按实测跨度报长曲", htm[:300])
    check(htm.count("class='measure'") < 100,
          "HTML 小节数有界，实际 %d" % htm.count("class='measure'"))
    hxml = os.path.join(tmp, "huge_delta.xml")
    rc, _, err = run(exe, hmid, "--musicxml", hxml)
    check(rc == 0 and os.path.exists(hxml), "MusicXML 退出码 0 且生成文件", err)
    check(os.path.getsize(hxml) < 1024 * 1024, "MusicXML 体积有界（< 1MB）")

    group("[99] v1.86.0 越界点事件截断：1 小节的谱不再谎报变拍号 / 变速 / 转调")
    # v1.85 的 boundTimeline() 只夹 notes。这份素材的 4 个音符全在界内，
    # 但一条坏 delta 把 marker / 歌词 / CC11 / 0x51 / 0x58 / 0x59 / 0xE0 /
    # RPN / 0xC0 推到 3000 万 tick，旧版于是把「1 小节 4 个音」写成
    # 「4/4 → 3/4(第11小节)」「♩=120 → 256」「1=C → 1=D」「·小提琴」。
    # 新版按同一道 512 小节闸把 10 张点事件表一并丢弃并如实提示。
    smid = os.path.join(FIXTURES, "stray_events.mid")
    check(os.path.exists(smid), "stray_events.mid 素材存在", smid)
    rc, out, err = run(exe, smid)
    check(rc == 0, "文本谱退出码 0（不崩、不卡死）", err)
    check("共提取 4 个音符" in out, "4 个正常音一个不少", out[:300])
    check("曲长超出谱面上限 512 小节" in out and "已丢弃" in out,
          "页眉如实提示已丢弃越界事件（长曲口径）", out[:300])
    check("拍号=4/4)" in out, "拍号摘要回到 4/4", out[:300])
    for lie in ("→ 3/4", "→ 256", "→ 1=D", "小提琴", "段落 2", "力度 1"):
        check(lie not in out, "页眉不再谎报 %s" % lie, out[:300])
    check("弯音范围： 半音" not in out, "不打印空值的弯音范围诊断行", out[:300])

    shtml = os.path.join(tmp, "stray_events.html")
    rc, _, err = run(exe, smid, "--html", shtml)
    check(rc == 0 and os.path.exists(shtml), "HTML 退出码 0 且生成文件", err)
    shsz = os.path.getsize(shtml)
    check(shsz < 1024 * 1024, "HTML 体积有界（< 1MB），实际 %d 字节" % shsz)
    htm = open(shtml, encoding="utf-8").read()
    check("已丢弃" in htm, "HTML 页眉同样提示已丢弃越界事件", htm[:300])
    check("→ 3/4" not in htm and "小提琴" not in htm,
          "HTML 页眉也不再谎报变拍号 / 乐器名", htm[:300])
    check(htm.count("class='measure'") < 100,
          "HTML 小节数有界，实际 %d" % htm.count("class='measure'"))

    phtml = os.path.join(tmp, "stray_events_player.html")
    rc, _, err = run(exe, smid, "--player", "--html", phtml)
    check(rc == 0 and os.path.exists(phtml), "播放器 HTML 退出码 0", err)
    phtm = open(phtml, encoding="utf-8").read()
    check('"tempo":[[0,500000]]' in phtm,
          "播放器 tempo 表只剩界内的 120BPM", phtm[-500:])
    check("30000000" not in phtm, "播放器数据不混入巨额 tick", phtm[-500:])

    sxml = os.path.join(tmp, "stray_events.xml")
    rc, _, err = run(exe, smid, "--musicxml", sxml)
    check(rc == 0 and os.path.exists(sxml), "MusicXML 退出码 0 且生成文件", err)
    check(os.path.getsize(sxml) < 1024 * 1024, "MusicXML 体积有界（< 1MB）")

    stxt = os.path.join(tmp, "stray_events.txt")
    rc, _, err = run(exe, smid, "--output", stxt)
    check(rc == 0 and os.path.exists(stxt), "--output 退出码 0 且生成文件", err)
    stm = open(stxt, encoding="utf-8").read()
    check("→ 3/4" not in stm and "小提琴" not in stm,
          "写出的文本谱同样没有谎报", stm[:300])

    group("[100] v1.87.0 解析期事件过闸：越界抬踏板不再把 1 小节补成幽灵长音")
    # v1.86 的 dropStrayEvents() 只看得见 out 里的事件表。踏板 / CC7 /
    # SysEx 鼓模式 / Bank / FF21 在解析循环里就被消费掉，只留下一个 int
    # 计数器或 parseBuffer 的局部 vector。越界的「抬踏板」会和界内的
    # 「踩下」配出横跨全曲的区间，旧版 HTML 铺 256 个空小节（615 KB），
    # 页眉还谎报「已截断 4 个越界音符」「弱起 3 拍」与 4 行幽灵诊断。
    pmid = os.path.join(FIXTURES, "stray_pedal.mid")
    dmid = os.path.join(FIXTURES, "stray_diag.mid")
    check(os.path.exists(pmid), "stray_pedal.mid 素材存在", pmid)
    check(os.path.exists(dmid), "stray_diag.mid 素材存在", dmid)

    rc, out, err = run(exe, pmid)
    check(rc == 0, "踏板素材退出码 0（不崩、不卡死）", err)
    check("共提取 4 个音符" in out, "4 个正常音一个不少", out[:300])
    check("曲长超出谱面上限 512 小节" in out and "已丢弃" in out,
          "页眉如实提示已丢弃越界事件（长曲口径）", out[:300])
    check("已截断" not in out and "弱起 3 拍" not in out,
          "不再把音符夹成幽灵长音、也不再谎报弱起", out[:300])
    check("1 个踏板事件" in out, "踏板诊断只报界内那一次踩下", out[:300])

    vhtml = os.path.join(tmp, "stray_pedal.html")
    rc, _, err = run(exe, pmid, "--html", vhtml)
    check(rc == 0 and os.path.exists(vhtml), "踏板 HTML 退出码 0 且生成文件", err)
    vsz = os.path.getsize(vhtml)
    check(vsz < 30000, "踏板 HTML 体积有界（< 30KB），实际 %d 字节" % vsz)
    vhtm = open(vhtml, encoding="utf-8").read()
    check(vhtm.count("class='measure'") < 10,
          "踏板 HTML 小节数有界，实际 %d" % vhtm.count("class='measure'"))
    check("已丢弃" in vhtm, "踏板 HTML 页眉同样提示已丢弃越界事件", vhtm[:300])

    rc, out, err = run(exe, dmid)
    check(rc == 0, "诊断素材退出码 0（不崩、不卡死）", err)
    check("共提取 4 个音符" in out and "钢琴" in out,
          "4 个正常音与界内钢琴音色都还在", out[:300])
    check("已丢弃" in out, "诊断素材页眉如实提示已丢弃越界事件", out[:300])
    for ghost in ("SysEx 鼓模式", "MIDI Port", "通道前缀",
                  "CC7 主音量", "音色库/音色设定", "小提琴"):
        check(ghost not in out, "页眉不再凭空报出 %s" % ghost, out[:300])

    dxml = os.path.join(tmp, "stray_diag.xml")
    rc, _, err = run(exe, dmid, "--musicxml", dxml)
    check(rc == 0 and os.path.exists(dxml), "诊断素材 MusicXML 退出码 0", err)
    check(os.path.getsize(dxml) < 1024 * 1024, "诊断素材 MusicXML 体积有界")

    group("[101] v1.88.0 时间轴护栏收口：合法极晚长音不再铺出 MB 级谱面")
    # v1.87 的时间轴上限是 6000 小节，一个 delta 完全合法（单条 VLQ 可表示）
    # 的「第 5900 小节长音」会被当成正常音符保留，barGridOf() 按 songEnd
    # 逐小节铺边界表 → HTML 2.46 MB / XML 888 KB；同一个音命中两处夹取还让
    # timelineClamped 加了两次，页眉写「已截断 2 个越界音符」。
    # 新版把上限收到 512 小节、按「音符」计数、空谱也不跳过点事件清理。
    lmid = os.path.join(FIXTURES, "late_note.mid")
    smid = os.path.join(FIXTURES, "edge", "stray_lead.mid")
    check(os.path.exists(lmid), "late_note.mid 素材存在", lmid)
    check(os.path.exists(smid), "stray_lead.mid 素材存在", smid)

    rc, out, err = run(exe, lmid)
    check(rc == 0, "极晚长音素材退出码 0（不崩、不卡死）", err)
    check("共提取 4 个音符" in out, "极晚音被丢弃，4 个界内音照常出谱", out[:300])
    check("曲长超出谱面上限 512 小节" in out and "已截断 1 个音符" in out,
          "页眉如实提示长曲截断 1 个音符", out[:300])
    check("已截断 2 个" not in out, "不再把同一个音重复计成 2 个", out[:300])

    lhtml = os.path.join(tmp, "late_note.html")
    rc, _, err = run(exe, lmid, "--html", lhtml)
    check(rc == 0 and os.path.exists(lhtml), "HTML 退出码 0 且生成文件", err)
    lsz = os.path.getsize(lhtml)
    check(lsz < 30000, "HTML 体积有界（旧版约 2.46 MB），实际 %d 字节" % lsz)
    lhtm = open(lhtml, encoding="utf-8").read()
    check(lhtm.count("class='measure'") < 10,
          "HTML 小节数有界（旧版约 6000 小节），实际 %d" % lhtm.count("class='measure'"))
    check("已截断 1 个音符" in lhtm and "曲长超出谱面上限 512 小节" in lhtm,
          "HTML 页眉同样如实提示长曲截断", lhtm[:300])

    lxml = os.path.join(tmp, "late_note.xml")
    rc, _, err = run(exe, lmid, "--musicxml", lxml)
    check(rc == 0 and os.path.exists(lxml), "MusicXML 退出码 0 且生成文件", err)
    xsz = os.path.getsize(lxml)
    check(xsz < 30000, "MusicXML 体积有界（旧版约 888 KB），实际 %d 字节" % xsz)

    # 空谱文件：常规转换 return 3，但 --list-tracks 在 return 3 之前执行，
    # 旧版会因 boundTimeline() 的 notes.empty() 早退数出越界的幽灵歌词。
    rc, out, err = run(exe, smid, "--list-tracks")
    check(rc == 0, "--list-tracks 对空谱仍可正常列出轨道", err)
    check("旋律 0 音" in out, "轨道列表如实显示两条空轨", out[:300])
    check("歌词 1 字" not in out, "空谱不再报出越界的幽灵歌词", out[:300])
    check("Ghost" not in out, "空谱不带出越界段落名", out[:300])
    rc, out, err = run(exe, smid)
    check(rc == 3, "空谱常规转换如实返回 3（未提取到音符）", err)

    group("[102] v1.89.0 时间轴护栏与曲首拍号解耦：短拍号不误杀、离谱拍号不放大")
    # v1.88 的 timelineCap() 仍拿曲首拍号反算 barLen：曲首 1/16 时 512 小节
    # 只有 61440 tick，40 小节 4/4 的正常文件后半被整条丢弃；曲首 255/1
    # 时 cap 高达 2.5 亿 tick，再变 1/256 就铺出 20000 小节 / 49 MB HTML。
    # 新版 cap 固定按 4/4 基准小节算，离谱拍号不进拍号表。
    shmid = os.path.join(FIXTURES, "edge", "short_meter.mid")
    abmid = os.path.join(FIXTURES, "absurd_meter.mid")
    check(os.path.exists(shmid), "short_meter.mid 素材存在", shmid)
    check(os.path.exists(abmid), "absurd_meter.mid 素材存在", abmid)

    rc, out, err = run(exe, shmid)
    check(rc == 0, "短拍号素材退出码 0", err)
    check("共提取 160 个音符" in out, "160 个正常音符全部保留（旧版只剩 128）", out[:300])
    check("已截断" not in out and "时间轴跨度异常" not in out,
          "不再谎报时间轴异常 / 截断越界音符", out[:300])
    check("1/16" in out and "4/4" in out, "合法的 1/16 → 4/4 变拍号照常显示", out[:300])

    shhtml = os.path.join(tmp, "short_meter.html")
    rc, _, err = run(exe, shmid, "--html", shhtml)
    check(rc == 0 and os.path.exists(shhtml), "短拍号 HTML 正常生成", err)
    shsz = os.path.getsize(shhtml)
    check(shsz < 200000, "短拍号 HTML 体积有界，实际 %d 字节" % shsz)
    shhtm = open(shhtml, encoding="utf-8").read()
    check(shhtm.count("class='measure'") < 60,
          "短拍号谱面小节数有界，实际 %d" % shhtm.count("class='measure'"))

    rc, out, err = run(exe, abmid)
    check(rc == 0, "离谱拍号素材退出码 0（不崩、不卡死）", err)
    check("255/1" not in out and "1/256" not in out,
          "音乐上不存在的拍号不再出现在页眉", out[:300])
    check("拍号=4/4" in out, "无合法拍号时回退 4/4", out[:300])

    abhtml = os.path.join(tmp, "absurd_meter.html")
    rc, _, err = run(exe, abmid, "--html", abhtml)
    check(rc == 0 and os.path.exists(abhtml), "离谱拍号 HTML 正常生成", err)
    absz = os.path.getsize(abhtml)
    check(absz < 300000, "HTML 体积有界（旧版约 49.5 MB），实际 %d 字节" % absz)
    abhtm = open(abhtml, encoding="utf-8").read()
    check(abhtm.count("class='measure'") < 600,
          "HTML 小节数有界（旧版约 20000），实际 %d" % abhtm.count("class='measure'"))

    abxml = os.path.join(tmp, "absurd_meter.xml")
    rc, _, err = run(exe, abmid, "--musicxml", abxml)
    check(rc == 0 and os.path.exists(abxml), "离谱拍号 MusicXML 正常生成", err)
    axsz = os.path.getsize(abxml)
    check(axsz < 150000, "MusicXML 体积有界（旧版约 5.35 MB），实际 %d 字节" % axsz)
    group("[103] v1.90.0 HTML 页眉转义：合法轨名不能注入可执行脚本")
    # html_writer.cpp 的 meta 行由 20 个片段拼成，旧版只有 keys.summary()
    # 转义，partSummary / trackLabel / lyricLabel 都裸拼。轨名是 0x03 文件
    # 内容，写成 <script>alert(1)</script> 就能往 HTML 注入可执行 JS。
    injmid = os.path.join(FIXTURES, "html_meta_inject.mid")
    check(os.path.exists(injmid), "html_meta_inject.mid 素材存在", injmid)
    injhtml = os.path.join(tmp, "html_meta_inject.html")
    injxml = os.path.join(tmp, "html_meta_inject.xml")
    injtxt = os.path.join(tmp, "html_meta_inject.txt")
    rc, out, err = run(exe, injmid, "--html", injhtml,
                       "--musicxml", injxml, "--output", injtxt)
    check(rc == 0, "特殊字符素材退出码 0", err)
    injhtm = open(injhtml, encoding="utf-8").read()
    check("<script>alert(1)</script>" not in injhtm,
          "HTML 不含可执行的注入脚本")
    check("&lt;script&gt;alert(1)&lt;/script&gt;" in injhtm,
          "页眉轨名已转义成实体")
    ms = injhtm.find('<div class="meta">')
    me = injhtm.find("</div>", ms)
    meta = injhtm[ms:me] if ms >= 0 and me >= 0 else ""
    check(bool(meta), "页眉 meta 段存在且闭合")
    check("<script" not in meta and "<C>" not in meta and "<b>" not in meta,
          "meta 段里没有任何裸 HTML 标签")
    check("A&amp;B" in meta, "页眉里的 & 被转义")
    check("&amp;amp;" not in meta, "没有对 keys.summary() 双重转义")
    check(injhtm.count("<script") == 0,
          "未开 --player 时整份页面没有 script 标签")
    import xml.etree.ElementTree as ET
    ET.fromstring(open(injxml, "rb").read())
    check(True, "MusicXML 仍可被 ElementTree 严格解析")
    injt = open(injtxt, encoding="utf-8").read()
    check("<script>alert(1)</script>" in injt,
          "文本谱是纯文本，保留原始轨名不转义")
    injph = os.path.join(tmp, "html_meta_inject_player.html")
    rc, _, err = run(exe, injmid, "--html", injph, "--player")
    check(rc == 0, "--player 组合退出码 0", err)
    injphtm = open(injph, encoding="utf-8").read()
    check(injphtm.count("<script") == 1,
          "--player 时只有播放器自己的那一段 script，实际 %d"
          % injphtm.count("<script"))
    check("<script>alert(1)</script>" not in injphtm,
          "--player 组合下也没有注入脚本")

    group("[104] v1.99.0 参数不再「悄悄改主意」：重复带值选项 + 非 MIDI 源文件保护")
    import shutil
    v199mid = os.path.join(tmp, "v199_in.mid")
    shutil.copyfile(injmid, v199mid)
    d1 = os.path.join(tmp, "v199_a.html")
    d2 = os.path.join(tmp, "v199_b.html")
    rc, _, err = run(exe, v199mid, "--html", d1, "--html", d2)
    check(rc == 1, "重复 --html 明确拒绝（旧版只写后一个且 rc=0）", err)
    check("重复" in err, "错误文案点明「重复指定」", err)
    check(not os.path.exists(d1) and not os.path.exists(d2),
          "拒绝后两个 HTML 路径都没有被写")
    rc, _, err = run(exe, v199mid, "--key", "C", "--key", "D")
    check(rc == 1 and "--key" in err,
          "重复 --key 明确拒绝（旧版静默改成 D 大调）", err)
    rc, _, err = run(exe, v199mid, "--bars", "2", "--no-dynamics",
                     "--bars", "3")
    check(rc == 1, "中间夹着开关的重复 --bars 也能拦住", err)
    rc, _, err = run(exe, v199mid, "--html", d1, "--player", "--player")
    check(rc == 0 and os.path.exists(d1), "开关类重复幂等，正常出谱", err)
    rc, _, err = run(exe, v199mid, "--transpose", "-2", "--bars", "2",
                     "--html", d2)
    check(rc == 0, "合法负数值与不同带值选项共存不误伤", err)
    lrc = os.path.join(tmp, "v199_words.lrc")
    with open(lrc, "w", encoding="utf-8") as fh:
        fh.write("[00:00.00]你好\n[00:01.00]世界\n")
    before = open(lrc, "rb").read()
    rc, _, err = run(exe, v199mid, "--lyrics", lrc, "--html", lrc)
    check(rc == 1 and "覆盖歌词源文件" in err,
          "HTML 输出覆盖 --lyrics 源文件时拒绝", err)
    check(open(lrc, "rb").read() == before, "拒绝后歌词源文件逐字节不变")
    rc, _, err = run(exe, v199mid, "--lyrics", lrc, "--output", lrc)
    check(rc == 1 and "覆盖歌词源文件" in err,
          "文本谱输出覆盖 --lyrics 源文件时拒绝", err)
    rc, out, err = run(exe, v199mid, "--lyrics", lrc, "--html", d1)
    check(rc == 0 and "歌词已加载" in out, "--lyrics 正常加载不误伤", err)
    rc, _, err = run(exe, v199mid, "--output", v199mid)
    check(rc == 1 and "覆盖源文件" in err,
          "v1.82 起「输出 == 输入 MIDI」的保护仍生效", err)
    group("[105] v1.100.0 外部歌词时间轴越界：不再把歌词静默挂到曲首")
    v100mid = os.path.join(tmp, "v100_in.mid")
    shutil.copyfile(injmid, v100mid)
    v100html = os.path.join(tmp, "v100.html")

    def v100_lyrics(path):
        body = open(path, encoding="utf-8").read()
        return "".join(s.strip() for s in
                       re.findall(r"<span class='lyric'>(.*?)</span>", body, re.S)
                       if s.strip())

    def v100_write(text, name, ext):
        p = os.path.join(tmp, "v100_" + name + ext)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
        return p

    def v100_bad(s):
        # html_meta_inject.mid 自带 16 个「LY」内置音节；外部歌词无效时回退
        # 到内置歌词是既有设计，这里只断言外部那几个中文字没有被错挂。
        return not any(ch in s for ch in "你好世界")

    ok = v100_write("[00:00.00]你好\n[00:01.00]世界\n", "ok", ".lrc")
    rc, out, err = run(exe, v100mid, "--lyrics", ok, "--html", v100html)
    check(rc == 0 and v100_lyrics(v100html) == "你好世界",
          "正常 LRC 两个词仍完整出谱", err)
    check("已忽略" not in err, "正常 LRC 不误报越界警告", err)

    v100_cases = [
        ("big_offset", "[offset:999999999999]\n[00:00.00]你好\n[00:01.00]世界\n"),
        ("big_stamp", "[99999999:00.00]你好\n[99999999:01.00]世界\n"),
        ("neg_offset", "[offset:-999999999999]\n[00:00.00]你好\n[00:01.00]世界\n"),
        ("huge_offset", "[offset:999999999999999999999999]\n[00:00.00]你好\n[00:01.00]世界\n"),
    ]
    for vname, vtext in v100_cases:
        p = v100_write(vtext, vname, ".lrc")
        rc, out, err = run(exe, v100mid, "--lyrics", p, "--html", v100html)
        check(rc == 0, "%s 越界歌词不崩溃" % vname, err)
        check("已忽略 2 行歌词" in err,
              "%s 明确报告丢弃 2 行歌词" % vname, err)
        check(v100_bad(v100_lyrics(v100html)),
              "%s 不再把「世界」错挂到曲首" % vname, err)

    mix = v100_write("[00:00.00]你好\n[99999999:00.00]世界\n", "mix", ".lrc")
    rc, out, err = run(exe, v100mid, "--lyrics", mix, "--html", v100html)
    check("已忽略 1 行歌词" in err and "你好" in v100_lyrics(v100html)
          and "世界" not in v100_lyrics(v100html),
          "混合时间戳只丢越界行，正常行照常出词", err)

    huge_json = v100_write('[{"start_beat":999999999999,"text":"世界"}]\n',
                           "huge", ".json")
    rc, out, err = run(exe, v100mid, "--lyrics", huge_json, "--html", v100html)
    check(rc == 0 and "已忽略 1 个字" in err,
          "JSON start_beat 越界也明确报告（JSON 条目按「字」计）", err)
    check(v100_bad(v100_lyrics(v100html)),
          "JSON 越界歌词不再挂到曲首", err)
    ok_json = v100_write('[{"start_beat":0,"text":"你好"}]\n', "ok", ".json")
    rc, out, err = run(exe, v100mid, "--lyrics", ok_json, "--html", v100html)
    check("你好" in v100_lyrics(v100html) and "已忽略" not in err,
          "JSON 正常歌词不误伤", err)
    check(open(v100mid, "rb").read() == open(injmid, "rb").read(),
          "越界歌词全程不改动输入 MIDI")

    group("[106] v1.101.0 畸形 JSON 外部歌词：不再挂起 / 错挂 / 吞源码")
    v101mid = os.path.join(tmp, "v101_in.mid")
    shutil.copyfile(injmid, v101mid)
    v101html = os.path.join(tmp, "v101.html")

    def v101_write(text, name):
        p = os.path.join(tmp, "v101_" + name + ".json")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
        return p

    def v101_lyrics(path):
        body = open(path, encoding="utf-8").read()
        return "".join(s.strip() for s in
                       re.findall(r"<span class='lyric'>(.*?)</span>", body, re.S)
                       if s.strip())

    def v101_run_fast(args):
        # 畸形 JSON 若还会无限循环，8 秒内必须返回；超时直接判失败，
        # 不让 run() 的 120s 超时把整个冒烟拖死。
        try:
            p = subprocess.run([exe, *args], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=8)
            return p.returncode, p.stdout or "", p.stderr or ""
        except subprocess.TimeoutExpired:
            return None, "", "TIMEOUT"

    ok101 = v101_write('[{"start_beat":0,"text":"你好"},'
                       '{"start_beat":4,"text":"世界"}]', "ok")
    rc, out, err = v101_run_fast([v101mid, "--lyrics", ok101,
                                  "--html", v101html])
    check(rc == 0 and "LY" not in v101_lyrics(v101html)
          and "你好世界" in v101_lyrics(v101html),
          "正常 JSON 两个词完整出谱（零回归基准）", err)
    check("已忽略" not in err, "正常 JSON 不误报忽略警告", err)

    # P0：旧版这里 pos 回绕成 0，无限循环 + 内存暴涨。
    f101 = v101_write('[{"start_beat":0,"text":', "noquote")
    rc, out, err = v101_run_fast([v101mid, "--lyrics", f101,
                                  "--html", v101html])
    check(rc is not None, "text 后无引号：8 秒内必须返回（旧版无限挂起）", err)
    check(rc == 0 and "已忽略 1 个字" in err,
          "text 后无引号：明确报告丢弃 1 个字", err)
    check("start_beat" not in v101_lyrics(v101html),
          "text 后无引号：整份 JSON 源码不再被塞进谱面", err)

    u101 = v101_write('[{"start_beat":0,"text":"你好', "unclosed")
    rc, out, err = v101_run_fast([v101mid, "--lyrics", u101,
                                  "--html", v101html])
    check(rc == 0 and "已忽略 1 个字" in err,
          "字符串未闭合：丢弃该对象并报告", err)

    n101 = v101_write('[{"start_beat":0,"text":123},'
                      '{"start_beat":4,"text":"世界"}]', "numtext")
    rc, out, err = v101_run_fast([v101mid, "--lyrics", n101,
                                  "--html", v101html])
    check(rc == 0 and "已忽略 1 个字" in err,
          "text 是数字：畸形对象计入忽略警告", err)
    check("世界" in v101_lyrics(v101html)
          and all(ch not in v101_lyrics(v101html) for ch in "{}:_"),
          "text 是数字：不再把 JSON 源码字符当歌词，正常行照常保留", err)

    e101 = v101_write('[{"start_beat":0,"text":"你\\"好"}]', "escape")
    rc, out, err = v101_run_fast([v101mid, "--lyrics", e101,
                                  "--html", v101html])
    check(rc == 0 and "已忽略" not in err and "好" in v101_lyrics(v101html),
          "转义引号按 JSON 语义解码，「好」不再丢失", err)

    j101 = v101_write('[{"text":"你好","start_beat":0},'
                      '{"text":"世界","start_beat":4}]', "textfirst")
    rc, out, err = v101_run_fast([v101mid, "--lyrics", j101,
                                  "--html", v101html])
    check(rc == 0 and "你好" in v101_lyrics(v101html)
          and "世界" in v101_lyrics(v101html),
          "text 在 start_beat 之前：两行都保留，不再静默丢「你好」", err)

    g101 = v101_write('[{"start_beat":0,"text":"唱词"},'
                      '{"start_beat":4,"text":"含\\"start_beat\\"字样"}]',
                      "keyintext")
    rc, out, err = v101_run_fast([v101mid, "--lyrics", g101,
                                  "--html", v101html])
    # 素材只有 8 个音符列，长行后半段音节铺不下是输出层既有设计；这里只验
    # 前半段没被字段名冒充、不泄漏反斜杠、不误报忽略。
    check(rc == 0 and "已忽略" not in err and "唱词" in v101_lyrics(v101html)
          and "含" in v101_lyrics(v101html) and "字" in v101_lyrics(v101html)
          and "\\" not in v101_lyrics(v101html),
          "歌词里的 \"start_beat\" 不冒充字段名", err)

    i101 = v101_write('[{"start_beat":0,"text":"世}界"}]', "brace")
    rc, out, err = v101_run_fast([v101mid, "--lyrics", i101,
                                  "--html", v101html])
    check(rc == 0 and "界" in v101_lyrics(v101html),
          "歌词里的 } 不切断对象，「界」完整保留", err)

    h101 = v101_write('[{"start_beat":999999999999,"text":"世界"}]', "huge")
    rc, out, err = v101_run_fast([v101mid, "--lyrics", h101,
                                  "--html", v101html])
    check(rc == 0 and "已忽略 1 个字" in err,
          "v1.100.1 的 512 小节 cap 未被本轮改动破坏", err)

    check(open(v101mid, "rb").read() == open(injmid, "rb").read(),
          "畸形 JSON 全程不改动输入 MIDI")

    group("[107] v1.102.0 外部歌词 JSON \\uXXXX 与 UTF-8 BOM")
    v102mid = os.path.join(tmp, "v102_in.mid")
    shutil.copyfile(injmid, v102mid)
    v102html = os.path.join(tmp, "v102.html")

    def v102_write(raw, name, ext=".json"):
        p = os.path.join(tmp, "v102_" + name + ext)
        with open(p, "wb") as fh:
            fh.write(raw if isinstance(raw, bytes) else raw.encode("utf-8"))
        return p

    def v102_lyrics(path):
        body = open(path, encoding="utf-8").read()
        return "".join(s.strip() for s in
                       re.findall(r"<span class='lyric'>(.*?)</span>", body, re.S)
                       if s.strip())

    def v102_run(lf):
        return run(exe, v102mid, "--lyrics", lf, "--html", v102html)

    bom = b"\xef\xbb\xbf"

    p102 = v102_write('[{"start_beat":0,"text":"你好"},'
                      '{"start_beat":4,"text":"世界"}]', "plain")
    rc, out, err = v102_run(p102)
    check(rc == 0 and v102_lyrics(v102html) == "你好世界"
          and "已忽略" not in err,
          "正常 UTF-8 中文对照（零回归基准）", err)

    u102 = v102_write(b'[{"start_beat":0,"text":"\\u4F60\\u597D"},'
                      b'{"start_beat":4,"text":"\\u4E16\\u754C"}]', "unicode")
    rc, out, err = v102_run(u102)
    check(rc == 0 and v102_lyrics(v102html) == "你好世界",
          "JSON \\uXXXX 标准转义解成中文，不再印字面 u4F60", err)
    check("u4F60" not in v102_lyrics(v102html) and "已忽略" not in err,
          "JSON \\u 转义不泄漏 hex 字面、不误报忽略", err)

    s102 = v102_write(b'[{"start_beat":0,"text":"\\uD83D\\uDE00"},'
                      b'{"start_beat":4,"text":"\\u4E16\\u754C"}]', "surrogate")
    rc, out, err = v102_run(s102)
    check(rc == 0 and "😀" in v102_lyrics(v102html)
          and "世界" in v102_lyrics(v102html),
          "JSON surrogate pair 合成 4 字节 emoji，后续中文不丢", err)

    bj102 = v102_write(bom + b'[{"start_beat":0,"text":"\\u4F60\\u597D"}]',
                       "bomjson")
    rc, out, err = v102_run(bj102)
    check(rc == 0 and v102_lyrics(v102html) == "你好"
          and "已忽略" not in err,
          "JSON 开头带 UTF-8 BOM 与无 BOM 同口径", err)

    z102 = v102_write(b'[{"start_beat":0,"text":"\\u0000\\u4F60"},'
                      b'{"start_beat":4,"text":"\\u007F\\u4E16\\u754C"}]',
                      "ctrl")
    rc, out, err = v102_run(z102)
    zbody = open(v102html, "rb").read()
    check(rc == 0 and b"\x00" not in zbody and b"\xef\xbf\xbd" not in zbody,
          "JSON \\u0000 / \\u007F 不把 NUL 或 U+FFFD 塞进 HTML", err)
    check("你" in v102_lyrics(v102html)
          and "世界" in v102_lyrics(v102html),
          "C0 控制字符被丢弃，正常中文照常出谱", err)

    x102 = v102_write(b'[{"start_beat":0,"text":"\\u003Cscript\\u003E"}]',
                      "xss")
    rc, out, err = v102_run(x102)
    xbody = open(v102html, "rb").read().decode("utf-8", "replace")
    check(rc == 0 and "<script" not in xbody and "&lt;" in xbody,
          "JSON \\u003C 解出的 < 仍被 HTML 转义，无裸 script 标签", err)

    h102 = v102_write(b'[{"start_beat":0,"text":"\\uZZZZ\\u4F60\\u597D"}]',
                      "badhex")
    rc, out, err = v102_run(h102)
    check(rc == 0 and "你好" in v102_lyrics(v102html)
          and "已忽略" not in err,
          "非法 \\uZZZZ 按字面降级，不吞掉后续引号与中文", err)

    l102 = v102_write(bom + "[00:00.00]你好\n[00:01.00]世界\n".encode("utf-8"),
                      "bomlrc", ".lrc")
    rc, out, err = v102_run(l102)
    check(rc == 0 and v102_lyrics(v102html) == "你好世界"
          and "已忽略" not in err,
          "LRC 首行带 UTF-8 BOM：首行「你好」不再静默消失", err)

    l102b = v102_write("[00:00.00]你好\n[00:01.00]世界\n".encode("utf-8"),
                       "plainlrc", ".lrc")
    rc, out, err = v102_run(l102b)
    check(rc == 0 and v102_lyrics(v102html) == "你好世界",
          "LRC 无 BOM 对照仍逐字节一致", err)

    l102c = v102_write(bom + "[ti:测试]\n[00:00.00]你好\n[00:01.00]世界\n"
                       .encode("utf-8"), "bommeta", ".lrc")
    rc, out, err = v102_run(l102c)
    check(rc == 0 and v102_lyrics(v102html) == "你好世界",
          "LRC BOM + 元数据首行：两行歌词都保留", err)

    l102d = v102_write("[00:00.00]你好\n".encode("utf-8") + bom
                       + "[00:01.00]世界\n".encode("utf-8"), "midbom", ".lrc")
    rc, out, err = v102_run(l102d)
    check(rc == 0 and "你好" in v102_lyrics(v102html)
          and "\ufeff" not in v102_lyrics(v102html),
          "BOM 只剥文件开头，行中间的 BOM 不被当歌词印出", err)

    check(open(v102mid, "rb").read() == open(injmid, "rb").read(),
          "外部歌词转义 / BOM 全程不改动输入 MIDI")

    check(open(v199mid, "rb").read() == open(injmid, "rb").read(),
          "输入 MIDI 一个字节都没被改")

    group("[108] v1.103.0 外部歌词宽进严出：编码 / UTF-16 BOM / 转义键名 / 控制字符")
    v103mid = os.path.join(tmp, "v103_in.mid")
    shutil.copyfile(injmid, v103mid)
    v103html = os.path.join(tmp, "v103.html")
    v103xml = os.path.join(tmp, "v103.xml")
    v103_json = ('[{"start_beat":0,"text":"你好"},'
                 '{"start_beat":4,"text":"世界"}]')
    v103_lrc = "[00:00.00]你好\n[00:01.00]世界\n"

    def v103_write(raw, name, ext=".json"):
        p = os.path.join(tmp, "v103_" + name + ext)
        with open(p, "wb") as fh:
            fh.write(raw if isinstance(raw, bytes) else raw.encode("utf-8"))
        return p

    def v103_lyrics(path=v103html):
        body = open(path, encoding="utf-8").read()
        return "".join(s.strip() for s in
                       re.findall(r"<span class='lyric'>(.*?)</span>", body, re.S)
                       if s.strip())

    def v103_run(lf):
        for stale in (v103html, v103xml):
            if os.path.exists(stale):
                os.remove(stale)
        return run(exe, v103mid, "--lyrics", lf,
                   "--html", v103html, "--musicxml", v103xml)

    def v103_html_ok():
        b = open(v103html, "rb").read()
        try:
            b.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return b"\xef\xbf\xbd" not in b

    def v103_xml_ok():
        try:
            ET.fromstring(open(v103xml, "rb").read())
            return True
        except Exception:
            return False

    base103 = v103_write(v103_json, "utf8")
    rc, out, err = v103_run(base103)
    check(rc == 0 and v103_lyrics() == "你好世界"
          and v103_html_ok() and v103_xml_ok() and "已忽略" not in err,
          "正常 UTF-8 JSON 对照：HTML/XML 都良构，零回归基准", err)

    gbk103 = v103_write(v103_json.encode("gbk"), "gbk")
    rc, out, err = v103_run(gbk103)
    check(rc == 0 and v103_lyrics() == "你好世界",
          "GBK 编码的 JSON 歌词不再变成乱码", err)
    check(v103_html_ok() and v103_xml_ok(),
          "GBK JSON：HTML 是合法 UTF-8、MusicXML 可解析（旧版 ParseError）", err)
    check("已忽略" not in err and "没有解析出" not in err,
          "GBK JSON 不误报丢弃 / 空歌词警告", err)

    gbkl103 = v103_write(v103_lrc.encode("gbk"), "gbklrc", ".lrc")
    rc, out, err = v103_run(gbkl103)
    check(rc == 0 and v103_lyrics() == "你好世界" and v103_xml_ok(),
          "GBK LRC 路径原有归一未被本轮改动破坏", err)

    sjis103 = v103_write(b'[{"start_beat":0,"text":"\x82\xb1\x82\xf1"}]',
                         "sjis")
    rc, out, err = v103_run(sjis103)
    check(rc == 0 and v103_lyrics() == "こん" and v103_html_ok(),
          "Shift-JIS JSON 假名归一成 UTF-8（与 LRC 同口径）", err)

    cp103 = v103_write(b'[{"start_beat":0,"text":"it\x92s"}]', "cp1252")
    rc, out, err = v103_run(cp103)
    check(rc == 0 and v103_lyrics() == "it’s"
          and v103_html_ok() and v103_xml_ok(),
          "CP1252 0x92 折叠成 U+2019，HTML/XML 都不含非法字节", err)

    le103 = v103_write(b"\xff\xfe" + v103_json.encode("utf-16-le"), "u16le")
    rc, out, err = v103_run(le103)
    check(rc == 0 and v103_lyrics() == "你好世界"
          and v103_html_ok() and v103_xml_ok(),
          "UTF-16LE BOM 的 JSON 不再 0 行、不再回退内置 LY 歌词", err)
    check("没有解析出" not in err and "已忽略" not in err,
          "UTF-16LE JSON 明确加载出歌词，无空词警告", err)

    lel103 = v103_write(b"\xff\xfe" + v103_lrc.encode("utf-16-le"),
                        "u16lelrc", ".lrc")
    rc, out, err = v103_run(lel103)
    check(rc == 0 and v103_lyrics() == "你好世界" and v103_xml_ok(),
          "UTF-16LE BOM 的 LRC 两行词都出谱", err)

    be103 = v103_write(b"\xfe\xff" + v103_json.encode("utf-16-be"), "u16be")
    rc, out, err = v103_run(be103)
    check(rc == 0 and v103_lyrics() == "你好世界",
          "UTF-16BE BOM 的 JSON 同样正确转码", err)

    emoji103 = v103_write(
        b"\xff\xfe" + '[{"start_beat":0,"text":"\U0001f600"}]'
        .encode("utf-16-le"), "emoji")
    rc, out, err = v103_run(emoji103)
    check(rc == 0 and "😀" in v103_lyrics() and v103_html_ok(),
          "UTF-16 代理对在文件入口合成 4 字节 emoji，不产 U+FFFD", err)

    u32_103 = v103_write(b"\xff\xfe\x00\x00" + v103_lrc.encode("utf-16-le"),
                         "u32", ".lrc")
    rc, out, err = v103_run(u32_103)
    check(rc == 0 and "没有解析出任何歌词行" in err,
          "UTF-32LE BOM 不被误当 UTF-16，明确报空词而不是印乱码", err)

    esc103 = v103_write(b'[{"start_beat":0,"\\u0074ext":"\\u4F60\\u597D"}]',
                        "esckey")
    rc, out, err = v103_run(esc103)
    check(rc == 0 and v103_lyrics() == "你好" and "已忽略" not in err,
          "JSON \\u0074ext 转义键名不再整行丢弃、不再回退 LY", err)

    escb103 = v103_write(b'[{"\\u0073tart_beat":0,"text":"\\u4F60\\u597D"}]',
                         "escbeat")
    rc, out, err = v103_run(escb103)
    check(rc == 0 and v103_lyrics() == "你好" and "已忽略" not in err,
          "JSON \\u0073tart_beat 转义键名也能定位冒号", err)

    both103 = v103_write(
        b'[{"\\u0073tart_beat":0,"\\u0074ext":"\\u4F60\\u597D"},'
        b'{"start_beat":4,"text":"\\u4E16\\u754C"}]', "escboth")
    rc, out, err = v103_run(both103)
    check(rc == 0 and v103_lyrics() == "你好世界",
          "转义键名与普通键名混用，两行都保留", err)

    bad103 = v103_write('[{"start_beat":0,"text":123}]', "numtext")
    rc, out, err = v103_run(bad103)
    check(rc == 0 and "已忽略 1 个字" in err,
          "v1.101 的 \"text\":123 畸形对象仍明确丢弃", err)

    c0l103 = v103_write(b"[00:00.00]\xe4\xbd\xa0\x01\x7f\xe5\xa5\xbd\n",
                        "c0lrc", ".lrc")
    rc, out, err = v103_run(c0l103)
    c0body = open(v103html, "rb").read()
    check(rc == 0 and v103_lyrics() == "你好"
          and not [b for b in c0body if b < 0x20 and b not in (9, 10, 13)],
          "LRC 裸 C0/DEL 不再进 HTML（与 MusicXML 同口径）", err)
    check(v103_xml_ok(), "C0 歌词导出的 MusicXML 仍良构", err)

    c0j103 = v103_write(b'[{"start_beat":0,"text":'
                        b'"\xe4\xbd\xa0\x01\xe5\xa5\xbd"}]', "c0json")
    rc, out, err = v103_run(c0j103)
    check(rc == 0 and v103_lyrics() == "你好" and v103_html_ok(),
          "JSON 裸 C0 被过滤，中文完整、HTML 合法 UTF-8", err)

    bom103 = v103_write(b"\xef\xbb\xbf" + v103_json.encode("utf-8"), "bomjson")
    rc, out, err = v103_run(bom103)
    check(rc == 0 and v103_lyrics() == "你好世界",
          "v1.102.0 的 UTF-8 BOM 处理未被本轮改动破坏", err)

    nested103 = v103_write(
        ('{"meta":{"song":"测试"},"lines":['
         '{"start_beat":0,"text":"你好"},'
         '{"start_beat":4,"text":"世界"}]}').encode("utf-8"), "nested")
    rc, out, err = v103_run(nested103)
    check(rc == 0 and v103_lyrics() == "你好世界",
          "嵌套对象 / 数组 JSON 仍按对象边界扫描，不受 keyEnd 改动影响", err)

    plain103 = v103_write(v103_lrc, "plainlrc", ".lrc")
    rc, out, err = v103_run(plain103)
    check(rc == 0 and v103_lyrics() == "你好世界" and v103_xml_ok(),
          "正常 UTF-8 LRC 逐字节零回归", err)

    check(open(v103mid, "rb").read() == open(injmid, "rb").read(),
          "外部歌词编码 / 转义 / 控制字符全程不改动输入 MIDI")

    group("[109] v1.107.0 外部歌词 UTF-16 无 BOM：NUL 不再让时间戳失效")
    # 部分 Windows 工具 / 脚本拼出来的 LRC 与 JSON 不带 BOM。UTF-16 的 ASCII 段
    # 形如 5B 00 / 00 5B，而 NUL 是**合法 UTF-8**——旧版被 isValidUtf8() 直接
    # 放过，时间戳里全是 NUL，一行都解析不出；CJK 段还会被当 GBK 偶合成乱码。
    le109 = v103_write(v103_lrc.encode("utf-16-le"), "u16lenobom", ".lrc")
    rc, out, err = v103_run(le109)
    check(rc == 0 and v103_lyrics() == "你好世界",
          "UTF-16LE 无 BOM 的 LRC 两行词都出谱", err)
    check(v103_html_ok() and v103_xml_ok() and "已忽略" not in err,
          "UTF-16LE 无 BOM LRC：HTML 合法 UTF-8、XML 良构、无丢弃警告", err)

    be109 = v103_write(v103_lrc.encode("utf-16-be"), "u16benobom", ".lrc")
    rc, out, err = v103_run(be109)
    check(rc == 0 and v103_lyrics() == "你好世界" and v103_xml_ok(),
          "UTF-16BE 无 BOM 的 LRC 同样识别", err)

    lej109 = v103_write(v103_json.encode("utf-16-le"), "u16lejsonnobom")
    rc, out, err = v103_run(lej109)
    check(rc == 0 and v103_lyrics() == "你好世界" and v103_html_ok(),
          "UTF-16LE 无 BOM 的 JSON 归一后能出词", err)

    bej109 = v103_write(v103_json.encode("utf-16-be"), "u16bejsonnobom")
    rc, out, err = v103_run(bej109)
    check(rc == 0 and v103_lyrics() == "你好世界",
          "UTF-16BE 无 BOM 的 JSON 同样识别", err)

    # 反例：GBK / Shift-JIS / 带 BOM 的 UTF-16 一条都不许被嗅探抢走。
    gbk109 = v103_write(v103_lrc.encode("gbk"), "gbklrc109", ".lrc")
    rc, out, err = v103_run(gbk109)
    check(rc == 0 and v103_lyrics() == "你好世界",
          "GBK LRC 在嗅探加入后仍走原打分路径（零回归）", err)
    sjis109 = v103_write(b'[{"start_beat":0,"text":"\x82\xb1\x82\xf1"}]',
                         "sjis109")
    rc, out, err = v103_run(sjis109)
    check(rc == 0 and v103_lyrics() == "こん",
          "Shift-JIS JSON 不受嗅探影响", err)
    bom109 = v103_write(b"\xff\xfe" + v103_lrc.encode("utf-16-le"),
                        "u16lebom109", ".lrc")
    rc, out, err = v103_run(bom109)
    check(rc == 0 and v103_lyrics() == "你好世界",
          "带 BOM 的 UTF-16 仍走 BOM 分支，不被当无 BOM 解", err)

    group("[110] v1.108.0 同时间戳多行歌词：双语 LRC 的原文不再整句消失")
    # 双语歌词（原文一行、译文一行共用一个 [mm:ss.xx]）是导出工具的默认形态。
    # 旧版把每行的右端直接取成下一行起点：同戳时 to == from，这一行一个音头
    # 都拿不到就 continue，整句文字被静默吞掉，页面上只剩后一行。
    bi110 = v103_write("[00:00.00]你好\n[00:00.00]Hello\n[00:02.00]再见\n",
                       "bi110", ".lrc")
    rc, out, err = v103_run(bi110)
    check(rc == 0 and v103_lyrics() == "你好He再见",
          "双语同戳两行都出词（旧版只有 Hell，原文整行丢失）", err)
    check("歌词已加载: 3 行" in out and "已忽略" not in err,
          "三行歌词全部计入，且不误报越界丢弃", err)
    xml110 = ET.fromstring(open(v103xml, "rb").read())
    texts110 = [t.text for t in xml110.iter("text")]
    check(texts110[:3] == ["你", "好", "H"],
          "MusicXML 歌词顺序与 HTML 一致（原文在前，译文接着排）",
          repr(texts110))

    # 同戳三行：组内音头按 3 等分依次落字，后面的行一个都不许丢。
    tri110 = v103_write("[00:00.00]甲\n[00:00.00]乙\n[00:00.00]丙\n"
                        "[00:03.00]丁\n", "tri110", ".lrc")
    rc, out, err = v103_run(tri110)
    check(rc == 0 and v103_lyrics() == "甲乙丙丁",
          "同戳三行按音头三等分依次落字，后续行不受影响", err)

    # 负向对照：单行歌词的分配口径不许被组逻辑带偏（一音一字 / 一字多音都还在）。
    single110 = v103_write("[00:00.00]你好\n[00:02.00]再见\n", "single110", ".lrc")
    rc, out, err = v103_run(single110)
    check(rc == 0 and v103_lyrics() == "你好再见" and v103_xml_ok(),
          "单行歌词（k=1）与旧版逐字等价，零回归", err)

    group("[111] v1.109.0 LRC 时间戳宽进：冒号式百分秒 / 小时级 / 括号内空格")
    # 旧版只按第一个冒号切一刀，后半段交给 parseNum，而 parseNum 见到第二个冒号
    # 就停：[mm:ss:xx] 慢掉那两位（2.50s 变 2.00s），[hh:mm:ss.xx] 直接归零
    # （整首歌词堆到曲首），[ 00:01.00 ] 干脆连整行都认不出、回退成 MIDI 内置「LY」。
    # 三种都是静默失准，所以按「落在这个音上」逐条钉住。
    def v111_note_positions(path=v103xml):
        root = ET.fromstring(open(path, "rb").read())
        res = []
        for i, nt in enumerate(root.iter("note")):
            if nt.find("rest") is not None:
                continue
            texts = [t.text for t in nt.iter("text")]
            if texts:
                res.append((i, texts[0]))
        return res

    centi111 = v103_write("[ti:x]\n[00:00:00]起\n[00:02:50]中\n", "centi111", ".lrc")
    rc, out, err = v103_run(centi111)
    check(rc == 0 and v111_note_positions() == [(0, "起"), (5, "中")],
          "冒号式百分秒 [00:02:50] 落在 2.5 秒（第 6 个音）而不是 2.0 秒",
          repr(v111_note_positions()))

    hh111 = v103_write("[00:00:02.50]中\n", "hh111", ".lrc")
    rc, out, err = v103_run(hh111)
    check(rc == 0 and v111_note_positions() == [(5, "中")],
          "小时级 [00:00:02.50] 不再归零堆到曲首", repr(v111_note_positions()))

    space111 = v103_write("[ 00:01.00 ]空\n", "space111", ".lrc")
    rc, out, err = v103_run(space111)
    check(rc == 0 and v111_note_positions() == [(2, "空")],
          "括号内带空格的时间戳被接受（旧版 0 行，回退 MIDI 内置 LY 音节）",
          repr(v111_note_positions()))
    check("歌词已加载: 1 行" in out and "LY" not in str(v111_note_positions()),
          "带空格的时间戳不会再触发空歌词回退", out[-200:])

    std111 = v103_write("[00:02.00]准\n", "std111", ".lrc")
    rc, out, err = v103_run(std111)
    check(rc == 0 and v111_note_positions() == [(4, "准")] and v103_xml_ok(),
          "规范写法 [mm:ss.xx] 落点与旧版一致（零回归）",
          repr(v111_note_positions()))

    group("[112] v1.110.0 外部歌词的格式判定：扩展名只用来猜，猜不出按内容嗅探")
    # 旧版只比 ".lrc" / ".LRC" 两个字面量，其余一律交给 JSON 解析器：Windows 上
    # 改名成 .Lrc、存成 lyrics.txt、或者文件名结尾带个空格，LRC 文本就被送进
    # JSON，一行都取不到，页面静默回退成 MIDI 内置的「LY」音节，控制台还建议
    # 用户去查 [mm:ss.xx] 时间戳——而时间戳其实完全正确。
    lrc112 = "[00:00.00]你\n[00:02.00]好\n"
    for fname in ("a.Lrc", "b.lRc", "c.txt", "d", "e.lrc.bak", "f.lrc "):
        p = os.path.join(tmp, "v112_" + fname)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(lrc112)
        rc, out, err = v103_run(p)
        check(rc == 0 and v103_lyrics() == "你好" and "歌词已加载: 2 行" in out,
              "LRC 文本存成 %r 也能正常出词（旧版 0 行 + 回退 LY）" % fname,
              out[-160:])

    # 反过来一样：未知扩展名里的 JSON 仍要按 JSON 解析，别把嗅探做成单向阀。
    j112 = v103_write(v103_json, "j112", ".txt")
    rc, out, err = v103_run(j112)
    check(rc == 0 and v103_lyrics() == "你好世界" and "歌词已加载: 4 字" in out,
          ".txt 里的 JSON 数组照旧按 JSON 解析（每个元素是一个字，按字计数）",
          out[-160:])

    # 扩展名与内容写反（v1.163.0）：CLI 主格式解析出 0 行时不再只提示
    # 「检查扩展名写反」就停手——同一份文件在网页端（无文件名、纯内容
    # 嗅探）能正常出词，三端给出不同谱面。现在自动回退到内容嗅探判定的
    # 格式，并如实告知「按 X 解析出 0、已自动按 Y 解析出 N」。
    mism112 = v103_write('[{"start_beat":0,"text":"\u4f60"}]', "mism112", ".lrc")
    rc, out, err = v103_run(mism112)
    check(rc == 0 and "歌词已加载: 1 字" in out and v103_lyrics() == "\u4f60",
          ".lrc 里放 JSON：自动回退到 JSON，谱面照常出词", out[-160:])
    check("扩展名与内容不符" in err and "已自动按 JSON 解析出 1 字" in err,
          "并如实告知扩展名写反、已自动按 JSON 解析", err)

    rev112 = v103_write("[00:00.00]\u4f60\n", "rev112", ".json")
    rc, out, err = v103_run(rev112)
    check(rc == 0 and "歌词已加载: 1 行" in out and v103_lyrics() == "\u4f60",
          ".json 里放 LRC：自动回退到 LRC，谱面照常出词", out[-160:])
    check("扩展名与内容不符" in err and "已自动按 LRC 解析出 1 行" in err,
          "并如实告知扩展名写反、已自动按 LRC 解析", err)

    group("[113] v1.113.0 挂不上音头的歌词字不再静默消失，输出路径写「-」直接拒")
    # 「歌词已加载: N 行」数的是解析出几行，不是谱面上真印了几个字。一行字多于
    # 这段旋律的音头数时 placeLyricLine 直接 break；同戳行数多于音头时后面几行
    # 整行 continue。两种都不崩不报错，用户只看到谱子少了半句。
    over113 = v103_write("[00:00.00]\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b"
                         "\u4e5d\u5341\n", "over113", ".lrc")
    rc, out, err = v103_run(over113)
    check(rc == 0 and "歌词已加载: 1 行" in out,
          "十字一行照旧只报「已加载 1 行」（解析口径不变）", out[-200:])
    check("2 个歌词字没有音头可挂" in err and "共 10 字，挂上 8 字" in err,
          "同一份输入点明 10 个字里只挂上 8 个", err)
    check(v103_lyrics() == "\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b"
          and v103_xml_ok(),
          "谱面确实只印出前 8 字（旧版静默丢弃，现在有话说），XML 仍良构",
          v103_lyrics())

    many113 = v103_write("".join("[00:00.00]\u884c%d\n" % i for i in range(1, 13)),
                         "many113", ".lrc")
    rc, out, err = v103_run(many113)
    check(rc == 0 and "4 行歌词整行没挂上" in err,
          "同戳 12 行只配 8 个音头：报出整行缺失的行数", err)
    check("19 个歌词字没有音头可挂" in err,
          "同时报出这些行里一共丢了几个字", err)

    late113 = v103_write("[00:00.00]\u4f60\u597d\n[00:30.00]\u540e\u4f1a\u6709\u671f\n",
                         "late113", ".lrc")
    rc, out, err = v103_run(late113)
    check(rc == 0 and "1 行歌词整行没挂上" in err and "4 个歌词字没有音头可挂" in err,
          "整行落在全曲最后一个音之后：不再无声无息", err)

    ok113 = v103_write("[00:00.00]\u4e00\u4e8c\n[00:02.00]\u4e09\u56db\n", "ok113", ".lrc")
    rc, out, err = v103_run(ok113)
    check(rc == 0 and "没有音头可挂" not in err and "整行没挂上" not in err,
          "字与音头刚好对上时不冒警告（不拿正常文件吓人）", err)

    # 「-」：命令行工具里通常表示标准输出，但本程序从没实现过——旧版会在当前
    # 目录建一个名为「-」的文件，`--html - > out.html` 的那头什么也没有。
    rc, out, err = run(exe, v103mid, "--html", "-")
    check(rc == 1 and "\u4e0d\u80fd\u662f\u300c-\u300d" in err
          and "\u6807\u51c6\u8f93\u51fa" in err,
          "输出路径写 - 直接拒绝，并说明不把 - 当标准输出", err)
    rc, out, err = run(exe, v103mid, "--html", os.path.join(tmp, "dash.html"),
                       "--lyrics", "-")
    check(rc == 1 and "\u6807\u51c6\u8f93\u5165" in err,
          "--lyrics 写 - 也拒绝，并说明不把 - 当标准输入", err)

    group("[114] v1.114.0 轨道诊断按真实 MTrk 块，不信头部的 16 位轨数")
    # MThd offset 10..11 那个 16 位轨数并不可信：导出器合并轨后忘了改、写溢出
    # 成 0、文件下载被截断、手工拼过的 MIDI……解析器本来就逐个 chunk 走，转换
    # 一直是对的；错的是诊断——旧版照抄头部数字，于是同一份 4 轨文件在
    # --list-tracks 里显示「共 0 轨」，而 --track 3 照样能转出 Bass。
    def patch_header_tracks(src, dst, n):
        b = bytearray(open(src, "rb").read())
        b[10] = (n >> 8) & 0xFF
        b[11] = n & 0xFF
        open(dst, "wb").write(bytes(b))
        return dst

    parts_mid = os.path.join(FIXTURES, "parts.mid")
    rc, out, err = run(exe, parts_mid, "--list-tracks")
    check(rc == 0 and "共 4 轨" in out and "#3" in out,
          "头部轨数正确时照旧列出 4 轨", out[:300])
    check("文件头部写着" not in out,
          "头部与真实块数一致时不冒「注意」提示（老文件逐字节不变）", out[:300])
    check('"Bass"' in out and "原声贝斯" in out and "共提取" not in out,
          "仍然只列不转，轨名与乐器都在", out[:300])

    for fake in (0, 2, 7):
        p = patch_header_tracks(parts_mid, os.path.join(tmp, "hdr%d.mid" % fake), fake)
        rc, out, err = run(exe, p, "--list-tracks")
        check(rc == 0 and "共 4 轨" in out,
              "头部写着 %d 轨时仍按 4 个真实块报（不是 %d）" % (fake, fake),
              out[:300])
        check("文件头部写着 %d 轨，实际解析到 4 个 MTrk 数据块" % fake in out,
              "并把「头部 %d / 实际 4」这句话说清楚" % fake, out[:300])
        check(out.count("#") == 4 and "#4" not in out,
              "头部写着 %d 轨时既不多列空轨也不漏列真实轨" % fake, out[:400])

    hdr0 = os.path.join(tmp, "hdr0.mid")
    rc, out, err = run(exe, hdr0, "--track", "3", "--html",
                       os.path.join(tmp, "hdr0.html"))
    check(rc == 0 and "只转换轨 3" in out and "Bass" in out,
          "「共 4 轨」的诊断是可信的：--track 3 真的能转出 Bass", out[:200])

    rc, out, err = run(exe, hdr0, "--track", "9")
    check(rc == 4 and "轨道 9 不存在" in err and "本文件实际只有 4 轨（0~3）" in err,
          "越界轨号按真实轨数解释，不再含糊地说「无音符」", err)
    rc, out, err = run(exe, parts_mid, "--track", "0")
    check(rc == 4 and "轨道 0 无音符" in err and "不存在" not in err,
          "真实存在的空轨仍报「无音符」（两种情形必须分开）", err)

    group("[115] v1.115.0 歌词诊断说清在哪条轨、字数按可唱音节算")
    # 两处都曾是「诊断说谎」：① --list-tracks 的「歌词 N 字」数的是 0x05
    # 事件条数，karaoke.mid 的 Vocal 轨有 9 条事件（@KMIDI / - / _ / / 全在
    # 里面），真正能唱的只有 5 个字；② 控制台只说「10 个音节」，不说在哪条轨，
    # 用户想 --track 也只能瞎猜。
    kara_mid = os.path.join(FIXTURES, "karaoke.mid")
    rc, out, err = run(exe, kara_mid, "--list-tracks")
    check(rc == 0 and "歌词 5 字" in out,
          "轨道诊断的歌词字数是可唱音节数（5），不是 0x05 事件数", out[:300])
    check("歌词 9 字" not in out,
          "元数据 / 延续符 / 换行标记不占字数", out[:300])

    two_mid = os.path.join(FIXTURES, "twolyrics.mid")
    rc, out, err = run(exe, two_mid, "--list-tracks")
    check(rc == 0 and out.count("歌词 10 字") == 2,
          "两条歌词轨各自报自己的可唱音节数", out[:300])

    rc, out, err = run(exe, two_mid)
    check(rc == 0 and "MIDI 内置歌词: 10 个音节（轨 1）" in out,
          "控制台点明内置歌词在哪条轨（等价于 --track 1）", out[:300])
    check("另 1 轨的 10 个音节已忽略" in out,
          "另一条歌词轨被整轨忽略这件事照旧说清楚", out[:300])

    rc, out, err = run(exe, kara_mid)
    check(rc == 0 and "MIDI 内置歌词: 5 个音节（轨 1）" in out,
          "单条歌词轨时也带轨号，与网页提示同口径", out[:300])

    group("[116] v1.116.0 选中没有旋律音符的轨，说清「里面有什么、旋律在哪」")
    # 旧行为只有一句「无音符」：twolyrics.mid 的轨 2 带 10 个字、drums.mid 的
    # 轨 3 带 192 个鼓件音，都被说成「什么都没有」，而旋律就在隔壁那条轨上。
    rc, out, err = run(exe, two_mid, "--track", "2")
    check(rc == 4 and "该轨只有 10 个歌词音节" in err and "旋律在轨 1（8 音）" in err,
          "只有歌词的轨写明音节数与旋律所在轨", err)
    check("轨道 2 无音符" in err,
          "仍保留「无音符」这个结论，只是补上细节", err)

    rc, out, err = run(exe, two_mid, "--track", "0")
    check(rc == 4 and "轨道 0 无音符：旋律在轨 1（8 音）" in err,
          "只有元数据的轨直接指出旋律在哪", err)

    drums_mid = os.path.join(FIXTURES, "drums.mid")
    rc, out, err = run(exe, drums_mid, "--track", "3")
    check(rc == 4 and "该轨只有 192 个鼓件音" in err and "旋律在轨 2（24 音）" in err,
          "鼓轨写明鼓件音数，并指向音符最多的那条轨", err)
    check("文件里只有打击乐" not in err,
          "选中的是鼓轨，就不能说成「文件里只有打击乐」（文件里有 32 个旋律音）", err)

    group("[117] v1.117.0 --list-tracks 是整份文件的诊断，不受 --track 过滤")
    # 旧版拿过滤后的 data 去列轨道，两种翻车：
    #   ① `--track 2 --list-tracks` 把别的轨全写成「旋律 0 音」，而同一条列表
    #      里的鼓件数仍是全曲口径，自相矛盾；
    #   ② 选中的轨没有旋律时直接 exit 4，一行都不列——那正是最该看列表的时刻。
    rc, out, err = run(exe, drums_mid, "--track", "2", "--list-tracks")
    check(rc == 0, "--list-tracks 与 --track 同时给时正常退出", err)
    check('"Vocal"   旋律 8 音' in out,
          "别的轨音数仍按全曲统计（不再被过滤成 0 音）", out)
    check('"Piano"   旋律 24 音   乐器: 钢琴   ← 当前 --track' in out,
          "选中的那条轨单独标出「当前 --track」", out)

    rc, out, err = run(exe, drums_mid, "--track", "3", "--list-tracks")
    check(rc == 0 and "轨道列表" in out,
          "选中的是鼓轨也照样列出轨道（旧版直接 exit 4、一行不给）", err)
    check("--track 3 没有旋律音符" in out and "该轨只有 192 个鼓件音" in out,
          "顺手说明它为什么转不出来、旋律在轨几", out)
    check('"Drums"' in out and "← 当前 --track" in out,
          "鼓轨那行照样标出当前选择", out)

    rc, out, err = run(exe, drums_mid, "--track", "9", "--list-tracks")
    check(rc == 0 and "--track 9 不存在" in out and "实际只有 4 轨（0~3）" in out,
          "轨号越界时也先列完整张表，再说它不存在", out)

    # 一条轨混多个通道：转换层按通道拆声部，--track 只能整轨取，
    # 不说这句话用户没法解释「同一条轨里两种乐器」。
    trio_mid = os.path.join(FIXTURES, "voice_trio.mid")
    rc, out, err = run(exe, trio_mid, "--list-tracks")
    check(rc == 0 and "通道 0,1,2（3 个通道混在同一轨）" in out,
          "一轨三通道如实标注通道号", out)
    rc, out, err = run(exe, os.path.join(FIXTURES, "meter.mid"), "--list-tracks")
    check("通道 " not in out,
          "单通道轨不多印这句（老文件的列表逐字不变）", out)

    # format 2：转换默认只留第 0 段，但列表说的是整份文件，
    # 不给全曲解析的话第 1 段会变成「旋律 0 音」、连轨名都读不到。
    f2 = os.path.join(FIXTURES, "format2.mid")
    rc, out, err = run(exe, f2, "--list-tracks")
    check(rc == 0 and '"SongB"   旋律 8 音' in out,
          "format 2 的第二段也如实列出（默认只转第 0 段，但列表是整份文件）", out)
    rc, out, err = run(exe, f2, "--track", "0", "--list-tracks")
    check('"SongB"' in out,
          "format 2 指定 --track 0 时第 1 段也不会退化成没有轨名的空轨", out)

    group("[118] v1.118.0 同轨多通道逐个点名乐器")
    # 一条轨里 ch0=钢琴、ch1=小提琴：旧版只说「通道 0,1」加「乐器: 钢琴」，
    # 用户没法解释谱面里的小提琴从哪来。这里内联造一份最小 SMF，避免为
    # 一句诊断多添一份顶层素材（105 份回归素材的零回归基线保持不动）。
    def _vq118(n):
        o = [n & 0x7f]
        n >>= 7
        while n:
            o.insert(0, (n & 0x7f) | 0x80)
            n >>= 7
        return bytes(o)

    with tempfile.TemporaryDirectory(prefix="m2j-v1180-") as td:
        dual = bytearray()
        dual += _vq118(0) + b"\xff\x03\x03Duo"
        dual += _vq118(0) + b"\xc0\x00"          # 通道 0 钢琴
        dual += _vq118(0) + b"\xc1\x28"          # 通道 1 小提琴 (GM 40)
        dual += _vq118(0) + b"\x90\x3c\x5a" + _vq118(480) + b"\x80\x3c\x00"
        dual += _vq118(0) + b"\x91\x43\x5a" + _vq118(480) + b"\x81\x43\x00"
        dual += _vq118(0) + b"\xff\x2f\x00"
        dual_path = os.path.join(td, "dual.mid")
        with open(dual_path, "wb") as f:
            f.write(b"MThd" + struct.pack(">IHHH", 6, 1, 1, 480) +
                    b"MTrk" + struct.pack(">I", len(dual)) + bytes(dual))
        rc, out, err = run(exe, dual_path, "--list-tracks")
        check(rc == 0, "同轨双音色素材照常列出轨道", err[:200])
        check("各通道乐器: 通道 0 钢琴, 通道 1 小提琴" in out,
              "多通道轨逐个点名每个通道的乐器", out)
        check("乐器: 钢琴" in out and "旋律 2 音" in out,
              "主导乐器与音数照旧显示（既有字段不回退）", out)

    # 单通道轨一个字都不多印：老文件的列表逐字节不变。
    rc2, out2, _ = run(exe, os.path.join(FIXTURES, "meter.mid"), "--list-tracks")
    check("各通道乐器:" not in out2,
          "单通道轨不多印逐通道乐器（老文件逐字节不变）", out2)
    # 没有 0xC0 的多通道轨也不该凭空编一个乐器名。
    rc3, out3, _ = run(exe, os.path.join(FIXTURES, "voice_trio.mid"),
                       "--list-tracks")
    check(rc3 == 0 and "各通道乐器:" not in out3,
          "没有音色声明的多通道轨只报通道号，不编造乐器名", out3)

    group("[119] v1.119.0 鼓轨逐个点名被跳过的鼓件")
    drums119 = os.path.join(FIXTURES, "drums.mid")
    rc, out, err = run(exe, drums119, "--list-tracks")
    drum_line = next((ln for ln in out.splitlines() if '"Drums"' in ln), "")
    check(rc == 0 and "鼓轨 (跳过 192 鼓件音)" in drum_line,
          "原有「跳过 N 鼓件音」那句逐字保留，新清单另起一段", drum_line)
    check("鼓件: 开镲 64, 闭镲 64, 军鼓 32, 底鼓 32" in drum_line,
          "鼓件按次数降序列出中文名与次数", drum_line)
    check('"Vocal"   旋律 8 音   乐器: 钢琴' in out and
          '"Piano"   旋律 24 音   乐器: 钢琴' in out,
          "非鼓轨的列表行一个字不变", out)

    rc, out, err = run(exe, drums119, "--track", "3")
    check(rc == 4 and
          "该轨只有 192 个鼓件音（开镲、闭镲、军鼓、底鼓；简谱不支持鼓谱）" in err,
          "空轨提示说清是哪几种鼓，不再只报总数", err)

    rc, out, err = run(exe, os.path.join(FIXTURES, "meter.mid"), "--list-tracks")
    check("鼓件: 底鼓 6" in out,
          "只列实际出现的鼓件，不凭空补 GM 表里的其它鼓", out)

    # v1.120：完整诊断列全所有鼓件种类，默认 4 项的上限是给空轨提示的。
    # sysex_ch9_normal.mid 有 5 种鼓件，旧版报成「高音邦戈 1 等」，第 5 种
    # 被吞了；现在必须点出「高音阿哥哥」且整行没有「等」字。
    rc, out, err = run(exe, os.path.join(FIXTURES, "sysex_ch9_normal.mid"), "--list-tracks")
    check("高音阿哥哥 1" in out and "等" not in out,
          "--list-tracks 列全五种鼓件，不再用「等」吞掉末项", out)
    # v1.233：真正丢掉的鼓件音还是原来的口径（「鼓轨 (跳过 N 鼓件音)」/
    # 「旋律 N 音, 鼓件音 M」），只是数字改成逐颗数出来的丢弃数。
    rc, out, err = run(exe, os.path.join(FIXTURES, "bank_reset.mid"), "--list-tracks")
    check("旋律 6 音, 鼓件音 2" in out,
          "混合轨：6 个旋律音留下、2 个鼓件音丢掉（丢弃数与分类数一致）", out)

    # v1.121：没有 0xC0 的轨不再留一段空白。bank_no_program.mid 的两条旋律轨
    # 一个 Program Change 都没有，旧版诊断只有「旋律 N 音」，用户分不清是
    # 「文件没声明」还是「工具读不出」。
    rc, out, err = run(exe, os.path.join(FIXTURES, "bank_no_program.mid"), "--list-tracks")
    check(rc == 0 and out.count("乐器: 未指定（GM 默认为钢琴）") == 2,
          "没有 0xC0 的两条旋律轨都补上「未指定」与 GM 默认音色", out)
    cond_line = next((ln for ln in out.splitlines() if '"Conductor"' in ln), "")
    check(cond_line.strip().endswith("旋律 0 音"),
          "没有音符的指挥轨不补这一句（它本来就不发声）", cond_line)

    # 有 0xC0 的文件逐字节不变：默认值只在「没声明」时出现。
    rc, out, err = run(exe, os.path.join(FIXTURES, "parts.mid"), "--list-tracks")
    check("未指定" not in out and
          '"Vocal"   旋律 15 音   乐器: 长笛' in out,
          "每条轨都写了音色的文件一个字不变", out)

    # ---- [120] 轨名里的控制字符：终端与网页都不许原样带出 ----
    # 0x03 轨名是一串任意字节，没有「必须可见」这一说。旧版把它原样拼进
    # --list-tracks 与三端：换行把「一行一轨」的表撕成两行，ESC[31m 到终端
    # 上真的变红（终端转义注入），80 个汉字的名字把整行撑到 160 列。
    group("[120] v1.122.0 轨名里的控制字符不再原样进终端 / 网页")
    host = os.path.join(FIXTURES, "hostile_name.mid")
    rc, out, err = run(exe, host, "--list-tracks")
    check(rc == 0, "含恶意轨名的文件照常列出", err[:300])
    check(len([ln for ln in out.splitlines() if ln.startswith("  #")]) == 3,
          "三条轨还是三行：轨名里的换行没有把诊断表撕开", out)
    check("\x1b" not in out and "\x01" not in out and "\x7f" not in out,
          "诊断输出里没有裸 ESC / 0x01 / DEL（终端不会再执行那条 ANSI 序列）",
          repr(out))
    check("\\n" in out and "\\x1b[31m" in out and "\\x01" in out and
          "\\x7f" in out and '\\"Q\\"' in out,
          "换行 / ESC / 0x01 / DEL / 双引号都转成看得见的写法", out)
    long_line = next((ln for ln in out.splitlines() if "长" in ln), "")
    long_name = long_line.split('"')[1] if long_line.count('"') >= 2 else ""
    check(long_name.endswith("…") and len(long_name) == 41,
          "80 个字的名字截到 40 个字符并留省略号，不静默砍掉半个", long_name)
    check("小提琴" in long_line,
          "截断只影响轨名，同一行的乐器名照常显示", long_line)

    txtp120 = os.path.join(tmp, "hostile120.txt")
    rc, _, err = run(exe, host, "--output", txtp120)
    check(rc == 0, "文本谱导出成功", err[:300])
    raw120 = open(txtp120, "rb").read()
    check(b"\x1b" not in raw120 and b"\x01" not in raw120 and b"\x7f" not in raw120,
          "文本谱里没有裸控制字符（cat 到终端不会被 ANSI 序列劫持）")
    # 写文件时页眉那半句并进「1=C 大调 4/4 ♩=120 … 声部：…」这一行，
    # 所以按「含」而不是「以…开头」找。
    head120 = next((ln for ln in raw120.decode("utf-8").splitlines()
                    if "声部：" in ln), "")
    # 期望：换行被压成一个空格、ESC / 0x01 / DEL 丢掉，其余字节原样
    # （轨名里那个反斜杠是文件内容，不该被吞）。
    want120 = '声部：Line Break "Q" \\ [31mRED[0m END'
    check(want120 in head120,
          "页眉声部名压成单行：换行变空格、ESC 丢掉", head120)

    html120 = os.path.join(tmp, "hostile120.html")
    rc, _, err = run(exe, host, "--html", html120)
    check(rc == 0, "HTML 导出成功", err[:300])
    hraw120 = open(html120, "rb").read()
    check(b"\x1b" not in hraw120 and b"\x01" not in hraw120 and b"\x7f" not in hraw120,
          "HTML 源码里没有裸控制字符", repr(hraw120[:80]))
    # 网页页眉的「声部：」那一句必须与文本谱**逐字一致**：两端口径分叉时，
    # 同一个轨名会在命令行与网页上显示成两种样子。
    htext120 = hraw120.decode("utf-8")
    hit120 = htext120.find(want120)
    check(hit120 >= 0 and htext120[hit120:hit120 + len(want120)] == want120,
          "网页页眉与文本谱对同一个名字给出同一句话",
          htext120[max(0, hit120 - 10):hit120 + len(want120) + 10])

    xml120 = os.path.join(tmp, "hostile120.xml")
    rc, _, err = run(exe, host, "--musicxml", xml120)
    check(rc == 0, "MusicXML 导出成功", err[:300])
    try:
        ETC.fromstring(open(xml120, encoding="utf-8").read())
        xml_ok120 = True
    except ETC.ParseError as e:  # noqa: PERF203
        xml_ok120 = False
        err = str(e)
    check(xml_ok120, "控制字符一路丢干净，MusicXML 仍可被严格解析", err)

    # ---- 轨号超过 255：音符归属（v1.124）----
    # 解析器的 active 表把 (通道, 音高, 轨号) 压成一个 64 位 key，轨号原本只
    # 占低 8 位：第 256 条轨的同一个 (通道, 音高) 会和轨 0 撞成一个 key——
    # 轨 0 报「2 音」、轨 256 报「0 音」，--track 256 说「旋律在轨 0（2 音）」，
    # 全量转换的声部列表里干脆没有轨 256。现场拼一份 257 轨的 SMF：每条轨
    # 都在同一条通道、同一个 tick 上按同一个音高，最容易撞。
    group("[121] v1.124.0 轨号超过 255：音符归属不串轨")

    def _vlq(n):
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.append((n & 0x7F) | 0x80)
            n >>= 7
        return bytes(reversed(out))

    def _trk(events):
        body = b"".join(events)
        return b"MTrk" + struct.pack(">I", len(body)) + body

    body = [b"\x00\x90\x3c\x64",                      # tick 0 按下 C4
            _vlq(480) + b"\x80\x3c\x00",              # tick 480 抬手
            b"\x00\xff\x2f\x00"]                      # EOT
    many_midi = os.path.join(tmp, "many_tracks.mid")
    with open(many_midi, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 1, 257, 480) +
                b"".join(_trk(body) for _ in range(257)))

    rc, out, err = run(exe, many_midi, "--list-tracks")
    check(rc == 0, "257 条 MTrk 的文件照常列出", err[:300])
    rows = [ln for ln in out.splitlines() if ln.startswith("  #")]
    check(len(rows) == 257, "列表给出 257 行", str(len(rows)))
    check("共 257 轨" in out, "表头按真实块数报 257 轨",
          out.splitlines()[0] if out else "")
    bad_rows = [ln for ln in rows if "旋律 1 音" not in ln]
    check(not bad_rows,
          "257 条轨每轨都报「旋律 1 音」（旧实现轨 0 报 2 音、轨 256 报 0 音）",
          " / ".join(bad_rows[:3]))

    rc, out, err = run(exe, many_midi, "--track", "256")
    check(rc == 0, "--track 256 有音符可用（旧实现 exit 4 说无音符）", err[:300])
    check("共提取 1 个音符" in out and "声部：轨 256" in out,
          "第 256 轨拿到自己那 1 个音", out.splitlines()[:6])

    rc, out, err = run(exe, many_midi, "--track", "0")
    check(rc == 0 and "共提取 1 个音符" in out,
          "轨 0 只算自己那 1 个音（旧实现把轨 256 的并入，报 2 音）",
          out.splitlines()[:6])
    check("丢弃 256 个音符" in out,
          "按轨隔离如实说丢了别轨的 256 个音（旧实现只说 255）", out[:300])

    rc, out, err = run(exe, many_midi)
    phead = next((ln for ln in out.splitlines() if "声部：" in ln), "")
    check(rc == 0 and "轨 256" in phead,
          "全量转换的声部列表里有轨 256（旧实现只列到轨 255）", phead[:200])

    # ---- 巨额 delta 不翻负：坏文件不许铺出兆字节（v1.125）----
    # SMF 的 delta 上限是 4 字节 VLQ（0x0FFFFFFF）。解析循环旧写法
    # `absTick += (long)delta` 在 32 位 long 上累 18 次就跨过 2^31 翻负，
    # 负 tick 躲过「tick >= cap」这道单侧闸：152 字节的坏文件吐出 6.7 MB，
    # 其中一整行 6 712 937 字符，页眉还写「已截断 9 个越界音符」而谱里
    # 留着 4 个 tick 为 -1879048200 的幽灵音。
    group("[122] v1.125.0 巨额 delta 不翻负：坏文件不会铺出兆字节")

    def _huge_smf(n_notes, warmup=False):
        evs = []
        if warmup:                      # 轨首两对完全正常的音
            evs += [b"\x00\x90\x3c\x64", _vlq(480) + b"\x80\x3c\x00",
                    b"\x00\x90\x3e\x64", _vlq(480) + b"\x80\x3e\x00"]
        for i in range(n_notes):
            evs.append(b"\xff\xff\xff\x7f" + bytes([0x90, 60 + i, 100]))   # delta=0x0FFFFFFF
            evs.append(b"\xff\xff\xff\x7f" + bytes([0x80, 60 + i, 0]))
        evs.append(b"\x00\xff\x2f\x00")
        return b"MThd" + struct.pack(">IHHH", 6, 1, 1, 480) + _trk(evs)

    bad = os.path.join(tmp, "huge_delta.mid")
    with open(bad, "wb") as f:
        f.write(_huge_smf(9))
    check(os.path.getsize(bad) < 200,
          "坏文件只有 %d 字节（9 个音，每个 delta 都取 VLQ 上限）"
          % os.path.getsize(bad))

    rc, out, err = run(exe, bad)
    check(rc == 3 and "未提取到音符" in err,
          "9 个音的起点全在 512 小节之外 -> 如实报「未提取到音符」",
          "rc=%d err=%r" % (rc, err.strip()[:60]))
    check(out == "",
          "stdout 一个字节都没有（旧实现 6 717 312 字节、单行 6 712 937 字符）",
          "stdout %d 字节" % len(out))

    # 只写 8 个 delta 的孪生文件没跨过 2^31，旧实现也报「未提取到音符」。
    # 多加一个坏 delta 不该凭空变出音符——两个文件必须给同一个结论。
    ok8 = os.path.join(tmp, "huge_delta8.mid")
    with open(ok8, "wb") as f:
        f.write(_huge_smf(4))
    rc8, out8, _ = run(exe, ok8)
    check(rc8 == 3 and out8 == "",
          "8 个 delta（未跨 2^31）与 18 个 delta 结论一致：多写坏 delta 不「复活」音符",
          "rc=%d stdout=%d 字节" % (rc8, len(out8)))

    mix = os.path.join(tmp, "huge_delta_mixed.mid")
    with open(mix, "wb") as f:
        f.write(_huge_smf(9, warmup=True))
    rc, out, err = run(exe, mix)
    check(rc == 0, "前半正常、后半越界的文件照常出谱", err[:200])
    check("共提取 2 个音符" in out, "只有开头两个正常音出谱",
          out.splitlines()[:6])
    check("已截断 9 个越界音符" in out, "9 个越界音各计一次截断（2 + 9 = 事件总数）",
          out.splitlines()[:3])
    widest = max((len(ln) for ln in out.splitlines()), default=0)
    check(widest < 2000, "最长行 %d 字符（旧实现 6 712 937 字符）" % widest)
    check(len(out.encode("utf-8")) < 4096,
          "文本谱 %d 字节（旧实现 6 717 312 字节）" % len(out.encode("utf-8")))

    hmix = os.path.join(tmp, "huge_delta_mixed.html")
    rc, _, err = run(exe, mix, "--html", hmix)
    hsize = os.path.getsize(hmix) if os.path.exists(hmix) else -1
    check(rc == 0 and 0 < hsize < 60 * 1024,
          "HTML %d 字节（沿坏 tick 铺开就会是兆字节）" % hsize, err[:200])
    xmix = os.path.join(tmp, "huge_delta_mixed.xml")
    rc, _, err = run(exe, mix, "--musicxml", xmix)
    xsize = os.path.getsize(xmix) if os.path.exists(xmix) else -1
    check(rc == 0 and 0 < xsize < 20 * 1024,
          "MusicXML %d 字节" % xsize, err[:200])

    # SMF 规范：VLQ 最多 4 字节（28 位）。旧实现 while 一路吃、uint32 回绕：
    # 5 字节 VLQ 的真实 35 位值 0x1_0000_0005 被悄悄当成 5——delta 回绕成
    # 小值就凭空造音符（rc=0 正常出谱），meta / SysEx 长度回绕就吞掉真实
    # 事件字节，轨名变成二进制垃圾。现在 4 字节封顶，越界计损坏事件。
    group("[123] v1.126.0 VLQ 超过 4 字节：非法值不再回绕成合法时间")

    WRAP5 = b"\x90\x80\x80\x80\x05"    # 35 位 0x1_0000_0005，旧实现回绕成 5

    def _wrap5_smf(tail):
        evs = [b"\x00\x90\x3c\x64", _vlq(480) + b"\x80\x3c\x00"]
        evs += tail + [b"\x00\xff\x2f\x00"]
        return b"MThd" + struct.pack(">IHHH", 6, 1, 1, 480) + _trk(evs)

    # delta 回绕：基线 v1.125.0 实测「2 音符」且零诊断。
    d1 = os.path.join(tmp, "vlq_delta_wrap.mid")
    with open(d1, "wb") as f:
        f.write(_wrap5_smf([WRAP5 + b"\x90\x3e\x64"]))
    rc, out, err = run(exe, d1)
    check(rc == 0 and "共提取 1 个音符" in out,
          "非法 VLQ 之后的假音符不再出谱（旧实现凭空 2 个音符）",
          "rc=%d %s" % (rc, out.splitlines()[:4]))
    check("丢弃 1 个不完整事件" in out,
          "页眉如实计一次损坏事件", out.splitlines()[:3])

    # meta 长度回绕：旧实现轨名吞掉 note-on 头两字节，轨名变二进制垃圾。
    m1 = os.path.join(tmp, "vlq_meta_wrap.mid")
    with open(m1, "wb") as f:
        f.write(_wrap5_smf([b"\x00\xff\x03", WRAP5, b"\x90\x3c\x64"]))
    rc, out, err = run(exe, m1)
    check(rc == 0 and "共提取 1 个音符" in out,
          "回绕的 meta 长度不再吞真实事件字节",
          "rc=%d %s" % (rc, out.splitlines()[:4]))
    check("\x90" not in out and "[旋律轨]" in out,
          "轨名不再混进事件字节（旧实现轨名是二进制垃圾）",
          out.splitlines()[:6])

    # SysEx 长度回绕：同样停在本轨并计数。
    s1 = os.path.join(tmp, "vlq_sysex_wrap.mid")
    with open(s1, "wb") as f:
        f.write(_wrap5_smf([b"\x00\xf0", WRAP5,
                            b"\x7e\x7f\x09\xf7"]))
    rc, out, err = run(exe, s1)
    check(rc == 0 and "共提取 1 个音符" in out and "丢弃 1 个不完整事件" in out,
          "SysEx 长度 VLQ 越界停轨并计数",
          "rc=%d %s" % (rc, out.splitlines()[:4]))

    # 对照：4 字节前导零 VLQ 仍是合法编码，一个字节都不能误伤。
    l1 = os.path.join(tmp, "vlq_legal4.mid")
    with open(l1, "wb") as f:
        f.write(_wrap5_smf([b"\x00\xff\x03", b"\x80\x80\x80\x05",
                            b"hello"]))
    rc, out, err = run(exe, l1)
    check(rc == 0 and "[hello]" in out and "丢弃" not in out,
          "4 字节 VLQ 照常解析，轨名原样读出，零损坏计数",
          out.splitlines()[:6])

    # VLQ 半途被轨末截断（轨尾没有 EOT 兜底）：照旧计一次损坏事件
    # （旧实现靠「pos 越过轨尾」兜底，新实现从 ok 出参计数，行为一致）。
    t1 = os.path.join(tmp, "vlq_mid_trunc.mid")
    evs_t = [b"\x00\x90\x3c\x64", _vlq(480) + b"\x80\x3c\x00",
             b"\x80\x80"]                     # delta 只写一半，无 EOT
    with open(t1, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 1, 1, 480) + _trk(evs_t))
    rc, out, err = run(exe, t1)
    check(rc == 0 and "共提取 1 个音符" in out and "丢弃 1 个不完整事件" in out,
          "半途截断的 VLQ 照旧计一次损坏事件",
          "rc=%d %s" % (rc, out.splitlines()[:4]))

    # ±60 半音（CLI 上限）内仍可能推出 MIDI 音域：59-60 = -1、107+60 = 167。
    # 旧实现放任越界值流进下游：estimateKey 的音级权重表用负下标越界写栈
    # （-30 % 12 = -6，内存安全），MusicXML 的 <octave> 写出 12（规范 0~9），
    # 文本谱吐 12 个八度逗点。现在按整八度折回（音级不变），页眉如实计数。
    group("[124] v1.127.0 极端移调按八度折回：不再让越界音高流进下游")

    def _plain_smf(pitches, delta=480):
        evs = []
        for p in pitches:
            evs.append(b"\x00" + bytes([0x90, p, 100]))
        for p in pitches:
            evs.append(_vlq(delta) + bytes([0x80, p, 0]))
        evs.append(b"\x00\xff\x2f\x00")
        return b"MThd" + struct.pack(">IHHH", 6, 1, 1, 480) + _trk(evs)

    STEP_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}

    def _xml_pitches(path):
        s = open(path, encoding="utf-8").read()
        pairs = re.findall(
            r"<pitch><step>(\w+)</step>(?:<alter>(-?\d+)</alter>)?"
            r"<octave>(-?\d+)</octave>", s)
        return [((int(o) + 1) * 12 + STEP_PC[s0] + int(a or 0), int(o))
                for s0, a, o in pairs]

    # 高音 +60：107+60=167 -> 119；104+60=164 -> 116；100+60=160 -> 124。
    hi = os.path.join(tmp, "transpose_high.mid")
    with open(hi, "wb") as f:
        f.write(_plain_smf([100, 104, 107]))
    hxml = os.path.join(tmp, "transpose_high.xml")
    rc, out, err = run(exe, hi, "--transpose", "+60", "--musicxml", hxml)
    check(rc == 0 and "移调越界: 3 个音移调后越出 MIDI 音域" in out,
          "+60 把 3 个高音推出 MIDI 音域，页眉如实计数（旧实现零提示）",
          "rc=%d %s" % (rc, [l for l in out.splitlines() if "移调" in l]))
    hits = _xml_pitches(hxml)
    check(all(0 <= m <= 127 for m, _ in hits),
          "MusicXML 每个音都能映射回合法 MIDI 音高（旧实现 160/164/167）",
          str(sorted({m for m, _ in hits})))
    check(sorted({o for _, o in hits}) and max(o for _, o in hits) <= 9
          and min(o for _, o in hits) >= 0,
          "<octave> 全部落在规范 0~9（旧实现 12）",
          str(sorted({o for _, o in hits})))

    # 低音 -60：59-60=-1 -> 折回 11；其余 0/2/4/5 已在界内。
    lo = os.path.join(tmp, "transpose_low.mid")
    with open(lo, "wb") as f:
        f.write(_plain_smf([59, 60, 62, 64, 65]))
    lxml = os.path.join(tmp, "transpose_low.xml")
    rc, out, err = run(exe, lo, "--transpose", "-60", "--musicxml", lxml)
    check(rc == 0 and "移调越界: 1 个音移调后越出 MIDI 音域" in out,
          "-60 把 1 个低音推出 MIDI 音域，页眉如实计数",
          "rc=%d %s" % (rc, [l for l in out.splitlines() if "移调" in l]))
    hits = _xml_pitches(lxml)
    got = sorted({m for m, _ in hits})
    check(all(0 <= m <= 127 for m, _ in hits) and got == [12, 14, 16, 17, 23],
          "折回后的音集仍在 MIDI 音域内（-1 -> 11 后再由 XML 抬八度）",
          str(got))
    check(sorted(m % 12 for m in got) == [0, 2, 4, 5, 11],
          "抬八度只为绕开 <octave> 的 0~9 下界，音级一个不差",
          str(sorted(m % 12 for m in got)))
    # 计数按「写出的音符元素」算：跨小节切开的延音会各算一次，所以只核
    # 「有没有如实说这件事」，不锁死数字。
    check(re.search(r"MusicXML 折回: \d+ 个音低于 C0", out) is not None,
          "抬八度这件事照实说，不静默改谱面", out[:300])

    # 文本谱：折回后八度逗点回到可读范围（旧实现一口 12 个逗点）。
    rc, out, err = run(exe, lo, "--transpose", "-60")
    check(",,,,,,,,," not in out,
          "文本谱不再吐 9 个以上的八度逗点（旧实现 12 个）",
          [l for l in out.splitlines() if "," in l][:2])

    # 对照：±24 契约区不触发折回，页眉没有越界提示，移调量严格 +k。
    nm = os.path.join(tmp, "transpose_norm.mid")
    with open(nm, "wb") as f:
        f.write(_plain_smf([60, 86]))
    nxml = os.path.join(tmp, "transpose_norm.xml")
    rc, out, err = run(exe, nm, "--transpose", "+24", "--musicxml", nxml)
    hits = _xml_pitches(nxml)
    check(rc == 0 and "移调越界" not in out and
          sorted({m for m, _ in hits}) == [84, 110],
          "+24 在 MIDI 音域内照常精确平移、零折回提示",
          "rc=%d %s" % (rc, sorted({m for m, _ in hits})))

    # v1.129.0：--player 的自动停止必须按「本轮全部音符的最晚结束时刻」。
    # evts 按 start 排序，末尾事件未必最后结束：曲首 32 拍长音 + 第 21 拍起的
    # 1 拍短音，旧条件在 10.5 秒就停，长音 16 秒才完（探针实测差 5.5 秒）。
    group("[125] v1.129.0 播放器不再提前掐掉曲首长音")

    long_short = os.path.join(tmp, "player_long_then_short.mid")
    long_short_evs = [
        b"\x00\x90\x3c\x60",                                  # 0 拍起 C4
        _vlq(20 * 480) + b"\x90\x40\x60",                     # 20 拍起 E4
        _vlq(480) + b"\x80\x40\x00",                          # 21 拍停 E4
        _vlq(32 * 480 - 20 * 480 - 480) + b"\x80\x3c\x00",    # 32 拍停 C4
        b"\x00\xff\x2f\x00",
    ]
    with open(long_short, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) +
                _trk(long_short_evs))
    ph = os.path.join(tmp, "player_long_then_short.html")
    rc, out, err = run(exe, long_short, "--html", ph, "--player")
    check(rc == 0 and os.path.exists(ph),
          "长音 + 后接短音的样本正常出谱", "rc=%d %s" % (rc, err[:200]))
    if os.path.exists(ph):
        html = open(ph, encoding="utf-8").read()
        pm = re.search(r"var M2J_PLAY = (\{.*?\});\r?\n", html, re.S)
        play = json.loads(pm.group(1)) if pm else {}
        notes = play.get("notes") or []
        div = play.get("division") or 480
        ptempo = play.get("tempo") or [[0, 500000]]
        us = ptempo[0][1] if ptempo[0][1] > 0 else 500000

        def _psec(t):
            return t / div * us / 1e6

        ends = sorted(((_psec(n[0]), _psec(n[0] + max(n[1], 1)), n[2])
                       for n in notes), key=lambda x: (x[0], x[2]))
        check(len(ends) == 2 and ends[-1][1] < max(e[1] for e in ends) - 4,
              "样本确实触发旧缺陷：排序末尾比最晚结束早 5 秒以上",
              str([(round(a, 2), round(b, 2)) for a, b, _ in ends]))
        check("stopAt = 0;" in html and "if (e > stopAt) stopAt = e;" in html,
              "播放器按每个音符的结束时刻累计 stopAt")
        check("if (now > stopAt + 0.25)" in html,
              "自动停止条件改用 stopAt（全部音符的最晚结束时刻）")
        check("evts[evts.length - 1].end + 0.25" not in html and
              "now > evts.length" not in html,
              "旧的「末尾事件 / 事件个数」停止条件已移除")

    group("[126] v1.130.0 MusicXML 谱头速度与文本谱/HTML 同源")

    def _vlq126(n):
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.insert(0, (n & 0x7F) | 0x80)
            n >>= 7
        return bytes(out)

    # format 1：conductor 轨在 tick 0 先写 60 BPM 再写 120 BPM（同 tick 后写
    # 覆盖，生效速度应是 120）。旧实现只有 MusicXML 谱头取“第一个”= 60。
    _cond = (
        _vlq126(0) + b"\xff\x51\x03" + (1000000).to_bytes(3, "big") +  # 60 BPM
        _vlq126(0) + b"\xff\x51\x03" + (500000).to_bytes(3, "big") +   # 120 BPM（后写）
        _vlq126(0) + b"\xff\x2f\x00"
    )
    _mel = (
        _vlq126(0) + b"\x90\x3c\x64" +                          # C4 按下
        _vlq126(480) + b"\x80\x3c\x00" +                        # 抬手
        _vlq126(0) + b"\xff\x2f\x00"
    )
    dup_tempo = os.path.join(tmp, "same_tick_tempo.mid")
    with open(dup_tempo, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 1, 2, 480) +
                _trk([_cond]) + _trk([_mel]))
    rc, out, err = run(exe, dup_tempo)
    mtxt = re.search(r"♩=([0-9]+)", out)
    txt_bpm = int(mtxt.group(1)) if mtxt else -1
    check(rc == 0 and txt_bpm == 120,
          "文本谱曲首速度取同 tick 后写的 120", "rc=%d bpm=%d %s" % (rc, txt_bpm, err[:160]))

    xpath = os.path.join(tmp, "same_tick_tempo.xml")
    rc2, _, err2 = run(exe, dup_tempo, "--musicxml", xpath)
    xbpm = -1
    xbpm_sound = -1
    if os.path.exists(xpath):
        xtext = open(xpath, encoding="utf-8").read()
        mp = re.search(r"<per-minute>(\d+)</per-minute>", xtext)
        ms = re.search(r'<sound tempo="(\d+)"', xtext)
        xbpm = int(mp.group(1)) if mp else -1
        xbpm_sound = int(ms.group(1)) if ms else -1
    check(rc2 == 0 and xbpm == 120,
          "MusicXML 谱头 per-minute 取 120，不再是旧口径的 60",
          "rc=%d bpm=%d %s" % (rc2, xbpm, err2[:160]))
    check(xbpm_sound == xbpm and xbpm_sound == txt_bpm,
          "MusicXML sound tempo / per-minute / 文本谱三者速度一致",
          "sound=%d per-minute=%d text=%d" % (xbpm_sound, xbpm, txt_bpm))

    group("[127] v1.131.0 CC121 Reset All Controllers 释放踏板")

    def _vlq127(n):
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.insert(0, (n & 0x7F) | 0x80)
            n >>= 7
        return bytes(out)

    # 踩下延音踏板 -> 音 A 抬键 -> 释放(CC121 或 CC64=0) -> 尾部音 B 撑 maxTick。
    # 修复前 CC121 被跳过，A 延到曲尾；修复后与 CC64=0 一样在释放点收束。
    def _pedal_mid(release_cc):
        evs = [
            b"\x00\xb0\x40\x7f",                    # tick 0 踏板踩下
            b"\x00\x90\x3c\x64",                    # tick 0 音 A 起
            _vlq127(240) + b"\x80\x3c\x00",         # 音 A 抬键
            _vlq127(960) + release_cc,              # 释放点（绝对 tick 1200）
            _vlq127(240) + b"\x90\x3e\x64",         # 音 B 起
            _vlq127(240) + b"\x80\x3e\x00",         # 音 B 抬键
            b"\x00\xff\x2f\x00",
        ]
        return b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + _trk(evs)

    mid121 = os.path.join(tmp, "cc121_pedal.mid")
    mid64 = os.path.join(tmp, "cc64_pedal.mid")
    with open(mid121, "wb") as f:
        f.write(_pedal_mid(b"\xb0\x79\x00"))        # CC121
    with open(mid64, "wb") as f:
        f.write(_pedal_mid(b"\xb0\x40\x00"))        # CC64=0

    def _play_notes(mid, html):
        rc, out, err = run(exe, mid, "--html", html, "--player")
        if not (rc == 0 and os.path.exists(html)):
            return rc, out, err, []
        h = open(html, encoding="utf-8").read()
        pm = re.search(r"var M2J_PLAY = (\{.*?\});\r?\n", h, re.S)
        play = json.loads(pm.group(1)) if pm else {}
        return rc, out, err, play.get("notes") or []

    ph121 = os.path.join(tmp, "cc121.html")
    ph64 = os.path.join(tmp, "cc64.html")
    rc_a, out_a, err_a, n121 = _play_notes(mid121, ph121)
    rc_b, out_b, err_b, n64 = _play_notes(mid64, ph64)
    check(rc_a == 0 and rc_b == 0 and len(n121) == 2 and len(n64) == 2,
          "CC121 与 CC64=0 两样本都正常出谱（各 2 音）",
          "rc=%d/%d" % (rc_a, rc_b))
    a_dur = n121[0][1] if n121 else -1
    b_dur = n64[0][1] if n64 else -1
    # 旧版 CC121 被跳过时音 A 会拖到曲尾（maxTick=1680）；修复后与 CC64=0
    # 同为 960 tick（PLAY 的量化口径），关键是两者相等且明显未拖到曲尾。
    check(a_dur == b_dur and 0 < a_dur < 1680,
          "CC121 释放的音 A 时长与 CC64=0 一致，且未被拖到曲尾 1680",
          "cc121=%d cc64=%d" % (a_dur, b_dur))
    check("延音踏板：补长 1 个音（2 个踏板事件）" in open(ph121, encoding="utf-8").read(),
          "CC121 释放后诊断文字与标准踏板抬起同口径", err_a[:160])

    group("[128] v1.132.0 播放器曲首无 set_tempo 时不再整体偏移")
    # 曲首 0 无速度点，tick 960 才写 60BPM。旧 secAt 把首点当曲首速度，
    # 0..960 段被按 60BPM 换算，整首秒数偏移 +1 秒（权威 120BPM 默认）。
    late = os.path.join(tmp, "tempo_late.mid")
    late_evs = [
        b"\x00\x90\x3c\x60",                       # 0 拍起 C4
        _vlq(960) + b"\xff\x51\x03\x0f\x42\x40",   # tick 960 写 1000000us (60BPM)
        _vlq(960) + b"\x80\x3c\x00",               # tick 1920 停 C4
        b"\x00\xff\x2f\x00",
    ]
    with open(late, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + _trk(late_evs))
    lh = os.path.join(tmp, "tempo_late.html")
    rc, out, err = run(exe, late, "--html", lh, "--player")
    check(rc == 0 and os.path.exists(lh),
          "曲首无 set_tempo 的样本正常出谱", "rc=%d %s" % (rc, err[:200]))
    if os.path.exists(lh):
        html = open(lh, encoding="utf-8").read()
        pm = re.search(r"var M2J_PLAY = (\{.*?\});\r?\n", html, re.S)
        play = json.loads(pm.group(1)) if pm else {}
        ptempo = play.get("tempo") or [[0, 500000]]
        check(len(ptempo) >= 1 and ptempo[0][0] == 960,
              "PLAY 的 tempo 首点确实落在 tick 960（曲首无速度点）",
              "tempo=%s" % (ptempo[:3],))
        check("var out = [[0, 0.0, 500000.0]]" in html and
              "if (segs[mid][0] <= tick) lo = mid; else hi = mid;" in html,
              "播放器预编译速度分段表，曲首默认 500000us 且按段查找")
        check("var s = 0, prev = 0, us = tempo[0][1]" not in html,
              "旧的「首速度点当曲首速度」线性换算已移除")

    group("[129] v1.133.0 同 tick 多音符高亮不再被短音提前清掉")
    # 同一 tick 两个音、时长不同（480 vs 1920），它们共用 data-t，HTML 画成两列。
    # 旧 mark() 按事件逐个 push，短音 end 到就把两列 playing 全清，长音列提前熄灯。
    dup = os.path.join(tmp, "hl_sametick.mid")
    dup_evs = [
        b"\x00\x90\x48\x64",                  # tick0 起 C5
        b"\x00\x90\x30\x64",                  # 同 tick 起 C3（长音）
        _vlq(480) + b"\x80\x48\x00",          # tick480 停 C5
        _vlq(1440) + b"\x80\x30\x00",         # tick1920 停 C3
        b"\x00\xff\x2f\x00",
    ]
    with open(dup, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + _trk(dup_evs))
    dh = os.path.join(tmp, "hl_sametick.html")
    rc, out, err = run(exe, dup, "--html", dh, "--player")
    check(rc == 0 and os.path.exists(dh),
          "同 tick 多音符样本正常出谱", "rc=%d %s" % (rc, err[:200]))
    if os.path.exists(dh):
        dhtml = open(dh, encoding="utf-8").read()
        pm = re.search(r"var M2J_PLAY = (\{.*?\});\r?\n", dhtml, re.S)
        play = json.loads(pm.group(1)) if pm else {}
        notes = play.get("notes") or []
        by_start = {}
        for n in notes:
            by_start.setdefault(n[0], []).append(n[1])
        has_dup = any(len(ds) > 1 and len(set(ds)) > 1 for ds in by_start.values())
        check(has_dup, "PLAY 里确实有同 tick、不同时长的两个音",
              "notes=%s" % (notes[:4],))
        check("var cur = litAt[ev.tick];" in dhtml and
              "if (ev.end > cur.end) cur.end = ev.end;" in dhtml,
              "mark 按 tick 合并活跃项，熄灯时刻取最晚结束")
        check("delete litAt[active[i].tick];" in dhtml,
              "清除高亮时同步删掉 tick 索引")

    group("[130] v1.134.0 拍号落在小节中途时截短的小节标 implicit")
    # midbar_meter.mid：4/4 起，第 2880 tick 换成 6/8 —— 落点在第 2 小节
    # （[1920,3840)）第 3 拍，于是第 2 小节只剩 2 拍（960 tick）。barGridOf()
    # 有意在当前小节中间截断，让新拍号从事件 tick 起生效。旧版只给弱起小节
    # 标 implicit="yes"，这种被拍号截断的小节在 MusicXML 里时值总和（960）
    # 对不上它声明的 4/4（1920），导入器会补两拍休止把小节撑满。
    mm_mid = os.path.join(FIXTURES, "midbar_meter.mid")
    if not os.path.exists(mm_mid):
        check(False, "素材 midbar_meter.mid 存在（先跑 make_fixture.py）")
    else:
        mmx = os.path.join(tmp, "midbar_meter.xml")
        mtx = os.path.join(tmp, "midbar_meter.txt")
        rc, out, err = run(exe, mm_mid, "--musicxml", mmx, "--output", mtx)
        check(rc == 0 and os.path.exists(mmx),
              "变拍号截断素材正常出谱", "rc=%d %s" % (rc, err[:200]))
        if os.path.exists(mmx):
            mmxml = open(mmx, encoding="utf-8").read()
            check('<measure number="2" implicit="yes">' in mmxml,
                  "被拍号截断的小节标 implicit=\"yes\"")
            check(mmxml.count('implicit="yes"') == 1,
                  "只有截断的那一小节标 implicit（首节满拍不标）",
                  "count=%d" % mmxml.count('implicit="yes"'))
            m2 = re.search(r'<measure number="2"[^>]*>(.*?)</measure>',
                           mmxml, re.S)
            body = m2.group(1) if m2 else ""
            dur2 = 0
            for nb in re.findall(r"<note>(.*?)</note>", body, re.S):
                if "<chord/>" in nb:
                    continue
                dm = re.search(r"<duration>(\d+)</duration>", nb)
                if dm:
                    dur2 += int(dm.group(1))
            check(dur2 == 960,
                  "截断小节的时值总和 = 960 tick（2 拍），不再被撑成 4 拍",
                  "dur=%d" % dur2)
            m3 = re.search(r'<measure number="3"[^>]*>(.*?)</measure>',
                           mmxml, re.S)
            check(m3 is not None and
                  "<beats>6</beats><beat-type>8</beat-type>" in m3.group(1),
                  "6/8 从截断点之后的下一小节起生效（小节线不挪）")

    group("[131] v1.135.0 --soft-pedal-scale 与 --no-soft-pedal 不再静默冲突")
    # 旧版 main.cpp 先判 noSoftPedal 再赋 softPedalScale：两个一起给时
    # --no-soft-pedal 恒赢，用户给的系数无声消失（rc=0、零提示，输出与
    # 只给 --no-soft-pedal 逐字节相同）。与 --pickup/--no-pickup 同一类
    # 静默覆盖，v1.135.0 起在解析后、读 MIDI 前直接拒绝。
    sp_mid = os.path.join(FIXTURES, "soft_pedal.mid")
    sp_out = os.path.join(tmp, "pedal_conflict.txt")
    rc, out, err = run(exe, sp_mid, "--output", sp_out,
                       "--soft-pedal-scale", "0.5", "--no-soft-pedal")
    check(rc == 1, "系数 + --no-soft-pedal 被拒绝（rc=1）", "rc=%d" % rc)
    check("不能同时使用" in err and "--soft-pedal-scale" in err
          and "--no-soft-pedal" in err,
          "报错文案点名两个冲突选项", err.strip()[:160])
    check(not os.path.exists(sp_out), "拒绝发生在写盘之前（不留半份输出）")
    rc, out, err = run(exe, sp_mid, "--output", sp_out,
                       "--no-soft-pedal", "--soft-pedal-scale", "0.5")
    check(rc == 1, "换顺序同样拒绝（不是 last-wins）", "rc=%d" % rc)
    rc, out, err = run(exe, sp_mid, "--output", sp_out,
                       "--soft-pedal-scale", "0", "--no-soft-pedal")
    check(rc == 1, "系数取 0 也拒绝（不得因「0 等于关闭」放行）", "rc=%d" % rc)
    rc, out, err = run(exe, sp_mid, "--output", sp_out, "--no-soft-pedal")
    check(rc == 0, "只给 --no-soft-pedal 仍放行", "rc=%d %s" % (rc, err[:120]))
    rc, out, err = run(exe, sp_mid, "--output", sp_out,
                       "--soft-pedal-scale", "0.5")
    check(rc == 0, "只给 --soft-pedal-scale 0.5 仍放行",
          "rc=%d %s" % (rc, err[:120]))

    group("[132] v1.136.0 增强型 LRC 的逐字时间标签不再被当成歌词字")
    # 增强型 LRC（Enhanced LRC / A2 扩展）在行内用 <mm:ss.xx> 标每个字的时刻：
    #   [00:12.00]<00:12.00>你<00:12.40>好
    # 旧版把这串标签当歌词文字，于是谱面上印出 "<" "0" "0" ":" 一串假字，
    # 「共 N 字」从 8 撑到 36，还误报「这一段的字比旋律音多」。
    en_mid = os.path.join(FIXTURES, "karaoke.mid")
    en_lrc = os.path.join(FIXTURES, "enhanced.lrc")
    if not os.path.exists(en_lrc):
        check(False, "素材 enhanced.lrc 存在（先跑 make_fixture.py）")
    else:
        enh = os.path.join(tmp, "enhanced.html")
        rc, out, err = run(exe, en_mid, "--html", enh, "--lyrics", en_lrc)
        check(rc == 0, "增强型 LRC 正常出谱", "rc=%d %s" % (rc, err[:200]))
        if os.path.exists(enh):
            ebody = open(enh, encoding="utf-8").read()
            ewords = [w for w in re.findall(r"class='lyric'>([^<]*)<", ebody)
                      if w.strip()]
            check("".join(ewords) == "一二三四五六七八",
                  "HTML 谱面只有这 8 个歌词字，标签一个不剩",
                  "".join(ewords))
            check("<" not in "".join(ewords) and "&lt;" not in "".join(ewords),
                  "歌词列里没有尖括号残渣", "".join(ewords))
        check("没有音头可挂" not in out,
              "8 个字全部挂上音头，不再误报「字比旋律音多」", out[:200])
        check("歌词已加载: 2 行" in out, "两行歌词都读到了", out[:200])
        enx = os.path.join(tmp, "enhanced.xml")
        rc, out, err = run(exe, en_mid, "--musicxml", enx, "--lyrics", en_lrc)
        if rc == 0 and os.path.exists(enx):
            exml = open(enx, encoding="utf-8").read()
            etexts = "".join(re.findall(r"<text>([^<]*)</text>", exml))
            check(etexts == "一二三四五六七八",
                  "MusicXML 的 <text> 同样是这 8 个字", etexts)
            check("&lt;" not in exml and "<text>&lt;" not in exml,
                  "MusicXML 里没有转义后的尖括号残渣")

    group("[133] v1.137.0 和弦列的歌词不再被 HTML 吞掉")
    # pedal.mid 的主旋律轨本身就是和弦（两个三音和弦，共 6 个音符）。简谱里
    # 一列只有一个词位，MusicXML 把词写在整列的第一个音上，两端落点本就一致；
    # 但 HTML 的和弦分支一直把歌词参数写死成空串，于是命令行说「挂上 2 字」，
    # 谱面上一个字都没有——三端只剩 MusicXML 留着字。
    cl = os.path.join(tmp, "chord_lyric.lrc")
    with open(cl, "w", encoding="utf-8") as f:
        f.write("[00:00.00]甲乙\n")
    # sostenuto.mid 的主旋律只有 1 个音头，单独准备一字的歌词，免得「字比音多」
    cl1 = os.path.join(tmp, "chord_lyric1.lrc")
    with open(cl1, "w", encoding="utf-8") as f:
        f.write("[00:00.00]甲\n")
    for fname, lrc, expect, note in (
            ("pedal.mid", cl, "甲乙", "两个和弦列各一个字"),
            ("sostenuto.mid", cl1, "甲", "声部1 只有一个和弦列")):
        cmid = os.path.join(FIXTURES, fname)
        if not os.path.exists(cmid):
            check(False, "素材 %s 存在（先跑 make_fixture.py）" % fname)
            continue
        chtml = os.path.join(tmp, "chord_%s.html" % fname[:-4])
        cxml = os.path.join(tmp, "chord_%s.xml" % fname[:-4])
        rc, out, err = run(exe, cmid, "--lyrics", lrc,
                           "--html", chtml, "--musicxml", cxml)
        check(rc == 0, "%s 和弦轨 + 歌词正常出谱" % fname,
              "rc=%d %s" % (rc, err[:200]))
        check("没有音头可挂" not in out, "%s 的字全部挂上音头" % fname, out[:300])
        if os.path.exists(chtml) and os.path.exists(cxml):
            cbody = open(chtml, encoding="utf-8").read()
            chw = "".join(w for w in re.findall(r"class='lyric'>([^<]*)<", cbody)
                          if w.strip())
            cxt = "".join(re.findall(r"<text>([^<]*)</text>",
                                     open(cxml, encoding="utf-8").read()))
            check(chw == expect, "%s：HTML 的%s（旧版这里是空串）" % (fname, note), chw)
            check(chw == cxt, "%s 两端歌词逐字一致" % fname, (chw, cxt))
    # 用 --track 把一条纯和弦的伴奏轨当成主旋律轨时走的是同一条路径
    kt = os.path.join(tmp, "chord_track.html")
    rc, out, err = run(exe, os.path.join(FIXTURES, "karaoke.mid"),
                       "--track", "2", "--lyrics", cl, "--html", kt)
    check(rc == 0, "--track 指到纯和弦轨也能出谱", "rc=%d %s" % (rc, err[:200]))
    if os.path.exists(kt):
        kbody = open(kt, encoding="utf-8").read()
        kw = "".join(w for w in re.findall(r"class='lyric'>([^<]*)<", kbody)
                     if w.strip())
        check(kw == "甲乙", "--track 到和弦轨时歌词照样落位", kw)

    group("[134] v1.138.0 带词的同音不再合并")
    # retrigger.mid 的头两个音是同一个 C4、首尾相接，不带词时文本谱并成 `1 -`。
    # 简谱一列只有一个词位，第二个音自带音节时并进去，那个字就无处可放：
    # v1.138 先让 HTML 不合并，v1.185 让文本谱也读同一份歌词归属，三端一致。
    eight = os.path.join(tmp, "eight.lrc")
    with open(eight, "w", encoding="utf-8") as f:
        f.write("[00:00.00]一二三四五六七八\n")
    rt = os.path.join(FIXTURES, "retrigger.mid")
    if not os.path.exists(rt):
        check(False, "素材 retrigger.mid 存在（先跑 make_fixture.py）")
    else:
        rt_html = os.path.join(tmp, "retrig.html")
        rt_xml = os.path.join(tmp, "retrig.xml")
        rc, out, err = run(exe, rt, "--lyrics", eight,
                           "--html", rt_html, "--musicxml", rt_xml)
        check(rc == 0, "同音重复素材 + 8 字歌词正常出谱",
              "rc=%d %s" % (rc, err[:200]))
        check("1 1 3 4" in out and "1 - 3 4" not in out,
              "文本谱也保留两次同音起音（v1.185 起与 HTML/XML 同口径）",
              out[:200])
        if os.path.exists(rt_html) and os.path.exists(rt_xml):
            body = open(rt_html, encoding="utf-8").read()
            hw = [w for w in re.findall(r"class='lyric'>([^<]*)<", body) if w.strip()]
            xw = [w for w in re.findall(r"<text>([^<]*)</text>",
                                        open(rt_xml, encoding="utf-8").read()) if w.strip()]
            check(len(hw) == 8 and "".join(hw) == "一二三四五六七八",
                  "第二个音自带音节时不再合并，8 个字全部落位", "".join(hw))
            check(hw == xw, "两端歌词逐字一致（旧版 HTML 少「二」）", (hw, xw))
        # 不给歌词时合并照旧（零回归对照）
        plain_html = os.path.join(tmp, "retrig_plain.html")
        rc, out, err = run(exe, rt, "--html", plain_html)
        if os.path.exists(plain_html):
            pw = re.findall(r"class='lyric'>",
                            open(plain_html, encoding="utf-8").read())
            check(len(pw) == 7, "不带歌词时同音照旧合并（7 个词位）", len(pw))
    # sample.mid 第 3 小节也有一对同音，旧版 HTML 少最后一个「丈」
    smp = os.path.join(FIXTURES, "sample.mid")
    if os.path.exists(smp):
        long_lrc = os.path.join(tmp, "forty.lrc")
        with open(long_lrc, "w", encoding="utf-8") as f:
            f.write("[00:00.00]" + "".join(chr(0x4E00 + i) for i in range(40)) + "\n")
        s_html = os.path.join(tmp, "sample_lyric.html")
        s_xml = os.path.join(tmp, "sample_lyric.xml")
        rc, out, err = run(exe, smp, "--lyrics", long_lrc,
                           "--html", s_html, "--musicxml", s_xml)
        if os.path.exists(s_html) and os.path.exists(s_xml):
            hw = [w for w in re.findall(r"class='lyric'>([^<]*)<",
                                        open(s_html, encoding="utf-8").read()) if w.strip()]
            xw = [w for w in re.findall(r"<text>([^<]*)</text>",
                                        open(s_xml, encoding="utf-8").read()) if w.strip()]
            check(hw == xw and len(hw) == 15,
                  "sample.mid 两端 15 字逐字一致（旧版 HTML 少「丈」）", (hw, xw))

    group("[135] v1.139.0 同轨复调的副声部也要挂词")
    # track_pedal.mid 一条轨被延音踏板撑成 3 个声部（3+2+3 个音）。旧版把 8 个
    # 字全铺在「旋律轨的全部音头」上，却只给声部 1 印词：命令行报「挂上 8 字」，
    # 页面上只剩 3 个。倚音同理——它不占一列、却算了一个音头，整句词从那里
    # 往后错开一个音。
    tp = os.path.join(FIXTURES, "track_pedal.mid")
    if not os.path.exists(tp):
        check(False, "素材 track_pedal.mid 存在（先跑 make_fixture.py）")
    else:
        tp_lrc = os.path.join(tmp, "tp8.lrc")
        with open(tp_lrc, "w", encoding="utf-8") as f:
            f.write("[00:00.00]一二三四五六七八\n")
        tp_html = os.path.join(tmp, "tp.html")
        tp_xml = os.path.join(tmp, "tp.xml")
        rc, out, err = run(exe, tp, "--lyrics", tp_lrc,
                           "--html", tp_html, "--musicxml", tp_xml)
        check(rc == 0, "同轨复调素材 + 8 字歌词正常出谱", "rc=%d %s" % (rc, err[:200]))
        if os.path.exists(tp_html) and os.path.exists(tp_xml):
            tb = open(tp_html, encoding="utf-8").read()
            hw = [w for w in re.findall(r"class='lyric'>([^<]*)<", tb) if w.strip()]
            xw = [w for w in re.findall(r"<text>([^<]*)</text>",
                                        open(tp_xml, encoding="utf-8").read()) if w.strip()]
            rows = [b for b in tb.split("class='track'")[1:]
                    if any(w.strip() for w in re.findall(r"class='lyric'>([^<]*)<", b))]
            check(len(hw) == 8, "八个字一个不少（旧版只印声部1 上的 3 个）",
                  "".join(hw))
            check(sorted(hw) == sorted("一二三四五六七八"),
                  "八个字各出现一次，没有重复画", "".join(hw))
            check(len(rows) >= 2, "字确实铺到了副声部上（%d 行挂着词）" % len(rows))
            check(sorted(hw) == sorted(xw),
                  "两端字数与内容一致（行内顺序可因分块不同而异）", (hw, xw))
        # 倚音：overfull.mid 的 8 个音里有 1 个是倚音，它不占一列
        ov = os.path.join(FIXTURES, "overfull.mid")
        if os.path.exists(ov):
            ov_html = os.path.join(tmp, "ov.html")
            ov_plain = os.path.join(tmp, "ov_plain.html")
            rc, out, err = run(exe, ov, "--lyrics", tp_lrc, "--html", ov_html)
            run(exe, ov, "--html", ov_plain)
            if os.path.exists(ov_html) and os.path.exists(ov_plain):
                n1 = len(re.findall(r"class='lyric'>",
                                    open(ov_html, encoding="utf-8").read()))
                n0 = len(re.findall(r"class='lyric'>",
                                    open(ov_plain, encoding="utf-8").read()))
                check(n1 == n0, "倚音不多占词位（带词 %d / 不带词 %d）" % (n1, n0))
                hw = [w for w in re.findall(r"class='lyric'>([^<]*)<",
                                            open(ov_html, encoding="utf-8").read())
                      if w.strip()]
                check(len(hw) == 7, "7 个真音各一个字（旧版把词错到倚音上，只印 7 个却是错的字）",
                      "".join(hw))

    group("[136] v1.140.0 SMPTE 曲首同拍重复 tempo 取后写覆盖")
    # smpte_tempo0.mid 的 Conductor 轨在 tick 0 先写 60BPM，Vocal 轨同一 tick
    # 后写 120BPM。旧版取排序后的首项（60），division 折成 1000，500 tick 的
    # 四分音被印成八分音；与把同一份 MIDI 的 division 改成 500 的等价 PPQ
    # 文件相比，MusicXML 的 divisions / tempo / <type> 全都不一样。
    st0 = os.path.join(FIXTURES, "smpte_tempo0.mid")
    st0_lrc = os.path.join(FIXTURES, "smpte_tempo0.lrc")
    if not (os.path.exists(st0) and os.path.exists(st0_lrc)):
        check(False, "素材 smpte_tempo0.mid/.lrc 存在（先跑 make_fixture.py）")
    else:
        st0_html = os.path.join(tmp, "st0.html")
        st0_xml = os.path.join(tmp, "st0.xml")
        rc, out, err = run(exe, st0, "--lyrics", st0_lrc,
                           "--html", st0_html, "--musicxml", st0_xml)
        check(rc == 0, "SMPTE 同拍重复速度素材正常出谱", "rc=%d %s" % (rc, err[:200]))
        check("500 tick/拍（按 ♩=120 折算）" in out,
              "取后写的 120BPM 折出 500 tick/拍", out[:200])
        check("division=500" in out and "♩=120" in out and
              "division=1000" not in out and "♩=60" not in out,
              "诊断与谱头都不再报先写的 60BPM", out[:200])
        if os.path.exists(st0_xml):
            sx = open(st0_xml, encoding="utf-8").read()
            check("<divisions>500</divisions>" in sx and
                  '<sound tempo="120"/>' in sx,
                  "MusicXML 的 divisions 与 sound tempo 都是 500 / 120")
            check(sx.count("<type>quarter</type>") == 4 and
                  "<type>eighth</type>" not in sx and "<type>half</type>" not in sx,
                  "四个 500 tick 的音都是四分音符（旧版印成八分）")
        # 同一份字节流只改 MThd 的 division 字：SMPTE 与等价 PPQ 必须同谱。
        blob = bytearray(open(st0, "rb").read())
        check(blob[:4] == b"MThd" and len(blob) >= 14,
              "素材有标准 MThd 头可改 division")
        if blob[:4] == b"MThd" and len(blob) >= 14:
            ppq = os.path.join(tmp, "st0_equiv_ppq.mid")
            blob[12:14] = (500).to_bytes(2, "big")
            with open(ppq, "wb") as f:
                f.write(blob)
            pq_xml = os.path.join(tmp, "st0_ppq.xml")
            rc2, _, err2 = run(exe, ppq, "--lyrics", st0_lrc,
                               "--musicxml", pq_xml)
            check(rc2 == 0, "等价 PPQ 文件正常出谱", "rc=%d %s" % (rc2, err2[:200]))
            if rc == 0 and rc2 == 0 and os.path.exists(st0_xml) and os.path.exists(pq_xml):
                a = open(st0_xml, encoding="utf-8").read()
                b = open(pq_xml, encoding="utf-8").read()
                check(a == b, "SMPTE 修复后与等价 PPQ 的 MusicXML 逐字节一致")
        if os.path.exists(st0_html):
            hw = [w for w in re.findall(r"class='lyric'>([^<]*)<",
                                        open(st0_html, encoding="utf-8").read())
                  if w.strip()]
            check("".join(hw) == "一二三四",
                  "半秒四行歌词四个音头各挂一字", "".join(hw))

    group("[137] v1.141.0 合法 MIDI 音高 0 不再吞掉歌词")
    # HTML 单音列曾把 `n.pitch != 0` 当成「有音符」的门槛（早期渲染器拿
    # pitch 0 占位写休止符才有的规则）。现代实现里休止符单独成列，pitch 0
    # 只是合法的 C-1：命令行报「挂上 4 字」、MusicXML 写满 4 个 <text>，
    # HTML 却只剩后 3 个字。--transpose -60 把真曲子的 C4 折回 C-1 也一样。
    p0 = os.path.join(FIXTURES, "pitch0.mid")
    p0_lrc = os.path.join(FIXTURES, "pitch0.lrc")
    if not (os.path.exists(p0) and os.path.exists(p0_lrc)):
        check(False, "素材 pitch0.mid/.lrc 存在（先跑 make_fixture.py）")
    else:
        p0_html = os.path.join(tmp, "pitch0.html")
        p0_xml = os.path.join(tmp, "pitch0.xml")
        rc, out, err = run(exe, p0, "--lyrics", p0_lrc,
                           "--html", p0_html, "--musicxml", p0_xml)
        check(rc == 0, "pitch 0 素材正常出谱", "rc=%d %s" % (rc, err[:200]))
        if os.path.exists(p0_html) and os.path.exists(p0_xml):
            ph = open(p0_html, encoding="utf-8").read()
            px = open(p0_xml, encoding="utf-8").read()
            hw = [w for w in re.findall(r"class='lyric'>([^<]*)<", ph) if w.strip()]
            xw = [w for w in re.findall(r"<text>([^<]*)</text>", px) if w.strip()]
            check("".join(hw) == "甲乙丙丁",
                  "四个合法音高 0~3 各挂一字（旧版丢掉 pitch 0 的「甲」）",
                  "".join(hw))
            check("".join(xw) == "甲乙丙丁",
                  "MusicXML 同样是甲乙丙丁", "".join(xw))
            check(len(re.findall(r"class='lyric'>", ph)) == 4 and
                  "<span class='lyric'></span>" not in ph,
                  "HTML 四个词位都写成非空（旧版首列空着）")
            # 音高 0 是 C-1，MusicXML 的 <octave> 下界是 0（C0），格式里表示
            # 不了。v1.204.0 起按整八度折回成 C0 记谱，音级不变、不吞音。
            check("<pitch><step>C</step><octave>0</octave></pitch>" in px and
                  px.count("<note>") == 4,
                  "pitch 0 在 MusicXML 里折成 C0（合法八度，音级不变）")
        # 真曲子移调路径：sample.mid 的 C4 经 --transpose -60 折回 C-1，
        # 旧版 HTML 会把落在这两个音头上的字吞掉。
        sm = os.path.join(FIXTURES, "sample.mid")
        sl = os.path.join(FIXTURES, "sample.lrc")
        if os.path.exists(sm) and os.path.exists(sl):
            t_html = os.path.join(tmp, "sample_tr60.html")
            t_xml = os.path.join(tmp, "sample_tr60.xml")
            rc2, _, err2 = run(exe, sm, "--lyrics", sl, "--transpose", "-60",
                               "--html", t_html, "--musicxml", t_xml)
            check(rc2 == 0, "真曲子 --transpose -60 正常出谱",
                  "rc=%d %s" % (rc2, err2[:200]))
            if rc2 == 0 and os.path.exists(t_html) and os.path.exists(t_xml):
                th = open(t_html, encoding="utf-8").read()
                tx = open(t_xml, encoding="utf-8").read()
                tw = [w for w in re.findall(r"class='lyric'>([^<]*)<", th) if w.strip()]
                wx = [w for w in re.findall(r"<text>([^<]*)</text>", tx) if w.strip()]
                check(tw == wx and "风" in tw,
                      "移调折回 pitch 0 的字照常挂上（旧版 HTML 14 / XML 15）",
                      "html=%d xml=%d" % (len(tw), len(wx)))

    group("[138] v1.144.0 倚音不再吞掉它前面的休止列")
    # HTML 的倚音分支原来直接 continue，把小节开启与「倚音前面那段空拍」
    # 一起跳过：parts.mid 的 2 拍弱起只画出 1 拍、overfull.mid 第 3 小节
    # 少一个 0 列（5' 提前一拍、还被拉长成 3 拍），而文本谱 emitRestUntil
    # 与 MusicXML 都照实补。守两件事：倚音前的 0 列在，列数不多不少。
    for name, bar_index, want_cols, want_text in (
            ("parts.mid", 0, 2, "0 (7,)1"),
            ("overfull.mid", 2, 3, "0 (2')")):
        mid = os.path.join(FIXTURES, name)
        if not os.path.exists(mid):
            check(False, "素材 %s 存在（先跑 make_fixture.py）" % name)
            continue
        hh = os.path.join(tmp, name + ".html")
        rc, out, err = run(exe, mid, "--html", hh)
        check(rc == 0, "%s 正常出谱" % name, "rc=%d %s" % (rc, err[:200]))
        if not os.path.exists(hh):
            continue
        h = open(hh, encoding="utf-8").read()
        bars = h.split("<span class='measure'>")[1:]
        if bar_index >= len(bars):
            check(False, "%s 至少 %d 个小节" % (name, bar_index + 1),
                  "只有 %d 个" % len(bars))
            continue
        bar = bars[bar_index]
        cols = bar.count("<span class='note ")
        check(cols == want_cols,
              "%s 第 %d 小节 %d 列（旧版少一列）" % (name, bar_index + 1, want_cols),
              "实际 %d 列" % cols)
        check("<span class='num'>0</span>" in bar,
              "%s 第 %d 小节的空拍补成了 0 列" % (name, bar_index + 1))
        if "grace" in bar:
            r0, g0 = (bar.find("<span class='num'>0</span>"),
                      bar.find("class='grace'"))
            check(0 <= r0 < g0, "%s 的 0 列排在倚音之前" % name,
                  "rest=%d grace=%d" % (r0, g0))
        check(want_text in out,
              "%s 同一小节文本谱仍是 %s" % (name, want_text))

    group("[139] v1.145.0 --no-dynamics 不再抹掉 MusicXML 的速度")
    # 速度记号原来整块长在 emitDirections 里，而那个 lambda 的第一句是
    # `if (!expr.enabled()) return;`。于是关掉表情连速度轨一起没了：
    # midtempo.mid 的 <sound tempo> 4 -> 1（120→90→60→120 只剩谱头 120）、
    # tempo_ramp.mid 6 -> 1 且 rit./accel. 全丢，导进 MuseScore 一律按 120
    # 播到底，跟谱头印着的速度自相矛盾。txt / HTML 完全不受影响，只有
    # MusicXML 变——三端分歧就在这儿。
    # 守两件事：开 / 关表情抽出来的速度序列逐字相同；表情本身照旧被关掉。
    tempo_re = re.compile(r'<sound tempo="(\d+)"/>')
    for name in ("midtempo.mid", "tempo_ramp.mid", "sample.mid"):
        mid = os.path.join(FIXTURES, name)
        if not os.path.exists(mid):
            check(False, "素材 %s 存在（先跑 make_fixture.py）" % name)
            continue
        xa = os.path.join(tmp, name + ".on.xml")
        xb = os.path.join(tmp, name + ".off.xml")
        r1, _, e1 = run(exe, mid, "--musicxml", xa)
        r2, _, e2 = run(exe, mid, "--musicxml", xb, "--no-dynamics")
        check(r1 == 0 and r2 == 0, "%s 开 / 关表情都能出谱" % name,
              "rc=%d/%d %s%s" % (r1, r2, e1[:100], e2[:100]))
        if r1 != 0 or r2 != 0:
            continue
        a = open(xa, encoding="utf-8").read()
        b = open(xb, encoding="utf-8").read()
        ta, tb = tempo_re.findall(a), tempo_re.findall(b)
        check(ta == tb, "%s 关掉表情后速度序列一字不差" % name,
              "%r vs %r" % (ta, tb))
        if name == "midtempo.mid":
            check(tb == ["120", "90", "60", "120"],
                  "midtempo 的 120→90→60→120 全在（旧版只剩 120）", "%r" % (tb,))
        elif name == "tempo_ramp.mid":
            check(len(tb) == 6 and "<words>rit.</words>" in b
                  and "<words>accel.</words>" in b,
                  "tempo_ramp 的六条速度与 rit./accel. 全在（旧版 1 条、文字全丢）",
                  "%d 条 %r" % (len(tb), tb))
        else:
            check(a.count("<dynamics>") > 0 and b.count("<dynamics>") == 0,
                  "力度记号照旧被关掉（本轮只放行速度）",
                  "%d -> %d" % (a.count("<dynamics>"), b.count("<dynamics>")))
            check("Intro" in a and "Intro" not in b,
                  "段落名照旧被关掉（它本来就在 --no-dynamics 范围内）")

    group("[140] v1.146.0 MusicXML 短轨尾节补齐（各 part 等长）")
    # score-partwise 是矩形谱：各 <part> 的 <measure> 按「在自己 part 里的第几个」
    # 对齐，小节数必须相同。渲染循环按片段推进，某条轨提前没音了它的 part 就停在
    # 那儿——sample.mid 的 Pad 只有 3 小节，Vocal / Piano 有 4 个，导入后那条谱表
    # 末尾凭空少一节。前导 / 中间空小节本来就有补齐，尾节漏了。
    #
    # 守三件事：各 part 小节数相等；短轨补出来的尾节是整小节休止；文本谱不受影响
    # （尾部静音按设计不印，所以 Pad 仍是 3 行——两端各管各的格式约束）。
    def part_measures(xml):
        """{part_id: [小节号, ...]}"""
        out = {}
        for pm in re.finditer(r'<part id="([^"]+)">(.*?)</part>', xml, re.S):
            out[pm.group(1)] = re.findall(r'<measure number="([^"]+)"', pm.group(2))
        return out

    for name, want_bars, short_part in (("sample.mid", 4, "P3"),
                                        ("pedal_channels.mid", 3, "P1")):
        mid = os.path.join(FIXTURES, name)
        if not os.path.exists(mid):
            check(False, "素材 %s 存在（先跑 make_fixture.py）" % name)
            continue
        xo = os.path.join(tmp, name + ".parts.xml")
        r, _, e = run(exe, mid, "--musicxml", xo)
        check(r == 0, "%s 能导出 MusicXML" % name, "rc=%d %s" % (r, e[:120]))
        if r != 0:
            continue
        xml = open(xo, encoding="utf-8").read()
        pm = part_measures(xml)
        check(len(pm) >= 2, "%s 至少两个 part" % name, "%r" % (list(pm),))
        check(all(len(v) == want_bars for v in pm.values()),
              "%s 各 part 小节数都等于 %d（旧版长短不一）" % (name, want_bars),
              "%r" % ({k: len(v) for k, v in pm.items()},))
        if short_part in pm:
            body = re.search(r'<part id="%s">(.*?)</part>' % short_part,
                             xml, re.S).group(1)
            tail = re.findall(r'<measure number="[^"]+"[^>]*>.*?</measure>',
                              body, re.S)[-1]
            check('<rest measure="yes"/>' in tail and "<pitch>" not in tail,
                  "%s 的 %s 尾节是整小节休止" % (name, short_part), tail[:120])
        else:
            check(False, "%s 里应有 part %s" % (name, short_part))

        # 文本谱尾部静音按设计不印：Pad 仍是 3 行 / Piano 仍是 2 行
        to = os.path.join(tmp, name + ".parts.txt")
        run(exe, mid, "--output", to)
        lines = [l for l in open(to, encoding="utf-8").read().splitlines()
                 if l.endswith("|")]
        # sample：Vocal 4 + Piano 4 + Pad 3 = 11 行；pedal_channels：2 + 3 = 5 行
        want_txt = 11 if name == "sample.mid" else 5
        check(len(lines) == want_txt,
              "%s 文本谱行数不变（尾部静音不补小节）" % name,
              "%d 行，期望 %d" % (len(lines), want_txt))

    # 只导那条短轨时不该凭空多出小节：全曲末节按「参与渲染的轨」算，
    # 单轨谱里它就是最后一小节。
    xt = os.path.join(tmp, "sample.track3.xml")
    r, _, e = run(exe, os.path.join(FIXTURES, "sample.mid"),
                  "--musicxml", xt, "--track", "3")
    check(r == 0, "sample.mid --track 3 能导出", "rc=%d %s" % (r, e[:100]))
    if r == 0:
        pm = part_measures(open(xt, encoding="utf-8").read())
        check(all(len(v) == 3 for v in pm.values()),
              "--track 3 单轨导出仍是 3 小节（不补到 4）", "%r" % (pm,))

    group("[141] v1.147.0 内建自检 --verify（自洽性判据从 Python 收进产品）")
    # 各 part 等长、每小节时值守恒、小节号连续、part-list 自洽、短轨尾节是
    # 整小节休止、正文无 U+FFFD——这些判据此前只活在 tests/check_*.py 里，
    # 只有仓库自带的素材享受得到；用户拿自己的 MIDI 转出来的谱没人看。
    # 收进产品后同一套口径对任意输入都成立，而且数的是「已经生成的那份文本」
    # 而不是 writer 的中间量，writer 自己算错时照得出来。
    #
    # 这组只守两件事：判据在全部素材上零误报；加了开关不改变任何一个输出字节。
    vt = os.path.join(tmp, "verify")
    os.makedirs(vt, exist_ok=True)
    sample = os.path.join(FIXTURES, "sample.mid")

    r, out, err = run(exe, sample, "--verify")
    check(r == 0, "sample.mid --verify 通过（rc=0）", "rc=%d %s" % (r, err[:200]))
    check("输出自检通过" in out, "自检结论打到标准输出", out[-160:])
    check("3 个 part × 4 小节" in out, "报告带 part × 小节数", out[-160:])

    # 开关不许改产物：同一个输入，加不加 --verify 的文本谱 / MusicXML 必须逐字节相同。
    tv1 = os.path.join(vt, "a.txt")
    tv2 = os.path.join(vt, "b.txt")
    run(exe, sample, "--output", tv1)
    r2, _, e2 = run(exe, sample, "--output", tv2, "--verify")
    check(r2 == 0 and open(tv1, "rb").read() == open(tv2, "rb").read(),
          "--verify 不改变文本谱一个字节", "rc=%d %s" % (r2, e2[:120]))
    xv1 = os.path.join(vt, "a.xml")
    xv2 = os.path.join(vt, "b.xml")
    run(exe, sample, "--musicxml", xv1)
    r3, _, _ = run(exe, sample, "--musicxml", xv2, "--verify")
    check(r3 == 0 and open(xv1, "rb").read() == open(xv2, "rb").read(),
          "--verify 不改变 MusicXML 一个字节")

    # 弱起 / 被 0x58 截短的小节标了 implicit，本来就短，不该被误判成时值不守恒。
    r, out, _ = run(exe, os.path.join(FIXTURES, "pedal_channels.mid"), "--verify")
    check(r == 0 and "含 2 个弱起/截短小节" in out,
          "pedal_channels.mid 的弱起小节不误报", out[-160:])

    # --track 只留一条轨时，全曲末节跟着只剩三小节，自检统计要跟着走。
    r, out, _ = run(exe, sample, "--verify", "--track", "3")
    check(r == 0 and "1 个 part × 3 小节" in out,
          "--track 3 自检统计为 1 个 part × 3 小节", out[-160:])

    # --no-quantize 保留 MIDI 原始时长：小节里会出现 220 tick 这种非标准值，
    # 但各段相加仍必须正好等于小节长度（拆分休止符那套逻辑没被绕过）。
    r, out, _ = run(exe, sample, "--verify", "--no-quantize")
    check(r == 0, "--no-quantize 下小节时值仍守恒", "rc=%d %s" % (r, out[-160:]))

    bad = []
    for f in sorted(glob.glob(os.path.join(FIXTURES, "*.mid"))):
        rr, oo, ee = run(exe, f, "--verify")
        if rr == 5 or "输出自检发现" in (oo + ee):
            bad.append(os.path.basename(f))
    check(not bad, "全部素材 --verify 零问题",
          "%d 份有问题: %s" % (len(bad), bad[:6]))

    group("[142] v1.148.0 文本谱拍数守恒（判据进 C，基准是 BarGrid 不是页眉）")
    # 一小节印出来的拍数必须等于这一小节的拍号：读者按 token 数拍子，少印
    # 一拍后面每个音头都整体前移。这条判据此前只活在 tests/check_bar_beats.py
    # 里，而且拿「页眉那行摘要」当尺子——摘要与谱面一起错时它抓不到；现在
    # --verify 直接按 BarGrid 判，用户自己的 MIDI 也享受得到。
    # 这组守两件事：真实素材上零误报；--no-quantize 的近似记谱只提示不判错。
    r, out, err = run(exe, sample, "--verify")
    check(r == 0 and "文本谱核对" in out,
          "--verify 报出文本谱核对结论", out[-220:])
    check("文本谱核对 3 行 / 8 小节" in out and "每小节拍数守恒" in out,
          "报告带谱行数 / 小节数与守恒结论", out[-220:])

    # 弱起小节在网格里本身就短，按设计不判
    r, out, _ = run(exe, os.path.join(FIXTURES, "pickup.mid"), "--verify")
    check(r == 0 and "按设计不判" in out,
          "pickup.mid 的弱起小节不误报", out[-220:])

    # 变拍号截断小节（0x58 落在小节中间）同样不判
    r, out, _ = run(exe, os.path.join(FIXTURES, "midbar_meter.mid"), "--verify")
    check(r == 0 and "不守恒" not in out,
          "midbar_meter.mid 的截短小节不误报", out[-220:])

    # --bar-numbers 的小节号前缀 [3] 不能干扰判据（标记要整段剥掉）
    r, out, _ = run(exe, os.path.join(FIXTURES, "meter.mid"), "--verify",
                    "--bar-numbers")
    check(r == 0 and "不守恒" not in out,
          "--bar-numbers 的小节号前缀不影响判据", out[-220:])

    # --no-quantize 保留原始时值，记谱只能吸附到最近档：不满只作提示，
    # 退出码必须仍是 0（否则脚本里的 --verify 会被正常输入判死）
    r, out, _ = run(exe, os.path.join(FIXTURES, "humanized.mid"), "--verify",
                    "--no-quantize")
    check(r == 0 and "近似记谱" in out,
          "--no-quantize 的拍数不满只作提示（rc 仍 0）", out[-260:])
    r, out, _ = run(exe, sample, "--verify", "--no-quantize")
    check(r == 0 and "不守恒" not in out,
          "sample.mid --no-quantize 不误判为不守恒", out[-220:])

    # 全量素材：一条都不能报「不守恒」
    badv = []
    for f in sorted(glob.glob(os.path.join(FIXTURES, "*.mid"))):
        rr, oo, ee = run(exe, f, "--verify")
        if rr == 5 or "不守恒" in (oo + ee):
            badv.append(os.path.basename(f))
    check(not badv, "全部素材文本谱拍数守恒",
          "%d 份有问题: %s" % (len(badv), badv[:6]))

    group("[143] v1.149.0 八度点容器高度（3 个点起不再被压成薄片）")
    # CSS 的 .oct 写死 12px，正好塞两个点（5px×2 + 2px 间隙）。第三个点起
    # flex-shrink 把点压到不足 1px：音高 127 的 `5'''''` 五个点在浏览器里
    # 只剩一排亚像素薄片，八度记号等于被抹掉。修法是按整个声部最多的点数
    # 撑高容器；0/1/2 个点沿用 CSS 默认值，既有素材一个字节都不变。
    oe = os.path.join(FIXTURES, "octave_extremes.mid")
    r, out, _ = run(exe, oe)
    check(r == 0 and "5'''''" in out and "1,,,," in out,
          "octave_extremes.mid 印出五个上点与四个下点", out[-200:])
    with tempfile.TemporaryDirectory() as td:
        oh = os.path.join(td, "oe.html")
        rc2, _, _ = run(exe, oe, "--html", oh)
        html = open(oh, encoding="utf-8").read() if os.path.exists(oh) else ""
    oct_hi = re.findall(r"<span class='oct'([^>]*)>(.*?)</span>", html, re.S)
    oct_lo = re.findall(r"<span class='oct low'([^>]*)>(.*?)</span>", html, re.S)
    check(rc2 == 0 and len(oct_hi) == len(oct_lo) == 28,
          "28 列音符/休止都带上下八度点容器，实际: %d / %d"
          % (len(oct_hi), len(oct_lo)))
    check(all("height:33px" in a for a, _ in oct_hi),
          "五个上点的行里每一列都是 33px（含休止符的 0）")
    check(all("height:26px" in a for a, _ in oct_lo),
          "四个下点的行里每一列都是 26px")
    check(max(d.count("<i>") for _, d in oct_hi) == 5
          and max(d.count("<i>") for _, d in oct_lo) == 4,
          "点本身一个不少（上 5 / 下 4）")
    # 两个点以内的素材不许出现内联高度：既有 110 份素材的零回归靠这条守住
    with tempfile.TemporaryDirectory() as td:
        sh = os.path.join(td, "sample.html")
        run(exe, sample, "--html", sh)
        shtml = open(sh, encoding="utf-8").read() if os.path.exists(sh) else ""
    check("style='height:" not in shtml,
          "sample.mid 最多两个点，不写内联高度（零回归不动一个字节）")
    # 文本谱与 HTML 的点数同源：同一个 splitOctaveDots
    r, out, _ = run(exe, oe, "--verify")
    check(r == 0 and "文本谱核对" in out,
          "octave_extremes.mid 的文本谱拍数守恒", out[-200:])

    group("[144] v1.150.0 和弦叠写的八度点（2 个点起不再被压成薄片）")
    # 和弦的 tone 点是 4px + 1px 间隙，CSS 默认 8px 只够 1 个点；2 个点
    # 需要 9px，被压扁后八度记号看不见。按整列最大点数撑高。
    for mid in ("chords.mid", "harmony.mid", "modulation.mid",
                "pentatonic.mid", "pickup.mid"):
        with tempfile.TemporaryDirectory() as td:
            hp = os.path.join(td, "c.html")
            rc, _, _ = run(exe, os.path.join(FIXTURES, mid), "--html", hp)
            html = open(hp, encoding="utf-8").read() if os.path.exists(hp) else ""
        # 每个和弦列里所有 tone 的同类容器高度必须一致（行距均匀）
        ok = True
        for cm in re.finditer(
                r"<span class='note chordcol[^>]*>.*?<span class='stack'>(.*?)</span><span class='exts'",
                html[html.find("</style>"):], re.S):
            stack = cm.group(1)
            for kind in ("oct", "oct low"):
                pxset = set(re.findall(
                    r"<span class='" + kind + r"'[^>]*height:(\d+)px'", stack))
                if len(pxset) > 1:
                    ok = False
        check(rc == 0 and ok, "%s 每个和弦列内八度点容器同高" % mid,
              "rc=%d, html=%d bytes" % (rc, len(html)))
    # 至少有一份素材真的踩到 2 点，断言才会因素材被换掉而失败
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "c.html")
        run(exe, os.path.join(FIXTURES, "harmony.mid"), "--html", hp)
        hm = open(hp, encoding="utf-8").read() if os.path.exists(hp) else ""
    heights = set(re.findall(r"<span class='oct(?: low)?'[^>]*height:(\d+)px'", hm))
    check("9" in heights, "harmony.mid 的和弦 tone 撑到 9px（2 个点），实际高度: %s"
          % sorted(heights))
    # 点本身一个不少：和弦列里带 2 个点的 tone 仍画两个 <i>
    two_dot = re.search(
        r"<span class='oct low'[^>]*height:9px'>(<i></i><i></i>)</span>", hm)
    check(two_dot is not None, "9px 容器里仍是两个点（没有被裁掉）")

    group("[145] v1.151.0 连减时线随撑高的八度点下移（不再浮到数字上方）")
    # v1.149 把 .oct 撑到 33px 后，数字下移；.bgrp::after 的 top 若还按 CSS
    # 默认 12px 定位，减时线会浮到数字上方、画进八度点区。修复给 bgrp 写
    # --oct-h，减时线随数字下移。beam_octave.mid 两声部一高一低做正反对照。
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "b.html")
        rc, _, _ = run(exe, os.path.join(FIXTURES, "beam_octave.mid"),
                       "--html", hp, "--no-dynamics")
        html = open(hp, encoding="utf-8").read() if os.path.exists(hp) else ""
    body = html[html.find("</style>"):]
    check(rc == 0, "beam_octave.mid 导出成功")
    check("class='bgrp' style='--oct-h:33px'" in body,
          "高八度点声部的连减时线组带 --oct-h:33px")
    check("top:calc(var(--oct-h, 12px)" in html,
          "CSS 的减时线定位用 var(--oct-h) 回退 12px")
    # 高低两个声部各 4 个 bgrp：高音 4 个带属性，低音 4 个不带
    bgrp_tags = re.findall(r"<span class='bgrp[^>]*>", body)
    with_var = [t for t in bgrp_tags if "--oct-h" in t]
    without_var = [t for t in bgrp_tags if "--oct-h" not in t]
    check(len(with_var) >= 4, "高音声部的 bgrp 都带 --oct-h（≥4 组）",
          "实际 %d 组" % len(with_var))
    check(len(without_var) >= 4, "普通音高声部的 bgrp 都不带 --oct-h（零回归，≥4 组）",
          "实际 %d 组" % len(without_var))
    # 每个带属性的 bgrp 里，八度点容器高度与 --oct-h 的值必须一致。
    # 用 span 深度配对切出 bgrp 整块，再核块内 oct 高度。
    def bgrp_blocks(s):
        out = []
        i = 0
        while True:
            k = s.find("<span class='bgrp", i)
            if k < 0: break
            gt = s.find('>', k) + 1
            depth, j = 1, gt
            while j < len(s) and depth:
                op = s.find("<span", j)
                cl = s.find("</span>", j)
                if cl < 0: break
                if op != -1 and op < cl:
                    depth += 1; j = op + 5
                else:
                    depth -= 1; j = cl + 7
            out.append(s[k:j]); i = j
        return out
    consistent = True
    seen = 0
    for blk in bgrp_blocks(body):
        dm = re.search(r"<span class='bgrp' style='--oct-h:(\d+)px'>", blk)
        if not dm: continue
        seen += 1
        if ("height:%spx" % dm.group(1)) not in blk:
            consistent = False
    check(seen >= 4 and consistent,
          "每个 bgrp 的 --oct-h 与其内 oct 高度一致（减时线对准数字），核 %d 组" % seen)
    # 引号顺序不能畸形
    check("class='bgrp style=" not in body, "bgrp 属性引号正确，无畸形")

    group("[146] v1.152.0 大拍号整小节长音三端时值一致（HTML 不再吸附 6 拍）")
    # 12/4、8/4、16/4 整小节各一个长音。旧版 HTML durStyleOf 表最大 6 拍，
    # 把 12 拍吸附成 5 条线（=6 拍）；文本用 lround-1 条、XML 用精确 duration，
    # 三端分叉。修复后 HTML 也按 lround(beats)-1 条延长线输出。
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "lg.html")
        xp = os.path.join(td, "lg.xml")
        rc, out, _ = run(exe, os.path.join(FIXTURES, "longbar.mid"), "--no-dynamics")
        rh, _, _ = run(exe, os.path.join(FIXTURES, "longbar.mid"),
                       "--html", hp, "--no-dynamics")
        rx, _, _ = run(exe, os.path.join(FIXTURES, "longbar.mid"),
                       "--musicxml", xp, "--no-dynamics")
        html = open(hp, encoding="utf-8").read() if os.path.exists(hp) else ""
        xml = open(xp, encoding="utf-8").read() if os.path.exists(xp) else ""
    check(rc == 0 and rh == 0 and rx == 0, "longbar.mid 三端导出成功")
    hbody = html[html.find("</style>"):]
    # HTML：三个长音各画 拍数-1 条延长线（8->7、12->11、16->15）
    for numer in (8, 12, 16):
        want = "class='note whole' style='--n:%d'" % (numer - 1)
        check(want in hbody, "%d 拍长音 HTML --n=%d（不再吸附 6 拍）" % (numer, numer - 1))
    # 文本谱：每小节延长线数 = 拍数 - 1
    # 长音行：以数字音头开头（可带 [N/4] 拍号前缀），后跟 N-1 条延长线
    textline = [l for l in out.splitlines()
                if re.search(r"(?:^|\] )\d+'?\s+-", l)]
    for numer in (8, 12, 16):
        hit = [l for l in textline if l.count("-") == numer - 1]
        check(len(hit) >= 1, "文本谱 %d 拍长音有 %d 条延长线" % (numer, numer - 1))
    # XML：超长音切成 whole（4 拍）+ tie 链，每段 duration/type 严格一致
    # （12/4 一个 12 拍音 -> 3 段 whole，8/4 -> 2 段，16/4 -> 4 段）
    whole_durs = re.findall(r"<duration>1920</duration>", xml)
    tie_starts = xml.count('<tie type="start"/>')
    check(len(whole_durs) >= 3 + 2 + 4,
          "XML 超长音切成 whole 段（8/12/16 拍共 >=9 段）")
    check(tie_starts >= (1 + 2 + 3),
          "XML 超长音用 tie 链连接各 whole 段")
    check("<duration>5760</duration><tie" not in xml and
          "<duration>5760</duration><voice" not in xml,
          "XML 不再出现 12 拍单段 whole（duration/type 冲突）")

    group("[147] v1.153.0 段落名结构字符折叠（文本谱不造伪小节线）")
    # 段落名来自 MIDI 0x06 marker（文件内容），可含 | ] [ 与换行。旧版原样
    # 拼进文本谱的 `[名字] `：'|' 被当成小节线，']' 让标记提前收尾，自检
    # 把小节切开后两段都认不出，报「核对 0 小节却宣布守恒」的假通过。
    # 修复只在文本谱写入点折叠为全角，HTML/XML 各自的转义层保持原文。
    sf = os.path.join(FIXTURES, "section_struct.mid")
    with tempfile.TemporaryDirectory() as td:
        sh = os.path.join(td, "ss.html")
        sx = os.path.join(td, "ss.xml")
        rt, tout, terr = run(exe, sf, "--verify")
        rtv, tvout, _ = run(exe, sf, "--bar-numbers", "--verify")
        rh, _, _ = run(exe, sf, "--html", sh)
        rx, _, _ = run(exe, sf, "--musicxml", sx)
        sh_html = open(sh, encoding="utf-8").read() if os.path.exists(sh) else ""
        sx_xml = open(sx, encoding="utf-8").read() if os.path.exists(sx) else ""
    check(rt == 0 and rtv == 0 and rh == 0 and rx == 0,
          "section_struct.mid 三端 + --verify 导出成功")
    # 文本谱：四种结构字符都折叠；无半角 '|' 混进段落名（小节线本身仍是 '|'）
    for folded in ("Verse\uFF5CChorus", "Verse\uFF3DChorus", "Verse Chorus", "\uFF3BVerse"):
        check(folded in tout, "文本谱段落名折叠为可见写法: %s" % folded)
    check("Verse|Chorus" not in tout and "Verse]Chorus" not in tout,
          "文本谱段落名不含半角结构字符（伪小节线/提前收尾消失）")
    # --verify 真判到 4 小节（第 5 小节是末小节、按设计不判），不是 0 小节假通过
    m = re.search(r"文本谱核对 1 行 / (\d+) 小节", tvout)
    check(m is not None and int(m.group(1)) >= 4,
          "自检真判 >=4 小节，不再 0 小节假通过: %s" % (m.group(0) if m else "无"))
    check("输出自检通过" in tvout and "rc=0" not in terr,
          "section_struct.mid 自检通过（结构折叠后拍数守恒）")
    # 每行小节线数不因段落名里原有的 '|' 而变多（5 小节 = 5 条小节线）
    score_lines = [l for l in tout.splitlines() if l.strip().startswith(("[Verse", "[1]", "[2]"))]
    check(all(l.count("|") == 1 for l in score_lines if "[Verse" in l),
          "含段落名的谱行各只有 1 条小节线（无伪小节线）")
    # HTML/XML 保留原始竖线：' |' 在它们里没有语法含义，转义层照旧
    check("Verse|Chorus" in sh_html, "HTML 段落名保留原始竖线（htmlEscape 层未动）")
    check("Verse|Chorus" in sx_xml, "MusicXML 段落名保留原始竖线（xmlEscape 层未动）")

    group("[148] v1.154.0 内置歌词跳过倚音（第一个字不再挂在倚音上）")
    # 倚音是主音前的装饰，三个输出层都写成小字上标、不占一列。旧版
    # assignMidiLyrics 的音头表没跳过它，第一个字挂到倚音的音头上：谱面里
    # 那个字谁也印不出来，整句词往后错开一个音，而命令行仍报「全部挂上」
    # （分母分子都是 3，看不出问题）。对照 assignLyrics，v1.139.0 起那边
    # 就有这行过滤——两个入口口径不一致才是根因。
    gl = os.path.join(FIXTURES, "midi_lyric_grace.mid")
    with tempfile.TemporaryDirectory() as td:
        gh = os.path.join(td, "gl.html")
        gx = os.path.join(td, "gl.xml")
        rt, tout, terr = run(exe, gl, "--verify")
        rh, _, _ = run(exe, gl, "--html", gh)
        rx, _, _ = run(exe, gl, "--musicxml", gx)
        gh_html = open(gh, encoding="utf-8").read() if os.path.exists(gh) else ""
        gx_xml = open(gx, encoding="utf-8").read() if os.path.exists(gx) else ""
    check(rt == 0 and rh == 0 and rx == 0,
          "midi_lyric_grace.mid 三端 + --verify 导出成功")
    check("3 个音节" in (tout + terr), "识别出 3 个内置音节")
    check("没有音头可挂" not in (tout + terr),
          "三个字全部挂上（旧版同样不报这句，但谱面实际只印 2 字）")
    # 文本谱：倚音写成 `(1)` 小字上标、不占列，音头是 3 / 5 / 6 三个
    check(re.search(r"\(1\)3 5 6\s+\|", tout) is not None,
          "文本谱倚音不占列，只有 3 个音头: %r" %
          [ln for ln in tout.splitlines() if "|" in ln][:1])
    words = re.findall(r"class='lyric'>([^<]*)<", gh_html)
    check(words == ["春", "秋", "冬"],
          "HTML 歌词按音头顺序逐字落位（首字没被倚音吞掉）: %r" % (words,))
    xtexts = re.findall(r"<text>([^<]*)</text>", gx_xml)
    check(xtexts == ["春", "秋", "冬"],
          "MusicXML 歌词与 HTML 同序: %r" % (xtexts,))
    # 倚音吃掉 10 tick，第 1 小节的领头/收尾间隙是 20 / 460 tick——都拼不出
    # 标准时值（最小的 64 分音符要 30 tick）。旧版退回「最近档」，写出
    # <duration>20</duration><type>64th</type> 这种自相矛盾的写法；新版
    # 干脆不写 <type>（MusicXML 里它是可选的），只留 duration 推进游标。
    check(re.search(r"<duration>(?:20|460)</duration><voice>\d+</voice><type>", gx_xml) is None,
          "拼不出标准时值的间隙不写 <type>（不再与 <duration> 说两套话）")
    check("<type>64th</type>" not in gx_xml,
          "20 tick 不再被标成 64 分音符")

    group("[149] v1.155.0 时值表装不下的档位：三端按可记谱档位拆段")
    # 1.25 / 1.75 / 2.5 / 3.5 / 4.5 拍单一符号都写不出来（1.25 不是
    # 2^k×{1,1.5,1.75}，2.5 / 4.5 又超出延长线能加的整拍数）。旧版量化时
    # 把它们吸成 1 / 1.5 / 2 / 3 / 4 拍：5/16、7/16、9/8 拍号里「整小节
    # 一个音」每小节少 0.25~0.5 拍，`--verify` 只能报「拍数不守恒」——
    # 自检说了真话，但谱子是错的。新版量化保住原值，三端统一按可记谱
    # 档位拆段（文本 `1 -=`、HTML 续列、MusicXML 的 <tie>）。
    om = os.path.join(FIXTURES, "odd_meter.mid")
    with tempfile.TemporaryDirectory() as td:
        oh = os.path.join(td, "om.html")
        ox = os.path.join(td, "om.xml")
        rc_o, out_o, err_o = run(exe, om, "--verify")
        run(exe, om, "--html", oh)
        run(exe, om, "--musicxml", ox)
        om_html = open(oh, encoding="utf-8").read() if os.path.exists(oh) else ""
        om_xml = open(ox, encoding="utf-8").read() if os.path.exists(ox) else ""
    check(rc_o == 0, "odd_meter.mid 自检通过（旧版在 5/16、7/16、9/8 三处都报不守恒）",
          (out_o + err_o)[-400:])
    check("每小节拍数守恒" in out_o, "自检宣布每小节拍数守恒")
    check(re.search(r"核对 1 行 / 10 小节", out_o) is not None,
          "真判了 10 个小节（11 节里 1 节是末小节、按设计不判）")

    # 文本谱：三处拍号 + 4/4 切分，逐段记谱且段相加回到原时值。
    text = "\n".join(ln for ln in out_o.splitlines() if "|" in ln)
    check("1 -=" in text, "5/16 整小节音写作 `1 -=`（1 拍 + 续写十六分）")
    check("4. -=" in text, "7/16 整小节音写作 `4. -=`（附点四分 + 续写十六分）")
    check("1' - - - -_" in text, "9/8 整小节音写作 `1' - - - -_`（全音符 + 续写八分）")
    check("1 -= 2_. 3. -= 4=" in text,
          "4/4 切分音逐段记谱（1.25 + 0.75 + 1.75 + 0.25 正好 4 拍）")

    # HTML：续列用 '-' 头，带自己的减时线/延长线；11 小节共 13 个续列
    # （9 个整小节音各 1 个，4/4 两小节各 2 个）。
    dash_cols = om_html.count("<span class='num'>-</span>")
    check(dash_cols == 13, "HTML 续列 13 个（旧版一个都没有，1.25 拍只画 1 拍）: "
                           + str(dash_cols))
    check(om_html.count("class='note sixteenth'") == 12,
          "十六分续列 12 个（5/16、7/16 各 3 个，4/4 每小节 3 个）")
    check(om_html.count("class='note whole'") == 3,
          "9/8 首段是全音符")

    # MusicXML：duration 与 type/<dot> 必须严格一致，段间用 <tie> 连。
    seg = re.findall(r'<measure number="(\d+)">(.*?)</measure>', om_xml, re.S)
    check(len(seg) == 11, "MusicXML 11 小节，实际: " + str(len(seg)))
    want = {1: 600, 2: 600, 3: 600, 4: 840, 5: 840, 6: 840,
            7: 2160, 8: 2160, 9: 2160, 10: 1920, 11: 1920}
    nominal = {"whole": 1920, "half": 960, "quarter": 480, "eighth": 240,
               "16th": 120, "32nd": 60}
    bad = []
    for num, body in seg:
        tot = 0
        for nb in re.findall(r"<note>(.*?)</note>", body, re.S):
            d = int(re.search(r"<duration>(\d+)</duration>", nb).group(1))
            tot += d
            typ = re.search(r"<type>([^<]*)</type>", nb).group(1)
            dots = nb.count("<dot/>")
            if abs(nominal[typ] * (2 - 2.0 ** -dots) - d) > 1e-6:
                bad.append((num, typ, dots, d))
        if tot != want[int(num)]:
            bad.append((num, "小节总长", tot, want[int(num)]))
    check(not bad, "每小节 duration 之和等于拍号长度，且 duration 与 type/dot 严格一致: "
                   + repr(bad[:5]))
    check(om_xml.count('<tie type="start"/>') == 13 and
          om_xml.count('<tie type="stop"/>') == 13,
          "13 段续写都用 <tie> 连接")
    check("<rest/>" not in om_xml,
          "不再把缺的拍数补成休止（旧版 1.25 拍写成 1 拍音 + 0.25 拍休止）")

    group("[150] v1.156.0 页眉的调号来源不再把用户的选择记到 MIDI 文件头上")
    # 终端页眉从 v1.51 起就分三种说法：(MIDI调号) / (手动指定 D) / (MIDI调号，
    # 已随移调平移)。HTML 页眉却只看 data.keySig.valid——文件里有 0x59 就
    # 一律印「MIDI调号」——于是 `--key D` 之后终端说「手动指定 D」、导出的
    # HTML 说「MIDI调号」，同一份谱子的两处页眉互相打脸；无调号文件配
    # `--key D` 时更离谱，HTML 退回「自动猜测」，把人的选择说成机器猜的。
    tk = os.path.join(FIXTURES, "transpose_key.mid")
    hm = os.path.join(FIXTURES, "harmony.mid")

    def meta_of(*args):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "m.html")
            run(exe, tk, *args, "--html", p)
            s = open(p, encoding="utf-8").read() if os.path.exists(p) else ""
        m = re.search(r'<div class="meta">(.*?)</div>', s, re.S)
        return re.sub(r"<[^>]+>", "", m.group(1)) if m else ""

    plain_m = meta_of()
    tr_m = meta_of("--transpose", "2")
    key_m = meta_of("--key", "D")
    gong_m = meta_of("--gong", "D")
    oct_m = meta_of("--transpose", "12")

    check("MIDI调号" in plain_m and "手动指定" not in plain_m,
          "没改过调时页眉照旧写 MIDI调号: " + plain_m)
    check("MIDI调号，已随移调平移" in tr_m,
          "--transpose 2 后页眉点明调号已平移: " + tr_m)
    check("手动指定 D" in key_m and "MIDI调号" not in key_m,
          "--key D 后页眉不再谎称 MIDI调号: " + key_m)
    check("手动指定宫音 D" in gong_m and "MIDI调号" not in gong_m,
          "--gong D 后页眉同样改口: " + gong_m)
    check("MIDI调号" in oct_m and "已随移调平移" not in oct_m,
          "整八度移调不动调号，页眉也不谎称平移过: " + oct_m)

    # v1.162.0：--bar-numbers 只加文本谱的行首小节号。HTML 每个 .measure 本
    # 来就印 <span class='barno'>、MusicXML 每个 <measure> 本来就带 number，
    # 两者无条件显示小节号。旧文案说「--html 里不含小节号」与事实相反，
    # 用户导出后明明看到小节号、却被告知没有，还以为看错了文件。
    with tempfile.TemporaryDirectory() as td:
        b1 = os.path.join(td, "b1.html")
        b2 = os.path.join(td, "b2.html")
        r1, _, e1 = run(exe, hm, "--bar-numbers", "--html", b1)
        r2, _, e2 = run(exe, hm, "--output", os.path.join(td, "b.txt"),
                        "--bar-numbers", "--html", b2)
        same = (open(b1, "rb").read() == open(b2, "rb").read())
        html1 = open(b1, encoding="utf-8").read()
    check(r1 == 0 and "只作用于文本谱" in e1,
          "只要 HTML 时明确提示 --bar-numbers 不生效: " + e1.strip()[:120])
    check("不含小节号" not in e1 and "已自带小节号" in e1,
          "警告如实说 HTML/XML 已自带小节号，不再谎称不含: " + e1.strip()[:140])
    check(r2 == 0 and "只作用于文本谱" not in e2,
          "同时给了 --output 文本谱时不误报")
    check(same, "--bar-numbers 对 HTML 输出确实不产生差别")
    check("<span class='barno'>" in html1,
          "反向锁：HTML 确实自带小节号，文案「已自带」属实")

    group("[151] v1.157.0 四分三连音 / 变拍号吸附 / 增强 LRC / HTML 小节号自检")
    # ① 四分三连音每个 2/3 拍。旧版判据只认 1/3 体系，整组被当成附点八分，
    #    一小节四拍印成 4.25 拍（--verify 报「印出 4.25 拍 / 拍号应 4 拍」）。
    tq = os.path.join(FIXTURES, "triplet_quarter.mid")
    r, out, err = run(exe, tq)
    check(r == 0 and "3(" in out, "四分三连音在文本谱里成组标注 3(...)")
    check("4.25" not in err, "不再报「印出 4.25 拍」: " + err.strip()[:160])
    r, out, err = run(exe, tq, "--verify")
    check(r == 0 and "拍数守恒" in out, "四分三连音 --verify 通过（rc=0）",
          err.strip()[:160])
    with tempfile.TemporaryDirectory() as td:
        xp = os.path.join(td, "tq.xml")
        run(exe, tq, "--musicxml", xp)
        xml = open(xp, encoding="utf-8").read() if os.path.exists(xp) else ""
    check("<time-modification><actual-notes>3</actual-notes>" in xml and
          "<type>quarter</type>" in xml,
          "MusicXML 四分三连音写 quarter + 3:2 time-modification")

    # ② 0x58 写在小节线前 1 tick（3839）：必须吸附到 3840。旧版把第 2 小节
    #    截成 1919 tick，跨在边界上的音被拆出 40 tick 残片，谱面打出 `-%%`。
    mo = os.path.join(FIXTURES, "meter_offset.mid")
    r, out, err = run(exe, mo, "--verify")
    check(r == 0 and "拍数守恒" in out, "0x58 偏 1 tick 时 --verify 通过（rc=0）",
          err.strip()[:160])
    check("-%%" not in out and "%%" not in out.replace("1 2 3 4", ""),
          "没有 40 tick 残片打出的三十二分尾巴: " + out.strip()[:160])
    check("[5/16]" in out and "1 2 3 4" in out,
          "拍号从第 3 小节起按 5/16 划，前两小节仍是 4/4")

    # ③ 增强 LRC 里未闭合的 `<数字…:` 只丢标签本体，后面的正文必须留下。
    #    旧版「数字打头且出现过冒号」就 break：整行变成空行，控制台报
    #    「歌词已加载: 0 行」，用户以为歌词文件坏了。
    with tempfile.TemporaryDirectory() as td:
        lp = os.path.join(td, "open.lrc")
        with open(lp, "w", encoding="utf-8") as f:
            f.write("[00:01.00]<3 心:跳一下\n[00:03.00]前半<00:03.50后半\n")
        hp = os.path.join(td, "open.html")
        r, out, err = run(exe, tq, "--lyrics", lp, "--html", hp)
        html = open(hp, encoding="utf-8").read() if os.path.exists(hp) else ""
    check("歌词已加载: 2 行" in out, "两行 LRC 都算加载成功（不再吞成 0 行）",
          out.strip()[:160])
    for w in ("心", "跳", "后", "半"):
        check(w in html, "未闭合标签后面的字「%s」留在谱面上" % w)

    # ④ JSON 歌词的每个元素是一个字：CLI 提示不能说「N 行」。
    with tempfile.TemporaryDirectory() as td:
        jp = os.path.join(td, "l.json")
        with open(jp, "w", encoding="utf-8") as f:
            f.write('[{"start_beat":0,"text":"春"},'
                    '{"start_beat":1,"text":"风"}]')
        r, out, err = run(exe, tq, "--lyrics", jp,
                          "--musicxml", os.path.join(td, "l.xml"))
    check("歌词已加载: 2 字" in out, "JSON 歌词按「字」计数: " + out.strip()[:160])
    check("歌词已加载: 2 行" not in out, "JSON 歌词不再说成「行」")

    # ⑤ --verify 现在也看 HTML：导出 HTML 时报告里要写清楚两侧都查过。
    #    v1.215.0 起两侧各自按「真比过几对」说话，不再用一句「均连续」概括：
    #    MusicXML 从第 1 节起就有号，HTML 按设计不印首个号，同样 N 节时 HTML
    #    少一对——把两个数都印出来，读者才不会以为两边核了一样多。
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "s.html")
        r, out, err = run(exe, sample, "--html", hp, "--verify")
    check(r == 0 and out.count("对小节号连续") == 2,
          "--verify 一并核对 HTML 小节号（两侧各报各的对数）", out.strip()[-200:])

    group("[152] 不在 1/8 拍网格上的音头（晚进声部只能近似记谱）")
    og = os.path.join(FIXTURES, "offgrid_rest.mid")
    rc, out, err = run(exe, og, "--verify")
    check(rc == 0, "晚进声部的 --verify 通过（不再把整份文件判成缺陷）",
          err.strip()[:200])
    check("0 - - - 1=" not in out, "3.708 拍的休止不再印成 4 拍", out[:200])
    check("0 - - -_ -%% 1=" in out,
          "休止拆成 3.625 拍（0 - - -_ -%%），余量留成小洞", out[:200])
    check("4.25" not in out, "第 2 小节不再读出 4.25 拍")
    check("只能近似记谱" in out and "每小节拍数守恒" not in out,
          "报告说清「只能近似记谱」，不谎称每小节守恒", out[-260:])
    check("1/8 拍网格" in out, "提示写明成因（音头不在 1/8 拍网格上）")
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "og.html")
        xp = os.path.join(td, "og.xml")
        rc, out, err = run(exe, og, "--html", hp, "--musicxml", xp)
        html = open(hp, encoding="utf-8").read()
        xml = open(xp, encoding="utf-8").read()
    check(html.count("class='note whole'") == 1,
          "HTML 里只剩第 1 小节那一个整小节休止列（第 2 小节不再画 4 拍）")
    check("<duration>1780</duration>" in xml,
          "MusicXML 仍写真实时值 1780（三端里它最精确）")
    # 对照：网格上的素材不许被这条近似口径带偏。
    rc, out, err = run(exe, os.path.join(FIXTURES, "sample.mid"), "--verify")
    check(rc == 0 and "每小节拍数守恒" in out and "近似" not in out,
          "普通素材仍报「每小节拍数守恒」且没有近似提示", out[-200:])

    group("[153] 收尾休止的洞留在产生它的那一小节（不再漏给下一小节吸收）")
    rh = os.path.join(FIXTURES, "rest_hole_nextbar.mid")
    rc, out, err = run(exe, rh, "--verify")
    check(rc == 0, "跨小节休止洞的 --verify 通过", err.strip()[:200])
    check("0 - - - -%% #6 0_." in out,
          "第 6 小节：780 tick 的休止按最近档印成 4.125 拍，洞记在本小节",
          out[:300])
    check("0 - - - - -%% 6_." in out and "6_. -%%" not in out,
          "末小节不再多出一列 -%%（洞不再被下一小节的音头补偿吸收）",
          out[:300])
    check("1 小节只能近似记谱" in out,
          "报告如实说 1 小节只能近似记谱", out[-260:])

    group("[154] 连续三连音跨小节：每组 3 音独立开合（不再造跨行巨型 3(...)）")
    tc = os.path.join(FIXTURES, "triplet_crossbar.mid")
    rc, out, err = run(exe, tc, "--verify")
    check(rc == 0, "连续 12 组八分三连音的 --verify 通过", err.strip()[:200])
    check("每小节拍数守恒" in out and "[FAIL]" not in out,
          "中间行不再被读成 12 拍（文本谱拍数守恒）", out[-260:])
    rows = [l for l in out.splitlines() if "3(" in l and "|" in l]
    check(len(rows) == 3 and all(r.count("3(") == 4 and r.count(")") == 4
                                 for r in rows),
          "三行谱每行 4 组 `3(...) 3(...)`，没有跨行大组", repr(rows)[:300])
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "tc.html")
        xp = os.path.join(td, "tc.xml")
        rc, out2, err2 = run(exe, tc, "--html", hp, "--musicxml", xp)
        html = open(hp, encoding="utf-8").read()
        xml = open(xp, encoding="utf-8").read()
    measures = html.split("<span class='measure'")[1:]
    check(len(measures) == 3 and all(m.count("class='trip'") == 4
                                     for m in measures),
          "HTML 每小节 4 个「3」标记，与文本谱逐组对齐")
    check(xml.count("<time-modification>") == 36,
          "MusicXML 36 个音全部标三连音时值比",
          "实际 %d 个" % xml.count("<time-modification>"))

    group("[155] 倚音自身占用的 tick 计入自检偏差（记谱极限不再误报缺陷）")
    gh = os.path.join(FIXTURES, "grace_hole_dev.mid")
    rc, out, err = run(exe, gh, "--verify")
    check(rc == 0, "倚音 + 空隙样本的 --verify 通过", err.strip()[:200])
    check("[FAIL]" not in out and "只能近似记谱" in out
          and "每小节拍数守恒" not in out,
          "不再报「印出 3 拍 / 应 4 拍」，如实归入近似记谱", out[-300:])
    check("(#1)2_. (#1)2_. (#1)2_. (#1)2_." in out,
          "带升降号的倚音前缀 (#1) 仍逐列印出")
    check("1 小节拍数精确守恒" in out and "2 小节只能近似记谱" in out,
          "精确核过与只能近似的小节分开说", out[-300:])
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "gh.html")
        xp = os.path.join(td, "gh.xml")
        rc, out2, err2 = run(exe, gh, "--html", hp, "--musicxml", xp)
        html = open(hp, encoding="utf-8").read()
        xml = open(xp, encoding="utf-8").read()
    check(html.count("class='grace'") == 12,
          "HTML 仍有 12 个倚音小字标记（修复只动自检记账，不动谱面）",
          "实际 %d 个" % html.count("class='grace'"))
    check(xml.count("<measure number=") == 4, "MusicXML 仍是 4 小节")

    group("[156] 三连音组被小节线切开时括号就地闭合不跨行（半拍弱起）")
    # 半拍弱起让小节线切在 3 音组中间：旧版 `3(1 #1  |` 后接 `2 ) ...`，
    # 下一行段首的 ) 丢了 3(，读者读不懂，--verify 报 4.667 拍 / 应 4 拍。
    rc, out, err = run(exe, tc, "--pickup", "0.5", "--verify")
    check(rc == 0, "--pickup 0.5 下三连音谱 --verify 通过", err.strip()[:200])
    check("[FAIL]" not in out and "每小节拍数守恒" in out,
          "跨小节的组不再被读成 4.667 拍", out[-300:])
    rows = [l for l in out.splitlines() if "3(" in l and "|" in l]
    # v1.240.0：跨过小节线的组不再判三连音——弱起行那两颗音改按真实 tick
    # 记（`1=. #1%%` 正好 0.5 拍），带 3( 的谱行从 4 行降到 3 行；括号仍然
    # 逐个谱行配对。旧版印 `3(1 #1 )` = 2/3 拍，把 0.5 拍的弱起小节多印 1/6。
    # v1.347.0（#160）：手动弱起先落量化，归位按真网格跑——每根完整小节线
    # 都落在组边界上，v1.240.0 时代的「每根小节线各拆一组」只剩弱起行那一组
    # 仍按真实 tick 记，其余 11 组整组保留；行首的 `-%%` 碎尾随之消失。
    check(len(rows) == 3 and all(r.count("3(") == r.count(")") for r in rows),
          "每行 3( 与 ) 配对（括号不跨行），实际 %r"
          % [(r.count("3("), r.count(")")) for r in rows])
    check(all("3(1 #1 )" not in r for r in rows) and "-%%" not in out,
          "无跨线拆组 3(1 #1 )、行首无 -%% 碎尾（#160）")
    check(out.count("3(2 1 #1 )") == 11,
          "完整小节的三连音组整组保留（v1.240.0 拆 3 组 → 现整组 11，#160）")
    check(any("1=. #1%%" in l for l in out.splitlines()),
          "弱起行按真实 tick 记（1=. #1%% = 0.5 拍）")
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "tcp.html")
        xp = os.path.join(td, "tcp.xml")
        rc, out2, err2 = run(exe, tc, "--pickup", "0.5", "--html", hp, "--musicxml", xp)
        html = open(hp, encoding="utf-8").read()
        xml = open(xp, encoding="utf-8").read()
    # 12 组三连音里只有被弱起切进的 1 组降级走普通时值，其余 11 组（33 颗）
    # 都标 <time-modification>（v1.240.0 时代是 9 组 / 27 颗）。分段与 note
    # 总数不变。
    check(html.count("class='trip'") == 11,
          "HTML 三连音标记与文本端同一判据（实际 %d）" % html.count("class='trip'"))
    check(xml.count("<time-modification>") == 33,
          "MusicXML 与文本端同一判据：33 颗标三连音时值比（实际 %d）"
          % xml.count("<time-modification>"))

    group("[157] v1.180.0 CC121 清空 RPN 选择器（孤立 CC6 不再改弯音范围）")
    # RP-015：CC121 把 RPN/NRPN 选择器置 127/127，但已存参数值不变。
    # 旧实现只清三个踏板，RPN 还停在 0/0：其后孤立 CC6=12 被当成弯音灵敏度，
    # 满弯音的 C4 从 D（简谱 2）记成高八度的 C（简谱 1'）。
    def _rpn_mid(explicit_null):
        evs = [
            b"\x00\xb0\x65\x00", b"\x00\xb0\x64\x00",   # 选中 RPN 0
            b"\x00\xb0\x79\x00",                         # CC121
        ]
        if explicit_null:
            evs += [b"\x00\xb0\x65\x7f", b"\x00\xb0\x64\x7f"]
        evs += [
            b"\x00\xb0\x06\x0c",                         # 孤立 CC6=12
            b"\x00\xe0\x7f\x7f",                         # 满弯音
            b"\x00\x90\x3c\x64", _vlq127(480) + b"\x80\x3c\x40",
            b"\x00\xff\x2f\x00",
        ]
        return b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + _trk(evs)

    with tempfile.TemporaryDirectory() as td:
        # 两份文件用同名（不同子目录），HTML 的 <title> 才不会被文件名搅乱。
        dr = os.path.join(td, "r"); dc = os.path.join(td, "c")
        os.mkdir(dr); os.mkdir(dc)
        mr = os.path.join(dr, "cc121_rpn.mid")
        mc = os.path.join(dc, "cc121_rpn.mid")
        with open(mr, "wb") as f:
            f.write(_rpn_mid(False))
        with open(mc, "wb") as f:
            f.write(_rpn_mid(True))
        rc_r, out_r, err_r = run(exe, mr, "--key", "C")
        rc_c, out_c, err_c = run(exe, mc, "--key", "C")
        hr = os.path.join(dr, "out.html")
        hc = os.path.join(dc, "out.html")
        run(exe, mr, "--key", "C", "--html", hr)
        run(exe, mc, "--key", "C", "--html", hc)
        html_r = open(hr, encoding="utf-8").read()
        html_c = open(hc, encoding="utf-8").read()
    check(rc_r == 0 and rc_c == 0, "两份 RPN 样本都正常出谱",
          "rc=%d/%d %s" % (rc_r, rc_c, err_r[:120]))
    check("弯音范围" not in out_r,
          "CC121 后孤立 CC6 不再产生弯音范围设定", out_r[:200])
    check("2  |" in out_r and "1'" not in out_r,
          "满弯音音符记为 2（默认 ±2），不再错成 1'（±12）", out_r[-160:])
    check(out_r == out_c and html_r == html_c,
          "CC121 与显式 127/127 退出 RPN 三端逐字节同源")

    group("[158] v1.181.0 NRPN 选择器的 CC6 不改弯音范围")
    # CC6/38 是「当前选中参数」的数据入口：RPN 由 CC101/100 选，
    # NRPN 由 CC99/98 选。旧实现只跟踪 RPN，选过 NRPN 后 CC6=12 被
    # 当成 RPN 0 的弯音灵敏度，满弯音 C4 从 D 记成高八度的 C。
    def _nrpn_mid(explicit_null, nrpn_ctrl):
        evs = [
            b"\x00\xb0\x65\x00", b"\x00\xb0\x64\x00",   # 选中 RPN 0
            b"\x00\xb0\x06\x02",                         # 弯音范围 ±2
        ]
        if explicit_null:
            evs += [b"\x00\xb0\x65\x7f", b"\x00\xb0\x64\x7f"]
        evs += [
            bytes([0x00, 0xB0, nrpn_ctrl, 0x00]),        # 选 NRPN MSB/LSB
            b"\x00\xb0\x06\x0c",                         # NRPN 的 CC6=12
            b"\x00\xe0\x7f\x7f",                         # 满弯音
            b"\x00\x90\x3c\x64", _vlq127(480) + b"\x80\x3c\x40",
            b"\x00\xff\x2f\x00",
        ]
        return b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + _trk(evs)

    with tempfile.TemporaryDirectory() as td:
        dr = os.path.join(td, "r"); dc = os.path.join(td, "c")
        os.mkdir(dr); os.mkdir(dc)
        for sel in (99, 98):
            mr = os.path.join(dr, "nrpn%d.mid" % sel)
            mc = os.path.join(dc, "nrpn%d.mid" % sel)
            with open(mr, "wb") as f:
                f.write(_nrpn_mid(False, sel))
            with open(mc, "wb") as f:
                f.write(_nrpn_mid(True, sel))
            rc_r, out_r, err_r = run(exe, mr, "--key", "C")
            rc_c, out_c, err_c = run(exe, mc, "--key", "C")
            hr = os.path.join(dr, "out%d.html" % sel)
            hc = os.path.join(dc, "out%d.html" % sel)
            run(exe, mr, "--key", "C", "--html", hr)
            run(exe, mc, "--key", "C", "--html", hc)
            html_r = open(hr, encoding="utf-8").read()
            html_c = open(hc, encoding="utf-8").read()
            check(rc_r == 0 and rc_c == 0,
                  "CC%d 两份 NRPN 样本都正常出谱" % sel,
                  "rc=%d/%d %s" % (rc_r, rc_c, err_r[:120]))
            check("±12" not in out_r,
                  "CC%d 选中 NRPN 后孤立 CC6 不产生 ±12" % sel, out_r[:200])
            check("2  |" in out_r and "1'" not in out_r,
                  "CC%d 后满弯音音符记为 2，不再错成 1'" % sel, out_r[-160:])
            check(out_r == out_c and html_r == html_c,
                  "CC%d NRPN 与显式退出 RPN 三端逐字节同源" % sel)

    group("[159] v1.182.0 跨小节非整拍延续段的 HTML 拍数")
    # 4/4 里 tick1680（3.5 拍）起一个 1 拍音，被小节线 1920 切成 0.5 + 0.5。
    # 旧 HTML 把续段 llround 成 1 拍（quarter `-`），文本写 `-_`、XML 写
    # 240 tick + tie，HTML 该小节多出 0.5 拍。
    cross = (b"\x00\xff\x58\x04\x04\x02\x18\x08"           # 4/4
             b"\x8d\x10\x90\x3c\x40"                       # tick1680 NoteOn
             b"\x83\x60\x80\x3c\x00"                       # +480 NoteOff
             b"\x00\xff\x2f\x00")
    cross_mid = (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)
                 + _trk([cross]))
    with tempfile.TemporaryDirectory() as td:
        mid = os.path.join(td, "cross.mid")
        with open(mid, "wb") as f:
            f.write(cross_mid)
        rc, out, err = run(exe, mid, "--key", "C")
        hp = os.path.join(td, "cross.html")
        xp = os.path.join(td, "cross.xml")
        run(exe, mid, "--key", "C", "--html", hp)
        run(exe, mid, "--key", "C", "--musicxml", xp)
        html = open(hp, encoding="utf-8").read()
        xml = open(xp, encoding="utf-8").read()
    check(rc == 0, "跨小节续段样本正常出谱", err[:120])
    # 第 2 小节：HTML 里只有一个 0.5 拍的 eighth 续列，不能有整拍 quarter。
    bars = html.split("<span class='measure'")[1:]
    bar2 = bars[-1] if bars else ""
    check("class='note eighth'" in bar2 and "class='note quarter'" not in bar2,
          "跨小节 0.5 拍续段是 eighth 列，不是整拍 quarter", bar2[:200])
    check("1_" in out and "-_" in out,
          "文本谱同口径：音头与续段各带 0.5 拍后缀", out[-120:])
    check(xml.count("<duration>240</duration>") >= 2 and "<tie" in xml,
          "MusicXML 两段各 240 tick 且带 tie", xml[-300:])

    group("[160] v1.183.0 外部歌词时文本谱和弦与 HTML/XML 同一旋律轨")
    lt = os.path.join(FIXTURES, "lyric_track.mid")
    ll = os.path.join(FIXTURES, "lyric_track.lrc")
    with tempfile.TemporaryDirectory() as td:
        plain_txt = os.path.join(td, "plain.txt")
        lyr_txt = os.path.join(td, "lyric.txt")
        lyr_html = os.path.join(td, "lyric.html")
        lyr_xml = os.path.join(td, "lyric.xml")
        rc0, out0, err0 = run(exe, lt, "--key", "C", "--output", plain_txt)
        rc1, out1, err1 = run(exe, lt, "--key", "C", "--lyrics", ll,
                              "--output", lyr_txt, "--html", lyr_html,
                              "--musicxml", lyr_xml)
        plain = open(plain_txt, encoding="utf-8").read()
        with_words = open(lyr_txt, encoding="utf-8").read()
        html = open(lyr_html, encoding="utf-8").read()
        xml = open(lyr_xml, encoding="utf-8").read()
    check(rc0 == 0 and rc1 == 0, "lyric_track 有无歌词都正常出谱",
          "%d/%d %s %s" % (rc0, rc1, err0[:120], err1[:120]))
    check("[Acc] (24 音符) · 和弦: 3 个" in plain,
          "无歌词时文本谱和弦标在 Acc 轨", plain[:160])
    # v1.196.0 起声明数改成「这条谱行真画出去的」：Vox 只唱 2 小节，第 4 个
    # 和弦（D7sus4/C）落在它收尾之后的伴奏区，文本谱与 HTML 按设计不补尾休止，
    # 那里一个字符都不印，所以声明从 4 改成 3。旧值 4 是修复前的谎报。
    check("[Vox] (6 音符) · 和弦: 3 个" in with_words,
          "外部歌词时文本谱和弦改标在 Vox 轨，且声明数与谱面一致", with_words[:200])
    check("[Acc] (24 音符) · 和弦" not in with_words,
          "外部歌词时文本谱不再把和弦留在 Acc 轨", with_words[:200])
    check("春" not in with_words,
          "文本谱仍不印歌词，只借歌词选旋律轨", with_words[:200])
    vox_h = html.find("<h3>Vox")
    vox_end = html.find("<h3>", vox_h + 1)
    vox_html = html[vox_h:vox_end] if vox_h >= 0 and vox_end > vox_h else ""
    check(vox_html.count("class='chordx'") == 3,
          "HTML 三条和弦全部落在 Vox 轨",
          "count=%d" % vox_html.count("class='chordx'"))
    p2 = xml.find('<part id="P2">')
    p3 = xml.find('<part id="P3">')
    vox_xml = xml[p2:p3] if p2 >= 0 and p3 > p2 else ""
    # v1.196.0：整小节休止的小节过去在 XML 里只有一个 <rest measure="yes"/>，
    # chordsByBar 一个都不用；现在补出来，人声轨补到全曲末节的那两小节也跟着
    # 写和弦，于是从 3 变 4（文本谱仍只声明画得到的 3 个，见上一组）。
    check(vox_xml.count("<harmony>") == 4,
          "MusicXML 四条 <harmony> 全部落在 Vox 轨（含补出来的尾节）",
          "count=%d" % vox_xml.count("<harmony>"))

    group("[161] v1.184.0 纯文本谱也按 --lyrics 选旋律轨")
    lt = os.path.join(FIXTURES, "lyric_track.mid")
    ll = os.path.join(FIXTURES, "lyric_track.lrc")
    with tempfile.TemporaryDirectory() as td:
        only_txt = os.path.join(td, "only.txt")
        both_txt = os.path.join(td, "both.txt")
        rc_a, out_a, err_a = run(exe, lt, "--key", "C",
                                 "--lyrics", ll, "--output", only_txt)
        rc_b, out_b, err_b = run(exe, lt, "--key", "C",
                                 "--lyrics", ll, "--output", both_txt,
                                 "--html", os.path.join(td, "both.html"))
        only = open(only_txt, encoding="utf-8").read()
        both = open(both_txt, encoding="utf-8").read()
    check(rc_a == 0 and rc_b == 0,
          "lyric_track 纯文本/带 HTML 都正常出谱",
          "%d/%d %s %s" % (rc_a, rc_b, err_a[:120], err_b[:120]))
    check("不会把歌词印进文本谱" in err_a and "只作用于旋律轨" in err_a,
          "警告如实说明歌词不印但影响选轨", err_a[:240])
    check("文本谱会忽略它" not in err_a,
          "警告不再谎称文本谱忽略歌词", err_a[:240])
    check("歌词已加载: 6 行" in out_a,
          "纯文本模式也解析并报告歌词", out_a[:200])
    check("[Vox] (6 音符) · 和弦: 3 个" in only,
          "纯文本模式和弦挂到歌词对齐的 Vox 轨，且声明数与谱面一致", only[:200])
    check(only == both,
          "只出文本与同时出 HTML 的文本谱逐字节同源",
          "only=%s both=%s" % (only[:100], both[:100]))

    group("[162] v1.185.0 同音不同字不被文本谱合并")
    sp = os.path.join(FIXTURES, "same_pitch_lyric.mid")
    with tempfile.TemporaryDirectory() as td:
        sp_txt = os.path.join(td, "sp.txt")
        sp_html = os.path.join(td, "sp.html")
        sp_xml = os.path.join(td, "sp.xml")
        rc, out, err = run(exe, sp, "--key", "C", "--output", sp_txt,
                           "--html", sp_html, "--musicxml", sp_xml)
        txt = open(sp_txt, encoding="utf-8").read()
        html = open(sp_html, encoding="utf-8").read()
        xml = open(sp_xml, encoding="utf-8").read()
    check(rc == 0, "same_pitch_lyric 三端正常导出", "%d %s" % (rc, err[-200:]))
    check("1 1 2 3" in txt and "1 - 2 3" not in txt,
          "文本谱保留两次同音起音，不再并成一颗长音", txt[:200])
    check("<span class='lyric'>甲</span>" in html and
          "<span class='lyric'>乙</span>" in html,
          "HTML 两个字各挂各的音头", html[:200])
    check("<text>甲</text>" in xml and "<text>乙</text>" in xml,
          "MusicXML 两个字各挂各的音头", xml[:200])

    group("[163] v1.185.0 倚音弯音与 XML/试听同音高")
    gb = os.path.join(FIXTURES, "grace_bend.mid")
    with tempfile.TemporaryDirectory() as td:
        gb_txt = os.path.join(td, "gb.txt")
        gb_html = os.path.join(td, "gb.html")
        gb_xml = os.path.join(td, "gb.xml")
        rc, out, err = run(exe, gb, "--key", "C", "--player",
                           "--output", gb_txt, "--html", gb_html,
                           "--musicxml", gb_xml)
        txt = open(gb_txt, encoding="utf-8").read()
        html = open(gb_html, encoding="utf-8").read()
        xml = open(gb_xml, encoding="utf-8").read()
    check(rc == 0, "grace_bend 三端正常导出", "%d %s" % (rc, err[-200:]))
    check("(3)" in txt and "(2)" not in txt,
          "文本谱倚音写弯后 E（3）而不是裸 D（2）", txt[:200])
    check("<span class='grace'>3</span>" in html,
          "HTML 倚音列写弯后音高", html[:200])
    check("<grace/><pitch><step>E</step>" in xml,
          "MusicXML 倚音仍是弯后 E", xml[:200])
    check('"notes":[[20,40,64,1,90]' in html,
          "试听数据里的倚音也是 E4", html[:300])
    # v1.234.0：弯音是电平，不是脉冲。这份素材里 0xE0 只发了一次（tick 20，
    # 满弯 +2 半音），之后没有任何复位——旧实现只认「音符区间内」的事件，
    # 于是 7 颗主音全按源音高记（C4/G4/A4…），而任何播放器都响高一个全音。
    check("(3)2 0 #4 5" in txt,
          "文本谱主音也按保持弯音记（旧版 `(3)1 0 3 4`）", txt[:200])
    check("<step>D</step><octave>4</octave>" in xml and
          "<step>C</step><octave>4</octave>" not in xml,
          "MusicXML 主音记成 D4，不再有停在源音高的 C4", xml[:200])
    check('"notes":[[20,40,64,1,90],[40,480,62,1,90]' in html,
          "试听数据里的主音同样抬到 D4（旧版 60 = C4）", html[:300])

    group("[164] v1.186.0 歌词改选旋律轨后和弦检测排除人声")
    lc = os.path.join(FIXTURES, "lyric_chord.mid")
    lclrc = os.path.join(FIXTURES, "lyric_chord.lrc")
    with tempfile.TemporaryDirectory() as td:
        lc_txt = os.path.join(td, "lc.txt")
        lc_html = os.path.join(td, "lc.html")
        lc_xml = os.path.join(td, "lc.xml")
        lc_plain = os.path.join(td, "lc_plain.txt")
        rc, out, err = run(exe, lc, "--key", "C", "--lyrics", lclrc,
                           "--output", lc_txt, "--html", lc_html,
                           "--musicxml", lc_xml)
        lc_text = open(lc_txt, encoding="utf-8").read()
        lc_html_text = open(lc_html, encoding="utf-8").read()
        lc_xml_text = open(lc_xml, encoding="utf-8").read()
        rc_plain, _, _ = run(exe, lc, "--key", "C", "--output", lc_plain)
        lc_plain_text = open(lc_plain, encoding="utf-8").read()
    check(rc == 0, "lyric_chord 三端正常导出", "%d %s" % (rc, err[-200:]))
    check("F#dim" not in lc_text and "F#dim" not in lc_html_text and
          "F#dim" not in lc_xml_text,
          "贴 LRC 后三端都不再把 Vox 的 F# 算进和弦",
          "txt=%s html=%s xml=%s" % (lc_text[:120], lc_html_text[:120],
                                     lc_xml_text[:120]))
    check("[Vox]" in lc_text and "[C]" in lc_text and "[F]" in lc_text,
          "文本谱在 Vox 轨标出 C / F", lc_text[:240])
    check("chordx'>C" in lc_html_text and "chordx'>F" in lc_html_text,
          "HTML 和弦标记同步为 C / F", lc_html_text[:200])
    check("<root-step>F</root-step>" in lc_xml_text,
          "MusicXML 和弦根音同步为 F", lc_xml_text[:200])
    check(rc_plain == 0 and "F#dim" in lc_plain_text,
          "不给歌词的对照组仍保留旧旋律轨下的 F#dim",
          lc_plain_text[:200])

    group("[165] v1.187.0 量化合并音头后歌词落位数跟着降")
    ql = os.path.join(FIXTURES, "quant_lyric.mid")
    qllrc = os.path.join(FIXTURES, "quant_lyric.lrc")

    def lyric_span_count(html_path):
        html = open(html_path, encoding="utf-8").read()
        return len([m for m in re.findall(
            r"<span class='lyric'>([^<]*)</span>", html) if m])

    with tempfile.TemporaryDirectory() as td:
        q_on = os.path.join(td, "q_on.html")
        q_off = os.path.join(td, "q_off.html")
        rc_on, out_on, err_on = run(exe, ql, "--key", "C", "--lyrics", qllrc,
                                    "--html", q_on)
        rc_off, _, err_off = run(exe, ql, "--key", "C", "--lyrics", qllrc,
                                 "--no-quantize", "--html", q_off)
        n_on = lyric_span_count(q_on)
        n_off = lyric_span_count(q_off)
    check(rc_on == 0 and rc_off == 0, "quant_lyric 两次导出都成功",
          "%d/%d %s" % (rc_on, rc_off, (err_on + err_off)[-200:]))
    check(n_on == 5, "量化开：246 与 240 并成一格，谱面只印 5 个字", str(n_on))
    check(n_off == 6, "量化关：6 个音头各承一个字，谱面印 6 个字", str(n_off))
    check("时值量化" in out_on,
          "量化开时 CLI 如实报告修正了多少个音符", out_on[:200])

    group("[166] v1.190.0 同轨复调三连音 MusicXML 逐声部检测不漏标")
    pt = os.path.join(FIXTURES, "poly_triplet.mid")
    with tempfile.TemporaryDirectory() as td:
        pt_xml = os.path.join(td, "pt.xml")
        pt_html = os.path.join(td, "pt.html")
        rc_pt, _, err_pt = run(exe, pt, "--musicxml", pt_xml)
        rc_ph, _, _ = run(exe, pt, "--html", pt_html)
        rc_t, txt_pt, _ = run(exe, pt)
        xml_pt = open(pt_xml, encoding="utf-8").read()
        html_pt = open(pt_html, encoding="utf-8").read()
    check(rc_pt == 0 and rc_ph == 0 and rc_t == 0, "poly_triplet 三种输出都成功",
          "%d/%d/%d %s" % (rc_pt, rc_ph, rc_t, err_pt[-200:]))
    tm_count = xml_pt.count("<time-modification>")
    d16_count = xml_pt.count("<type>16th</type><dot/>")
    check(tm_count == 6,
          "两组复调三连音都写 3:2 time-modification（共 6 个音）", str(tm_count))
    check(d16_count == 0, "第一组不再被写成附点十六分", str(d16_count))
    check(txt_pt.count("3(") == 2, "文本谱两组 3(...)", str(txt_pt.count("3(")))
    check(html_pt.count("class='trip'") == 2,
          "HTML 两组三连音标记，与文本/XML 同源",
          str(html_pt.count("class='trip'")))

    group("[167] v1.191.0 外部歌词让位说明 CLI 与网页同源")
    kar = os.path.join(FIXTURES, "karaoke.mid")
    enh = os.path.join(FIXTURES, "enhanced.lrc")
    phrase = "外部歌词优先，MIDI 内置歌词已让位"
    rc_y, out_y, err_y = run(exe, kar, "--lyrics", enh)
    rc_n, out_n, _ = run(exe, kar)
    rc_off, out_off, _ = run(exe, kar, "--no-midi-lyrics", "--lyrics", enh)
    check(rc_y == 0 and phrase in out_y,
          "CLI 外部歌词覆盖内置歌词时逐字说明让位", (out_y or err_y)[-240:])
    check(rc_n == 0 and phrase not in out_n,
          "不贴外部歌词时不说让位", out_n[:200])
    check(rc_off == 0 and phrase not in out_off and "已忽略 MIDI 内置歌词" in out_off,
          "关掉内置歌词后不再声称有词让位", out_off[:240])

    group("[168] v1.194.0 同 tick 的极短音不再当倚音，长音不许被吞")
    og = os.path.join(FIXTURES, "onset_grace.mid")
    with tempfile.TemporaryDirectory() as td:
        og_xml = os.path.join(td, "og.xml")
        og_html = os.path.join(td, "og.html")
        rc_ox, _, err_ox = run(exe, og, "--musicxml", og_xml)
        rc_oh, _, _ = run(exe, og, "--html", og_html)
        rc_ot, txt_og, _ = run(exe, og, "--verify")
        xml_og = open(og_xml, encoding="utf-8").read()
        html_og = open(og_html, encoding="utf-8").read()
    check(rc_ox == 0 and rc_oh == 0 and rc_ot == 0,
          "onset_grace 三种输出都成功", "%d/%d/%d %s" % (rc_ox, rc_oh, rc_ot,
                                                        err_ox[-200:]))
    # 第 1 小节 tick 0 上是「极短 F4 + 4 拍 G4」，旧版把 F4 当倚音后整组跳过，
    # 这一小节退化成整小节休止 `0 - - -`，XML 里一个音都没有。
    check("0 - - -" not in txt_og,
          "第 1 小节不再退化成整小节休止（旧版丢音）", txt_og[-260:])
    check("(1 音符)" in txt_og and "4%%" in txt_og,
          "极短音仍在谱面上（单列一条谱行）", txt_og[-260:])
    first_measure = xml_og.split("<measure number=\"2\"")[0]
    check("<octave>4</octave></pitch><duration>1920</duration>" in first_measure,
          "MusicXML 第 1 小节保住 4 拍长音 G4", first_measure[-300:])
    check(xml_og.count("<pitch>") == 4,
          "MusicXML 四颗音一颗不少", str(xml_og.count("<pitch>")))
    # HTML：主声部 3 小节 + 极短音那条谱行 1 小节 = 4 个 .measure；
    # 第 1 小节必须印出 G4（旧版这里是一整小节休止 `0`）。
    first_html_measure = html_og.split("class='measure'")[1][:400]
    check(html_og.count("class='measure'") == 4 and ">5" in first_html_measure,
          "HTML 第 1 小节仍印出 G4（旧版是整小节休止）",
          first_html_measure[:200])
    check("一个小节都没印出来" not in txt_og,
          "自检没有报出空谱行（说明谱面确实有音）", txt_og[-200:])

    group("[169] v1.195.0 页眉的弱起拍数不再被四舍五入说错")
    # 页眉这个数是 check_bar_beats.py 的输入（它把首小节的期望拍数直接取成
    # 页眉报的拍数），所以一位小数 + 0.05 的整数容差不只是文案难看：
    # --pickup 0.25 旧版报「弱起 0.2 拍」，守恒守护随即把一份正确的谱判成
    # 「首小节多印了」；--pickup 3.96 旧版报「弱起 4 拍」，而同一程序对
    # --pickup 4 的报错正是「弱起 4 拍不小于整小节」。
    pk_mid = os.path.join(FIXTURES, "chords.mid")
    with tempfile.TemporaryDirectory() as td:
        pk_xml = os.path.join(td, "pk.xml")
        pk_html = os.path.join(td, "pk.html")
        rc_px, _, err_px = run(exe, pk_mid, "--pickup", "0.25",
                               "--musicxml", pk_xml)
        rc_ph, _, _ = run(exe, pk_mid, "--pickup", "0.25", "--html", pk_html)
        rc_pt, txt_pk, _ = run(exe, pk_mid, "--pickup", "0.25")
        rc_p375, txt_375, _ = run(exe, pk_mid, "--pickup", "3.75")
        rc_p04, txt_04, _ = run(exe, pk_mid, "--pickup", "0.04")
        rc_p396, txt_396, _ = run(exe, pk_mid, "--pickup", "3.96")
        rc_p4, _, err_p4 = run(exe, pk_mid, "--pickup", "4")
        xml_pk = open(pk_xml, encoding="utf-8").read()
        html_pk = open(pk_html, encoding="utf-8").read()
    check(rc_px == 0 and rc_ph == 0 and rc_pt == 0,
          "chords 在 0.25 拍弱起下三种输出都成功",
          "%d/%d/%d %s" % (rc_px, rc_ph, rc_pt, err_px[-200:]))
    check("弱起 0.25 拍" in txt_pk and "弱起 0.2 拍" not in txt_pk,
          "十六分弱起写成「0.25 拍」（旧版说 0.2 拍）", txt_pk[:200])
    check("1'=" in txt_pk,
          "谱面首小节确实印着十六分音符（与 0.25 拍同一个数）", txt_pk[:260])
    check("弱起 0.25 拍" in html_pk and "弱起 0.2 拍" not in html_pk,
          "HTML 页眉与文本谱同一口径", html_pk[:200])
    # XML 侧独立核对：弱起小节 implicit=yes，时长就是 120 tick（0.25 拍）。
    m0 = re.search(r'<measure number="0"[^>]*>.*?</measure>', xml_pk, re.S)
    check(m0 is not None and 'implicit="yes"' in m0.group(0)[:80]
          and "<duration>120</duration>" in m0.group(0),
          "MusicXML 弱起小节时长 120 tick，与页眉的 0.25 拍对得上",
          (m0.group(0)[:300] if m0 else "第 0 小节没找到"))
    check("弱起 3.75 拍" in txt_375 and "弱起 3.8 拍" not in txt_375,
          "附点四分弱起写成「3.75 拍」（旧版说 3.8 拍）", txt_375[:200])
    check("弱起 0.04 拍" in txt_04 and "弱起 0 拍" not in txt_04,
          "极短弱起不再说成「0 拍」（旧版自相矛盾）", txt_04[:200])
    check("弱起 3.96 拍" in txt_396 and "弱起 4 拍" not in txt_396,
          "3.96 拍不再被说成「4 拍」（旧版与自己的报错口径打架）", txt_396[:200])
    check(rc_p4 != 0 and "弱起 4 拍不小于整小节" in err_p4,
          "同一份输出里「4 拍」只出现在拒绝文案里，不再出现在页眉",
          err_p4[-200:])

    group("[170] v1.196.0 旋律轨整小节休止的地方，和弦不再消失")
    # 旋律轨前几小节整小节休止、伴奏在那里走和声，是最常见的写法（前奏、间奏）。
    # 旧版三端都只把和弦挂在「音头」上：文本谱与 HTML 在一段休止里只留最后一个
    # 和弦（chordMarkFor 的取舍），MusicXML 更彻底——整小节休止的小节根本不进
    # openMeasure，只写一条整小节休止，和弦一个都不写。而小标题的「和弦: N 个」
    # 按整张和弦表去数，把丢掉的那些算进去了：声明 3 个、谱面只有 2 个名字。
    lc_mid = os.path.join(FIXTURES, "lyric_chord.mid")
    lt_mid = os.path.join(FIXTURES, "lyric_track.mid")
    with tempfile.TemporaryDirectory() as td:
        lc_xml = os.path.join(td, "lc.xml")
        lc_html = os.path.join(td, "lc.html")
        lt_xml = os.path.join(td, "lt.xml")
        rc_t, txt_lc, err_t = run(exe, lc_mid)
        rc_x, _, err_x = run(exe, lc_mid, "--musicxml", lc_xml)
        rc_h, _, _ = run(exe, lc_mid, "--html", lc_html)
        rc_lx, _, _ = run(exe, lt_mid, "--musicxml", lt_xml)
        xml_lc = open(lc_xml, encoding="utf-8").read()
        html_lc = open(lc_html, encoding="utf-8").read()
        xml_lt = open(lt_xml, encoding="utf-8").read()
    check(rc_t == 0 and rc_x == 0 and rc_h == 0 and rc_lx == 0,
          "lyric_chord / lyric_track 三端导出都成功",
          "%d/%d/%d/%d %s %s" % (rc_t, rc_x, rc_h, rc_lx, err_t[-120:], err_x[-120:]))
    check("[Gmaj7]" in txt_lc,
          "文本谱印出落在整小节休止中段的 Gmaj7（旧版被吞）", txt_lc[-320:])
    check(xml_lc.count("<harmony>") == 4,
          "MusicXML 四个和弦一个不少（旧版整小节休止的小节写 0 个）",
          str(xml_lc.count("<harmony>")))
    check("<offset>960</offset>" in xml_lc,
          "小节中段的和弦用 <offset> 落在第 3 拍，不被顶到第一拍",
          xml_lc[xml_lc.find("<offset>"):][:80])
    check(html_lc.count("class='chordx'") == 4 and "chordx'>Gmaj7" in html_lc,
          "HTML 四个和弦与文本谱、MusicXML 同数（旧版只挂一个）",
          str(html_lc.count("class='chordx'")))
    check(xml_lt.count("<harmony>") == 3,
          "lyric_track 的 3 个和弦也全补回来了（旧版 0 个）",
          str(xml_lt.count("<harmony>")))
    # 说真话的判据：小标题声明几个和弦，谱面就得出现几个**不同**的和弦名。
    m_claim = re.search(r"和弦: (\d+) 个", txt_lc)
    drawn = re.findall(r"<span class='chordx'>([^<]*)</span>", html_lc)
    check(m_claim is not None and int(m_claim.group(1)) == len(set(drawn)),
          "「和弦: N 个」的 N 等于谱面实际出现的不同和弦名个数",
          "%s vs %r" % (m_claim.group(1) if m_claim else "?", sorted(set(drawn))))

    # 带歌词时旋律轨改挂到短得多的 Vox 轨：伴奏在它收尾之后还在换和弦，那片
    # 区域文本谱与 HTML 按设计不补尾休止（一个字符都不印），MusicXML 却必须把
    # part 补到全曲末节、和弦照写。声明数只能报「画得到的」，否则读者数不上。
    with tempfile.TemporaryDirectory() as td:
        lt_txt = os.path.join(td, "lt.txt")
        lt_html = os.path.join(td, "lt.html")
        lt_lx_xml = os.path.join(td, "lt_lx.xml")
        rc_lw, _, err_lw = run(exe, lt_mid, "--lyrics",
                               os.path.join(FIXTURES, "lyric_track.lrc"),
                               "--output", lt_txt, "--html", lt_html,
                               "--musicxml", lt_lx_xml)
        txt_lt = open(lt_txt, encoding="utf-8").read()
        html_lt = open(lt_html, encoding="utf-8").read()
        xml_lt_lx = open(lt_lx_xml, encoding="utf-8").read()
    check(rc_lw == 0, "lyric_track 带歌词三端导出成功", "%d %s" % (rc_lw, err_lw[-120:]))
    m_lt = re.search(r"和弦: (\d+) 个", txt_lt)
    drawn_lt = re.findall(r"<span class='chordx'>([^<]*)</span>", html_lt)
    check(m_lt is not None and int(m_lt.group(1)) == len(set(drawn_lt)) == 3,
          "Vox 只唱 2 小节：声明 3 个 = HTML 画出的 3 个（旧版声明 4 个）",
          "%s vs %r" % (m_lt.group(1) if m_lt else "?", sorted(set(drawn_lt))))
    check(xml_lt_lx.count("<harmony>") == 4,
          "MusicXML 的 Vox 补到全曲末节，尾节和弦也写（4 个）；"
          "它比文本谱多，是因为矩形谱不能把 part 截短",
          str(xml_lt_lx.count("<harmony>")))

    group("[171] v1.197.0 自检不再宣称「HTML 小节号连续」而实际一条都没核")
    ln = os.path.join(FIXTURES, "late_note.mid")
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "ln.html")
        rc, out, err = run(exe, ln, "--html", hp, "--verify")
        html_ln = open(hp, encoding="utf-8").read()
    check(rc == 0, "单小节素材 --verify 仍通过", err.strip()[:200])
    check("'barno'" not in html_ln,
          "单小节曲子的 HTML 里本来就没有小节号（前提成立）",
          "barno=%d" % html_ln.count("class='barno'"))
    check("均连续" not in out,
          "没有小节号可核时不许用「均连续」一句话概括",
          out.strip()[-220:])
    check("没有可比对的号" in out,
          "要说清 HTML 侧没核到号，并说明实际核了什么", out.strip()[-220:])
    check("已核每条谱轨都铺出了小节" in out,
          "把「已核的部分」写出来，别让读者以为整份 HTML 都没管", out.strip()[-220:])

    # 同一句话的反向：多小节素材照旧要求两侧都核过。
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "s2.html")
        rc, out, err = run(exe, os.path.join(FIXTURES, "sample.mid"),
                           "--html", hp, "--verify")
    check(out.count("对小节号连续") == 2,
          "多小节素材两侧各报各的对数（没有被上一句改坏）",
          out.strip()[-200:])

    group("[172] v1.198.0 页眉声部列表不再漏掉被 SysEx 改回普通乐器的通道 10")
    ch9 = os.path.join(FIXTURES, "sysex_ch9_normal.mid")
    rc, out, err = run(exe, ch9)
    check(rc == 0, "带 SysEx 鼓模式复位的素材能转换", err.strip()[:200])
    check("[Ch9 Piano] (8 音符)" in out,
          "谱面把通道 10 上的旋律音照常画成一条轨（前提成立）", out[:200])
    check("声部：Ch9 Piano，Melody" in out,
          "页眉同时列出这两条声部（旧版只有 Melody，谱面却画两条）",
          [l for l in out.split("\n") if "声部：" in l][:1])
    rc1, out1, _ = run(exe, ch9, "--track", "1")
    check("声部：Ch9 Piano" in out1,
          "单轨模式也报得出声部名（旧版这行连「声部：」都不印）",
          [l for l in out1.split("\n") if "1=" in l][:1])
    with tempfile.TemporaryDirectory() as td:
        hp = os.path.join(td, "ch9.html")
        run(exe, ch9, "--html", hp)
        html_ch9 = open(hp, encoding="utf-8").read()
    check("声部：Ch9 Piano，Melody" in html_ch9,
          "HTML 页眉与文本页眉同源，同样列出两条",
          html_ch9[html_ch9.find("声部：") : html_ch9.find("声部：") + 40])
    # 反向：真正的鼓件音仍在解析阶段就被丢掉，不许因为本轮改动冒进页眉。
    rc, out, err = run(exe, os.path.join(FIXTURES, "drums.mid"))
    check("声部：Vocal·钢琴，Piano·钢琴" in out and "已跳过 192 个打击乐音符" in out,
          "纯鼓轨照旧不计入声部，也不上谱",
          [l for l in out.split("\n") if "声部：" in l][:1])


    group("[173] v1.200.0 CLI 明确拒绝非有限软踏板系数（WASM 导出同口径）")
    # CLI 用 parseFiniteDouble 挡 NaN/Inf，网页下拉自带 isNaN 兜底；这条把
    # 「命令行侧本来就对」钉住，免得日后有人把校验抽掉还以为是 WASM 特产。
    soft = os.path.join(FIXTURES, "soft_pedal.mid")
    rc, out, err = run(exe, soft)
    check(rc == 0 and "断音/重音 1" in out,
          "默认 0.7 下软踏板压暗了一个音，只留一条断音（前提成立）",
          [l for l in out.split("\n") if "断音/重音" in l][:1])
    rc0, out0, _ = run(exe, soft, "--soft-pedal-scale", "0")
    check(rc0 == 0 and "断音/重音 2" in out0,
          "系数 0 关闭软踏板，多出一条断音（前提成立）",
          [l for l in out0.split("\n") if "断音/重音" in l][:1])
    for bad_value in ("nan", "NaN", "inf", "-inf"):
        rcx, outx, errx = run(exe, soft, "--soft-pedal-scale", bad_value)
        check(rcx == 1 and "需要 0~1 的系数" in errx,
              "CLI 明确拒绝非有限系数 %s（不静默当关闭）" % bad_value,
              (rcx, errx.strip()[:120]))
    rcx, outx, errx = run(exe, soft, "--soft-pedal-scale", "2")
    check(rcx == 1 and "需要 0~1 的系数" in errx,
          "CLI 明确拒绝越界系数 2")
    rcx, outx, errx = run(exe, soft, "--soft-pedal-scale", "0.3")
    check(rcx == 0 and "断音/重音" in outx,
          "合法系数 0.3 照常生效")


    group("[174] v1.201.0 文本谱轨标题的音符数由绘制方回报（同音合并后不再虚报）")
    # 小标题过去按原始 NoteEvent 数报，绘制时同音首尾相接会并成一颗长音：
    # retrigger.mid 声明 8 颗、谱面只有 7 颗，而 HTML 报 7。两端必须同源。
    with tempfile.TemporaryDirectory(prefix="m2j-smoke-") as td:
        for name, want in (("retrigger", 7), ("sample", 31),
                           ("grace_hole_dev", 25), ("lyric_chord", 38)):
            tp = os.path.join(td, name + ".txt")
            hp = os.path.join(td, name + ".html")
            rc, out, err = run(exe, os.path.join(FIXTURES, name + ".mid"),
                               "--output", tp, "--html", hp)
            check(rc == 0 and os.path.exists(tp) and os.path.exists(hp),
                  "%s 文本谱与 HTML 导出成功" % name, (rc, err.strip()[:120]))
            if rc != 0:
                continue
            with open(tp, encoding="utf-8", errors="replace") as f:
                txt = f.read()
            with open(hp, encoding="utf-8", errors="replace") as f:
                html = f.read()
            tc = sum(int(x) for x in re.findall(
                r"^\[[^\]]+\] \((\d+) 音符\)", txt, re.M))
            hc = sum(int(x) for x in re.findall(
                r"<small>\((\d+) 音符\)</small>", html))
            check(tc == hc,
                  "%s 两端声明的绘制音头数一致（%d）" % (name, tc), (tc, hc))
            check(tc == want,
                  "%s 文本谱不再按原始事件数虚报（%d）" % (name, want), (tc, want))


    group("[175] v1.203.0 时间轴截断分三档：合法长曲不再被判成「文件损坏」")
    # 512 个 4/4 基准小节在 180BPM 下只有约 11 分钟，一首 12 分钟的快歌就会
    # 被截断；旧版一律写「疑似损坏的 delta-time」，把正常文件诬告成坏文件。
    # 现在按实测跨度分档：单音超限（跨度没超）/ 长曲（报实测小节数）/ 真·坏 delta。

    def _vlq(n):
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.append((n & 0x7F) | 0x80)
            n >>= 7
        return bytes(reversed(out))

    def _trk(events):
        body = b"".join(events)
        return b"MTrk" + struct.pack(">I", len(body)) + body

    def _write_smf(name, body):
        path_ = os.path.join(tmp, name)
        with open(path_, "wb") as f:
            f.write(b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + _trk(body))
        return path_

    # A) 600 个基准小节的合法长曲：2400 个四分音，跨度刚好 600 小节。
    long_body = [b"\x00\xff\x03\x04Long", b"\x00\xc0\x00"]
    for _ in range(2400):
        long_body.append(b"\x00\x90\x3c\x64")
        long_body.append(_vlq(480) + b"\x80\x3c\x00")
    long_body.append(b"\x00\xff\x2f\x00")
    long_mid = _write_smf("long_piece.mid", long_body)
    rc, out, err = run(exe, long_mid, "--html", os.path.join(tmp, "long.html"))
    check(rc == 0, "合法长曲照常出谱", err[:300])
    check("曲长超出谱面上限 512 小节" in out, "页眉点明是长度上限", out[:240])
    check("源文件约 600 小节" in out, "页眉报实测跨度 600 小节", out[:240])
    check("疑似损坏" not in out, "合法长曲不再被判成坏 delta", out[:240])
    check("共提取 2048 个音符" in out, "只导出前 512 小节（2048 个四分音）", out[:240])

    # B) 跨度没超、单音拖过 256 小节：不能套「曲长超出」那句话。
    held_body = [b"\x00\xff\x03\x04Held", b"\x00\xc0\x00",
                 _vlq(100 * 1920) + b"\x90\x3c\x64",
                 _vlq(300 * 1920) + b"\x80\x3c\x00",
                 b"\x00\xff\x2f\x00"]
    rc, out, err = run(exe, _write_smf("held_note.mid", held_body))
    check(rc == 0, "超长单音文件照常出谱", err[:300])
    check("有音符时值超出上限（256 小节）" in out, "单音超限单独一句话", out[:240])
    check("曲长超出" not in out, "跨度没超时不说曲长超出", out[:240])

    # C) 真·坏 delta：9 条 0x0FFFFFFF，跨度 120 万小节，远超任何真实乐曲。
    absurd_body = [b"\x00\xff\x03\x04Huge", b"\x00\xc0\x00"]
    for i in range(9):
        absurd_body.append(b"\x00\x90" + bytes([0x3C + i, 0x64]))
        absurd_body.append(_vlq(0x0FFFFFFF) + b"\x80" + bytes([0x3C + i, 0x00]))
    absurd_body.append(b"\x00\xff\x2f\x00")
    rc, out, err = run(exe, _write_smf("absurd_delta.mid", absurd_body))
    check(rc == 0, "坏跨度文件仍按可用数据出谱", err[:300])
    check("时间轴跨度异常（疑似损坏的 delta-time）" in out,
          "不可能的跨度仍报疑似损坏", out[:240])


    group("[176] v1.205.0 「超出上限」与「源文件约 N 小节」不许互相打脸")
    # 跨度整除成小节时，512.001 会印成「曲长超出谱面上限 512 小节：源文件约
    # 512 小节」——一个数字说超了，另一个说正好等于上限。这类自相矛盾比错误
    # 更坏：读的人不知道该信哪个，只能猜。现在带零头报到 0.1 小节。
    def _sixteenths(n_notes, tail=0):
        body = [b"\x00\xff\x03\x05Bound", b"\x00\xc0\x00"]
        for i in range(n_notes):
            body.append(b"\x00\x90\x3c\x64")
            body.append(_vlq(120 + (tail if i == n_notes - 1 else 0)) + b"\x80\x3c\x00")
        body.append(b"\x00\xff\x2f\x00")
        return body

    # A) 正好铺满 512 小节（8192 个十六分音符，末音收在 cap 上）：一个音不丢，
    #    也不该有任何截断提示——上限内的完整曲子被警告一次就是误报。
    exact_mid = _write_smf("boundary_exact.mid", _sixteenths(8192))
    rc, out, err = run(exe, exact_mid, "--output", os.path.join(tmp, "bx.txt"),
                       "--html", os.path.join(tmp, "bx.html"))
    check(rc == 0, "正好 512 小节的谱照常生成", err[:300])
    check("共提取 8192 个音符" in out, "512 小节内的音一个不少", out[:240])
    check("文件结构提示" not in out, "正好卡在上限不该报截断", out[:240])

    # B) 末音尾部多 1 tick：报 512.1 小节，且报出的数字必须大于上限。
    over_mid = _write_smf("boundary_over1.mid", _sixteenths(8192, tail=1))
    rc, out, err = run(exe, over_mid, "--output", os.path.join(tmp, "bo.txt"),
                       "--html", os.path.join(tmp, "bo.html"))
    check(rc == 0, "越界 1 tick 的谱照常生成", err[:300])
    check("源文件约 512 小节" not in out, "不报与上限等同的 512 小节", out[:300])
    check("源文件约 512.1 小节" in out, "越界 1 tick 报到 0.1 小节", out[:300])
    m = re.search(r"源文件约 ([\d.]+) 小节", out)
    check(m is not None and float(m.group(1)) > 512.0,
          "说「超出 512」时报出的长度必须大于 512", out[:300])
    with open(os.path.join(tmp, "bo.html"), encoding="utf-8", errors="replace") as f:
        bo_html = f.read()
    check("源文件约 512.1 小节" in bo_html, "HTML 页眉与 CLI 同口径", bo_html[:300])

    # C) 整小节不画蛇添足：513 小节照旧报整数。
    exact513 = _write_smf("boundary_513.mid", _sixteenths(513 * 16))
    rc, out, err = run(exe, exact513)
    check(rc == 0, "513 小节的谱照常生成", err[:300])
    check("源文件约 513 小节" in out, "整小节仍报整数", out[:300])
    check("源文件约 513." not in out, "整小节不加小数点", out[:300])


    group("[177] v1.206.0 大谱表同一个 voice 不许同时写在两行谱上")
    # 键盘大谱表按音高把一条轨拆到上下两行，中间用 <backup> 退回小节开头。
    # 旧版两行都写 <voice>1</voice>，按 voice 组织音符的导入器会把左右手
    # 并成一条声部；现在下行谱另分配未占用的号，整小节休止也一样。
    def voice_staff_pairs(path):
        root = ET.parse(path).getroot()
        bad = []
        for pi, part in enumerate(root.findall("part"), 1):
            for measure in part.findall("measure"):
                seen = {}
                for note in measure.findall("note"):
                    v = note.findtext("voice") or "1"
                    s = note.findtext("staff") or "1"
                    if v in seen and seen[v] != s:
                        bad.append("P%d m%s voice=%s staff=%s/%s"
                                   % (pi, measure.get("number"), v, seen[v], s))
                    seen[v] = s
        return bad

    for _gname in ("grand_staff.mid", "staff_switch.mid"):
        _mid = os.path.join(FIXTURES, _gname)
        _xml = os.path.join(tmp, _gname + ".v206.xml")
        rc, out, err = run(exe, _mid, "--musicxml", _xml)
        check(rc == 0, _gname + " 导出 MusicXML", err[:200])
        if rc == 0:
            _bad = voice_staff_pairs(_xml)
            check(not _bad, _gname + " 同一小节里每个 voice 只落一行谱", str(_bad[:3]))
            _text = open(_xml, encoding="utf-8").read()
            check("<staves>2</staves>" in _text and "<backup>" in _text,
                  _gname + " 仍是大谱表且用 backup 切游标")
            check("<voice>2</voice><staff>2</staff>" in _text or
                  "<voice>2</voice><type>" in _text,
                  _gname + " 下行谱已换成独立声部号")
            rcv, vout, verr = run(exe, _mid, "--verify")
            check(rcv == 0 and "同一 <voice> 不跨两行谱" in vout,
                  _gname + " --verify 核过声部号", (vout + verr)[-240:])

    # 单谱表素材不受影响：不引入 <staff>，也不冒出新 voice。
    plain = os.path.join(tmp, "plain.v206.xml")
    rc, _, err = run(exe, os.path.join(FIXTURES, "sample.mid"),
                     "--musicxml", plain)
    check(rc == 0, "sample.mid 导出 MusicXML", err[:200])
    if rc == 0:
        ptext = open(plain, encoding="utf-8").read()
        check("<staff>" not in ptext and "<voice>2</voice>" not in ptext,
              "单谱表素材不引入声部号变化")

    group("[178] v1.207.0 大谱表方向记号的声部号要在那行谱上有对应音符")
    # 带 <voice>+<staff> 的 <direction> 若引用一个本小节、本谱表没有任何
    # 音符使用的 voice，记号就落在空时间线上。用现有大谱表素材核对每条
    # 方向记号的 (voice, staff) 都能在本小节找到同号同谱表的真音符。
    def dir_voice_pairs(path):
        root = ET.parse(path).getroot()
        bad = []
        for pi, part in enumerate(root.findall("part"), 1):
            for measure in part.findall("measure"):
                notes = set()
                for note in measure.findall("note"):
                    if note.find("rest") is not None:
                        continue
                    v = note.findtext("voice") or "1"
                    s = note.findtext("staff") or "1"
                    notes.add((v, s))
                for d in measure.findall("direction"):
                    v, s = d.findtext("voice"), d.findtext("staff")
                    if v and s and (v, s) not in notes:
                        bad.append("P%d m%s voice=%s staff=%s"
                                   % (pi, measure.get("number"), v, s))
        return bad

    for _gname in ("grand_staff.mid", "staff_switch.mid"):
        _mid = os.path.join(FIXTURES, _gname)
        _xml = os.path.join(tmp, _gname + ".v207.xml")
        rc, out, err = run(exe, _mid, "--musicxml", _xml)
        check(rc == 0, _gname + " 导出 MusicXML（v1.207）", err[:200])
        if rc == 0:
            _bad = dir_voice_pairs(_xml)
            check(not _bad, _gname + " 方向记号的声部号有对应音符", str(_bad[:3]))
            rcv, vout, verr = run(exe, _mid, "--verify")
            # v1.210.0：结论句不再替没核的东西作保。staff_switch.mid 的方向
            # 记号本来就不带声部号（单声部 part），旧文案照样印「方向记号的
            # 声部号有对应音符」——这句判定在这里一条都没跑。现在两个文件
            # 各说各的：有记号的报核过几处，没有的直说「无带声部号的方向记号」。
            if _gname == "grand_staff.mid":
                check(rcv == 0 and "方向记号的声部号有对应音符（" in vout,
                      _gname + " --verify 核过方向记号声部", (vout + verr)[-240:])
            else:
                check(rcv == 0 and "无带声部号的方向记号" in vout,
                      _gname + " 的方向记号不带声部号，自检如实说没有",
                      (vout + verr)[-240:])

    group("[179] v1.208.0 PPQ 不被 24 整除时，音头吸附不许逐拍漂移")
    # division=1024（部分 DAW / 硬件）与 1000（SMPTE 25fps×80 在 ♩=120 折算）
    # 都不被 24 整除：旧实现按 `llround(tick/(div/24))*(div/24)` 吸附，每拍
    # 留下单向相位误差，八个四分音符走完两小节就被推歪上百 tick，量化器再
    # 把歪出的交叠当成复调证据——一条单旋律被拆成两个声部，时值碎成
    # 1034/6/20/26 这种记不出来的数。这里用内嵌 SMF 复现，不新增素材文件。
    def _vlq3(n):
        out = bytearray([n & 0x7F])
        n >>= 7
        while n:
            out.insert(0, (n & 0x7F) | 0x80)
            n >>= 7
        return bytes(out)

    def _smf_quarters(division, pitches):
        evs = [(0, b"\xFF\x58\x04\x04\x02\x18\x08"),
               (0, b"\xFF\x51\x03\x07\xA1\x20"),
               (0, b"\xC0\x00")]
        for i, p in enumerate(pitches):
            evs.append((i * division, bytes([0x90, p, 90])))
            evs.append(((i + 1) * division, bytes([0x80, p, 0])))
        body = bytearray()
        last = 0
        for tick, raw in sorted(evs, key=lambda e: e[0]):
            body += _vlq3(tick - last) + raw
            last = tick
        body += b"\x00\xFF\x2F\x00"
        return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, division) +
                b"MTrk" + struct.pack(">I", len(body)) + bytes(body))

    _scale = [60, 62, 64, 65, 67, 69, 71, 72]
    for _div in (1024, 1000):
        _mid = os.path.join(tmp, "ppq%d.mid" % _div)
        with open(_mid, "wb") as _f:
            _f.write(_smf_quarters(_div, _scale))
        rc, out, err = run(exe, _mid)
        check(rc == 0, "div=%d 转换成功" % _div, err[:200])
        check("1 2 3 4  |" in out and "5 6 7 1'  |" in out,
              "div=%d 的八个四分音符排成两小节" % _div, out[-200:])
        check("声部2" not in out, "div=%d 的单旋律不被拆成两个声部" % _div,
              out[-200:])
        check("时值量化" not in out, "div=%d 的整拍音头不触发量化修正" % _div,
              out[:160])

        _xml = os.path.join(tmp, "ppq%d.xml" % _div)
        rc, _, err = run(exe, _mid, "--musicxml", _xml)
        check(rc == 0, "div=%d 导出 MusicXML" % _div, err[:200])
        _blob = open(_xml, "r", encoding="utf-8").read() if os.path.exists(_xml) else ""
        check(_blob.count("<type>quarter</type>") == 8,
              "div=%d 的 MusicXML 写出 8 个四分音符" % _div,
              str(_blob.count("<type>quarter</type>")))
        check("<rest/>" not in _blob,
              "div=%d 的 MusicXML 不补出虚假休止符" % _div)

        rcv, vout, verr = run(exe, _mid, "--verify")
        check(rcv == 0, "div=%d 的 --verify 通过" % _div, (vout + verr)[-200:])

    group("[180] v1.209.0 末音的断奏不许用凭空的「下一音头」顶替")
    # 最后一个音头后面没有音头，gate（发声时长 / 到下一个音头的间隔）无从测量。
    # 旧实现拿 max(原始时值, 一拍) 当分母：连奏的等间隔八分音符流里，末音
    # ratio 恒 0.5 → 谱面凭空多一个 `·`；十六分恒 0.25 → 多一个 `▼`；而真
    # 断奏流（base 也是 0.5）的末音反而成了全轨唯一被判中的音。三种方向都
    # 说明分母是编出来的：现在末音不进判据。这里用内嵌 SMF 复现两组。
    def _smf_run(step, raws):
        """count 个等间隔音头，raws[i] 是第 i 个音的原始发声时长。"""
        _evs = [(0, b"\xFF\x58\x04\x04\x02\x18\x08"),
                (0, b"\xFF\x51\x03\x07\xA1\x20"),
                (0, b"\xC0\x00")]
        _pitches = [60, 62, 64, 65, 67, 69, 71, 72]
        for _i, _p in enumerate(_pitches):
            _evs.append((_i * step, bytes([0x90, _p, 90])))
            _evs.append((_i * step + raws[_i], bytes([0x80, _p, 0])))
        _body = bytearray()
        _last = 0
        for _tick, _raw in sorted(_evs, key=lambda e: e[0]):
            _body += _vlq3(_tick - _last) + _raw
            _last = _tick
        _body += b"\x00\xFF\x2F\x00"
        return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) +
                b"MTrk" + struct.pack(">I", len(_body)) + bytes(_body))

    # 连奏：发声时长 == 间隔，八个音一个都不能带断奏记号
    for _tag, _step in (("eighth", 240), ("sixteenth", 120)):
        _mid = os.path.join(tmp, "lastnote_%s.mid" % _tag)
        with open(_mid, "wb") as _f:
            _f.write(_smf_run(_step, [_step] * 8))
        rc, out, err = run(exe, _mid)
        check(rc == 0, "连奏%s流转换成功" % _tag, err[:200])
        check("断音/重音" not in out,
              "连奏%s流的末音不再凭空多一个断奏记号" % _tag, out[:200])
        # 只看谱面正文：页眉的「声部：轨 0·钢琴」自带一个间隔点，不是断奏记号
        _body = out.split("-----")[-1]
        check("·" not in _body and "▼" not in _body,
              "连奏%s流的谱面里没有 · / ▼" % _tag, _body[:200])
        _xml = os.path.join(tmp, "lastnote_%s.xml" % _tag)
        rc, _, err = run(exe, _mid, "--musicxml", _xml)
        check(rc == 0, "连奏%s流导出 MusicXML" % _tag, err[:200])
        _blob = open(_xml, "r", encoding="utf-8").read() if os.path.exists(_xml) else ""
        check("<staccato/>" not in _blob and "<staccatissimo/>" not in _blob,
              "连奏%s流的 MusicXML 不写断奏记号" % _tag, _blob[:200])

    # 对照：第 3 个音真短（60 tick，其余 240）——只许标这一个，末音仍不判
    _mid = os.path.join(tmp, "lastnote_oneshort.mid")
    with open(_mid, "wb") as _f:
        _f.write(_smf_run(240, [240, 240, 60, 240, 240, 240, 240, 240]))
    rc, out, err = run(exe, _mid)
    check(rc == 0, "单短音样本转换成功", err[:200])
    check("断音/重音 1" in out, "只有那个真短的音响了断奏倍", out[:240])
    check(out.split("-----")[-1].count("▼") == 1, "谱面里正好一个 ▼",
          out.split("-----")[-1][:200])
    _xml = os.path.join(tmp, "lastnote_oneshort.xml")
    rc, _, _ = run(exe, _mid, "--musicxml", _xml)
    _blob = open(_xml, "r", encoding="utf-8").read() if os.path.exists(_xml) else ""
    check(_blob.count("<staccatissimo/>") == 1,
          "MusicXML 里正好一个 <staccatissimo/>",
          str(_blob.count("<staccatissimo/>")))

    group("[181] v1.209.0 direction 不许声明一条本小节不存在的时间线")
    # `--pickup 2` 把 xml_structure.mid 的第 1 小节截成弱起后，左手的 mp 落在
    # 只有右手音符的弱起小节里：旧写法仍写 <voice>2</voice><staff>2</staff>，
    # v1.207 才加的「方向记号声部号要有对应音符」判据当场报红。修法与判据
    # 同向——本小节这个声部没有真音符时，voice/staff 两个标签都不写。
    _mid = os.path.join(FIXTURES, "xml_structure.mid")
    _xml = os.path.join(tmp, "pickup_dir.xml")
    rc, out, err = run(exe, _mid, "--pickup", "2", "--musicxml", _xml, "--verify")
    check(rc == 0, "xml_structure --pickup 2 的 --verify 通过", (out + err)[-240:])
    check("方向记号的声部号有对应音符" in out,
          "自检结论句包含「方向记号的声部号有对应音符」", out[-240:])
    _blob = open(_xml, "r", encoding="utf-8").read() if os.path.exists(_xml) else ""
    _m0 = _blob.split("</measure>")[0]
    check("<voice>2</voice>" not in _m0,
          "弱起小节里没有第二声部的音，direction 不写 <voice>2</voice>", _m0[-200:])
    check("<staff>2</staff>" not in _m0,
          "同一条 direction 也不写 <staff>2</staff>", _m0[-200:])
    check("<voice>2</voice>" in _blob,
          "第二声部真正进入的小节仍写 <voice>2</voice>", _blob[-200:])
    check(_m0.count("<dynamics>") == 2,
          "两条力度记号都还在（只是不再声明声部归属）",
          str(_m0.count("<dynamics>")))

    group("[182] v1.210.0 弯音修正越出 MIDI 音域必须按八度折回")
    # RPN 弯音范围的规范上限是 48 半音：C8(108) + 48 = 156 既不在 MIDI 的
    # 0~127 里，也不在 MusicXML <octave> 的 0~9 里。旧实现把「原始音高 +
    # 偏移」直接交给三端——文本谱 8 个八度点、MusicXML <octave>12</octave>
    # （XSD 判整份文件非法），默认参数就能触发，不需要任何开关。
    _mid = os.path.join(FIXTURES, "bend_octave.mid")
    _txt = os.path.join(tmp, "bend_oct.txt")
    _html = os.path.join(tmp, "bend_oct.html")
    _xml = os.path.join(tmp, "bend_oct.xml")
    rc, out, err = run(exe, _mid, "--output", _txt, "--html", _html,
                       "--musicxml", _xml, "--verify")
    _all = out + err
    check(rc == 0, "弯音越界素材的 --verify 通过（旧版在这里报红）", _all[-300:])
    check("弯音折回: 2 个音" in _all,
          "控制台如实报告 2 个音被折回", _all[-300:])
    _blob = open(_xml, "r", encoding="utf-8").read() if os.path.exists(_xml) else ""
    _octs = [int(v) for v in re.findall(r"<octave>(-?\d+)</octave>", _blob)]
    check(_octs and max(_octs) <= 9 and min(_octs) >= 0,
          "<octave> 全部落在 XSD 允许的 0~9", str(sorted(set(_octs))))
    check("<octave>9</octave>" in _blob,
          "C8+48 折回后写成 <octave>9</octave>（C9）", _blob[:200])
    check("<octave>12</octave>" not in _blob,
          "不再写出 <octave>12</octave>", _blob[:200])
    _t = open(_txt, "r", encoding="utf-8").read() if os.path.exists(_txt) else ""
    check("弯音修正后有 2 个音越出 MIDI 音域" in _t,
          "文本谱页眉如实报告折回", _t[:240])
    check("''''''" not in _t, "文本谱不再写出 6 个以上八度点", _t[-160:])
    _h = open(_html, "r", encoding="utf-8").read() if os.path.exists(_html) else ""
    check("弯音修正后有 2 个音越出 MIDI 音域" in _h,
          "HTML 页眉同样报告折回", _h[:240])

    group("[183] v1.210.0 自检结论句只报真正核过的量")
    # 旧版对 168 个 part 里的 159 个印「尾节均为整小节休止」，而那些 part
    # 的末节全是实音——尾节判据一节都没核。同一句里「各 part 等长」「<lyric>
    # 写法合法」「方向记号的声部号有对应音符」对单 part / 无词 / 无记号的
    # 谱也一样是空的。
    _mid = os.path.join(FIXTURES, "sample.mid")
    rc, out, err = run(exe, _mid, "--verify")
    check(rc == 0, "sample.mid 的 --verify 通过", (out + err)[-240:])
    check("尾节均为整小节休止" not in out,
          "末节有实音时不再印「尾节均为整小节休止」", out[-300:])
    check("无实音小节 1 个均为整小节休止" in out,
          "改说核过几节空小节", out[-300:])
    check("谱中无歌词" in out, "无词文件如实说「谱中无歌词」", out[-300:])
    _align = re.search(r"3 条谱表逐节号对齐（核过 (\d+) 处同位置号）", out)
    check(_align is not None and int(_align.group(1)) == 8,
          "多 part 按真比过的同位置号数报对齐（3 part × 4 节 = 8 处）",
          out[-300:])

    _mid = os.path.join(FIXTURES, "xml_structure.mid")
    rc, out, err = run(exe, _mid, "--verify")
    check(rc == 0 and "全谱无空小节（每节都有实音）" in out,
          "一节空小节都没有时如实说「全谱无空小节」", out[-300:])
    check("单条谱表（不涉及多谱表对齐）" in out,
          "单个 part 不说「等长」", out[-300:])

    group("[184] v1.211.0 文本谱自检把「没核到」与「按设计豁免」分开说")
    # short_meter.mid 的 1/16 首节太短、文本谱按设计不印，于是谱行 40 节
    # 对不上模型的 41 节，整行跳过。旧报告把这 40 节全说成「按设计不判：
    # 弱起、变拍号截短、末小节」——其实一节都没核，只是模型无法确定起点。
    _mid = os.path.join(FIXTURES, "edge", "short_meter.mid")
    rc, out, err = run(exe, _mid, "--verify")
    check(rc == 0, "short_meter.mid 的 --verify 通过（不因无法对齐就报错）",
          (out + err)[-300:])
    check("文本谱核对 1 行 / 0 小节" in out and "本次未做拍数核对" in out,
          "一节都没核时直说没核", out[-400:])
    check("40 小节按设计不判" not in out,
          "40 节对不上模型时不许说成按设计豁免", out[-400:])
    check("另有 40 小节本次未能核对（不是按设计豁免）" in out and
          "谱行小节数与模型不符 40" in out,
          "逐项报出未核数与成因", out[-400:])
    check("这些小节的拍数本次未核" in out,
          "明说这些小节本次未核，不让人误以为核过", out[-400:])

    _mid = os.path.join(FIXTURES, "pickup.mid")
    rc, out, err = run(exe, _mid, "--verify")
    check(rc == 0 and "按设计不判：末小节 2、弱起/截短 2" in out,
          "弱起素材仍按实际成因报设计豁免，数量也算对", out[-400:])
    check("本次未能核对" not in out,
          "真按设计豁免时不冒充「没核到」", out[-400:])

    _mid = os.path.join(FIXTURES, "section_struct.mid")
    rc, out, err = run(exe, _mid, "--verify")
    check(rc == 0 and "文本谱核对 1 行 / 4 小节" in out and
          "按设计不判：末小节 1" in out,
          "既有「4 小节守恒 + 末小节 1」口径不变", out[-400:])

    print("\n" + "-" * 48)
    group("[185] v1.212.0 跨 3 字节 VLQ 边界的 delta：三端都按真实 tick 记谱")
    # WASM 冒烟曾有 5 处手写 VLQ 把续位标打在低字节上：vlq(480) 解成
    # 12291、vlq(16384) 解成 1。网页侧自定义 MIDI 的时间轴全是错的，只是
    # 断言不查时间才没露馅。这份素材的 D4 前是一条 3 字节 VLQ（18720 tick）：
    # 旧编码器若是拿它造文件，D4 会落到第 1 小节而不是第 11 小节。
    _mid = os.path.join(FIXTURES, "vlq3byte.mid")
    check(os.path.exists(_mid), "vlq3byte.mid 素材存在", _mid)
    _raw = open(_mid, "rb").read() if os.path.exists(_mid) else b""
    check(b"\x81\x92\x20" in _raw,
          "素材里确实含 3 字节 VLQ 81 92 20（18720 tick）")
    rc, out, err = run(exe, _mid)
    check(rc == 0 and "共提取 3 个音符" in out,
          "三字节 delta 之后的音没被丢，仍是 3 个音", (out + err)[:300])
    check("曲长超出谱面上限" not in out,
          "40 拍的合法间隔不触发时间轴护栏", out[:300])
    _score = out[out.find("1=C"):] if "1=C" in out else out
    check(_score.count("|") == 11,
          "D4 落在第 11 小节（文本谱 11 行 / 11 小节），实际 %d 行" % _score.count("|"),
          _score[:400])
    rc, out, err = run(exe, _mid, "--verify")
    check(rc == 0 and "11 小节时值守恒" in out,
          "自检核到 11 小节守恒", out[-300:])
    _xml = os.path.join(tmp, "vlq3byte.xml")
    rc, _, err = run(exe, _mid, "--musicxml", _xml)
    _xt = open(_xml, encoding="utf-8").read() if os.path.exists(_xml) else ""
    check(rc == 0 and _xt.count("<pitch>") == 3,
          "MusicXML 里 3 颗音都在", err)
    check('<measure number="11">' in _xt,
          "MusicXML 也写到第 11 小节")
    _html = os.path.join(tmp, "vlq3byte.html")
    rc, _, err = run(exe, _mid, "--html", _html)
    _ht = open(_html, encoding="utf-8").read() if os.path.exists(_html) else ""
    check(rc == 0 and _ht.count("class='measure'") == 11,
          "HTML 也是 11 小节，实际 %d" % _ht.count("class='measure'"), err)
    group("[186] v1.213.0 倚音的弯音按它自己的发声时刻算")
    # grace_bend.mid 的弯音落在倚音期间，倚音该是弯后 E4（旧断言在 [163]）。
    # 这份只把弯音挪到倚音放完之后、主音起音之前：倚音当时并未弯，
    # 旧版却用主音前的窗口把这次弯音算进倚音，三端写 E 而试听播 D。
    _gab = os.path.join(FIXTURES, "edge", "grace_bend_after.mid")
    check(os.path.exists(_gab), "grace_bend_after.mid 素材存在", _gab)
    with tempfile.TemporaryDirectory() as td:
        _gt = os.path.join(td, "g.txt")
        _gh = os.path.join(td, "g.html")
        _gx = os.path.join(td, "g.xml")
        rc, _, err = run(exe, _gab, "--key", "C", "--player",
                         "--output", _gt, "--html", _gh, "--musicxml", _gx)
        _gtext = open(_gt, encoding="utf-8").read()
        _ghtml = open(_gh, encoding="utf-8").read()
        _gxml = open(_gx, encoding="utf-8").read()
    check(rc == 0, "倚音后弯音素材三端正常导出", err[-200:])
    check("(2)" in _gtext and "(3)" not in _gtext,
          "文本谱倚音写未弯的 D（2），不是弯后 E（3）", _gtext[:200])
    check("<span class='grace'>2</span>" in _ghtml and
          "<span class='grace'>3</span>" not in _ghtml,
          "HTML 倚音列同样是 D", _ghtml[:200])
    check("<grace/><pitch><step>D</step>" in _gxml and
          "<grace/><pitch><step>E</step>" not in _gxml,
          "MusicXML 倚音也是 D", _gxml[:200])
    check('"notes":[[20,40,62,1,90]' in _ghtml,
          "试听数据仍是 D4(62)，与三端谱面同高", _ghtml[:300])

    group("[187] v1.215.0 首小节号进了比较对，「连续」只按真比过的对数说")
    # 首节号此前从来没被核过：跳号循环从 k=1 起，只比相邻两号。133 份素材
    # 里 49 份的每个谱表只有 1 节，一对都没比过，报告却印着「小节号连续」。
    # 现在首节号必须落在 {1, 「0 + implicit=yes」} 里，结论句按实测对数说。
    _single = os.path.join(FIXTURES, "late_note.mid")
    rc, out, err = run(exe, _single, "--verify")
    _m = re.search(r"输出自检通过：(\d+) 个 part × (\d+) 小节", out)
    check(rc == 0 and _m is not None and int(_m.group(2)) == 1,
          "late_note.mid 是单小节素材（前提成立）", out.strip()[-200:])
    check("小节号连续" not in out,
          "单小节谱表没有相邻两节可比，不许说「小节号连续」", out.strip()[-240:])
    _first = re.search(r"MusicXML (\d+) 个 part 首节号已核，没有相邻两节可比",
                       out)
    check(_first is not None and int(_first.group(1)) == 1,
          "报出真核过几个首节号、并说清没有相邻对", out.strip()[-240:])

    # 多小节素材：对数必须等于 sum(每谱表小节数 - 1) = 3 × (4 - 1)。
    rc, out, err = run(exe, sample, "--verify")
    _m = re.search(r"MusicXML (\d+) 对小节号连续", out)
    check(rc == 0 and _m is not None and int(_m.group(1)) == 9,
          "sample.mid 3 个谱表 × 4 小节 = 9 对相邻号",
          out.strip()[-200:] + " / 抓到 %s" % (_m.group(1) if _m else "None"))

    # 弱起（首节 number="0" implicit="yes"）是正确写法，绝不能误报成
    # 「首节号不是 1」——174 个 part 里 19 个走这条路，误报就是全盘红。
    _diag = os.path.join(FIXTURES, "diag_consistency.mid")
    rc, out, err = run(exe, _diag, "--verify")
    check(rc == 0 and "首小节号是" not in out and "implicit" not in out,
          "弱起小节的 0 + implicit 写法不被误报", (out + err).strip()[-240:])
    check("对小节号连续" in out,
          "弱起素材照样报出真比过的对数", out.strip()[-200:])

    group("[188] v1.216.0 自检报告最后两句空话：<octave> 与跨谱表判据")
    # ① 「<octave> 在 0~9 内」原来是固定文案：全休止谱一个 <octave> 都没有，
    #    报告照样说「在范围内」。现在必须报出真核过的个数。
    r, out, err = run(exe, os.path.join(FIXTURES, "sample.mid"), "--verify")
    check(r == 0 and "处在 0~9 内" in out,
          "报告要报出真核过的 <octave> 个数", (out + err)[-260:])
    check("<octave> 在 0~9 内" not in out,
          "不再有无条件的「在 0~9 内」", out[-260:])
    m = re.search(r"<octave> (\d+) 处在 0~9 内", out)
    check(m is not None and int(m.group(1)) > 0,
          "<octave> 的实核个数要是正数", out[-260:])
    # ② 「同一 <voice> 不跨两行谱」此前用 twoStaffParts（声明了几条两行谱表）
    #    当依据，那是前提不是核过的量。现在必须报出真核过的音符数。
    check(re.search(r"核过 \d+ 个带声部号的音符", out) is not None,
          "跨谱表判据要报出真核过的音符数", out[-260:])
    # ③ 大谱表素材两样都要有：<octave> 计数 + 两行谱表条数。
    rg, og, eg = run(exe, os.path.join(FIXTURES, "grand_staff.mid"), "--verify")
    check(rg == 0 and re.search(r"核过 \d+ 个带声部号的音符、1 条两行谱表", og)
          is not None,
          "大谱表素材要同时报音符数与两行谱表条数", (og + eg)[-260:])

    group("[189] v1.217.0 数值按 schema 词法读：时值/拍号不被误读")
    # ① 自家产物全是干净整数，改口径后不许冒出任何「读不出合法数字 /
    #    小数时值」——那是给手改过的文件准备的分支。
    r, out, err = run(exe, os.path.join(FIXTURES, "sample.mid"), "--verify")
    check(r == 0 and "读不出合法数字" not in out and "含非零小数时值" not in out,
          "干净整数输出不该触发按词法读的新分支", (out + err)[-260:])
    m = re.search(r"(\d+) 小节时值守恒", out)
    check(m is not None and int(m.group(1)) > 0,
          "时值核过的小节数要是正数", out[-260:])
    # ② 异形拍号（含复合分子）素材照样守恒：<beats> 是 xs:string，"3+2" 要
    #    逐段求和，旧版读到 3 就停会把 5 拍当 3 拍。
    rb, ob, eb = run(exe, os.path.join(FIXTURES, "absurd_meter.mid"), "--verify")
    check(rb == 0 and "时值合计" not in ob,
          "异形拍号素材的时值仍应守恒", (ob + eb)[-260:])
    # ③ 弱起素材：implicit 小节按设计不判，其余小节仍要真核过。
    rp, op, ep = run(exe, os.path.join(FIXTURES, "pickup.mid"), "--verify")
    check(rp == 0 and re.search(r"([1-9]\d*) 小节时值守恒", op) is not None,
          "弱起素材的其余小节仍要核过时值", (op + ep)[-260:])

    group("[190] v1.235.0 CC121 复位弯音轮：归中与显式归中逐字节同源")
    # MIDI 1.0 / RP-015：Reset All Controllers 把 pitch bend 归中。v1.234
    # 让「保持值」生效后，产品漏掉这条复位，CC121 之后的音继续按满弯记，
    # 比实际发声高一个八度。这里用合成样本同时验证三端与试听 JSON。
    def _vlq190(n):
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.insert(0, (n & 0x7F) | 0x80)
            n >>= 7
        return bytes(out)

    def _bend_reset_mid(cc121):
        evs = [
            b"\x00\xb0\x65\x00", b"\x00\xb0\x64\x00",
            b"\x00\xb0\x06\x0c",                  # RPN 0 = ±12
            b"\x00\xb0\x65\x7f", b"\x00\xb0\x64\x7f",
            b"\x00\xe0\x7f\x7f",                  # 满弯 +12
            b"\x00\x90\x3c\x64",                  # C4
            _vlq190(440) + b"\x80\x3c\x00",
            _vlq190(39) + (b"\xb0\x79\x00" if cc121
                           else b"\xe0\x00\x40"),   # tick 479：CC121 / 显式归中
            _vlq190(1) + b"\x90\x3e\x64",           # D4
            _vlq190(440) + b"\x80\x3e\x00",
            _vlq190(40) + b"\x90\x40\x64",          # E4
            _vlq190(440) + b"\x80\x40\x00",
            b"\x00\xff\x2f\x00",
        ]
        body = b"".join(evs)
        return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)
                + b"MTrk" + struct.pack(">I", len(body)) + body)

    def _render190(mid, tag):
        out = {}
        with tempfile.TemporaryDirectory() as td:
            paths = {k: os.path.join(td, k + ".out")
                     for k in ("txt", "html", "xml")}
            rc, so, se = run(exe, mid, "--key", "C", "--player",
                             "--output", paths["txt"], "--html", paths["html"],
                             "--musicxml", paths["xml"])
            check(rc == 0, "%s 三端正常导出" % tag, "%d %s" % (rc, se[-200:]))
            for k, path in paths.items():
                out[k] = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        return out

    # 不拿「显式 0xE0 归中」当参照：那条消息会落进第一颗音的量化区间，
    # 被区间均值抹成半值（C5 → F#4），并不是同一个形状。同 tick 语义等价
    # 已在 test_basic 的单测里按原始时值核过；这里按真实 CLI 输出断言音高。
    mid = os.path.join(tmp, "bend_reset.mid")
    open(mid, "wb").write(_bend_reset_mid(True))
    r = _render190(mid, "CC121 归中")
    check("1' 2 3" in r["txt"],
          "文本谱：满弯那颗记 C5，CC121 之后两颗回到 D4/E4", r["txt"][:200])
    check("<step>C</step><octave>5</octave>" in r["xml"] and
          "<step>D</step><octave>4</octave>" in r["xml"] and
          "<step>E</step><octave>4</octave>" in r["xml"] and
          "<step>D</step><octave>5</octave>" not in r["xml"],
          "MusicXML 三颗音记成 C5/D4/E4，不再整份高八度", r["xml"][:220])
    check("[0,480,72," in r["html"] and "[480,480,62," in r["html"] and
          "[960,480,64," in r["html"] and
          "[480,480,74," not in r["html"],
          "试听 JSON 的音高是 72/62/64（旧版 72/74/76）", r["html"][:300])

    group("[191] v1.236.0 CC121 把 Expression 回满：力度记号与显式回满同源")
    # MIDI 1.0 / RP-015：CC121 把 CC11 Expression 置 127。它是电平型状态，
    # 漏掉复位会让后面的音仍按旧值记谱：CC11=20 → CC121 → 弹音的产品谱面
    # 只印 [p]，而显式写 CC11=127 那份印 [ff]。
    def _vlq191(n):
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.insert(0, (n & 0x7F) | 0x80)
            n >>= 7
        return bytes(out)

    def _expr_reset_mid(mode):
        # mode: 0 不复位 / 1 CC121 / 2 显式 CC11=127
        evs = [
            b"\x00\xb0\x0b\x14",                 # CC11 = 20 (p)
            b"\x00\x90\x3c\x64",                 # C4
            _vlq191(440) + b"\x80\x3c\x00",
            _vlq191(39) + (b"\xb0\x79\x00" if mode == 1 else
                           b"\xb0\x0b\x7f" if mode == 2 else
                           b"\xb0\x62\x00"),     # tick 479
            _vlq191(1) + b"\x90\x3e\x64",         # D4
            _vlq191(440) + b"\x80\x3e\x00",
            _vlq191(40) + b"\x90\x40\x64",        # E4
            _vlq191(440) + b"\x80\x40\x00",
            b"\x00\xff\x2f\x00",
        ]
        body = b"".join(evs)
        return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)
                + b"MTrk" + struct.pack(">I", len(body)) + body)

    def _render191(mid, tag):
        out = {}
        with tempfile.TemporaryDirectory() as td:
            paths = {k: os.path.join(td, k + ".out")
                     for k in ("txt", "html", "xml")}
            rc, so, se = run(exe, mid, "--key", "C",
                             "--output", paths["txt"], "--html", paths["html"],
                             "--musicxml", paths["xml"])
            check(rc == 0, "%s 三端正常导出" % tag, "%d %s" % (rc, se[-200:]))
            for k, path in paths.items():
                out[k] = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        return out

    mid_cc = os.path.join(tmp, "expr_reset_cc121.mid")
    mid_ex = os.path.join(tmp, "expr_reset_explicit.mid")
    open(mid_cc, "wb").write(_expr_reset_mid(1))
    open(mid_ex, "wb").write(_expr_reset_mid(2))
    rcc = _render191(mid_cc, "CC121 回满")
    rex = _render191(mid_ex, "显式 CC11=127")
    check(rcc["txt"] == rex["txt"],
          "文本谱：CC121 回满与显式 CC11=127 逐字节相同", rcc["txt"][:200])
    check(rcc["xml"] == rex["xml"],
          "MusicXML：CC121 回满与显式回满逐字节相同", rcc["xml"][:220])
    # HTML 的 <title> 是输入文件名，两份样本名不同，归一后比谱面正文。
    # HTML 的 <title> 与 <h1> 都是输入文件名，两份样本名不同，归一后比谱面正文。
    def _norm191(h):
        h = re.sub(r"<title>[^<]*</title>", "<title>x</title>", h)
        h = re.sub(r"<h1>[^<]*</h1>", "<h1>x</h1>", h)
        # v1.237 起 meta 面板会说出 CC121 复位；两份样本提示不同，
        # 这里只比谱面正文，提示由第 192 组单独核。
        return re.sub(r'<div class="meta">[\s\S]*?</div>',
                      '<div class="meta">x</div>', h)
    html_cc = _norm191(rcc["html"])
    html_ex = _norm191(rex["html"])
    check(html_cc == html_ex,
          "HTML：CC121 回满与显式回满逐字节相同（标题归一）", html_cc[:220])
    check("[p]" in rcc["txt"] and "[ff]" in rcc["txt"],
          "复位前 [p]、复位后 [ff]（旧版整份只有 [p]）", rcc["txt"][:200])
    check("<p/>" in rcc["xml"] and "<ff/>" in rcc["xml"],
          "MusicXML 两份力度记号都在", rcc["xml"][:220])
    mid_none = os.path.join(tmp, "expr_reset_none.mid")
    open(mid_none, "wb").write(_expr_reset_mid(0))
    rnone = _render191(mid_none, "无复位")
    check("[ff]" not in rnone["txt"] and "<ff/>" not in rnone["xml"] and
          rnone["txt"].count("[p]") == 1,
          "负向：没写 CC121 的样本只有 [p]，不凭空冒出 [ff]", rnone["txt"][:200])

    group("[192] v1.237.0 CC121 复位判据：CC7 不冒充 Expression、同 tick 分先后")
    def _vlq192(n):
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.insert(0, (n & 0x7F) | 0x80)
            n >>= 7
        return bytes(out)

    def _reset_mid192(mode):
        # cc7only: 只有 CC7=20；plain: CC11=20；order: 复位后显式 CC11；
        # order2: 显式 CC11 后复位；explicit: 不写 CC121，直接 CC11=127。
        evs = []
        if mode == "cc7only":
            evs.append((0, b"\xb0\x07\x14"))
        else:
            evs.append((0, b"\xb0\x0b\x14"))
        evs += [(0, b"\x90\x3c\x64"), (440, b"\x80\x3c\x00")]
        if mode in ("order", "order2"):
            first, second = ((b"\xb0\x79\x00", b"\xb0\x0b\x14") if mode == "order"
                             else (b"\xb0\x0b\x14", b"\xb0\x79\x00"))
            evs += [(479, first), (479, second)]
        elif mode == "plain":
            evs.append((479, b"\xb0\x79\x00"))
        elif mode == "explicit":
            evs.append((479, b"\xb0\x0b\x7f"))
        else:
            evs.append((479, b"\xb0\x62\x00"))
        evs += [(480, b"\x90\x3e\x64"), (920, b"\x80\x3e\x00"),
                (960, b"\x90\x40\x64"), (1400, b"\x80\x40\x00")]
        body = bytearray()
        last = 0
        for tick, data in sorted(evs, key=lambda e: e[0]):
            body += _vlq192(tick - last) + data
            last = tick
        body += b"\x00\xff\x2f\x00"
        return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)
                + b"MTrk" + struct.pack(">I", len(body)) + bytes(body))

    def _render192(mode):
        mid = os.path.join(tmp, "cc121_%s.mid" % mode)
        open(mid, "wb").write(_reset_mid192(mode))
        with tempfile.TemporaryDirectory() as td:
            t = os.path.join(td, "o.txt")
            h = os.path.join(td, "o.html")
            x = os.path.join(td, "o.xml")
            rc, so, se = run(exe, mid, "--key", "C", "--output", t,
                             "--html", h, "--musicxml", x)
            check(rc == 0, "%s 三端导出成功" % mode, "%d %s" % (rc, se[-180:]))
            # 临时目录退出时就没了，必须在这里读完再返回。
            out = {"txt": open(t, encoding="utf-8").read(),
                   "html": open(h, encoding="utf-8").read(),
                   "xml": open(x, encoding="utf-8").read(),
                   "so": so}
        return out

    r7 = _render192("cc7only")
    rp = _render192("plain")
    ro = _render192("order")
    rr = _render192("order2")
    re_ = _render192("explicit")
    check("[ff]" not in r7["txt"] and "<ff/>" not in r7["xml"] and
          "复位 Expression" not in r7["so"],
          "负向：只有 CC7=20 时 CC121 不凭空造 [ff]（旧版造了）", r7["txt"][:180])
    check("[ff]" not in ro["txt"] and "<ff/>" not in ro["xml"],
          "同 tick 复位在先、显式 CC11 在后：显式值胜出", ro["txt"][:180])
    check("[ff]" in rr["txt"] and "<ff/>" in rr["xml"],
          "同 tick 显式 CC11 在先、复位在后：回满胜出", rr["txt"][:180])
    check(rp["txt"] == re_["txt"] and rp["xml"] == re_["xml"],
          "普通复位样本与显式 CC11=127 三端中的文本/XML 逐字节相同",
          rp["txt"][:180])
    check("CC121 复位 Expression：回满 127 共 1 处" in rp["so"] and
          "CC121 归中弯音轮：1 次复位信号" in rp["so"] and
          "CC121 复位 Expression" in rp["html"],
          "CLI 与 HTML 面板说出两个复位信号（此前计数只写不读）", rp["so"][:220])

    group("[193] v1.238.0 晚到的下一小节不许把上一小节的音尾拉过小节线")
    # 取证样本（随机小曲守卫 seed 106 第 4 份，406 字节）原样入册：7/8 -> 6/8
    # -> 2/8 -> 2/2 五小节，第二小节整体晚到 32 tick。旧版把第一小节最后一颗
    # 音拉成 1/3 拍去补这个洞，音尾越过小节线：第一小节印出 3.583 拍、第二
    # 小节 2.917 拍，--verify 报「拍数不守恒」并以 5 退出。
    smf193 = bytes.fromhex(
        "4d546864000000060001000201804d54726b0000004f00ff0309436f6e647563746f7200"
        "ff51030927c000ff58040703180800ff5902fe018a40ff5804060318088900ff58040203"
        "180800ff51030b71b08300ff58040201180800ff5103068a1b00ff2f004d54726b000001"
        "2900ff03044c65616400c0000090485d810080484000904a508100804a4000904c4b8100"
        "804c4000904a608100804a4000904a4b8100804a4000904b478100804b4000904b488100"
        "804b4000904c618100804c4000904b6c8100804b4000904a3e60804a4000904b4c60804b"
        "4018904a5f8100804a400090494581008049400090486b81008048400090486b84408048"
        "40009049506080494000904a4948804a4000904a578140804a4000904b6a8140804b4000"
        "904b428300804b4000904a6e8100804a4000904a4d8100804a4000904b658100804b4000"
        "904c4060804c4000904b5b8300804b4000904b418140804b400090476760804740009049"
        "3d810080494000904a418100804a4000904945810080494000904a548300804a4000904b"
        "5a8600804b4000ff2f00"
    )
    mid193 = os.path.join(tmp, "late_downbeat.mid")
    open(mid193, "wb").write(smf193)

    def _triplet_sizes193(text):
        """每个 3(...) 组里有几个音头。开口可能带在行首或音头之间。"""
        sizes, cur, inside = [], 0, False
        for tok in re.split(r"\s+", text):
            if not tok:
                continue
            if tok.startswith("3("):
                rest = tok[2:]
                inside, cur = True, 0
                if rest.endswith(")"):
                    sizes.append(1)
                    inside = False
                elif rest:
                    cur = 1
                continue
            if not inside:
                continue
            if tok == ")":
                sizes.append(cur)
                inside = False
            elif tok.endswith(")"):
                sizes.append(cur + 1)
                inside = False
            else:
                cur += 1
        return sizes

    rc193, so193, se193 = run(exe, mid193, "--verify")
    check(rc193 == 0, "归位后自检通过（旧版退出码 5）",
          "%d %s" % (rc193, (so193 + se193)[-200:]))
    check("[FAIL]" not in so193 and "每小节拍数守恒" in so193,
          "文本谱每小节拍数守恒，没有失败行", so193[-260:])
    sizes193 = _triplet_sizes193(so193)
    check(len(sizes193) >= 3 and all(n == 3 for n in sizes193),
          "三连音组整组三个音头，不在小节线处裂成单音组：%r" % (sizes193,),
          so193[-260:])

    group("[194] v1.239.0 跨过小节线的音不许当倚音（整颗跳过后少拍）")
    # 取证样本（随机小曲守卫 seed 106 第 11 份，694 字节）原样入册：5/4 -> 3/4
    # -> 3/2，第一小节末一颗 40 tick 的音跨过小节线 20 tick。旧版把它当成下一
    # 小节长音的倚音「整颗不占拍」，第一小节印出 4.75 拍 / 应 5 拍、第二小节
    # 2.75 / 3，--verify 报「拍数不守恒」并以 5 退出。跨线的音不可能是「指向
    # 下一音的装饰音」——它是自己的尾巴，必须印出来（`1%`）并在下一小节
    # 用 `-%` 续写。
    smf194 = bytes.fromhex(
        "4d546864000000060001000301e04d54726b0000004600ff0309436f6e647563746f7200"
        "ff5103061a8000ff58040502180800ff5902ff019260ff58040302180800ff51030b71b0"
        "a160ff58040301180800ff5103068a1b00ff2f004d54726b000001ce00ff03044c656164"
        "00c0283f90476487408047400090466681208046400090446e8120804440009043578120"
        "8043400590434983608043400790455f7880454009904160788041400d90455778804540"
        "089041541e80414012903d6a8740803d400a903c698170803c4009904057788040400a90"
        "3c6e3a803c4008903e428170803e4008903d458550803d40029039567880394000903564"
        "817080354005903352618033400090396181208039400090396b81208039400090374a81"
        "208037400b90394a788039400f90354f81708035400a90355483608035400a9039504a80"
        "39400090356581208035400090355081208035400090336b812080334006903257817080"
        "32400990336d8b20803340099034578538803440029037478f0080374000903740812080"
        "37400090364e81208036400090373e81208037400b903754788037400990356481708035"
        "40069031455c8031400090305d81208030400090314381208031400090336d8120803340"
        "0090336d81208033400090355a81208035400090343c8120803440079036678170803640"
        "0f90353c8170803540099037548550803740009035418120803540009035678120803540"
        "00903641812080364007903760814a80374000ff2f004d54726b0000007c00ff03055069"
        "616e6f00c100926091304f0091335a009137588268813340008137408268813040855091"
        "3c390091403e009143428268813c40008140408268814340907091354d0091385500913c"
        "3b8550813540855081384000813c408b209132510091353a0091393f8550813240008139"
        "40855081354000ff2f00"
    )
    mid194 = os.path.join(tmp, "cross_bar_grace.mid")
    open(mid194, "wb").write(smf194)

    rc194, so194, se194 = run(exe, mid194, "--verify", "--no-pickup")
    check(rc194 == 0, "跨小节线的音不再丢失，自检通过（旧版退出码 5）",
          "%d %s" % (rc194, (so194 + se194)[-220:]))
    # 这份样本本身带 1/8 网格外的音头，报告会写「N 小节拍数精确守恒，
    # M 小节只能近似记谱（见提示）」——只要没有失败行、且精确守恒的
    # 小节数 > 0，就说明跨线那颗音已经落进账里了。
    check("[FAIL]" not in so194 and "拍数精确守恒" in so194,
          "文本谱没有失败行，且能精确守恒的小节数 > 0", so194[-260:])
    check("1%%" in so194 and "-%%" in so194,
          "跨线音印成 `1%%`、下一小节用 `-%%` 续写（旧版两者都没有）",
          so194[-260:])
    check("(1)b6," not in so194,
          "跨线音不再冒充下一小节主音的倚音 `(1)b6,`", so194[-260:])

    group("[195] v1.240.0 一组三连音不许跨过小节线（半组按 1/3 拍记就多拍）")
    # 取证样本（随机小曲守卫 seed 152 第 15 份，783 字节）：5/4 起头，第一小节
    # 末尾一颗音被量化拉到下一音头（160 tick = 1/3 拍），于是它与后两颗凑成
    # 「三音等长且相接」，被认成三连音组——可这一组跨过了小节线。`3(...)` 的
    # 记账是「每个音头 1/3 拍」，越线那颗在本小节只剩 100 tick 却按 1/3 记，
    # 第一小节印出 5.083 拍 / 应 5 拍、第二小节 4.792 / 5，--verify 以 5 退出。
    # 修法：一组三音必须落在同一小节内才判三连音；拒绝之后越线那颗走「写满
    # 本小节 + 延长线续上」，按真实 tick 记账（`3(7 )` 变成 `7=`）。
    smf195 = bytes.fromhex(
        "4d546864000000060001000201e04d54726b0000004800ff0309436f6e647563746f7200"
        "ff510305161500ff58040502180800ff5902ff00b820ff580402011808ad00ff58040c03"
        "180800ff5103068a1bc340ff58040203180800ff2f004d54726b000002a900ff03044c65"
        "616400c01300904a3e8120804a400090484181208048400090483d81208048400090495e"
        "81208049400090494a812080494000904b468120804b4000904d5c8120804d4000904b54"
        "8120804b4000904c608120804c4000904b618120804b4000904b618120804b4000904d51"
        "8120804d400990514081708051400b9050487880504005904c4a811b804c4000904a4281"
        "20804a400090496681208049400090494d812080494006904d528b20804d4001904d4f78"
        "804d4006904d498170804d400f90495120804940019045518b2080454004904159873b80"
        "41400090426d812080424000904251812080424000904042812080404000903e5f812080"
        "3e4000903e628120803e4000903d438120803d400d904141855080414008904152817980"
        "414000903f658120803f4000903f448120803f4000903d608120803d4005903c5d817080"
        "3c4009903b6678803b400e903b488360803b4003903f628170803f4006903b698170803b"
        "4001903c64812c803c400390386a788038400090374685508037400c903b588731803b40"
        "07903d638740803d4005903f608740803f400e90413f83608041400690414c7880414009"
        "90405381708040400b9040484480404005903f6b8f00803f4000903d5a8120803d400090"
        "3c6e8120803c4000903d548120803d400c903d3e78803d4002903e5d78803e4006903d48"
        "8157803d4000903c518120803c4000903d488120803d4000903d4a8120803d400e903d66"
        "8550803d4000903d3f8120803d4000903c5e8120803c4000903c618120803c4000903d67"
        "8120803d4000903e4b8120803e4000904059812080404000903e5e8120803e4000903e3c"
        "8120803e4000903c698120803c400a903d6e8158803d400990406b835780404000904452"
        "812080444000904250812080424000904358812080434000ff2f00"
    )
    mid195 = os.path.join(tmp, "cross_bar_triplet.mid")
    open(mid195, "wb").write(smf195)

    def _triplet_sizes195(text):
        """每个 3(...) 组里有几个音头。开口可能带在行首或音头之间。"""
        sizes, cur, inside = [], 0, False
        for tok in re.split(r"\s+", text):
            if not tok:
                continue
            if tok.startswith("3("):
                rest = tok[2:]
                inside, cur = True, 0
                if rest.endswith(")"):
                    sizes.append(1)
                    inside = False
                elif rest:
                    cur = 1
                continue
            if inside and tok == ")":
                sizes.append(cur)
                inside = False
            elif inside and tok.endswith(")"):
                sizes.append(cur + 1)
                inside = False
            elif inside:
                cur += 1
        return sizes

    rc195, so195, se195 = run(exe, mid195, "--verify")
    check(rc195 == 0, "跨小节线的三连音组不再让自检失败（旧版退出码 5）",
          "%d %s" % (rc195, (so195 + se195)[-220:]))
    check("[FAIL]" not in so195 + se195 and "拍数" in so195,
          "文本谱核对通过，没有失败行", (so195 + se195)[-260:])
    check("3(7 )" not in so195,
          "行尾不再挂单颗 `3(7 )`（那一颗在本小节只剩 100 tick）", so195[-260:])
    sizes195 = _triplet_sizes195(so195)
    check(len(sizes195) >= 8 and set(sizes195) == {3},
          "每一支 3(...) 组都恰 3 个音头（旧版出现 1 颗、2 颗的半组），实测 %s"
          % sizes195, so195[-300:])

    group("[196] v1.243.0 小节线前的碎屑音头归位（写不出的 16 tick 不再印成 `%%`）")
    # 取证样本（随机小曲守卫 seed 121 第 38 份，389 字节）：div=192、末段 4/8。
    # 那一小节前四列 48 + 72 + 72 + 192 已经正好 384 tick，末尾还有一颗音头
    # 落在小节线前 16 tick、又要跨线续写——16 tick = 1/12 拍，时值表里没有
    # 这一档，只能按最近的 `%%`（24 tick）记，于是整小节印出 2.125 拍 / 应 2 拍，
    # --verify 以 5 退出（旧版实测那一行是 `(7,)#6,= 1=. 2=. #4 2%%`）。
    # 修法：把这颗音头挪到小节线上（音尾不动），上一颗收在同一点上的音补满到
    # 小节线；碎屑不再被写成字形，小节正好满拍（v1.243.0）。
    smf196 = bytes.fromhex(
        "4d546864000000060001000200c04d54726b0000003f00ff0309436f6e647563746f7200"
        "ff510307a12000ff58040703180800ff590203018f60ff58040301180800ff51030b71b0"
        "9200ff58040403180800ff2f004d54726b0000012800ff03044c65616400c0000590406d"
        "83008040400c903c5e8140803c4002903b6859803b400f903f5a30803f400b903e683080"
        "3e400090406e4080404000903e4040803e4000903f4740803f4001904043608040400590"
        "40646080404003903e538111803e4000903b6c40803b4000903b4240803b4000903c6840"
        "803c400e903d4030803d4004903c4b8300803c400b9040504380404008903c468600803c"
        "400b903d6230803d400b903d5530803d400a90394e81488039400f903b538300803b400c"
        "903a4330803a4000903c3e40803c4000903d6340803d4000903e6d40803e400390426283"
        "008042400f90464760804640009044570c80444000904359308043400290456530804540"
        "0e90476b308047400f904b448140804b40029047680c80474000ff2f00"
    )
    mid196 = os.path.join(tmp, "bar_sliver.mid")
    open(mid196, "wb").write(smf196)

    rc196, so196, se196 = run(exe, mid196, "--verify")
    out196 = so196 + se196
    check(rc196 == 0, "4/8 小节不再顶过拍号（旧版退出码 5）", "%d %s" % (rc196, out196[-220:]))
    check("[FAIL]" not in out196 and "拍数" in so196,
          "文本谱核对通过，没有失败行", out196[-260:])
    # 修前的形态：末列那颗 16 tick 的碎屑印成 `%%` 挂在 `#4` 后面，小节 2.125 拍。
    check("#4 2%%" not in out196,
          "碎屑不再印成 `%%` 挂在小节线前", out196[-260:])
    # 逐小节折算：含 `[4/8]` 的那一行必须正好 2.0 拍（修前 2.125）。
    bars196 = [seg for line in out196.splitlines() if "|" in line
               for seg in line.split("|") if seg.strip()]
    beats196 = [bar_beats(b) for b in bars196]
    check(any(b is not None and abs(b - 2.0) < 1e-9 for b in beats196),
          "4/8 小节印出 2.0 拍（修前 2.125），实测 %s"
          % [None if b is None else round(b, 3) for b in beats196],
          out196[-300:])
    # 挪走的那颗音头要落在下一小节的第一列，音尾（跨线的那半截）跟着走。
    check("2%%  |" in out196 or out196.splitlines()[-1].strip().startswith("2%%"),
          "被挪走的音头出现在下一小节第一列", out196[-300:])

    group("[197] v1.244.0 --no-quantize 的近似小节按成因分开报（不再一律说「吸附到最近档」）")
    # 旧版把 --no-quantize 下所有拍数不满的小节整块倒进一个桶，提示语一句话
    # 断定成因是「记谱只能吸附到最近档」。130 份素材实测：9 份共 19 处近似
    # 小节的差额与模型算出的「印不出来的空档」一 tick 不差，没有一处是吸附
    # 造成的（.probe/v1244/approx_scan.py）。现在按成因分桶，判据强度不变。
    rc197, so197, se197 = run(exe, os.path.join(FIXTURES, "humanized.mid"),
                              "--verify", "--no-quantize")
    out197 = so197 + se197
    check(rc197 == 0, "--no-quantize 仍只提示、不影响退出码",
          "%d %s" % (rc197, out197[-240:]))
    check("印不出来的空档" in out197, "报告给出真实成因（印不出来的空档）",
          out197[-280:])
    check("吸附到最近档" not in out197, "不再把对得上账的差额说成「吸附」",
          out197[-280:])
    check("提示：2 处小节的拍数与拍号之差" in out197
          and "2 小节只能近似记谱" in out197,
          "提示条数与通过行的近似小节数一致", out197[-280:])
    # 全量素材交叉核对：通过行的「N 小节只能近似记谱」必须等于提示条数之和
    # （同一事实两句别打架），且每份都仍以 0 退出。
    mism197 = []
    for f197 in sorted(glob.glob(os.path.join(FIXTURES, "*.mid"))):
        r7, o7, e7 = run(exe, f197, "--verify", "--no-quantize")
        t7 = o7 + e7
        m7 = re.search(r"，(\d+) 小节只能近似记谱", t7)
        if not m7:
            continue
        loose7 = int(m7.group(1))
        got7 = sum(int(n) for n in re.findall(
            r"提示：(\d+) 处小节(?:拍数不满|的拍数与拍号之差)", t7))
        if r7 != 0 or loose7 != got7:
            mism197.append("%s rc=%d 近似 %d / 提示 %d"
                           % (os.path.basename(f197), r7, loose7, got7))
    check(not mism197, "全部素材：近似小节数与提示条数对得上账",
          "；".join(mism197[:5]))

    group("[198] v1.246.0 倚音的主音落在第 2/3 声部时，MusicXML 不再整颗丢掉它")
    # 一条轨里两层（钢琴左手常这样写）：上层 76 号音铺满两小节，下层先压一个
    # 整小节的 48，再弹一个 40 tick 的短音（49）落到主音（50）。splitVoices
    # 会把主音分到第 2 声部，而倚音固定归声部 0——旧版 XML 写端要
    # `seg.voice == 0` 才肯写 <grace/>，倚音自身又被写端跳过，于是整颗音在
    # MusicXML 里消失：文本谱印着 `(#1,)2,`、网页有 class='grace'，XML 只有
    # 8 颗音，而报告里的「共提取 9 个音符」照旧数着它。三端在此分叉。
    smf198 = bytes.fromhex(
        "4d546864000000060000000101e04d54726b0000006100ff58040402180800ff5902"
        "000000904c50009030508360804c4000904c508360804c4000904c508360804c4000"
        "904c508360804c4000904c5000803040836090315028803140009032508338804c4"
        "000904c50008032408740804c4000ff2f00"
    )
    mid198 = os.path.join(tmp, "grace_voice2.mid")
    open(mid198, "wb").write(smf198)
    x198 = os.path.join(tmp, "grace_voice2.xml")
    h198 = os.path.join(tmp, "grace_voice2.html")
    rc198, so198, se198 = run(exe, mid198, "--verify")
    run(exe, mid198, "--musicxml", x198)
    run(exe, mid198, "--html", h198)
    xml198 = open(x198, encoding="utf-8", errors="replace").read()
    html198 = open(h198, encoding="utf-8", errors="replace").read()
    check(rc198 == 0 and "文本谱核对" in so198 and "拍数守恒" in so198,
          "样本自检通过（两小节拍数守恒、无失败行）",
          "%d %s" % (rc198, (so198 + se198)[-220:]))
    check("(#1,)2," in so198, "文本谱把倚音印在主音前（`(#1,)2,`）", so198[-260:])
    check("class='grace'" in html198 and "#1," in html198,
          "网页版也印了这颗倚音", html198[-260:])
    check(xml198.count("<grace/>") == 1,
          "MusicXML 写出一个 <grace/>，实际 %d 个" % xml198.count("<grace/>"),
          xml198[:260])
    # 数值判据：源文件 9 颗音（8 颗主音 + 1 颗倚音），XML 的 <pitch> 也必须是 9。
    # 只断言「有 <grace/>」会放过「倚音补上了、别的音又丢了」。
    check(xml198.count("<pitch>") == 9,
          "MusicXML 的 <pitch> 等于源音数 9，实际 %d 个" % xml198.count("<pitch>"),
          xml198[:260])

    group("[199] v1.299.0 SVG 五线谱：从同一份 MusicXML 渲染，符号数可独立数出")
    # 参考项目 MidiSheetMusicC 是 GDI+/JPEG、Windows 专用；本项目选择
    # 自包含 SVG：CLI / WASM / 网页下载共用 renderStaffSvg()，且它只吃
    # renderMusicXml() 的产物，不另开一条音名/节奏判据。
    mid199 = os.path.join(FIXTURES, "modulation.mid")
    x199a = os.path.join(tmp, "staff_a.xml")
    x199b = os.path.join(tmp, "staff_b.xml")
    s199a = os.path.join(tmp, "staff_a.svg")
    s199b = os.path.join(tmp, "staff_b.svg")
    rc199a, so199a, se199a = run(exe, mid199, "--musicxml", x199a, "--svg", s199a)
    rc199b, _, _ = run(exe, mid199, "--musicxml", x199b)
    check(rc199a == 0, "--svg 与 --musicxml 同时给出时正常退出",
          "%d %s" % (rc199a, (so199a + se199a)[-200:]))
    check(rc199b == 0 and os.path.exists(s199a), "SVG 文件确实落盘",
          "%d %s" % (rc199b, s199a))
    xml199 = open(x199a, encoding="utf-8").read()
    xml199b = open(x199b, encoding="utf-8").read()
    check(xml199 == xml199b, "加 --svg 不改变 MusicXML 一个字节")
    svg199 = open(s199a, encoding="utf-8").read()
    run(exe, mid199, "--svg", s199b)
    check(svg199 == open(s199b, encoding="utf-8").read(),
          "同一输入的 SVG 逐字节同输出")
    rx199 = ET.fromstring(xml199)
    rs199 = ET.fromstring(svg199)
    def nx199(tag): return len(rx199.findall(".//" + tag))
    def ns199(cls): return len(rs199.findall('.//*[@class="%s"]' % cls))
    pairs199 = [("pitch", "notehead"), ("rest", "rest"), ("lyric", "lyric"),
                ("harmony", "harmony")]
    mism199 = [(a, b, nx199(a), ns199(b)) for a, b in pairs199 if nx199(a) != ns199(b)]
    check(not mism199, "符头/休止/歌词/和弦逐个与 MusicXML 对得上账",
          str(mism199))
    tie199 = len([t for t in rx199.findall(".//tie") if t.get("type") == "stop"])
    check(tie199 == ns199("tie"), "延音线弧数等于 XML 的 tie stop 数",
          "%d/%d" % (tie199, ns199("tie")))
    staff199 = 0
    for part199 in rx199.findall("part"):
        st199 = 1
        for m199 in part199.findall("measure"):
            at199 = m199.find("attributes")
            if at199 is not None and at199.find("staves") is not None:
                st199 = int(at199.find("staves").text)
            staff199 += 5 * st199
    check(staff199 == ns199("staff"),
          "每小节每谱表五行谱线",
          "%d/%d" % (staff199, ns199("staff")))
    # v1.300.0：谱号 / 拍号只在每行首小节与记号变化处画，不再每小节重复。
    # modulation 12 小节/轨 × 2 轨 = 3 行 × 2 把 = 6 把谱号、12 个拍号数字。
    check(ns199("clef") == 6 and ns199("timesig") == 12,
          "谱号拍号按行首绘制，不是每小节重复一次",
          "clef=%d timesig=%d" % (ns199("clef"), ns199("timesig")))
    mid200 = os.path.join(FIXTURES, "meter.mid")
    s200 = os.path.join(tmp, "staff_meter.svg")
    rc200, so200, se200 = run(exe, mid200, "--svg", s200)
    check(rc200 == 0 and os.path.exists(s200), "变拍号素材也能出 SVG",
          "%d %s" % (rc200, (so200 + se200)[-200:]))
    rx200 = ET.fromstring(open(s200, encoding="utf-8").read())
    n200 = lambda cls: len(rx200.findall('.//*[@class="%s"]' % cls))
    check(n200("clef") == 6 and n200("timesig") == 12,
          "中途变拍号就地补画，谱号数仍小于小节数",
          "clef=%d timesig=%d" % (n200("clef"), n200("timesig")))
    check("春" in svg199 or not nx199("lyric"), "中文歌词原样进 SVG")
    check("<script" not in svg199 and "http://www.w3.org/2000/svg" in svg199,
          "SVG 自包含且无脚本")
    # v1.301.0：符干方向按音高位置（中线以上朝下、以下朝上），
    # 复用 SVG 守卫的关系判据，防止「数对了画反了」。
    dirs199 = stem_direction_errors(rx199, rs199)
    check(not dirs199, "符干方向按中线判定，无反向（%d 处异常）" % len(dirs199),
          str(dirs199[:2]))

    # v1.302.0：<staff> 是子元素不是属性，大谱表下行谱必须落到 bass 位置。
    # 早先按属性读恒取 1，把下行谱画到 treble 位置（低音越偏低得越远）。
    mid199g = os.path.join(FIXTURES, "grand_staff.mid")
    x199g = os.path.join(tmp, "grand_a.xml")
    s199g = os.path.join(tmp, "grand_a.svg")
    rc199g, _, se199g = run(exe, mid199g, "--musicxml", x199g, "--svg", s199g)
    check(rc199g == 0, "大谱表素材 SVG 导出成功", se199g[-200:])
    if rc199g == 0:
        rx199g = ET.fromstring(open(x199g, encoding="utf-8").read())
        rs199g = ET.fromstring(open(s199g, encoding="utf-8").read())
        pos199g = notehead_position_errors(rx199g, rs199g)
        check(not pos199g, "大谱表每颗符头落在 XML 音高+staff 指定位置（%d 处异常）"
              % len(pos199g), str(pos199g[:2]))
        # 下行谱 C2 的 cy 必须是 bass 映射的 184，不是误读的 180。
        cy199g = [float(e.get("cy")) for e in rs199g.iter()
                  if e.get("class") == "notehead"]
        check(184 in cy199g and 180 not in cy199g,
              "大谱表下行谱 C2 落位 184 而非误读的 180")

    # v1.303.0：休止符没有音高，必须画在本谱表中线，不随谱号翻转。
    # bend_octave.mid 有高音 + 低音两个谱表，各自带休止符，一材两验。
    # v1.304.0：全休止符例外，按规范挂第四线下方，见 longbar.mid。
    mid199r = os.path.join(FIXTURES, "bend_octave.mid")
    x199r = os.path.join(tmp, "rest_a.xml")
    s199r = os.path.join(tmp, "rest_a.svg")
    rc199r, _, se199r = run(exe, mid199r, "--musicxml", x199r, "--svg", s199r)
    check(rc199r == 0, "高低音双谱表素材 SVG 导出成功", se199r[-200:])
    if rc199r == 0:
        rx199r = ET.fromstring(open(x199r, encoding="utf-8").read())
        rs199r = ET.fromstring(open(s199r, encoding="utf-8").read())
        rp199r = rest_position_errors(rx199r, rs199r)
        check(not rp199r, "休止符画在本谱表中线，不随谱号翻转（%d 处异常）"
              % len(rp199r), str(rp199r[:2]))

    # v1.304.0：全休止符必须挂第四线下方。longbar.mid 有 2 个 whole rest，
    # 旧版一刀切画到第三线，数量/谱号判据全绿，只有按类型还原落位才抓得到。
    mid199w = os.path.join(FIXTURES, "longbar.mid")
    x199w = os.path.join(tmp, "whole_a.xml")
    s199w = os.path.join(tmp, "whole_a.svg")
    rc199w, _, se199w = run(exe, mid199w, "--musicxml", x199w, "--svg", s199w)
    check(rc199w == 0, "全休止符素材 SVG 导出成功", se199w[-200:])
    if rc199w == 0:
        rx199w = ET.fromstring(open(x199w, encoding="utf-8").read())
        rs199w = ET.fromstring(open(s199w, encoding="utf-8").read())
        wh199w = [n for n in rx199w.findall(".//note")
                  if n.find("rest") is not None and n.findtext("type") == "whole"]
        check(len(wh199w) > 0, "全休止符素材确实含 whole rest（不做零样本空转）",
              "%d 个" % len(wh199w))
        rp199w = rest_position_errors(rx199w, rs199w)
        check(not rp199w, "全休止符挂第 4 线下方，其余休止符仍在中线（%d 处异常）"
              % len(rp199w), str(rp199w[:2]))
        # v1.307.0：几何重钉——whole 矩形 70..77（path y=70，挂第 4 线），
        # half 矩形 73..80（path y=73，坐第 3 线）；旧版 82/82/77。
        wy199w = []
        for e199w in rs199w.iter():
            if e199w.get("class") == "rest":
                m199w = re.search(r"M-?\d+\s+(-?\d+)", e199w.get("d", ""))
                if m199w:
                    wy199w.append(int(m199w.group(1)))
        check(wy199w == [70, 70, 73],
              "全休止符 path y=70/70（挂第 4 线）、二分 y=73（坐第 3 线）",
              str(wy199w))
        # 带附点的全休止符此前不画附点（长小节素材的 2 颗 whole rest 都带点）。
        d199w = [int(float(e199w.get("cy"))) for e199w in rs199w.iter()
                 if e199w.get("class") == "dot"]
        check(d199w == [75, 75],
              "带附点的全休止符补出附点，落在第三间（cy=75/75）", str(d199w))
        dp199w = dot_position_errors(rx199w, rs199w)
        check(not dp199w, "休止符附点落位零异常（%d 处）" % len(dp199w),
              str(dp199w[:2]))

    # v1.307.0：附点整族此前无判据——dotted rest 在 drawRest() 里完全不画点，
    # 带附点音符一律 cy=y-3（不在间里）。html_dots.mid 同时含附点音符与
    # 附点休止符（17 个 <dot/>，旧 SVG 只有 16 个 circle 且全部偏 2~3px）。
    mid199d = os.path.join(FIXTURES, "html_dots.mid")
    x199d = os.path.join(tmp, "dot_a.xml")
    s199d = os.path.join(tmp, "dot_a.svg")
    rc199d, _, se199d = run(exe, mid199d, "--musicxml", x199d, "--svg", s199d)
    check(rc199d == 0, "附点素材 SVG 导出成功", se199d[-200:])
    if rc199d == 0:
        rx199d = ET.fromstring(open(x199d, encoding="utf-8").read())
        rs199d = ET.fromstring(open(s199d, encoding="utf-8").read())
        nd199d = len(rx199d.findall(".//dot"))
        sd199d = len([e199d for e199d in rs199d.iter()
                      if e199d.get("class") == "dot"])
        check(nd199d == 17 and sd199d == nd199d,
              "附点总数等于 XML <dot/>（含休止符附点，不再丢 1 颗）",
              "%d/%d" % (nd199d, sd199d))
        dp199d = dot_position_errors(rx199d, rs199d)
        check(not dp199d, "附点全部落在间里、横向 14px（%d 处异常）"
              % len(dp199d), str(dp199d[:2]))

    # v1.305.0：调号按本谱表线间落位，不能按 i%3 排螺旋（3 个降号第 2 个
    # 就掉出谱表底线），低音谱表也不能照搬高音位置。modulation.mid 两轨
    # 各 2 升 + 1 降，高音与低音谱表都有非零调号，一材两验。
    mid199k = os.path.join(FIXTURES, "modulation.mid")
    x199k = os.path.join(tmp, "key_a.xml")
    s199k = os.path.join(tmp, "key_a.svg")
    rc199k, _, se199k = run(exe, mid199k, "--musicxml", x199k, "--svg", s199k)
    check(rc199k == 0, "转调素材 SVG 导出成功", se199k[-200:])
    if rc199k == 0:
        rx199k = ET.fromstring(open(x199k, encoding="utf-8").read())
        rs199k = ET.fromstring(open(s199k, encoding="utf-8").read())
        kx199k = [e for e in rs199k.iter() if e.get("class") == "keysig"]
        check(len(kx199k) > 0, "转调素材确实画出非零调号（不做零样本空转）",
              "%d 个" % len(kx199k))
        kp199k = keysig_position_errors(rx199k, rs199k)
        check(not kp199k, "调号升降号落在本谱表线间上（%d 处异常）" % len(kp199k),
              str(kp199k[:2]))
        ky199k = [int(float(e.get("y"))) for e in kx199k]
        check(580 in ky199k and 592 not in ky199k,
              "低音谱表升号按低音线间落位（580，不照搬高音 592）",
              str(ky199k))

    # v1.306.0：加线只画到符头压住的加线为止。高音谱表的 G5（顶线上方第一间）
    # 与 D4（底线下第一间）不压线，旧版用 y-5 / y+5 的余量各多补一条假加线。
    # absurd_meter.mid 第一小节 C5/C4/D4/E4/F4 里 C4 真的压线（y=110），D4 不该补。
    mid199l = os.path.join(FIXTURES, "absurd_meter.mid")
    x199l = os.path.join(tmp, "ledger_a.xml")
    s199l = os.path.join(tmp, "ledger_a.svg")
    rc199l, _, se199l = run(exe, mid199l, "--musicxml", x199l, "--svg", s199l)
    check(rc199l == 0, "加线素材 SVG 导出成功", se199l[-200:])
    if rc199l == 0:
        rx199l = ET.fromstring(open(x199l, encoding="utf-8").read())
        rs199l = ET.fromstring(open(s199l, encoding="utf-8").read())
        ll199l = [e for e in rs199l.iter() if e.get("class") == "ledger"]
        check(len(ll199l) > 0, "素材确实画出加线（不做零样本空转）",
              "%d 条" % len(ll199l))
        lp199l = ledger_position_errors(rx199l, rs199l)
        check(not lp199l, "加线只画到符头所在加线为止（%d 处异常）" % len(lp199l),
              str(lp199l[:2]))
        ly199l = [int(float(e.get("y1"))) for e in ll199l]
        check(ly199l == [110],
              "D4 不再多画假加线（全曲只留 C4 的 1 条 y=110）", str(ly199l))

    # v1.308.0：演奏法记号（#120）。旧版把 MusicXML 元素名当文字印在谱面上
    # （写着 staccatissimo），且 SvgNote 单字段覆盖只剩最后一个记号。
    # expression.mid 有 7 颗音带记号（staccatissimo 1 / staccato 1 / accent 4 /
    # trill-mark 1），逐颗核图形符号与落位。
    mid199m = os.path.join(FIXTURES, "expression.mid")
    x199m = os.path.join(tmp, "artic_a.xml")
    s199m = os.path.join(tmp, "artic_a.svg")
    rc199m, _, se199m = run(exe, mid199m, "--musicxml", x199m, "--svg", s199m)
    check(rc199m == 0, "演奏法素材 SVG 导出成功", se199m[-200:])
    if rc199m == 0:
        rx199m = ET.fromstring(open(x199m, encoding="utf-8").read())
        rs199m = ET.fromstring(open(s199m, encoding="utf-8").read())
        am199m = [e for e in rs199m.iter() if e.get("class") == "artic"]
        marks199m = [e.get("data-mark") for e in am199m]
        check(len(am199m) == 7, "素材的 7 处演奏法记号逐个画出（不做零样本空转）",
              "%d 个 %s" % (len(am199m), marks199m))
        ap199m = artic_position_errors(rx199m, rs199m)
        check(not ap199m, "演奏法记号以符号落在符干对侧（%d 处异常）" % len(ap199m),
              str(ap199m[:2]))
        word199m = [e for e in am199m if (e.text or "").strip() in
                    ("staccatissimo", "staccato", "accent", "tenuto")]
        check(not word199m and
              any(e.get("data-mark") == "trill-mark" and (e.text or "") == "tr"
                  for e in am199m),
              "图形记号不印英文原名，颤音只写 tr")

    # v1.309.0：符尾（#121）。旧版只画符干不画符尾，无连梁的八分/十六分
    # 音符与四分音符在谱面上长得一样。expression.mid 有 2 颗该挂符尾的音
    # （十六分 1 颗两条、八分 1 颗一条），逐颗核 data-flags / data-type 与挂点。
    mid199n = os.path.join(FIXTURES, "expression.mid")
    x199n = os.path.join(tmp, "flag_a.xml")
    s199n = os.path.join(tmp, "flag_a.svg")
    rc199n, _, se199n = run(exe, mid199n, "--musicxml", x199n, "--svg", s199n)
    check(rc199n == 0, "符尾素材 SVG 导出成功", se199n[-200:])
    if rc199n == 0:
        rx199n = ET.fromstring(open(x199n, encoding="utf-8").read())
        rs199n = ET.fromstring(open(s199n, encoding="utf-8").read())
        fg199n = [e for e in rs199n.iter() if e.get("class") == "flag"]
        bars199n = sum((e.get("d") or "").count("M") for e in fg199n)
        kinds199n = sorted((e.get("data-flags"), e.get("data-type")) for e in fg199n)
        check(len(fg199n) == 2 and bars199n == 3
              and kinds199n == [("1", "eighth"), ("2", "16th")],
              "素材的 2 颗无梁短音各挂符尾（共 3 条：八分 1 + 十六分 2）",
              "%d 条 %s" % (bars199n, kinds199n))
        fp199n = flag_position_errors(rx199n, rs199n)
        check(not fp199n, "符尾挂在符干末端、沿符干每条挪 8px 并朝右弯（%d 处异常）"
              % len(fp199n), str(fp199n[:2]))
    # 全量素材交叉核对：需要符尾的音数与 SVG 符尾元素数、总条数三者对账。
    need_n, bars_n, elem_n, flagbars_n, bad_n = 0, 0, 0, 0, []
    for fn in sorted(glob.glob(os.path.join(FIXTURES, "*.mid"))):
        xn = os.path.join(tmp, "flag_all.xml")
        sn = os.path.join(tmp, "flag_all.svg")
        rcn, _, _ = run(exe, fn, "--musicxml", xn, "--svg", sn)
        if rcn != 0 or not os.path.exists(xn) or not os.path.exists(sn):
            bad_n.append(os.path.basename(fn))
            continue
        rxn = ET.fromstring(open(xn, encoding="utf-8").read())
        rsn = ET.fromstring(open(sn, encoding="utf-8").read())
        want_per = {"eighth": 1, "16th": 2, "32nd": 3, "64th": 4, "128th": 5}
        e = 0
        for nt in rxn.iter("note"):
            if nt.find("rest") is not None:
                continue
            if nt.find("beam") is not None:
                continue
            w = want_per.get(nt.findtext("type") or "", 0)
            if w:
                e += 1
                bars_n += w
        need_n += e
        elems = [x for x in rsn.iter() if x.get("class") == "flag"]
        elem_n += len(elems)
        flagbars_n += sum(int(x.get("data-flags") or 0) for x in elems)
    check(not bad_n and elem_n == need_n and flagbars_n == bars_n and need_n == 142,
          "全量素材 142 颗无梁短音 ⇒ 142 个符尾元素 / 232 条符尾（三方对账）",
          "need=%d elem=%d bars=%d/%d bad=%s"
          % (need_n, elem_n, flagbars_n, bars_n, bad_n[:3]))

    # v1.310.0：连音线（#122）。旧版固定画在符头上方 y-20、控制点只按起音
    # y1-36（7 条里 6 条弧顶偏高，起音符干朝上时从符干中间穿过）；只按 voice
    # 存、嵌套 number 互相覆盖；换行清空只剩 nx-24 幽灵弧。130 份素材里只有
    # karaoke(3)/meter(2)/modulation(2) 共 7 条，逐份按布局口径对账。
    slur_files = {"karaoke.mid": 3, "meter.mid": 2, "modulation.mid": 2}
    slur_tot, slur_bad = 0, []
    for fn in sorted(glob.glob(os.path.join(FIXTURES, "*.mid"))):
        xs = os.path.join(tmp, "slur_all.xml")
        ss = os.path.join(tmp, "slur_all.svg")
        rcs, _, _ = run(exe, fn, "--musicxml", xs, "--svg", ss)
        if rcs != 0 or not os.path.exists(xs) or not os.path.exists(ss):
            slur_bad.append((os.path.basename(fn), "rc=%d" % rcs))
            continue
        rxs = ET.fromstring(open(xs, encoding="utf-8").read())
        rss = ET.fromstring(open(ss, encoding="utf-8").read())
        paths = [e for e in rss.iter() if e.get("class") == "slur"]
        want = slur_files.get(os.path.basename(fn), 0)
        if len(paths) != want:
            slur_bad.append((os.path.basename(fn), "条数 %d/%d" % (len(paths), want)))
        slur_tot += len(paths)
        es = slur_position_errors(rxs, rss)
        if es:
            slur_bad.append((os.path.basename(fn), str(es[:1])))
    check(not slur_bad and slur_tot == 7,
          "全量素材 7 条连音线逐段落位、弧顶与落侧对账（karaoke 3 / meter 2 / modulation 2）",
          "tot=%d bad=%s" % (slur_tot, slur_bad[:2]))
    mid199p = os.path.join(FIXTURES, "karaoke.mid")
    x199p = os.path.join(tmp, "slur_a.xml")
    s199p = os.path.join(tmp, "slur_a.svg")
    rc199p, _, se199p = run(exe, mid199p, "--musicxml", x199p, "--svg", s199p)
    check(rc199p == 0, "连音线素材 SVG 导出成功", se199p[-200:])
    if rc199p == 0:
        txt199p = open(s199p, encoding="utf-8").read()
        check('d="M246 90 Q258 69 271 85"' in txt199p and
              'd="M296 80 Q308 59 321 75"' in txt199p and
              'd="M506 60 Q518 39 531 55"' in txt199p,
              "karaoke 的 3 条连音线弧顶按两端更低侧再外移 16px（不再拿起音 y1-36）")
        check("Q258 74" not in txt199p and "Q308 64" not in txt199p and
              "Q518 44" not in txt199p,
              "旧版固定控制点 y=起音 y-36 的路径不再出现")

    # v1.311.0：延音线（#123）。旧版固定画在符头上方 y-14、按 voice 单键且
    # 每换谱行清空：319 对里 37 对符干朝上弧线压符干、68 段跨行只剩 nx-24
    # 幽灵弧、和弦同声部 16 对互相顶掉起音。130 份逐份对账（387 段 = 319 + 68）。
    tie_want = {"absurd_meter.mid": 318, "long_tie.mid": 5, "longbar.mid": 6,
                "lyric_chord.mid": 12, "meter_offset.mid": 5, "odd_meter.mid": 13,
                "parts.mid": 16, "pedal_channels.mid": 1, "poly_triplet.mid": 1,
                "polyphony.mid": 1, "sample.mid": 2, "sysex_gs_normal.mid": 1,
                "sysex_unknown.mid": 1, "track_pedal.mid": 2,
                "triplet_quarter.mid": 1, "voice_trio.mid": 1,
                "xml_structure.mid": 1}
    tie_tot, tie_stops, tie_bad = 0, 0, []
    beam_xml, beam_lines, beam_bad = 0, 0, []
    for fn in sorted(glob.glob(os.path.join(FIXTURES, "*.mid"))):
        xs = os.path.join(tmp, "tie_all.xml")
        ss = os.path.join(tmp, "tie_all.svg")
        rcs, _, _ = run(exe, fn, "--musicxml", xs, "--svg", ss)
        if rcs != 0 or not os.path.exists(xs) or not os.path.exists(ss):
            tie_bad.append((os.path.basename(fn), "rc=%d" % rcs))
            continue
        rxs = ET.fromstring(open(xs, encoding="utf-8").read())
        rss = ET.fromstring(open(ss, encoding="utf-8").read())
        paths = [e for e in rss.iter() if e.get("class") == "tie"]
        want = tie_want.get(os.path.basename(fn), 0)
        if len(paths) != want:
            tie_bad.append((os.path.basename(fn), "段数 %d/%d" % (len(paths), want)))
        tie_tot += len(paths)
        tie_stops += len([t for t in rxs.findall(".//tie") if t.get("type") == "stop"])
        et = tie_position_errors(rxs, rss)
        if et:
            tie_bad.append((os.path.basename(fn), str(et[:1])))
        beam_xml += len(rxs.findall(".//beam"))
        beam_lines += len([e for e in rss.iter() if e.get("class") == "beam"])
        eb = beam_position_errors(rxs, rss)
        if eb:
            beam_bad.append((os.path.basename(fn), str(eb[:1])))
    check(not tie_bad and tie_tot == 387 and tie_stops == 319,
          "全量素材 387 段延音线逐段核对几何与落侧（319 对 + 68 跨行续接）",
          "tot=%d stops=%d bad=%s" % (tie_tot, tie_stops, tie_bad[:2]))
    # v1.312.0：连梁（#124）。旧版 579 个 <beam> 各画一条 22px 水平短线；
    # 新版按 (staff, voice) 成组，v1.324.0 新增 dense_lyric 后为 611 -> 264 段。
    check(not beam_bad and beam_lines == 264 and beam_xml == 611,
          "全量素材 611 个 <beam> 归并成 264 条梁线逐段对齐",
          "xml=%d lines=%d bad=%s" % (beam_xml, beam_lines, beam_bad[:2]))
    mid199t = os.path.join(FIXTURES, "long_tie.mid")
    x199t = os.path.join(tmp, "tie_a.xml")
    s199t = os.path.join(tmp, "tie_a.svg")
    rc199t, _, se199t = run(exe, mid199t, "--musicxml", x199t, "--svg", s199t)
    check(rc199t == 0, "延音线素材 SVG 导出成功", se199t[-200:])
    if rc199t == 0:
        txt199t = open(s199t, encoding="utf-8").read()
        check('d="M876 114 Q927 128 978 114"' in txt199t and
              'd="M234 454 Q240 468 246 454"' in txt199t and
              'd="M222 426 Q234 412 246 426"' not in txt199t,
              "long_tie 跨谱行延音线在行末与下一行各画一段续接，不再只剩 nx-24 幽灵弧")
    mid199c = os.path.join(FIXTURES, "lyric_chord.mid")
    x199c = os.path.join(tmp, "tie_c.xml")
    s199c = os.path.join(tmp, "tie_c.svg")
    rc199c, _, se199c = run(exe, mid199c, "--musicxml", x199c, "--svg", s199c)
    check(rc199c == 0, "和弦延音素材 SVG 导出成功", se199c[-200:])
    if rc199c == 0:
        txt199c = open(s199c, encoding="utf-8").read()
        check('d="M246 424 Q271 438 296 424"' in txt199c and
              'd="M246 404 Q271 418 296 404"' in txt199c and
              'd="M272 386 Q284 372 296 386"' not in txt199c,
              "lyric_chord 和弦同声部各音各按音高配对成弧，不再退化成幽灵短弧")

    # v1.312.0：连梁（#124）夹具抽查——多级梁、钩形梁、和弦重复 beam 合并。
    mid199b = os.path.join(FIXTURES, "beam_levels.mid")
    x199b = os.path.join(tmp, "beam_a.xml")
    s199b = os.path.join(tmp, "beam_a.svg")
    rc199b, _, se199b = run(exe, mid199b, "--musicxml", x199b, "--svg", s199b)
    check(rc199b == 0, "多级连梁素材 SVG 导出成功", se199b[-200:])
    if rc199b == 0:
        t199b = open(s199b, encoding="utf-8").read()
        nb199b = t199b.count('class="beam"')
        check(nb199b == 31 and
              'data-level="1" data-role="run" x1="240" y1="74" x2="258" y2="69"' in t199b and
              'data-level="2" data-role="run" x1="240" y1="82" x2="258" y2="77"' in t199b and
              'x1="246" y1="76" x2="268"' not in t199b,
              "beam_levels 85 个 <beam> 归并成 31 段：主梁横跨整组、次梁偏 8px、不再 85 条 22px 短线")
    mid199h = os.path.join(FIXTURES, "beam_hooks.mid")
    x199h = os.path.join(tmp, "beam_h.xml")
    s199h = os.path.join(tmp, "beam_h.svg")
    rc199h, _, se199h = run(exe, mid199h, "--musicxml", x199h, "--svg", s199h)
    check(rc199h == 0, "钩形连梁素材 SVG 导出成功", se199h[-200:])
    if rc199h == 0:
        t199h = open(s199h, encoding="utf-8").read()
        check(t199h.count('class="beam"') == 26 and
              'data-level="2" data-role="forward hook" x1="240" y1="84" x2="244" y2="83"' in t199h and
              'data-level="2" data-role="backward hook" x1="252" y1="81" x2="258" y2="79"' in t199h,
              "beam_hooks 56 个 <beam> 归并成 26 段，16-8-16 的两段钩形梁朝组内伸出")
    mid199d = os.path.join(FIXTURES, "html_dots.mid")
    x199d = os.path.join(tmp, "beam_d.xml")
    s199d = os.path.join(tmp, "beam_d.svg")
    rc199d, _, se199d = run(exe, mid199d, "--musicxml", x199d, "--svg", s199d)
    check(rc199d == 0, "和弦连梁素材 SVG 导出成功", se199d[-200:])
    if rc199d == 0:
        t199d = open(s199d, encoding="utf-8").read()
        check(t199d.count('class="beam"') == 3 and
              'data-level="1" data-role="run" x1="240" y1="76" x2="258" y2="71"' in t199d,
              "html_dots 和弦成员重复写的 9 个 <beam> 合并成 3 条梁，不再叠画")


    # v1.313.0：歌词 / 和弦名 / 方向记号的落位与避让（#125）夹具抽查。
    mid199q = os.path.join(FIXTURES, "lyric_track.mid")
    x199q = os.path.join(tmp, "ann_lyric.xml")
    s199q = os.path.join(tmp, "ann_lyric.svg")
    rc199q, _, se199q = run(exe, mid199q, "--musicxml", x199q, "--svg", s199q)
    check(rc199q == 0, "和弦转位素材 SVG 导出成功", se199q[-200:])
    if rc199q == 0:
        t199q = open(s199q, encoding="utf-8").read()
        check('<text class="harmony" x="456" y="38" font-size="11" data-kind="harmony" '
              'data-tick="0" data-offset="0" data-row="0" data-staff="1">Em7/G</text>' in t199q and
              '<text class="harmony" x="506" y="38" font-size="11" data-kind="harmony" '
              'data-tick="960" data-offset="960" data-row="0" data-staff="1">Am</text>' in t199q,
              "lyric_track 第 2 小节 Am（offset 960）落在 tick 960 的 x=506，不再吸在小节头 x=462")
    mid199m = os.path.join(FIXTURES, "midtempo.mid")
    x199m = os.path.join(tmp, "ann_mid.xml")
    s199m = os.path.join(tmp, "ann_mid.svg")
    rc199m, _, se199m = run(exe, mid199m, "--musicxml", x199m, "--svg", s199m)
    check(rc199m == 0, "小节中途变速素材 SVG 导出成功", se199m[-200:])
    if rc199m == 0:
        t199m = open(s199m, encoding="utf-8").read()
        check('<text class="direction" x="246" y="38" font-size="11" data-kind="tempo" '
              'data-tick="0" data-offset="0" data-row="0" data-staff="1">♩=120</text>' in t199m and
              '<text class="direction" x="284" y="38" font-size="11" data-kind="tempo" '
              'data-tick="480" data-offset="480" data-row="0" data-staff="1">♩=90</text>' in t199m and
              '<text class="direction" x="321" y="38" font-size="11" data-kind="tempo" '
              'data-tick="1440" data-offset="1440" data-row="0" data-staff="1">♩=60</text>' in t199m,
              "midtempo 同小节三次变速按 offset 落 x=246/284/321 并依次避让（不再都挤在 212/246/280）")
    mid199v = os.path.join(FIXTURES, "voice_trio.mid")
    x199v = os.path.join(tmp, "ann_trio.xml")
    s199v = os.path.join(tmp, "ann_trio.svg")
    rc199v, _, se199v = run(exe, mid199v, "--musicxml", x199v, "--svg", s199v)
    check(rc199v == 0, "同轨三声部素材 SVG 导出成功", se199v[-200:])
    if rc199v == 0:
        t199v = open(s199v, encoding="utf-8").read()
        check(t199v.count('class="wedge"') == 3 and
              '<path class="wedge" data-kind="wedge" data-wedge="crescendo" data-tick="0" '
              'data-offset="0" data-row="0" data-staff="1" fill="none" '
              'd="M332 34 L350 29 M332 34 L350 39"/>' in t199v and
              '<path class="wedge" data-kind="wedge" data-wedge="diminuendo" data-tick="0" '
              'data-offset="0" data-row="1" data-staff="1" fill="none" '
              'd="M263 15 L281 20 M263 25 L281 20"/>' in t199v and
              '>stop</text>' not in t199v,
              "voice_trio 第 1 小节 11 条注记排成两行：3 个楔形按起音画「<」/「>」两段斜线、stop 不落笔")
    mid199p = os.path.join(FIXTURES, "pentatonic.mid")
    x199p = os.path.join(tmp, "ann_penta.xml")
    s199p = os.path.join(tmp, "ann_penta.svg")
    rc199p, _, se199p = run(exe, mid199p, "--musicxml", x199p, "--svg", s199p)
    check(rc199p == 0, "五声素材 SVG 导出成功", se199p[-200:])
    if rc199p == 0:
        t199p = open(s199p, encoding="utf-8").read()
        check('<text class="direction" x="246" y="10" font-size="11" data-kind="words" '
              'data-tick="0" data-offset="0" data-row="2" data-staff="1">G 徵调式（宫音 C）</text>' in t199p and
              t199p.count('class="lyric"') == 32 and
              '<text class="lyric" x="240" y="130" font-size="13" data-verse="1" data-row="0">春</text>' in t199p,
              "pentatonic 第 1 小节 4 条注记排成三行（宫音词在 row2 y=10），32 条歌词挂在对应符头正下方")
    mid199s = os.path.join(FIXTURES, "staff_switch.mid")
    x199s = os.path.join(tmp, "ann_staff.xml")
    s199s = os.path.join(tmp, "ann_staff.svg")
    rc199s, _, se199s = run(exe, mid199s, "--musicxml", x199s, "--svg", s199s)
    check(rc199s == 0, "大谱表换谱表素材 SVG 导出成功", se199s[-200:])
    if rc199s == 0:
        t199s = open(s199s, encoding="utf-8").read()
        check('<text class="direction" x="456" y="38" font-size="11" data-kind="dynamics" '
              'data-tick="0" data-offset="0" data-row="0" data-staff="2">ff</text>' in t199s and
              '<text class="direction" x="926" y="38" font-size="11" data-kind="dynamics" '
              'data-tick="960" data-offset="960" data-row="0" data-staff="2">ff</text>' in t199s,
              "staff_switch 第二谱表方向记号保留 data-staff=2，带 offset 的力度落在 x=926")
    mid199k = os.path.join(FIXTURES, "karaoke.mid")
    x199k = os.path.join(tmp, "ann_kara.xml")
    s199k = os.path.join(tmp, "ann_kara.svg")
    rc199k, _, se199k = run(exe, mid199k, "--musicxml", x199k, "--svg", s199k)
    check(rc199k == 0, "卡拉 OK 歌词素材 SVG 导出成功", se199k[-200:])
    if rc199k == 0:
        t199k = open(s199k, encoding="utf-8").read()
        check('<text class="lyric" x="267" y="130" font-size="13" data-verse="1" data-row="0">—</text>' in t199k and
              t199k.count('class="lyric"') == 8,
              "karaoke 延音补位「—」偏左 4px（x=267）挂在对应符头下，8 条歌词一条不少")

    # v1.314.0：调号横排、拍号接续、临时记号按调号/小节作用域落位（#126）。
    mid199ds = os.path.join(FIXTURES, "dyn_step.mid")
    x199ds = os.path.join(tmp, "acc_step.xml")
    s199ds = os.path.join(tmp, "acc_step.svg")
    rc199ds, _, se199ds = run(exe, mid199ds, "--musicxml", x199ds, "--svg", s199ds)
    check(rc199ds == 0, "降 E 调力度素材 SVG 导出成功", se199ds[-200:])
    if rc199ds == 0:
        t199ds = open(s199ds, encoding="utf-8").read()
        check(t199ds.count('class="accidental"') == 6 and
              '<text class="keysig" x="194" y="85" font-size="14">b</text>' in t199ds and
              '<text class="keysig" x="203" y="70" font-size="14">b</text>' in t199ds and
              '<text class="keysig" x="212" y="90" font-size="14">b</text>' in t199ds and
              '<text class="accidental" x="252" y="110" font-size="15" data-acc="flat">b</text>' in t199ds and
              '<text class="accidental" x="277" y="110" font-size="15" data-acc="natural">&#x266E;</text>' in t199ds,
              "dyn_step 三降号横排 x=194/203/212；每小节只印 D♭ 与还原号，调号已含的 E♭ 不重复印")
    mid199rh = os.path.join(FIXTURES, "rest_hole_nextbar.mid")
    x199rh = os.path.join(tmp, "acc_rh.xml")
    s199rh = os.path.join(tmp, "acc_rh.svg")
    rc199rh, _, se199rh = run(exe, mid199rh, "--musicxml", x199rh, "--svg", s199rh)
    check(rc199rh == 0, "四升号素材 SVG 导出成功", se199rh[-200:])
    if rc199rh == 0:
        t199rh = open(s199rh, encoding="utf-8").read()
        check(t199rh.count('class="accidental"') == 1 and
              '<text class="keysig" x="194" y="65" font-size="14">#</text>' in t199rh and
              '<text class="keysig" x="221" y="75" font-size="14">#</text>' in t199rh and
              '<text class="accidental" x="507" y="265" font-size="15" data-acc="natural">&#x266E;</text>' in t199rh and
              'x="732"' not in t199rh,
              "rest_hole_nextbar 四升号横排；D 自然印还原号，调号已含的 C# 不再印 #")
    mid199bh = os.path.join(FIXTURES, "beam_hooks.mid")
    x199bh = os.path.join(tmp, "acc_bh.xml")
    s199bh = os.path.join(tmp, "acc_bh.svg")
    rc199bh, _, se199bh = run(exe, mid199bh, "--musicxml", x199bh, "--svg", s199bh)
    check(rc199bh == 0, "钩形连梁素材 SVG 导出成功", se199bh[-200:])
    if rc199bh == 0:
        t199bh = open(s199bh, encoding="utf-8").read()
        check(t199bh.count('data-acc="sharp"') == 15 and
              t199bh.count('data-acc="natural"') == 5 and
              t199bh.count('class="accidental"') == 20,
              "beam_hooks 同小节重复的升号省印、回自然的同音补还原号（15 升 + 5 还原 = 20 条）")
    # v1.315.0：谱名超宽截断 / 小节号 / 小节线（框架族，#127）。
    mid199hn = os.path.join(FIXTURES, "hostile_name.mid")
    x199hn = os.path.join(tmp, "fw_hostile.xml")
    s199hn = os.path.join(tmp, "fw_hostile.svg")
    rc199hn, _, se199hn = run(exe, mid199hn, "--musicxml", x199hn, "--svg", s199hn)
    check(rc199hn == 0, "恶意/超长谱名素材 SVG 导出成功", se199hn[-200:])
    if rc199hn == 0:
        t199hn = open(s199hn, encoding="utf-8").read()
        pn199hn = [line for line in t199hn.splitlines() if 'class="partname"' in line]
        check(len(pn199hn) >= 2 and
              "Line Break" in pn199hn[0] and "\n" not in pn199hn[0] and
              ">长长长长长长长长…</text>" in pn199hn[1],
              "hostile_name 换行折成空格、80 个汉字截断为 8 字 + 省略号")
    mid199hi = os.path.join(FIXTURES, "html_meta_inject.mid")
    x199hi = os.path.join(tmp, "fw_html.xml")
    s199hi = os.path.join(tmp, "fw_html.svg")
    rc199hi, _, se199hi = run(exe, mid199hi, "--musicxml", x199hi, "--svg", s199hi)
    check(rc199hi == 0, "HTML 注入谱名素材 SVG 导出成功", se199hi[-200:])
    if rc199hi == 0:
        t199hi = open(s199hi, encoding="utf-8").read()
        pn199hi = t199hi.splitlines()[0] if 'class="partname"' in t199hi.splitlines()[0] else ""
        check('<script' not in t199hi and '&lt;script&gt;alert…' in t199hi and 'A&B' not in t199hi,
              "注入谱名被 XML 转义并截断，SVG 不含可执行 <script>")
    mid199at = os.path.join(FIXTURES, "aftertouch.mid")
    x199at = os.path.join(tmp, "fw_at.xml")
    s199at = os.path.join(tmp, "fw_at.svg")
    rc199at, _, se199at = run(exe, mid199at, "--musicxml", x199at, "--svg", s199at)
    check(rc199at == 0, "一般谱名素材 SVG 导出成功", se199at[-200:])
    if rc199at == 0:
        t199at = open(s199at, encoding="utf-8").read()
        check('class="partname" x="40" y="66" font-size="13">Aftertouch Vo…</text>' in t199at and
              'class="measureno" x="154" y="52" font-size="10">1</text>' in t199at and
              'class="barline" x1="360" y1="60" x2="360" y2="100" stroke-width="1"' in t199at and
              'class="barline" x1="990" y1="60" x2="990" y2="100" stroke-width="3"' in t199at,
              "aftertouch 超宽英文谱名截断，小节号与终线仍按 XML 落位")
    group("[200] v1.316.0 SVG 文本族控制字符折空格：换行/TAB 不再拆开 <text>")
    # 0x06 marker 的原文经 MusicXML 进入 SVG；旧版把 CRLF/TAB 原样塞进
    # <text>，浏览器里会把一条段落名拆成两行。SVG 这一端统一折成空格。
    def _vvlq(n):
        out = bytearray([n & 0x7F]); n >>= 7
        while n:
            out.append((n & 0x7F) | 0x80); n >>= 7
        return bytes(reversed(out))

    def _vmeta(kind, raw):
        return b"\xFF" + bytes([kind]) + _vvlq(len(raw)) + raw

    vev = [(0, _vmeta(0x03, b"Ctrl")),
           (0, _vmeta(0x06, b"Sec\r\nA\tB")),
           (0, b"\xC0\x00"),
           (0, b"\x90\x3C\x50"),
           (480, b"\x80\x3C\x40"),
           (480, _vmeta(0x2F, b""))]
    vbody = bytearray(); vlast = 0
    for vtick, vraw in vev:
        vbody += _vvlq(vtick - vlast) + vraw; vlast = vtick
    vmiddle = (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) +
               b"MTrk" + struct.pack(">I", len(vbody)) + bytes(vbody))
    with tempfile.TemporaryDirectory(prefix="m2j-v1316-") as td:
        vmid = os.path.join(td, "ctrl.mid")
        vx = os.path.join(td, "a.xml")
        vs = os.path.join(td, "a.svg")
        with open(vmid, "wb") as f:
            f.write(vmiddle)
        rc, _, err = run(exe, vmid, "--musicxml", vx)
        check(rc == 0 and os.path.exists(vx), "控制字符样本导出 MusicXML 成功",
              err.strip()[:120])
        rc, _, err = run(exe, vmid, "--svg", vs)
        check(rc == 0 and os.path.exists(vs), "控制字符样本导出 SVG 成功",
              err.strip()[:120])
        if rc == 0:
            vxtext = open(vx, encoding="utf-8", errors="replace").read()
            vstext = open(vs, encoding="utf-8", errors="replace").read()
            check("<words>Sec" in vxtext and "A\tB</words>" in vxtext,
                  "MusicXML 仍保留 marker 里的控制字符（源头没有被改写）")
            check('data-kind="words"' in vstext and ">Sec  A B</text>" in vstext,
                  "SVG 方向记词的 CRLF/TAB 折成空格")
            check("Sec\r\nA\tB" not in vstext,
                  "SVG 不再把控制字符原样塞进 <text>")
            rc2, _, _ = run(exe, vmid, "--svg", vs + ".again")
            check(rc2 == 0 and open(vs + ".again", "rb").read() ==
                  open(vs, "rb").read(), "折叠后的 SVG 逐字节可重现")

    group("[201] v1.317.0 长注记按小节右边界收敛：短名左移保留、超长截断补省略号")
    mid201um = os.path.join(FIXTURES, "utf8_marker.mid")
    s201um = os.path.join(tmp, "ann_um.svg")
    rc201um, _, se201um = run(exe, mid201um, "--svg", s201um)
    check(rc201um == 0, "长段落名素材 SVG 导出成功", se201um[-200:])
    if rc201um == 0:
        t201um = open(s201um, encoding="utf-8").read()
        check(">超长中文段落名称超…</text>" in t201um and
              ">ABCDEFGHIJABCDE…</text>" in t201um and
              ">副歌第一段从这里开…</text>" in t201um and
              "超长中文段落名称超长中文段落名称超长中文段落名称超长中文段落名称超长中文段落名称" not in t201um,
              "三条超长方向记词都按 112px 截断补 …，不再越出小节右边界")
        rc201again, _, _ = run(exe, mid201um, "--svg", s201um + ".again")
        check(rc201again == 0 and open(s201um + ".again", "rb").read() ==
              open(s201um, "rb").read(), "截断后的 SVG 逐字节可重现")
    mid201pt = os.path.join(FIXTURES, "parts.mid")
    s201pt = os.path.join(tmp, "ann_parts.svg")
    rc201pt, _, se201pt = run(exe, mid201pt, "--svg", s201pt)
    check(rc201pt == 0, "行尾和弦名素材 SVG 导出成功", se201pt[-200:])
    if rc201pt == 0:
        t201pt = open(s201pt, encoding="utf-8").read()
        check('<text class="harmony" x="939" y="38" font-size="11" '
              'data-kind="harmony" data-tick="1440" data-offset="0" '
              'data-row="0" data-staff="1">Csus4/G</text>' in t201pt and
              '<text class="harmony" x="951"' not in t201pt,
              "行尾短和弦名左移到 x=939 保留全文（旧版 x=951 越出小节 10px）")

    group("[202] v1.318.0 歌词超宽：按小节可用宽度夹回/截断补省略号，不越小节右边界")
    def vlq(n):
        o = bytearray([n & 127]); n >>= 7
        while n:
            o.append((n & 127) | 128); n >>= 7
        return bytes(reversed(o))
    def meta(k, r):
        return b'\xFF' + bytes([k]) + vlq(len(r)) + r
    def evs_to_mid(evs):
        bd = bytearray(); last = 0
        for t, raw in evs:
            bd += vlq(t - last) + raw; last = t
        return (b'MThd' + struct.pack('>IHHH', 6, 0, 1, 480) +
                b'MTrk' + struct.pack('>I', len(bd)) + bytes(bd))
    m202 = os.path.join(tmp, "lyric_long.mid")
    with open(m202, "wb") as f:
        f.write(evs_to_mid([
            (0, meta(0x03, b"LyrLong")), (0, b'\xC0\x00'),
            (0, b'\x90\x3C\x50'), (0, meta(0x05, b"A" * 60)),
            (480, b'\x80\x3C\x40'), (480, meta(0x2F, b'')),
        ]))
    s202a = os.path.join(tmp, "lyric_long.svg")
    s202b = os.path.join(tmp, "lyric_long_two.svg")
    rc202a, _, se202a = run(exe, m202, "--svg", s202a)
    check(rc202a == 0, "长歌词素材 SVG 导出成功", se202a[-160:])
    if rc202a == 0:
        t202a = open(s202a, encoding="utf-8").read()
        check('<text class="lyric" x="156" y="130" font-size="13" data-verse="1" '
              'data-row="0">AAAAAAAAAAAAAAAAAAAAAAAAAAA…</text>' in t202a and
              "A" * 60 not in t202a,
              "60 个 A 的长音节夹到 x=156 后按 362px 截断补省略号")
    rc202b, _, se202b = run(exe, os.path.join(FIXTURES, "karaoke.mid"), "--svg", s202b)
    check(rc202b == 0, "karaoke SVG 导出成功", se202b[-160:])
    if rc202b == 0:
        t202b = open(s202b, encoding="utf-8").read()
        # karaoke.mid 8 条歌词都短：不补省略号、不裁字；但 Hello（x=500 宽 35）后的
        # 延音「—」右移到 536，不再压在 Hello 上。
        check(t202b.count('class="lyric"') == 8 and "…" not in t202b and
              'x="536" y="130"' in t202b and 'x="527"' not in t202b,
              "短歌词素材不补省略号，同小节同行叠字右移避让（Hello 后「—」500→536）")
    group("[203] v1.319.0 SVG 属性值（data-*）统一转义：MusicXML 楔形 type 等字符串写入属性不再产出非法 XML")
    # 130 份素材的 wedge type 都是受控枚举（crescendo/diminuendo），属性值
    # 转义这条尺子在 CLI 冒烟里没有触发样本——素材文件是受版本钉住的产物，
    # 不在冒烟里改写；这里逐字节核素材产物的属性输出不变（CLI 侧枚举值），
    # 字符串型属性的转义由单测与 check_staff_svg.py 的原文扫描兜住。
    m203 = os.path.join(FIXTURES, "voice_trio.mid")
    s203 = os.path.join(tmp, "attr203.svg")
    rc203, _, se203 = run(exe, m203, "--svg", s203)
    check(rc203 == 0, "voice_trio 素材 SVG 导出成功", se203[-160:])
    if rc203 == 0:
        t203 = open(s203, encoding="utf-8").read()
        ws = re.findall(r'<path class="wedge"[^>]*/>', t203)
        check(len(ws) == 3 and
              ws[0] == ('<path class="wedge" data-kind="wedge" data-wedge="crescendo" '
                        'data-tick="0" data-offset="0" data-row="0" data-staff="1" '
                        'fill="none" d="M332 34 L350 29 M332 34 L350 39"/>') and
              ws[1] == ('<path class="wedge" data-kind="wedge" data-wedge="diminuendo" '
                        'data-tick="0" data-offset="0" data-row="1" data-staff="1" '
                        'fill="none" d="M263 15 L281 20 M263 25 L281 20"/>') and
              ">stop</text>" not in t203,
              "CLI SVG 楔形枚举值属性逐字节不变（data-wedge=crescendo/diminuendo）")
        # 同一批素材里的字符串型属性族（演奏法 data-mark、符尾 data-type）
        # 也要照旧：它们同样走 svgAttr，改口径不能伤正常名。
        s203b = os.path.join(tmp, "attr203b.svg")
        rc203b, _, se203b = run(exe, os.path.join(FIXTURES, "expression.mid"),
                                "--svg", s203b)
        check(rc203b == 0, "expression 素材 SVG 导出成功", se203b[-160:])
        if rc203b == 0:
            t203b = open(s203b, encoding="utf-8").read()
            marks = sorted(set(re.findall(r'data-mark="([^"]*)"', t203b)))
            check(marks == ["accent", "staccatissimo", "staccato", "trill-mark"]
                  and 'data-type="16th"' in t203b and 'data-type="eighth"' in t203b,
                  "CLI SVG 演奏法 data-mark 与符尾 data-type 属性输出不变（正常名不被转义伤到）")
    group("[204] v1.320.0 歌词基线按谱表下方最低墨迹避让：低音符头/加线/朝下符干不再压住歌词")
    s204 = os.path.join(tmp, "lyric204.svg")
    rc204, _, se204 = run(exe, os.path.join(FIXTURES, "karaoke.mid"), "--svg", s204)
    check(rc204 == 0, "karaoke 素材 SVG 导出成功", se204[-160:])
    if rc204 == 0:
        t204 = open(s204, encoding="utf-8").read()
        ls204 = re.findall(r'<text class="lyric" x="\d+" y="(\d+)"', t204)
        led204 = re.findall(r'<line class="ledger" x1="\d+" y1="(\d+)"', t204)
        check(len(ls204) == 8 and set(ls204) == {"130"} and
              "110" in led204 and 'y="122"' not in t204,
              "CLI SVG C4 低音歌词基线整体下移到 130（离加线/符头 110 留 3px）")
    # 低音谱表里线音的朝下符干也会伸到歌词区：歌词基线同样下移。
    s204b = os.path.join(tmp, "lyric204b.svg")
    rc204b, _, se204b = run(exe, os.path.join(FIXTURES, "track_leak.mid"),
                            "--svg", s204b)
    check(rc204b == 0, "track_leak 素材 SVG 导出成功", se204b[-160:])
    if rc204b == 0:
        t204b = open(s204b, encoding="utf-8").read()
        ls204b = re.findall(r'<text class="lyric" x="\d+" y="(\d+)"', t204b)
        check(len(ls204b) == 8 and set(ls204b) == {"280"},
              "CLI SVG 低音谱表朝下符干处歌词基线从 272 下移到 280")
    group("[205] v1.321.0 超宽歌词溢出换行：同行余宽不足省略号时换到下一行，不再空串丢字")
    # 动态造一份最小 SMF：两个四分音符各带 40 字符歌词 meta（130 份素材没有
    # 这条形状，FIXTURES 计数保持 130）。既有 CLI 主路径，又能在 SVG 里复现
    # 首条占满 202px、次条右缘仅余 5px 的极端叠字边界。
    def vlq205(n):
        out = [n & 0x7f]
        n >>= 7
        while n:
            out.append((n & 0x7f) | 0x80)
            n >>= 7
        return bytes(reversed(out))

    def meta205(typ, data):
        return b"\x00\xff" + bytes([typ]) + vlq205(len(data)) + data

    def chunk205(data):
        return b"MTrk" + len(data).to_bytes(4, "big") + data

    t0 = (meta205(0x03, b"Conductor") + meta205(0x51, b"\x07\xa1\x20") +
          meta205(0x58, b"\x04\x18\x08\x08") + meta205(0x59, b"\x00\x00") +
          b"\x00\xff\x2f\x00")
    t1 = (meta205(0x03, b"Vocal") + meta205(0x05, b"a" * 40) +
          b"\x00\x90\x3c\x5a" + vlq205(480) + b"\x80\x3c\x40" +
          meta205(0x05, b"b" * 40) + b"\x00\x90\x3e\x5a" + vlq205(480) +
          b"\x80\x3e\x40" + b"\x00\xff\x2f\x00")
    m205 = os.path.join(tmp, "wide205.mid")
    with open(m205, "wb") as f:
        f.write(b"MThd" + (6).to_bytes(4, "big") + (1).to_bytes(2, "big") +
                (2).to_bytes(2, "big") + (480).to_bytes(2, "big") +
                chunk205(t0) + chunk205(t1))
    x205 = os.path.join(tmp, "wide205.xml")
    s205 = os.path.join(tmp, "wide205.svg")
    rc205, _, se205 = run(exe, m205, "--musicxml", x205, "--svg", s205)
    check(rc205 == 0, "双超宽歌词素材 MusicXML 与 SVG 导出成功", se205[-160:])
    if rc205 == 0:
        import xml.etree.ElementTree as ET
        xr205 = ET.parse(x205).getroot()
        xmls205 = [l.findtext("text") or "" for l in xr205.findall(".//lyric")]
        check(xmls205 == ["a" * 40, "b" * 40],
              "MusicXML 两条 40 字符歌词原文完整保留")
        t205 = open(s205, encoding="utf-8").read()
        ET.fromstring(t205)
        check('<text class="lyric" x="156" y="130" font-size="13" '
              'data-verse="1" data-row="0">' + "a" * 27 + "…</text>" in t205
              and '<text class="lyric" x="156" y="144" font-size="13" '
              'data-verse="1" data-row="1">' + "b" * 27 + "…</text>" in t205
              and 'data-row="0"></text>' not in t205,
              "CLI SVG 次条溢出换到下一行并印出文字（不再空串占位）")
    group("[206] v1.322.0 三端页眉谱名统一折叠：控制字符丢弃、空白压成单空格（#134）")
    # 同一份 hostile_name.mid 同时出四端：文本谱页眉、HTML <h3>、MusicXML
    # <part-name>、SVG partname。旧版 HTML 把轨名里的换行原样留在 <h3> 里
    # （浏览器真拆成两行）、MusicXML 原样保留换行与 ESC；只有文本谱折好了。
    host206 = os.path.join(FIXTURES, "hostile_name.mid")
    x206 = os.path.join(tmp, "pn134.xml")
    s206 = os.path.join(tmp, "pn134.svg")
    h206 = os.path.join(tmp, "pn134.html")
    t206 = os.path.join(tmp, "pn134.txt")
    rc206, _, se206 = run(exe, host206, "--musicxml", x206, "--svg", s206,
                          "--html", h206, "--output", t206)
    check(rc206 == 0, "恶意轨名素材四端导出成功", se206[-200:])
    if rc206 == 0:
        import html as htmlmod
        import xml.etree.ElementTree as ET
        want206 = 'Line Break "Q" \\ [31mRED[0m END'
        xr206 = ET.parse(x206).getroot()
        xml_names206 = [pn.text or "" for pn in xr206.findall(".//part-name")]
        check(xml_names206[0] == want206,
              "MusicXML <part-name> 与文本谱页眉同形：换行压成单空格、ESC 丢弃",
              repr(xml_names206[0]))
        htext206 = open(h206, encoding="utf-8").read()
        h3s206 = [htmlmod.unescape(re.sub(r"<small>.*?</small>", "", m).strip())
                  for m in re.findall(r"<h3>(.*?)</h3>", htext206, re.S)]
        check(h3s206[0] == want206 and "\n" not in h3s206[0],
              "HTML <h3> 与文本谱页眉同一行文字：换行不再把标题拆成两行",
              repr(h3s206[0] if h3s206 else ""))
        t206txt = open(t206, encoding="utf-8").read()
        head206 = next((ln for ln in t206txt.splitlines() if "声部：" in ln), "")
        check(want206 in head206, "文本谱页眉同形", head206)
        s206txt = open(s206, encoding="utf-8").read()
        pn206 = re.findall(r'<text class="partname"[^>]*>([^<]*)</text>', s206txt)
        check(pn206 and pn206[0].startswith("Line Break ") and "\n" not in pn206[0],
              "SVG partname 同形（再按像素截断）", repr(pn206[:1]))
    # html_meta_inject 的注入谱名三端都只剩实体/原文、不产裸标签。
    inj206 = os.path.join(FIXTURES, "html_meta_inject.mid")
    h206b = os.path.join(tmp, "pn134b.html")
    x206b = os.path.join(tmp, "pn134b.xml")
    rc206b, _, se206b = run(exe, inj206, "--html", h206b, "--musicxml", x206b)
    check(rc206b == 0, "注入谱名素材导出成功", se206b[-200:])
    if rc206b == 0:
        hb206 = open(h206b, encoding="utf-8").read()
        h3b206 = [htmlmod.unescape(re.sub(r"<small>.*?</small>", "", m).strip())
                  for m in re.findall(r"<h3>(.*?)</h3>", hb206, re.S)]
        # <h3> 段内只能是实体转义（&lt;script&gt;），不得出现可执行裸 <script>。
        h3raw206 = hb206.split("<h3>", 1)[1].split("</h3>", 1)[0]
        check(h3b206[0] == '<script>alert(1)</script> A&B <C> "Q"' and
              "<script" not in h3raw206 and "&lt;script&gt;" in h3raw206,
              "HTML <h3> 注入谱名只剩实体、按原文折回；无裸 <script>",
              h3raw206[:120])
    # 正常素材（无控制字符、无连续空白）逐字节不变：30 份里抽 6 份核 HTML <h3> 与 XML 谱名
    for nm206 in ("aftertouch.mid", "parts.mid", "poly_triplet.mid"):
        h206c = os.path.join(tmp, "pn134c.html")
        rc206c, _, _ = run(exe, os.path.join(FIXTURES, nm206), "--html", h206c)
        if rc206c == 0:
            hc206 = open(h206c, encoding="utf-8").read()
            h3c206 = [htmlmod.unescape(re.sub(r"<small>.*?</small>", "", m).strip())
                      for m in re.findall(r"<h3>(.*?)</h3>", hc206, re.S)]
            check(all("\n" not in x and "\t" not in x and "  " not in x for x in h3c206),
                  "正常素材 %s 的 HTML 标题无控制字符、无连续空白" % nm206)
    group("[207] v1.323.0 歌词同行避让两处修正：大谱表两行各自 row 0、同谱表双声部不叠字（#135）")
    # 大谱表两行歌词素材：2 小节、每小节高音谱表 staff 1 与低音谱表 staff 2 各 4 字
    # （高音「上下行歌 / 词甲乙丙」、低音同字）。旧版 ranges / verseRow 都只按视觉
    # 行号分组，两行歌词互相顶位（低音被挤到 252/259 档）；修复后两行各自从 240
    # 起排：第 1 小节 240/265/290/315，第 2 小节 450/475/500/525。
    gl207 = os.path.join(FIXTURES, "grand_lyric.mid")
    x207 = os.path.join(tmp, "gl135.xml")
    s207 = os.path.join(tmp, "gl135.svg")
    rc207, _, se207 = run(exe, gl207, "--musicxml", x207, "--svg", s207)
    check(rc207 == 0, "大谱表两行歌词素材 MusicXML 与 SVG 导出成功", se207[-200:])
    if rc207 == 0:
        xr207 = ET.parse(x207).getroot()
        staffs207 = [st.text for st in xr207.findall(".//note/staff")]
        ly207 = xr207.findall(".//lyric")
        check(staffs207.count("1") == 8 and staffs207.count("2") == 8 and len(ly207) == 16,
              "grand_lyric 的 MusicXML：staff 1/2 各 8 个音，16 条 <lyric>",
              "staff1=%d staff2=%d lyric=%d" % (staffs207.count("1"),
                                                staffs207.count("2"), len(ly207)))
        t207 = open(s207, encoding="utf-8").read()
        ET.fromstring(t207)
        rows207 = re.findall(r'<text class="lyric" x="(\d+)" y="(\d+)" font-size="13" '
                             r'data-verse="1" data-row="(\d+)">([^<]+)</text>', t207)
        check(len(rows207) == 16, "SVG 歌词节点 16 条", len(rows207))
        y125 = [r for r in rows207 if r[1] == "125"]
        y211 = [r for r in rows207 if r[1] == "211"]
        check([r[0] for r in y125] == ["240", "265", "290", "315",
                                       "450", "475", "500", "525"] and
              [r[0] for r in y211] == ["240", "265", "290", "315",
                                       "450", "475", "500", "525"],
              "两行歌词各自自 240/450 起排（旧版低音行被挤到 252/259 档）",
              ([r[0] for r in y125], [r[0] for r in y211]))
        check(all(r[2] == "0" for r in rows207) and
              [r[3] for r in y125] == ["上", "下", "行", "歌", "词", "甲", "乙", "丙"],
              "16 条歌词全落在 data-row=0，文字按小节顺序",
              "rows=%s text=%s" % (sorted(set(r[2] for r in rows207)),
                                   [r[3] for r in y125]))
        check(len(y125) == 8 and len(y211) == 8 and y125 != y211,
              "两行歌词 y 不同（125 / 211，分处两个谱表下方的行）",
              "y125=%d y211=%d" % (len(y125), len(y211)))
        from check_staff_svg import lyric_position_errors
        errs207 = lyric_position_errors(xr207, ET.parse(s207).getroot())
        check(not errs207, "grand_lyric 的 SVG 通过歌词落位对账（无叠字、无越界）",
              str(errs207[:4]))
    group("[208] v1.324.0 歌词同行避让右移后复检：密集双声部 16 字零叠字（#136）")
    # 16 个十六分音符双声部交替、每音一字（每字仅隔 6px）：旧版 placeLyric
    # 右移到前段右缘 +1 后直接退出，新位置撞上下一段已占区间却不再复核，
    # 独立尺子报 6 处同行真叠字。新版反复扫完区间表直到收敛，溢出换视觉行。
    dl208 = os.path.join(FIXTURES, "dense_lyric.mid")
    x208 = os.path.join(tmp, "dl136.xml")
    s208 = os.path.join(tmp, "dl136.svg")
    rc208, _, se208 = run(exe, dl208, "--musicxml", x208, "--svg", s208)
    check(rc208 == 0, "dense_lyric 素材 MusicXML 与 SVG 导出成功", se208[-200:])
    if rc208 == 0:
        xr208 = ET.parse(x208).getroot()
        notes208 = xr208.findall(".//note")
        ly208 = xr208.findall(".//lyric")
        voices208 = set(v.text for v in xr208.findall(".//note/voice"))
        check(len(notes208) == 16 and len(ly208) == 16 and len(voices208) == 1,
              "dense_lyric 的 MusicXML：16 音 / 16 词（按通道交替但时间不重叠，归 1 个 voice）",
              "notes=%d lyric=%d voices=%s" % (len(notes208), len(ly208), sorted(voices208)))
        t208 = open(s208, encoding="utf-8").read()
        ET.fromstring(t208)
        rows208 = re.findall(r'<text class="lyric" x="(\d+)" y="(\d+)" font-size="13" '
                             r'data-verse="1" data-row="(\d+)">([^<]*)</text>', t208)
        check(len(rows208) == 16 and all(r[3] for r in rows208),
              "SVG 歌词 16 条且无空串占位", len(rows208))
        # #140 把 C8 上方加线与注记一并抬升后系统整体下移 17px（y 130→147），
        # 横向避让与行号（row 0/1/2）完全不变。
        want208 = [("240", "147", "0"), ("252", "147", "0"), ("264", "147", "0"),
                   ("276", "147", "0"), ("288", "147", "0"), ("300", "147", "0"),
                   ("312", "147", "0"), ("324", "147", "0"), ("336", "147", "0"),
                   ("348", "147", "0"), ("302", "161", "1"), ("314", "161", "1"),
                   ("326", "161", "1"), ("338", "161", "1"), ("350", "161", "1"),
                   ("333", "175", "2")]
        check([(r[0], r[1], r[2]) for r in rows208] == want208,
              "密集双声部 16 字精确落位（row 0/1/2，不再叠在 276/288/312…）",
              [(r[0], r[1], r[2]) for r in rows208])
        from check_staff_svg import lyric_position_errors, _display_width
        errs208 = lyric_position_errors(xr208, ET.parse(s208).getroot())
        check(not errs208, "dense_lyric 通过歌词落位对账（无叠字、无越界）",
              str(errs208[:4]))
        check(all(int(r[0]) + _display_width(r[3]) <= 358 for r in rows208),
              "16 字全部不越出小节右边界 358",
              max(int(r[0]) + _display_width(r[3]) for r in rows208))
    group("[209] v1.326.0 跨谱表避让：外部 LRC 下大谱表歌词不撞下一谱表向上墨迹（#138）")
    # 旧版 staffLowestInk 只管本谱表往下伸的墨迹，第二谱表朝上的符干 / 符头
    # 伸到第一谱表歌词带里（grand_staff.mid / xml_structure.mid 各 2 处）。
    mlrc209 = os.path.join(FIXTURES, "melisma.lrc")
    for _name209 in ("grand_staff.mid", "xml_structure.mid"):
        _mid209 = os.path.join(FIXTURES, _name209)
        _x209 = os.path.join(tmp, _name209.replace(".mid", "_138.xml"))
        _s209 = os.path.join(tmp, _name209.replace(".mid", "_138.svg"))
        rc209, _, se209 = run(exe, _mid209, "--musicxml", _x209, "--svg", _s209,
                              "--lyrics", mlrc209)
        check(rc209 == 0, "%s 加外部歌词导出成功" % _name209, se209[-200:])
        if rc209 == 0:
            from check_staff_svg import lyric_position_errors, _STAFF_GAP
            xr209 = ET.parse(_x209).getroot()
            sr209 = ET.parse(_s209).getroot()
            errs209 = lyric_position_errors(xr209, sr209)
            check(not errs209,
                  "%s 加外部 LRC 歌词落位零碰撞（低音谱表朝上符干不穿第一谱表歌词）" % _name209,
                  str(errs209[:4]))
            t209 = open(_s209, encoding="utf-8").read()
            # 按 x1 切组取每组最小 y：同一系统里两行谱表共用一个 x1，
            # 五行一组，两行即两组；staff2 顶线（第二组最小 y）必须比
            # staff1 顶线（第一组最小 y）大出默认 gap 64 以上。
            _grp209 = {}
            for _xm209, _ym209 in re.findall(
                    r'<line class="staff" x1="(\d+)" y1="(\d+)"', t209):
                _grp209.setdefault(_xm209, set()).add(int(_ym209))
            _gap209 = []
            for _gx209, _gy209 in _grp209.items():
                _yy209 = sorted(_gy209)
                if len(_yy209) == 10:
                    _gap209.append(_yy209[5] - _yy209[0])
            check(any(g > _STAFF_GAP for g in _gap209),
                  "%s 的 gap 因跨谱表避让而撑开（staff2 顶线 - staff1 顶线 = %s > 64）"
                  % (_name209, _gap209 if _gap209 else "?"),
                  str(sorted(_grp209.items())[:4]))
    group("[210] v1.327.0 系统块高必须兜住底谱表最低墨迹（#139）")
    # #138 把 gap 从 64 撑到 80 后，底部谱表整块随 gap 下移；但 part_h 只在
    # 「底谱表自己有歌词且 drop>0」时才重算——外部 LRC 全部词挂 staff 1 时
    # 底谱表没词，part_h 仍是默认 150，低音 C2 的下加线掉到块底 190 之外
    # （实测 y=200）。修复后无条件按 staffCount 与底谱表真实下沿补 part_h：
    # 默认 20 + 64 + 65 + 4 = 153（SVG 高 270 → 273），
    # 外部 LRC 撑 gap 后 20 + 80 + 65 + 4 = 169（SVG 高 289）。
    _mlrc210 = os.path.join(FIXTURES, "melisma.lrc")
    _mid210 = os.path.join(FIXTURES, "grand_staff.mid")
    _sdef210 = os.path.join(tmp, "grand_staff_139_def.svg")
    _slrc210 = os.path.join(tmp, "grand_staff_139_lrc.svg")
    rc210a, _, _ = run(exe, _mid210, "--svg", _sdef210)
    rc210b, _, _ = run(exe, _mid210, "--svg", _slrc210, "--lyrics", _mlrc210)
    check(rc210a == 0 and rc210b == 0, "grand_staff 默认与外部 LRC 导出 SVG 均成功")
    if rc210a == 0 and rc210b == 0:
        from check_staff_svg import system_block_errors
        h210a = int(re.search(r'height="(\d+)"',
                              open(_sdef210, encoding="utf-8").read()).group(1))
        t210 = open(_slrc210, encoding="utf-8").read()
        h210b = int(re.search(r'height="(\d+)"', t210).group(1))
        check(h210b > h210a,
              "撑 gap 后系统块高随之增大（%d → %d）" % (h210a, h210b))
        check(h210a == 273,
              "默认路径按底谱表最低墨迹补到 153（SVG 高 273 = 20+64+65+4）",
              str(h210a))
        check(h210b == 289,
              "块高按底谱表最低墨迹补齐到 169（SVG 高 289 = 20+80+65+4+块外 120）",
              str(h210b))
        # 独立几何尺子：最低的下加线 y=200 必须落在块底 40+169=209 之内。
        _led210 = [int(y) for y in re.findall(
            r'<line class="ledger" x1="\d+" y1="(\d+)"', t210)]
        check(_led210 and max(_led210) <= 209,
              "C2 的下加线不越过块底（最低 ledger y=%s ≤ 209）"
              % (max(_led210) if _led210 else "?"), str(sorted(set(_led210))[-4:]))
        # 判据入口也在同一份产物上跑一遍，防止主循环漏接这条判据
        _x210 = os.path.join(tmp, "grand_staff_139.xml")
        run(exe, _mid210, "--musicxml", _x210, "--svg", _slrc210, "--lyrics", _mlrc210)
        _errs210 = system_block_errors(ET.parse(_x210).getroot(),
                                       ET.parse(_slrc210).getroot())
        check(not _errs210, "system_block_errors 在修复后的产物上零报错",
              str(_errs210[:3]))
    group("[211] v1.328.0 系统块顶兜住高音墨迹与注记（#140）")
    # #139 只兜住系统块底；旧版系统上方可用留白固定 60px，完全没算
    # 顶谱表向上伸出的高音加线 / 符头 / 朝上符干：beam_octave.mid 与
    # bend_octave.mid、octave_extremes.mid 共 160 处负坐标墨迹被 viewBox
    # 裁掉，chords / dense_lyric 的注记正面压在加线上。
    from check_staff_svg import system_top_errors
    _names211 = ["beam_octave", "bend_octave", "octave_extremes",
                 "chords", "dense_lyric"]
    _texts211 = {}
    for _name211 in _names211:
        _mid211 = os.path.join(FIXTURES, _name211 + ".mid")
        _svg211 = os.path.join(tmp, _name211 + "_140.svg")
        rc211, _, _ = run(exe, _mid211, "--svg", _svg211)
        check(rc211 == 0, "%s 导出 SVG 成功（#140）" % _name211)
        if rc211 == 0:
            _texts211[_name211] = open(_svg211, encoding="utf-8").read()
    if len(_texts211) == len(_names211):
        _neg211 = []
        for _name211, _t211 in _texts211.items():
            _neg211 += re.findall(r'(?:cy|y1|y2)="-\d+"', _t211)
        check(not _neg211, "五份高音/注记素材零负坐标墨迹（旧版 160 处）",
              str(_neg211[:4]))
        _h211 = int(re.search(r'height="(\d+)"',
                              _texts211["beam_octave"]).group(1))
        check(_h211 == 555, "beam_octave 系统顶撑开后 SVG 高 555（旧版 420）",
              str(_h211))
        _bad211 = []
        for _name211, _t211 in _texts211.items():
            _errs211 = system_top_errors(ET.fromstring("<r/>"), ET.fromstring(_t211))
            if _errs211:
                _bad211.append((_name211, _errs211[:2]))
        check(not _bad211, "system_top_errors 在五份产物上零报错",
              str(_bad211[:2]))
        # 尺子非空洞：手工把注记压到加线上必须被点名
        _shell211 = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>'
            '<line class="ledger" x1="236" y1="38" x2="256" y2="38"/>'
            '<text class="direction" x="246" y="38" font-size="11">♩=120</text>'
            '</g></svg>')
        check(bool(system_top_errors(ET.fromstring("<r/>"), _shell211)),
              "system_top_errors 能抓出注记压住加线")
    group("[212] v1.329.0 系统上方避让纳入连音线弧顶（#141）")
    # #140 的上墨迹只算符头 / 加线 / 符干，外部 LRC 下 11 处注记被上方
    # slur 弧线穿过（voice_trio / tempo_ramp / chords / poly_triplet /
    # section_struct / staff_switch）。弧线计划抽成共用 planArcs，绘制与
    # 预排同一把尺子，独立几何尺子补上二次贝塞尔 80 点采样。
    from check_staff_svg import system_top_errors
    _names212 = ["beam_octave", "chords", "grand_staff_wedge",
                 "octave_extremes", "poly_triplet", "section_struct",
                 "staff_switch", "tempo_ramp", "voice_trio"]
    _lrc212 = os.path.join(FIXTURES, "melisma.lrc")
    _svg212 = {}
    for _name212 in _names212:
        _mid212 = os.path.join(FIXTURES, _name212 + ".mid")
        _out212 = os.path.join(tmp, _name212 + "_141.svg")
        rc212, _, _ = run(exe, _mid212, "--svg", _out212, "--lyrics", _lrc212)
        check(rc212 == 0, "%s 外部 LRC 导出 SVG 成功（#141）" % _name212)
        if rc212 == 0:
            _svg212[_name212] = open(_out212, encoding="utf-8").read()
    if len(_svg212) == len(_names212):
        _bad212 = []
        for _name212, _t212 in _svg212.items():
            _errs212 = system_top_errors(ET.fromstring("<r/>"), ET.fromstring(_t212))
            if _errs212:
                _bad212.append((_name212, _errs212[:2]))
        check(not _bad212,
              "system_top_errors 在九份弧线/注记产物上零相交（旧版 11 处）",
              str(_bad212[:2]))
        _h212 = int(re.search(r'height="(\d+)"', _svg212["voice_trio"]).group(1))
        check(_h212 == 287, "voice_trio 外部 LRC 注记抬到弧顶之上（SVG 高 287）",
              str(_h212))
        _shell212 = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg"><g>'
            '<text class="direction" x="246" y="40" font-size="11">ff</text>'
            '<path class="slur" d="M246 50 Q258 24 271 40"/>'
            '</g></svg>')
        _errs212 = system_top_errors(ET.fromstring("<r/>"), _shell212)
        check(any("注记压住slur" in e[0] for e in _errs212),
              "独立尺子抓出注记压住连音线弧顶")
    group("[213] v1.330.0 演奏法记号纳入四向墨迹预算与避让（#142）")
    # 符干对侧的演奏法记号此前不在 staffLowestInk / staffUpInk 里：外部
    # LRC 下 6 份素材 11 处歌词压在 staccatissimo/accent/tr 上；同侧延音线
    # 与连音线的弧线穿过记号（track_pedal 2 处、octave_extremes 1 处）。
    from check_staff_svg import lyric_collision_errors, artic_arc_errors
    _lrc213 = os.path.join(FIXTURES, "melisma.lrc")
    _names213 = ["expression", "soft_pedal", "track_conductor", "track_empty",
                 "track_leak_base", "track_pedal"]
    _svg213 = {}
    for _name213 in _names213:
        _mid213 = os.path.join(FIXTURES, _name213 + ".mid")
        _out213 = os.path.join(tmp, _name213 + "_142.svg")
        rc213, _, _ = run(exe, _mid213, "--svg", _out213, "--lyrics", _lrc213)
        check(rc213 == 0, "%s 外部 LRC 导出 SVG 成功（#142）" % _name213)
        if rc213 == 0:
            _svg213[_name213] = open(_out213, encoding="utf-8").read()
    if len(_svg213) == len(_names213):
        _bad213 = []
        for _name213, _t213 in _svg213.items():
            _r213 = ET.fromstring(_t213)
            _e1 = lyric_collision_errors(_r213)
            _e2 = artic_arc_errors(_r213)
            if _e1 or _e2:
                _bad213.append((_name213, _e1[:1], _e2[:1]))
        check(not _bad213,
              "六份外部 LRC 产物歌词/弧线不再压住演奏法记号（旧版 11 处）",
              str(_bad213[:2]))
        _h213 = int(re.search(r'height="(\d+)"', _svg213["expression"]).group(1))
        check(_h213 == 760, "expression 外部 LRC 歌词下推后 SVG 高仍为 760",
              str(_h213))
        check('points="243,130 249,130 246,122"' in _svg213["track_pedal"],
              "track_pedal 外部 LRC 下延音线在反而上方，记号不外推")
    _out213b = os.path.join(tmp, "track_pedal_142_def.svg")
    rc213b, _, _ = run(exe, os.path.join(FIXTURES, "track_pedal.mid"),
                       "--svg", _out213b)
    check(rc213b == 0, "track_pedal 默认路径导出 SVG 成功（#142）")
    if rc213b == 0:
        _tdef213 = open(_out213b, encoding="utf-8").read()
        check('points="243,136 249,136 246,128"' in _tdef213 and
              not artic_arc_errors(ET.fromstring(_tdef213)),
              "同侧延音线按 #148 精确弧面外推 6px（y=128..136），弧线零相交")
    _out213c = os.path.join(tmp, "octave_extremes_142.svg")
    rc213c, _, _ = run(exe, os.path.join(FIXTURES, "octave_extremes.mid"),
                       "--svg", _out213c, "--lyrics", _lrc213)
    check(rc213c == 0, "octave_extremes 外部 LRC 导出 SVG 成功（#142）")
    if rc213c == 0:
        _toe213 = open(_out213c, encoding="utf-8").read()
        check('points="663,79 669,79 666,87"' in _toe213 and
              not artic_arc_errors(ET.fromstring(_toe213)),
              "同侧连音线按 #148/#149 精确几何外推（y=79..87），弧顶零相交")
    _shell213 = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<polygon class="artic" data-mark="staccatissimo"'
        ' points="243,130 249,130 246,122"/>'
        '<path class="tie" d="M246 124 Q351 138 456 124"/>'
        '</g></svg>')
    check(bool(artic_arc_errors(_shell213)),
          "独立尺子能抓出演奏法记号压住延音线")
    group("[214] v1.331.0 歌词基线避让纳入向下弧线（#143）")
    # 向下延音线 / 连音线此前不在 staffLowestInk 的预算里：外部 LRC 下
    # poly_triplet 与 voice_trio 共 8 个歌词字被下方延音线穿过；polyphony
    # 的向下延音线也把歌词带整体再让 6px。
    from check_staff_svg import lyric_arc_errors
    _lrc214 = os.path.join(FIXTURES, "melisma.lrc")
    _names214 = ["poly_triplet", "voice_trio", "polyphony"]
    _h214 = {"poly_triplet": 442, "voice_trio": 287, "polyphony": 270}
    _svg214 = {}
    for _name214 in _names214:
        _mid214 = os.path.join(FIXTURES, _name214 + ".mid")
        _out214 = os.path.join(tmp, _name214 + "_143.svg")
        rc214, _, _ = run(exe, _mid214, "--svg", _out214, "--lyrics", _lrc214)
        check(rc214 == 0, "%s 外部 LRC 导出 SVG 成功（#143）" % _name214)
        if rc214 == 0:
            _svg214[_name214] = open(_out214, encoding="utf-8").read()
    if len(_svg214) == len(_names214):
        _bad214 = []
        for _name214, _t214 in _svg214.items():
            _e214 = lyric_arc_errors(ET.fromstring(_t214))
            if _e214:
                _bad214.append((_name214, _e214[:1]))
        check(not _bad214,
              "三份外部 LRC 产物歌词不再被向下延音线穿过（旧版 8 处）",
              str(_bad214[:2]))
        check(_svg214["poly_triplet"].count('class="lyric"') == 7 and
              'class="lyric" x="240" y="168"' in _svg214["poly_triplet"] and
              'class="tie" d="M246 146 Q258 160 271 146"' in _svg214["poly_triplet"],
              "poly_triplet 歌词由 y=152 下移到 168（避让弧顶 153）")
        check('class="lyric" x="240" y="198"' in _svg214["voice_trio"] and
              'class="tie" d="M246 176 Q351 190 456 176"' in _svg214["voice_trio"],
              "voice_trio 歌词由 y=182 下移到 198（避让弧顶 183）")
        check('class="lyric" x="240" y="171"' in _svg214["polyphony"] and
              'class="tie" d="M716 149 Q796 163 876 149"' in _svg214["polyphony"],
              "polyphony 向下延音线把歌词带再让 6px（165→171）")
        for _name214, _t214 in _svg214.items():
            _hgot214 = int(re.search(r'height="(\d+)"', _t214).group(1))
            check(_hgot214 == _h214[_name214],
                  "%s 仅下推歌词、SVG 高度不变（%d）" % (_name214, _hgot214),
                  str(_hgot214))
    _shell214 = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="lyric" x="240" y="152" font-size="13" data-verse="1"'
        ' data-row="0">一</text>'
        '<path class="tie" d="M246 146 Q258 160 271 146"/>'
        '</g></svg>')
    check(bool(lyric_arc_errors(_shell214)),
          "独立尺子能抓出歌词压住延音线")
    _shell214ok = ET.fromstring(
        '<svg xmlns="http://www.w3.org/2000/svg"><g>'
        '<text class="lyric" x="240" y="168" font-size="13" data-verse="1"'
        ' data-row="0">一</text>'
        '<path class="tie" d="M246 146 Q258 160 271 146"/>'
        '</g></svg>')
    check(not lyric_arc_errors(_shell214ok),
          "歌词下移到 168 后独立尺子零报错")
    group("[215] v1.332.0 HTML 小节拍数与文本谱同口径：续段 / 尾休止 / 倚音续段（--pickup）")
    # 三处同源缺陷都会让 HTML 的小节列拍数与文本谱 / MusicXML 分叉：
    #   1) 续段 cparts.empty() 按 durStyleOf 吸到最近档（0.125 拍）多出一列；
    #   2) 上一小节尾巴 < 门限但整段 gap >= 门限时被整段吞掉（少一列 0.25）；
    #   3) 尾休止 barFinal 吸到误差 > 1/8 拍的档位（2.79 拍吸成 3 拍）。
    # 下面 5 例在旧版分别读成 4.125 / 2.125 / 4.0 / 3.75 / 6.125。
    from check_html_bars import html_tracks
    _cases215 = [
        ("parts.mid", "1", 1, 4.0),              # 倚音跨小节续段（旧 4.125）
        ("overfull.mid", "2", 3, 2.0),            # 续段吸档（旧 2.125）
        ("html_dots.mid", "1", 1, 4.0),           # 续段 0.125 列（旧 4.0 但列多）
        ("html_rests.mid", "3", 2, 4.0),          # 尾 0.25 被吞（旧 3.75）
        ("rest_hole_nextbar.mid", "1", 6, 5.875), # 3/2 尾巴 335 tick 吸 3 拍（旧 6.125）
    ]
    _tracks215 = {}
    for _m215, _pk215, _bar215, _want215 in _cases215:
        _mid215 = os.path.join(FIXTURES, _m215)
        _h215 = os.path.join(tmp, _m215 + "_pk" + _pk215 + ".html")
        _rc215, _so215, _ = run(exe, _mid215, "--pickup", _pk215, "--html", _h215)
        check(_rc215 == 0, "%s --pickup %s 导出 HTML 成功" % (_m215, _pk215))
        if _rc215 != 0:
            continue
        _html215 = open(_h215, encoding="utf-8").read()
        _tr215 = html_tracks(_html215)
        _tracks215[_m215] = _tr215
        # html_tracks 返回 [段 -> [(该小节 [(tick, beats), ...], 是否含三连音), ...]]：
        # _tr215[0] 就是第一个声部的小节表，_tr215[0][bar][0] 才是该小节的列
        # （别写成 _tr215[0][0]，那是第一小节本身）。
        _bars215h = _tr215[0] if _tr215 else []
        _cols215 = _bars215h[_bar215][0] if _bar215 < len(_bars215h) else None
        _got215 = round(sum(b for _, b in _cols215), 3) if _cols215 else None
        check(_got215 == _want215,
              "%s --pickup %s bar%d 列拍数 = %.3f（旧版多/少一列）"
              % (_m215, _pk215, _bar215, _want215),
              "实际: %r cols=%r" % (_got215, _cols215))
    # 文本谱同口径：读 --pickup 的文本行（含弱起首行不编号）
    _txt215 = {}
    for _m215, _pk215, _bar215, _want215 in _cases215:
        _rc215, _out215, _ = run(exe, os.path.join(FIXTURES, _m215), "--pickup", _pk215)
        if _rc215 != 0:
            continue
        _bars215a = []
        for _line215 in _out215.splitlines():
            if "|" in _line215:
                _bars215a.extend(_line215.split("|")[:-1])
        _txt215[_m215] = _bars215a
        _tb215 = bar_beats(_bars215a[_bar215]) if _bar215 < len(_bars215a) else None
        check(_tb215 is not None and abs(_tb215 - _want215) < 1e-6,
              "%s --pickup %s bar%d 文本谱拍数 = %.3f（与 HTML 同口径）"
              % (_m215, _pk215, _bar215, _want215),
              "实际: %r" % (_tb215,))
    # 回归：html_rests --pickup 3 第 3 小节旧版 6 列 3.75 拍、新版 7 列 4.0 拍
    _c215 = None
    _r215 = _tracks215.get("html_rests.mid")
    if _r215 and _r215[0] and len(_r215[0]) > 2:
        _c215 = _r215[0][2][0]
    check(_c215 is not None and len(_c215) == 7 and
          abs(sum(b for _, b in _c215) - 4.0) < 1e-6,
          "html_rests.mid --pickup 3 第 3 小节 7 列（尾 0.25 补回，旧版 6 列 3.75）",
          str(_c215))
    check(_tracks215.get("parts.mid") is not None and
          "class='note thirtysecond'" not in
          open(os.path.join(tmp, "parts.mid_pk1.html"), encoding="utf-8").read(),
          "parts.mid --pickup 1 无 0.125 拍续列（倚音续段不出列）")

    group("[216] v1.333.0 SVG 临时记号不退回压进头部区（#145）")
    # track_rpn_setup 第 1 小节首音 C5（原音 4 音里的还原号）在旧版落 x=227，
    # 拍号「4」在 x=233——两字盒交叠。头部占位纳入后还原号夹到 243（> 拍号
    # 右缘 243 之内）；modulation 第 5 小节、track_conductor 第 1 小节同族
    # 校正右移（227→234）。
    from check_staff_svg import accidental_header_overlap_errors
    _s145 = {}
    for _name145 in ("track_rpn_setup", "modulation", "track_conductor"):
        _mid145 = os.path.join(FIXTURES, _name145 + ".mid")
        _out145 = os.path.join(tmp, _name145 + "_145.svg")
        _rc145, _, _ = run(exe, _mid145, "--svg", _out145)
        check(_rc145 == 0, "%s 导出 SVG 成功（#145）" % _name145)
        if _rc145 == 0:
            _s145[_name145] = open(_out145, encoding="utf-8").read()
    if len(_s145) == 3:
        _x145 = re.findall(r'class="accidental" x="(\d+)"', _s145["track_rpn_setup"])
        check(_x145 and _x145[0] == "243",
              "track_rpn_setup 第 1 个临时记号 x=243（旧版 227 压拍号）",
              "实际: %r" % (_x145[:1],))
        _xm145 = re.findall(r'class="accidental" x="(\d+)"', _s145["modulation"])
        check("234" in _xm145 and "227" not in _xm145,
              "modulation 第 5 小节临时记号夹到 234（旧版 227 压拍号）",
              "实际: %r" % (_xm145[:3],))
        _xc145 = re.findall(r'class="accidental" x="(\d+)"', _s145["track_conductor"])
        check("234" in _xc145 and "227" not in _xc145,
              "track_conductor 第 1 小节临时记号夹到 234（旧版 227）",
              "实际: %r" % (_xc145[:3],))
        _hit145 = []
        for _n145, _t145 in _s145.items():
            _e145 = accidental_header_overlap_errors(ET.fromstring(_t145))
            if _e145:
                _hit145.append((_n145, _e145[:1]))
        check(not _hit145,
              "三份产物临时记号与头部元素字盒零交叠（独立尺子）", str(_hit145[:2]))

    group("[217] v1.334.0 两位数拍号下 SVG 临时记号不压拍号（#146）")
    # 56 字节最小 SMF：12/8 拍号 + Db 大调（fifths=-5）+ 首音 E4 自然。
    # -5 调号 tsx = 150+44+5*9+12 = 251；「12」实际占 14.3px，旧版头部右缘
    # 写死 tsx+10 = 261 令还原号压住「12」，按位数算两位起 8px → 267。
    _mid146 = os.path.join(tmp, "ts_12_8.mid")
    _svg146p = os.path.join(tmp, "ts_12_8.svg")
    _smf146 = bytes.fromhex(
        "4d546864000000060000000101e0"
        "4d54726b00000022"
        "00ff58040c03180800ff5902fb0000ff510307a120"
        "00904060836080400000ff2f00")
    open(_mid146, "wb").write(_smf146)
    _rc146, _, _ = run(exe, _mid146, "--svg", _svg146p)
    check(_rc146 == 0, "12/8 最小 SMF 导出 SVG 成功（#146）")
    if _rc146 == 0:
        _svg146 = open(_svg146p, encoding="utf-8").read()
        check('class="timesig" x="251" y="80" font-size="13">12<' in _svg146,
              "12/8 拍号上排「12」落 x=251")
        check('class="accidental" x="267"' in _svg146 and
              'class="accidental" x="261"' not in _svg146,
              "首音还原号按两位拍号宽夹到 x=267（旧版 261 压「12」）")
        check(accidental_header_overlap_errors(ET.fromstring(_svg146)) == [],
              "12/8 首音还原号与头部元素字盒零交叠（独立尺子）")

    group("[218] v1.335.0 演奏法外推并入块高预算（#147）")
    # 随机小曲 seed 18010（655 字节 SMF）：低音谱表 C2 的 trill-mark 同侧有
    # 延音线，#142 外推 13px；旧版预算按未外推的 ART_GAP+ext，墨迹 384 越过
    # 块底 380。并入预算后该 trill-mark y=385、画布高 661、块底 391。
    import base64
    _mid147 = os.path.join(tmp, "artpush.mid")
    _xml147p = os.path.join(tmp, "artpush.xml")
    _svg147p = os.path.join(tmp, "artpush.svg")
    open(_mid147, "wb").write(base64.b64decode(
        "TVRoZAAAAAYAAQACAeBNVHJrAAAASAD/AwlDb25kdWN0b3IA/1EDCSfAAP9YBAcDGAgA/1kCAwGaIP9YBAIDGAgA/1EDBoobiyD/WAQGAxgIiyD/WAQEAhgI"
        "AP8vAE1UcmsAAAIpAP8DBExlYWQAwCgAkCs3ALBlAACwZAAAsAYMALBlfwCwZH8MkDtgh0CAO0ANkD9ag2CAP0ACkD1fgVWAPUAAkC1IDpBAUYFw4CtFhVCA"
        "QEAAkEBtKOAAQHiAQEAAkEFkgSCAQUAAkEJfgSCAQkAHkENXeIBDQA2QRE0V4CtFQYArQACAREAIkEJHcJAoSA3gVTprgChAgg6AQkAEkENmgXCAQ0AKkENp"
        "MeAAQIETgENADpBIbmqQKFYK4CtFgWaAKEB4gEhAAJAoVA2QRUw84ABAgSeALUANgEVAAJBERIEggERAAJBDTIEggENAAJBDWSjgKzVrgChADYBDQACQQl0o"
        "4FVKeIBCQACQQk0o4ABAeIBCQACQQEEo4FVKeIBAQAWQQlY34ABAgSeAQkAAkC0zDZBFSoFwgEVAB5BGUYNggEZAAJBIUoEggEhAAJBIZyjgVTp4gEhAAJBH"
        "UyjgAEB4gEdAAJBFUoEggEVAAJBDQ4EggENAAJBCVijgKzV4gEJAA5BDTXiAQ0APkEU8HOAAQDaQLz4egEVABpA9bIFwgD1ABpA9TDzgKzWBNIA9QAuQPG0e"
        "4ABAWoA8QASQQDyBcOBVOoVQgEBADJA+VDzgK0WBNIA+QAmQQk4K4ABAIIAtQACAL0AAgEJACJBIP4FwgEhACpBISYFekC9SEuBVSoVQgEhAC5BMXnjgKzVb"
        "gC9Agg2ATEAGkEs8M+AAQIEagEtAAP8vAA=="))
    _rc147, _, _ = run(exe, _mid147, "--musicxml", _xml147p, "--svg", _svg147p)
    check(_rc147 == 0, "seed 18010 导出 XML/SVG 成功（#147）")
    if _rc147 == 0:
        _xr147 = ET.parse(_xml147p).getroot()
        _sr147 = ET.parse(_svg147p).getroot()
        check(system_block_errors(_xr147, _sr147) == [],
              "系统块高兜住外推后的 trill-mark（旧版 384 > 380）")
        check(artic_arc_errors(_sr147) == [],
              "外推后的 trill-mark 不与同侧延音线相交")
        _svg147 = open(_svg147p, encoding="utf-8").read()
        check('data-mark="trill-mark" x="666" y="382"' in _svg147 and
              'viewBox="0 0 1030 659"' in _svg147,
              "块高预算并入 #148 精确弧外推（#147 旧版保守外推 y=385 / 高 661）")

    group("[219] v1.336.0 相邻弧线与演奏法/注记避让（#148）")
    # 旧版按自身 ArcEvent 与 ARCH/2 固定外推，且注记-弧判据把端点相接当不相交：
    # 随机 200 份中 8 处红项（6 处 accent 压 tie + 2 处注记压 tie）。
    # #148 改为同小节同谱表全部弧的真实贝塞尔几何 + 不动点外推、闭区间注记判定。
    from check_staff_svg import system_top_errors
    for _sd, _b64 in (("18030", "TVRoZAAAAAYAAQACAeBNVHJrAAAAVgD/AwlDb25kdWN0b3IA/1EDBhqAAP9YBAkDGAgA/1kCAAGQcP9YBAICGAgA/1EDBooblkD/WAQCAhgIAP9RAwehII8A/1gEBgMYCAD/UQMGihsA/y8ATVRyawAAAUMA/wMETGVhZADAKACQKzkAkEZXh0CARkAAkEVsgSCARUAAkERHgSCAREAAkERkgSCAREAAkEJkgSCAQkAAkERRgSCAREAAkEJbgSCAQkAOkEBVgWKAK0AAgEBAB5A8VIVQgDxAAZBAUniAQEACkD5RboA+QECQOEp4gDhACZA5QGuQLTaBcIAtQIJ1gDlABZA3XCqAN0AAkDNfh0CAM0ABkDdQgW+QL1aBcIAvQAGAN0AAkDVGg32ANUAekChZAZAzU4FwgDNAApAzRYNggDNABZA3SIFogDdADJA4SYIgkCtOhRSAKEA8gCtAgmiAOEALkDhth0CAOEAJkDhcgXCAOEACkDxigVqQIUd4gDxADZBAUYNggEBAAJBBY2uAIUA1gEFAAJBBQ4EggEFAAJBCaIEggEJAB5BDY4JUgENAAP8vAA=="), ("18041", "TVRoZAAAAAYAAQADAeBNVHJrAAAAPwD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAMBGAgA/1kCAADDQP9YBAUDGAiSYP9YBAkDGAgA/1EDC3GwAP8vAE1UcmsAAAF/AP8DBExlYWQAwAAAkD9BgSCAP0AAkEFSgSCAQUAAkD9DgSCAP0AJkD1kh0CAPUAKkEFag2CAQUAHkEFogXCAQUANkEBfeIBAQAeQPD94gDxAAJA4WHiAOEANkDlqgXCAOUALkDtsMoA7QASQO06DYIA7QAaQO0x4gDtAAJA6UYEggDpAAJA4bIEggDhAAJA4SYEggDhAA5A4VHiAOEAHkDQ/eIA0QA6QMlyHQIAyQAqQMT14gDFABJAwSYMwgDBADJAySYsggDJADZAzYodAgDNAB5A0YniANEAKkDBdeIAwQAmQMVOBPYAxQAOQME2BcIAwQACQMG2BIIAwQACQMGeBIIAwQACQMFOBIIAwQA2QMWCDUIAxQAKQNGqBcIA0QACQNEKBIIA0QACQNmeBIIA2QACQOD6BIIA4QAuQPFCBcIA8QAeQPF2BXIA8QB6QPWCHQIA9QACQPGmBIIA8QACQPGyBIIA8QACQPWqBIIA9QAeQPlmFSYA+QAD/LwBNVHJrAAAAYAD/AwVQaWFubwDBAACROU8AkTxXAJFAN4VQgUBAhVCBOUAAgTxAuCCROVMAkT08AJFAUYIsgTlAAIE9QIIsgUBAjgiROUEAkTw3AJFAQIQcgTxAAIFAQIQcgTlAAP8vAA==")):
        _m148 = os.path.join(tmp, "arc148_%s.mid" % _sd)
        _x148 = os.path.join(tmp, "arc148_%s.xml" % _sd)
        _s148 = os.path.join(tmp, "arc148_%s.svg" % _sd)
        open(_m148, "wb").write(base64.b64decode(_b64))
        _rc148, _, _ = run(exe, _m148, "--musicxml", _x148, "--svg", _s148)
        check(_rc148 == 0, "seed %s 导出 XML/SVG 成功（#148）" % _sd)
        if _rc148 == 0:
            _xr148 = ET.parse(_x148).getroot()
            _sr148 = ET.parse(_s148).getroot()
            check(artic_arc_errors(_sr148) == [],
                  "seed %s 演奏法与延音线/连音线零交叠（#148）" % _sd)
            check(system_top_errors(_xr148, _sr148) == [],
                  "seed %s 和弦/方向注记与上方弧线零交叠（#148）" % _sd)
            _svg148 = open(_s148, encoding="utf-8").read()
            if _sd == "18030":
                check('data-mark="accent" fill="none" points="872,255 882,259 872,263"' in _svg148,
                      "seed 18030 重音被跨小节延音线推到弧外（旧版 872,261 压弧）")
            else:
                check('viewBox="0 0 1030 796"' in _svg148,
                      "seed 18041 端点相接的注记整组抬升（旧版画布高 775）")

    group("[220] v1.337.0 演奏法外推上限与精确记号盒（#149）")
    # 随机小曲 seed 18293：两颗邻音和弦各带一条同侧 tie，旧版按对称盒把
    # trill-mark 纵向推出 32px（判据上限 30px，肉眼已脱离符头）；#149 按实际
    # 文字盒 [cx,cx+14]×[ay-6,ay+5] 求交，并把纵向外推上限设为 14px（总 30px），
    # 超出时按 |dx| 递增试横向让位。seed 18447 的双谱表向上弧曾因判据镜像漏加
    # (staff-1)*gap 误报「系统顶越界」，一并作为回归种子。
    for _sd, _b64 in (("18293", "TVRoZAAAAAYAAQACAeBNVHJrAAAATwD/AwlDb25kdWN0b3IA/1EDB6EgAP9YBAwDGAgA/1kCBAGWQP9YBAQDGAiHQP9YBAUCGAgA/1EDCSfAuCD/WAQDAxgIAP9RAwaKGwD/LwBNVHJrAAAB/wD/AwRMZWFkAMAAALBlAACwZAAAsAYMALBlfwCwZH8HkEdVhVCAR0AJkEVdhVCARUAOkEdRgmDgKzWIIoBHQACQRkAo4FVKeIBGQACQRkoo4ABAeIBGQACQRkmBIJAoPwCARkAAkEVnKOBVOniARUAAkERnKOAAQHiAREAAkERTKOBVOniAREAKkERJgmjgAECEToAoQINqgERAApBDYIFwgENAApBETjzgVTqBNIBEQA2QQEk84CtFgTSAQEAEkDxPHuAAQFqAPEAKkDhgE+ArNTyAOEAAkDRRAJAtVgCQNmh44CtFgmiANkANkDc8POAAQIE0gDdAAJA1X4EggDVAAJA3SIEggDdAAJA3W4ETgDRADYA3QAKQOFaBcIA4QAaQNms84FVKgTSANkAFkDZHHuAAQFqANkAKkDZfg2CANkACkDVjUoAtQB6ANUAEkDZcgTTgVUqDApArRYEagDZAB5A6W4E04ABAhByAOkAAkDhNgSCAOEAAkDlLgR+AK0ABgDlAAJA5bIEggDlAB5A5SoFwgDlAD5A7VIExgDtADZA8UHiAPEAJkD1cgXCAPUABkDlcgXCAOUAGkDtDW4A7QACQKDQAkDlPgTTgVTqEHIAoQACAOUAPkDg+eOAAQC2QKDqBNIAoQIEHgDhAC5A8P1PgVUqBe4A8QAD/LwA="), ("18447", "TVRoZAAAAAYAAQADAeBNVHJrAAAARgD/AwlDb25kdWN0b3IA/1EDBhqAAP9YBAICGAgA/1kCAQCWQP9YBAYDGAgA/1EDC3GwoWD/WAQCAxgIAP9RAwknwAD/LwBNVHJrAAABVAD/AwRMZWFkAMATAJAvOAuQSkd4gEpADpBIYHiASEAAkEhqgSCASEAAkEdtgSCAR0AAkEU8gSCARUALkEFueIBBQAiQRU1MkCs9PIBFQACQR22BIIBHQACQRWaBIIBFQACQRmaBIIBGQAqQRk6DGoAvQACARkAAkCs3B5BGT4c5gCtAB4BGQDuQRWB4gEVAB5BHUIV/gCtAgUGAR0ACkEVHeIBFQAOQRkp4gEZAAZBHYSmAR0AAkBw/BJBDXINggENABZBHUHiAR0AAkEdBb4AcQIRhgEdABJBFWWuARUAAkEhrgSCASEAAkEZigSCARkAAkEVMgSCARUAFkEFnhzuAQUAAkDJUAJArVw2QO0OBY4AyQIFwgCtAAIA7QACQLzwPkDw8eIA8QA+QQEeBcIBAQAmQQkFRgEJAAJAfRQmQOmyBZ4AfQIFwgC9AAIA6QAD/LwBNVHJrAAAAXQD/AwVQaWFubwDBAACRMlMAkTVJAJE5SINggTJAAIE1QACBOUCDYJE1MgCROE0AkTxVg2CBNUAAgThAAIE8QINgkTdaAJE7RQCRPkmDYIE3QACBO0AAgT5AAP8vAA==")):
        _m149 = os.path.join(tmp, "art149_%s.mid" % _sd)
        _x149 = os.path.join(tmp, "art149_%s.xml" % _sd)
        _s149 = os.path.join(tmp, "art149_%s.svg" % _sd)
        open(_m149, "wb").write(base64.b64decode(_b64))
        _rc149, _, _ = run(exe, _m149, "--musicxml", _x149, "--svg", _s149)
        check(_rc149 == 0, "seed %s 导出 XML/SVG 成功（#149）" % _sd)
        if _rc149 == 0:
            _xr149 = ET.parse(_x149).getroot()
            _sr149 = ET.parse(_s149).getroot()
            check(artic_position_errors(_xr149, _sr149) == [],
                  "seed %s 演奏法纵向距离/横向距离不越界（#149）" % _sd)
            check(artic_arc_errors(_sr149) == [],
                  "seed %s 演奏法与弧线零交叠（#149）" % _sd)
            check(system_top_errors(_xr149, _sr149) == [],
                  "seed %s 注记不越系统顶（#149）" % _sd)
            _svg149 = open(_s149, encoding="utf-8").read()
            if _sd == "18293":
                check('data-mark="trill-mark" x="880" y="144"' in _svg149 and
                      'data-mark="trill-mark" x="876" y="160"' not in _svg149,
                      "seed 18293 叠弧下的 trill-mark 改走横向让位 +4px 并压回 30px 内（旧版 x=876 y=160 距符头 32px）")
            else:
                check('viewBox="0 0 1030 1161"' in _svg149,
                      "seed 18447 第二谱表向上弧不误抬注记（画布高 1161）")

    group("[221] v1.338.0 大谱表多视觉行歌词撑开 gap（#150）")
    # 随机小曲 rich seed 50005（大谱表 + 175 音节歌词同行避让换行）：staff1
    # 的歌词换行出第二视觉行、staff2 没有歌词，旧版 `drop > 0 && st < maxStaves`
    # 因 maxStaves=1 整段跳过、gap 停在 64，第二行歌词压进低音谱表；#150 改按
    # staffCount 且只要歌词带底 +4 超出 gap 就撑（gap 82 → staff2 顶 142）。
    _b64_221 = ('TVRoZAAAAAYAAQADAeBNVHJrAAAAXQD/AwlDb25kdWN0b3IA/1EDCSfAAP9YBAcDGAgA/1kC/QCnMP9YBAICGAiWQP9YBAMCGAiWQP9YBAkDGAgA/wYG5Ymv5q2MoWD/WAQJAxgIkHD/WAQMAxgIAP8vAE1UcmsAAAceAP8DBVBpYW5vAMAAAJBCeAD/BQPov5gAkEV4AJEmRniAQkAAgEVAAJBEQAD/BQPlpJyBcIBEQACQRngA/wUD5LiNeIBGQACQRmAA/wUD5pWFgXCARkAAkEhgAP8FD+aIquaWreaIluiAhemhtjyASEAAkERQAP8FA+aXtgCQR1A8gERAAIBHQACQQx4A/wUD5pyIAJBPHniAQ0AAgE9AAJBBQAD/BQPlpJyBcIBBQACQPS0A/wUD5LitAJBALYFwgD1AAIBAQACQQW4A/wUD5Y2XAJBNbniAQUAAgE1AAJA9YAD/BQbop4nooYx4gD1AAIEmQACQQW4A/wUJ6IqC5Y+z6L65PIBBQACQPUAA/wUJ55yL55yL5pyJgXCAPUAAkDkeAP8FA+S5oYFwgDlAAJA4HgD/BQnlj6XlrZDnlKiBcIA4QACQNlgA/wUD5Y+IPIA2QACQMkAA/wUD6aaWgXCAMkAAkDZ4AP8FA+WbnoFwgDZAgXCQOB4A/wUD57u/AJA8HniAOEAAgDxAeJBIHgD/BQPmmI4AkDweeIBIQACAPEAAkEZ4AP8FA+aVhTyARkAAkEJgAP8FA+S4nACQRmCBcIBCQACARkAAkERIAP8FA+WwjwCQS0iBcIBEQACAS0AAkEZgAP8FBueahOatjIFwgEZAAJBKWAD/BQbmjaLooYyBcIBKQACQSW4A/wUD5pe2gXCASUAAkEseAP8FA+eFpzyAS0AAkEpYAP8FFemhtuWHuuWwj+iKguWPs+i+ueeVjHiASkAAkEp4AP8FCeWtkOeUqOadpQCRJEY8gEpAAJBIeAD/BQnor43lj6XlrZAAkEt4gXCASEAAgEtAAJBKHgD/BQPpppZ4gEpAeJBMeAD/BQPlsI+BcIBMQACQSngA/wUG5q2M6K+NeIBKQACQSkgA/wUJ6KeJ6KGM5Y67PIBKQACBJEAAkE9AAP8FGOiHs+aNouihjOWIsOS4i+S4gOinhuiniXiAT0AAkE1IAP8FA+eFp3iATUAAkEtYAP8FD+WHuuWwj+iKguWPs+i+uYNggEtAAJBMQAD/BQPmmKgAkFNAgXCATEAAgFNAAJBCWAD/BQPpppYAkEZYAJEpRodAgEJAAIBGQACBKUAAkD5IAP8FCeiHs+aNouihjACRKUaCaIA+QACQPm4A/wUD5aScAJBCboVQgD5AAIBCQDyQQngA/wUD5pWFgXCAQkAAkEZIAP8FD+eUqOadpeaKiuatjOivjTyARkAAkElQAP8FBuW4puaSkXiASUCCaJBHHgD/BQPml7aBcIEpQINggEdAAJBLUAD/BQPov5iBcIBLQACQQkAA/wUD5L2VAJEpRoFwgEJAAJBCYAD/BQ/lsI/oioLlj7PovrnnlYwAkElggmiAQkAAgElAAJBELQD/BQbmiKrmlq14gERAAJBIHgD/BQ/liKvlrr3nnIvnnIvmnImBcIBIQACQSS0A/wUS5Y+l5a2Q55So5p2l5oqK5q2MeIBJQACQRUgA/wUD5Y+IeIBFQDyQSR4A/wUD5ZueAJBVHoVQgElAAIBVQACQR24A/wUD5LiNPIBHQACQSFAA/wUD5Y+IPIBIQACQRx4A/wUD5Y+IPIBHQACQSW4A/wUD5L2VPIBJQDyQTUAA/wUD5Y+IeIBNQACQUS0A/wUY5a2Q55So5p2l5oqK5q2M6K+N5bim5pKReIBRQACQT0AA/wUD5rGfPIBPQACQS2AA/wUD5aCqeIBLQACQS0gA/wUD5Y2XeIBLQIVQkE1IAP8FA+aYjgCQUEiCaIBNQACAUEAAkEweAP8FA+WyuDyATEAAkEpAAP8FA+aciACQUUB4gEpAAIBRQACQSGAA/wUD5LiceIBIQACQSlgA/wUD5pWFPIBKQACQTHgA/wUD5Y+IPIEpQACATEAAkD9YAP8FA+S4jTyAP0AAkEMtAP8FA+WPiIJogENAAJBEHgD/BQPlm56BcIBEQACQRW4A/wUD5piOeIBFQACQRW4A/wUD5bK4PIBFQACQRm4A/wUD5L2VeIBGQACQREgA/wUP5LiA6KeG6KeJ6KGM5Y67hVCAREAAkEZuAP8FA+WPiHiARkAAkEhgAP8FA+aYjniASEAAkEpYAP8FA+WknHiASkAAkExuAP8FDOatjOivjeWPpeWtkDyATEA8kEktAP8FCeiHs+aNouihjACRMkaBcIBJQACQSEgA/wUD6aOOPIBIQACQSm4A/wUD5piOgmiASkAAkEtuAP8FFeWIsOS4i+S4gOinhuinieihjOWOu3iAS0AAkEtIAP8FA+axn3iAS0AAkE1QAP8FA+aciIsggE1AAJBNSAD/BQPljZd4gE1AgXCQUXgA/wUD5pyIeIBRQACQVG4A/wUY55WM55Sa6Iez5o2i6KGM5Yiw5LiL5LiAPIBUQJZAgTJAAP8vAE1UcmsAAAD1AP8DBVBpYW5vAMEwAJEuVQCRMkIAkTVAjRCBLkAAgTJAAIE1QACRJ10AkSpWAJEuOo0QgSdAAIEqQACBLkCNEJEyUgCRNlAAkTk1h0CBMkAAgTZAAIE5QIdAkTVJAJE5SwCRPFeBcIE1QACBOUAAgTxAkHCRMlsAkTZXAJE5QYsggTJAAIE2QACBOUAAkS5FAJExTgCRNWSQcIEuQACBMUAAgTVAAJEkNACRJ10AkStYkHCBJEAAgSdAAIErQACRM1AAkTZPAJE6N4QcgTNAAIE2QACBOkCMVJEmTwCRKUsAkS1OhVCBJkAAgSlAAIEtQAD/LwA=')
    _m221 = os.path.join(tmp, "rich50005.mid")
    _x221 = os.path.join(tmp, "rich50005.xml")
    _s221 = os.path.join(tmp, "rich50005.svg")
    open(_m221, "wb").write(base64.b64decode(_b64_221))
    _rc221, _, _ = run(exe, _m221, "--musicxml", _x221, "--svg", _s221)
    check(_rc221 == 0, "seed 50005 导出 XML/SVG 成功（#150）")
    if _rc221 == 0:
        _xr221 = ET.parse(_x221).getroot()
        _sr221 = ET.parse(_s221).getroot()
        from check_staff_svg import lyric_position_errors, lyric_arc_errors, lyric_collision_errors
        check(lyric_position_errors(_xr221, _sr221) == [],
              "seed 50005 歌词位置与视觉行预测一致（#150）")
        check(lyric_arc_errors(_sr221) == [] and lyric_collision_errors(_sr221) == [],
              "seed 50005 歌词不压弧线/符头/符干/加线（#150）")
        _svg221 = open(_s221, encoding="utf-8").read()
        check('viewBox="0 0 1030 1585"' in _svg221,
              "seed 50005 大谱表 gap 撑开后画布高 1585（旧版 1554）")

    group("[222] v1.339.0 跨声部歌词避让与 #138 判据方向（#151）")
    # 随机小曲 rich seed 50031（3 声部、大谱表 + 175 音节歌词）：上声部歌词带
    # 下沿压进下一声部顶谱表向上伸出的符头/加线/符干/弧线（旧版 20 处，其中
    # 歌词压住 tie 8 / 符干 1 / 符头 4 / 加线 4）。#151 按「歌词带底 + CLEAR -
    # 向上墨迹顶」把上一 part 块高提到 need；同轮修正 #138 跳过条件方向
    # （旧版允许 3px 重叠仍跳过，seed 50035 的 artic 只压 1px 就漏撑）。
    _b64_222 = '''TVRoZAAAAAYAAQAEAeBNVHJrAAAAQQD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAkDGAgA/1kC/QCQcP9YBAwDGAjDQP9YBAcDGAiNEP9YBAICGAgA/y8ATVRyawAAA0sA/wMFUGlhbm8AwBMAkFRIAP8FA+e7v3iAVECCaJBQQAD/BQPpppY8gFBAAJBRWAD/BQPpo46BcIBRQACQUkAA/wUD5LmhgXCAUkAAkFR4AP8FBuiKguWPswCQWHiBcIBUQACAWEAAkFJgAP8FA+WknIFwgFJAAJBSQAD/BQPmpbyBcIBSQACQUngA/wUD5piOgmiAUkAAkFF4AP8FBuihjOWOuzyAUUAAkD5IAP8FA+WgqoJogD5AAJBAQAD/BQPmnIg8gEBAAJA+WAD/BQPljZcAkEpYPIA+QACASkAAkDxuAP8FA+aXtjyAPEAAkEBQAP8FA+aciIsggEBAPJA/LQD/BQPkuaGDYIA/QACQPkgA/wUD5bCPgmiAPkAAkCZQAP8FA+aYpQCQKVA8gCZAAIApQACQJFgA/wUD5pyIh0CAJEAAkCZIAP8FGOWIq+Wuveeci+eci+acieayoeacieiiq4VQgCZAAJAnHgD/BQPpppYAkCsePIAnQACAK0AAkClIAP8FA+aYjoFwgClAAJAtUAD/BQbmiJbogIUAkDlQhVCALUAAgDlAAJApHgD/BQPov5gAkCweeIApQACALEAAkCZ4AP8FA+axnzyAJkAAkCV4AP8FA+mjjjyAJUAAkCceAP8FA+S4nIVQgCdAAJAoWAD/BQPljruFUIAoQACQJFgA/wUD5LmheIAkQACQJGAA/wUG5Ye65bCPg2CAJEAAkCRQAP8FA+WbvYVQgCRAAJAoYAD/BQznlKjmnaXmiormrYx4gChAAJAkWAD/BRLlj7PovrnnlYznlJroh7PmjaJ4gCRAAJAkSAD/BQPmlYWBcIAkQACQJEgA/wUV55qE5q2M6K+N5Y+l5a2Q55So5p2leIAkQACQJHgA/wUD5piOeIAkQACQJEgA/wUG6Iez5o2iAJAwSHiAJEAAgDBAAJAkWAD/BQPloKp4gCRAg2CQKEgA/wUD5LiNgXCAKEAAkExQAP8FA+S4rYFwgExAAJBQYAD/BQPkuK2BcIBQQACQUGAA/wUD54WnPIBQQACQUGAA/wUD5ZuegXCAUEAAkFFAAP8FA+aYqACQRUB4gFFAAIBFQACQUR4A/wUD5Y+IPIBRQAD/LwBNVHJrAAAAZgD/AwVQaWFubwDBAACRN1UAkTtEAJE+VwCxCxSIOIE3QACBO0AAgT5AnniRKFgAkStPAJEvNIVQgShAAIErQACBL0CHQLELbp9wkTtRAJE/PwCRQleNEIE7QACBP0AAgUJAAP8vAE1UcmsAAAEcAP8DBVdlZGdlAMIAAJI/WoNggj9AAJJISYFwgkhAgXCSR0OBcIJHQIFwkjtkg2CCO0AAkkZGg2CCRkAAkjBAg2CCMEAAkjxIg2CCPEAAkkM/g2CCQ0AAkkZRgXCCRkCBcJIyQIFwgjJAgXCSR0eDYIJHQACSQUSDYIJBQACSPGOBcII8QIFwkkhCgXCCSECBcJJGW4FwgkZAgXCSPl+DYII+QACSO12DYII7QACSPj6DYII+QACSQEyBcIJAQIFwkkhHgXCCSECBcJI0YYFwgjRAgXCSSD+BcIJIQIFwkkZbgXCCRkCBcJI6T4FwgjpAgXCSNGSBcII0QIFwkj9WgXCCP0CBcJJCP4FwgkJAgXCSPl+DYII+QAD/LwA='''
    _m222 = os.path.join(tmp, "rich50031.mid")
    _x222 = os.path.join(tmp, "rich50031.xml")
    _s222 = os.path.join(tmp, "rich50031.svg")
    open(_m222, "wb").write(base64.b64decode(_b64_222))
    _rc222, _, _ = run(exe, _m222, "--musicxml", _x222, "--svg", _s222)
    check(_rc222 == 0, "seed 50031 导出 XML/SVG 成功（#151）")
    if _rc222 == 0:
        _xr222 = ET.parse(_x222).getroot()
        _sr222 = ET.parse(_s222).getroot()
        from check_staff_svg import lyric_position_errors, lyric_arc_errors, lyric_collision_errors
        check(lyric_position_errors(_xr222, _sr222) == [],
              "seed 50031 歌词位置与跨声部预测一致（#151）")
        check(lyric_arc_errors(_sr222) == [] and lyric_collision_errors(_sr222) == [],
              "seed 50031 歌词不压跨声部弧线/符头/符干/加线（#151，旧版 20 处）")
        _svg222 = open(_s222, encoding="utf-8").read()
        check('viewBox="0 0 1030 1224"' in _svg222,
              "seed 50031 跨声部撑开后画布高 1224（旧版 1194）")

    group("[223] v1.340.0 注记抬升按 part 自身墨迹（#152）")
    # 随机小曲 rich seed 50031 / 50037：旧版 annLift 是整个系统一把尺子
    # （sysTopInk 取所有 part 向上墨迹的 max），part1 的注记被 part0 的高音
    # 抬走反而压住自己 part 的音符（50031 的 ff 被抬 40 到 230，压住本 part
    # 符头 ×2 与加线 ×1；50037 的 p 被抬 40 压住本 part tie ×2）。#152 把
    # 抬升改成按 part 自身墨迹（含本 part 上方弧线），只有本 part 的墨迹与
    # 注记真交叠才抬本 part 的注记。
    _b64_223_31 = 'TVRoZAAAAAYAAQAEAeBNVHJrAAAAQQD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAkDGAgA/1kC/QCQcP9YBAwDGAjDQP9YBAcDGAiNEP9YBAICGAgA/y8ATVRyawAAA0sA/wMFUGlhbm8AwBMAkFRIAP8FA+e7v3iAVECCaJBQQAD/BQPpppY8gFBAAJBRWAD/BQPpo46BcIBRQACQUkAA/wUD5LmhgXCAUkAAkFR4AP8FBuiKguWPswCQWHiBcIBUQACAWEAAkFJgAP8FA+WknIFwgFJAAJBSQAD/BQPmpbyBcIBSQACQUngA/wUD5piOgmiAUkAAkFF4AP8FBuihjOWOuzyAUUAAkD5IAP8FA+WgqoJogD5AAJBAQAD/BQPmnIg8gEBAAJA+WAD/BQPljZcAkEpYPIA+QACASkAAkDxuAP8FA+aXtjyAPEAAkEBQAP8FA+aciIsggEBAPJA/LQD/BQPkuaGDYIA/QACQPkgA/wUD5bCPgmiAPkAAkCZQAP8FA+aYpQCQKVA8gCZAAIApQACQJFgA/wUD5pyIh0CAJEAAkCZIAP8FGOWIq+Wuveeci+eci+acieayoeacieiiq4VQgCZAAJAnHgD/BQPpppYAkCsePIAnQACAK0AAkClIAP8FA+aYjoFwgClAAJAtUAD/BQbmiJbogIUAkDlQhVCALUAAgDlAAJApHgD/BQPov5gAkCweeIApQACALEAAkCZ4AP8FA+axnzyAJkAAkCV4AP8FA+mjjjyAJUAAkCceAP8FA+S4nIVQgCdAAJAoWAD/BQPljruFUIAoQACQJFgA/wUD5LmheIAkQACQJGAA/wUG5Ye65bCPg2CAJEAAkCRQAP8FA+WbvYVQgCRAAJAoYAD/BQznlKjmnaXmiormrYx4gChAAJAkWAD/BRLlj7PovrnnlYznlJroh7PmjaJ4gCRAAJAkSAD/BQPmlYWBcIAkQACQJEgA/wUV55qE5q2M6K+N5Y+l5a2Q55So5p2leIAkQACQJHgA/wUD5piOeIAkQACQJEgA/wUG6Iez5o2iAJAwSHiAJEAAgDBAAJAkWAD/BQPloKp4gCRAg2CQKEgA/wUD5LiNgXCAKEAAkExQAP8FA+S4rYFwgExAAJBQYAD/BQPkuK2BcIBQQACQUGAA/wUD54WnPIBQQACQUGAA/wUD5ZuegXCAUEAAkFFAAP8FA+aYqACQRUB4gFFAAIBFQACQUR4A/wUD5Y+IPIBRQAD/LwBNVHJrAAAAZgD/AwVQaWFubwDBAACRN1UAkTtEAJE+VwCxCxSIOIE3QACBO0AAgT5AnniRKFgAkStPAJEvNIVQgShAAIErQACBL0CHQLELbp9wkTtRAJE/PwCRQleNEIE7QACBP0AAgUJAAP8vAE1UcmsAAAEcAP8DBVdlZGdlAMIAAJI/WoNggj9AAJJISYFwgkhAgXCSR0OBcIJHQIFwkjtkg2CCO0AAkkZGg2CCRkAAkjBAg2CCMEAAkjxIg2CCPEAAkkM/g2CCQ0AAkkZRgXCCRkCBcJIyQIFwgjJAgXCSR0eDYIJHQACSQUSDYIJBQACSPGOBcII8QIFwkkhCgXCCSECBcJJGW4FwgkZAgXCSPl+DYII+QACSO12DYII7QACSPj6DYII+QACSQEyBcIJAQIFwkkhHgXCCSECBcJI0YYFwgjRAgXCSSD+BcIJIQIFwkkZbgXCCRkCBcJI6T4FwgjpAgXCSNGSBcII0QIFwkj9WgXCCP0CBcJJCP4FwgkJAgXCSPl+DYII+QAD/LwA='
    _b64_223_37 = 'TVRoZAAAAAYAAQAEAeBNVHJrAAAAUwD/AwlDb25kdWN0b3IA/1EDCSfAAP9YBAwDGAgA/1kC+wGWQP9YBAQCGAitAP9YBAQDGAiHQP9YBAQCGAieAP9YBAICGAiPAP9YBAMCGAgA/y8ATVRyawAAA94A/wMFUGlhbm8AwCgAkEstAP8FA+eFp4sggEtAAJBNWAD/BQPmpbwAkFFYg2CATUAAgFFAAJBRHgD/BRLmnaXmiormrYzor43luKbmkpEAkFUegXCAUUAAgFVAAJBRQAD/BQPnu7+FUIBRQACQLEgA/wUD5bCPAJAvSIdAgCxAAIAvQACQKm4A/wUD5oiRPIAqQACQK0gA/wUD5Y+IgXCAK0AAkC8tAP8FA+WknHiAL0AAkC8eAP8FA+S5oYNggC9AAJAzUAD/BQPmsZ88gDNAAJAkUAD/BQPml7aHQIAkQDyQJEAA/wUD5pyIPIAkQACQKB4A/wUD5Zu9AJAcHniAKEAAgBxAAJAqHgD/BQzpobblh7rlsI/oioJ4gCpAgXCQLFAA/wUD5LmhPIAsQACQKngA/wUD5L2VPIAqQACQKVAA/wUD5pilPIApQACQKVAA/wUD5pe2PIApQACQJ24A/wUD5pioeIAnQACQSUAA/wUD5Litg2CASUAAkEVuAP8FA+S9lXiARUAAkENYAP8FA+aYpYdAgENAAJBDQAD/BQPmnIgAkDdAeIBDQACAN0AAkERYAP8FA+aciHiAREAAkEN4AP8FA+eFpwCQSnh4gENAAIBKQACQUngA/wUD5LicPIBSQACQTkAA/wUD5bK4g2CATkAAkE0tAP8FCeinieihjOWOuwCQWS2BcIBNQACAWUAAkE9uAP8FD+aIluiAhemhtuWHuuWwjwCQQ254gE9AAIBDQACQS1gA/wUD6aOOAJA/WDyAS0AAgD9AjwCQSW4A/wUD5Zu9eIBJQACQTWAA/wUV5Yiw54m55Yir5a6955yL55yL5pyJh0CATUCEHJBJLQD/BQPkuaEAkD0tPIBJQACAPUAAkEdQAP8FA+WknACQU1CBcIBHQACAU0CBcJAzYAD/BQPmmKgAkDZgPIAzQACANkAAkDd4AP8FEuiiq+aIquaWreaIluiAhemhtoNggDdAAJA4QAD/BQnmnInooqvmiKoAkDtAeIA4QACAO0AAkDdQAP8FA+S5oTyAN0B4kEV4AP8FA+i/mACQSXg8gEVAAIBJQACQSUAA/wUD6aOOPIBJQIQckEh4AP8FA+aVhTyASEAAkEctAP8FA+aYjniAR0AAkE9IAP8FA+alvHiAT0AAkFMtAP8FD+WPpeWtkOeUqOadpeaKijyAU0AAkFN4AP8FA+e7v3iAU0CFUJBPLQD/BQPmnIiBcIBPQACQT0AA/wUY55qE5q2M6K+N5Y+l5a2Q55So5p2l5oqKPIBPQACQT1gA/wUJ6KeJ6KGM5Y67eIBPQAD/LwBNVHJrAAAAzQD/AwVQaWFubwDBMACRN1kAkTtYAJE+SwCxCxSWQIE3QACBO0AAgT5AjwCROEYAkTtiAJE/XodAgThAAIE7QACBP0CHQJEpMwCRLT8AkTBMg2CBKUAAgS1AAIEwQIkwsQtugXCRKjoAkS4+AJExModAgSpAAIEuQACBMUAAkShfAJEsWwCRL0CDYIEoQACBLEAAgS9AiyCRJlIAkSpfAJEtZINggSZAAIEqQACBLUCaIJE6PQCRPkUAkUE6iyCBOkAAgT5AAIFBQAD/LwBNVHJrAAABXwD/AwVXZWRnZQDCAACSQT+BcIJBQIFwkjdkg2CCN0AAkjFjgXCCMUCBcJIyR4FwgjJAgXCSP0iBcII/QIFwkkBEgXCCQECBcJI6VIFwgjpAgXCSOVKBcII5QIFwkkBhgXCCQECBcJI2WoNggjZAAJIwVoFwgjBAgXCSRESBcIJEQIFwkjtJg2CCO0AAkjtXg2CCO0AAkjpegXCCOkCBcJI+YYFwgj5AgXCSMEeBcIIwQIFwkj5Mg2CCPkAAkkZVg2CCRkAAkj1cg2CCPUAAkjFkg2CCMUAAkkFbg2CCQUAAkkdZgXCCR0CBcJI3X4NggjdAAJJGYYFwgkZAgXCSQ02BcIJDQIFwkkI9g2CCQkAAkjdJg2CCN0AAkjpMgXCCOkCBcJIzS4NggjNAAJIwVoFwgjBAgXCSRVKBcIJFQIFwkjtDgXCCO0CBcJI7WoNggjtAAJI5UoNggjlAAP8vAA=='
    for _sd, _b64, _vb in ((50031, _b64_223_31, 'viewBox="0 0 1030 1224"'),
                           (50037, _b64_223_37, 'viewBox="0 0 1030 1666"')):
        _m223 = os.path.join(tmp, "rich%d.mid" % _sd)
        _x223 = os.path.join(tmp, "rich%d.xml" % _sd)
        _s223 = os.path.join(tmp, "rich%d.svg" % _sd)
        open(_m223, "wb").write(base64.b64decode(_b64))
        _rc223, _, _ = run(exe, _m223, "--musicxml", _x223, "--svg", _s223)
        check(_rc223 == 0, "seed %d 导出 XML/SVG 成功（#152）" % _sd)
        if _rc223 == 0:
            _xr223 = ET.parse(_x223).getroot()
            _sr223 = ET.parse(_s223).getroot()
            from check_staff_svg import compare_counts, system_top_errors
            check(compare_counts(_xr223, _sr223) == [],
                  "seed %d 重音/符头/调号等计数与位置一致（#152）" % _sd)
            check(tie_position_errors(_xr223, _sr223) == [],
                  "seed %d 延音线位置与镜像一致（#152）" % _sd)
            check(system_top_errors(_xr223, _sr223) == [],
                  "seed %d 注记不压本 part 符头/加线/弧线（#152）" % _sd)
            _svg223 = open(_s223, encoding="utf-8").read()
            check(_vb in _svg223,
                  "seed %d 画布高度按 part 留白（#152）：%s" % (_sd, _vb))

    group("[224] v1.340.1 注记抬升按 part 自身弧线（#153）")
    # 随机小曲 rich seed 50041：v1.340.0 把上方弧线混进系统级 arcInk[sys]
    # （top 已加 partOffset），注记抬升段又按 part 迭代并减回 partOffset：
    # part1 的弧顶（绝对位）被 part2 的 partOffset 减成 -166，pTop 暴涨，
    # sysExtraForTop 误判整系统下移 137px（281 处坐标错）。#153 按 (sys,pi)
    # 分开存弧线，判注记只看本 part 自己的弧。
    _b64_224 = 'TVRoZAAAAAYAAQAEAeBNVHJrAAAAOAD/AwlDb25kdWN0b3IA/1EDBhqAAP9YBAYDGAgA/1kC/AGhYP9YBAkDGAiQcP9YBAYDGAgA/y8ATVRyawAAAP0A/wMETGVhZADASYJokEceAJA7HoFwgEdAAIA7QACQR248gEdAAJBISINggEhAAJBIHgCQSx6BcIBIQACAS0AAkElQPIBJQACQM2CLIIAzQACQVGCLIIBUQACQQi08gEJAAJA+LYFwgD5AAJBCboFwgEJAAJBCUDyAQkAAkENQPIBDQACQRR6BcIBFQACQRG6CaIBEQACQRXgAkDl4PIBFQACAOUAAkElAgmiASUAAkEduAJBTboFwgEdAAIBTQHiQR1g8gEdAAJBGWDyARkAAkDEthVCAMUCCaJAvYHiAL0AAkDNAeIAzQACQM1A8gDNAAJA3YDyAN0AA/y8ATVRyawAAAHcA/wMFUGlhbm8AwQCLIJEvVwCRM2IAkTZVhVCBL0AAgTNAAIE2QIVQkSVOAJEoUACRLGOCaIElQACBKEAAgSxAiDiRL00AkTJiAJE2P5BwgS9AAIEyQACBNkAAkSo/AJEtSwCRMWGFUIEqQACBLUAAgTFAAP8vAE1UcmsAAACtAP8DBVdlZGdlAMIAAJJATYFwgkBAgXCSRUmBcIJFQIFwkjFGg2CCMUAAkkU+g2CCRUAAkkJCg2CCQkAAkjFJg2CCMUAAkjJYgXCCMkCBcJJHXINggkdAAJI9Y4Nggj1AAJI3RYNggjdAAJIxPYNggjFAAJJDQYNggkNAAJJAQYNggkBAAJI0ToNggjRAAJJHPIFwgkdAgXCSRF6DYIJEQACSM0OBcIIzQAD/LwA='
    _m224 = os.path.join(tmp, "rich50041.mid")
    _x224 = os.path.join(tmp, "rich50041.xml")
    _s224 = os.path.join(tmp, "rich50041.svg")
    open(_m224, "wb").write(base64.b64decode(_b64_224))
    _rc224, _, _ = run(exe, _m224, "--musicxml", _x224, "--svg", _s224)
    check(_rc224 == 0, "seed 50041 导出 XML/SVG 成功（#153）")
    if _rc224 == 0:
        _xr224 = ET.parse(_x224).getroot()
        _sr224 = ET.parse(_s224).getroot()
        from check_staff_svg import compare_counts, system_top_errors
        check(compare_counts(_xr224, _sr224) == [],
              "seed 50041 重音/符头/调号等计数与位置一致（#153，旧版 281 处）")
        check(tie_position_errors(_xr224, _sr224) == [],
              "seed 50041 延音线位置与镜像一致（#153）")
        check(system_top_errors(_xr224, _sr224) == [],
              "seed 50041 注记/系统块不被跨 part 弧线抬高（#153）")
        _svg224 = open(_s224, encoding="utf-8").read()
        check('viewBox="0 0 1030 1060"' in _svg224,
              "seed 50041 画布高 1060（v1.340.0 回归 1197）")

    group("[225] v1.341.0 跨声部注记避让向下墨迹（#154）")
    # 丰富随机探针 seed 50048：part1 的「Chorus 2 / Cdim」注记落在 part0
    # 低音谱表的低音符头 / 下加线 / 符干 / 演奏法上（22 处）。#154 把上一
    # part 块高按 x 交叠撑到 need，注记与上一 part 的向下墨迹及向下弧线
    # 一并错开。
    _b64_225 = 'TVRoZAAAAAYAAQADAeBNVHJrAAAAmQD/AwlDb25kdWN0b3IA/1EDB6EgAP9YBAQDGAgA/1kCAgGPAP9YBAMCGAgA/wZI6LaF6ZW/5Lit5paH5q616JC95ZCN56ew6LaF6ZW/5Lit5paH5q616JC95ZCN56ew6LaF6ZW/5Lit5paH5q616JC95ZCN56ewAP8GCENob3J1cyAyoWD/WAQMAxgIlkD/WAQEAxgIAP8vAE1UcmsAAAFwAP8DBVBpYW5vAMAoAJBLHgCQTx4AsAscg2CAS0AAgE9AAJBKLTyASkAAkE5QgXCATkA8kFJ4eIBSQACQQG54gEBAAJA+QHiAPkAAkDpAAJA9QHiAOkAAgD1AAJA8SHiAPEAAkEBIPIBAQACQQUA8gEFAAJBCboFwgEJAAJBCYHiAQkAAkCUegXCAJUAAkCRugXCAJEAAkCRIPIAkQACQJkA8gCZAAJAqSACQNkg8gCpAAIA2QACQKXiCaIApQACQJ0CBcIAnQACQJWA8gCVAAJAkQACQJ0A8gCRAAIAnQACQJkA8gCZAAJArLYsggCtAAJBBeIJogEFAAJA9SHiAPUAAkD9gAJBLYDyAP0AAgEtAAJBAHoVQgEBAPJA/bniAP0AAkDJug2CAMkAAkDEtALALXYVQgDFAAJAvLYJogC9AAJAtHodAgC1AAJAvHjyAL0CBcJAtQACQOUA8gC1AAIA5QACQLliHQIAuQAD/LwBNVHJrAAAA1wD/AwVXZWRnZQDCAACSNF6DYII0QACSN0SBcII3QIFwkj9XgXCCP0CBcJIyPINggjJAAJI/Q4Nggj9AAJIxXINggjFAAJJCTIFwgkJAgXCSR0SDYIJHQACSOz+BcII7QIFwkkRRgXCCRECBcJJGWINggkZAAJI/RINggj9AAJI2XIFwgjZAgXCSPWGBcII9QIFwkjxVgXCCPECBcJI1VINggjVAAJJETINggkRAAJI4YoNggjhAAJI2TYFwgjZAgXCSP0iBcII/QIFwkjpGg2CCOkAA/y8A'
    _m225 = os.path.join(tmp, "rich50048.mid")
    _x225 = os.path.join(tmp, "rich50048.xml")
    _s225 = os.path.join(tmp, "rich50048.svg")
    open(_m225, "wb").write(base64.b64decode(_b64_225))
    _rc225, _, _ = run(exe, _m225, "--musicxml", _x225, "--svg", _s225)
    check(_rc225 == 0, "seed 50048 导出 XML/SVG 成功（#154）")
    if _rc225 == 0:
        _xr225 = ET.parse(_x225).getroot()
        _sr225 = ET.parse(_s225).getroot()
        from check_staff_svg import compare_counts, system_top_errors
        check(compare_counts(_xr225, _sr225) == [],
              "seed 50048 符头/小节线等计数与位置一致（#154）")
        check(system_top_errors(_xr225, _sr225) == [],
              "seed 50048 跨声部注记不压上一 part 音符 / 加线 / 弧线（#154，旧版 22 处）")
        _svg225 = open(_s225, encoding="utf-8").read()
        check('viewBox="0 0 1030 802"' in _svg225,
              "seed 50048 画布高 802（旧版 778）")

    group("[226] v1.342.0 跨谱表上方弧线避让歌词 / 演奏法（#155）")
    # 丰富随机探针 seed 50044：staff2 的 F3 上方 tie 弧顶钻进 staff1 歌词
    # 「春」字盒（歌词压住 tie）。#155 把下一谱表越过顶线的上方弧线纳入
    # 跨谱表 gap 预算，按 x 交叠与 1px 净空撑开。
    _b64_226 = 'TVRoZAAAAAYAAQADAeBNVHJrAAAAdwD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAICGAgA/1kC+wCHQP9YBAMCGAiWQP9YBAwDGAgA/wYY6LaF6ZW/5Lit5paH5q616JC95ZCN56ewrQD/WAQDAhgIAP8GBEHmrrWLIP9YBAQDGAiPAP9YBAQDGAgA/y8ATVRyawAAAxQA/wMJ5Li75peL5b6LAMAAAJA1bgD/BQPnhacAsAsog2CANUAAkDlIAP8FA+S4rYE4sEB/giiAOUAAkD1uAP8FA+aYpYVCsEAAhV6APUAAkC5AAP8FA+aYjgCQIkCDYIAuQACAIkAAkCxAAP8FA+S4jYJogCxAAJAsUAD/BQPmnIiDYIAsQACQLVgA/wUD5bCPPIAtQACQLEgA/wUD54WnPIAsQACQKngA/wUD5LiciyCAKkAAkCtIAP8FA+mjjoNdsEB/h0OAK0AAkE4eAP8FA+aYjgCQQh6BbrBAAAKwC3CJMIBOQACAQkAAkEpuAP8FDOW4puaSkeWIsOeJuYFwgEpAAJBIUAD/BQPlpJyDYIBIQACQRngA/wUD5LitPIBGQACQQh4A/wUD5Litg2CAQkAAkEZYAP8FBuWIsOeJuXiARkAAkEoeAP8FGOeci+acieayoeacieiiq+aIquaWreaIlgCQPh48gEpAAIA+QACQQ2AA/wUD5Y2XAJErRoNggENAAJBBbgD/BQPloKqCaIBBQACQRW4A/wUD5Y+IgmiARUAAkERAAP8FA+WwjzyAREAAkEVQAP8FA+mjjniARUA8kEh4AP8FA+aIkTyASEAAkExQAP8FBuW4puaSkYIusEB/gTKATEAAkEt4AP8FA+WbnjyAS0AAkElIAP8FA+i/mIFwgElAAJBHbgD/BQPlj4g8gEdAAJBDeAD/BQnogIXpobblh7o8gENAAJBUQAD/BQPlj4gAkEhAAJEnRjyAVEAAgEhAAJBUHgD/BRjoioLlj7PovrnnlYznlJroh7PmjaLooYwAkFcegnOwQAAxgStAPIBUQACAV0B4kFRgAP8FA+S4rTyAVEAAkFJYAP8FGOeci+acieayoeacieiiq+aIquaWreaIloFwgFJAAJEyRoFwkEN4AP8FD+eJueWIq+Wuveeci+eci4NggENAAJA/HgD/BQzotoXplb/nmoTmrYw8gD9AAJA+HgD/BQPpo454gD5AAJBCYAD/BQPlpJw8gSdAAIBCQIdAgTJAAP8vAE1UcmsAAAEAAP8DBVBpYW5vAMEwAJEsPgCRMFAAkTNFALELFINggSxAAIEwQACBM0CDYJEmVACRKjQAkS1EiyCBJkAAgSpAAIEtQACRJzsAkSs9AJEuN4sggSdAAIErQACBLkAAkSZCAJEpRQCRLTyFUIEmQACBKUAAgS1AkHCRM0MAkTZSAJE6VoFwsQtug2CBM0AAgTZAAIE6QJBwkStgAJEvRgCRMlGFUIErQACBL0AAgTJAhVCRJ1cAkSpbAJEuS4NggSdAAIEqQACBLkCDYJEvRgCRMlgAkTZTgXCBL0AAgTJAAIE2QIVQkS1JAJEwUACRNEWBcIEtQACBMEAAgTRAAP8vAA=='
    _m226 = os.path.join(tmp, "rich50044.mid")
    _x226 = os.path.join(tmp, "rich50044.xml")
    _s226 = os.path.join(tmp, "rich50044.svg")
    open(_m226, "wb").write(base64.b64decode(_b64_226))
    _rc226, _, _ = run(exe, _m226, "--musicxml", _x226, "--svg", _s226)
    check(_rc226 == 0, "seed 50044 导出 XML/SVG 成功（#155）")
    if _rc226 == 0:
        _xr226 = ET.parse(_x226).getroot()
        _sr226 = ET.parse(_s226).getroot()
        from check_staff_svg import compare_counts, lyric_arc_errors, system_top_errors
        check(compare_counts(_xr226, _sr226) == [],
              "seed 50044 符头/小节线等计数与位置一致（#155）")
        check(lyric_arc_errors(_sr226) == [],
              "seed 50044 歌词不压跨谱表上方 tie（#155，旧版 1 处）")
        check(system_top_errors(_xr226, _sr226) == [],
              "seed 50044 系统顶与注记避让一致（#155）")
        _svg226 = open(_s226, encoding="utf-8").read()
        check('viewBox="0 0 1030 1231"' in _svg226,
              "seed 50044 画布高 1231（旧版 1221）")

    group("[227] v1.344.0 跨声部注记避让向下弧线量纲（#157）")
    # 丰富随机探针 seed 50517：part0 staff2 的下方延音线在 #154 注记避让里
    # 用初始 STAFF_GAP 规划的弧 y（少 (staff-1)*(gapPrev-64)=55px），
    # 注记盒真实压住弧线；#157 换算到最终 gap 后注记整体下移（画布
    # 1293 -> 1307）。
    _b64_227 = 'TVRoZAAAAAYAAQAEAeBNVHJrAAAAXQD/AwlDb25kdWN0b3IA/1EDCSfAAP9YBAcDGAgA/1kCAQGnMP9YBAkDGAihYP9YBAQCGAiPAP9YBAQCGAgA/wYY6LaF6ZW/5Lit5paH5q616JC95ZCN56ewAP8vAE1UcmsAAATCAP8DBVBpYW5vAMAAAJBQLQD/BQPnu78AkStGALAHDTyAUEAAkE9uAP8FA+WPiACQQ254gE9AAIBDQACQUS0A/wUD6aaWAJBYLTyAUUAAgFhAAJBNYAD/BQPmmI6BcIBNQACQUUAA/wUD5Y+IeIBRQDyQUFAA/wUP6KKr5oiq5pat5oiW6ICFeIBQQACQUC0A/wUD5bCPeIBQQACQTngA/wUD5pyIPIBOQACQTS0A/wUD5pyIgXCATUAAkEkeAP8FA+aYpXiASUAAkEgeAP8FA+eFpzyASEAAkEhQAP8FA+WgqniASEAAkEpIAP8FDOeVjOeUmuiHs+aNojyASkAAkEhYAP8FFeeUmuiHs+aNouihjOWIsOS4i+S4gACQPFh4gEhAAIA8QACQRWAA/wUY6IqC5Y+z6L6555WM55Sa6Iez5o2i6KGMAJEmRoFwgEVAAJBHHgD/BQPmlYU8gEdAeJBDLQD/BQ/luKbmkpHliLDnibnliKt4gENAAJBHLQD/BQPmmI4AkEstPIBHQACAS0AAkEd4AP8FEueci+acieayoeacieiiq+aIqoFwgStAAIBHQACQS1gA/wUJ5pat5oiW6ICFAJBOWHiAS0AAgE5AAJBPQAD/BQPnu7+BcIBPQACQTm4A/wUD5pilgXCATkAAkFJIAP8FBuaKiuatjACQVkg8gFJAAIBWQACQVB4A/wUD5oiReIBUQACQUFAA/wUD5ZueAJBTUDyAUEAAgFNAAJErRoIskDtYAP8FA+aciACQL1iBcIA7QACAL0AAkD8tAP8FA+WPiHiAP0AAkENYAP8FA+aYqACQR1iBcIBDQACAR0AAkENAAP8FEueJueWIq+Wuveeci+eci+aciYFwgENAeJA/HgD/BQnooqvmiKrmlq2BcIA/QACQPmAA/wUS5bim5pKR5Yiw54m55Yir5a69eIA+QACQPXgA/wUD6aaWPIEmQACAPUAAkEZYAP8FCeW4puaSkeWIsACRJEaBcIBGQACQR2AA/wUD6aaWhVCAR0AAkEZYAP8FA+S4jYJogEZAAJBCSAD/BQPpo46CaIErQIJogEJAAJA+HgD/BQbor43luKZ4gD5AAJBBeAD/BQPkvZUAkTFGeIBBQACQQG4A/wUD5pilgmiAQEAAkDweAP8FA+S4rTyAPEAAkEBYAP8FA+aVhTyAQEAAkD5uAP8FA+alvDyAPkAAkD5uAP8FA+WPiDyAPkAAkD9YAP8FA+i/mHiAP0AAkENIAP8FA+WPiACQN0iBcIEkQHiAQ0AAgDdAAJBFSAD/BQPkvZWDELAHWoJAgEVAAJBDYAD/BQPmnIh4gENAAJA/HgD/BQPmlYU8gD9AAJBDLQD/BQPml7YAkEYtPIBDQACARkAAkENIAP8FBueJueWIqwCRJUaGabBAf4UmsEAAgnGAQ0AAkSpGgXCBMUAAkENIAP8FBuiiq+aIqniAQ0AAkERuAP8FA+eFp3iAREAAkEZ4AP8FDOmhtuWHuuWwj+iKgoNggSVAg2CARkAAkEUtAP8FA+S4jTyARUAAkEdYAP8FA+mmljyAR0CCLJBDbgD/BRXlj7PovrnnlYznlJroh7PmjaLooYw8gENAjwCBKkAA/y8ATVRyawAAAIAA/wMFUGlhbm8AwTAAkTdHAJE6VQCRPjQAsQsUjRCBN0AAgTpAAIE+QJogkTo1AJE9YwCRQWCEHIE6QACBPUAAgUFAh3yxC26VSJEkOgCRJzoAkStYh0CBJEAAgSdAAIErQIdAkTtfAJE/WgCRQjuHQIE7QACBP0AAgUJAAP8vAE1UcmsAAAEdAP8DBVdlZGdlAMIAAJI+QIFwgj5AgXCSRkCBcIJGQIFwkjpMg2CCOkAAkjlJgXCCOUCBcJJIW4FwgkhAgXCSN0+BcII3QIFwkkRWgXCCRECBcJJFR4FwgkVAgXCSPEKBcII8QIFwkjNTgXCCM0CBcJI8SIFwgjxAgXCSSEiBcIJIQIFwkkQ+g2CCREAAkkdCgXCCR0CBcJI1R4FwgjVAgXCSMliDYIIyQACSREyDYIJEQACSP0WDYII/QACSQGGBcIJAQIFwkjRHgXCCNECBcJIyXINggjJAAJI5RINggjlAAJJIVINggkhAAJI9YINggj1AAJJAP4FwgkBAgXCSSFKBcIJIQIFwkjk8g2CCOUAAkkhBg2CCSEAA/y8A'
    _m227 = os.path.join(tmp, "rich50517.mid")
    _x227 = os.path.join(tmp, "rich50517.xml")
    _s227 = os.path.join(tmp, "rich50517.svg")
    open(_m227, "wb").write(base64.b64decode(_b64_227))
    _rc227, _, _ = run(exe, _m227, "--musicxml", _x227, "--svg", _s227)
    check(_rc227 == 0, "seed 50517 导出 XML/SVG 成功（#157）")
    if _rc227 == 0:
        _xr227 = ET.parse(_x227).getroot()
        _sr227 = ET.parse(_s227).getroot()
        from check_staff_svg import compare_counts, system_top_errors
        check(compare_counts(_xr227, _sr227) == [],
              "seed 50517 符头/休止/歌词等计数与位置一致（#157，旧判据 310 项）")
        check(system_top_errors(_xr227, _sr227) == [],
              "seed 50517 系统顶与注记避让一致（#157）")
        _svg227 = open(_s227, encoding="utf-8").read()
        check('viewBox="0 0 1030 1307"' in _svg227,
              "seed 50517 画布高 1307（旧版 1293，#154 换算后注记下移）")

    group("[228] v1.344.0 弧面闭区间端点相接（#157）")
    # 丰富随机探针 seed 50520：staff2 上方 tie 的终点 x=754 恰好落在
    # staff1 歌词「词」字盒左缘 754 上。旧版开区间（bx1 >= ix2）把它跳过，
    # SVG 里 tie 与字盒真实相交；#157 按对账判据的闭区间口径撑开 gap。
    _b64_228 = 'TVRoZAAAAAYAAQADAeBNVHJrAAAAUwD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAkDGAgA/1kCBAGyUP9YBAkDGAiQcP9YBAYDGAiWQP9YBAkDGAgA/wYFVmVyc2WQcP9YBAMCGAgA/y8ATVRyawAABJUA/wMETGVhZADAMACQPG4A/wUM6Iez5o2i6KGM5YiweIA8QACQPG4A/wUD5ZueeIA8QACQQG4A/wUD5qW8hVCAQEAAkD9uAP8FA+aYpQCQRm6CaIA/QACARkAAkEN4AP8FDOWIsOeJueWIq+WuvQCQRniBcIBDQACARkCBcJBHWAD/BQPmlYV4gEdAAJBGHgD/BQ/otoXplb/nmoTmrYzor414gEZAAJBEQAD/BQPlsI88gERAAJBIWAD/BQnor43lj6XlrZA8gEhAAJEnRoMkkD1gAP8FA+e7vwCQRGA8gD1AAIBEQACQPmAA/wUD5rGfgXCAPkAAkD54AP8FA+aYpQCQSng8gD5AAIBKQACQPFgA/wUD6aOOPIA8QACQOy0A/wUD5Y67eIA7QIVQkDdQAP8FA+aYjjyAN0AAkDt4AP8FA+WbnoJogDtAAJA7UAD/BQPnhac8gDtAAJBLLQD/BQPnu7+BcIBLQACQTC0A/wUJ55Sa6Iez5o2igXCATEAAkFBYAP8FA+WgqoJogFBAAJBQeAD/BQPpo44AkFR4gXCBJ0B4gFBAAIBUQACQTC0A/wUD6aOOeIBMQACQSh4A/wUM6ICF6aG25Ye65bCPeIBKQACQTngA/wUD5pioAJBaeHiATkAAgFpAAJBOYAD/BQ/nlJroh7PmjaLooYzliLCCaIBOQACQUHgA/wUD5pWFeIBQQACQVG4A/wUJ6K+N5Y+l5a2QPIBUQACQVG4A/wUD54WnPIBUQACQTmAA/wUM6L6555WM55Sa6IezhVCATkAAkE94AP8FA+aYpYFwgE9AAJBLHgD/BQPlj4iCaIBLQACQS0gA/wUD5rGfAJBOSIFwgEtAAIBOQACQTB4A/wUS5Y+l5a2Q55So5p2l5oqK5q2MAJBAHniATEAAgEBAAJBMSAD/BQPlpJyCaIBMQACQSEAA/wUD5pWFPIBIQACQRlgA/wUD5L2VPIBGQACQRmAA/wUD5Y+IPIBGQACQRkgA/wUG5bim5pKRg2CARkAAkEZ4AP8FA+i/mBOwQH+FPYBGQACQSh4A/wUS6KKr5oiq5pat5oiW6ICF6aG2PIBKQACQSG4A/wUD5oiReIBIQACQPUgA/wUV5o2i6KGM5Yiw5LiL5LiA6KeG6KeJErBAf4IhsEAAebBAf4IkgD1AAJBBSAD/BQPkuJx4gEFAAJBCWAD/BRXplb/nmoTmrYzor43lj6XlrZDnlKgMsEAAgwGwQABTgEJAAJBDUAD/BQzlj7PovrnnlYznlJo8gENAAJA/eAD/BQbmiKrmlq08gD9AAJA/YAD/BQPmmI48gD9AAJBBLQD/BRjmnaXmiormrYzor43luKbmkpHliLDnibk8gEFAAJA/QAD/BQnmkpHliLDnibmBcIA/QACQQ2AA/wUD5LicgXCAQ0AAkEN4AP8FA+S4rYJogENAAJBBYAD/BQPkuaGFUIBBQACQQW4A/wUP55yL55yL5pyJ5rKh5pyJgXCAQUAAkEAeAP8FA+e7v4FwgEBAAJBEbgD/BQPloKoAkTJGiyCARECFUIEyQAD/LwBNVHJrAAAAswD/AwVQaWFubwDBMACxCxSQcJEwYwCRMzsAkTdNiDiBMEAAgTNAAIE3QIg4kTVKAJE4VgCRPEKQcIE1QACBOEAAgTxAAJEkNgCRKFQAkStTiDixC26IOIEkQACBKEAAgStAiyCRKE4AkSxhAJEvQ4sggShAAIEsQACBL0AAkTk6AJE9YwCRQDSIOIE5QACBPUAAgUBAiDiROVUAkT1VAJFAWYVQgTlAAIE9QACBQEAA/y8A'
    _m228 = os.path.join(tmp, "rich50520.mid")
    _x228 = os.path.join(tmp, "rich50520.xml")
    _s228 = os.path.join(tmp, "rich50520.svg")
    open(_m228, "wb").write(base64.b64decode(_b64_228))
    _rc228, _, _ = run(exe, _m228, "--musicxml", _x228, "--svg", _s228)
    check(_rc228 == 0, "seed 50520 导出 XML/SVG 成功（#157）")
    if _rc228 == 0:
        _xr228 = ET.parse(_x228).getroot()
        _sr228 = ET.parse(_s228).getroot()
        from check_staff_svg import compare_counts, lyric_arc_errors, system_top_errors
        check(compare_counts(_xr228, _sr228) == [],
              "seed 50520 符头/小节线等计数与位置一致（#157）")
        check(lyric_arc_errors(_sr228) == [],
              "seed 50520 歌词不压端点相接的 tie（#157，旧版 1 处）")
        check(system_top_errors(_xr228, _sr228) == [],
              "seed 50520 系统顶与注记避让一致（#157）")
        _svg228 = open(_s228, encoding="utf-8").read()
        check('viewBox="0 0 1030 1186"' in _svg228,
              "seed 50520 画布高 1186（旧版 1180，端点相接撑 gap）")

    group("[229] v1.346.0 跨谱表弧进演奏法避让视野（#159）")
    # 丰富随机探针 seed 50839：staff1 深音的下挂延音线（弧腹伸到 staff2
    # 顶线附近）压住 staff2 音符上方的 accent。rigs 按 staff 分键是历史
    # 口径，ev.y 早已含谱表偏移；#159 把同小节全部谱表的弧拼成一张表。
    _b64_229 = 'TVRoZAAAAAYAAQADAeBNVHJrAAAASQD/AwlDb25kdWN0b3IA/1EDB6EgAP9YBAQCGAgA/1kCAQCeAP9YBAQCGAgA/wYEQeauta0A/1gEBAMYCI8A/1gEAwIYCAD/LwBNVHJrAAAB1wD/AwVHcmFuZADAAINgkD9gPIA/QACQP0iHQIA/QACQP0CBcIA/QHiQPVA8gD1AAJBESDyAREAAkEMth0CAQ0AAkEMeeIBDQACQRy0+sEB/OoBHQACQSEiDYIBIQACQRGA8gERAPJBIbgCQPG48gEhAAIA8QACQMi14gDJAAJAzeIIMsEAAhTSAM0AAkDJYgXCAMkCBcJAzYIFwgDNAAJAxHgCQNR54gDFAAIA1QACQSliHQIBKQACQRkg8gEZAAJBCeACQRXiDYIBCQACARUAAkEAeeIBAQACQQVA8gEFAAJBBUACQSFCBcIBBQACASEAAkERAh0CAREA8kEhAg2CASEAAkExgeIBMQACQSHg8gEhAAJBEboFwgERAAJAlHoNggCVAAJAkUDyAJEAAkChueIAoQACQKXh4gClAAJArWHiAK0AAkC9QPIAvQACQR0CBcIBHQACQQ0A8gENAAJBDSACQR0iDYIBDQACAR0AAkEJQPIBCQACQRkA8gEZAAJBHWDyAR0AAkEVYgXCARUAAkEkegXCASUAAkEtggXCAS0AAkE0ePIBNQIJokE9AeIBPQACQTVgAkFlYPIBNQACAWUAAkFEePIBRQACQUEg8gFBAAP8vAE1UcmsAAACaAP8DBVBpYW5vAMEwALELFJ4AkSRGAJEoNwCRK1uHQIEkQACBKEAAgStAh0CROEYAkTxhAJE/Y4VQsQtuiTCBOEAAgTxAAIE/QACRJ04AkSo6AJEuOYNggSdAAIEqQACBLkCSYJEmTwCRKToAkS1bgXCBJkAAgSlAAIEtQIVQkTdHAJE6NwCRPkSFUIE3QACBOkAAgT5AAP8vAA=='
    _m229 = os.path.join(tmp, "rich50839.mid")
    _x229 = os.path.join(tmp, "rich50839.xml")
    _s229 = os.path.join(tmp, "rich50839.svg")
    open(_m229, "wb").write(base64.b64decode(_b64_229))
    _rc229, _, _ = run(exe, _m229, "--musicxml", _x229, "--svg", _s229)
    check(_rc229 == 0, "seed 50839 导出 XML/SVG 成功（#159）")
    if _rc229 == 0:
        _xr229 = ET.parse(_x229).getroot()
        _sr229 = ET.parse(_s229).getroot()
        from check_staff_svg import compare_counts, system_top_errors
        check(compare_counts(_xr229, _sr229) == [],
              "seed 50839 符头/休止/歌词等计数与位置一致（#159）")
        check(system_top_errors(_xr229, _sr229) == [],
              "seed 50839 系统顶与注记避让一致（#159）")
        check(artic_arc_errors(_sr229) == [],
              "seed 50839 演奏法不再压住跨谱表延音线（#159，旧判据 1 项）")
        check(artic_position_errors(_xr229, _sr229) == [],
              "seed 50839 accent 纵向距离按模型外推（#159）")
        _svg229 = open(_s229, encoding="utf-8").read()
        check('viewBox="0 0 1030 763"' in _svg229,
              "seed 50839 画布高 763（accent 让位后系统块变化）")

    group("[230] v1.346.0 跨声部演奏法 vs 上挂弧线撑块高（#159）")
    # 丰富随机探针 seed 50992：part0 staff2 的 accent 压住 part1 staff1
    # 和弦上挂延音线（弧腹升到上一 part 底谱表下方）。#151 只管歌词带、
    # #154 只管注记带；#159 把上一 part 向下墨迹（含演奏法/向下弧线）对
    # 下一 part 向上墨迹的避让补上，撑开 part 边界。
    _b64_230 = 'TVRoZAAAAAYAAQAEAeBNVHJrAAAAkwD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAcDGAgA/1kC/QEA/wYw6LaF6ZW/5Lit5paH5q616JC95ZCN56ew6LaF6ZW/5Lit5paH5q616JC95ZCN56ewpzD/WAQMAxgIw0D/WAQMAxgIw0D/WAQCAhgIAP8GCENob3J1cyAyh0D/WAQEAhgIngD/WAQEAhgIAP8vAE1UcmsAAAO6AP8DCeS4u+aXi+W+iwDAEwCQMmAAsAsogXCAMkB4kDFIPIAxQACQMHiBcIAwQACQLlh4gC5AAJAqbgCQLm54gCpAAIAuQACQKHiBcIAoQACQJniBcIAmQACQJUh4gCVAAJAmLQCQLS14gCZAAIAtQACQJUA8gCVAAJEsRniQM1h4gDNAAJAxWIFwgDFAAJAxSACQNEh4gDFAAIA0QACQLR6BcIAtQACQKWA8gClAAJArWIFwgCtAAJApYDyAKUCBcJApQHiAKUAAkCVgPIAlQACQKVA8gClAAIEsQACQS0gAkS5GPIBLQIFwkElIPIBJQACQSy08gEtAAJBLSDyAS0AAkEoeAJBNHjyASkAAgE1AeJBKHniASkAAkEluPIBJQACQSC2BcIBIQACQSUCBcIBJQACQSlg8gEpAeJBJQHiASUAAkEtIPIBLQACBLkAAkCtuAJEnRjyAK0AAkCtYeIArQACQL2CCaIAvQACQL2CFUIAvQACQMy2CaIAzQACQMR4AkD0eh0CAMUAAgD1AgXCQM0A8gDNAAJAxLQCRKUZ4gDFAAJAtbodAgC1AAJApeIJogSdAgmiAKUAAkC1gh0CALUAAkClAPIApQACQKXg8gClAAIEpQACQLC2HQIAsQACQLHiCaIAsQACQKx6HQIArQINgkCcteIAnQACQTWCDYIBNQIsgkFFgh0CAUUAAkDNQAJErRniAM0AAkDVgeIA1QACQOS0AkD0tgXCAOUAAgD1AAJA7LQCQLy2LIIA7QACAL0AAkDctAJA6LXiAN0AAgDpAAJA7YINggDtAAJA/SIIYsAtxUIA/QIsggStAAJAweACQM3iBcIAwQACAM0AAkDEehVCAMUAAkC1QPIAtQIJokC9QPIAvQACQQh4AkEkeAJEoRjyAQkAAgElAAJBEbniAREAAkEYePIBGQACQR2AAkE5gPIBHQACATkAAkEceg2CAR0AAkEktPIBJQHiBKEAAkFBYAJEwRoFwgFBAAJBRHoNggFFAAJBPeINggE9AeJBOUACQUlB4gE5AAIBSQACQUHh4gFBAAJBRSDyAUUCBcJBQWDyAUEAAkEMtAJBPLYFwgENAAIBPQACQQ0gAkE9Ig2CAQ0AAgE9Ah0CQQngAkEV4PIBCQACARUA8kD5gAJAyYHiBMEAAgD5AAIAyQACQKHiDYIAoQACQJEiBcIAkQACQJR48gCVAAJAleIdAgCVAAJAkbgCQJ248gCRAAIAnQACQJmA8gCZAAJAobjyAKEAA/y8ATVRyawAAAPgA/wMFUGlhbm8AwQCaIJE8SACRQFQAkUNRgySBPEAAgUBAAIFDQIlskTxCAJE/RgCRQ16FUIE8QACBP0AAgUNAkHCROkUAkT1TAJFBRZZAgTpAAIE9QACBQUAAkTJZAJE1SwCROWKLIIEyQACBNUAAgTlAiyCRJFMAkSg/AJErXpZAgSRAAIEoQACBK0CWQJE3SQCROkgAkT5IiyCBN0AAgTpAAIE+QIsgkSc1AJEqQwCRLkCDYIEnQACBKkAAgS5AkmCROVUAkTxjAJFARI8AgTlAAIE8QACBQEAAkS9PAJEzQQCRNmCHQIEvQACBM0AAgTZAAP8vAE1UcmsAAAJPAP8DBVdlZGdlAMIAAJI4ZIFwgjhAgXCSRUCDYIJFQACSQWSDYIJBQACSOkuBcII6QIFwkjE/g2CCMUAAkjpMg2CCOkAAkjdYg2CCN0AAkkVfg2CCRUAAkkg9g2CCSEAAkkBCgXCCQECBcJJBV4FwgkFAgXCSOkmDYII6QACSNUWBcII1QIFwkj5AgXCCPkCBcJI+V4Nggj5AAJI/SoNggj9AAJI6P4FwgjpAgXCSQUKBcIJBQIFwkjBRgXCCMECBcJJFRIFwgkVAgXCSM02BcIIzQIFwkjtGg2CCO0AAkkRQg2CCREAAkjtfg2CCO0AAkjNGg2CCM0AAkkRag2CCREAAkj5dgXCCPkCBcJJBP4NggkFAAJI5SoNggjlAAJJCXoNggkJAAJJBYYNggkFAAJI1S4FwgjVAgXCSMU6BcIIxQIFwkj8+g2CCP0AAkjhigXCCOECBcJI0XINggjRAAJJHXINggkdAAJI4V4NggjhAAJI6UoNggjpAAJJDQIFwgkNAgXCSNUGDYII1QACSQ0+BcIJDQIFwkjtVgXCCO0CBcJJGS4NggkZAAJJBTIFwgkFAgXCSMUqBcIIxQIFwkjVXg2CCNUAAkkJWg2CCQkAAkj1YgXCCPUCBcJJBYoNggkFAAJI6SoNggjpAAJIxV4FwgjFAgXCSQkmBcIJCQIFwkkBjgXCCQECBcJIxPoNggjFAAJI5T4NggjlAAJI7RoFwgjtAgXCSNEiBcII0QIFwkkJig2CCQkAAkjZFg2CCNkAAkjVNgXCCNUAA/y8A'
    _m230 = os.path.join(tmp, "rich50992.mid")
    _x230 = os.path.join(tmp, "rich50992.xml")
    _s230 = os.path.join(tmp, "rich50992.svg")
    open(_m230, "wb").write(base64.b64decode(_b64_230))
    _rc230, _, _ = run(exe, _m230, "--musicxml", _x230, "--svg", _s230)
    check(_rc230 == 0, "seed 50992 导出 XML/SVG 成功（#159）")
    if _rc230 == 0:
        _xr230 = ET.parse(_x230).getroot()
        _sr230 = ET.parse(_s230).getroot()
        from check_staff_svg import compare_counts, system_top_errors
        check(compare_counts(_xr230, _sr230) == [],
              "seed 50992 符头/休止/歌词等计数与位置一致（#159）")
        check(system_top_errors(_xr230, _sr230) == [],
              "seed 50992 系统顶与注记避让一致（#159）")
        check(artic_arc_errors(_sr230) == [],
              "seed 50992 演奏法不再压住跨声部上挂延音线（#159，旧判据 2 项）")
        check(artic_position_errors(_xr230, _sr230) == [],
              "seed 50992 accent 纵向距离按模型外推（#159）")
        _svg230 = open(_s230, encoding="utf-8").read()
        check('viewBox="0 0 1030 2103"' in _svg230,
              "seed 50992 画布高 2103（part 边界撑开后整体下移）")

    group("[231] v1.347.0 手动弱起写回先于量化（#160）")
    # v1.324.0（#137）把「手动弱起写回」统一在 quantizeTiming 之后——与 CLI
    # 同序，但 CLI 那份序正是残缝根因：quantizeTiming 的「小节线归位」经
    # barGridOf → effectivePickupTicks 读小节网格，手动值后落时归位看见的
    # 还是自动判定的旧网格。midi_lyric_grace.mid --pickup 2 下旧版末小节
    # 印 `-%% 6`（0.125 拍碎尾凭空多印）；现在两端一起先落，归位按真网格
    # 把音尾缩回弱起小节线，残缝消失。
    _rc231, _o231, _ = run(exe, os.path.join(FIXTURES, "midi_lyric_grace.mid"),
                           "--pickup", "2")
    check(_rc231 == 0 and "弱起 2 拍" in _o231, "手动 2 拍弱起生效（#160）")
    check("-%%" not in _o231, "归位按新弱起网格跑，末小节不再印 -%% 碎尾（#160）")
    check("6  |" in _o231, "末小节干净印 6（旧版为 -%% 6）", _o231[-300:])
    check("修正 6 个音符" in _o231,
          "量化修正数 4→6：归位终于看见了手动弱起边界并动手修（#160）")
    _rc231b, _o231b, _ = run(exe, os.path.join(FIXTURES, "midi_lyric_grace.mid"),
                             "--pickup", "0.5")
    check(_rc231b == 0 and "-%%" not in _o231b,
          "0.5 拍弱起同样无碎尾（#160）")

    group("[232] v1.348.0 跨谱表弧随 gap 下移后 accent 纵推与歌词带的收敛（#161）")
    # 丰富随机探针 seed 51398：预算期 staff1 的弧贴着 staff2 的 accent 走
    # 横移让位（纵推 0）；gap 被歌词撑大后弧随 (staff-1)*gap 下移远离，
    # staff2 自己的 tie 让 accent 纵推 12，落进 staff1 的歌词带。solveBands
    # 三遍求解（preRigs → 撑完的 gap 重规划弧线 → drawRigs）+ 判据镜像
    # _lyric_layout 同构收敛循环后，布局与画笔同源，碰撞消失。
    _b64_232 = 'TVRoZAAAAAYAAQADAeBNVHJrAAAAXwD/AwlDb25kdWN0b3IA/1EDBRYVAP9YBAcDGAgA/1kCAQAA/wYIQ2hvcnVzIDKnMP9YBAQCGAitAP9YBAICGAiWQP9YBAwDGAitAP9YBAcDGAiaIP9YBAMCGAgA/y8ATVRyawAACMAA/wMFUGlhbm8AwBMAkERgAP8FD+S4gOinhuinieihjOWOuwCQSGB4gERAAIBIQACQRi0A/wUD5pyIgXCARkAAkEV4AP8FA+mjjjyARUAAkEdgAP8FDOi2hemVv+eahOatjDyAR0AAkENuAP8FA+aciDyAQ0AAkERQAP8FA+S5oYFwgERAAJBDbgD/BQPlsI94gENAAJBFLQD/BQPmmKg8gEVAAJBGHgD/BQ/nnIvnnIvmnInmsqHmnIl4gEZAAJBEeAD/BQPljZeBcIBEQACQQGAA/wUD5piOAJBDYDyAQEAAgENAAJA8HgD/BQbooYzljrsAkD8egXCAPEAAgD9APJA9UAD/BQbotoXplb8AkEBQAJEkRniAPUAAgEBAAJA9LQD/BQPkuaGBcIA9QACQP1gA/wUD6aOOPIA/QACQQW4A/wUD5bCPPIBBQACQQlgA/wUD5pe2eIBCQACQRFAA/wUD5bK4AJBQUHiAREAAgFBAPJBEUAD/BQPpppY8gERAAJBEHgD/BQPlj4g8gERAAJBGUAD/BQPmmI6BcIBGQACQSGAA/wUD54WneIBIQACQTEAA/wUD6L+YgXCATEA8kE1IAP8FA+WyuHiATUAAkD9QAP8FA+S5oQCRLkaBcIA/QACQO3gA/wUD5piOgXCAO0AAkD1IAP8FA+WNl4FwgD1AAJBBbgD/BQPlpJx4gSRAeIBBQIFwkENIAP8FD+eUqOadpeaKiuatjOivjTyAQ0AAkEFgAP8FA+mjjniAQUAAkEMeAP8FFeaNouihjOWIsOS4i+S4gOinhuiniQCQSh54gENAAIBKQACQQS0A/wUP55So5p2l5oqK5q2M6K+NPIBBQACQQkAA/wUG5pat5oiWAJBJQDyAQkAAgElAAJBELQD/BQPlm548gERAAIEuQACQPGAA/wUS5LiL5LiA6KeG6KeJ6KGM5Y67AJEnRoJZsEB/gQeAPEAAkD1AAP8FBuihjOWOuzyAPUAAkEEtAP8FA+i/mII2sEAAhQqAQUCBcJA9YAD/BRLmnInmsqHmnInooqvmiKrmlq0AkElgeIA9QACASUAAkEFIAP8FBuS4i+S4gACQRUg8gEFAAIBFQACQO3gA/wUD5LicAJEsRoFwgDtAAJA9YAD/BQPmlYWDYIA9QACQPy0A/wUS5Yiw54m55Yir5a6955yL55yLeIA/QACQQ3gA/wUS6ZW/55qE5q2M6K+N5Y+l5a2QAJBGeHiBJ0B4gENAAIBGQACQP2AA/wUP6K+N5Y+l5a2Q55So5p2lAJBDYDyAP0AAgENAAJA7eAD/BQPkvZWBcIA7QACQPUgA/wUD5LiNgXCAPUAAkDt4AP8FA+aciACQP3iBEbBAf1+AO0AAgD9AAJA8eAD/BQPlsI88gDxAAIEsQACQQx4A/wUG6KGM5Yiwg2KwQACLHoBDQACQPm4A/wUD5piOPIA+QACQPy0A/wUM5pyJ5rKh5pyJ6KKreIA/QACQQx4A/wUP5Yiw54m55Yir5a6955yLeIBDQACQQkAA/wUD5LiNgXCAQkAAkEFQAP8FBuWwj+iKgjyAQUAAkD9gAP8FA+WwjzyAP0CCLJA8HgD/BQPpppYAkEMeg2CAPEAAgENAAJA6HgD/BQPljZcAkD0eeIA6QACAPUAAkD4tAP8FA+WPiDyAPkAAkD5AAP8FEueUmuiHs+aNouihjOWIsOS4ixOwQH8pgD5AAJBAYAD/BQPmpbwAkDRgPIBAQACANEA8kEJIAP8FBuivjeWPpTyAQkAAkEF4AP8FA+WbnjyAQUAAkEFuAP8FCeeUmuiHs+aNogCQRG6HLLBAABSAQUAAgERAAJBHHgD/BQPlm56HQIBHQACQRngA/wUY6K+N5bim5pKR5Yiw54m55Yir5a6955yLAJBJeHiARkAAgElAgmiQREgA/wUD5LiNPIBEQACQQlAA/wUD6aaWhVCAQkAAkEB4AP8FA+aYpYNggEBAAJBBHgD/BQPmiJE8gEFAAJBBUAD/BQPmlYUAkDVQeIBBQACANUAAkERgAP8FBuacieayoQCRJUaLIIBEQACQQFgA/wUD5ZuegXCAQEAAkEEeAP8FD+i+ueeVjOeUmuiHs+aNojyAQUAAkD9uAP8FD+mVv+eahOatjOivjeWPpYdAgD9AAJA9HgD/BQPkvZV4gD1AAJA8eAD/BQPml7Y8gDxAAIElQACQTXgA/wUD5piOAJBZeIFwgE1AAIBZQACQTR4A/wUG6KGM5Y67PIBNQACQTy0A/wUD5pyIgXCAT0AAkFNYAP8FA+mjjjyAU0AAkFFuAP8FA+aIkTyAUUAAkFJ4AP8FFeatjOivjeW4puaSkeWIsOeJueWIq4FwgFJAAJBQUAD/BRLmiormrYzor43luKbmkpHliLAAkFdQeIBQQACAV0AAkEwtAP8FEuihjOWIsOS4i+S4gOinhuiniQCQWC08gExAAIBYQACQSFAA/wUP5LiA6KeG6KeJ6KGM5Y67AJBLUHiASEAAgEtAAJBHHgD/BQPkuK2BcIBHQACQRR4A/wUD5aSceIBFQACQRkAA/wUD5LiteIBGQHiQSlAA/wUP5o2i6KGM5Yiw5LiL5LiAPIBKQDyQRi0A/wUD5bCPAJBSLTyARkAAgFJAeJBEWAD/BRjmsqHmnInooqvmiKrmlq3miJbogIXpobZ4gERAAJBDLQD/BQPloKp4gENAAJBFYAD/BQPnu794gEVAAJBGeAD/BQPmmKgAkFJ4gXCARkAAgFJAPJBKHgD/BQPmmI54gEpAAJBGHgD/BQPkuI0AkE0ePIBGQACATUAAkEZgAP8FCeS4i+S4gOinhniARkAAkEhYAP8FCeWtkOeUqOadpXiASEAAkERIAP8FA+eFpwCQOEh4gERAAIA4QACQREgA/wUG6KGM5Y67PIBEQACRMkaFUJBHSAD/BQPlsriDYIBHQACQSGAA/wUD5LiNgXCASEAAgTJAAP8vAE1UcmsAAAE1AP8DBVBpYW5vAMEwAJEtVQCRMUoAkTRaALELFIMkgS1AAIExQACBNECWfJEpXACRLGQAkTBAjRCBKUAAgSxAAIEwQI8AkTZdAJE6MwCRPUqDYIE2QACBOkAAgT1AiyCRO0YAkT5YAJFCZIdAgTtAAIE+QACBQkCPAJEkWwCRKFEAkStZgXCBJEAAgShAAIErQHixC26EWJE5SgCRPVcAkUBggXCBOUAAgT1AAIFAQIVQkSU1AJEpXACRLDOLIIElQACBKUAAgSxAiyCRKWAAkSxGAJEwY4VQgSlAAIEsQACBMECQcJEzTACRNjkAkTpbgySBM0AAgTZAAIE6QIlskSVFAJEpTgCRLD2DJIElQACBKUAAgSxAiWyROEEAkTxdAJE/R4sggThAAIE8QACBP0AA/y8A'
    _m232 = os.path.join(tmp, "rich51398.mid")
    _x232 = os.path.join(tmp, "rich51398.xml")
    _s232 = os.path.join(tmp, "rich51398.svg")
    open(_m232, "wb").write(base64.b64decode(_b64_232))
    _rc232, _, _ = run(exe, _m232, "--musicxml", _x232, "--svg", _s232)
    check(_rc232 == 0, "seed 51398 导出 XML/SVG 成功（#161）")
    if _rc232 == 0:
        # 只局部导模块级没有的名字；artic_position_errors 等在更早的组里
        # 已被局部 import 过（再导一遍会把名字提前变成局部、前面的用点爆）。
        from check_staff_svg import compare_counts, system_top_errors
        _xr232 = ET.parse(_x232).getroot()
        _sr232 = ET.parse(_s232).getroot()
        check(compare_counts(_xr232, _sr232) == [],
              "seed 51398 符头/休止/歌词等计数与位置一致（#161）")
        check(system_top_errors(_xr232, _sr232) == [],
              "seed 51398 系统顶与注记避让一致（#161）")
        check(lyric_collision_errors(_sr232) == [],
              "seed 51398 歌词不再压住符头/加线/符干/演奏法（#161，旧判据 1 项）")
        check(lyric_arc_errors(_sr232) == [],
              "seed 51398 歌词与弧面零相交（#161）")
        check(artic_position_errors(_xr232, _sr232) == [],
              "seed 51398 accent 纵向距离按收敛后的模型外推（#161）")
        _svg232 = open(_s232, encoding="utf-8").read()
        check('viewBox="0 0 1030 1748"' in _svg232,
              "seed 51398 画布高 1748（跨谱表弧随 gap 下移后 gap 再撑开）")

    group("[233] v1.350.0 自检列级模型同步「同音不同字不合并」闸门（#163）")
    # 丰富随机探针 --verify 轴 seed 55620 抓出的假缺陷：两颗各带一个 MIDI
    # 歌词的同音相邻音（600+80=680 tick）不能被文本谱 writer 合并成 720，
    # 但自检的列级模型少了 v1.185.0 那道「同音不同字不合并」闸门，把它
    # 误并成一颗、算出期望偏差 -40 tick；谱面实际缺口 +60 tick 对不上账，
    # 于是好谱被判「文本谱拍数不守恒」、--verify 返回 5。
    def _vlq233(v):
        out = bytearray([v & 0x7F])
        v >>= 7
        while v:
            out.insert(0, (v & 0x7F) | 0x80)
            v >>= 7
        return bytes(out)

    _ev233 = [
        (0, b"\xff\x58\x04\x02\x02\x18\x08"),
        (0, b"\xff\x59\x02\x00\x00"),
        (0, b"\x90\x45\x5a"), (0, b"\xff\x05\x03" + "甲".encode("utf-8")),
        (600, b"\x80\x45\x40"), (600, b"\x90\x45\x5a"),
        (600, b"\xff\x05\x03" + "乙".encode("utf-8")),
        (680, b"\x80\x45\x40"),
        (960, b"\x90\x48\x5a"), (1440, b"\x80\x48\x40"),
        (1440, b"\x90\x4a\x5a"), (1920, b"\x80\x4a\x40"),
    ]
    _body233 = b""
    _prev233 = 0
    for _at233, _msg233 in _ev233:
        _body233 += _vlq233(_at233 - _prev233) + _msg233
        _prev233 = _at233
    _m233 = os.path.join(tmp, "syllable_gate.mid")
    open(_m233, "wb").write(b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)
                            + b"MTrk" + struct.pack(">I", len(_body233)) + _body233)
    _rc233, _o233, _ = run(exe, _m233, "--verify")
    check(_rc233 == 0 and "输出自检通过" in _o233,
          "同音不同字的同音相邻音不再误报拍数不守恒（#163）")
    check("文本谱拍数不守恒" not in _o233 and "[FAIL]" not in _o233,
          "自检报告无 FAIL，缺口逐 tick 进 approxHole（#163）")
    _rc233b, _o233b, _ = run(exe, _m233)
    check(_rc233b == 0 and "6 -= 6%%" in _o233b,
          "文本谱仍保留两次起音，未把两个字的同音并成一颗（#163）")


    group("[234] v1.351.0 弧极值解析与记号外推预算同源（#164）")
    # 极端形状探针 seed 59351 抓出的两处：①短弧（8px tie）峰顶落在 8 等分外推
    # 采样点之间，外推量取低了 3px → accent 位置偏、块高跟着偏 2px（整系统 442
    # 项坐标错）；②预算侧按单音符干方向算记号外推，连梁把整组符干翻向后取到了
    # 另一侧的弧线。判据侧同步改为解析极值，两边才同尺子。
    _b64_234 = 'TVRoZAAAAAYAAQAFA8BNVHJrAAAASQD/AwlDb25kdWN0b3IA/1EDB6EgAP9YBAICGAgA/1kCBgGeAP9YBAMCGAgA/wYFVmVyc2WLIP9RAwbd0Isg/1gEAgIYCAD/LwBNVHJrAAAAgAD/AwVWb2NhbADAAACwCx4AkD5YAP8FA+WyuI8AkEVQAP8FA+aciINggD5AiyCARUAAkEV2AP8FA+WNl5ZAgEVAAJBHdoNggEdAAJBAKAD/BQPkuaGDYIBAQACQC2QA/wUD6aOOg2CAC0AAkEl2g2CASUAAkEtYlkCAS0AA/y8ATVRyawAAAMUA/wMFUGlhbm8AwQAAkT9IAJFCSACRRkgAkQlQALELFINggT9AAIFCQIsggUZAAJFgSACRY0gAkWdIAJEbUINggQlAAIFgQACBY0AAgWdAiyCBG0AAkWtIAJFvSACRckgAkR1QhVCBa0CFUIFvQACBckAAsQtuiyCRbEgAkXBIAJFzSACRHFCDYIEdQACBbECDYIFwQIdAgXNAAJE8SACRQEgAkUNIAJEnUINggRxAAIFDQINggTxAAIFAQIsggSdAAP8vAE1UcmsAAAA/AP8DBEJhc3MAwiAAkhNOh0CCE0CHQJJuQodAgm5Ah0CSGEWWQIIYQACSZVKHQIJlQIdAkiBDjwCCIEAA/y8ATVRyawAAAJcA/wMEVHJpbwDDAADEAADFAACTSEYAlD5Gh0CDSEAAlSVGh0CEPkAAhSVAAJNKRgCUPUaHQINKQACVLUaHQIQ9QACFLUAAk0lGAJQ4Rosgg0lAAJUtRosghDhAAIUtQACTTEYAlEJGh0CDTEAAlTFGh0CEQkAAhTFAAJNQRgCUOUaHQINQQACVMkaHQIQ5QACFMkAA/y8A'
    _m234 = os.path.join(tmp, "seed59351.mid")
    open(_m234, "wb").write(base64.b64decode(_b64_234))
    _rc234, _o234, _ = run(exe, _m234, "--verify")
    check(_rc234 == 0 and "输出自检通过" in _o234,
          "seed 59351 自检通过（#164）")
    _x234 = os.path.join(tmp, "seed59351.xml")
    _s234 = os.path.join(tmp, "seed59351.svg")
    _rc234b, _, _ = run(exe, _m234, "--musicxml", _x234, "--svg", _s234)
    check(_rc234b == 0, "seed 59351 导出 XML/SVG 成功（#164）")
    if _rc234b == 0:
        from check_staff_svg import (compare_counts, system_top_errors,
                                     lyric_collision_errors, lyric_arc_errors)
        _xr234 = ET.parse(_x234).getroot()
        _sr234 = ET.parse(_s234).getroot()
        check(compare_counts(_xr234, _sr234) == [],
              "seed 59351 符头/休止/歌词等计数与位置一致（#164）")
        check(tie_position_errors(_xr234, _sr234) == [],
              "seed 59351 延音线位置一致（#164）")
        check(system_top_errors(_xr234, _sr234) == [],
              "seed 59351 系统顶墨迹与注记避让一致（#164）")
        check(artic_position_errors(_xr234, _sr234) == [],
              "seed 59351 accent 纵向距离按解析弧极值外推（#164）")
        check(artic_arc_errors(_sr234) == [],
              "seed 59351 演奏法记号与弧面零相交（#164）")
        check(lyric_collision_errors(_sr234) == [],
              "seed 59351 歌词不压符头/加线/符干/演奏法（#164）")
        check(lyric_arc_errors(_sr234) == [],
              "seed 59351 歌词与弧面零相交（#164）")
        _svg234 = open(_s234, encoding="utf-8").read()
        check('viewBox="0 0 1030 1733"' in _svg234,
              "seed 59351 画布高 1733（连梁翻向后预算不再多撑 2px，旧 1735）")

    if failures:
        ci_report.report_failures(failures, context={
            "ref": os.environ.get("GITHUB_REF", ""),
            "sha": os.environ.get("GITHUB_SHA", ""),
            "exe": exe,
            "fixtures": "%d 份 .mid" % len(
                [f for f in os.listdir(FIXTURES) if f.endswith(".mid")]),
        })
        return 1
    print("冒烟测试全部通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        text = traceback.format_exc()
        print(text, file=sys.stderr)
        ci_report.report_exception(text)
        sys.exit(1)
