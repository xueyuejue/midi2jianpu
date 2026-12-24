#pragma once
// notation.hpp - 调性识别与音高->简谱转换
#include "midi2jianpu/midifile.hpp"
#include <algorithm>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace m2j {

struct LyricLine;  // 定义在下方歌词入口处；formatJianpu 只需指针

// fifthsHint 的哨兵值：表示「没有文件或用户声明的调号侧，按主音音级查表」。
// 取 99 而不是 0，因为 0 是 C 大调这个合法值。
constexpr int kFifthsAuto = 99;

// 弱起拍数的合法上界（v1.214.0）：合法拍号的分子最多 32 拍（midifile.cpp 的
// 0x58 只收 1..32 的拍号），弱起还必须短于小节，64 已是一倍余量。
// CLI 的 --pickup 与网页的 midi2jianpu_set_pickup() 共用这一个常量——两处各写
// 一个字面量就一定会漂，而它们必须同域：网页自 v1.166 起就按 64 拦，CLI 却
// 只有下界，于是 --pickup 1e19 一路走到 formatBeatCount() 的 llround()，溢出后
// 报出「弱起 0 拍不小于整小节 4 拍」。
constexpr double kMaxPickupBeats = 64.0;

// 调性识别结果
struct KeyEstimate {
    int tonicPitchClass = 0;  // 0=C ... 11=B；越界值按模 12 归一（v1.199）
    bool isMajor = true;
    // 非空表示识别到中国五声调式，如 "G 徵调式"。只用于页眉/MusicXML 的
    // 文字标注：简谱的唱名换算仍只由 tonicPitchClass + isMajor 决定，
    // 这样 KeyMap 转调、等音写法等既有链路完全不用改。
    std::string scaleLabel;
    // 调号升降数（-7..+7），只在「有权威来源」时填，kFifthsAuto 表示查表。
    //
    // 为什么需要它：六降（Gb 大调，-6）与六升（F# 大调，+6）主音音级相同，
    // 都落在 pitchClass 6。MAJOR_FIFTHS 只能挑一个（+6），于是文件里明明写着
    // 六个降号，页眉却印成「1=F#」、MusicXML 写 <fifths>6</fifths>——同一份
    // 谱子落到 MuseScore 里就成了六个升号，与原始 MIDI 的意图相反。
    // 音级查表只能给出「等音里较短的那一侧」，要还原作者的写法必须记住来源。
    // 填它的地方只有三处：MIDI 调号事件、--key 的升降号写法、KeyMap 的转调点；
    // 自动检测与五声宫音推算是猜的，一律留 kFifthsAuto 去查表。
    int fifthsHint = kFifthsAuto;
};

// ---- 中国五声调式（宫商角徵羽）----
// 值就是该调式主音相对宫音的唱名（宫=1、商=2、角=3、徵=5、羽=6）。
enum class PentatonicMode { None = 0, Gong = 1, Shang = 2, Jue = 3, Zhi = 5, Yu = 6 };

struct PentatonicEstimate {
    bool detected = false;
    PentatonicMode mode = PentatonicMode::None;
    int gongPitchClass = 0;    // 宫音，也就是简谱的 1
    int finalPitchClass = 0;   // 终止音（调式主音）
    double confidence = 0.0;   // 五声正音覆盖的时长比例，1.0 = 纯五声
    int distinctPitchClasses = 0;
    double outsideWeight = 0.0;  // 偏音（非本调五声正音）占的时长比例
    std::string label() const;   // "G 徵调式（宫音 C）"
};

// 五声调式判定：只看旋律轨的音级分布与终止音。
//
// Krumhansl-Schmuckler 用的是七声大/小调轮廓，遇到纯五声旋律会把 1 定错：
// C D E G A 且落在 G 上的 G 徵调式，KS 相关度最高的是 G 大调（1=G），
// 整份谱子的唱名就全错了。中国民歌/古风曲里「终止音不是宫音」是常态，
// 所以必须按「宫音 + 终止音」定调式，而不是硬套大小调主音。
// 七声（≥7 个音级）、偏音过多、终止音落在偏音上、宫音有歧义时一律拒绝，
// 交回 KS，避免把普通流行歌误判成五声。
PentatonicEstimate detectPentatonic(const MidiData& data);

std::string pentatonicModeName(PentatonicMode mode);

// 手动指定宫音（CLI --gong C / --gong Bb）时按当前终止音推出调式。
// 返回可直接交给三个输出层的 KeyEstimate，失败时返回空 label 的宫调式。
KeyEstimate keyFromGong(const MidiData& data, int gongPitchClass,
                        int fifthsHint = kFifthsAuto);

// 「手动宫音 + 移调」的换算，CLI --gong 与网页宫音下拉共用同一入口。
// gongPc 是用户选的原调宫音音级（0..11），fifthsHint 记住 Bb/Gb 这类降号写法，
// semis 是移调半音数；整八度平移（semis % 12 == 0）时宫音与调号都不动，
// 与 CLI 的 transposeShiftsKey 同口径。两处各写一份迟早会出现「网页移调后
// 宫音没跟着走」的分叉，所以换算只留这里一份。
KeyEstimate keyFromGongTransposed(const MidiData& data, int gongPc,
                                  int fifthsHint, int semis);

// 根据 MIDI 数据估计调性（优先用内置调号，否则 Krumhansl-Schmuckler 相关度匹配，
// 再由高置信的五声调式判定校正宫音）
KeyEstimate estimateKey(const MidiData& data);

// 调号升降数在五度圈上随移调平移，返回 -6..6 的最简等价写法。
// 例：C(0) +2 -> 2(D)，C(0) +1 -> -5(Db)，C(0) +7 -> 1(G)。
int transposeFifths(int fifths, int semitones);

// CLI --transpose 的唯一实现：音符与调号（含中途转调）一起平移。
// 只移音不移调号，谱面会出现「音符在 D 大调、调号还写着 1=C」的分叉：
// 简谱唱名变成 2 3 #4，MusicXML 的 <fifths> 留在 0，整首挂满临时记号。
// 移调后越出 MIDI 音域（0~127）的音按整八度折回（音级不变），返回折回
// 的音符数，供页眉如实报告——旧实现放任负 pitch 流进下游，estimateKey
// 的音级权重表会用负下标越界写栈。
int transposeData(MidiData& data, int semitones);

// 手动调性（--key / --gong）随移调平移：走调号而不是直接挪主音，才能把
// C+3 写成 1=Eb（3 个降号）而不是 1=D#（9 个升号）。大小调性质保持不变。
KeyEstimate transposeKey(const KeyEstimate& key, int semitones);

// 简谱调号的 do 音所在音级。
// 简谱用首调唱名：小调不写 1=主音，而是把关系大调的 do 记作 1，主音落在 6 上
// （la 为主音）。所以 a 小调的调号是 1=C，e 小调是 1=G。
int notationDoPitchClass(const KeyEstimate& key);

// 调号音名（已按首调换算），如 "C"、"Bb"；a 小调返回 "C"
std::string keyName(const KeyEstimate& key);

// 主音音名（不带 1= 前缀、不带"大调/小调"后缀）：C 大调给 "C"，a 小调给 "A"。
// 页眉要说「用户选的是哪个调」时用它——小调借用关系大调的 keyName（"C"）
// 会让用户以为自己选错了（他明明选的是 a 小调）。
std::string keyTonicName(const KeyEstimate& key);

// 完整调性描述，如 "1=C (a小调)"、"1=G 大调"
std::string keyDescription(const KeyEstimate& key);

// 该调性是否习惯用降号记谱（调号含降号）
bool prefersFlats(const KeyEstimate& key);

// 调号升降数（-7..+7），供 MusicXML 等输出使用
int keyFifths(const KeyEstimate& key);

// 按「降号写法」取升降数：Gb=-6、Db=-5、Eb=-3、Ab=-4、Bb=-2、Cb=-7。
// 与 keyFifths 的差别在六升六降打平的那两个音级——查表偏爱升号，这里按字面。
// --key Gb 这类「用户已经写明降号」的入口用它：写什么就印什么。
int keyFifthsOfFlatSpelling(int pitchClass);

// 按「升号写法」取升降数：C#=+7、F#=+6。升号本来就写不出来的音级
// （D#/G#/A# 要 9/8/10 个升号，超出记谱法能表达的范围）返回 kFifthsAuto，
// 由调用方退回查表的较短写法——那不是丢拼写，是那一侧真的不存在。
int keyFifthsOfSharpSpelling(int pitchClass);

