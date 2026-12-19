#!/usr/bin/env python3
"""CLI 参数矩阵 × 全素材端到端不变量 + 移调正确性守护。

为什么单独立一道闸门：
    其余闸门都在**默认参数**下遍历素材：10 个全量守卫跑的是裸 `midi2jianpu F`，
    冒烟只对少数样例点开个别开关，fuzz 是字节级随机突变、从不组合 CLI 开关。
    于是「某个开关在某份素材上把 MusicXML 写坏 / 让 HTML 冒出裸 <script> /
    让移调把八度或调号算错」这类缺陷，默认参数路径跑不出来——v1.91.1 的
    MusicXML 控制字符缺陷正是这样溜过 fuzz 的（fuzz 只是碰巧突变到了轨名）。
    本闸门把「每个素材 × 一组开关」都跑一遍，锁死参数矩阵的端到端不变量：
        ① 退出码 ∈ {0,1,2,3,4}（合法退出码集合）；
        ② rc==0 且 --musicxml 时，MusicXML 必须能被 ElementTree 严格解析；
        ③ rc==0 且 --html 时，HTML 必须是合法 UTF-8；不开 --player 时整页无
           script，开了 --player 时必须有 script（v1.105.0 起 --player 进矩阵，
           全素材守这一最基础的播放器不变量）；
        ④ --track 0..N-1 与越界轨：rc ∈ {0,4}，rc==0 时 MusicXML 可解析；
        ⑤ 移调不变量：--transpose 0 与默认逐字节一致；--transpose 12 / 24 时
           每个音符的音名 / 升降不变、八度恰好 +1 / +2，且调号 <fifths> 一字不改。

用法：
    python tests/check_cli_matrix.py [--exe PATH]
        对全部 fixture 跑参数矩阵 / 轨扫描 / 移调不变量。
    python tests/check_cli_matrix.py --self-test
        纯逻辑自测，不调用可执行文件。

不依赖第三方库；失败返回非 0，可直接用于 CI。
"""
import glob
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

# 本矩阵路径上可能出现的退出码：0 成功 / 1 参数错 / 2 解析错 / 3 空谱 /
# 4 选定轨无音符。
#
# v1.265.0 起这一行**刻意不含 5**。原先它是「合法退出码集合」，读起来像产品
# 全集，实际只覆盖了本矩阵传的那套参数；产品还有第 5 个码（输出自检未通过），
# 只有传 --verify 才会出现，而本矩阵一项都不传。把 5 加进 VALID_RC 会让
# 「本矩阵绝不接受 rc=5」这条约束消失（矩阵里出现 5 就是异常：这趟根本没让
# 产品自检），所以两张表分开：VALID_RC 是本矩阵的合法集，PRODUCT_RC 是产品
# 全集，差集必须恰好等于 VERIFY_ONLY_RC（见 rc_table_errors()）。
VALID_RC = {0, 1, 2, 3, 4}

# 产品可能返回的全部退出码，逐个写成因。权威来源是 src/main.cpp 里
# `return <int>` 的字面量——product_return_codes() 静态扫出来对账，不靠手抄：
# 产品加了一个新出口而这里没登记，判据会点名（纸面对纸面，#55）。
RC_MEANING = {
    0: "成功",
    1: "参数错误（越界 / 非法值 / 矛盾开关）",
    2: "MIDI 读取或解析失败",
    3: "未提取到音符（空谱，或整份文件只有打击乐）",
    4: "选定的轨没有旋律音符",
    5: "输出自检未通过（只在 --verify 时出现，见 check_verify_buckets.py）",
    6: "SVG 五线谱生成失败（只在 --svg 时出现，MusicXML 结构无法解析）",
}
PRODUCT_RC = set(RC_MEANING)

# 本矩阵看不见、但产品合法会返回的码。差集判据要求「PRODUCT_RC - VALID_RC」
# **正好**等于这一组：多一个说明有新出口没人量，少一个说明登记的码已作废。
VERIFY_ONLY_RC = {5, 6}

MAIN_CPP = os.path.join(ROOT, "src", "main.cpp")

# 源文件里有低于 C0（MIDI 0~11）的音，MusicXML 表示不了（<octave> 下界 0），
# writer 会按整八度折回记谱（v1.204.0）。折过之后 +12 半音在 XML 上看不出
# 八度变化，移调不变量只能降级成「音级不变 + 八度仍在 0~9」。
#
# bend_octave.mid（v1.210.0）同理，成因不同：弯音偏移是**固定的半音数**，
# 叠加在移调之后的音高上（36-48 → 折回 0；+12 后 48-48 = 0；+24 后
# 60-48 = 12），所以折回点落在同一个八度里，+12/+24 在 XML 上看不出八度上升。
# 音级仍是 C，调号也不变——降级核验的正是这两条。
FOLDED_OCTAVE_FIXTURES = {"pitch0.mid", "bend_octave.mid"}

