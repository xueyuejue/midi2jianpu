#pragma once
// midifile.hpp - 标准 MIDI 文件(SMF)解析
// 手写二进制解析，不依赖第三方库。提取音符事件、拍号、速度。
#include <cstdint>
#include <string>
#include <vector>
#include <map>

namespace m2j {

// ---- 时间轴护栏的节拍基准（v1.89）----
// 解析层的「512 小节」上限与输出层 barGridOf() 的铺表范围必须共用同一口径。
// 旧实现拿曲首拍号算 barLen，两个方向都会失配：
//   * 曲首 1/16 -> 512 小节只有 61440 tick（32 个 4/4 小节），从第 2 小节
//     起回到 4/4 的正常长曲会被整条丢弃，页眉还谎报「疑似损坏的 delta-time」；
//   * 曲首 255/1 -> cap 高达 2.5 亿 tick，输出层按 489600 tick 的 barLen
//     给每小节铺列，再变拍号到 1/256 就能铺出 20000 小节 / 49 MB HTML。
// 护栏量的是「时间长度」，不该随拍号漂移：固定按 4/4 基准小节
// （一小节 = division * 4 tick）计数。kMaxNoteBars = 256 仍是它的一半。
constexpr long kMaxTimelineBars = 512;
inline long timelineCapTicks(long division) {
    const long base = (division > 0 ? (long)division : 480L) * 4;
    return kMaxTimelineBars * base;
}

// ---- 「长曲」与「坏 delta」的分界（v1.203）----
// 截断一旦发生，页眉过去一律写「时间轴跨度异常（疑似损坏的 delta-time）」。
// 这对真正损坏的文件是对的，对**合法的长曲**却是冤判：512 个 4/4 基准小节
// 在 120BPM 下只有约 17 分钟，180BPM 的舞曲只剩约 11 分钟，一首 12 分钟的
// 快歌就会被判成坏文件。两者的区别是「跨度有多离谱」：坏 delta 由单条
// VLQ（上限 2^28-1 tick，约 140 个基准小节）累加而成，几条就冲出十万小节；
// 而真实乐曲再长也在 20000 个基准小节（4/4 @120BPM 约 11 小时）以内。
// 用 spanTicks 的实际跨度判一次，两种情形各说各的话。
constexpr long kMaxPlausibleBars = 20000;

// 单个 MIDI 音的最长时值（基准小节）。真实单音远短于此；超过就夹到界内。
// 解析层夹取与页眉诊断共用这一份，避免「夹的是 256、说的是别的数」。
constexpr long kMaxNoteBars = 256;

// 单个音符事件
struct NoteEvent {
    double startSeconds;
    double durationSeconds;
    long startTicks = 0;      // 起始 tick（用于划分小节）
    long durationTicks = 0;    // 持续 tick
    int pitch;
    int channel;
    int track;

    // note-on 力度与「量化前」的原始发声时长。
    // 演奏法（断音 / 重音）要靠这两个量判定：断音是 note-off 明显早于下一个
    // 音头，而 quantizeTiming() 会把门限衰减补回满时值；重音是力度显著高于
    // 邻音。两者都必须在量化之前留下的原始读数，否则谱面全变成连奏。
    int velocity = 96;        // 1..127
    long rawDurationTicks = 0;

    // 量化之前的**发声**区间（v1.249.0）：含踏板延长、CC120 截尾，不含记谱
    // 吸附。弯音修正按它取平均——`startTicks` / `durationTicks` 会被
    // quantizeTiming() 改写（门限还原、小节末补齐），把音尾拉到下一个记谱
    // 位置；那条尾巴并不发声，用它当窗口会把下一颗音的弯音算进来。
    // 与 rawDurationTicks 的区别：后者是「按键时长」，不含踏板共鸣，断奏 /
    // 倚音判据要的是它。两者都留，因为问的是两件事。
    long soundStartTicks = -1;     // -1 = 未记录（走 startTicks 兜底）
    long soundDurationTicks = 0;
};

// 拍号（从 MIDI 0x58 meta 事件解析）
struct TimeSignature {
    int numerator = 4;     // 分子
    int denomPow = 2;      // 分母 = 2^denomPow（2=四分音符为一拍, 3=八分, 1=二分）
    bool valid = false;