// 用户写的调名（根音音级 + 大小调 + 升降号侧）换算成 MusicXML 的 <fifths>。
// 小调必须先换成关系大调：<fifths> 记的是调号，`<fifths>-3</fifths><mode>minor</mode>`
// 是 c 小调（三个降号），而 Eb 小调的调号是六个降号。v1.260 之前 CLI 与网页都把
// 「主音的大调侧」塞给 fifthsHint，于是 --key Ebm 的页眉写 1=Gb（六降）而谱面
// 写着 -3（三降），MuseScore 打开整首挂临时记号。
int keyFifthsOfSpelling(int pitchClass, bool isMajor, bool flatSide);

// 单个音高 -> 简谱片段（只含数字/升降/八度，不含时值）
std::string pitchToJianpu(int pitch, const KeyEstimate& key);

// 时值 tick -> 简谱时值后缀（延长线/下划线）
//   4拍="---" 3拍="--" 2拍="-" 附点四分="." 四分=""
//   附点八分="_." 八分="_" 附点十六="=." 十六="=" 三十二="%%"
std::string durationSuffix(long durationTicks, int division);

// 把一个时值切成若干「单一符号写得出来」的段（贪心取最大档，宁长不短），
// 段间用延音线连接。1.25 / 1.75 / 2.5 / 3.5 / 4.5 拍这些时值表里没有档位，
// 吸附到最近档会让谱面凭空少 0.25~0.5 拍（5/16、7/16、9/8 整小节一个音最常见），
// 三个输出层都走这里，才不会一端写 tie、另一端偷偷吞掉。
//
// 返回空向量 = 不用拆：要么时值本来精确（量化后的绝大多数音符，既有素材
// 一个字节都不变），要么余下不足 1/32 拍拆不干净（400 tick 这种门限还原
// 值仍按最近档记 '1_.'，不擅自改时长）。
std::vector<long> splitNotatableTicks(long ticks, int division);

// 最近的可记谱档位（tick）。写谱端对不在时值表上的值一律吸到这一档：
// 文本谱 / HTML 的 `smallOver`（1/8 拍内上取整观感优先）与整小节收尾填满
// 都以它为基准。自检用它复刻写谱端的吸附决策树。
long nearestNotatableTicks(long ticks, int division);

// 不超过 ticks 的最大可记谱档位（tick）。写谱端拆段（宁短不长）与休止
// 分段都以它为基准；自检复刻「向下取整留洞」的量时也要用它。
long largestNotatableTicks(long ticks, int division);

// 这个时值能不能「一段不差地」记出来：本身是一个可记谱档位，或能由若干档位
// 贪心拼成。量化时用它判断「保住 MIDI 原值会不会让谱面记不出」；文本谱自检
// 用它判断「这一小节的拍数差是不是记谱本身的极限」（音头在 1780 tick 这种
// 位置时，简谱只能记到最近的档位，差一个不足 1/8 拍的小洞）。
bool canNotateExactly(long ticks, int division);

// 记号（和弦 / 力度）落在「时值流」内部时的切点：markTick 在 (t, end) 内时
// 返回切点（两段各自正好是一档时值，满足 nearestNotatableTicks(p) == p）。
// 返回 0 = 切不开——调用方把记号印在这一段开头，时值流一个 tick 都不动。
// 文本谱与 HTML 共用这一把尺子；MusicXML 按 tick 写 <offset>，不需要切。
// 取证与三条推论见 notation.cpp 里 pickMarkCut 的注释（v1.268.0 / v1.269.0）。
long pickMarkCut(long t, long end, long markTick, int division);

// 谱面「写不出来」的空档门槛：不足半拍（八分休止）的空白不记休止符。
// 三个输出层与 quantizeTiming() 共用这一个门槛。
long restGateTicks(int division);

// 时值量化报告
struct QuantizeReport {
    int adjusted = 0;    // 被修正时值/位置的音符数
    long gridTicks = 0;  // 实际使用的音头网格（tick）
    double gate = 1.0;   // 估计出的门限因子（note-off 提前比例）
    double laneGate = 1.0;  // 复调轨里被整轨音头挡住的音，另按本声部估出的门限
    bool changed() const { return adjusted > 0; }
};

// 把演奏 MIDI 的时值吸附到记谱网格。
//
// 真实录音转出的 MIDI 里，note-off 普遍早于下一个音头（门限时间 85% 左右是
// DAW 的常见默认值），直接拿时长查时值表会把八分音符判成附点十六分。这里做两件事：
//   1) 音头吸附到 1/24 拍网格（同时容纳 32 分音符与三连音）
//   2) 时长取「到下一个音头的时间」——当原时长接近该间隔时（>=90%），
//      说明只是门限衰减而非休止；若剩下的空档不足半拍（写不出休止符），
//      同样把它并进本音，免得谱面少拍；否则按原时长吸附到最近的合法时值
// 会就地修改 data.notes 的 startTicks / durationTicks，seconds 保持不变。
QuantizeReport quantizeTiming(MidiData& data);

// 把音符列表格式化成文本简谱（含拍号、小节线、时值）
// barNumbers：每行开头标出小节号（默认关，纯文本复制出去时不占宽度）。
// 口径与 HTML 的 .barno 一致：弱起小节不编号，第一个完整小节才是 1。
// lyrics：与 HTML / MusicXML 同一个外部歌词入口；传 nullptr 时仍按 MIDI
// 内置歌词证据判旋律轨。文本谱不印歌词，但和弦标记与「旋律轨」标签必须与
// 另外两端同轨，否则「复制简谱」会把和弦挂到伴奏轨上（v1.183）。
std::string formatJianpu(const MidiData& data, const KeyEstimate& key,
                         bool barNumbers = false,
                         const std::vector<LyricLine>* lyrics = nullptr);

// MIDI 音号 -> 音名字符串 (60 -> "C4")
std::string midiNoteName(int pitch);

// 同轨复调拆分：把一条轨的音符贪心分到若干「互不重叠」的声部，返回每个音符
// 的声部号（按入参下标，0 = 最高的那个声部）。
//
// 一条轨里有两个声部是很常见的：钢琴左右手导进同一个 MIDI 轨、把伴奏垫在
// 人声轨下面、或者踩延音踏板让上一个和弦还响着。若不分声部，这些重叠音会
// 被当成和弦塞进同一拍 —— 长音叠短音写成的 <chord/> 时值各不相同，小节总
// 时值直接溢出（4/4 的一小节写成 8 拍）。
//
// 判定分三步：
//   1. 同拍同值  -> 真和弦，并进同一声部（只有这时才该写 <chord/>）
//   2. 有空出来的声部（上一个音已收尾）-> 放进去
//   3. 都占着 -> 开新声部；到 maxVoices 上限就并进最早结束的那个，并把该音
//      截短到下一个音头（宁可少一个长音的尾巴，也不能让小节时值溢出）
//
// notes 会被就地修改（只有第 3 步的溢出情形会改动时值）。
//
// skip 用来排除「不是独立声部」的音（目前是倚音）：倚音时长极短，量化时
// 按门限还原会把它放大到压住主音，误判成第二声部。被 skip 的音一律归入
// 声部 0，且不参与声部状态推进。
std::vector<int> splitVoices(std::vector<NoteEvent>& notes, int maxVoices = 3,
                             const std::function<bool(const NoteEvent&)>& skip = nullptr);

// 一个声部（一行简谱 / 一个 MusicXML part）可能混入多个通道：同轨的旋律 +
// 低音伴奏是常见写法。力度档位与渐强渐弱都是通道级演奏表情，输出层必须
// 用「该声部的主导通道」去取，不能拿 ns.front().channel（按音高排序时
// tick 0 的低音常常排在最前），也不能拿「本小节第一个音符」的通道（会随
// 小节的音头跳变）。取音符数最多的通道，并列时取最早出现的；空表返回 -1。
int dominantChannel(const std::vector<NoteEvent>& notes);

// 歌词字（对齐到音符）
struct LyricSyllable {
    long tick;      // 对齐的起始tick
    std::string text;  // 单字
};

// 歌词行（起始tick + 整行文本）
struct LyricLine {
    long startTick;
    std::string text;
};

// 所有外部歌词入口都带可选的 dropped：时间字段换算成 32 位 tick 会越界的
// 行被显式丢弃（v1.100.0），计数由调用方决定要不要提示用户。默认 nullptr，
// 旧的调用点（含 WASM 的 parseLrcText）无需改动。v1.101.0 起 JSON 里格式
// 错误的对象（缺字段 / 非字符串 / 未闭合引号）也计入同一个 dropped。
// 解析歌词 JSON 文本本身：纯逻辑，不碰文件系统，便于单测与复用。
// v1.102.0 起支持标准 \uXXXX（含 surrogate pair）并剥 UTF-8 BOM。
std::vector<LyricSyllable> parseLyricsText(const std::string& content, int division,
                                            size_t* dropped = nullptr);