# 参数矩阵：覆盖解析期（--no-quantize / --no-dynamics / --no-key-changes）、
# 输出期（--bar-numbers / --transpose）与试听播放器（--player）各类开关。
# 不追求穷举，只要求「每一类开关都至少在全部素材上过一遍」——选 6 类最具
# 代表性的，既覆盖解析、输出、移调、播放器四条路径，又把 CI 步骤耗时压在
# 合理范围。v1.105.0 把 --player 纳入此矩阵：此前 --player 只在
# check_html_player 的 `--player × 少量开关` 组合里被守，而「所有素材 × 开
# 播放器」的 rc 合法性 + script 出现 / 缺失这一最基础的不变量从没有常驻守护。
FLAGSETS = [
    ["--no-quantize"],
    ["--no-dynamics"],
    ["--no-key-changes"],
    ["--bar-numbers"],
    ["--transpose", "2"],
    ["--player"],
]

# CLI 边界契约表（v1.97.0）：(附加参数, 期望 rc, 说明)。
# 起因：v1.96 只给 --transpose 补了边界契约，其余数值参数的边界散落在
# fuzz 的 HOSTILE_ARGS 里（且 --pickup / --soft-pedal-scale 根本没进矩阵），
# 而「--pickup N 与 --no-pickup」这类语义矛盾组合此前完全没有确定性守护。
# 这里把全部数值边界 + 矛盾组合收成一张表，逐条跑 CLI 锁死退出码。
# 期望 rc 可为 int 或集合（--track 0 在空轨素材上合法地返回 4）。
CLI_CONTRACTS = [
    # ---- 数值参数：语义越界即拒 rc=1 ----
    (["--bars", "0"], 1, "--bars 下界外"),
    (["--bars", "9"], 1, "--bars 上界外"),
    (["--pickup", "0"], 1, "--pickup 必须正数"),
    (["--pickup", "99"], 1, "--pickup 拍数过大（v1.214.0 起参数层就拒）"),
    # v1.214.0：96~99 这类值以前靠「不小于整小节」拒绝，1e19 却溢出成 0 后
    # 报出「弱起 0 拍不小于整小节 4 拍」。上界 64 与网页 set_pickup 同域，
    # 边界两侧各钉一条：64 过参数关仍栽在拍号关，65 在参数关就拒。
    (["--pickup", "64"], 1, "--pickup 上界内，仍顶满 4/4 小节"),
    (["--pickup", "65"], 1, "--pickup 恰好越上界"),
    (["--pickup", "1e19"], 1, "--pickup 巨大值（旧版溢出成「0 拍不小于 4 拍」）"),
    (["--soft-pedal-scale", "-1"], 1, "--soft-pedal-scale 下界外"),
    (["--soft-pedal-scale", "5"], 1, "--soft-pedal-scale 上界外"),
    (["--track", "-1"], 1, "--track 负数"),
    (["--transpose", "999"], 1, "--transpose 上界外"),
    (["--transpose", "-999"], 1, "--transpose 下界外"),
    (["--transpose", "61"], 1, "--transpose 恰好越上界"),
    (["--transpose", "-61"], 1, "--transpose 恰好越下界"),
    (["--key", "ZZ"], 1, "--key 非法调名"),
    # ---- 语义矛盾组合：明确拒绝 rc=1（v1.97.0） ----
    (["--pickup", "1", "--no-pickup"], 1, "--pickup 与 --no-pickup 冲突"),
    (["--no-pickup", "--pickup", "99"], 1, "冲突组合不得绕过越界校验"),
    (["--key", "C", "--gong", "D"], 1, "--key 与 --gong 冲突"),
    # v1.135.0：--no-soft-pedal 此前恒赢，用户给的系数无声消失（rc=0、零提示）
    (["--soft-pedal-scale", "0.5", "--no-soft-pedal"], 1,
     "--soft-pedal-scale 与 --no-soft-pedal 冲突"),
    (["--no-soft-pedal", "--soft-pedal-scale", "0"], 1,
     "软踏板冲突换顺序同样拒绝（不是 last-wins）"),
    # ---- 合法边界内：rc=0（--track 0 允许空轨的 4） ----
    (["--bars", "1"], 0, "--bars 下界内"),
    (["--bars", "8"], 0, "--bars 上界内"),
    (["--pickup", "1"], 0, "--pickup 合法"),
    (["--soft-pedal-scale", "0"], 0, "--soft-pedal-scale 下界内"),
    (["--soft-pedal-scale", "1"], 0, "--soft-pedal-scale 上界内"),
    (["--track", "0"], {0, 4}, "--track 首轨"),
    (["--transpose", "0"], 0, "--transpose 零移调"),
    (["--transpose", "24"], 0, "--transpose 两个八度"),
    (["--transpose", "60"], 0, "--transpose 恰好上界"),
    (["--transpose", "-60"], 0, "--transpose 恰好下界"),
    (["--key", "C"], 0, "--key 合法调名"),
    (["--no-pickup"], 0, "--no-pickup 单独使用"),
    (["--no-soft-pedal"], 0, "--no-soft-pedal 单独使用"),
    # ---- 同一带值选项重复给：明确拒绝 rc=1（v1.99.0） ----
    # 旧版清一色 last-wins：--html a --html b 只写 b、--key C --key D 把
    # 调性改成 D，全程 rc=0、零提示。{OUT} / {OUT2} / {LRC} 在
    # check_cli_contracts() 里换成临时目录下的真实路径。
    (["--key", "C", "--key", "D"], 1, "--key 重复给（旧版静默改成 D）"),
    (["--gong", "C", "--gong", "D"], 1, "--gong 重复给"),
    (["--bars", "2", "--bars", "3"], 1, "--bars 重复给"),
    (["--track", "0", "--track", "1"], 1, "--track 重复给"),
    (["--transpose", "2", "--transpose", "-2"], 1, "--transpose 重复给"),
    (["--pickup", "1", "--pickup", "2"], 1, "--pickup 重复给"),
    (["--soft-pedal-scale", "0.5", "--soft-pedal-scale", "0.7"], 1,
     "--soft-pedal-scale 重复给"),
    (["--html", "{OUT}", "--html", "{OUT2}"], 1,
     "--html 重复给（旧版只写后一个文件）"),
    (["--output", "{OUT}", "--output", "{OUT2}"], 1, "--output 重复给"),
    (["--musicxml", "{OUT}", "--musicxml", "{OUT2}"], 1, "--musicxml 重复给"),
    (["--lyrics", "{LRC}", "--lyrics", "{LRC}"], 1, "--lyrics 重复给"),
    # ---- 输出不得覆盖非 MIDI 源文件（v1.99.0） ----
    (["--lyrics", "{LRC}", "--html", "{LRC}"], 1,
     "HTML 覆盖 --lyrics 源文件（旧版把歌词盖成 HTML）"),
    (["--lyrics", "{LRC}", "--output", "{LRC}"], 1,
     "文本谱覆盖 --lyrics 源文件"),
    (["--lyrics", "{LRC}", "--musicxml", "{LRC}"], 1,
     "MusicXML 覆盖 --lyrics 源文件"),
    # ---- 合法对照：放行路径不能误伤 ----
    (["--lyrics", "{LRC}", "--html", "{OUT}"], 0, "--lyrics 正常加载"),
    (["--player", "--player"], 0, "开关类重复幂等"),
    (["--bars", "2", "--no-dynamics"], 0, "不同带值选项与开关共存"),
]

