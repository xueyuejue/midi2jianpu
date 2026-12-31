// wasm_bindings.cpp - WASM C 风格绑定
#include "midi2jianpu/midifile.hpp"
#include "midi2jianpu/notation.hpp"
#include "midi2jianpu/html_writer.hpp"
#include "midi2jianpu/musicxml_writer.hpp"
#include "midi2jianpu/staff_svg.hpp"

#include <cctype>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#ifdef __EMSCRIPTEN__
#include <cstdint>
#include <emscripten/heap.h>
#endif

// 简单字符串缓冲区
static std::string g_result;
static std::string g_lyrics;  // 歌词文本(LRC格式)
static std::string g_title;   // 谱面标题（网页传文件名进来）
static bool g_useMidiLyrics = true;  // 是否使用 MIDI 自带的 0x05 歌词
static bool g_usePentatonic = true;  // 是否按五声调式校正宫音
static bool g_useDynamics = true;    // 是否写出力度 / 演奏法 / 段落标记
static int g_trackFilter = -1;       // 网页段落选择：-1 = 全部轨，与 CLI --track 共用
static double g_softPedalScale = 0.7; // 网页软踏板强度下拉：与 CLI --soft-pedal-scale 共用
static int g_barsPerRow = 0;          // 每行小节数，0 = 自动折算；与 CLI --bars 共用
// 网页弱起（v1.166.0）：与 CLI --pickup / --no-pickup 共用 applyPickupOption()。
// -1 = 自动判定（CLI 默认），0 = 关闭弱起（--no-pickup），>0 = 手动拍数。
static double g_pickupBeats = -1;
// 最近一次渲染里手动弱起被拒的原因（越界等），网页如实提示，绝不静默吞参数。
static std::string g_pickupError;
// 网页手动宫音（v1.167.0）：-1 = 不指定（沿用自动判定 / 网页调性下拉），
// 0..11 = 宫音音级。kFifthsAuto 之外的值记住 Bb/Gb 这类降号写法，
// 与 CLI --gong Bb 走同一条换算；越界时 set_gong 拒绝，不静默钳位。
static int g_gongPc = -1;
static int g_gongHint = m2j::kFifthsAuto;
// 网页手动调性（v1.256.0）：与 CLI --key 的升降号写法同源。CLI 与网页现在
// 都过 keyFifthsOfSpelling 取「调号」（Eb 小调 -6、C# 大调 +7），所以两侧
// 谱面与 MusicXML <fifths> 逐字节相同。kFifthsAuto 保持查表旧行为。
static int g_keySpellingHint = m2j::kFifthsAuto;
// 网页时值量化（v1.168.0）：与 CLI --no-quantize 同一开关，默认开。
// 关掉后保留 MIDI 原始时长，人演奏的提前 note-off 会记成附点十六等非常规档。
static bool g_quantize = true;
static int g_quantizeAdjusted = 0;  // 最近一次渲染修正掉的音符数（页面如实提示）
// 网页文本谱行首小节号（v1.169.0）：与 CLI --bar-numbers 同一个布尔，
// 只作用于复制出去的文本谱（formatJianpu 第 3 参）；HTML/XML 本就无条件
// 显示小节号，这个开关对它们没有差别，与 CLI 的警告口径一致。
static bool g_barNumbers = false;
// 文本谱也要看外部歌词证据，才能和 HTML/XML 选同一条旋律轨（v1.183）。
// 实际定义在下面的歌词解析入口；这里先声明，默认参只在声明处写一次。
static std::vector<m2j::LyricLine> parseLyricsAuto(
    const std::string& text, const m2j::MidiData& data,
    size_t* dropped = nullptr);
// 网页中途转调（v1.170.0）：与 CLI --no-key-changes 同一个布尔，默认开。
// 关掉后全曲按曲首一个调记谱：页眉不写转调链、HTML 不标「转 1=D」、
// MusicXML 只写一次 <key>。落在 MidiData.applyKeyChanges 上，由
// keyChangesOf()/KeyMap 在三端共用，与 CLI main.cpp 的赋值同一字段。
static bool g_applyKeyChanges = true;
// 网页移调（v1.164.0）：与 CLI --transpose 共用 transposeData()。
static int g_transpose = 0;        // 半音数，0 = 不移调
static int g_transposeFolded = 0;  // 上一次移调按八度折回的音数（页面如实报告）
static bool g_keySigMoved = false; // 本次移调是否真的让文件自带调号变了（整八度不动）

// 网页上的两个渲染开关。清空内置歌词事件表而不是只跳过渲染：歌词事件同时
// 参与旋律轨判定，关掉就得连证据一起去掉。五声开关则直接落在 MidiData 上，
// CLI 的 --no-pentatonic 走的是同一个字段。
static void applyRenderOptions(m2j::MidiData& data) {
    if (!g_useMidiLyrics) data.midiLyrics.clear();
    data.usePentatonic = g_usePentatonic;
    data.useDynamics = g_useDynamics;
    // 中途转调与 CLI --no-key-changes 同一个字段。解析时 0x59 事件表仍在
    // （曲首调号要用），只是不再应用：三端渲染与诊断都经 keyChangesOf 读出
    // 这个布尔，一处赋值即全谱统一，不会出现页眉说转调、XML 却没转的分叉。
    data.applyKeyChanges = g_applyKeyChanges;
}

// 弱起换算与 CLI 共用 applyPickupOption()。网页的 0 = 「无弱起」
// （等价于 CLI --no-pickup）；-1 = 自动；>0 = 手动。
// v1.347.0（#160）：**必须排在 applyQuantize() 之前**，与 CLI 的
// 「手动弱起写回 → quantizeTiming → 标签」同序。v1.324.0（#137）曾把这一句
// 放在量化之后、理由是与旧版 CLI 同序——但那正是残缝根因：quantizeTiming
// 的「小节线归位」经 barGridOf → effectivePickupTicks 读小节网格，手动值
// 后落时归位看见的还是自动判定的旧网格，弱起小节线切在音中间时那段写不出
// 的残缝印成 -%%（CLI 的 pick347 复现件；当时网页端「先落」反而是对的，
// 却被统一到了坏口径上）。现在两端一起先落：auto（-1）对 applyPickupOption
// 是无操作，真正的判定仍在 quantizeTiming 内部按量化后的音长做，行为不变。
// 越界时保留自动判定并记下原因，绝不把半设置的越界值写进 data。
static void applyPickup(m2j::MidiData& data) {
    g_pickupError = m2j::applyPickupOption(
        data, g_pickupBeats, g_pickupBeats == 0);
}

// 解析前的统一入口：CC67 软踏板力度衰减发生在解析阶段（applyControllerSemantics
// 直接改 notes.velocity），所以软踏板系数必须在 loadMidiFromMemory 之前落到
// MidiData 上，否则网页端的下拉就改不到谱面。所有读取文件的入口都走这里，
// 避免每个函数各自散落赋值。
// v1.189 拦了负数这一半，但「长度大过整个线性内存」是同一枚硬币的另一面：
// JS 侧误把字节数写成 INT_MAX 时，loadMidiFromMemory 会照着这个长度一路读，
// 24 个读文件导出全部 memory access out of bounds，整个 wasm 实例报废。
// wasm32 的指针就是线性内存偏移，用 heap size 卡住 [ptr, ptr+size) 即可；
// 原生 CLI 不吃这套（也没有 emscripten 运行时），保持原有 `size >= 0` 语义。
static bool wasmRangeValid(const void* p, int size) {
    if (size < 0) return false;
#ifdef __EMSCRIPTEN__
    if (!p) return size == 0;
    const uintptr_t addr = reinterpret_cast<uintptr_t>(p);
    const uintptr_t heap = static_cast<uintptr_t>(emscripten_get_heap_size());
    return addr <= heap && static_cast<uintptr_t>(size) <= heap - addr;
#else
    (void)p;
    return true;
#endif
}

static bool loadJ(const uint8_t* midiData, int size, m2j::MidiData& data,
                  bool keepAllFormat2, int trackFilter) {
    // int 的负数传进下游 size_t 会变成 SIZE_MAX：`size < 14` 的短文件判断
    // 直接失效，memcmp("MThd") 越界读，整个 wasm 实例 trap。所有读文件的
    // 导出都经这里，一处早退即全面兜住（v1.189.0 / v1.202.0 补上界）。
    if (!wasmRangeValid(midiData, size)) return false;
    data.softPedalScale = g_softPedalScale;
    return m2j::loadMidiFromMemory(midiData, size, data, keepAllFormat2, trackFilter);
}