// 外部歌词文件的字节归一（v1.103.0）：UTF-16 LE/BE BOM 转 UTF-8，其余走
// textenc::normalize()（严格 UTF-8 原样返回，否则 GBK / Shift-JIS 打分，
// 最后按 CP1252 逐字节折叠）。只给两个读盘入口用；WASM 的 set_lyrics 收到
// 的 JS 字符串已经是 Unicode，不需要字节转码。返回值一定是合法 UTF-8，
// 且绝不产 U+FFFD。
std::string normalizeLyricFileBytes(const std::string& raw);
// 外部歌词走哪套解析器（v1.110.0）。扩展名 .lrc / .json 不分大小写；
// 其余（无扩展名、.txt、.lrc.bak、名字里带空格的）按内容嗅探。
// 早先 main.cpp 只比 ".lrc" / ".LRC" 两个字面量：Windows 上把名字改成
// .Lrc 或存成 lyrics.txt 的 LRC 会被当成 JSON 解析，一行都取不到，页面
// 静默退回 MIDI 内置的「LY」音节，控制台还建议用户去查 [mm:ss.xx] 时间戳
// ——而时间戳其实完全正确。
// 弯音事件换算成某个音符的半音偏移：只统计同通道、落在 [start,end] 内
// 的 pitch-bend，按 RPN 已解析好的 range 折算后取平均。文本谱 / HTML /
// MusicXML / 网页试听共用这一份，避免四地各写一份漂移（v1.176.0）。
double pitchBendOffset(const MidiData& data, long start, long end, int channel);

// 弯音取平均的窗口（v1.249.0）：**发声**区间，不是记谱区间。
//
// quantizeTiming() 会把音尾拉长到下一个记谱位置（门限还原、小节末补齐），
// 也会把音头吸到网格上；但那段拉长的尾巴并不发声。用记谱区间当窗口，下一颗
// 音的弯音会落进上一颗音的区间里——实测一颗 84 被记成 85（半音差），而
// `--no-quantize` 下同一颗音是 84。
//
// 发声区间由解析层在应用踏板 / CC120 之后、量化之前记下（soundStartTicks /
// soundDurationTicks），四处渲染（文本谱 / HTML / MusicXML / 网页试听）共用
// 这一个函数取窗口，避免各写一份（#21）。
void bendWindow(const NoteEvent& n, long* start, long* end);

// 弯音修正后的音高：pitch + 偏移，然后折回 MIDI 音域 0~127。
//
// 为什么必须折：RPN 0x0000（弯音范围）的规范上限是 **48 半音**，而音符本身
// 可能已经很高——C8(108) + 48 = 156。这个值既不在 MIDI 的 0~127 里，也不在
// MusicXML `<octave>` 的 0~9 里：旧实现照原样传下去，MusicXML 写出
// `<octave>12</octave>`（XSD 判整份文件非法，严格校验的导入器直接拒收），
// 文本谱写出 8 个八度点（`1''''''''`），HTML 的八度点同理。三端都错，说明
// 错的是这个「加了偏移就完事」的共用口径，不是某一路渲染。
//
// 规则与 --transpose 的越界折回完全一致：按整八度折回，**音级不变**（唱名、
// 升降号、和弦、调性全按音级算，都不受影响），只丢八度；折回过的音由调用方
// 拿 folded 计数如实告诉用户。偏移为 NaN 时原样返回（两次比较都为假，不会
// 把音高写成 0）。
int foldBendPitch(int pitch, double off, bool* folded = nullptr);

enum class LyricFormat { Lrc, Json };
LyricFormat detectLyricFormat(const std::string& path, const std::string& content);

// 解析歌词 JSON 文件，返回按 tick 排序的歌词字列表（读盘后转调 parseLyricsText）
std::vector<LyricSyllable> parseLyrics(const std::string& jsonPath, int division,
                                       size_t* dropped = nullptr);

// 解析LRC歌词文件（[mm:ss.xx]歌词），返回按tick排序的歌词字列表
std::vector<LyricSyllable> parseLrc(const std::string& lrcPath, int division, int bpm,
                                    size_t* dropped = nullptr);

// 解析LRC为行列表（用于按音符对齐）
std::vector<LyricLine> parseLrcLines(const std::string& lrcPath, int division, int bpm,
                                     size_t* dropped = nullptr);

// 同 parseLrcLines，但输入是 LRC 文本而不是路径。
// WASM 版没有文件系统，只能走这个入口。
std::vector<LyricLine> parseLrcText(const std::string& lrc, int division, int bpm,
                                    size_t* dropped = nullptr);

// ---- 按 tempo map 对齐的 LRC 入口（推荐）----
// LRC 的时间戳是真实秒，谱面用 tick。上面三个 (division, bpm) 版本把整首歌
// 当成一个恒定速度，变速曲目的后半段歌词会整体错位（120→60 BPM 时能差出
// 一整个小节）。新重载接收 MidiData，用 TempoTimeline 逐段反解秒 -> tick。
// 旧签名保留给不关心变速的调用方，内部按曲首单速构造一条等价时间轴。
//
// 同时支持 LRC 的两项常见约定：
//   [offset:±毫秒]              所有时间戳整体平移（正=延后）
//   [mm:ss.xx][mm:ss.xx]同一行   一行词在多个时间点重复出现
std::vector<LyricSyllable> parseLrc(const std::string& lrcPath, const MidiData& data,
                                    size_t* dropped = nullptr);
std::vector<LyricLine> parseLrcLines(const std::string& lrcPath, const MidiData& data,
                                     size_t* dropped = nullptr);
std::vector<LyricLine> parseLrcText(const std::string& lrc, const MidiData& data,
                                    size_t* dropped = nullptr);

// 实质变速点数（供 CLI / 网页提示「LRC 已按 N 处变速分段对齐」）。
// 走 tempoMarksOf 的折叠结果，所以一段渐慢只算一处，不是几十处。
int tempoChangeCount(const MidiData& data);

// 谱面实印的渐快 / 渐慢记号数（网页提示「其中 N 处渐快渐慢」用）。与
// tempoChangeCount 同一把尺子：只数 tick < notatedSpanEnd 的折叠记号，末小节
// 之后那段 rit. 没有谱行承载，不算（v1.284.0）。
int tempoRampCount(const MidiData& data);

// ---- 速度标记（渐快渐慢的折叠）----
//
// DAW 里的渐慢 / 渐快在 MIDI 里不是一条曲线，而是**几十个连续的 set_tempo
// 事件**（自动化节点通常每 1/16 ~ 1 拍一个）。这些点对时间轴换算是必需的
// ——TempoTimeline 全靠它们才能算准秒数——但**不能一个个写进谱面**：
//
//   - 旧页眉取前 5 个变化点，一段渐慢直接变成
//     「♩=120 → 120(第3小节) → 116(第3小节) → 113(第3小节) → …」，
//     五条全指同一小节，读者拿不到任何信息；
//   - HTML 每个小节起点采样一次速度，渐慢段每小节都冒出一个 ♩=，
//     满屏都是没有意义的数字；
//   - MusicXML 反过来只在「tick 正好等于小节线」时才写 <metronome>，
//     而渐变节点几乎不可能落在小节线上，于是整段渐慢在导出的谱里**彻底消失**。
//
// 乐谱的正确写法只有一个记号：`rit.` / `accel.`。所以这里把事件序列收敛成
// 「谱面上该有的那几个记号」，时间轴仍用原始事件表精确换算。这就是本项目
// 一贯的分层：事件表是播放的真相，输出层只挑该显示的。
enum class TempoMarkKind {
    Step,          // 阶跃变速：♩=90
    Accelerando,   // 渐快：accel. A→B
    Ritardando,    // 渐慢：rit. A→B
};

struct TempoMark {
    long tick = 0;        // 生效位置（渐变取第一个节点的 tick）
    long endTick = 0;     // 渐变结束 tick；Step 时等于 tick
    int bpm = 0;          // 起点速度
    int toBpm = 0;        // 终点速度；Step 时等于 bpm
    TempoMarkKind kind = TempoMarkKind::Step;
    int pointCount = 1;   // 由多少个 set_tempo 事件收敛而来（供测试与诊断）
};