TRACKS_RE = re.compile(r"共\s*(\d+)\s*轨")


def default_exe():
    p = os.path.join(ROOT, "build", "midi2jianpu.exe")
    return p if os.path.exists(p) else os.path.join(ROOT, "build", "midi2jianpu")


def rc_ok(rc):
    """本矩阵的退出码判据：只接受 {0,1,2,3,4}，其余一律视为异常（崩溃 / 断言）。

    5 在这里是异常，不是「合法码漏了一个」：本矩阵从不传 --verify，产品没有
    任何理由在没被要求时跑自检。rc=5 出现在这一层，说明「自检」变成了默认
    行为——那是比退出码更大的一件事。
    """
    return rc in VALID_RC


def return_codes_in(text):
    """从一段源码文本里数 main() 的 `return <int>` 字面量（扫描器本体）。"""
    i = text.find("int main(")
    body = text[i:] if i >= 0 else ""
    return {int(m) for m in re.findall(r"\breturn\s+(\d+)\s*;", body)}


def product_return_codes(path=None):
    """静态扫 main() 里的 `return <int>` 字面量，得到产品可能返回的退出码全集。

    刻意不调产品、不 import 它：数的是**源码里写着的字面量**，与 RC_MEANING
    这张手抄表对账。产品加一个新出口而没人登记，这里就少一个码，判据点名；
    登记了一个产品根本不返回的码，也点名（双向）。
    """
    path = MAIN_CPP if path is None else path
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return return_codes_in(f.read())
    except OSError:
        return None


def rc_table_errors(product, matrix=None, known=None):
    """两张退出码表与产品源码三方对账（product 为 None 表示源码没读到）。"""
    matrix = VALID_RC if matrix is None else set(matrix)
    known = VERIFY_ONLY_RC if known is None else set(known)
    if product is None:
        return ["读不到 src/main.cpp，退出码登记表未核（不能当成通过）"]
    product = set(product)
    errs = []
    extra = product - matrix
    if extra != known:
        new = sorted(extra - known)
        gone = sorted(known - extra)
        if new:
            errs.append("产品会返回退出码 %s，但登记表的「本矩阵看不见的合法码」"
                        "里没有：先在 RC_MEANING 写成因，再说清它属于哪张表"
                        % new)
        if gone:
            errs.append("%s 登记为「本矩阵看不见的合法码」，但 src/main.cpp 已经"
                        "不返回它了：证明这一行该删" % gone)
    unimpl = sorted(matrix - product)
    if unimpl:
        errs.append("登记了产品根本不返回的码 %s：手抄表已过期" % unimpl)
    ndoc = sorted(product - set(RC_MEANING))
    if ndoc:
        errs.append("退出码 %s 没写成因：读者无法知道它意味着什么" % ndoc)
    return errs