    int beatsPerBar() const { return numerator; }
    double barLengthTicks(long division) const {
        double oneBeat = division * 4.0 / (1 << denomPow);
        return oneBeat * numerator;
    }
    std::string toString() const {
        return std::to_string(numerator) + "/" +
               std::to_string(1 << denomPow);
    }

    // 连梁 / 减时线的分组边长（tick）：单拍子取一拍（1/分母），复拍子取
    // 附点拍（3 个 1/分母，6/8 就是附点四分）。分子能被 3 整除且分母 >= 8
    // 视为复拍子——否则 6/8 / 9/8 / 12/8 会算成「每个八分各一拍」，六个音
    // 全都落在不同的拍上，连一条梁都画不出来。3/8 同理按整小节一组。
    long beamUnitTicks(long division) const {
        const int denom = 1 << denomPow;
        const long unit = division * 4 / (denom > 0 ? denom : 1);
        if (denom >= 8 && numerator > 0 && numerator % 3 == 0) return unit * 3;
        return unit;
    }
};

// 调号（从 MIDI 0x59 meta 事件解析）
struct KeySignature {
    int sharpsFlats = 0;   // 升号数(正)或降号数(负), -7..+7
    bool isMinor = false;
    bool valid = false;
};

// 力度变化点（从 CC 0x0B Expression 解析）
// channel 用于把力度限定在所属轨道，避免伴奏的力度串到旋律轨
struct DynPoint {
    long tick;
    int value;
    int channel = 0;
    // 同一 tick 的先后由文件中的控制器顺序决定：CC121 之后的显式 CC11
    // 必须盖过复位点，CC7 主音量也不能冒充 Expression。kind: 0=CC11,
    // 1=CC7, 2=CC121 回满点；seq 是控制器事件序号。
    int seq = 0;
    int kind = 0;
};

// 速度变化点（从 0x51 set_tempo 解析）
struct TempoPoint {
    long tick;
    double bpm;  // 每分钟拍数
};

// 拍号变化点（从 0x58 time_signature 解析）
//
// 旧实现每次都用最后一次 0x58 覆盖 out.timeSig，于是「前 4/4、后 3/4」的曲子
// 整份谱子都按 3/4 划小节线，还连带把弱起判错。拍号和速度一样是一张 map，
// 必须按 tick 记全；timeSig 字段只表示「曲首拍号」，供不需要逐小节的近似计算用。
struct TimeSigPoint {
    long tick;
    TimeSignature sig;
};

// 调号变化点（从 0x59 key_signature 解析）
//
// 旧实现每读到一个 0x59 就覆盖 out.keySig，于是「前 1=C、副歌转 1=D」的
// 曲子整份谱子都按最后一个调号换算唱名：前半首的数字全错。调号和拍号、
// 速度一样是一张按 tick 排序的 map；keySig 字段只表示「曲首调号」。
struct KeySigPoint {
    long tick;
    KeySignature sig;
};

// ---- 控制器事件（0xB0）----
// 过去 0xB0 分支只认 CC11（表情）与 RPN，其余控制器被当成「跳过两个字节」。
// 但有四类控制器直接决定谱面长什么样：
//   CC64 延音踏板：琴键抬手不等于消音，音要响到踏板抬起（或同键重新按下）；
//   CC66 持音踏板：只保持踩下那一刻正按着的键，之后新弹的音不受影响；
//   CC67 软踏板：踩下期间起音的音符力度衰减（只改 velocity，不动时值）；
//   CC120 / CC123：强制清音，是某些导出器代替 note-off 的写法；
//   CC7 主音量：与 CC11 一样是渐强渐弱的来源，只认 CC11 会整段丢掉力度。
// seq 是文件里的出现顺序；同一 tick 上多个事件要靠它定序（跨轨时 tick 相同）。
struct PedalPoint {
    long tick;
    int channel;
    int value;      // 原始 CC64 / CC66 / CC67 值 0..127；迟滞判定在 buildPedalRanges() 里做
    int seq;
};
struct AllNotesOffPoint {
    long tick;
    int channel;
    int seq;
};

// RPN 0x0000（弯音灵敏度）的变更点。
//
// MIDI 的弯音范围是**每通道、且可以中途改**的：通道 0 设 ±12 半音做大滑音，
// 通道 1 仍用默认 ±2 做颤音，是最常见的编曲；同一通道前一段 ±12、后一段
// 回到 ±2 也不罕见。旧实现只有一个全局 MidiData::bendRange，"最后一个 RPN
// 覆盖全曲所有通道，还会倒灌到它之前的音"，两种情形都会把音高算错一个八度。
// seq 是文件里的出现顺序：同一 tick、同一通道多次设定时后写覆盖先写。
struct BendRangePoint {
    long tick;
    int channel;
    double semitones;
    int seq;
};

// 音色设定点（0xC0 Program Change + 它之前的 CC0 / CC32 Bank Select）。
//
// 旧实现只往 channelProgram[channel] 写最后一个音色号，于是一首曲子中途换
// 乐器时，前半首的声部也被标成最后那件乐器；CC0 / CC32 更是整段跳过，
// 而 Yamaha XG 正是用 Bank MSB 127 把任意 part 切成鼓组。这里按
// (tick, 逻辑通道) 记全完整音色状态，鼓判定与乐器名一律按时间轴查询。
struct ProgramPoint {
    long tick;
    int channel;
    int program;      // 0..127
    int bankMsb = 0;  // CC0；127 = XG 鼓组
    int bankLsb = 0;  // CC32
    bool drum = false;
    int seq = 0;
};

// 弯音轮事件（从 0xE0 解析，14位值，中心8192）
struct PitchBendPoint {
    long tick;
    int value;          // 0-16383, 8192=无弯音
    int channel = 0;    // 所属通道，避免不同乐器互相干扰
    // 这条弯音生效时的范围（半音）。解析层按 (通道, tick) 从
    // MidiData::bendRanges 解算后写死，四个输出层一律读它，不再各自乘全局量。
    double range = 2.0;
};

// CC121（Reset All Controllers）把弯音轮归中的**复位信号**。
// 它不是一条 0xE0 弯音位置：同 tick 内若有真实弯音事件，那条才是音头处
// 生效的值；把归中塞进 pitchBends 会让它参与区间均值，把满弯抹成半值。
// 只在「区间内一条真实弯音都没有」时，保持值回退才读这张表。
struct BendResetPoint {
    long tick;
    int channel;
};

// CC121（Reset All Controllers）把 CC11 Expression 回满 127 的复位信号。
// 与 BendResetPoint 同理：它不是一条普通 CC11 电平值，不能无条件并进
// dynamics——没有写过 CC11 的通道凭空注入 127 会冒出一个不存在的 [ff]。
// 只有「该通道此前确有 CC11、且此刻不是 127」才在语义阶段注入回满点；
// CC7 主音量不在 CC121 的复位之列，通道触后在本产品没有读者。
struct ExpressionResetPoint {
    long tick;
    int channel;
    int seq = 0;   // 与 DynPoint::seq 同一把尺，同 tick 分先后
};

// 歌词事件（从 MIDI 0x05 lyric 解析）
//
// track 记下事件所在的轨道：format 1 的卡拉 OK 文件通常把歌词放在人声轨上，
// 这是「哪条轨是旋律」最硬的证据（比按音符数/单音率猜可靠得多）。
// format 0 只有一个轨道，这个字段恒为 0，下游要先确认存在多条轨才敢用。
struct LyricEvent {
    long tick;
    std::string text;
    int track = -1;
};

// 文本事件（从 MIDI 0x01 text 解析）
struct TextEvent {
    long tick;
    std::string text;
};

// 标记事件（从 MIDI 0x06 marker 解析）
struct MarkerEvent {
    long tick;
    std::string text;
};

// 解析结果
struct MidiData {
    int division = 480;