// 把 set_tempo 序列折叠成谱面标记。判据：
//   - 相邻两点间隔 <= 1 拍（division tick）算同一次速度变化；
//   - 一簇里 >=3 点、单调、且总跨度 >= 5% 才算渐变（渐快 / 渐慢）；
//   - 其余（单点阶跃、两点、来回抖动、跨度太小）一律退化成 Step 取簇末速度
//     ——宁可写成 `♩=N` 也不要给谱面撒一个假的 rit.。
// 曲首速度恒为独立的 Step，所以「从头开始渐慢」会得到 ♩=120 + rit. 120→60。
std::vector<TempoMark> tempoMarksOf(const MidiData& data);

// ---- 歌词对齐结果 ----
// 一个字落在哪个音上、以及它「唱」了几个音。noteCount >= 2 就是一字多音
// （melisma）：HTML 要画连音线，MusicXML 要写 syllabic=begin/middle/end 与 <slur>。
// 这段判定原先只活在 HTML 渲染器里，导出 MusicXML 时整份歌词都丢了。
struct LyricPlacement {
    std::string text;       // 单字
    long tick = 0;          // 起始音头
    long spanEnd = 0;       // 覆盖区间右端（不含）：下一个字 / 下一行的起点
    int noteCount = 1;      // 区间内的音头数
    long lastNoteTick = 0;  // 区间内最后一个音头
};

struct LyricAssignment {
    // 音头 tick -> 该字的起始信息（只有起始音上有条目）
    std::map<long, LyricPlacement> at;
    // noteCount >= 2 的组，按 tick 升序
    std::vector<LyricPlacement> melismas;

    // 落位统计（v1.113.0）：铺排时到底有多少字找到了音头。
    // 铺排有两条静默丢字的路径——一行字多于这段旋律的音头数时，多出来的字
    // 直接 break；同戳多行均分后某一行一个音头都没分到（a1 <= a0）时整行
    // continue。两者都不会崩、也不报错，用户只看到谱子少了半句，控制台却
    // 照样说「歌词已加载: N 行」。三个输出层与 CLI 都读这份计数。
    size_t charsTotal = 0;   // 参与铺排的字数（含挂不上的）
    size_t charsPlaced = 0;  // 真正落到音头上的字数
    size_t linesEmpty = 0;   // 一个音头都没分到的整行（只统计 LRC 行）
    size_t charsSkipped() const {
        return charsTotal > charsPlaced ? charsTotal - charsPlaced : 0;
    }

    // 任意 tick 落在哪个一字多音组里：返回 melismas 下标 + 1，0 表示不在。
    // 传延长段（`-`）的 tick 也能命中，连音线才不会在长音中间断掉。
    int groupAt(long tick) const {
        for (size_t i = 0; i < melismas.size(); i++)
            if (tick >= melismas[i].tick && tick < melismas[i].spanEnd) return (int)i + 1;
        return 0;
    }
    bool empty() const { return at.empty(); }
};

// 把 LRC 行按「行内音数均匀分布」铺到旋律轨上。
// n > m（音多于字）时第 i 个字落在第 floor(i*n/m) 个音上，剩下的音由这个字
// 拖着唱；n <= m 时一音一字，多出来的字没有音可挂。
// mainTrack 由 pickMelodyTrack 给出；传 -1 或空行返回空结果。
// 三个输出层必须共用它，否则会出现「网页有连音线、导入 MuseScore 却没有词」。
LyricAssignment assignLyrics(const MidiData& data,
                             const std::vector<LyricLine>& lines,
                             int mainTrack);

// ---- MIDI 内置歌词（0x05 lyric meta） ----
// 和 LRC 是两种东西：LRC 只有「一行词从哪一刻开始」，字要靠行内音数均分；
// 内置歌词每个事件自带精确 tick，通常一个事件就是一个音节。把它转成 LyricLine
// 再走 assignLyrics，会把这份精确对齐抹平，还会把相邻音节粘成一个词。
// 所以单开一条通路，最终仍产出 LyricAssignment，输出层不必区分来源。
struct MidiSyllable {
    long tick = 0;
    std::string text;   // 已规整的单个音节（中文单字 / 英文单词）
    long spanEnd = 0;   // 本批音节共享的右端；0 = 直到曲终
};

// 规整 0x05 事件流。各家 DAW / 卡拉 OK 文件的事实约定：
//   "-"、"_"、空串、纯空白      一字多音的延续，不产生新音节（前一个字自然拖长）
//   "/"、"\"、CR/LF             换行或分隔，不产生新音节
//   "@" 开头                    @KMIDI / @TITLE 这类文件元数据，跳过
//   "+" 前缀                    续行标记，去掉后保留内容
// 中文按字拆、连续 ASCII 字母按词拆（"Hello" 是一个音节而不是五个），
// 标点与空白不占音节。同 tick 的多个事件合成一批，共享 spanEnd。
std::vector<MidiSyllable> normalizeMidiLyrics(const MidiData& data);

// 0x05 歌词分散在多轨时的取用结果。
//
// 一个文件里出现两条歌词轨是常事：卡拉 OK 文件把第一段词、第二段词各放一轨；
// 也有伴奏轨拿 0x05 存和弦名。旧实现按 tick 把所有轨的事件合并成一行，得到
// 「春夜来风雨声花落」这种交错乱码，音节数还会翻倍。现在只取有效音节最多的
// 那一条轨（并列时取轨号小的），其余整轨忽略并记下丢了多少。
struct LyricTrackPick {
    int track = -1;            // 实际取用的轨；-1 = 没有可用歌词
    int syllables = 0;         // 该轨的有效音节数
    int droppedTracks = 0;     // 被忽略的其它歌词轨数
    int droppedSyllables = 0;  // 被忽略的音节数
};
LyricTrackPick pickMidiLyricTrack(const MidiData& data);

// 每条轨各自的有效音节数（只列真能唱的轨，元数据轨不占位），按轨号升序。
// 「哪条轨有词、有几字」只有一份口径：取轨（pickMidiLyricTrack）、
// 提示（midiLyricHint）、命令行与网页都从它出发。
std::vector<std::pair<int, int>> lyricSyllablesByTrack(const MidiData& data);

// 「（另 1 轨的 10 个音节已忽略）」，没有可忽略的轨时返回空串。
std::string droppedLyricNote(const MidiData& data);

// 一句内置歌词体检提示，网页与命令行共用：
//   全曲都无词        -> 「此文件没有内置歌词」
//   selectedTrack < 0 -> 「此文件自带 10 个歌词音节（轨 1）…」+ 忽略说明
//   所选轨有词        -> 「轨 1 自带 10 个歌词音节…」，别的轨注明不参与
//   所选轨无词        -> 点明词在哪条轨、怎么才能用上
// useMidiLyrics=false  -> 「已忽略 MIDI 内置歌词: N 个事件」，与 CLI --no-midi-lyrics
//                        同口径；关掉了就绝不能再叫用户「把轨道选回自动才会用上」。
// 传进来的 data 必须是「全曲解析」（没按轨过滤），否则所选轨以外的信息已经
// 在解析层丢掉了，最后一种情形就只剩「没有内置歌词」这一句错话可说。
// externalLyricsActive=true 表示页面/调用方这次真的在用外部歌词：此时内置
// 歌词无论在哪条轨都不会参与，提示必须说「已让位」，绝不能再说「把轨道
// 选回自动才会用上」——照做只会改掉旋律轨，内置歌词仍然不会生效（v1.192）。
// 默认值让旧调用点行为不变。
// renderedLyricEvents（v1.292.0 起，v1.295.0 扩到「无可唱音节」）：
// 关掉内置歌词时「已忽略 N 个事件」的 N、以及开着却一个可唱音节都没有时
// 「N 条事件里没有可唱音节」的 N，都必须由调用方按**当前渲染口径**给出
// （当前选轨 / format 2 当前段，且未经渲染开关清空）。data 是全曲解析，
// 只用来回答「词在哪条轨」，直接拿 data.midiLyrics.size() 会把别的轨、
// 别的独立序列里的事件也数进去：多轨样本 CLI 选轨 0/1 报 2/3，网页若数
// 全曲就会一律报 5。默认 -1 表示沿用 data 自身的事件数，旧调用点行为
// 逐字节不变。
// builtinLyricsInScope（v1.293.0）：「外部歌词优先，MIDI 内置歌词已让位」
// 同样只问当前渲染口径：format 2 默认只转第一段、或选到没有歌词的轨时，
// 全曲里别处的词根本没参与渲染，说「已让位」等于凭空造出一个被挤掉的词。
// 默认 true 让旧调用点行为逐字节不变。
// renderedLyricSyllables（v1.298.0）：当前渲染范围里**可唱音节**数，同样在
// 渲染管线清空 midiLyrics 之前取。上面的 counts 来自全曲 data，只用来回答
// 「词在哪条轨」；若所选轨 / 当前段只有 @KMIDI 与延续符这类不可唱事件、
// 而别的轨有真词，counts 非空会让「N 条事件里没有可唱音节」这一支永远走不到，
// 网页于是说「此轨没有歌词」并劝用户选回自动（照做也印不出那些事件）。
// 默认 -1 表示沿用 counts 的空/非空，旧调用点行为逐字节不变。
std::string midiLyricHint(const MidiData& data, int selectedTrack,
                          bool useMidiLyrics = true,
                          bool externalLyricsActive = false,
                          const LyricAssignment* placement = nullptr,
                          int renderedLyricEvents = -1,
                          bool builtinLyricsInScope = true,
                          int renderedLyricSyllables = -1);