def parse_notes(root):
    """从已解析的 MusicXML 根取音符为 (step, alter, octave) 序列，跳过休止。"""
    out = []
    for note in root.iter("note"):
        if note.find("rest") is not None:
            continue
        p = note.find("pitch")
        if p is None:
            continue
        step = p.findtext("step")
        alter = p.findtext("alter") or "0"
        octv = int(p.findtext("octave"))
        out.append((step, alter, octv))
    return out


def notes_from_xml(path):
    return parse_notes(ET.parse(path).getroot())


def fifths_from_xml(path):
    return [int(f.text) for f in ET.parse(path).getroot().iter("fifths")]


STEP_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
MIDI_MIN, MIDI_MAX = 0, 127


def midi_of(step, alter, octave):
    return (octave + 1) * 12 + STEP_PC[step] + int(float(alter))


def shift_octaves(notes, k):
    """把一串 (step, alter, octave) 整体升 k 个八度，用于和移调产物比对。

    越过 MIDI 0~127 的音按八度折回——这是 v1.127.0 的既定契约（「极端移调
    按八度折回，不再让越界音高流进下游」）。所以音高 127（G9）再升一个八度
    不是 G10，而是折回 G9：音级不变、八度不再增加。旧实现这里直接写 o+k，
    只要素材里有 127 就会把这条合法行为误报成「移调算错」；v1.149.0 的
    octave_extremes.mid 正是第一份碰到这条线的素材。
    """
    out = []
    for (s, a, o) in notes:
        oct2 = o + k
        m = midi_of(s, a, oct2)
        while m > MIDI_MAX:
            oct2 -= 1
            m -= 12
        while m < MIDI_MIN:
            oct2 += 1
            m += 12
        out.append((s, a, oct2))
    return sorted(out)


def compare_pitch_classes(base_notes, moved_notes):
    """弱化版：只核音名/升降的多重集不变，且八度都在 0~9。

    给「源文件里有低于 C0 的音」的素材用。MusicXML 的 <octave> 下界是 0
    （C0），MIDI 音高 0~11 在格式里表示不了，writer 按整八度折回记谱
    （v1.204.0）——折过之后再 +12 半音，XML 上的八度不再变化，所以这条
    素材没法核「八度 +k」，只能核音级。
    """
    if len(base_notes) != len(moved_notes):
        return "音符数不一致：base=%d moved=%d" % (len(base_notes), len(moved_notes))
    if sorted((s, int(float(a))) for s, a, _ in base_notes) != \
       sorted((s, int(float(a))) for s, a, _ in moved_notes):
        return "音级多重集被移调改动"
    for (s, a, o) in moved_notes:
        if not (0 <= o <= 9):
            return "八度 %r 越出 MusicXML 允许的 0~9" % (o,)
    return None


def compare_octave(base_notes, moved_notes, k):
    """校验 moved 恰好是 base 整体升 k 个八度（音名/升降不变、八度 +k）。

    返回 None 表示通过；否则返回第一处不一致的说明。用多重集合比较，避免
    大谱表 / 多声部下音符排序不同造成的假差异。
    """
    if len(base_notes) != len(moved_notes):
        return "音符数不一致：base=%d moved=%d" % (len(base_notes), len(moved_notes))
    want = shift_octaves(base_notes, k)
    got = sorted(moved_notes)
    if want != got:
        for a, b in zip(want, got):
            if a != b:
                return "期望 %r 实得 %r" % (a, b)
        return "多重集合不一致"
    return None


def track_count(exe, mid):
    r = subprocess.run([exe, mid, "--list-tracks"], capture_output=True, timeout=120)
    text = (r.stdout + r.stderr).decode("utf-8", "replace")
    m = TRACKS_RE.search(text)
    return int(m.group(1)) if m else None