    // ---- 文件头 MThd 的三个字段 ----
    // 过去这一段是整块跳过的，于是两个「头字段级」的错误一直存在：
    //   1) SMPTE 时间基准（division 高字节为负）被当成无符号 PPQ 读成 59176，
    //      一首 16 拍的曲子被压进 1 小节，还被拆成 3 个假声部；
    //   2) format 2 的多条轨其实是**各自独立的序列**，合并到同一时间轴后
    //      两段音乐互相错位、同拍音被当成和弦。
    // format: 0=单轨，1=多轨同一首，2=多轨各自独立。
    int format = 1;
    // 真实解析到的 MTrk 块数（以文件里实际存在的块为准），不是头里那个数字。
    // 两者常常不一致：导出器合并轨后忘了改头、16 位计数写溢出成 0 或 0xFFFF、
    // 文件下载到一半被截断……解析器本来就不靠这个数字工作（它逐个 chunk 走，
    // 遇到非 MTrk 就跳过、长度字段不对就按 EOT 锚点重同步），所以诊断与网页
    // 的轨道下拉框也必须按真实块数来报，否则「共 0 轨」之下还能 --track 3。
    int trackCount = 0;
    int headerTrackCount = 0;   // MThd 里写的 16 位轨数，只用来提示两者不一致
    int rawDivision = 480;      // 文件里原始的 16 位 division（含 SMPTE 标志位）