extern "C" {

// --transpose 的合理上限，与 CLI 的 kMaxTransposeSemis 同值（±5 个八度）。
static const int kMaxTransposeSemis = 60;

// 移调必须落在「解析完 → 量化前」这一段，位置与 CLI 完全一致
// （loadMidi → transposeData → quantizeTiming → estimateKey）。放在别处就会
// 出现「谱面音高移了、调性还按原调猜」或「量化网格跟着音高走」这类分叉。
// 每次渲染都从新解析出来的 data 开始，所以这里的移调不会跨次累加。
static void applyTranspose(m2j::MidiData& data) {
    g_transposeFolded = 0;
    g_keySigMoved = false;
    if (g_transpose == 0) return;
    const int sfBefore = data.keySig.valid ? data.keySig.sharpsFlats : 0;
    g_transposeFolded = m2j::transposeData(data, g_transpose);
    // 移整个八度时调号不动，页眉也就不能声称「已随移调平移」。
    g_keySigMoved = data.keySig.valid && data.keySig.sharpsFlats != sfBefore;
}

// 三个渲染入口（文本 / HTML / MusicXML）共用的时值量化。CLI 是
// `if (quantize) quantizeTiming(data);`，网页这层只是把布尔开关换成全局值，
// 调用的仍是同一个 m2j::quantizeTiming()，没有第二套网格/门限口径。
// 每次渲染前归零 adjusted，避免关掉量化后状态行还顶着上一次的「修正 N 个」。
static void applyQuantize(m2j::MidiData& data) {
    g_quantizeAdjusted = 0;
    if (!g_quantize) return;
    g_quantizeAdjusted = m2j::quantizeTiming(data).adjusted;
}

// 文本 / HTML / MusicXML / 歌词体检四条路径共用的开关流水线，顺序与 CLI
// 完全一致（loadMidi → transposeData → 手动弱起写回 → quantizeTiming →
// 其余渲染开关）。
//
// 抽出来的理由就是曾经分叉过两次：v1.176.0 试听漏了量化（听到的是另一套
// 节奏），v1.187.0 歌词体检漏了量化——量化网格是 div/24，两个差 6 tick 的
// 音头会并成一个，于是提示栏按「6 个音头」报「挂上 6 字」，同页谱面只印得
// 出 5 个字，还一句「没有音头可挂」都不说。任何一处再漏一步，同一份文件在
// 网页上就会自己跟自己矛盾，所以统一从这里走。
static void applyRenderPipeline(m2j::MidiData& data) {
    applyTranspose(data);
    applyPickup(data);          // #160：手动弱起先落，量化归位要看到新弱起网格
    applyQuantize(data);
    applyRenderOptions(data);
}

// 提示栏只借用渲染管线算歌词落位，不能顺手改写「最近一次渲染」的统计量
// 与弱起报错——那些全局量属于紧接着/上一次的谱面渲染，提示栏可能先跑。
static void applyRenderPipelineQuiet(m2j::MidiData& data) {
    const int tf = g_transposeFolded;
    const bool km = g_keySigMoved;
    const int qa = g_quantizeAdjusted;
    const std::string pe = g_pickupError;
    applyRenderPipeline(data);
    g_transposeFolded = tf;
    g_keySigMoved = km;
    g_quantizeAdjusted = qa;
    g_pickupError = pe;
}

// keyPitch 是 JS 侧随手传进来的 int，没有任何约束。音级本身是模 12 的量
// （同调号相差八度），所以 0..11 之外的值按模 12 折回，负值一律表示自动。
// v1.199 之前这里把 keyPitch 原样塞进 KeyEstimate，而 keyFifths / keyName
// 拿它当裸下标查表：keyPitch=12 读穿常量表让整页 `Aborted()`，keyPitch=100
// 更糟——不崩，但把相邻内存里的音色名印成调名（页眉出现「1=弦乐合奏」），
// MusicXML 也会写出 <fifths>-1870628864</fifths>。下游 notation 侧另有
// normalizePitchClass 兜底，两处都留着：这一层说明「网页参数的语义」，
// 那一层保证「任何 KeyEstimate 都不会越界查表」。
static int keyPitchOrAuto(int keyPitch) {
    if (keyPitch < 0) return -1;
    return ((keyPitch % 12) + 12) % 12;
}

// 三个渲染入口（文本 / HTML / MusicXML）共用的调性决策。手动宫音优先于
// 手动调号，与 CLI 的 `--gong 优先于 --key` 同口径；越界的宫音在 set_gong
// 那里就被拒了，这里拿到的必定是合法值。
static m2j::KeyEstimate chooseKey(const m2j::MidiData& data, int keyPitch,
                                  int isMajor) {
    if (g_gongPc >= 0)
        return m2j::keyFromGongTransposed(
            data, g_gongPc, g_gongHint, (g_transpose % 12) ? g_transpose : 0);
    if (keyPitch >= 0) {
        m2j::KeyEstimate chosen;
        chosen.tonicPitchClass = keyPitchOrAuto(keyPitch);
        chosen.isMajor = isMajor != 0;
        chosen.fifthsHint = g_keySpellingHint;
        return (g_transpose % 12) ? m2j::transposeKey(chosen, g_transpose)
                                  : chosen;
    }
    return m2j::estimateKey(data);
}

// HTML 页眉的措辞与 CLI 的 keySource 逐字一致：报用户选的原宫音，移调后
// 补一句「已随移调平移」，不把平移后的宫音记到用户头上。
static std::string gongSourceNote() {
    m2j::KeyEstimate g;
    g.tonicPitchClass = g_gongPc;
    g.isMajor = true;
    g.fifthsHint = g_gongHint;
    return "手动指定宫音 " + m2j::keyName(g)
         + ((g_transpose % 12) ? "，已随移调平移" : "");
}

// 网页端的段落选择：与 CLI --track 走同一条解析层按轨隔离路径。
// -1 表示全部轨（默认）。网页每次转换与每次刷新文件提示前都会重设。
void midi2jianpu_set_track(int track) {
    g_trackFilter = track;
}

// 按轨隔离提示：网页选段后说明只留下了哪一轨、丢了多少音符。
// 返回 char*，网页必须过 UTF8ToString。
const char* midi2jianpu_track_info(const uint8_t* midiData, int size) {
    static std::string buf;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data,
               g_trackFilter >= 0, g_trackFilter)) {
        buf.clear(); return buf.c_str();
    }
    buf = m2j::trackLabel(data);
    return buf.c_str();
}

// JSON 字符串转义：轨名是 0x03 里的自由文本，引号、反斜杠、换行都可能出现。
// C0 控制字符一律转成 \u00XX，绝不原样塞进 JSON（那会让网页的 JSON.parse
// 直接抛错，整份轨道下拉框变成空的）。
static std::string jsonEscape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '"':  out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n";  break;
            case '\r': out += "\\r";  break;
            case '\t': out += "\\t";  break;
            default:
                // C0 与 DEL 一律走 \u00XX：JSON 里它们虽然合法，但把 ESC 原样
                // 带进网页，下拉框一拼 innerHTML 就又是终端转义注入那条路。
                if (c < 0x20 || c == 0x7F) {
                    char b[8];
                    std::snprintf(b, sizeof(b), "\\u%04x", (int)c);
                    out += b;
                } else {
                    out += (char)c;
                }
        }
    }
    return out;
}