def run(exe, args, timeout=120):
    try:
        return subprocess.run([exe] + args, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None


def bump(stats, key, n=1):
    if stats is not None:
        stats[key] = stats.get(key, 0) + n


def coverage_errors(stats):
    """通过前先回答「这次核到了多少样本」。

    v1.224.0：这份审计有五条各自合理的「放过」通道，合起来能把全部素材
    吃干净而仍印「均通过」——素材表为空、参数矩阵每一次都 rc!=0（只要求
    rc 在合法集合内）、`--list-tracks` 读不出轨数（轨扫描整段跳过）、
    基础 `--musicxml` 渲染失败（移调不变量整段跳过）、以及一次比较都没做。
    所以每条通道都要有实测计数，0 个样本一律报未核。
    """
    out = []
    if stats.get("fixtures", 0) <= 0:
        out.append("没有素材：CLI 参数矩阵本次未核")
    if stats.get("flag_ok", 0) <= 0:
        out.append("参数矩阵没有一次 rc=0 的运行：产物层判据（XML 良构 / HTML 编码 /"
                   " script 开关）本次未核")
    if stats.get("xml_parsed", 0) <= 0:
        out.append("没有解析过任何一份 MusicXML：良构性判据本次未核")
    if stats.get("track_probes", 0) <= 0:
        out.append("轨扫描一条探针都没跑（--list-tracks 读不出轨数）：本次未核")
    if stats.get("transpose_pairs", 0) <= 0:
        out.append("移调不变量一次都没比对（基础渲染没成功）：本次未核")
    if stats.get("byte_eq", 0) <= 0:
        out.append("--transpose 0 的逐字节一致性一次都没比过：本次未核")
    return out


def check_cli_contracts(exe, stats=None):
    """逐条跑 CLI_CONTRACTS，锁死全部数值参数边界与矛盾组合的退出码。

    v1.96 只有 --transpose 一张边界契约；v1.97 推广成表驱动，把
    --bars / --pickup / --soft-pedal-scale / --track / --key 的边界，
    以及 --pickup+--no-pickup、--key+--gong 这类语义冲突一并守死；
    v1.99 再补「同一带值选项重复给」与「输出覆盖 --lyrics 源文件」两组。
    固定用 4/4 的 html_meta_inject.mid，避免拍号差异让 --pickup 用例飘。
    {OUT} / {OUT2} / {LRC} 换成临时目录下的真实路径；每条用例前都重写
    LRC，免得「覆盖源文件」用例把后面用例的歌词文件弄脏。
    """
    f = os.path.join(FIX, "html_meta_inject.mid")
    if not os.path.exists(f):
        mids = sorted(glob.glob(os.path.join(FIX, "*.mid")))
        if not mids:
            return ["CLI 边界契约：找不到任何 fixture"]
        f = mids[0]
    errs = []
    lrc_text = "[00:00.00]你好\n[00:01.00]世界\n"
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "o.out")
        out2 = os.path.join(td, "o2.out")
        lrc = os.path.join(td, "words.lrc")
        slots = {"{OUT}": out, "{OUT2}": out2, "{LRC}": lrc}
        for args, want, desc in CLI_CONTRACTS:
            with open(lrc, "w", encoding="utf-8") as fh:
                fh.write(lrc_text)
            real = [slots.get(x, x) for x in args]
            wants = {want} if isinstance(want, int) else set(want)
            bump(stats, "contracts")
            r = run(exe, [f] + real)
            if r is None:
                errs.append("%s（%s）: 超时" % (desc, " ".join(real)))
                continue
            if r.returncode not in wants:
                errs.append("%s（%s）: 期望 rc∈%s 实得 rc=%d"
                            % (desc, " ".join(real), sorted(wants), r.returncode))
    return errs