    bool smpte = false;         // division 高字节为负 → SMPTE 时间基准
    int smpteFps = 0;           // 24 / 25 / 29（29.97 丢帧）/ 30
    int smpteTicksPerFrame = 0;

    // format 2 的取舍结果：共几段独立序列、实际转换的是哪一轨。
    int format2SequenceCount = 0;
    int format2UsedTrack = -1;

    std::vector<NoteEvent> notes;
    double tempo = 500000.0;
    TimeSignature timeSig;
    KeySignature keySig;
    std::vector<DynPoint> dynamics;
    std::vector<TempoPoint> tempoChanges;
    std::vector<TimeSigPoint> timeSigChanges;  // 0x58 全序列；timeSig = 曲首那一个
    std::vector<KeySigPoint> keySigChanges;    // 0x59 全序列；keySig = 曲首那一个
    std::vector<PitchBendPoint> pitchBends;
    std::vector<BendResetPoint> bendResets;   // CC121 归中（只被保持值回退读）
    std::vector<ExpressionResetPoint> expressionResets;  // CC121 回满 CC11=127
    int cc121ExpressionResets = 0;            // 实际注入 dynamics 的回满点数
    // 文件里没有任何 RPN 设定时的兜底范围（半音）。谱面计算一律读
    // PitchBendPoint::range；手动构造 MidiData 时改这个字段仍会作为默认值生效。
    double bendRange = 2.0;
    std::vector<BendRangePoint> bendRanges;   // RPN 0x0000 变更序列（按 tick/seq 排序）
    int bendRangeEvents = 0;                 // 设定次数
    int bendRangeChannels = 0;              // 涉及的通道数
    std::map<int, std::string> trackNames;  // 轨道名称(0x03 meta)
    std::map<int, int> channelProgram;      // 通道 -> GM 音色号(0..127)，0xC0 解析得到
    std::vector<LyricEvent> midiLyrics;     // MIDI内置歌词(0x05 meta)
    std::vector<TextEvent> textEvents;      // 文本事件(0x01 meta)
    std::vector<MarkerEvent> markers;       // 标记事件(0x06 meta)

    // 控制器语义修正的统计。解析完所有轨之后统一处理（踏板可能写在另一条轨上，
    // 逐轨即时处理会读乱时间顺序），这里记下「谱面被动过什么」，
    // 供 CLI / HTML 页眉 / WASM 三处如实说明。
    int pedalEvents = 0;           // CC64 事件数（踩下 + 抬起）
    int pedalExtendedNotes = 0;    // 因延音踏板补长的音符数
    int sostenutoEvents = 0;       // CC66 事件数（踩下 + 抬起）
    int sostenutoExtendedNotes = 0;// 踩下瞬间正按着、被持音踏板保持的音符数
    int softPedalEvents = 0;       // CC67 事件数（踩下 + 抬起）
    int softPedalNotes = 0;        // 软踏板踩下期间起音、力度被衰减的音符数
    double softPedalScale = 0.7;   // CC67 软踏板力度衰减系数（0~1）。0 = 完全关闭（连事件计数都不记），
                                   // 1 = 不衰减；介于两者之间是用户指定的「踩下左踏板后击弦变轻」幅度。
                                   // 命令行 --soft-pedal-scale / --no-soft-pedal、网页软踏板强度下拉共用。
    int allNotesOffEvents = 0;     // CC120 / CC123 事件数
    int allNotesOffTrimmed = 0;    // 被清音事件截尾的音符数
    int cc7Dynamics = 0;           // 由 CC7 主音量补入力度表的点数

    // running status 被系统事件取消后，仍有导出器继续省略状态字节。严格按
    // SMF 规范这些字节是坏数据，直接跳过会让整条轨从该处起错位、音符凭空
    // 消失；这里按「上一条通道消息的状态」宽容补回，并记下补了几处。
    int runningStatusRecovered = 0;