// 内置歌词在当前渲染口径下挂上几个字（v1.285.0）：页眉与网页提示栏共用。
// selectedTrack < 0 时按 pickMelodyTrack 定旋律轨，否则只看所选轨。
// 传进来的 data 必须是渲染用的那一份（已过量化 / 渲染开关 / 按轨过滤 /
// format 2 取段），否则量化把两个音头并成一个后，提示仍会说所有字都挂上了。
LyricAssignment midiLyricPlacement(const MidiData& data, int selectedTrack);

// 外部歌词真正采用时的一句话：「外部歌词优先，MIDI 内置歌词已让位」。
// CLI 与网页 lyric_info 共用同一句，避免命令行说了让位、网页却把
// midi_lyric_info 的「自带 N 个音节」与「按 LRC 解析 N 字」并列却不解释
// 谁生效。传进来的 data 必须已经按 useMidiLyrics 开关清过 midiLyrics：
// 关掉内置歌词时不能再声称有词让位。没有内置歌词时返回空串。
std::string externalLyricYieldHint(const MidiData& data);

// 按精确 tick 对齐：一批音节吸附到 [tick, spanEnd) 内真实存在的旋律音头，
// 单音节批次就覆盖整段（这正是一字多音），多字批次在段内均分。
LyricAssignment assignMidiLyrics(const MidiData& data, int mainTrack);

// 内置歌词事件所在的轨道（format 1 且事件全在同一条有音符的轨上才可信）。
// format 0 只有一条轨、歌词分散在多轨、或歌词轨没有音符时都返回 -1。
int midiLyricTrack(const MidiData& data);

enum class LyricSource { None, External, Midi };
LyricSource lyricSourceOf(const MidiData& data, const std::vector<LyricLine>* external);

// 页眉/控制台用的来源说明，如 "歌词：MIDI 内置（12 字）"；无词时返回空串。
// externalFormat：外部歌词实际按哪种格式解析（LRC / JSON），页眉来源标注
// 用（v1.286.0）。默认 Lrc 只为兼容旧调用方；真实入口按实际解析器传。
std::string lyricSourceLabel(const MidiData& data,
                             const std::vector<LyricLine>* external,
                             LyricFormat externalFormat = LyricFormat::Lrc);

// 三个输出层唯一入口：显式给的 LRC 优先，没有就自动回退到 MIDI 内置歌词。
// 用户把 data.midiLyrics 清空（CLI 的 --no-midi-lyrics）即可彻底关掉回退。
LyricAssignment resolveLyrics(const MidiData& data,
                              const std::vector<LyricLine>* external,
                              int mainTrack);

// 和弦标记
//
// name 是谱面显示用的字符串（文本 / HTML 直接印它）；其余三个字段是给
// MusicXML 的 <harmony> 用的结构化信息——把「显示名」反解析成根音/类型
// 既脆弱又要把 m7b5、C/E 这类写法再拆一遍，不如在检测时就一并给出。
struct ChordMark {
    long startTick = 0;
    std::string name;            // 如 "C", "Am", "G7", "C/E", "Bm7b5"
    int rootPc = -1;             // 根音音级 0..11（绝对音高），-1 = 未知
    std::string kind;            // MusicXML <kind> 标准值，如 "major" / "half-diminished"
    std::string kindText;        // <kind text="..."> 的显示后缀，如 "m7b5" / "7sus4"
    int bassPc = -1;             // 转位低音音级，-1 = 原位（或低音不是和弦音）
};

// 单条轨道的特征，供旋律轨判定使用
struct TrackProfile {
    int track = -1;
    size_t noteCount = 0;
    size_t onsetCount = 0;        // 不同音头的个数
    double polyphony = 1.0;       // 每个音头的平均发声音数（1 表示单声部）
    size_t distinctPitches = 0;
    int minPitch = 0;
    int maxPitch = 0;
    double avgPitch = 0;
    bool lyricAligned = false;    // 歌词行首能否落在该轨的音符上
    double score = 0;
};

// 统计每条轨道的特征
std::vector<TrackProfile> profileTracks(const MidiData& data,
                                       const std::vector<LyricLine>* lyrics = nullptr);

// 判定哪条轨道是旋律轨。
//
// 旧实现在四个地方各自写了一遍"音符最多的轨就是旋律轨"。真实编曲工程里音符最多
// 的那条轨几乎永远是鼓或柱式和弦伴奏，于是歌词和和弦标记全挂到伴奏上，主旋律
// 反而被当成伴奏。现在改成按证据强弱打分：
//   1) 歌词行首与音符对齐（最强证据）
//   2) 单音率——旋律是单声部，柱式和弦的复音数远大于 1
//   3) 音高丰富度与音域——贝斯也是单声部，但音域窄、音高种类少
//   4) 音符数只作微调
// 返回 -1 表示没有可用轨道。
int pickMelodyTrack(const MidiData& data, const std::vector<LyricLine>* lyrics = nullptr);

// 速度摘要（变速曲目会列出每次变化及其小节）
std::string tempoSummary(const MidiData& data);

// ---- 声部 / 乐器标注 ----
// GM 音色号(0..127) -> 乐器名。常用乐器给中文译名（钢琴/长笛/二胡风格等），
// 其余回落到 GM 标准英文全名。中文曲 MIDI 常把笛子/古筝/二胡映射到 Flute/Harp/
// Tremolo Strings 等通用音色，所以中文译名只覆盖标准 GM 集，不臆造民族乐器名。
std::string gmInstrumentName(int prog);

// GM Level 1 打击乐键位号(35..81) -> 中文鼓件名。同族键位共用一名（35/36 都叫
// 底鼓、38/40 都叫军鼓），让诊断按「有哪些鼓」聚合而不是按厂家键位拆碎；
// 表外音高回落到「鼓件 N」，不臆造名字。鼓件音高不是音级，绝不能走乐器名表。
std::string gmDrumName(int note);

// 每条「含音符」声部轨的代表音色号：按该轨音符最多的逻辑通道，在该轨首音
// 那一刻用 programAt() 从音色时间轴取值（中途 0xC0 换乐器的曲子取首音乐器，
// 没有时间轴记录时回退到 channelProgram）。跳过打击乐通道 9，查不到返回 -1。
// 谱面页眉（listParts）与 --list-tracks 诊断必须共用这一张表，否则两处各算
// 一套就会分叉：诊断读「最后一个音色」、谱面读「首音音色」，同一条轨给出
// 两种互相矛盾的乐器名。
std::map<int, int> partPrograms(const MidiData& data);

// 列出所有「含音符」的声部（跳过打击乐通道 9）。返回 (声部名, 乐器名)，
// 声部名取轨道名（0x03），没有就回落到「轨 N」；乐器名来自 partPrograms()，
// 查不到则空串。
std::vector<std::pair<std::string, std::string>> listParts(const MidiData& data);

// 页眉用的声部摘要，如 "声部：Vocal·钢琴, Piano·钢琴"；没有可标注的声部时返回空串。
std::string partSummary(const MidiData& data);