def check_one(exe, mid, td, stats=None):
    """对单个素材做参数矩阵 / 轨扫描 / 移调不变量，返回问题列表。"""
    name = os.path.basename(mid)
    errs = []

    xml_p = os.path.join(td, "o.xml")
    html_p = os.path.join(td, "o.html")
    txt_p = os.path.join(td, "o.txt")

    # ---- ① 参数矩阵：一次调用同时产出 txt+html+xml，逐项校验 ----
    for flags in FLAGSETS:
        tag = " ".join(flags)
        bump(stats, "flag_runs")
        r = run(exe, [mid] + flags +
                ["--output", txt_p, "--html", html_p, "--musicxml", xml_p])
        if r is None:
            errs.append("%s [%s]: 超时" % (name, tag))
            continue
        if not rc_ok(r.returncode):
            errs.append("%s [%s]: 非法退出码 %d" % (name, tag, r.returncode))
            continue
        if r.returncode != 0:
            # rc 在合法集合内却不是 0：对一份合规素材，这本身就是「产物没生成」，
            # 若只是 continue，产物层的三条判据会静默跳过而整轮仍印通过。
            errs.append("%s [%s]: 合规素材却返回 rc=%d（产物未生成，判据无从核起）"
                        % (name, tag, r.returncode))
            continue
        bump(stats, "flag_ok")
        try:
            ET.parse(xml_p)
            bump(stats, "xml_parsed")
        except ET.ParseError as e:
            errs.append("%s [%s]: MusicXML 非良构 —— %s" % (name, tag, e))
        blob = open(html_p, "rb").read()
        try:
            html = blob.decode("utf-8")
        except UnicodeDecodeError as e:
            errs.append("%s [%s]: HTML 非 UTF-8 —— %s" % (name, tag, e))
            html = None
        if html is not None:
            bump(stats, "html_checked")
            if "<script" in html and "--player" not in flags:
                errs.append("%s [%s]: 未开 --player 却出现 <script>" % (name, tag))
        if "--player" in flags:
            bump(stats, "player_runs")
            if html is None or "<script" not in html:
                errs.append("%s [%s]: 开了 --player 却缺少 <script>" % (name, tag))

    # ---- ④ 轨扫描：全部在轨 + 一个越界轨；多轨素材再加一个远越界 ----
    n = track_count(exe, mid)
    if n is None:
        # `--list-tracks` 的措辞一变，TRACKS_RE 就匹配不到，整段轨扫描会
        # 一条探针都不跑而仍印「轨扫描…均通过」（v1.224.0）。
        errs.append("%s: --list-tracks 里读不出轨数（轨扫描整段无法进行，不是通过）"
                    % name)
    else:
        probes = list(range(n)) + [n]
        if n >= 2:
            probes.append(n + 7)
        for t in probes:
            bump(stats, "track_probes")
            r = run(exe, [mid, "--track", str(t), "--musicxml", xml_p])
            if r is None:
                errs.append("%s --track %d: 超时" % (name, t))
                continue
            if r.returncode not in (0, 4):
                errs.append("%s --track %d: 退出码 %d（应 0/4）"
                            % (name, t, r.returncode))
                continue
            if r.returncode == 0:
                bump(stats, "track_xml")
                try:
                    ET.parse(xml_p)
                except ET.ParseError as e:
                    errs.append("%s --track %d: XML 非良构 —— %s" % (name, t, e))

    # ---- ⑤ 移调不变量 ----
    base = os.path.join(td, "base.xml")
    r = run(exe, [mid, "--musicxml", base])
    if r is None:
        errs.append("%s: 基础 --musicxml 渲染超时（移调不变量整段无法进行）" % name)
    elif r.returncode != 0:
        errs.append("%s: 基础 --musicxml 渲染 rc=%d（移调不变量整段无法进行）"
                    % (name, r.returncode))
    else:
        bump(stats, "transpose_base")
        base_notes = notes_from_xml(base)
        base_fifths = fifths_from_xml(base)

        # --transpose 0 必须与默认逐字节一致（解析层 semitones==0 直接 return）
        z = os.path.join(td, "z.xml")
        rz = run(exe, [mid, "--transpose", "0", "--musicxml", z])
        if rz is not None and rz.returncode == 0:
            bump(stats, "byte_eq")
            if open(base, "rb").read() != open(z, "rb").read():
                errs.append("%s --transpose 0: 与默认输出不逐字节一致" % name)
        else:
            errs.append("%s --transpose 0: 没有产出可比对的 MusicXML（本次未核）"
                        % name)

        # --transpose 12 / 24：八度 +1 / +2，音名/升降与调号不变
        for k in (1, 2):
            up = os.path.join(td, "up%d.xml" % k)
            ru = run(exe, [mid, "--transpose", str(12 * k), "--musicxml", up])
            if ru is None or ru.returncode != 0:
                errs.append("%s --transpose %d: 退出码异常" % (name, 12 * k))
                continue
            bump(stats, "transpose_pairs")
            if name in FOLDED_OCTAVE_FIXTURES:
                diff = compare_pitch_classes(base_notes, notes_from_xml(up))
            else:
                diff = compare_octave(base_notes, notes_from_xml(up), k)
            if diff:
                errs.append("%s --transpose %d: %s" % (name, 12 * k, diff))
            if fifths_from_xml(up) != base_fifths:
                errs.append("%s --transpose %d: 调号 <fifths> 被改动（%r -> %r）"
                            % (name, 12 * k, base_fifths, fifths_from_xml(up)))
    return errs


def audit_fixtures(exe, stats=None):
    errs = []
    for p in sorted(glob.glob(os.path.join(FIX, "*.mid"))):
        bump(stats, "fixtures")
        with tempfile.TemporaryDirectory() as td:
            errs.extend(check_one(exe, p, td, stats))
    return errs


