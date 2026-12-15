#!/usr/bin/env python3
"""网页文件提示栏的「状态先推、后刷新」顺序守护（v1.173.0 起）。

背景：updateFileHints() 通过若干 WASM 导出读取转换开关的**全局状态**
（g_useMidiLyrics / g_usePentatonic / g_useDynamics / g_transpose）。这些
导出每次都从 wasm 全局读当前值，而不是从网页控件读。于是改变这些开关的
onchange 必须先把新值 set_* 推到 wasm，再调 updateFileHints() 刷新提示；
否则提示栏读的是上一次转换留下的旧值，与随后 convert() 渲染出的谱面
自相矛盾。历史上撞过的两次：

  * v1.171.0：关掉内置歌词后提示仍说「自带 N 个音节、选回自动才会用上」。
  * v1.173.0：改移调后宫音提示停留旧调（谱面「1=D」、提示仍「1=C」）。

本守护把这条顺序钉成静态规则：凡 onchange 里含 updateFileHints() 和某个
set_* 的，set_* 必须出现在 updateFileHints() 之前。并对七个已知受影响控件
逐一点名（含 v1.174.0 的软踏板强度），防止整段 set 调用被删掉导致规则空转。

v1.223.0 修两处「判据主体消失仍印通过」：

  * 旧版对「onchange 里有 set_* 但没有 updateFileHints()」是 `continue` 放行，
    理由是「该控件不刷提示就不受此规则约束」。但 `convert()` 本身**不**刷提示
    （实测 docs/index.html 的 convert() 体内没有 updateFileHints()），所以
    `wasmMod.set_x(1); convert();` 是**更严重**的缺陷：提示栏永远停在上一次
    的值。七个控件全部退化成这种写法时，0 个被检，照样印「全过」。
  * check_tempo_hint_format 只在「LRC 已按 tempo map」这句话存在时才判格式，
    句子被删掉后函数返回空表——判据的主体没了，仍印「全过」。

v1.174.0 补同一类问题的另一半：提示栏里的「歌词：已加载 N 行」与「LRC
已按 tempo map 对齐」由**歌词框内容**决定，不只有 wasm 全局态。贴歌词、
敲歌词、清空歌词三个入口只要改了 lyricsArea.value，就必须刷一次提示；
否则清空后仍宣称歌词在，与 CLI 不给 --lyrics 时两句话都不打印相反。

用法：
  python tests/check_html_hints.py                # 校验 docs/index.html
  python tests/check_html_hints.py --self-test    # 纯逻辑自测（内存样本）
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, "docs", "index.html")

# (控件锚点, 必须在其 onchange 内出现的 set 导出, 该开关影响的提示)
RULES = [
    ("useMidiBox.onchange", "_midi2jianpu_set_use_midi_lyrics", "内置歌词开关"),
    ("usePentBox.onchange", "_midi2jianpu_set_use_pentatonic", "五声开关"),
    ("useDynBox.onchange", "_midi2jianpu_set_use_dynamics", "力度表情开关"),
    ("keyChgBox.onchange", "_midi2jianpu_set_key_changes", "中途转调开关"),
    ("$('softPedal').onchange", "_midi2jianpu_set_soft_pedal_scale", "软踏板强度"),
    ("$('transpose').onchange", "_midi2jianpu_set_transpose", "移调下拉"),
    # v1.187 起 lyric_info 跟着量化走，量化开关也成了「会改提示」的开关：
    # 只 convert() 不刷提示，谱面 6 字而提示仍说挂上 5 字（v1.189.0）。
    ("quantBox.onchange", "_midi2jianpu_set_quantize", "时值量化开关"),
    # v1.287.0：弱起改变小节网格与 notatedSpanEnd，转调 / 变速 / 表情的
    # 提示计数都按它裁切——光重渲染不推状态，提示栏会按旧末小节报数。
    ("$('pickup').onchange", "_midi2jianpu_set_pickup", "弱起下拉"),
]

# 改了歌词文本、必须刷提示的入口。清空按钮曾只 convert()（v1.174.0 修）。
LYRIC_RULES = [
    ("lyricsArea.oninput", "敲歌词"),
    ("$('lyricsClear').onclick", "清空歌词按钮"),
    ("function applyLyricBytes", "拖入歌词文件"),
]

# 改变谱面的控件必须有 onchange 并触发 convert()。callWasm 每次渲染都会
# 重读控件值，所以只改了下拉、不重渲染的话，屏幕上的谱还是旧的，而随即
# 「复制简谱」「下载 MusicXML」却用新值——同一页面看到与拿到的是两份谱。
# v1.178.0 的弱起下拉正是漏了绑定（bars / transpose 等都有）。
RENDER_RULES = [
    ("trackBox.onchange", "轨道选择"),
    ("useMidiBox.onchange", "内置歌词开关"),
    ("usePentBox.onchange", "五声开关"),
    ("useDynBox.onchange", "力度表情开关"),
    ("quantBox.onchange", "时值量化开关"),
    ("keyChgBox.onchange", "中途转调开关"),
    ("$('softPedal').onchange", "软踏板强度"),
    ("$('transpose').onchange", "移调下拉"),
    ("$('bars').onchange", "每行小节数"),
    ("$('pickup').onchange", "弱起下拉"),
    ("$('key').onchange", "调性下拉"),
    ("$('gong').onchange", "宫音下拉"),
]


def onchange_body(src, anchor):
    """取某个 onchange 的函数体（从锚点到配对的 };），找不到返回 None。"""
    start = src.find(anchor)
    if start < 0:
        return None
    brace = src.find("{", start)
    if brace < 0:
        return None
    end = src.find("};", brace)
    return src[start:end + 2] if end > 0 else src[start:]


def function_body(src, anchor):
    """取锚点后第一个完整函数体（花括号配对，跳过字符串与行注释）。"""
    start = src.find(anchor)
    if start < 0:
        return None
    brace = src.find("{", start)
    if brace < 0:
        return None
    depth, i, quote, esc = 0, brace, None, False
    while i < len(src):
        c = src[i]
        if quote:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
        elif c in ("'", '"', "`"):
            quote = c
        elif c == "/" and i + 1 < len(src) and src[i + 1] == "/":
            nl = src.find("\n", i)
            i = len(src) if nl < 0 else nl - 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return src[brace:i + 1]
        i += 1
    return None


def check_lyric_entries(src):
    """改了歌词文本的入口必须刷提示，否则清空后文案残留。"""
    errs = []
    for anchor, label in LYRIC_RULES:
        body = function_body(src, anchor)
        if body is None:
            errs.append("缺少歌词入口 %s" % anchor)
        elif "updateFileHints()" not in body:
            errs.append("%s 改了歌词文本却不刷提示（%s 的文案会残留）"
                        % (anchor, label))
    return errs


def check_tempo_hint_format(src):
    """变速提示里的 LRC 说法必须经 WASM 判格式，不能只看歌词框非空。"""
    body = function_body(src, "function updateFileHints")
    if body is None:
        return ["缺少 updateFileHints() 函数"]
    # v1.223.0：这句话被整段删掉时旧版返回空表（判据主体消失 = 零样本）。提示栏
    # 不再说明「LRC 已按 tempo map 对齐」，用户就无从知道贴进来的 LRC 被对齐过；
    # 这条规则也就没有东西可判了——先报事实，由人决定是恢复提示还是删掉规则。
    if "LRC 已按 tempo map" not in body:
        return ["updateFileHints 里找不到「LRC 已按 tempo map」这句："
                "变速提示的格式判定没有主体可判，本规则空转"]
    if "_midi2jianpu_lyric_format" not in body:
        return ["网页变速提示只看歌词框非空就说 LRC tempo map，"
                "未经 WASM 判格式（贴 JSON 会说谎）"]
    return []


def check_convert_failure(src):
    """转换失败必须清掉旧谱并禁用复制/下载/播放按钮。"""
    body = function_body(src, "function convert")
    if body is None:
        return ["缺少 convert() 函数"]
    if "disabled = true" not in body or "$('score').innerHTML = ''" not in body:
        return ["convert() 失败分支没清旧谱 / 没禁用按钮（会复制或下载错误内容）"]
    return []


def check_render_controls(src):
    """改谱面的控件必须重渲染，否则屏幕上的谱与复制/导出的谱分叉。"""
    errs = []
    for anchor, label in RENDER_RULES:
        body = function_body(src, anchor)
        if body is None:
            errs.append("改变谱面的 %s 没有 onchange（页面谱面与复制/下载产物会分叉）"
                        % label)
        elif "convert()" not in body:
            errs.append("%s 改了却不重渲染（页面谱面与复制/下载产物会分叉）"
                        % label)
    return errs


def check_lyric_dropped_wording(src):
    """旧 wasm 兜底只有 dropped 计数、没有格式，不能把 JSON 说成「行」。"""
    if "' 行（时间戳超出谱面可解释范围）'" in src:
        return ["歌词 dropped 兜底不分格式说「N 行越界时间戳」，"
                "贴 JSON 用户被指去改不存在的时间戳（格式错误也会被当成越界）"]
    if "' 条（数值超出谱面时间轴范围，或歌词条目格式错误）'" not in src:
        return ["歌词 dropped 兜底没有用中性「条」并列出两种成因"]
    return []


def check_meta_source(src):
    """状态行的「1=X」只能从 .meta 区取，不能从整段 HTML 抓。"""
    body = function_body(src, "function convert")
    if body is None:
        return ["缺少 convert() 函数"]
    if "html.match(/1=[^｜<]*/)" in body:
        return ["状态行从整段 HTML 抓调号，文件名含 1= 时会把 <h1> 标题当调号"]
    if '<div class="meta">' not in body:
        return ["状态行调号没有限定在 .meta 区取"]
    return []


def check_track_label_shows_instrument(src):
    """轨道下拉框的标签必须同时有轨名与 GM 乐器名（与 CLI --list-tracks 同口径）。

    v1.187.0 之前写的是 `if (t.name) … else if (t.inst) …`，只要轨里有 0x03
    名字，track_list 给出的音色就被整条吞掉：sample.mid 的 "Pad" 轨实际是
    "Pad 2 (warm)"，"Vocal" 轨实际是钢琴，网页用户完全看不见。
    """
    body = function_body(src, "function fillTrackOptions")
    if body is None:
        return ["轨道下拉框缺少 fillTrackOptions()（乐器名无处显示）"]
    errs = []
    if "if (t.inst) label += ' · 乐器: ' + t.inst;" not in body:
        errs.append("轨道下拉框没有无条件显示「乐器: …」，轨名会吞掉 GM 乐器名")
    if "else if (t.inst)" in body:
        errs.append("轨道下拉框仍用 else if (t.inst)，轨名会吞掉 GM 乐器名")
    if "if (t.name)" not in body:
        errs.append("轨道下拉框不再显示轨名")
    return errs


def check_builtin_lyric_external_flag(src):
    """内置歌词提示必须知道「外部歌词在不在用」（v1.192.0 / v1.289.0）。

    `midi_lyric_info` 走全曲解析，能说出内置歌词在哪条轨；但只有第三个参数
    （外部歌词是否真的在用）能让它在「选中一条没词的轨」时改口。漏传时页面
    会说「把轨道选回「自动」才会用上」——自动模式仍优先外部歌词，照做只会
    换掉旋律轨，内置歌词还是不会生效。这个参数由网页从 `lyricsText` 现算，
    不能指望 wasm 里的旧全局（updateFileHints 常在新歌词落到 wasm 之前跑）。

    v1.289.0：只看歌词框非空还不够——贴了一段还没写对的文字时一个字都解析
    不出来，谱面与页眉仍用 MIDI 内置歌词，提示却会说「外部歌词优先，MIDI
    内置歌词已让位」。是否被采用必须过与渲染同入口的
    `_midi2jianpu_external_lyric_active`。
    """
    body = function_body(src, "function updateFileHints")
    if body is None:
        return ["缺少 updateFileHints() 函数"]
    m = re.search(r"_midi2jianpu_midi_lyric_info\(([^)]*)\)", body)
    if not m:
        return ["updateFileHints 没有调用 midi_lyric_info"]
    args = [a.strip() for a in m.group(1).split(",")]
    if len(args) < 3:
        return ["midi_lyric_info 没传「外部歌词在不在用」的第三个参数，"
                "选中没词的轨时会建议选回自动（外部歌词仍优先，建议是假的）"]
    errs = []
    if re.fullmatch(r"\d+", args[2]) or "lyricsText" not in body:
        errs.append("midi_lyric_info 的第三个参数不是从歌词框现算的，"
                    "会读到上一次转换留下的旧状态")
    if "_midi2jianpu_external_lyric_active" not in body:
        errs.append("外部歌词标志只看歌词框非空，没经 external_lyric_active "
                    "判是否真解析出歌词（贴无效歌词时提示说已让位、谱面仍用内置）")
    return errs


# 单点判据：每条守一件事，逐条点名。项数由这张表算，不手写常量。
SINGLE_CHECKS = [
    ("变速提示的 LRC 格式判定", check_tempo_hint_format),
    ("dropped 兜底文案", check_lyric_dropped_wording),
    ("转换失败收尾", check_convert_failure),
    ("状态行调号来源", check_meta_source),
    ("轨道标签显示乐器名", check_track_label_shows_instrument),
    ("内置歌词的外部歌词标志", check_builtin_lyric_external_flag),
]


def check(src):
    """返回错误信息列表；空列表表示全部通过。"""
    errs = []
    for anchor, setter, label in RULES:
        body = onchange_body(src, anchor)
        if body is None:
            errs.append("缺少控件 %s" % anchor)
            continue
        has_set = setter in body
        has_hint = "updateFileHints()" in body
        # v1.223.0：三种组合都要有结论，一条都不许默默放过。
        #   set + hint  → 只核顺序；
        #   只有 set    → 提示栏永远停在上一次的值（convert() 不刷提示）；
        #   只有 hint    → 用旧状态（v1.171/v1.173 的原形）；
        #   都没有      → 这条规则空转了，控件若已不影响提示就该从 RULES 删掉。
        if has_set and not has_hint:
            errs.append("%s 推了 %s 却没刷提示（%s 会停在旧值，convert() 不刷提示）"
                        % (anchor, setter, label))
            continue
        if not has_set and not has_hint:
            errs.append("%s 既不推 %s 也不刷提示（%s 的规则空转了，"
                        "若该开关已不影响提示就从 RULES 删掉）"
                        % (anchor, setter, label))
            continue
        if not has_set:
            errs.append("%s 的 onchange 刷了提示却没推 %s（%s 会用旧状态）"
                        % (anchor, setter, label))
            continue
        i_set = body.find(setter)
        i_hint = body.find("updateFileHints()")
        if i_set > i_hint:
            errs.append("%s 的 onchange 在 updateFileHints() 之后才推 %s（顺序颠倒，%s 用旧状态）"
                        % (anchor, setter, label))
    for _label, fn in SINGLE_CHECKS:
        errs += fn(src)
    return (errs + check_lyric_entries(src) + check_render_controls(src))


def self_test():
    """用内存样本验证检查器本身：正确顺序过，缺失/颠倒都要报。

    v1.223.0 起改为逐条 [PASS]/[FAIL] 并印出**实跑项数**（原来用 assert，
    失败只有 traceback、通过只印一句「十一类样本」，`check_doc_counts.py`
    数不出项数，只能把本脚本记成「未核」）。
    """
    fails = 0
    total = 0

    def expect(name, cond, extra=""):
        nonlocal fails, total
        total += 1
        if cond:
            print("  [PASS] " + name)
        else:
            print("  [FAIL] " + name + ("  " + extra if extra else ""))
            fails += 1

    def block(anchor, setter):
        return ("  %s = function () {\n"
                "    wasmMod.%s(1);\n"
                "    if (midiBytes) { updateFileHints(); convert(); }\n"
                "  };\n") % (anchor, setter)

    def lyric_block(anchor):
        if anchor.startswith("function "):
            return ("  %s(bytes, name) {\n"
                    "    lyricsArea.value = decodeLyricBytes(bytes);\n"
                    "    if (midiBytes && wasmReady) { updateFileHints(); convert(); }\n"
                    "  }\n") % anchor
        return ("  %s = function () {\n"
                "    lyricsArea.value = '';\n"
                "    if (midiBytes && wasmReady) { updateFileHints(); convert(); }\n"
                "  };\n") % anchor

    # 完整 5 控件 + 3 歌词入口的正确样本。
    parts = [block(a, s) for a, s, _ in RULES]
    parts += [lyric_block(a) for a, _ in LYRIC_RULES]
    parts.append(
        "function updateFileHints() {\n"
        "  var extActive = ($('lyricsText').value || '').trim() ? 1 : 0;\n"
        "  if (wasmMod._midi2jianpu_external_lyric_active) {\n"
        "    var el = $('lyricsText').value || '';\n"
        "    var en = wasmMod.lengthBytesUTF8(el) + 1;\n"
        "    var ep = wasmMod._malloc(en);\n"
        "    wasmMod.stringToUTF8(el, ep, en);\n"
        "    extActive = wasmMod._midi2jianpu_external_lyric_active(p, 1, ep) ? 1 : 0;\n"
        "    wasmMod._free(ep);\n"
        "  }\n"
        "  var li = wasmMod._midi2jianpu_midi_lyric_info(p, 1, extActive);\n"
        "  var f = wasmMod._midi2jianpu_lyric_format(lp);\n"
        "  if (f === 1) tmsg += '，LRC 已按 tempo map 分段对齐';\n"
        "  hints.push('歌词：已忽略 ' + drp +\n"
        "    ' 条（数值超出谱面时间轴范围，或歌词条目格式错误）');\n"
        "}\n")
    parts.append(
        "function fillTrackOptions(tracks) {\n"
        "  if (t.name) label += ' · ' + t.name;\n"
        "  if (t.inst) label += ' · 乐器: ' + t.inst;\n"
        "}\n")
    parts.append(
        "function convert() {\n"
        "  var fail = function (msg) {\n"
        "    $('score').innerHTML = '';\n"
        "    ['copyText'].forEach(function (id) { $(id).disabled = true; });\n"
        "  };\n"
        "  var metaDiv = html.match(/<div class=\"meta\">([\\s\\S]*?)<\\/div>/);\n"
        "  var m = metaDiv && metaDiv[1].match(/1=[^｜<]*/);\n"
        "  fail('错误');\n"
        "}\n")
    # RULES 六个块已带 convert()；其余渲染控件单独补绑定。
    for anchor, _ in RENDER_RULES:
        if any(anchor in b for b in parts):
            continue
        parts.append("  %s = function () {\n"
                     "    if (midiBytes) convert();\n"
                     "  };\n" % anchor)
    good = "\n".join(parts)
    expect("正确顺序样本全部通过", check(good) == [], "%s" % check(good))

    # 缺 set：歌词、移调两处删掉 set，应各报一条。
    missing = good.replace(
        "    wasmMod._midi2jianpu_set_use_midi_lyrics(1);\n", "") \
                  .replace(
        "    wasmMod._midi2jianpu_set_transpose(1);\n", "")
    got = check(missing)
    expect("缺 set 报两条（各自点名控件）", len(got) == 2, "%s" % got)

    # 顺序颠倒：把移调那块的 set 挪到 updateFileHints() 之后，应报一条。
    flipped = good.replace(
        "    wasmMod._midi2jianpu_set_transpose(1);\n"
        "    if (midiBytes) { updateFileHints(); convert(); }\n",
        "    if (midiBytes) { updateFileHints(); convert(); }\n"
        "    wasmMod._midi2jianpu_set_transpose(1);\n")
    got = check(flipped)
    expect("顺序颠倒被报出且点出「顺序颠倒」",
           len(got) == 1 and "顺序颠倒" in got[0], "%s" % got)

    # v1.223.0：只推 set 不刷提示——旧版 `continue` 放行，实测 7/7 全放过。
    no_hint = good.replace(
        "    wasmMod._midi2jianpu_set_use_dynamics(1);\n"
        "    if (midiBytes) { updateFileHints(); convert(); }\n",
        "    wasmMod._midi2jianpu_set_use_dynamics(1);\n"
        "    if (midiBytes) convert();\n")
    got = check(no_hint)
    expect("只推 set 不刷提示被报出（提示停在旧值）",
           len(got) == 1 and "停在旧值" in got[0], "%s" % got)

    # v1.223.0：既不推 set 也不刷提示——规则空转，必须点名而不是静默。
    idle = good.replace(
        "    wasmMod._midi2jianpu_set_soft_pedal_scale(1);\n"
        "    if (midiBytes) { updateFileHints(); convert(); }\n",
        "    if (midiBytes) convert();\n")
    got = check(idle)
    expect("既没 set 也没刷提示被报出（规则空转）",
           len(got) == 1 and "规则空转" in got[0], "%s" % got)

    # 清空按钮漏刷提示：应单独报一条，且点出「文案残留」。
    no_clear = good.replace(
        "  $('lyricsClear').onclick = function () {\n"
        "    lyricsArea.value = '';\n"
        "    if (midiBytes && wasmReady) { updateFileHints(); convert(); }\n",
        "  $('lyricsClear').onclick = function () {\n"
        "    lyricsArea.value = '';\n"
        "    if (midiBytes) convert();\n")
    got = check(no_clear)
    expect("清空歌词漏刷提示被报出（文案残留）",
           len(got) == 1 and "残留" in got[0], "%s" % got)

    # 变速提示整句消失：v1.223.0 起必须报「规则空转」，不许静默通过。
    gone = re.sub(r"[^\n]*LRC 已按 tempo map[^\n]*\n", "", good)
    got = check(gone)
    expect("变速提示整句被删时报「规则空转」",
           len(got) == 1 and "空转" in got[0], "%s" % got)

    # 变速提示删掉格式判定：应单独报一条，且点出「贴 JSON 会说谎」。
    no_format = good.replace(
        "  var f = wasmMod._midi2jianpu_lyric_format(lp);\n", "")
    got = check(no_format)
    expect("有 LRC 说法但不过 WASM 判格式被报出（贴 JSON 会说谎）",
           len(got) == 1 and "说谎" in got[0], "%s" % got)

    # 失败分支不收尾：应单独报一条，且点出「错误内容」。
    no_fail = good.replace("    $('score').innerHTML = '';\n", "")
    got = check(no_fail)
    expect("转换失败没收尾被报出（会拿到错误内容）",
           len(got) == 1 and "错误内容" in got[0], "%s" % got)

    # 弱起下拉只刷提示 / 不重渲染：RULES 顺序通过，RENDER 判据应单独报一条并
    # 点出「分叉」（v1.287.0 起弱起也进 RULES，不再是裸 convert() 块）。
    pickup_block = ("  $('pickup').onchange = function () {\n"
                    "    wasmMod._midi2jianpu_set_pickup(1);\n"
                    "    if (midiBytes) { updateFileHints(); convert(); }\n"
                    "  };\n")
    assert pickup_block in good
    got = check(good.replace(pickup_block,
                             "  $('pickup').onchange = function () {\n"
                             "    wasmMod._midi2jianpu_set_pickup(1);\n"
                             "    if (midiBytes) updateFileHints();\n"
                             "  };\n"))
    expect("弱起下拉改了却不重渲染被报出（谱面与产物分叉）",
           len(got) == 1 and "分叉" in got[0], "%s" % got)

    # 状态行回到整段 HTML 抓调号：应单独报一条，且点出「标题」。
    good_meta = ("  var metaDiv = html.match(/<div class=\"meta\">([\\s\\S]*?)<\\/div>/);\n"
                 "  var m = metaDiv && metaDiv[1].match(/1=[^｜<]*/);\n")
    assert good_meta in good
    got = check(good.replace(good_meta, "  var m = html.match(/1=[^｜<]*/);\n"))
    expect("调号从整段 HTML 抓被报出（会把标题当调号）",
           len(got) == 1 and "标题" in got[0], "%s" % got)

    # 歌词 dropped 兜底回到「行 + 越界时间戳」：应单独报一条，且点出「不存在」。
    good_drop = ("  hints.push('歌词：已忽略 ' + drp +\n"
                 "    ' 条（数值超出谱面时间轴范围，或歌词条目格式错误）');\n")
    assert good_drop in good
    got = check(good.replace(good_drop,
                             "  hints.push('歌词：已忽略 ' + drp +\n"
                             "    ' 行（时间戳超出谱面可解释范围）');\n"))
    expect("dropped 兜底说「行 + 越界时间戳」被报出（指向不存在的时间戳）",
           len(got) == 1 and "不存在" in got[0], "%s" % got)

    # 轨道标签漏掉乐器名：应报一条并点出「吞掉」；退回 else if 再报一条。
    good_label = "  if (t.inst) label += ' · 乐器: ' + t.inst;\n"
    assert good_label in good
    got = check(good.replace(good_label, ""))
    expect("轨道标签漏乐器名被报出（音色被吞掉）",
           len(got) == 1 and "吞掉" in got[0], "%s" % got)
    got = check(good.replace(good_label,
                             "  else if (t.inst) label += ' · ' + t.inst;\n"))
    expect("轨道标签退回 else if 报两条",
           len(got) == 2 and all("吞掉" in e for e in got), "%s" % got)

    # 内置歌词提示漏传「外部歌词在不在用」：应报一条并点出「假的」。
    good_ext = "  var li = wasmMod._midi2jianpu_midi_lyric_info(p, 1, extActive);\n"
    assert good_ext in good
    got = check(good.replace(good_ext,
                             "  var li = wasmMod._midi2jianpu_midi_lyric_info(p, 1);\n"))
    expect("漏传外部歌词标志被报出（建议是假的）",
           len(got) == 1 and "假的" in got[0], "%s" % got)
    got = check(good.replace(good_ext,
                             "  var li = wasmMod._midi2jianpu_midi_lyric_info(p, 1, 0);\n"))
    expect("第三参数不是现算被报出（会读旧状态）",
           len(got) == 1 and "旧状态" in got[0], "%s" % got)
    # v1.289.0：外部歌词标志退回「歌词框非空」——贴一段解析不出的词时提示栏
    # 说内置歌词已让位，而同页页眉与谱面仍在内置歌词。应单独报一条。
    got = check(good.replace("_midi2jianpu_external_lyric_active",
                             "_midi2jianpu_unused"))
    expect("外部歌词标志只看非空被报出（贴无效歌词时会说已让位）",
           len(got) == 1 and "已让位" in got[0], "%s" % got)

    print("自测 %d 项，失败 %d 项" % (total, fails))
    return 1 if fails else 0

    print("check_html_hints 自测通过（正确/缺 set/颠倒/漏刷/格式漏判/"
          "dropped 文案/失败态/漏绑渲染/调号来源/轨道乐器名/外部歌词标志 十一类样本）")
    return 0


def main():
    if "--self-test" in sys.argv:
        return self_test()
    with open(INDEX, encoding="utf-8") as f:
        errs = check(f.read())
    if errs:
        for e in errs:
            print("X", e)
        print("check_html_hints：%d 项失败" % len(errs))
        return 1
    rules = len(RULES)
    lyrics = len(LYRIC_RULES)
    renders = len(RENDER_RULES)
    singles = len(SINGLE_CHECKS)
    print("网页提示与渲染同源：%d 组规则全过"
          "（开关 %d / 歌词入口 %d / 渲染控件 %d / 单点 %d）"
          % (rules + lyrics + renders + singles, rules, lyrics, renders, singles))
    return 0


if __name__ == "__main__":
    sys.exit(main())