// 网页的轨道下拉框：返回真实 MTrk 块的清单（JSON 数组）。
// 网页过去直接读 MThd offset 10..11 的 16 位轨数来生成选项，而那个数字经常
// 是错的（合并轨后忘了改 / 溢出成 0 / 文件被截断）：一份 4 轨的文件在页面上
// 可能只有 0 个选项（选不了任何轨），也可能凭空多出 3 个空轨（选了就报
// 「未提取到音符」）。统计口径与 CLI --list-tracks 共用 trackSummaries()。
const char* midi2jianpu_track_list(const uint8_t* midiData, int size) {
    m2j::MidiData data;
    // 这里永远按「全曲」解析：下拉框要列出全部轨，不能受当前选中轨影响，
    // 否则用户选了第 2 轨之后下拉框就只剩一个选项了。format 2 的其它序列
    // 也要留着：默认解析会把第 1 段之后的轨名 / 音符 / 歌词全丢掉，页面
    // 于是把 SongB 显示成空轨。
    if (!loadJ(midiData, size, data, true, -1)) {
        g_result = "[]";
        return g_result.c_str();
    }
    const auto tracks = m2j::trackSummaries(data);
    std::string json = "[";
    bool first = true;
    for (const auto& t : tracks) {
        if (!first) json += ",";
        first = false;
        // channels：这条轨实际用到的逻辑通道（升序）。一条轨混多个通道时
        // 下拉框要说明「乐器名只代表主导通道」，否则用户没法解释同一条轨
        // 里出现的两种乐器。字段是纯数字数组，不需要转义。
        std::string chans = "[";
        for (size_t i = 0; i < t.channels.size(); i++) {
            if (i) chans += ",";
            chans += std::to_string(t.channels[i].first);
        }
        chans += "]";
        // insts：逐通道 GM 乐器名（通道号 + 名字），网页下拉框靠它解释
        // 「同一条轨为什么有两种乐器」。名字来自 MIDI 0xC0 / 轨名，
        // 仍要走 jsonEscape；通道号是纯数字。
        std::string insts = "[";
        for (size_t i = 0; i < t.channelInstruments.size(); i++) {
            if (i) insts += ",";
            insts += "{\"c\":" + std::to_string(t.channelInstruments[i].first) +
                     ",\"n\":\"" + jsonEscape(t.channelInstruments[i].second) + "\"}";
        }
        insts += "]";
        // druminsts：鼓轨被跳过的鼓件清单（中文名 + 次数），由诊断层统一
        // 生成，避免网页和命令行对同一份文件报出不同的鼓名。非鼓轨是空串。
        std::string druminsts;
        // 与 --list-tracks 同口径：track_list 是完整诊断，列全所有鼓件种类。
        // 默认 4 项上限只给空轨提示，这里传全量，网页下拉框不会在鼓件多时
        // 冒出一个没有下文的「等」。
        if (t.drumNotes > 0) druminsts = m2j::drumInstrumentList(t, t.drumInstruments.size());
        json += "{\"i\":" + std::to_string(t.index) +
                ",\"name\":\"" + jsonEscape(t.name) + "\"" +
                ",\"notes\":" + std::to_string(t.notes) +
                ",\"drum\":" + std::to_string(t.drumNotes) +
                // 「鼓件音」是分类数：通道 10 上被 SysEx 恢复成普通乐器的音
                // 也计在这里，却照样进谱面。网页要判「跳过」必须用 drumdrop
                //（= drum - drumkept），拿 drum 当丢弃数会把还在谱面里的音
                // 说成丢掉（v1.233）。
                ",\"drumkept\":" + std::to_string(t.drumNotes - t.drumDropped) +
                ",\"drumdrop\":" + std::to_string(t.drumDropped) +
                ",\"lyrics\":" + std::to_string(t.lyrics) +
                ",\"inst\":\"" + jsonEscape(t.instrument) + "\"" +
                ",\"channels\":" + chans + ",\"insts\":" + insts +
                ",\"druminsts\":\"" + jsonEscape(druminsts) + "\"}";
    }
    json += "]";
    g_result = json;
    return g_result.c_str();
}

// 「选中的轨没有旋律音符」时要补的那一句：这条轨里到底有什么、旋律在哪条轨。
// 解析层按轨过滤后 data 里只剩所选的那条轨，别的轨的音符早丢了，说不出
// 「旋律在轨 1」——所以这里重新按全曲解析一次。只走这条出错路径，正常转换
// 不会付这个代价。
// v1.297.0：keepAllFormat2 必须是 true，与 CLI 的出错路径（main.cpp 里
// loadMidiFile(input, full, true, -1)）同一把尺子。format 2 的各 MTrk 是
// 独立序列：keepAllFormat2=false 时 normalizeFormat2 只保留第一条含音符的
// 轨，其余段的音符全丢。选到一条空轨（比如轨 0 只有轨名）时，旋律可能在
// 后面的段——旧代码却只看第一段，把「旋律在轨 2（8 音）」说成「轨 1（3 音）」，
// 与 --list-tracks 和 CLI 的同一句提示当场分叉。true 让所有段都参与统计。
static std::string emptyTrackNote(const uint8_t* midiData, int size, int track) {
    m2j::MidiData full;
    if (!loadJ(midiData, size, full, true, -1)) return std::string();
    return m2j::emptyTrackHint(full, track);
}

// 「没有旋律音符」的整句话。选了某条轨时说的是**这条轨**，没选时才是
// **这个文件**。两者混用会出很具体的假话：drums.mid 有 32 个旋律音，
// 只是第 3 轨是鼓轨，旧代码却说「文件里只有打击乐轨」。
static std::string noNoteMessage(const m2j::MidiData& data, const uint8_t* midiData,
                                 int size) {
    if (g_trackFilter >= 0) {
        std::string msg = "错误: 轨 " + std::to_string(g_trackFilter) + " 没有旋律音符";
        const std::string hint = emptyTrackNote(midiData, size, g_trackFilter);
        if (!hint.empty()) msg += "——" + hint;
        return msg;
    }
    if (data.drumNotesSkipped > 0) return "错误: 文件里只有打击乐轨，简谱没有鼓谱记法";
    return "错误: 未提取到音符";
}

// 解析MIDI并返回文本简谱
// midiData: MIDI二进制数据指针
// size: 数据大小
// keyPitch: 调性(0=C, -1=自动)
// isMajor: 是否大调
const char* midi2jianpu_parse(const uint8_t* midiData, int size, int keyPitch, int isMajor) {
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) {
        g_result = "错误: 无法解析MIDI文件";
        return g_result.c_str();
    }
    if (data.notes.empty()) {
        g_result = noNoteMessage(data, midiData, size);
        return g_result.c_str();
    }

    applyRenderPipeline(data);

    // 手动宫音 / 手动调号 / 自动判定三选一，与 CLI 同一入口。
    const m2j::KeyEstimate key = chooseKey(data, keyPitch, isMajor);

    // 与 CLI 同一处传参：网页勾选「文本谱小节号」后，「复制简谱」拿到的
    // 文本才有行首 [N] 前缀；外部歌词同样传进去，保证和弦标记与 HTML/XML
    // 挂在同一条旋律轨（v1.183）。
    std::vector<m2j::LyricLine> lyricLines;
    const std::vector<m2j::LyricLine>* lyricPtr = nullptr;
    if (!g_lyrics.empty()) {
        lyricLines = parseLyricsAuto(g_lyrics, data);
        if (!lyricLines.empty()) lyricPtr = &lyricLines;
    }
    g_result = m2j::formatJianpu(data, key, g_barNumbers, lyricPtr);
    return g_result.c_str();
}

// 网页端的歌词解析入口（v1.111.0）：与 CLI 同一个格式判定，LRC 与 JSON 都吃。
// 此前这里写死 parseLrcText，用户把 CLI 那份 JSON 歌词（[{"start_beat":…,
// "text":…}]）贴进网页，一行都取不到，页面静默回退成 MIDI 内置的「LY」音节——
// 而同一份 JSON 在命令行里是好好的。detectLyricFormat("") 走纯内容嗅探，
// 与 CLI 对「扩展名不认识」的文件用的是同一条规则，三端不会各说各话。
static std::vector<m2j::LyricLine> parseLyricsAuto(const std::string& text,
                                                   const m2j::MidiData& data,
                                                   size_t* dropped) {
    if (dropped) *dropped = 0;
    if (text.empty()) return {};
    if (m2j::detectLyricFormat("", text) == m2j::LyricFormat::Lrc)
        return m2j::parseLrcText(text, data, dropped);
    // JSON 路径与 CLI 完全一致：每个字自成一行，tick 由 start_beat 直接给。
    std::vector<m2j::LyricLine> out;
    for (const auto& s : m2j::parseLyricsText(text, data.division, dropped))
        out.push_back({s.tick, s.text});
    return out;
}