// ---- 轨道诊断（CLI --list-tracks 与网页轨道下拉框共用一份） ----
// 两处过去各算一套：CLI 数 data.notes 里的 track、网页直接读 MThd 的 16 位
// 轨数。文件头那个数字常常是错的（导出器合并轨后忘了改、16 位溢出成 0、
// 下载被截断），于是同一份文件在命令行里是「共 0 轨」，在网页上连一个
// 轨选项都没有，而 --track 3 明明还能转出 Bass 声部。
// 结构里的 index 一律以「真实解析到的 MTrk 块」为界（MidiData::trackCount）。
struct TrackSummary {
    int index = 0;
    std::string name;       // 0x03 轨名，没有就是空串
    int notes = 0;          // 音数（留在谱面里的音，含下面 drumKept 那几个）
    // 通道 10 上的 note-on 数。**这是分类，不是丢弃数**：GS/XG 的 SysEx 把
    // 通道 10 恢复成普通乐器时，这些音照样进谱面（见 drumDropped）。旧注释
    // 直接写「被跳过的鼓件音」，三处读者就都当成了丢弃数——网页下拉框于是
    // 对着一条全是钢琴音的轨说「跳过鼓件」（v1.233 修）。
    int drumNotes = 0;
    // 上面那批鼓通道音里**真正被丢掉**的个数；留下的那部分已是 s.notes 的
    // 一部分。诊断只说「跳过 N」时必须读这个字段，不能拿 drumNotes 代替。
    int drumDropped = 0;
    int lyrics = 0;         // MIDI 内置歌词字数
    int program = -1;       // 主导音色号（-1 = 没有 0xC0 记录）
    std::string instrument; // program 对应的 GM 名，查不到为空串
    // 这条轨实际用到的逻辑通道（通道号, note-on 数），按通道号升序。
    // 一条轨混多个通道时，乐器名只能代表主导通道，--track N 也切不开——
    // 诊断必须把这层结构说出来，否则用户无法解释「同一条轨里两种乐器」。
    std::vector<std::pair<int, int>> channels;
    // 每条通道在它**首个音符时刻**的 GM 乐器名（通道号, 名字），按通道号升序。
    // 没有 0xC0 记录、或鼓通道没有 GM 旋律音色名时不列。多通道轨只有
    // 「通道 0,1」而不说各是什么乐器，用户没法解释谱面里第二件乐器从哪来。
    std::vector<std::pair<int, std::string>> channelInstruments;
    // 这条轨被跳过的鼓件（中文名, 次数），按次数降序、同次数按名字升序。
    // 解析层只按音高计数，名字在这里统一映射，CLI / WASM / 空轨提示共用一份。
    std::vector<std::pair<std::string, int>> drumInstruments;
};
std::vector<TrackSummary> trackSummaries(const MidiData& data);

// 把上面的鼓件表压成一句短清单。maxItems 之后还有种类时末尾加「等」；
// withCount=true 出「底鼓 64, 军鼓 64」（CLI / 网页），false 出「底鼓、军鼓」
// （空轨提示）。没有鼓件时返回空串，调用方据此决定要不要多印一行。
std::string drumInstrumentList(const TrackSummary& s, size_t maxItems = 4,
                               bool withCount = true);

// ---- 自由文本的显示安全（轨名 0x03 / 段落名 0x06 / 歌词） ----
// 这三类东西是**文件内容**，不是可信字面量。旧版把它们原样拼进三端：
//   * 命令行：轨名里的 `\n` 把「一行一轨」的诊断表撕成两行；`ESC[31m`
//     这类 ANSI 序列到终端上会直接改颜色、清屏、改窗口标题（终端转义注入）。
//   * HTML：ESC / 0x01 这类 C0 原样进了页面源码（解析器会静默丢弃，
//     但页面里就是多了几个不可见字节，也是 U+FFFD 之外的另一类脏字节）。
//   * MusicXML：C0 会让整份文件不再是合法 XML —— 这一端早就在丢，只是
//     另外两端没跟上，同一份文件三种口径。
//
// 现在统一成两条口径：
//   dropControlChars()   文档输出（文本谱 / HTML / MusicXML）用：**丢掉**无法
//                        承载的控制字符（C0 除 \t \n \r，以及 DEL）。文档是
//                        给人看的原文，不该塞进「\x01」这种噪声。
//   escapeForTerminal()  诊断输出用：转成**看得见的**写法（\n \" \\ \xNN），
//                        因为它要回答「这个名字里到底有什么」。顺带按字符数
//                        截断超长名字（0 表示不截断），一张表才不会被一个
//                        几百字符的名字撑爆。
std::string dropControlChars(const std::string& s);
std::string escapeForTerminal(const std::string& s, size_t maxChars = 0);

// 页眉谱名显示口径（v1.322.0，#134）：文本谱页眉、HTML <h3>、MusicXML
// <part-name>、SVG partname 四处共用——先 dropControlChars，再把任意空白串
// （换行 / TAB / 连续空格）压成一个空格并去首尾。名字是文件内容，四处各
// 写一套折叠就会给出不同形状。SVG 在这一串之上再按像素宽度截断。
std::string displayName(const std::string& s);

// 文本谱专用：段落名（0x06 marker）是文件内容，会被拼进 `[名字] ` 这种行内
// 标记里。文本谱用 '|' 当小节线、'[' ']' 当标记定界符、换行当行分隔，段落名
// 一旦含这些字符（DAW 里 "Verse|Chorus" 这类写法很常见）就会撞上语法：
//   * '|' 被自检当成小节线切开，两段都认不出，于是「核对 0 小节却宣布守恒」
//     的假通过；读谱人也会把它当真的小节线。
//   * ']' 让 stripMarks 提前收尾，剩下的字漏进拍数解析，整行被判不守恒。
// 这里把这些结构字符折叠成视觉等价的全角形式（｜ ［ ］），换行折成空格：
// 名字仍然看得懂，但不再有语法含义。只作用于文本谱的段落名写入点——HTML /
// MusicXML 各有 htmlEscape / xmlEscape，'|' 在它们里面没有特殊含义，
// 不调用本函数，所以既有素材三端输出一个字节都不变。
std::string escapeForTextScore(const std::string& s);

// ---- 「这条轨没有旋律音符，但别处有」（CLI --track / 网页段落选择） ----
// 按轨过滤后 MidiData 里只剩这一条轨，别的轨的音符已经不在，说不出「旋律在
// 哪条轨」。所以 data 必须是**全曲**解析结果，track 是用户选的那条轨。
//
// 返回一句话（不带句号），三种情形：只报「该轨里有什么」（鼓件音 / 歌词音节）、
// 只报「旋律在哪条轨」、两者都有；轨道确实什么都没有且别处也没音符时返回空串，
// 由调用方沿用原来的说法。
std::string emptyTrackHint(const MidiData& data, int track);

// ---- 小节网格 ----
// 「tick -> 小节」的换算分散在文本 / HTML / MusicXML 三个输出里，弱起一进来
// 就得三处同时改，否则谱面一半对一半错。统一收进这个结构体。
//
// 后来又发现拍号也能中途变（4/4 转 3/4 再转 6/8），固定 barLen 除法同样全错。
// 所以网格不再是「一个常量 + 取模」，而是解析阶段就铺出一张逐小节的边界表：
// starts[i] 是第 i 小节起点 tick，sigs[i] 是这一小节生效的拍号。
struct BarGrid {
    // 小节表尾之外最多再外推多少小节。畸形文件的巨额 tick 不再把 barIndex
    // 放大到千万级（见 barIndex 内的注释）；正常文件的小节表覆盖全曲，用不到。
    static constexpr long kMaxExtrapBars = 8;

    long barLen = 1920;   // 曲首小节长度（无变拍号时全曲都是它）
    long pickup = 0;      // 弱起小节长度 tick（0 = 没有弱起）
    int beatsPerBar = 4;  // 曲首每小节拍数
    long tailBarLen = 1920;  // 边界表尾之后外推用的小节长

    std::vector<long> starts;            // 每个小节的起点 tick
    std::vector<TimeSignature> sigs;     // 每个小节生效的拍号（与 starts 等长）

    long barIndex(long tick) const {
        if (starts.empty()) return barIndexAt(tick, barLen, pickup);  // 兜底：老行为
        if (tick <= starts.front()) return 0;
        auto it = std::upper_bound(starts.begin(), starts.end(), tick);
        long idx = (long)(it - starts.begin()) - 1;
        if (it == starts.end()) {   // 超出表尾：按最后一段长度线性外推
            long tb = tailBarLen > 0 ? tailBarLen : barLen;
            if (tb > 0) {
                long extra = (tick - starts.back()) / tb;
                // 防御：畸形 delta-time 可把累计 tick 推到数十亿（单条事件的
                // VLQ delta 上限就有 2^28-1）。若无上限外推，下面的小节号会
                // 变成上千万，调用方「补空小节」「逐小节取样」的循环随即
                // 跑上千万次——HTML 生成从毫秒级卡到十余秒、产出上百 MB，
                // 网页版（WASM）直接整页冻结。正常文件的小节表本已铺到
                // songEnd+1 小节，这条分支只对「被 20000 小节上限截断的异常
                // 文件」生效，故封顶不改变任何正常输出。
                if (extra > kMaxExtrapBars) extra = kMaxExtrapBars;
                idx += extra;
            }
        }
        return idx;
    }