    // 轨道数据被截断：MTrk 声明的结尾越过文件实际字节（下载不完整、导出器
    // 写错长度），或轨尾只剩半个事件。解析一律停在 buffer 末尾，绝不越过
    // d+size 读相邻内存——那会凭空解析出幻影音符与乱码歌词。合法文件里
    // 这两项恒为 0，既有输出逐字节不变。
    int truncatedTracks = 0;          // 声明结尾越过文件末尾的轨道数
    int truncatedEvents = 0;          // 因数据不完整被丢弃的事件数

    // chunk 级边界修复：DAW 私有扩展块、以及写错的 MTrk 长度字段。
    // 合法 SMF 里这两项恒为 0，页眉不会多出任何字。
    int skippedChunks = 0;            // 按声明长度跳过的非 MTrk 扩展块数
    int resyncedTracks = 0;           // 靠 EOT 锚点重定位边界的轨道数

    // 时间轴跨度保护：畸形 delta-time（单条 VLQ 上限 2^28-1，多轨累计可达
    // 数十亿 tick）能把音符推到数亿 tick 之外，note-on / note-off 被这段坏
    // delta 拉到两端就拼出一条「幽灵长音」。下游按小节切分、补空小节都是
    // O(小节数)，于是一份 300 字节的坏文件也能让 HTML 生成卡到十余秒、产出
    // 上百 MB，网页版（WASM）整页冻结。解析末尾按「512 小节」硬上限截断：
    // 越界音符丢弃、尾巴越界的音符夹到界内。任何真实简谱都远在 512 小节内，
    // 合法文件此项恒为 0，输出逐字节不变。
    int timelineClamped = 0;          // 因时间轴跨度异常被丢弃 / 截断的音符数

    // v1.86：同一道闸还要管住「非音符事件」。v1.85 只夹 notes，于是
    // marker / 歌词 / CC11 / 变速 / 变拍号 / 转调等落在数亿 tick 上的事件
    // 会原样留在事件表里：一份只有 1 小节 4 个音的正常谱，页眉却谎报
    // 「拍号 4/4 → 3/4(第11小节)」「♩=120 → 256」「1=C → 1=D」，还凭空
    // 统计出段落 / 力度 / 转调，HTML 播放器的 tempo 表也混入巨额 tick。
    // 现在按同一个 512 小节上限把这些点事件一并丢弃并如实提示。
    int timelineEventsDropped = 0;    // 因时间轴跨度异常被丢弃的非音符事件数

    // 源文件真实的时间轴跨度（tick，各轨取最大值）。
    // 解析循环里的 absTick 会被夹到 4×cap（防 32 位翻负），夹过之后
    // 「9 个坏 delta 累到 21 亿」与「一首 3 小时的曲子」看起来一模一样，
    // 页眉只能猜。这里单独用 64 位累加、只供诊断使用，让「长曲」与
    // 「坏 delta」能靠跨度分开，不必二选一地冤枉其中一方（v1.203）。
    long long spanTicks = 0;

    // SMF 的 FF 21 01 pp（MIDI Port / Cable Number）与 FF 20 01 cc（Channel
    // Prefix）。端口是「(port, channel) 二元组」的一部分：port 0 ch0 和
    // port 1 ch0 是两台设备上的两件乐器，踏板 / 弯音范围 / 力度 / 音色都
    // 不能串。解析层把逻辑通道编码成 port * 16 + ch，port 0 时与旧值完全
    // 相同，所以没有端口声明的文件逐字节零回归。端口不跨轨继承（轨首重置）。
    // FF 20 按规范只影响其后的 meta / SysEx 关联到哪个通道，**不**重定向
    // 通道消息，所以这里只记录、不拿它改写 channel。
    int midiPortEvents = 0;        // FF 21 声明次数
    int midiPortCount = 0;         // 实际用到的端口数（含默认的 0）
    int midiPortMax = 0;           // 最大端口号
    int channelPrefixEvents = 0;   // FF 20 声明次数

    // MIDI 通道 10（channel index 9）是打击乐专用通道：音高代表底鼓/军鼓/踩镲
    // 这些鼓件，而不是音级。简谱没有对应的记法，把它当旋律转出来只会得到
    // `1,, #4,, #6,,` 这种垃圾，并且会因为音符数最多而抢走「旋律轨」身份。
    // 所以解析阶段就丢弃，这里只留下数量供 CLI 提示用户。
    int drumNotesSkipped = 0;