// 生成HTML谱面
const char* midi2jianpu_html(const uint8_t* midiData, int size, int keyPitch, int isMajor) {
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) {
        g_result = "<p>错误: 无法解析MIDI文件</p>";
        return g_result.c_str();
    }
    if (data.notes.empty()) {
        g_result = "<p>" + noNoteMessage(data, midiData, size) + "</p>";
        return g_result.c_str();
    }

    applyRenderPipeline(data);

    m2j::KeyEstimate key;
    // 网页版选调与 CLI 的 --key 是同一件事：这个调是人选的，不是文件里写的。
    // 页眉照旧印「MIDI调号」就等于把用户的选择记到 MIDI 文件头上。
    // 宫音优先于调号，和 CLI 的 --gong / --key 冲突规则一致（网页在 UI 上
    // 让两个下拉互斥，这里再兜一次底，避免漏调用时两处口径分叉）。
    std::string keySourceNote;
    if (g_gongPc >= 0) {
        key = chooseKey(data, keyPitch, isMajor);
        keySourceNote = gongSourceNote();
    } else if (keyPitch >= 0) {
        m2j::KeyEstimate chosen;
        chosen.tonicPitchClass = keyPitchOrAuto(keyPitch);
        chosen.isMajor = isMajor != 0;
        chosen.fifthsHint = g_keySpellingHint;  // 与 chooseKey 同一处权威来源
        // 措辞与 CLI 的 --key 分支逐字一致：先说「用户选的原调」，再点明
        // 「已随移调平移」。反过来说成移调后的调，就等于把用户没选过的调
        // 记到用户头上。
        // 大调说 keyName（1=X 的音名），小调说主音名：a 小调若写成「手动指定
        // C」，用户会以为自己选错了调——他选的是 a 小调，只是简谱记 1=C。
        const std::string chosenName = chosen.isMajor
            ? m2j::keyName(chosen)
            : (m2j::keyTonicName(chosen) + "小调");
        const bool shifted = (g_transpose % 12) != 0;
        key = shifted ? m2j::transposeKey(chosen, g_transpose) : chosen;
        keySourceNote = "手动指定 " + chosenName + (shifted ? "，已随移调平移" : "");
    } else {
        key = m2j::estimateKey(data);
        // 文件里写着 0x59、而移调真的把调号挪了：页眉不能再说「MIDI调号」，
        // 否则用户会以为文件本来就写着这个调（CLI 页眉在 v1.156 起就这么说）。
        if (g_keySigMoved) keySourceNote = "MIDI调号，已随移调平移";
    }

    // 解析歌词。原来这里复制了一份 LRC 解析，且用裸 std::stoi / std::stod：
    // WASM 版默认关闭 C++ 异常，用户贴一段畸形 LRC 就会 abort 崩掉整页。
    // 现在统一走 notation.cpp 里的共享实现（同样不抛异常）。
    std::vector<m2j::LyricLine> lyricLines;
    if (!g_lyrics.empty()) lyricLines = parseLyricsAuto(g_lyrics, data);

    // 页眉的来源标注要按实际解析出的格式（v1.286.0）：lyric_info 早按
    // detectLyricFormat("") 分「按 LRC / 按 JSON 解析」，页眉不能一律叫 LRC。
    const m2j::LyricFormat extFmt = lyricLines.empty()
        ? m2j::LyricFormat::Lrc : m2j::detectLyricFormat("", g_lyrics);
    g_result = m2j::renderHtml(data, key, g_title.empty() ? "简谱" : g_title,
                              lyricLines.empty() ? nullptr : &lyricLines,
                              false, g_barsPerRow, keySourceNote, extFmt);
    return g_result.c_str();
}

// 网页移调：半音数，范围与 CLI --transpose 完全一致（±60 = ±5 个八度）。
// 越界不静默钳位——用户以为移了 100 半音、谱面却只动了 5 个八度，比直接
// 拒绝更糟。返回实际生效的半音数，页面据此把下拉框拉回真实值。
int midi2jianpu_set_transpose(int semitones) {
    if (semitones < -kMaxTransposeSemis || semitones > kMaxTransposeSemis)
        return g_transpose;
    g_transpose = semitones;
    return g_transpose;
}

// 上一次渲染中移调越界（0~127 之外）按整八度折回的音数。CLI 会打一行
// 「移调越界: N 个音…」，网页也得说，否则高音区的谱子悄悄换了八度。
int midi2jianpu_transpose_folded() {
    return g_transposeFolded;
}

// 网页「每行小节数」：0 = 自动折算（沿用「一行约 16 拍」），1~8 = 固定行内
// 小节数，取值域与 CLI --bars 完全一致。只作用于 HTML —— 文本谱与
// MusicXML 本来就不分行，CLI 同参数下也只会印一句「只作用于 --html」。
// 越界不静默钳位，同 set_transpose：返回实际生效值，页面据此把下拉拉回。
int midi2jianpu_set_bars(int perRow) {
    if (perRow < 0 || perRow > 8) return g_barsPerRow;
    g_barsPerRow = perRow;
    return g_barsPerRow;
}

// 网页「弱起」：-1 = 自动判定（CLI 默认），0 = 关闭（--no-pickup），
// >0 = 手动拍数（--pickup N，须短于小节）。取值域与 CLI 的 parseBeats 一致：
// 非有限值（NaN/Inf）与过大拍数直接拒绝，返回实际生效值让页面把下拉拉回。
// 上界用 m2j::kMaxPickupBeats（notation.hpp）与 CLI 共用同一个常量——v1.214.0
// 之前这里写死 64、CLI 那侧根本没有上界，两边「一致」只是注释里的说法。
// 真正的「短于小节」校验要等解析出 timeSig，由 applyPickupOption 在渲染时做。
double midi2jianpu_set_pickup(double beats) {
    if (!std::isfinite(beats) || beats < -1 || beats > m2j::kMaxPickupBeats)
        return g_pickupBeats;
    g_pickupBeats = beats;
    return g_pickupBeats;
}

// 最近一次渲染里手动弱起被拒的原因（空串 = 没有）。网页把它显示出来：
// 用户给了越界拍数（如 4/4 里的 4 拍）时，谱面退回自动判定但不能不吭声。
const char* midi2jianpu_pickup_error() {
    return g_pickupError.c_str();
}

// 网页「宫音」：-1 = 不指定（沿用自动判定或网页调性下拉），0..11 = 宫音音级。
// hint 与 CLI 的 --gong 同名写法同口径：kFifthsAuto(99) 让 keyName 查表，
// Bb/Gb/Ab/Eb/Db 传负五度数保留用户的降号写法。越界一律拒绝并返回当前值，
//  页面据此把下拉拉回，绝不静默钳成一个用户没选的宫音。
int midi2jianpu_set_gong(int pc, int hint) {
    if (pc < -1 || pc > 11) return g_gongPc;
    if (hint != m2j::kFifthsAuto && (hint < -7 || hint > 7)) return g_gongPc;
    g_gongPc = pc;
    g_gongHint = (pc < 0) ? m2j::kFifthsAuto : hint;
    return g_gongPc;
}

// 网页「时值量化」开关：非 0 = 开（默认，与 CLI 一致），0 = 关（--no-quantize，
// 保留 MIDI 原始时长）。布尔开关没有越界概念，按 set_use_* 的口径接受任意整数。
// 返回实际生效值，页面据此反映当前状态。
// 网页手动调性的升降号侧：99 = kFifthsAuto（查表，旧行为），-7..7 = 显式
// 调号升降数。与 CLI --key 的拼写换算同源，都过 keyFifthsOfSpelling：
// --key Ebm → 关系大调 Gb → -6，--key Bbm → Db → -5，--key C# → +7。
// 小调给的是关系大调那一侧（调号），不是主音自己的大调号。
// 越界拒绝并返回当前值，绝不静默钳成一个用户没选的调。返回实际生效值。
int midi2jianpu_set_key_spelling(int hint) {
    if (hint != m2j::kFifthsAuto && (hint < -7 || hint > 7))
        return g_keySpellingHint;
    g_keySpellingHint = hint;
    return g_keySpellingHint;
}

int midi2jianpu_set_quantize(int on) {
    g_quantize = (on != 0);
    return g_quantize ? 1 : 0;
}

// 最近一次渲染里被量化修正掉的音符数。CLI 会打「时值量化: 修正 N 个音符」，
// 网页也得说——否则人演奏的 note-off 提前被悄悄抹平，用户以为谱面就是原样。
// 关掉量化或本次没有修正时返回 0。
int midi2jianpu_quantize_adjusted() {
    return g_quantizeAdjusted;
}

// 网页「文本谱小节号」开关：非 0 = 开，0 = 关（默认，与 CLI 一致）。
// 只作用于 midi2jianpu_parse 的文本谱，HTML/XML 本来就无条件印小节号，
// 此开关对它们没有差别——与 CLI 的 --bar-numbers 警告同一口径。
int midi2jianpu_set_bar_numbers(int on) {
    g_barNumbers = (on != 0);
    return g_barNumbers ? 1 : 0;
}

// 网页「中途转调」开关：非 0 = 开（默认，与 CLI 一致），0 = 关
// （--no-key-changes，全曲按曲首一个调记谱）。布尔开关没有越界概念，
// 按 set_use_* 的口径接受任意整数。返回实际生效值供页面反映当前状态。
int midi2jianpu_set_key_changes(int on) {
    g_applyKeyChanges = (on != 0);
    return g_applyKeyChanges ? 1 : 0;
}

// 获取结果字符串长度
int midi2jianpu_result_len() {
    return (int)g_result.size();
}

// 复制结果到用户缓冲区
void midi2jianpu_copy_result(char* buf, int maxLen) {
    // maxLen<=0 时 maxLen-1 是负数，转成 memcpy 的 size_t 就是 SIZE_MAX，
    // 一调用就 trap；INT_MIN 还会让 maxLen-1 自身溢出成 INT_MAX，变成按
    // 整个结果长度写进调用方给的小缓冲区。用 size_t 做减法，一处都不许
    // 带符号溢出或负长度进 memcpy（v1.189.0）。
    if (!buf || maxLen <= 0) return;
    const size_t cap = (size_t)maxLen - 1;
    const size_t len = std::min(g_result.size(), cap);
    if (len > 0) std::memcpy(buf, g_result.data(), len);
    buf[len] = '\0';
}