def self_test():
    n = 0
    failed = []

    def ck(cond, msg):
        nonlocal n
        n += 1
        if not cond:
            failed.append(msg)

    # 合法退出码判据
    for ok in (0, 1, 2, 3, 4):
        ck(rc_ok(ok), "rc=%d 应被接受" % ok)
    for bad in (5, -1, 139, 255):
        ck(not rc_ok(bad), "rc=%d 应被拒绝" % bad)

    # note 解析：跳过休止，取 step/alter/octave
    mini = ("<s><note><rest/></note>"
            "<note><pitch><step>C</step><alter>1</alter><octave>4</octave>"
            "</pitch></note>"
            "<note><pitch><step>E</step><octave>5</octave></pitch></note></s>")
    notes = parse_notes(ET.fromstring(mini))
    ck(notes == [("C", "1", 4), ("E", "0", 5)],
       "note 解析（跳休止 / 缺省 alter=0）: %r" % (notes,))

    # 八度整体平移
    ck(shift_octaves([("C", "0", 4)], 1) == [("C", "0", 5)], "shift_octaves +1")
    ck(shift_octaves([("C", "0", 4)], 2) == [("C", "0", 6)], "shift_octaves +2")

    # compare_octave：正例通过、负例报差异、排序无关
    base = [("C", "0", 4), ("E", "0", 4), ("G", "0", 4)]
    ck(compare_octave(base, [("C", "0", 5), ("E", "0", 5), ("G", "0", 5)], 1) is None,
       "compare_octave 正例应通过")
    ck(compare_octave(base, [("G", "0", 5), ("C", "0", 5), ("E", "0", 5)], 1) is None,
       "compare_octave 应与顺序无关")
    ck(compare_octave(base, [("C", "0", 5), ("E", "0", 5), ("G", "0", 6)], 1) is not None,
       "compare_octave 八度错应报差异")
    ck(compare_octave(base, [("C", "0", 5), ("D", "0", 5), ("G", "0", 5)], 1) is not None,
       "compare_octave 音名错应报差异")
    ck(compare_octave(base, [("C", "0", 5), ("E", "0", 5)], 1) is not None,
       "compare_octave 音符数不同应报差异")

    # 调号提取
    fx = ("<s><fifths>0</fifths><fifths>2</fifths><fifths>-1</fifths></s>")
    ck(fifths_from_xml_str(fx) == [0, 2, -1], "fifths 提取: %r" % (fifths_from_xml_str(fx),))

    # 轨数解析
    ck(TRACKS_RE.search("轨道列表 (format 1, 共 2 轨):").group(1) == "2", "轨数解析 2")
    ck(TRACKS_RE.search("共 12 轨") is not None, "轨数解析 12")
    ck(TRACKS_RE.search("没有轨数") is None, "无轨数时应返回 None")

    # CLI 边界契约表结构（v1.97.0）
    def wants_of(w):
        return {w} if isinstance(w, int) else set(w)

    ck(bool(CLI_CONTRACTS), "CLI 边界契约表非空")
    ck(all(f and f[0].startswith("--") for f in FLAGSETS),
       "参数矩阵每项都以 -- 开头")
    ck(any("--player" in f for f in FLAGSETS),
       "参数矩阵含 --player 项（全素材覆盖 --player）")
    ck(len(FLAGSETS) == len({tuple(f) for f in FLAGSETS}),
       "参数矩阵各项互不重复")
    ck(all(a and a[0].startswith("--") for a, w, d in CLI_CONTRACTS),
       "契约表每项参数都以 -- 开头")
    ck(all(wants_of(w) <= VALID_RC for a, w, d in CLI_CONTRACTS),
       "契约表期望退出码都在合法集合内")
    ck(any(wants_of(w) == {0} for a, w, d in CLI_CONTRACTS) and
       any(wants_of(w) == {1} for a, w, d in CLI_CONTRACTS),
       "契约表同时含放行与拒绝用例")
    covered = {x for a, w, d in CLI_CONTRACTS for x in a if x.startswith("--")}
    ck(all(o in covered for o in ("--bars", "--pickup", "--soft-pedal-scale",
                                  "--track", "--transpose", "--key",
                                  "--no-pickup", "--gong")),
       "契约表覆盖全部数值 / 弱起 / 调性参数")
    ck(any("--no-pickup" in a and "--pickup" in a
           for a, w, d in CLI_CONTRACTS),
       "契约表含 --pickup / --no-pickup 矛盾组合")
    ck(any("--soft-pedal-scale" in a and "--no-soft-pedal" in a
           for a, w, d in CLI_CONTRACTS),
       "契约表含 --soft-pedal-scale / --no-soft-pedal 矛盾组合")
    ck(any(a == ["--no-soft-pedal"] and wants_of(w) == {0}
           for a, w, d in CLI_CONTRACTS),
       "契约表含 --no-soft-pedal 单独放行用例")
    ck(any(a.count("--key") == 2 for a, w, d in CLI_CONTRACTS),
       "契约表含同一带值选项重复给用例")
    ck(any("--lyrics" in a and "{LRC}" in a and wants_of(w) == {1}
           for a, w, d in CLI_CONTRACTS),
       "契约表含输出覆盖 --lyrics 源文件用例")
    ck(all(x in ("{OUT}", "{OUT2}", "{LRC}")
           for a, w, d in CLI_CONTRACTS for x in a if x.startswith("{")),
       "契约表占位符只用已定义的三种")
    ck(any(wants_of(w) == {0} and a.count("--player") == 2
           for a, w, d in CLI_CONTRACTS),
       "契约表含开关重复幂等放行用例")

    # v1.224.0：五条「放过」通道各自的覆盖约束都要能证伪。
    # 齐全的统计：130 份素材 × 6 组开关 = 780 次全 rc=0，轨扫描与移调都有样本。
    full = {"fixtures": 130, "flag_runs": 780, "flag_ok": 780,
            "xml_parsed": 780, "html_checked": 780, "player_runs": 130,
            "track_probes": 458, "transpose_pairs": 260, "byte_eq": 130}
    ck(coverage_errors(full) == [],
       "五条通道都有样本时不报未核: %r" % (coverage_errors(full),))
    for key, needle in (("fixtures", "没有素材"),
                        ("flag_ok", "参数矩阵没有一次 rc=0"),
                        ("xml_parsed", "没有解析过任何一份 MusicXML"),
                        ("track_probes", "轨扫描一条探针都没跑"),
                        ("transpose_pairs", "移调不变量一次都没比对"),
                        ("byte_eq", "--transpose 0 的逐字节一致性")):
        bad = dict(full)
        bad[key] = 0
        ck(any(needle in e for e in coverage_errors(bad)),
           "%s=0 必须报未核: %r" % (key, coverage_errors(bad)))
    ck(len(coverage_errors({})) == 6,
       "空统计必须报满六条未核: %r" % (coverage_errors({}),))

    # v1.265.0：退出码表的三方对账（产品源码 / PRODUCT_RC / VALID_RC）。
    # 起因：`--verify` 失败返回 5，而这张表写着「合法退出码集合 0~4」，
    # fuzz_parse 的不变量也照抄了 0~4。谁把 --verify 加进矩阵，合法退出就会被
    # 报成崩溃；反过来，产品新加一个出口也无人量。
    ck(PRODUCT_RC == set(RC_MEANING),
       "PRODUCT_RC 与 RC_MEANING 一一对应（登记表就是成因表）")
    ck(PRODUCT_RC - VALID_RC == VERIFY_ONLY_RC,
       "产品全集减本矩阵合法集 = 只有 --verify 的 5: %r"
       % (sorted(PRODUCT_RC - VALID_RC),))
    ck(5 not in VALID_RC,
       "5 不许进本矩阵的合法集：本矩阵不传 --verify，出现 5 就是异常")
    real = product_return_codes()
    ck(real == PRODUCT_RC,
       "src/main.cpp 的 return 字面量集合 == 登记的产品全集: 实测 %r"
       % (sorted(real) if real else None,))
    ck(7 in return_codes_in("int main(int argc, char** argv) {"
                            " if (x) return 7; return 0; }"),
       "扫描器认得出没登记的野码 7（否则这条判据只是恒真）")
    ck(rc_table_errors({0, 1, 2, 3, 4, 5, 6, 7}) != [],
       "产品多出码 7 时必须报「新出口没人量」: %r"
       % (rc_table_errors({0, 1, 2, 3, 4, 5, 6, 7}),))
    ck(any("已经" in e and "不返回" in e for e in rc_table_errors({0, 1, 2, 3, 4, 5})),
       "产品不再返回 6 时必须报「登记项作废」: %r"
       % (rc_table_errors({0, 1, 2, 3, 4, 5}),))
    ck(rc_table_errors({0, 1, 2, 3, 4, 5, 6}) == [], "齐全时零错误")
    ck(rc_table_errors(None) != [], "源码读不到时不许当成通过")

    print("check_cli_matrix self-test: %d 项，%d 失败" % (n, len(failed)))
    for f in failed:
        print("  [FAIL]", f)
    return 0 if not failed else 1