    // 各轨的鼓件音计数，按轨统计：默认鼓通道 9 的 note-on 在解析阶段计入，
    // GS/XG 用 SysEx / Bank 切出来的非默认鼓通道鼓件音则在鼓过滤时补记。
    // `--list-tracks` 用它把鼓轨在轨道列表里标出来；普通转换不读它，零回归。
    std::map<int, int> drumNotesByTrack;

    // 逐轨**真正丢弃**的鼓件音数（鼓过滤的 remove_if 里逐颗记一笔）。
    // drumNotesByTrack 是「这批音在鼓通道上」的分类数：GS/XG 的 SysEx 把
    // 通道 10 恢复成普通乐器时，那些音照样进谱面，分类数却不减。诊断层要
    // 说「跳过多少」必须读这一个——拿分类数当丢弃数会把还留在谱面里的音
    // 说成丢掉（v1.233：网页下拉框对着一条全是钢琴音的轨写「跳过鼓件」）。
    std::map<int, int> drumDroppedByTrack;

    // 逐轨的鼓件音高分布（轨 -> 鼓件音高 -> note-on 数）。光有上面的总数，
    // `--list-tracks` 只能说「跳过 192 鼓件音」，用户分不清丢的是底鼓还是镲片；
    // 这里按音高记全，诊断层用 gmDrumName() 映射成中文鼓名再聚合。只在解析
    // 阶段多记一个 map 计数，转换输出不读它，既有谱面逐字节不变。
    std::map<int, std::map<int, int>> drumPitchesByTrack;

    // 每条轨实际用到的逻辑通道（轨 -> 通道 -> note-on 数）。一条轨混多个
    // 通道是常态：format 0 的导出器把整首曲子塞进一条轨，DAW 也常把
    // 主旋律与伴奏放同一条轨的不同通道。转换层按通道拆声部，但 --track N
    // 只能按轨隔离——不把这层结构说出来，用户看不出「为什么 8 个音里
    // 有 4 个是小提琴的」。鼓件音也计入（否则纯鼓轨会显示成没有通道）。
    std::map<int, std::map<int, int>> channelNotesByTrack;

    // ---- 0xF0 SysEx 里的鼓模式（Roland GS / Yamaha XG）----
    // GS/XG 允许把任意 part 指定为节奏声部（鼓），也允许把通道 10 改回普通
    // 乐器；GM/GS/XG Reset 则把整台音源恢复成「只有通道 10 是鼓」。这三件事
    // 都写在 SysEx 数据里，过去整段跳过，于是非通道 10 的鼓件音高会被当成
    // 旋律输出。设定按 (逻辑通道, tick) 生效，端口隔离同样适用于它。
    int sysExEvents = 0;              // F0 开头的 SysEx 包总数
    int sysExModeEvents = 0;          // GS/XG part mode 设定数
    int sysExResetEvents = 0;         // GM/GS/XG Reset 数
    int sysExDrumChannels = 0;        // 被 SysEx 指定为鼓的逻辑通道数
    int sysExNormalChannels = 0;      // 被 SysEx 改回普通乐器的逻辑通道数
    int sysExDrumNotesSkipped = 0;    // 因 SysEx 鼓设定丢掉的音符数

    // ---- CC0 / CC32 Bank Select 与 0xC0 Program Change 的时间轴 ----
    // 旧实现忽略 CC0 / CC32，只把最后一个 program 号写进 channelProgram，
    // 于是 XG 鼓组库（Bank MSB 127）指定的鼓通道被当旋律、中途换音色的
    // 曲子整首都标成最后一件乐器。programTimeline 按 (tick, 逻辑通道) 记全。
    std::vector<ProgramPoint> programTimeline;
    int bankSelectEvents = 0;        // CC0 / CC32 事件数
    int programChangeEvents = 0;     // 0xC0 事件数
    int bankModeEvents = 0;          // 由 Bank Select 触发的鼓组切换数
    int bankDrumChannels = 0;        // 被 Bank MSB 127 设为鼓的逻辑通道数
    int programSwitchChannels = 0;   // 中途换过音色的通道数