// 设置歌词(LRC格式文本)
void midi2jianpu_set_lyrics(const char* lyrics) {
    g_lyrics = lyrics ? lyrics : "";
}

// 网页端歌词文件解码：把用户上传的原始字节（readAsArrayBuffer 取来）直接交给
// CLI 既有的 normalizeLyricFileBytes，与 CLI 读盘入口同款解码（UTF-16 LE/BE BOM
// 转 UTF-8，其余走 textenc::normalize：严格 UTF-8 原样返回，否则 GBK / Shift-JIS
// 打分，最后按 CP1252 逐字节折叠）。这样网页与 CLI 走同一套解码逻辑，完全保真、
// 零漂移，避免浏览器 readAsText 默认 UTF-8 把非 UTF-8 字节折成 U+FFFD。
// 返回 static 缓冲的 UTF-8 字符串，网页须过 UTF8ToString；不要 free（不是 malloc 出来的）。
const char* midi2jianpu_decode_lyric_file(const uint8_t* data, int size) {
    static std::string buf;
    if (!wasmRangeValid(data, size)) { buf.clear(); return buf.c_str(); }
    buf = m2j::normalizeLyricFileBytes(std::string((const char*)data, (size_t)size));
    return buf.c_str();
}

// 网页端：统计「当前歌词文本 + 当前 MIDI」会有多少条越界时间戳被丢弃，与 CLI
// 的「警告: 已忽略 N 行歌词」同口径（都来自解析入口的 dropped 输出，
// v1.111.0 起 LRC / JSON 都走 parseLyricsAuto，JSON 的畸形对象也计入）。
// 此前网页在渲染路径里直接丢弃 dropped，用户贴一段带离谱 [offset:] / 巨大时间戳
// 的 LRC，对应的词会静默消失（0 行可解析时还会回退到 MIDI 内置「LY」音节），
// 用户只会以为程序漏了。这里把歌词文本作为参数传入（不依赖 wasm 全局 g_lyrics），
// 网页可随时查询并在提示栏显示。返回被丢弃的时间戳条数；空歌词 / 解析失败返回 0。
int midi2jianpu_lyric_dropped(const uint8_t* midiData, int size, const char* lyrics) {
    if (!lyrics) return 0;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) return 0;
    size_t dropped = 0;
    parseLyricsAuto(std::string(lyrics), data, &dropped);
    return (int)dropped;
}

// 网页端的歌词体检（v1.112.0）：一次回「按哪种格式解析出几个字、忽略几行歌词
// 或几个字」（v1.179.0 起按格式分流，与 CLI 的「行 / 字」口径一致）。
// 上一版只暴露了 dropped 计数，于是「贴进去的歌词一个字都没认出来」这件事
// 网页上完全看不见——谱面静默回退成 MIDI 内置的「LY」音节，提示栏一个字都
// 不说，用户只会以为程序把歌词吃掉了（纯文本、忘了写时间戳、把 JSON 写成
// 对象而不是数组，都是这种下场）。这里同样不做第二套嗅探：格式判定交
// detectLyricFormat("")、解析交 parseLyricsAuto，与 CLI 和 set_lyrics 同一条路。
// 没有 MIDI（无法把时间戳换算成 tick）或歌词全空白时返回空串，网页不显示。
const char* midi2jianpu_lyric_info(const uint8_t* midiData, int size,
                                   const char* lyrics) {
    g_result.clear();
    if (!lyrics) return g_result.c_str();
    const std::string text(lyrics);
    bool blank = true;
    for (char c : text) {
        if (!std::isspace((unsigned char)c)) { blank = false; break; }
    }
    if (blank) return g_result.c_str();

    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter))
        return g_result.c_str();

    // 体检必须和实际渲染吃同一份开关。`--no-dynamics` 会让 ExpressionMap
    // 不再把倚音判成装饰音，歌词铺排也跟着把那个音当成普通音头：CLI 在
    // 落 useDynamics 之后才数「挂上几字」，这里过去漏了这一步，于是关闭
    // 力度时提示「挂上 7 字」而 HTML / MusicXML 实际印 8 字。
    //
    // 同一条理由也管移调与量化（v1.187.0）：量化网格是 div/24，两个几乎同起
    // 的音头会并成一个，音头表从 6 个变 5 个；过去这里只落了渲染开关，于是
    // 默认开着量化时提示栏按 6 个音头报「挂上 6 字」，同页谱面只有 5 个字，
    // 连「1 字没有音头可挂」都不说。现在走与渲染同一条流水线。
    applyRenderPipeline(data);

    const bool isLrc = m2j::detectLyricFormat("", text) == m2j::LyricFormat::Lrc;
    size_t dropped = 0;
    const std::vector<m2j::LyricLine> lines = parseLyricsAuto(text, data, &dropped);

    // 让位说明放在 midi_lyric_info 那条提示里（v1.192.0）：那条走全曲解析，
    // 选中一条没有内置歌词的轨时也知道「文件的 N 个音节在轨 X」，能一次说清
    // 「内置歌词不参与」；这里只说外部歌词自己的解析/落位统计，不再重复同一
    // 句话——两条提示并排显示时重复一遍反而像两个独立的问题。

    // 数「字」而不是数行：JSON 歌词每个字自成一行，数行对用户没有意义；
    // 按 UTF-8 首字节计数，与谱面上真正印出来的字数一致。
    size_t chars = 0;
    for (const auto& line : lines)
        for (char c : line.text)
            if (((unsigned char)c & 0xC0) != 0x80) ++chars;

    // 与 CLI 同一套口径（src/main.cpp 的 unit）：LRC 一行可含多个字，说「行歌词」；
    // JSON 每个元素就是一个字，说「个字」。v1.179.0 之前这里不分格式一律说
    // 「N 行越界时间戳」，贴 JSON 的用户被指去改一个根本没有的时间戳——而
    // dropped 还可能是 text 不是字符串之类的条目格式错误（start_beat=0 也会被丢）。
    const std::string unit = isLrc ? "行歌词" : "个字";
    g_result = "歌词：";
    if (chars == 0) {
        // 一个字都没认出来分两种：歌词格式/字段不对，或者条目全都因数值越界被丢。
        // 原因必须两种都列（同 CLI「数值超出谱面时间轴范围，或歌词条目格式错误」），
        // 单说「越界」会把格式写错的用户也赶到时间戳上去改。
        g_result += dropped > 0
            ? std::to_string(dropped) + " " + unit +
              "全部被忽略（数值超出谱面时间轴范围，或歌词条目格式错误）"
            : std::string("未识别出歌词行（LRC 要 [mm:ss.xx]，JSON 要 start_beat + text）");
        return g_result.c_str();
    }
    g_result += std::string("按 ") + (isLrc ? "LRC" : "JSON") + " 解析 " +
                std::to_string(chars) + " 字";
    if (dropped > 0)
        g_result += "（忽略 " + std::to_string(dropped) + " " + unit +
                    "：数值超出谱面时间轴范围或条目格式错误）";
    // 解析出来 ≠ 挂得上去（v1.113.0）：一行字多于该段旋律的音头数时，
    // placeLyricLine 会把多出来的字 break 掉；同戳多行均分后一行一个音头
    // 都分不到时整行 continue。只报「解析 N 字」会让用户以为谱面上一定有
    // N 个字，翻到那句却只剩半行。这里补一句「挂上几个」，与 CLI 的
    // 「N 个歌词字没有音头可挂」警告同口径（同两个纯函数、同一次铺排）。
    const int lyricTrack = m2j::pickMelodyTrack(data, &lines);
    if (lyricTrack >= 0) {
        const m2j::LyricAssignment la = m2j::resolveLyrics(data, &lines, lyricTrack);
        g_result += "，挂上 " + std::to_string(la.charsPlaced) + " 字";
        // 丢字数用「解析出的字数 - 挂上的字数」算，而不是 la.charsSkipped()：
        // 行尾若带半截多字节序列，splitUtf8 会丢掉那一截，charsTotal 就比分母
        // 少一，三个数（解析 / 挂上 / 丢掉）在对用户的那句话里就对不上账了。
        const size_t skipped =
            chars > la.charsPlaced ? chars - la.charsPlaced : 0;
        std::string missing;
        if (skipped > 0)
            missing += std::to_string(skipped) + " 字没有音头可挂";
        if (la.linesEmpty > 0) {
            if (!missing.empty()) missing += "，";
            missing += std::to_string(la.linesEmpty) + " 行整行没挂上";
        }
        if (!missing.empty()) g_result += "（" + missing + "）";
    }
    return g_result.c_str();
}