def fifths_from_xml_str(s):
    return [int(f.text) for f in ET.fromstring(s).iter("fifths")]


def main():
    args = sys.argv[1:]
    if "--self-test" in args:
        return self_test()
    exe = default_exe()
    if "--exe" in args:
        exe = args[args.index("--exe") + 1]
    if not os.path.exists(exe):
        print("找不到 CLI：", exe)
        return 2
    st = {}
    errs = rc_table_errors(product_return_codes())
    errs.extend(audit_fixtures(exe, st))
    terrs = check_cli_contracts(exe, st)
    errs.extend(terrs)
    cov = coverage_errors(st)
    if errs or cov:
        print("CLI 参数矩阵校验失败：%d 处" % (len(errs) + len(cov)))
        for e in errs[:30]:
            print("  [FAIL]", e)
        for e in cov:
            print("  [FAIL]", e)
        return 1
    print("CLI 参数矩阵校验：%d 份素材 × %d 组开关 = %d 次（rc=0 且逐项核过 %d 次，"
          "MusicXML 良构 %d 份、HTML 编码 %d 份、--player %d 次）/ 轨扫描 %d 探针"
          "（其中可解析 %d 份）/ 移调不变量 %d 组（--transpose 0 逐字节 %d 次）"
          "/ 边界契约 %d 条全过"
          % (st["fixtures"], len(FLAGSETS), st["flag_runs"], st["flag_ok"],
             st["xml_parsed"], st["html_checked"], st["player_runs"],
             st["track_probes"], st["track_xml"], st["transpose_pairs"],
             st["byte_eq"], st["contracts"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