    // 弱起（anacrusis）小节长度，单位 tick；-1 表示自动判定（见 notation.hpp
    // 的 detectPickupTicks），0 表示明确没有弱起。
    //
    // 大量歌本里的曲子是从弱拍进唱的（「| 5 5 | 1 - - - 」的 5 5），MIDI 里这些
    // 音就从 tick 0 开始，第一小节天然不满。若照 `tick / barLen` 划小节线，
    // 整条网格会整体左移，谱面上每一小节的重音都落到第 4 拍，小节线也全部错位。
    long pickupTicks = -1;

    // 是否应用中途转调（0x59 map）。CLI 的 --no-key-changes 把它关掉，
    // 但事件表本身保留——调号还要用来判曲首调性，清空数据会把两件事搅在一起。
    bool applyKeyChanges = true;

    // 是否启用「五声调式宫音校正」（见 notation.hpp 的 detectPentatonic）。
    // 只影响没有 0x59 调号、需要自动猜调的文件；CLI --no-pentatonic 关掉它，
    // 网页上是同名复选框。事件表本身不受影响。
    bool usePentatonic = true;

    // 是否把力度 / 断音 / 滑音 / 段落标记写进谱面。CLI --no-dynamics 关掉，
    // 网页上是「力度与演奏法」复选框。关掉只影响输出层，事件表仍完整保留。
    bool useDynamics = true;

    // ---- --track / 网页段落选择 ----
    // 旧实现只在 main.cpp 末尾按 track 丢音符：歌词、CC11 / CC7、踏板、
    // 清音、弯音事件表仍来自全部轨，而且踏板 / 力度等语义修正在解析阶段
    // 就已经用全轨数据改过时值了，等返回再丢音符根本救不回来。现在把
    // 轨号一路传进 parseBuffer，在语义修正之前统一隔离。
    int selectedTrack = -1;        // 实际隔离的轨号；-1 表示全部轨
    int trackFilteredNotes = 0;    // 因按轨隔离丢掉的音符数
};

// ---- 时间轴（tick <-> 秒）----
// 一段恒定速度的区间：从 tick 起、该点对应的真实秒数、以及本段的
// 每四分音符微秒数。按 tick 升序，segments[0].tick 恒为 0。
struct TempoSegment {
    long tick = 0;
    double seconds = 0.0;
    double usPerQuarter = 500000.0;
};

// 按当前 tempoChanges / division 重算每个音符的 startSeconds / durationSeconds。
// 解析层与「试听数据」共用：量化改过 tick 后必须重算，否则耳朵听到的还是旧时值。
void recomputeSeconds(MidiData& data);

// 把 set_tempo 序列编译成一张可双向查询的时间轴。
//
// LRC 歌词的时间戳是「真实秒」，而谱面里一切都是 tick。原先 LRC 解析用
// 固定的 `60/bpm` 做秒 -> tick，变速曲目的后半段会整体错位（120→60 BPM
// 时两小节后能差出整整一小节）。音符秒数的换算早就按分段做了，但那段
// 逻辑藏在 recomputeSeconds 的局部 lambda 里，外面复用不到。现在抽出来，
// 让音符秒数、LRC 歌词、以及任何将来看时间的功能共用同一张表。
class TempoTimeline {
public:
    TempoTimeline() = default;  // 120 BPM，division 480
    TempoTimeline(const std::vector<TempoPoint>& changes, int division);
    explicit TempoTimeline(const MidiData& data);