// 网页提示栏要分清歌词格式（v1.175.0）：只有 LRC 的秒时间戳需要按 tempo map
// 反解成 tick，JSON 的 start_beat 直接给拍位、与变速无关。CLI 只在 LRC 时
// 印「歌词秒数已按 tempo map 分段换算」，网页此前只要歌词框非空就加同一句，
// 贴 JSON 时等于说谎。这里复用 detectLyricFormat("") 这一唯一分流入口，
// 不让网页自己按「文本是不是方括号开头」再猜一套。1 = LRC，2 = JSON。
int midi2jianpu_lyric_format(const char* lyrics) {
    const m2j::LyricFormat f =
        m2j::detectLyricFormat("", std::string(lyrics ? lyrics : ""));
    return f == m2j::LyricFormat::Lrc ? 1 : 2;
}

// 设置谱面标题（网页传 MIDI 文件名进来，让谱子顶上是歌名而不是程序名）
void midi2jianpu_set_title(const char* title) {
    g_title = title ? title : "";
}

// 查询文件自带的可唱音节数，供网页在用户还没贴 LRC 时提示「无需另找歌词」。
// 只是读文件，不受「忽略内置歌词」开关影响；解析失败返回 0。
int midi2jianpu_midi_lyric_count(const uint8_t* midiData, int size) {
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) return 0;
    return (int)m2j::normalizeMidiLyrics(data).size();
}

// 内置歌词的一句话体检（网页提示栏）：词在哪条轨、有没有别的轨被忽略、
// 所选轨没词时词到底在谁身上。与 CLI 那段「MIDI 内置歌词: N 个音节（轨 K）」
// 同一口径（都走 midiLyricHint / droppedLyricNote）。
//
// 这里必须按「全曲」解析：按当前选中轨过滤后，所选轨以外的歌词事件已经在
// 解析层被丢掉，那样「选了一条没有词的轨」就只剩「此文件没有内置歌词」这句
// 错话——文件明明有词，只是不在这一轨上。format 2 同理，默认解析会把
// 第 1 段之后的歌词一并丢掉，连「词在轨 1」都说不出来。
//
// externalLyricsActive 由网页按 external_lyric_active 的判定传入（0/1，
// v1.289.0 起不再看歌词框非空）。选中一条没有内置
// 歌词的轨、同时又贴了外部歌词时，旧版会说「把轨道选回「自动」才会用上」——
// 自动模式依然优先外部歌词，照做只会换掉旋律轨，内置歌词还是不会生效
// （v1.192.0）。传 0 时行为与旧版逐字相同，别的调用方不传也不会变。
const char* midi2jianpu_midi_lyric_info(const uint8_t* midiData, int size,
                                        int externalLyricsActive) {
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, true, -1)) {
        g_result.clear();
        return g_result.c_str();
    }
    // 落位统计（v1.285.0）必须和同页谱面吃同一份渲染管线：上面的 data 是
    // 全曲解析，只用来回答「词在哪条轨、有几字」；「挂上几字」要按渲染口径
    // 另算一份（按轨过滤 / format 2 取当前段 / 移调 / 渲染开关 / 量化）。
    // 漏了量化时，两个差 6 tick 的音头会被并成一个——提示栏说挂上 4 字，
    // 同页谱面只印得出 3 个字，还一句「没有音头可挂」都不说（v1.187.0 的
    // 外部歌词体检已走过同一坑，内置歌词这边当时只报音节总数所以没暴露）。
    m2j::LyricAssignment placed;
    bool havePlaced = false;
    int ignoredLyricEvents = -1;  // -1 = 让 hint 沿用 data 自身（旧口径）
    int renderedLyricSyllables = -1;  // -1 = 让 hint 沿用全曲音节表（旧口径）
    // v1.292.0：关掉内置歌词时那句「已忽略 N 个事件」必须按 CLI 的
    // builtinLyricEvents 同源——数当前渲染口径里原本会被丢掉的 0x05 事件，
    // 而不是上面 data 里的全曲事件。选了轨 1、或 format 2 默认只转第一段时，
    // 全曲数会把别的轨 / 别的独立序列也算进去：twolyrics.mid 轨 1 说 20
    // 而 CLI 说 10，track_fmt2.mid 默认段根本没词却说忽略 4 个事件。
    // v1.293.0：同一份 renderData 还要回答「这次渲染里到底有没有内置歌词
    // 被外部歌词顶掉」。format 2 默认段 / 所选轨本身无词时，全曲别处的词
    // 与本次渲染无关，不能再声称「已让位」。三者都必须在
    // applyRenderPipelineQuiet() 清空 midiLyrics 之前先取。
    bool builtinLyricsInScope = false;
    m2j::MidiData renderData;
    if (loadJ(midiData, size, renderData, g_trackFilter >= 0, g_trackFilter)) {
        builtinLyricsInScope = !renderData.midiLyrics.empty();
        // v1.295.0：这个数不再只在关歌词时取。「开着却一个可唱音节都没有」
        // 那句「N 条事件里没有可唱音节」同样要按当前渲染口径数——多轨文件
        // 选轨 0/1 时 CLI 报该轨的 2/3 条，网页过去一律报全曲 5 条。
        // 必须在 applyRenderPipelineQuiet() 清空 midiLyrics 之前取。
        ignoredLyricEvents = (int)renderData.midiLyrics.size();
        // v1.298.0：同一份渲染范围还要回答「有没有可唱音节」。全曲 counts
        // 只回答「词在哪条轨」，轨 0 有真词、轨 1 只有 @KMIDI 与延续符时
        // 它非空，hint 就会把「轨 1 没有歌词，选回自动才会用上」说成事实，
        // 而 CLI 对同一份文件报的是「N 条事件里没有可唱音节」。必须与事件
        // 数一起在 applyRenderPipelineQuiet() 清空 midiLyrics 之前取。
        renderedLyricSyllables = (int)m2j::normalizeMidiLyrics(renderData).size();
        if (!externalLyricsActive) {
            applyRenderPipelineQuiet(renderData);
            placed = m2j::midiLyricPlacement(renderData, g_trackFilter);
            havePlaced = true;
        }
    }
    // 带上内置歌词开关：关掉时提示改口「已忽略 … N 个事件」，与 CLI 同源。
    g_result = m2j::midiLyricHint(data, g_trackFilter, g_useMidiLyrics,
                                  externalLyricsActive != 0,
                                  havePlaced ? &placed : nullptr,
                                  ignoredLyricEvents, builtinLyricsInScope,
                                  renderedLyricSyllables);
    return g_result.c_str();
}

// 网页提示栏：「歌词框里的文字是否真的会被当成外部歌词采用」。
// v1.289.0：midi_lyric_info 的 externalLyricsActive 过去由网页按「歌词框
// 非空」传入——贴了一段还没写对的词（或只有注释）时一个字都解析不出来，
// 谱面与页眉仍回退 MIDI 内置歌词，提示栏却说「外部歌词优先，MIDI 内置
// 歌词已让位」，同页三处结论打架（CLI 只在 lyricLines 非空时才打印让位
// 说明）。是否采用必须走与渲染同一入口 parseLyricsAuto：空 / 全空白 /
// 一个字都没认出来 / 时间戳全越界被丢掉都回 0。渲染端本就只在 lyricLines
// 非空时才把 lyricPtr 交给 writer，这里与它同一条判据。
int midi2jianpu_external_lyric_active(const uint8_t* midiData, int size,
                                      const char* lyrics) {
    if (!lyrics) return 0;
    const std::string text(lyrics);
    bool blank = true;
    for (char c : text) {
        if (!std::isspace((unsigned char)c)) { blank = false; break; }
    }
    if (blank) return 0;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) return 0;
    // 与 html / lyric_info 同一位置：先过渲染管线再解析（Quiet 不扰动统计量）。
    applyRenderPipelineQuiet(data);
    return parseLyricsAuto(text, data).empty() ? 0 : 1;
}
// 网页版「使用 MIDI 自带歌词」开关：0 = 忽略，非 0 = 自动加载（默认）。
void midi2jianpu_set_use_midi_lyrics(int on) {
    g_useMidiLyrics = (on != 0);
}

// 网页版「五声调式宫音校正」开关：0 = 回到 Krumhansl-Schmuckler，非 0 = 校正。
void midi2jianpu_set_use_pentatonic(int on) {
    g_usePentatonic = (on != 0);
}