    long barStart(long bar) const {
        if (starts.empty()) return barStartTick(bar, barLen, pickup);
        if (bar <= 0) return starts.front();
        if ((size_t)bar < starts.size()) return starts[(size_t)bar];
        long tb = tailBarLen > 0 ? tailBarLen : barLen;
        if (tb <= 0) tb = 1920;
        return starts.back() + (bar - (long)starts.size() + 1) * tb;
    }

    long barEnd(long bar) const {
        if (starts.empty()) return barEndTick(bar, barLen, pickup);
        return barStart(bar + 1);
    }

    // 谱面上印出的小节号：弱起小节不编号，第一个完整小节才是 1。
    int measureNumber(long bar) const { return pickup > 0 ? (int)bar : (int)bar + 1; }

    // 一小节的实际 tick 数（弱起小节、变拍号小节都可能和 barLen 不同）
    long barSpan(long bar) const { return barEnd(bar) - barStart(bar); }

    TimeSignature sigForBar(long bar) const {
        if (sigs.empty()) return TimeSignature{4, 2, true};
        size_t i = bar <= 0 ? 0 : (size_t)bar;
        return sigs[std::min(i, sigs.size() - 1)];
    }
    int beatsForBar(long bar) const {
        int n = sigForBar(bar).numerator;
        return n > 0 ? n : 4;
    }
    // 这一小节是否刚换了拍号（页眉标注、MusicXML 重写 <time> 都用它）
    bool meterChangedAt(long bar) const {
        if (bar <= 0 || sigs.size() < 2) return false;
        return sigForBar(bar - 1).toString() != sigForBar(bar).toString();
    }
    bool hasMeterChange() const {
        for (size_t i = 1; i < sigs.size(); i++)
            if (sigs[i].toString() != sigs[0].toString()) return true;
        return false;
    }
};

BarGrid barGridOf(const MidiData& data);

// 谱面真正画到的最后位置（最后一个音所在小节的右端）。落在 >= 该 tick 的
// 速度 / 转调 / 变拍 / 段落 / 力度记号不属于任何一条谱行，摘要与声明不计入
// （v1.283.0）；没有音符时返回 LONG_MAX（没有末小节可裁）。
long notatedSpanEnd(const MidiData& data, const BarGrid& grid);

// 检测三连音: 返回每个音符是否属于三连音组
//
// grid 非空时要求一组三音落在**同一小节**内（v1.240.0）：`3(...)` 的记账是
// 「组内每个音头 = 1/3 拍」，组被小节线切开时前半截只剩一部分 tick，印出
// 拍数必然多算。四端（文本 / HTML / MusicXML / 文本自检）必须传同一张网格，
// 否则同一份 MIDI 在三端会得到不同的三连音分组。
std::vector<bool> detectTriplets(const std::vector<NoteEvent>& notes, int division,
                                const BarGrid* grid = nullptr);


// ---- 调性 map（中途转调） ----
// 简谱是首调记谱：调一变，同一段旋律的唱名就得整体重算。旧实现全曲只有
// 一个 KeyEstimate，解析出来的 0x59 又只留最后一个，于是「前 1=C、副歌
// 转 1=D」的文件前半首数字全错。
//
// 和 BarGrid 一样的思路：把「当前调性」抽象成按 tick 查表的对象，三个输出
// 层不再各自持有常量。转调点一律吸附到所在小节的起点，避免一个小节里
// 前半用旧调、后半用新调（简谱歌本的转调标记都落在小节线上）。
struct KeyChange {
    long tick = 0;        // 生效 tick（已吸附到小节起点）
    KeyEstimate key;      // 该点起生效的调性（按 base 平移后的绝对调性）
    int delta = 0;        // 相对曲首首调 do 的半音偏移
    std::string label;    // "1=D"
};

class KeyMap {
public:
    KeyMap() = default;
    // data 提供 0x59 序列；base 是「曲首调性」，可以来自 estimateKey 的
    // 自动/MIDI 调号识别，也可以是用户 --key 手工指定。
    KeyMap(const MidiData& data, const KeyEstimate& base);

    KeyEstimate at(long tick) const;
    KeyEstimate keyAtBar(long bar, const BarGrid& grid) const {
        return at(grid.barStart(bar));
    }
    // 这一小节是否刚转调（页眉外的谱面标记、MusicXML 重写 <key> 都用它）
    bool keyChangedAtBar(long bar, const BarGrid& grid) const;

    bool hasChange() const { return !changes_.empty(); }
    const std::vector<KeyChange>& changes() const { return changes_; }
    KeyEstimate base() const { return base_; }

    // 页眉摘要，如 "1=C 大调 → 1=D(第5小节) → 1=F(第9小节)"；
    // 没有转调时就是 keyDescription(base)。
    std::string summary(const BarGrid& grid) const;

private:
    KeyEstimate base_;
    std::vector<KeyChange> changes_;
};

// 实质性的转调点（按 tick 排序，已去重复声明、去掉与当前生效调号相同的）。
// 空 = 全曲同一个调。只反映 0x59 事件表，未按谱面范围/小节吸附折算。
std::vector<KeySigPoint> keyChangesOf(const MidiData& data);

// 谱面实印的转调点数：与 KeyMap / 页眉转调链 / 每行「转 1=X」是同一份结果
// （已按 notatedSpanEnd 裁掉末小节之后、吸附到小节线、同小节合并、去掉相对
// 前一档同音级的 no-op）。CLI「转调 N 处」与网页提示共用它。旧版直接数
// keyChangesOf() 的原始事件：同小节 C→G→C 吸附后实印 0 处却报「转调 2 处」，
// 末小节之后的转调网页也照报（v1.284.0）。
size_t keyModulationCount(const MidiData& data);

// 实质性的拍号变化（已按 tick 排序、去掉多轨重复声明、去掉曲首那一个）。
// 空 = 全曲同一个拍号。
std::vector<TimeSigPoint> meterChangesOf(const MidiData& data);

// 拍号变化摘要，如 "4/4 → 3/4(第3小节) → 6/8(第5小节)"；无变化时返回曲首拍号。
std::string meterSummary(const MidiData& data);

// 弱起（anacrusis）小节长度，单位 tick；0 表示判不出弱起。
//
// 判定只用硬证据，宁可漏判也不误判——判错的代价是整份谱子的小节线全错，
// 而漏判时用户还能用 --pickup N 手动指定：
//   1) 曲子必须从 tick 0 直接起唱。开头若干小节空白是前奏休止，不是弱起；
//   2) 全曲最后一个音的收尾必须落在小节线上。弱起的总长是 P + N*小节长，
//      于是「末音位置 mod 小节长」就是弱起长度，四舍五入到整拍；
//   3) 弱起之后那一拍必须真有音起，否则只是长音停在小节中间（最常见的误判）。
// 三条都成立时，弱起长度没有第二种解释，才敢用。
long detectPickupTicks(const MidiData& data);

// 实际要用的弱起长度：data.pickupTicks >= 0 时直接用它（手动覆盖），
// 否则走 detectPickupTicks（自动）。
long effectivePickupTicks(const MidiData& data);

// 弱起的人类可读说明，如 "弱起 1 拍"；没有弱起时返回空串。
// 文本谱头与 HTML 页眉共用，判错了用户一眼能看出来并去改 --pickup。
std::string pickupLabel(const MidiData& data);

// --pickup 手动值的合法性：弱起必须严格短于整个小节（0 < 拍数 < 分子）。
// 返回空串表示合法，否则返回直接送给用户看的中文原因。
//
// 为什么要有这个函数：越界的弱起值（比如 4/4 里 --pickup 4 / 99）会被
// barGridOf 当成「没有弱起」悄悄钳成 0，谱面因此不留下任何痕迹；而命令行
// 那侧只拿 effectivePickupTicks() > 0 做判断，仍会打出一行「（手动指定）」，
// 用户看到的是一个没有内容的空壳提示，完全不知道自己的参数被丢掉了。
// 判定抽到库里才能单测——它只依赖拍号的分子，与 division 无关。
std::string pickupArgError(double beats, const TimeSignature& sig);