    double tickToSeconds(long tick) const;   // 支持负 tick / 越过末段外推
    // 反解，四舍五入到整数 tick；超出 long 值域时饱和到端点，绝不环绕成负数。
    long secondsToTick(double seconds) const;
    // 有界反解：换算结果落在 long 值域内才写 out 并返回 true。外部歌词的
    // 时间字段（LRC 秒 / [offset:] / JSON start_beat）可能离谱到 1e12 秒以上，
    // 旧版 llround + 32 位截断会把 tick 绕成负数，歌词被静默挂到曲首。
    // v1.100.0 起解析层用这个入口把越界行显式丢弃。
    bool secondsToTickChecked(double seconds, long& out) const;
    int changeCount() const { return (int)segments_.size() - 1; }  // 实质变速点数
    int division() const { return division_; }
    const std::vector<TempoSegment>& segments() const { return segments_; }

private:
    std::vector<TempoSegment> segments_{{0, 0.0, 500000.0}};
    int division_ = 480;
};

// ---- 小节网格 ----
// 有弱起时，bar 0 是那半截不完整的小节，完整小节从 1 起算；没有弱起时
// bar 0 就是第 1 小节。所有「tick -> 小节」的换算都必须走这三个函数，
// 否则弱起谱面会一半对一半错。
inline long barIndexAt(long tick, long barLen, long pickupTicks) {
    if (barLen <= 0) return 0;
    if (tick <= 0) return 0;
    if (pickupTicks <= 0) return tick / barLen;
    if (tick < pickupTicks) return 0;
    return 1 + (tick - pickupTicks) / barLen;
}

inline long barStartTick(long bar, long barLen, long pickupTicks) {
    if (bar <= 0) return 0;
    if (pickupTicks > 0) return pickupTicks + (bar - 1) * barLen;
    return bar * barLen;
}

inline long barEndTick(long bar, long barLen, long pickupTicks) {
    if (pickupTicks > 0) {
        if (bar <= 0) return pickupTicks;
        return pickupTicks + bar * barLen;
    }
    return (bar + 1) * barLen;
}

// keepAllFormat2 只对 format 2 文件有意义：默认只保留第一条含音符的序列
// （其余轨属别的曲子），传 true 则原样保留全部轨——CLI 的 --track 要靠它
// 才能选到第 2 段以后。
//
// trackFilter >= 0 时只保留该轨的**演奏事件**（音符 / 歌词 / CC11 / CC7 /
// CC64 / CC120-123 / 弯音）。全局音源设定——set_tempo、拍号、调号、
// SysEx 鼓模式、Bank / Program、RPN、marker——仍按整份文件读取，因为它们
// 几乎总写在 conductor / setup 轨上。默认 -1 表示全部轨，输出与旧版一致。
bool loadMidiFile(const std::string& path, MidiData& out,
                  bool keepAllFormat2 = false, int trackFilter = -1);

// 从内存加载MIDI
bool loadMidiFromMemory(const uint8_t* data, size_t size, MidiData& out,
                        bool keepAllFormat2 = false, int trackFilter = -1);

// ---- 文件头的一句话说明（CLI 提示 / HTML 页眉 / WASM 共用）----
// 普通 PPQ 文件返回空串，调用方不必判断。
// SMPTE：「SMPTE 25 fps × 40 tick → 500 tick/拍（按 ♩=120 折算）」
std::string timeBaseLabel(const MidiData& data);
// format 2：「format 2（多个独立序列）：共 2 段，只转换第 2 轨「SongA」」
// 控制器语义提示：延音踏板 / 强制清音 / CC7 主音量各改了多少东西。
// 没有触发任何一项时返回空串。
std::string controllerLabel(const MidiData& data);
// 弯音范围：RPN 0x0000 的设定次数、涉及的通道数与实际半音数。
// 没有 RPN 时返回空串。
std::string bendRangeLabel(const MidiData& data);
// 省略状态字节：被系统事件取消 running status 后宽容补回的处数。
// 没有补回时返回空串。
std::string runningStatusLabel(const MidiData& data);
// MIDI Port / Channel Prefix：声明次数、端口数，以及「相同通道号跨端口已隔离」。
// 文件里没有这两类 meta 时返回空串。
std::string portLabel(const MidiData& data);
// SysEx 鼓模式：GS/XG 指定了哪些鼓通道、Reset 恢复了默认、跳过了多少鼓件音。
// 文件里没有这类 SysEx 时返回空串。
std::string sysExLabel(const MidiData& data);
// 音色库 / 音色设定：Bank Select 次数、XG 鼓组通道、中途换音色的通道。
// 普通 GM 文件只有 0xC0、没有 CC0/CC32 时返回空串，保证既有谱面页眉
// 逐字节不变。
std::string bankLabel(const MidiData& data);
// 按轨隔离：--track / 网页段落选择实际留下了哪一轨、丢了多少音符。
// 没有指定轨时返回空串，保证普通文件的页眉逐字节不变。
std::string trackLabel(const MidiData& data);
// 损坏 / 截断文件：说明只按实际读到的字节生成谱面，避免用户把缺失的
// 后半首当成转换器的 bug。正常文件返回空串。
std::string truncationLabel(const MidiData& data);
// 返回 channel 在 tick 时刻生效的 GM 音色号；没有时间轴记录时回退
// channelProgram，两处都没有则返回 -1。
int programAt(const MidiData& data, int channel, long tick);

std::string formatLabel(const MidiData& data);

} // namespace m2j