// 五声调式信息打包成一个整数，供网页提示「检测到 G 徵调式，1=C 按宫音校正」：
//   finalPc * 10000 + gongPc * 100 + mode（mode: 宫1 商2 角3 徵5 羽6）
// 三个字段各占**两位**十进制。旧版用 final*100+gong*10+mode，gongPc 是
// 0..11（detectPentatonic 枚举 12 个宫音），gong>=10 时会向百位进位：
// B宫(11)徵调式、终止 F#(6) 被打包成 715，网页按「final=floor(715/100)=7、
// gong=floor(715/10)%10=1」解出「G 徵调式、1=C#」，与谱面页眉的「1=B」
// 直接矛盾。两位宽让 gong=10/11 不串位，解码唯一。
// 0 = 没检出 / 关了开关 / 文件自带 0x59 调号（此时以调号为准，不校正）。
int midi2jianpu_pentatonic_info(const uint8_t* midiData, int size) {
    if (!g_usePentatonic) return 0;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) return 0;
    // 移调会把宫音整个挪走：提示里还说原调的宫音，就与谱面「1=X」对不上了。
    // v1.288.0：整条渲染管线都要过，不能只 applyTranspose——detectPentatonic
    // 按 pickMelodyTrack 选旋律轨、按量化后的音头/时值算音级权重，而
    // applyRenderOptions 里的「忽略内置歌词」会清空 midiLyrics（它给所在轨 +5
    // 证据分）。旧版漏掉这一步：关掉内置歌词后页眉改口「五声宫音校正」（选回
    // 无词的那条五声轨），提示栏仍按有词轨算出「没检出」而不显示校正提示，
    // 同页页眉说校正了、提示栏一声不吭。Quiet 变体不扰动渲染统计全局量。
    applyRenderPipelineQuiet(data);
    if (data.keySig.valid) return 0;
    const m2j::PentatonicEstimate p = m2j::detectPentatonic(data);
    if (!p.detected) return 0;
    return p.finalPitchClass * 10000 + p.gongPitchClass * 100 + (int)p.mode;
}

// 网页提示「检测到 N 处转调」的计数：与页眉转调链 / 实印「转 1=X」同一份
// 结果（keyModulationCount：裁掉末小节之后、吸附小节线、同小节合并且去
// no-op）。旧版直接数 keyChangesOf() 原始事件：同小节 C→G→C 吸附后实印 0
// 处却报 2 处，末小节之后的转调也照报（v1.284.0）。
//
// v1.287.0：计数还必须吃与同页谱面相同的渲染管线。页眉 / 三端画到哪个小节
// 由 notatedSpanEnd 按 BarGrid 算，而弱起（g_pickupBeats）会改小节网格、
// 量化会改末音 tick——两者都能把末小节线之后的转调裁进来或裁出去。旧版
// 直接数原始数据：网页选「无弱起」时谱面页眉印出「1=C → 1=G(第2小节)」、
// 提示栏却说「0 处转调」，同一页面两套结论。转调开关关掉时提示仍要说
// 「检测到 N 处转调，已忽略…」，所以计数前把 applyKeyChanges 放回 true：
// 数的是「若开着会印几处」，不是「此刻印了几处」。
int midi2jianpu_key_change_count(const uint8_t* midiData, int size) {
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) return 0;
    applyRenderPipelineQuiet(data);
    if (!data.applyKeyChanges) data.applyKeyChanges = true;
    return (int)m2j::keyModulationCount(data);
}

// 实质变速点数。网页贴了 LRC 时提示「已按 tempo map 分段对齐」，否则
// 用户看不出「后半段歌词为什么没跑偏」是刻意做的还是碰巧。
// v1.287.0：同 key_change_count，先过渲染管线（弱起 / 量化决定末小节
// notatedSpanEnd 裁到哪，计数必须与页眉速度链和同页谱面同一份数据）。
int midi2jianpu_tempo_change_count(const uint8_t* midiData, int size) {
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) return 0;
    applyRenderPipelineQuiet(data);
    return m2j::tempoChangeCount(data);
}

// 其中有多少处是渐快 / 渐慢（而不是阶跃变速）。
//
// 网页要解释一件事：一段 rit. 在 MIDI 里往往是几十个连续的 set_tempo，
// 谱面上却只标一个「rit. 120→60」。不说明的话用户会以为漏了速度数据。
// 与 tempoChangeCount 同一把尺子裁到谱面真正画到的位置（v1.284.0）：末小节
// 之后那段渐慢没有谱行承载，不能报进「其中 N 处渐快渐慢」。
// v1.287.0：与 tempo_change_count 同一条渲染管线，弱起 / 量化把末小节
// 裁到哪里，这里就数到哪里（否则页眉已经裁掉的尾后 rit. 仍会被算进
// 「其中 N 处渐快渐慢」）。
int midi2jianpu_tempo_ramp_count(const uint8_t* midiData, int size) {
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) return 0;
    applyRenderPipelineQuiet(data);
    return m2j::tempoRampCount(data);
}

// 网页版「力度与演奏法」开关：0 = 谱面只留音符，非 0 = 写出表情（默认）。
void midi2jianpu_set_use_dynamics(int on) {
    g_useDynamics = (on != 0);
}

// 网页版「软踏板强度」下拉：0~1 的系数，0 = 关闭（不衰减、连事件都不记），
// 1 = 不衰减，介于两者之间是踩下左踏板后击弦变轻的幅度。默认 0.7 与 CLI 一致。
// 必须在解析之前设置（loadJ 每次读取这个全局再 load），网页每次转换都重设。
void midi2jianpu_set_soft_pedal_scale(double scale) {
    // NaN 两个比较都为假，旧版会把 NaN 原样存进 g_softPedalScale。下游
    // midifile.cpp 的 `softPedalScale > 0.0` 判据于是为假：软踏板被静默
    // 完全关闭（连 CC67 事件计数都归零），同一份谱子凭空多出断音记号。
    // CLI 的 --soft-pedal-scale 走 parseFiniteDouble 明确拒绝非有限值，
    // 网页的 parseFloat 也有 isNaN 兜底，只有这条导出裸奔。
    // NaN 不半设置，保留上一次的有效值（与 set_pickup 拒绝非法值同口径）。
    // ±Inf 与有限越界值本来就落在下面的钳位里，语义不动，普通调用零变化。
    if (std::isnan(scale)) return;
    if (scale < 0.0) scale = 0.0;
    else if (scale > 1.0) scale = 1.0;
    g_softPedalScale = scale;
}

// 文件里实际检出的演奏表情记号总数，供网页提示「检测到 N 处表情」。
// 关掉开关时返回 0，网页就不必再自己判断复选框状态。
// v1.287.0：与同页页眉 expr.summary() / 谱面实印同一份数据——先过渲染
// 管线（弱起 / 量化决定末小节裁切与倚音 / 断奏判定的音头间隔）。旧版
// 数的是未量化、未裁切（未应用弱起）的原始数据：网页选「无弱起」时
// 页眉已经印出「段落 1」、提示栏却说「0 处演奏表情」。
int midi2jianpu_expression_count(const uint8_t* midiData, int size) {
    if (!g_useDynamics) return 0;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) return 0;
    applyRenderPipelineQuiet(data);
    return m2j::ExpressionMap(data).totalCount();
}

// 声部 / 乐器摘要，供网页提示「声部：Vocal·钢琴, Piano·钢琴」。
// 只列含音符的声部及其 GM 乐器名；与表情计数一样只读文件，不受渲染开关影响。
const char* midi2jianpu_part_info(const uint8_t* midiData, int size) {
    static std::string buf;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) { buf.clear(); return buf.c_str(); }
    buf = m2j::partSummary(data);
    return buf.c_str();
}

// 文件头读法提示：截断告警 + SMPTE 时间基准 + format 2 独立序列，用「 ｜ 」拼。
// 网页版读到 SMPTE 文件时，用户看到的 division 会和常见 PPQ 完全不同，
// 不说一句「已按 SMPTE 折算」就会被当成解析错误。都没触发时返回空串。
const char* midi2jianpu_file_header_info(const uint8_t* midiData, int size) {
    static std::string buf;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) { buf.clear(); return buf.c_str(); }
    // 浏览器里喂进来的可能就是下载到一半的 .mid，必须先说明数据不完整。
    buf = m2j::truncationLabel(data);
    const std::string tb = m2j::timeBaseLabel(data);
    if (!tb.empty()) buf += (buf.empty() ? "" : " ｜ ") + tb;
    const std::string fl = m2j::formatLabel(data);
    if (!fl.empty()) buf += (buf.empty() ? "" : " ｜ ") + fl;
    return buf.c_str();
}

// 控制器语义提示：延音踏板补长 / 持音踏板保持 / 强制清音截尾 / CC7 力度点。这四项都会在用户
// 看不见的地方改谱面（时值变长、幽灵音消失、多了力度记号），网页必须说一句，
// 否则用户会以为「转出来的谱和我在 DAW 里看到的对不上」。
const char* midi2jianpu_controller_info(const uint8_t* midiData, int size) {
    static std::string buf;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) { buf.clear(); return buf.c_str(); }
    buf = m2j::controllerLabel(data);
    return buf.c_str();
}