// 把「弱起选项」落到 MidiData.pickupTicks 上的唯一入口，CLI 的
// --pickup/--no-pickup 与网页端的弱起下拉共用，保证三端口径一致。
// noPickup：明确关闭弱起（--no-pickup / 网页「无弱起」），此时忽略 beats。
// beats < 0：不覆盖（保持自动判定）；beats >= 0：手动指定拍数（含 0——
// CLI 的 --pickup 0 要报错引导改用 --no-pickup，不能与关闭语义混为一谈；
// 越界返回给用户的中文原因，不修改数据）。
// 返回值同 pickupArgError：空串表示成功，否则是直接显示的原因。
std::string applyPickupOption(MidiData& data, double beats, bool noPickup);

// 和声窗长度（tick）：4/4 半小节、6/8 附点四分、3/4 整小节
long chordWindowTicks(const MidiData& data);

// 从MIDI数据中检测和弦（按和声窗，相邻同名合并）。
// lyrics 与三个输出层选旋律轨用同一份证据：歌词改选人声轨后，和声统计
// 也必须排除人声轨，否则人声经过音会把和弦名算歪（v1.186.0）。
std::vector<ChordMark> detectChords(const MidiData& data, const KeyEstimate& key,
                                    const std::vector<LyricLine>* lyrics = nullptr);

// ---- 演奏表情（力度 / 渐强渐弱 / 断音 / 重音 / 滑音 / 颤音 / 段落）----
//
// 这些数据在解析层早就有了（CC11、note-on velocity、pitch bend、0x06
// marker），但只有 CC11 被文本谱和 HTML 各写了一遍粗糙的 dynAt()，
// MusicXML 完全没有；velocity、弯音、marker 则一条都没进过谱面。
// 三个输出层各写一套的后果是「网页有力度、导出 MuseScore 却没有」。
//
// ExpressionMap 把判定收成唯一权威：构造一次，三个输出层只读结果。
// 判据全部是硬证据（数值阈值），且**只在真的检出事件时才输出**——
// 一份什么表情数据都没有的合成 MIDI，谱面与上一版逐字节一致。
enum class BendMark { None = 0, SlideUp = 1, SlideDown = 2, Trill = 3 };

// 挂在谱面「标记行」的事件：力度档位、渐强/渐弱起止、段落名。
struct ExpressionMark {
    long tick = 0;
    // CC11/CC7 的档位与渐变楔形是通道级演奏表情：伴奏轨的渐强不能
    // 印到旋律谱上。channel = -1 表示全局（0x06 段落名，每行谱都印）。
    int channel = -1;
    std::string dynamic;      // "pp"/"p"/"mp"/"mf"/"f"/"ff"，空 = 此处无变化
    int wedge = 0;            // +1 渐强起点 / -1 渐弱起点 / 0 无
    bool wedgeStop = false;   // 渐强渐弱的终点
    std::string section;      // 0x06 marker 的原文

    bool empty() const {
        return dynamic.empty() && wedge == 0 && !wedgeStop && section.empty();
    }
};

// 挂在单个音头上的演奏法。断音与重音可以同时成立，所以不用枚举。
struct NoteExpression {
    bool staccato = false;
    bool staccatissimo = false;
    bool accent = false;
    BendMark bend = BendMark::None;
    int gracePitch = -1;   // >=0 表示本音前面带一个倚音（MIDI 音号），-1 表示无
    // 倚音自己的时间窗（tick）。弯音必须按它发声那一刻算，不能借主音的窗口：
    // 倚音结束后、主音前落下的弯音不属于倚音（v1.213.0）。
    long graceTicks = 0;
    long graceTicksEnd = 0;

    bool any() const {
        return staccato || staccatissimo || accent ||
               bend != BendMark::None || gracePitch >= 0;
    }
    bool hasGrace() const { return gracePitch >= 0; }
    std::string symbol() const;  // 文本谱用的紧凑标记，如 "▼>"、"↗"
};

// 倚音音高走**它自己**的弯音窗口 [graceTicks, graceTicksEnd]，与主音用
// [startTicks, startTicks+durationTicks] 完全同一口径。旧版拿主音前的窗口
// 猜，倚音结束之后才落下的弯音会被算到倚音头上，三端谱面与试听分叉
// （v1.185.0 修正裸音号，v1.213.0 修正窗口）。
// 无倚音返回原值；无弯音或偏移不足半音时同样原值返回。
int correctedGracePitch(const NoteExpression& ne, const MidiData& data,
                        int channel);

class ExpressionMap {
public:
    ExpressionMap() = default;
    explicit ExpressionMap(const MidiData& data);

    bool enabled() const { return enabled_; }

    // 某 tick、某通道当前生效的力度档位。沿用旧 dynAt 的六档阈值，
    // 保证已有 CC11 素材的谱面不因这次重构而变样。
    std::string dynamicAt(long tick, int channel) const;

    // 某音头、某通道的演奏法；没有则返回全 false 的对象。
    // 键里必须带通道：旋律和伴奏常有同一 tick 的音头，只按 tick 索引会让
    // 伴奏「继承」旋律的滑音/断音记号（真实压力素材里踩到过）。
    NoteExpression noteAt(long tick, int channel) const;

    // 某个音头本身是不是「被判定为倚音」的音（渲染时整颗跳过，改挂到主音上）。
    // 同样按 (tick, channel) 索引，避免跨通道串扰。
    bool isGraceNote(long tick, int channel) const;

    // 按 tick 升序的标记行事件；inRange 供 MusicXML 按小节取用。
    // channel >= 0 时只返回该通道与全局(-1)的标记：渐强渐弱是通道级
    // 演奏表情，伴奏轨的 cresc. 不能印到旋律谱上。传 -1 保留全量语义。
    const std::vector<ExpressionMark>& marks() const { return marks_; }
    std::vector<ExpressionMark> inRange(long from, long to, int channel = -1) const;

    // 落在 [from, to) 内、且**不属于任何渐变段**的力度档位跳变。
    // MusicXML 用它把「小节中途换档」写到真实拍位：旧实现只在小节头取样，
    // 第 2 拍从 ff 掉到 f 会被推迟到下一小节才印出来。渐变段内部的中间档位
    // （渐弱到一半的 mf/mp/p）由楔形表达，这里刻意排除，避免每个采样点都
    // 多印一个力度记号。
    //
    // atFrom（v1.275.0）说的是「from 这一 tick 上的换档算不算这一段里的记号」：
    //   false（默认）——from 是小节起点。那一档由「小节起点力度」单独印
    //     （emitBarStartDyn / emitDirections 的第一条），这里再算一次就是重复。
    //   true——from 是**段起点**，未必在小节线上。文本谱的两条「没有音头」
    //     支路（休止段、长音/延长线）都从这里进来，from 常常等于上一颗音的
    //     收尾 tick，而 DAW 正是把个接一个的 CC11 采样点画在音符收尾处：
    //     那一档既不在小节线上、也不在段内，false 会让它整条消失，最后被
    //     下一小节的小节起点顶出来——晚一整行（.probe/v1275/rest_dyn.mid）。
    // 传 true 的调用点仍需按 lastDyn 去重：from 真落在小节线上时，
    // switchToBar() 已经印过同一档位。
    std::vector<ExpressionMark> dynamicStepsInside(long from, long to, int channel,
                                                  bool atFrom = false) const;

    // "力度 3 · 渐强 1 · 断音 4 · 段落 2"；没有任何表情时返回空串。
    std::string summary() const;

    int dynamicCount() const      { return nDynamic_; }
    int crescendoCount() const    { return nCresc_; }
    int diminuendoCount() const   { return nDim_; }
    int articulationCount() const { return nArtic_; }
    int bendCount() const         { return nBend_; }
    int sectionCount() const      { return nSection_; }
    int totalCount() const {
        return nDynamic_ + nCresc_ + nDim_ + nArtic_ + nBend_ + nSection_;
    }

private:
    bool enabled_ = false;
    std::vector<DynPoint> dyn_;
    std::vector<ExpressionMark> marks_;
    std::map<std::pair<long, int>, NoteExpression> notes_;
    std::set<std::pair<long, int>> graceNotes_;  // 被判定为倚音的音头，渲染时跳过
    int nDynamic_ = 0, nCresc_ = 0, nDim_ = 0;
    int nArtic_ = 0, nBend_ = 0, nSection_ = 0;
};

// 力度档位 -> MusicXML <sound dynamics> 的百分比（用于导出时给出试听力度）。
int dynamicToMidiVolume(const std::string& dyn);

} // namespace m2j
