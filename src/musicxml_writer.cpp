// musicxml_writer.cpp - MIDI 数据 -> MusicXML 3.1
//
// 输出目标是「MuseScore 打开就能用」，因此比纯文本输出严格得多：
//   - duration 必须是整数，且 divisions 取自源文件，不做二次换算
//   - 同时发声的音符要标 <chord/>，否则会被当成旋律音顺次排开
//   - 跨小节的音符必须切开，段间用 <tie> 连接，否则小节时长会溢出
//   - 三连音的 <type> 要写名义时值（乘 3/2），不能写实际时长
//   - 每个小节的总时长必须等于拍号规定值，不足要补休止符
//   - 休止符间隙拆成标准时值之和，<duration> 与 <type>/<dot/> 必须严格一致
#include "midi2jianpu/musicxml_writer.hpp"
#include "midi2jianpu/notation.hpp"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <map>
#include <set>
#include <sstream>
#include <vector>

namespace m2j {

// 歌词 / 轨名 / 乐器名是用户贴进来的任意文本，'&' 或 '<' 会直接把 XML 打坏；
// 此外 MIDI 文本事件里偶尔夹带 0x01–0x1F 的噪声控制字节（例如 0x03），
// XML 1.0 连字符引用都禁止它们出现在文本里，必须丢弃，否则整份 MusicXML
// 非良构、MuseScore 直接打不开。HTML 写入器容忍这些字节，但严格的 XML
// 解析器不容忍，所以这里是 MusicXML 专属的清理。
static std::string xmlEscape(const std::string& s) {
    std::string out;
    // XML 1.0 禁止 C0 控制字符，留着会让整份谱面无法解析。过滤口径收在
    // notation 的 dropControlChars()（HTML / 文本谱页眉共用同一份），
    // 免得三个输出层各写一套、某天只改了一处。
    for (unsigned char c : m2j::dropControlChars(s)) {
        if (c == '&') out += "&amp;";
        else if (c == '<') out += "&lt;";
        else if (c == '>') out += "&gt;";
        else if (c == '"') out += "&quot;";
        else if (c == '\'') out += "&apos;";
        else out += (char)c;
    }
    return out;
}

// 升号写法（调号不含降号时使用）
static const char* SHARP_STEP[12] = {
    "C", "C", "D", "D", "E", "F",
    "F", "G", "G", "A", "A", "B"
};
static const int SHARP_ALTER[12] = {
    0, 1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 0
};

// 降号写法（调号含降号时使用）
static const char* FLAT_STEP[12] = {
    "C", "D", "D", "E", "E", "F",
    "G", "G", "A", "A", "B", "B"
};
static const int FLAT_ALTER[12] = {
    0, -1, 0, -1, 0, 0, -1, 0, -1, 0, -1, 0
};

// 和弦符号 <harmony> 的 root-step / bass-step：把音级写成「音名 + 升降」。
// MusicXML 用 <root-step>C</root-step><root-alter>1</root-alter> 这种两段式，
// 而不是一个 "C#" 字符串；升降为 0 时 <*-alter> 可以省掉。
static void emitHarmonyStep(std::ostringstream& xml, const char* tag, int pc, bool flat) {
    const char* step = flat ? FLAT_STEP[pc] : SHARP_STEP[pc];
    const int alter = flat ? FLAT_ALTER[pc] : SHARP_ALTER[pc];
    xml << "<" << tag << "-step>" << step << "</" << tag << "-step>";
    if (alter != 0) xml << "<" << tag << "-alter>" << alter << "</" << tag << "-alter>";
}

// 和弦符号。此前和弦只活在文本谱和 HTML 里，导进 MuseScore 就全没了；
// 现在写 <harmony>，MuseScore / Finale 会在谱表上方显示和弦名。
// kind 用 MusicXML 标准值（语义），text 属性放我们的显示后缀——m7b5、7sus4
// 没有对应的标准 kind，靠 text 才能原样显示。转位写 <bass>。
//
// offsetDiv（v1.196.0）：<offset>，单位是 division，表示「从当前音乐位置再往后
// 挪多少」。整小节休止的小节里没有音符可以拿来插符号，和弦只能写在休止之前，
// 靠它落到自己真正的拍位上；不然一小节里第 3 拍换的和弦会被画到第一拍。
static void emitHarmonyXml(std::ostringstream& xml, const ChordMark& cm, bool flat,
                           long offsetDiv = 0) {
    if (cm.rootPc < 0) return;
    xml << "      <harmony><root>";
    emitHarmonyStep(xml, "root", cm.rootPc, flat);
    xml << "</root><kind";
    if (!cm.kindText.empty()) xml << " text=\"" << xmlEscape(cm.kindText) << "\"";
    xml << ">" << (cm.kind.empty() ? "major" : cm.kind) << "</kind>";
    if (cm.bassPc >= 0) {
        xml << "<bass>";
        emitHarmonyStep(xml, "bass", cm.bassPc, flat);
        xml << "</bass>";
    }
    if (offsetDiv > 0) xml << "<offset>" << offsetDiv << "</offset>";
    xml << "</harmony>\n";
}

// 拍数 -> MusicXML <type> + 是否附点
//
// 传入的必须是**名义时值**：三连音八分音符实际占 1/3 拍，但它的 <type>
// 应写 eighth（名义 0.5 拍）并配 <time-modification>。若直接把 0.333 传进来，
// 会落到 16th 上，MuseScore 里三连音就画错了。
static std::pair<std::string, bool> durTypeDot(double beats) {
    static const struct { double base; const char* type; } stds[] = {
        {4.0, "whole"}, {2.0, "half"}, {1.0, "quarter"},
        {0.5, "eighth"}, {0.25, "16th"}, {0.125, "32nd"}, {0.0625, "64th"}
    };
    // 先精确匹配（含附点），容差按比例收紧到 8%，
    // 原来 15% 会把 5 拍误判成附点全音符。
    for (auto& s : stds) {
        if (std::abs(beats - s.base) / s.base < 0.08) return {s.type, false};
        double dotted = s.base * 1.5;
        if (std::abs(beats - dotted) / dotted < 0.08) return {s.type, true};
    }
    // 兜底：取最接近的基础时值**或附点档**。
    //
    // 只比非附点基值会挑出更差的那个：`--no-quantize` 下 624 tick（1.3 拍）
    // 离附点四分（1.5）只差 0.2 拍，离四分（1.0）差 0.3 拍，旧实现却写
    // quarter。`<duration>` 永远是精确值，`<type>` 只决定符头画成什么样，
    // 能贴近一点就别让 MuseScore 画出明显更短的符头。
    double best = 1e9; std::string bestType = "quarter"; bool bestDot = false;
    for (auto& s : stds) {
        for (int dot = 0; dot < 2; ++dot) {
            const double v = dot ? s.base * 1.5 : s.base;
            const double d = std::abs(beats - v);
            if (d < best) { best = d; bestType = s.type; bestDot = (dot != 0); }
        }
    }
    return {bestType, bestDot};
}

// 休止符时值拆分：音符走 quantizeTiming() 吸附到标准档，休止符却是按两个
// 音头之间的原始 tick 间隙直接写出来的。durTypeDot() 的 8% 容差与「取最
// 接近基础时值」的兜底会把 1.75 拍写成二分休止、3.75 拍写成全休止 ——
// <duration> 精确但 <type> 只是近似值。MuseScore 按 type 画形状、按
// duration 推进游标，谱面就会把休止符画错。
// 这里把间隙贪心拆成若干标准时值（含附点）之和：每个 <note><rest/> 的
// duration 与 type/dot 严格一致，各段相加仍等于原间隙（拍数守恒）。
struct RestPart {
    long ticks = 0;
    const char* type = "quarter";
    bool dotted = false;
};

// units 以 64 分音符为单位：1 拍 = 16，whole = 64，附点全音符 = 96。
// 按 tick 长度从大到小排列，贪心才不会把 3 拍拆成「半 + 四分之一」。
static const struct { int units; const char* type; bool dotted; } kRestSteps[] = {
    {96, "whole", true},   {64, "whole", false},
    {48, "half", true},    {32, "half", false},
    {24, "quarter", true}, {16, "quarter", false},
    {12, "eighth", true},  {8, "eighth", false},
    {6, "16th", true},     {4, "16th", false},
    {3, "32nd", true},     {2, "32nd", false},
    {1, "64th", false},
};

// 返回空向量表示「这段间隙无法由标准时值精确拼出」，调用方保留旧兜底。
static std::vector<RestPart> splitRestDuration(long ticks, int division) {
    std::vector<RestPart> parts;
    if (ticks <= 0 || division <= 0) return parts;
    long long rem = ticks;
    while (rem > 0) {
        bool picked = false;
        for (const auto& step : kRestSteps) {
            const long long scaled = 1LL * division * step.units;
            if (scaled % 16 != 0) continue;   // 非整 tick 的档位跳过
            const long long len = scaled / 16;
            if (len > 0 && len <= rem) {
                parts.push_back({(long)len, step.type, step.dotted});
                rem -= len;
                picked = true;
                break;
            }
        }
        // 余下不足一个 64 分音符（或 division 让某档除不尽）：不擅自改时长，
        // 交回旧的单一休止符兜底。
        if (!picked) { parts.clear(); return parts; }
    }
    return parts;
}

// 一个待输出的音符片段。
// 跨小节的音符会被切成多段，段与段之间用 tie 连接——这是 MuseScore 正确
// 渲染延音的前提，也是小节时长不溢出的前提。
struct Segment {
    long start = 0;        // 绝对 tick
    long dur = 0;          // 本段持续 tick
    int bar = 0;           // 所属小节（从 0 计）
    int pitch = 0;
    int channel = 0;       // 演奏法按 (tick, channel) 查，不能只按 tick
    int voice = 0;         // 同轨复调的声部号（0 = 最高声部），业务逻辑仍按它分组
    int outVoice = 0;      // 写进 <voice> 的号：大谱表下同一声部跨两行谱时要另编号
    bool triplet = false;  // 属于三连音组，需要 <time-modification>
    bool tieStart = false; // 后面还有延续段 -> <tie type="start"/>
    bool tieEnd = false;   // 前面有被切开的段 -> <tie type="stop"/>
    bool grace = false;    // 倚音：<grace/> 不占时长，排在主音之前
    int staff = 1;         // 大谱表：1=高音谱表(上行谱), 2=低音谱表(下行谱)
};

// <octave> 的合法区间是 0~9（C0~C9），而 MIDI 音高从 0 起（C-1），中间隔着
// 整整一个八度。音高 0~11 在 <pitch> 里根本无法表示：旧写法直接吐
// <octave>-1</octave>，XSD 的 minInclusive=0 判非法，严格校验的导入器会
// 拒收整份文件（MuseScore 宽容，但不能指望每个导入器都宽容）。
// 处置与 v1.96 的移调折回同一条规则：按整八度折回、音级不变——让谱面高
// 八度记谱，也不交出一份非法 XML。弯音修正（见上面的 pitchBendOffset）
// 同样可能把音推到 0 以下，所以这里按实际 pitch 判，不假设输入合法。
static int xmlOctaveOf(int pitch, int* folded) {
    int pc = pitch % 12;
    if (pc < 0) pc += 12;
    int oct = (pitch - pc) / 12 - 1;
    if (oct < 0) {
        while (oct < 0) oct += 1;
        if (folded) ++*folded;
    }
    // 上界同样要折。v1.210.0 之前这里只挡了下界：弯音修正（RPN 弯音范围
    // 规范上限 48 半音）能把 C8 推到 156，<octave> 就写出 12，XSD 判整份
    // 文件非法。折回的那一步现在已经挪到 foldBendPitch()（音高分身就是合法
    // 值），这里只是最后一道防线：即便将来又有别的路径把越界音高送进来，
    // 也不许交出非法 XML。
    if (oct > 9) {
        while (oct > 9) oct -= 1;
        if (folded) ++*folded;
    }
    return oct;
}

std::string renderMusicXml(const MidiData& data, const KeyEstimate& key,
                           const std::vector<LyricLine>* lyricLines,
                           int* octaveFolded, int* bendFolded) {
    int foldedOctaves = 0;   // 低于 C0、被折回记谱的音数（函数末尾回填）
    // 已经写过 <grace/> 的 (音头 tick, 通道)。倚音在模型里就是按这个键记的
    // （`ExpressionMap::graceNotes_` 与 `notes_` 都是 {tick, channel}），声部
    // 是各写端事后再分的，模型分不出一颗倚音该挂在哪一条声部上。所以同一
    // 个键只写一次：写两次会凭空多一颗音，一次都不写就是静默丢音。
    std::set<std::pair<long, int>> graceWritten;
    std::ostringstream xml;
    xml << "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n";
    xml << "<score-partwise version=\"3.1\">\n";

    const int division = (data.division > 0) ? data.division : 480;

    // 按轨分组（弯音修正口径与文本谱 / HTML / 网页试听共用，v1.176.0）
    int bendFoldedLocal = 0;
    std::map<int, std::vector<NoteEvent>> byTrack;
    for (auto n : data.notes) {
        bool folded = false;
        long bs = 0, be = 0;
        bendWindow(n, &bs, &be);
        n.pitch = foldBendPitch(n.pitch,
                                pitchBendOffset(data, bs, be, n.channel),
                                &folded);
        if (folded) ++bendFoldedLocal;
        byTrack[n.track].push_back(n);
    }

    // 大谱表判定：键盘族乐器（钢琴/管风琴等）且音域跨度充分（≥40 半音，约
    // 三个八度以上）并同时跨中音 C 两侧时，应当排成上下两行谱（高音谱号 +
    // 低音谱号），而不是挤在一行高音谱号里满屏加线。MIDI 不携带「乐器是否用
    // 大谱表」的语义，只能靠乐器族 + 音域启发式判断；阈值刻意定得比仓库里所有
    // 测试素材都宽（最宽的键盘声部是 polyphony 的 38 半音），保证 76 份既有
    // 素材的 grand 恒为 false、输出字节零回归，只有真正宽的钢琴曲才会触发。
    auto isKeyboardProgram = [](int prg) {
        return (prg >= 0 && prg <= 7) || (prg >= 16 && prg <= 23);
    };
    auto isGrandStaffPart = [&](const std::vector<NoteEvent>& notes,
                               int track, long firstTick) -> bool {
        if (notes.empty()) return false;
        int mn = 200, mx = -200;
        for (const auto& n : notes) {
            if (n.pitch < mn) mn = n.pitch;
            if (n.pitch > mx) mx = n.pitch;
        }
        bool spans = (mn < 60) && (mx >= 60);          // 跨中音 C（C4=60）
        bool wide = (mx - mn) >= 40;                    // 跨度 ≥ 三个八度以上
        int dom = dominantChannel(notes);
        int prg = (dom >= 0) ? programAt(data, dom, firstTick) : -1;
        bool kb = isKeyboardProgram(prg);
        // 轨道名作为键盘乐器的补充线索（部分文件没写 0xC0 音色）
        auto it = data.trackNames.find(track);
        if (it != data.trackNames.end() && !it->second.empty()) {
            std::string low = it->second;
            for (char& c : low) c = (char)std::tolower((unsigned char)c);
            if (low.find("piano") != std::string::npos ||
                low.find("钢琴") != std::string::npos ||
                low.find("organ") != std::string::npos ||
                low.find("harpsi") != std::string::npos ||
                low.find("clav") != std::string::npos ||
                low.find("celesta") != std::string::npos ||
                low.find("key") != std::string::npos)
                kb = true;
        }
        return kb && spans && wide;
    };

    // part-list
    xml << "  <part-list>\n";
    int partIdx = 1;
    for (auto& [t, ns] : byTrack) {
        std::string name;
        auto it = data.trackNames.find(t);
        if (it != data.trackNames.end() && !it->second.empty())
            name = m2j::displayName(it->second);   // #134：与文本谱 / HTML / SVG 同源
        else name = "Part " + std::to_string(t + 1);
        // 声部乐器：取该声部第一个音符的通道与时刻，按时间轴查当时的
        // 0xC0 音色号；中途换乐器的曲子不会整首都标成最后一件乐器。
        int pch = ns.empty() ? -1 : ns.front().channel;
        long firstTick = 0;
        if (!ns.empty()) {
            firstTick = ns.front().startTicks;
            for (const auto& nn : ns)
                if (nn.startTicks < firstTick) firstTick = nn.startTicks;
        }
        std::string inst;
        const int prg = pch < 0 ? -1 : programAt(data, pch, firstTick);
        if (prg >= 0) inst = gmInstrumentName(prg);
        xml << "    <score-part id=\"P" << partIdx << "\">"
            << "<part-name>" << xmlEscape(name) << "</part-name>";
        if (!inst.empty()) {
            xml << "<score-instrument id=\"P" << partIdx << "-I" << partIdx << "\">"
                << "<instrument-name>" << xmlEscape(inst) << "</instrument-name>"
                << "</score-instrument>";
        }
        xml << "</score-part>\n";
        partIdx++;
    }
    xml << "  </part-list>\n";

    // 小节长度（tick）。拍号缺失或非法时回退到 4/4，
    // 否则后面所有除法都会炸。弱起曲目的整套换算走 BarGrid。
    const BarGrid grid = barGridOf(data);
    // 调号按小节查表：中途转调时 MuseScore 必须看到新的 <fifths>/<mode>，
    // 音符的升/降等音写法也跟着当前调走。
    const KeyMap keys(data, key);
    // 演奏表情与文本谱、HTML 共用同一份判定。MusicXML 此前完全没写力度，
    // 导进 MuseScore 后「网页上有 mf、谱上什么都没有」。
    const ExpressionMap expr(data);

    // 折叠后的速度记号，与文本谱、HTML 三端共用；谱头速度也取它的首项。
    // 旧实现读 data.tempo（排序后第一个有效点），同 tick 重复声明时绕过
    // 「后写覆盖」，MusicXML 谱头比另两端慢一倍（60 vs 120）。
    const std::vector<TempoMark> tempoMarks = tempoMarksOf(data);

    // 速度：MIDI 里 tempo 是「每四分音符的微秒数」。曲首速度必须与文本谱
    // 页眉、HTML 页眉同源，都取 tempoMarksOf 折叠后的第一个记号。
    double bpm = 120.0;
    if (!tempoMarks.empty() && tempoMarks[0].bpm > 0) bpm = tempoMarks[0].bpm;

    // 歌词只挂旋律轨。来源可能是 --lyrics 给的 LRC，也可能是 MIDI 自带的
    // 0x05 歌词；两者都走同一套 pickMelodyTrack（内置歌词还会给出人声轨证据）。
    const bool hasLyrics = lyricSourceOf(data, lyricLines) != LyricSource::None;
    const int mainTrack = hasLyrics ? pickMelodyTrack(data, lyricLines) : -1;

    // 和弦符号：和文本谱 / HTML 共用同一份 detectChords 结果。
    // 挂到旋律声部上方（标准 lead sheet 排法）；没有明确旋律声部时退化到
    // 第一个声部。按小节分桶，便于随音符位置插入 <harmony>。
    const std::vector<ChordMark> chordMarks = detectChords(data, key, lyricLines);
    const int chordTrack = pickMelodyTrack(data, lyricLines);
    std::map<int, std::vector<const ChordMark*>> chordsByBar;
    for (const auto& cm : chordMarks)
        chordsByBar[(int)grid.barIndex(cm.startTick)].push_back(&cm);

    // 速度：折叠成谱面记号（阶跃 / 渐快 / 渐慢），与文本谱、HTML 共用一份。
    //
    // 旧实现只在「某个 set_tempo 的 tick 正好等于小节线」时才写 <metronome>。
    // 渐慢在 MIDI 里是几十个自动化节点，几乎不可能落在小节线上，于是整段
    // rit. 在导出的谱里彻底消失，谱面只剩曲首那个速度。现在：
    //   阶跃 -> <metronome>♩=N
    //   渐变 -> <words>rit.</words>（一个文字记号），并在它落定的那一小节
    //           补一个 <metronome> 写终点速度 —— 这既是标准记法，
    //           也让 MuseScore 的播放跳到正确的速度，而不是一路 120 到曲终。
    // 速度记号按小节分桶。同一小节里的多个阶跃必须全部保留：旧实现用
    // map<bar, mark*> 只留最后一个，一小节内 120→90→60 会被吞成 60，
    // 播放时整小节都按 60 走。位置信息也不许丢：变速点很少正好落在小节线
    // 上（DAW 导出的 tempo map 常在第 3 拍），落点交给 <offset> 表达。
    std::map<int, std::vector<const TempoMark*>> stepAtBar;  // 阶跃记号（按 tick 升序）
    std::map<int, const TempoMark*> rampStartAtBar;  // 渐变起点
    std::map<int, const TempoMark*> rampEndAtBar;    // 渐变落定处
    for (size_t i = 0; i < tempoMarks.size(); i++) {
        const TempoMark& m = tempoMarks[i];
        const int b = (int)grid.barIndex(m.tick);
        if (m.kind == TempoMarkKind::Step) {
            // 曲首速度由 <attributes> 的 <metronome> 写过了，不要重复
            if (i == 0 && m.tick <= grid.barStart(0)) continue;
            stepAtBar[b].push_back(&m);
        } else {
            rampStartAtBar[b] = &m;
            const int eb = (int)grid.barIndex(m.endTick);
            if (rampEndAtBar.find(eb) == rampEndAtBar.end()) rampEndAtBar[eb] = &m;
        }
    }

    // 全曲最后一小节（0-based）：每个 part 的尾节都要补齐到这里。
    //
    // MusicXML 的 score-partwise 是一张矩形谱：各 <part> 的 <measure> 按
    // 「在自己 part 里的第几个」对齐，因此每个 part 的小节数必须相同。下面的
    // 渲染循环是「按片段推进」的——某条轨在倒数第三小节就没音了，它的 part
    // 就直接停在那儿。于是 sample.mid 的 Pad 只有 3 个小节、Vocal / Piano 有 4 个，
    // 导入后那条谱表在末尾凭空少一节，跟其它声部错位。
    //
    // 前导空小节、中间空小节本来就有补齐（理由写在下面 emitEmptyMeasure 处：
    // 「否则各声部的小节号与 MuseScore 的编号对不上」），唯独尾节漏了，属于
    // 同一件事没做完。这里先算出全曲末节，循环结束后按同一种空小节补满。
    long scoreLastBar = 0;
    for (auto& [t0, ns0] : byTrack)
        for (const auto& n0 : ns0) {
            const long endT = n0.startTicks + std::max<long>(n0.durationTicks, 1);
            scoreLastBar = std::max(scoreLastBar, grid.barIndex(endT > 0 ? endT - 1 : 0));
        }

    partIdx = 1;
    for (auto& [t, ns] : byTrack) {
        if (ns.empty()) { partIdx++; continue; }

        // 大谱表：键盘族乐器且音域够宽并跨中音 C 时，本声部排成上下两行谱。
        // 音色按「本声部最早一个音」的 tick 取，避免中途换音色的文件被误判。
        long firstTick = ns.front().startTicks;
        for (const auto& n : ns)
            if (n.startTicks < firstTick) firstTick = n.startTicks;
        const bool grand = isGrandStaffPart(ns, t, firstTick);

        const LyricAssignment lyrics = (t == mainTrack)
                                     ? resolveLyrics(data, lyricLines, t)
                                     : LyricAssignment();

        // CC11 / 力度档位 / 渐变楔形都按通道归属，而且一个 part 里可能有
        // 多个 <voice>（同轨复调、或旋律 + 低音伴奏）。旧实现整份 part 只取
        // 一个主导通道，副声部的 crescendo 与 p→ff 会被整条吞掉；下面按
        // voice 分组各算一次主导通道，口径仍由 dominantChannel() 统一。

        // 和弦符号只写一份：旋律声部优先，没有旋律声部时写进第一个 part。
        const bool writeChords = (chordTrack >= 0) ? (t == chordTrack) : (partIdx == 1);
        // 段落名同理，也跟旋律声部走（v1.270.0）：全局标记只写一份，但要写在
        // 读者看谱的那一行上——文本谱与 HTML 都是这么排的。
        const bool writeSections = (chordTrack >= 0) ? (t == chordTrack) : (partIdx == 1);
        std::vector<const ChordMark*> pendingChords;  // 当前小节待写的和弦（按 tick 升序）
        size_t pendingIdx = 0;
        // 把 tick <= uptoTick 的和弦写出来。MusicXML 的 <harmony> 与音符按文档
        // 顺序定位，所以必须插在「该 tick 之前已写到的位置」——写在小节开头会
        // 让后半小节换的和弦全挤到第一拍。
        auto flushChords = [&](long uptoTick) {
            if (!writeChords) return;
            while (pendingIdx < pendingChords.size() &&
                   pendingChords[pendingIdx]->startTick <= uptoTick) {
                const ChordMark& cm = *pendingChords[pendingIdx++];
                emitHarmonyXml(xml, cm, prefersFlats(keys.at(cm.startTick)));
            }
        };

        // ---- 1. 展开成片段：跨小节的音符在此切开 ----
        //
        // 先分声部：同轨两个声部（钢琴左右手写在同一个轨里）如果混在一起写，
        // 长音叠短音会被当成和弦塞进同一拍，<chord/> 的各个成员时值不同，
        // 小节总时值直接溢出（4/4 写成 8 拍），MuseScore 打不开。
        const std::vector<int> voiceOf = splitVoices(
            ns, 3, [&](const NoteEvent& n) { return expr.isGraceNote(n.startTicks, n.channel); });
        // 每个 <voice> 一套自己的通道 / 力度记忆：ns 按 splitVoices 的分组
        // 归位后，dominantChannel() 与文本谱 / HTML 的 PartView 口径一致。
        int voiceCount = 1;
        for (size_t i = 0; i < ns.size(); ++i) {
            const int v = (i < voiceOf.size()) ? voiceOf[i] : 0;
            if (v + 1 > voiceCount) voiceCount = v + 1;
        }
        std::vector<std::vector<NoteEvent>> voiceNotes(voiceCount);
        // 每个声部音符在 ns 里的原索引：三连音必须逐声部检测后再按这张表
        // 映射回 ns 序（后面 seg 循环用 ns 索引 i 查 triplets）。
        std::vector<std::vector<int>> voiceSlots(voiceCount);
        for (size_t i = 0; i < ns.size(); ++i) {
            const int v = (i < voiceOf.size()) ? voiceOf[i] : 0;
            voiceNotes[v].push_back(ns[i]);
            voiceSlots[v].push_back((int)i);
        }
        std::vector<int> voiceChannel(voiceCount, -1);
        for (int v = 0; v < voiceCount; ++v)
            voiceChannel[v] = dominantChannel(voiceNotes[v]);

        // 歌词挂在哪个 <voice>：每个音头归「该音头上最靠上的那一行」，与 HTML
        // 的 wordVoice 是同一张表。早先写死 voice == 0，同轨复调里副声部的字
        // 一个都不写（HTML 也只给声部 1 印），命令行却照报「挂上 N 字」。
        // 按音头归行之后字随音走；同一个音头两行都有音时只归最靠上的那行，
        // 一个字不会写成两份。
        std::map<long, int> wordVoice;
        if (t == mainTrack) {
            for (int v = 0; v < voiceCount; ++v)
                for (const auto& n : voiceNotes[v]) {
                    auto wit = wordVoice.find(n.startTicks);
                    if (wit == wordVoice.end() || v < wit->second)
                        wordVoice[n.startTicks] = v;
                }
        }
        auto ownsWord = [&](long tick, int voice) {
            if (lyrics.empty()) return false;
            auto wit = wordVoice.find(tick);
            return wit != wordVoice.end() && wit->second == voice;
        };
        // 每个 <voice> 归属哪个谱表：取该声部音符的多数音高侧（≥中音 C 在高音
        // 谱表 = 1，否则低音谱表 = 2）。大谱表下演奏记号要按此标 <staff>。
        std::vector<int> voiceStaff(voiceCount, 1);
        // v1.206：大谱表按音高把同一原始声部拆到上下两行谱，但 <voice> 号
        // 一直沿用 v+1。backup 回退后两行谱的时间线共用同一个号，导入器按
        // voice 组织音符时会把左右手并成一条声部（grand_staff / staff_switch
        // 的真实样本里同一小节里两条 staff 都写 <voice>1</voice>）。只给
        // 「确实同时落在两行谱」的声部的下行谱另分配未占用的号；单谱表、
        // 原本已逐声部分开的素材输出逐字节不变。
        std::vector<int> voiceOut2(voiceCount);
        for (int v = 0; v < voiceCount; ++v) voiceOut2[v] = v + 1;
        if (grand) {
            int nextVoice = voiceCount + 1;
            for (int v = 0; v < voiceCount; ++v) {
                int lo = 0, hi = 0;
                for (const auto& n : voiceNotes[v])
                    (n.pitch < 60 ? lo : hi)++;
                voiceStaff[v] = (lo >= hi) ? 2 : 1;
                if (lo > 0 && hi > 0) voiceOut2[v] = nextVoice++;
            }
        } else {
            for (int v = 0; v < voiceCount; ++v) {
                int lo = 0, hi = 0;
                for (const auto& n : voiceNotes[v])
                    (n.pitch < 60 ? lo : hi)++;
                voiceStaff[v] = (lo >= hi) ? 2 : 1;
            }
        }
        std::vector<std::string> lastDyn(voiceCount);
        // 一条楔形（crescendo / diminuendo → stop）的起止必须落同一谱表：
        // 以「起点音头所在谱表」为锚，stop 复用该 <staff>。起点与终点常跨小节，
        // 所以锚记在 emitDirections 之外（按 voice 记），stop 消费后清零。
        std::vector<int> wedgeAnchorStaff(voiceCount, -1);
        // 三连音必须逐声部检测：detectTriplets 靠「三音首尾相接」判组，
        // 同轨复调把另一声部的音头插进这组三音之间时，整轨 ns 上相邻三音
        // 不再相接，第一组就被漏标、写成附点十六分；文本谱与 HTML 都按
        // 逐声部 PartView 检测，所以只有 MusicXML 掉队。这里对齐同一口径：
        // 每个 voice 独立检测，再按 voiceSlots 映射回 ns 索引序。
        // 单声部素材的 voiceNotes[0] 与 ns 顺序一致，输出逐字节不变。
        std::vector<bool> triplets(ns.size(), false);
        for (int v = 0; v < voiceCount; ++v) {
            auto vt = detectTriplets(voiceNotes[v], division, &grid);
            for (size_t k = 0; k < vt.size() && k < voiceSlots[v].size(); ++k)
                if (vt[k]) triplets[voiceSlots[v][k]] = true;
        }
        std::vector<Segment> segs;
        segs.reserve(ns.size() * 2);

        for (size_t i = 0; i < ns.size(); i++) {
            const auto& n = ns[i];
            // 倚音（装饰音）：整颗跳过，改挂到紧随其后的主音上作为 <grace/>。
            // 否则它会自己占一格、还把主音往后推，整行节奏错位。
            if (expr.isGraceNote(n.startTicks, n.channel)) continue;

            long start = n.startTicks;
            long end = start + std::max<long>(n.durationTicks, 1);
            bool firstPart = true;

            while (start < end) {
                int bar = (int)grid.barIndex(start);
                long barEnd = grid.barEnd(bar);
                long segEnd = std::min(end, barEnd);
                // 小节内不切分的长音（12/4、16/4 整小节一个音）：原来的
                // 段可长达 12/16 拍，durTypeDot() 兜底写 whole（4 拍名义），
                // <duration>=5760 与 <type>whole</type> 语义冲突，MuseScore
                // 按 type 画成 4 拍、按 duration 走到 12 拍，谱面与校时都对不上。
                // 与 HTML 的延长线、文本谱的 '-' 同口径：按 whole（4 拍）切段，
                // 段间用 <tie> 连接——这正是跨小节长音已有的合法写法。
                // 4 拍及以下的段不受影响，既有素材逐字节零回归。
                const long maxSeg = 4L * division;
                if (maxSeg > 0 && segEnd - start > maxSeg) segEnd = start + maxSeg;
                // 时值表装不下的档位（1.25 / 1.75 / 2.5 / 3.5 拍）：<duration>
                // 写 600 tick 而 <type> 只能兜底写 quarter，MuseScore 按 type
                // 画形状、按 duration 走游标，谱面与校时对不上。这里按可记谱
                // 档位再切一刀，段间用 <tie> 连——与跨小节长音同一套合法写法，
                // 也与文本谱的 `1 -=`、HTML 的续列同口径。
                // 三连音例外：它的名义 1/3 拍在二分表里必然「不精确」，
                // 切了就把一个三连音拆成两个不属于三连音的音。
                if (!(i < triplets.size() && triplets[i])) {
                    const std::vector<long> parts = splitNotatableTicks(segEnd - start, division);
                    if (!parts.empty()) segEnd = start + parts[0];
                }
                // 防御：若换算出的小节末尾没有推进，直接吃到音符结束，避免死循环
                if (segEnd <= start) segEnd = end;

                Segment s;
                s.start = start;
                s.dur = segEnd - start;
                s.bar = bar;
                s.pitch = n.pitch;
                s.channel = n.channel;
                s.voice = (i < voiceOf.size()) ? voiceOf[i] : 0;
                // 大谱表：按音高分流到上下两行谱（中音 C 及以下进低音谱表）。
                s.staff = grand ? ((n.pitch < 60) ? 2 : 1) : 1;
                s.outVoice = (grand && s.staff == 2)
                           ? voiceOut2[s.voice] : s.voice + 1;
                s.triplet = (i < triplets.size()) ? triplets[i] : false;
                s.tieEnd = !firstPart;      // 前面被切过
                s.tieStart = (segEnd < end); // 后面还有
                segs.push_back(s);

                start = segEnd;
                firstPart = false;
            }
        }

        // ---- 2. 按 (小节, 谱表, 声部, 起始 tick) 稳定排序 ----
        // 谱表当成第二排序键：大谱表下上行谱(1)的所有音必须先于下行谱(2)，
        // 才能在小节内用一次 <backup> 退回小节开头再写另一个谱表；声部是第三
        // 键，保证同一声部在一个谱表里连续输出。
        std::stable_sort(segs.begin(), segs.end(), [](const Segment& a, const Segment& b) {
            if (a.bar != b.bar) return a.bar < b.bar;
            if (a.staff != b.staff) return a.staff < b.staff;
            if (a.voice != b.voice) return a.voice < b.voice;
            return a.start < b.start;
        });

        // ---- 3.5 连梁（beam）预计算 ----
        // MusicXML 用 <beam> 把 < 四分音符的连续音符连成梁；没有它时 MuseScore
        // 只能靠自动连梁，遇到跨拍的连音、混合时值、三连音就会连错。
        // 规则与 HTML 端减时线对齐：同一 (小节, 谱表, 声部) 内、时值 < 四分、
        // 首尾相接（中间无休止）、同三连音归属，且落在同一拍上（三连音例外，
        // 它本来就跨拍）的连续音符并成一组。单音不画梁。同拍和弦（多颗同
        // start 的音符）算一个事件。
        struct BeamInfo { int levels = 0; char state[5] = {0,0,0,0,0}; };
        std::vector<BeamInfo> beamOf(segs.size());
        // 4/5 是钩形梁：孤立短音符的次级梁画不成长梁，只能画一小段钩。
        // MusicXML 规范里 forward hook 从符干向右（组首，朝后一个音），
        // backward hook 向左（组尾，朝前一个音）。
        const char* kBeamWord[6] = {"", "begin", "continue", "end",
                                    "forward hook", "backward hook"};
        auto beamLevelOfType = [](const std::string& t) -> int {
            if (t == "eighth") return 1;
            if (t == "16th")   return 2;
            if (t == "32nd")   return 3;
            if (t == "64th")   return 4;
            return 0; // quarter/half/whole 不画梁
        };
        struct BeamEvent {
            long start = 0, end = 0, beat = 0;
            int bar = 0, staff = 0, voice = 0, trip = 0, level = 0;
            std::vector<int> segs;
        };
        std::vector<BeamEvent> bev;
        for (size_t i = 0; i < segs.size(); ) {
            size_t j = i;
            const long st = segs[i].start;
            while (j < segs.size() && segs[j].bar == segs[i].bar &&
                   segs[j].staff == segs[i].staff && segs[j].voice == segs[i].voice &&
                   segs[j].start == st) ++j;
            BeamEvent ev;
            ev.start = segs[i].start;
            ev.end   = segs[i].start + segs[i].dur;
            ev.bar   = segs[i].bar;  ev.staff = segs[i].staff;
            ev.voice = segs[i].voice;
            ev.trip  = segs[i].triplet ? 1 : 0;
            ev.level = beamLevelOfType(durTypeDot(
                segs[i].triplet ? (segs[i].dur / (double)division) * 1.5
                               : (segs[i].dur / (double)division)).first);
            // 梁组边长与 HTML 端同一口径，都走 TimeSignature::beamUnitTicks()：
            // 单拍子一拍、复拍子附点拍。既不把整小节连成一条跨强拍的长梁，
            // 也不会让 6/8 的每个八分各自成组（那样一条梁都画不出来）。
            const long beatLen = grid.sigForBar(ev.bar).beamUnitTicks(division);
            ev.beat = beatLen > 0 ? (ev.start - grid.barStart(ev.bar)) / beatLen : 0;
            for (size_t k = i; k < j; ++k) ev.segs.push_back((int)k);
            bev.push_back(ev);
            i = j;
        }
        auto flushBeamGroup = [&](std::vector<int>& grp) {
            if (grp.size() >= 2) {
                int maxL = 0;
                for (int ei : grp) maxL = std::max(maxL, bev[ei].level);
                for (int L = 1; L <= maxL; ++L) {
                    // 该层只连「连续的参与者」：中间夹着更短的音就断开，
                    // 否则次级梁会跨过它。断开后只剩一颗音时不能整条丢掉：
                    // 十六分音符少一层梁，在记谱软件里就显示成八分音符。
                    // 这种情况用钩形梁（hook）——组首向右画 forward hook，
                    // 其余位置向左画 backward hook，与 HTML 端按自身时值
                    // 画两条减时线表达的是同一件事。
                    size_t k = 0;
                    while (k < grp.size()) {
                        if (bev[grp[k]].level < L) { ++k; continue; }
                        size_t m = k;
                        while (m < grp.size() && bev[grp[m]].level >= L) ++m;
                        if (m - k >= 2) {
                            for (size_t u = k; u < m; ++u) {
                                const int w = (u == k) ? 1 : (u + 1 == m) ? 3 : 2;
                                for (int si : bev[grp[u]].segs)
                                    beamOf[si].state[L] = (char)w;
                            }
                        } else if (L >= 2) {
                            // 一级梁的参与者必然是整组（grp 里全是短音符），
                            // 所以孤立项只会出现在次级梁上。
                            const int w = (k == 0) ? 4 : 5;
                            for (int si : bev[grp[k]].segs)
                                beamOf[si].state[L] = (char)w;
                        }
                        k = m;
                    }
                }
            }
            grp.clear();
        };
        std::vector<int> beamGrp;
        int pb = -1, ps = -1, pv = -1, pt = -1;
        long pe = -1, pbeat = -1;
        bool prevBeamable = false;   // 上一个事件本身可连梁；长音会把梁截断
        for (size_t e = 0; e < bev.size(); ++e) {
            const BeamEvent& ev = bev[e];
            const bool sameCtx = (ev.bar == pb && ev.staff == ps && ev.voice == pv);
            const bool cont = prevBeamable && ev.level > 0 && sameCtx &&
                              ev.start == pe && ev.trip == pt &&
                              (ev.trip != 0 || ev.beat == pbeat);
            if (!cont) flushBeamGroup(beamGrp);   // 断点：先收上一组
            if (ev.level > 0) beamGrp.push_back((int)e);
            for (int si : ev.segs) beamOf[si].levels = ev.level;
            pb = ev.bar; ps = ev.staff; pv = ev.voice; pt = ev.trip;
            pe = ev.end; pbeat = ev.beat;
            prevBeamable = (ev.level > 0);
        }
        flushBeamGroup(beamGrp);

        // ---- 3. 谱号：音域偏低时用低音谱号，否则高音谱号 ----
        // 不判断的话钢琴左手会用高音谱号写，满屏加线。
        double pitchSum = 0;
        for (const auto& n : ns) pitchSum += n.pitch;
        double avgPitch = pitchSum / (double)ns.size();
        const bool bassClef = avgPitch < 58.0;  // 约 A#3 以下

        // ---- 4. 输出 ----
        xml << "  <part id=\"P" << partIdx << "\">\n";

        int curBar = -1;
        long writtenUpTo = 0;   // 当前小节内已写到的绝对 tick
        long lastSegStart = -1; // 识别同拍和弦
        long lastSegDur = -1;   // 和弦成员必须同拍且同值才是真和弦
        int curVoice = -1;      // 当前正在写的声部（0 基，业务口径）
        int curOutVoice = -1;   // 当前写进 <voice> 的号（大谱表下可能与 curVoice+1 不同）
        int curStaff = -1;      // 当前正在写的谱表（大谱表下 1=上行 2=下行）

        auto emitRest = [&](long from, long to, int outVoice) {
            if (to <= from) return;
            const long len = to - from;
            const std::vector<RestPart> parts = splitRestDuration(len, division);
            // 单段且精确时，输出与旧实现逐字节一致（durTypeDot 的精确匹配档）。
            // 无法精确拆分的极不规则 tick 也保留旧兜底，不动时间推进。
            if (parts.empty()) {
                // 这段间隙拼不出任何标准时值（例如 20 tick：最小的 64 分音符
                // 也要 30 tick）。旧版退回 durTypeDot() 的「最近档」，写出的
                // <type> 与 <duration> 说两套话——20 tick 标成 64 分音符；
                // MuseScore 按 type 画符号、按 duration 推进游标，谱面与校时
                // 当场打架。MusicXML 的 <type> 本来就是可选的：表达不了就
                // 不写，只留 duration 推进，时间轴仍然准确。
                xml << "      <note><rest/><duration>" << len
                    << "</duration><voice>" << outVoice << "</voice>";
                if (grand && curStaff >= 1) xml << "<staff>" << curStaff << "</staff>";
                xml << "</note>\n";
                return;
            }
            for (const auto& p : parts) {
                xml << "      <note><rest/><duration>" << p.ticks
                    << "</duration><voice>" << outVoice << "</voice><type>" << p.type << "</type>";
                if (p.dotted) xml << "<dot/>";
                // 大谱表：休止也要标到对应谱表，否则落到上行谱与音符错位。
                if (grand && curStaff >= 1) xml << "<staff>" << curStaff << "</staff>";
                xml << "</note>\n";
            }
        };

        // <attributes> 只能在第一个真正写出来的小节里出现一次。
        // 原来写死成 `bar == 0`，一旦乐曲开头有整拍休止（前几个小节由下面的
        // 空小节补齐逻辑生成），attributes 就整个丢失，divisions / 拍号 / 调号 /
        // 谱号全没了，导出的文件 MuseScore 打不开。
        // 中途变拍号时，在变化的那一小节再写一次只含 <time> 的 attributes：
        // 少写这一次，MuseScore 会把后半首也按曲首拍号解释，小节线全错。
        bool wroteAttrs = false;
        auto emitKeyXml = [&](const KeyEstimate& k) {
            xml << "        <key><fifths>" << keyFifths(k) << "</fifths>"
                << "<mode>" << (k.isMajor ? "major" : "minor") << "</mode></key>\n";
        };
        auto emitTimeXml = [&](const TimeSignature& sig) {
            xml << "        <time><beats>" << sig.numerator
                << "</beats><beat-type>" << (1 << sig.denomPow)
                << "</beat-type></time>\n";
        };
        auto emitAttributes = [&](int bar) {
            const bool meterChanged = grid.meterChangedAt(bar);
            const bool keyChanged = keys.keyChangedAtBar(bar, grid);
            const KeyEstimate k = keys.keyAtBar(bar, grid);
            const TimeSignature sig = grid.sigForBar(bar);
            if (!wroteAttrs) {
                wroteAttrs = true;
                xml << "      <attributes>\n"
                    // divisions 用文件自身的时值分辨率，保证 duration 全为整数
                    << "        <divisions>" << division << "</divisions>\n";
                emitKeyXml(k);
                emitTimeXml(sig);
                if (grand) {
                    // 大谱表：上行谱用高音谱号、下行谱用低音谱号，并声明两行谱。
                    xml << "        <staves>2</staves>\n"
                        << "        <clef number=\"1\"><sign>G</sign><line>2</line></clef>\n"
                        << "        <clef number=\"2\"><sign>F</sign><line>4</line></clef>\n";
                } else {
                    xml << "        <clef><sign>" << (bassClef ? "F" : "G") << "</sign><line>"
                        << (bassClef ? 4 : 2) << "</line></clef>\n";
                }
                xml << "      </attributes>\n";
                // 速度标记只写一遍，放在第一个声部
                if (partIdx == 1) {
                    xml << "      <direction placement=\"above\">\n"
                        << "        <direction-type><metronome>"
                        << "<beat-unit>quarter</beat-unit>"
                        << "<per-minute>" << (int)std::lround(bpm) << "</per-minute>"
                        << "</metronome></direction-type>"
                        << "<sound tempo=\"" << (int)std::lround(bpm) << "\"/>\n"
                        << "      </direction>\n";
                    // 民族调式在 MusicXML 里没有标准 <mode> 值，音高/调号仍按
                    // 宫音记为大调，把「G 徵调式」作为文字标记写在谱头，导入
                    // MuseScore 后能看见。label 由程序构造，不含 XML 特殊字符。
                    if (!key.scaleLabel.empty()) {
                        xml << "      <direction placement=\"above\">\n"
                            << "        <direction-type><words>"
                            << xmlEscape(key.scaleLabel)
                            << "</words></direction-type>\n"
                            << "      </direction>\n";
                    }
                }
            } else if (meterChanged || keyChanged) {
                // attributes 的子元素有固定顺序：<key> 必须排在 <time> 前面，
                // 否则某些记谱软件只认到第一个。两者同时变化时合进一个块。
                xml << "      <attributes>\n";
                if (keyChanged) emitKeyXml(k);
                if (meterChanged) emitTimeXml(sig);
                xml << "      </attributes>\n";
            }
        };

        // 大谱表下 <direction> 的 <staff> 必须跟着「这条记号实际影响的音符」
        // 走，不能用全曲多数侧。钢琴曲里同一声部常整小节移到另一行谱（左手
        // 独奏段、右手华彩段），若按全曲多数算，力度 / 渐变会印到完全没有
        // 音符的那一行谱上，真正发声的谱表反而看不到记号。下面按「本小节、
        // 本声部、该拍位之后最近的音头」取谱表；整小节都是休止时才用全曲
        // 多数侧兜底。segs 已按 (小节, 谱表, 声部, tick) 排好序，但同一声部
        // 两行谱的片段并不相邻，所以要取 start 最小的那个而不是第一个命中。
        auto staffAt = [&](int bar, int voice, long tick) -> int {
            if (!grand) return 1;
            const Segment* next = nullptr;   // tick 之后（含）最近的音头
            const Segment* last = nullptr;   // 本小节最后一个音头（兜底）
            for (const auto& s : segs) {
                if (s.bar != bar || s.voice != voice) continue;
                if (!last || s.start > last->start) last = &s;
                if (s.start >= tick && (!next || s.start < next->start)) next = &s;
            }
            if (next) return next->staff;
            if (last) return last->staff;
            return voiceStaff[voice];
        };

        // 本小节这个声部到底有没有**真音符**（segs 只装音符，休止不在里面）。
        //
        // v1.209：<direction> 上的 <voice>/<staff> 是「这条记号落在哪条时间线
        // 上」的声明。声部整小节没音时仍写上去，记号就挂到了一条不存在的时间
        // 线——`--pickup 2` 把 `xml_structure.mid` 的第 1 小节截成弱起后，左手
        // 的 mp 落在只有右手音符的弱起小节里，`<voice>2</voice><staff>2</staff>`
        // 指向空谱表，v1.207 才加的自检判据当场报红。这种小节里的记号按
        // 「整份 part 的记号」写（只留 direction-type 与 sound），既保住了
        // 力度记号本身，也不再凭空声明一个不存在的声部时间线。
        std::set<std::pair<int, int>> barVoiceNotes;
        for (const auto& s : segs) barVoiceNotes.insert({s.bar, s.voice});
        auto voiceHasNoteInBar = [&](int bar, int voice) -> bool {
            return barVoiceNotes.count({bar, voice}) > 0;
        };
        // #164：本小节该声部在该谱表上是否有真音符。大谱表下同一声部可以在
        // 小节之间换谱表（上一小节全在低音谱表、本小节全在高音谱表），楔形
        // stop 若仍复用上一小节的锚定 <staff>，那个 (voice, staff) 在本小节
        // 没有对应音符，变成一条空时间线（极端形状探针 8 个种子各 1 处自检红）。
        auto voiceHasNoteOnStaff = [&](int bar, int voice, int staff) -> bool {
            for (const auto& s : segs)
                if (s.bar == bar && s.voice == voice && s.staff == staff)
                    return true;
            return false;
        };

        // 速度记号（♩=N / rit. / accel.）与段落名原来整块长在
        // emitDirections 里，而 emitDirections 的第一句就是
        // `if (!expr.enabled()) return;`。于是 --no-dynamics 把整条速度轨
        // 一起抹掉：txt 与 HTML 一字节不变，MusicXML 却少掉 <metronome> /
        // <sound tempo>（midtempo.mid 4->1，tempo_ramp.mid 6->1 且
        // rit./accel. 全丢）。速度是回放速度，不是演奏记号——帮助文案列的
        // 是「力度/断音/滑音/段落」，从没提速度。少了它，任何 MusicXML
        // 播放器都按默认 120 一路到底，跟谱头印的速度自相矛盾。
        // 所以单独抽成这一支：表情开关只管表情，速度照写。段落名本就在
        // 文档划定的关闭范围内，expr 关掉后 inRange 返回空表，自然不再写。
        auto emitTempoDirections = [&](int bar, int ch) {
            const long bs = grid.barStart(bar), be = grid.barEnd(bar);
            // 速度记号：阶跃写 ♩=N；渐变写 rit. / accel.，并在它落定的
            // 小节补一个终点速度（初始速度已在 emitAttributes 写）。
            //
            // 变速点很少正好落在小节线上：DAW 导出的 tempo map 常在
            // 第 3 拍、渐慢的落定点也常在小节中途。旧实现一律写在小节
            // 开头，MuseScore 于是把整小节都按新速度播放，前半小节被
            // 提前变速。这里用 <offset>（单位 = divisions，即 tick）
            // 把落点写回小节内的真实位置；正好落在小节线时不写，既有
            // 素材输出逐字节不变。
            auto tempoOffset = [&](long tick, bool ownLine) -> std::string {
                const long off = tick - bs;
                // 落在小节线上时返回空串：两种旧排版（阶跃 / 渐变落定
                // 的 <sound> 紧贴 </direction-type>，rit. 起点的 <sound>
                // 另起一行）逐字节保留，既有素材输出才不会变。
                if (off <= 0) return ownLine ? "\n        " : std::string();
                return "\n        <offset>" + std::to_string(off)
                     + "</offset>\n        ";
            };
            if (auto it = rampStartAtBar.find(bar); it != rampStartAtBar.end()) {
                const TempoMark& m = *it->second;
                const char* word = (m.kind == TempoMarkKind::Ritardando)
                                 ? "rit." : "accel.";
                xml << "      <direction placement=\"above\">\n"
                    << "        <direction-type><words>" << word
                    << "</words></direction-type>"
                    << tempoOffset(m.tick, true)
                    << "<sound tempo=\"" << m.bpm << "\"/>\n"
                    << "      </direction>\n";
            }
            if (auto it = stepAtBar.find(bar); it != stepAtBar.end()) {
                // 同小节的多个阶跃各写一条，位置由各自的 <offset> 决定。
                for (const TempoMark* sm : it->second) {
                    xml << "      <direction placement=\"above\">\n"
                        << "        <direction-type><metronome>"
                        << "<beat-unit>quarter</beat-unit>"
                        << "<per-minute>" << sm->bpm << "</per-minute>"
                        << "</metronome></direction-type>"
                        << tempoOffset(sm->tick, false)
                        << "<sound tempo=\"" << sm->bpm << "\"/>\n"
                        << "      </direction>\n";
                }
            } else if (auto rit = rampEndAtBar.find(bar); rit != rampEndAtBar.end() &&
                       rampStartAtBar.find(bar) == rampStartAtBar.end()) {
                // 渐变落定：写终点速度，MuseScore 播放在这里跳到目标 BPM。
                // 与它同小节已有的阶跃记号不重复写（阶跃更权威）。
                const TempoMark& m = *rit->second;
                xml << "      <direction placement=\"above\">\n"
                    << "        <direction-type><metronome>"
                    << "<beat-unit>quarter</beat-unit>"
                    << "<per-minute>" << m.toBpm << "</per-minute>"
                    << "</metronome></direction-type>"
                    << tempoOffset(m.endTick, false)
                    << "<sound tempo=\"" << m.toBpm << "\"/>\n"
                    << "      </direction>\n";
            }
        };

        // 段落名（0x06）是整份谱的全局标记，只写一份，而且要写在**旋律声部**
        // 那一行——简谱读者是在旋律行上看「[副歌] 从这里开始」的，文本谱与
        // HTML 一直如此（文本谱把和弦表传成 nullptr 就走不到那一段，HTML 用
        // isMainTop 门控）。旧实现把段落名和速度一起塞进「partIdx == 1」的
        // 门里，旋律不在第一条轨时（DAW 导出常见：第 1 轨钢琴、第 2 轨人声）
        // 段落名就挂到伴奏股上了：`section_part.mid` 文本谱印在 `[Vocal]` 行、
        // HTML / MusicXML 却印在 `Pad` 行（v1.270.0）。
        // 没有明确旋律轨时退回第一个 part，与 writeChords 同一条兜底规则。
        auto emitSectionDirections = [&](int bar, int ch) {
            const long bs = grid.barStart(bar), be = grid.barEnd(bar);
            for (const auto& m : expr.inRange(bs, be, ch)) {
                if (m.section.empty()) continue;
                xml << "      <direction placement=\"above\">\n"
                    << "        <direction-type><words>"
                    << xmlEscape(m.section) << "</words></direction-type>\n"
                    << "      </direction>\n";
            }
        };

        // 演奏表情写进 <direction>：必须排在 <attributes> 之后、第一个
        // <note> 之前，MuseScore 才会把它显示在小节上方而不是吞掉。
        // 每个 <voice> 各按自己的主导通道写力度与楔形、各记一份 lastDyn：
        // 同轨复调里第二声部的 crescendo / p→ff 不再被第一声部吞掉。
        // MusicXML 4.0 的 <direction> 子元素顺序是 direction-type+ →
        // offset? → voice? → staff? → sound?，<voice> 只能插在 sound 之前。
        auto emitDirections = [&](int bar) {
            // --no-dynamics：表情与段落全免，速度必须照写（见上）。这里不能
            // 直接 return，否则又把速度轨一起吞掉——本轮修的正是这一处。
            if (!expr.enabled()) {
                if (partIdx == 1)
                    emitTempoDirections(bar, voiceChannel.empty() ? -1 : voiceChannel[0]);
                return;
            }
            const long bs = grid.barStart(bar), be = grid.barEnd(bar);
            const int vmax = (int)voiceChannel.size();
            for (int v = 0; v < vmax; ++v) {
                const int ch = voiceChannel[v];
                if (ch < 0) continue;
                // 单声部保持旧版逐字节输出；多声部才补 <voice> 归属，并让
                // 每个声部用独立的 wedge number，避免两条楔形抢 number="1"。
                // v1.207：<voice> 号必须跟记号落的那行谱上「音符实际用的号」
                // 一致。v1.206 给跨两行谱的声部下行谱另编了 voiceOut2[v]（上行
                // 谱仍是 v+1），若这里照写 v+1，力度/楔形会挂到上行谱那条空
                // 时间线上——导入器按 voice 组织音符时，记号与发声的音错开。
                // 单声部、没跨谱表的声部 voiceOut2[v] == v+1，输出逐字节不变。
                auto voiceForStaff = [&](int staff) -> int {
                    return (grand && staff == 2) ? voiceOut2[v] : (v + 1);
                };
                auto voiceTagForStaff = [&](int staff) -> std::string {
                    if (vmax <= 1) return std::string();
                    return "        <voice>" + std::to_string(voiceForStaff(staff))
                         + "</voice>\n";
                };
                // 本小节没有这个声部的音时，voice/staff 两个标签都不写：
                // 记号退化成整份 part 的记号，仍留在小节上方，但不声明一条
                // 不存在的时间线（见上面 voiceHasNoteInBar 的注释）。
                const bool anchored = voiceHasNoteInBar(bar, v);
                // 大谱表：每条方向记号按自己的拍位找该声部最近的音符，标到
                // 那颗音所在的谱表；声部在小节之间换谱表时记号不会留在空白谱上。
                auto staffTagFor = [&](long tick) -> std::string {
                    if (!grand || !anchored) return std::string();
                    return "        <staff>" + std::to_string(staffAt(bar, v, tick))
                         + "</staff>\n";
                };
                auto voiceTagFor = [&](long tick) -> std::string {
                    if (!anchored) return std::string();
                    return voiceTagForStaff(grand ? staffAt(bar, v, tick) : 1);
                };
                const std::string wedgeNum = std::to_string(v + 1);
                const std::string dyn = expr.dynamicAt(bs, ch);
                if (!dyn.empty() && dyn != lastDyn[v]) {
                    xml << "      <direction placement=\"above\">\n"
                        << "        <direction-type><dynamics><" << dyn
                        << "/></dynamics></direction-type>\n"
                        << voiceTagFor(bs)
                        << staffTagFor(bs)
                        << "        <sound dynamics=\"" << dynamicToMidiVolume(dyn)
                        << "\"/>\n"
                        << "      </direction>\n";
                    lastDyn[v] = dyn;
                }
                // 小节中途的孤立换档：写回真实拍位。旧实现只在 barStart 取样，
                // 「第 2 拍从 ff 掉到 f」要等到下一小节才印出来，整条力度标记
                // 被推迟三拍，MuseScore 播放与谱面对不上。渐变段内部的中间档位
                // 由楔形表达，dynamicStepsInside() 已排除，不会多印。
                // <offset> 单位 = divisions（tick），必须排在 direction-type
                // 之后、voice/staff/sound 之前。
                for (const auto& m : expr.dynamicStepsInside(bs, be, ch)) {
                    if (m.dynamic == lastDyn[v]) continue;
                    xml << "      <direction placement=\"above\">\n"
                        << "        <direction-type><dynamics><" << m.dynamic
                        << "/></dynamics></direction-type>\n"
                        << "        <offset>" << (m.tick - bs) << "</offset>\n"
                        << voiceTagFor(m.tick)
                        << staffTagFor(m.tick)
                        << "        <sound dynamics=\"" << dynamicToMidiVolume(m.dynamic)
                        << "\"/>\n"
                        << "      </direction>\n";
                    lastDyn[v] = m.dynamic;
                }
                // 速度属于整份谱，只在第一个 part 的第一个声部写一次；
                // 段落名跟着旋律声部走（见 emitSectionDirections 的说明）；
                // 力度与渐强渐弱按各自声部的通道写。
                if (partIdx == 1 && v == 0) emitTempoDirections(bar, ch);
                if (writeSections && v == 0) emitSectionDirections(bar, ch);
                // 渐强渐弱是通道级演奏表情：每个 part / 每个 voice 按自己的
                // 主导通道各写一份，方向记号用 <voice> 标明归属。
                // 一条楔形必须落同一谱表：以起点音头所在谱表为锚，stop 复用
                // 同一 <staff>，不要再按各自拍位重新解析——大谱表里左手段与
                // 右手段的渐强，若起点在上一行、终点在下一行，旧写法把一条
                // hairpin 拆到两个谱表，MuseScore 渲染成断裂的楔形。
                for (const auto& m : expr.inRange(bs, be, ch)) {
                    if (m.wedge != 0) {
                        const int anchor = (grand ? staffAt(bar, v, m.tick) : 1);
                        if (anchored) wedgeAnchorStaff[v] = anchor;
                        xml << "      <direction placement=\"above\">\n"
                            << "        <direction-type><wedge type=\""
                            << (m.wedge > 0 ? "crescendo" : "diminuendo")
                            << "\" number=\"" << wedgeNum << "\"/></direction-type>\n"
                            << (anchored ? voiceTagForStaff(anchor) : std::string())
                            << ((grand && anchored)
                                    ? ("        <staff>" + std::to_string(anchor)
                                       + "</staff>\n") : std::string())
                            << "      </direction>\n";
                    }
                    if (m.wedgeStop) {
                        int anchor = (wedgeAnchorStaff[v] > 0)
                            ? wedgeAnchorStaff[v] : (grand ? staffAt(bar, v, m.tick) : 1);
                        // #164：只有真写出 <voice> 标签（vmax>1，多声部）时，
                        // 锚定谱表在本小节没有本声部音符才构成空时间线；那时
                        // 退回本小节最近的音头谱表（见 voiceHasNoteOnStaff）。
                        // 单声部不写 voice，仍守「一条楔形落同一谱表」的旧约定。
                        if (grand && anchored && vmax > 1 &&
                            !voiceHasNoteOnStaff(bar, v, anchor))
                            anchor = staffAt(bar, v, m.tick);
                        xml << "      <direction placement=\"above\">\n"
                            << "        <direction-type><wedge type=\"stop\" "
                            << "number=\"" << wedgeNum << "\"/></direction-type>\n"
                            << (anchored ? voiceTagForStaff(anchor) : std::string())
                            << ((grand && anchored)
                                    ? ("        <staff>" + std::to_string(anchor)
                                       + "</staff>\n") : std::string())
                            << "      </direction>\n";
                        wedgeAnchorStaff[v] = -1;
                    }
                }
            }
        };

        // 一小节的实际跨度短于它自己拍号应有的长度时，MusicXML 只能用
        // implicit="yes" 表达：否则 <measure> 里的时值总和与声明的拍号对不上，
        // 导入器（MuseScore / Finale）会按拍号补一串休止把小节撑满，谱面节奏
        // 就和屏幕上这份简谱不是一回事了。两种来路：
        //   1) 弱起小节（bar 0 被网格截短；小节号也从 0 起算，第一个完整小节
        //      显示成 1）；
        //   2) 0x58 落在小节中途——barGridOf() 有意在当前小节中间截断，让新
        //      拍号从事件 tick 起生效（导出器把拍号写歪很常见）。旧版只认
        //      弱起这一种，于是变拍号截断出来的短小节在 MusicXML 里是非法小节
        //      （tests/check_xml_structure.py 的「逐声部时值 == 拍号长度」当场
        //      能判出来，只是素材库里从来没有这种文件）。
        auto shortBar = [&](int bar) {
            long want = grid.barLen;            // 兜底：没有拍号表时按曲首小节长
            if (!grid.sigs.empty()) {
                const TimeSignature s = grid.sigForBar(bar);
                const long w = (long)std::llround(s.barLengthTicks(data.division));
                if (w > 0) want = w;
            }
            const long span = grid.barSpan(bar);
            return want > 0 && span > 0 && span < want;
        };
        auto openMeasure = [&](int bar) {
            xml << "    <measure number=\"" << grid.measureNumber(bar) << "\"";
            if (shortBar(bar)) xml << " implicit=\"yes\"";
            xml << ">\n";
            emitAttributes(bar);
            emitDirections(bar);
            pendingChords.clear();
            pendingIdx = 0;
            if (writeChords) {
                auto it = chordsByBar.find(bar);
                if (it != chordsByBar.end()) pendingChords = it->second;
            }
            writtenUpTo = grid.barStart(bar);
            curVoice = -1;
            curOutVoice = -1;
            curStaff = -1;
            lastSegStart = -1;
            lastSegDur = -1;
        };

        // 收尾当前声部：补上小节末尾的休止，把还没落笔的和弦符号写掉。
        // 换声部前必须先调一次，否则 <backup> 之后这一声部的尾巴就丢了。
        auto finishVoice = [&]() {
            long barEndTick = grid.barEnd(curBar);
            // 小节末尾还没被音符消费的和弦（后半小节是休止时常见）：先补到
            // 它所在的拍位再写符号，否则和弦会被顶到小节第一拍。
            // 和弦只写一份，交给最高声部。
            if (writeChords && curVoice == 0) {
                while (pendingIdx < pendingChords.size()) {
                    const ChordMark& cm = *pendingChords[pendingIdx++];
                    if (writtenUpTo < cm.startTick) {
                        emitRest(writtenUpTo, cm.startTick, curOutVoice);
                        writtenUpTo = cm.startTick;
                    }
                    emitHarmonyXml(xml, cm, prefersFlats(keys.at(cm.startTick)));
                }
            }
            if (curVoice >= 0 && writtenUpTo < barEndTick)
                emitRest(writtenUpTo, barEndTick, curOutVoice);
        };

        auto closeMeasure = [&]() {
            finishVoice();
            xml << "    </measure>\n";
        };

        // 一整小节的空小节：整小节休止（大谱表上下两行各一条，中间 <backup>
        // 退回谱表开头）。前导空小节、中间空小节、结尾补齐的尾节共用这一份——
        // 三处必须是同一种写法，否则「空小节」在谱面上会长得不一样。
        auto emitEmptyMeasure = [&](long b) {
            // 整小节休止在上下两行谱各写一条；下行谱不能沿用 voice 1，
            // 否则 backup 回退后两行谱共用一个 voice，与相邻小节的双谱表
            // 声部口径不一致（grand_staff.mid 第 2 小节就是这样被判重叠的）。
            // voice 0 本来跨两行谱时下行谱已有专用号，直接用它；否则取 2。
            const int restVoice2 = (voiceOut2[0] > 1) ? voiceOut2[0] : 2;
            xml << "    <measure number=\"" << grid.measureNumber(b) << "\"";
            // 弱起小节在别的声部里是空小节，同样要标 implicit，否则各声部的
            // 小节号与 MuseScore 的编号对不上；被 0x58 截短的空小节同理
            // （判据与 openMeasure 共用 shortBar）。
            if (shortBar(b)) xml << " implicit=\"yes\"";
            xml << ">\n";
            emitAttributes(b);   // 开头就是空小节时，属性要写在这里
            emitDirections(b);  // 段落标记可能落在纯休止的前奏
            // 和弦符号（v1.196.0）：和弦轨上「整小节只有休止」的小节过去只写
            // 一条整小节休止，和弦一个字节都不写——前奏、间奏、尾节里的和弦
            // 在 MusicXML 里就这么静默消失了（文本谱与 HTML 一直照印，因为
            // 它们按小节查表、不看这一小节有没有音符）。这里补上，位置用
            // <offset> 还原到它真正的拍位。
            if (writeChords) {
                auto ci = chordsByBar.find((int)b);
                if (ci != chordsByBar.end()) {
                    const long bstart = grid.barStart(b);
                    for (const ChordMark* cm : ci->second) {
                        if (cm == nullptr) continue;
                        emitHarmonyXml(xml, *cm, prefersFlats(keys.at(cm->startTick)),
                                       cm->startTick - bstart);
                    }
                }
            }
            if (grand) {
                // 大谱表：上下两行谱各写一条全小节休止，中间退回谱表开头。
                xml << "      <note><rest measure=\"yes\"/><duration>"
                    << grid.barSpan(b) << "</duration><voice>1</voice>"
                    << "<type>whole</type><staff>1</staff></note>\n"
                    << "      <backup><duration>" << grid.barSpan(b)
                    << "</duration></backup>\n"
                    << "      <note><rest measure=\"yes\"/><duration>"
                    << grid.barSpan(b)                     << "</duration><voice>" << restVoice2
                    << "</voice><type>whole</type><staff>2</staff></note>\n";
            } else {
                xml << "      <note><rest measure=\"yes\"/><duration>"
                    << grid.barSpan(b) << "</duration><voice>1</voice>"
                    << "<type>whole</type></note>\n";
            }
            xml << "    </measure>\n";
        };

        for (size_t si = 0; si < segs.size(); ++si) {
            const Segment& seg = segs[si];
            const BeamInfo& bi = beamOf[si];
            if (seg.bar != curBar) {
                if (curBar >= 0) closeMeasure();

                // 补齐中间完全空的小节，否则小节编号会跳号。
                // 弱起 / 被 0x58 截短的短小节在别的声部里也是空小节，
                // implicit 由 emitEmptyMeasure 按 shortBar 统一判定。
                for (long b = curBar + 1; b < seg.bar; b++) emitEmptyMeasure(b);

                curBar = seg.bar;
                openMeasure(curBar);
                lastSegStart = -1;
                lastSegDur = -1;
            }

            // 大谱表：上行谱(1)写完换下行谱(2)时，先把本节已写满的谱表收尾
            // （用休止补到小节末），再退回小节开头从头写另一个谱表。这一步必须
            // 在声部切换之前：声部切换也用 <backup> 退回小节开头，二者共用同一
            // 条游标，顺序错了会多退一次跑到小节线前面。
            if (seg.staff != curStaff && curVoice >= 0) {
                finishVoice();
                xml << "      <backup><duration>" << grid.barSpan(curBar)
                    << "</duration></backup>\n";
                curVoice = -1;
                curOutVoice = -1;
                writtenUpTo = grid.barStart(curBar);
                lastSegStart = -1;
                lastSegDur = -1;
            }
            curStaff = seg.staff;

            // 同轨复调：一个声部写完后回到小节开头写下一个声部。
            // MusicXML 用 <backup> 把「当前时间游标」退回去，退的正好是一个
            // 小节的长度；不写这一步，第二个声部就会接在第一个声部后面继续
            // 排，小节时值成倍溢出。
            if (seg.voice != curVoice) {
                if (curVoice >= 0) {
                    finishVoice();
                    xml << "      <backup><duration>" << grid.barSpan(curBar)
                        << "</duration></backup>\n";
                }
                curVoice = seg.voice;
                curOutVoice = seg.outVoice;
                writtenUpTo = grid.barStart(curBar);
                lastSegStart = -1;
                lastSegDur = -1;
            }

            // 间隙补休止符（和弦成员不重复补）。
            // 真和弦的判据必须带上时值：同拍不同值（长音叠短音）不是和弦，
            // 那是两个声部，分声部之后本就不会走到这里。
            bool isChordMember = (seg.start == lastSegStart && seg.dur == lastSegDur);
            if (!isChordMember && seg.start > writtenUpTo)
                emitRest(writtenUpTo, seg.start, curOutVoice);

            // 和弦符号按音头位置插入：此刻文档已推进到 seg.start，写在这里
            // 就正好落在该拍上方。只在最高声部写一次。
            if (curVoice == 0) flushChords(seg.start);

            int pc = seg.pitch % 12;
            if (pc < 0) pc += 12;
            // (pitch - pc) 是 12 的整倍数：负 pitch 时 C++ 的 / 12 向零截断
            //（-1 / 12 = 0），会把 B-2 写成 B-1（高一个八度）。
            // 下界 0 由 xmlOctaveOf() 兜住（见函数前的说明）。
            const int octave = xmlOctaveOf(seg.pitch, &foldedOctaves);
            const bool flat = prefersFlats(keys.at(seg.start));
            const char* step = flat ? FLAT_STEP[pc] : SHARP_STEP[pc];
            int alter = flat ? FLAT_ALTER[pc] : SHARP_ALTER[pc];

            double beats = seg.dur / (double)division;
            // 三连音：<type> 写名义时值，实际缩放交给 <time-modification>
            auto [ntype, ndot] = durTypeDot(seg.triplet ? beats * 1.5 : beats);

            // ---- 歌词与一字多音 ----
            // 只挂在旋律轨的「真实音头」上：跨小节切出来的延续段（tieEnd）
            // 与和弦的第二、三个音（chordMember）都不是新音节，重复写会让
            // MuseScore 把同一个字显示两遍。
            // 一个字唱多个音时：首音 syllabic=begin + <text> + slur start，
            // 之后的延续音只写 <extend/>（末音 type="stop"）+ slur stop；
            // 一音一字则写 syllabic=single + <text>。
            std::string lyricXml, slurXml;
            if (ownsWord(seg.start, seg.voice) && !seg.tieEnd && !isChordMember) {
                auto pit = lyrics.at.find(seg.start);
                if (pit != lyrics.at.end()) {
                    const LyricPlacement& pl = pit->second;
                    const bool multi = (pl.noteCount >= 2);
                    lyricXml = std::string("<lyric number=\"1\"><syllabic>")
                             + (multi ? "begin" : "single")
                             + "</syllabic><text>" + xmlEscape(pl.text) + "</text></lyric>";
                    if (multi) slurXml = "<slur type=\"start\" number=\"1\"/>";
                } else {
                    int g = lyrics.groupAt(seg.start);
                    if (g > 0) {
                        const LyricPlacement& pl = lyrics.melismas[g - 1];
                        const bool last = (seg.start == pl.lastNoteTick);
                        // 延续音本身没有字，只能靠 <extend/> 表示「上一个字还在拖」。
                        // XSD 把 <lyric> 的内容模型写成 <xs:choice>：extend 要么紧跟
                        // 在 <text> 之后，要么**独占**——独占时不能再带 <syllabic>。
                        // 旧写法 <syllabic>end</syllabic><extend/> 两条分支都不占，
                        // MuseScore 能容忍，严格按 XSD 校验的导入器会拒收整份文件。
                        // 末音用 type="stop" 收尾（规范示例的写法），中间音留空。
                        lyricXml = last
                                 ? "<lyric number=\"1\"><extend type=\"stop\"/></lyric>"
                                 : "<lyric number=\"1\"><extend/></lyric>";
                        if (last) slurXml = "<slur type=\"stop\" number=\"1\"/>";
                    }
                }
            }

            // 倚音（装饰音）：在主音之前写一个 <grace/> 音符，不占时长，
            // MuseScore 会把它渲染成主音左侧的小装饰音。只在主音的第一个分段
            // （真实音头，非跨小节延续段、非和弦成员）上写一次。
            // v1.246.0：旧版这里还要求 `seg.voice == 0`，于是「主音落在第 2/3
            // 声部」的倚音**整颗消失**（倚音自身在 v1.139 那次就被 `continue`
            // 跳过了，写端不补就没人写）——文本谱与网页都印着 `#4,`，MusicXML
            // 里一个 `<grace/>` 都没有，三端就此分叉，而且报告里的「共提取 N
            // 个音符」还照旧数着它（.probe/v1246/p006_poly.mid：33 颗音、XML 32）。
            // 现在改判「这个 (tick, 通道) 还没写过」，与模型的记账键同口径。
            if (!isChordMember && !seg.tieEnd) {
                const NoteExpression ae0 = expr.noteAt(seg.start, seg.channel);
                if (ae0.hasGrace() &&
                    graceWritten.insert({seg.start, seg.channel}).second) {
                    // 与文本谱 / HTML / 试听共用同一份修正（v1.185.0）。
                    int gp = correctedGracePitch(ae0, data, seg.channel);
                    int gpc = gp % 12; if (gpc < 0) gpc += 12;
                    int goct = xmlOctaveOf(gp, &foldedOctaves);
                    const bool gflat = prefersFlats(keys.at(seg.start));
                    const char* gstep = gflat ? FLAT_STEP[gpc] : SHARP_STEP[gpc];
                    int galter = gflat ? FLAT_ALTER[gpc] : SHARP_ALTER[gpc];
                    xml << "      <note><grace/>"
                        << "<pitch><step>" << gstep << "</step>";
                    if (galter != 0) xml << "<alter>" << galter << "</alter>";
                    xml << "<octave>" << goct << "</octave></pitch>"
                        << "<voice>" << seg.outVoice
                        << "</voice><type>eighth</type>";
                    if (grand) xml << "<staff>" << seg.staff << "</staff>";
                    xml << "</note>\n";
                }
            }

            xml << "      <note>";
            if (isChordMember) xml << "<chord/>";
            xml << "<pitch><step>" << step << "</step>";
            if (alter != 0) xml << "<alter>" << alter << "</alter>";
            xml << "<octave>" << octave << "</octave></pitch>"
                << "<duration>" << seg.dur << "</duration>";
            if (seg.tieEnd)   xml << "<tie type=\"stop\"/>";
            if (seg.tieStart) xml << "<tie type=\"start\"/>";
            xml << "<voice>" << seg.outVoice << "</voice><type>" << ntype << "</type>";
            if (ndot) xml << "<dot/>";
            if (seg.triplet) {
                xml << "<time-modification>"
                    << "<actual-notes>3</actual-notes>"
                    << "<normal-notes>2</normal-notes>"
                    << "</time-modification>";
            }
            // 大谱表：每个音符标明所属谱表，否则 MuseScore 全堆到上行谱。
            if (grand) xml << "<staff>" << seg.staff << "</staff>";
            // 连梁：MusicXML 的 note 子元素顺序是 <type>/<dot>/
            // <time-modification> -> <staff> -> <beam> -> <notations>，
            // 写反了严格校验的软件会整条丢掉。
            for (int L = 1; L <= bi.levels; ++L) {
                int bst = bi.state[L];
                if (bst == 0) continue;
                xml << "<beam number=\"" << L << "\">" << kBeamWord[bst] << "</beam>";
            }
            // MusicXML 的 note 子元素有固定顺序：notations 在 lyric 之前。
            // tied 与 slur 必须合进同一个 <notations>，分两个写会让某些
            // 记谱软件只认第一个。
            std::string notations;
            if (seg.tieEnd)   notations += "<tied type=\"stop\"/>";
            if (seg.tieStart) notations += "<tied type=\"start\"/>";
            notations += slurXml;
            // 断音 / 重音 / 滑音 / 颤音挂在真实音头上：和弦成员共用第一音的
            // 记号；跨小节 / 踏板补长切出来的延续段虽然是分段起点，却不是
            // 独立音头。旧版这里只判 !isChordMember，于是 track_pedal.mid 的
            // 延续段恰巧落在另一颗音头上时，expr.noteAt() 会把那颗音的断音
            // 再印一遍：文本 / HTML 各 7 个记号，MusicXML 印 9 个（v1.267.0）。
            // 与上面的倚音 / 歌词同口径，tieEnd 一律不重复画演奏法。
            if (!isChordMember && !seg.tieEnd) {
                const NoteExpression ae = expr.noteAt(seg.start, seg.channel);
                std::string arts;
                if (ae.staccatissimo) arts += "<staccatissimo/>";
                else if (ae.staccato) arts += "<staccato/>";
                if (ae.accent) arts += "<accent/>";
                if (!arts.empty())
                    notations += "<articulations>" + arts + "</articulations>";
                if (ae.bend == BendMark::Trill) {
                    notations += "<ornaments><trill-mark/></ornaments>";
                } else if (ae.bend == BendMark::SlideUp ||
                           ae.bend == BendMark::SlideDown) {
                    // 同一个音符内 start+stop 表示「音内滑音」，不需要跨小节配对。
                    notations += "<slide line-type=\"solid\" number=\"2\" "
                                 "type=\"start\"/><slide line-type=\"solid\" "
                                 "number=\"2\" type=\"stop\"/>";
                }
            }
            if (!notations.empty()) xml << "<notations>" << notations << "</notations>";
            xml << lyricXml;
            xml << "</note>\n";

            lastSegStart = seg.start;
            lastSegDur = seg.dur;
            writtenUpTo = std::max(writtenUpTo, seg.start + seg.dur);
        }

        if (curBar >= 0) closeMeasure();
        // 收尾补齐：这条轨提前没音了，尾巴照样要占满全曲小节数，否则
        // score-partwise 的各 part 长短不一（见上面 scoreLastBar 的说明）。
        for (long b = (long)curBar + 1; b <= scoreLastBar; b++) emitEmptyMeasure(b);
        xml << "  </part>\n";
        partIdx++;
    }

    xml << "</score-partwise>\n";
    if (octaveFolded) *octaveFolded = foldedOctaves;
    if (bendFolded) *bendFolded = bendFoldedLocal;
    return xml.str();
}

} // namespace m2j