// 弯音范围：RPN 0x0000 可以逐通道、逐时刻设定，同一个弯音轮位置在不同通道
// 会差出整整一个八度。网页文件提示里说一句，免得用户以为转谱算错了音高。
const char* midi2jianpu_bend_range_info(const uint8_t* midiData, int size) {
    static std::string buf;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) { buf.clear(); return buf.c_str(); }
    buf = m2j::bendRangeLabel(data);
    return buf.c_str();
}

// 省略状态字节：系统事件（歌词 / Marker / SysEx）之后仍有导出器不重写
// 状态字节，靠上一条通道状态才能读回后半首曲子。网页提示里说一句补回几处。
const char* midi2jianpu_running_status_info(const uint8_t* midiData, int size) {
    static std::string buf;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) { buf.clear(); return buf.c_str(); }
    buf = m2j::runningStatusLabel(data);
    return buf.c_str();
}

// MIDI Port / Channel Prefix 的文件提示。返回 char*，网页必须过 UTF8ToString。
const char* midi2jianpu_port_info(const uint8_t* midiData, int size) {
    static std::string buf;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) { buf.clear(); return buf.c_str(); }
    buf = m2j::portLabel(data);
    return buf.c_str();
}

// SysEx 鼓模式：GS/XG 把非通道 10 指定为节奏声部时，被删掉的鼓件音、
// 被改回普通乐器的通道、以及 GM/GS/XG Reset 恢复默认，都要在网页文件面板
// 里说清楚。返回 char*，网页必须过 UTF8ToString。
const char* midi2jianpu_sysex_info(const uint8_t* midiData, int size) {
    static std::string buf;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) { buf.clear(); return buf.c_str(); }
    buf = m2j::sysExLabel(data);
    return buf.c_str();
}

// Bank Select / Program Change：XG 鼓组通道、按时间轴取乐器名、中途换音色。
// 返回 char*，网页必须过 UTF8ToString。
const char* midi2jianpu_bank_info(const uint8_t* midiData, int size) {
    static std::string buf;
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) { buf.clear(); return buf.c_str(); }
    buf = m2j::bankLabel(data);
    return buf.c_str();
}

// 获取MIDI音符数据(JSON格式, 用于播放)
const char* midi2jianpu_get_notes_json(const uint8_t* midiData, int size) {
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter)) {
        g_result = "[]";
        return g_result.c_str();
    }
    // 播放音高必须与谱面一致：谱面移了 +2，试听还是原调就成了「眼睛看到的
    // 和耳朵听到的不是一首曲子」。移调放在这里、与渲染路径同一个函数，
    // 两边不会各说各话。
    applyTranspose(data);
    // 时值同理（v1.176.0）：网页「关掉时值量化」只改了谱面，试听数据此前
    // 直接取原始 note-off，听到的是另一套节奏。CLI 的 --player 从 parts
    // 取音符，本来就是量化后的；这里补上同一个 applyQuantize()，三个
    // 渲染入口与试听共用 g_quantize / m2j::quantizeTiming()，不再分叉。
    applyQuantize(data);
    // v1.259：CLI 的 --player 从 parts 取音符，而 parts 是 splitVoices() 拆过
    // 声部的那一份——它会把同声部重叠的长音截短到下一个音头。畸形 delta-time
    // 遇上踏板补长时会触发：stray_pedal.mid 的 pitch60 被踏板补到 1920 tick，
    // 同声部下一个音头在 1440，CLI 播 1.5s。网页过去直接遍历 data.notes、没走
    // splitVoices，于是播 2s——眼睛看同一份谱、耳朵听两套节奏。这里按 CLI
    // 同口径补上：按轨分组、用同一个 ExpressionMap::isGraceNote 当 skip。
    // 时值以「谱面真正画出来的那一份」为准，与 --player 的注释约定一致。
    {
        m2j::ExpressionMap expr(data);
        std::map<int, std::vector<m2j::NoteEvent>> byTrack;
        for (const auto& n : data.notes) byTrack[n.track].push_back(n);
        data.notes.clear();
        for (auto& kv : byTrack) {
            m2j::splitVoices(kv.second, 3,
                [&](const m2j::NoteEvent& n) { return expr.isGraceNote(n.startTicks, n.channel); });
            for (const auto& n : kv.second) data.notes.push_back(n);
        }
    }
    // quantizeTiming()/splitVoices() 改的是 tick，而 JSON 用的是秒：不重算的话
    // 谱面时值变了、试听还是旧秒数（humanized.mid 480 vs 408、stray_pedal 2s vs 1.5s）。
    // 与解析层共用同一个 TempoTimeline 换算入口，不在绑定层另算一套。
    m2j::recomputeSeconds(data);
    // 弯音也要与谱面同源（v1.176.0）：三端 writer 早已把 RPN 范围内的
    // pitch-bend 折算进音高，试听过去直接用原始 pitch，于是谱面写 72
    // 而耳朵听到 60。共用 notation.cpp 的 pitchBendOffset()，不再第五次
    // 抄同一段取平均逻辑。加了偏移后同样要折回 MIDI 音域（v1.210.0）：
    // 不折的话试听会去合成 pitch 156 这种谱面上并不存在的音。
    for (auto& n : data.notes) {
        long bs = 0, be = 0;
        m2j::bendWindow(n, &bs, &be);
        n.pitch = m2j::foldBendPitch(
            n.pitch,
            m2j::pitchBendOffset(data, bs, be, n.channel));
    }

    // 生成JSON: [{time, pitch, duration, velocity}]
    std::string json = "[";
    bool first = true;
    for (const auto& n : data.notes) {
        if (!first) json += ",";
        first = false;
        char buf[256];
        // velocity 是 note-on 的原始力度；网页播放据此给每个音不同音量，
        // 以前注释里写了这个字段、实际却没输出。
        snprintf(buf, sizeof(buf),
                 "{\"time\":%.3f,\"pitch\":%d,\"duration\":%.3f,\"velocity\":%d}",
                 n.startSeconds, n.pitch, n.durationSeconds, n.velocity);
        json += buf;
    }
    json += "]";
    g_result = json;
    return g_result.c_str();
}

// 网页的 MusicXML / SVG 共用这一条渲染链：两个导出若各自 load + chooseKey，
// 只要将来其中一处漏了 applyRenderPipeline 或歌词入口，就会出现「下载 XML
// 有词、下载 SVG 没词」这种同页自相矛盾（#66 入口不对等）。
static std::string renderMusicXmlWeb(const uint8_t* midiData, int size,
                                     int keyPitch, int isMajor) {
    m2j::MidiData data;
    if (!loadJ(midiData, size, data, g_trackFilter >= 0, g_trackFilter))
        return std::string();
    applyRenderPipeline(data);

    // 与文本 / HTML 完全同一条决策链，宫音也一起走（CLI 三端同源）。
    const m2j::KeyEstimate key = chooseKey(data, keyPitch, isMajor);
    // 网页版导出 MusicXML 也要带词：歌词文本由 midi2jianpu_set_lyrics 传进来，
    // 和 HTML 谱面走同一个解析入口（LRC / JSON 自动判定），连音线/音节划分
    // 才不会两边不一致。
    std::vector<m2j::LyricLine> lyricLines;
    const std::vector<m2j::LyricLine>* lyricPtr = nullptr;
    if (!g_lyrics.empty()) {
        lyricLines = parseLyricsAuto(g_lyrics, data);
        if (!lyricLines.empty()) lyricPtr = &lyricLines;
    }
    return m2j::renderMusicXml(data, key, lyricPtr);
}

// 生成MusicXML
const char* midi2jianpu_musicxml(const uint8_t* midiData, int size, int keyPitch, int isMajor) {
    const std::string xml = renderMusicXmlWeb(midiData, size, keyPitch, isMajor);
    if (xml.empty()) {
        g_result = "<error>无法解析MIDI</error>";
        return g_result.c_str();
    }
    g_result = xml;
    return g_result.c_str();
}

// 生成 SVG 五线谱：吃的是上面同一个 MusicXML，不另开判据。
const char* midi2jianpu_staff_svg(const uint8_t* midiData, int size, int keyPitch, int isMajor) {
    const std::string xml = renderMusicXmlWeb(midiData, size, keyPitch, isMajor);
    if (xml.empty()) {
        g_result = "<error>无法解析MIDI</error>";
        return g_result.c_str();
    }
    const std::string svg = m2j::renderStaffSvg(xml);
    if (svg.empty()) {
        g_result = "<error>SVG 五线谱生成失败</error>";
        return g_result.c_str();
    }
    g_result = svg;
    return g_result.c_str();
}

} // extern "C"
