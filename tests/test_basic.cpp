// test_basic.cpp - 核心逻辑单元测试
// 覆盖：音高->简谱、八度基准、升降号、时值后缀、三连音、调性识别、
//       和弦检测、同音合并、MusicXML 相关的基础数据结构、
//       鼓轨过滤、旋律轨判定、变速（tempo map）换算、内置歌词规整、
//       拍号 map 与逐小节网格、调号 map（中途转调 / KeyMap）、
//       五声调式（宫商角徵羽）宫音判定与校正、tempo map 时间轴与 LRC 对齐、
//       SysEx 里的 GS/XG 鼓模式与 GM/GS/XG Reset、--track 按轨隔离、
//       截断 / 损坏 MIDI 的边界安全、SMF chunk 级边界重同步、
//       MusicXML 休止符时值与 <type>/<dot/> 的严格一致。
#include "midi2jianpu/notation.hpp"
#include "midi2jianpu/musicxml_writer.hpp"
#include "midi2jianpu/staff_svg.hpp"
#include "midi2jianpu/html_writer.hpp"
#include "midi2jianpu/xml_verify.hpp"
#include "midi2jianpu/text_verify.hpp"
#include "../src/text_encoding.hpp"
#include "../src/cli_args.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <string>
#include <utility>
#include <vector>

// ---------------------------------------------------------------------------
// 最小 SMF 构造器：只用来喂给解析器做回归测试，不追求功能完整。
// 用内存构造而不是读 .mid 文件，单元测试才能不依赖 fixture 生成脚本。
// ---------------------------------------------------------------------------
static void put32(std::vector<uint8_t>& v, uint32_t x) {
    v.push_back(uint8_t(x >> 24)); v.push_back(uint8_t(x >> 16));
    v.push_back(uint8_t(x >> 8));  v.push_back(uint8_t(x));
}
static void put16(std::vector<uint8_t>& v, uint16_t x) {
    v.push_back(uint8_t(x >> 8)); v.push_back(uint8_t(x));
}
static void putVlq(std::vector<uint8_t>& v, uint32_t n) {
    uint8_t buf[4];
    int i = 0;
    buf[i++] = (uint8_t)(n & 0x7F);
    while ((n >>= 7) != 0) buf[i++] = (uint8_t)((n & 0x7F) | 0x80);
    while (i--) v.push_back(buf[i]);
}

static std::vector<uint8_t> ev(std::initializer_list<int> bytes) {
    std::vector<uint8_t> v;
    for (int b : bytes) v.push_back((uint8_t)b);
    return v;
}

struct SmfTrack {
    std::vector<std::pair<long, std::vector<uint8_t>>> events;
    void at(long tick, std::vector<uint8_t> bytes) { events.push_back({tick, std::move(bytes)}); }
};

// format 与 division 都要能自定义：division 传 0xE728 就是 SMPTE 25fps×40，
// format 传 2 就是「多条互相独立的序列」。
static std::vector<uint8_t> buildSmfFmt(int format, int ntrks, int division,
                                       std::vector<SmfTrack> tracks) {
    std::vector<uint8_t> out;
    const char hdr[] = {'M','T','h','d'};
    out.insert(out.end(), hdr, hdr + 4);
    put32(out, 6);
    put16(out, (uint16_t)format);
    put16(out, (uint16_t)ntrks);
    put16(out, (uint16_t)division);

    for (auto& tr : tracks) {
        std::stable_sort(tr.events.begin(), tr.events.end(),
                         [](const std::pair<long, std::vector<uint8_t>>& a,
                            const std::pair<long, std::vector<uint8_t>>& b) {
                             return a.first < b.first;
                         });
        std::vector<uint8_t> body;
        long last = 0;
        for (auto& e : tr.events) {
            putVlq(body, (uint32_t)(e.first - last));
            body.insert(body.end(), e.second.begin(), e.second.end());
            last = e.first;
        }
        putVlq(body, 0);
        body.push_back(0xFF); body.push_back(0x2F); body.push_back(0x00);

        const char trk[] = {'M','T','r','k'};
        out.insert(out.end(), trk, trk + 4);
        put32(out, (uint32_t)body.size());
        out.insert(out.end(), body.begin(), body.end());
    }
    return out;
}

static std::vector<uint8_t> buildSmf(int ntrks, int division, std::vector<SmfTrack> tracks) {
    return buildSmfFmt(1, ntrks, division, std::move(tracks));
}

static int failures = 0;
static int total = 0;

// 统计子串出现次数：多处断言用它确认「标志只写一次 / 每个档位都写出来」。
// 局部同名 lambda 会遮蔽它，不影响既有用例。
static size_t occurrences(const std::string& s, const std::string& sub) {
    size_t c = 0, p = 0;
    while ((p = s.find(sub, p)) != std::string::npos) { c++; p += sub.size(); }
    return c;
}

// HTML 的 <div class="meta"> 是文件面板提示：v1.237 起它会说出 CC121
// 复位信号，因此「复位样本与显式回满样本谱面逐字节相同」只能比正文。
static std::string scoreHtmlOnly(const std::string& html) {
    const std::string tag = "<div class=\"meta\">";
    const size_t a = html.find(tag);
    if (a == std::string::npos) return html;
    const size_t b = html.find("</div>", a);
    if (b == std::string::npos) return html;
    return html.substr(0, a) + html.substr(b + 6);
}

static void check(bool cond, const std::string& msg) {
    total++;
    if (cond) {
        std::cout << "  [PASS] " << msg << "\n";
    } else {
        std::cout << "  [FAIL] " << msg << "\n";
        failures++;
    }
}

int main() {
    using namespace m2j;

    std::cout << "测试 pitchToJianpu (C大调, 主音C=0)\n";
    KeyEstimate cMajor{0, true};

    check(pitchToJianpu(60, cMajor) == "1",
          "C4(60) -> 1, 实际: " + pitchToJianpu(60, cMajor));
    check(pitchToJianpu(62, cMajor) == "2",
          "D4(62) -> 2");
    check(pitchToJianpu(64, cMajor) == "3",
          "E4(64) -> 3");
    check(pitchToJianpu(65, cMajor) == "4",
          "F4(65) -> 4");
    check(pitchToJianpu(67, cMajor) == "5",
          "G4(67) -> 5");
    check(pitchToJianpu(69, cMajor) == "6",
          "A4(69) -> 6");
    check(pitchToJianpu(71, cMajor) == "7",
          "B4(71) -> 7");
    check(pitchToJianpu(72, cMajor) == "1'",
          "C5(72) -> 1'");
    check(pitchToJianpu(48, cMajor) == "1,",
          "C3(48) -> 1,");
    check(pitchToJianpu(66, cMajor) == "#4",
          "F#4(66) -> #4, 实际: " + pitchToJianpu(66, cMajor));
    check(pitchToJianpu(70, cMajor) == "#6",
          "A#4(70) -> #6");

    std::cout << "测试 MIDI 音名\n";
    check(midiNoteName(60) == "C4", "60 -> C4");
    check(midiNoteName(72) == "C5", "72 -> C5");

    std::cout << "\n测试 a 小调 (主音A=9，首调记作 1=C，主音=6)\n";
    KeyEstimate aMinor{9, false};
    // 简谱用首调唱名：小调不写 1=主音，而是把关系大调的 do 记作 1。
    // a 小调的关系大调是 C，所以 1=C，主音 A 落在 6 上。
    check(keyName(aMinor) == "C", "a小调调号记作 1=C, 实际: " + keyName(aMinor));
    check(pitchToJianpu(69, aMinor) == "6",
          "A4(69) -> 6 (a小调主音，首调), 实际: " + pitchToJianpu(69, aMinor));
    check(pitchToJianpu(72, aMinor) == "1'",
          "C5(72) -> 1' (关系大调主音，高于主音所在八度), 实际: " + pitchToJianpu(72, aMinor));
    check(pitchToJianpu(76, aMinor) == "3'",
          "E5(76) -> 3' (a小调5级), 实际: " + pitchToJianpu(76, aMinor));
    check(pitchToJianpu(81, aMinor) == "6'",
          "A5(81) -> 6' (高八度主音), 实际: " + pitchToJianpu(81, aMinor));
    // 和声小调的升七级 G# 在首调里记作 #5
    check(pitchToJianpu(68, aMinor) == "#5",
          "G#4(68) -> #5 (和声小调升七级), 实际: " + pitchToJianpu(68, aMinor));
    // e 小调 -> 关系大调 G
    KeyEstimate eMinor{4, false};
    check(keyName(eMinor) == "G", "e小调调号记作 1=G, 实际: " + keyName(eMinor));
    // 主音音名与调号音名是两件事：网页选调后页眉要说「用户选了哪个调」，
    // 小调借用关系大调的 keyName 会写成「手动指定 C」，用户以为自己选错了。
    check(keyTonicName(aMinor) == "A",
          "a小调的主音音名是 A（不是调号音名 C）, 实际: " + keyTonicName(aMinor));
    check(keyTonicName(KeyEstimate{7, true}) == "G",
          "G大调的主音音名是 G, 实际: " + keyTonicName(KeyEstimate{7, true}));
    check(keyDescription(aMinor) == "1=C (A小调, 主音=6)",
          "调性描述仍按主音写小调名, 实际: " + keyDescription(aMinor));

    std::cout << "\n测试 G 大调 (主音G=7)\n";
    KeyEstimate gMajor{7, true};
    check(pitchToJianpu(67, gMajor) == "1",
          "G4(67) -> 1 (G大调主音)");
    check(pitchToJianpu(71, gMajor) == "3",
          "B4(71) -> 3 (G大调3级)");

    std::cout << "\n测试 F 大调 (主音F=5)\n";
    KeyEstimate fMajor{5, true};
    check(pitchToJianpu(65, fMajor) == "1",
          "F4(65) -> 1 (F大调主音)");
    check(pitchToJianpu(70, fMajor) == "4",
          "A#4(70) -> 4 (F大调4级), 实际: " + pitchToJianpu(70, fMajor));

    std::cout << "\n测试八度基准随调性移动（回归：主音高于C的调曾整体高一个八度）\n";
    check(pitchToJianpu(72, gMajor) == "4",
          "G大调 C5(72) -> 4（不是 4'）, 实际: " + pitchToJianpu(72, gMajor));
    check(pitchToJianpu(79, gMajor) == "1'",
          "G大调 G5(79) -> 1'");
    check(pitchToJianpu(60, gMajor) == "4,",
          "G大调 C4(60) -> 4,（低于主音一个八度）");
    check(pitchToJianpu(74, gMajor) == "5",
          "G大调 D5(74) -> 5（属音，仍在中音区）");

    std::cout << "\n测试八度边界\n";
    check(pitchToJianpu(60, cMajor) == "1", "C4中音基准");
    check(pitchToJianpu(84, cMajor) == "1''", "C6双高音");
    check(pitchToJianpu(36, cMajor) == "1,,", "C2双低音");

    std::cout << "\n测试降号写法（旧实现只会输出 #）\n";
    check(prefersFlats(fMajor), "F大调使用降号记谱");
    check(!prefersFlats(cMajor), "C大调使用升号记谱");
    check(pitchToJianpu(68, fMajor) == "b3",
          "F大调 Ab4(68) -> b3, 实际: " + pitchToJianpu(68, fMajor));
    check(keyName(KeyEstimate{10, true}) == "Bb",
          "降B大调显示为 Bb, 实际: " + keyName(KeyEstimate{10, true}));
    check(keyFifths(fMajor) == -1, "F大调调号 -1");
    check(keyFifths(cMajor) == 0, "C大调调号 0");
    check(keyFifths(aMinor) == 0, "a小调调号 0");
    check(keyFifths(KeyEstimate{2, false}) == -1, "d小调调号 -1");

    // v1.199：音级越界不再读穿常量表。WASM 导出的 keyPitch 是 JS 侧随手传的
    // int，第三方也能直接构造 KeyEstimate；音级本身是模 12 的量（同调号相差
    // 八度），所以 12 就是 C。修之前 keyFifths 的 MAJOR_FIFTHS[pc] 与 keyName
    // 的 SHARP_NAMES[pc] 都是裸下标，12 直接让网页 `Aborted()`。
    std::cout << "\n测试调性音级越界（按模12归一，不再越界查表）\n";
    check(keyName(KeyEstimate{12, true}) == keyName(KeyEstimate{0, true}) &&
          keyFifths(KeyEstimate{12, true}) == keyFifths(KeyEstimate{0, true}),
          "音级12等同0（C大调），实际: " + keyName(KeyEstimate{12, true}));
    check(keyName(KeyEstimate{13, true}) == keyName(KeyEstimate{1, true}),
          "音级13等同1，实际: " + keyName(KeyEstimate{13, true}));
    check(keyFifths(KeyEstimate{24, true}) == 0, "音级24等同0");
    check(keyName(KeyEstimate{-1, true}) == keyName(KeyEstimate{11, true}),
          "负音级也折回，-1 等同 11，实际: " + keyName(KeyEstimate{-1, true}));
    check(keyFifths(KeyEstimate{-1, false}) == keyFifths(KeyEstimate{11, false}),
          "小调负音级同理");
    check(keyFifths(KeyEstimate{100, true}) == keyFifths(KeyEstimate{4, true}) &&
          keyFifths(KeyEstimate{100, true}) >= -7 &&
          keyFifths(KeyEstimate{100, true}) <= 7,
          "音级100等同4，调号仍在 -7..7");
    check(notationDoPitchClass(KeyEstimate{2147483647, true}) == 7,
          "INT_MAX 音级折回 7（G）");

    // v1.261.0：用户写的调名拼写必须一路留到 <fifths>。旧实现只记「降号写法」，
    // --key C# 于是落回查表层印成 Db 大调（五个降号）；小调又把「主音自己的大调号」
    // 当成 <fifths>，--key Ebm 的页眉写 1=Gb（六降）而调号写 -3（c 小调三个降号）。
    std::cout << "\n测试调名拼写换算 <fifths>（v1.261.0）\n";
    // 大调：升号侧 C#=+7、F#=+6；降号侧 Gb=-6、Db=-5
    check(keyFifthsOfSharpSpelling(1) == 7, "C# 大调七个升号");
    check(keyFifthsOfSharpSpelling(6) == 6, "F# 大调六个升号");
    check(keyFifthsOfFlatSpelling(6) == -6, "Gb 大调六个降号");
    check(keyFifthsOfFlatSpelling(1) == -5, "Db 大调五个降号");
    // 升号侧写不出来的音级要退回查表（9/8/10 个升号记谱法里没有）
    check(keyFifthsOfSharpSpelling(3) == kFifthsAuto, "D# 九个升号：退回查表");
    check(keyFifthsOfSharpSpelling(8) == kFifthsAuto, "G# 八个升号：退回查表");
    check(keyFifthsOfSharpSpelling(10) == kFifthsAuto, "A# 十个升号：退回查表");
    // 小调给关系大调那一侧：Eb 小调 → Gb 六降、Bb 小调 → Db 五降、
    // C# 小调 → E 四升、A# 小调 → C# 七升
    check(keyFifthsOfSpelling(3, false, true) == -6, "Eb 小调调号 -6（不是主音侧 -3）");
    check(keyFifthsOfSpelling(10, false, true) == -5, "Bb 小调调号 -5（不是主音侧 -2）");
    check(keyFifthsOfSpelling(1, false, false) == 4, "C# 小调调号 +4");
    check(keyFifthsOfSpelling(10, false, false) == 7, "A# 小调调号 +7（关系大调 C#）");
    // 关系大调那一侧也写不出来时退回查表，页眉照实印落到的那条等音调
    // 降号表对「八降 / 九降」这类写不出来的音级本身就带着退路（回表里的较短写法），
    // 所以这里给的是具体值而不是 kFifthsAuto：Db 小调 → E(+4)、Gb 小调 → A(+3)。
    check(keyFifthsOfSpelling(1, false, true) == 4,
          "Db 小调关系大调是 Fb（八降），落到 E(+4)");
    check(keyFifthsOfSpelling(6, false, true) == 3,
          "Gb 小调关系大调是 Bbb（九降），落到 A(+3)");
    // 大调侧：不带变音的写法两侧同名，换算结果必须与查表一致
    for (int pc = 0; pc < 12; ++pc) {
        const int sharp = keyFifthsOfSharpSpelling(pc);
        const int flat = keyFifthsOfFlatSpelling(pc);
        check(sharp == kFifthsAuto || (sharp >= -7 && sharp <= 7),
              "升号侧调号落在 -7..7");
        check(flat >= -6 && flat <= 6,
              "降号侧调号落在 -6..6（七降 Cb 没有字形）");
    }
    // 页眉与调号必须同侧：这条把「1=Gb 配 <fifths>-3」那类自相矛盾钉在单测里
    const auto withHint = [](int pc, bool major, int hint) {
        KeyEstimate k;
        k.tonicPitchClass = pc;
        k.isMajor = major;
        k.fifthsHint = hint;
        return k;
    };
    check(keyName(withHint(3, false, -6)) == "Gb" &&
          keyFifths(withHint(3, false, -6)) == -6,
          "Eb 小调：页眉 1=Gb 与调号 -6 同侧");
    check(keyName(withHint(1, true, 7)) == "C#",
          "C# 大调：页眉印 C# 而不是 Db");
    // MIDI 调号事件里的七降（Cb）：调名表没有 Cb 字形，estimateKey 要折到升号侧
    // 的等音 +5，否则页眉印「1=B 大调」而 <fifths> 写着 -7，两边不是同一个调。
    MidiData sevenFlats;
    sevenFlats.keySig.valid = true;
    sevenFlats.keySig.sharpsFlats = -7;
    sevenFlats.keySig.isMinor = false;
    const KeyEstimate kSeven = estimateKey(sevenFlats);
    check(keyFifths(kSeven) == 5 && keyName(kSeven) == "B",
          "文件七降（Cb）折到升号侧等音 B(+5)，页眉与调号同侧");
    check(keyFifths(kSeven) >= -7 && keyFifths(kSeven) <= 7,
          "折回后仍在 keyFifths 的 -7..7 值域");
    check(keyName(KeyEstimate{12, false}) == keyName(KeyEstimate{0, false}),
          "小调音级12等同0");
    check(keyDescription(KeyEstimate{13, true}) == "1=Db 大调",
          "越界音级的调性描述自洽, 实际: " + keyDescription(KeyEstimate{13, true}));
    check(pitchToJianpu(60, KeyEstimate{12, true}) ==
              pitchToJianpu(60, KeyEstimate{0, true}),
          "越界音级的唱名换算与归一级一致");

    std::cout << "\n测试时值后缀\n";
    check(durationSuffix(480, 480) == "", "四分音符(1拍)");
    check(durationSuffix(240, 480) == "_", "八分音符(0.5拍)");
    check(durationSuffix(960, 480) == "-", "二分音符(2拍)");
    check(durationSuffix(1440, 480) == "--", "附点二分(3拍)");
    check(durationSuffix(1920, 480) == "---", "全音符(4拍)");
    check(durationSuffix(120, 480) == "=", "十六分音符(0.25拍)");
    check(durationSuffix(720, 480) == ".", "附点四分(1.5拍)");

    std::cout << "\n测试三连音检测\n";
    std::vector<NoteEvent> tripNotes;
    for (int i = 0; i < 3; i++) {
        NoteEvent n;
        n.startTicks = i * 160;
        n.durationTicks = 160;
        n.pitch = 60 + i;
        tripNotes.push_back(n);
    }
    auto triplets = detectTriplets(tripNotes, 480);
    check(triplets.size() == 3 && triplets[0] && triplets[1] && triplets[2],
          "3个等长160ticks音符检测为三连音");

    std::vector<NoteEvent> normalNotes;
    for (int i = 0; i < 3; i++) {
        NoteEvent n;
        n.startTicks = i * 480;
        n.durationTicks = 480;
        n.pitch = 60 + i;
        normalNotes.push_back(n);
    }
    auto notTrip = detectTriplets(normalNotes, 480);
    check(!notTrip[0], "四分音符不检测为三连音");

    // 回归：一整串八分音符曾被误判成三连音，导致整份谱子被 3( ... ) 包住
    std::vector<NoteEvent> eighthNotes;
    for (int i = 0; i < 9; i++) {
        NoteEvent n;
        n.startTicks = i * 240;
        n.durationTicks = 240;
        n.pitch = 60 + (i % 3);
        eighthNotes.push_back(n);
    }
    auto eighthTrip = detectTriplets(eighthNotes, 480);
    bool anyTrip = false;
    for (bool b : eighthTrip) if (b) anyTrip = true;
    check(!anyTrip, "八分音符连奏不检测为三连音");

    // 四分三连音：三个音平分两拍，每个 2/3 拍（320 tick @div=480）。
    // 这张表里曾经只有 1/3 体系，2/3 落不进任何一项，于是整组被当成附点
    // 八分写出去，一小节四拍的三连音印成 2.25 拍。
    std::vector<NoteEvent> quarterTrip;
    for (int i = 0; i < 3; i++) {
        NoteEvent n;
        n.startTicks = i * 320;
        n.durationTicks = 320;
        n.pitch = 60 + i;
        quarterTrip.push_back(n);
    }
    auto qt = detectTriplets(quarterTrip, 480);
    check(qt.size() == 3 && qt[0] && qt[1] && qt[2],
          "四分三连音（每个 2/3 拍）检测为三连音");

    // 附点八分 0.75 拍与 2/3 拍只差 0.083 拍，必须仍判成二分数值。
    std::vector<NoteEvent> dottedEighth;
    for (int i = 0; i < 3; i++) {
        NoteEvent n;
        n.startTicks = i * 360;
        n.durationTicks = 360;
        n.pitch = 60 + i;
        dottedEighth.push_back(n);
    }
    auto de = detectTriplets(dottedEighth, 480);
    check(!(!de.empty() && de[0]), "连续附点八分不检测为三连音");

    std::cout << "\n测试时值量化（真实录音 MIDI 的门限衰减）\n";
    {
        // 造一份"八分音符 + 门限 85%"的数据：音头间隔 480，实际时长 408
        MidiData qd;
        qd.division = 960;
        qd.timeSig = TimeSignature{4, 4};
        for (int i = 0; i < 16; i++) {
            NoteEvent n;
            n.startTicks = i * 480;
            n.durationTicks = 408;          // 0.425 拍，容易被判成附点十六分
            n.durationSeconds = 408 / 960.0 * 60.0 / 120.0;
            n.pitch = 60 + (i % 5);
            n.track = 0;
            qd.notes.push_back(n);
        }
        QuantizeReport rep = quantizeTiming(qd);
        check(rep.gate > 0.8 && rep.gate < 0.9,
              "估计出门限因子约 0.85, 实际: " + std::to_string(rep.gate));
        check(qd.notes[0].durationTicks == 480,
              "408 tick 还原为八分音符 480, 实际: "
                  + std::to_string(qd.notes[0].durationTicks));
        check(durationSuffix(qd.notes[0].durationTicks, qd.division) == "_",
              "量化后时值后缀为八分音符 _");
        check(qd.notes[1].startTicks == 480, "音头吸附到网格");
    }
    {
        // 已经是标准时值的数据不应被改动
        MidiData qd;
        qd.division = 480;
        qd.timeSig = TimeSignature{4, 4};
        for (int i = 0; i < 8; i++) {
            NoteEvent n;
            n.startTicks = i * 240;
            n.durationTicks = 240;
            n.pitch = 60;
            n.track = 0;
            qd.notes.push_back(n);
        }
        QuantizeReport rep = quantizeTiming(qd);
        check(qd.notes[0].durationTicks == 240, "规整数据量化后时长不变");
        check(qd.notes[3].startTicks == 720, "规整数据量化后音头不变");
        (void)rep;
    }

    {
        // v1.238.0：晚到的下一小节不许把上一小节的音尾拉过小节线。
        // 4/4、div=480：第一小节四颗四分音符（最后一颗收在小节线上），第二
        // 小节整体晚到 24 tick。旧实现把那颗音拉成 504 tick 去补这个洞，音尾
        // 越过小节线——第一小节凭空多印、第二小节少印，--verify 报拍数不守恒。
        MidiData qd;
        qd.division = 480;
        qd.timeSig = TimeSignature{4, 2, true};
        qd.pickupTicks = 0;                 // 关掉弱起自动判定，固定小节线
        long total = 0;
        for (int bar = 0; bar < 2; bar++) {
            for (int i = 0; i < 4; i++) {
                NoteEvent n;
                n.startTicks = bar * 1920 + i * 480 + (bar == 1 ? 24 : 0);
                n.durationTicks = 480;
                n.pitch = 60 + i;
                n.track = 0;
                total += n.durationTicks;
                qd.notes.push_back(n);
            }
        }
        quantizeTiming(qd);
        long sum = 0, crossing = 0;
        for (const auto& n : qd.notes) {
            sum += n.durationTicks;
            if (n.startTicks < 1920 && n.startTicks + n.durationTicks > 1920)
                crossing++;
        }
        check(crossing == 0, "音尾不许跨过小节线");
        check(qd.notes[4].startTicks == 1920, "晚到的音头归位到小节线");
        check(sum == total, "归位不丢时值：全曲总 tick 不变");
    }
    {
        // 负向：第二小节开头真是 1/8 拍休止（谱面写得出 `0%%`）时不许归位。
        MidiData qd;
        qd.division = 480;
        qd.timeSig = TimeSignature{4, 2, true};
        qd.pickupTicks = 0;
        for (int i = 0; i < 4; i++) {       // 第一小节满
            NoteEvent n;
            n.startTicks = i * 480;
            n.durationTicks = 480;
            n.pitch = 60 + i;
            n.track = 0;
            qd.notes.push_back(n);
        }
        for (int i = 0; i < 3; i++) {       // 第二小节从 1980 起 = 1/8 拍休止
            NoteEvent n;
            n.startTicks = 1980 + i * 480;
            n.durationTicks = 480;
            n.pitch = 55 + i;
            n.track = 0;
            qd.notes.push_back(n);
        }
        quantizeTiming(qd);
        check(qd.notes[4].startTicks == 1980,
              "真休止不归位（1/8 拍休止谱面写得出）");
    }

    std::cout << "\n测试弯音轮数据结构\n";
    MidiData testData;
    testData.pitchBends = {{0, 8192, 0}, {240, 12000, 0}, {480, 8192, 0}};
    check(testData.pitchBends.size() == 3, "弯音事件存储");
    check(testData.pitchBends[1].value == 12000, "弯音值解析");
    check(testData.pitchBends[1].channel == 0, "弯音通道字段");

    std::cout << "\n测试调性识别 (C大调特征)\n";
    {
        MidiData cMajorData;
        cMajorData.division = 480;
        // C大调音阶: C D E F G A B
        int cMajorScale[] = {0, 2, 4, 5, 7, 9, 11};
        for (int i = 0; i < 7; i++) {
            NoteEvent n;
            n.pitch = 60 + cMajorScale[i];
            n.startSeconds = i * 0.5;
            n.durationSeconds = 0.5;
            n.track = 0;
            cMajorData.notes.push_back(n);
        }
        auto key = estimateKey(cMajorData);
        check(key.tonicPitchClass == 0 && key.isMajor,
              "C大调音阶识别为C大调, 实际: " + std::to_string(key.tonicPitchClass) + (key.isMajor ? "大调" : "小调"));
    }

    std::cout << "\n测试和弦检测\n";
    {
        MidiData chordData;
        chordData.division = 480;
        chordData.timeSig.valid = true;
        chordData.timeSig.numerator = 4;
        chordData.timeSig.denomPow = 2;
        // 旋律轨(多个音符, 成为主轨)
        for (int i = 0; i < 8; i++) {
            NoteEvent n;
            n.pitch = 72 + i;  // C5开始的音阶
            n.startTicks = i * 480;
            n.durationTicks = 480;
            n.track = 0;  // 旋律轨
            chordData.notes.push_back(n);
        }
        // 伴奏轨(C大三和弦: C E G)
        int cChord[] = {60, 64, 67};
        for (int p : cChord) {
            NoteEvent n;
            n.pitch = p;
            n.startTicks = 0;
            n.durationTicks = 1920;  // 4拍
            n.track = 1;  // 伴奏轨
            chordData.notes.push_back(n);
        }
        KeyEstimate cKey{0, true};
        auto chords = detectChords(chordData, cKey);
        check(chords.size() >= 1 && chords[0].name == "C",
              "C大三和弦检测为C, 实际: " + (chords.size() > 0 ? chords[0].name : "无"));
    }

    std::cout << "\n测试和声窗（小节内换和弦）\n";
    {
        // 窗口长度必须跟拍号走，否则「一小节两个和弦」要么被吞掉（窗口太大）
        // 要么碎成一堆假和弦（窗口太小）。
        auto winOf = [](int num, int denomPow) {
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.timeSig.numerator = num;
            d.timeSig.denomPow = denomPow;
            return chordWindowTicks(d);
        };
        check(winOf(4, 2) == 960, "4/4 半小节 = 960 tick，实际 " + std::to_string(winOf(4, 2)));
        check(winOf(6, 3) == 720, "6/8 附点四分 = 720 tick，实际 " + std::to_string(winOf(6, 3)));
        check(winOf(3, 2) == 1440, "3/4 整小节 = 1440 tick，实际 " + std::to_string(winOf(3, 2)));
    }

    std::cout << "\n测试和弦检测：一小节两个和弦\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.timeSig.numerator = 4;
        d.timeSig.denomPow = 2;
        // 旋律轨：每拍一个音，保证 piano 不是「音符最多」的轨
        for (int i = 0; i < 4; i++) {
            NoteEvent n;
            n.pitch = 72;
            n.startTicks = i * 480;
            n.durationTicks = 480;
            n.track = 0;
            d.notes.push_back(n);
        }
        // 前半小节 C（C E G），后半小节 Am（A C E）
        auto addChord = [&](std::initializer_list<int> ps, long tick, long dur) {
            for (int p : ps) {
                NoteEvent n;
                n.pitch = p;
                n.startTicks = tick;
                n.durationTicks = dur;
                n.track = 1;
                d.notes.push_back(n);
            }
        };
        addChord({48, 52, 55}, 0, 960);      // C
        addChord({45, 48, 52}, 960, 960);    // Am

        KeyEstimate k{0, true};
        auto chords = detectChords(d, k);
        check(chords.size() == 2, "一小节检出两个和弦，实际 " + std::to_string(chords.size()));
        if (chords.size() == 2) {
            check(chords[0].name == "C" && chords[0].startTick == 0,
                  "前半小节是 C，实际 " + chords[0].name);
            check(chords[1].name == "Am" && chords[1].startTick == 960,
                  "第三拍是 Am，实际 " + chords[1].name +
                  "@" + std::to_string(chords[1].startTick));
        }

        // 整小节同一个和弦时不能标两次（相邻窗口同名要合并）
        MidiData same;
        same.division = 480;
        same.timeSig = d.timeSig;
        for (const auto& n : d.notes) {
            if (n.track == 1 && n.startTicks == 960) continue;   // 去掉 Am
            same.notes.push_back(n);
        }
        NoteEvent n2;
        n2.pitch = 48; n2.startTicks = 960; n2.durationTicks = 960; n2.track = 1;
        same.notes.push_back(n2);
        auto sameChords = detectChords(same, k);
        check(sameChords.size() == 1 && sameChords[0].name == "C",
              "整小节 C 只标一次，实际 " + std::to_string(sameChords.size()));
    }

    std::cout << "\n测试文本简谱：同音合并 (1 1 1 -> 1 - -)\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        for (int i = 0; i < 3; i++) {
            NoteEvent n;
            n.pitch = 60;
            n.startTicks = i * 480;
            n.durationTicks = 480;
            n.startSeconds = i * 0.5;
            n.durationSeconds = 0.5;
            n.track = 0;
            n.channel = 0;
            d.notes.push_back(n);
        }
        KeyEstimate c{0, true};
        std::string s = formatJianpu(d, c);
        check(s.find("1 - -") != std::string::npos,
              "三个连续四分音符合并为 \"1 - -\", 实际输出: " + s.substr(s.find('\n', 40) + 1));
        // v1.201.0：小标题报的是绘制方真正画出的音头数。三颗同音并成一颗
        // 长音后谱面只有一颗，声明不能再按原始 NoteEvent 数说 3。
        check(s.find("(1 音符)") != std::string::npos,
              "同音合并后轨标题报绘制出的音头数 1，实际 " + s);
        check(s.find("(3 音符)") == std::string::npos,
              "同音合并后轨标题不得仍按原始事件数报 3，实际 " + s);
    }

    std::cout << "\n测试文本简谱：时值标注\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        NoteEvent n;
        n.pitch = 67;          // G4 -> 5
        n.startTicks = 0;
        n.durationTicks = 960; // 二分音符
        n.track = 0;
        n.channel = 0;
        d.notes.push_back(n);
        KeyEstimate c{0, true};
        std::string s = formatJianpu(d, c);
        check(s.find("5 -") != std::string::npos,
              "二分音符标出延长线 \"5 -\", 实际输出: " + s.substr(s.find('\n', 40) + 1));
    }

    std::cout << "\n测试文本简谱：跨小节的静音与长音必须在小节线处断开\n";
    {
        // 4 小节前奏（0 音符）+ 第 5 小节才进旋律。
        // 曾经整段前奏挤进第 1 小节，输出一串十几个 '-' 且丢掉 3 条小节线。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 72.0});
        NoteEvent n;
        n.pitch = 60;                 // 1
        n.startTicks = 16 * 480;      // 第 5 小节第 1 拍
        n.durationTicks = 480;
        n.startSeconds = 8.0;
        n.durationSeconds = 0.5;
        n.track = 0;
        n.channel = 0;
        d.notes.push_back(n);
        KeyEstimate c{0, true};
        std::string s = formatJianpu(d, c);
        size_t bars = 0;
        for (size_t i = 0; i + 1 < s.size(); i++) {
            if (s[i] == '|' && s[i + 1] == '\n') bars++;
        }
        check(bars == 5, "4 小节前奏 + 1 小节旋律 = 5 条小节线, 实际: " + std::to_string(bars));
        check(s.find("0 - - -  |\n0 - - -  |\n0 - - -  |\n0 - - -  |") != std::string::npos,
              "前奏写成每小节一个 \"0 - - -\"");
    }
    {
        // 第 1 拍起、长 6 拍：应写成 "1 - - -" | "- -"
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        NoteEvent n;
        n.pitch = 60;
        n.startTicks = 0;
        n.durationTicks = 6 * 480;
        n.track = 0;
        n.channel = 0;
        d.notes.push_back(n);
        KeyEstimate c{0, true};
        std::string s = formatJianpu(d, c);
        check(s.find("1 - - -  |\n- -  |") != std::string::npos,
              "6 拍长音在小节线断开，后段用延长线续写, 实际: " +
                  s.substr(s.find('\n', 40) + 1));
    }

    std::cout << "\n测试LRC歌词解析\n";
    {
        // 这里只测试结构, 实际解析需要文件
        std::string lrcText = "[00:01.00]第一句\n[00:03.00]第二句\n";
        check(!lrcText.empty(), "LRC文本非空");
        check(lrcText.find("[00:01.00]") != std::string::npos, "LRC时间戳格式");
    }

    std::cout << "\n测试移调功能 (通过pitchToJianpu间接验证)\n";
    {
        // C大调移调到D大调: 主音从0变2
        KeyEstimate dMajor{2, true};
        check(pitchToJianpu(62, dMajor) == "1",
              "D大调D4(62) -> 1, 实际: " + pitchToJianpu(62, dMajor));
        check(pitchToJianpu(64, dMajor) == "2",
              "D大调E4(64) -> 2");
    }

    std::cout << "\n测试降号调性 (F大调)\n";
    check(pitchToJianpu(65, fMajor) == "1", "F大调F4(65) -> 1");
    check(pitchToJianpu(53, fMajor) == "1,", "F大调F3(53) -> 1, 低八度主音, 实际: " + pitchToJianpu(53, fMajor));

    // ---- 鼓轨过滤 ----
    // 通道 10（index 9）的音高是鼓件编号，不是音级。真实编曲工程里鼓轨音符
    // 往往最多，不过滤就会变成「旋律轨」，把和弦标记和歌词全抢走。
    std::cout << "\n测试鼓轨过滤 (MIDI 通道 10)\n";
    {
        SmfTrack melody;
        for (int i = 0; i < 4; i++) {
            long t = i * 480L;
            melody.at(t, ev({0x90, 60 + i * 2, 90}));
            melody.at(t + 480, ev({0x80, 60 + i * 2, 0}));
        }
        SmfTrack drums;
        for (int i = 0; i < 16; i++) {
            drums.at(i * 120L, ev({0x99, 42, 100}));          // 通道 9 = 踩镲
            drums.at(i * 120L + 60, ev({0x89, 42, 0}));
        }
        auto bytes = buildSmf(2, 480, {melody, drums});
        MidiData d;
        bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
        check(ok, "带鼓轨的 MIDI 可以解析");
        check(d.drumNotesSkipped == 16,
              "鼓轨 16 个音符被跳过, 实际: " + std::to_string(d.drumNotesSkipped));
        check(d.notes.size() == 4,
              "只剩 4 个旋律音符, 实际: " + std::to_string(d.notes.size()));
        std::string s = formatJianpu(d, KeyEstimate{0, true});
        check(s.find("[和") == std::string::npos && s.find("Drums") == std::string::npos,
              "谱面里没有鼓轨");
    }

    // ---- 旋律轨判定 ----
    // 旧实现取「音符最多的轨」，这里伴奏有 24 个音、旋律只有 8 个，
    // 但它必须是柱式和弦（复音数 3），旋律轨应判给单声部那一条。
    std::cout << "\n测试旋律轨判定\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        for (int i = 0; i < 8; i++) {
            NoteEvent n;
            n.track = 0; n.channel = 0; n.pitch = 60 + i * 2;
            n.startTicks = i * 480L; n.durationTicks = 480;
            d.notes.push_back(n);
        }
        for (int i = 0; i < 8; i++)
            for (int p : {48, 52, 55}) {
                NoteEvent n;
                n.track = 1; n.channel = 1; n.pitch = p;
                n.startTicks = i * 480L; n.durationTicks = 480;
                d.notes.push_back(n);
            }
        int m = pickMelodyTrack(d, nullptr);
        check(m == 0,
              "单声部的 0 号轨胜过音符更多的柱式和弦轨, 实际: " + std::to_string(m));
    }

    // ---- 变速曲目的秒数换算 ----
    // conductor 轨故意放在音符轨之后：format 1 文件里 set_tempo 几乎都在
    // 独立的 track 0，旧实现边解析边换算，会拿最后一次 tempo 去算全部音符。
    std::cout << "\n测试变速 (tempo map) 秒数换算\n";
    {
        SmfTrack notes;
        notes.at(0,    ev({0x90, 60, 90}));
        notes.at(480,  ev({0x80, 60, 0}));
        notes.at(2400, ev({0x90, 62, 90}));
        notes.at(2880, ev({0x80, 62, 0}));

        SmfTrack cond;   // 排在后面
        cond.at(0,    ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));   // 500000us = 120BPM
        cond.at(1920, ev({0xFF, 0x51, 0x03, 0x0F, 0x42, 0x40}));   // 1000000us = 60BPM

        auto bytes = buildSmf(2, 480, {notes, cond});
        MidiData d;
        bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
        check(ok, "变速 MIDI 可以解析");
        check(d.notes.size() == 2,
              "两个音符, 实际: " + std::to_string(d.notes.size()));
        if (d.notes.size() == 2) {
            // 120BPM：一拍(480tick) = 0.5 秒
            check(std::fabs(d.notes[0].durationSeconds - 0.5) < 0.01,
                  "120BPM 下四分音符 = 0.5s, 实际: " +
                      std::to_string(d.notes[0].durationSeconds));
            // tick 0..1920 @120BPM = 2.0s，再走 480tick @60BPM = 1.0s -> 3.0s
            check(std::fabs(d.notes[1].startSeconds - 3.0) < 0.02,
                  "变速点之后的音符起始于 3.0s, 实际: " +
                      std::to_string(d.notes[1].startSeconds));
            check(std::fabs(d.notes[1].durationSeconds - 1.0) < 0.02,
                  "60BPM 下四分音符 = 1.0s, 实际: " +
                      std::to_string(d.notes[1].durationSeconds));
        }
    }

    std::cout << "\n测试弱起 (anacrusis) 网格\n";
    {
        // 素材：弱起 1 拍 + 两个完整小节，末音正好收在小节线上。
        // 这是歌本里最常见的形状（`| 5 | 1' 7 6 5 |`），也是 tk/小节长 会错位的典型。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        auto addNote = [&](long tick, long dur, int pitch) {
            NoteEvent n;
            n.pitch = pitch;
            n.startTicks = tick;
            n.durationTicks = dur;
            n.track = 0;
            n.channel = 0;
            d.notes.push_back(n);
        };
        addNote(0, 480, 67);                                        // 弱起 5
        const int mel[8] = {72, 71, 69, 67, 64, 65, 67, 72};        // 1' 7 6 5 | 3 4 5 1'
        for (int i = 0; i < 8; i++) addNote(480 + i * 480L, 480, mel[i]);

        long pk = detectPickupTicks(d);
        check(pk == 480, "1 拍弱起判出 480 tick, 实际: " + std::to_string(pk));

        BarGrid g = barGridOf(d);
        check(g.pickup == 480, "网格带上弱起, 实际: " + std::to_string(g.pickup));
        check(g.barIndex(0) == 0 && g.barIndex(479) == 0,
              "弱起小节自身是 bar 0");
        check(g.barIndex(480) == 1 && g.barIndex(2399) == 1 && g.barIndex(2400) == 2,
              "第一个完整小节从 480 起算, 实际: "
                  + std::to_string(g.barIndex(480)) + "/" + std::to_string(g.barIndex(2400)));
        check(g.barStart(1) == 480 && g.barEnd(1) == 2400 && g.barStart(2) == 2400,
              "小节边界随弱起平移, 实际: " + std::to_string(g.barStart(1))
                  + "/" + std::to_string(g.barEnd(1)));
        check(g.barSpan(0) == 480 && g.barSpan(1) == 1920, "弱起小节只有 480 tick");
        check(g.measureNumber(1) == 1 && g.measureNumber(2) == 2,
              "弱起小节不编号, 第一个完整小节才是 1");
        check(pickupLabel(d) == "弱起 1 拍", "页眉写弱起 1 拍, 实际: " + pickupLabel(d));

        KeyEstimate c{0, true};
        std::string s = formatJianpu(d, c);
        check(s.find("弱起 1 拍") != std::string::npos, "文本谱头标注弱起");
        // 弱起小节自成一行：`5  |` 后面才是完整小节
        check(s.find("5  |\n1' 7 6 5  |") != std::string::npos,
              "弱起小节单独成栏, 实际: " + s.substr(s.find('\n', 40) + 1));
    }
    {
        // 开头有前奏休止（不是从 tick 0 起唱）时不能判成弱起
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        NoteEvent n;
        n.pitch = 60; n.track = 0; n.channel = 0;
        for (int i = 0; i < 9; i++) {
            n.startTicks = 1920 + i * 480L;
            n.durationTicks = 480;
            d.notes.push_back(n);
        }
        check(detectPickupTicks(d) == 0, "前奏休止不被误判成弱起");
    }
    {
        // 一个 6 拍长音停在第二小节第 2 拍：末音位置凑巧是「2 拍弱起」的收尾，
        // 但下一小节强拍上并没有音起，所以不成立。早先的实现会在这里误判。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        NoteEvent n;
        n.pitch = 60; n.track = 0; n.channel = 0;
        n.startTicks = 0;
        n.durationTicks = 6 * 480;
        d.notes.push_back(n);
        check(detectPickupTicks(d) == 0, "末音停在小节中间时不判弱起");
    }
    {
        // 手动覆盖优先于自动判定
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.pickupTicks = 960;
        BarGrid g = barGridOf(d);
        check(g.pickup == 960 && g.barStart(1) == 960, "手动 --pickup 覆盖自动判定");
        d.pickupTicks = 0;
        check(barGridOf(d).pickup == 0, "--no-pickup 关掉弱起");
    }
    {
        // --pickup 的手动值必须在入口就拦下越界数。0 拍不是「零长度弱起」；
        // 等于或超过整小节的值会被 barGridOf 钳成 0（谱面当没有弱起），而
        // 命令行那侧仍会报「弱起 N 拍」并把「（手动指定）」打出来——两处口径
        // 相反，用户看到的是一个被静默丢弃的参数。
        TimeSignature s44;
        s44.numerator = 4;
        s44.denomPow = 2;                   // 4/4
        check(pickupArgError(1.0, s44).empty(), "4/4 的 1 拍弱起合法");
        check(pickupArgError(3.5, s44).empty(), "4/4 的 3.5 拍弱起合法");
        check(pickupArgError(3.9, s44).empty(), "4/4 的 3.9 拍弱起合法");
        check(pickupArgError(4.0, s44).find("不小于整小节") != std::string::npos,
              "4/4 里 4 拍等于整小节，必须报错");
        check(pickupArgError(99.0, s44).find("不小于整小节") != std::string::npos,
              "4/4 里 99 拍必须报错");
        check(pickupArgError(3.999999999, s44).find("不小于整小节") != std::string::npos,
              "浮点误差不能放过「其实就是整小节」的值");
        check(pickupArgError(0.0, s44).find("--no-pickup") != std::string::npos,
              "0 拍要引导用户改用 --no-pickup");
        check(pickupArgError(-1.0, s44).find("大于 0") != std::string::npos,
              "负数同样拦下（防止绕过 parseBeats 的调用方）");
        TimeSignature s68;
        s68.numerator = 6;
        s68.denomPow = 3;                   // 6/8：拍 = 八分音符
        check(pickupArgError(5.5, s68).empty(), "6/8 的 5.5 拍弱起合法");
        check(pickupArgError(6.0, s68).find("不小于整小节") != std::string::npos,
              "6/8 的 6 拍等于整小节，必须报错");
        TimeSignature s34;
        s34.numerator = 3;
        s34.denomPow = 2;                   // 3/4
        check(pickupArgError(2.0, s34).empty(), "3/4 的 2 拍弱起合法");
        check(pickupArgError(3.0, s34).find("不小于整小节") != std::string::npos,
              "3/4 的 3 拍等于整小节，必须报错");

        // CLI 与网页共用 applyPickupOption：0 拍只有在 noPickup=true 时才是
        // 「关闭弱起」，光给 beats=0 必须照旧报错引导 --no-pickup（v1.166
        // 抽出共用函数时踩过把 0 当关闭、吞掉 --pickup 0 的坑）。
        MidiData pd;
        pd.division = 480;
        pd.timeSig = s44;
        check(applyPickupOption(pd, -1, false).empty() && pd.pickupTicks == -1,
              "没指定拍数时不覆盖弱起（保留自动判定）");
        check(applyPickupOption(pd, 0, false).find("--no-pickup") != std::string::npos,
              "--pickup 0 仍报错（不与 noPickup 混为一谈）");
        check(applyPickupOption(pd, 0, true).empty() && pd.pickupTicks == 0,
              "noPickup=true 才把弱起明确关掉");
        check(applyPickupOption(pd, 4, false).find("不小于整小节") != std::string::npos
              && pd.pickupTicks == 0,
              "越界被拒时不留半设置的 tick（保留上一次的值）");
        check(applyPickupOption(pd, 2, false).empty() && pd.pickupTicks == 960,
              "手动 2 拍换算成 960 tick（4/4、480 division）");

        // 超大拍数（v1.214.0）：formatBeatCount() 对大值做 std::llround()，
        // 超出 long long 表示范围是未定义行为。实测 1e19 折回 0、
        // 9223372036854775807 折回 -9223372036854775808，报错文案于是写成
        // 「弱起 0 拍不小于整小节 4 拍」与「弱起 -9223372036854775808 拍…」——
        // 同一句话里拿 0 和负数去说「不小于」，比不报还糟。
        // 断言按**数值**比较（报出的量必须真的大于整小节 4 拍），不比字符串：
        // 「10000000000000000000」与「0」都是合法数字串，只有比较大小才分得清。
        auto reportedBeats = [](const std::string& msg) -> double {
            const std::string tag = "弱起 ";
            size_t p = msg.find(tag);
            if (p == std::string::npos) return -1.0;
            p += tag.size();
            size_t q = msg.find(" 拍", p);
            if (q == std::string::npos || q <= p) return -1.0;
            try {
                return std::stod(msg.substr(p, q - p));
            } catch (...) {
                return -1.0;
            }
        };
        const double hugeBeats[] = {1e19, 9.3e18, 9223372036854775807.0, 1e300};
        for (double huge : hugeBeats) {
            const std::string msg = pickupArgError(huge, s44);
            const double shown = reportedBeats(msg);
            check(msg.find("不小于整小节") != std::string::npos && shown > 4.0,
                  "超大拍数报出的量必须真的大于整小节，实际: " + msg);
            // 绕过 parseBeats 的调用方（网页 / 未来的 API）也得先过这里，
            // 不许留下半设置的 tick。
            MidiData hd;
            hd.division = 480;
            hd.timeSig = s44;
            hd.pickupTicks = -1;
            check(!applyPickupOption(hd, huge, false).empty() && hd.pickupTicks == -1,
                  "超大拍数被拒后不留半设置的 tick");
        }
        // 边界：合法的最大值（4/4 内 3.999 拍）不受这次上界影响。
        check(pickupArgError(3.999, s44).empty(), "3.999 拍仍合法（上界没误伤）");
    }

    {
        // 页眉报的弱起拍数（v1.195.0）：旧版固定一位小数、整数容差又是 0.05，
        // 于是十六分弱起（0.25 拍）写成 0.2、3.96 拍写成 4 拍。而「弱起 4 拍」
        // 正是 pickupArgError() 明令拒绝的取值（必须短于小节），同一份输出里
        // 页眉与报错文案互相打架。这个数还是 check_bar_beats.py 的输入，写错
        // 会连带把守恒守护判反，所以按「与 tick 折算值一致」来锁。
        auto labelOf = [](long ticks) {
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.timeSig.numerator = 4;
            d.timeSig.denomPow = 2;              // 4/4，拍 = 480 tick
            d.pickupTicks = ticks;
            return pickupLabel(d);
        };
        check(labelOf(120) == "弱起 0.25 拍",
              "十六分弱起写 0.25 拍，实际: " + labelOf(120));
        check(labelOf(360) == "弱起 0.75 拍",
              "附点八分弱起写 0.75 拍，实际: " + labelOf(360));
        check(labelOf(600) == "弱起 1.25 拍",
              "一带十六分的弱起写 1.25 拍，实际: " + labelOf(600));
        check(labelOf(1800) == "弱起 3.75 拍",
              "附点四分弱起写 3.75 拍，实际: " + labelOf(1800));
        check(labelOf(240) == "弱起 0.5 拍",
              "八分弱起仍写 0.5 拍（不带多余的 0），实际: " + labelOf(240));
        check(labelOf(480) == "弱起 1 拍",
              "整拍仍写整数（不写 1.0），实际: " + labelOf(480));
        check(labelOf(19) == "弱起 0.04 拍",
              "极短弱起不许抹成「0 拍」，实际: " + labelOf(19));
        check(labelOf(1901) == "弱起 3.96 拍",
              "3.96 拍不许报成「4 拍」（那是被拒绝的取值），实际: "
              + labelOf(1901));
        // 扫遍 4/4 下所有可能的弱起长度：报告值必须落在 (0, 4) 拍里，
        // 且与 tick 折算值的差不超过「两位小数」的舍入上限 0.005 拍。
        // 低到 1 tick 时两位小数会抹成 0.00，实现要自动加位——正是这条
        // 覆盖住「全 0 就加位」与「退化成整数就加位」两个分支。
        int badLabel = 0;
        std::string firstBadLabel;
        for (long t = 1; t < 1920; t++) {
            const std::string lb = labelOf(t);
            const double shown =
                std::stod(lb.substr(7, lb.size() - 11));
            const double want = (double)t / 480.0;
            if (!(shown > 0.0) || shown >= 4.0
                || std::fabs(shown - want) > 0.0051) {
                if (badLabel == 0)
                    firstBadLabel = lb + " (tick " + std::to_string(t) + ")";
                badLabel++;
            }
        }
        check(badLabel == 0,
              "480 tick 网格上 1919 种弱起长度全部说真话，实际 "
              + std::to_string(badLabel) + " 处: " + firstBadLabel);
    }

    {
        // 和弦在休止处不许消失（v1.196.0）。
        // 旋律轨前两小节整小节休止、伴奏轨在那里走 C → F → G（G 落在第 2 小节
        // 第 3 拍）。旧版三端都只认「音头」：文本谱与 HTML 的和弦标记挂在音头
        // 上，整小节休止里没有音头，落在中间的 G 被 chordMarkFor 的「只留最后
        // 一个」吞掉；MusicXML 更彻底——整小节休止的小节根本不进 openMeasure，
        // 只有 emitEmptyMeasure 写一条整小节休止，三个和弦一个都不写。而小标题
        // 的「和弦: N 个」按整张和弦表去数，把丢掉的也算进去，于是声明 3 个、
        // 谱面只画出 2 个。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.timeSig.numerator = 4;
        d.timeSig.denomPow = 2;
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Melody";
        d.trackNames[1] = "Piano";
        NoteEvent n;
        n.velocity = 96;
        n.durationSeconds = 0.5;
        // 旋律轨：只在第 3、4 小节唱（8 颗单音，音域跨八度 → 旋律轨评分稳赢）
        for (int i = 0; i < 8; i++) {
            n.track = 0; n.channel = 0;
            n.pitch = 72 + (i % 4) * 3;
            n.startTicks = 3840 + i * 480;
            n.durationTicks = 480;
            n.startSeconds = n.startTicks / 960.0;
            d.notes.push_back(n);
        }
        // 伴奏轨：C（整小节）→ F（第 2 小节前两拍）→ G（第 2 小节后两拍）
        auto triad = [&](long tick, long dur, int root) {
            const int iv[3] = {0, 4, 7};
            for (int k = 0; k < 3; k++) {
                NoteEvent m;
                m.track = 1; m.channel = 1; m.velocity = 80;
                m.pitch = root + iv[k];
                m.startTicks = tick;
                m.durationTicks = dur;
                m.startSeconds = tick / 960.0;
                m.durationSeconds = dur / 960.0;
                d.notes.push_back(m);
            }
        };
        triad(0, 1920, 60);        // C
        triad(1920, 960, 65);      // F
        triad(2880, 960, 67);      // G（第 2 小节第 3 拍）

        const KeyEstimate kc{0, true};
        const std::string jp = formatJianpu(d, kc);
        check(jp.find("· 和弦: 3 个") != std::string::npos,
              "小标题仍是 3 个不同和弦，实际: "
              + jp.substr(0, jp.find('\n', jp.find("[Melody]"))));
        check(jp.find("[G]") != std::string::npos,
              "落在整小节休止中段的 G 和弦也印出来了（旧版被吞）: " + jp);
        // 声明 3 个 = 谱面实际出现的 3 个不同和弦名，三者都在
        check(jp.find("[C]") != std::string::npos &&
              jp.find("[F]") != std::string::npos,
              "C / F 两个小节起始和弦照旧: " + jp);

        const std::string mx = renderMusicXml(d, kc);
        check(occurrences(mx, "<harmony>") == 3,
              "MusicXML 三个和弦一个不少（旧版整小节休止的小节写 0 个），实际: "
              + std::to_string(occurrences(mx, "<harmony>")));
        check(mx.find("<offset>960</offset>") != std::string::npos,
              "小节中段的 Gmaj 用 <offset> 落在第 3 拍，不被顶到第一拍: " + mx);

        const std::string ht = renderHtml(d, kc, "t.mid");
        check(occurrences(ht, "class='chordx'") == 3 &&
              ht.find("chordx'>G") != std::string::npos,
              "HTML 三个和弦也一个不少（旧版整小节休止只挂一个），实际: "
              + std::to_string(occurrences(ht, "class='chordx'")));
    }

    {
        // 小标题的「和弦: N 个」必须等于谱面真画出来的（v1.196.0）。
        // 旋律轨只唱前两小节、伴奏一路走到第 4 小节：第 3、4 小节的换和弦
        // 在这条谱行的范围之外——文本谱与 HTML 按设计不补尾休止，那两小节
        // 一个字符都不印，于是整张和弦表里的 4 个和弦只有 2 个有落点。
        // 旧版按整张表去数，声明「4 个」而读者只数得到 2 个。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.timeSig.numerator = 4;
        d.timeSig.denomPow = 2;
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Melody";
        d.trackNames[1] = "Piano";
        NoteEvent n;
        n.velocity = 96;
        n.durationSeconds = 0.5;
        // 旋律轨：只在前两小节唱 8 颗单音
        for (int i = 0; i < 8; i++) {
            n.track = 0; n.channel = 0;
            n.pitch = 72 + (i % 4) * 3;
            n.startTicks = i * 480;
            n.durationTicks = 480;
            n.startSeconds = n.startTicks / 960.0;
            d.notes.push_back(n);
        }
        auto triad = [&](long tick, long dur, int root) {
            const int iv[3] = {0, 4, 7};
            for (int k = 0; k < 3; k++) {
                NoteEvent m;
                m.track = 1; m.channel = 1; m.velocity = 80;
                m.pitch = root + iv[k];
                m.startTicks = tick;
                m.durationTicks = dur;
                m.startSeconds = tick / 960.0;
                m.durationSeconds = dur / 960.0;
                d.notes.push_back(m);
            }
        };
        triad(0, 1920, 60);         // C（第 1 小节）
        triad(1920, 1920, 65);      // F（第 2 小节）
        triad(3840, 1920, 67);      // G（第 3 小节，旋律轨已收尾）
        triad(5760, 1920, 69);      // Am（第 4 小节，旋律轨已收尾）

        const KeyEstimate kc{0, true};
        const std::string jp = formatJianpu(d, kc);
        const size_t hdr = jp.find("[Melody]");
        const std::string head = (hdr == std::string::npos)
                               ? jp.substr(0, 80)
                               : jp.substr(hdr, jp.find('\n', hdr) - hdr);
        check(head.find("· 和弦: 2 个") != std::string::npos,
              "声明数与谱面能数到的和弦数一致（C / F 两个），实际: " + head);
        check(jp.find("[G]") == std::string::npos &&
              jp.find("[Am]") == std::string::npos,
              "谱行范围外的和弦不硬塞进标题里声明: " + jp);

        // MusicXML 另一套：矩形谱必须把每条 part 补到全曲末节，人声轨那两小节
        // 是整小节休止，和弦照样写在上面——所以它比文本谱多两个。
        const std::string mx = renderMusicXml(d, kc);
        check(occurrences(mx, "<harmony>") == 4,
              "MusicXML 仍把补出来的尾节和弦写全（4 个），实际: "
              + std::to_string(occurrences(mx, "<harmony>")));
    }

    {
        // 长音跨小节时，和弦在**这颗音内部**换档必须在文本谱上印出来（v1.266.0）。
        // 取证来自 long_tie.mid --pickup 1：旋律轨一颗持续两小节的长音里，
        // Bdim / F / C 三个换和弦只有文本谱丢了（XML/HTML 按 tick 写出），
        // 小标题却声明 5 个不同和弦，读者只数得到 4 个。
        // 老版的 emitHeld 只画 '-'，switchToBar 又只在小节起点查一次 chordByBar，
        // 小节中段（第 3 拍）的换档没有落点；休止里换和弦已有 upper_bound 切分，
        // 这里要求长音走同一口径。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.timeSig.numerator = 4;
        d.timeSig.denomPow = 2;
        d.tempoChanges.push_back({0, 120.0});
        d.pickupTicks = 480;                 // 弱起把小节线挪开，换和弦落进长音中段
        d.trackNames[0] = "Melody";
        d.trackNames[1] = "Piano";
        NoteEvent n;
        n.velocity = 96;
        n.durationSeconds = 0.5;
        // 旋律轨：前 4 拍单音保证被挑成旋律轨，随后一颗长音横跨第 3~5 小节
        for (int i = 0; i < 4; i++) {
            n.track = 0; n.channel = 0;
            n.pitch = 72 + i * 3;
            n.startTicks = i * 480;
            n.durationTicks = 480;
            n.startSeconds = n.startTicks / 960.0;
            d.notes.push_back(n);
        }
        n.track = 0; n.channel = 0;
        n.pitch = 72;
        n.startTicks = 1920;
        n.durationTicks = 3840;              // 到第 6 小节起，跨 3/4/5 三小节
        n.startSeconds = 2.0;
        n.durationSeconds = 4.0;
        d.notes.push_back(n);
        auto triad = [&](long tick, long dur, int root) {
            const int iv[3] = {0, 4, 7};
            for (int k = 0; k < 3; k++) {
                NoteEvent m;
                m.track = 1; m.channel = 1; m.velocity = 80;
                m.pitch = root + iv[k];
                m.startTicks = tick;
                m.durationTicks = dur;
                m.startSeconds = tick / 960.0;
                m.durationSeconds = dur / 960.0;
                d.notes.push_back(m);
            }
        };
        triad(1920, 960, 60);   // 小节起：C
        triad(2880, 960, 65);   // 小节中段（长音内部）：F
        triad(3360, 960, 67);   // 小节起：G
        triad(4320, 960, 62);   // 小节中段（长音内部）：D
        triad(4800, 960, 70);   // 小节起：Bb
        triad(5760, 480, 60);   // 收尾：C

        const KeyEstimate kc{0, true};
        const std::string jp = formatJianpu(d, kc);
        const std::string mx = renderMusicXml(d, kc);
        const std::string ht = renderHtml(d, kc, "t.mid");
        auto textChordCount = [](const std::string& s) {
            size_t cnt = 0;
            for (size_t i = 0; i + 1 < s.size(); ++i) {
                if (s[i] != '[') continue;
                const size_t j = s.find(']', i + 1);
                if (j == std::string::npos) break;
                const std::string lab = s.substr(i + 1, j - i - 1);
                if (!lab.empty() && lab[0] >= 'A' && lab[0] <= 'G') cnt++;
                i = j;
            }
            return cnt;
        };
        const size_t nc = textChordCount(jp);
        check(nc == (size_t)occurrences(mx, "<harmony>") &&
              nc == (size_t)occurrences(ht, "class='chordx'"),
              "长音内部换和弦三端同批：文本 " + std::to_string(nc) +
              " / XML " + std::to_string(occurrences(mx, "<harmony>")) +
              " / HTML " + std::to_string(occurrences(ht, "class='chordx'")) +
              "（旧版文本少两个）: " + jp);
        check(nc == 5 && jp.find("· 和弦: 4 个") != std::string::npos,
              "五个和弦落点 / 四个不同和弦名，旧版文本谱只画四个落点: " + jp);
    }

    {
        // MusicXML 不得在连音续段上重复画演奏法（v1.267.0）。
        // track_pedal.mid 的踏板把短音补长，分段后的 tieEnd 恰好落在另一颗
        // 短音的音头上：文本 / HTML 只画真音头的 ▼，旧版 XML 的 noteAt()
        // 却在续段上又把那颗音的 ▼ 抄一遍（7 → 9），等于给延音标了断奏。
        // 与倚音 / 歌词的写法同口径：tieEnd 一律不再查表情表。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Melody";
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 90;
        n.startTicks = 0; n.durationTicks = 2400;  // 跨过第 2 小节线，被切成两段
        n.rawDurationTicks = 2400;
        n.pitch = 60; n.startSeconds = 0.0; n.durationSeconds = 2.5;
        d.notes.push_back(n);
        for (int i = 1; i < 9; i++) {              // 等间隔的极短音流 -> 断奏倍
            n.startTicks = i * 480;
            n.durationTicks = 120;
            n.rawDurationTicks = 120;
            n.pitch = 64 + i;
            n.startSeconds = n.startTicks / 960.0;
            n.durationSeconds = 0.125;
            d.notes.push_back(n);
        }
        ExpressionMap em(d);
        check(em.noteAt(1920, 0).staccatissimo,
              "前提：第 2 小节线的短音被判为断奏倍");
        const KeyEstimate kc{0, true};
        const std::string jp = formatJianpu(d, kc);
        const std::string mx = renderMusicXml(d, kc);
        const std::string ht = renderHtml(d, kc, "t.mid");
        const int textArts = (int)occurrences(jp, "\xE2\x96\xBC");
        check(textArts >= 6 && mx.find("<tie type=\"stop\"") != std::string::npos,
              "前提：长音确实分段（有 tie stop），且文本谱画出了断奏倍（"
              + std::to_string(textArts) + " 个）");
        check((int)occurrences(mx, "<staccatissimo/>") == textArts,
              "MusicXML 断奏数 == 真音头数，旧版在 tieEnd 续段上多画一个："
              + std::to_string(occurrences(mx, "<staccatissimo/>"))
              + " vs " + std::to_string(textArts));
        check((int)occurrences(ht, "class='artic'>") == textArts,
              "HTML 断奏数同样是真音头数，三端一致："
              + std::to_string(occurrences(ht, "class='artic'>")));
    }

    {
        // 休止 / 长音内部的换力度档要在它真正生效的那一栏有落点（v1.268.0）。
        // 旧实现：emitRestUntil() 只按和弦 tick 切休止、emitHeld() 只画 `-`，
        // 换档一律被推迟到下一个音头——跨小节就整条挪到下一行，后面没有
        // 音头时干脆消失（页眉照样声明「力度 4」）。这里用两条没有音头的
        // 支路各钉一次，并断言「只印一次」（没被补印成两处）。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Vocal";
        d.trackNames[1] = "Piano";
        NoteEvent n;
        n.velocity = 96;
        auto put = [&](int track, int ch, int pitch, long start, long dur) {
            NoteEvent m = n;
            m.track = track; m.channel = ch; m.pitch = pitch;
            m.startTicks = start; m.durationTicks = dur; m.rawDurationTicks = dur;
            m.startSeconds = start / 960.0; m.durationSeconds = dur / 960.0;
            d.notes.push_back(m);
        };
        // 旋律轨：第 1 小节四个四分音符，第 2 小节整小节休止，第 3 小节再唱
        for (int i = 0; i < 4; i++) put(0, 0, 60 + i, i * 480, 480);
        for (int i = 0; i < 4; i++) put(0, 0, 67 + i, 2 * 1920 + i * 480, 480);
        // 伴奏轨：第 3~4 小节一颗 8 拍长音（内部换档）
        put(1, 1, 48, 2 * 1920, 2 * 1920);
        // 两条换档分在不同通道：同一通道连续两次同向跳变会被渐变检测认成
        // 一条楔形，两个档位就都被「中间档位由楔形表达」吞掉。
        d.dynamics = {{0, 100, 0}, {1920 + 960, 60, 0},      // ff -> mf（第 2 小节第 3 拍，休止里）
                      {0, 100, 1}, {3 * 1920 + 960, 40, 1}}; // ff -> mp（第 4 小节第 3 拍，长音内部）

        const KeyEstimate kc{0, true};
        const std::string jp = formatJianpu(d, kc);
        check(jp.find("0 - [mf]") != std::string::npos,
              "整小节休止里的换档印在休止中间那一栏，旧版挪到下一小节开头: "
              + jp);
        check(jp.find("- - [mp]") != std::string::npos,
              "长音内部的换档印在延长线中间那一栏，旧版整条丢失: " + jp);
        check(occurrences(jp, "[mf]") == 1 && occurrences(jp, "[mp]") == 1,
              "两处换档各只印一次（旧版 [mf] 挪位、[mp] 消失）: " + jp);

        // MusicXML / HTML 本来就按 tick 标在原小节，修复只动文本谱
        const std::string mx = renderMusicXml(d, kc);
        const std::string ht = renderHtml(d, kc, "t.mid");
        check(occurrences(mx, "<dynamics>") == 4 && occurrences(mx, "<offset>960</offset>") == 2,
              "MusicXML 四条力度各带自己的 <offset> 960: "
              + std::to_string(occurrences(mx, "<offset>960</offset>")));
        check(occurrences(ht, "class='dyn'") + occurrences(ht, "class='dynx") == 4,
              "HTML 四条力度记号一个不少: "
              + std::to_string(occurrences(ht, "class='dyn'")
                               + occurrences(ht, "class='dynx")));
    }

    {
        // 切点凑不出「两段各自正好一档」时，记号只能退到**这一段的开头**印
        // （v1.268.0）。division 425 的 1/8 拍是 53.125 tick，换档点再挪到
        // 小节头过 20 tick，前后两段都不是整档时值：按原 tick 直切，前段
        // 20 tick 被印成 1/32 拍（`0%%`），两段各自向最近档上取整，这一小节
        // 印成 4.125 拍，`--verify` 判自己「拍数不守恒」。退路要同时守住
        // 「记号还在」与「拍数没被印歪」——后者正是这条支路最容易失守的。
        MidiData d;
        d.division = 425;
        d.timeSig = TimeSignature{4, 2, true};
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Vocal";
        const long q = d.division;          // 一拍 425 tick，一小节 1700 tick
        NoteEvent n;
        n.velocity = 96;
        auto put = [&](int pitch, long start, long dur) {
            NoteEvent m = n;
            m.track = 0; m.channel = 0; m.pitch = pitch;
            m.startTicks = start; m.durationTicks = dur; m.rawDurationTicks = dur;
            d.notes.push_back(m);
        };
        for (int i = 0; i < 4; i++) put(60 + i, i * q, q);            // 第 1 小节
        for (int i = 0; i < 4; i++) put(67 + i, 2 * 4 * q + i * q, q); // 第 3 小节
        // 换档落在第 2 小节（整小节休止）里、离小节头只剩 20 tick
        d.dynamics = {{0, 100, 0}, {4 * q + 20, 60, 0}};

        const std::string jp = formatJianpu(d, KeyEstimate{0, true});
        check(jp.find("[mf] 0 - - -") != std::string::npos,
              "切点不合格时记号退到这一段的开头，整小节仍是 4 拍: " + jp);
        check(jp.find("%%") == std::string::npos,
              "不许为了切一刀印出 1/32 碎列（那会把这一小节撑到 4.125 拍）: "
              + jp);
        check(occurrences(jp, "[mf]") == 1,
              "退到段头也要只印一次: " + std::to_string(occurrences(jp, "[mf]")));
    }

    {
        // 同小节内一颗长音的延长线里换和弦 / 换力度档（v1.269.0）。
        // 「没有音头」的支路一共三条，前两条先后补过：整小节休止（v1.196
        // 换和弦、v1.268 换力度档）、跨小节长音（v1.266 / v1.268）。这一条
        // 在文本谱里由一次 emitDurationTokens() 一口气画完（`1 - - -`），
        // 记号既没有音头可挂、也没有切点可落，旧实现一律推到下一列——跨过
        // 多个记号时只留最后一个，曲子结束在那里就整条丢掉。HTML 同理：
        // 一列画到底，chordMarkFor / dynMarkFor 只能挂到下一列。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.timeSig.numerator = 4;
        d.timeSig.denomPow = 2;
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Vocal";
        d.trackNames[1] = "Piano";
        NoteEvent n;
        n.velocity = 96;
        auto put = [&](int track, int ch, int pitch, long start, long dur,
                       int vel) {
            NoteEvent m = n;
            m.track = track; m.channel = ch; m.pitch = pitch;
            m.startTicks = start; m.durationTicks = dur;
            m.rawDurationTicks = dur;
            m.startSeconds = start / 960.0; m.durationSeconds = dur / 960.0;
            m.velocity = vel;
            d.notes.push_back(m);
        };
        // 旋律轨：第 1 小节四个四分音符，第 2 小节一颗整小节长音，第 3 小节再唱
        for (int i = 0; i < 4; i++) put(0, 0, 60 + i, i * 480, 480, 96);
        put(0, 0, 67, 1920, 1920, 96);
        for (int i = 0; i < 4; i++) put(0, 0, 69 + i, 3840 + i * 480, 480, 96);
        auto triad = [&](long tick, long dur, int root, bool minor) {
            const int iv[3] = {0, minor ? 3 : 4, 7};
            for (int k = 0; k < 3; k++) put(1, 1, root + iv[k], tick, dur, 80);
        };
        triad(0, 1920, 60, false);        // 第 1 小节 C
        triad(1920, 960, 57, true);       // 第 2 小节前半 Am
        triad(2880, 960, 53, false);      // 第 2 小节后半 F（长音内部换和弦）
        triad(3840, 1920, 60, false);     // 第 3 小节 C
        // 力度换档：旋律通道落在长音内部第 4 拍；伴奏通道与换和弦同一 tick
        d.dynamics = {{0, 100, 0}, {1920 + 1440, 60, 0},
                      {0, 100, 1}, {1920 + 960, 40, 1}};

        const KeyEstimate kc{0, true};
        const std::string jp = formatJianpu(d, kc);
        check(jp.find("5 - [F] - [mf] -") != std::string::npos,
              "长音内部换和弦 / 换档要印在它真正生效的那一栏，"
              "旧版把 [F] 推给下一个和弦、[mf] 推到第 3 小节: " + jp);
        check(occurrences(jp, "[F]") == 1 && occurrences(jp, "[mf]") == 1 &&
                  occurrences(jp, "[mp]") == 1,
              "两个换档各只印一次（F=" + std::to_string(occurrences(jp, "[F]"))
              + " mf=" + std::to_string(occurrences(jp, "[mf]"))
              + " mp=" + std::to_string(occurrences(jp, "[mp]")) + "）: " + jp);
        check(jp.find("- - - -") == std::string::npos,
              "切开以后仍按四列记账，不许整小节一个记号都不落: " + jp);

        const std::string mx = renderMusicXml(d, kc);
        check(occurrences(mx, "<harmony>") == 4,
              "MusicXML 四个和弦（C / Am / F / C）一个不少: "
              + std::to_string(occurrences(mx, "<harmony>")));
        const std::string ht = renderHtml(d, kc, "t.mid");
        check(occurrences(ht, "class='chordx") == 4,
              "HTML 四个和弦（长音内部那个要自己占一列）: "
              + std::to_string(occurrences(ht, "class='chordx")));
        check(occurrences(ht, "class='dynx") == 2,
              "HTML 两处音符粒度换档（旋律第 4 拍 / 伴奏第 3 拍）: "
              + std::to_string(occurrences(ht, "class='dynx")));
    }

    {
        // 网页宫音下拉与 CLI --gong 共用 keyFromGongTransposed：整八度不动
        // 宫音，非整八度连升降号侧一起平移（Gb +2 要得 Ab，不是 G#）。
        MidiData gd;
        KeyEstimate k = keyFromGongTransposed(gd, 5, kFifthsAuto, 0);
        check(k.tonicPitchClass == 5 && keyName(k) == "F",
              "不平移时宫音 F 原样输出");
        k = keyFromGongTransposed(gd, 5, kFifthsAuto, 12);
        check(k.tonicPitchClass == 5 && keyName(k) == "F",
              "整八度平移不动宫音");
        k = keyFromGongTransposed(gd, 5, kFifthsAuto, 2);
        check(k.tonicPitchClass == 7 && keyName(k) == "G",
              "F 宫 +2 变 G 宫");
        k = keyFromGongTransposed(gd, 6, -6, 2);
        check(k.tonicPitchClass == 8 && keyName(k) == "Ab",
              "Gb 宫 +2 变 Ab 宫，降号侧跟着走");
    }

    // ---- 歌词分配与一字多音 ----
    // HTML 的连音线弧线和 MusicXML 的 syllabic/slur 都从这一份结果出发。
    // 这里锁住「哪个字唱哪几个音、区间到哪里结束」的全部边界。
    {
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        NoteEvent n;
        n.track = 1; n.channel = 0; n.durationTicks = 480;
        for (int i = 0; i < 8; i++) {
            n.startTicks = (long)i * 480;
            n.pitch = 60 + i;
            d.notes.push_back(n);
        }
        std::vector<LyricLine> lines = {{0, "一二"}, {1920, "三四"}};
        LyricAssignment a = assignLyrics(d, lines, 1);
        check(a.at.size() == 4, "两行四个字各挂到一个音头");
        check(a.melismas.size() == 4, "四个字各拖两个音 -> 4 个一字多音组");
        check(a.at.count(0) && a.at[0].text == "一" && a.at[0].noteCount == 2,
              "第一个字是「一」且覆盖 2 个音");
        check(a.melismas[0].spanEnd == 960 && a.melismas[0].lastNoteTick == 480,
              "首组区间 [0,960)，末音落在 480");
        check(a.groupAt(0) == 1 && a.groupAt(480) == 1 && a.groupAt(960) == 2,
              "groupAt 用区间而非音头集合，延长段也归进同一组");
        check(a.groupAt(1920) == 3 && a.groupAt(3840) == 4 && a.groupAt(3841) == 0,
              "第二行自成新组，末组覆盖到全曲末音之后才结束");
        check(a.melismas[1].spanEnd <= 1920, "连音线不越过下一行歌词起点");
        check(a.melismas[3].lastNoteTick == 3360, "末组收在全曲最后一个音上");

        // 一音一字不该凭空冒出连音线
        std::vector<LyricLine> one = {{0, "一二三四五六七八"}};
        LyricAssignment b = assignLyrics(d, one, 1);
        check(b.at.size() == 8 && b.melismas.empty(), "一音一字不画连音线");
        check(b.at[0].noteCount == 1 && b.at[0].text == "一", "一音一字仍是独立音节");

        // UTF-8：一个三字节汉字只能算一个音节，不能按字节拆成三个
        std::vector<LyricLine> utf = {{0, "啊"}};
        LyricAssignment u = assignLyrics(d, utf, 1);
        check(u.at.size() == 1 && u.at[0].text == "啊", "UTF-8 汉字不被按字节拆开");

        check(assignLyrics(d, {}, 1).empty(), "没有歌词时结果为空");
        check(assignLyrics(d, lines, -1).empty(), "轨道号无效时结果为空");
        check(assignLyrics(d, lines, 7).empty(), "歌词不会挂到不存在的轨道上");

        // ---- 同一时间戳的多行（双语 LRC 的原文 / 译文）----
        // 「原文一行、译文一行共用一个 [mm:ss.xx]」是双语歌词最常见的写法。
        // 旧版把每行的右端直接取成下一行的起点：同戳时 to == from，这一行一个
        // 音头都拿不到就 continue，整句文字被静默吞掉，页面上只剩后一行。
        // 现在同戳的连续行算一组，组内音头按行均分。
        std::vector<LyricLine> bi = {{0, "一二"}, {0, "三四"}};
        LyricAssignment g = assignLyrics(d, bi, 1);
        check(g.at.size() == 4, "同戳两行都出字（旧版只剩后一行两个字）");
        check(g.at.count(0) && g.at[0].text == "一",
              "同戳第一行拿组内前半段音头");
        check(g.at.count(1920) && g.at[1920].text == "三",
              "同戳第二行接着拿后半段");
        check(g.melismas.size() == 4 && g.melismas[0].noteCount == 2,
              "组内均分后每字仍拖两个音");
        check(g.melismas[1].spanEnd <= 1920, "前半段的连音线不越过第二行起点");

        std::vector<LyricLine> tri = {{0, "甲"}, {0, "乙"}, {0, "丙"}};
        LyricAssignment t = assignLyrics(d, tri, 1);
        check(t.at.size() == 3 && t.at[0].text == "甲" && t.at[960].text == "乙"
              && t.at[2400].text == "丙",
              "同戳三行按 8 个音头三等分成 2/3/3 段依次落字");

        // 行数多于音头：后面的行确实无处可挂（谱面容量），但前面几行不能
        // 因此被一起吞掉，也不许崩。
        std::vector<LyricLine> many = {{0, "甲"}, {0, "乙"}, {0, "丙"},
                                       {0, "丁"}, {0, "戊"}, {960, "己"}};
        LyricAssignment q = assignLyrics(d, many, 1);
        check(q.at.size() == 3, "行数多于音头时只排出音头能装下的字，且不崩");
        check(q.at.count(960) && q.at[960].text == "己",
              "同戳组之外的下一行照旧落在自己的音头上");

        // ---- 落位统计（v1.113.0） ----
        // 「歌词已加载: N 行」说的是解析出几行，不是谱面上真印了几个字。
        // 一行字多于这段旋律的音头数时，多出来的字被 break 掉；同戳行数多于
        // 音头时，后面几行整行消失。两种都不报错、也不崩，所以要有一份计数，
        // 让 CLI / 网页能说清「解析 10 字、只挂上 8 字」。
        std::vector<LyricLine> overflow = {{0, "一二三四五六七八九十"}};
        LyricAssignment ov = assignLyrics(d, overflow, 1);
        check(ov.at.size() == 8 && ov.charsTotal == 10 && ov.charsPlaced == 8,
              "十字配八个音头：八个挂上，十个字全记进分母");
        check(ov.charsSkipped() == 2 && ov.linesEmpty == 0,
              "多出来的两个字记为「没挂上」，不算整行缺失");

        check(b.charsTotal == 8 && b.charsPlaced == 8 && b.charsSkipped() == 0,
              "一音一字时一个字都不丢");
        check(a.charsTotal == 4 && a.charsPlaced == 4,
              "音多于字时四个字全部挂上（其余音由字拖着唱）");

        check(q.charsTotal == 6 && q.charsPlaced == 3 && q.linesEmpty == 3,
              "同戳六行配两个音头：挂上两行 + 后一行，另三行记为整行缺失");

        std::vector<LyricLine> late = {{99999, "甲乙"}};
        LyricAssignment lt = assignLyrics(d, late, 1);
        check(lt.empty() && lt.charsTotal == 2 && lt.charsPlaced == 0 &&
              lt.linesEmpty == 1,
              "整行落在全曲最后一个音之后：一个字都不印，但必须记进统计");

        check(assignLyrics(d, lines, -1).charsTotal == 0,
              "没有旋律轨时统计也为零，不凭空报丢字");
    }

    // ---- MIDI 内置歌词（0x05 lyric meta） ----
    // 与 LRC 是两条通路：每个事件自带精确 tick，且流里混着元数据、延续符、
    // 换行标记、英文单词。这里锁住「规整 -> 精确对齐 -> 来源优先级」全链路。
    {
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        NoteEvent n;
        n.track = 1; n.channel = 0; n.durationTicks = 480;
        for (int i = 0; i < 8; i++) {
            n.startTicks = (long)i * 480;
            n.pitch = 60 + i;
            d.notes.push_back(n);
        }
        // 伴奏轨：柱式和弦，音符多、复音率高，专门用来干扰旋律轨判定
        NoteEvent a;
        a.track = 2; a.channel = 1; a.durationTicks = 1920;
        for (int bar = 0; bar < 2; bar++)
            for (int p : {48, 52, 55}) {
                a.startTicks = (long)bar * 1920;
                a.pitch = p;
                d.notes.push_back(a);
            }

        d.midiLyrics = {
            {0,    "@KMIDI KARAOKE FILE", 1},   // 元数据，跳过
            {0,    "你", 1},
            {480,  "-", 1},                     // 延续，前一个字自然拖长
            {960,  "好，", 1},                   // 中文标点不占音节
            {1440, "_", 1},
            {1920, "/", 1},                     // 换行
            {1920, "+世界", 1},                  // 续行前缀 + 同 tick 两个字
            {2880, "Hello ", 1},                // 英文单词 + 尾随空格
            {3360, "-", 1},
        };

        auto syls = normalizeMidiLyrics(d);
        check(syls.size() == 5, "内置歌词规整出 5 个音节（元数据/延续/换行已滤掉）");
        std::string joined;
        for (const auto& s : syls) joined += s.text;
        check(joined == "你好世界Hello", "词序正确、标点被跳过、英文未被拆成字母");
        check(syls[0].spanEnd == 960 && syls[1].spanEnd == 1920,
              "延续符让前一个字的区间延长到下一个有效事件");
        check(syls[2].tick == 1920 && syls[3].tick == 1920 &&
              syls[2].spanEnd == 2880 && syls[3].spanEnd == 2880,
              "同一 tick 的多个字合成一批并共享右端");
        check(syls[4].spanEnd == 0, "末批右端留给对齐阶段填「曲终之后」");

        LyricAssignment m = assignMidiLyrics(d, 1);
        check(m.at.size() == 5, "5 个音节各挂到一个真实音头");
        check(m.at.count(0) && m.at[0].text == "你" && m.at[0].noteCount == 2 &&
              m.at[0].lastNoteTick == 480, "「你」拖过 0/480 两个音");
        check(m.at.count(960) && m.at[960].text == "好" && m.at[960].noteCount == 2,
              "「好」拖过 960/1440 两个音");
        check(m.at.count(1920) && m.at[1920].text == "世" &&
              m.at[1920].noteCount == 1 && m.at.count(2400) && m.at[2400].text == "界",
              "同批的「世」「界」在区间内均分，各唱一个音");
        check(m.at.count(2880) && m.at[2880].text == "Hello" &&
              m.at[2880].noteCount == 2, "「Hello」拖到曲终两个音");
        check(m.melismas.size() == 3, "只有 3 组一字多音");
        check(m.charsTotal == 5 && m.charsPlaced == 5 && m.charsSkipped() == 0,
              "内置歌词五个音节全部落到音头上（统计与 LRC 同一口径）");
        check(m.groupAt(480) == 1 && m.groupAt(3360) == 3 && m.groupAt(3841) == 0,
              "groupAt 覆盖延长音与末组，曲终之后出界");
        check(assignMidiLyrics(d, -1).empty(), "轨道号无效时结果为空");

        check(midiLyricTrack(d) == 1, "歌词事件所在轨被识别为人声轨");
        check(pickMelodyTrack(d) == 1, "有柱式和弦伴奏干扰时仍选 Vocal 轨");
        double sVocal = -1e9, sPiano = -1e9;
        for (const auto& p : profileTracks(d)) {
            if (p.track == 1) sVocal = p.score;
            if (p.track == 2) sPiano = p.score;
        }
        check(sVocal > sPiano, "人声轨得分高于伴奏轨（内置歌词轨证据生效）");

        check(lyricSourceOf(d, nullptr) == LyricSource::Midi, "未给 LRC 时来源是 MIDI 内置");
        check(lyricSourceLabel(d, nullptr).find("MIDI 内置") != std::string::npos,
              "页眉标注歌词来源");
        check(resolveLyrics(d, nullptr, 1).at.size() == 5, "统一入口回退到内置歌词");

        std::vector<LyricLine> ext = {{0, "甲乙"}};
        LyricAssignment e = resolveLyrics(d, &ext, 1);
        check(lyricSourceOf(d, &ext) == LyricSource::External, "显式 LRC 优先于内置歌词");
        check(e.at.count(0) && e.at[0].text == "甲" && !e.at.count(960),
              "优先级切换后按 LRC 规则分配，不再用内置 tick");

        MidiData d2 = d;
        d2.midiLyrics.clear();
        check(lyricSourceOf(d2, nullptr) == LyricSource::None &&
              resolveLyrics(d2, nullptr, 1).empty(),
              "--no-midi-lyrics 清空事件后彻底无词");

        // format 0（只有一条有音符的轨）与歌词分散在多轨时，轨号不可信
        MidiData d3 = d;
        d3.notes.erase(std::remove_if(d3.notes.begin(), d3.notes.end(),
                                      [](const NoteEvent& x) { return x.track == 2; }),
                       d3.notes.end());
        check(midiLyricTrack(d3) == -1, "只有一条有音符的轨时不采信歌词轨号");
        // 歌词分散到多轨：不再一律放弃，而是取音节最多的那条（这里 4:1），
        // 被忽略的轨数 / 音节数要如实记下来，供页眉说明。
        MidiData d4 = d;
        d4.midiLyrics[1].track = 2;
        const LyricTrackPick p4 = pickMidiLyricTrack(d4);
        check(p4.track == 1 && p4.syllables == 4 &&
                  p4.droppedTracks == 1 && p4.droppedSyllables == 1,
              "多轨歌词取音节最多的一轨，实际: 轨 " + std::to_string(p4.track) +
                  " / " + std::to_string(p4.syllables) + " 音节 / 丢弃 " +
                  std::to_string(p4.droppedTracks) + " 轨 " +
                  std::to_string(p4.droppedSyllables) + " 音节");
        check(midiLyricTrack(d4) == 1, "被采信的歌词轨仍须有音符");
        check(droppedLyricNote(d4).find("另 1 轨的 1 个音节已忽略") != std::string::npos,
              "忽略提示可读，实际: " + droppedLyricNote(d4));
        check(droppedLyricNote(d).empty(), "只有一条歌词轨时不提示忽略");
        check(normalizeMidiLyrics(d4).size() == 5 - 1,
              "规整结果只含被采信那条轨的 4 个音节");
        check(lyricSourceLabel(d4, nullptr).find("另 1 轨") != std::string::npos,
              "页眉的歌词来源也带上忽略说明");

        // ---- 逐轨音节表与「词在哪一轨」的体检提示 ----
        // 网页提示栏原来只会说「此文件自带 N 个歌词音节」，选了没有词的那条轨
        // 就变成「此文件没有内置歌词」——文件明明有词，只是不在这一轨上。
        const auto byTrack = lyricSyllablesByTrack(d4);
        check(byTrack.size() == 2 && byTrack[0].first == 1 && byTrack[0].second == 4 &&
                  byTrack[1].first == 2 && byTrack[1].second == 1,
              "逐轨音节表只列能唱的轨、按轨号升序");
        check(midiLyricHint(MidiData(), -1) == "此文件没有内置歌词",
              "全曲无词时的提示");
        // v1.294.0：0x05 事件全是不可唱的元数据 / 延续符时，不能和「文件里
        // 连一条歌词事件都没有」混成同一句「此文件没有内置歌词」。CLI 会
        // 如实说「N 条事件里没有可唱音节」，网页提示必须同口径。
        MidiData dmeta = d;
        dmeta.midiLyrics = {
            {0,    "@KMIDI KARAOKE FILE", 1},
            {0,    "@TITLE=DEMO", 1},
            {480,  "-", 1},
            {960,  "+", 1},
            {1440, "/", 1},
        };
        const std::string metaOnly = midiLyricHint(dmeta, -1);
        check(metaOnly.find("MIDI 内置歌词: 5 条事件里没有可唱音节") !=
                      std::string::npos &&
                  metaOnly.find("此文件没有内置歌词") == std::string::npos,
              "只有元数据歌词事件时点明事件数与成因，实际: " + metaOnly);
        check(midiLyricHint(dmeta, -1, true, true) == metaOnly,
              "外部歌词在场时仍说真有 N 条事件但无可唱音节，不谎报让位");
        // v1.295.0：全曲解析的 data 有 5 条不可唱事件，但当前轨 / format 2
        // 当前段只渲染到其中 2 条时，那句必须报 2 而不是全曲 5——CLI 的
        // builtinLyricEvents 就是按轨过滤后的数。默认 -1 仍沿用全曲旧口径。
        check(midiLyricHint(dmeta, 0, true, false, nullptr, 2).find(
                  "MIDI 内置歌词: 2 条事件里没有可唱音节") != std::string::npos,
              "无可唱音节按渲染口径报当前轨的事件数，不报全曲");
        // v1.296.0：当前轨 0 条、而文件别处还有不可唱事件时，CLI 因本轨
        // builtinLyricEvents==0 一声不吭；网页也不能把别的轨的事件算成
        // 「此文件没有内置歌词」。真的一条事件都没有才保留原句。
        check(midiLyricHint(dmeta, 2, true, false, nullptr, 0).empty(),
              "当前范围无事件但文件别处有不可唱事件时不说「此文件没有歌词」");
        check(midiLyricHint(dmeta, 2, true, true, nullptr, 0).empty(),
              "外部歌词在场时同样不给假的「没有内置歌词」与让位建议");
        check(midiLyricHint(MidiData(), 2, true, false, nullptr, 0) ==
                  "此文件没有内置歌词",
              "文件真无歌词事件时维持原句");
        // v1.298.0：轨 1/2 有真词、轨 0 只有 @KMIDI 与延续符时，全曲 counts
        // 非空，不能因此把「轨 0 没有歌词、选回自动才会用上」说成事实——CLI
        // 对这份文件报的是「3 条事件里没有可唱音节」。显式给出渲染口径的
        // 可唱音节数 0 才走这一支；不给（默认 -1）时旧口径逐字节不变。
        MidiData dmix = d4;
        dmix.midiLyrics.push_back({0, "@KMIDI KARAOKE FILE", 0});
        dmix.midiLyrics.push_back({480, "-", 0});
        dmix.midiLyrics.push_back({960, "_", 0});
        const std::string mixHint =
            midiLyricHint(dmix, 0, true, false, nullptr, 3, true, 0);
        check(mixHint.find("MIDI 内置歌词: 3 条事件里没有可唱音节") !=
                      std::string::npos &&
                  mixHint.find("轨 0 没有歌词") == std::string::npos,
              "当前轨只有不可唱事件时按 CLI 报事件数，不谎称没有歌词，实际: " + mixHint);
        check(midiLyricHint(dmix, 0, true, false, nullptr, 3).find(
                  "轨 0 没有歌词") != std::string::npos,
              "不给渲染音节数时维持旧口径，钉住因果");
        check(midiLyricHint(d, -1).find("此文件自带 5 个歌词音节（轨 1）") != std::string::npos &&
                  midiLyricHint(d, -1).find("另 ") == std::string::npos,
              "自动模式点明词在第几轨，且不谎报丢弃，实际: " + midiLyricHint(d, -1));
        check(midiLyricHint(d4, -1).find("另 1 轨的 1 个音节已忽略") != std::string::npos,
              "自动模式复用 droppedLyricNote 的口径，实际: " + midiLyricHint(d4, -1));
        check(midiLyricHint(d, 1) == "轨 1 自带 5 个歌词音节",
              "选中轨有词、别处没有时只说数量，实际: " + midiLyricHint(d, 1));
        check(midiLyricHint(d4, 2).find("轨 2 自带 1 个歌词音节") != std::string::npos &&
                  midiLyricHint(d4, 2).find("另 1 轨的 4 个音节不参与") != std::string::npos,
              "单轨模式下别的轨注明不参与，实际: " + midiLyricHint(d4, 2));
        // 这条是本次真正的缺陷：说「此文件没有内置歌词」会把人骗去找一个
        // 根本不存在的 LRC。
        const std::string noLyric = midiLyricHint(d, 2);
        check(noLyric.find("轨 2 没有歌词") != std::string::npos &&
                  noLyric.find("5 个音节在轨 1") != std::string::npos &&
                  noLyric.find("此文件没有内置歌词") == std::string::npos,
              "选中没词的轨时不能说「此文件没有」，实际: " + noLyric);
        check(midiLyricHint(d, 2).find("「自动」") != std::string::npos,
              "选中没词的轨时给出可操作的建议");
        // v1.290.0：format 2 各轨是独立序列，「选回自动」仍是第一段，
        // 词在第二段时照做一句都印不出来，必须指到真正有词的那一段。
        MidiData df2 = d;
        df2.format = 2;
        df2.format2SequenceCount = 2;
        df2.format2UsedTrack = 0;
        const std::string f2none = midiLyricHint(df2, 0);
        check(f2none.find("选到轨 1") != std::string::npos &&
                  f2none.find("「自动」") == std::string::npos,
              "format 2 选了没词的段时指到有词的那段，不叫用户选回自动，实际: " +
                  f2none);
        const std::string f2auto = midiLyricHint(df2, -1);
        check(f2auto.find("；这些词在另一段，选到轨 1") != std::string::npos,
              "format 2 自动模式也点明词不在当前段，实际: " + f2auto);
        const std::string f2ext = midiLyricHint(df2, 0, true, true);
        check(f2ext.find("外部歌词优先") != std::string::npos &&
                  f2ext.find("选到轨 1") == std::string::npos,
              "外部歌词在场时不再给内置歌词的选段建议，实际: " + f2ext);
        // v1.291.0：format 2 的另一条轨也有词时，自动模式的提示先说「另 N 轨
        // 已忽略」，再接选段建议。v1.290.0 两处标点叠加会拼出「，；」。
        MidiData df2drop = d4;
        df2drop.format = 2;
        df2drop.format2SequenceCount = 3;
        df2drop.format2UsedTrack = 0;
        const std::string f2drop = midiLyricHint(df2drop, -1);
        check(f2drop.find("另 1 轨的 1 个音节已忽略；这些词在另一段，选到轨 1") !=
                  std::string::npos && f2drop.find("，；") == std::string::npos,
              "format 2 多轨歌词的提示标点不叠成「，；」，实际: " + f2drop);
        check(midiLyricHint(df2drop, 0).find("选到轨 1") != std::string::npos &&
                  midiLyricHint(df2drop, 0).find("「自动」") == std::string::npos,
              "另一段也有词时，选中没词的第一段仍指到正确段落");
        check(midiLyricHint(df2drop, -1, true, true).find("这些词在另一段") ==
                  std::string::npos,
              "外部歌词已让位时不再给选段建议（多轨样本）");
        // v1.292.0：关掉内置歌词那一句的事件数必须按渲染口径给。d4 全曲
        // 5 条事件分散两轨，选轨 1 时 CLI 只丢掉这一轨的 1 条；format 2
        // 默认段本身没词时，全曲那 4 条属于别的独立序列，一句都不该说丢。
        const std::string offOne = midiLyricHint(d4, 1, false, false, nullptr, 1);
        check(offOne == "已忽略 MIDI 内置歌词: 1 个事件" &&
                  d4.midiLyrics.size() > 1,
              "关内置歌词按渲染口径数事件，不数全曲其余轨，实际: " + offOne);
        const std::string offF2 = midiLyricHint(df2, -1, false, false, nullptr, 0);
        check(offF2.empty() && !df2.midiLyrics.empty(),
              "format 2 默认段没词时不报 0 条、不说全曲没词，实际: " + offF2);
        const std::string offLegacy =
            midiLyricHint(d4, -1, false);
        check(offLegacy == "已忽略 MIDI 内置歌词: " +
                  std::to_string(d4.midiLyrics.size()) + " 个事件",
              "不传渲染口径时沿用旧计数，旧调用点逐字节不变");
        // v1.192.0：外部歌词已在用时，内置歌词整体让位。此时再说「选回自动
        // 才会用上」是假建议——自动模式仍优先外部歌词，照做只会换掉旋律轨。
        const std::string extHint = midiLyricHint(d, 2, true, true);
        check(extHint.find("外部歌词优先，MIDI 内置歌词已让位") != std::string::npos &&
                  extHint.find("「自动」") == std::string::npos,
              "外部歌词在场时不再建议选回自动，实际: " + extHint);
        check(midiLyricHint(d, -1, true, true).find(
                  "；外部歌词优先，MIDI 内置歌词已让位") != std::string::npos,
              "自动模式也说明内置歌词已让位，实际: " + midiLyricHint(d, -1, true, true));
        check(midiLyricHint(d, 1, true, true).find(
                  "轨 1 自带 5 个歌词音节；外部歌词优先，MIDI 内置歌词已让位") !=
                  std::string::npos,
              "选中自带词的轨同样说明让位，实际: " + midiLyricHint(d, 1, true, true));
        // v1.293.0：让位只在当前渲染口径真有内置歌词被顶掉时才说。data 是
        // 全曲解析，format 2 默认段 / 所选轨没词时，别处的词与本次渲染无关。
        const std::string extNoScopeF2 =
            midiLyricHint(df2, 0, true, true, nullptr, -1, false);
        check(extNoScopeF2.find("已让位") == std::string::npos &&
                  extNoScopeF2.find("选到轨 1") == std::string::npos,
              "format 2 当前段没词时不谎报让位、也不给假建议，实际: " +
                  extNoScopeF2);
        const std::string extNoScopeTrack =
            midiLyricHint(d, 2, true, true, nullptr, -1, false);
        check(extNoScopeTrack.find("已让位") == std::string::npos &&
                  extNoScopeTrack.find("「自动」") == std::string::npos &&
                  extNoScopeTrack.find("5 个音节在轨 1") != std::string::npos,
              "所选轨没词时只说词在哪，不说已让位/选回自动，实际: " +
                  extNoScopeTrack);

        // v1.285.0：内置歌词只有「自带 N 个音节」而谱面印的字更少时，页眉与
        // 网页提示栏都要说出「挂上几字、几字没挂上」，且与 CLI 警告同源。
        // 另加第 6 个字落在末音（tick 3840 == 曲终）之后，挂不上。
        MidiData dt285 = d;
        dt285.midiLyrics.push_back({3840, "\xE6\x99\x9A", 1});
        const LyricAssignment pt285 = midiLyricPlacement(dt285, -1);
        check(pt285.charsTotal == 6 && pt285.charsPlaced == 5 && pt285.charsSkipped() == 1,
              "内置歌词落位统计：6 个字挂上 5 个，末字在曲终后挂不上");
        const std::string ht285 = lyricSourceLabel(dt285, nullptr);
        check(ht285 == "歌词：MIDI 内置（6 音节，挂上 5 字，1 字没有音头可挂）",
              "页眉说出挂上 5 字、1 字没有音头可挂，实际: " + ht285);
        const std::string dtAuto285 = midiLyricHint(dt285, -1);
        check(dtAuto285.find("此文件自带 6 个歌词音节（轨 1），挂上 5 字，1 字没有音头可挂") !=
                  std::string::npos,
              "自动模式提示挂上数，实际: " + dtAuto285);
        const std::string dtOne285 = midiLyricHint(dt285, 1);
        check(dtOne285.find("轨 1 自带 6 个歌词音节，挂上 5 字，1 字没有音头可挂") !=
                  std::string::npos,
              "单轨模式提示挂上数，实际: " + dtOne285);
        check(lyricSourceLabel(d, nullptr).find("挂上") == std::string::npos &&
                  midiLyricHint(d, -1).find("挂上") == std::string::npos,
              "全部挂上时页眉与提示栏维持原句，不追加挂上数");
        const std::string dtExt285 = midiLyricHint(dt285, -1, true, true);
        check(dtExt285.find("已让位") != std::string::npos &&
                  dtExt285.find("挂上") == std::string::npos,
              "外部歌词让位时内置歌词不再报挂上数，实际: " + dtExt285);
        // 提示栏的落位必须与谱面同一口径：量化把两个相邻音头并成一个之后，
        // 未量化的 4 个音头会报「挂上 4 字」，谱面只印得出 3 个字（v1.285.0）。
        MidiData dtq285;
        dtq285.division = 480;
        dtq285.timeSig.valid = true;
        NoteEvent qn285;
        qn285.track = 1; qn285.channel = 0;
        const long qStart285[4] = {0, 6, 480, 960};
        const long qDur285[4] = {470, 474, 480, 480};
        for (int i = 0; i < 4; i++) {
            qn285.startTicks = qStart285[i];
            qn285.durationTicks = qDur285[i];
            qn285.pitch = 60 + i;
            dtq285.notes.push_back(qn285);
        }
        const char* qTxt285[4] = {"\xE7\x94\xB2", "\xE4\xB9\x99",
                               "\xE4\xB8\x99", "\xE4\xB8\x81"};
        for (int i = 0; i < 4; i++)
            dtq285.midiLyrics.push_back({qStart285[i], qTxt285[i], 1});
        const LyricAssignment pq2854285 = midiLyricPlacement(dtq285, -1);
        check(pq2854285.charsTotal == 4 && pq2854285.charsPlaced == 4,
              "量化前 4 个字各挂一个音头");
        quantizeTiming(dtq285);
        const LyricAssignment pq285 = midiLyricPlacement(dtq285, -1);
        check(pq285.charsTotal == 4 && pq285.charsPlaced == 3 && pq285.charsSkipped() == 1,
              "量化并掉一个音头后 4 个字只挂上 3 个");
        const std::string hq285 = lyricSourceLabel(dtq285, nullptr);
        check(hq285 == "歌词：MIDI 内置（4 音节，挂上 3 字，1 字没有音头可挂）",
              "量化后的页眉说出挂上 3 字，实际: " + hq285);
        // 调用方传入的落位（比如按渲染口径另算的那份）优先于就地重算：
        // 传未量化的 4/4 统计进来时提示就不应再追加「挂上」后半句。
        check(midiLyricHint(dtq285, -1).find("挂上 3 字") != std::string::npos,
              "默认按传入 data 自己算落位，实际: " + midiLyricHint(dtq285, -1));
        check(midiLyricHint(dtq285, -1, true, false, &pq2854285).find("挂上") == std::string::npos,
              "显式传入落位时以传入结果为准，实际: " +
                  midiLyricHint(dtq285, -1, true, false, &pq2854285));

        // v1.286.0：外部歌词页眉要说对格式（JSON 曾被写成「外部 LRC」），
        // 丢字时也要像内置歌词一样报挂上数；落位与 HTML 实印同一份。
        MidiData de286;
        de286.division = 480;
        de286.timeSig.valid = true;
        NoteEvent en286;
        en286.track = 1; en286.channel = 0; en286.durationTicks = 440;
        for (int i = 0; i < 4; i++) {
            en286.startTicks = i * 480;
            en286.pitch = 60 + i;
            de286.notes.push_back(en286);
        }
        std::vector<LyricLine> ex286;
        for (int i = 0; i < 6; i++) ex286.push_back({i * 480, "a"});
        const std::string hExtLrc286 =
            lyricSourceLabel(de286, &ex286, LyricFormat::Lrc);
        check(hExtLrc286 == "歌词：外部 LRC（6 字，挂上 4 字，2 字没有音头可挂）",
              "外部 LRC 丢 2 字时页眉报挂上 4 字，实际: " + hExtLrc286);
        const std::string hExtJson286 =
            lyricSourceLabel(de286, &ex286, LyricFormat::Json);
        check(hExtJson286 == "歌词：外部 JSON（6 字，挂上 4 字，2 字没有音头可挂）",
              "外部 JSON 歌词的格式标注是 JSON 而不是 LRC，实际: " + hExtJson286);
        std::vector<LyricLine> ex286b;
        for (int i = 0; i < 4; i++) ex286b.push_back({i * 480, "x"});
        check(lyricSourceLabel(de286, &ex286b, LyricFormat::Json) == "歌词：外部 JSON" &&
              lyricSourceLabel(de286, &ex286b, LyricFormat::Lrc) == "歌词：外部 LRC",
              "全部挂上时页眉保持原句、只换格式名");
        check(lyricSourceLabel(de286, &ex286b).find("歌词：外部 LRC") == 0,
              "不传格式时沿用旧默认（LRC），既有调用不受影响");
        check(lyricSourceLabel(de286, nullptr, LyricFormat::Json).empty(),
              "没有歌词时格式参数不影响空标注");

        // 轨道诊断里的「歌词 N 字」必须数可唱音节，不能数 0x05 事件数：
        // d 的歌词轨有 9 条事件（含 @KMIDI / - / / 等），只有 5 个字。
        MidiData ts = d;
        ts.trackCount = 3;
        const auto sums = trackSummaries(ts);
        check(sums.size() == 3 && sums[1].lyrics == 5 && sums[2].lyrics == 0,
              "轨道诊断的歌词字数是可唱音节数，不是事件数");

        MidiData d5;
        d5.midiLyrics = {{0, "  ", 1}, {0, "- -", 1}, {0, "/", 1}, {0, "！", 1}};
        check(normalizeMidiLyrics(d5).empty(), "纯空白/延续符/换行/标点不产生音节");
        check(normalizeMidiLyrics(MidiData()).empty(), "没有内置歌词时规整结果为空");
        NoteEvent v;
        v.track = 1; v.channel = 0; v.startTicks = 0; v.durationTicks = 480; v.pitch = 60;
        d5.notes.push_back(v);
        NoteEvent w = v; w.track = 2;
        d5.notes.push_back(w);
        check(midiLyricTrack(d5) == -1, "只有元数据/延续符时不采信歌词轨号");
        check(lyricSyllablesByTrack(d5).empty(), "只有元数据/延续符时逐轨音节表为空");
        check(midiLyricHint(d5, -1).find(
                  "MIDI 内置歌词: 4 条事件里没有可唱音节") != std::string::npos,
              "全是元数据时点明事件数与成因，不再和真没事件混成一句");

        // ---- 选中一条「没有旋律音符」的轨：说清这条轨里有什么、旋律在哪 ----
        // 旧行为只有一句「无音符」：twolyrics.mid 的轨 2 带着 10 个字、
        // drums.mid 的轨 3 带着 192 个鼓件音，都被说成「什么都没有」，
        // 而旋律就在隔壁那条轨上。
        const std::string h0 = emptyTrackHint(ts, 0);
        check(h0.find("旋律在轨 ") != std::string::npos && h0.find("只有") == std::string::npos,
              "只有元数据的轨只说旋律在哪条轨，实际: " + h0);
        check(emptyTrackHint(ts, 2).empty(),
              "有旋律音符的轨不该给这句提示，实际: " + emptyTrackHint(ts, 2));
        check(emptyTrackHint(ts, 9).find("实际只有 3 轨（0~2）") != std::string::npos,
              "轨号越界时说清实际只有几轨，实际: " + emptyTrackHint(ts, 9));
        check(emptyTrackHint(MidiData(), 0).find("没有解析到任何轨道") != std::string::npos,
              "空数据不崩，也不假装有轨");

        MidiData hd;
        hd.trackCount = 3;
        hd.drumNotesByTrack[2] = 12;
        NoteEvent hn;
        hn.track = 1; hn.channel = 0; hn.startTicks = 0; hn.durationTicks = 480; hn.pitch = 60;
        hd.notes.push_back(hn);
        const std::string hdrum = emptyTrackHint(hd, 2);
        check(hdrum.find("只有 12 个鼓件音") != std::string::npos &&
                  hdrum.find("旋律在轨 1（1 音）") != std::string::npos,
              "鼓轨的提示写明鼓件音数与旋律所在轨，实际: " + hdrum);

        MidiData hl = hd;
        hl.drumNotesByTrack.clear();
        hl.midiLyrics = {{0, "春江花月夜", 2}};
        const std::string hly = emptyTrackHint(hl, 2);
        check(hly.find("只有 5 个歌词音节") != std::string::npos &&
                  hly.find("旋律在轨 1") != std::string::npos,
              "只有歌词的轨写明音节数，实际: " + hly);

        MidiData solo = hl;
        solo.notes.clear();   // 全曲都没有旋律：别再硬指一条「旋律轨」
        check(emptyTrackHint(solo, 2) == "该轨只有 5 个歌词音节",
              "全曲无音符时只报这条轨里有什么，实际: " + emptyTrackHint(solo, 2));
    }

    std::cout << "\n测试自由文本的显示安全（轨名里的控制字符）\n";
    {
        // 0x03 轨名是**文件内容**，不是可信字面量。旧版把它原样拼进三端：
        // 换行把「一行一轨」的诊断表撕成两行，ESC[31m 到终端上真的变红
        // （终端转义注入），80 个汉字的名字把整行撑到 160 列；HTML 页眉也
        // 原样带出 ESC / 0x01。两条口径刻意分开：文档丢字符（不把噪声塞进
        // 谱面），诊断转义成看得见的写法（它要回答「名字里到底有什么」）。
        check(dropControlChars("abc") == "abc", "普通文本原样通过");
        check(dropControlChars("A\nB") == "A\nB", "换行是合法空白，保留");
        check(dropControlChars("A\tB\r") == "A\tB\r", "tab / CR 同样保留");
        check(dropControlChars(std::string("A\x01") + "B") == "AB", "0x01 被丢掉");
        check(dropControlChars(std::string("A\x1b[31m") + "B") == "A[31mB",
              "ESC 被丢掉（终端不再执行这条 ANSI 序列）");
        check(dropControlChars(std::string("A\x7f") + "B") == "AB", "DEL 被丢掉");
        check(dropControlChars("") == "", "空串不崩");
        check(dropControlChars("中文 A&<B>") == "中文 A&<B>",
              "只删控制字符；& < > 留给各自的转义层，别在这里顺手改");

        check(escapeForTerminal("abc") == "abc", "可见文本原样");
        check(escapeForTerminal("A\nB") == "A\\nB", "换行转成看得见的 \\n");
        check(escapeForTerminal("A\rB") == "A\\rB", "回车转成 \\r");
        check(escapeForTerminal("A\tB") == "A\\tB", "tab 转成 \\t");
        check(escapeForTerminal("say \"Q\"") == "say \\\"Q\\\"",
              "双引号要转义，否则外层那对引号配不上对");
        check(escapeForTerminal("C:\\dir") == "C:\\\\dir", "反斜杠自己也要转义");
        check(escapeForTerminal(std::string("A\x1b[31m") + "B") == "A\\x1b[31mB",
              "ESC 转成 \\x1b，用户才看得出文件里是转义序列");
        check(escapeForTerminal(std::string("A\x01") + "B") == "A\\x01B", "0x01 转成 \\x01");
        check(escapeForTerminal(std::string("A\x7f")) == "A\\x7f", "DEL 转成 \\x7f");

        // 截断按**字符**算（不是字节），且必须在最后一个完整字符后下刀。
        std::string many;
        for (int i = 0; i < 50; i++) many += "长";
        const std::string cut = escapeForTerminal(many, 40);
        check(cut.size() == 40 * 3 + 3,
              "40 个汉字截断后应是 123 字节（120 + 省略号），实际: " +
                  std::to_string(cut.size()));
        check(cut.compare(cut.size() - 3, 3, "…") == 0, "截断处留省略号，不静默");
        check(escapeForTerminal(many, 50) == many, "刚好等于上限时不截断");
        check(escapeForTerminal(many, 51) == many, "短于上限时不截断");
        check(escapeForTerminal(many, 0) == many, "maxChars=0 表示不截断");
        // 先截断再转义：反过来做，截断点会落在 \x1b 这种 4 字符转义中间。
        check(escapeForTerminal(std::string(40, 'a') + "\x1b[31m", 40) ==
                  std::string(40, 'a') + "…",
              "转义序列整个落在截断点之外，不会留下半截 \\x");

        // 文本谱专用：段落名里的结构字符折叠成全角。全角字形近似、但在文本谱
        // 里没有语法含义——'|' 不再是小节线、']' 不再提前收尾标记、换行不撕行。
        check(escapeForTextScore("Verse") == "Verse", "普通段落名原样通过");
        check(escapeForTextScore("Verse|Chorus") == "Verse\xEF\xBD\x9C" "Chorus",
              "竖线折叠成全角 ｜，不再被当成小节线");
        check(escapeForTextScore("A]B[C") ==
                  std::string("A\xEF\xBC\xBD") + "B" + "\xEF\xBC\xBB" + "C",
              "方括号折叠成全角，stripMarks 不会提前收尾");
        check(escapeForTextScore("A\nB\rC") == "A B C",
              "换行折成空格，一行谱不会被撕成两行");
        check(escapeForTextScore("中文 段落 &<name>") == "中文 段落 &<name>",
              "只折叠结构字符；可见文字与 & < > 留给各自的输出层");
        check(escapeForTextScore("") == "", "空串不崩");

        // 页眉的「声部：」是单行摘要，轨名里的换行会把它撕成两行。
        MidiData hp;
        hp.trackCount = 1;
        hp.trackNames[0] = std::string("Line\nBreak ") + "\x1b[31m" + "RED";
        NoteEvent hpNote;
        hpNote.track = 0; hpNote.channel = 0;
        hpNote.startTicks = 0; hpNote.durationTicks = 480; hpNote.pitch = 60;
        hp.notes.push_back(hpNote);
        const std::string ps = partSummary(hp);
        check(ps.find('\n') == std::string::npos && ps.find('\x1b') == std::string::npos,
              "页眉声部名不含换行与 ESC，实际: " + ps);
        // 控制字符丢掉之后，剩下的空白压成一个空格（HTML 本来就这么折叠）：
        // 文本谱与网页对同一个名字必须给出同样的形状，而不是一个断行、一个空格。
        check(ps == "声部：Line Break [31mRED",
              "空白压成单空格、可见文字一个字都不少，实际: " + ps);
    }

    std::cout << "\n测试中途变拍号（拍号 map / 逐小节网格）\n";
    {
        // 4/4 ×2 -> 3/4 ×2 -> 6/8 ×2，伴奏轨还重复声明了同样的 0x58。
        // 旧实现拿最后一次 0x58 覆盖 data.timeSig，整份谱子按 6/8 划小节线，
        // 并连带触发「弱起 4 拍」误判——这是这份回归要锁住的核心場景。
        SmfTrack cond, vocal, piano;
        cond.at(0,    ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        cond.at(3840, ev({0xFF, 0x58, 0x04, 3, 2, 24, 8}));
        cond.at(6720, ev({0xFF, 0x58, 0x04, 6, 3, 24, 8}));
        piano.at(0,    ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));   // 多轨重复声明
        piano.at(3840, ev({0xFF, 0x58, 0x04, 3, 2, 24, 8}));
        auto addNote = [&](long tick, long dur) {
            vocal.at(tick, ev({0x90, 60, 90}));
            vocal.at(tick + dur, ev({0x80, 60, 0}));
        };
        for (long t : {0L, 480L, 960L, 1440L, 1920L, 2400L, 2880L, 3360L}) addNote(t, 480);
        for (long t : {3840L, 4320L, 4800L, 5280L, 5760L, 6240L}) addNote(t, 480);
        for (long t = 6720; t <= 9360; t += 240) addNote(t, 240);

        auto bytes = buildSmf(3, 480, {cond, vocal, piano});
        MidiData d;
        bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
        check(ok, "带变拍号的 SMF 能解析");
        check(d.timeSigChanges.size() == 3,
              "三次 0x58 全部记进 map，实际 " + std::to_string(d.timeSigChanges.size()));
        check(d.timeSig.toString() == "4/4", "data.timeSig 是曲首拍号，不是最后一个 6/8");
        check(meterChangesOf(d).size() == 2, "多轨重复声明不算变拍号");

        const BarGrid g = barGridOf(d);
        check(g.barStart(0) == 0 && g.barStart(1) == 1920 && g.barStart(2) == 3840 &&
              g.barStart(3) == 5280 && g.barStart(4) == 6720 && g.barStart(5) == 8160,
              "小节边界按 4/4(1920) / 3/4(1440) / 6/8(1440) 逐段铺开");
        check(g.barSpan(0) == 1920 && g.barSpan(2) == 1440 && g.barSpan(4) == 1440,
              "各段小节时长正确");
        check(g.sigForBar(0).toString() == "4/4" && g.sigForBar(2).toString() == "3/4" &&
              g.sigForBar(4).toString() == "6/8", "每小节拿到自己的拍号");
        check(g.beatsForBar(2) == 3 && g.beatsForBar(4) == 6, "每小节拍数随拍号变化");
        check(g.meterChangedAt(2) && g.meterChangedAt(4) && !g.meterChangedAt(3),
              "只有变化小节才标新拍号");
        check(g.barIndex(3839) == 1 && g.barIndex(3840) == 2 &&
              g.barIndex(5279) == 2 && g.barIndex(5280) == 3 && g.barIndex(6720) == 4,
              "tick -> 小节号跨段连续");
        check(g.barStart(20) > 9600, "表尾之后按最后一段长度安全外推");
        // v1.85.0：表尾外推必须封顶。旧版 barIndex 无上限外推，畸形 delta-time
        // 把 tick 推到数亿时会返回上千万的小节号，调用方「补空小节」循环随之爆炸。
        check(g.barIndex(500000000L) <= (long)g.starts.size() + BarGrid::kMaxExtrapBars,
              "巨额 tick 的表尾外推被封顶（不再放大到千万级）");
        check(g.barIndex(3840) == 2, "封顶不影响表内小节号");
        check(meterSummary(d) == "4/4 → 3/4(第3小节) → 6/8(第5小节)",
              "页眉摘要列出每次变化及其小节号: " + meterSummary(d));
        check(detectPickupTicks(d) == 0, "多拍号曲目禁用自动弱起判定");
        check(g.pickup == 0, "不再误判出「弱起 4 拍」");
        check(formatJianpu(d, KeyEstimate{0, true}).find("[3/4]") != std::string::npos,
              "文本谱在变化小节印出新拍号");

        // 反证：把这同一份数据伪装成「全曲 6/8」，弱起误判就会重现
        MidiData fake = d;
        fake.timeSigChanges.clear();
        fake.timeSig = TimeSignature{6, 3, true};
        check(detectPickupTicks(fake) > 0,
              "反证：若只认最后一个拍号，这份素材确实会被误判为弱起");

        // 手动 --pickup 与变拍号可以共存
        MidiData manual = d;
        manual.pickupTicks = 480;
        BarGrid gm = barGridOf(manual);
        check(gm.pickup == 480 && gm.barStart(0) == 0 && gm.barStart(1) == 480,
              "手动弱起与拍号 map 共存时网格仍正确");

        // 0x58 落在小节中间：在那里截断，新拍号从事件 tick 起生效
        MidiData mid = d;
        mid.timeSigChanges = {{0, TimeSignature{4, 2, true}},
                              {3000, TimeSignature{3, 2, true}}};
        mid.timeSig = TimeSignature{4, 2, true};
        BarGrid gmid = barGridOf(mid);
        bool cut = false;
        for (long s : gmid.starts) if (s == 3000) cut = true;
        check(cut && gmid.barIndex(3000) > 1, "拍号事件落在小节中间时截断该小节");

        // 单拍号文件：边界表与旧的等距除法完全等价
        MidiData plain = d;
        plain.timeSigChanges = {{0, TimeSignature{4, 2, true}}};
        plain.timeSig = TimeSignature{4, 2, true};
        BarGrid gp = barGridOf(plain);
        check(meterChangesOf(plain).empty() && !gp.hasMeterChange() &&
              gp.barStart(3) == 5760 && gp.barSpan(2) == 1920 &&
              meterSummary(plain) == "4/4", "单拍号文件行为与旧版一致");
    }

    std::cout << "\n测试中途转调（调号 map / KeyMap）\n";
    {
        // 1=C ×4 小节 -> 1=D ×4 -> 1=F ×4，伴奏轨还重复声明了 0x59。
        // 旧实现拿最后一次 0x59 覆盖 data.keySig，整份谱子都会按 F 大调
        // 换算唱名。旋律每小节第一个音故意都放 C4=60，一眼能看出三段
        // 应该记作 1 / #6, / 5,。
        SmfTrack cond, vocal, piano;
        cond.at(0,     ev({0xFF, 0x59, 0x02, 0x00, 0x00}));       // sf=0  C
        cond.at(7680,  ev({0xFF, 0x59, 0x02, 0x02, 0x00}));       // sf=+2 D
        cond.at(15360, ev({0xFF, 0x59, 0x02, 0xFF, 0x00}));       // sf=-1 F
        cond.at(0,     ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        piano.at(0,    ev({0xFF, 0x59, 0x02, 0x00, 0x00}));       // 多轨重复声明
        piano.at(7680, ev({0xFF, 0x59, 0x02, 0x02, 0x00}));
        auto addNote = [&](long tick, int pitch) {
            vocal.at(tick, ev({0x90, pitch, 90}));
            vocal.at(tick + 480, ev({0x80, pitch, 0}));
        };
        const int scales[3][4] = {{60, 62, 64, 65}, {60, 62, 64, 66}, {60, 65, 67, 69}};
        for (int seg = 0; seg < 3; seg++)
            for (int bar = 0; bar < 4; bar++)
                for (int b = 0; b < 4; b++)
                    addNote(seg * 7680L + bar * 1920L + b * 480L, scales[seg][b]);

        auto bytes = buildSmf(3, 480, {cond, vocal, piano});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d), "带转调的 SMF 能解析");
        check(d.keySigChanges.size() == 3,
              "三次 0x59 全记进 map，多轨同 tick 已去重，实际 " +
              std::to_string(d.keySigChanges.size()));
        check(d.keySig.valid && d.keySig.sharpsFlats == 0 && !d.keySig.isMinor,
              "data.keySig 固定是曲首调号，不是最后一个 F 大调");
        check(keyChangesOf(d).size() == 2, "只留实质性的转调点");

        const KeyEstimate cMajor{0, true};
        const BarGrid g = barGridOf(d);
        const KeyMap keys(d, cMajor);
        check(keys.hasChange() && keys.changes().size() == 2, "KeyMap 有两处变化");
        check(keys.changes()[0].tick == 7680 && keys.changes()[1].tick == 15360,
              "转调点落在第 5 / 第 9 小节线");
        check(keys.at(0).tonicPitchClass == 0 && keys.at(7679).tonicPitchClass == 0,
              "变化点之前仍是 C 大调");
        check(keys.at(7680).tonicPitchClass == 2 && keys.at(15359).tonicPitchClass == 2,
              "第 5 小节起是 D 大调直到下一次转调");
        check(keys.at(15360).tonicPitchClass == 5 && keys.at(99999).tonicPitchClass == 5,
              "第 9 小节起是 F 大调且延伸到曲终");
        check(pitchToJianpu(60, keys.at(0)) == "1", "C 段 C4 -> 1");
        check(pitchToJianpu(60, keys.at(7680)) == "#6,",
              "D 段同一个 C4 -> #6,（首调八度基准随 1 移动）");
        check(pitchToJianpu(60, keys.at(15360)) == "5,", "F 段同一个 C4 -> 5,");
        check(keys.keyChangedAtBar(4, g) && keys.keyChangedAtBar(8, g) &&
              !keys.keyChangedAtBar(0, g) && !keys.keyChangedAtBar(5, g),
              "只有转调小节才标新调号");
        check(keys.keyAtBar(4, g).tonicPitchClass == 2 &&
              keys.keyAtBar(8, g).tonicPitchClass == 5, "按小节取到生效调性");
        check(keys.summary(g) == "1=C 大调 → 1=D(第5小节) → 1=F(第9小节)",
              "页眉摘要列出每次转调及小节号: " + keys.summary(g));

        const std::string jp = formatJianpu(d, cMajor);
        check(jp.find("1=C 大调 → 1=D(第5小节) → 1=F(第9小节)") != std::string::npos,
              "文本谱页眉写出转调链");
        check(jp.find("[转1=D]") != std::string::npos &&
              jp.find("[转1=F]") != std::string::npos, "文本谱在变化小节标注转调");
        check(jp.find("#6,") != std::string::npos && jp.find("5,") != std::string::npos,
              "文本谱三段唱名确实不同");

        // --key 手工覆盖：转调是相对量，整条链跟着平移，不能跳回 MIDI 的绝对调号
        const KeyMap gKeys(d, KeyEstimate{7, true});
        check(gKeys.summary(g) == "1=G 大调 → 1=A(第5小节) → 1=C(第9小节)",
              "--key G 时转调链整体平移: " + gKeys.summary(g));
        check(gKeys.at(7680).tonicPitchClass == 9 && gKeys.at(15360).tonicPitchClass == 0,
              "手工覆盖后的各段绝对调性正确");
        const KeyMap emKeys(d, KeyEstimate{4, false});
        check(emKeys.summary(g).find("1=G (E小调, 主音=6) → 1=A(第5小节) → 1=C(第9小节)")
              != std::string::npos, "小调按首调 1=关系大调 参与转调");
        check(pitchToJianpu(76, emKeys.at(0)) == "6", "e 小调主音 E5 记作 6");
        check(pitchToJianpu(64, emKeys.at(0)) == "6,",
              "e 小调低八度主音 E4 记作 6,（1=G4 决定八度基准）");

        // --no-key-changes：事件表还在（曲首调号要用），只是不再应用
        MidiData off = d;
        off.applyKeyChanges = false;
        check(keyChangesOf(off).empty() && !KeyMap(off, cMajor).hasChange(),
              "--no-key-changes 关掉整条调号 map");
        check(KeyMap(off, cMajor).at(15360).tonicPitchClass == 0, "关闭后全曲按曲首调");
        check(formatJianpu(off, cMajor).find("转1=D") == std::string::npos,
              "关闭后谱面不再标转调");

        // 只有一个调号 / 多处重复声明同一个调号：都不算转调
        MidiData dup = d;
        dup.keySigChanges = {{0, KeySignature{0, false, true}},
                             {7680, KeySignature{0, false, true}},
                             {15360, KeySignature{0, false, true}}};
        check(keyChangesOf(dup).empty() && !KeyMap(dup, cMajor).hasChange(),
              "不同 tick 重复声明同一调号不算转调");

        // 转回原调：相对曲首没变，但谱面必须再写一次 1=C
        MidiData back = d;
        back.keySigChanges = {{0, KeySignature{0, false, true}},
                              {7680, KeySignature{2, false, true}},
                              {15360, KeySignature{0, false, true}}};
        check(keyChangesOf(back).size() == 2, "C→D→C 的「转回原调」不能丢");
        const KeyMap bk(back, cMajor);
        check(bk.changes().size() == 2 && bk.at(15360).tonicPitchClass == 0,
              "最后一回到 C 大调");
        check(bk.summary(g).find("→ 1=C(第9小节)") != std::string::npos,
              "转回原调也要标出来: " + bk.summary(g));

        // 0x59 落在小节中间：吸附到该小节起点，不允许一小节两种唱名体系
        MidiData midBar = d;
        midBar.keySigChanges = {{0, KeySignature{0, false, true}},
                                {8000, KeySignature{2, false, true}}};
        const KeyMap mk(midBar, cMajor);
        check(mk.changes().size() == 1 && mk.changes()[0].tick == 7680,
              "小节中间的转调点吸附到小节线");

        // 等音：调号写成 7 个升号时，首调 do 仍按半音平移（C#/Db 同音级）
        MidiData enh = d;
        enh.keySigChanges = {{0, KeySignature{0, false, true}},
                             {7680, KeySignature{7, false, true}}};
        check(KeyMap(enh, cMajor).at(7680).tonicPitchClass == 1,
              "极端调号按五度循环折算，不越界");

        // 和弦根名的等音写法跟着当前调走：F 段（降号调）写 Bb 而不是 A#
        MidiData harm = d;
        for (int p : {46, 50, 53}) {
            NoteEvent n;
            n.track = 2; n.channel = 1; n.pitch = p;
            n.startTicks = 15360; n.durationTicks = 1920;
            harm.notes.push_back(n);
        }
        bool hasBb = false, hasSharp = false;
        for (const auto& c : detectChords(harm, cMajor)) {
            if (c.startTick == 15360 && c.name == "Bb") hasBb = true;
            if (c.name.find("#") != std::string::npos) hasSharp = true;
        }
        check(hasBb && !hasSharp, "降号调里的 Bb 和弦不写成 A#");
    }

    // ---- 五声调式（宫商角徵羽）与宫音校正 ----
    {
        std::cout << "\n测试 五声调式宫音判定\n";
        // 只用 C D E G A 五个音级，最后一个音换成指定的终止音。
        // sixth 插一个变宫 B（六声），twoBias 再加一个清角 F（七声）。
        auto melody = [](int finalPitch, bool sixth, bool twoBias) {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            const int scale[5] = {60, 62, 64, 67, 69};
            std::vector<int> ps;
            for (int rep = 0; rep < 3; rep++)
                for (int i = 0; i < 5; i++) ps.push_back(scale[i]);
            if (sixth) ps.insert(ps.begin() + 4, 71);
            if (twoBias) ps.insert(ps.begin() + 8, 65);   // 插中间，别被末音覆盖
            ps.back() = finalPitch;
            for (size_t i = 0; i < ps.size(); i++) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.pitch = ps[i];
                n.startTicks = (long)i * 480;
                n.durationTicks = 480;
                n.durationSeconds = 0.5;
                d.notes.push_back(n);
            }
            return d;
        };

        struct ModeCase { int finalPitch; PentatonicMode mode; const char* label; };
        const ModeCase cases[] = {
            {60, PentatonicMode::Gong,  "C 宫调式"},
            {62, PentatonicMode::Shang, "D 商调式"},
            {64, PentatonicMode::Jue,   "E 角调式"},
            {67, PentatonicMode::Zhi,   "G 徵调式"},
            {69, PentatonicMode::Yu,    "A 羽调式"},
        };
        for (const auto& c : cases) {
            const MidiData d = melody(c.finalPitch, false, false);
            const PentatonicEstimate p = detectPentatonic(d);
            check(p.detected, std::string("检出调式 ") + c.label);
            check(p.mode == c.mode, std::string("调式判定正确 ") + c.label);
            check(p.gongPitchClass == 0, std::string("宫音仍是 C ") + c.label);
            check(p.finalPitchClass == c.finalPitch % 12,
                  std::string("终止音记录正确 ") + c.label);
            check(p.label().find(c.label) != std::string::npos,
                  "调式名可读 " + p.label());
            check(p.confidence > 0.999, "纯五声正音覆盖率接近 1");
        }
        check(pentatonicModeName(PentatonicMode::Zhi) == "徵", "调式名映射 徵");
        check(pentatonicModeName(PentatonicMode::None).empty(), "未检出时调式名为空");
        check(!PentatonicEstimate().detected &&
              PentatonicEstimate().label().empty(), "默认结果未检出且无标签");

        // 核心缺陷：KS 七声轮廓会把 G 徵调式判成 G 大调（1=G）
        const MidiData zhi = melody(67, false, false);
        const KeyEstimate kz = estimateKey(zhi);
        check(kz.tonicPitchClass == 0 && kz.isMajor,
              "G 徵调式按宫音校正为 1=C（而不是 1=G）");
        check(!kz.scaleLabel.empty(), "校正后带上调式标注");
        check(keyDescription(kz).find("G 徵调式（宫音 C）") != std::string::npos,
              "页眉写出调式名: " + keyDescription(kz));
        check(pitchToJianpu(67, kz) == "5", "终止音 G 记作 5 而不是 1");
        check(pitchToJianpu(60, kz) == "1", "宫音 C 记作 1");
        check(formatJianpu(zhi, kz).find("G 徵调式") != std::string::npos,
              "文本谱页眉带调式名");

        MidiData off = zhi;
        off.usePentatonic = false;
        const KeyEstimate ko = estimateKey(off);
        check(ko.tonicPitchClass == 7, "--no-pentatonic 回到 KS 的 G 大调");
        check(ko.scaleLabel.empty(), "关闭后不带调式标注");
        check(pitchToJianpu(67, ko) == "1", "关闭后 G 被误记成 1（对照）");
        check(keyDescription(ko) == "1=G 大调", "关闭后调性描述干净");

        // 宫音与 KS 首调一致时只补标注，不改写大小调结果（零回归）
        const MidiData yu = melody(69, false, false);
        const KeyEstimate ky = estimateKey(yu);
        check(ky.tonicPitchClass == 9 && !ky.isMajor,
              "A 羽调式保留 a 小调判定（宫音一致）");
        check(ky.scaleLabel.find("A 羽调式") != std::string::npos,
              "仍补上调式标注: " + ky.scaleLabel);
        check(pitchToJianpu(69, ky) == "6", "主音 A 仍记作 6");
        check(keyDescription(ky).find("主音=6") != std::string::npos,
              "原有小调说明不被覆盖");

        // 文件自带 0x59 时以调号为准，不做五声校正
        MidiData withSig = zhi;
        withSig.keySig = KeySignature{1, false, true};   // G 大调
        withSig.keySigChanges = {{0, KeySignature{1, false, true}}};
        const KeyEstimate ks = estimateKey(withSig);
        check(ks.tonicPitchClass == 7 && ks.scaleLabel.empty(),
              "有 0x59 调号时不做五声校正");
        check(detectPentatonic(withSig).detected,
              "调号与检测互不影响，检测函数仍可单独查询");

        // 六声（一个偏音）容忍；两个偏音 / 七声 / 终止音落偏音 / 宫音歧义都拒绝
        const MidiData sixth = melody(69, true, false);
        const PentatonicEstimate p6 = detectPentatonic(sixth);
        check(p6.detected && p6.mode == PentatonicMode::Yu && p6.gongPitchClass == 0,
              "六声（含一个变宫 B）仍判 A 羽调式");
        check(p6.outsideWeight > 0 && p6.confidence < 1.0,
              "六声记录偏音占比");
        check(!detectPentatonic(melody(69, true, true)).detected,
              "两个偏音（清角+变宫，七声）交回 KS");
        check(!detectPentatonic(melody(66, false, false)).detected,
              "终止音落在偏音上时拒绝判定");

        MidiData ambiguous;
        ambiguous.division = 480;
        ambiguous.timeSig = TimeSignature{4, 2, true};
        {
            const int amb[4] = {60, 62, 67, 69};   // C D G A 既像 C 宫也像 F 宫
            for (int i = 0; i < 16; i++) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.pitch = (i == 15) ? 67 : amb[i % 4];
                n.startTicks = (long)i * 480; n.durationTicks = 480;
                n.durationSeconds = 0.5;
                ambiguous.notes.push_back(n);
            }
        }
        check(!detectPentatonic(ambiguous).detected,
              "宫音有歧义时宁可不报，也不把 1 定错");

        // 手动指定宫音：--gong F / Bb
        const KeyEstimate fGong = keyFromGong(zhi, 5);
        check(fGong.tonicPitchClass == 5 && fGong.isMajor, "--gong F 定 1=F");
        check(fGong.scaleLabel.find("G 商调式（宫音 F）") != std::string::npos,
              "按终止音推出 G 商调式: " + fGong.scaleLabel);
        check(pitchToJianpu(65, fGong) == "1", "F 记作 1");
        const KeyEstimate bbGong = keyFromGong(zhi, 10);
        check(bbGong.scaleLabel.find("宫音 Bb") != std::string::npos,
              "降号宫音写 Bb 而不是 A#: " + bbGong.scaleLabel);
        check(prefersFlats(bbGong) && keyFifths(bbGong) == -2,
              "降号宫音的等音写法与调号一致");

        // ---- 落音不在指定宫系统的五声里 ----
        // zhi 的落音是 G。--gong 是硬指定，G 未必落在那个宫的五声上；
        // 旧实现一律写成「G 宫调式（宫音 D）」——宫调式的主音必须就是宫音，
        // 这是两个互相打架的断言（12 个宫音里 7 个会这样）。
        {
            struct BiasCase {
                int gong; const char* want; const char* bias;   // bias 为空表示无偏音名
            };
            const BiasCase biasCases[] = {
                { 2, "宫音 D（落音 G 是清角，不在五声内）",  "清角" },
                { 1, "宫音 Db（落音 G 是变徵，不在五声内）", "变徵" },
                { 8, "宫音 Ab（落音 G 是变宫，不在五声内）", "变宫" },
                { 9, "宫音 A（落音 G 是闰，不在五声内）",   "闰" },
                { 4, "宫音 E（落音 G，不在五声内）",        "" },   // 差半音，无名
            };
            for (const auto& c : biasCases) {
                const KeyEstimate kk = keyFromGong(zhi, c.gong);
                check(kk.scaleLabel == c.want,
                      std::string("--gong 落音不在五声内时给实话: ") + kk.scaleLabel);
                // 绝不出现「<落音> …调式（宫音 <别的音>）」这种自相矛盾的写法
                const bool saysMode = kk.scaleLabel.find("调式") != std::string::npos;
                check(!saysMode, "落音是偏音时不谎称调式名: " + kk.scaleLabel);
                check(kk.scaleLabel.find(c.bias) != std::string::npos || c.bias[0] == 0,
                      std::string("偏音名可读: ") + kk.scaleLabel);
                check(kk.tonicPitchClass == c.gong % 12, "宫音仍是 1 的位置");
                // pitchToJianpu 吃的是 MIDI 音高不是音级：宫音 D = MIDI 62
                check(pitchToJianpu(60 + c.gong, kk) == "1",
                      "宫音记作 1（与标签一致）");
                check(keyDescription(kk).find("不在五声内") != std::string::npos,
                      "页眉把这句话带出去: " + keyDescription(kk));
            }

            // 落音恰是正音的 5 个宫音：一个字都不许变
            struct OkCase { int gong; const char* want; };
            const OkCase okCases[] = {
                { 0, "G 徵调式（宫音 C）" },
                { 3, "G 角调式（宫音 Eb）" },
                { 5, "G 商调式（宫音 F）" },
                { 7, "G 宫调式（宫音 G）" },
                { 10, "G 羽调式（宫音 Bb）" },
            };
            for (const auto& c : okCases)
                check(keyFromGong(zhi, c.gong).scaleLabel == c.want,
                      std::string("正音落音的旧写法逐字不变: ")
                          + keyFromGong(zhi, c.gong).scaleLabel);

            // 没有音符就没有落音：那时不是「不匹配」，不该报「不在五声内」
            MidiData silent;
            silent.division = 480;
            silent.timeSig = TimeSignature{4, 2, true};
            check(keyFromGong(silent, 2).scaleLabel == "D 宫调式（宫音 D）",
                  "拿不到落音时保持宫调式，不冒充「不在五声内」");
        }
    }

    // ---- TempoTimeline：tick <-> 秒 ----
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.tempoChanges = {{0, 120.0}, {7680, 60.0}};   // 第 5 小节起减半速
        const TempoTimeline tl(d);
        check(tl.changeCount() == 1 && tempoChangeCount(d) == 1,
              "一处实质变速");
        check(std::abs(tl.tickToSeconds(0) - 0.0) < 1e-9, "原点 0 tick = 0 秒");
        check(std::abs(tl.tickToSeconds(7680) - 8.0) < 1e-9,
              "120BPM 段 7680 tick = 8 秒");
        check(std::abs(tl.tickToSeconds(9600) - 12.0) < 1e-9,
              "60BPM 段 9600 tick = 12 秒");
        check(tl.secondsToTick(12.0) == 9600, "12 秒反解回 9600 tick");
        check(tl.secondsToTick(20.0) == 13440, "20 秒反解回 13440 tick");
        check(tl.secondsToTick(24.0) == 15360, "越过末段按末段速度外推");
        check(tl.secondsToTick(-1.0) == -960, "负秒按曲首速度线性外推");
        bool roundTrip = true;
        for (long t : {0L, 1920L, 7680L, 9600L, 13440L, 15360L})
            if (tl.secondsToTick(tl.tickToSeconds(t)) != t) roundTrip = false;
        check(roundTrip, "变速前后 tick/秒 往返无损");

        const TempoTimeline messy({{7680, 60.0}, {0, 120.0}, {3840, 240.0}}, 480);
        check(messy.changeCount() == 2, "乱序 set_tempo 先按 tick 排序");
        check(std::abs(messy.tickToSeconds(3840) - 4.0) < 1e-9,
              "乱序表第一段仍是 120BPM");
        check(std::abs(messy.tickToSeconds(7680) - 6.0) < 1e-9,
              "乱序表第二段按 240BPM 累积");
        const TempoTimeline dup({{0, 120.0}, {3840, 60.0}, {3840, 240.0}}, 480);
        check(dup.changeCount() == 1 && dup.segments().size() == 2,
              "同 tick 重复声明只留一段");
        const TempoTimeline head({{0, 60.0}}, 480);
        check(head.changeCount() == 0 &&
              std::abs(head.tickToSeconds(480) - 1.0) < 1e-9,
              "曲首 set_tempo 生效但不算变速点");
        MidiData plain;
        plain.division = 480;
        check(TempoTimeline(plain).changeCount() == 0,
              "没有 0x51 事件时按 MIDI 默认 120BPM");
        check(tempoChangeCount(plain) == 0, "单调速文件 tempoChangeCount = 0");
    }

    // ---- LRC 时间戳按 tempo map 反解，而不是固定 secPerBeat ----
    {
        MidiData d;
        d.division = 480;
        d.tempoChanges = {{0, 120.0}, {7680, 60.0}};
        const std::string lrc =
            "[ti:变速测试]\n"
            "[00:00.00]春风又绿\n"
            "[00:02.00]江南岸边\n"
            "[00:12.00]又东风起\n"
            "[00:20.00]回首月中\n";
        const auto fixed = parseLrcText(lrc, 480, 120);   // 旧签名：曲首速度一把梭
        const auto mapped = parseLrcText(lrc, d);          // 新签名：分段反解
        check(fixed.size() == 4 && mapped.size() == 4, "两种签名都读出 4 行 LRC");
        check(fixed[0].startTick == 0 && mapped[0].startTick == 0,
              "曲首时间戳两种换算一致");
        check(fixed[1].startTick == 1920 && mapped[1].startTick == 1920,
              "变速前的时间戳两种换算一致");
        check(fixed[2].startTick == 11520 && mapped[2].startTick == 9600,
              "12 秒：固定 BPM 算 11520（错一小节），tempo map 算 9600");
        check(fixed[3].startTick == 19200 && mapped[3].startTick == 13440,
              "20 秒：固定 BPM 已超出曲终，tempo map 落在第 8 小节");
        check(mapped[0].text == "春风又绿" && mapped[3].text == "回首月中",
              "元数据行被跳过，歌词文本无损");

        const auto offNeg = parseLrcText(
            "[offset:-2000]\n[00:02.00]甲\n[00:14.00]乙\n", d);
        // 14 秒 - 2 秒 = 12 秒，落在 60BPM 段 -> tick 9600
        check(offNeg.size() == 2 && offNeg[0].startTick == 0 &&
              offNeg[1].startTick == 9600, "负 [offset:] 把秒数拉回");
        const auto offPos = parseLrcText(
            "[OFFSET:2000]\n[00:00.00]甲\n", d);
        check(offPos.size() == 1 && offPos[0].startTick == 1920,
              "正 [offset:] 且标签大写也生效");
        const auto offLast = parseLrcText(
            "[offset:1000]\n[offset:-1000]\n[00:02.00]甲\n", d);
        check(offLast.size() == 1 && offLast[0].startTick == 960,
              "多个 [offset:] 取最后一个");

        const auto multi = parseLrcText(
            "[00:08.00][00:00.00]甲乙\n[00:02.00]丙丁\n", d);
        check(multi.size() == 3, "一行两个时间戳产生两行词");
        check(multi[0].startTick == 0 && multi[0].text == "甲乙",
              "多时间戳结果按 tick 升序稳定排序");
        check(multi[1].startTick == 1920 && multi[1].text == "丙丁",
              "多时间戳不挤掉相邻行");
        check(multi[2].startTick == 7680 && multi[2].text == "甲乙",
              "8 秒处的重复句落在变速点");

        check(!parseLrcText("乱码\n[ti:x]\n[\n[00:01.00]好\n", d).empty(),
              "畸形 LRC 不崩且仍能读到正常行");
        check(parseLrcText("[ar:某人]\n[al:专辑]\n", d).empty(),
              "纯元数据 LRC 返回空");
        check(parseLrcText("[00:01.00]甲\n", 0, 120).empty() &&
              parseLrcText("[00:01.00]甲\n", 480, 0).empty(),
              "非法 division / bpm 时旧签名安全返回空");
    }

    // ---- LRC 时间戳的几种写法（v1.109.0）----
    // 旧版只按「第一个冒号」切一刀，后半段交给 parseNum，而 parseNum 见到第二个
    // 冒号就停：冒号式百分秒 [mm:ss:xx] 会慢掉那两位，小时级 [hh:mm:ss.xx] 直接
    // 归零、整首歌词堆到曲首。两种都是静默失准，谁都不报错。这里把分派规则钉死。
    {
        MidiData d;
        d.division = 480;
        d.tempoChanges = {{0, 120.0}};
        auto firstTick = [&](const std::string& line, long& tick) {
            const auto v = parseLrcText(line, 480, 120);
            if (v.empty()) return false;
            tick = v[0].startTick;
            return true;
        };
        long tick = -1;
        check(firstTick("[00:05:50]甲\n", tick) && tick == 5280,
              "冒号式百分秒 [mm:ss:xx] 是 5.50 秒，不是 5.00 秒");
        check(firstTick("[00:05:99]甲\n", tick) && tick == 5750,
              "冒号式 99 读成 5.99 秒");
        check(firstTick("[00:00:05.00]甲\n", tick) && tick == 4800,
              "小时级 [hh:mm:ss.xx] 落在 5 秒而不是曲首");
        check(firstTick("[00:01:05.00]甲\n", tick) && tick == 62400,
              "小时级的分钟位真的参与换算（1 分 5 秒）");
        check(firstTick("[00:05:500]甲\n", tick) && tick == 5280,
              "冒号式三位（毫秒）也按位数折算");
        check(firstTick("[ 00:05.50 ]甲\n", tick) && tick == 5280,
              "括号内带空格的时间戳不再整行消失");
        check(firstTick("[00:05.50 ]甲\n", tick) && tick == 5280,
              "右括号内尾空格同样接受");
        check(firstTick("[00:05.5]甲\n", tick) && tick == 5280,
              "一位小数仍是十分之一秒");
        check(firstTick("[00:60.00]甲\n", tick) && tick == 57600,
              "秒位写成 60 照旧按 60 秒算（宽进）");
        check(firstTick("[00:.50]甲\n", tick) && tick == 480,
              "缺整数位的 [mm:.ss] 仍是 0.5 秒（旧版行为）");
        check(parseLrcText("[00:05:50:01]甲\n", 480, 120).empty(),
              "四段冒号没有公认含义，整行拒绝而不是猜一个");
        size_t hugeDropped = 0;
        check(parseLrcText("[999999999999999999999999999999:00.00]甲\n",
                           480, 120, &hugeDropped).empty() && hugeDropped == 1,
              "超长数字不溢出，按越界计入 dropped");
    }

    // ---- 增强型 LRC 的逐字时间标签（v1.136.0）----
    // 增强型 LRC（Enhanced LRC / A2 扩展）在行内用 <mm:ss.xx> 标每个字的时刻：
    //   [00:12.00]<00:12.00>你<00:12.40>好
    // 旧版把行内剩余原串整段当歌词文字，于是标签被拆成 "<" "0" ":" 一串音节
    // 印进谱面（HTML 里能看到 &lt; 0 0 :），「共 N 字」也从 8 撑到 36，连带
    // 触发「这一段的字比旋律音多」误报。这里把剥离口径钉死。
    {
        auto lineText = [](const std::string& lrc) {
            const auto v = parseLrcText(lrc, 480, 120);
            return v.empty() ? std::string("<空>") : v[0].text;
        };
        check(lineText("[00:00.00]<00:00.00>你好吗\n") == "你好吗",
              "逐字时间标签被剥掉，只剩歌词本身");
        check(lineText("[00:00.00]<00:00.00>你<00:00.30>好<00:00.60>吗\n") == "你好吗",
              "一个字一个标签（卡拉OK 写法）同样只留文字");
        check(lineText("[00:00.00]<00:00.000>你<00:00.300>好\n") == "你好",
              "三位小数的毫秒写法也认");
        check(lineText("[00:00.00]<00:00:30>你<00:01:00>好\n") == "你好",
              "冒号式百分秒的时间标签也认");
        check(lineText("[00:00.00]<00:00.00>你<00:00.30>好\n") == "你好",
              "标签夹在字中间也不会吃掉字");
        check(lineText("[00:00.00]你<3好\n") == "你<3好",
              "<3 这类正文里的尖括号原样保留（不擅自吞字符）");
        check(lineText("[00:00.00]你<00:00.30\n") == "你",
              "截断的尾标签（缺右尖括号）按时间标签丢掉");
        check(lineText("[00:00.00]<>你好\n") == "<>你好",
              "空标签不是时间戳，原样保留");
        const auto onlyTags = parseLrcText("[00:00.00]<00:00.00>\n", 480, 120);
        check(onlyTags.empty(), "整行只有时间标签时这一行不产生歌词");
        const auto two = parseLrcText(
            "[00:00.00]<00:00.00>一<00:00.30>二\n[00:02.00]<00:02.00>三\n",
            480, 120);
        check(two.size() == 2 && two[0].text == "一二" && two[1].text == "三",
              "多行增强型 LRC 的行数与文字都正确");
        const auto withOff = parseLrcText(
            "[offset:-1000]\n[00:01.00]<00:01.00>甲\n", 480, 120);
        check(withOff.size() == 1 && withOff[0].text == "甲",
              "[offset:] 元数据行与逐字标签互不干扰");
        // 字数口径：剥离后统计，不能把标签算进去（这里比文字本身，
        // std::string::size() 是字节数，中文一个字 3 字节，比不了字数）
        std::string chars;
        for (const auto& v : parseLrcText(
                 "[00:00.00]<00:00.00>一二三四\n", 480, 120))
            chars += v.text;
        check(chars == "一二三四",
              "字数按剥离后的文字算（4 个字，不是标签那一串字符）");
    }

    // ---- 外部歌词的格式判定（v1.110.0）----
    // 旧版 main.cpp 只比 ".lrc" / ".LRC" 两个字面量，其余一律当 JSON：
    // Windows 上改名成 .Lrc、存成 lyrics.txt、或者名字结尾带个空格，LRC 文本
    // 就被送进 JSON 解析器，一行都取不到，页面静默退回 MIDI 内置的「LY」音节。
    // 现在扩展名只用来「猜」（且不分大小写），猜不出按内容嗅探。
    {
        const std::string lrcText = "[00:00.00]你\n[00:01.00]好\n";
        const std::string jsonText = "[{\"start_beat\":0,\"text\":\"你\"}]";
        auto fmt = [](const char* path, const std::string& body) {
            return detectLyricFormat(path, body);
        };
        auto isLrc = [](LyricFormat f) { return f == LyricFormat::Lrc; };

        check(isLrc(fmt("a.lrc", lrcText)), ".lrc 走 LRC");
        check(isLrc(fmt("a.LRC", lrcText)), ".LRC 走 LRC（旧版硬编码的唯一大写形式）");
        check(isLrc(fmt("a.Lrc", lrcText)), ".Lrc 不再被当成 JSON");
        check(isLrc(fmt("a.lRc", lrcText)), "大小写混写同样认 .lrc");
        check(!isLrc(fmt("a.json", jsonText)), ".json 走 JSON");
        check(!isLrc(fmt("a.JSON", jsonText)) && !isLrc(fmt("a.Json", jsonText)),
              ".JSON / .Json 同样走 JSON");
        check(isLrc(fmt("a.lrc ", lrcText)), "文件名结尾带空格时按内容判定");
        check(isLrc(fmt("lyrics", lrcText)), "没有扩展名时按内容判定");
        check(!isLrc(fmt("lyrics", jsonText)), "没有扩展名的 JSON 也认得出");
        check(isLrc(fmt("lyrics.txt", lrcText)) && !isLrc(fmt("lyrics.txt", jsonText)),
              ".txt 里放什么就按什么解析");
        check(isLrc(fmt("a.lrc.bak", lrcText)), ".lrc.bak 只认最后一段，回落到内容判定");
        check(isLrc(fmt("C:\\music\\song.LRC", lrcText)),
              "Windows 反斜杠路径的扩展名照样取得对");
        check(isLrc(fmt("a.b/c", lrcText)),
              "目录名里的点不算扩展名（a.b/c 无扩展名）");
        check(isLrc(fmt("x.txt", "[ti:歌名]\n[ar:某人]\n[00:01.00]好\n")),
              "元数据行在前的 LRC 也认得出，不会被当成 JSON 对象");
        check(isLrc(fmt("x.txt", "\xEF\xBB\xBF[00:01.00]好\n")),
              "带 BOM 的 LRC 嗅探前先跳过 BOM");
        check(!isLrc(fmt("x.txt", "  [ {\"start_beat\":0} ]")),
              "带空格的 JSON 数组不会被误判成 LRC");
        check(!isLrc(fmt("x.txt", "[1,2]")), "纯数字数组没有冒号，按 JSON 处理");
        check(!isLrc(fmt("x.txt", "")), "空内容按 JSON（两种都解析出 0 行）");
    }


    {
        MidiData d;
        d.division = 480;
        d.tempoChanges = {{0, 120.0}};
        const TempoTimeline tl(d);
        long tick = -1;

        check(tl.secondsToTickChecked(1.0, tick) && tick == 960,
              "1 秒有界换算成 960 tick");
        check(tl.secondsToTickChecked(-1.0, tick) && tick == -960,
              "负秒有界换算成 -960 tick");
        check(tl.secondsToTickChecked(1024.0, tick) && tick == 983040,
              "512 小节 cap 内的边界秒数保留（平台无关）");
        check(!tl.secondsToTickChecked(1025.0, tick),
              "超过 512 小节 cap 即判越界（不看 long 位宽）");
        check(!tl.secondsToTickChecked(1e12, tick),
              "1e12 秒超出时间轴 cap 时返回 false（旧版会绕成负数）");
        check(!tl.secondsToTickChecked(-1e12, tick),
              "负 1e12 秒同样被判越界");
        check(tl.secondsToTick(1e12) > 0 && tl.secondsToTick(-1e12) < 0,
              "secondsToTick 越界时饱和到端点，时间轴前后不颠倒");
        check(tl.secondsToTick(1.0) == 960 && tl.secondsToTick(2.0) == 1920,
              "正常秒数换算零回归");

        size_t dropped = 99;   // 故意给脏值：dropped 是输出参数，入口必须清零
        const auto normal = parseLrcText(
            "[00:00.00]你好\n[00:01.00]世界\n", d, &dropped);
        check(normal.size() == 2 && dropped == 0,
              "正常 LRC 不丢任何行（dropped 入口清零）");
        check(normal[0].startTick == 0 && normal[1].startTick == 960 &&
              normal[0].text == "你好" && normal[1].text == "世界",
              "正常 LRC 的 tick 与文本零回归");

        dropped = 0;
        const auto bigOff = parseLrcText(
            "[offset:999999999999]\n[00:00.00]你好\n[00:01.00]世界\n",
            d, &dropped);
        check(bigOff.empty() && dropped == 2,
              "巨大 [offset:] 的两行都被丢弃且计数为 2");
        dropped = 0;
        const auto bigStamp = parseLrcText(
            "[99999999:00.00]你好\n[99999999:01.00]世界\n", d, &dropped);
        check(bigStamp.empty() && dropped == 2,
              "巨大时间戳的两行都被丢弃且计数为 2");
        dropped = 0;
        const auto negOff = parseLrcText(
            "[offset:-999999999999]\n[00:00.00]你好\n[00:01.00]世界\n",
            d, &dropped);
        check(negOff.empty() && dropped == 2,
              "巨大负 [offset:] 不会被环绕成曲首歌词");
        dropped = 0;
        const auto hugeOff = parseLrcText(
            "[offset:999999999999999999999999]\n[00:00.00]甲\n", d, &dropped);
        check(hugeOff.empty() && dropped == 1,
              "超出 llround 值域的 [offset:] 也不崩、不产词");

        dropped = 0;
        const auto mixed = parseLrcText(
            "[00:00.00]甲乙\n[99999999:00.00]丙丁\n", d, &dropped);
        check(mixed.size() == 1 && dropped == 1,
              "混合时间戳只丢越界那一行");
        check(mixed[0].startTick == 0 && mixed[0].text == "甲乙",
              "保留下来的歌词行 tick 不被越界行带偏");

        dropped = 0;
        const auto oldSig = parseLrcText(
            "[offset:999999999999]\n[00:00.00]甲\n", 480, 120, &dropped);
        check(oldSig.empty() && dropped == 1,
              "旧 (division,bpm) 签名同样走有界换算");
        dropped = 0;
        const auto wasmSig = parseLrcText("[00:00.00]甲\n", d, &dropped);
        check(wasmSig.size() == 1 && dropped == 0,
              "WASM 使用的 MidiData 签名不误伤正常歌词");
    }

    std::cout << "\n测试演奏表情分析 (ExpressionMap)\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        // 12 个等间隔四分音符：断奏只有在等间隔流里才可判定。
        // rawDurationTicks 是量化前的门限，durationTicks 是量化后的记谱时值。
        for (int i = 0; i < 12; i++) {
            NoteEvent n;
            n.startTicks = i * 480;
            n.pitch = 60 + (i % 5);
            n.track = 0;
            n.channel = 0;
            n.velocity = (i == 5 || i == 9) ? 122 : 80;
            n.rawDurationTicks = (i == 1) ? 120 : ((i == 2) ? 210 : 413);
            n.durationTicks = 480;
            d.notes.push_back(n);
        }
        // 与旋律同 tick、不同通道的伴奏：不能继承旋律的断音/滑音
        NoteEvent bass;
        bass.startTicks = 480;
        bass.durationTicks = 480;
        bass.rawDurationTicks = 480;
        bass.pitch = 48;
        bass.track = 1;
        bass.channel = 1;
        bass.velocity = 70;
        d.notes.push_back(bass);

        d.dynamics = {{0, 30, 0}, {480, 45, 0}, {960, 60, 0},
                      {1440, 80, 0}, {1920, 100, 0}, {2400, 95, 0},
                      {2880, 110, 0}, {3360, 90, 0}, {3840, 70, 0},
                      {4320, 50, 0}};
        d.markers = {{0, "Verse"}, {2880, "Chorus"}};
        // 上滑 / 下滑 / 颤音，回中事件刻意落在各音区间之外
        d.pitchBends = {{0, 8192, 0}, {100, 9000, 0}, {200, 10000, 0},
                        {300, 11000, 0}, {650, 8192, 0},
                        {1920, 8192, 0}, {2000, 7400, 0}, {2100, 6600, 0},
                        {2200, 5800, 0}, {2350, 8192, 0},
                        {3360, 8192, 0}, {3420, 10000, 0}, {3480, 6500, 0},
                        {3540, 10500, 0}, {3600, 6200, 0}, {3660, 10000, 0},
                        {3800, 8192, 0}};

        ExpressionMap e(d);
        check(e.enabled(), "useDynamics 默认开启");
        check(e.dynamicAt(0, 0) == "p" && e.dynamicAt(1920, 0) == "ff",
              "CC11 按 tick 查当前力度档位");
        check(e.dynamicAt(0, 1).empty(), "力度按通道隔离，伴奏不继承旋律曲线");
        check(e.crescendoCount() == 1 && e.diminuendoCount() == 1,
              "单调 CC11 序列各识别出 1 段渐强 / 渐弱");
        check(e.sectionCount() == 2, "两个 0x06 marker 都成为段落名");
        check(!e.marks().empty() && e.marks().front().section == "Verse",
              "marks 按 tick 升序且同 tick 事件已合并");
        {
            // v1.40.0 起同 tick 的全局段落名与通道级渐变分列，避免不同通道的
            // wedge 在合并时互相覆盖；区间过滤本身的行为不变。
            auto inBar = e.inRange(2880, 3360);
            bool hasChorus = false;
            for (const auto& m : inBar) if (m.section == "Chorus") hasChorus = true;
            check(hasChorus && !inBar.empty(),
                  "inRange 只取该小节的标记（段落名与通道渐变分列）");
        }
        check(e.noteAt(480, 0).staccatissimo, "极短门限判为断奏 staccatissimo");
        check(e.noteAt(960, 0).staccato, "偏短门限判为断奏 staccato");
        check(!e.noteAt(480, 1).any(), "伴奏轨不继承旋律的断音（按通道索引）");
        check(e.noteAt(2400, 0).accent, "velocity 显著高于邻音判为重音");
        check(!e.noteAt(1440, 0).accent, "普通力度不标重音");
        check(e.noteAt(0, 0).bend == BendMark::SlideUp, "单调上行弯音判为上滑");
        check(e.noteAt(1920, 0).bend == BendMark::SlideDown, "单调下行弯音判为下滑");
        check(e.noteAt(3360, 0).bend == BendMark::Trill, "往复振荡弯音判为颤音");
        check(e.noteAt(480, 0).symbol().find("\xE2\x96\xBC") != std::string::npos,
              "symbol() 写出断奏记号");
        check(e.noteAt(3360, 0).symbol() == "tr", "symbol() 写出颤音记号");
        check(e.summary().find("渐强") != std::string::npos &&
              e.summary().find("段落") != std::string::npos,
              "summary 汇总各类表情");
        check(e.totalCount() == e.dynamicCount() + e.crescendoCount() +
                                e.diminuendoCount() + e.articulationCount() +
                                e.bendCount() + e.sectionCount(),
              "totalCount 与各项计数一致");
        check(e.bendCount() == 3, "弯音记号共 3 个（上滑 / 下滑 / 颤音）");

        // 力度档位表全档覆盖
        MidiData lv;
        lv.dynamics = {{0, 0, 0}, {10, 20, 0}, {20, 40, 0},
                       {30, 60, 0}, {40, 80, 0}, {50, 100, 0}};
        ExpressionMap le(lv);
        check(le.dynamicAt(0, 0) == "pp" && le.dynamicAt(10, 0) == "p" &&
              le.dynamicAt(20, 0) == "mp" && le.dynamicAt(30, 0) == "mf" &&
              le.dynamicAt(40, 0) == "f" && le.dynamicAt(50, 0) == "ff",
              "CC11 六档力度映射完整");
        check(dynamicToMidiVolume("pp") == 30 && dynamicToMidiVolume("ff") == 100,
              "MusicXML sound dynamics 百分比映射");

        // 关掉开关：分析层整体静默，输出层不必各自判断
        MidiData off = d;
        off.useDynamics = false;
        ExpressionMap z(off);
        check(!z.enabled() && z.marks().empty() && z.dynamicAt(0, 0).empty() &&
              !z.noteAt(480, 0).any() && z.summary().empty() && z.totalCount() == 0,
              "--no-dynamics 让整张表情图为空");

        // 等间隔闸门：节奏混合的音符流不判断奏
        MidiData mixed = d;
        mixed.notes.clear();
        const long gaps[] = {0, 480, 960, 1680, 2400, 3600, 4080, 5040};
        for (int i = 0; i < 8; i++) {
            NoteEvent n;
            n.startTicks = gaps[i];
            n.durationTicks = 480;
            n.rawDurationTicks = (i == 2) ? 100 : 413;
            n.track = 0; n.channel = 0; n.velocity = 80; n.pitch = 60;
            mixed.notes.push_back(n);
        }
        mixed.dynamics.clear(); mixed.markers.clear(); mixed.pitchBends.clear();
        ExpressionMap me(mixed);
        check(me.articulationCount() == 0,
              "节奏混合的旋律里不误判断奏（宁可漏判也不污染谱面）");

        // v1.209.0：末音的 gate 没有分母可量，不许凭空补一个「下一音头」。
        // 旧实现拿 max(原始时值, 一拍) 当分母，八分末音 ratio 恒 0.5、十六分
        // 恒 0.25，等间隔流里末音必然被标成断奏 / 断奏倍。
        auto runOf = [](long step, long raw) {
            MidiData m;
            m.division = 480;
            m.timeSig = TimeSignature{4, 2, true};
            for (int i = 0; i < 8; i++) {
                NoteEvent n;
                n.startTicks = i * step;
                n.pitch = 60 + i;
                n.track = 0;
                n.channel = 0;
                n.velocity = 90;
                n.rawDurationTicks = raw;
                n.durationTicks = raw;
                m.notes.push_back(n);
            }
            return m;
        };
        ExpressionMap legato8(runOf(240, 240));
        check(legato8.articulationCount() == 0,
              "连奏的等间隔八分音符流：末音不再凭空多一个断奏");
        ExpressionMap legato16(runOf(120, 120));
        check(legato16.articulationCount() == 0,
              "连奏的等间隔十六分音符流：末音不再凭空多一个断奏倍");
        // 真短的那个音仍在：判据只对「有下一个音头」的音成立，末音不参与。
        MidiData oneShort = runOf(240, 240);
        oneShort.notes[2].rawDurationTicks = 60;
        ExpressionMap short3(oneShort);
        check(short3.noteAt(480, 0).staccatissimo, "中间那个真短的音仍是断奏倍");
        check(!short3.noteAt(1680, 0).any(), "末音不参与断奏判定（没有下一个音头）");
        check(short3.articulationCount() == 1, "整轨只标出那一个真短音");
    }

    std::cout << "\n测试解析层：velocity / 原始时值 / 事件排序\n";
    {
        // 轨 0 的 CC11 在 tick 500，轨 1 的在 tick 10：
        // 按文件顺序解析会乱序，收齐后必须统一排序。
        SmfTrack a, b;
        a.at(0, ev({0x90, 60, 111}));
        a.at(480, ev({0x80, 60, 0x40}));
        a.at(500, ev({0xB0, 0x0B, 64}));
        a.at(600, ev({0xFF, 0x06, 5, 'I', 'n', 't', 'r', 'o'}));
        a.at(700, ev({0xE0, 0x00, 0x40}));
        b.at(10, ev({0xB0, 0x0B, 32}));
        auto bytes = buildSmf(2, 480, {a, b});
        MidiData p;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), p), "解析两张轨的 SMF");
        check(p.notes.size() == 1 && p.notes[0].velocity == 111,
              "note-on velocity 存进 NoteEvent");
        check(p.notes[0].rawDurationTicks == 480,
              "量化前的原始发声时长独立保存");
        check(p.dynamics.size() == 2 && p.dynamics[0].tick == 10 &&
              p.dynamics[1].tick == 500, "多轨 CC11 事件按 tick 排序");
        check(p.markers.size() == 1 && p.markers[0].text == "Intro",
              "0x06 marker 解析为段落名");
        check(p.pitchBends.size() == 1 && p.pitchBends[0].channel == 0,
              "弯音事件带通道");
    }

    // ---- v1.21.0: GM 音色名（英文全名 / 中文译名覆盖）----
    std::cout << "\n测试 GM 音色名（英文全名 / 中文译名覆盖）\n";
    {
        // 常用音色的中文译名必须精确对应；没有覆盖的回落英文全名；越界回落空串。
        check(gmInstrumentName(0) == "钢琴", "GM0 -> 钢琴（中文覆盖）");
        check(gmInstrumentName(73) == "长笛", "GM73 -> 长笛");
        check(gmInstrumentName(32) == "原声贝斯", "GM32 -> 原声贝斯");
        check(gmInstrumentName(25) == "钢弦吉他", "GM25 -> 钢弦吉他");
        check(gmInstrumentName(40) == "小提琴", "GM40 -> 小提琴");
        check(gmInstrumentName(119) == "Reverse Cymbal",
              "GM119 无中文覆盖时回落英文全名, 实际: " + gmInstrumentName(119));
        check(gmInstrumentName(200).empty(), "越界音色号回落空串");
    }

    // ---- 解析层：0xC0 音色号 -> channelProgram ----
    std::cout << "\n测试解析层 0xC0（通道 -> GM 音色号）\n";
    {
        SmfTrack cond, vocal, piano, bass;
        cond.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
        vocal.at(0, ev({0xC0, 73}));
        piano.at(0, ev({0xC1, 0}));
        bass.at(0,  ev({0xC2, 32}));
        auto n1 = [&](SmfTrack& tr, long t, int ch, int p) {
            tr.at(t, ev({0x90 | ch, p, 90}));
            tr.at(t + 480, ev({0x80 | ch, p, 0}));
        };
        n1(vocal, 0, 0, 72); n1(vocal, 480, 0, 74);
        n1(piano, 0, 1, 60); n1(piano, 480, 1, 64);
        n1(bass, 0, 2, 48);  n1(bass, 480, 2, 43);
        auto bytes = buildSmf(4, 480, {cond, vocal, piano, bass});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d), "带 0xC0 的 SMF 能解析");
        check(d.channelProgram.size() == 3,
              "三个通道各记一个音色号, 实际 " + std::to_string(d.channelProgram.size()));
        check(d.channelProgram[0] == 73, "通道 0 -> 长笛(73)");
        check(d.channelProgram[1] == 0,  "通道 1 -> 钢琴(0)");
        check(d.channelProgram[2] == 32, "通道 2 -> 原声贝斯(32)");
    }

    // ---- 声部 / 乐器标注：listParts / partSummary ----
    std::cout << "\n测试声部乐器标注（listParts / partSummary）\n";
    {
        SmfTrack cond, vocal, piano, bass;
        cond.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
        vocal.at(0, ev({0xFF, 0x03, 5, 'V', 'o', 'c', 'a', 'l'}));
        vocal.at(0, ev({0xC0, 73}));
        piano.at(0, ev({0xFF, 0x03, 5, 'P', 'i', 'a', 'n', 'o'}));
        piano.at(0, ev({0xC1, 0}));
        bass.at(0,  ev({0xFF, 0x03, 4, 'B', 'a', 's', 's'}));
        bass.at(0,  ev({0xC2, 32}));
        auto n1 = [&](SmfTrack& tr, long t, int ch, int p) {
            tr.at(t, ev({0x90 | ch, p, 90}));
            tr.at(t + 480, ev({0x80 | ch, p, 0}));
        };
        n1(vocal, 0, 0, 72); n1(vocal, 480, 0, 74);
        n1(piano, 0, 1, 60); n1(piano, 480, 1, 64);
        n1(bass, 0, 2, 48);  n1(bass, 480, 2, 43);
        auto bytes = buildSmf(4, 480, {cond, vocal, piano, bass});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d), "带声部名的 SMF 能解析");
        auto parts = listParts(d);
        check(parts.size() == 3, "列出三个声部, 实际 " + std::to_string(parts.size()));
        check(parts[0].first == "Vocal" && parts[0].second == "长笛", "Vocal·长笛");
        check(parts[1].first == "Piano" && parts[1].second == "钢琴", "Piano·钢琴");
        check(parts[2].first == "Bass"  && parts[2].second == "原声贝斯", "Bass·原声贝斯");
        std::string sum = partSummary(d);
        check(sum == "声部：Vocal·长笛，Piano·钢琴，Bass·原声贝斯",
              "partSummary 串成一行, 实际: " + sum);
    }

    // ---- 通道 10 被 SysEx 恢复成普通乐器后，页眉不许漏这条声部（v1.198.0）----
    //
    // 缺陷：partPrograms() 里有一句「鼓轨已在解析阶段丢弃，防御性再跳一次」，
    // 把所有通道 9 的音符从统计里剔掉。可 applySysExDrumMode() 只丢真正的
    // 鼓件音，被 GS/XG 改回普通乐器的通道 9 音符是旋律音、留在 data.notes 里
    // 照常上谱——于是谱面打出 `[Ch9 Piano]`，页眉「声部：…」却没有它，
    // `--track 1` 时连「声部：」都不印。派生的视图不该把上游已经做过的
    // 判断再拍一遍。
    std::cout << "\n测试页眉声部列表（通道 10 被改回普通乐器）\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.timeSig.numerator = 4;
        d.timeSig.denomPow = 2;
        d.tempoChanges.push_back({0, 120.0});
        d.trackCount = 2;
        d.trackNames[0] = "Ch9 Piano";
        d.trackNames[1] = "Melody";
        auto put = [&](int trk, int ch, long tick, int pitch) {
            NoteEvent n;
            n.track = trk;
            n.channel = ch;
            n.pitch = pitch;
            n.velocity = 90;
            n.startTicks = tick;
            n.durationTicks = 480;
            n.startSeconds = tick / 960.0;
            n.durationSeconds = 0.5;
            d.notes.push_back(n);
        };
        for (int i = 0; i < 4; i++) {
            put(0, 9, i * 480L, 60 + i);           // 通道 10 上的旋律音
            put(1, 0, i * 480L, 72 + i);           // 普通旋律轨
        }

        const auto parts = listParts(d);
        check(parts.size() == 2,
              "两条声部都要列出来，实际 " + std::to_string(parts.size()));
        const std::string sum = partSummary(d);
        check(sum.find("Ch9 Piano") != std::string::npos,
              "通道 10 上的旋律音也算一条声部（旧版被防御性过滤抹掉）: " + sum);
        check(sum.find("Melody") != std::string::npos, "另一条声部照旧: " + sum);

        // 页眉与谱面必须数同一批轨：谱面打出几条 `[名字] (N 音符)`，页眉就得列几条。
        const KeyEstimate kc{0, true};
        const std::string jp = formatJianpu(d, kc);
        check(jp.find("[Ch9 Piano] (4 音符)") != std::string::npos,
              "谱面照常打出这条轨（前提成立）: " + jp);
        const std::string& header = jp;
        check(header.find("声部：Ch9 Piano，Melody") != std::string::npos,
              "页眉同时列出两条声部，且顺序与谱面一致: "
              + header.substr(0, header.find('\n', header.find("1="))));

        // --list-tracks 那条路径一直把它们当旋律音数（旋律 4 音），三处口径一致。
        const auto ts = trackSummaries(d);
        check(ts.size() == 2 && ts[0].notes == 4 && ts[1].notes == 4,
              "trackSummaries 仍按 4 + 4 数音符");
    }

    // ---- 倚音（装饰音）检测 + 通道隔离 ----
    std::cout << "\n测试倚音检测（极短前导音 + 紧邻长音）\n";
    {
        // 旋律轨（track 0）放一个倚音：B3(59) 极短 -> C4(60) 长音
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        auto add = [&](long t, long dur, long raw, int p, int ch, int trk) {
            NoteEvent n;
            n.startTicks = t; n.durationTicks = dur; n.rawDurationTicks = raw;
            n.pitch = p; n.track = trk; n.channel = ch; n.velocity = 90;
            d.notes.push_back(n);
        };
        add(460, 14, 14, 59, 0, 0);   // 倚音 B3（极短）
        add(480, 480, 480, 60, 0, 0); // 主音 C4（长）
        add(960, 480, 480, 62, 0, 0); // 普通音 D4（无倚音）
        // 另一通道放一串极短音（快速经过音流），必须不被误判成倚音
        add(0, 120, 120, 72, 1, 1);
        add(240, 120, 120, 74, 1, 1);
        add(480, 120, 120, 76, 1, 1);

        ExpressionMap e(d);
        check(e.isGraceNote(460, 0), "B3(460) 被判定为倚音");
        check(e.noteAt(480, 0).hasGrace(), "主音 C4(480) 带上倚音标记");
        check(e.noteAt(480, 0).gracePitch == 59, "主音记住倚音音高 B3(59)");
        check(!e.isGraceNote(480, 0), "主音本身不是倚音");
        check(!e.noteAt(960, 0).hasGrace(), "无前导短音的 D4 不带倚音");
        // 通道隔离：另一通道的极短音流没有长音接续，不应产生倚音
        check(!e.isGraceNote(0, 1) && !e.isGraceNote(240, 1) && !e.isGraceNote(480, 1),
              "通道 1 的短音流未被误判成倚音（阈值与隔离双重保险）");
    }

    // ---- 倚音落在别的声部时，小标题的声明数要跟着纸面走（v1.247.0）----
    //
    // splitVoices 把倚音**固定**在声部 0（它只是主音前面的装饰，不该占一个
    // 声部），而它的主音可能落进声部 1/2。旧版按 merged.size() 报数：声部 0
    // 那颗倚音整组一音头也没画（整组都是倚音，直接跳过），却仍记了一颗；真正
    // 印出 `(7)2'` 的下一行又没记它。于是「声明 2 / 画 1」「声明 1 / 画 2」——
    // 两行各错一颗、总数却是对的，只有逐行对账才看得见。
    // 随机小曲守卫的 poly 那趟（seed 20261208 第 7 份 p006）撞见的就是这条，
    // `.probe/v1247/graceso.mid` 是它的最小形状。
    std::cout << "\n测试倚音跨声部时声明数按纸面回报（v1.247.0）\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        auto add = [&](long t, long dur, int p) {
            NoteEvent n;
            n.startTicks = t; n.durationTicks = dur; n.rawDurationTicks = dur;
            n.pitch = p; n.track = 0; n.channel = 0; n.velocity = 90;
            d.notes.push_back(n);
        };
        add(0, 1920, 48);        // 低音长音：占住第一条声部
        add(460, 20, 71);        // 倚音：极短、紧贴主音头部
        add(480, 480, 74);       // 主音：那条声部正忙，另开一条
        const std::string s = formatJianpu(d, KeyEstimate{0, true});
        check(s.find("声部1] (1 音符)") != std::string::npos,
              "带倚音的那一行声明 1 颗（它自己一个音头都不画）");
        check(s.find("声部2] (2 音符)") != std::string::npos,
              "印出 (7)2' 的那一行声明 2 颗（倚音 + 主音）");
    }


    // ---- 跨过小节线的音不判倚音（v1.239.0）----
    //
    // 随机小曲守卫直到 v1.239 才真造出跨小节长音，一造出来就撞见这条：
    // 小节末一颗 40 tick 的音跨过小节线 20 tick，紧跟着下一小节的长音，旧判据
    // 只看「前导音极短 + 主音够长 + 尾部紧贴主音头部」，把它当成倚音整颗跳过
    // （倚音不占拍），上一小节于是印出 4.75 拍 / 拍号应 5 拍，`--verify` 以 5
    // 退出。跨过小节线的音不可能是「指向下一音的装饰音」——它是自己的尾巴。
    {
        std::cout << "\n测试跨小节线的音不判倚音（v1.239.0）\n";
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        auto add = [&](long t, long dur, long raw, int p) {
            NoteEvent n;
            n.startTicks = t; n.durationTicks = dur; n.rawDurationTicks = raw;
            n.pitch = p; n.track = 0; n.channel = 0; n.velocity = 90;
            d.notes.push_back(n);
        };
        add(1900, 40, 40, 65);    // 音尾跨过第 1 小节线（1920）20 tick
        add(1960, 960, 960, 61);  // 下一小节的长音，间隔 20 tick
        ExpressionMap e(d);
        check(!e.isGraceNote(1900, 0), "跨过小节线的音不是倚音（旧版整颗被跳过）");
        check(!e.noteAt(1960, 0).hasGrace(),
              "下一小节的主音不该带上倚音标记");

        // 负向：同一小节内的极短前导音仍然是倚音——判据不能为此改废。
        MidiData d2;
        d2.division = 480;
        d2.timeSig = TimeSignature{4, 2, true};
        auto add2 = [&](long t, long dur, long raw, int p) {
            NoteEvent n;
            n.startTicks = t; n.durationTicks = dur; n.rawDurationTicks = raw;
            n.pitch = p; n.track = 0; n.channel = 0; n.velocity = 90;
            d2.notes.push_back(n);
        };
        add2(900, 40, 40, 65);
        add2(960, 960, 960, 61);
        ExpressionMap e2(d2);
        check(e2.isGraceNote(900, 0), "同小节内的极短前导音仍是倚音");
        check(e2.noteAt(960, 0).hasGrace(), "同小节的主音带倚音标记");
    }

    // ---- 同 tick 的极短音不是倚音（v1.194.0）----
    //
    // 一短一长同时起音在 MIDI 里很常见（和弦里有一颗被瞬间放掉、导出器把
    // note-off 写成和下一颗 note-on 同 tick）。旧判据只看「前一音极短 + 后一音
    // 够长 + 尾部紧贴主音头部」，同 tick 时 gap = -prevRaw 也落在容差里，于是
    // 短音被判成倚音；而文本 / HTML / MusicXML 遇到倚音是「把整组同 tick 的
    // 音一起跳过」，同 tick 的长音跟着消失，整小节变空，--verify 还报自检通过。
    {
        std::cout << "\n测试同 tick 的极短音不判倚音（v1.194.0）\n";
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.trackNames[0] = "Mel";
        auto add = [&](long t, long dur, int p, int ch, int trk) {
            NoteEvent n;
            n.startTicks = t; n.durationTicks = dur; n.rawDurationTicks = dur;
            n.pitch = p; n.track = trk; n.channel = ch; n.velocity = 90;
            d.notes.push_back(n);
        };
        add(0, 55, 65, 0, 0);        // 极短 F4，与 G4 同一个音头
        add(0, 1920, 67, 0, 0);      // 同 tick 长音 G4
        add(1920, 1920, 69, 0, 0);   // 下一小节 A4

        ExpressionMap e(d);
        check(!e.isGraceNote(0, 0), "同 tick 的极短音不再判成倚音");
        check(!e.noteAt(0, 0).hasGrace() && !e.noteAt(1920, 0).hasGrace(),
              "同 tick 的两颗音都不挂倚音标记");

        // 谱面必须把长音留在第 1 小节（旧版这里是整小节休止 `0 - - -`）
        const std::string txt = formatJianpu(d, KeyEstimate{0, true});
        const size_t bodyAt = txt.find("音符)");
        const std::string body = bodyAt == std::string::npos ? txt
                                                            : txt.substr(bodyAt);
        check(body.find("0 - - -") == std::string::npos,
              "第 1 小节不再退化成整小节休止，实际: " + body);
        check(body.find("5") != std::string::npos,
              "同 tick 的长音 G4 仍在谱面上，实际: " + body);

        // 三颗音同 tick（两颗极短 + 稍后长音）：倚音还会不会顺手吞掉同 tick 的普通音
        MidiData d2;
        d2.division = 480;
        d2.timeSig = TimeSignature{4, 2, true};
        d2.trackNames[0] = "Mel";
        auto add2 = [&](long t, long dur, int p) {
            NoteEvent n;
            n.startTicks = t; n.durationTicks = dur; n.rawDurationTicks = dur;
            n.pitch = p; n.track = 0; n.channel = 0; n.velocity = 90;
            d2.notes.push_back(n);
        };
        add2(0, 55, 65);
        add2(0, 55, 66);
        add2(20, 1920, 67);
        ExpressionMap e2(d2);
        check(!e2.isGraceNote(0, 0), "同 tick 上另有一颗音时也不判倚音");
    }

    // ---- 真实曲目零回归：蝶衣碎雪（2 轨 / 无 marker / prog 0）-----
    // 这份基线曲不应出现任何乐器名与倚音，谱面与历史版本一致。
    {
        std::cout << "\n测试真实曲目零回归（蝶衣碎雪：无乐器名 / 无倚音）\n";
        // 直接核对 partSummary 为空 —— 验证「已解析未使用」的字段不会
        // 在无 0xC0 / 无倚音的曲子上凭空产出标注。
        // 具体字节级回归由 smoke.py / wasm_smoke.mjs 锁死，这里只验标注层。
        // 占位：下面用内存构造一份「无 0xC0 的两轨曲」等效验证。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        // 轨 0：声部名 Vocal，但未写 0xC0（prog 0 也行，但刻意不写 event）
        d.trackNames[0] = "Vocal";
        d.trackNames[1] = "prog 0";
        auto add = [&](long t, int p, int trk) {
            NoteEvent n;
            n.startTicks = t; n.durationTicks = 480; n.rawDurationTicks = 480;
            n.pitch = p; n.track = trk; n.channel = trk; n.velocity = 90;
            d.notes.push_back(n);
        };
        for (int i = 0; i < 8; i++) add(i * 480L, 60 + (i % 5), 0);
        for (int i = 0; i < 8; i++) add(i * 480L, 48 + (i % 3), 1);
        // 两个通道都没有 0xC0 -> channelProgram 为空
        check(d.channelProgram.empty(), "无 0xC0 时 channelProgram 为空");
        std::string sum = partSummary(d);
        // 有声部名但无乐器：listParts 查不到音色号 -> second 为空，仍列出声部名
        check(sum.find("·") == std::string::npos,
              "没有音色号时不强行拼乐器名, 实际: " + sum);
        ExpressionMap e(d);
        bool anyGrace = false;
        for (const auto& n : d.notes)
            if (e.isGraceNote(n.startTicks, n.channel)) anyGrace = true;
        check(!anyGrace, "等间隔四分音符流不误判倚音");
    }

    // ---- 和弦：转位（slash bass）+ 半减七 / 挂四七 ----
    std::cout << "\n测试和弦转位与七和弦扩充（detectChords）\n";
    {
        // 每个用例：一条单声部旋律（track 0，保证被选为旋律轨）+ 一个伴奏和弦
        auto chordOf = [](std::vector<int> acc, ChordMark* outMark) -> std::string {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            const int mel[8] = {72, 74, 76, 77, 79, 81, 83, 84};
            for (int i = 0; i < 8; i++) {
                NoteEvent n;
                n.startTicks = i * 240L;
                n.durationTicks = 240; n.rawDurationTicks = 240;
                n.pitch = mel[i]; n.track = 0; n.channel = 0; n.velocity = 90;
                d.notes.push_back(n);
            }
            for (int p : acc) {
                NoteEvent n;
                n.startTicks = 0;
                n.durationTicks = 960; n.rawDurationTicks = 960;
                n.pitch = p; n.track = 1; n.channel = 1; n.velocity = 70;
                d.notes.push_back(n);
            }
            KeyEstimate k;
            auto chords = detectChords(d, k);
            if (chords.empty()) return std::string();
            if (outMark) *outMark = chords[0];
            return chords[0].name;
        };

        ChordMark cm;
        std::string nm;
        nm = chordOf({48, 52, 55}, &cm);
        check(nm == "C", "原位三和弦标 C, 实际: " + nm);
        check(cm.rootPc == 0 && cm.kind == "major" && cm.bassPc == -1,
              "原位 C：rootPc=0 / kind=major / 无转位");

        nm = chordOf({52, 55, 60}, &cm);
        check(nm == "C/E", "E 在低音时标 C/E, 实际: " + nm);
        check(cm.rootPc == 0 && cm.bassPc == 4, "C/E 的 rootPc=0 / bassPc=4(E)");

        nm = chordOf({47, 50, 53, 57}, &cm);
        check(nm == "Bm7b5", "B-D-F-A 标半减七 Bm7b5, 实际: " + nm);
        check(cm.kind == "half-diminished" && cm.kindText == "m7b5",
              "Bm7b5 的 kind=half-diminished / 显示后缀 m7b5");

        nm = chordOf({43, 48, 50, 53}, &cm);
        check(nm == "G7sus4", "G-C-D-F 标挂四七 G7sus4, 实际: " + nm);

        // 低音是和弦外音（经过音 / 持续音）时不是转位，不能写斜杠
        nm = chordOf({41, 48, 52, 55}, &cm);
        check(nm == "C", "低音 F 非 C 和弦音时不写 C/F, 实际: " + nm);
        check(cm.bassPc == -1, "非和弦音低音不产生转位");
    }

    // ---- 速度曲线折叠：连续 set_tempo -> rit. / accel. ----
    {
        // 造一份「每 half 拍一个自动化节点」的速度曲线，与 DAW 画速度包络
        // 时写出的东西一致（真实 MIDI 里 rit. 就是几十个 set_tempo）。
        auto rampData = [](long fromTick, long toTick, double a, double b,
                           long step) {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            if (fromTick > 0) d.tempoChanges.push_back({0, a});
            const long steps = (toTick - fromTick) / step;
            for (long k = 0; k <= steps; k++)
                d.tempoChanges.push_back({fromTick + k * step,
                                          a + (b - a) * (double)k / (double)steps});
            return d;
        };

        // 1) 单调速：只有一个记号，且是阶跃
        {
            MidiData d;
            d.division = 480;
            d.tempoChanges = {{0, 120.0}};
            const auto m = tempoMarksOf(d);
            check(m.size() == 1 && m[0].kind == TempoMarkKind::Step && m[0].bpm == 120,
                  "单一速度只出一个阶跃记号");
        }

        // 2) 空表：不产生任何记号（不能凭空造一个 ♩=120）
        {
            MidiData d;
            d.division = 480;
            check(tempoMarksOf(d).empty(), "没有 0x51 事件时不出速度记号");
        }

        // 3) 阶跃变速：120 -> 90（第 5 小节），彼此间隔远超一拍，各自一个记号
        {
            MidiData d;
            d.division = 480;
            d.tempoChanges = {{0, 120.0}, {7680, 90.0}};
            const auto m = tempoMarksOf(d);
            check(m.size() == 2 && m[1].kind == TempoMarkKind::Step && m[1].bpm == 90,
                  "阶跃变速仍是阶跃，不改写成 rit.");
            check(tempoChangeCount(d) == 1, "一处变速的计数不变");
        }

        // 4) 渐慢：13 个节点（120 -> 60）-> 曲首阶跃 + 一个 Ritardando
        {
            const MidiData d = rampData(1920, 4800, 120.0, 60.0, 240);
            const auto m = tempoMarksOf(d);
            check(m.size() == 2, "13 个渐慢节点收敛成 2 个记号，实际: " +
                                 std::to_string(m.size()));
            check(m[0].kind == TempoMarkKind::Step && m[0].bpm == 120,
                  "曲首速度单独成记号");
            check(m[1].kind == TempoMarkKind::Ritardando,
                  "下降且单调 -> Ritardando");
            check(m[1].bpm == 120 && m[1].toBpm == 60, "渐慢记成 120→60");
            check(m[1].pointCount == 13, "记录原始节点数 13，实际: " +
                                         std::to_string(m[1].pointCount));
            check(tempoChangeCount(d) == 1,
                  "一整段渐慢只算一处变速，不是 13 处");
        }

        // 5) 渐快：下降方向反过来必须是 Accelerando，不能一律写 rit.
        {
            const MidiData d = rampData(1920, 4800, 100.0, 140.0, 240);
            const auto m = tempoMarksOf(d);
            check(m.size() == 2 && m[1].kind == TempoMarkKind::Accelerando,
                  "上升且单调 -> Accelerando");
            check(m[1].bpm == 100 && m[1].toBpm == 140, "渐快记成 100→140");
        }

        // 6) 跨度太小：120 -> 118（1.7%）是自动化抖动，不是 rit.
        {
            std::vector<TempoPoint> pts{{0, 120.0}};
            for (int k = 1; k <= 6; k++) pts.push_back({1920 + k * 240, 120.0 - k * 0.33});
            MidiData d;
            d.division = 480;
            d.tempoChanges = pts;
            const auto m = tempoMarksOf(d);
            check(m.size() == 2 && m[1].kind == TempoMarkKind::Step,
                  "跨度 < 5% 的抖动不退化成 rit.");
        }

        // 7) 非单调（自动化曲线来回拉）：谱面没有对应记号，退化成阶跃取末值
        {
            MidiData d;
            d.division = 480;
            d.tempoChanges = {{0, 120.0}, {1920, 130.0}, {2160, 118.0},
                              {2400, 135.0}, {2640, 122.0}};
            const auto m = tempoMarksOf(d);
            check(m.size() == 2 && m[1].kind == TempoMarkKind::Step && m[1].bpm == 122,
                  "非单调速度抖动退化成阶跃（取末值），实际: " +
                  std::to_string(m[1].bpm));
        }

        // 8) 聚簇阈值是「一拍」：间隔超过一拍的两个点必须分开成两个记号，
        //    否则两次独立的阶跃变速会被误当成一段渐变。
        {
            MidiData d;
            d.division = 480;
            d.tempoChanges = {{0, 120.0}, {1920, 110.0}, {2500, 100.0}};
            // 1920 -> 2500 间隔 580 tick > 480，不同簇
            const auto m = tempoMarksOf(d);
            check(m.size() == 3, "间隔超过一拍的变速点各自成记号，实际: " +
                                 std::to_string(m.size()));
        }

        // 9) 页眉文案：阶跃写 ♩=N，渐变写 rit./accel. 并附起止速度
        {
            const MidiData d = rampData(1920, 4800, 120.0, 60.0, 240);
            const std::string s = tempoSummary(d);
            check(s.find("♩=120") == 0, "页眉以曲首速度开头: " + s);
            check(s.find("rit. 120→60(第2小节)") != std::string::npos,
                  "页眉把渐慢写成 rit. 120→60: " + s);
            check(s.find("♩=116") == std::string::npos,
                  "页眉不再逐点罗列中间速度");

            const MidiData up = rampData(1920, 4800, 120.0, 150.0, 240);
            check(tempoSummary(up).find("accel. 120→150") != std::string::npos,
                  "页眉把渐快写成 accel.: " + tempoSummary(up));
        }

        // 10) 「从头开始渐慢」：tick 0 就是渐变起点，曲首阶跃仍要先写出来
        {
            MidiData d;
            d.division = 480;
            for (int k = 0; k <= 8; k++)
                d.tempoChanges.push_back({k * 240, 120.0 - k * 2.0});
            const auto m = tempoMarksOf(d);
            check(m.size() == 2 && m[0].kind == TempoMarkKind::Step && m[0].bpm == 120,
                  "曲首速度恒为独立阶跃记号");
            check(m[1].kind == TempoMarkKind::Ritardando && m[1].toBpm == 104,
                  "曲首起的渐慢仍被识别，终点: " + std::to_string(m[1].toBpm));
        }

        // 11) 相邻两拍各变一次速（间隔正好 1 拍 = 480 tick）：是两次独立阶跃，
        //     不是「挤在一拍之内」的抖动（v1.282.0）。旧版聚簇条件写的是
        //     <= 1 拍，后三次并成 3 点簇、非单调取末值，中间两档整条消失。
        {
            MidiData d;
            d.division = 480;
            d.tempoChanges = {{0, 120.0}, {480, 140.0}, {960, 120.0}, {1440, 140.0}};
            const auto m = tempoMarksOf(d);
            check(m.size() == 4, "相邻两拍各变一次速必须是 4 个记号，实际: " +
                                 std::to_string(m.size()));
            check(m[0].bpm == 120 && m[1].bpm == 140 && m[2].bpm == 120 &&
                  m[3].bpm == 140, "四档速度按拍依次保留");
            check(m[1].tick == 480 && m[2].tick == 960 && m[3].tick == 1440,
                  "四档 tick 不挪位");
            check(m[1].kind == TempoMarkKind::Step && m[3].kind == TempoMarkKind::Step,
                  "相邻拍变化是阶跃记号，不被折成渐变");
            const std::string s = tempoSummary(d);
            check(s.find("♩=120 → 140(第1小节) → 120(第1小节) → 140(第1小节)") !=
                  std::string::npos, "页眉链四档都在: " + s);
        }

        // 12) 半拍一个节点的真渐变仍收敛成一条 accel.：边界改成「小于一拍」
        //     之后，不能把一条 240 tick 步长的渐变曲线拆成逐点阶跃。
        {
            const MidiData d = rampData(480, 1920, 100.0, 160.0, 240);
            const auto m = tempoMarksOf(d);
            check(m.size() == 2 && m[1].kind == TempoMarkKind::Accelerando,
                  "半拍步长的渐变仍收敛成一条 accel.，实际记号数: " +
                  std::to_string(m.size()));
            check(m[1].bpm == 100 && m[1].toBpm == 160 && m[1].pointCount == 7,
                  "渐变的起止与节点数不变: " + std::to_string(m[1].bpm) + "→" +
                  std::to_string(m[1].toBpm));
        }
    }

    // -----------------------------------------------------------------
    // 长音跨小节（延音线）：时值不能被截断，也不能被门限放大
    // -----------------------------------------------------------------
    {
        // 一条连续旋律：4 个四分音符 + 一个长音 + 收尾四分音符。
        // 长音从 bar1 第 1 拍起，held 拍数由参数给（6 拍跨到 bar2 第 3 拍）。
        auto heldSong = [](double heldBeats) {
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.timeSig.numerator = 4;
            d.timeSig.denomPow = 2;
            auto add = [&](long start, long dur, int pitch) {
                NoteEvent n;
                n.pitch = pitch;
                n.startTicks = start;
                n.durationTicks = dur;
                n.rawDurationTicks = dur;
                n.track = 0;
                n.channel = 0;
                n.velocity = 90;
                d.notes.push_back(n);
            };
            const int bar = 1920;
            const int q = 480;
            for (int i = 0; i < 4; i++) add(i * q, q, 60 + 2 * i);   // bar0
            const long held = (long)std::llround(heldBeats * q);
            add(bar, held, 64);                                      // bar1 起长音
            add(bar + held, q, 65);                                  // 长音之后
            add(bar + held + q, q, 67);
            return d;
        };

        // 6 拍 > 全音符（4 拍）。旧实现把 snapBeats 钳在 4 拍，长音被截成
        // 1920 tick，剩下 960 tick 在下一个小节补成休止符。
        {
            MidiData d = heldSong(6.0);
            quantizeTiming(d);
            const long dur = d.notes[4].durationTicks;   // 长音是第 5 个音符
            check(dur == 2880, "6 拍长音量化后仍是 6 拍（2880 tick），实际: " +
                               std::to_string(dur));

            KeyEstimate key;
            key.tonicPitchClass = 0;
            key.isMajor = true;
            const std::string txt = formatJianpu(d, key);
            check(txt.find("3 - - -") != std::string::npos,
                  "长音首段写成「3 - - -」: " + txt);
            check(txt.find("- - 4 5") != std::string::npos,
                  "长音后段在下一小节续写「- -」，不是休止符 0");
            check(txt.find("0 - 4 5") == std::string::npos,
                  "跨小节延音不能被写成休止符");
        }

        // 10 拍：跨三小节，续接段要有两个。
        {
            MidiData d = heldSong(10.0);
            quantizeTiming(d);
            const long dur = d.notes[4].durationTicks;
            check(dur == 4800, "10 拍长音量化后仍是 10 拍（4800 tick），实际: " +
                               std::to_string(dur));

            KeyEstimate key;
            key.tonicPitchClass = 0;
            key.isMajor = true;
            const std::string txt = formatJianpu(d, key);
            // 首段一整小节 + 两个整小节续写
            check(txt.find("3 - - -") != std::string::npos, "10 拍长音首段完整写满一小节");
            check(txt.find("- - - -") != std::string::npos,
                  "第二小节整小节都是延音线，实际:\n" + txt);
        }

        // 复调轨上的 4 拍和弦：门限因子来自另一条「断奏」轨（0.84）时，
        // 旧算法会拿 4 / 0.84 = 4.76 拍回填，把柱式和弦写成 4.75 拍，
        // 每个小节都溢出 3/4 拍，小节线整体错位。
        {
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.timeSig.numerator = 4;
            d.timeSig.denomPow = 2;
            // 断奏轨：音头间隔 480，时值 400 -> ratio 0.833，众数成门限
            for (int i = 0; i < 12; i++) {
                NoteEvent n;
                n.pitch = 84;
                n.startTicks = i * 480L;
                n.durationTicks = 400;
                n.rawDurationTicks = 400;
                n.track = 0;
                n.channel = 0;
                d.notes.push_back(n);
            }
            // 复调轨：每 4 拍一个三音柱式和弦（同音头 3 个音 -> polyphony 3）
            for (int bar = 0; bar < 3; bar++) {
                for (int k = 0; k < 3; k++) {
                    NoteEvent n;
                    n.pitch = 48 + 4 * k;
                    n.startTicks = bar * 1920L;
                    n.durationTicks = 1920;
                    n.rawDurationTicks = 1920;
                    n.track = 1;
                    n.channel = 1;
                    d.notes.push_back(n);
                }
            }
            const QuantizeReport rep = quantizeTiming(d);
            check(rep.gate > 0.80 && rep.gate < 0.90,
                  "门限因子按断奏轨估出 0.84，实际: " + std::to_string(rep.gate));
            bool allWhole = true;
            long staccatoDur = -1;
            for (const auto& n : d.notes) {
                if (n.track == 1 && n.durationTicks != 1920) allWhole = false;
                if (n.track == 0 && n.startTicks == 0) staccatoDur = n.durationTicks;
            }
            check(allWhole, "复调轨的 4 拍和弦不被门限放大成 4.75 拍");
            // 断奏轨该修的仍要修：400 tick 还原成一个四分音符
            check(staccatoDur == 480,
                  "断奏轨 400 tick 仍按门限还原成四分音符，实际: " +
                  std::to_string(staccatoDur));
        }

        // 短音的既有行为不能变：没有门限证据（全是整拍音头）时原样吸附。
        {
            MidiData d = heldSong(1.0);
            quantizeTiming(d);
            check(d.notes[4].durationTicks == 480, "一拍音维持四分音符");
        }
    }

    // -----------------------------------------------------------------
    // v1.25.0: 同轨复调（一条轨里两个声部）
    // -----------------------------------------------------------------
    std::cout << "\n测试同轨复调分声部\n";
    {
        auto mk = [](long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            return n;
        };
        auto maxVoice = [](const std::vector<int>& v) {
            int m = 0;
            for (int x : v) m = std::max(m, x);
            return m;
        };

        // 1. 单声部旋律不该被拆出声部
        {
            std::vector<NoteEvent> ns;
            for (int i = 0; i < 8; i++) ns.push_back(mk(i * 480, 480, 60 + i));
            const auto vo = splitVoices(ns);
            check(maxVoice(vo) == 0, "单声部旋律只占一个声部");
        }

        // 2. 同拍同值的柱式和弦仍属于同一声部（不然 <chord/> 会散架）
        {
            std::vector<NoteEvent> ns;
            for (int p : {48, 52, 55}) ns.push_back(mk(0, 1920, p));
            const auto vo = splitVoices(ns);
            check(maxVoice(vo) == 0, "同拍同值的三音和弦留在同一声部");
        }

        // 3. 同拍不同值（长音叠短音）必须拆开：这正是小节时值溢出的根源
        {
            std::vector<NoteEvent> ns;
            ns.push_back(mk(0, 1920, 48));   // 低音全音符
            ns.push_back(mk(0, 480, 72));    // 高音四分
            ns.push_back(mk(480, 480, 74));
            const auto vo = splitVoices(ns);
            check(vo[0] != vo[1], "同拍不同值拆成两个声部（不是和弦）");
            check(vo[1] == vo[2], "后一个四分接在高音声部里");
            check(ns[0].durationTicks == 1920,
                  "低声部的全音符时值不变，实际: " + std::to_string(ns[0].durationTicks));
        }

        // 4. 交错重叠（长音还没收尾，下一句就进来了）
        {
            std::vector<NoteEvent> ns;
            ns.push_back(mk(0, 1440, 60));    // 3 拍
            ns.push_back(mk(480, 480, 72));   // 第 2 拍起
            const auto vo = splitVoices(ns);
            check(vo[0] != vo[1], "重叠音符分到不同声部");
        }

        // 5. 超过声部上限时要退化成和弦并收口，不能让同声部继续重叠
        {
            std::vector<NoteEvent> ns;
            ns.push_back(mk(0, 480, 76));
            ns.push_back(mk(0, 1440, 60));
            ns.push_back(mk(0, 960, 55));
            ns.push_back(mk(0, 1920, 48));   // 第 4 个同拍音，已超上限
            const auto vo = splitVoices(ns);
            check(maxVoice(vo) < 3, "声部数不超过上限 3，实际: " +
                  std::to_string(maxVoice(vo) + 1));
            // 同一声部里不能有两个「同拍但时值不同」的音
            bool ok = true;
            for (size_t i = 0; i < ns.size(); i++)
                for (size_t j = i + 1; j < ns.size(); j++)
                    if (vo[i] == vo[j] && ns[i].startTicks == ns[j].startTicks &&
                        ns[i].durationTicks != ns[j].durationTicks)
                        ok = false;
            check(ok, "同声部同拍的音时值对齐（退化成真和弦）");
        }

        // 6. skip 谓词（倚音）不参与声部划分
        {
            std::vector<NoteEvent> ns;
            ns.push_back(mk(0, 60, 59));     // 极短倚音
            ns.push_back(mk(60, 480, 60));   // 主音，紧接其后
            const auto vo = splitVoices(ns, 3, [](const NoteEvent& n) {
                return n.durationTicks < 120;
            });
            check(vo[0] == 0 && vo[1] == 0, "被 skip 的倚音不另起声部");
            check(ns[0].durationTicks == 60, "倚音时值不被截短");
        }
    }

    // 复调谱导成 MusicXML：小节时值必须严丝合缝
    std::cout << "\n测试复调 MusicXML 小节时值\n";
    {
        SmfTrack meta0;
        meta0.at(0, ev({0xFF, 0x51, 3, 0x07, 0xA1, 0x20}));
        meta0.at(0, ev({0xFF, 0x58, 4, 4, 2, 24, 8}));
        meta0.at(0, ev({0xFF, 0x59, 2, 0, 0}));

        SmfTrack t1;
        t1.at(0, ev({0xFF, 0x03, 5, 'P', 'i', 'a', 'n', 'o'}));
        const long BAR = 1920;
        // 右手：每小节四个四分音符
        for (int bar = 0; bar < 4; bar++)
            for (int i = 0; i < 4; i++)
                if (!(bar == 3 && i < 2)) {
                    t1.at(bar * BAR + i * 480, ev({0x90, 84, 90}));
                    t1.at(bar * BAR + i * 480 + 480, ev({0x80, 84, 0}));
                }
        // 左手：全音符铺底，最后一个跨小节
        t1.at(0, ev({0x90, 48, 70}));
        t1.at(BAR, ev({0x80, 48, 0}));
        t1.at(BAR, ev({0x90, 50, 70}));
        t1.at(2 * BAR, ev({0x80, 50, 0}));
        t1.at(2 * BAR + 960, ev({0x90, 52, 70}));
        t1.at(3 * BAR + 960, ev({0x80, 52, 0}));

        auto bytes = buildSmf(2, 480, {meta0, t1});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d), "解析复调 SMF");
        quantizeTiming(d);
        const std::string xml = renderMusicXml(d, estimateKey(d));

        check(xml.find("<backup>") != std::string::npos,
              "复调 MusicXML 用 <backup> 退回小节开头");
        check(xml.find("<voice>2</voice>") != std::string::npos,
              "第二个声部写成 <voice>2</voice>");

        // 逐小节算总时值：<chord/> 不前进时间，<backup> 回退
        auto measureTotals = [](const std::string& s) {
            std::vector<long> totals;
            size_t p = 0;
            while (true) {
                const size_t m = s.find("<measure ", p);
                if (m == std::string::npos) break;
                const size_t gt = s.find('>', m);
                const size_t end = s.find("</measure>", gt);
                if (end == std::string::npos) break;
                const std::string body = s.substr(gt + 1, end - gt - 1);
                p = end + 10;
                long pos = 0, mx = 0;
                size_t i = 0;
                while (i < body.size()) {
                    const size_t nt = body.find("<note>", i);
                    const size_t bk = body.find("<backup>", i);
                    if (nt == std::string::npos && bk == std::string::npos) break;
                    const bool isBackup = (bk != std::string::npos) &&
                                          (nt == std::string::npos || bk < nt);
                    const size_t at = isBackup ? bk : nt;
                    const size_t close = isBackup ? body.find("</backup>", at)
                                                  : body.find("</note>", at);
                    if (close == std::string::npos) break;
                    const std::string frag = body.substr(at, close - at);
                    const size_t dp = frag.find("<duration>");
                    const long dur = (dp == std::string::npos) ? 0
                                                               : std::stol(frag.substr(dp + 10));
                    if (isBackup) {
                        pos -= dur;
                    } else if (frag.find("<chord/>") == std::string::npos) {
                        pos += dur;
                        if (pos > mx) mx = pos;
                    }
                    i = close + 1;
                }
                totals.push_back(mx);
            }
            return totals;
        };
        const std::vector<long> totals = measureTotals(xml);
        check(totals.size() == 4, "四个小节，实际: " + std::to_string(totals.size()));
        bool allFull = !totals.empty();
        for (long t : totals) if (t != BAR) allFull = false;
        std::string detail;
        for (long t : totals) detail += std::to_string(t) + " ";
        check(allFull, "每个小节正好 1920 tick（声部叠加不溢出），实际: " + detail);

        // 单声部仍不该出现 <backup>
        SmfTrack mono;
        for (int i = 0; i < 8; i++) {
            mono.at(i * 480, ev({0x90, 60 + i, 90}));
            mono.at(i * 480 + 480, ev({0x80, 60 + i, 0}));
        }
        auto mb = buildSmf(2, 480, {meta0, mono});
        MidiData md;
        loadMidiFromMemory(mb.data(), mb.size(), md);
        quantizeTiming(md);
        check(renderMusicXml(md, estimateKey(md)).find("<backup>") == std::string::npos,
              "单声部 MusicXML 不写 <backup>（与旧版逐字节一致）");
    }

    // ---- 倚音的主音落在第 2/3 声部时，MusicXML 不许整颗丢掉（v1.246.0）----
    {
        std::cout << "\n测试 v1.246.0：倚音挂到第 2 声部时 MusicXML 仍写 <grace/>\n";
        // 一条轨里两层：上层 76 号音铺满两小节；下层先在整小节压一个 48，
        // 再弹一个 40 tick 的短音（49）落到主音（50）。splitVoices 会把主音
        // 分到第 2 声部，而倚音在 splitVoices 里固定归声部 0——旧版 XML 写端
        // 要求 `seg.voice == 0` 才肯写 <grace/>，于是倚音自身被跳过、写端又
        // 没补，整颗音在 MusicXML 里消失（文本谱与网页都还印着 `(#1,)`，
        // 报告里的「共提取 N 个音符」也照旧数着它）。
        SmfTrack glead;
        glead.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        glead.at(0, ev({0xFF, 0x59, 0x02, 0, 0}));
        for (int i = 0; i < 4; i++) {
            glead.at(i * 480, ev({0x90, 76, 80}));
            glead.at(i * 480 + 480, ev({0x80, 76, 0}));
        }
        glead.at(1920, ev({0x90, 76, 80}));
        glead.at(2880, ev({0x80, 76, 0}));
        glead.at(2880, ev({0x90, 76, 80}));
        glead.at(3840, ev({0x80, 76, 0}));
        glead.at(0, ev({0x90, 48, 80}));
        glead.at(1920, ev({0x80, 48, 0}));
        glead.at(2400, ev({0x90, 49, 80}));   // 倚音：严格短于 div/8
        glead.at(2440, ev({0x80, 49, 0}));
        glead.at(2440, ev({0x90, 50, 80}));   // 主音：够长、且不短于倚音 4 倍
        glead.at(2880, ev({0x80, 50, 0}));
        auto gb = buildSmf(1, 480, {glead});
        MidiData gd;
        loadMidiFromMemory(gb.data(), gb.size(), gd);
        quantizeTiming(gd);
        const std::string gxml = renderMusicXml(gd, estimateKey(gd));
        size_t graceCount = 0, pitchCount = 0;
        for (size_t p = 0; (p = gxml.find("<grace/>", p)) != std::string::npos;
             p += 8)
            graceCount++;
        for (size_t p = 0; (p = gxml.find("<pitch>", p)) != std::string::npos;
             p += 7)
            pitchCount++;
        check(graceCount == 1,
              "MusicXML 写出一个 <grace/>，实际: " + std::to_string(graceCount));
        check(pitchCount == gd.notes.size(),
              "MusicXML 的音数等于源音数（倚音不许静默丢掉），实际: " +
                  std::to_string(pitchCount) + " / 源 " +
                  std::to_string(gd.notes.size()));
        const std::string gtext = formatJianpu(gd, estimateKey(gd));
        check(gtext.find("(#1,)") != std::string::npos,
              "文本谱仍把倚音印在主音前（三端同一份判断）: " + gtext);
    }

    // ---- 文件头 MThd：SMPTE 时间基准 ----
    {
        std::cout << "\n测试文件头 MThd：SMPTE 时间基准\n";
        // 25 fps x 40 tick/frame = 1000 tick/秒；120BPM 时一拍正好 500 tick
        const int kSmpteDiv = 0xE728;
        const int kTpb = 500;
        SmfTrack cond, voc;
        cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));   // 500000us -> 120BPM
        cond.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));        // 4/4
        cond.at(0, ev({0xFF, 0x59, 0x02, 0, 0}));               // C 大调
        for (int i = 0; i < 16; i++) {
            voc.at(i * kTpb, ev({0x90, 60 + i, 96}));
            voc.at(i * kTpb + kTpb, ev({0x80, 60 + i, 0}));
        }
        // 第 9 拍再写一个 400BPM：SMPTE 下 tempo 不改变绝对时间，必须被归一掉
        voc.at(8 * kTpb, ev({0xFF, 0x51, 0x03, 0x02, 0x49, 0xF0}));

        auto bytes = buildSmf(2, kSmpteDiv, {cond, voc});
        MidiData md;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), md), "解析 SMPTE 文件");
        check(md.smpte && md.smpteFps == 25 && md.smpteTicksPerFrame == 40,
              "识别 SMPTE 25 fps x 40 tick");
        check(md.rawDivision == kSmpteDiv, "保留原始 division 字 0xE728");
        check(md.division == kTpb,
              "折算成 500 tick/拍，实际: " + std::to_string(md.division));
        check(md.notes.size() == 16,
              "16 个音符都在，实际: " + std::to_string(md.notes.size()));

        double s8 = -1.0;
        for (const auto& n : md.notes)
            if (n.startTicks == 8 * kTpb) s8 = n.startSeconds;
        check(std::fabs(s8 - 4.0) < 1e-6,
              "第 9 拍落在 4.0 秒（中途 tempo 未被二次缩放），实际: " +
                  std::to_string(s8));
        check(md.tempoChanges.size() == 1,
              "SMPTE 下 tempo 归一为单点，实际: " +
                  std::to_string(md.tempoChanges.size()));

        const std::string tb = timeBaseLabel(md);
        check(tb.find("SMPTE") != std::string::npos &&
                  tb.find("25") != std::string::npos &&
                  tb.find("500") != std::string::npos,
              "时间基准说明可读，实际: " + tb);
        check(timeBaseLabel(MidiData{}).empty(), "普通 PPQ 文件不输出时间基准说明");

        // 划小节：16 拍按 4/4 应是 4 小节，而不是全部挤进 1 小节
        const std::string jp = formatJianpu(md, estimateKey(md));
        size_t bars = 0;
        for (char c : jp) if (c == '|') bars++;
        check(bars == 4, "16 拍划成 4 小节，实际小节线: " + std::to_string(bars));

        // 曲首两条 set_tempo：60 先写、120 后写。SMPTE 折算必须与
        // TempoTimeline / tempoMarksOf 同口径取后写覆盖；旧版取了先写的
        // 60，division 折成 1000，500 tick 的一拍被印成八分音符。
        {
            SmfTrack c2, v2;
            c2.at(0, ev({0xFF, 0x51, 0x03, 0x0F, 0x42, 0x40}));   // 60BPM 先写
            c2.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
            v2.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));   // 120BPM 后写
            for (int i = 0; i < 4; i++) {
                v2.at(i * 500, ev({0x90, 60 + i, 96}));
                v2.at(i * 500 + 500, ev({0x80, 60 + i, 0}));
            }
            auto b2 = buildSmf(2, kSmpteDiv, {c2, v2});
            MidiData m2;
            check(loadMidiFromMemory(b2.data(), b2.size(), m2), "解析 SMPTE 同拍重复速度");
            check(m2.division == 500,
                  "后写 120BPM 折出 500 tick/拍，实际: " + std::to_string(m2.division));
            check(m2.tempoChanges.size() == 1 &&
                      std::lround(m2.tempoChanges[0].bpm) == 120,
                  "SMPTE 保留后写的 120BPM 单点");
            const auto marks2 = tempoMarksOf(m2);
            check(marks2.size() == 1 && marks2[0].bpm == 120,
                  "谱头折叠速度也取后写的 120BPM");
            const TempoTimeline tl2(m2);
            check(tl2.secondsToTick(0.5) == 500 && tl2.secondsToTick(1.0) == 1000,
                  "半秒反解成 500 tick（旧口径要一秒才到 500）");
            const auto lines2 = parseLrcText(
                "[00:00.00]一\n[00:00.50]二\n[00:01.00]三\n[00:01.50]四\n", m2);
            check(lines2.size() == 4 && lines2[0].startTick == 0 &&
                      lines2[1].startTick == 500 && lines2[2].startTick == 1000 &&
                      lines2[3].startTick == 1500,
                  "每行歌词落在对应音头（半秒一拍 = 500 tick）");
            const std::string mx2 = renderMusicXml(m2, estimateKey(m2));
            check(mx2.find("<divisions>500</divisions>") != std::string::npos &&
                      mx2.find("<sound tempo=\"120\"/>") != std::string::npos,
                  "MusicXML 的 divisions 与 sound tempo 都是后写口径");
            check(occurrences(mx2, "<type>quarter</type>") == 4 &&
                      occurrences(mx2, "<type>half</type>") == 0 &&
                      occurrences(mx2, "<type>eighth</type>") == 0,
                  "四个 500 tick 的音都是四分音符（旧版印成八分）");
            check(tl2.changeCount() == 0 && tempoChangeCount(m2) == 0,
                  "归一后没有多余的变速点");
        }
    }

    // ---- 文件头 MThd：format 2 是多个独立序列 ----
    {
        std::cout << "\n测试文件头 MThd：format 2 独立序列\n";
        SmfTrack songA, songB;
        for (int i = 0; i < 16; i++) {
            songA.at(i * 480, ev({0x90, 60 + i, 96}));
            songA.at(i * 480 + 480, ev({0x80, 60 + i, 0}));
        }
        for (int i = 0; i < 8; i++) {
            songB.at(i * 480, ev({0x90, 72 - i, 96}));
            songB.at(i * 480 + 480, ev({0x80, 72 - i, 0}));
        }
        auto bytes = buildSmfFmt(2, 2, 480, {songA, songB});

        MidiData md;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), md), "解析 format 2 文件");
        check(md.format == 2, "记下 format=2");
        check(md.format2SequenceCount == 2,
              "统计到 2 段独立序列，实际: " + std::to_string(md.format2SequenceCount));
        check(md.format2UsedTrack == 0, "默认取文件顺序的第 0 轨");
        check(md.notes.size() == 16,
              "只保留第 0 轨的 16 个音符，实际: " + std::to_string(md.notes.size()));
        bool allTrack0 = true;
        for (const auto& n : md.notes) if (n.track != 0) allTrack0 = false;
        check(allTrack0, "残留音符全部来自第 0 轨（另一段没混进来）");

        const std::string fl = formatLabel(md);
        check(fl.find("format 2") != std::string::npos &&
                  fl.find("2 段") != std::string::npos,
              "format 2 说明可读，实际: " + fl);

        // --track 要自己挑段落时，解析层不能提前丢数据
        MidiData all;
        loadMidiFromMemory(bytes.data(), bytes.size(), all, true);
        check(all.notes.size() == 24,
              "keepAllFormat2 时保留全部 24 个音符，实际: " +
                  std::to_string(all.notes.size()));

        // v1.297.0：选到空轨时的「旋律在哪条轨」提示必须按全曲口径算。
        // 三段 format 2：轨 0 全空、轨 1 三音、轨 2 八音。WASM 的空轨提示
        // 曾用 keepAllFormat2=false 重读全曲，normalizeFormat2 只留第一段
        // （轨 1），把「旋律在轨 2（8 音）」说成「轨 1（3 音）」；CLI 走
        // true，与 --list-tracks 一致。这里把两种口径的差别钉住。
        SmfTrack empty0, seg1, seg2;
        for (int i = 0; i < 3; i++) {
            seg1.at(i * 480, ev({0x90, 60 + i, 90}));
            seg1.at(i * 480 + 240, ev({0x80, 60 + i, 0}));
        }
        for (int i = 0; i < 8; i++) {
            seg2.at(i * 480, ev({0x90, 60 + i, 90}));
            seg2.at(i * 480 + 240, ev({0x80, 60 + i, 0}));
        }
        auto f2e = buildSmfFmt(2, 3, 480, {empty0, seg1, seg2});
        MidiData f2All, f2First;
        loadMidiFromMemory(f2e.data(), f2e.size(), f2All, true);
        loadMidiFromMemory(f2e.data(), f2e.size(), f2First, false);
        const std::string ehAll = emptyTrackHint(f2All, 0);
        const std::string ehFirst = emptyTrackHint(f2First, 0);
        check(ehAll.find("旋律在轨 2（8 音）") != std::string::npos,
              "全曲口径的空轨提示指出音符最多的轨 2，实际: " + ehAll);
        check(ehFirst.find("旋律在轨 1（3 音）") != std::string::npos &&
                  ehFirst.find("轨 2") == std::string::npos,
              "只留首段的口径把旋律错指到轨 1（修复前 WASM 的行为），实际: " + ehFirst);

        // format 1 的多轨是同一首的各声部，一条都不能丢
        SmfTrack v, p;
        v.at(0, ev({0x90, 60, 90}));
        v.at(480, ev({0x80, 60, 0}));
        p.at(0, ev({0x90, 48, 90}));
        p.at(480, ev({0x80, 48, 0}));
        auto f1 = buildSmf(2, 480, {v, p});
        MidiData m1;
        loadMidiFromMemory(f1.data(), f1.size(), m1);
        check(m1.notes.size() == 2, "format 1 的两个声部都保留");
        check(formatLabel(m1).empty(), "format 1 不输出独立序列说明");
    }

    // ---- 事件流对齐：0xA0 复音触后是 3 字节事件 ----
    {
        std::cout << "\n测试事件流对齐：0xA0 复音触后\n";
        // 复音触后（状态 + 音高 + 压力）。旧实现落到兜底分支只跳 1 字节，
        // 每遇到一个就与事件流错位，一条 16 个音的轨最后连一个音都提不出来。
        const int mel[16] = {60, 62, 64, 65, 67, 69, 71, 72,
                             72, 71, 69, 67, 65, 64, 62, 60};
        SmfTrack cond, voc;
        cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
        cond.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        for (int i = 0; i < 16; i++) {
            voc.at(i * 480, ev({0x90, mel[i], 96}));
            voc.at(i * 480 + 240, ev({0xA0, mel[i], 0x50}));   // 3 字节
            voc.at(i * 480 + 480, ev({0x80, mel[i], 0x40}));
        }
        auto pat = buildSmf(2, 480, {cond, voc});
        MidiData mp;
        check(loadMidiFromMemory(pat.data(), pat.size(), mp), "含复音触后的文件解析成功");
        check(mp.notes.size() == 16,
              "16 个音符一个不少，实际: " + std::to_string(mp.notes.size()));
        bool durOk = true;
        for (const auto& n : mp.notes) if (n.durationTicks != 480) durOk = false;
        check(durOk, "触后事件没有吃掉时值（每个音仍是 1 拍）");

        const std::string jp = formatJianpu(mp, estimateKey(mp));
        size_t bars = 0;
        for (char c : jp) if (c == '|') bars++;
        check(bars == 4, "16 拍仍划成 4 小节，实际小节线: " + std::to_string(bars));

        // 通道触后 0xD0 只有 1 个数据字节，别和 0xA0 一起写错
        SmfTrack at;
        at.at(0, ev({0x90, 60, 96}));
        at.at(240, ev({0xD0, 0x40}));
        at.at(480, ev({0x80, 60, 0x40}));
        auto p2 = buildSmf(1, 480, {at});
        MidiData m2;
        loadMidiFromMemory(p2.data(), p2.size(), m2);
        check(m2.notes.size() == 1 && m2.notes[0].durationTicks == 480,
              "0xD0 通道触后按 1 字节跳过，时值不受影响");
    }

    // ---- 音符配对：同音重触发与轨尾悬挂音 ----
    {
        std::cout << "\n测试音符配对：重触发 / 悬挂音\n";
        const int mel[16] = {60, 62, 64, 65, 67, 69, 71, 72,
                             72, 71, 69, 67, 65, 64, 62, 60};
        // 同一个键还没抬手就又按下：旧实现覆盖 active 表项，前一个音凭空消失
        SmfTrack voc;
        voc.at(0, ev({0x90, 60, 96}));
        voc.at(480, ev({0x90, 60, 64}));     // 重触发，前一个音没有 note-off
        voc.at(960, ev({0x80, 60, 0x40}));
        for (int i = 0; i < 14; i++) {
            voc.at((i + 2) * 480, ev({0x90, 60 + i, 96}));
            voc.at((i + 3) * 480, ev({0x80, 60 + i, 0x40}));
        }
        auto r1 = buildSmf(1, 480, {voc});
        MidiData mr;
        loadMidiFromMemory(r1.data(), r1.size(), mr);
        check(mr.notes.size() == 16,
              "重触发不吞音，16 个音符都在，实际: " + std::to_string(mr.notes.size()));
        long firstDur = -1, secondStart = -1;
        int secondVel = -1;
        for (const auto& n : mr.notes) {
            if (n.pitch != 60) continue;
            if (n.startTicks == 0) firstDur = n.durationTicks;
            if (n.startTicks == 480) { secondStart = n.startTicks; secondVel = n.velocity; }
        }
        check(firstDur == 480, "前一个音在重触发点收尾（1 拍），实际: " +
                                   std::to_string(firstDur));
        check(secondStart == 480 && secondVel == 64,
              "后一个音从重触发点起算，力度用新值，实际力度: " +
                  std::to_string(secondVel));

        // 同一 tick 重复按下：前一个音长 0，应直接换掉而不是留下零长音符
        SmfTrack same;
        same.at(0, ev({0x90, 62, 96}));
        same.at(0, ev({0x90, 62, 80}));
        same.at(480, ev({0x80, 62, 0x40}));
        auto r2 = buildSmf(1, 480, {same});
        MidiData ms;
        loadMidiFromMemory(r2.data(), r2.size(), ms);
        check(ms.notes.size() == 1 && ms.notes[0].durationTicks == 480,
              "同一 tick 重复按下只留一个音（不产生零长音符）");

        // 轨结束时还按着没抬手：旧实现整条丢掉，还会把调性带偏
        SmfTrack dang;
        for (int i = 0; i < 15; i++) {
            dang.at(i * 480, ev({0x90, mel[i], 96}));
            dang.at((i + 1) * 480, ev({0x80, mel[i], 0x40}));
        }
        dang.at(15 * 480, ev({0x90, mel[15], 96}));       // 只按不抬
        dang.at(16 * 480, ev({0xFF, 0x01, 0x03, 0x65, 0x6E, 0x64}));   // "end"
        auto r3 = buildSmf(1, 480, {dang});
        MidiData mg;
        loadMidiFromMemory(r3.data(), r3.size(), mg);
        check(mg.notes.size() == 16,
              "轨尾悬挂音补收，16 个音符都在，实际: " + std::to_string(mg.notes.size()));
        long tailDur = -1;
        for (const auto& n : mg.notes) if (n.startTicks == 15 * 480) tailDur = n.durationTicks;
        check(tailDur == 480, "悬挂音收到本轨最后一个事件（1 拍），实际: " +
                                  std::to_string(tailDur));
        check(estimateKey(mg).tonicPitchClass == 0,
              "少一个音也不再把 C 大调带偏，实际主音: " +
                  std::to_string(estimateKey(mg).tonicPitchClass));
    }

    // ---- 多轨歌词：只取音节最多的一条 ----
    {
        std::cout << "\n测试多轨歌词：只取一条\n";
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        NoteEvent n;
        n.track = 1; n.channel = 0; n.durationTicks = 480;
        for (int i = 0; i < 8; i++) {
            n.startTicks = (long)i * 480;
            n.pitch = 60 + i;
            d.notes.push_back(n);
        }
        const char* verse1[10] = {"春","眠","不","觉","晓","处","处","闻","啼","鸟"};
        const char* verse2[10] = {"夜","来","风","雨","声","花","落","知","多","少"};
        for (int i = 0; i < 10; i++) {
            d.midiLyrics.push_back({(long)i * 480, verse1[i], 1});
            // 第二段词错开半拍：直接按 tick 合并会得到「春夜来风雨声花落」
            d.midiLyrics.push_back({(long)i * 480 + 240, verse2[i], 2});
        }
        const LyricTrackPick pv = pickMidiLyricTrack(d);
        check(pv.track == 1 && pv.syllables == 10 &&
                  pv.droppedTracks == 1 && pv.droppedSyllables == 10,
              "取第 1 轨的 10 个音节、忽略第 2 轨的 10 个，实际: 轨 " +
                  std::to_string(pv.track) + " / " +
                  std::to_string(pv.syllables) + " / " +
                  std::to_string(pv.droppedSyllables));
        std::string joined;
        for (const auto& sy : normalizeMidiLyrics(d)) joined += sy.text;
        check(joined == "春眠不觉晓处处闻啼鸟",
              "歌词不再两段交错，实际: " + joined);
        // 歌词轨要有音符、且文件里不止一条有声轨才可信（format 0 的轨号没意义）
        MidiData dTwo = d;
        NoteEvent acc;
        acc.track = 2; acc.channel = 1; acc.durationTicks = 1920;
        acc.startTicks = 0;
        acc.pitch = 48;
        dTwo.notes.push_back(acc);
        check(midiLyricTrack(dTwo) == 1, "采信的歌词轨参与旋律轨判定");
        check(midiLyricTrack(d) == -1, "只有一条有声轨时仍不采信歌词轨号");

        // 伴奏轨拿 0x05 存和弦名时，音节更少的那条被丢掉
        MidiData c2 = d;
        c2.midiLyrics.clear();
        for (int i = 0; i < 10; i++)
            c2.midiLyrics.push_back({(long)i * 480, verse1[i], 1});
        for (int bar = 0; bar < 2; bar++)
            c2.midiLyrics.push_back({(long)bar * 1920, "C", 2});
        check(pickMidiLyricTrack(c2).track == 1, "和弦名轨（音节少）被忽略");
        check(pickMidiLyricTrack(MidiData{}).track == -1, "没有歌词事件时取轨结果为 -1");
    }

    // ---- 控制器语义：CC64 延音踏板补时值 ----
    {
        std::cout << "\n测试控制器语义：CC64 延音踏板\n";
        // 钢琴导出里最常见的写法：琴键只按 1/4 拍，真正的音响长度由踏板决定。
        // 旧实现只看 note-off，得到「1= 3= 5= 0 - - -」三个十六分音符加长休止。
        SmfTrack cond, piano;
        cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
        cond.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        piano.at(0, ev({0xB0, 0x40, 127}));          // CC64 踩下
        piano.at(8 * 480, ev({0xB0, 0x40, 0}));      // 第 8 拍抬起
        for (int bar = 0; bar < 2; bar++) {
            for (int pitch : {60, 64, 67}) {
                piano.at(bar * 4 * 480, ev({0x90, pitch, 96}));
                piano.at(bar * 4 * 480 + 120, ev({0x80, pitch, 0x40}));
            }
        }
        auto bytes = buildSmf(2, 480, {cond, piano});
        MidiData md;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), md), "踏板文件解析成功");
        check(md.notes.size() == 6, "6 个和弦音都在，实际: " + std::to_string(md.notes.size()));
        check(md.pedalEvents == 2 && md.pedalExtendedNotes == 6,
              "记下 2 个踏板事件 / 补长 6 个音，实际: " +
                  std::to_string(md.pedalEvents) + " / " +
                  std::to_string(md.pedalExtendedNotes));
        bool allFourBeats = true, rawKept = true;
        for (const auto& n : md.notes) {
            // 第一小节被同键重按截在 1920，第二小节补到踏板抬起的 3840，
            // 两个小节都是「每音 4 拍」。
            if (n.durationTicks != 1920) allFourBeats = false;
            if (n.rawDurationTicks != 120) rawKept = false;
        }
        check(allFourBeats, "每个音补成 4 拍（1920 tick）");
        check(rawKept, "rawDurationTicks 仍是按键的 1/4 拍，不污染断奏判据");
        const std::string cl = controllerLabel(md);
        check(cl.find("延音踏板：补长 6 个音") != std::string::npos,
              "控制器提示可读，实际: " + cl);
        const std::string jp = formatJianpu(md, estimateKey(md));
        size_t bars = 0;
        for (char c : jp) if (c == '|') bars++;
        check(bars == 2, "仍是 2 小节，实际小节线: " + std::to_string(bars));

        // 同 tick 的 127→0 是「重新踩踏板」，零长区间不能凭空补时值
        SmfTrack same;
        same.at(0, ev({0xB0, 0x40, 127}));
        same.at(0, ev({0xB0, 0x40, 0}));
        same.at(0, ev({0x90, 60, 96}));
        same.at(120, ev({0x80, 60, 0x40}));
        auto bs = buildSmf(1, 480, {same});
        MidiData ms;
        loadMidiFromMemory(bs.data(), bs.size(), ms);
        check(ms.notes.size() == 1 && ms.notes[0].durationTicks == 120,
              "同 tick 踩放不产生零长踏板区间，时值仍是 1/4 拍");

        // 踏板事件写在 conductor 轨（另一条轨）上也要认
        SmfTrack cond2, voc;
        cond2.at(0, ev({0xB0, 0x40, 127}));
        cond2.at(4 * 480, ev({0xB0, 0x40, 0}));
        voc.at(0, ev({0x90, 60, 96}));
        voc.at(120, ev({0x80, 60, 0x40}));
        auto bo = buildSmf(2, 480, {cond2, voc});
        MidiData mo;
        loadMidiFromMemory(bo.data(), bo.size(), mo);
        check(mo.notes.size() == 1 && mo.notes[0].durationTicks == 1920,
              "踏板写在别的轨上也能补时值（按 tick 而非按轨顺序）");
    }

    // ---- 控制器语义：CC121 Reset All Controllers 释放三种踏板（v1.131.0）----
    {
        std::cout << "\n测试控制器语义：CC121 复位踏板\n";
        // 踩下延音踏板 -> 音 A 抬键 -> CC121 应释放踏板 -> 尾部音 B 撑住 maxTick。
        // 修复前 CC121 被跳过，A 一路延到曲尾（maxTick）；修复后与标准 CC64=0
        // 一样在 CC121 的 tick 1200 收束（时长 1200 tick）。
        auto buildRelease = [](bool useCc121) {
            SmfTrack t;
            t.at(0, ev({0xB0, 0x40, 127}));       // 延音踏板踩下
            t.at(0, ev({0x90, 60, 96}));          // 音 A 起
            t.at(240, ev({0x80, 60, 0x40}));      // 音 A 抬键（踏板仍踩着）
            if (useCc121) t.at(1200, ev({0xB0, 0x79, 0}));   // CC121 复位
            else          t.at(1200, ev({0xB0, 0x40, 0}));   // 标准 CC64=0
            t.at(1440, ev({0x90, 62, 96}));       // 音 B 起（撑 maxTick）
            t.at(1680, ev({0x80, 62, 0x40}));     // 音 B 抬键
            auto bytes = buildSmf(1, 480, {t});
            MidiData d;
            loadMidiFromMemory(bytes.data(), bytes.size(), d);
            return d;
        };
        MidiData d121 = buildRelease(true);
        MidiData d64 = buildRelease(false);
        check(d121.notes.size() == 2 && d64.notes.size() == 2,
              "两种释放方式都解析出 2 个音");
        check(d121.notes[0].durationTicks == 1200 &&
              d121.notes[0].durationTicks == d64.notes[0].durationTicks,
              "CC121 释放的音符在正确 tick 收束（1200），与 CC64=0 一致，实际: " +
                  std::to_string(d121.notes[0].durationTicks));
        check(d121.pedalEvents == 2 && d121.pedalExtendedNotes == 1,
              "CC121 注入抬起后记下 2 个踏板事件 / 补长 1 个音，实际: " +
                  std::to_string(d121.pedalEvents) + " / " +
                  std::to_string(d121.pedalExtendedNotes));
        check(controllerLabel(d121).find("延音踏板：补长 1 个音") != std::string::npos,
              "CC121 释放的控制器提示与标准 CC64=0 同口径");

        // 通道隔离：通道 0 踩踏板不释放、通道 1 用 CC121 释放，
        // 只有通道 1 的音被收束，通道 0 仍延到曲尾。
        SmfTrack two;
        two.at(0, ev({0xB0, 0x40, 127}));       // 通道 0 踩
        two.at(0, ev({0x90, 60, 96}));          // 通道 0 音 A
        two.at(240, ev({0x80, 60, 0x40}));
        two.at(480, ev({0xB1, 0x40, 127}));     // 通道 1 踩
        two.at(480, ev({0x91, 62, 96}));        // 通道 1 音 B
        two.at(720, ev({0x81, 62, 0x40}));
        two.at(1200, ev({0xB1, 0x79, 0}));      // 只复位通道 1
        two.at(1440, ev({0x90, 64, 96}));       // 通道 0 尾部音撑 maxTick
        two.at(1680, ev({0x80, 64, 0x40}));
        auto b2 = buildSmf(1, 480, {two});
        MidiData d2;
        loadMidiFromMemory(b2.data(), b2.size(), d2);
        bool ch0Long = false, ch1Short = false;
        for (const auto& n : d2.notes) {
            if (n.pitch == 60 && n.durationTicks > 1000) ch0Long = true;
            if (n.pitch == 62 && n.durationTicks == 720) ch1Short = true;
        }
        check(ch0Long && ch1Short,
              "CC121 只释放本通道踏板，未踩 CC121 的通道音符仍延长");
    }

    // ---- 控制器语义：踏板按通道隔离 ----
    {
        std::cout << "\n测试控制器语义：踏板按通道隔离\n";
        SmfTrack cond, piano, bass;
        cond.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        piano.at(0, ev({0xB0, 0x40, 127}));            // 只有通道 0 踩
        piano.at(4 * 480, ev({0xB0, 0x40, 0}));
        piano.at(0, ev({0x90, 60, 96}));
        piano.at(120, ev({0x80, 60, 0x40}));
        piano.at(4 * 480, ev({0x90, 64, 96}));         // 抬踏板之后才松键
        piano.at(4 * 480 + 120, ev({0x80, 64, 0x40}));
        bass.at(2 * 480, ev({0x91, 48, 96}));          // 通道 1 全程没踩
        bass.at(2 * 480 + 120, ev({0x81, 48, 0x40}));
        bass.at(6 * 480, ev({0x91, 55, 96}));
        bass.at(6 * 480 + 120, ev({0x81, 55, 0x40}));
        auto bytes = buildSmf(3, 480, {cond, piano, bass});
        MidiData md;
        loadMidiFromMemory(bytes.data(), bytes.size(), md);
        check(md.notes.size() == 4, "4 个音符都在");
        check(md.pedalExtendedNotes == 1,
              "只补长 1 个音，实际: " + std::to_string(md.pedalExtendedNotes));
        std::vector<long> durs;
        for (const auto& n : md.notes) durs.push_back(n.durationTicks);
        std::sort(durs.begin(), durs.end());
        check(durs == std::vector<long>({120, 120, 120, 1920}),
              "时值为 1920 / 120 / 120 / 120（通道 1 与抬踏板后都不补）");
    }

    // ---- 控制器语义：CC64 踏板迟滞（hysteresis）----
    {
        std::cout << "\n测试控制器语义：CC64 踏板迟滞\n";
        // 真实连续踏板包络常在 33..63 之间停留（半踩 / 释放途中）。
        // 旧实现用二值 value>=64 判定：一旦落到 63 以下就当抬起，
        // 导致 127→50→0 这种平滑释放在 50 处提前断开，音只延到 50 那一拍。
        // 迟滞：踩下判 >=64，抬起判 <=32，中间 33..63 保持前态。
        SmfTrack cond, piano;
        cond.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        piano.at(0, ev({0xB0, 0x40, 127}));   // 踩下
        piano.at(480, ev({0xB0, 0x40, 50}));  // 死区：保持踩下
        piano.at(960, ev({0xB0, 0x40, 0}));   // 真正释放
        piano.at(0, ev({0x90, 60, 96}));
        piano.at(120, ev({0x80, 60, 0x40}));  // 键盘只按 1/4 拍
        auto bytes = buildSmf(2, 480, {cond, piano});
        MidiData md;
        loadMidiFromMemory(bytes.data(), bytes.size(), md);
        check(md.notes.size() == 1, "1 个音符在，实际: " + std::to_string(md.notes.size()));
        check(md.pedalEvents == 3, "记下 3 个踏板事件，实际: " + std::to_string(md.pedalEvents));
        check(md.pedalExtendedNotes == 1, "补长 1 个音，实际: " + std::to_string(md.pedalExtendedNotes));
        check(md.notes[0].durationTicks == 960,
              "死区不中断：音延到真正释放点 960，实际: " + std::to_string(md.notes[0].durationTicks));
        check(md.notes[0].rawDurationTicks == 120, "rawDurationTicks 仍是按键 1/4 拍");

        // 死区下方（value<=32）仍是真正的释放：127→20→0 在 20 处断开
        SmfTrack cond2, piano2;
        cond2.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        piano2.at(0, ev({0xB0, 0x40, 127}));
        piano2.at(480, ev({0xB0, 0x40, 20}));
        piano2.at(960, ev({0xB0, 0x40, 0}));
        piano2.at(0, ev({0x90, 60, 96}));
        piano2.at(120, ev({0x80, 60, 0x40}));
        auto b2 = buildSmf(2, 480, {cond2, piano2});
        MidiData m2;
        loadMidiFromMemory(b2.data(), b2.size(), m2);
        check(m2.notes[0].durationTicks == 480,
              "value=20 是真正释放（<=32），音延到 480，实际: " + std::to_string(m2.notes[0].durationTicks));

        // 纯 0/127 文件行为不变（零回归）：与旧二值判定完全一致
        SmfTrack cond3, piano3;
        cond3.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
        piano3.at(0, ev({0xB0, 0x40, 127}));
        piano3.at(480, ev({0xB0, 0x40, 0}));
        piano3.at(0, ev({0x90, 60, 96}));
        piano3.at(120, ev({0x80, 60, 0x40}));
        auto b3 = buildSmf(2, 480, {cond3, piano3});
        MidiData m3;
        loadMidiFromMemory(b3.data(), b3.size(), m3);
        check(m3.notes[0].durationTicks == 480,
              "纯 0/127 行为不变，时值仍是 480，实际: " + std::to_string(m3.notes[0].durationTicks));
    }

    // ---- 控制器语义：CC120 / CC123 强制清音 ----
    {
        std::cout << "\n测试控制器语义：All Notes Off\n";
        SmfTrack piano;
        piano.at(0, ev({0x90, 60, 96}));               // 只按不抬
        piano.at(480, ev({0xB0, 0x7B, 0}));           // CC123 All Notes Off
        for (int i = 0; i < 6; i++) {
            piano.at((i + 2) * 480, ev({0x90, 62 + i, 96}));
            piano.at((i + 3) * 480, ev({0x80, 62 + i, 0x40}));
        }
        auto bytes = buildSmf(1, 480, {piano});
        MidiData md;
        loadMidiFromMemory(bytes.data(), bytes.size(), md);
        check(md.notes.size() == 7, "7 个音符都在，实际: " + std::to_string(md.notes.size()));
        check(md.allNotesOffEvents == 1 && md.allNotesOffTrimmed == 1,
              "记下 1 个清音事件 / 截尾 1 个音");
        long firstDur = -1, firstRaw = -1;
        for (const auto& n : md.notes)
            if (n.startTicks == 0) { firstDur = n.durationTicks; firstRaw = n.rawDurationTicks; }
        check(firstDur == 480, "悬挂音截到 CC123 所在 tick（1 拍），实际: " +
                                   std::to_string(firstDur));
        check(firstRaw == 480, "原始时值同步截短，不会被判成断奏，实际: " +
                                   std::to_string(firstRaw));
        check(controllerLabel(md).find("强制清音：截尾 1 个音") != std::string::npos,
              "控制器提示可读，实际: " + controllerLabel(md));

        // CC120 All Sound Off 同样算清音
        SmfTrack t120;
        t120.at(0, ev({0x90, 60, 96}));
        t120.at(240, ev({0xB0, 0x78, 0}));
        t120.at(480, ev({0x90, 62, 96}));
        t120.at(960, ev({0x80, 62, 0x40}));
        auto b120 = buildSmf(1, 480, {t120});
        MidiData m120;
        loadMidiFromMemory(b120.data(), b120.size(), m120);
        check(m120.allNotesOffTrimmed == 1 && m120.notes[0].durationTicks == 240,
              "CC120 也按清音处理（半拍收尾）");
    }

    // ---- 控制器语义：CC7 主音量并入力度表 ----
    {
        std::cout << "\n测试控制器语义：CC7 主音量\n";
        SmfTrack strings;
        for (int i = 0; i < 8; i++) {
            strings.at(i * 480, ev({0xB0, 0x07, 20 + i * 14}));
            strings.at(i * 480, ev({0x90, 60 + i, 96}));
            strings.at(i * 480 + 480, ev({0x80, 60 + i, 0x40}));
        }
        auto bytes = buildSmf(1, 480, {strings});
        MidiData md;
        loadMidiFromMemory(bytes.data(), bytes.size(), md);
        check(md.dynamics.size() == 8,
              "8 个 CC7 点并入力度表，实际: " + std::to_string(md.dynamics.size()));
        check(md.cc7Dynamics == 8, "记下补入 8 个力度点");
        check(controllerLabel(md).find("CC7 主音量：补入 8 个力度点") != std::string::npos,
              "控制器提示可读，实际: " + controllerLabel(md));

        // 同 tick 同通道若 CC11 也在，以表情为准，不能凭空多一档
        SmfTrack both;
        for (int i = 0; i < 4; i++) {
            both.at(i * 480, ev({0xB0, 0x07, 20 + i * 20}));
            both.at(i * 480, ev({0xB0, 0x0B, 40 + i * 20}));
            both.at(i * 480, ev({0x90, 60, 96}));
            both.at(i * 480 + 480, ev({0x80, 60, 0x40}));
        }
        auto b2 = buildSmf(1, 480, {both});
        MidiData m2;
        loadMidiFromMemory(b2.data(), b2.size(), m2);
        check(m2.cc7Dynamics == 0 && m2.dynamics.size() == 4,
              "同 tick 的 CC7 让位给 CC11，实际: " +
                  std::to_string(m2.dynamics.size()) + " 点 / 补入 " +
                  std::to_string(m2.cc7Dynamics));
        check(controllerLabel(MidiData{}).empty(), "普通文件不输出控制器提示");
    }

    // ---- RPN 0x0000 弯音范围：每通道、可中途改、可写在别的轨 ----
    {
        std::cout << "\n测试 RPN 弯音范围：通道隔离 / 时间轴 / 跨轨\n";
        auto rpn = [](SmfTrack& t, int ch, long tick, int semis, int cents) {
            t.at(tick, ev({0xB0 | ch, 101, 0}));
            t.at(tick, ev({0xB0 | ch, 100, 0}));
            t.at(tick, ev({0xB0 | ch, 6, semis}));
            if (cents >= 0) t.at(tick, ev({0xB0 | ch, 38, cents}));
            t.at(tick, ev({0xB0 | ch, 101, 127}));   // 退出 RPN 状态
            t.at(tick, ev({0xB0 | ch, 100, 127}));
        };
        auto bend = [](SmfTrack& t, int ch, long tick, int value) {
            t.at(tick, ev({0xE0 | ch, value & 0x7F, (value >> 7) & 0x7F}));
        };
        auto note = [](SmfTrack& t, int ch, long tick) {
            t.at(tick, ev({0x90 | ch, 60, 96}));
            t.at(tick + 480, ev({0x80 | ch, 60, 0x40}));
        };
        auto rangeOf = [](const MidiData& d, int ch, long tick) -> double {
            for (const auto& pb : d.pitchBends)
                if (pb.channel == ch && pb.tick == tick) return pb.range;
            return -1.0;
        };
        auto parse = [](const std::vector<uint8_t>& bytes, MidiData& md) {
            return loadMidiFromMemory(bytes.data(), bytes.size(), md);
        };

        // 1) 通道 0 设 ±12，通道 1 没设——通道 1 必须还是默认 ±2。
        {
            SmfTrack t;
            rpn(t, 0, 0, 12, -1);
            note(t, 0, 0);
            note(t, 1, 960);
            bend(t, 0, 0, 16383);
            bend(t, 1, 960, 16383);
            auto bytes = buildSmf(1, 480, {t});
            MidiData md;
            check(parse(bytes, md), "弯音范围文件解析成功");
            check(md.bendRanges.size() == 1 && md.bendRanges[0].channel == 0 &&
                  std::abs(md.bendRanges[0].semitones - 12.0) < 1e-9,
                  "只记下通道 0 的一处 ±12 设定");
            check(md.bendRangeEvents == 1 && md.bendRangeChannels == 1,
                  "统计 1 处设定 / 1 条通道，实际 " +
                      std::to_string(md.bendRangeEvents) + " / " +
                      std::to_string(md.bendRangeChannels));
            check(std::abs(rangeOf(md, 0, 0) - 12.0) < 1e-9,
                  "通道 0 的弯音用 ±12");
            check(std::abs(rangeOf(md, 1, 960) - 2.0) < 1e-9,
                  "通道 1 没设 RPN，仍是默认 ±2（旧实现会被 ±12 污染）");
            const std::string br = bendRangeLabel(md);
            check(br.find("±12") != std::string::npos &&
                  br.find("按通道与时间生效") != std::string::npos,
                  "弯音范围提示可读，实际: " + br);
            check(bendRangeLabel(MidiData{}).empty(), "普通文件不输出弯音范围提示");
        }

        // 2) 同一通道中途把 ±12 改回 ±2，前面的音不能被倒灌。
        {
            SmfTrack t;
            rpn(t, 0, 0, 12, -1);
            note(t, 0, 0);
            bend(t, 0, 0, 16383);
            rpn(t, 0, 960, 2, -1);
            note(t, 0, 960);
            bend(t, 0, 960, 16383);
            auto bytes = buildSmf(1, 480, {t});
            MidiData md;
            parse(bytes, md);
            check(md.bendRanges.size() == 2, "记下两处范围变更");
            check(std::abs(rangeOf(md, 0, 0) - 12.0) < 1e-9 &&
                  std::abs(rangeOf(md, 0, 960) - 2.0) < 1e-9,
                  "中途改范围不倒灌到它之前的弯音");
            const std::string br = bendRangeLabel(md);
            check(br.find("±2") != std::string::npos &&
                  br.find("±12") != std::string::npos,
                  "两种范围都列进提示，实际: " + br);
        }

        // 3) RPN 写在文件顺序靠后的 setup 轨上，弯音在最前面的旋律轨里。
        {
            SmfTrack music, setup;
            note(music, 0, 0);
            bend(music, 0, 0, 16383);
            rpn(setup, 0, 0, 12, -1);
            auto bytes = buildSmf(2, 480, {music, setup});
            MidiData md;
            parse(bytes, md);
            check(md.bendRanges.size() == 1 &&
                  std::abs(rangeOf(md, 0, 0) - 12.0) < 1e-9,
                  "RPN 在别的轨也照样生效（解析顺序不决定时间顺序）");
        }

        // 4) RPN 状态按通道隔离：ch0 选中 RPN 后，ch1 的裸 CC6 不能算设定。
        {
            SmfTrack t;
            t.at(0, ev({0xB0, 101, 0}));
            t.at(0, ev({0xB0, 100, 0}));
            t.at(0, ev({0xB1, 6, 7}));
            t.at(0, ev({0xB0, 6, 12}));
            bend(t, 0, 0, 16383);
            bend(t, 1, 0, 16383);
            auto bytes = buildSmf(1, 480, {t});
            MidiData md;
            parse(bytes, md);
            check(md.bendRanges.size() == 1 && md.bendRanges[0].channel == 0,
                  "没选过 RPN 的通道不产生设定");
            check(std::abs(rangeOf(md, 1, 0) - 2.0) < 1e-9,
                  "通道 1 不被通道 0 的 RPN 状态串味");
        }

        // 5) CC38 音分微调；同 tick 后写覆盖先写；非法值落回默认。
        {
            SmfTrack cents;
            rpn(cents, 0, 0, 12, 50);
            bend(cents, 0, 0, 16383);
            auto b1 = buildSmf(1, 480, {cents});
            MidiData m1;
            parse(b1, m1);
            check(m1.bendRanges.size() == 1 &&
                  std::abs(m1.bendRanges[0].semitones - 12.5) < 1e-9 &&
                  std::abs(rangeOf(m1, 0, 0) - 12.5) < 1e-9,
                  "CC38 把范围精修到 12.5 半音");

            SmfTrack twice;
            rpn(twice, 0, 0, 12, -1);
            rpn(twice, 0, 0, 3, -1);
            bend(twice, 0, 0, 16383);
            auto b2 = buildSmf(1, 480, {twice});
            MidiData m2;
            parse(b2, m2);
            check(std::abs(rangeOf(m2, 0, 0) - 3.0) < 1e-9,
                  "同 tick 多次设定以后写的为准");

            SmfTrack bad;
            rpn(bad, 0, 0, 0, -1);
            bend(bad, 0, 0, 16383);
            auto b3 = buildSmf(1, 480, {bad});
            MidiData m3;
            parse(b3, m3);
            check(std::abs(rangeOf(m3, 0, 0) - 2.0) < 1e-9,
                  "范围 0 这种坏数据落回默认 ±2");
        }

        // 6) v1.180.0: RP-015 要求 CC121 把 RPN 选择器置空（127/127），
        // 已存参数值不变。旧实现只清踏板，选择器还停在 0/0，其后孤立 CC6
        // 被当成弯音灵敏度（±2 变 ±12），满弯音的音符被移高一个八度。
        {
            auto cc6After = [&](bool explicitNull) {
                SmfTrack t;
                t.at(0, ev({0xB0, 101, 0}));   // 选中 RPN 0
                t.at(0, ev({0xB0, 100, 0}));
                t.at(0, ev({0xB0, 121, 0}));   // CC121 复位（清选择器）
                if (explicitNull) {
                    t.at(0, ev({0xB0, 101, 127}));
                    t.at(0, ev({0xB0, 100, 127}));
                }
                t.at(0, ev({0xB0, 6, 12}));    // 孤立 CC6：选择器已空，应忽略
                bend(t, 0, 0, 16383);
                note(t, 0, 0);
                MidiData md;
                parse(buildSmf(1, 480, {t}), md);
                return md;
            };
            const MidiData byCc121 = cc6After(false);
            const MidiData explicitMd = cc6After(true);
            check(byCc121.bendRanges.empty(),
                  "CC121 后孤立 CC6 不再产生弯音范围设定，实际 " +
                      std::to_string(byCc121.bendRanges.size()) + " 处");
            check(std::abs(rangeOf(byCc121, 0, 0) - 2.0) < 1e-9,
                  "CC121 后弯音仍用默认 ±2，实际 " +
                      std::to_string(rangeOf(byCc121, 0, 0)));
            check(explicitMd.bendRanges.empty() &&
                  std::abs(rangeOf(explicitMd, 0, 0) - 2.0) < 1e-9,
                  "CC121 与显式 127/127 退出 RPN 同口径");

            // 通道隔离：ch0 的 CC121 不能清掉 ch1 的选择器。
            SmfTrack two;
            two.at(0, ev({0xB0, 101, 0}));
            two.at(0, ev({0xB0, 100, 0}));
            two.at(0, ev({0xB1, 101, 0}));
            two.at(0, ev({0xB1, 100, 0}));
            two.at(0, ev({0xB0, 121, 0}));    // 只复位 ch0
            two.at(0, ev({0xB0, 6, 12}));     // ch0 应忽略
            two.at(0, ev({0xB1, 6, 9}));      // ch1 仍选中，应生效
            bend(two, 0, 0, 16383);
            bend(two, 1, 0, 16383);
            MidiData md2;
            parse(buildSmf(1, 480, {two}), md2);
            check(md2.bendRanges.size() == 1 && md2.bendRanges[0].channel == 1 &&
                  std::abs(rangeOf(md2, 0, 0) - 2.0) < 1e-9 &&
                  std::abs(rangeOf(md2, 1, 0) - 9.0) < 1e-9,
                  "CC121 只清本通道 RPN 选择器，别通道不受影响");
        }

        // 7) v1.181.0: CC99/98（NRPN 选择器）与 RPN 共用 CC6/38 数据入口。
        // 选中 NRPN 后 CC6 写的是 NRPN 参数，不能再当成 RPN 0 的弯音范围。
        {
            auto afterNrpn = [&](bool explicitNull, int nrpnCtrl) {
                SmfTrack t;
                t.at(0, ev({0xB0, 101, 0}));   // 选中 RPN 0
                t.at(0, ev({0xB0, 100, 0}));
                t.at(0, ev({0xB0, 6, 2}));     // 弯音范围 ±2
                if (explicitNull) {
                    t.at(0, ev({0xB0, 101, 127}));
                    t.at(0, ev({0xB0, 100, 127}));
                }
                t.at(0, ev({0xB0, (uint8_t)nrpnCtrl, 0}));  // 选 NRPN MSB/LSB
                t.at(0, ev({0xB0, 6, 12}));    // NRPN 的 CC6：不应改弯音范围
                bend(t, 0, 0, 16383);
                note(t, 0, 0);
                MidiData md;
                parse(buildSmf(1, 480, {t}), md);
                return md;
            };
            for (int sel : {99, 98}) {
                const MidiData byNrpn = afterNrpn(false, sel);
                const MidiData explicitMd = afterNrpn(true, sel);
                check(byNrpn.bendRanges.size() == 1 &&
                      std::abs(rangeOf(byNrpn, 0, 0) - 2.0) < 1e-9,
                      "CC" + std::to_string(sel) +
                          " 选中 NRPN 后孤立 CC6 不改变弯音范围，实际 " +
                          std::to_string(byNrpn.bendRanges.size()) + " 处设定");
                check(explicitMd.bendRanges.size() == 1 &&
                      std::abs(rangeOf(explicitMd, 0, 0) - 2.0) < 1e-9,
                      "NRPN 与显式 127/127 退出 RPN 同口径（CC" +
                          std::to_string(sel) + "）");
            }
            // CC38 同理：NRPN 选中后不能精修之前 RPN 0 的范围。
            SmfTrack fine;
            fine.at(0, ev({0xB0, 101, 0}));
            fine.at(0, ev({0xB0, 100, 0}));
            fine.at(0, ev({0xB0, 6, 2}));
            fine.at(0, ev({0xB0, 99, 0}));
            fine.at(0, ev({0xB0, 38, 50}));
            bend(fine, 0, 0, 16383);
            note(fine, 0, 0);
            MidiData md3;
            parse(buildSmf(1, 480, {fine}), md3);
            check(md3.bendRanges.size() == 1 &&
                  std::abs(rangeOf(md3, 0, 0) - 2.0) < 1e-9,
                  "NRPN 选中后 CC38 不精修弯音范围，实际 " +
                      std::to_string(rangeOf(md3, 0, 0)));
            // 通道隔离：ch0 选 NRPN 不影响 ch1 的 RPN 0。
            SmfTrack two;
            two.at(0, ev({0xB0, 101, 0}));
            two.at(0, ev({0xB0, 100, 0}));
            two.at(0, ev({0xB1, 101, 0}));
            two.at(0, ev({0xB1, 100, 0}));
            two.at(0, ev({0xB0, 99, 0}));      // 只让 ch0 进 NRPN
            two.at(0, ev({0xB0, 6, 12}));      // ch0 应忽略
            two.at(0, ev({0xB1, 6, 9}));       // ch1 仍选中，应生效
            bend(two, 0, 0, 16383);
            bend(two, 1, 0, 16383);
            MidiData md4;
            parse(buildSmf(1, 480, {two}), md4);
            check(md4.bendRanges.size() == 1 && md4.bendRanges[0].channel == 1 &&
                  std::abs(rangeOf(md4, 0, 0) - 2.0) < 1e-9 &&
                  std::abs(rangeOf(md4, 1, 0) - 9.0) < 1e-9,
                  "NRPN 只影响本通道 RPN 选择器，别通道不受影响");
        }

        // 8) v1.210.0: 弯音修正后的音高必须折回 MIDI 音域。
        // RPN 弯音范围的规范上限是 48 半音，C8(108)+48=156 既不在 MIDI 的
        // 0~127 里，也不在 MusicXML <octave> 的 0~9 里。旧实现把「原始音高 +
        // 偏移」直接交给三端：文本谱写出 8 个八度点、MusicXML 写出
        // <octave>12</octave>（XSD 判整份文件非法），--verify 自己报红。
        std::cout << "\n测试 弯音修正越出 MIDI 音域按八度折回\n";
        {
            // 折回本身的算术，含边界与 NaN。
            bool f1 = false, f2 = false, f3 = false, f4 = false;
            check(foldBendPitch(108, 48.0, &f1) == 120 && f1,
                  "108 + 48 = 156 折回 120（C9），并记下折回");
            check(foldBendPitch(36, -48.0, &f2) == 0 && f2,
                  "36 - 48 = -12 折回 0，停在 MIDI 下界");
            check(foldBendPitch(60, 1.9, &f3) == 62 && !f3,
                  "正常范围内的修正原样通过，不算折回");
            check(foldBendPitch(60, -0.4, &f4) == 60 && !f4,
                  "偏移不足半音不修正（与旧口径一致）");
            check(foldBendPitch(72, std::nan("")) == 72,
                  "偏移为 NaN 时原样返回（不能写成 0）");

            SmfTrack t;
            rpn(t, 0, 0, 48, -1);                       // 规范上限 ±48
            t.at(0, ev({0x90, 108, 96}));               // C8
            t.at(480, ev({0x80, 108, 0x40}));
            bend(t, 0, 0, 16383);                       // 指到顶 = +48
            const auto bytes = buildSmf(1, 480, {t});
            MidiData md;
            check(parse(bytes, md), "±48 弯音素材解析成功");
            check(md.notes.size() == 1 && md.notes[0].pitch == 108,
                  "解析层不改音高（弯音修正只发生在渲染时）");
            check(std::abs(pitchBendOffset(md, 0, 480, 0) - 48.0) < 0.01,
                  "偏移量算到 +48 半音，实际 " +
                      std::to_string(pitchBendOffset(md, 0, 480, 0)));

            int bendFolded = 0;
            const std::string mx = renderMusicXml(md, estimateKey(md), nullptr,
                                                  nullptr, &bendFolded);
            check(bendFolded == 1, "MusicXML 回报 1 个音被折回，实际 " +
                                       std::to_string(bendFolded));
            check(mx.find("<octave>9</octave>") != std::string::npos,
                  "越界音按八度折回后写成 <octave>9</octave>");
            check(mx.find("<octave>10</octave>") == std::string::npos &&
                  mx.find("<octave>12</octave>") == std::string::npos,
                  "<octave> 不再写出 10 以上（XSD 只允许 0~9）");
            // 兜底那道防线：即使有人绕过 foldBendPitch 把越界音高送进来，
            // xmlOctaveOf 也不许交出非法值。
            check(mx.find("<step>C</step><octave>9</octave>") != std::string::npos,
                  "折回后的 C9 就是谱面写的那个音（音级不变，只丢八度）");

            const std::string txt = formatJianpu(md, estimateKey(md), false);
            check(txt.find("弯音修正后有 1 个音越出 MIDI 音域") != std::string::npos,
                  "文本谱页眉如实报告折回，实际头部: " + txt.substr(0, 200));
            check(txt.find("''''''") == std::string::npos,
                  "文本谱不再出现 6 个以上八度点（旧版写出 8 个）");
            const std::string html = renderHtml(md, estimateKey(md), "t.mid");
            check(html.find("弯音修正后有 1 个音越出 MIDI 音域") != std::string::npos,
                  "HTML 页眉同样报告折回");
        }

        // 9) v1.234.0: 弯音是**电平**不是脉冲。
        //    一条 0xE0 设定的值一直保持到同通道的下一条消息，所以音头之前
        //    设定、之后没再动过的弯音，整颗音都按那个值发声。旧实现只在
        //    「音符区间内」找事件、找不到就返回 0，于是按住不放的弯音在谱面
        //    上等于没发生：`track_rpn_setup.mid` 的 ±12 满弯按到底，4 颗音里
        //    后 3 颗谱面记 62/64/66，而任何播放器都响 74/76/78（整八度）。
        std::cout << "\n测试 按住不放的弯音在谱面上不许当成「没发生」\n";
        {
            // 纯算术：区间内无事件 → 回落到音头之前最后一条事件的值。
            MidiData held;
            held.pitchBends.push_back({0, 16383, 0, 2.0});      // 满弯 +2 按住
            check(std::abs(pitchBendOffset(held, 480, 960, 0) - 1.9998) < 0.01,
                  "音头之前设定的保持值要算进来（旧实现返回 0），实际 " +
                      std::to_string(pitchBendOffset(held, 480, 960, 0)));
            check(std::abs(pitchBendOffset(held, 0, 480, 0) - 1.9998) < 0.01,
                  "事件正好落在音头上仍按均值口径（不是回落）");
            check(pitchBendOffset(held, 480, 960, 1) == 0.0,
                  "别的通道的保持值不串台");
            check(pitchBendOffset(MidiData{}, 0, 480, 0) == 0.0,
                  "没有弯音事件的文件偏移为 0");

            // 保持值后来被覆盖：重置到中心之后就该是 0。
            MidiData reset = held;
            reset.pitchBends.push_back({1000, 8192, 0, 2.0});
            check(pitchBendOffset(reset, 480, 960, 0) > 1.9,
                  "覆盖点之前仍按旧的保持值");
            check(std::abs(pitchBendOffset(reset, 1200, 1680, 0)) < 1e-9,
                  "重置到中心之后偏移为 0（后来的事件覆盖保持值）");

            // 区间内有事件时口径不变：滑音仍取平均，不是取音头那一下。
            MidiData slide;
            slide.pitchBends.push_back({0, 8192, 0, 2.0});
            slide.pitchBends.push_back({100, 12288, 0, 2.0});   // +1
            slide.pitchBends.push_back({200, 16383, 0, 2.0});   // +2
            check(std::abs(pitchBendOffset(slide, 100, 200, 0) - 1.4998) < 0.01,
                  "区间内有两条事件时取平均（+1 与 +2 平均成 +1.5），实际 " +
                      std::to_string(pitchBendOffset(slide, 100, 200, 0)));

            // 端到端：RPN ±12 + 满弯按住，后半段的音必须记成弯后的音高。
            SmfTrack t;
            rpn(t, 0, 0, 12, -1);
            t.at(0, ev({0x90, 60, 96}));
            t.at(440, ev({0x80, 60, 0x40}));
            t.at(480, ev({0x90, 62, 96}));
            t.at(920, ev({0x80, 62, 0x40}));
            t.at(960, ev({0x90, 64, 96}));
            t.at(1400, ev({0x80, 64, 0x40}));
            bend(t, 0, 0, 16383);                       // 满弯 +12，之后不再发
            const auto heldBytes = buildSmf(1, 480, {t});
            MidiData hd;
            check(parse(heldBytes, hd), "±12 满弯按住的素材解析成功");
            check(std::abs(pitchBendOffset(hd, 480, 920, 0) - 11.999) < 0.01,
                  "第二颗音区间内无事件，仍算到 +12 半音，实际 " +
                      std::to_string(pitchBendOffset(hd, 480, 920, 0)));
            const std::string hx = renderMusicXml(hd, estimateKey(hd), nullptr,
                                                  nullptr, nullptr);
            check(hx.find("<step>D</step><octave>5</octave>") != std::string::npos &&
                  hx.find("<step>E</step><octave>5</octave>") != std::string::npos,
                  "MusicXML 把后两颗音记成 D5/E5（旧版记 D4/E4，低一个八度）");
            check(hx.find("<octave>4</octave>") == std::string::npos,
                  "没有一颗音还停在旧八度");
            const std::string ht = formatJianpu(hd, estimateKey(hd), false);
            check(ht.find("4 5 6") != std::string::npos &&
                  ht.find("5,") == std::string::npos,
                  "文本谱三颗音一起抬到 4 5 6（旧版是 4 5, 6,：只有第一颗被修正）");

            // 同一形状换成 ±2 的一档，还能看出第二层的错：旧版把第一颗音也
            // 修成 62、与第二颗同音，于是被「同音合并」压成 2 个音符加一个
            // 休止（`5, - 6,`）；新版三颗音各自成立（`5, 6, 7,`）。
            SmfTrack t2;
            rpn(t2, 0, 0, 2, -1);
            t2.at(0, ev({0x90, 60, 96}));
            t2.at(440, ev({0x80, 60, 0x40}));
            t2.at(480, ev({0x90, 62, 96}));
            t2.at(920, ev({0x80, 62, 0x40}));
            t2.at(960, ev({0x90, 64, 96}));
            t2.at(1400, ev({0x80, 64, 0x40}));
            bend(t2, 0, 0, 16383);
            const auto held2Bytes = buildSmf(1, 480, {t2});
            MidiData h2;
            check(parse(held2Bytes, h2), "±2 满弯按住的素材解析成功");
            check(std::abs(pitchBendOffset(h2, 480, 920, 0) - 1.9998) < 0.01,
                  "±2 那一档的保持值同样是 +2");
            const std::string h2t = formatJianpu(h2, estimateKey(h2), false);
            check(h2.notes.size() == 3 &&
                  h2t.find("5, 6, 7,") != std::string::npos,
                  "三颗音都在、且都比源音高一个全音（旧版 `5, - 6,` 两颗）");
        }

        // 10) v1.235.0: CC121（Reset All Controllers）必须把弯音轮归中。
        // MIDI 1.0 / RP-015：CC121 把 pitch bend 回中，但 RPN 里已存的
        // 参数值（弯音范围）不变。v1.234 让「保持值」生效后，漏掉这条复位
        // 会让 CC121 之后的音继续按满弯记谱，比实际发声高一个八度。
        {
            auto bendShape = [&](bool withCc121) {
                SmfTrack t;
                rpn(t, 0, 0, 12, -1);
                bend(t, 0, 0, 16383);              // 满弯 +12
                t.at(0, ev({0x90, 60, 96}));
                t.at(440, ev({0x80, 60, 0x40}));
                if (withCc121) t.at(479, ev({0xB0, 121, 0}));
                else bend(t, 0, 479, 8192);        // 显式归中，作为同口径参照
                t.at(480, ev({0x90, 62, 96}));
                t.at(920, ev({0x80, 62, 0x40}));
                t.at(960, ev({0x90, 64, 96}));
                t.at(1400, ev({0x80, 64, 0x40}));
                return t;
            };
            MidiData byCc, explicitCenter;
            check(parse(buildSmf(1, 480, {bendShape(true)}), byCc) &&
                  parse(buildSmf(1, 480, {bendShape(false)}), explicitCenter),
                  "CC121 与显式归中两份素材都解析成功");
            bool hasCenter = false;
            for (const auto& rs : byCc.bendResets)
                if (rs.tick == 479 && rs.channel == 0)
                    hasCenter = true;
            check(hasCenter && byCc.pitchBends.size() == 1 &&
                  explicitCenter.pitchBends.size() == 2,
                  "解析层把 CC121 单独记成复位，不混进 0xE0 事件表");
            check(std::abs(pitchBendOffset(byCc, 0, 440, 0) - 11.999) < 0.01,
                  "CC121 之前那颗音仍是 +12 半音");
            check(std::abs(pitchBendOffset(byCc, 480, 920, 0)) < 1e-9 &&
                  std::abs(pitchBendOffset(byCc, 960, 1400, 0)) < 1e-9,
                  "CC121 之后两颗音的弯音偏移归零（旧版仍是 +12）");
            check(std::abs(rangeOf(byCc, 0, 0) - 12.0) < 1e-9,
                  "CC121 不改已存的弯音范围（RPN 参数值保持 ±12）");
            check(byCc.bendRanges.size() == explicitCenter.bendRanges.size(),
                  "CC121 归中不会被误当成新的 RPN 设定或新的弯音位置");
            const auto keyCc = estimateKey(byCc);
            check(formatJianpu(byCc, keyCc, false) ==
                      formatJianpu(explicitCenter, estimateKey(explicitCenter), false),
                  "文本谱：CC121 归中与显式归中逐字节相同");
            check(renderMusicXml(byCc, keyCc, nullptr, nullptr, nullptr) ==
                      renderMusicXml(explicitCenter, estimateKey(explicitCenter),
                                     nullptr, nullptr, nullptr),
                  "MusicXML：CC121 归中与显式归中逐字节相同");
            check(scoreHtmlOnly(renderHtml(byCc, keyCc, "t.mid")) ==
                      scoreHtmlOnly(renderHtml(explicitCenter,
                                               estimateKey(explicitCenter), "t.mid")),
                  "HTML 谱面正文：CC121 归中与显式归中逐字节相同（面板提示另核）");
            const std::string cx = renderMusicXml(byCc, keyCc, nullptr,
                                                  nullptr, nullptr);
            check(cx.find("<step>D</step><octave>4</octave>") != std::string::npos &&
                  cx.find("<step>E</step><octave>4</octave>") != std::string::npos &&
                  cx.find("<step>D</step><octave>5</octave>") == std::string::npos,
                  "MusicXML 后两颗音记成 D4/E4，不再整份高一个八度");
            SmfTrack mix;
            rpn(mix, 0, 0, 12, -1);
            rpn(mix, 1, 0, 2, -1);
            bend(mix, 0, 0, 16383);
            bend(mix, 1, 0, 16383);
            mix.at(479, ev({0xB0, 121, 0}));
            MidiData md;
            check(parse(buildSmf(1, 480, {mix}), md),
                  "两通道满弯 + ch0 的 CC121 解析成功");
            check(std::abs(pitchBendOffset(md, 480, 920, 0)) < 1e-9 &&
                  std::abs(pitchBendOffset(md, 480, 920, 1) - 1.9998) < 0.01,
                  "CC121 只归中自己的通道，另一通道的保持弯音不受影响");
        }

        // 11) v1.236.0: CC121 必须把 CC11 Expression 回满 127。
        // MIDI 1.0 / RP-015：Reset All Controllers 把 Expression 置 127；
        // 它是电平型状态，漏掉复位会让后面的音仍按旧值记谱：CC11=20
        // → CC121 → 弹音的产品谱面印 [p]，而真实发声是 ff。
        {
            auto exprShape = [&](int mode) {
                SmfTrack t;
                t.at(0, ev({0xB0, 11, 20}));                // CC11 = p
                t.at(0, ev({0x90, 60, 96}));
                t.at(440, ev({0x80, 60, 0x40}));
                if (mode == 1) t.at(479, ev({0xB0, 121, 0}));       // 复位
                else if (mode == 2) t.at(479, ev({0xB0, 11, 127})); // 显式回满
                t.at(480, ev({0x90, 62, 96}));
                t.at(920, ev({0x80, 62, 0x40}));
                t.at(960, ev({0x90, 64, 96}));
                t.at(1400, ev({0x80, 64, 0x40}));
                return t;
            };
            MidiData plain, byCc, explicitFull;
            check(parse(buildSmf(1, 480, {exprShape(0)}), plain) &&
                  parse(buildSmf(1, 480, {exprShape(1)}), byCc) &&
                  parse(buildSmf(1, 480, {exprShape(2)}), explicitFull),
                  "CC121 / 显式回满 / 不复位三份素材都解析成功");
            check(byCc.expressionResets.size() == 1 &&
                  byCc.expressionResets[0].tick == 479 &&
                  byCc.expressionResets[0].channel == 0 &&
                  byCc.cc121ExpressionResets == 1 &&
                  plain.cc121ExpressionResets == 0,
                  "解析层把 CC121 单独记成复位信号，只在有 CC11 时注入回满点");
            check(byCc.dynamics.size() == plain.dynamics.size() + 1 &&
                  byCc.dynamics.size() == explicitFull.dynamics.size(),
                  "回满点进力度表：复位样本与显式回满样本点数相同");
            const auto kCc = estimateKey(byCc);
            const auto kEx = estimateKey(explicitFull);
            check(formatJianpu(byCc, kCc, false) ==
                      formatJianpu(explicitFull, kEx, false) &&
                  byCc.dynamics.back().value == 127,
                  "文本谱：CC121 回满与显式 CC11=127 逐字节相同");
            check(renderMusicXml(byCc, kCc, nullptr, nullptr, nullptr) ==
                      renderMusicXml(explicitFull, kEx, nullptr, nullptr, nullptr),
                  "MusicXML：CC121 回满与显式回满逐字节相同");
            check(scoreHtmlOnly(renderHtml(byCc, kCc, "t.mid")) ==
                      scoreHtmlOnly(renderHtml(explicitFull, kEx, "t.mid")),
                  "HTML 谱面正文：CC121 回满与显式回满逐字节相同（面板提示另核）");
            const std::string xt = formatJianpu(byCc, kCc, false);
            check(xt.find("[p]") != std::string::npos &&
                  xt.find("[ff]") != std::string::npos,
                  "复位前是 [p]、复位后是 [ff]（旧版整份只有 [p]）");
            const std::string xm = renderMusicXml(byCc, kCc, nullptr,
                                                  nullptr, nullptr);
            check(xm.find("<p/>") != std::string::npos &&
                  xm.find("<ff/>") != std::string::npos,
                  "MusicXML 里两份力度记号都在");
            // 负向：没写过 CC11 的通道，CC121 不该凭空造 [ff]。
            SmfTrack noExpr;
            noExpr.at(0, ev({0xB0, 121, 0}));
            noExpr.at(0, ev({0x90, 60, 96}));
            noExpr.at(440, ev({0x80, 60, 0x40}));
            MidiData nd;
            check(parse(buildSmf(1, 480, {noExpr}), nd) &&
                  nd.expressionResets.size() == 1 &&
                  nd.cc121ExpressionResets == 0 && nd.dynamics.empty(),
                  "无 CC11 的通道：CC121 不注入回满点、不凭空造力度记号");
            // 通道隔离：ch0 的 CC121 不动 ch1 的 Expression。
            SmfTrack mix;
            mix.at(0, ev({0xB0, 11, 20}));
            mix.at(0, ev({0xB1, 11, 20}));
            mix.at(0, ev({0x90, 60, 96}));
            mix.at(440, ev({0x80, 60, 0x40}));
            mix.at(0, ev({0x91, 62, 96}));
            mix.at(440, ev({0x81, 62, 0x40}));
            mix.at(479, ev({0xB0, 121, 0}));
            MidiData md;
            check(parse(buildSmf(1, 480, {mix}), md) &&
                  md.cc121ExpressionResets == 1 &&
                  ExpressionMap(md).dynamicAt(479, 0) == "ff" &&
                  ExpressionMap(md).dynamicAt(479, 1) == "p",
                  "CC121 只回满自己的通道，另一通道的力度保持旧值");
        }

        // 12) v1.237.0: CC121 的 Expression 复位只认 CC11 电平，同 tick 按文件先后。
        // v1.236 的判据在动态表里找「此前最后一个数」，那张表还混着 CC7
        // 主音量，而且同 tick 只看 tick 不看序号：cc7_only（只有 CC7=20）
        // 会凭空造 [ff]；order（CC121 后又显式写 CC11=20）被复位点盖掉。
        {
            auto shape237 = [&](int mode) {
                SmfTrack t;
                if (mode == 1) t.at(0, ev({0xB0, 7, 20}));          // 只有 CC7
                else           t.at(0, ev({0xB0, 11, 20}));         // CC11 = p
                t.at(0, ev({0x90, 60, 96}));
                t.at(440, ev({0x80, 60, 0x40}));
                if (mode == 3) {                                    // CC11 先、复位后
                    t.at(479, ev({0xB0, 11, 20}));
                    t.at(479, ev({0xB0, 121, 0}));
                } else if (mode == 4) {                             // 复位先、CC11 后
                    t.at(479, ev({0xB0, 121, 0}));
                    t.at(479, ev({0xB0, 11, 20}));
                } else if (mode != 2) {
                    t.at(479, ev({0xB0, 121, 0}));
                }
                t.at(480, ev({0x90, 62, 96}));
                t.at(920, ev({0x80, 62, 0x40}));
                return t;
            };
            MidiData cc7Only, plain, explicitFull, orderFirst, resetFirst;
            check(parse(buildSmf(1, 480, {shape237(1)}), cc7Only) &&
                  parse(buildSmf(1, 480, {shape237(0)}), plain) &&
                  parse(buildSmf(1, 480, {shape237(2)}), explicitFull) &&
                  parse(buildSmf(1, 480, {shape237(3)}), orderFirst) &&
                  parse(buildSmf(1, 480, {shape237(4)}), resetFirst),
                  "CC7-only / 普通复位 / 显式回满 / 同 tick 两种顺序都解析成功");
            check(cc7Only.cc121ExpressionResets == 0 &&
                  cc7Only.dynamics.size() == 1 &&
                  ExpressionMap(cc7Only).dynamicAt(479, 0) == "p",
                  "只有 CC7=20 时 CC121 不凭空造 [ff]（旧版回满 127）");
            check(plain.cc121ExpressionResets == 1 &&
                  orderFirst.cc121ExpressionResets == 1 &&
                  resetFirst.cc121ExpressionResets == 1 &&
                  explicitFull.cc121ExpressionResets == 0,
                  "三种 CC121 样本各注入一条回满点，显式回满那份不注入");
            check(ExpressionMap(orderFirst).dynamicAt(479, 0) == "ff" &&
                  ExpressionMap(resetFirst).dynamicAt(479, 0) == "p",
                  "同 tick：复位在后取回满、显式 CC11 在后取显式值（旧版都回满）");
            const DynPoint* injected = nullptr;
            for (const auto& d : plain.dynamics)
                if (d.kind == 2) injected = &d;
            check(injected && injected->tick == 479 && injected->value == 127 &&
                  injected->seq == plain.expressionResets[0].seq,
                  "回满点带复位信号的序号，可与同 tick 的显式 CC11 分先后");
            const std::string lab = controllerLabel(plain);
            check(lab.find("CC121 复位 Expression：回满 127 共 1 处") !=
                      std::string::npos &&
                  lab.find("CC121 归中弯音轮：1 次复位信号") != std::string::npos,
                  "控制器提示说出两个复位信号（此前计数只写不读）");
            check(controllerLabel(cc7Only).find("复位 Expression") ==
                      std::string::npos,
                  "没有 Expression 回满的样本不印那句话");
        }

        // 13) v1.249.0: 弯音取平均的窗口是**发声区间**，不是量化后的记谱区间。
        //     量化会把音尾拉到下一个记谱位置（门限还原 / 小节末补齐），那段
        //     尾巴并不发声；拿它当窗口，下一颗音的弯音会算到这一颗头上——实测
        //     一颗 84 被记成 85，而同一份文件加 `--no-quantize` 时是 84。
        std::cout << "\n测试 弯音取平均用发声区间（量化拉长的尾巴不算）\n";
        {
            // 纯算术：发声区间优先；没有发声记录时退回记谱区间（老行为不变）。
            NoteEvent n;
            n.startTicks = 7300;        // 量化后的记谱起点
            n.durationTicks = 1440;     // 量化后的记谱时长（尾巴被拉长）
            n.soundStartTicks = 7284;   // 按键那一刻
            n.soundDurationTicks = 1356;
            long s = 0, e = 0;
            bendWindow(n, &s, &e);
            check(s == 7284 && e == 8640,
                  "发声区间优先：7284..8640，不是 7300..8740，实际 " +
                      std::to_string(s) + ".." + std::to_string(e));
            NoteEvent raw;
            raw.startTicks = 100;
            raw.durationTicks = 200;
            bendWindow(raw, &s, &e);
            check(s == 100 && e == 300,
                  "没有发声记录时退回记谱区间（单测直接构造的 MidiData）");

            // 端到端：0..480 这颗音发声期间只有一条「归中」事件；480 之后才落的
            // +1 弯音属于下一颗音。量化把上一颗的记谱时长拉到 800 之后，旧口径
            // 会在 0..800 里取平均（0 与 +1 平均成 +0.5，够 0.5 门槛 → 修成 +1）。
            SmfTrack t;
            rpn(t, 0, 0, 2, -1);
            t.at(0, ev({0x90, 84, 96}));
            t.at(480, ev({0x80, 84, 0x40}));
            bend(t, 0, 400, 8192);                 // 发声期间：归中
            bend(t, 0, 600, 12288);                // 上一颗已收声，属于下一颗
            t.at(480, ev({0x90, 93, 96}));
            t.at(960, ev({0x80, 93, 0x40}));
            const auto bytes = buildSmf(1, 480, {t});
            MidiData md;
            check(parse(bytes, md), "带尾随弯音的素材解析成功");
            check(std::abs(pitchBendOffset(md, 0, 800, 0) - 0.5) < 0.01,
                  "记谱区间 0..800 的均值是 +0.5（旧口径据此修正半音），实际 " +
                      std::to_string(pitchBendOffset(md, 0, 800, 0)));
            // 模拟 quantizeTiming() 把记谱时长拉长（发声区间不动）。
            md.notes[0].startTicks = 0;
            md.notes[0].durationTicks = 800;
            const std::string mx = renderMusicXml(md, estimateKey(md), nullptr,
                                                  nullptr, nullptr);
            check(mx.find("<step>C</step><octave>6</octave>") != std::string::npos,
                  "第一颗音仍是 C6（84）：下一颗音的 +1 弯音不许算到它头上");
            check(mx.find("<step>C</step><alter>") == std::string::npos,
                  "谱面没有凭空出现 C#6（85）：C 音不带升降号");

            // 第二处（同一版修出来的）：text_verify 复刻 writer 的「同音相邻
            // 合并」时，也必须用**折回后**的音高比。形状取自真实随机小曲
            // `.probe/v1249/bend_p027.mid` 第 1 小节——倒数第二颗 480 tick 与
            // 最后一颗 80 tick 的原音高相同（62），但后一颗带 -1 半音弯音，
            // 折回后是 61：谱面必须分开写（`b7,` + `7,%%`）。模型若拿未折回
            // 的音高去比，会把它们并成一颗 560 tick 的音，dev 多记整整一档
            // （120 tick），而三连音小节又不吃「方向 + 量级」那层豁免，
            // 于是判成拍数不守恒——谱面一个记号都没写错。
            SmfTrack vt;
            rpn(vt, 0, 0, 2, -1);                    // 弯音范围 ±2 半音
            const long vshape[][3] = {               // {音头, 时长, 原音高}
                {0, 720, 62},    {720, 160, 63}, {880, 160, 62},
                {1040, 160, 59}, {1200, 120, 62}, {1360, 480, 62},
                {1840, 80, 62}};
            for (const auto& s : vshape) {
                vt.at(s[0], ev({0x90, (int)s[2], 96}));
                vt.at(s[0] + s[1], ev({0x80, (int)s[2], 0x40}));
            }
            vt.at(1500, ev({0xE0, 0x00, 0x20}));     // 4096 = -1 半音（范围 2）
            // 80 tick 那颗音里再落一条归中：0xE0 是电平，只写一条 -1 会让后
            // 一颗音也按保持值折成 61，两颗又变回同音（原音高本来就相同）。
            vt.at(1900, ev({0xE0, 0x00, 0x40}));     // 8192 = 归中
            vt.at(1920, ev({0x90, 60, 96}));         // 第二小节：整小节一个音
            vt.at(3840, ev({0x80, 60, 0x40}));
            MidiData vd;
            check(parse(buildSmf(1, 480, {vt}), vd) && vd.notes.size() == 8,
                  "同音分叉素材解析出 8 颗音");
            const std::string vtxt = formatJianpu(vd, estimateKey(vd), false);
            check(vtxt.find("%%") != std::string::npos,
                  "谱面把 80 tick 的尾巴按 32 分音符写出来（`%%`）："
                  "两颗音没有合并");
            const TextVerifyReport tvr = verifyTextScore(vtxt, vd, false);
            check(tvr.bars > 0, "文本谱核到了可比对的小节（不是整篇跳过）");
            check(tvr.issues.empty(),
                  "text_verify 的列模型按折回后的音高判合并：拍数账对得上"
                  "（判出 " + std::to_string(tvr.issues.size()) + " 处）");
        }
    }
    // ---- running status    }
    // ---- running status：系统事件取消、实时消息不改变、省略字节宽容补回 ----
    {
        std::cout << "\n测试 running status：系统事件取消 / 实时消息不改变 / 省略字节补回\n";
        const std::vector<uint8_t> lyric = ev({0xFF, 0x05, 0x01, 'a'});
        const std::vector<uint8_t> sysex = ev({0xF0, 0x05, 0x7E, 0x7F, 0x09, 0x01, 0xF7});

        auto load = [](std::vector<SmfTrack> tracks) {
            auto bytes = buildSmf(1, 480, std::move(tracks));
            MidiData d;
            const bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
            return std::make_pair(ok, std::move(d));
        };
        // C4 八分 -> 中间系统事件 -> D4 八分；后半段刻意省略状态字节
        auto melody = [](std::vector<uint8_t> middle, bool fullStatus, int ch) {
            SmfTrack t;
            t.at(0, ev({0x90 | ch, 60, 100}));
            t.at(240, ev({60, 0}));
            t.at(240, std::move(middle));
            t.at(480, fullStatus ? ev({0x90 | ch, 62, 100}) : ev({62, 100}));
            t.at(720, fullStatus ? ev({0x90 | ch, 62, 0}) : ev({62, 0}));
            return t;
        };
        auto twoNotes = [](const MidiData& d) {
            return d.notes.size() == 2 && d.notes[0].pitch == 60 &&
                   d.notes[1].pitch == 62 && d.notes[0].durationTicks == 240 &&
                   d.notes[1].durationTicks == 240;
        };

        auto a = load({melody(lyric, false, 0)});
        check(a.first, "歌词 meta 之后省略状态字节：文件仍能解析");
        check(twoNotes(a.second), "歌词 meta 之后省略状态字节：C4/D4 两个八分音符都在");
        check(a.second.runningStatusRecovered == 1, "补回处数 = 1（第一个裸数据字节）");
        check(runningStatusLabel(a.second).find("补回 1 处") != std::string::npos,
              "CLI 提示写明补回 1 处");
        check(runningStatusLabel(MidiData{}).empty(), "普通文件不输出省略状态字节提示");

        auto b = load({melody(sysex, false, 0)});
        check(twoNotes(b.second), "SysEx 之后省略状态字节：C4/D4 都在");
        check(b.second.runningStatusRecovered == 1, "SysEx 同样补回 1 处");

        auto c = load({melody(ev({0xF8}), false, 0)});
        check(twoNotes(c.second), "0xF8 时钟不改变 running status：C4/D4 都在");
        check(c.second.runningStatusRecovered == 0, "实时消息不需要补回");

        auto d = load({melody(ev({0xFE}), false, 0)});
        check(twoNotes(d.second), "0xFE active sensing 不改变 running status");

        auto e = load({melody(lyric, true, 0)});
        check(twoNotes(e.second), "规范写法（重写状态字节）不受影响");
        check(e.second.runningStatusRecovered == 0, "规范写法不触发补回");

        SmfTrack multi;
        multi.at(0, ev({0x90, 60, 100}));
        multi.at(240, ev({60, 0}));
        multi.at(240, lyric);
        multi.at(240, sysex);
        multi.at(480, ev({62, 100}));
        multi.at(720, ev({62, 0}));
        auto f = load({multi});
        check(twoNotes(f.second), "meta + SysEx 连续出现：仍读出两个音");

        // System Common 也取消 running status，且不能把它的两字节数据当状态
        auto g = load({melody(ev({0xF2, 0x00, 0x00}), false, 0)});
        check(twoNotes(g.second), "0xF2 Song Position Pointer 之后省略状态字节：两个音都在");

        // 补回的是「最后一条通道状态」，不是硬编码 0x90
        auto h = load({melody(lyric, false, 1)});
        check(twoNotes(h.second), "通道 1 的省略状态字节也能补回");
        check(h.second.notes.size() == 2 && h.second.notes[1].channel == 1,
              "补回的音符仍归原通道，不是通道 0");

        // 最后通道状态是 0xB0（CC，两字节数据）时，裸数据按 CC 解释，
        // 不会多吃/少吃字节导致后面的音符错位
        SmfTrack cc;
        cc.at(0, ev({0x90, 60, 100}));
        cc.at(240, ev({60, 0}));
        cc.at(240, ev({0xB0, 7, 100}));
        cc.at(240, lyric);
        cc.at(480, ev({11, 80}));
        cc.at(480, ev({0x90, 62, 100}));
        cc.at(720, ev({62, 0}));
        auto i = load({cc});
        check(twoNotes(i.second), "最后通道状态是 CC 时，省略状态字节按两字节数据解释");
        // 同轨先写的 CC7（tick 240）也会进力度表，所以这里查「有没有」而不是
        // 断言总数：CC11 是 tick 480、值 80 的那一点。
        bool hasCc11 = false;
        for (const auto& p : i.second.dynamics)
            if (p.tick == 480 && p.value == 80) hasCc11 = true;
        check(hasCc11, "被补回的 CC11 进了力度表");
    }

    // ---- MIDI Port (FF 21) / Channel Prefix (FF 20) ----
    {
        std::cout << "\n测试 MIDI Port：端口隔离 / 不跨轨继承 / FF 20 不重定向通道\n";
        auto load = [](std::vector<SmfTrack> tracks) {
            const int n = (int)tracks.size();
            auto bytes = buildSmfFmt(1, n, 480, std::move(tracks));
            MidiData d;
            const bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
            return std::make_pair(ok, std::move(d));
        };
        auto portMeta = [](int p) { return ev({0xFF, 0x21, 0x01, p}); };
        auto prefixMeta = [](int ch) { return ev({0xFF, 0x20, 0x01, ch}); };
        auto rpn = [](SmfTrack& t, long tick, int ch, int semis) {
            t.at(tick, ev({0xB0 | ch, 101, 0}));
            t.at(tick, ev({0xB0 | ch, 100, 0}));
            t.at(tick, ev({0xB0 | ch, 6, semis}));
        };

        // 1) 踏板：port 0 踩、port 1 不踩、第三条轨不写端口（应重置回 0）
        {
            SmfTrack p0, p1, p2;
            p0.at(0, portMeta(0));
            p0.at(0, ev({0xB0, 64, 127}));
            p0.at(0, ev({0x90, 60, 96}));
            p0.at(480, ev({0x80, 60, 0}));
            p0.at(1920, ev({0xB0, 64, 0}));
            p1.at(0, portMeta(1));
            p1.at(480, ev({0x90, 62, 96}));
            p1.at(960, ev({0x80, 62, 0}));
            p2.at(960, ev({0x90, 64, 96}));
            p2.at(1440, ev({0x80, 64, 0}));
            auto r = load({p0, p1, p2});
            const MidiData& d = r.second;
            check(r.first && d.notes.size() == 3, "端口踏板素材解析出 3 个音");
            check(d.midiPortEvents == 2 && d.midiPortCount == 2 && d.midiPortMax == 1,
                  "FF 21 计数：2 处声明、2 个端口、最大端口 1");
            check(d.notes.size() == 3 && d.notes[0].channel == 0 &&
                  d.notes[1].channel == 16 && d.notes[2].channel == 0,
                  "逻辑通道分别是 0 / 16 / 0（第三条轨端口重置）");
            check(d.pedalExtendedNotes == 2,
                  "只有 port 0 的两个音被踏板补长，port 1 的音没被串");
            check(d.notes.size() == 3 && d.notes[1].durationTicks == 480,
                  "port 1 的 D4 仍是 1 拍（480 tick）");
            check(d.notes.size() == 3 && d.notes[0].durationTicks == 1920 &&
                  d.notes[2].durationTicks == 960,
                  "port 0 的 C4 / E4 分别补长到 1920 / 960 tick");
            check(portLabel(d).find("MIDI Port") != std::string::npos &&
                  portLabel(d).find("已隔离") != std::string::npos,
                  "portLabel 说明端口数与隔离结果");
        }

        // 2) 弯音范围：两个端口复用 ch0，一个 ±12、一个用默认 ±2
        {
            SmfTrack p0, p1;
            p0.at(0, portMeta(0));
            rpn(p0, 0, 0, 12);
            p0.at(0, ev({0xE0, 0x7F, 0x7F}));
            p0.at(0, ev({0x90, 60, 96}));
            p0.at(480, ev({0x80, 60, 0}));
            p1.at(0, portMeta(1));
            p1.at(480, ev({0xE0, 0x7F, 0x7F}));
            p1.at(480, ev({0x90, 62, 96}));
            p1.at(960, ev({0x80, 62, 0}));
            auto r = load({p0, p1});
            const MidiData& d = r.second;
            check(r.first && d.notes.size() == 2, "端口弯音素材解析出 2 个音");
            check(d.bendRanges.size() == 1 && d.bendRanges[0].channel == 0 &&
                  d.bendRangeChannels == 1,
                  "RPN 只落在 port 0 的通道，不覆盖 port 1");
            check(d.pitchBends.size() == 2 &&
                  std::abs(d.pitchBends[0].range - 12.0) < 1e-9 &&
                  std::abs(d.pitchBends[1].range - 2.0) < 1e-9,
                  "两个端口的弯音轮各自解算成 ±12 / ±2 半音");
        }

        // 3) RPN 状态按端口隔离：两个端口都设范围，不能互相覆盖
        {
            SmfTrack p0, p1;
            p0.at(0, portMeta(0));
            rpn(p0, 0, 0, 12);
            p1.at(0, portMeta(1));
            rpn(p1, 0, 0, 5);
            auto r = load({p0, p1});
            const MidiData& d = r.second;
            check(d.bendRanges.size() == 2 && d.bendRangeChannels == 2,
                  "两个端口各设一次 RPN，状态表互不覆盖");
            bool chanOk = d.bendRanges.size() == 2;
            if (chanOk)
                chanOk = d.bendRanges[0].channel != d.bendRanges[1].channel;
            check(chanOk, "两次 RPN 的逻辑通道分别是 0 与 16");
        }

        // 4) FF 20 不重定向通道消息；同轨中途改端口立即生效
        {
            SmfTrack t;
            t.at(0, prefixMeta(2));
            t.at(0, ev({0x90, 60, 96}));
            t.at(480, ev({0x80, 60, 0}));
            t.at(480, portMeta(3));
            t.at(480, ev({0x90, 62, 96}));
            t.at(960, ev({0x80, 62, 0}));
            auto r = load({t});
            const MidiData& d = r.second;
            check(d.channelPrefixEvents == 1 && d.midiPortEvents == 1 &&
                  d.midiPortMax == 3,
                  "FF 20 / FF 21 计数与最大端口号");
            check(d.notes.size() == 2 && d.notes[0].channel == 0 &&
                  d.notes[1].channel == 48,
                  "FF 20 没把 ch0 重定向成 ch2；FF 21 后逻辑通道是 3*16=48");
            check(portLabel(d).find("通道前缀") != std::string::npos &&
                  portLabel(d).find("不影响通道消息") != std::string::npos,
                  "portLabel 如实说明 FF 20 不改变通道消息");
        }

        // 5) 最大端口 / 鼓轨 / 音色 / 力度都跟着逻辑通道走
        {
            SmfTrack t;
            t.at(0, portMeta(255));
            t.at(0, ev({0xC0, 20}));
            t.at(0, ev({0xB0, 11, 80}));
            t.at(0, ev({0x99, 36, 100}));
            t.at(0, ev({0x90, 60, 96}));
            t.at(480, ev({0x80, 60, 0}));
            auto r = load({t});
            const MidiData& d = r.second;
            check(d.midiPortMax == 255 && d.notes.size() == 1 &&
                  d.notes[0].channel == 4080,
                  "端口 255 的逻辑通道 4080 不越界");
            check(d.drumNotesSkipped == 1,
                  "port 255 的 ch9 仍判为鼓轨（鼓按低 4 位通道号）");
            check(d.channelProgram.count(4080) == 1 &&
                  d.channelProgram.at(4080) == 20,
                  "GM 音色按 (port, channel) 记录，不覆盖默认端口");
            check(!d.dynamics.empty() && d.dynamics[0].channel == 4080,
                  "CC11 力度点归到 port 255 的通道");
        }

        // 6) 零回归：没有 FF 21 / FF 20 的文件一切照旧
        {
            SmfTrack t;
            t.at(0, ev({0x90, 60, 96}));
            t.at(480, ev({0x80, 60, 0}));
            auto r = load({t});
            const MidiData& d = r.second;
            check(d.midiPortEvents == 0 && d.channelPrefixEvents == 0 &&
                  d.midiPortCount == 1 && d.midiPortMax == 0,
                  "无端口声明时计数全是默认值");
            check(d.notes.size() == 1 && d.notes[0].channel == 0,
                  "无端口时逻辑通道与旧值完全一致");
            check(portLabel(d).empty(), "无 FF 21 / FF 20 时 portLabel 为空串");
        }
    }

    // ---- SysEx 鼓模式（GS/XG Part Mode / GM-GS-XG Reset）----
    {
        std::cout << "\n测试 SysEx 鼓模式：任意 part 设为鼓 / Reset 恢复默认 / 端口隔离\n";
        auto load = [](std::vector<SmfTrack> tracks) {
            const int n = (int)tracks.size();
            auto bytes = buildSmfFmt(1, n, 480, std::move(tracks));
            MidiData d;
            const bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
            return std::make_pair(ok, std::move(d));
        };
        // SMF 的 SysEx 事件：F0 <长度> <完整包 F0 ... F7>
        auto sx = [](std::vector<int> payload) {
            std::vector<uint8_t> v = {0xF0, (uint8_t)payload.size()};
            for (int b : payload) v.push_back((uint8_t)b);
            return v;
        };
        auto gsMode = [&](int ch, int mode) {
            return sx({0xF0, 0x41, 0x10, 0x42, 0x12, 0x40, 0x10 + ch, 0x15,
                       mode, 0x00, 0xF7});
        };
        auto xgMode = [&](int ch, int mode) {
            return sx({0xF0, 0x43, 0x10, 0x4C, 0x08, ch, 0x07, mode, 0xF7});
        };
        auto gmReset = [&]() {
            return sx({0xF0, 0x7E, 0x7F, 0x09, 0x01, 0xF7});
        };
        auto gsReset = [&]() {
            return sx({0xF0, 0x41, 0x10, 0x42, 0x12,
                       0x40, 0x00, 0x7F, 0x00, 0x41, 0xF7});
        };
        auto xgReset = [&]() {
            return sx({0xF0, 0x43, 0x10, 0x4C, 0x00, 0x00, 0x7E, 0x00, 0xF7});
        };
        // 鼓件 36 / 38 与旋律 C4 / D4 分列两条轨，tick 完全相同。
        auto drumTrack = [](int ch) {
            SmfTrack t;
            t.at(0,   ev({0x90 | ch, 36, 100}));
            t.at(240, ev({0x80 | ch, 36, 0}));
            t.at(480, ev({0x90 | ch, 38, 100}));
            t.at(720, ev({0x80 | ch, 38, 0}));
            return t;
        };
        auto melodyTrack = [](int ch) {
            SmfTrack t;
            t.at(0,   ev({0x90 | ch, 60, 90}));
            t.at(480, ev({0x80 | ch, 60, 0}));
            t.at(480, ev({0x90 | ch, 62, 90}));
            t.at(960, ev({0x80 | ch, 62, 0}));
            return t;
        };
        auto setup = [&](std::vector<uint8_t> mode, std::vector<uint8_t> reset,
                         long resetTick, bool lastTrack) {
            SmfTrack s;
            s.at(0, std::move(mode));
            if (!reset.empty()) s.at(resetTick, std::move(reset));
            SmfTrack d = drumTrack(0), m = melodyTrack(1);
            if (lastTrack) return load({std::move(d), std::move(m), std::move(s)});
            return load({std::move(s), std::move(d), std::move(m)});
        };

        // 1) GS / XG 把 ch0 设成鼓：两个鼓件音丢掉，两个旋律音留下
        for (int kind = 0; kind < 2; ++kind) {
            auto r = setup(kind == 0 ? gsMode(0, 1) : xgMode(0, 1), {}, 0, false);
            const MidiData& d = r.second;
            check(r.first && d.notes.size() == 2 &&
                  d.notes[0].pitch == 60 && d.notes[1].pitch == 62,
                  kind == 0 ? "GS Part Mode：只留下 C4 / D4 两个旋律音"
                            : "XG Part Mode：只留下 C4 / D4 两个旋律音");
            check(d.sysExEvents == 1 && d.sysExModeEvents == 1 &&
                  d.sysExDrumChannels == 1 && d.sysExDrumNotesSkipped == 2 &&
                  d.drumNotesSkipped == 2,
                  "SysEx 统计：1 个包 / 1 处设定 / 1 条鼓通道 / 跳过 2 个鼓件音");
            check(sysExLabel(d).find("已跳过 2 个鼓件音") != std::string::npos,
                  "sysExLabel 报出跳过的鼓件音数量");
        }

        // 2) mode=0 是普通乐器：对照，一个音都不能丢
        {
            auto r = setup(gsMode(0, 0), {}, 0, false);
            const MidiData& d = r.second;
            check(d.notes.size() == 4 && d.sysExDrumNotesSkipped == 0 &&
                  d.drumNotesSkipped == 0,
                  "GS mode=0：普通乐器不丢音，也不算鼓");
            check(d.sysExNormalChannels == 1 &&
                  sysExLabel(d).find("恢复普通乐器") != std::string::npos,
                  "GS mode=0：如实记为「恢复普通乐器」");
        }

        // 3) 三种 Reset 在 tick 480 撤销设定：前面的鼓丢，后面的鼓留
        const char* resetNames[3] = {"GM Reset", "GS Reset", "XG Reset"};
        for (int kind = 0; kind < 3; ++kind) {
            auto rst = kind == 0 ? gmReset() : (kind == 1 ? gsReset() : xgReset());
            auto r = setup(gsMode(0, 1), std::move(rst), 480, false);
            const MidiData& d = r.second;
            check(d.notes.size() == 3 && d.sysExDrumNotesSkipped == 1 &&
                  d.sysExResetEvents == 1 && d.drumNotesSkipped == 1,
                  std::string(resetNames[kind]) + "：只撤销其后的鼓设定");
            check(sysExLabel(d).find("Reset 恢复默认") != std::string::npos,
                  std::string(resetNames[kind]) + "：sysExLabel 报出 Reset");
        }

        // 4) SysEx 写在最后一条轨：解析顺序不能决定时间顺序
        {
            auto r = setup(gsMode(0, 1), {}, 0, true);
            check(r.second.notes.size() == 2 &&
                  r.second.sysExDrumNotesSkipped == 2,
                  "SysEx 在最后一条轨（tick 0）仍对前面的轨生效");
        }

        // 5) 通道 10 改回普通乐器 / 显式设回鼓
        {
            SmfTrack s, t9, m = melodyTrack(1);
            s.at(0, gsMode(9, 0));
            t9.at(0,   ev({0x99, 60, 90}));
            t9.at(480, ev({0x89, 60, 0}));
            auto r = load({std::move(s), std::move(t9), std::move(m)});
            const MidiData& d = r.second;
            check(d.notes.size() == 3 && d.drumNotesSkipped == 0,
                  "GS 把通道 10 改回钢琴：ch9 的旋律音全部留下");
            check(d.sysExNormalChannels == 1,
                  "通道 10 的 mode=0 记为恢复普通乐器");
        }
        {
            SmfTrack s, t9;
            s.at(0, gsMode(9, 1));
            t9.at(0,   ev({0x99, 60, 90}));
            t9.at(480, ev({0x89, 60, 0}));
            auto r = load({std::move(s), std::move(t9)});
            check(r.second.notes.empty() && r.second.drumNotesSkipped == 1,
                  "显式把通道 10 设为鼓：与默认判定一致");
        }

        // 6) 无关 SysEx + 默认鼓轨零回归
        {
            SmfTrack s, t9, m = melodyTrack(1);
            s.at(0, sx({0xF0, 0x7D, 0x01, 0x02, 0x03, 0xF7}));
            t9.at(0,   ev({0x99, 36, 100}));
            t9.at(240, ev({0x89, 36, 0}));
            auto r = load({std::move(s), std::move(t9), std::move(m)});
            const MidiData& d = r.second;
            check(d.sysExEvents == 1 && d.sysExModeEvents == 0 &&
                  d.notes.size() == 2 && d.drumNotesSkipped == 1,
                  "不相干的 SysEx 零回归：仍只按通道 9 判鼓");
            check(sysExLabel(d).empty(),
                  "没有 part mode 设定时 sysExLabel 为空串");
        }

        // 7) 同 tick 多次设定按文件顺序（seq）定序
        {
            SmfTrack s;
            s.at(0, gsMode(0, 1));
            s.at(0, gsMode(0, 0));
            auto r = load({std::move(s), drumTrack(0), melodyTrack(1)});
            check(r.second.notes.size() == 4,
                  "同 tick 先设鼓后设普通：后写覆盖，4 个音都留");
            SmfTrack s2;
            s2.at(0, gsMode(0, 0));
            s2.at(0, gsMode(0, 1));
            auto r2 = load({std::move(s2), drumTrack(0), melodyTrack(1)});
            check(r2.second.notes.size() == 2,
                  "同 tick 先设普通后设鼓：后写覆盖，2 个鼓件音丢掉");
        }

        // 8) 端口隔离：port 1 ch0 设鼓，port 0 ch0 仍是旋律
        {
            SmfTrack p0, p1;
            p0.at(0,   ev({0x90, 60, 90}));
            p0.at(480, ev({0x80, 60, 0}));
            p1.at(0,   ev({0xFF, 0x21, 0x01, 0x01}));   // FF 21 port 1
            p1.at(0,   gsMode(0, 1));
            p1.at(0,   ev({0x90, 36, 100}));
            p1.at(240, ev({0x80, 36, 0}));
            auto r = load({std::move(p0), std::move(p1)});
            const MidiData& d = r.second;
            check(d.notes.size() == 1 && d.notes[0].channel == 0 &&
                  d.notes[0].pitch == 60,
                  "鼓模式按 (port, channel) 隔离：只丢 port 1 的鼓件音");
            check(d.sysExDrumNotesSkipped == 1 && d.drumNotesSkipped == 1,
                  "端口鼓通道的跳过数单独计入总数");
        }

        // 9) format 2 的首轨只有鼓：段判定不能被新收进来的鼓音带偏
        {
            SmfTrack drums, a, b;
            drums.at(0,   ev({0x99, 36, 100}));
            drums.at(240, ev({0x89, 36, 0}));
            a.at(0,   ev({0x90, 60, 90}));
            a.at(480, ev({0x80, 60, 0}));
            b.at(0,   ev({0x91, 67, 90}));
            b.at(480, ev({0x81, 67, 0}));
            auto bytes = buildSmfFmt(2, 3, 480, {drums, a, b});
            MidiData d;
            const bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
            check(ok && d.format2UsedTrack == 1 && d.notes.size() == 1 &&
                  d.notes[0].pitch == 60,
                  "format 2 首轨只有鼓：仍挑中真正含旋律的第一条轨");
            check(d.drumNotesSkipped == 1 && d.format2SequenceCount == 2,
                  "format 2 的鼓音仍计数，独立序列数不含纯鼓轨");
        }
    }


    // ---- Bank Select / Program Change 时间轴（XG 鼓组 / 中途换音色）----
    {
        std::cout << "\n测试 Bank Select 与音色时间轴：XG 鼓组 / 中途换音色\n";
        auto load = [](std::vector<SmfTrack> tracks) {
            const int n = (int)tracks.size();
            auto bytes = buildSmfFmt(1, n, 480, std::move(tracks));
            MidiData d;
            const bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
            return std::make_pair(ok, std::move(d));
        };
        // CC0 (Bank MSB) + CC32 (Bank LSB) + 0xC0 是三个独立事件，
        // 同一 tick 靠 SmfTrack 的 stable_sort 保持写入顺序。
        auto bank = [](SmfTrack& t, long tick, int ch, int msb, int prog) {
            t.at(tick, ev({0xB0 | ch, 0x00, msb}));
            t.at(tick, ev({0xB0 | ch, 0x20, 0x00}));
            t.at(tick, ev({0xC0 | ch, prog}));
        };
        auto tone = [](SmfTrack& t, long tick, int ch, int pitch) {
            t.at(tick,       ev({0x90 | ch, pitch, 90}));
            t.at(tick + 120, ev({0x80 | ch, pitch, 0}));
        };
        // F0 <长度 6> <GM System On：F0 7E 7F 09 01 F7>
        auto gmReset = []() {
            return ev({0xF0, 0x06, 0xF0, 0x7E, 0x7F, 0x09, 0x01, 0xF7});
        };

        // 1) CC0=127 把 ch0 设为 XG 鼓组：鼓件音被删，ch1 旋律保留
        {
            SmfTrack setup, drums, mel;
            bank(setup, 0, 0, 127, 0);
            tone(drums, 0, 0, 36);
            tone(drums, 240, 0, 38);
            tone(mel, 0, 1, 60);
            auto r = load({std::move(setup), std::move(drums), std::move(mel)});
            const MidiData& d = r.second;
            check(r.first && d.notes.size() == 1 && d.notes[0].pitch == 60,
                  "XG Bank MSB 127 指定的鼓通道不再输出鼓件音");
            check(d.bankSelectEvents == 2 && d.programChangeEvents == 1 &&
                  d.bankModeEvents == 1 && d.bankDrumChannels == 1,
                  "Bank Select / Program Change / 鼓组切换统计正确");
            check(d.sysExModeEvents == 0 && d.sysExEvents == 0 &&
                  sysExLabel(d).empty() && !bankLabel(d).empty(),
                  "Bank 鼓组不污染 SysEx 统计，由 bankLabel 单独说明");
            check(d.drumNotesSkipped == 2, "被丢的鼓件音计入总数");
        }

        // 2) CC0=0 是普通音色库：对照基线一个音都不能少
        {
            SmfTrack setup, ch0, mel;
            bank(setup, 0, 0, 0, 0);
            tone(ch0, 0, 0, 60);
            tone(ch0, 240, 0, 62);
            tone(mel, 0, 1, 64);
            auto r = load({std::move(setup), std::move(ch0), std::move(mel)});
            const MidiData& d = r.second;
            check(r.first && d.notes.size() == 3 && d.bankModeEvents == 0 &&
                  d.drumNotesSkipped == 0,
                  "普通 GM 音色库不触发鼓组判定");
            check(d.programChangeEvents == 1 &&
                  bankLabel(d).find("Bank Select") != std::string::npos,
                  "普通音色库仍如实记录 Bank Select");
        }

        // 3) tick 960 把 CC0 改回 0：前半鼓、后半旋律
        {
            SmfTrack setup, part;
            bank(setup, 0, 0, 127, 0);
            bank(setup, 960, 0, 0, 10);
            tone(part, 0, 0, 36);        // 鼓组区间 -> 丢
            tone(part, 960, 0, 60);      // 恢复普通乐器 -> 留
            auto r = load({std::move(setup), std::move(part)});
            const MidiData& d = r.second;
            check(r.first && d.notes.size() == 1 && d.notes[0].pitch == 60,
                  "Bank 时间轴：改回普通库之后的音不再被当鼓");
            check(d.programTimeline.size() == 2 && d.programSwitchChannels == 1,
                  "两次 0xC0 记成两个音色点，同通道中途换音色被识别");
            check(programAt(d, 0, 0) == 0 && programAt(d, 0, 960) == 10 &&
                  d.channelProgram.at(0) == 10,
                  "programAt 按 tick 取音色，channelProgram 仍保留最后一个");
        }

        // 4) Bank 设定写在最后一条轨（tick 0）仍生效
        {
            SmfTrack drums, mel, setup;
            tone(drums, 0, 0, 36);
            tone(mel, 0, 1, 60);
            bank(setup, 0, 0, 127, 0);
            auto r = load({std::move(drums), std::move(mel), std::move(setup)});
            check(r.first && r.second.notes.size() == 1,
                  "Bank 设定写在文件末尾的 setup 轨仍对前面的轨生效");
        }

        // 5) GM Reset 撤销鼓组
        {
            SmfTrack setup, part;
            bank(setup, 0, 0, 127, 0);
            setup.at(480, gmReset());
            tone(part, 0, 0, 36);        // Reset 之前 -> 丢
            tone(part, 480, 0, 60);      // Reset 之后 -> 留
            auto r = load({std::move(setup), std::move(part)});
            check(r.first && r.second.notes.size() == 1 &&
                  r.second.notes[0].pitch == 60,
                  "GM Reset 把 Bank 状态清回默认，之后的音恢复旋律");
        }

        // 6) 端口隔离：port 1 的 ch0 设鼓，port 0 的 ch0 仍是旋律
        {
            SmfTrack p0, p1, setup;
            p0.at(0, ev({0xFF, 0x21, 0x01, 0x00}));
            tone(p0, 0, 0, 60);
            p1.at(0, ev({0xFF, 0x21, 0x01, 0x01}));
            tone(p1, 0, 0, 36);
            setup.at(0, ev({0xFF, 0x21, 0x01, 0x01}));
            bank(setup, 0, 0, 127, 0);
            auto r = load({std::move(p0), std::move(p1), std::move(setup)});
            check(r.first && r.second.notes.size() == 1 &&
                  r.second.notes[0].channel == 0,
                  "Bank 鼓组按 (port, channel) 隔离，port 0 的旋律保留");
        }

        // 7) 只有 CC0=127、没有随后的 0xC0：Bank Select 只是预备状态
        {
            SmfTrack setup, part;
            setup.at(0, ev({0xB0, 0x00, 127}));
            tone(part, 0, 0, 60);
            auto r = load({std::move(setup), std::move(part)});
            check(r.first && r.second.notes.size() == 1 &&
                  r.second.bankModeEvents == 0,
                  "缺少 Program Change 时 CC0 不切鼓（Bank 只是预备状态）");
        }

        // 8) 通道 10 发普通 Bank Select + 0xC0，仍是默认鼓通道
        {
            SmfTrack setup, drums, mel;
            bank(setup, 0, 9, 0, 0);
            tone(drums, 0, 9, 36);
            tone(mel, 0, 1, 60);
            auto r = load({std::move(setup), std::move(drums), std::move(mel)});
            check(r.first && r.second.notes.size() == 1 &&
                  r.second.notes[0].pitch == 60 &&
                  r.second.drumNotesSkipped == 1,
                  "通道 10 的普通音色设定不能把它从鼓改回旋律");
        }

        // 9) programAt 回退 channelProgram；普通 GM 文件不显示 Bank 提示
        {
            MidiData d;
            d.channelProgram[3] = 10;
            check(programAt(d, 3, 0) == 10 && programAt(d, 4, 0) == -1,
                  "没有时间轴记录时 programAt 回退 channelProgram");
            check(bankLabel(d).empty() && sysExLabel(d).empty(),
                  "普通 GM 文件不显示 Bank / SysEx 提示");
            SmfTrack t;
            t.at(0, ev({0xC0, 0}));
            auto r = load({std::move(t)});
            check(r.first && bankLabel(r.second).empty(),
                  "只有 0xC0、没有 CC0/CC32 时 bankLabel 仍为空");
        }
    }

    // ---- v1.37.0：--list-tracks 诊断与谱面标注一致性 ----
    // 旧实现里 listParts() 走 programAt(首音 tick) 时间轴，printTrackList()
    // 却读 channelProgram（只留最后一个 0xC0）；GS/XG 切出来的鼓组也没按轨
    // 记进 drumNotesByTrack。两者都会让「选轨前看的诊断」和真实谱面对不上。
    {
        std::cout << "\n测试诊断一致性：partPrograms 时间轴 / 鼓件音按轨统计\n";
        auto load = [](std::vector<SmfTrack> tracks) {
            const int n = (int)tracks.size();
            auto bytes = buildSmfFmt(1, n, 480, std::move(tracks));
            MidiData d;
            const bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
            return std::make_pair(ok, std::move(d));
        };
        auto tone = [](SmfTrack& t, long tick, int ch, int pitch) {
            t.at(tick,       ev({0x90 | ch, pitch, 90}));
            t.at(tick + 120, ev({0x80 | ch, pitch, 0}));
        };

        // 1) 中途换音色：partPrograms 取首音乐器，channelProgram 留末值。
        //    诊断与谱面都必须报「钢琴」，不能一个说小提琴一个说钢琴。
        {
            SmfTrack cond, lead, mel;
            cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
            lead.at(0, ev({0xFF, 0x03, 0x04, 'L', 'e', 'a', 'd'}));
            lead.at(0, ev({0xC1, 0}));                 // 钢琴
            tone(lead, 0, 1, 60); tone(lead, 240, 1, 62);
            lead.at(960, ev({0xC1, 40}));               // 小提琴
            tone(lead, 960, 1, 64); tone(lead, 1200, 1, 65);
            mel.at(0, ev({0xFF, 0x03, 0x06, 'M', 'e', 'l', 'o', 'd', 'y'}));
            tone(mel, 0, 2, 67);
            auto r = load({std::move(cond), std::move(lead), std::move(mel)});
            const MidiData& d = r.second;
            const auto progs = partPrograms(d);
            check(r.first && progs.at(1) == 0,
                  "partPrograms 按首音取钢琴(0)，不是末值小提琴(40)");
            check(d.channelProgram.at(1) == 40,
                  "channelProgram 仍保留最后一个音色号（旧字段语义不变）");
            const auto parts = listParts(d);
            check(parts.size() == 2 && parts[0].first == "Lead" &&
                  parts[0].second == "钢琴",
                  "谱面 Lead 标钢琴，与 partPrograms 同源");
            check(gmInstrumentName(progs.at(1)) == parts[0].second,
                  "诊断与谱面共用同一张音色表，不再分叉");
            check(progs.at(2) == -1 && parts[1].second.empty(),
                  "没有 0xC0 的轨音色号为 -1，不臆造乐器名");
        }

        // 2) XG Part Mode 把 ch0 设为鼓组：被删的鼓件音要按轨补记，
        //    否则 --list-tracks 会把整条鼓轨显示成「旋律 0 音」。
        {
            auto sx = [](std::vector<int> payload) {
                std::vector<uint8_t> v = {0xF0, (uint8_t)payload.size()};
                for (int b : payload) v.push_back((uint8_t)b);
                return v;
            };
            SmfTrack cond, drums, mel;
            cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
            cond.at(0, sx({0xF0, 0x43, 0x10, 0x4C, 0x08, 0, 0x07, 1, 0xF7}));
            tone(drums, 0, 0, 36); tone(drums, 240, 0, 38);
            tone(mel, 0, 1, 60);
            auto r = load({std::move(cond), std::move(drums), std::move(mel)});
            const MidiData& d = r.second;
            check(r.first && d.notes.size() == 1 && d.notes[0].pitch == 60,
                  "XG 鼓组的鼓件音被删、旋律保留");
            check(d.drumNotesByTrack.at(1) == 2,
                  "XG 鼓组的 2 个鼓件音按轨补记进 drumNotesByTrack");
            check(d.drumNotesByTrack.find(2) == d.drumNotesByTrack.end(),
                  "旋律轨不被误记鼓件音");
            const auto xgProgs = partPrograms(d);
            check(xgProgs.find(1) == xgProgs.end(),
                  "整条鼓轨不参与声部乐器标注");
        }

        // 3) Bank MSB 127 切出的鼓组同样按轨补记（与 SysEx 共用时间轴）。
        {
            SmfTrack setup, drums, mel;
            setup.at(0, ev({0xB0, 0x00, 127}));
            setup.at(0, ev({0xB0, 0x20, 0x00}));
            setup.at(0, ev({0xC0, 0}));
            tone(drums, 0, 0, 36); tone(drums, 240, 0, 38);
            tone(mel, 0, 1, 60);
            auto r = load({std::move(setup), std::move(drums), std::move(mel)});
            const MidiData& d = r.second;
            check(r.first && d.drumNotesByTrack.at(1) == 2,
                  "XG Bank 鼓组的鼓件音也按轨补记");
            check(d.drumNotesSkipped == 2,
                  "drumNotesSkipped 页眉计数不受补记影响");
        }

        // 4) 默认鼓通道 9 的旧语义零回归：解析阶段照旧按所有轨统计，
        //    鼓过滤处不重复累加。
        {
            SmfTrack cond, drums, mel;
            cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
            tone(drums, 0, 9, 36); tone(drums, 240, 9, 38);
            tone(mel, 0, 1, 60);
            auto r = load({std::move(cond), std::move(drums), std::move(mel)});
            const MidiData& d = r.second;
            check(r.first && d.drumNotesByTrack.at(1) == 2 &&
                  d.drumNotesSkipped == 2,
                  "默认鼓通道 9 仍按轨统计 2 个鼓件音且只计一次");
            const auto gmProgs = partPrograms(d);
            check(gmProgs.find(1) == gmProgs.end(),
                  "默认鼓轨不出现在 partPrograms 里");
        }

        // 5) v1.233：drumNotes 是「通道 10 上的音」这个**分类数**，丢弃数另记。
        //    GS 把通道 10 恢复成普通乐器时，这些音照样进谱面：拿分类数当丢弃
        //    数，网页下拉框就会对着一条全是钢琴音的轨写「跳过鼓件」，CLI 的
        //    「旋律 8 音, 鼓件音 8」也把同一批音数了两遍（看着像 16 个音）。
        {
            MidiData dr;
            dr.trackCount = 2;
            dr.division = 480;
            dr.drumNotesByTrack[1] = 8;      // 8 颗音在通道 10 上
            dr.drumDroppedByTrack[1] = 0;    // 一颗都没丢（SysEx 恢复普通乐器）
            for (int i = 0; i < 8; i++) {
                NoteEvent n;
                n.track = 1; n.channel = 9; n.pitch = 60 + i;
                n.startTicks = i * 480L; n.durationTicks = 480;
                dr.notes.push_back(n);
            }
            const auto s1 = trackSummaries(dr);
            check(s1.size() == 2 && s1[1].drumNotes == 8 && s1[1].drumDropped == 0 &&
                  s1[1].notes == 8,
                  "恢复成普通乐器的 ch9 轨：分类数 8 / 丢弃数 0 / 音数 8 各自独立");
            MidiData dq = dr;
            dq.drumDroppedByTrack[1] = 8;
            dq.notes.clear();
            const auto s2 = trackSummaries(dq);
            check(s2[1].drumNotes == 8 && s2[1].drumDropped == 8 && s2[1].notes == 0,
                  "真被丢掉的 ch9 轨：丢弃数 8、音数 0");
            // 解析层同源：默认 ch9 的 2 颗音，分类数与逐颗丢弃数都记 2。
            SmfTrack c5, d5, m5;
            c5.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
            tone(d5, 0, 9, 36); tone(d5, 240, 9, 38);
            tone(m5, 0, 1, 60);
            auto r5 = load({std::move(c5), std::move(d5), std::move(m5)});
            check(r5.first && r5.second.drumNotesByTrack.at(1) == 2 &&
                  r5.second.drumDroppedByTrack.at(1) == 2,
                  "逐颗丢弃数与分类数在解析层同源（默认鼓通道各记 2）");
        }
    }

    // ---- v1.34.0：--track / 网页段落选择的按轨隔离 ----
    // 旧实现只在 main.cpp 末尾按 track 丢音符，歌词 / 力度 / 踏板 / 弯音
    // 事件表仍来自全部轨，而且踏板等语义修正在解析阶段就改过时值了。
    // 这里直接调 loadMidiFromMemory 的 trackFilter 参数，锁住解析层行为。
    {
        auto loadTrack = [](std::vector<SmfTrack> tracks, int track) {
            auto bytes = buildSmf((int)tracks.size(), 480, std::move(tracks));
            MidiData d;
            const bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d,
                                              track >= 0, track);
            return std::make_pair(ok, std::move(d));
        };
        // 两条轨**故意用同一个通道 0**：按 liveChannels 兜底是挡不住串味的，
        // 只有解析阶段真的按轨门控才能把这些事件全隔开。
        auto makeLeak = []() {
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0xFF, 0x03, 0x05, 'V','o','c','a','l'}));
            v[0].at(0, ev({0x90, 60, 100}));
            v[0].at(240, ev({0x80, 60, 0}));
            v[0].at(480, ev({0x90, 62, 100}));
            v[0].at(720, ev({0x80, 62, 0}));
            v[1].at(0, ev({0xFF, 0x03, 0x06, 'G','u','i','t','a','r'}));
            v[1].at(0, ev({0x90, 64, 100}));
            v[1].at(240, ev({0x80, 64, 0}));
            v[1].at(480, ev({0x90, 65, 100}));
            v[1].at(720, ev({0x80, 65, 0}));
            v[1].at(0, ev({0xFF, 0x05, 0x01, 'A'}));
            v[1].at(0, ev({0xB0, 0x0B, 20}));       // CC11
            v[1].at(0, ev({0xB0, 0x07, 20}));       // CC7
            v[1].at(0, ev({0xB0, 0x40, 127}));      // 踏板踩下
            v[1].at(2000, ev({0xB0, 0x40, 0}));     // 踏板抬起
            v[1].at(0, ev({0xE0, 0x7F, 0x7F}));     // 弯音推到顶
            return v;
        };

        // 1) 不指定轨：行为与旧版一致，四音个都在，提示为空
        auto all = loadTrack(makeLeak(), -1);
        check(all.first && all.second.notes.size() == 4 &&
              all.second.selectedTrack == -1 && trackLabel(all.second).empty(),
              "不指定轨时四音个全在、selectedTrack 为 -1、trackLabel 为空");

        // 2) 选轨 0：歌词 / 力度 / 踏板 / 弯音一个都不许串
        auto t0 = loadTrack(makeLeak(), 0);
        check(t0.first && t0.second.notes.size() == 2 &&
              t0.second.notes[0].track == 0 && t0.second.notes[1].track == 0,
              "--track 0 只剩该轨的 2 个音符");
        check(t0.second.midiLyrics.empty() && t0.second.dynamics.empty() &&
              t0.second.pitchBends.empty() && t0.second.pedalEvents == 0,
              "--track 0 隔离掉别轨的歌词 / CC11 / CC7 / 踏板 / 弯音");
        check(t0.second.selectedTrack == 0 && t0.second.trackFilteredNotes == 2 &&
              trackLabel(t0.second).find("轨 0") != std::string::npos,
              "--track 0 记下选中轨与丢弃音符数，trackLabel 如实说明");

        // 3) 选轨 1：该轨自己的歌词 / 力度 / 弯音必须完整保留
        auto t1 = loadTrack(makeLeak(), 1);
        check(t1.first && t1.second.notes.size() == 2 &&
              t1.second.midiLyrics.size() == 1 && !t1.second.dynamics.empty() &&
              t1.second.pitchBends.size() == 1,
              "--track 1 保留该轨自己的歌词 / 力度 / 弯音事件");

        // 4) 踏板在别轨且同通道：选中的轨不该被补长时值
        {
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0x90, 60, 100}));
            v[0].at(120, ev({0x80, 60, 0}));
            v[1].at(0, ev({0xB0, 0x40, 127}));
            v[1].at(1920, ev({0xB0, 0x40, 0}));
            auto full = loadTrack(v, -1);
            auto only = loadTrack(v, 0);
            check(full.second.pedalExtendedNotes > 0 &&
                  only.second.pedalExtendedNotes == 0 && only.second.pedalEvents == 0,
                  "别轨的 CC64 踏板不再给选中轨补长时值");
        }

        // 5) 全局设定写在 conductor 轨：选别的轨也要照常生效
        {
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));   // 120 BPM
            v[0].at(0, ev({0xFF, 0x58, 0x04, 0x03, 0x02, 0x18, 0x08})); // 3/4
            v[0].at(0, ev({0xFF, 0x59, 0x02, 0x02, 0x00}));          // D 大调
            v[0].at(0, ev({0xFF, 0x06, 0x05, 'V','e','r','s','e'}));
            v[1].at(0, ev({0x90, 60, 100}));
            v[1].at(480, ev({0x80, 60, 0}));
            auto r = loadTrack(v, 1);
            check(r.first && r.second.tempoChanges.size() == 1 &&
                  r.second.timeSig.numerator == 3 &&
                  r.second.keySig.sharpsFlats == 2 && r.second.markers.size() == 1,
                  "--track 1 仍读到别轨 conductor 的速度 / 拍号 / 调号 / Marker");
        }

        // 6) RPN 写在 setup 轨：选中的轨仍按 ±12 半音解算弯音
        {
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0xB0, 0x65, 0}));
            v[0].at(0, ev({0xB0, 0x64, 0}));
            v[0].at(0, ev({0xB0, 0x06, 12}));
            v[1].at(0, ev({0xE0, 0x7F, 0x7F}));
            v[1].at(0, ev({0x90, 60, 100}));
            v[1].at(480, ev({0x80, 60, 0}));
            auto r = loadTrack(v, 1);
            check(r.first && r.second.bendRangeEvents == 1 &&
                  r.second.pitchBends.size() == 1 &&
                  std::fabs(r.second.pitchBends[0].range - 12.0) < 1e-6,
                  "--track 1 仍读到别轨 setup 的 RPN ±12 半音");
        }

        // 7) format 2：段数按整份文件报，实际转换轨跟着 --track 改口
        {
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0xFF, 0x03, 0x05, 'S','o','n','g','A'}));
            v[0].at(0, ev({0x90, 60, 100}));
            v[0].at(480, ev({0x80, 60, 0}));
            v[1].at(0, ev({0xFF, 0x03, 0x05, 'S','o','n','g','B'}));
            v[1].at(0, ev({0x90, 67, 100}));
            v[1].at(480, ev({0x80, 67, 0}));
            auto bytes = buildSmfFmt(2, 2, 480, std::move(v));
            MidiData d;
            const bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d, true, 1);
            check(ok && d.format2SequenceCount == 2 && d.format2UsedTrack == 1 &&
                  d.notes.size() == 1 && d.notes[0].track == 1,
                  "format 2 选第 2 段：段数仍是 2、只转换轨 1");
        }
    }
    // -------------------------------------------------------------------
    // 截断 / 损坏 MIDI：MTrk 声明长度 > 文件实际字节，或轨尾只剩半个事件。
    // 旧解析器会越过 d+size 读堆里相邻内存，把垃圾字节当成新事件继续解析，
    // 一份 2 音素材能读出 10 个幻影音符、9 个乱码歌词音节。
    // -------------------------------------------------------------------
    std::cout << "\n测试 MTrk 截断文件的安全解析\n";
    {
        auto makeBase = []() {
            SmfTrack t;
            t.at(0, ev({0xFF, 0x03, 0x05, 'V','o','c','a','l'}));
            t.at(0, ev({0x90, 60, 100}));
            t.at(480, ev({0x80, 60, 0}));
            t.at(480, ev({0x90, 62, 100}));
            t.at(960, ev({0x80, 62, 0}));
            return buildSmf(1, 480, {t});
        };
        auto inflate = [](std::vector<uint8_t> b, std::initializer_list<int> tail,
                          uint32_t extra, int whichTrack = 0) {
            // MThd 固定 14 字节；第 N 轨的长度字段 = 前一轨终点 + 4。
            size_t p = 18;
            if (whichTrack > 0) {
                const uint32_t first = ((uint32_t)b[18] << 24) |
                                       ((uint32_t)b[19] << 16) |
                                       ((uint32_t)b[20] << 8) | (uint32_t)b[21];
                p = 14 + 8 + first + 4;
            }
            const uint32_t len = ((uint32_t)b[p] << 24) | ((uint32_t)b[p+1] << 16) |
                                 ((uint32_t)b[p+2] << 8) | (uint32_t)b[p+3];
            const uint32_t big = len + extra;
            b[p] = (uint8_t)(big >> 24); b[p+1] = (uint8_t)(big >> 16);
            b[p+2] = (uint8_t)(big >> 8);  b[p+3] = (uint8_t)big;
            for (int x : tail) b.push_back((uint8_t)x);
            return b;
        };
        auto parse = [](const std::vector<uint8_t>& b) {
            MidiData d;
            const bool ok = loadMidiFromMemory(b.data(), b.size(), d);
            return std::make_pair(ok, std::move(d));
        };

        {
            auto r = parse(makeBase());
            check(r.first && r.second.notes.size() == 2 &&
                  r.second.truncatedTracks == 0 && r.second.truncatedEvents == 0 &&
                  truncationLabel(r.second).empty(),
                  "正常文件：2 个音、无截断计数、无告警");
        }
        {
            auto r = parse(inflate(makeBase(), {0x00, 0x90, 0x3C}, 200));
            check(r.first && r.second.notes.size() == 2,
                  "轨尾半个 note-on：只读出 2 个真音，不产生幻影音符");
            check(r.second.truncatedTracks == 1 && r.second.truncatedEvents >= 1,
                  "截断计数：1 条轨道越界 + 至少 1 个不完整事件");
            check(truncationLabel(r.second).find("文件数据不完整") == 0,
                  "页眉提示「文件数据不完整」");
            check(r.second.notes.size() == 2 &&
                  r.second.notes[0].pitch == 60 && r.second.notes[0].durationTicks == 480 &&
                  r.second.notes[1].pitch == 62,
                  "截断前的两个音音高 / 时值不受影响");
        }
        {
            // lyric meta 声明 32 字节，实际只剩 3 字节：旧实现读进乱码歌词
            auto r = parse(inflate(makeBase(), {0x00, 0xFF, 0x05, 0x20, 'a','b','c'}, 200));
            check(r.first && r.second.notes.size() == 2 && r.second.midiLyrics.empty(),
                  "被截断的 lyric meta 整条丢弃，不再冒出乱码歌词");
        }
        {
            // SysEx 声明 24 字节，实际只剩 3 字节
            auto r = parse(inflate(makeBase(), {0x00, 0xF0, 0x18, 0x7E, 0x7F, 0x09}, 200));
            check(r.first && r.second.notes.size() == 2 && r.second.sysExEvents == 0,
                  "被截断的 SysEx 整条丢弃，不产生鼓模式误判");
        }
        {
            // 只剩 delta，连状态字节都没有
            auto r = parse(inflate(makeBase(), {0x00}, 200));
            check(r.first && r.second.notes.size() == 2 && r.second.truncatedEvents >= 1,
                  "只剩 delta 的不完整事件停在 buffer 末尾");
        }
        {
            // 1 字节事件（0xC0 program）缺数据字节
            auto r = parse(inflate(makeBase(), {0x00, 0xC0}, 200));
            check(r.first && r.second.notes.size() == 2 &&
                  r.second.programChangeEvents == 0,
                  "缺 program 号的 0xC0 被丢弃，音色时间轴不受污染");
        }
        {
            // 两轨：只有第二轨的长度声明越过文件末尾
            SmfTrack a, b2;
            a.at(0, ev({0x90, 60, 100}));  a.at(480, ev({0x80, 60, 0}));
            b2.at(0, ev({0x90, 64, 100})); b2.at(480, ev({0x80, 64, 0}));
            auto r = parse(inflate(buildSmf(2, 480, {a, b2}),
                                   {0x00, 0x90, 0x3C}, 200, 1));
            check(r.first && r.second.notes.size() == 2 &&
                  r.second.truncatedTracks == 1,
                  "多轨文件：完整轨的音符保留，只有越界轨被截断");
        }
        {
            // 长度字段把残片也算进去了（trkEnd == size），只是这半个事件
            // 本身缺一个数据字节：记不完整事件，但不误报「整份文件被截断」。
            auto r = parse(inflate(makeBase(), {0x00, 0x90, 0x3C}, 3));
            check(r.first && r.second.notes.size() == 2 &&
                  r.second.truncatedTracks == 0 && r.second.truncatedEvents >= 1,
                  "长度字段正确时只记不完整事件，不误报轨道越界");
        }
    }

    // -------------------------------------------------------------------
    // CC66 持音踏板（Sostenuto）：只保持踩下那一刻正按着的键。
    // 与 CC64 的判定方向相反，绝不能把两种踏板合并进一条时间轴。
    // -------------------------------------------------------------------
    std::cout << "\n测试控制器语义：CC66 持音踏板\n";
    {
        auto durOf = [](const MidiData& d, int pitch) -> long {
            for (const auto& n : d.notes)
                if (n.pitch == pitch) return n.durationTicks;
            return -1;
        };
        auto load = [](const std::vector<uint8_t>& bytes, int filter = -1) {
            MidiData d;
            bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d, false, filter);
            return std::make_pair(ok, d);
        };
        auto chord = [](bool sost, bool sustain, int rel1, int rel2) {
            SmfTrack t;
            t.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
            for (int p : {60, 64, 67}) t.at(0, ev({0x90, p, 96}));
            if (sost) t.at(240, ev({0xB0, 0x42, 127}));
            for (int p : {60, 64, 67}) t.at(480, ev({0x80, p, 0x40}));
            t.at(480, ev({0x90, 62, 96}));       // 踩下之后才弹的音
            t.at(960, ev({0x80, 62, 0x40}));
            if (sustain) {
                t.at(600, ev({0xB0, 0x40, 127}));
                t.at(rel2, ev({0xB0, 0x40, 0}));
            }
            if (sost) t.at(rel1, ev({0xB0, 0x42, 0}));
            return t;
        };

        // 1) 基本语义：3 个和弦音被保持到 1920，之后新弹的 D4 仍是 480
        {
            auto b = buildSmf(1, 480, {chord(true, false, 1920, 1920)});
            auto r = load(b);
            const MidiData& d = r.second;
            check(r.first && d.notes.size() == 4, "CC66 基本样本读出 4 个音");
            check(d.sostenutoEvents == 2, "记下 2 个 CC66 事件");
            check(d.sostenutoExtendedNotes == 3, "持音踏板保持 3 个音");
            check(d.pedalEvents == 0 && d.pedalExtendedNotes == 0,
                  "纯 CC66 文件不误算成 CC64 延音踏板");
            check(durOf(d, 60) == 1920 && durOf(d, 64) == 1920 &&
                  durOf(d, 67) == 1920, "踩下时正按着的和弦延到抬起 tick 1920");
            check(durOf(d, 62) == 480, "踩下之后新弹的 D4 仍是 480（不被保持）");
            for (const auto& n : d.notes)
                if (n.pitch == 60)
                    check(n.rawDurationTicks == 480, "rawDurationTicks 仍是按键时长 480");
            check(controllerLabel(d).find("持音踏板") == 0,
                  "页眉诊断写明「持音踏板：保持 3 个音」");
        }

        // 2) 没有 CC66 的同一份文件：四个音全是 480（零回归）
        {
            auto b = buildSmf(1, 480, {chord(false, false, 1920, 1920)});
            auto r = load(b);
            check(r.second.sostenutoEvents == 0 &&
                  r.second.sostenutoExtendedNotes == 0 &&
                  durOf(r.second, 60) == 480 && durOf(r.second, 62) == 480 &&
                  durOf(r.second, 64) == 480 && durOf(r.second, 67) == 480,
                  "无 CC66 的对照样本时值逐字节不变");
        }

        // 3) CC66 与 CC64 同曲叠加：一个只用持音、一个只用延音
        {
            auto b = buildSmf(1, 480, {chord(true, true, 1920, 1920)});
            auto r = load(b);
            const MidiData& d = r.second;
            check(d.sostenutoExtendedNotes == 3 && d.pedalExtendedNotes == 1,
                  "两种踏板各自统计：持音 3 个、延音 1 个");
            check(durOf(d, 60) == 1920 && durOf(d, 62) == 1440,
                  "和弦由 CC66 延到 1920，D4 由 CC64 从 480 延到 1920（1440）");
            check(controllerLabel(d).find("持音踏板") != std::string::npos &&
                  controllerLabel(d).find("延音踏板") != std::string::npos,
                  "页眉同时报出两种踏板");
        }

        // 4) 迟滞：127→50→0 的 50 落在死区，音延到真正的 960 释放点
        {
            SmfTrack t;
            t.at(0, ev({0xB0, 0x42, 127}));
            t.at(480, ev({0xB0, 0x42, 50}));
            t.at(960, ev({0xB0, 0x42, 0}));
            t.at(0, ev({0x90, 60, 96}));
            t.at(120, ev({0x80, 60, 0x40}));
            auto b = buildSmf(1, 480, {t});
            auto r = load(b);
            check(r.second.notes.size() == 1 && r.second.notes[0].durationTicks == 960,
                  "CC66 也走迟滞：死区 50 不提前抬起，延到 960");
        }
        {
            SmfTrack t;
            t.at(0, ev({0xB0, 0x42, 127}));
            t.at(480, ev({0xB0, 0x42, 20}));
            t.at(960, ev({0xB0, 0x42, 0}));
            t.at(0, ev({0x90, 60, 96}));
            t.at(120, ev({0x80, 60, 0x40}));
            auto b = buildSmf(1, 480, {t});
            auto r = load(b);
            check(r.second.notes.size() == 1 && r.second.notes[0].durationTicks == 480,
                  "CC66 死区下方的 20 仍是真正的抬起（延到 480）");
        }

        // 5) 通道隔离：ch0 踩 CC66，ch1 的音不能被保持
        {
            SmfTrack t;
            t.at(0, ev({0x90, 60, 96}));   t.at(120, ev({0x80, 60, 0x40}));
            t.at(0, ev({0x91, 64, 96}));   t.at(120, ev({0x81, 64, 0x40}));
            t.at(60, ev({0xB0, 0x42, 127}));
            t.at(960, ev({0xB0, 0x42, 0}));
            auto b = buildSmf(1, 480, {t});
            auto r = load(b);
            check(durOf(r.second, 60) == 960 && durOf(r.second, 64) == 120,
                  "CC66 按逻辑通道隔离：ch0 保持、ch1 不变");
        }

        // 6) 同键重新击打：被保持的音也要在重击处断开
        {
            SmfTrack t;
            t.at(0, ev({0x90, 60, 96}));   t.at(120, ev({0x80, 60, 0x40}));
            t.at(60, ev({0xB0, 0x42, 127}));
            t.at(960, ev({0x90, 60, 96})); t.at(1080, ev({0x80, 60, 0x40}));
            t.at(1920, ev({0xB0, 0x42, 0}));
            auto b = buildSmf(1, 480, {t});
            auto r = load(b);
            check(r.second.notes.size() == 2 &&
                  r.second.notes[0].durationTicks == 960 &&
                  r.second.notes[1].durationTicks == 120,
                  "同键重击把 CC66 保持音截到重击点");
        }

        // 7) 强制清音 CC123：优先于踏板，把保持音截到清音点
        {
            SmfTrack t;
            t.at(0, ev({0x90, 60, 96}));   t.at(120, ev({0x80, 60, 0x40}));
            t.at(60, ev({0xB0, 0x42, 127}));
            t.at(960, ev({0xB0, 0x7B, 0}));
            t.at(1920, ev({0xB0, 0x42, 0}));
            auto b = buildSmf(1, 480, {t});
            auto r = load(b);
            check(r.second.notes.size() == 1 &&
                  r.second.notes[0].durationTicks == 960 &&
                  r.second.allNotesOffEvents == 1,
                  "CC123 把 CC66 保持音截到清音点");
        }

        // 8) 到曲尾都没抬踏板：用最后一个音符的结尾收束，不无限拖长
        {
            SmfTrack t;
            t.at(0, ev({0x90, 60, 96}));   t.at(120, ev({0x80, 60, 0x40}));
            t.at(60, ev({0xB0, 0x42, 127}));
            t.at(960, ev({0x90, 64, 96})); t.at(1440, ev({0x80, 64, 0x40}));
            auto b = buildSmf(1, 480, {t});
            auto r = load(b);
            check(durOf(r.second, 60) == 1440 && durOf(r.second, 64) == 480,
                  "未抬起的 CC66 用 maxTick 1440 收束");
        }

        // 9) 写在别轨的 CC66 仍然按全文件时间轴生效；--track 0 则隔离掉
        {
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0x90, 60, 96}));
            v[0].at(120, ev({0x80, 60, 0x40}));
            v[1].at(60, ev({0xB0, 0x42, 127}));
            v[1].at(1920, ev({0xB0, 0x42, 0}));
            auto b = buildSmf(2, 480, v);
            auto full = load(b, -1);
            auto only = load(b, 0);
            check(full.second.sostenutoExtendedNotes == 1 &&
                  full.second.notes[0].durationTicks == 1920,
                  "别轨的 CC66 按全文件时间轴生效");
            check(only.second.sostenutoEvents == 0 &&
                  only.second.sostenutoExtendedNotes == 0 &&
                  only.second.notes.size() == 1 &&
                  only.second.notes[0].durationTicks == 120,
                  "--track 0 隔离掉别轨的 CC66，不补长选中轨");
        }
    }


    std::cout << "\n测试渐强渐弱记号的通道归属 (v1.40.0)\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        for (int i = 0; i < 8; i++) {
            NoteEvent n;
            n.startTicks = i * 480;
            n.durationTicks = 480;
            n.rawDurationTicks = 480;
            n.pitch = 60 + (i % 4);
            n.track = 0;
            n.channel = 0;
            n.velocity = 96;
            d.notes.push_back(n);
        }
        NoteEvent bass;
        bass.startTicks = 0;
        bass.durationTicks = 3840;
        bass.rawDurationTicks = 3840;
        bass.pitch = 48;
        bass.track = 1;
        bass.channel = 1;
        bass.velocity = 64;
        d.notes.push_back(bass);

        // ch0 旋律渐弱、ch1 伴奏渐强，两条曲线的起点与终点都落在同一 tick。
        // 旧实现把这两条 wedge 合并进一个 ExpressionMark，后写覆盖先写，
        // 于是旋律谱会印 [cresc.]，力度档位却写 [ff]→[pp]，自相矛盾。
        const int down[7] = {120, 100, 80, 60, 40, 20, 10};
        const int up[7]   = {20, 40, 60, 80, 100, 120, 127};
        for (int i = 0; i < 7; i++) {
            d.dynamics.push_back({i * 240, down[i], 0});
            d.dynamics.push_back({i * 240, up[i], 1});
        }
        d.markers.push_back({0, "Verse"});

        ExpressionMap e(d);
        check(e.crescendoCount() == 1 && e.diminuendoCount() == 1,
              "两条通道的渐变各自识别出来");
        auto hasWedge = [](const std::vector<ExpressionMark>& v, int w) {
            for (const auto& m : v) if (m.wedge == w) return true;
            return false;
        };
        auto hasSection = [](const std::vector<ExpressionMark>& v,
                             const std::string& s) {
            for (const auto& m : v) if (m.section == s) return true;
            return false;
        };
        const auto mel = e.inRange(0, 1920, 0);
        const auto acc = e.inRange(0, 1920, 1);
        const auto all = e.inRange(0, 1920);
        check(hasWedge(mel, -1) && !hasWedge(mel, +1),
              "旋律通道只拿到渐弱，伴奏的渐强不再串进来");
        check(hasWedge(acc, +1) && !hasWedge(acc, -1),
              "伴奏通道只拿到自己的渐强");
        check(hasWedge(all, +1) && hasWedge(all, -1),
              "同 tick 的相反渐变分列，不再在合并时互相覆盖");
        check(hasSection(mel, "Verse") && hasSection(acc, "Verse"),
              "全局段落名对每个通道都可见");
        check(all.size() >= mel.size() && all.size() >= acc.size(),
              "不传通道时保留全量语义（向后兼容）");
        check(e.dynamicAt(0, 0) == "ff" && e.dynamicAt(0, 1) == "p",
              "力度档位仍按通道取，与渐变归属一致");
        check(e.inRange(2880, 3360, 0).empty(),
              "inRange 的区间边界不受通道参数影响");
        bool sectionFirst = true, sawChannel = false;
        for (const auto& m : all) {
            if (m.channel >= 0) sawChannel = true;
            else if (sawChannel) sectionFirst = false;
        }
        check(sectionFirst, "全局段落名排在通道级标记之前（旧输出顺序不变）");
    }
    // -------------------------------------------------------------------
    // CC67 软踏板（Soft Pedal）：只衰减踩下期间起音音符的 velocity，
    // 不动时值，也不改 CC11 / CC7 力度表。与 CC64/CC66 共用迟滞配对。
    // -------------------------------------------------------------------
    // -------------------------------------------------------------------
    // v1.43.0：通道级楔形记号不再只印第一声部。三个输出层原先分别用
    // if (chords) / if (showTempo) / if (partIdx == 1) 把 wedge 和全局
    // 段落名一起门控住，第二轨（或同轨第二声部）的 cresc. 整条丢失。
    // 输出层取标记的口径统一为 dominantChannel(该声部音符)。
    // -------------------------------------------------------------------
    std::cout << "\n测试声部主导通道与逐声部楔形记号 (v1.43.0)\n";
    {
        auto occurrences = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        {
            // 主导通道：音符数最多者胜出，并列时取最早出现的通道
            std::vector<NoteEvent> v;
            NoteEvent n;
            n.track = 0; n.pitch = 48; n.startTicks = 0; n.startSeconds = 0;
            n.durationTicks = 1920; n.durationSeconds = 2.0; n.velocity = 64;
            n.channel = 1;                       // 低音伴奏排在最前
            v.push_back(n);
            n.channel = 0; n.pitch = 60; n.durationTicks = 480;
            n.durationSeconds = 0.5;
            for (int i = 0; i < 3; i++) {
                n.startTicks = i * 480; n.startSeconds = i * 0.5;
                v.push_back(n);
            }
            check(dominantChannel(v) == 0,
                  "主导通道取音符数最多的通道，不是 ns.front().channel");
            std::vector<NoteEvent> tied;
            n.channel = 5; tied.push_back(n);
            n.channel = 2; tied.push_back(n);
            check(dominantChannel(tied) == 5, "并列时取最早出现的通道");
            std::vector<NoteEvent> none;
            check(dominantChannel(none) == -1, "空声部返回 -1（不过滤）");
        }
        {
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.tempoChanges.push_back({0, 120.0});
            d.trackNames[0] = "Vocal";
            d.trackNames[1] = "Pad";
            d.markers.push_back({0, "Verse"});
            NoteEvent m;
            m.track = 0; m.channel = 0; m.velocity = 96;
            m.durationTicks = 480; m.durationSeconds = 0.5;
            for (int i = 0; i < 8; i++) {
                m.pitch = 60 + (i % 4);
                m.startTicks = i * 480; m.startSeconds = i * 0.5;
                d.notes.push_back(m);
            }
            NoteEvent p = m;
            p.track = 1; p.channel = 1; p.pitch = 48; p.velocity = 64;
            p.durationTicks = 1920; p.durationSeconds = 2.0;
            p.startTicks = 0; p.startSeconds = 0.0;
            d.notes.push_back(p);
            p.startTicks = 1920; p.startSeconds = 2.0;
            d.notes.push_back(p);
            const int down[7] = {120, 100, 80, 60, 40, 20, 10};
            const int up[7]   = {20, 40, 60, 80, 100, 120, 127};
            for (int i = 0; i < 7; i++) {
                d.dynamics.push_back({i * 240, down[i], 0});
                d.dynamics.push_back({i * 240, up[i], 1});
            }
            KeyEstimate key{0, true};
            const std::string jp = formatJianpu(d, key);
            const size_t iV = jp.find("[Vocal]");
            const size_t iP = jp.find("[Pad]");
            check(iV != std::string::npos && iP != std::string::npos && iP > iV,
                  "两条独立轨各占一行谱");
            const std::string lineV = jp.substr(iV, iP - iV);
            const std::string lineP = jp.substr(iP);
            check(lineV.find("[dim.]") != std::string::npos &&
                  lineV.find("[cresc.]") == std::string::npos,
                  "文本谱 Vocal 行只印自己通道的渐弱");
            check(lineP.find("[cresc.]") != std::string::npos &&
                  lineP.find("[dim.]") == std::string::npos,
                  "文本谱 Pad 行补印自己通道的渐强（旧版整条丢失）");
            check(occurrences(jp, "[Verse]") == 1,
                  "全局段落名只印一次，不跟着第二行谱重复");

            const std::string xml = renderMusicXml(d, key);
            const size_t p1 = xml.find("<part id=\"P1\"");
            const size_t p2 = xml.find("<part id=\"P2\"");
            check(p1 != std::string::npos && p2 != std::string::npos && p2 > p1,
                  "MusicXML 写成两个 part");
            const std::string part1 = xml.substr(p1, p2 - p1);
            const std::string part2 = xml.substr(p2);
            check(part1.find("diminuendo") != std::string::npos &&
                  part1.find("crescendo") == std::string::npos,
                  "MusicXML P1 只写旋律通道的渐弱");
            check(part2.find("crescendo") != std::string::npos &&
                  part2.find("diminuendo") == std::string::npos,
                  "MusicXML P2 补写伴奏通道的渐强（旧版整条丢失）");
            check(occurrences(xml, "<words>Verse</words>") == 1,
                  "MusicXML 全局段落名只写一次");
        }
    }
    std::cout << "\n测试控制器语义：CC67 软踏板 (v1.41.0)\n";
    {
        auto load = [](const std::vector<uint8_t>& bytes, int filter = -1, double scale = -1.0) {
            MidiData d;
            if (scale >= 0.0) d.softPedalScale = scale;
            bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d, false, filter);
            return std::make_pair(ok, d);
        };
        auto velOf = [](const MidiData& d, long tick) -> int {
            for (const auto& n : d.notes)
                if (n.startTicks == tick) return n.velocity;
            return -1;
        };
        auto durOf = [](const MidiData& d, long tick) -> long {
            for (const auto& n : d.notes)
                if (n.startTicks == tick) return n.durationTicks;
            return -1;
        };
        const int vels[8] = {60, 110, 60, 110, 60, 60, 60, 60};
        auto melody = [&](bool soft, int softCh = 0, int deadZone = -1,
                          bool release = true) {
            SmfTrack t;
            t.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));
            if (soft) t.at(1200, ev({0xB0 | softCh, 0x43, 127}));
            if (deadZone >= 0) t.at(1500, ev({0xB0 | softCh, 0x43, deadZone}));
            if (soft && release) t.at(2000, ev({0xB0 | softCh, 0x43, 0}));
            for (int i = 0; i < 8; i++) {
                t.at(i * 480, ev({0x90, 60 + i, vels[i]}));
                t.at(i * 480 + 400, ev({0x80, 60 + i, 0x40}));
            }
            return t;
        };

        // 1) 基本语义：区间内起音的 2 个音力度 ×0.7，时值一个都不动
        {
            auto b = buildSmf(1, 480, {melody(true)});
            auto r = load(b);
            const MidiData& d = r.second;
            check(r.first && d.notes.size() == 8, "CC67 样本读出 8 个音");
            check(d.softPedalEvents == 2, "记下 2 个 CC67 事件");
            check(d.softPedalNotes == 2, "只有踩下区间内起音的 2 个音被衰减");
            check(velOf(d, 1440) == 77 && velOf(d, 1920) == 42,
                  "110→77、60→42（×0.7 四舍五入）");
            check(velOf(d, 480) == 110 && velOf(d, 0) == 60,
                  "区间外的强音与弱音力度原样保留");
            check(durOf(d, 1440) == 400 && durOf(d, 480) == 400,
                  "软踏板不改按键时值");
            check(d.pedalEvents == 0 && d.sostenutoEvents == 0 &&
                  d.pedalExtendedNotes == 0 && d.sostenutoExtendedNotes == 0,
                  "纯 CC67 不误算成 CC64 / CC66");
            check(controllerLabel(d).find("软踏板") == 0,
                  "页眉诊断写明「软踏板：衰减 ... 个音的力度」");
            check(d.dynamics.empty(), "CC11 / CC7 力度表不被软踏板改写");
        }
        // 2) 没有 CC67 的同一份文件：力度逐字节不变（零回归）
        {
            auto b = buildSmf(1, 480, {melody(false)});
            auto r = load(b);
            const MidiData& d = r.second;
            check(d.softPedalEvents == 0 && d.softPedalNotes == 0,
                  "无 CC67 时不记任何软踏板统计（零回归）");
            check(velOf(d, 1440) == 110 && velOf(d, 1920) == 60 &&
                  velOf(d, 480) == 110, "无 CC67 的对照样本力度逐字节不变");
            check(controllerLabel(d).find("软踏板") == std::string::npos,
                  "无 CC67 时诊断不出现软踏板");
        }
        // 3) 通道隔离：ch1 踩 CC67 不该衰减 ch0 的音
        {
            auto b = buildSmf(1, 480, {melody(true, 1)});
            auto r = load(b);
            check(r.second.softPedalNotes == 0 && velOf(r.second, 1440) == 110,
                  "CC67 按逻辑通道隔离：ch1 的踏板不影响 ch0");
        }
        // 4) 迟滞：33..63 保持前态，<=32 才真的抬起
        {
            auto bh = buildSmf(1, 480, {melody(true, 0, 50)});
            auto rh = load(bh);
            check(rh.second.softPedalNotes == 2 && velOf(rh.second, 1440) == 77,
                  "CC67 也走迟滞：死区 50 不提前抬踏板");
            auto bl = buildSmf(1, 480, {melody(true, 0, 20)});
            auto rl = load(bl);
            check(rl.second.softPedalNotes == 1 && velOf(rl.second, 1920) == 60,
                  "死区下方的 20 是真抬起，之后的音不再衰减");
        }
        // 5) 到曲尾都没抬：用 maxTick 收束，不能让衰减无限延续
        {
            auto b = buildSmf(1, 480, {melody(true, 0, -1, false)});
            auto r = load(b);
            check(r.second.softPedalNotes == 5,
                  "未抬起的 CC67 用最后一个音的结尾收束（5 个音）");
        }
        // 6) 别轨的 CC67 按全文件时间轴生效；--track 0 则隔离掉
        {
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0x90, 60, 110}));
            v[0].at(400, ev({0x80, 60, 0x40}));
            v[1].at(0, ev({0xB0, 0x43, 127}));
            v[1].at(2000, ev({0xB0, 0x43, 0}));
            auto b = buildSmf(2, 480, v);
            auto full = load(b, -1);
            auto only = load(b, 0);
            check(full.second.softPedalNotes == 1 &&
                  full.second.notes[0].velocity == 77,
                  "别轨的 CC67 按全文件时间轴生效");
            check(only.second.softPedalEvents == 0 &&
                  only.second.softPedalNotes == 0 &&
                  only.second.notes.size() == 1 &&
                  only.second.notes[0].velocity == 110,
                  "--track 0 隔离掉别轨的 CC67");
        }
        // 7) 与 CC64 同曲：一个只改力度，一个只改时值，互不干扰
        {
            SmfTrack t = melody(true);
            t.at(600, ev({0xB0, 0x40, 127}));
            t.at(1920, ev({0xB0, 0x40, 0}));
            auto b = buildSmf(1, 480, {t});
            auto r = load(b);
            check(r.second.softPedalNotes == 2 &&
                  r.second.pedalExtendedNotes >= 1 &&
                  velOf(r.second, 1440) == 77,
                  "CC67 与 CC64 同曲时各管各的：力度 / 时值分开");
        }
        // 8) 力度下限：vel=1 已在地板，不再重复记软踏板、也不出现 0 力度
        {
            SmfTrack t;
            t.at(0, ev({0xB0, 0x43, 127}));
            t.at(0, ev({0x90, 60, 1}));
            t.at(400, ev({0x80, 60, 0x40}));
            t.at(480, ev({0xB0, 0x43, 0}));
            auto b = buildSmf(1, 480, {t});
            auto r = load(b);
            check(r.second.notes[0].velocity == 1 &&
                  r.second.softPedalNotes == 0,
                  "velocity 已是下限(1)不衰减、不记软踏板，绝不出现 0 力度");
        }
        // 9) 系数可配：scale=1.0 不衰减（还原被强制压暗的弱奏曲）
        {
            auto b = buildSmf(1, 480, {melody(true)});
            auto r = load(b, -1, 1.0);
            const MidiData& d = r.second;
            check(d.softPedalEvents == 2 && d.softPedalNotes == 0,
                  "scale=1.0 仍记 CC67 事件，但不衰减任何音符");
            check(velOf(d, 1440) == 110 && velOf(d, 1920) == 60,
                  "scale=1.0 力度逐字节还原（×1.0）");
            check(controllerLabel(d).find("软踏板") == std::string::npos,
                  "scale=1.0 没有实际衰减时诊断不报软踏板");
        }
        // 10) scale=0.5 半衰减：110→55、60→30（整数公式零漂移）
        {
            auto b = buildSmf(1, 480, {melody(true)});
            auto r = load(b, -1, 0.5);
            const MidiData& d = r.second;
            check(d.softPedalNotes == 2,
                  "scale=0.5 仍衰减区间内起音的 2 个音");
            check(velOf(d, 1440) == 55 && velOf(d, 1920) == 30,
                  "110→55、60→30（×0.5 四舍五入，纯整数公式）");
        }
        // 11) scale=0.0 完全关闭：连事件计数都归零，谱面彻底不体现软踏板
        {
            auto b = buildSmf(1, 480, {melody(true)});
            auto r = load(b, -1, 0.0);
            const MidiData& d = r.second;
            check(d.softPedalEvents == 0 && d.softPedalNotes == 0,
                  "scale=0.0 = --no-soft-pedal，软踏板完全关闭");
            check(velOf(d, 1440) == 110 && velOf(d, 1920) == 60,
                  "关闭后区间内的音力度原样保留");
            check(controllerLabel(d).find("软踏板") == std::string::npos,
                  "关闭后诊断不出现软踏板");
        }
    }

    // -------------------------------------------------------------------
    // SMF chunk 级边界重同步：轨间私有块、MTrk 长度少写 / 多写。
    // 旧实现的 while 要求每个 chunk 都是 MTrk，且轨尾强制 pos = trkEnd；
    // 任一处失准就停掉整个循环，后面整条旋律轨丢失（CLI 退出码 3），
    // 或多写时把下一轨的字节当成本轨事件读出幻影音符。
    // -------------------------------------------------------------------
    std::cout << "\n测试 SMF chunk 级边界重同步\n";
    {
        auto twoTracks = []() {
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
            v[0].at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
            v[1].at(0, ev({0xFF, 0x03, 0x06, 'M','e','l','o','d','y'}));
            v[1].at(0, ev({0x90, 60, 100}));
            v[1].at(480, ev({0x80, 60, 0}));
            v[1].at(480, ev({0x90, 62, 100}));
            v[1].at(960, ev({0x80, 62, 0}));
            return buildSmf(2, 480, std::move(v));
        };
        auto lenAt = [](const std::vector<uint8_t>& b, size_t p) {
            return (uint32_t(b[p]) << 24) | (uint32_t(b[p+1]) << 16) |
                   (uint32_t(b[p+2]) << 8) | uint32_t(b[p+3]);
        };
        auto putLenAt = [](std::vector<uint8_t>& b, size_t p, uint32_t v) {
            b[p] = uint8_t(v >> 24); b[p+1] = uint8_t(v >> 16);
            b[p+2] = uint8_t(v >> 8); b[p+3] = uint8_t(v);
        };
        auto privChunk = [](const char* id, std::vector<uint8_t> payload) {
            std::vector<uint8_t> c;
            for (int i = 0; i < 4; ++i) c.push_back((uint8_t)id[i]);
            put32(c, (uint32_t)payload.size());
            c.insert(c.end(), payload.begin(), payload.end());
            return c;
        };
        auto parse = [](const std::vector<uint8_t>& b) {
            MidiData d;
            const bool ok = loadMidiFromMemory(b.data(), b.size(), d);
            return std::make_pair(ok, std::move(d));
        };

        {
            auto r = parse(twoTracks());
            check(r.first && r.second.notes.size() == 2 &&
                  r.second.skippedChunks == 0 && r.second.resyncedTracks == 0 &&
                  truncationLabel(r.second).empty(),
                  "合法两轨：2 个音、无 chunk 修复计数、无告警");
        }
        {
            auto b = twoTracks();
            auto c = privChunk("XFIH", {1, 2, 3, 4});
            b.insert(b.begin() + 14, c.begin(), c.end());
            auto r = parse(b);
            check(r.second.notes.size() == 2 && r.second.skippedChunks == 1 &&
                  r.second.resyncedTracks == 0,
                  "MThd 后的私有 chunk 被跳过，旋律轨照常读出");
            check(truncationLabel(r.second).find("非 MTrk 扩展块") != std::string::npos,
                  "页眉写明跳过了非 MTrk 扩展块");
        }
        {
            auto b = twoTracks();
            const size_t p = 14 + 8 + lenAt(b, 18);
            auto c = privChunk("XFIH", {0xAA, 0xBB, 0xCC, 0xDD});
            b.insert(b.begin() + p, c.begin(), c.end());
            auto r = parse(b);
            check(r.second.notes.size() == 2 && r.second.skippedChunks == 1 &&
                  r.second.resyncedTracks == 0,
                  "两轨之间的私有 chunk 被跳过，旋律轨照常读出");
        }
        {
            auto b = twoTracks();
            const size_t p = 14 + 8 + lenAt(b, 18);
            auto c2 = privChunk("meta", {9});
            b.insert(b.begin() + p, c2.begin(), c2.end());
            auto c1 = privChunk("XFIH", {1, 2});
            b.insert(b.begin() + 14, c1.begin(), c1.end());
            auto r = parse(b);
            check(r.second.notes.size() == 2 && r.second.skippedChunks == 2,
                  "连续两个私有 chunk 都按声明长度跳过");
        }
        for (int delta : {-4, -12}) {
            auto b = twoTracks();
            putLenAt(b, 18, (uint32_t)((int64_t)lenAt(b, 18) + delta));
            auto r = parse(b);
            check(r.second.notes.size() == 2 && r.second.resyncedTracks == 1 &&
                  r.second.truncatedTracks == 0,
                  "首轨长度少写 " + std::to_string(-delta) +
                  " 字节：按 EOT 锚点重同步，旋律轨不丢");
        }
        {
            auto b = twoTracks();
            putLenAt(b, 18, (uint32_t)(b.size() - 22));  // 声明到 EOF，吞掉下一轨
            auto r = parse(b);
            check(r.second.notes.size() == 2 && r.second.resyncedTracks == 1,
                  "首轨长度多写吞掉下一轨：边界收紧，不读幻影音符");
            check(truncationLabel(r.second).find("重同步") != std::string::npos,
                  "页眉写明轨道边界已重同步");
        }
        {
            auto b = twoTracks();
            putLenAt(b, 18, lenAt(b, 18) - 4);
            MidiData d;
            const bool ok = loadMidiFromMemory(b.data(), b.size(), d, false, 1);
            check(ok && d.notes.size() == 2 && d.resyncedTracks == 1,
                  "--track 1 选中的轨在边界重同步后仍完整");
        }
        {
            // 歌词里的字面 "MTrk" 不能被当成轨头（缺 EOT 前缀 + 长度不可信）
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
            v[1].at(0, ev({0xFF, 0x05, 19,
                           'M','T','r','k',' ','i','s',' ','n','o','t',' ',
                           'a',' ','c','h','u','n','k'}));
            v[1].at(0, ev({0x90, 60, 100}));
            v[1].at(480, ev({0x80, 60, 0}));
            auto b = buildSmf(2, 480, std::move(v));
            auto r = parse(b);
            check(r.second.notes.size() == 1 && r.second.resyncedTracks == 0 &&
                  r.second.skippedChunks == 0,
                  "歌词里出现字面 MTrk 不会被误判成新轨头");
        }
        {
            // SysEx 数据同理：里面出现 MTrk 也不能切轨
            std::vector<SmfTrack> v(2);
            v[0].at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
            v[1].at(0, ev({0xF0, 6, 'M','T','r','k', 0x7E, 0xF7}));
            v[1].at(0, ev({0x90, 60, 100}));
            v[1].at(480, ev({0x80, 60, 0}));
            auto b = buildSmf(2, 480, std::move(v));
            auto r = parse(b);
            check(r.second.notes.size() == 1 && r.second.resyncedTracks == 0,
                  "SysEx 里出现字面 MTrk 不会被误判成新轨头");
        }
        {
            // v1.38 的真·截断不能被误报成「长度字段失准」
            std::vector<SmfTrack> v(1);
            v[0].at(0, ev({0x90, 60, 100}));
            v[0].at(480, ev({0x80, 60, 0}));
            auto b = buildSmf(1, 480, std::move(v));
            putLenAt(b, 18, lenAt(b, 18) + 200);
            auto r = parse(b);
            check(r.second.truncatedTracks == 1 && r.second.resyncedTracks == 0,
                  "真·截断文件仍按 v1.38 硬边界处理，不算 chunk 修复");
            check(truncationLabel(r.second).find("文件数据不完整") == 0,
                  "截断告警文案保持原样");
        }
        {
            // 截断 + 私有块同时出现：两段提示都要给全
            std::vector<SmfTrack> v(1);
            v[0].at(0, ev({0x90, 60, 100}));
            v[0].at(480, ev({0x80, 60, 0}));
            auto b = buildSmf(1, 480, std::move(v));
            putLenAt(b, 18, lenAt(b, 18) + 200);
            auto c = privChunk("XFIH", {1, 2, 3, 4});
            b.insert(b.begin() + 14, c.begin(), c.end());
            auto r = parse(b);
            const std::string lab = truncationLabel(r.second);
            check(r.second.truncatedTracks == 1 && r.second.skippedChunks == 1 &&
                  lab.find("文件数据不完整") == 0 &&
                  lab.find("非 MTrk 扩展块") != std::string::npos,
                  "截断与私有块同时存在时两段提示都保留");
        }
        {
            // v1.44.0：长度字段荒谬地大（越过文件末尾）不等于文件被截断。
            // 只要后面还有 EOT 锚定的完整 MTrk，就该按真实边界切开。
            auto b = twoTracks();              // 2 轨，第二轨 2 个音
            putLenAt(b, 18, 0x00010000u);      // 首轨声明 65536 字节
            auto r = parse(b);
            check(r.first && r.second.notes.size() == 2,
                  "越界长度字段：后续旋律轨的 2 个音照常读出");
            check(r.second.truncatedTracks == 0 && r.second.truncatedEvents == 0,
                  "越界长度字段：不再误判成文件数据被截断");
            check(r.second.resyncedTracks == 1,
                  "越界长度字段：记一次轨道边界重同步");
            const std::string lab = truncationLabel(r.second);
            check(lab.find("文件结构提示") == 0 &&
                  lab.find("重同步 1 条轨道边界") != std::string::npos &&
                  lab.find("文件数据不完整") == std::string::npos,
                  "越界长度字段：页眉只报结构修复，不报数据不完整");
        }
        {
            // 三轨 + 首轨越界：重同步后第二、第三轨仍要独立成轨
            std::vector<SmfTrack> v(3);
            v[0].at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
            v[1].at(0, ev({0x90, 60, 100}));
            v[1].at(480, ev({0x80, 60, 0}));
            v[2].at(0, ev({0x90, 64, 100}));
            v[2].at(480, ev({0x80, 64, 0}));
            auto b = buildSmf(3, 480, std::move(v));
            putLenAt(b, 18, 0x00010000u);
            auto r = parse(b);
            check(r.first && r.second.notes.size() == 2,
                  "三轨首轨越界：后续两轨的音都读到");
            check(r.second.resyncedTracks == 1 && r.second.truncatedTracks == 0,
                  "三轨首轨越界：只重同步一次，不算截断");
            check(r.second.notes[0].track == 1 && r.second.notes[1].track == 2,
                  "三轨首轨越界：音符仍各自归属第 1 / 第 2 轨");
        }
        {
            // 后续轨头长度也不可信时锚点校验失败，仍按真·截断硬边界处理
            auto b = twoTracks();
            const uint32_t realLen = lenAt(b, 18);
            const size_t p2 = 14 + 8 + realLen;   // 第二轨 "MTrk" 的起点
            putLenAt(b, p2 + 4, 0x00010000u);
            putLenAt(b, 18, 0x00010000u);
            auto r = parse(b);
            check(r.second.truncatedTracks == 1 && r.second.resyncedTracks == 0,
                  "后续轨头长度也不可信：仍按 v1.38 真·截断处理");
        }
    }

    // -------------------------------------------------------------------
    // v1.45.0：MusicXML 一个 part 里的多个 <voice> 各自写 direction。
    // 旧实现整份 part 只取一个主导通道，副声部的 crescendo 与 p→ff 全丢；
    // 修复后按 splitVoices 分组各算一次 dominantChannel，direction 带
    // <voice> 归属、wedge number 按声部递增；单声部输出仍逐字节不变。
    // -------------------------------------------------------------------
    std::cout << "\n测试 MusicXML 逐声部 direction (v1.45.0)\n";
    {
        auto occurrences = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        const int up[7]   = {20, 40, 60, 80, 100, 120, 127};
        const int down[7] = {120, 100, 80, 60, 40, 20, 10};
        const int mid[7]  = {30, 45, 60, 75, 90, 105, 120};
        const KeyEstimate key{0, true};

        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Piano";
        d.markers.push_back({0, "Verse"});
        NoteEvent n;
        n.track = 0; n.velocity = 96;
        n.startSeconds = 0; n.durationSeconds = 0.5;
        for (int i = 0; i < 8; i++) {
            n.channel = 0; n.pitch = 76 + (i % 4);
            n.startTicks = i * 480; n.durationTicks = 480;
            d.notes.push_back(n);
        }
        n.channel = 1; n.pitch = 60; n.durationTicks = 1920;
        n.startTicks = 0; d.notes.push_back(n);
        n.pitch = 62; n.startTicks = 1920; d.notes.push_back(n);
        n.channel = 2; n.pitch = 48; n.durationTicks = 3840;
        n.startTicks = 0; d.notes.push_back(n);
        for (int i = 0; i < 7; i++) {
            d.dynamics.push_back({i * 240, up[i], 0});
            d.dynamics.push_back({i * 240, down[i], 1});
            d.dynamics.push_back({i * 240, mid[i], 2});
        }
        const std::string xml = renderMusicXml(d, key);
        check(occurrences(xml, "crescendo") == 2 &&
              occurrences(xml, "diminuendo") == 1,
              "三个声部各自写出渐强 / 渐弱，副声部不再丢失");
        check(xml.find("number=\"3\"") != std::string::npos,
              "wedge number 按声部递增，两个渐强不抢同一个编号");
        check(xml.find("        <voice>3</voice>") != std::string::npos,
              "direction 带 <voice>3 归属");
        check(occurrences(xml, "<words>Verse</words>") == 1,
              "全局段落名仍只写一次");

        // 单声部零回归：direction 里不该出现缩进的 <voice> 子元素
        MidiData one;
        one.division = 480;
        one.timeSig.valid = true;
        one.tempoChanges.push_back({0, 120.0});
        one.trackNames[0] = "Piano";
        one.markers.push_back({0, "Verse"});
        NoteEvent m;
        m.track = 0; m.channel = 0; m.velocity = 96;
        m.startSeconds = 0; m.durationSeconds = 0.5;
        m.durationTicks = 480;
        for (int i = 0; i < 8; i++) {
            m.pitch = 60 + (i % 4); m.startTicks = i * 480;
            one.notes.push_back(m);
        }
        for (int i = 0; i < 7; i++)
            one.dynamics.push_back({i * 240, up[i], 0});
        const std::string oneXml = renderMusicXml(one, key);
        check(occurrences(oneXml, "        <voice>") == 0,
              "单声部 part 的 direction 保持旧版逐字节输出");
    }

    // -------------------------------------------------------------------
    // 声部整小节没音时，direction 不许声明一条空时间线（v1.209.0）
    // `--pickup 2` 把 xml_structure.mid 的第 1 小节截成弱起后，左手的 mp 落在
    // 只有右手音符的小节里，旧写法仍写 <voice>2</voice><staff>2</staff>；
    // v1.207 才加的自检判据当场报红。这里用可直接构造的 MidiData 复现：
    // 弱起两拍，右手在弱起小节就进，左手 tick 960 才进，两通道都在 tick 0
    // 有力度事件。
    // -------------------------------------------------------------------
    {
        auto occurrences = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        const KeyEstimate key{0, true};

        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.pickupTicks = 960;                  // 弱起 2 拍：bar0 = [0, 960)
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Piano";
        d.channelProgram[0] = 0;
        NoteEvent n;
        n.track = 0; n.velocity = 90;
        n.startSeconds = 0; n.durationSeconds = 0.5;
        // 右手：弱起小节就进，一路越过 tick 960（与左手交叠 → 两个声部）
        for (int i = 0; i < 6; i++) {
            n.channel = 0; n.pitch = 84 + (i % 4);
            n.startTicks = i * 240; n.durationTicks = 240;
            d.notes.push_back(n);
        }
        // 左手：tick 960（第 1 小节）才进，一条长音；音高跨度 48 → 大谱表
        n.channel = 1; n.pitch = 36; n.startTicks = 960; n.durationTicks = 1920;
        d.notes.push_back(n);
        // 两条力度都落在 tick 0：左手那条落在只有右手的弱起小节里
        d.dynamics.push_back({0, 80, 0});
        d.dynamics.push_back({0, 80, 1});

        const std::string xml = renderMusicXml(d, key);
        const size_t firstEnd = xml.find("</measure>");
        check(firstEnd != std::string::npos, "弱起样本写出了第 1 个小节");
        const std::string m0 = xml.substr(0, firstEnd);
        check(m0.find("<staves>2</staves>") != std::string::npos,
              "该样本确实排成大谱表（两行谱）");
        check(m0.find("<voice>2</voice>") == std::string::npos,
              "弱起小节里没有第二声部的音，direction 不写 <voice>2</voice>");
        check(m0.find("<staff>2</staff>") == std::string::npos,
              "同一条 direction 也不写 <staff>2</staff>");
        check(xml.find("<voice>2</voice>") != std::string::npos,
              "第二声部真正进入的小节仍写 <voice>2</voice>");
        check(occurrences(m0, "<dynamics>") == 2,
              "两条力度记号都还在（只是不再声明声部归属）");
    }

    // -------------------------------------------------------------------
    // 键盘大谱表（v1.47.0）
    // 旧实现整份 part 只按平均音高挑一个谱号，钢琴左手被迫挤在高音谱号里；
    // 修复后键盘族乐器且音域够宽并跨中音 C 时排成上下两行谱，音符带
    // <staff> 归属，小节内用 <backup> 切谱表游标。
    // -------------------------------------------------------------------
    std::cout << "\n测试 MusicXML 键盘大谱表 (v1.47.0)\n";
    {
        auto occurrences = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        const KeyEstimate key{0, true};

        // 宽音域钢琴：C2(36)..C6(84)，跨度 48 半音且跨中音 C
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Piano";
        d.channelProgram[0] = 0;
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 90;
        n.startSeconds = 0; n.durationSeconds = 0.5;
        const int rh[4] = {72, 74, 76, 77};
        for (int i = 0; i < 4; i++) {
            n.pitch = rh[i]; n.startTicks = i * 480; n.durationTicks = 480;
            d.notes.push_back(n);
        }
        n.pitch = 36; n.startTicks = 0; n.durationTicks = 960;
        d.notes.push_back(n);
        n.pitch = 84; n.startTicks = 1920; n.durationTicks = 960;
        d.notes.push_back(n);

        const std::string gx = renderMusicXml(d, key);
        check(gx.find("<staves>2</staves>") != std::string::npos,
              "宽音域键盘声部声明两行谱");
        check(gx.find("<clef number=\"1\"><sign>G</sign><line>2</line></clef>") != std::string::npos,
              "上行谱用高音谱号");
        check(gx.find("<clef number=\"2\"><sign>F</sign><line>4</line></clef>") != std::string::npos,
              "下行谱用低音谱号");
        check(occurrences(gx, "<staff>2</staff>") >= 1 &&
              occurrences(gx, "<staff>1</staff>") >= 1,
              "音符按音高分流到上下谱表");
        check(gx.find("<backup>") != std::string::npos,
              "小节内在两行谱之间用 <backup> 切游标");

        // 反例 1：不是键盘音色（小提琴 40），即使音域宽也不排大谱表
        MidiData v;
        v.division = 480;
        v.timeSig.valid = true;
        v.tempoChanges.push_back({0, 120.0});
        v.trackNames[0] = "Violin";
        v.channelProgram[0] = 40;
        NoteEvent vn;
        vn.track = 0; vn.channel = 0; vn.velocity = 90;
        vn.startSeconds = 0; vn.durationSeconds = 0.5;
        vn.pitch = 36; vn.startTicks = 0; vn.durationTicks = 480;
        v.notes.push_back(vn);
        vn.pitch = 84; vn.startTicks = 480; vn.durationTicks = 480;
        v.notes.push_back(vn);
        check(renderMusicXml(v, key).find("<staves>") == std::string::npos,
              "非键盘音色的宽音域声部不排大谱表");

        // 反例 2：键盘音色但音域窄（C4..G4，跨度 7 半音），保持单谱表
        MidiData c;
        c.division = 480;
        c.timeSig.valid = true;
        c.tempoChanges.push_back({0, 120.0});
        c.trackNames[0] = "Piano";
        c.channelProgram[0] = 0;
        NoteEvent cn;
        cn.track = 0; cn.channel = 0; cn.velocity = 90;
        cn.startSeconds = 0; cn.durationSeconds = 0.5;
        cn.durationTicks = 480;
        for (int i = 0; i < 4; i++) {
            cn.pitch = 60 + i * 2; cn.startTicks = i * 480;
            c.notes.push_back(cn);
        }
        const std::string cx = renderMusicXml(c, key);
        check(cx.find("<staves>") == std::string::npos &&
              cx.find("<staff>") == std::string::npos,
              "键盘音色但音域窄的声部保持单谱表");
    }

    // -------------------------------------------------------------------
    // 小节中途变速的位置（v1.48.0）
    // 旧实现按小节把速度记号收进 map<bar, mark>：同一小节的多个阶跃只留
    // 最后一个（120→90→60 被吞成 60），且一律写在小节开头，MuseScore 从
    // 第一拍就按新速度播放。修复后每个阶跃各写一条 direction，落点用
    // <offset>（单位 = divisions）标回小节内位置；正好在小节线上的速度
    // 不写 offset，旧排版逐字节保留。
    // -------------------------------------------------------------------
    std::cout << "\n测试 MusicXML 小节中途变速 (v1.48.0)\n";
    {
        auto occurrences = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        const KeyEstimate key{0, true};

        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        d.tempoChanges.push_back({480, 90.0});    // 第 1 小节第 2 拍
        d.tempoChanges.push_back({1440, 60.0});   // 第 1 小节第 4 拍
        d.tempoChanges.push_back({3840, 120.0});  // 第 3 小节线
        d.trackNames[0] = "Melody";
        d.channelProgram[0] = 73;
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;
        n.startSeconds = 0; n.durationSeconds = 0.5;
        n.durationTicks = 480;
        for (int i = 0; i < 12; i++) {
            n.pitch = 72 + (i % 4); n.startTicks = i * 480;
            d.notes.push_back(n);
        }

        const std::string mx = renderMusicXml(d, key);
        check(mx.find("<offset>480</offset>") != std::string::npos,
              "第 2 拍的速度记号写 offset 480，不再吸附到小节开头");
        check(mx.find("<offset>1440</offset>") != std::string::npos,
              "第 4 拍的速度记号写 offset 1440");
        check(occurrences(mx, "<per-minute>90</per-minute>") == 1 &&
              occurrences(mx, "<per-minute>60</per-minute>") == 1,
              "同一小节的多个阶跃全部保留，不再只留最后一个");
        check(occurrences(mx, "<offset>") == 2,
              "只有中途变速的点写 offset，小节线上的速度不多写");
        check(mx.find("</direction-type><sound tempo=\"120\"/>") != std::string::npos,
              "正好落在小节线的速度保持旧排版（sound 紧贴 direction-type）");

        // 渐变落定点在小节中途：rit. 的终点速度要标到真实拍位
        MidiData r;
        r.division = 480;
        r.timeSig.valid = true;
        r.tempoChanges.push_back({0, 120.0});
        for (int i = 1; i <= 8; i++)          // 一段连续渐慢：8 个节点
            r.tempoChanges.push_back({i * 240L, 120.0 - i * 5.0});
        r.trackNames[0] = "Melody";
        NoteEvent rn;
        rn.track = 0; rn.channel = 0; rn.velocity = 96;
        rn.startSeconds = 0; rn.durationSeconds = 0.5;
        rn.durationTicks = 480;
        for (int i = 0; i < 8; i++) {
            rn.pitch = 72 + (i % 4); rn.startTicks = i * 480;
            r.notes.push_back(rn);
        }
        const std::string rx = renderMusicXml(r, key);
        check(rx.find("<words>rit.</words>") != std::string::npos &&
              rx.find("<offset>") != std::string::npos,
              "渐慢落定点不在小节线时也带 offset");
    }

    // MusicXML：小节中途换力度档（v1.49.0）
    {
        // 旧实现只在每小节开头取 dynamicAt(barStart)，中途的 p 被 f 顶掉，
        // 整条档位直接消失，f 也被挤到下一小节。
        const KeyEstimate key{0, true};
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Piano";
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;
        n.durationSeconds = 0.5; n.durationTicks = 480;
        for (int i = 0; i < 12; i++) {
            n.pitch = 60 + (i % 4); n.startTicks = i * 480;
            n.startSeconds = i * 0.5;
            d.notes.push_back(n);
        }
        d.dynamics.push_back({0, 100, 0});      // ff（第 1 小节头）
        d.dynamics.push_back({480, 20, 0});     // p（第 1 小节第 2 拍）
        d.dynamics.push_back({1440, 80, 0});    // f（第 1 小节第 4 拍）
        const std::string dx = renderMusicXml(d, key);
        check(occurrences(dx, "<dynamics><ff/></dynamics>") == 1 &&
              occurrences(dx, "<dynamics><p/></dynamics>") == 1 &&
              occurrences(dx, "<dynamics><f/></dynamics>") == 1,
              "小节中途的每个力度档位都写出来，不被整条吞掉");
        check(occurrences(dx, "<dynamics><f/></dynamics>") == 1,
              "被推迟到下一小节的档位只写一次");
        const size_t pp = dx.find("<dynamics><p/></dynamics>");
        check(pp != std::string::npos &&
              dx.find("<offset>480</offset>", pp) < pp + 300,
              "中途换档的 p 带 offset 480");
        const size_t pf = dx.find("<dynamics><f/></dynamics>");
        check(pf != std::string::npos &&
              dx.find("<offset>1440</offset>", pf) < pf + 300,
              "中途换档的 f 带 offset 1440");
        check(occurrences(dx, "<offset>") == 2,
              "只有小节中途的换档写 offset，小节线的力度不多写");

        // 连续渐强：中间档位由楔形表达，不能再逐个印成力度记号。
        MidiData r;
        r.division = 480;
        r.timeSig.valid = true;
        r.trackNames[0] = "Piano";
        for (int i = 0; i < 12; i++) {
            n.pitch = 60 + (i % 4); n.startTicks = i * 480;
            r.notes.push_back(n);
        }
        for (int i = 0; i < 8; i++)             // 40 -> 110 的一段渐强
            r.dynamics.push_back({i * 240L, 40 + i * 10, 0});
        const std::string cx = renderMusicXml(r, key);
        check(cx.find("<wedge type=\"crescendo\"") != std::string::npos,
              "连续渐强仍写楔形");
        check(occurrences(cx, "<offset>") == 0,
              "渐变段内部的中间档位不再逐个印成力度记号");
        check(occurrences(cx, "<dynamics>") == 2,
              "渐强只在小节头写起止档位，不给每个采样点补 <direction>");
    }

    // 文本谱 / HTML：小节中途换力度档要落到真实拍位（v1.50.0）
    {
        // 旧实现只在 switchToBar / openBar 里取一次 dynamicAt，小节中途的
        // 换档在这两层同样没有出口：p 整条消失、f 被推迟到下一小节。
        const KeyEstimate key{0, true};
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Piano";
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;
        n.durationSeconds = 0.5; n.durationTicks = 480;
        for (int i = 0; i < 12; i++) {
            n.pitch = 60 + (i % 4); n.startTicks = i * 480;
            n.startSeconds = i * 0.5;
            d.notes.push_back(n);
        }
        d.dynamics.push_back({0, 100, 0});      // ff（第 1 小节头）
        d.dynamics.push_back({480, 20, 0});     // p（第 1 小节第 2 拍）
        d.dynamics.push_back({1440, 80, 0});    // f（第 1 小节第 4 拍）

        const std::string txt = formatJianpu(d, key);
        check(occurrences(txt, "[ff]") == 1 && occurrences(txt, "[p]") == 1 &&
              occurrences(txt, "[f]") == 1,
              "文本谱写全小节中途的每个档位，不被整条吞掉");
        const size_t barLine = txt.find('|');
        const size_t pAt = txt.find("[p]");
        const size_t ffAt = txt.find("[ff]");
        check(ffAt != std::string::npos && pAt != std::string::npos &&
              barLine != std::string::npos && ffAt < pAt && pAt < barLine,
              "文本谱的 [p] 落在第 1 小节内、[ff] 之后");
        // 第 2 小节开头档位仍是 f，没有变化就不该再标一次。
        check(txt.find("[f]", barLine) == std::string::npos,
              "档位没变的小节开头不重复标力度");

        const std::string htm = renderHtml(d, key, "t");
        check(htm.find("class='dynx'>p<") != std::string::npos &&
              htm.find("class='dynx'>f<") != std::string::npos,
              "HTML 把中途换档浮在出事那个音头上");
        check(htm.find(".dynx{") != std::string::npos,
              "用到力度浮标时随页带 dynx 样式");

        // 没有中途换档的谱子不能凭空多出样式：既有素材的 HTML 逐字节不变
        // 全靠这条（CSS 是内嵌的，多一段就整份文件都变）。
        MidiData plain = d;
        plain.dynamics.clear();
        plain.dynamics.push_back({0, 100, 0});
        check(renderHtml(plain, key, "t").find("dynx") == std::string::npos,
              "没有中途换档时不输出 dynx 样式");
        // 整小节静默 + 小节**内部**换档：HTML 补齐路径要按档位拆列（v1.276.0）。
        // v1.274 那一版只钉了「档位落在小节线上」；落在静默小节内部的档位是
        // 补齐路径的另一个格子：旧实现只按和弦 tick 拆列，力度用
        // dynMarkFor(bend - 1) 一次吞掉整小节、只留最后一档贴在第一列。一小节
        // 换两次档时中间那档整条消失（文本谱与 XML 各两条），换一次档时位置
        // 也落在第一列而不是出事那一拍。这里按 HTML 的列序钉死「第几列」。
        {
            const KeyEstimate skey{0, true};
            MidiData sd;
            sd.division = 480;
            sd.timeSig.valid = true;
            sd.trackNames[0] = "Piano";
            NoteEvent sn;
            sn.track = 0; sn.channel = 0; sn.velocity = 96;
            sn.durationTicks = 480;
            for (int bar : {0, 2, 4}) {
                for (int i = 0; i < 4; i++) {
                    sn.pitch = 60 + i;
                    sn.startTicks = bar * 1920 + i * 480;
                    sn.startSeconds = sn.startTicks / 960.0;
                    sd.notes.push_back(sn);
                }
            }
            sd.dynamics.push_back({0, 90, 0});                 // 第 1 小节 f
            sd.dynamics.push_back({1920 + 960, 20, 0});        // 第 2 小节第 3 拍 p
            sd.dynamics.push_back({3 * 1920 + 480, 110, 0});   // 第 4 小节第 2 拍 ff
            sd.dynamics.push_back({3 * 1920 + 1440, 50, 0});   // 第 4 小节第 4 拍 mp

            const std::string stxt = formatJianpu(sd, skey);
            check(occurrences(stxt, "[p]") == 1 &&
                  occurrences(stxt, "[ff]") == 1 &&
                  occurrences(stxt, "[mp]") == 1,
                  "文本谱三个内部档位都要印出来（中间那档不许被吞）");
            const std::string shtm = renderHtml(sd, skey, "t");
            check(occurrences(shtm, "class='dynx'>p<") == 1 &&
                  occurrences(shtm, "class='dynx'>ff<") == 1 &&
                  occurrences(shtm, "class='dynx'>mp<") == 1,
                  "HTML 也要印齐三个内部档位（旧版只剩最后一档）");
            // 逐列对位：第 2 小节两列（p 第二列）、第 4 小节三列（ff 第二列、
            // mp 第三列）。「贴在第一列」与「落在出事那一拍」只数总数分不开。
            auto barSeg = [&](const char* mark, const char* next) {
                const size_t a = shtm.find(std::string("class='barno'>") + mark + "<");
                const size_t b = shtm.find(std::string("class='barno'>") + next + "<");
                if (a == std::string::npos || b == std::string::npos || b <= a)
                    return std::string();
                return shtm.substr(a, b - a);
            };
            auto countBefore = [&](const std::string& s, size_t pos,
                                   const char* needle) {
                size_t c = 0, at = 0;
                const std::string pat(needle);
                for (;;) {
                    at = s.find(pat, at);
                    if (at == std::string::npos || at >= pos) break;
                    ++c;
                    at += pat.size();
                }
                return c;
            };
            const std::string s2 = barSeg("2", "3");
            const std::string s4 = barSeg("4", "5");
            check(!s2.empty() && !s4.empty(), "第 2/4 小节的片断要能切出来");
            check(occurrences(s2, "<span class='note ") == 2,
                  "静默且单档换位：第 2 小节应拆成两列（1 拍 + 3 拍）");
            check(occurrences(s4, "<span class='note ") == 3,
                  "静默且两档换位：第 4 小节应拆成三列（1 + 2 + 1 拍）");
            // .dynx 印在列**内部**，所以数到的列头含它自己那一列：第 k 列
            // （0 起）对应 countBefore == k + 1。贴在第一列时 p 的计数是 1。
            const size_t pAt = s2.find("class='dynx'>p<");
            check(pAt != std::string::npos && countBefore(s2, pAt, "<span class='note ") == 2,
                  "HTML 的 p 必须落在第 2 小节**第二列**（贴第一列 = 没按档位拆列）");
            const size_t ffAt = s4.find("class='dynx'>ff<");
            const size_t mpAt = s4.find("class='dynx'>mp<");
            check(ffAt != std::string::npos && mpAt != std::string::npos &&
                  countBefore(s4, ffAt, "<span class='note ") == 2 &&
                  countBefore(s4, mpAt, "<span class='note ") == 3,
                  "HTML 的 ff / mp 必须落在第 4 小节第二 / 第三列");
        }

        // v1.277.0：整小节休止落不进任何一档时值（5/8 = 2.5 拍）。
        // 时值表里没有 2.5 这一档，旧版两端都按「取最近档画一列」处理：HTML
        // 的补齐路径把 raw 2.5 交给 noteColumn、文本谱的整小节休止带
        // mayFillBar 也不拆段，于是这一小节凭空短半拍——而 MusicXML 一直是
        // 1200 tick，--verify 的空档模型又用同一把尺子把这半拍当成「印不出来
        // 的空档」放过（判据与实现同源，见 #89）。
        {
            const KeyEstimate k5{0, true};
            MidiData d5;
            d5.division = 480;
            d5.timeSig.valid = true;
            d5.timeSig.numerator = 5;
            d5.timeSig.denomPow = 3;              // 5/8：一小节 1200 tick = 2.5 拍
            d5.trackNames[0] = "Melody";
            NoteEvent n5;
            n5.track = 0; n5.channel = 0; n5.velocity = 90;
            for (int bar : {0, 2}) {
                n5.pitch = 60;
                n5.startTicks = (long)bar * 1200;
                n5.durationTicks = 960;           // 2 拍
                n5.startSeconds = n5.startTicks / 960.0;
                d5.notes.push_back(n5);
                n5.pitch = 62;
                n5.startTicks = (long)bar * 1200 + 960;
                n5.durationTicks = 240;           // 0.5 拍
                d5.notes.push_back(n5);
            }
            const std::string t5 = formatJianpu(d5, k5);
            check(occurrences(t5, "0 - -_") == 1,
                  "5/8 的空小节要印成 `0 - -_`（2 + 0.5 拍）：按最近档吸成 2 拍"
                  "就等于把这一小节读短半拍");
            check(occurrences(t5, "0 -  |") == 0,
                  "不许再出现只印 2 拍的 `0 -` 空小节");
            const std::string h5 = renderHtml(d5, k5, "t");
            check(occurrences(h5, "<span class='num'>0</span>") == 2,
                  "HTML 的空小节也要拆成两列（旧版只有一列 2 拍）");
            const size_t b2 = h5.find("class='barno'>2<");
            const size_t b3 = h5.find("class='barno'>3<");
            const std::string hb2 = (b2 != std::string::npos &&
                                     b3 != std::string::npos && b3 > b2)
                                        ? h5.substr(b2, b3 - b2) : std::string();
            check(!hb2.empty() &&
                  occurrences(hb2, "<span class='note ") == 2 &&
                  occurrences(hb2, "class='note half'") == 1 &&
                  occurrences(hb2, "class='note eighth'") == 1,
                  "第 2 小节的两列时值分别是 2 拍（half --n:1）与 0.5 拍"
                  "（eighth），其余小节不受影响");
            const std::string x5 = renderMusicXml(d5, k5);
            check(occurrences(x5, "<duration>1200</duration>") == 1,
                  "MusicXML 的空小节一直是 1200 tick：它才是三端对账的尺子");
        }

        // v1.277.0：静默小节里两处**非整拍**换档（1.5 拍 / 3.5 拍）。
        // 切点判据旧版只认「两侧各自正好一档」，而发射器早就会把 2.5 / 3.5 拍
        // 拆成两三段拼回去。判据比发射器严一档的后果成对出现：1.5 拍那一刀
        // 被拒 → 记号退回段头；同段后面 3.5 拍那条连扫描的机会都没有，被下一
        // 小节的 switchToBar 顶到行首，而 MusicXML 两个 <offset> 都在原小节。
        {
            const KeyEstimate k4{0, true};
            MidiData d4;
            d4.division = 480;
            d4.timeSig.valid = true;              // 4/4
            d4.trackNames[0] = "Melody";
            NoteEvent n4;
            n4.track = 0; n4.channel = 0; n4.velocity = 90;
            n4.durationTicks = 480;
            for (int bar : {0, 2}) {
                for (int i = 0; i < 4; i++) {
                    n4.pitch = 60 + i;
                    n4.startTicks = (long)bar * 1920 + (long)i * 480;
                    n4.startSeconds = n4.startTicks / 960.0;
                    d4.notes.push_back(n4);
                }
            }
            d4.dynamics.push_back({0, 90, 0});              // 曲首 f
            d4.dynamics.push_back({1920 + 720, 20, 0});     // 第 2 小节 1.5 拍 p
            d4.dynamics.push_back({1920 + 1680, 110, 0});   // 第 2 小节 3.5 拍 ff

            const std::string t4 = formatJianpu(d4, k4);
            // 谱行按 '|' 切（页眉用全角 ｜，不会混进来），逐小节看记号落点。
            std::vector<std::string> bars4;
            {
                std::string cur;
                for (char c : t4) {
                    if (c == '|') { bars4.push_back(cur); cur.clear(); }
                    else cur.push_back(c);
                }
            }
            check(bars4.size() >= 3, "4/4 三小节的谱行要能按小节切开");
            if (bars4.size() >= 3) {
                check(bars4[1].find("[p]") != std::string::npos &&
                      bars4[1].find("[ff]") != std::string::npos,
                      "两处非整拍换档都要落在第 2 小节：ff 被顶到第 3 小节就是"
                      "「切点被拒 → 同段后面的记号整条丢」");
                check(bars4[2].find("[ff]") == std::string::npos,
                      "第 3 小节不许再替第 2 小节印一条 ff");
                // 落点也要对：1.5 拍 + 2 拍 + 0.5 拍三列。
                check(bars4[1].find("0.") != std::string::npos &&
                      bars4[1].find("0_") != std::string::npos,
                      "第 2 小节的列长应是 1.5 / 2 / 0.5 拍");
            }
            const std::string x4 = renderMusicXml(d4, k4);
            check(occurrences(x4, "<offset>720</offset>") == 1 &&
                  occurrences(x4, "<offset>1680</offset>") == 1,
                  "MusicXML 的 <offset> 是原 tick：720 / 1680 一直在第 2 小节");
            const std::string h4 = renderHtml(d4, k4, "t");
            check(occurrences(h4, "<span class='num'>0</span>") == 3,
                  "HTML 的空小节要按两个换档 tick 拆成三列（旧版把后一条吞掉）");
            auto barSeg4 = [&](const char* mark, const char* next) {
                const size_t a = h4.find(std::string("class='barno'>") + mark + "<");
                const size_t b = h4.find(std::string("class='barno'>") + next + "<");
                if (a == std::string::npos || b == std::string::npos || b <= a)
                    return std::string();
                return h4.substr(a, b - a);
            };
            auto colsBefore4 = [&](const std::string& s, size_t pos) {
                size_t c = 0, at = 0;
                const std::string pat("<span class='note ");
                for (;;) {
                    at = s.find(pat, at);
                    if (at == std::string::npos || at >= pos) break;
                    ++c;
                    at += pat.size();
                }
                return c;
            };
            const std::string hb2 = barSeg4("2", "3");
            const size_t pAt4 = hb2.find("class='dynx'>p<");
            const size_t ffAt4 = hb2.find("class='dynx'>ff<");
            check(!hb2.empty() && pAt4 != std::string::npos &&
                  ffAt4 != std::string::npos &&
                  colsBefore4(hb2, pAt4) == 2 && colsBefore4(hb2, ffAt4) == 3,
                  "HTML 的 p / ff 必须落在第 2 小节第二 / 第三列");
        }

        // v1.72.0 试听播放器（--player）：默认不生成任何东西，开了才带数据。
        // 这也是零回归的护栏——不带开关的页面必须一个字节都不多。
        {
            MidiData mp;
            mp.division = 480;
            mp.timeSig.valid = true;
            NoteEvent e0;
            e0.track = 1; e0.channel = 0; e0.startTicks = 0;
            e0.durationTicks = 480; e0.pitch = 60;
            mp.notes.push_back(e0);
            e0.startTicks = 480; e0.pitch = 64;
            mp.notes.push_back(e0);
            const KeyEstimate mpk = estimateKey(mp);
            const std::string off = renderHtml(mp, mpk, "t");
            check(off.find("data-t=") == std::string::npos &&
                  off.find("<script") == std::string::npos &&
                  off.find("playerbar") == std::string::npos,
                  "不带 --player 时页面没有任何播放器痕迹");
            const std::string on = renderHtml(mp, mpk, "t", nullptr, true);
            check(on.find("M2J_PLAY") != std::string::npos &&
                  on.find("data-t='0'") != std::string::npos &&
                  on.find("id='playerbar'") != std::string::npos,
                  "带 --player 时内嵌播放数据与高亮锚点");
            check(on.find("\"notes\":[[0,480,60,1,96],[480,480,64,1,96]]")
                      != std::string::npos,
                  "播放数据按「起点/时长/音高/轨号/力度」逐音导出");
            check(on.find("#playerbar{display:none}") != std::string::npos,
                  "打印时隐藏播放器");

            // v1.73.0：力度进播放数据，且是每个音自己的 note-on velocity
            // （以前只拿它判重音、不送进播放层，重音听着和弱起一样响）。
            MidiData vd = mp;
            vd.notes[0].velocity = 24;
            vd.notes[1].velocity = 120;
            const std::string von = renderHtml(vd, estimateKey(vd), "t", nullptr, true);
            check(von.find("[0,480,60,1,24]") != std::string::npos &&
                  von.find("[480,480,64,1,120]") != std::string::npos,
                  "每个音的力度都进播放数据（不是整份一个常数）");
            // 0 与 200 都是非法力度，必须钳到 1 / 127，否则播放端按 0 除或算出负增益。
            MidiData cd = mp;
            cd.notes[0].velocity = 0;
            cd.notes[1].velocity = 200;
            const std::string con = renderHtml(cd, estimateKey(cd), "t", nullptr, true);
            check(con.find("[0,480,60,1,1]") != std::string::npos &&
                  con.find("[480,480,64,1,127]") != std::string::npos,
                  "越界力度被钳到 1 / 127");
            check(on.find("点谱面上任一音符") != std::string::npos &&
                  on.find("addEventListener('click'") != std::string::npos &&
                  on.find(".note[data-t]{cursor:pointer}") != std::string::npos,
                  "点击谱面音符即可从该处起播（事件委托 + 手型光标）");
        }

        // v1.74.0 每行小节数（--bars N）：默认仍按「一行 16 拍」折算，传了才定死。
        {
            MidiData bd;
            bd.division = 480;
            bd.timeSig.valid = true;
            for (int i = 0; i < 8; i++) {
                NoteEvent e;
                e.track = 1; e.channel = 0; e.startTicks = i * 1920L;
                e.durationTicks = 480; e.pitch = 60;
                bd.notes.push_back(e);
            }
            const KeyEstimate bk = estimateKey(bd);
            const std::string d0 = renderHtml(bd, bk, "t");
            const std::string d1 = renderHtml(bd, bk, "t", nullptr, false, 0);
            check(d0 == d1, "barsPerRow=0 与不传参数逐字节一致（自动折算）");
            check(occurrences(d0, "<div class='row'>") == 2,
                  "4/4 八小节按自动折算排成 2 行");
            check(d0.find(".row{break-inside:avoid") == std::string::npos,
                  "默认不加打印整行保护（零回归）");
            const std::string b2 = renderHtml(bd, bk, "t", nullptr, false, 2);
            check(occurrences(b2, "<div class='row'>") == 4,
                  "--bars 2 把八小节排成 4 行");
            check(b2.find(".row{break-inside:avoid") != std::string::npos,
                  "--bars 顺带加上「一行不被分页撕开」");
            const std::string b3 = renderHtml(bd, bk, "t", nullptr, false, 3);
            check(occurrences(b3, "<div class='row'>") == 3 &&
                  occurrences(b3, "<span class='measure'>") == 8,
                  "--bars 3 排成 3 行（末行 2 小节），小节总数仍为 8");
        }

        // v1.75.0 弱起 × 变拍号的网格边界：弱起小节永远按曲首拍号（它短于一小节，
        // 不存在「按新拍号重算」的问题），换拍号从它之后的那一整小节起生效。
        {
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;                     // 4/4
            NoteEvent e;
            e.track = 1; e.channel = 0; e.pitch = 60; e.durationTicks = 240;
            d.notes.push_back(e);                       // 弱起那一拍
            for (int i = 1; i < 10; i++) {
                e.startTicks = 480 * i; e.pitch = 60 + (i % 3);
                d.notes.push_back(e);
            }
            d.pickupTicks = 480;                        // 手动 1 拍弱起
            TimeSignature threeFour{3, 2, true};         // 3/4
            d.timeSigChanges.push_back({960, threeFour});   // 落在第 1 小节内
            const BarGrid g = barGridOf(d);
            check(g.pickup == 480 && g.barStart(1) == 480,
                  "弱起小节仍在 0~480，第一个完整小节从 480 起");
            check(g.sigForBar(0).numerator == 4 && g.sigForBar(0).denomPow == 2,
                  "弱起小节按曲首拍号（4/4），不受后面的换拍号影响");
            // 换拍号落在第 1 小节中段，按「就在事件 tick 处截断」处理：
            // 第 1 小节被切成 480~960 与 960~2400 两段，后一段起改用 3/4。
            check(g.barIndex(960) > g.barIndex(480),
                  "换拍号 tick 之后算新的一小节");
            check(g.sigForBar(g.barIndex(960)).numerator == 3,
                  "换拍号之后的小节用 3/4，实际 "
                      + std::to_string(g.sigForBar(g.barIndex(960)).numerator));
            // 不变量：起点严格递增、每段长度 == 相邻起点之差、尾长 == 最后一段
            bool inc = true, span = true;
            for (size_t k = 1; k < g.starts.size(); k++)
                if (g.starts[k] <= g.starts[k - 1]) inc = false;
            for (size_t k = 0; k + 1 < g.starts.size(); k++)
                if (g.barSpan((int)k) != g.starts[k + 1] - g.starts[k]) span = false;
            check(inc, "小节起点严格递增");
            check(span, "每小节长度 == 相邻起点之差");
            check(g.tailBarLen == g.barSpan((int)g.starts.size() - 2),
                  "tailBarLen 等于最后一段的小节长度");
            // 每个起点都必须落在自己那一小节里（跨小节查找的根）
            bool self = true;
            for (size_t k = 0; k < g.starts.size(); k++)
                if (g.barIndex(g.starts[k]) != (int)k) self = false;
            check(self, "barIndex(每小节起点) == 该小节序号");
        }
        // 调号五度圈跨零点：+7 等价于 -5，但不能写成 7（七升号）；
        // 归一区间是 [-6,6]，跨过去要取升降号少的那一侧。
        check(transposeFifths(5, 2) == -5, "5 + 2 = 7 要归一成 -5，实际 "
              + std::to_string(transposeFifths(5, 2)));
        check(transposeFifths(-5, -2) == 5, "-5 - 2 = -7 要归一成 5，实际 "
              + std::to_string(transposeFifths(-5, -2)));
        check(transposeFifths(6, 0) == 6 && transposeFifths(0, 0) == 0,
              "边界 +6 与 0 原样保留（不越界）");
        // -6 与 +6 在模 12 下同余。先取模再折半会把 Gb 折成 F#——这正是
        // 「六个降号被印成六个升号」的根因，所以这里必须原样保留。
        check(transposeFifths(-6, 0) == -6, "-6 原样保留（不折成 +6），实际 "
              + std::to_string(transposeFifths(-6, 0)));
        check(transposeFifths(-6, 12) == -6, "Gb 移一个八度仍是 -6");

        // 渐变段内部的中间档位由楔形表达，文本谱不能逐点印成 [mp]。
        MidiData r;
        r.division = 480;
        r.timeSig.valid = true;
        r.trackNames[0] = "Piano";
        for (int i = 0; i < 12; i++) {
            n.pitch = 60 + (i % 4); n.startTicks = i * 480;
            r.notes.push_back(n);
        }
        for (int i = 0; i < 8; i++)
            r.dynamics.push_back({i * 240L, 40 + i * 10, 0});
        const std::string rt = formatJianpu(r, key);
        check(rt.find("[cresc.]") != std::string::npos,
              "连续渐强在文本谱里仍写成 [cresc.]");
        // 渐变段内部的档位（40→110 的 8 个采样点）只该在栏头留一个起点、
        // 下一栏头留一个落定值；若逐点印出来，这里会冒出 [mf] / [f] 等一长串。
        size_t dynMarks = 0;
        for (const char* lv : {"[pp]", "[p]", "[mp]", "[mf]", "[f]", "[ff]", "[fff]"})
            dynMarks += occurrences(rt, lv);
        check(dynMarks == 2,
              "渐变段内部的中间档位不逐点印成力度记号，只在栏头标起止");
    }

    // ---- 移调：调号必须跟着音高一起走（v1.51.0）----
    // 只移音不移调号，谱面就会「音符在 D 大调、页眉还写 1=C」：简谱唱名
    // 从 1 2 3 4 变成 2 3 #4，MusicXML 的 <fifths> 留在 0，整首挂临时记号。
    {
        // 五度圈：纯五度 = 7 半音，7x7 ≡ 1 (mod 12)，所以移 N 半音走 7N 步。
        check(transposeFifths(0, 2) == 2, "移调 +2：C(0) -> D(2 个升号)");
        check(transposeFifths(0, -2) == -2, "移调 -2：C(0) -> Bb(2 个降号)");
        check(transposeFifths(0, 7) == 1, "移调 +7：纯五度只差一个升号 C(0) -> G(1)");
        // 跨出零点时取升降号最少的等价写法：C# 要 7 个升号，Db 只要 5 个降号。
        check(transposeFifths(0, 1) == -5, "移调 +1：C(0) -> Db(-5)，不写 7 升的 C#");
        check(transposeFifths(0, -1) == 5, "移调 -1：C(0) -> B(5)，不写 7 降的 Cb");
        check(transposeFifths(-2, 2) == 0, "降号调跨零点：Bb(-2) +2 -> C(0)");
        check(transposeFifths(0, 12) == 0 && transposeFifths(-2, -12) == -2,
              "移整个八度不改调号");
        check(transposeFifths(3, 6) == -3, "升号调绕回：A(3) +6 -> Eb(-3)");

        // 手动的 --key / --gong 也要跟着走：走调号取最简写法，而不是把
        // 主音直接 +N（那样 C+3 会写成 9 个升号的 D#，谱面没法看）。
        KeyEstimate cMaj;
        cMaj.tonicPitchClass = 0;
        KeyEstimate aMin;
        aMin.tonicPitchClass = 9;
        aMin.isMajor = false;
        check(keyName(transposeKey(cMaj, 2)) == "D",
              "transposeKey：1=C +2 -> 1=D");
        check(keyName(transposeKey(cMaj, 1)) == "Db",
              "transposeKey：1=C +1 -> 1=Db，不写满升号的 C#");
        check(keyName(transposeKey(cMaj, 3)) == "Eb",
              "transposeKey：1=C +3 -> 1=Eb，不写 D#");
        check(keyName(transposeKey(aMin, 2)) == "D" &&
              !transposeKey(aMin, 2).isMajor,
              "transposeKey 保持大小调性质：a 小调 +2 -> b 小调（记作 1=D）");
        check(keyName(transposeKey(cMaj, 12)) == "C",
              "transposeKey 移八度不改调");

        // transposeData：音符与 keySig / keySigChanges 一起平移。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Melody";
        d.keySig = KeySignature{-2, false, true};             // 1=Bb
        d.keySigChanges.push_back({0, d.keySig});
        d.keySigChanges.push_back({7680, KeySignature{2, false, true}});  // 中途转 1=D
        // 两段都写足七声，免得被五声调式判定改掉 do 的位置。
        const int bbScale[8] = {70, 72, 74, 75, 77, 79, 81, 82};   // Bb C D Eb F G A Bb
        const int ddScale[8] = {62, 64, 66, 67, 69, 71, 73, 74};   // D E F# G A B C# D
        for (int i = 0; i < 8; i++) {
            NoteEvent m;
            m.startSeconds = i * 0.5;
            m.durationSeconds = 0.5;
            m.pitch = bbScale[i];
            m.startTicks = i * 480;
            m.durationTicks = 480;
            m.rawDurationTicks = 480;
            m.channel = 0;
            m.track = 0;
            d.notes.push_back(m);
            m.pitch = ddScale[i];
            m.startTicks = 7680 + i * 480;
            d.notes.push_back(m);
        }

        MidiData up = d;
        transposeData(up, 2);
        bool allShifted = true;
        for (size_t i = 0; i < d.notes.size(); i++)
            allShifted = allShifted && up.notes[i].pitch == d.notes[i].pitch + 2;
        check(allShifted, "transposeData 把每个音符的音高都平移");
        check(up.keySig.sharpsFlats == 0,
              "transposeData 把曲首调号 Bb(-2) 平移到 C(0)");
        check(up.keySigChanges.size() == 2 &&
              up.keySigChanges[0].sig.sharpsFlats == 0 &&
              up.keySigChanges[1].sig.sharpsFlats == 4,
              "中途转调点一起平移：1=Bb -> 1=C、1=D -> 1=E");
        check(keyName(estimateKey(up)) == "C",
              "移调后 estimateKey 读出新的 1=C，不再沿用文件里的 1=Bb");
        // 唱名不变才是「移对了」：原来的 1 2 3 移完仍读作 1 2 3。
        // 八度点是跟着绝对音高走的，跨过 C5 之后会多一个高音点，所以
        // 只比较音级数字（去掉 ' 与 ,）。
        auto stripOct = [](std::string s) {
            std::string r;
            for (char c : s) if (c != '\'' && c != ',') r += c;
            return r;
        };
        const KeyEstimate k0 = estimateKey(d);
        const KeyEstimate k1 = estimateKey(up);
        check(stripOct(pitchToJianpu(d.notes[0].pitch, k0)) ==
                  stripOct(pitchToJianpu(up.notes[0].pitch, k1)) &&
              stripOct(pitchToJianpu(d.notes[2].pitch, k0)) ==
                  stripOct(pitchToJianpu(up.notes[2].pitch, k1)),
              "移调后同一段旋律的简谱唱名保持不变");

        MidiData oct = d;
        transposeData(oct, 12);
        check(oct.keySig.sharpsFlats == -2 &&
              oct.keySigChanges[1].sig.sharpsFlats == 2 &&
              oct.notes[0].pitch == 82,
              "移八度：音高走、调号不动");

        MidiData same = d;
        transposeData(same, 0);
        check(same.keySig.sharpsFlats == -2 && same.notes[0].pitch == 70 &&
              same.keySigChanges[1].sig.sharpsFlats == 2,
              "移 0 半音是纯空操作");

        // v1.76.0 六个降号（Gb 大调）不再被写成六个升号（F# 大调）
        //
        // 同样的音级 6 有两种等音写法：F#(+6) 与 Gb(-6)，升降号一样多。
        // 音级查表只能挑一个，于是文件里明写 -6 的曲子被印成 1=F#，
        // MusicXML 也写 <fifths>6</fifths>——落到 MuseScore 里整首变成升号。
        {
            // a) 没有权威来源时仍按查表（--key 未给、自动检测、五声宫音）
            check(keyFifths(KeyEstimate{6, true}) == 6,
                  "无声明时音级 6 仍查表给 +6（既有行为不变）");

            MidiData gb;
            gb.division = 480;
            gb.timeSig.valid = true;
            gb.trackNames[0] = "Piano";
            gb.keySig.valid = true;
            gb.keySig.sharpsFlats = -6;
            NoteEvent g;
            g.track = 0; g.channel = 0; g.pitch = 66; g.durationTicks = 480;
            for (int i = 0; i < 8; i++) {
                g.startTicks = i * 480L;
                gb.notes.push_back(g);
            }
            const KeyEstimate gbk = estimateKey(gb);
            check(gbk.tonicPitchClass == 6 && gbk.isMajor,
                  "sf=-6 识别成音级 6 的大调（Gb / F# 等音）");
            check(keyFifths(gbk) == -6, "六降号留在降号侧（-6），实际 "
                  + std::to_string(keyFifths(gbk)));
            check(prefersFlats(gbk) && keyName(gbk) == "Gb",
                  "页眉音名是 Gb 而不是 F#，实际 " + keyName(gbk));
            check(renderMusicXml(gb, gbk).find("<fifths>-6</fifths>")
                      != std::string::npos,
                  "MusicXML 写 <fifths>-6</fifths>");
            check(renderHtml(gb, gbk, "t").find("1=Gb") != std::string::npos,
                  "HTML 页眉写 1=Gb");

            // b) 移调时调号侧跟着走：+2 落到 Ab(-4)，整八度回到 -6
            const KeyEstimate ab = transposeKey(gbk, 2);
            check(keyFifths(ab) == -4 && keyName(ab) == "Ab",
                  "Gb 升两个半音是 Ab（-4），实际 " + keyName(ab) + " / "
                      + std::to_string(keyFifths(ab)));
            check(keyFifths(transposeKey(gbk, 12)) == -6,
                  "Gb 移一个八度仍是 -6（不翻到升号侧）");

            // c) --key Gb 这类「用户写明降号」的入口
            check(keyFifthsOfFlatSpelling(6) == -6 &&
                  keyFifthsOfFlatSpelling(1) == -5 &&
                  keyFifthsOfFlatSpelling(10) == -2 &&
                  keyFifthsOfFlatSpelling(3) == -3,
                  "降号写法：Gb/Db/Bb/Eb 分别是 -6/-5/-2/-3");

            // d) 中途转调进 Gb 的那一段也得保留降号侧
            MidiData mod = gb;
            mod.keySig.sharpsFlats = 0;
            mod.keySigChanges.clear();
            mod.keySigChanges.push_back({0, KeySignature{0, false, true}});
            mod.keySigChanges.push_back({1920, KeySignature{-6, false, true}});
            const BarGrid mg = barGridOf(mod);
            const KeyMap km(mod, estimateKey(mod));
            check(keyFifths(km.keyAtBar(0, mg)) == 0,
                  "转调前是 C 大调（0）");
            check(keyFifths(km.keyAtBar(1, mg)) == -6,
                  "转调点的六降号也留在降号侧，实际 "
                      + std::to_string(keyFifths(km.keyAtBar(1, mg))));
            check(km.summary(mg).find("1=Gb") != std::string::npos,
                  "页眉摘要里的转调标记写 1=Gb，实际 " + km.summary(mg));
            // e) 五声宫音标注里的升降号：--gong Gb 不能在一处写 Gb、一处写 F#
            const KeyEstimate gbGong = keyFromGong(gb, 6, -6);
            check(gbGong.scaleLabel.find("Gb") != std::string::npos &&
                  gbGong.scaleLabel.find("F#") == std::string::npos,
                  "五声标注里的宫音写 Gb，实际 " + gbGong.scaleLabel);
            check(keyFifths(gbGong) == -6, "五声宫音的调号也留在降号侧");

        // v1.77.0 文本谱小节号（--bar-numbers）：与 HTML 的 .barno 同口径
        {
            MidiData nb;
            nb.division = 480;
            nb.timeSig.valid = true;
            nb.trackNames[0] = "Vocal";
            NoteEvent q;
            q.track = 0; q.channel = 0; q.pitch = 60; q.durationTicks = 480;
            for (int i = 0; i < 12; i++) {
                q.startTicks = i * 480L;
                nb.notes.push_back(q);
            }
            const KeyEstimate nk = estimateKey(nb);
            const std::string plain = formatJianpu(nb, nk);
            const std::string num = formatJianpu(nb, nk, true);
            check(plain.find("[1] ") == std::string::npos,
                  "默认不标小节号（文本谱零回归）");
            // 第 1 小节省号（与 HTML 的 .barno 一致：开头不必自证是第 1 小节），
            // 从第 2 小节起逐行标号，第 3 行就是 [3]。
            check(num.find("[2] ") != std::string::npos &&
                  num.find("[3] ") != std::string::npos &&
                  num.find("[1] ") == std::string::npos,
                  "从第 2 小节起逐行标号，第 1 小节省号");
            // 只加前缀，小节线与行边界一个都不能动
            check(occurrences(num, " |\n") == occurrences(plain, " |\n") &&
                  occurrences(num, "\n") == occurrences(plain, "\n"),
                  "小节号只是行首前缀，行数与小节线数不变");

            // 弱起小节不编号：第一行留空，第一个完整小节才是 1
            MidiData pk = nb;
            pk.pickupTicks = 480;
            const std::string pkNum = formatJianpu(pk, estimateKey(pk), true);
            check(pkNum.find("[1] ") != std::string::npos &&
                  pkNum.find("[0] ") == std::string::npos,
                  "弱起小节不编号，第一个完整小节标 [1]");
        }
        }

        // v1.78.0 打印配色：白纸上 #ddd / #bbb 等于隐形
        {
            MidiData pc;
            pc.division = 480;
            pc.timeSig.valid = true;
            NoteEvent pn;
            pn.track = 0; pn.channel = 0; pn.pitch = 60; pn.durationTicks = 480;
            for (int i = 0; i < 8; i++) {
                pn.startTicks = i * 480L;
                pc.notes.push_back(pn);
            }
            const std::string ph = renderHtml(pc, estimateKey(pc), "t");
            check(ph.find(".barno{color:#777}") != std::string::npos &&
                  ph.find(".barno{color:#ddd}") == std::string::npos,
                  "打印时小节号用深灰 #777（原 #ddd 在白纸上读不出）");
            check(ph.find(".footer{color:#888}") != std::string::npos,
                  "打印时页脚压到 #888（原 #bbb 同样读不出）");
            // 屏幕档位不动：只改 @media print，别的样式一个字节不该变
            check(ph.find(".barno{font-size:10px;color:#c9c9c9") != std::string::npos,
                  "屏幕上的小节号仍是最初的浅灰");
        }

        // 没有 0x59 的文件（靠自动猜调）本来就跟音符走，这里锁住别退回旧路。
        MidiData nokey;
        nokey.division = 480;
        nokey.timeSig.valid = true;
        nokey.trackNames[0] = "Vocal";
        const int cScale[8] = {0, 2, 4, 5, 7, 9, 11, 12};
        for (int i = 0; i < 8; i++) {
            NoteEvent m;
            m.startSeconds = i * 0.5;
            m.durationSeconds = 0.5;
            m.pitch = 60 + cScale[i];
            m.startTicks = i * 480;
            m.durationTicks = 480;
            m.rawDurationTicks = 480;
            m.channel = 0;
            m.track = 0;
            nokey.notes.push_back(m);
        }
        MidiData nk2 = nokey;
        transposeData(nk2, 2);
        check(!nk2.keySig.valid && nk2.notes[0].pitch == 62,
              "无调号文件只移音，不凭空造出调号");
        check(keyName(estimateKey(nokey)) == "C" && keyName(estimateKey(nk2)) == "D",
              "无调号文件的调性由音级分布决定，移调后自动猜调跟着走");
    }

    // -----------------------------------------------------------------
    // v1.52.0: 文本谱把同拍和弦并成一格
    // -----------------------------------------------------------------
    std::cout << "\n测试文本谱和弦（同拍多音）\n";
    {
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        const KeyEstimate c{0, true};

        // 4/4 一小节：C3-E3-G3 三个全音符 + 下一小节四个四分音符。
        // 旧实现一个音印一格，第一小节被写成 `1, - - - 3, - - - 5, - - -`，
        // 4/4 的一小节读出 12 拍。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Piano";
        add(d, 0, 1920, 48);
        add(d, 0, 1920, 52);
        add(d, 0, 1920, 55);
        add(d, 1920, 480, 60);
        add(d, 2400, 480, 62);
        add(d, 2880, 480, 64);
        add(d, 3360, 480, 65);
        const std::string jp = formatJianpu(d, c);
        check(jp.find("1,+3,+5,") != std::string::npos,
              "同拍三音并成一格 `1,+3,+5,`：" + jp);
        check(jp.find("1,+3,+5, - - -") != std::string::npos,
              "和弦的时值只写一次（4 拍 = 数字 + 三条延音线）：" + jp);
        check(jp.find("3, - - -") == std::string::npos,
              "和弦音不再各占一格、把小节撑成 12 拍：" + jp);

        // 不同音头（先后发音）的音不能被当成和弦串起来。
        MidiData seq;
        seq.division = 480;
        seq.timeSig.valid = true;
        add(seq, 0, 480, 60);
        add(seq, 480, 480, 64);
        add(seq, 960, 480, 67);
        add(seq, 1440, 480, 72);
        const std::string js = formatJianpu(seq, c);
        check(js.find("+") == std::string::npos,
              "先后发音的音不写成和弦：" + js);

        // 每个和弦音各带自己的八度记号。
        MidiData oct;
        oct.division = 480;
        oct.timeSig.valid = true;
        add(oct, 0, 1920, 48);   // C3：低八度
        add(oct, 0, 1920, 60);   // C4
        add(oct, 0, 1920, 72);   // C5：高八度
        add(oct, 1920, 480, 60);
        add(oct, 2400, 480, 62);
        add(oct, 2880, 480, 64);
        add(oct, 3360, 480, 65);
        const std::string jo = formatJianpu(oct, c);
        check(jo.find("1,+1+1'") != std::string::npos,
              "和弦各音保留自己的八度记号：" + jo);
    }

    // -----------------------------------------------------------------
    // v1.53.0: 时值折算不许把小节撑过拍号；倚音不许吞掉前面的休止
    // -----------------------------------------------------------------
    std::cout << "\n测试时值折算与小节拍数守恒\n";
    {
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        const KeyEstimate c{0, true};

        // 3.75 拍的休止：durationSuffix() 取最近档，3.75 落在 3 与 4 之间时
        // 向上取整成 4 拍，那一小节读成 4.25 拍，后面每小节的拍位整体错位。
        MidiData rest;
        rest.division = 480;
        rest.timeSig.valid = true;
        rest.trackNames[0] = "Vocal";
        for (int i = 0; i < 4; i++) add(rest, i * 480, 480, 60 + 2 * i);
        add(rest, 1920, 120, 60);          // 第 2 小节开头一个 16 分音符
        add(rest, 3840, 1920, 60);         // 第 3 小节（收在小节线，免得被判成弱起）
        const std::string jr = formatJianpu(rest, c);
        check(jr.find("0 - - -_.") != std::string::npos,
              "3.75 拍休止拆成 `0 - -` + `-_.`，不再向上取整成 4 拍：" + jr);
        check(jr.find("0 - - -  |") == std::string::npos,
              "休止不会把一小节撑过小节线：" + jr);

        // 音符一侧同理：3.75 拍的音正好顶到小节线，也不能印成 4 拍。
        MidiData note;
        note.division = 480;
        note.timeSig.valid = true;
        note.trackNames[0] = "Vocal";
        for (int i = 0; i < 4; i++) add(note, i * 480, 480, 60 + 2 * i);
        add(note, 1920, 120, 60);
        add(note, 2040, 1800, 67);         // 3.75 拍，尾部顶到第 2 小节线
        add(note, 3840, 1920, 72);
        const std::string jn = formatJianpu(note, c);
        check(jn.find("5 - - -_.") != std::string::npos,
              "3.75 拍的音同样拆段记谱，不越过小节线：" + jn);

        // 反向约束：还没顶到小节线的「零头」，照旧记最近档，不许碎片化。
        MidiData near;
        near.division = 480;
        near.timeSig.valid = true;
        near.trackNames[0] = "Vocal";
        add(near, 460, 480, 60);           // 开头 0.958 拍休止 -> 记 1 拍
        add(near, 940, 480, 62);
        add(near, 1420, 500, 64);
        const std::string jnr = formatJianpu(near, c);
        check(jnr.find("0_. -%%") == std::string::npos,
              "0.958 拍休止仍记成一拍 `0`，不拆成 `0_. -%%`：" + jnr);
        check(jnr.find("0 1") != std::string::npos,
              "小节内的最近档记法保持不变：" + jnr);

        // 倚音不占格，但它前面的休止必须照常印出来（旧实现先跳倚音再算
        // gap，那一段空白既没有音头也没有休止，直接消失）。
        MidiData gr;
        gr.division = 480;
        gr.timeSig.valid = true;
        gr.trackNames[0] = "Vocal";
        add(gr, 0, 480, 72);
        add(gr, 3840, 480, 72);            // 第 3 小节头
        add(gr, 4770, 14, 74);             // 倚音 D5（极短，紧跟 G5）
        add(gr, 4800, 960, 79);            // 主音 G5
        const std::string jg = formatJianpu(gr, c);
        check(jg.find("0 (2')5'") != std::string::npos,
              "倚音前面的 1 拍休止照常印出来：" + jg);
        check(jg.find("(2')5' -") != std::string::npos,
              "倚音仍挂在主音前面，主音时值不受影响：" + jg);
    }

    // -----------------------------------------------------------------
    // v1.54.0: 门限衰减留下的空档并进前一个音
    // -----------------------------------------------------------------
    std::cout << "\n测试门限空档并进前一个音\n";
    {
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        const KeyEstimate c{0, true};

        check(restGateTicks(480) == 240 && restGateTicks(96) == 48 &&
                  restGateTicks(0) == 1,
              "休止门槛：不足半拍（八分休止）的空档不记休止符");

        // DAW 门限 85% 的典型形状：四分音符只响 400 tick、间隔 480。
        // 旧版记成「附点八分 + 看不见的十六分休止」，4/4 一小节只剩 3 拍，
        // MusicXML 却补出一串 16 分休止——三端对不上。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Vocal";
        const int scale[4] = {60, 62, 64, 65};
        for (int i = 0; i < 4; i++) add(d, i * 480L, 400, scale[i]);
        add(d, 1920, 480, 67);       // 第 2 小节：真四分音符
        add(d, 2880, 400, 69);       // 门限音
        add(d, 3360, 480, 71);       // 末音收在小节线（免得被判成弱起）
        const QuantizeReport rep = quantizeTiming(d);
        check(rep.changed(), "门限空档触发了时值修正");
        check(d.notes[0].durationTicks == 480 && d.notes[3].durationTicks == 480,
              "400 tick 的门限音补成 480（四分音符），实际: " +
                  std::to_string(d.notes[0].durationTicks));

        const std::string jp = formatJianpu(d, c);
        check(jp.find("1 2 3 4  |") != std::string::npos,
              "第 1 小节读成四个四分音符（旧版只有 3 拍）：" + jp);
        check(jp.find("5 0 6 7  |") != std::string::npos,
              "真正的四分休止照常保留，没有被一起并掉：" + jp);

        // 三端一致：MusicXML 走同一份时值，不许再补出假的 16 分休止。
        const std::string xml = renderMusicXml(d, c);
        check(xml.find("<type>16th</type>") == std::string::npos,
              "MusicXML 里不再冒出一串 16 分休止：" + xml.substr(0, 60));
        check(xml.find("<note><rest/><duration>480</duration>") != std::string::npos,
              "MusicXML 保留真正的四分休止");

        // 反向约束一：音长一半就收尾的是刻意的断奏 / 打击乐击打，
        // 不能因为「空档不足半拍」就把 16 分击打拉成八分。
        MidiData hit;
        hit.division = 480;
        hit.timeSig.valid = true;
        hit.trackNames[0] = "Drums";
        for (int i = 0; i < 4; i++) add(hit, i * 240L, 120, 60 + 2 * i);
        add(hit, 1920, 1920, 60);
        quantizeTiming(hit);
        check(hit.notes[0].durationTicks == 120,
              "120 tick 的十六分击打保持 120，不被并成八分，实际: " +
                  std::to_string(hit.notes[0].durationTicks));

        // 反向约束二：复调轨里不能拿别的声部的音头截断按住的长音。
        // v1.55.0 起右手按本声部补空档（400 -> 480），左手全音符仍是 1920。
        MidiData poly;
        poly.division = 480;
        poly.timeSig.valid = true;
        poly.trackNames[0] = "Piano";
        add(poly, 0, 1920, 48);      // 左手全音符
        add(poly, 480, 400, 60);     // 右手门限音（空档 80 tick）
        add(poly, 960, 480, 62);
        add(poly, 1440, 480, 64);
        add(poly, 1920, 1920, 48);
        quantizeTiming(poly);
        check(poly.notes[0].durationTicks == 1920 && poly.notes[4].durationTicks == 1920,
              "复调轨里左手全音符不被右手音头截断，实际: " +
                  std::to_string(poly.notes[0].durationTicks));
        check(poly.notes[1].durationTicks == 480,
              "复调轨右手按本声部补空档（400 -> 480），实际: " +
                  std::to_string(poly.notes[1].durationTicks));
    }

    // -----------------------------------------------------------------
    // v1.55.0: 复调轨按声部补空档，三端拍数不再分叉
    // -----------------------------------------------------------------
    std::cout << "\n测试复调轨按声部补空档\n";
    {
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        // quantizeTiming() 末尾会按 (start, pitch) 重排 notes，按位置取索引不可靠。
        auto durOf = [](const MidiData& d, long start, int pitch) -> long {
            for (const auto& n : d.notes)
                if (n.startTicks == start && n.pitch == pitch) return n.durationTicks;
            return -1;
        };
        const KeyEstimate c{0, true};

        // 钢琴双手：左手每小节按住一个全音符（整轨 monophonic=false），
        // 右手是 DAW 门限 85% 的四分音符（只响 400 tick / 间隔 480）。
        // v1.54.0 的空档合并被整轨开关一刀切掉，右手一小节只剩 3 拍，
        // MusicXML 却补出 7 个 16 分休止。正确做法是按声部各自算下一音头。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Piano";
        for (int bar = 0; bar < 2; bar++) add(d, bar * 1920L, 1920, 48);
        const int scale[7] = {60, 62, 64, 65, 67, 69, 71};
        for (int i = 0; i < 7; i++) add(d, i * 480L, 400, scale[i]);
        add(d, 3360, 480, 72);       // 末音收在小节线（免得被判成弱起）
        const QuantizeReport rep = quantizeTiming(d);
        check(rep.changed(), "复调轨的门限空档触发了时值修正");
        check(durOf(d, 480, 62) == 480 && durOf(d, 2880, 71) == 480,
              "右手 400 tick 的门限音补成 480，实际: " +
                  std::to_string(durOf(d, 480, 62)));
        check(durOf(d, 0, 48) == 1920 && durOf(d, 1920, 48) == 1920,
              "左手全音符保持 1920，不被右手音头截断");

        const std::string jp = formatJianpu(d, c);
        check(jp.find("1 2 3 4  |") != std::string::npos,
              "右手第 1 小节读成四个四分音符（旧版只有 3 拍）：" + jp);
        check(jp.find("5 6 7 1'  |") != std::string::npos,
              "右手第 2 小节同样读成 4 拍：" + jp);
        check(jp.find("1, - - -  |") != std::string::npos,
              "左手全音符仍单独成声部，排版不变：" + jp);

        const std::string xml = renderMusicXml(d, c);
        check(xml.find("<type>16th</type>") == std::string::npos,
              "MusicXML 里不再补出一串假的 16 分休止");
        check(xml.find("<rest/>") == std::string::npos,
              "MusicXML 里不再补出任何假休止");
        const std::string html = renderHtml(d, c, "t");
        size_t quarters = 0, pos = 0;
        while ((pos = html.find("class='note quarter'", pos)) != std::string::npos)
            { quarters++; pos++; }
        check(quarters == 8, "HTML 是 8 个四分音符列，实际: " + std::to_string(quarters));
        check(html.find("class='note whole'") != std::string::npos,
              "HTML 保留左手的全音符列");

        // 反向约束一：本声部的下一个音头不能错拿成别的声部的音头。
        // 左手在 240 tick 处有个八分音头，右手下一音头在 480；若按整轨
        // onsets 取 240，右手的 400 tick 音就补不成整拍。
        MidiData lanes;
        lanes.division = 480;
        lanes.timeSig.valid = true;
        lanes.trackNames[0] = "Piano";
        add(lanes, 0, 200, 48);     // 左手八分
        add(lanes, 240, 200, 50);
        add(lanes, 480, 200, 52);
        add(lanes, 0, 400, 60);     // 右手门限音
        add(lanes, 480, 480, 62);
        quantizeTiming(lanes);
        check(durOf(lanes, 0, 60) == 480,
              "右手补到本声部 480 的音头，不是左手的 240，实际: " +
                  std::to_string(durOf(lanes, 0, 60)));
        check(durOf(lanes, 240, 50) == 240,
              "左手八分音只补到自己声部的 240 音头，实际: " +
                  std::to_string(durOf(lanes, 240, 50)));

        // 反向约束二：复调轨里真正的四分休止仍要保留。
        MidiData rest;
        rest.division = 480;
        rest.timeSig.valid = true;
        rest.trackNames[0] = "Piano";
        add(rest, 0, 1920, 48);
        add(rest, 0, 400, 60);      // 空档 480 tick（到 960），不是门限衰减
        add(rest, 960, 400, 62);
        add(rest, 1440, 480, 64);  // 末音收在小节线
        quantizeTiming(rest);
        check(durOf(rest, 0, 60) != 960 && durOf(rest, 0, 60) < 480,
              "复调轨里真四分休止没被并进门限音，实际: " +
                  std::to_string(durOf(rest, 0, 60)));
        const std::string rjp = formatJianpu(rest, c);
        check(rjp.find("1 2 3 4  |") == std::string::npos,
              "真休止那一小节没有被读成四个四分音符：" + rjp);

        // 反向约束三：复调轨里的 16 分击打仍不被拉成八分。
        MidiData hit;
        hit.division = 480;
        hit.timeSig.valid = true;
        hit.trackNames[0] = "Drums";
        add(hit, 0, 1920, 48);
        for (int i = 0; i < 4; i++) add(hit, i * 240L, 120, 60 + 2 * i);
        add(hit, 1920, 1920, 48);
        quantizeTiming(hit);
        check(durOf(hit, 0, 60) == 120,
              "复调轨里 120 tick 的十六分击打保持 120，实际: " +
                  std::to_string(durOf(hit, 0, 60)));
    }

    // -----------------------------------------------------------------
    // v1.56.0: 复调轨的门限因子按声部估，连奏声部不再锁死全局 gate
    // -----------------------------------------------------------------
    std::cout << "\n测试复调轨门限因子按声部估\n";
    {
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        // quantizeTiming() 末尾按 (start, pitch) 重排 notes，别按索引取。
        auto durOf = [](const MidiData& d, long start, int pitch) -> long {
            for (const auto& n : d.notes)
                if (n.startTicks == start && n.pitch == pitch) return n.durationTicks;
            return -1;
        };
        const KeyEstimate c{0, true};

        // 钢琴双手：左手 24 个八分连奏音（dur == ioi == 240），右手是门限
        // 70% 的四分音符（336 tick / 480 间隔）。整轨音头每 240 tick 一个，
        // 第一遍里右手 336/240 = 1.4 被当无效样本丢掉、左手 240/240 = 1.0
        // 灌满样本，全局 gate 落到 1.0，右手 12 个四分音符全被写成附点八分。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Piano";
        for (int i = 0; i < 24; i++) add(d, i * 240L, 240, 48 + i % 3);
        const int scale[12] = {60, 62, 64, 65, 67, 69, 71, 72, 71, 69, 67, 65};
        for (int i = 0; i < 12; i++)
            add(d, i * 480L, (i < 11) ? 336 : 480, scale[i]);

        const QuantizeReport rep = quantizeTiming(d);
        check(rep.gate == 1.0,
              "全局 gate 仍是旧口径的 1.0（其余音符逐字节不变），实际: " +
                  std::to_string(rep.gate));
        check(rep.laneGate > 0.68 && rep.laneGate < 0.72,
              "本声部口径另估出门限 0.7，实际: " + std::to_string(rep.laneGate));
        check(durOf(d, 480, 62) == 480 && durOf(d, 2880, 71) == 480,
              "右手 336 tick 的门限音还原成 480，实际: " +
                  std::to_string(durOf(d, 480, 62)));
        check(durOf(d, 5280, 65) == 480,
              "末音没有 ioi 参照，不被虚增成 720，实际: " +
                  std::to_string(durOf(d, 5280, 65)));
        check(durOf(d, 0, 48) == 240 && durOf(d, 240, 49) == 240,
              "左手连奏八分音不被门限还原带偏，实际: " +
                  std::to_string(durOf(d, 0, 48)));

        const std::string jp = formatJianpu(d, c);
        check(jp.find("1 2 3 4  |") != std::string::npos,
              "右手第 1 小节读成四个四分音符（旧版是附点八分）：" + jp);
        check(jp.find("5 6 7 1'  |") != std::string::npos,
              "右手第 2 小节同样读成 4 拍");
        check(jp.find("7 6 5 4  |") != std::string::npos,
              "右手第 3 小节同样读成 4 拍");
        check(jp.find("1_. 2_. 3_. 4_.") == std::string::npos,
              "不再写成「附点八分」串");
        check(jp.find("1,_ #1,_ 2,_") != std::string::npos,
              "左手 24 个八分连奏音仍单独成声部、时值一字不改");
        check(jp.find("-_  |") == std::string::npos &&
                  jp.find("-=  |") == std::string::npos,
              "末音虚增会让谱面凭空多一小节，不许出现");

        const std::string xml = renderMusicXml(d, c);
        check(xml.find("<type>16th</type>") == std::string::npos &&
                  xml.find("<rest/>") == std::string::npos,
              "MusicXML 里不再补出 12 个假的 16 分休止");
        const std::string html = renderHtml(d, c, "t");
        auto countOf = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) { n++; pos++; }
            return n;
        };
        check(countOf(html, "class='note quarter'") == 12,
              "HTML 是 12 个四分列，实际: " +
                  std::to_string(countOf(html, "class='note quarter'")));
        check(countOf(html, "class='note eighth'") == 24,
              "HTML 是 24 个八分列，实际: " +
                  std::to_string(countOf(html, "class='note eighth'")));

        // 反向约束一：单声部轨的 gate 完全走旧口径，本声部支路不启用。
        MidiData mono;
        mono.division = 480;
        mono.timeSig.valid = true;
        mono.trackNames[0] = "Vocal";
        for (int i = 0; i < 12; i++) add(mono, i * 480L, 403, 60 + i % 7);
        add(mono, 5760, 480, 67);
        const QuantizeReport mr = quantizeTiming(mono);
        check(mr.gate > 0.82 && mr.gate < 0.86,
              "单声部轨仍估出 0.84 的全局门限，实际: " +
                  std::to_string(mr.gate));
        check(mr.laneGate == 1.0,
              "没有声部音头交错时不启用本声部支路");
        check(durOf(mono, 480, 61) == 480,
              "单声部轨的门限还原结果不变，实际: " +
                  std::to_string(durOf(mono, 480, 61)));

        // 反向约束二：只有被整轨音头挡住的音才走支路；若本声部口径估不出
        // 显著更短的门限（样本不足 8 个），laneGate 必须退回 1.0。
        MidiData few;
        few.division = 480;
        few.timeSig.valid = true;
        few.trackNames[0] = "Piano";
        for (int i = 0; i < 6; i++) add(few, i * 480L, 336, 60 + i);
        for (int i = 0; i < 12; i++) add(few, i * 240L + 120, 240, 48);
        const QuantizeReport fr = quantizeTiming(few);
        check(fr.laneGate == 1.0,
              "本声部样本不足时不臆造门限，实际: " +
                  std::to_string(fr.laneGate));
    }

    // -----------------------------------------------------------------
    // v1.58.0: MusicXML 休止符时值拆成标准时值之和
    //   <duration> 精确但 <type> 是 durTypeDot() 猜的近似值时，MuseScore
    //   按 type 画形状、按 duration 推进游标，谱面会把休止符画错。
    // -----------------------------------------------------------------
    std::cout << "\n测试 MusicXML 休止符时值一致性\n";
    {
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        const KeyEstimate c{0, true};

        // 逐行取出所有 <note><rest/>，核对 duration 与 type/dot 是否严格一致。
        auto restRows = [](const std::string& x) {
            std::vector<std::string> rows;
            size_t pos = 0;
            while ((pos = x.find("<note><rest/>", pos)) != std::string::npos) {
                const size_t end = x.find("</note>", pos);
                if (end == std::string::npos) break;
                rows.push_back(x.substr(pos, end + 7 - pos));
                pos = end + 7;
            }
            return rows;
        };
        auto fieldNum = [](const std::string& row, const std::string& tag) {
            const size_t p = row.find(tag);
            if (p == std::string::npos) return -1;
            const size_t b = p + tag.size();
            const size_t e = row.find('<', b);
            if (e == std::string::npos) return -1;
            return std::stoi(row.substr(b, e - b));
        };
        auto fieldStr = [](const std::string& row, const std::string& tag) {
            const size_t p = row.find(tag);
            if (p == std::string::npos) return std::string();
            const size_t b = p + tag.size();
            const size_t e = row.find('<', b);
            return e == std::string::npos ? std::string() : row.substr(b, e - b);
        };
        auto badRests = [&](const std::string& x, int div) {
            static const struct { const char* name; double beats; } kTypes[] = {
                {"whole", 4.0}, {"half", 2.0}, {"quarter", 1.0},
                {"eighth", 0.5}, {"16th", 0.25}, {"32nd", 0.125}, {"64th", 0.0625},
            };
            int bad = 0;
            for (const auto& row : restRows(x)) {
                const int dur = fieldNum(row, "<duration>");
                if (dur < 0) continue;
                const std::string tp = fieldStr(row, "<type>");
                double want = 1.0;
                bool known = false;
                for (const auto& k : kTypes) {
                    if (tp == k.name) { want = k.beats; known = true; break; }
                }
                if (!known) { bad++; continue; }
                if (row.find("<dot/>") != std::string::npos) want *= 1.5;
                if (std::abs(dur / (double)div - want) > 1e-6) bad++;
            }
            return bad;
        };
        auto measureSums = [](const std::string& x) {
            std::vector<long> sums;
            size_t pos = 0;
            while ((pos = x.find("<measure", pos)) != std::string::npos) {
                const size_t open = x.find('>', pos);
                const size_t end = x.find("</measure>", open);
                if (open == std::string::npos || end == std::string::npos) break;
                const std::string body = x.substr(open + 1, end - open - 1);
                long sum = 0;
                size_t p = 0;
                while ((p = body.find("<note>", p)) != std::string::npos) {
                    const size_t ne = body.find("</note>", p);
                    if (ne == std::string::npos) break;
                    const std::string row = body.substr(p, ne - p);
                    const size_t dp = row.find("<duration>");
                    if (dp != std::string::npos) {
                        const size_t b = dp + 10, e = row.find('<', b);
                        if (e != std::string::npos)
                            sum += std::stol(row.substr(b, e - b));
                    }
                    p = ne + 7;
                }
                sums.push_back(sum);
                pos = end + 10;
            }
            return sums;
        };

        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Vocal";
        add(d, 0, 120, 60);        // 小节 1 末尾剩 1800 = 3.75 拍
        add(d, 1920, 480, 62);     // 小节 2 末尾剩 1440 = 3 拍（精确对照）
        add(d, 3840, 120, 64);     // 小节 3：间隙 840 = 1.75 拍
        add(d, 4800, 120, 65);     //            间隙 600 = 1.25 拍
        add(d, 5520, 240, 67);
        const std::string xml = renderMusicXml(d, c);

        check(badRests(xml, 480) == 0,
              "全部休止符 duration 与 type/dot 严格一致，实际不一致: " +
                  std::to_string(badRests(xml, 480)));
        check(xml.find("<duration>840</duration>") == std::string::npos &&
                  xml.find("<duration>600</duration>") == std::string::npos &&
                  xml.find("<duration>1800</duration>") == std::string::npos,
              "三段不规则间隙不再写成单个近似休止符");
        check(xml.find("<note><rest/><duration>720</duration><voice>1</voice>"
                       "<type>quarter</type><dot/></note>") != std::string::npos,
              "1.75 拍拆出附点四分休止（720）");
        check(xml.find("<note><rest/><duration>480</duration><voice>1</voice>"
                       "<type>quarter</type></note>") != std::string::npos,
              "1.25 拍拆出四分休止（480）");
        check(xml.find("<note><rest/><duration>360</duration><voice>1</voice>"
                       "<type>eighth</type><dot/></note>") != std::string::npos,
              "3.75 拍拆出附点八分休止（360）");
        check(xml.find("<note><rest/><duration>120</duration><voice>1</voice>"
                       "<type>16th</type></note>") != std::string::npos,
              "余下的十六分休止也单独成符");
        const std::vector<long> sums = measureSums(xml);
        check(sums.size() == 3 && sums[0] == 1920 && sums[1] == 1920 &&
                  sums[2] == 1920,
              "三个小节的总时长都守恒为 1920 tick");
        check(restRows(xml).size() == 7,
              "拆出 7 个休止符（3 段拆 6 个 + 1 个精确对照），实际: " +
                  std::to_string(restRows(xml).size()));

        // 精确档不许被拆散：3 拍的附点二分休止仍是单个 note。
        auto countOf = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) { n++; pos += sub.size(); }
            return n;
        };
        check(countOf(xml, "<note><rest/><duration>1440</duration><voice>1</voice>"
                           "<type>half</type><dot/></note>") == 2,
              "3 拍精确档逐字节保持（3.75 拍拆出的那段 + 第 3 小节对照）");

        // 音符路径完全不动：仍是八分 / 十六分 / 四分。
        check(xml.find("<type>eighth</type>") != std::string::npos &&
                  xml.find("<type>16th</type>") != std::string::npos &&
                  xml.find("<type>quarter</type>") != std::string::npos,
              "音符时值符号不受拆分影响");

        // 反向闸门：不足一个 64 分音符的极不规则间隙无法精确拆，
        // 必须保留旧的单一休止符兜底，不许擅自改动时间推进。
        MidiData odd;
        odd.division = 480;
        odd.timeSig.valid = true;
        odd.trackNames[0] = "Vocal";
        add(odd, 0, 470, 60);
        add(odd, 480, 480, 62);
        const std::string oddXml = renderMusicXml(odd, c);
        check(oddXml.find("<duration>10</duration>") != std::string::npos,
              "10 tick 的不规则间隙保留旧兜底、时长不丢失");
        check(countOf(oddXml, "<duration>10</duration>") == 1,
              "不规则间隙只写一个休止符，不拆成多个");
        check(countOf(oddXml, "<note><rest/>") == 2,
              "除 10 tick 兜底外，小节末仍照常补一个半休止");

        // 反向闸门：全小节休止 <rest measure="yes"/> 是标准写法，不拆。
        MidiData empty;
        empty.division = 480;
        empty.timeSig.valid = true;
        empty.trackNames[0] = "Vocal";
        add(empty, 0, 480, 60);
        add(empty, 3840, 480, 62);   // 第 2 小节完全空
        const std::string emptyXml = renderMusicXml(empty, c);
        check(emptyXml.find("<rest measure=\"yes\"/>") != std::string::npos,
              "整小节空档仍写成全小节休止");
    }

    // v1.59.0: 小节中间的休止符必须精确拆段，谱面拍数与拍号守恒
    // -----------------------------------------------------------------
    std::cout << "\n测试休止符精确拆段与拍数守恒\n";
    {
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        auto countOf = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        const KeyEstimate c{0, true};

        // 4/4 两小节：840(1.75 拍) 与 600(1.25 拍) 两段间隙夹在小节中间，
        // 后面紧跟音头。旧版按最近档记成 0.(1.5 拍) / 0(1 拍)，只读出 3.5 拍。
        MidiData mid;
        mid.division = 480;
        mid.timeSig.valid = true;
        mid.trackNames[0] = "Vocal";
        add(mid, 0, 120, 60);
        add(mid, 960, 120, 62);
        add(mid, 1680, 240, 64);
        add(mid, 1920, 480, 65);
        add(mid, 2400, 480, 67);
        add(mid, 2880, 480, 69);
        add(mid, 3360, 480, 71);
        const std::string jp = formatJianpu(mid, c);
        check(jp.find("1= 0. -= 2= 0 -= 3_") != std::string::npos,
              "1.75 / 1.25 拍休止精确拆成 0. -= / 0 -=：" + jp);
        check(jp.find("1= 0. 2= 0 3_") == std::string::npos,
              "旧的按最近档近似写法不再出现：" + jp);
        check(countOf(jp, "-=") == 2,
              "两段各补一个十六分续写，实际: " +
                  std::to_string(countOf(jp, "-=")));
        check(jp.find("4 5 6 7") != std::string::npos,
              "第 2 小节四个四分音符逐字节不变");
        check(jp.find("1=") != std::string::npos &&
                  jp.find("3_") != std::string::npos,
              "音符本身的时值记号不受休止拆段影响");

        // rest_split 的第 3 小节原先被误当作「末小节惯例」，其实同一缺陷：
        // 现在也必须拆段并守恒 4 拍。
        MidiData tail;
        tail.division = 480;
        tail.timeSig.valid = true;
        tail.trackNames[0] = "Vocal";
        add(tail, 3840, 120, 64);
        add(tail, 4800, 120, 65);
        add(tail, 5520, 240, 67);
        const std::string jt = formatJianpu(tail, c);
        check(jt.find("0. -= ") != std::string::npos &&
                  jt.find("0 -= ") != std::string::npos,
              "最后一小节的两段不规则休止也拆段：" + jt);
        check(jt.find("0. 4=") == std::string::npos,
              "末小节不再少 0.5 拍：" + jt);

        // 反向闸门：小节末 3.75 拍的旧拆段写法必须逐字节保持。
        MidiData end;
        end.division = 480;
        end.timeSig.valid = true;
        end.trackNames[0] = "Vocal";
        add(end, 0, 120, 60);
        add(end, 1920, 480, 62);
        const std::string je = formatJianpu(end, c);
        check(je.find("0 - - -_.") != std::string::npos,
              "小节末 3.75 拍仍写成 0 - - -_.，新路径不改变它：" + je);

        // 反向闸门：精确档休止仍是单个符号，不许被拆散。
        MidiData exact;
        exact.division = 480;
        exact.timeSig.valid = true;
        exact.trackNames[0] = "Vocal";
        add(exact, 0, 480, 60);
        add(exact, 960, 480, 62);      // 间隙恰好 1 拍
        const std::string jx = formatJianpu(exact, c);
        check(jx.find("1 0 2") != std::string::npos,
              "1 拍精确档休止仍是单个 0，不碎片化：" + jx);
        check(jx.find("0_. -%%") == std::string::npos,
              "精确档不许拆成 0_. -%%：" + jx);

        // 反向闸门：不足最小时值的零头无法精确拆，保留旧的最近档写法。
        // 460 tick = 0.958 拍，余量 100 tick 拆不到 60 的整数档。
        MidiData odd;
        odd.division = 480;
        odd.timeSig.valid = true;
        odd.trackNames[0] = "Vocal";
        add(odd, 460, 480, 60);
        add(odd, 940, 480, 62);
        add(odd, 1420, 500, 64);
        const std::string jo = formatJianpu(odd, c);
        check(jo.find("0_. -%%") == std::string::npos,
              "拆不干净的 0.958 拍仍按最近档记，不碎片化：" + jo);
        check(jo.find("0 1") != std::string::npos,
              "拆不干净的间隙仍记成一拍 0：" + jo);
    }


    // -----------------------------------------------------------------
    // v1.60.0: HTML 谱面必须把附点画出来。DurStyle::dotted 与 CSS 的
    // .dotted .num::after 一直在，noteColumn() 却没把 class 拼上去，
    // 0.75 拍画成八分、1.5 拍画成四分，视觉拍数凭空少 1/3。
    // -----------------------------------------------------------------
    std::cout << "\n测试 HTML 附点标记\n";
    {
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        auto countOf = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        const KeyEstimate c{0, true};

        // 4/4 一小节：0.75 / 0.375 / 0.375 / 1.5 / 1.0 拍，首尾相接不留空档，
        // 免得时值量化的补空档逻辑改掉这些精确档位。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Vocal";
        add(d, 0, 360, 60);
        add(d, 360, 180, 62);
        add(d, 540, 180, 64);
        add(d, 720, 720, 65);
        add(d, 1440, 480, 67);
        const std::string h = renderHtml(d, c, "t");
        check(countOf(h, "class='note eighth dotted'") == 1,
              "0.75 拍是附点八分列：" + h.substr(0, 200));
        check(countOf(h, "class='note sixteenth dotted'") == 2,
              "两个 0.375 拍都是附点十六分列");
        check(countOf(h, "class='note quarter dotted'") == 1,
              "1.5 拍是附点四分列");
        check(h.find("class='note quarter'") != std::string::npos,
              "1 拍精确档仍是不带点的四分列");
        check(h.find("class='note half dotted'") == std::string::npos,
              "二分列不该带附点");
        check(h.find("class='note whole dotted'") == std::string::npos,
              "全音符列不该带附点");
        const std::string jp = formatJianpu(d, c);
        check(jp.find("1_. 2=. 3=. 4. 5") != std::string::npos,
              "文本谱的附点记号不受 HTML 修复影响：" + jp);

        // 附点休止符：2400..2760 留 360 tick（0.75 拍）间隙，HTML 也要画点。
        MidiData r;
        r.division = 480;
        r.timeSig.valid = true;
        r.trackNames[0] = "Vocal";
        add(r, 1920, 480, 60);
        add(r, 2760, 720, 62);
        add(r, 3480, 240, 64);
        const std::string hr = renderHtml(r, c, "t");
        check(countOf(hr, "class='note eighth dotted'") == 1,
              "0.75 拍附点八分休止也画点");

        // 和弦列：三个音同时发 0.75 拍，附点只挂在最低音那个 tone 上。
        MidiData ch;
        ch.division = 480;
        ch.timeSig.valid = true;
        ch.trackNames[0] = "Vocal";
        add(ch, 0, 360, 60);
        add(ch, 0, 360, 64);
        add(ch, 0, 360, 67);
        add(ch, 360, 1560, 69);
        const std::string hc = renderHtml(ch, c, "t");
        check(countOf(hc, "class='tone dotted'") == 1,
              "和弦列只画一个附点（挂在最低音）：" + hc.substr(0, 200));
        check(hc.find("class='note chordcol eighth'") != std::string::npos,
              "和弦列本身仍是 eighth 档");
        check(hc.find("class='note chordcol eighth dotted'") == std::string::npos,
              "和弦整列不挂 dotted，否则每个音都会各画一个点");

        // 3 拍长音靠两条延音线表达（简谱 5 - -），不该再画附点。
        MidiData lg;
        lg.division = 480;
        lg.timeSig.valid = true;
        lg.trackNames[0] = "Vocal";
        add(lg, 0, 1440, 60);
        add(lg, 1440, 480, 62);
        const std::string hl = renderHtml(lg, c, "t");
        check(hl.find("class='note half dotted'") == std::string::npos,
              "3 拍长音不画附点（durStyleOf 的 3.0 档已收窄语义）");
        check(hl.find("class='note half'") != std::string::npos &&
                  hl.find("--n:2") != std::string::npos,
              "3 拍长音仍是二分列加两条延音线");
    }

    // ---- v1.182.0：跨小节的非整拍延续段不能被记成整拍 ----
    // 4/4 里 tick 1680（3.5 拍）起一个 1 拍的音，被小节线 1920 切成
    // 0.5 + 0.5 拍。文本谱写 `-_`、MusicXML 写 240 tick + tie；旧 HTML
    // 把续段 llround 成 1 拍、画一个 quarter 的 `-`，该小节多出 0.5 拍。
    {
        auto addCross = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        const KeyEstimate kc{0, true};
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.timeSig.numerator = 4;
        d.timeSig.denomPow = 2;
        d.trackNames[0] = "Vocal";
        addCross(d, 1680, 480, 60);
        const std::string h = renderHtml(d, kc, "t");
        const std::string txt = formatJianpu(d, kc);
        // 按小节拆出 HTML：第 2 小节只有 1 列，必须是 eighth（0.5 拍）。
        const size_t bar2 = h.find("<span class='measure'", h.find("<span class='measure'") + 1);
        const size_t bar2end = h.find("<span class='measure'", bar2 + 1);
        const std::string second = h.substr(bar2, bar2end == std::string::npos
                                                    ? std::string::npos : bar2end - bar2);
        check(second.find("class='note eighth'") != std::string::npos &&
                  second.find("class='note quarter'") == std::string::npos,
              "跨小节 0.5 拍续段是 eighth 列，不是整拍 quarter：" +
                  second.substr(0, 160));
        check(txt.find("1_") != std::string::npos,
              "文本谱同口径：音头带 0.5 拍后缀：" + txt);
    }


    // ---- v1.61.0：HTML 休止符按精确档位之和拆列 ----
    {
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        auto countOf = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        const KeyEstimate c{0, true};

        // 4/4 两小节：1.75 拍与 1.25 拍间隙夹在小节中间，第二小节
        // 四个四分音符保证第一小节不是末小节。旧版画成 1.5 + 1 拍，
        // 两段共少 0.5 拍；修复后拆成 1.5+0.25 / 1+0.25 四个 0 列。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Vocal";
        add(d, 0, 120, 60);
        add(d, 960, 120, 62);
        add(d, 1680, 240, 64);
        add(d, 1920, 480, 65);
        add(d, 2400, 480, 67);
        add(d, 2880, 480, 69);
        add(d, 3360, 480, 71);
        const std::string h = renderHtml(d, c, "t");
        check(countOf(h, "class='note quarter dotted'") == 1,
              "1.75 拍的第一段仍是附点四分列");
        check(countOf(h, "<span class='note sixteenth'><span class='oct'></span>"
                         "<span class='core'><span class='num'>0</span>") == 2,
              "1.75 / 1.25 拍各补一个十六分休止续列：" + h.substr(0, 200));
        check(countOf(h, "class='note quarter'") >= 5,
              "1.25 拍的第一段仍是四分列，第二小节四个四分音符不变");
        check(countOf(h, "<span class='num'>0</span>") == 4,
              "两段间隙共拆出 4 个 0 列（1.5+0.25 / 1+0.25）");
        const std::string jp = formatJianpu(d, c);
        check(jp.find("0. -=") != std::string::npos &&
                  jp.find("0 -=") != std::string::npos,
              "文本谱仍是精确拆段，HTML 与它逐段对齐：" + jp.substr(0, 200));

        // 精确档不许碎片化：0.75 拍休止仍是单列附点八分。
        // 这里只数休止列（num 是 0）：同曲里 1320 tick 的音是 2.75 拍，
        // v1.155.0 起它自己也会拆成「二分 + 附点八分」两列，直接数
        // class 会把那个 '-' 续列也算进来。
        MidiData e;
        e.division = 480;
        e.timeSig.valid = true;
        e.trackNames[0] = "Vocal";
        add(e, 0, 240, 60);
        add(e, 600, 1320, 62);       // gap 360 = 0.75 拍
        const std::string he = renderHtml(e, c, "t");
        check(countOf(he, "<span class='note eighth dotted'><span class='oct'></span>"
                          "<span class='core'><span class='num'>0</span>") == 1,
              "0.75 拍精确档仍是单个附点八分休止列");
        check(countOf(he, "<span class='num'>0</span>") == 1,
              "精确档不碎片化，只画一个 0 列");

        // 2.5 拍 -> 二分(2.0) + 八分(0.5) 两列。
        MidiData f;
        f.division = 480;
        f.timeSig.valid = true;
        f.trackNames[0] = "Vocal";
        add(f, 0, 120, 60);
        add(f, 1320, 600, 62);       // gap 1200 = 2.5 拍
        const std::string hf = renderHtml(f, c, "t");
        check(hf.find("--n:1") != std::string::npos &&
                  hf.find("class='note eighth'") != std::string::npos,
              "2.5 拍拆成二分休止 + 八分休止");
        check(countOf(hf, "<span class='num'>0</span>") == 2,
              "2.5 拍只拆两列，不碎片化");

        // 拆不干净的间隙（460 tick = 0.958 拍，不是 1/16 拍整数倍）
        // 必须保留旧的最近档单列兜底，与另外两端口径一致。
        MidiData g;
        g.division = 480;
        g.timeSig.valid = true;
        g.trackNames[0] = "Vocal";
        add(g, 0, 240, 60);
        add(g, 700, 1220, 62);       // gap 460
        const std::string hg = renderHtml(g, c, "t");
        check(countOf(hg, "<span class='num'>0</span>") == 1,
              "拆不干净的 0.958 拍仍按最近档画一个 0 列");
        check(hg.find("--n:1") == std::string::npos,
              "兜底路径不擅自改成 2 拍");
    }

    {
        // ---- MusicXML 连梁（<beam>）----
        // 没有 <beam> 时 MuseScore 只能靠自动连梁，混合时值 / 跨拍连音会连错。
        // 口径与 HTML 端减时线一致：同小节、同谱表、同声部、首尾相接、
        // 同一拍（三连音例外）；时值 >= 四分不画梁。
        std::cout << "\n测试 MusicXML <beam> 连梁\n";
        auto add = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        auto countOf = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        KeyEstimate c{0, true};

        // 同拍两个八分 + 一个四分：八分成一组，四分不画梁。
        MidiData a;
        a.division = 480;
        a.timeSig.valid = true;
        a.trackNames[0] = "Vocal";
        add(a, 0, 240, 60);
        add(a, 240, 240, 62);
        add(a, 480, 480, 64);
        const std::string ax = renderMusicXml(a, c);
        check(countOf(ax, "<beam number=\"1\">begin</beam>") == 1 &&
                  countOf(ax, "<beam number=\"1\">end</beam>") == 1,
              "同拍两个八分连成一组梁（begin/end 各一）");
        check(countOf(ax, "<beam ") == 2,
              "四分音符不参与连梁，全曲只有 2 个 <beam> 元素");
        const size_t aType = ax.find("<type>eighth</type>");
        const size_t aBeam = ax.find("<beam number=\"1\">begin</beam>");
        check(aType != std::string::npos && aBeam != std::string::npos &&
                  aType < aBeam,
              "<beam> 排在 <type> 之后（MusicXML 子元素顺序）");

        // 跨拍不连：两拍各自成一组。
        MidiData b;
        b.division = 480;
        b.timeSig.valid = true;
        b.trackNames[0] = "Vocal";
        add(b, 0, 240, 60);
        add(b, 240, 240, 62);
        add(b, 480, 240, 64);
        add(b, 720, 240, 65);
        const std::string bx = renderMusicXml(b, c);
        check(countOf(bx, "<beam number=\"1\">begin</beam>") == 2 &&
                  countOf(bx, "<beam number=\"1\">end</beam>") == 2,
              "按拍分组：跨拍的两个八分各成一组，不连成跨强拍长梁");

        // 一拍四个十六分：一级梁 + 二级梁都成一组（begin/continue*2/end）。
        MidiData s;
        s.division = 480;
        s.timeSig.valid = true;
        s.trackNames[0] = "Vocal";
        add(s, 0, 120, 60);
        add(s, 120, 120, 62);
        add(s, 240, 120, 64);
        add(s, 360, 120, 65);
        add(s, 480, 1440, 67);
        const std::string sx = renderMusicXml(s, c);
        check(countOf(sx, "<beam number=\"2\">begin</beam>") == 1 &&
                  countOf(sx, "<beam number=\"2\">continue</beam>") == 2 &&
                  countOf(sx, "<beam number=\"2\">end</beam>") == 1,
              "十六分音符连出二级梁（begin/continue/continue/end）");

        // 十六 + 十六 + 八分：一级梁连三个，二级梁只覆盖前面两个十六分。
        MidiData m;
        m.division = 480;
        m.timeSig.valid = true;
        m.trackNames[0] = "Vocal";
        add(m, 0, 120, 60);
        add(m, 120, 120, 62);
        add(m, 240, 240, 64);
        add(m, 480, 1440, 65);
        const std::string mx = renderMusicXml(m, c);
        check(countOf(mx, "<beam number=\"1\">begin</beam>") == 1 &&
                  countOf(mx, "<beam number=\"1\">continue</beam>") == 1 &&
                  countOf(mx, "<beam number=\"1\">end</beam>") == 1,
              "混合时值：一级梁仍连成一组三颗音");
        check(countOf(mx, "<beam number=\"2\">begin</beam>") == 1 &&
                  countOf(mx, "<beam number=\"2\">end</beam>") == 1,
              "次级梁只盖住两个十六分，不延伸到八分上");

        // 十六 + 八分 + 十六：二级梁的两颗参与者各自孤立，不能整层丢掉。
        // 少了第二层梁，记谱软件就把十六分显示成八分；HTML 端却按
        // 自身时值画两条减时线，两端读出的节奏会分叉。
        MidiData h;
        h.division = 480;
        h.timeSig.valid = true;
        h.trackNames[0] = "Vocal";
        add(h, 0, 120, 60);
        add(h, 120, 240, 62);
        add(h, 360, 120, 64);
        add(h, 480, 1440, 65);
        const std::string hx = renderMusicXml(h, c);
        check(countOf(hx, "<beam number=\"2\">forward hook</beam>") == 1 &&
                  countOf(hx, "<beam number=\"2\">backward hook</beam>") == 1,
              "二级梁两颗孤立项各画一个钩形梁，组首 forward / 组尾 backward");
        check(countOf(hx, "<beam number=\"2\">begin</beam>") == 0 &&
                  countOf(hx, "<beam number=\"2\">continue</beam>") == 0 &&
                  countOf(hx, "<beam number=\"2\">end</beam>") == 0,
              "孤立项不伪装成长梁，钩不会跨过中间的八分");
        check(countOf(hx, "<beam number=\"2\"") == 2,
              "参与连梁的每颗十六分都带第二层梁（层级完整）");
        check(countOf(hx, "<beam number=\"1\">begin</beam>") == 1 &&
                  countOf(hx, "<beam number=\"1\">continue</beam>") == 1 &&
                  countOf(hx, "<beam number=\"1\">end</beam>") == 1,
              "一级梁仍把三颗音连成一组");

        // 孤立的八分（后面跟着休止）：单颗音不画梁。
        MidiData iso;
        iso.division = 480;
        iso.timeSig.valid = true;
        iso.trackNames[0] = "Vocal";
        add(iso, 0, 480, 60);
        add(iso, 480, 240, 62);      // 八分，之后是 240 tick 休止
        add(iso, 960, 960, 64);
        const std::string ix = renderMusicXml(iso, c);
        check(countOf(ix, "<beam ") == 0,
              "休止打断连梁：孤立八分不画梁");

        // 复拍子：6/8 的梁组是附点四分（三个八分一组），不是每个八分一组。
        // 按「分母分之一」算拍长的话，六个八分全落在不同的拍上，一条梁都
        // 画不出来——旧版正是如此，而 HTML 端与它同一口径，一起画错。
        MidiData s68;
        s68.division = 480;
        s68.timeSig.valid = true;
        s68.timeSig.numerator = 6;
        s68.timeSig.denomPow = 3;      // 6/8
        s68.trackNames[0] = "Vocal";
        for (int i = 0; i < 6; ++i) add(s68, 240L * i, 240, 60 + i);
        const std::string s68x = renderMusicXml(s68, c);
        check(countOf(s68x, "<beam number=\"1\">begin</beam>") == 2 &&
                  countOf(s68x, "<beam number=\"1\">continue</beam>") == 2 &&
                  countOf(s68x, "<beam number=\"1\">end</beam>") == 2,
              "6/8 六个八分连成两组三音，而不是六个单颗音各成一组");
        check(countOf(s68x, "<beam ") == 6,
              "6/8 全曲共 6 个 <beam> 元素（两组各三颗音）");

        // 3/8：整小节三个八分连成一组（分子能被 3 整除且分母 >= 8）。
        MidiData s38;
        s38.division = 480;
        s38.timeSig.valid = true;
        s38.timeSig.numerator = 3;
        s38.timeSig.denomPow = 3;      // 3/8
        s38.trackNames[0] = "Vocal";
        for (int i = 0; i < 3; ++i) add(s38, 240L * i, 240, 60 + i);
        const std::string s38x = renderMusicXml(s38, c);
        check(countOf(s38x, "<beam number=\"1\">begin</beam>") == 1 &&
                  countOf(s38x, "<beam number=\"1\">continue</beam>") == 1 &&
                  countOf(s38x, "<beam number=\"1\">end</beam>") == 1,
              "3/8 整小节三个八分连成一组");

        // 分组边长本身：单拍子一拍、复拍子附点拍（1/分母 x 3）。
        check(TimeSignature{4, 2, true}.beamUnitTicks(480) == 480,
              "4/4 的分组边长是一拍");
        check(TimeSignature{3, 2, true}.beamUnitTicks(480) == 480,
              "3/4 的分组边长也是一拍");
        check(TimeSignature{2, 1, true}.beamUnitTicks(480) == 960,
              "2/2 的分组边长是二分音符");
        check(TimeSignature{6, 3, true}.beamUnitTicks(480) == 720,
              "6/8 的分组边长是附点四分（三个八分）");
        check(TimeSignature{9, 3, true}.beamUnitTicks(480) == 720,
              "9/8 同样是附点四分一组");
        check(TimeSignature{3, 3, true}.beamUnitTicks(480) == 720,
              "3/8 整小节一组");
        // 大谱表：按谱表分组，且 <staff> 必须排在 <beam> 之前。
        MidiData g;
        g.division = 480;
        g.timeSig.valid = true;
        g.trackNames[0] = "Piano";
        add(g, 0, 240, 84);          // 上行谱两个八分
        add(g, 240, 240, 86);
        add(g, 480, 240, 36);        // 下行谱两个八分
        add(g, 720, 240, 38);
        const std::string gx = renderMusicXml(g, c);
        check(gx.find("<staff>1</staff><beam number=\"1\">begin</beam>") !=
                  std::string::npos,
              "大谱表上行谱的梁落在 staff 1，且 <beam> 排在 <staff> 之后");
        check(gx.find("<staff>2</staff><beam number=\"1\">begin</beam>") !=
                  std::string::npos,
              "大谱表下行谱的梁落在 staff 2，不跨谱表连梁");

        // 三十二分 + 十六分 + 三十二分 + 八分：三级梁同样两颗孤立项，
        // 而二级梁仍是一整段 begin/continue/end。
        MidiData h3;
        h3.division = 480;
        h3.timeSig.valid = true;
        h3.trackNames[0] = "Vocal";
        add(h3, 0, 60, 60);
        add(h3, 60, 120, 62);
        add(h3, 180, 60, 64);
        add(h3, 240, 240, 65);
        add(h3, 480, 1440, 67);
        const std::string h3x = renderMusicXml(h3, c);
        check(countOf(h3x, "<beam number=\"3\">forward hook</beam>") == 1 &&
                  countOf(h3x, "<beam number=\"3\">backward hook</beam>") == 1,
              "三级梁的孤立项也画 forward/backward hook");
        check(countOf(h3x, "<beam number=\"2\">begin</beam>") == 1 &&
                  countOf(h3x, "<beam number=\"2\">continue</beam>") == 1 &&
                  countOf(h3x, "<beam number=\"2\">end</beam>") == 1,
              "三级梁孤立时二级梁仍是完整三音段");

        // 2/2 一拍（960 tick）内混合时值：组首孤立项 forward、
        // 组内中间孤立项 backward，末尾两颗连续十六分仍画 begin/end。
        MidiData mid;
        mid.division = 480;
        mid.timeSig.valid = true;
        mid.timeSig.numerator = 2;
        mid.timeSig.denomPow = 1;
        mid.trackNames[0] = "Vocal";
        add(mid, 0, 120, 60);
        add(mid, 120, 240, 62);
        add(mid, 360, 120, 64);
        add(mid, 480, 240, 65);
        add(mid, 720, 120, 67);
        add(mid, 840, 120, 69);
        add(mid, 960, 960, 72);
        const std::string midx = renderMusicXml(mid, c);
        check(countOf(midx, "<beam number=\"2\">forward hook</beam>") == 1 &&
                  countOf(midx, "<beam number=\"2\">backward hook</beam>") == 1 &&
                  countOf(midx, "<beam number=\"2\">begin</beam>") == 1 &&
                  countOf(midx, "<beam number=\"2\">end</beam>") == 1,
              "2/2 一拍内：组首/中间孤立项画钩，末尾连续段画 begin/end");

        // 完全孤立的十六分音符画的是符尾（flag），不该凭空出现梁或钩。
        MidiData iso16;
        iso16.division = 480;
        iso16.timeSig.valid = true;
        iso16.trackNames[0] = "Vocal";
        add(iso16, 0, 480, 60);
        add(iso16, 480, 120, 62);
        add(iso16, 960, 960, 64);
        const std::string i16x = renderMusicXml(iso16, c);
        check(countOf(i16x, "<beam ") == 0,
              "完全孤立的十六分音符画符尾而不是梁或钩");

        // ---- 大谱表方向记号的谱表归属（v1.68.0）----
        // 旧实现给整个声部只算一次「全曲多数音高侧」：同一声部整小节换到
        // 另一行谱时，力度记号会印到完全没有音符的空白谱行。下面第 2 小节
        // 全是低音，第 4 小节前半高音 / 后半低音且中途换档，全曲高音 10 个
        // 低音 6 个，多数侧仍是上行谱，正好复现这个缺陷。
        auto measureBody = [](const std::string& xml, int num) {
            const std::string tag = "<measure number=\"" + std::to_string(num) + "\">";
            const size_t a = xml.find(tag);
            if (a == std::string::npos) return std::string();
            const size_t b = xml.find("</measure>", a);
            return xml.substr(a, b == std::string::npos ? std::string::npos : b - a);
        };
        auto dirStaffs = [](const std::string& body) {
            std::vector<int> out;
            size_t pos = 0;
            while ((pos = body.find("<direction", pos)) != std::string::npos) {
                const size_t e = body.find("</direction>", pos);
                if (e == std::string::npos) break;
                const std::string d = body.substr(pos, e - pos);
                const size_t s = d.find("<staff>");
                if (s != std::string::npos)
                    out.push_back(std::stoi(d.substr(s + 7)));
                pos = e + 12;
            }
            return out;
        };
        MidiData sw;
        sw.division = 480;
        sw.timeSig.valid = true;
        sw.trackNames[0] = "Piano";
        sw.channelProgram[0] = 0;
        const int swBars[4][4] = {{72, 74, 76, 77}, {36, 40, 43, 48},
                                  {79, 81, 83, 84}, {72, 74, 43, 48}};
        for (int b = 0; b < 4; ++b)
            for (int i = 0; i < 4; ++i)
                add(sw, b * 1920 + i * 480, 480, swBars[b][i]);
        sw.dynamics.push_back({0, 30, 0});        // p
        sw.dynamics.push_back({1920, 100, 0});    // ff（第 2 小节，全低音）
        sw.dynamics.push_back({3840, 70, 0});     // mf
        sw.dynamics.push_back({6720, 110, 0});    // 第 4 小节第 3 拍中途换档
        const std::string swx = renderMusicXml(sw, c);
        check(swx.find("<staves>2</staves>") != std::string::npos,
              "换谱表样本被判为大谱表");
        const std::vector<int> d1 = dirStaffs(measureBody(swx, 1));
        const std::vector<int> d2 = dirStaffs(measureBody(swx, 2));
        const std::vector<int> d3 = dirStaffs(measureBody(swx, 3));
        const std::vector<int> d4 = dirStaffs(measureBody(swx, 4));
        check(!d1.empty() && d1 == std::vector<int>{1},
              "第 1 小节全在上行谱，方向记号标 staff 1");
        check(!d2.empty() && d2 == std::vector<int>(d2.size(), 2),
              "第 2 小节全在下行谱，方向记号全部标 staff 2（旧实现会标 1）");
        check(!d3.empty() && d3 == std::vector<int>{1},
              "第 3 小节回到上行谱，方向记号再次标 staff 1");
        check(measureBody(swx, 4).find("<offset>960</offset>") != std::string::npos &&
                  !d4.empty() && d4 == std::vector<int>(d4.size(), 2),
              "第 4 小节中途换档按拍位定位到后半小节的低音谱表");
        check(countOf(swx, "<staff>1</staff>") >= 4 &&
                  countOf(swx, "<staff>2</staff>") >= 4,
              "两行谱的音符与方向记号都实际出现");

        // ---- 大谱表跨谱表渐强楔形必须落同一谱表（v1.70.0）----
        // 旧实现每条 <direction> 的 <staff> 各自按拍位取：crescendo 起点在
        // 上行谱(1)、stop 落在下行谱(2)，一条 hairpin 被拆到两个谱表，
        // MuseScore 渲染成断裂的楔形。修复后以起点谱表为锚，stop 复用同一
        // <staff>，整条楔形留在同一行谱上。
        auto addGsw = [](MidiData& d, long start, long dur, int pitch) {
            NoteEvent n;
            n.startTicks = start;
            n.durationTicks = dur;
            n.rawDurationTicks = dur;
            n.pitch = pitch;
            n.channel = 0;
            n.track = 0;
            d.notes.push_back(n);
        };
        MidiData gsw;
        gsw.division = 480;
        gsw.timeSig.valid = true;
        gsw.trackNames[0] = "Piano";
        gsw.channelProgram[0] = 0;
        // 第 1 小节上行谱(72-77)，第 2 小节下行谱(34-48)：跨度 43、跨 C(60)
        const int gswHi[4] = {72, 74, 76, 77};
        const int gswLo[4] = {34, 38, 43, 48};
        for (int i = 0; i < 4; i++) {
            addGsw(gsw, i * 480, 480, gswHi[i]);
            addGsw(gsw, 1920 + i * 480, 480, gswLo[i]);
        }
        // CC11 斜坡 30->55->100（>=3 点、跨度>=24）-> 一条 crescendo，
        // 起点 tick 0（落在第 1 小节上行谱）、终点 tick 1920（落在第 2 小节下行谱）
        gsw.dynamics.push_back({0, 30, 0});
        gsw.dynamics.push_back({960, 55, 0});
        gsw.dynamics.push_back({1920, 100, 0});
        const KeyEstimate gswKey{0, true};
        const std::string gswx = renderMusicXml(gsw, gswKey);
        check(gswx.find("<staves>2</staves>") != std::string::npos,
              "跨谱表楔形样本被判为大谱表");
        auto wedgeStaffs = [](const std::string& xml) {
            std::vector<int> out;
            size_t pos = 0;
            while ((pos = xml.find("<direction", pos)) != std::string::npos) {
                const size_t e = xml.find("</direction>", pos);
                if (e == std::string::npos) break;
                const std::string d = xml.substr(pos, e - pos);
                if (d.find("wedge") != std::string::npos) {
                    const size_t s = d.find("<staff>");
                    if (s != std::string::npos)
                        out.push_back(std::stoi(d.substr(s + 7)));
                }
                pos = e + 12;
            }
            return out;
        };
        const std::vector<int> ws = wedgeStaffs(gswx);
        check(ws.size() == 2 && ws[0] == 1 && ws[1] == 1,
              "crescendo 起与 stop 止都落同一谱表（起点 staff 1），"
              "不再跨谱表断裂（旧实现 stop 落 staff 2）");
    }

    // -------------------------------------------------------------------
    // 段落名截断必须落在 UTF-8 字符边界上（v1.79.0）
    // 旧实现 text.substr(0, 40) 是**按字节**下刀：一个汉字 3 字节，40 不是 3 的
    // 倍数，最后一个字被劈成半截，剩下的孤立续字节（0x80..0xBF）让三端全是
    // 非法 UTF-8。MusicXML 更致命——解析器在第一个非法字节就报错，MuseScore
    // 会拒绝打开整份谱，而不是只丢一个段落名。
    // 新口径：上限 40 个字符（码点），截断点回退到序列首字节，半个字整个丢掉。
    // -------------------------------------------------------------------
    {
        // 严格 UTF-8 校验：首字节声明的长度必须整段都在，续字节必须是 10xxxxxx。
        auto utf8Valid = [](const std::string& s) {
            size_t i = 0;
            while (i < s.size()) {
                const unsigned char c = (unsigned char)s[i];
                size_t len = 0;
                if (c < 0x80) { i++; continue; }
                else if ((c & 0xE0) == 0xC0) len = 2;
                else if ((c & 0xF0) == 0xE0) len = 3;
                else if ((c & 0xF8) == 0xF0) len = 4;
                else return false;            // 孤立续字节 / 非法首字节
                if (i + len > s.size()) return false;
                for (size_t k = 1; k < len; k++)
                    if (((unsigned char)s[i + k] & 0xC0) != 0x80) return false;
                i += len;
            }
            return true;
        };
        auto utf8Prefix = [](const std::string& s, size_t maxChars) {
            size_t i = 0, c = 0;
            while (i < s.size() && c < maxChars) {
                const unsigned char b = (unsigned char)s[i];
                size_t len = 1;
                if ((b & 0xE0) == 0xC0) len = 2;
                else if ((b & 0xF0) == 0xE0) len = 3;
                else if ((b & 0xF8) == 0xF0) len = 4;
                if (i + len > s.size()) break;
                i += len;
                c++;
            }
            return s.substr(0, i);
        };

        const std::string cn19 = "副歌第一段从这里开始进入主歌的过渡段落";  // 19 字 / 57 字节
        std::string cn50;
        while (cn50.size() < 150) cn50 += "超长中文段落名称";   // 8 字一轮，停在 56 字
        const std::string ascii45 = "ABCDEFGHIJABCDEFGHIJABCDEFGHIJABCDEFGHIJABCDE";

        check(cn19.size() == 57 && cn50.size() > 150 && ascii45.size() == 45,
              "素材字节长度符合预期（19 字 = 57B，长名 > 150B）");

        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Melody";
        d.markers.push_back({0, cn19});
        d.markers.push_back({1920, cn50});
        d.markers.push_back({3840, ascii45});
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 88;
        n.startSeconds = 0; n.durationSeconds = 0.5;
        n.durationTicks = 480;
        for (int i = 0; i < 24; i++) {
            n.pitch = 60 + (i % 6);
            n.startTicks = i * 480;
            d.notes.push_back(n);
        }
        const KeyEstimate key{0, true};
        const std::string jp = formatJianpu(d, key);
        const std::string htm = renderHtml(d, key, "t");
        const std::string xml = renderMusicXml(d, key);

        check(jp.find(cn19) != std::string::npos,
              "19 字中文段落名一个字都不少（旧版只剩 13 字 + 半个字）");
        check(htm.find("<span class='section'>" + cn19 + "</span>") != std::string::npos,
              "HTML 里的中文段落名同样完整");
        check(xml.find("<words>" + cn19 + "</words>") != std::string::npos,
              "MusicXML 的 <words> 同样完整");

        const std::string cn40 = utf8Prefix(cn50, 40);
        const std::string cn41 = utf8Prefix(cn50, 41);
        check(cn40.size() == 120 && cn41.size() == 123,
              "40 个汉字 = 120 字节，第 41 个字的起点在 120");
        check(jp.find(cn40) != std::string::npos &&
              jp.find(cn41) == std::string::npos,
              "超长中文段落名截到 40 个字符（不是 40 字节）");
        check(jp.find(ascii45) == std::string::npos &&
              jp.find(ascii45.substr(0, 40)) != std::string::npos,
              "45 个 ASCII 字符同样截到 40 个字符，与旧版一致");

        check(utf8Valid(jp), "文本谱输出是合法 UTF-8");
        check(utf8Valid(htm), "HTML 输出是合法 UTF-8");
        check(utf8Valid(xml), "MusicXML 输出是合法 UTF-8");
        check(jp.find("\xEF\xBF\xBD") == std::string::npos,
              "没有把非法字节悄悄替换成 U+FFFD（那是另一种隐瞒）");

        // 直接喂一个被上游截过的残片：整个残字丢掉，不留下半截序列
        MidiData trunc;
        trunc.division = 480;
        trunc.timeSig.valid = true;
        trunc.trackNames[0] = "Melody";
        trunc.markers.push_back({0, cn19.substr(0, cn19.size() - 1)});
        trunc.notes.push_back(n);
        const std::string tj = formatJianpu(trunc, key);
        check(utf8Valid(tj) && tj.find(cn19) == std::string::npos,
              "本身残缺的段落名整字丢弃，输出仍是合法 UTF-8");
    }

    // ---- v1.80.0：旧编码 MIDI 文本的编码归一 ----
    // 0x03/0x05/0x06 等文本 meta 是裸字节：老中文 MIDI 用 GBK、老日文用
    // Shift-JIS。原样输出会让 MusicXML 变成非法 UTF-8，MuseScore 拒绝打开。
    {
        using namespace m2j::textenc;
        const std::string gbkName =
            "\xD6\xF7\xD0\xFD\xC2\xC9" " " "\xB8\xD6\xC7\xD9";            // 主旋律 钢琴
        const std::string sjisName =
            "\x8E\xE5\x90\xF9\x97\xA5" " " "\x83\x73\x83\x41\x83\x6D";    // 主旋律 ピアノ
        const std::string utf8Name = "主旋律 钢琴";
        const std::string utf8SjisName = "主旋律 ピアノ";

        // 严格 UTF-8 校验：过长编码 / 代理区 / 越界 / 截断 / 孤立续字节都要挡住
        check(isValidUtf8(""), "空串是合法 UTF-8");
        check(isValidUtf8("Piano Track"), "纯 ASCII 是合法 UTF-8");
        check(isValidUtf8(utf8Name), "三字节中文是合法 UTF-8");
        check(isValidUtf8("\xF0\x9F\x98\x80"), "四字节 emoji 是合法 UTF-8");
        check(!isValidUtf8("\xC0\xAF"), "过长编码 C0 AF 判为非法");
        check(!isValidUtf8("\xED\xA0\x80"), "UTF-16 代理区判为非法");
        check(!isValidUtf8("\xF4\x90\x80\x80"), "超过 U+10FFFF 判为非法");
        check(!isValidUtf8("\xE4\xB8"), "末尾只写了一半的序列判为非法");
        check(!isValidUtf8("\x80"), "孤立续字节判为非法");

        // 探测：合法 UTF-8 一个字节都不许动
        check(detect("Piano Track") == Encoding::Utf8, "ASCII 判为 UTF-8（不进转码分支）");
        check(detect(utf8Name) == Encoding::Utf8, "UTF-8 中文判为 UTF-8");
        check(detect(gbkName) == Encoding::Gb2312, "GBK 中文判为 GB2312");
        check(detect(sjisName) == Encoding::ShiftJis, "Shift-JIS 假名判为 Shift-JIS");
        check(detect("it\x92s") == Encoding::Fold, "Windows-1252 弯引号判为折叠兜底");
        check(normalize(utf8Name) == utf8Name, "合法 UTF-8 归一化后逐字节不变");

        // 解码结果
        check(normalize(gbkName) == utf8Name, "GBK 轨名解成 UTF-8 中文");
        check(normalize(sjisName) == utf8SjisName, "Shift-JIS 假名解成 UTF-8 假名");
        check(normalize("it\x92s") == "it\xE2\x80\x99s", "0x92 折叠成 U+2019 右单引号");
        check(normalize("caf\xE9") == "caf\xC3\xA9", "Latin-1 的 café 折叠成 UTF-8 café");
        check(foldByte(0x80) == 0x20ACu, "CP1252 0x80 -> 欧元符号 U+20AC");
        check(foldByte(0x92) == 0x2019u, "CP1252 0x92 -> U+2019");

        // 映射表本身：GB2312「啊」= B0A1，JIS「あ」= 0x82A0 -> 4 区 2 点
        check(cellAt(kGb2312Hex, 0xB0 - 0xA0, 0xA1 - 0xA0) == 0x554Au,
              "GB2312 表 B0A1 = 啊 U+554A");
        int row = 0, col = 0;
        check(sjisToJis(0x82, 0xA0, row, col) && row == 4 && col == 2,
              "Shift-JIS 0x82A0 落在 JIS 4 区 2 点");
        check(cellAt(kJis0208Hex, 4, 2) == 0x3042u, "JIS 表 4/2 = あ U+3042");

        // 陷阱：GBK「水」= CB AE 恰好也是合法的 2 字节 UTF-8（U+02EE），
        // 「平」= C6 BD 同理。单看一条永远判不出来，只能靠整份文件一次判定。
        const std::string gbkWater = "\xCB\xAE";
        const std::string utf8Water = "水";
        check(isValidUtf8(gbkWater), "GBK「水」的字节对碰巧是合法 UTF-8（陷阱成立）");
        check(normalize(gbkWater) != utf8Water, "单独一条无法分辨，正是文件级判定的理由");
        check(decode(gbkWater, Encoding::Gb2312) == utf8Water,
              "显式按 GB2312 解 CB AE 得到「水」");

        // 端到端：同一份 SMF，文本分别用 GBK 与 UTF-8 写，解析结果必须一致
        auto metaEv = [](uint8_t type, const std::string& s) {
            std::vector<uint8_t> v = {0xFFu, type};
            putVlq(v, (uint32_t)s.size());
            v.insert(v.end(), s.begin(), s.end());
            return v;
        };
        auto legacySmf = [&](const std::string& name, const std::string& mark,
                             const std::string& lyric) {
            SmfTrack t0, t1;
            t0.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
            t0.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
            t1.at(0, metaEv(0x03, name));
            t1.at(0, metaEv(0x06, mark));
            t1.at(0, metaEv(0x05, lyric));   // 歌词就用「水」，压上面的陷阱
            t1.at(0, ev({0x90, 60, 88}));
            t1.at(470, ev({0x80, 60, 0x40}));
            return buildSmf(2, 480, {t0, t1});
        };
        const auto gbkBytes = legacySmf(gbkName, "\xB8\xB1\xB8\xE8\xB6\xCE\xC2\xE4",
                                        gbkWater);   // 副歌段落
        const auto utf8Bytes = legacySmf(utf8Name, "副歌段落", utf8Water);
        MidiData dg, du;
        const bool okG = loadMidiFromMemory(gbkBytes.data(), gbkBytes.size(), dg);
        const bool okU = loadMidiFromMemory(utf8Bytes.data(), utf8Bytes.size(), du);
        check(okG && okU, "GBK / UTF-8 两份内存 SMF 都能解析");
        check(dg.trackNames[1] == utf8Name, "解析层把 GBK 轨名归一成 UTF-8");
        check(dg.markers.size() == 1 && dg.markers[0].text == "副歌段落",
              "解析层把 GBK 段落名归一成 UTF-8");
        check(dg.midiLyrics.size() == 1 && dg.midiLyrics[0].text == utf8Water,
              "碰巧合法 UTF-8 的 GBK「水」也按文件级判定解对");
        check(okG && okU && dg.markers.size() == du.markers.size() &&
              dg.midiLyrics.size() == du.midiLyrics.size() &&
              !dg.markers.empty() && !dg.midiLyrics.empty() &&
              dg.trackNames[1] == du.trackNames[1] &&
              dg.markers[0].text == du.markers[0].text &&
              dg.midiLyrics[0].text == du.midiLyrics[0].text,
              "GBK 与 UTF-8 两份同源 SMF 解析出的文本完全一致");
    }

    // ---- v1.84.0：GBK 扩展区生僻字正确解码 ----
    // v1.80 的表只收 GB2312 常用区（lead/trail 都在 0xA1..0xFE），GBK 扩展区的
    // 生僻字（镕喆堃淼鑫 等）会被整对折叠成 Latin-1 乱码。v1.84 新增 kGbkExtHex
    // 覆盖 lead 0x81..0xA0 全 trail、以及 lead 0xA1..0xFE 的 trail 0x40..0x7E /
    // 0x80..0xA0，并把常用区改用 gbk 编解码（顺带把 GB2312 漏定义的同字节码位也补上）。
    {
        using namespace m2j::textenc;
        // 五个生僻字：镕 E9 46 / 喆 86 B4 / 堃 88 D2 / 淼 ED B5 / 鑫 F6 CE。
        // 其中 淼/鑫 落在常用区（A1..FE, A1..FE），其余在扩展区。
        const std::string rare = "\xE9\x46\x86\xB4\x88\xD2\xED\xB5\xF6\xCE";  // 镕喆堃淼鑫
        const std::string rareUtf8 = "镕喆堃淼鑫";
        check(decodeGb2312(rare).text == rareUtf8,
              "GBK 扩展区五生僻字解码成正确 UTF-8");
        check(detect(rare) == Encoding::Gb2312, "含生僻字的 GBK 串判为 GB2312");
        check(normalize(rare) == rareUtf8, "normalize 把五生僻字归一成 UTF-8");

        // 扩展表本身：kGbkExtHex 的扁平偏移与码位
        check(gbkExtOffset(0xE9, 0x46) >= 0, "镕 的扩展偏移合法");
        check(readCell4(kGbkExtHex + gbkExtOffset(0xE9, 0x46) * 4) == 0x9555u,
              "kGbkExtHex 表 E9 46 = 镕 U+9555");
        check(readCell4(kGbkExtHex + gbkExtOffset(0x86, 0xB4) * 4) == 0x5586u,
              "kGbkExtHex 表 86 B4 = 喆 U+5586");
        check(readCell4(kGbkExtHex + gbkExtOffset(0x88, 0xD2) * 4) == 0x5803u,
              "kGbkExtHex 表 88 D2 = 堃 U+5803");

        // 常用区改用 gbk：补足 GB2312 在同字节范围内漏定义的码位。
        // GBK 常用区表 B0 A1 = 啊 不变；补的码位如 A2 A1 = ⅰ、A1 A4 = ·。
        check(cellAt(kGb2312Hex, 0xB0 - 0xA0, 0xA1 - 0xA0) == 0x554Au,
              "GBK 常用区 B0 A1 = 啊 U+554A（与旧 GB2312 表一致）");
        check(cellAt(kGb2312Hex, 0xA2 - 0xA0, 0xA1 - 0xA0) == 0x2170u,
              "GBK 常用区 A2 A1 = ⅰ U+2170（GB2312 旧表此处为 0）");
        check(cellAt(kGb2312Hex, 0xA1 - 0xA0, 0xA4 - 0xA0) == 0x00B7u,
              "GBK 常用区 A1 A4 = · U+00B7（GB2312 旧表此处误为 U+30FB）");

        // 端到端：轨名含生僻字，解析层必须归一成正确 UTF-8（不再折叠）。
        auto metaEv = [](uint8_t type, const std::string& s) {
            std::vector<uint8_t> v = {0xFFu, type};
            putVlq(v, (uint32_t)s.size());
            v.insert(v.end(), s.begin(), s.end());
            return v;
        };
        SmfTrack t0, t1;
        t0.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
        t0.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        t1.at(0, metaEv(0x03, rare));
        t1.at(0, ev({0x90, 60, 88}));
        t1.at(470, ev({0x80, 60, 0x40}));
        const auto bytes = buildSmf(2, 480, {t0, t1});
        MidiData dm;
        const bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), dm);
        check(ok && dm.trackNames[1] == rareUtf8,
              "解析层把含生僻字的 GBK 轨名归一成正确 UTF-8");
    }

    // ---- v1.81.0 CLI 参数校验层（header-only，CLI 与单测共用同一套口径） ----
    // 这些纯函数决定了「某个词是选项还是取值」，判错就会把参数拼错伪装成
    // 文件缺失，或者把 --output 的值写成另一个选项名。
    {
        using namespace m2j::cli;
        check(valueOptions().size() == 11, "带值选项表共 11 项");
        check(flagOptions().size() == 15, "开关选项表共 15 项");
        check(optionNeedsValue("--html") && optionNeedsValue("--musicxml") &&
              optionNeedsValue("--soft-pedal-scale"), "输出/路径/系数类选项都需要取值");
        check(optionNeedsValue("--transpose") && optionNeedsValue("--track") &&
              optionNeedsValue("--pickup") && optionNeedsValue("--bars"),
              "数值类选项都需要取值");
        check(optionNeedsValue("--key") && optionNeedsValue("--gong") &&
              optionNeedsValue("--lyrics") && optionNeedsValue("--output"),
              "调性/歌词/文本输出选项都需要取值");
        check(!optionNeedsValue("--player") && !optionNeedsValue("--bar-numbers"),
              "纯开关不需要取值");
        check(!optionNeedsValue("--help") && !optionNeedsValue("--version"),
              "帮助/版本不需要取值");
        check(!optionNeedsValue("--bogus"), "未知选项不在带值表里");
        check(isKnownOption("--bar-numbers") && isKnownOption("--html"),
              "已知长选项能被识别");
        check(isKnownOption("-h") && isKnownOption("-v"), "短别名也算已知选项");
        check(!isKnownOption("--foo") && !isKnownOption("-x"),
              "未知长短选项都不算已知");
        check(isNumericToken("-2") && isNumericToken("-0.5") &&
              isNumericToken("+2") && isNumericToken("1.5"),
              "负数/带符号小数是合法取值 token");
        check(!isNumericToken("") && !isNumericToken("-2x") &&
              !isNumericToken("o.html") && !isNumericToken("--html"),
              "空串/残缺数字/文件名/选项名都不是数值 token");
        check(isOptionToken("--html") && isOptionToken("--foo") &&
              isOptionToken("-x"), "长选项与未知短参数都是选项 token");
        check(!isOptionToken("-2") && !isOptionToken("-1.5"),
              "负数值不能被误判成选项（--transpose -2 要用）");
        check(!isOptionToken("a.mid") && !isOptionToken("o.html"),
              "普通文件名不是选项 token");
        check(!isOptionToken("-") && isOptionToken("--"),
              "单独一个 - 是取值，-- 是选项分隔符");
        check(editDistance("kitten", "sitting") == 3, "编辑距离标准样例 = 3");
        check(editDistance("abc", "abc") == 0 && editDistance("a", "") == 1,
              "编辑距离：相同为 0、删一字符为 1");
        check(editDistance("", "") == 0, "编辑距离：两空串为 0");
        check(suggestOption("--bar-number") == "--bar-numbers",
              "少打一个 s 时建议 --bar-numbers");
        check(suggestOption("--musixml") == "--musicxml",
              "拼错 --musicxml 时给出正确写法");
        check(suggestOption("--no-dynamic") == "--no-dynamics",
              "拼错 --no-dynamics 时给出正确写法");
        check(suggestOption("--transposee") == "--transpose",
              "多打一个字母时也能建议 --transpose");
        check(suggestOption("--foo").empty() && suggestOption("-x").empty() &&
              suggestOption("--help").empty(),
              "离得太远 / 短参数 / 本来就正确时都不给建议");
        check(suggestOption("--bar-number").size() > 2,
              "建议返回的是完整长选项名");
    }
    // ---- v1.82.0 输出路径冲突预检（纯字符串，CLI 与单测共用） ----
    {
        using m2j::cli::normalizePath;
        using m2j::cli::samePath;
        using m2j::cli::validateOutputPaths;
        using m2j::cli::OutputPath;

        check(normalizePath("a.txt") == "a.txt",
              "路径归一化：普通相对路径原样返回");
        check(normalizePath("./a.txt") == "a.txt",
              "路径归一化：吃掉前导 ./");
        check(normalizePath(".\\a.txt") == "a.txt",
              "路径归一化：反斜杠按斜杠处理");
        check(normalizePath("dir//sub/../a.txt") == "dir/a.txt",
              "路径归一化：合并重复斜杠、吃掉 ..");
        check(normalizePath("C:\\TMP\\A.TXT") == "c:/tmp/a.txt",
              "路径归一化：Windows 盘符保留、大小写折叠");
        check(normalizePath("a/../b.txt") == "b.txt",
              "路径归一化：同级回退");
        check(normalizePath("../a.txt") == "../a.txt",
              "路径归一化：越过当前目录的 .. 保留");
        check(normalizePath("") == ".",
              "路径归一化：空串给稳定哨兵，不判为任意路径");

        check(samePath("a.mid", "./a.mid"),
              "同路径判定：./ 前缀视为同一文件");
        check(samePath("A.MID", "a.mid"),
              "同路径判定：按 Windows 语义大小写不敏感");
        check(samePath("dir\\a.mid", "dir/a.mid"),
              "同路径判定：反斜杠与斜杠等价");
        check(!samePath("a.mid", "b.mid") &&
              !samePath("a.txt", "a.txt.bak"),
              "同路径判定：不同文件名 / 加后缀不误报");
        check(!samePath("", "a.mid") && !samePath("a.mid", ""),
              "同路径判定：空路径不参与比较");

        const std::string in = "song.mid";
        check(validateOutputPaths(in, {}).empty(),
              "冲突预检：没有任何输出路径时放行");
        check(validateOutputPaths(in, {{"--output", ""}, {"--html", ""}}).empty(),
              "冲突预检：输出路径全空时放行");
        check(validateOutputPaths(in, {{"--output", "a.txt"},
                                      {"--html", "a.html"},
                                      {"--musicxml", "a.xml"}}).empty(),
              "冲突预检：三个不同输出路径放行");
        for (const char* opt : {"--output", "--html", "--musicxml"}) {
            const std::string e = validateOutputPaths(
                in, {{opt, "./song.mid"}});
            check(!e.empty() && e.find(opt) == 0 &&
                  e.find("覆盖源文件") != std::string::npos,
                  std::string(opt) + " 指向输入 MIDI 时拒绝并点明会覆盖源文件");
        }
        check(validateOutputPaths("x/song.mid",
                                 {{"--html", "x/./song.mid"}}).size() > 0,
              "冲突预检：带 ./ 的同目录写法也能拦住");
        for (size_t k = 0; k < 3; ++k) {
            const char* opts[3] = {"--output", "--html", "--musicxml"};
            std::vector<OutputPath> outs;
            outs.push_back({opts[k], "same.out"});
            outs.push_back({opts[(k + 1) % 3], "same.out"});
            const std::string e = validateOutputPaths(in, outs);
            check(!e.empty() && e.find("指向同一文件") != std::string::npos,
                  std::string(opts[k]) + " 与另一个输出撞路径时拒绝");
        }
        check(validateOutputPaths(in, {{"--output", "same.out"},
                                      {"--html", "same.out/../same.out"}}).size() > 0,
              "冲突预检：.. 绕一圈回到同一路径仍判为撞车");
        {
            const std::string e = validateOutputPaths(in,
                {{"--output", "./song.mid"}, {"--html", "./song.mid"}});
            check(e.find("覆盖源文件") != std::string::npos,
                  "同时踩两条时优先报「会覆盖源文件」");
        }

        // ---- 输出路径写成「-」（v1.113.0）----
        // 命令行工具里「-」通常表示标准输出，但本程序从没实现过：旧版会
        // 建一个名为「-」的文件，`--html - > out.html` 那头是空的，Windows
        // 里这个文件还不好找、不好删。现在显式拒绝并说清该怎么做。
        for (const char* opt : {"--output", "--html", "--musicxml"}) {
            const std::string e = validateOutputPaths(in, {{opt, "-"}});
            check(e.find(opt) == 0 && e.find("标准输出") != std::string::npos &&
                  e.find("out.html") != std::string::npos,
                  std::string(opt) + " 的路径写成 - 时拒绝，并说明不把 - 当标准输出");
        }
        {
            const std::string e = validateOutputPaths(
                in, {{"--html", "a.html"}}, {{"--lyrics", "-"}});
            check(!e.empty() && e.find("标准输入") != std::string::npos,
                  "--lyrics 写成 - 时拒绝，并说明不把 - 当标准输入");
        }
        check(!validateOutputPaths(in, {{"--html", "a-.html"}}).size(),
              "只在文件名里带 - 不算踩坑，照常放行");
    }

    // ---- v1.83.0 调名严格语法 + 有限浮点 + 冲突开关（纯函数） ----
    {
        using m2j::cli::KeySpec;
        using m2j::cli::parseKeySpec;
        using m2j::cli::parseFiniteDouble;
        using m2j::cli::validateKeyOptions;

        KeySpec k;
        check(parseKeySpec("C", k) && k.pitchClass == 0 && k.isMajor
              && !k.flatSpelling, "调名 C = 0 大调");
        check(parseKeySpec("c", k) && k.pitchClass == 0,
              "调名小写 c 与 C 同义");
        check(parseKeySpec("Am", k) && k.pitchClass == 9 && !k.isMajor,
              "调名 Am = a 小调");
        check(parseKeySpec("aM", k) && k.pitchClass == 9 && !k.isMajor,
              "大写 M 后缀沿用既有小调口径");
        check(parseKeySpec("C#m", k) && k.pitchClass == 1 && !k.isMajor,
              "调名 C#m = C# 小调");
        check(parseKeySpec("C#M", k) && k.pitchClass == 1 && !k.isMajor,
              "调名 C#M 同样合法（三位已是上限）");
        check(parseKeySpec("B", k) && k.pitchClass == 11,
              "调名 B = 11");
        check(parseKeySpec("Bb", k) && k.pitchClass == 10 && k.flatSpelling,
              "调名 Bb 记住降号侧");
        check(parseKeySpec("Gb", k) && k.pitchClass == 6 && k.flatSpelling,
              "调名 Gb 记住降号侧（v1.76 六个降号）");
        check(parseKeySpec("F#", k) && k.pitchClass == 6 && !k.flatSpelling,
              "调名 F# 走升号侧");
        check(!parseKeySpec("", k), "空调名拒绝");
        check(!parseKeySpec("H", k), "H 不是音名");
        check(!parseKeySpec("1", k), "数字不是音名");
        check(!parseKeySpec(" C", k), "前导空格拒绝");
        check(!parseKeySpec("C ", k), "尾随空格拒绝（旧版被吞成 C 大调）");
        check(!parseKeySpec("Cfoo", k),
              "尾部垃圾 Cfoo 不再被吞成 C 大调");
        check(!parseKeySpec("Cmaj7", k),
              "和弦名 Cmaj7 不再被曲解成 C 小调");
        check(!parseKeySpec("Amxxx", k),
              "尾部垃圾 Amxxx 不再被吞成 a 小调");
        check(!parseKeySpec("C#b", k), "C#b 两个变音记号拒绝");
        check(!parseKeySpec("Cmm", k), "两个小调后缀拒绝");
        check(!parseKeySpec("Cb", k), "Cb 不在写法表内（与旧版一致）");
        check(!parseKeySpec("B#", k), "B# 不在写法表内（与旧版一致）");

        double v = -1;
        check(parseFiniteDouble("0.5", v) && v == 0.5,
              "0.5 解析成有限浮点");
        check(parseFiniteDouble("0", v) && v == 0.0, "0 是有限值");
        check(parseFiniteDouble("-1.5", v) && v == -1.5,
              "负数有限值放行");
        check(parseFiniteDouble(" 4", v) && v == 4.0,
              "前导空白沿用 strtod 的宽容口径");
        check(!parseFiniteDouble("nan", v), "nan 拒绝");
        check(!parseFiniteDouble("NaN", v), "NaN 拒绝");
        check(!parseFiniteDouble("inf", v), "inf 拒绝");
        check(!parseFiniteDouble("-inf", v), "-inf 拒绝");
        check(!parseFiniteDouble("1e309", v), "溢出成 inf 的值拒绝");
        check(!parseFiniteDouble("0.5x", v), "浮点尾部垃圾拒绝");
        check(!parseFiniteDouble("", v), "浮点空串拒绝");

        check(validateKeyOptions("C", "").empty() &&
              validateKeyOptions("", "G").empty() &&
              validateKeyOptions("", "").empty(),
              "只给一个调性入口（或都不给）时放行");
        check(validateKeyOptions("D", "G").find("不能同时使用") != std::string::npos,
              "--key 与 --gong 同时给时明确拒绝");
    }
    // ---- v1.85.0 时间轴跨度保护 ----
    // 畸形 delta-time 能把 note-on / note-off 拉到两端，拼出「幽灵长音」。
    // 旧版按小节切分 / 补空小节是 O(小节数)，一份几 KB 的坏文件就能让 HTML
    // 生成卡到十余秒、产出上百 MB。这里验证解析末尾把越界音符截断并留提示。
    std::cout << "\n测试时间轴跨度保护\n";
    {
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));   // 4/4
        SmfTrack mel;
        for (int i = 0; i < 4; i++) {
            long t = i * 480L;
            mel.at(t, ev({0x90, 60 + i, 90}));
            mel.at(t + 480, ev({0x80, 60 + i, 0}));
        }
        // 坏 delta：note-on 落在 3000 万 tick（远超 512 小节 = 98.3 万 tick 上限）
        const long kJump = 30000000L;
        mel.at(1920 + kJump, ev({0x90, 72, 90}));
        mel.at(1920 + kJump + 480, ev({0x80, 72, 0}));
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        bool ok = loadMidiFromMemory(bytes.data(), bytes.size(), d);
        check(ok, "含巨额 delta 的 SMF 仍能解析（不崩、不卡死）");
        check(d.notes.size() == 4,
              "越界幽灵音被丢弃，只剩 4 个正常音, 实际: " + std::to_string(d.notes.size()));
        check(d.timelineClamped >= 1,
              "记录到越界音符, 实际: " + std::to_string(d.timelineClamped));
        const long cap = 512L * 1920L;
        long maxEnd = 0;
        for (const auto& n : d.notes)
            maxEnd = std::max(maxEnd, n.startTicks + n.durationTicks);
        check(maxEnd <= cap, "所有音符落在 512 小节内, 实际末端: " + std::to_string(maxEnd));
        // 单条 3e7 tick 的 delta 本身是合法 VLQ（可表示到 2^28-1），跨度
        // 15626 小节虽离谱却不是「不可能」，所以页眉报实测长度而不是断言
        // 文件损坏（v1.203）；真正天文数字的跨度另有一支报「疑似损坏」。
        // v1.205 起跨度带零头时报到 0.1 小节，这份素材恰是 15626.3。
        check(truncationLabel(d).find("曲长超出谱面上限 512 小节") != std::string::npos &&
              truncationLabel(d).find("源文件约 15626.3 小节") != std::string::npos,
              "页眉按实测跨度报长曲（不再一口咬定损坏）: " + truncationLabel(d));
    }
    {
        // 单音时值上限：起点在界内、尾巴却超长（幽灵长音的另一种形态）。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        SmfTrack mel;
        mel.at(0, ev({0x90, 60, 90}));
        mel.at(500000, ev({0x80, 60, 0}));
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData dm;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), dm), "超长单音 SMF 解析成功");
        check(!dm.notes.empty() && dm.notes[0].durationTicks <= 256L * 1920L,
              "单个幽灵长音被夹到 256 小节内, 实际: " +
              std::to_string(dm.notes.empty() ? -1 : dm.notes[0].durationTicks));
        check(dm.timelineClamped >= 1, "超长单音计一次截断");
    }
    {
        // 无巨型 tick 的正常文件：timelineClamped 恒为 0，截断提示里不出现时间轴字样。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        SmfTrack mel;
        mel.at(0, ev({0x90, 60, 90}));
        mel.at(480, ev({0x80, 60, 0}));
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData dn;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), dn), "普通单音 SMF 解析成功");
        check(dn.timelineClamped == 0 && truncationLabel(dn).find("时间轴") == std::string::npos,
              "正常文件的截断提示不含时间轴字样（零回归）");
    }

    // ---- v1.86.0 越界「点事件」也要过同一道时间轴闸 ----
    //
    // v1.85 只夹 notes，于是 marker / 歌词 / CC11 / 变速 / 变拍号 / 转调 /
    // 换音色等落在 3000 万 tick 的事件仍被当成本曲的一部分：一份 1 小节
    // 4 个音的谱子会被谎报成「4/4 → 3/4(第11小节)」「♩=120 → 256」
    // 「1=C → 1=D」「声部：·小提琴」。这里逐张事件表验证统一丢弃。
    std::cout << "\n测试越界点事件截断\n";
    {
        const long kFar = 30000000L;
        const long cap = 512L * 1920L;
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));   // 4/4
        cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));          // 120 BPM
        cond.at(0, ev({0xFF, 0x59, 0x02, 0x00, 0x00}));                 // C 大调
        cond.at(0, ev({0xFF, 0x06, 0x05, 'I', 'n', 't', 'r', 'o'}));    // 界内段落
        cond.at(kFar, ev({0xFF, 0x06, 0x05, 'G', 'h', 'o', 's', 't'})); // markers
        cond.at(kFar, ev({0xFF, 0x01, 0x03, 'a', 'b', 'c'}));           // textEvents
        cond.at(kFar, ev({0xFF, 0x05, 0x01, 'x'}));                     // midiLyrics
        cond.at(kFar, ev({0xFF, 0x51, 0x03, 0x03, 0x93, 0x87}));        // tempoChanges
        cond.at(kFar, ev({0xFF, 0x58, 0x04, 0x03, 0x02, 0x18, 0x08}));  // timeSigChanges
        cond.at(kFar, ev({0xFF, 0x59, 0x02, 0x02, 0x00}));              // keySigChanges
        cond.at(kFar, ev({0xB0, 0x0B, 100}));                           // dynamics (CC11)
        cond.at(kFar, ev({0xE0, 0x7F, 0x7F}));                          // pitchBends
        cond.at(kFar, ev({0xB0, 101, 0}));                               // bendRanges (RPN)
        cond.at(kFar, ev({0xB0, 100, 0}));
        cond.at(kFar, ev({0xB0, 6, 12}));
        cond.at(kFar, ev({0xB0, 101, 127}));
        cond.at(kFar, ev({0xB0, 100, 127}));
        cond.at(kFar, ev({0xB0, 0, 0}));                                 // Bank MSB
        cond.at(kFar, ev({0xC0, 40}));                                   // programTimeline
        cond.at(kFar, ev({0xB0, 0x40, 127}));                            // 踏板（解析期消费）

        SmfTrack mel;
        for (int i = 0; i < 4; i++) {
            mel.at(i * 480L, ev({0x90, 60 + i, 90}));
            mel.at(i * 480L + 480, ev({0x80, 60 + i, 0}));
        }
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "含越界点事件的 SMF 仍能解析（不崩、不卡死）");
        check(d.notes.size() == 4,
              "4 个界内音符一个不少, 实际: " + std::to_string(d.notes.size()));
        check(d.timelineClamped == 0,
              "没有越界音符时不计音符截断, 实际: " + std::to_string(d.timelineClamped));
        check(d.timelineEventsDropped >= 10,
              "记录到 10 类越界点事件, 实际: " + std::to_string(d.timelineEventsDropped));

        auto noneBeyond = [cap](const auto& v) {
            for (const auto& e : v) if (e.tick >= cap) return false;
            return true;
        };
        check(noneBeyond(d.dynamics), "dynamics 无越界点");
        check(noneBeyond(d.tempoChanges), "tempoChanges 无越界点");
        check(noneBeyond(d.timeSigChanges), "timeSigChanges 无越界点");
        check(noneBeyond(d.keySigChanges), "keySigChanges 无越界点");
        check(noneBeyond(d.pitchBends), "pitchBends 无越界点");
        check(noneBeyond(d.bendRanges), "bendRanges 无越界点");
        check(noneBeyond(d.midiLyrics), "midiLyrics 无越界点");
        check(noneBeyond(d.textEvents), "textEvents 无越界点");
        check(noneBeyond(d.markers), "markers 无越界点");
        check(noneBeyond(d.programTimeline), "programTimeline 无越界点");
        check(d.markers.size() == 1, "只剩界内那条 Intro 段落, 实际: " +
              std::to_string(d.markers.size()));
        check(d.channelProgram.empty(),
              "越界 0xC0 的末值已从 channelProgram 清掉（不再谎报乐器名）");
        check(d.bendRangeEvents == 0 && d.bendRangeChannels == 0,
              "弯音范围诊断计数按界内重算，不打印「 半音」空值行");
        check(d.programChangeEvents == 0 && d.bankSelectEvents == 0,
              "音色库诊断计数按界内重算");
        check(bendRangeLabel(d).empty() && bankLabel(d).empty(),
              "没有界内设定时两条残缺诊断行都不出现");
        const std::string lab = truncationLabel(d);
        // 30000000 tick = 15625 个基准小节：跨度是实测的，页眉报「长曲」而不是
        // 一口咬定文件损坏（v1.203）。真正天文数字的跨度另有一支（见后面）。
        check(lab.find("曲长超出谱面上限 512 小节") != std::string::npos &&
              lab.find("源文件约 15625 小节") != std::string::npos &&
              lab.find("已丢弃") != std::string::npos,
              "页眉如实提示已丢弃越界事件与实测跨度: " + lab);
        check(lab.find("已截断") == std::string::npos,
              "没有越界音符时不误报已截断音符: " + lab);
    }
    {
        // 只有越界音符、没有越界点事件：只报音符那一句，不夹带点事件。
        // 跨度 30000000 tick = 15625 个基准小节，页眉按实测报「长曲」（v1.203）。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        SmfTrack mel;
        mel.at(0, ev({0x90, 60, 90}));
        mel.at(480, ev({0x80, 60, 0}));
        mel.at(30000000L, ev({0x90, 72, 90}));
        mel.at(30000480L, ev({0x80, 72, 0}));
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d), "纯越界音符 SMF 解析成功");
        check(d.timelineClamped >= 1 && d.timelineEventsDropped == 0,
              "纯音符越界不计点事件丢弃");
        const std::string lab = truncationLabel(d);
        check(lab.find("已截断") != std::string::npos &&
              lab.find("丢弃") == std::string::npos &&
              lab.find("曲长超出谱面上限 512 小节") != std::string::npos,
              "纯音符越界报长曲、不夹带点事件: " + lab);
    }
    {
        // 正常文件：点事件一个都不丢，提示里没有时间轴字样。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        cond.at(960, ev({0xFF, 0x06, 0x05, 'V', 'e', 'r', 's', 'e'}));
        SmfTrack mel;
        mel.at(0, ev({0x90, 60, 90}));
        mel.at(480, ev({0x80, 60, 0}));
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d), "正常段落 SMF 解析成功");
        check(d.timelineEventsDropped == 0 && d.markers.size() == 1,
              "正常文件的界内 marker 不被误丢");
        check(truncationLabel(d).find("时间轴") == std::string::npos,
              "正常文件提示不含时间轴字样");
    }

    // ---- v1.87.0 解析期消费的事件也要过同一道时间轴闸 ----
    //
    // v1.86 的 dropStrayEvents() 只看得见 out 里的事件表。踏板 / CC7 /
    // SysEx 鼓模式 / Bank / FF21 却在解析循环里就被消费掉：有的只留下一个
    // int 计数器，有的只存在于 parseBuffer 的局部 vector。畸形 delta 把
    // 「抬踏板」推到 3000 万 tick 时，buildPedalRanges() 会拿界内的「踩下」
    // 配出横跨全曲的区间，把 1 小节 4 个音补成幽灵长音（HTML 铺 256 个
    // 空小节）；boundTimeline() 事后再夹也收不回补出来的空小节。
    std::cout << "\n测试解析期事件过时间轴闸\n";
    {
        const long kFar = 30000000L;
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));
        cond.at(0, ev({0xB0, 0x40, 127}));       // 界内真实踩下
        cond.at(kFar, ev({0xB0, 0x40, 0}));     // 坏 delta 把抬起推到世界尽头
        SmfTrack mel;
        for (int i = 0; i < 4; i++) {
            mel.at(i * 480L, ev({0x90, 60 + i, 90}));
            mel.at(i * 480L + 480, ev({0x80, 60 + i, 0}));
        }
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "含越界抬踏板的 SMF 仍能解析");
        check(d.notes.size() == 4, "4 个界内音符一个不少, 实际: " +
              std::to_string(d.notes.size()));
        check(d.timelineClamped == 0,
              "踏板不再造出需要截断的幽灵长音, 实际: " +
              std::to_string(d.timelineClamped));
        long maxEnd = 0;
        for (const auto& n : d.notes)
            maxEnd = std::max(maxEnd, n.startTicks + n.durationTicks);
        check(maxEnd <= 1920L,
              "音符末端仍收在 1 小节内, 实际: " + std::to_string(maxEnd));
        check(d.timelineEventsDropped >= 1, "越界抬起被如实丢弃");
        check(d.pedalEvents == 1, "踏板计数按界内重算, 实际: " +
              std::to_string(d.pedalEvents));
        check(controllerLabel(d).find("1 个踏板事件") != std::string::npos,
              "延音踏板诊断只报界内那一次踩下: " + controllerLabel(d));
        const std::string lab = truncationLabel(d);
        check(lab.find("已丢弃") != std::string::npos &&
              lab.find("已截断") == std::string::npos,
              "只提示丢弃越界事件、不误报截断音符: " + lab);
    }
    {
        // 解析期直接 ++ 的 5 类诊断计数：全部落在世界尽头时不能留痕。
        const long kFar = 30000000L;
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        cond.at(0, ev({0xC0, 0}));                            // 界内：钢琴
        cond.at(kFar, ev({0xF0, 0x0B, 0xF0, 0x41, 0x10, 0x42, 0x12,
                          0x40, 0x11, 0x15, 0x01, 0x41, 0xF7}));  // GS part mode
        cond.at(kFar, ev({0xB0, 0x07, 100}));                // CC7
        cond.at(kFar, ev({0xB0, 0x00, 0}));                  // Bank MSB
        cond.at(kFar, ev({0xB0, 0x20, 0}));                  // Bank LSB
        cond.at(kFar, ev({0xC0, 40}));                        // 越界：小提琴
        cond.at(kFar, ev({0xFF, 0x20, 0x01, 0x03}));         // Channel Prefix
        cond.at(kFar, ev({0xFF, 0x21, 0x01, 0x01}));         // MIDI Port
        SmfTrack mel;
        for (int i = 0; i < 4; i++) {
            mel.at(i * 480L, ev({0x90, 60 + i, 90}));
            mel.at(i * 480L + 480, ev({0x80, 60 + i, 0}));
        }
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "含越界解析期事件的 SMF 仍能解析");
        check(d.notes.size() == 4, "4 个界内音符一个不少");
        check(d.sysExEvents == 0 && d.sysExModeEvents == 0 &&
              d.sysExDrumChannels == 0, "SysEx 计数不含幽灵设定");
        check(sysExLabel(d).empty(), "页眉不出现「SysEx 鼓模式」幽灵行: " +
              sysExLabel(d));
        check(d.midiPortEvents == 0 && d.midiPortCount <= 1 &&
              d.channelPrefixEvents == 0, "端口 / 通道前缀计数不含幽灵声明");
        check(portLabel(d).empty(), "页眉不出现「MIDI Port」幽灵行: " +
              portLabel(d));
        check(d.cc7Dynamics == 0 &&
              controllerLabel(d).find("CC7") == std::string::npos,
              "CC7 力度点不凭空补入");
        check(d.bankSelectEvents == 0 && bankLabel(d).empty(),
              "音色库诊断计数不含越界 Bank Select");
        check(d.channelProgram.count(0) == 1 && d.channelProgram.at(0) == 0,
              "channelProgram 末值没被越界 0xC0 污染成小提琴");
        check(d.timelineEventsDropped >= 5,
              "记录到多类越界解析期事件, 实际: " +
              std::to_string(d.timelineEventsDropped));
    }
    {
        // 同一批事件全放在界内：一个都不能丢，这是零回归的守护。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        cond.at(0, ev({0xC0, 0}));
        cond.at(0, ev({0xF0, 0x0B, 0xF0, 0x41, 0x10, 0x42, 0x12,
                       0x40, 0x11, 0x15, 0x01, 0x41, 0xF7}));
        cond.at(0, ev({0xB0, 0x07, 100}));
        cond.at(0, ev({0xB0, 0x00, 0}));
        cond.at(0, ev({0xB0, 0x20, 0}));
        cond.at(0, ev({0xB0, 0x40, 127}));
        cond.at(960, ev({0xB0, 0x40, 0}));
        cond.at(0, ev({0xFF, 0x20, 0x01, 0x03}));
        cond.at(0, ev({0xFF, 0x21, 0x01, 0x01}));
        SmfTrack mel;
        for (int i = 0; i < 4; i++) {
            mel.at(i * 480L, ev({0x90, 60 + i, 90}));
            mel.at(i * 480L + 480, ev({0x80, 60 + i, 0}));
        }
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "界内解析期事件 SMF 解析成功");
        check(d.timelineEventsDropped == 0 && d.timelineClamped == 0,
              "界内事件一个都不丢");
        check(d.sysExEvents == 1 && d.sysExModeEvents == 1,
              "界内 SysEx 鼓模式仍被统计");
        check(d.midiPortEvents == 1 && d.channelPrefixEvents == 1,
              "界内端口 / 通道前缀仍被统计");
        check(d.bankSelectEvents == 2 && d.cc7Dynamics == 1,
              "界内 Bank Select / CC7 仍被统计");
        check(d.pedalEvents == 2, "界内踏板事件仍被统计");
        check(truncationLabel(d).find("时间轴") == std::string::npos,
              "界内事件不误报时间轴异常");
    }

    // ---- v1.88.0 时间轴护栏收口 ----
    //
    // v1.85~1.87 的三道闸都盯住「畸形 delta 造成的巨额 tick」，却留下三个
    // 收口问题：① cap 定成 6000 小节本身太大，一个完全合法的极晚长音能让
    // barGridOf() 铺 6000 个空小节（HTML 2.46 MB）；② 同一个音符命中两处
    // 夹取时 timelineClamped 加两次，页眉写「已截断 2 个」但谱里只有 1 音；
    // ③ boundTimeline() 在 notes.empty() 时整函数早退，空谱文件的点事件
    // 不过闸，--list-tracks 会数出幽灵歌词。
    std::cout << "\n测试时间轴护栏收口（v1.88）\n";
    {
        // 1) 上限收紧：极晚的合法长音整条丢弃，4 个正常音照常出谱。
        const long kCap = 512L * 1920L;
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        SmfTrack mel;
        for (int i = 0; i < 4; i++) {
            mel.at(i * 480L, ev({0x90, 60 + i, 90}));
            mel.at(i * 480L + 480, ev({0x80, 60 + i, 0}));
        }
        const long late = 5900L * 1920L;   // 旧 cap 内、新 cap 外，且 VLQ 完全合法
        mel.at(late, ev({0x90, 72, 90}));
        mel.at(late + 480, ev({0x80, 72, 0}));
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "极晚长音 SMF 仍能解析");
        check(d.notes.size() == 4,
              "极晚长音被丢弃，4 个正常音照常出谱, 实际: " + std::to_string(d.notes.size()));
        long maxEnd = 0;
        for (const auto& n : d.notes)
            maxEnd = std::max(maxEnd, n.startTicks + n.durationTicks);
        check(maxEnd < kCap,
              "谱面末端收在 512 小节内（输出层不再铺几千空小节）, 实际: " +
              std::to_string(maxEnd));
        check(d.timelineClamped == 1,
              "极晚长音只计一次截断, 实际: " + std::to_string(d.timelineClamped));
        check(truncationLabel(d).find("曲长超出谱面上限 512 小节") != std::string::npos &&
              truncationLabel(d).find("已截断 1 个音符") != std::string::npos,
              "页眉如实提示长曲截断 1 个: " + truncationLabel(d));
    }
    {
        // 2) 一个音符同时命中「时长 > 256 小节」与「尾巴越轴」两处夹取。
        const long kCap = 512L * 1920L;
        const long start = 500L * 1920L;
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        SmfTrack mel;
        mel.at(start, ev({0x90, 60, 90}));
        mel.at(start + 300L * 1920L, ev({0x80, 60, 0}));
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "双重夹取样本 SMF 解析成功");
        check(d.notes.size() == 1,
              "两处夹取命中的仍是同一个音, 实际: " + std::to_string(d.notes.size()));
        check(d.timelineClamped == 1,
              "按音符计一次截断（旧版计 2）, 实际: " + std::to_string(d.timelineClamped));
        check(d.notes[0].durationTicks == kCap - start,
              "尾巴夹到时间轴上限, 实际: " + std::to_string(d.notes[0].durationTicks));
        check(truncationLabel(d).find("已截断 1 个音符") != std::string::npos,
              "页眉不再谎报 2 个越界音符: " + truncationLabel(d));
    }
    {
        // 3) 空谱文件：三道闸照样要跑。--list-tracks 在「未提取到音符」
        //    return 3 之前执行，读的正是这些事件表。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        cond.at(0, ev({0xFF, 0x06, 0x05, 'I', 'n', 't', 'r', 'o'}));      // 界内 marker
        cond.at(30000000L, ev({0xFF, 0x05, 0x01, 'x'}));                  // 越界歌词
        cond.at(30000000L, ev({0xFF, 0x06, 0x05, 'G', 'h', 'o', 's', 't'}));// 越界 marker
        cond.at(30000000L, ev({0xC0, 40}));                                // 越界换音色
        cond.at(30000000L, ev({0xB0, 0x0B, 100}));                         // 越界 CC11
        SmfTrack emptyTrack;
        emptyTrack.at(0, ev({0xFF, 0x03, 0x05, 'V', 'o', 'c', 'a', 'l'}));
        auto bytes = buildSmf(2, 480, {cond, emptyTrack});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d), "空谱 SMF 解析成功");
        check(d.notes.empty(), "样本确实不含音符");
        check(d.midiLyrics.empty(),
              "越界歌词被清掉（--list-tracks 不再报幽灵歌词）, 实际 " +
              std::to_string(d.midiLyrics.size()) + " 条");
        check(d.markers.size() == 1,
              "只剩界内 Intro 段落, 实际: " + std::to_string(d.markers.size()));
        check(d.dynamics.empty(), "越界 CC11 力度点被清掉");
        check(d.channelProgram.empty(),
              "空谱里越界 0xC0 的末值也被重建清掉");
        check(d.timelineEventsDropped >= 3,
              "空谱的点事件丢弃也计入, 实际: " + std::to_string(d.timelineEventsDropped));
        check(truncationLabel(d).find("已丢弃") != std::string::npos,
              "空谱也如实提示已丢弃: " + truncationLabel(d));
    }
    {
        // 4) 正常文件零变化：这道闸一个字节都不该动。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        cond.at(960, ev({0xFF, 0x06, 0x05, 'V', 'e', 'r', 's', 'e'}));
        SmfTrack mel;
        mel.at(0, ev({0x90, 60, 90}));
        mel.at(480, ev({0x80, 60, 0}));
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d), "正常 SMF 解析成功");
        check(d.timelineClamped == 0 && d.timelineEventsDropped == 0,
              "正常文件不计任何截断 / 丢弃（零回归）");
        check(d.markers.size() == 1 && d.notes.size() == 1,
              "正常文件的 marker 与音符一个不少");
        check(truncationLabel(d).find("时间轴") == std::string::npos,
              "正常文件提示不含时间轴字样");
    }

    // ---- v1.203.0 时间轴截断的三种成因分开说 ----
    //
    // 截断一旦发生，页眉过去一律写「时间轴跨度异常（疑似损坏的 delta-time）」。
    // 512 个 4/4 基准小节在 180BPM 下只有约 11 分钟，一首 12 分钟的快歌就被
    // 判成坏文件；单音拖过 256 小节的文件也被同一句话冤枉。现在按实测跨度分
    // 三档：单音超限（跨度没超）、长曲（512 < 跨度 ≤ 20000 小节）、坏 delta
    // （> 20000 小节，超出任何真实乐曲）。
    std::cout << "\n测试时间轴截断的三档诊断（v1.203）\n";
    {
        // 1) 跨度没超、只是单音太长：说「曲长超出」就自相矛盾了。
        MidiData d;
        d.division = 480;
        d.spanTicks = 400LL * 1920LL;
        d.timelineClamped = 1;
        const std::string lab = truncationLabel(d);
        check(lab.find("有音符时值超出上限（256 小节）") != std::string::npos,
              "单音超限单独一句话: " + lab);
        check(lab.find("曲长超出") == std::string::npos,
              "跨度没超时不许说曲长超出: " + lab);
        check(lab.find("疑似损坏") == std::string::npos,
              "单音超限不是文件损坏: " + lab);
    }
    {
        // 2) 合法长曲：报实测长度，不诬告损坏。
        MidiData d;
        d.division = 480;
        d.spanTicks = 6300LL * 1920LL;
        d.timelineClamped = 3;
        const std::string lab = truncationLabel(d);
        check(lab.find("曲长超出谱面上限 512 小节") != std::string::npos &&
              lab.find("源文件约 6300 小节") != std::string::npos &&
              lab.find("只导出前 512 小节") != std::string::npos,
              "长曲报实测跨度与导出范围: " + lab);
        check(lab.find("疑似损坏") == std::string::npos,
              "长曲不再被诬告成坏 delta: " + lab);
        check(lab.find("已截断 3 个音符") != std::string::npos,
              "长曲的截断数照样报: " + lab);
    }
    {
        // 3) 真·坏 delta：跨度远超任何真实乐曲（> 20000 小节）才断言损坏。
        MidiData d;
        d.division = 480;
        d.spanTicks = 1200000LL * 1920LL;
        d.timelineClamped = 9;
        const std::string lab = truncationLabel(d);
        check(lab.find("时间轴跨度异常（疑似损坏的 delta-time）") != std::string::npos,
              "天文跨度仍报疑似损坏: " + lab);
    }
    {
        // 4) 端到端：600 个基准小节的合法长曲。解析后只留前 512 小节，
        //    页眉必须报「长曲 + 实测 600 小节」，而不是「文件损坏」。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        SmfTrack mel;
        for (long b = 0; b < 600; b++) {
            for (int i = 0; i < 4; i++) {
                const long t = b * 1920L + i * 480L;
                mel.at(t, ev({0x90, (uint8_t)(60 + i), 90}));
                mel.at(t + 480, ev({0x80, (uint8_t)(60 + i), 0}));
            }
        }
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "600 小节长曲 SMF 解析成功");
        check(d.spanTicks == 600LL * 1920LL,
              "实测跨度恰为 600 小节, 实际: " + std::to_string(d.spanTicks));
        check(d.timelineClamped > 0, "长曲后半按设计截断");
        const std::string lab = truncationLabel(d);
        check(lab.find("曲长超出谱面上限 512 小节") != std::string::npos &&
              lab.find("源文件约 600 小节") != std::string::npos,
              "页眉按实测跨度报长曲: " + lab);
        check(lab.find("疑似损坏") == std::string::npos,
              "合法长曲不是损坏: " + lab);
    }

    // ---- v1.205.0 「超出上限」与「源文件约 N 小节」不许互相打脸 ----
    //
    // 旧写法把跨度整除成小节：512.001 小节印成「曲长超出谱面上限 512 小节：
    // 源文件约 512 小节」——一个数字说超了，另一个说正好等于上限，读的人
    // 只能猜是哪个错。现在带零头报一位小数（向上取整到 0.1 小节），整小节
    // 仍报整数，既有素材与断言一个字节不变。
    std::cout << "\n测试曲长报告的取整（v1.205）\n";
    {
        auto labelWith = [](long long span, long clamped) {
            MidiData d;
            d.division = 480;
            d.spanTicks = span;
            d.timelineClamped = clamped;
            return truncationLabel(d);
        };
        // 从「源文件约 N 小节」里把 N 抠出来，用于核「报出的长度确实超过上限」。
        auto reportedBars = [](const std::string& s) -> double {
            const std::string key = "源文件约 ";
            const size_t p = s.find(key);
            if (p == std::string::npos) return -1.0;
            const size_t q = p + key.size();
            const size_t e = s.find(" 小节", q);
            if (e == std::string::npos) return -1.0;
            return std::stod(s.substr(q, e - q));
        };

        // 1) 超上限 1 tick：必须报出比 512 大的长度。
        const std::string over1 = labelWith(512LL * 1920LL + 1, 1);
        check(over1.find("曲长超出谱面上限 512 小节") != std::string::npos,
              "超上限 1 tick 仍算长曲档: " + over1);
        check(over1.find("源文件约 512.1 小节") != std::string::npos,
              "带零头的小节报到 0.1: " + over1);
        check(over1.find("源文件约 512 小节") == std::string::npos,
              "不许报出与上限相同的 512 小节: " + over1);
        check(reportedBars(over1) > 512.0,
              "说「超出 512」时报出的长度必须大于 512, 实际: " +
                  std::to_string(reportedBars(over1)));

        // 2) 整小节仍报整数：513 小节不该出现小数点。
        const std::string exact513 = labelWith(513LL * 1920LL, 16);
        check(exact513.find("源文件约 513 小节") != std::string::npos,
              "整小节的跨度仍报整数: " + exact513);
        check(exact513.find("源文件约 513.") == std::string::npos,
              "整小节不画蛇添足加小数: " + exact513);

        // 3) 跨度没超时一律不提「曲长」——哪怕只差 1 tick。
        const std::string under = labelWith(512LL * 1920LL - 1, 1);
        check(under.find("有音符时值超出上限（256 小节）") != std::string::npos,
              "差 1 tick 未超上限，按单音超限说: " + under);
        check(under.find("曲长超出") == std::string::npos,
              "未超上限不许说曲长超出: " + under);
    }
    {
        // 4) 端到端：正好铺满 512 小节（8192 个十六分音符）不该报任何截断；
        //    末音尾部多 1 tick 才报，且报出的长度必须大于 512。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08}));
        const long n = 8192;      // 512 小节 × 每小节 16 个十六分
        const long step = 120;
        auto buildSixteenths = [&](long tailTicks) {
            SmfTrack mel;
            for (long i = 0; i < n; i++) {
                const long t = i * step;
                mel.at(t, ev({0x90, 60, 90}));
                mel.at(t + step + (i == n - 1 ? tailTicks : 0), ev({0x80, 60, 0}));
            }
            return buildSmf(2, 480, {cond, mel});
        };
        {
            auto bytes = buildSixteenths(0);
            MidiData d;
            check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
                  "正好 512 小节的 SMF 解析成功");
            check(d.notes.size() == (size_t)n,
                  "512 小节内的音符一个不少, 实际: " + std::to_string(d.notes.size()));
            check(d.spanTicks == 512LL * 1920LL,
                  "跨度恰为 512 小节, 实际: " + std::to_string(d.spanTicks));
            check(truncationLabel(d).empty(),
                  "正好卡在上限不该报截断: " + truncationLabel(d));
        }
        {
            auto bytes = buildSixteenths(1);
            MidiData d;
            check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
                  "超上限 1 tick 的 SMF 解析成功");
            const std::string lab = truncationLabel(d);
            check(lab.find("源文件约 512.1 小节") != std::string::npos,
                  "末音越界 1 tick 报 512.1 小节: " + lab);
            check(lab.find("源文件约 512 小节") == std::string::npos,
                  "不报与上限等同的 512 小节: " + lab);
        }
    }


    // ---- v1.89.0 时间轴护栏与曲首拍号解耦 ----
    //
    // v1.88 把上限收到 512 小节，却仍拿「曲首拍号」反算 barLen：
    //   * 曲首 1/16 -> cap 只有 61440 tick（32 个 4/4 小节），从第 2 小节
    //     回到 4/4 的正常长曲后半被整条丢弃，页眉谎报「疑似损坏的 delta-time」；
    //   * 曲首 255/1 -> cap 2.5 亿 tick，输出层按 489600 tick 的 barLen
    //     给每小节铺列，再变 1/256 就铺出 20000 小节 / 49 MB HTML。
    // 现在 cap 固定按 4/4 基准小节算（解析层与 barGridOf() 共用），
    // 0x58 里音乐上不存在的拍号不再进 timeSigChanges。
    std::cout << "\n测试时间轴护栏与拍号解耦（v1.89）\n";
    {
        // 1) 基准函数只认 division，不认拍号。
        check(timelineCapTicks(480) == 512L * 1920L,
              "480 tpqn 的 cap = 512 个 4/4 小节");
        check(timelineCapTicks(240) == 512L * 960L,
              "240 tpqn 的 cap 按 division 等比缩放");
        check(timelineCapTicks(0) == 512L * 1920L,
              "非法 division 回退 480 后再算 cap");
    }
    {
        // 2) 曲首 1/16 + 第 2 小节回 4/4：40 小节 160 个音一个不少。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x01, 0x04, 0x18, 0x08}));   // 1/16
        cond.at(120, ev({0xFF, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08})); // 4/4
        SmfTrack mel;
        for (int b = 0; b < 40; b++)
            for (int i = 0; i < 4; i++) {
                long t = b * 1920L + i * 480L;
                mel.at(t, ev({0x90, (uint8_t)(60 + i), 90}));
                mel.at(t + 480, ev({0x80, (uint8_t)(60 + i), 0}));
            }
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "短拍号长曲 SMF 解析成功");
        check(d.notes.size() == 160,
              "160 个正常音符全保留（旧版只剩 128）, 实际: " +
              std::to_string(d.notes.size()));
        check(d.timelineClamped == 0 && d.timelineEventsDropped == 0,
              "短拍号长曲不计任何截断 / 丢弃");
        check(d.timeSigChanges.size() == 2 && d.timeSig.toString() == "1/16",
              "合法的 1/16 与 4/4 变拍号都照常保留");
        check(truncationLabel(d).find("时间轴") == std::string::npos,
              "不再谎报「时间轴跨度异常 / 疑似损坏的 delta-time」: " +
              truncationLabel(d));
    }
    {
        // 3) 255/1 与 1/256 都被挡掉，长音夹到 256 小节，铺表有界。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0xFF, 0x00, 0x18, 0x08}));      // 255/1
        cond.at(489600L, ev({0xFF, 0x58, 0x04, 0x01, 0x08, 0x18, 0x08}));// 1/256
        SmfTrack mel;
        mel.at(0, ev({0x90, 60, 90}));
        mel.at(250000000L, ev({0x80, 60, 0}));
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "离谱拍号 SMF 解析成功");
        check(d.timeSigChanges.empty(),
              "255/1 与 1/256 都不进拍号表, 实际: " +
              std::to_string(d.timeSigChanges.size()));
        check(d.timeSig.toString() == "4/4",
              "无合法拍号时回退 4/4, 实际: " + d.timeSig.toString());
        long maxDur = 0;
        for (const auto& n : d.notes) maxDur = std::max(maxDur, n.durationTicks);
        check(maxDur <= 512L * 1920L,
              "长音夹在固定 cap 内, 实际: " + std::to_string(maxDur));
        check(barGridOf(d).starts.size() < 600,
              "输出层铺表有界（旧版撞 20000 上限）, 实际: " +
              std::to_string(barGridOf(d).starts.size()));
    }
    {
        // 4) 真实拍号一个都不许误伤：1/16 是下界，3/8 / 6/8 / 12/8 / 5/4 照常。
        const uint8_t meters[][2] = {{1, 4}, {3, 3}, {6, 3}, {12, 3}, {5, 2}};
        const char* labels[] = {"1/16", "3/8", "6/8", "12/8", "5/4"};
        for (int i = 0; i < 5; i++) {
            SmfTrack cond;
            cond.at(0, ev({0xFF, 0x58, 0x04, meters[i][0], meters[i][1],
                           0x18, 0x08}));
            SmfTrack mel;
            mel.at(0, ev({0x90, 60, 90}));
            mel.at(480, ev({0x80, 60, 0}));
            auto bytes = buildSmf(2, 480, {cond, mel});
            MidiData d;
            check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
                  std::string("拍号 ") + labels[i] + " 样本解析成功");
            check(d.timeSigChanges.size() == 1 &&
                  d.timeSig.toString() == labels[i],
                  std::string("拍号 ") + labels[i] + " 被保留, 实际: " +
                  d.timeSig.toString());
        }
    }
    {
        // 5) 全程 3/8 的短拍号曲目也不误杀（cap 与拍号无关的直接体现）。
        SmfTrack cond;
        cond.at(0, ev({0xFF, 0x58, 0x04, 0x03, 0x03, 0x18, 0x08}));
        SmfTrack mel;
        for (int i = 0; i < 24; i++) {
            mel.at(i * 240L, ev({0x90, 60, 90}));
            mel.at(i * 240L + 240, ev({0x80, 60, 0}));
        }
        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "全程 3/8 曲目解析成功");
        check(d.notes.size() == 24 && d.timelineClamped == 0,
              "3/8 曲目 24 个音全保留, 实际: " + std::to_string(d.notes.size()));
    }
    {
        // ---- v1.90.0：HTML 页眉 meta 行逐段转义 ----
        // 轨名 / marker / 歌词来源都是 MIDI 文件内容。旧版页眉只给
        // keys.summary() 转义，其余片段裸拼，一份 0x03 轨名写成
        // <script>alert(1)</script> 的合法 SMF 就能注入可执行 JS。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[1] = "<script>alert(1)</script> A&B <C>";
        for (int i = 0; i < 4; i++) {
            NoteEvent e;
            e.track = 1; e.channel = 0; e.startTicks = i * 480L;
            e.durationTicks = 480; e.pitch = 60 + i * 2; e.velocity = 90;
            d.notes.push_back(e);
        }
        const KeyEstimate k = estimateKey(d);
        const std::string h = renderHtml(d, k, "<title>&</title>");
        check(h.find("<script>alert(1)</script>") == std::string::npos,
              "页眉不再出现可执行的裸 <script> 注入");
        check(h.find("&lt;script&gt;alert(1)&lt;/script&gt;")
              != std::string::npos,
              "轨名在页眉被转义成实体");
        const size_t ms = h.find("<div class=\"meta\">");
        check(ms != std::string::npos, "页眉 meta 段存在");
        const size_t me = h.find("</div>", ms);
        check(me != std::string::npos, "页眉 meta 段闭合");
        const std::string meta = h.substr(ms, me - ms);
        check(meta.find("<script") == std::string::npos &&
              meta.find("<C>") == std::string::npos &&
              meta.find("<b>") == std::string::npos,
              "meta 段里没有任何裸 HTML 标签");
        check(meta.find("A&amp;B") != std::string::npos,
              "页眉里的 & 被转义");
        check(meta.find("&amp;amp;") == std::string::npos,
              "keys.summary() 没有被双重转义");
        check(h.find("<h1>&lt;title&gt;&amp;&lt;/title&gt;</h1>")
              != std::string::npos,
              "title 参数仍走既有的 <h1> 转义");
        check(h.find("<h3>&lt;script&gt;alert(1)&lt;/script&gt;")
              != std::string::npos,
              "谱面主体 <h3> 的转义口径与页眉一致");
        check(h.find("<script") == std::string::npos,
              "未开 --player 时整份页面没有 script 标签");
        const std::string txt = formatJianpu(d, k, false);
        check(txt.find("<script>alert(1)</script>") != std::string::npos,
              "文本谱是纯文本，保留原始轨名不转义");
        const std::string ph = renderHtml(d, k, "t", nullptr, true);
        check(occurrences(ph, "<script") == 1,
              "--player 时页面只有播放器自己的那一段 script");
    }
    {
        // ---- v1.95.0：MusicXML 同样必须逐段转义恶意轨名/歌词 ----
        // HTML 页眉的注入转义在 v1.90.0 已锁死（上面那段），但 MusicXML 的
        // <part-name> / 歌词 <text> 是另一条输出通道，历史上没有确定性单测，
        // 只有 fuzz 的「XML 能解析」顺带兜住。若哪天 xmlEscape 被改坏，裸
        // <script> 进 <part-name> 会让整份 MusicXML 非良构（MuseScore 打不开）。
        // 这里把同一条恶意轨名 + 恶意歌词喂进 renderMusicXml（歌词走 MIDI
        // 内置通道，lyricLines 传 nullptr 回落到 data.midiLyrics），断言：
        //   · 原始 <script>alert(1)</script> / <script>x</script> 在整份 XML 里绝不可见；
        //   · 转义后实体 (&lt; &gt; &amp;) 出现，裸标签一个都不留；
        //   · <part-name> 段内没有任何裸 HTML 标签，口径与 HTML 页眉一致。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[1] = "<script>alert(1)</script> A&B <C>";
        for (int i = 0; i < 4; i++) {
            NoteEvent e;
            e.track = 1; e.channel = 0; e.startTicks = i * 480L;
            e.durationTicks = 480; e.pitch = 60 + i * 2; e.velocity = 90;
            d.notes.push_back(e);
        }
        const KeyEstimate k = estimateKey(d);
        const std::string x = renderMusicXml(d, k);
        check(x.find("<script>alert(1)</script>") == std::string::npos,
              "MusicXML 里不得出现裸 <script> 注入（轨名）");
        check(x.find("&lt;script&gt;alert(1)&lt;/script&gt;") != std::string::npos,
              "轨名在 <part-name> 被转义成实体");
        check(x.find("A&amp;B") != std::string::npos,
              "MusicXML 里的 & 被转义");
        check(x.find("&amp;amp;") == std::string::npos,
              "MusicXML 没有被双重转义");
        check(x.find("&lt;C&gt;") != std::string::npos,
              "MusicXML 里的 <C> 被转义");
        const size_t pn = x.find("<part-name>");
        check(pn != std::string::npos, "MusicXML <part-name> 存在");
        const size_t pne = x.find("</part-name>", pn);
        check(pne != std::string::npos, "MusicXML <part-name> 闭合");
        const std::string name = x.substr(pn, pne - pn);
        check(name.find("<script") == std::string::npos &&
              name.find("<C>") == std::string::npos &&
              name.find("<b>") == std::string::npos,
              "part-name 段内没有任何裸 HTML 标签");
    }

    // ---- v1.97.0 弱起矛盾选项（纯函数，与 validateKeyOptions 同口径） ----
    {
        using m2j::cli::validatePickupOptions;

        check(validatePickupOptions(false, -1).empty(),
              "两个弱起开关都不给：放行（走自动判定）");
        check(validatePickupOptions(true, -1).empty(),
              "只给 --no-pickup：放行");
        check(validatePickupOptions(false, 1).empty(),
              "只给 --pickup 1：放行");
        check(validatePickupOptions(false, 0).empty(),
              "只给 --pickup 0：放行（正数校验在 parseBeats 另拒）");
        check(!validatePickupOptions(true, 1).empty(),
              "--pickup 1 + --no-pickup 必须拒绝");
        check(!validatePickupOptions(true, 99).empty(),
              "--pickup 99 + --no-pickup 必须拒绝（不得绕过越界校验）");
        check(!validatePickupOptions(true, 1.5).empty(),
              "小数拍数的矛盾组合同样拒绝");
        const std::string e = validatePickupOptions(true, 1);
        check(e.find("--pickup") != std::string::npos &&
              e.find("--no-pickup") != std::string::npos,
              "报错文案点名两个冲突选项");
        check(e.find("只保留一个") != std::string::npos,
              "报错文案给出修复指引");
    }

    // ---- v1.135.0 软踏板矛盾选项（与弱起那组同口径） ----
    // 缺陷：main.cpp 先判 noSoftPedal 再赋 softPedalScale，
    // `--soft-pedal-scale 0.5 --no-soft-pedal` 里 0.5 无声消失，
    // rc=0、零提示，输出与只给 --no-soft-pedal 逐字节相同。
    {
        using m2j::cli::validateSoftPedalOptions;

        check(validateSoftPedalOptions(false, -1.0).empty(),
              "两个软踏板开关都不给：放行（走默认 0.7）");
        check(validateSoftPedalOptions(true, -1.0).empty(),
              "只给 --no-soft-pedal：放行");
        check(validateSoftPedalOptions(false, 0.5).empty(),
              "只给 --soft-pedal-scale 0.5：放行");
        check(validateSoftPedalOptions(false, 0.0).empty(),
              "只给 --soft-pedal-scale 0：放行（0 是合法边界）");
        check(validateSoftPedalOptions(false, 1.0).empty(),
              "只给 --soft-pedal-scale 1：放行（上边界）");
        check(!validateSoftPedalOptions(true, 0.5).empty(),
              "--soft-pedal-scale 0.5 + --no-soft-pedal 必须拒绝");
        check(!validateSoftPedalOptions(true, 0.0).empty(),
              "系数取 0 的矛盾组合同样拒绝（不得因为「0 等于关闭」放行）");
        check(!validateSoftPedalOptions(true, 1.0).empty(),
              "系数取 1 的矛盾组合同样拒绝");
        const std::string se = validateSoftPedalOptions(true, 0.5);
        check(se.find("--soft-pedal-scale") != std::string::npos &&
              se.find("--no-soft-pedal") != std::string::npos,
              "报错文案点名两个冲突选项");
        check(se.find("只保留一个") != std::string::npos,
              "报错文案给出修复指引");
        check(se.find("不能同时使用") != std::string::npos,
              "报错文案与 --key/--gong、--pickup/--no-pickup 同一句式");
    }

    // ---- v1.98.0：排版/显示类开关不得改变 PLAY JSON（C++ 层钉死） ----
    // 播放数据取自「谱面上真正画出来的那份音符」+ tempo 表，与每行几小节、
    // 要不要画力度记号、歌词来自哪里都无关。此前 check_html_player.py 只审
    // 「--html --player」一种 flagset，--bars / --no-dynamics 叠加时的页面从
    // 没被确定性验证过。这里把 barsPerRow 的全边界逐页提取 PLAY JSON 比对，
    // 一旦有人把排版状态渗进播放数据（例如让 withTick 改写时长），立刻变红。
    // 注意 --no-quantize 不在此契约内：它改的就是音符时值，PLAY 必须跟着变。
    {
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[1] = "Piano";
        for (int i = 0; i < 4; i++) {
            NoteEvent e;
            e.track = 1; e.channel = 0; e.startTicks = i * 480L;
            e.durationTicks = 480; e.pitch = 60 + i * 2; e.velocity = 90;
            d.notes.push_back(e);
        }
        const KeyEstimate k = estimateKey(d);
        auto playOf = [](const std::string& h) -> std::string {
            const std::string tag = "var M2J_PLAY = ";
            const size_t s = h.find(tag);
            if (s == std::string::npos) return {};
            const size_t e = h.find(";\n", s);
            if (e == std::string::npos) return {};
            return h.substr(s + tag.size(), e - s - tag.size());
        };
        const std::string ref = playOf(renderHtml(d, k, "t", nullptr, true, 0));
        check(!ref.empty() && ref.find("\"notes\"") != std::string::npos,
              "--player 页面含可提取的 PLAY JSON（notes 段）");
        const int barsList[] = {1, 2, 4, 8};
        for (int bars : barsList) {
            const std::string h = renderHtml(d, k, "t", nullptr, true, bars);
            check(playOf(h) == ref,
                  "--bars N 不得改变 PLAY JSON（N=" + std::to_string(bars) + "）");
        }
        const std::string plain = renderHtml(d, k, "t", nullptr, false, 0);
        check(plain.find("M2J_PLAY") == std::string::npos,
              "不开 --player 时整页没有 M2J_PLAY");
    }
    // ---- v1.99.0 重复带值选项 + 外部歌词源文件保护（纯字符串） ----
    {
        using m2j::cli::validateDuplicateValueOptions;
        using m2j::cli::validateOutputPaths;
        using m2j::cli::OutputPath;

        const std::string in = "song.mid";
        check(validateDuplicateValueOptions({}).empty(),
              "重复选项预检：空参数列表放行");
        check(validateDuplicateValueOptions({in}).empty(),
              "重复选项预检：只有输入文件时放行");
        check(validateDuplicateValueOptions(
                  {in, "--player", "--player"}).empty(),
              "重复选项预检：开关类重复是幂等的，放行");
        check(validateDuplicateValueOptions(
                  {in, "--output", "a.txt", "--html", "b.html",
                   "--musicxml", "c.xml"}).empty(),
              "重复选项预检：三个不同输出选项共存放行");
        check(validateDuplicateValueOptions(
                  {in, "--transpose", "-2", "--bars", "2"}).empty(),
              "重复选项预检：合法负数值不会被误判成新选项");
        for (const char* opt : {"--html", "--musicxml", "--output", "--key",
                                "--gong", "--track", "--transpose", "--lyrics",
                                "--pickup", "--bars", "--soft-pedal-scale"}) {
            const std::vector<std::string> a = {in, opt, "one", opt, "two"};
            const std::string e = validateDuplicateValueOptions(a);
            check(!e.empty() && e.find(opt) == 0 &&
                  e.find("重复") != std::string::npos,
                  std::string(opt) + " 重复给时拒绝并点明重复");
        }
        check(validateDuplicateValueOptions(
                  {"--html", "a.html", in, "--html", "b.html"}).size() > 0,
              "重复选项预检：两个 --html 之间夹着输入文件也能拦住");
        check(validateDuplicateValueOptions(
                  {"--key", "C", "--transpose", "-2", "--key", "D"}).size() > 0,
              "重复选项预检：负数值不遮挡后面的重复 --key");
        check(validateDuplicateValueOptions(
                  {"--bars", "2", "--no-dynamics", "--bars", "3"}).size() > 0,
              "重复选项预检：中间夹开关仍能拦住重复 --bars");
        check(validateOutputPaths(in, {{"--html", "a.html"}},
                                  {{"--lyrics", "a.lrc"}}).empty(),
              "源文件保护：歌词与输出路径不同放行");
        for (const char* opt : {"--output", "--html", "--musicxml"}) {
            const std::string e = validateOutputPaths(
                in, {{opt, "./WORDS.LRC"}}, {{"--lyrics", "words.lrc"}});
            check(!e.empty() && e.find(opt) == 0 &&
                  e.find("覆盖歌词源文件") != std::string::npos,
                  std::string(opt) + " 覆盖 --lyrics 源文件时拒绝");
        }
        check(validateOutputPaths(in, {{"--html", "a.html"}},
                                  {{"--lyrics", ""}}).empty(),
              "源文件保护：未指定 --lyrics 时放行");
        check(validateOutputPaths(in, {{"--html", "a.html"}}).empty(),
              "源文件保护：两参重载保持 v1.82 口径");
    }
    std::cout << "\n测试 JSON 歌词畸形输入防护（v1.101.0）\n";
    {
        const int d = 480;
        size_t dropped = 99;   // 输出参数：入口必须清零
        const auto normal = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"你好\"},"
            "{\"start_beat\":4,\"text\":\"世界\"}]", d, &dropped);
        check(dropped == 0,
              "JSON 正常 2 行：dropped 入口清零且一行不丢");
        check(normal.size() == 4,
              "JSON 正常 2 行拆成 4 个音节");
        check(normal.size() == 4 && normal[0].text == "你" && normal[0].tick == 0,
              "第 1 字「你」在 tick 0");
        check(normal.size() == 4 && normal[1].text == "好" && normal[1].tick == 960,
              "第 2 字「好」在 tick 960（1920 / 6 字节）");
        check(normal.size() == 4 && normal[2].text == "世" && normal[2].tick == 1920,
              "第 3 字「世」在 tick 1920");
        check(normal.size() == 4 && normal[3].text == "界" && normal[3].tick == 2880,
              "第 4 字「界」在 tick 2880（正常口径零回归）");

        // P0：无闭合引号绝不能让 pos 回绕成 0 形成无限循环。
        const auto noQuote = parseLyricsText(
            "[{\"start_beat\":0,\"text\":", d, &dropped);
        check(noQuote.empty() && dropped == 1,
              "text 后无引号：立刻结束循环，不挂起也不吞整份文件");
        const auto unclosed = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"你好", d, &dropped);
        check(unclosed.empty() && dropped == 1,
              "字符串未闭合：丢弃该对象而不是静默截断");

        const auto numText = parseLyricsText(
            "[{\"start_beat\":0,\"text\":123},"
            "{\"start_beat\":4,\"text\":\"世界\"}]", d, &dropped);
        check(dropped == 1, "text 是数字：畸形对象计入 dropped");
        bool noLeak = true;
        for (const auto& s : numText)
            if (s.text == "{" || s.text == "}" || s.text == ":" ||
                s.text == "a" || s.text == "_" || s.text == "e") noLeak = false;
        check(noLeak, "text 是数字：JSON 源码字符不再被当成歌词");
        check(numText.size() == 2 && numText[0].text == "世"
              && numText[1].text == "界",
              "text 是数字：下一个正常对象两字照常保留");

        const auto escaped = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"你\\\"好\"}]", d, &dropped);
        check(dropped == 0, "转义引号不误丢行");
        check(escaped.size() == 3 && escaped[0].text == "你"
              && escaped[1].text == "\"" && escaped[2].text == "好",
              "转义引号按 JSON 解成字面引号，「好」不再消失");

        const auto textFirst = parseLyricsText(
            "[{\"text\":\"你好\",\"start_beat\":0},"
            "{\"text\":\"世界\",\"start_beat\":4}]", d, &dropped);
        check(dropped == 0 && textFirst.size() == 4
              && textFirst[0].text == "你" && textFirst[2].text == "世",
              "text 在 start_beat 之前：两行都保留，不再静默丢「你好」");

        const auto keyInText = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"含\\\"start_beat\\\"字样\"}]",
            d, &dropped);
        bool keyOk = (dropped == 0 && keyInText.size() >= 8
                      && !keyInText.empty() && keyInText.front().text == "含");
        for (const auto& s : keyInText) if (s.text == "\\") keyOk = false;
        check(keyOk, "歌词正文里的 \"start_beat\" 不冒充字段名");

        const auto braceInText = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"世}界\"}]", d, &dropped);
        check(dropped == 0 && braceInText.size() == 3
              && braceInText[0].text == "世" && braceInText[2].text == "界",
              "歌词正文里的 } 不切断对象，「界」完整保留");

        const auto noStart = parseLyricsText(
            "[{\"text\":\"你好\"}]", d, &dropped);
        check(noStart.empty() && dropped == 0,
              "没有 start_beat 的对象不是歌词行，静默跳过");

        const auto hugeBeat = parseLyricsText(
            "[{\"start_beat\":999999999999,\"text\":\"世界\"}]",
            d, &dropped);
        check(hugeBeat.empty() && dropped == 1,
              "start_beat 越界沿用 v1.100.1 的 512 小节 cap");
    }
    std::cout << "\n测试 JSON \\uXXXX 与外部歌词 UTF-8 BOM（v1.102.0）\n";
    {
        const int d = 480;
        const std::string bom("\xEF\xBB\xBF", 3);
        size_t dropped = 99;

        const auto plain = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"你好\"}]", d, &dropped);
        const auto bomJson = parseLyricsText(
            bom + "[{\"start_beat\":0,\"text\":\"你好\"}]", d, &dropped);
        check(dropped == 0 && plain.size() == 2 && bomJson.size() == 2
              && bomJson[0].text == "你" && bomJson[1].text == "好"
              && bomJson[0].tick == plain[0].tick
              && bomJson[1].tick == plain[1].tick,
              "JSON 开头 UTF-8 BOM 与无 BOM 逐字节同口径");

        const auto uni = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"\\u4F60\\u597D\"}]", d, &dropped);
        check(dropped == 0 && uni.size() == 2 && uni[0].text == "你"
              && uni[1].text == "好",
              "JSON \\u4F60\\u597D 解成「你好」，不再印字面 u4F60");
        bool noHex = true;
        for (const auto& s : uni)
            if (s.text.find("u4F60") != std::string::npos) noHex = false;
        check(noHex && uni[0].tick == plain[0].tick
              && uni[1].tick == plain[1].tick,
              "\\uXXXX 解码后 tick 与直接 UTF-8 完全一致");

        const auto lower = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"\\u4f60\\u597d\"}]", d, &dropped);
        check(lower.size() == 2 && lower[0].text == "你"
              && lower[1].text == "好",
              "\\uXXXX 大小写十六进制都支持");

        const auto pair = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"\\uD83D\\uDE00\"}]", d, &dropped);
        check(dropped == 0 && pair.size() == 1
              && pair[0].text.size() == 4
              && (unsigned char)pair[0].text[0] == 0xF0,
              "surrogate pair \\uD83D\\uDE00 合成 4 字节 UTF-8 emoji");

        const auto loneHi = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"\\uD83D\\u4F60\"}]", d, &dropped);
        bool hiOk = (loneHi.size() == 1 && loneHi[0].text == "你");
        for (const auto& s : loneHi)
            if (s.text.find("\xEF\xBF\xBD") != std::string::npos) hiOk = false;
        check(hiOk, "孤立高代理被丢弃，不产 U+FFFD，后续中文仍保留");

        const auto loneLo = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"\\uDE00\\u597D\"}]", d, &dropped);
        check(loneLo.size() == 1 && loneLo[0].text == "好",
              "孤立低代理被丢弃，后续中文仍保留");

        const auto ctrl = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"\\u0000\\u001F\\u4F60\\u007F\"}]",
            d, &dropped);
        bool ctrlOk = (ctrl.size() == 1 && ctrl[0].text == "你");
        for (const auto& s : ctrl)
            if (s.text.find('\0') != std::string::npos) ctrlOk = false;
        check(ctrlOk, "\\u0000 / C0 / DEL 不变成 NUL 或控制字节进谱面");

        const auto escQuote = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"\\u0022\\u597D\"}]", d, &dropped);
        check(dropped == 0 && escQuote.size() == 2
              && escQuote[0].text == "\"" && escQuote[1].text == "好",
              "\\u0022 解成引号但不切断对象，「好」保留");

        const auto badHex = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"\\uZZZZ\\u4F60\\u597D\"}]",
            d, &dropped);
        bool badOk = (dropped == 0 && !badHex.empty()
                      && badHex.back().text == "好");
        check(badOk, "非法 \\uZZZZ 按字面降级，不吞掉后续引号与中文");

        const auto angle = parseLyricsText(
            "[{\"start_beat\":0,\"text\":\"\\u003Cscript\\u003E\"}]",
            d, &dropped);
        check(!angle.empty() && angle.front().text == "<",
              "\\u003C 解成 < 交给输出层转义（纯逻辑侧确认解码）");

        const auto lrcPlain = parseLrcText(
            "[00:00.00]你好\n[00:01.00]世界\n", 480, 120, &dropped);
        const auto lrcBom = parseLrcText(
            bom + "[00:00.00]你好\n[00:01.00]世界\n", 480, 120, &dropped);
        check(dropped == 0 && lrcPlain.size() == 2 && lrcBom.size() == 2
              && lrcBom[0].text == "你好" && lrcBom[1].text == "世界"
              && lrcBom[0].startTick == lrcPlain[0].startTick
              && lrcBom[1].startTick == lrcPlain[1].startTick,
              "LRC 首行 UTF-8 BOM：首行「你好」不再静默消失");

        const auto lrcMiddle = parseLrcText(
            "[00:00.00]你好\n" + bom + "[00:01.00]世界\n",
            480, 120, &dropped);
        check(!lrcMiddle.empty() && lrcMiddle[0].text == "你好",
              "BOM 只剥文件开头，行中间的 BOM 不误伤首行");

        const auto bomOnly = parseLyricsText(bom, d, &dropped);
        check(bomOnly.empty() && dropped == 0,
              "只有 BOM 的空文件不产生幻影歌词行");
    }
    std::cout << "\n测试外部歌词字节归一 / 转义键名 / 控制字符（v1.103.0）\n";
    {
        const int d = 480;
        size_t dropped = 99;

        // ---- normalizeLyricFileBytes：读盘入口的唯一字节归一 ----
        const std::string utf8 = "[{\"start_beat\":0,\"text\":\"你好\"}]";
        check(normalizeLyricFileBytes(utf8) == utf8,
              "严格 UTF-8 逐字节原样返回（既有素材零回归）");

        const std::string gbk("\xC4\xE3\xBA\xC3", 4);
        check(normalizeLyricFileBytes(gbk) == "你好",
              "GBK 双字节中文归一成 UTF-8");

        const std::string sjis("\x82\xB1\x82\xF1", 4);  // こん
        const std::string sjisOut = normalizeLyricFileBytes(sjis);
        check(sjisOut == "\xE3\x81\x93\xE3\x82\x93"
              && m2j::textenc::isValidUtf8(sjisOut),
              "Shift-JIS 假名归一成 UTF-8");

        const std::string cp1252("it\x92s", 4);
        const std::string cpOut = normalizeLyricFileBytes(cp1252);
        check(cpOut == "it\xE2\x80\x99s" && m2j::textenc::isValidUtf8(cpOut),
              "CP1252 0x92 折叠成 U+2019，绝不产 U+FFFD");
        check(cpOut.find("\xEF\xBF\xBD") == std::string::npos,
              "编码归一各分支都不产 U+FFFD");

        auto u16 = [](bool le, const std::vector<unsigned>& units) {
            std::string s;
            if (le) { s.push_back((char)0xFF); s.push_back((char)0xFE); }
            else    { s.push_back((char)0xFE); s.push_back((char)0xFF); }
            for (unsigned u : units) {
                const unsigned char hi = (unsigned char)(u >> 8);
                const unsigned char lo = (unsigned char)(u & 0xFFu);
                if (le) { s.push_back((char)lo); s.push_back((char)hi); }
                else    { s.push_back((char)hi); s.push_back((char)lo); }
            }
            return s;
        };
        std::vector<unsigned> lrcUnits;
        for (char ch : std::string("[00:00.00]")) lrcUnits.push_back((unsigned char)ch);
        lrcUnits.push_back(0x4F60u);  // 你
        lrcUnits.push_back(0x597Du);  // 好
        lrcUnits.push_back(0x000Au);  // LF
        const std::string le = u16(true, lrcUnits);
        const std::string be = u16(false, lrcUnits);
        const std::string expectedLrc = "[00:00.00]你好\n";
        check(normalizeLyricFileBytes(le) == expectedLrc,
              "UTF-16LE BOM 转 UTF-8（LRC 首行不再 0 行）");
        check(normalizeLyricFileBytes(be) == expectedLrc,
              "UTF-16BE BOM 转 UTF-8");

        const auto lrcLe = parseLrcText(normalizeLyricFileBytes(le), d, 120, &dropped);
        check(dropped == 0 && lrcLe.size() == 1 && lrcLe[0].text == "你好",
              "UTF-16LE BOM 的 LRC 经归一后能出词");

        std::vector<unsigned> pairUnits{0xD83Du, 0xDE00u, 0x4F60u};
        const std::string emoji = normalizeLyricFileBytes(u16(true, pairUnits));
        check(emoji == "\xF0\x9F\x98\x80\xE4\xBD\xA0",
              "UTF-16 代理对合成 4 字节 emoji，后续中文不丢");

        std::vector<unsigned> loneUnits{0xD83Du, 0x4F60u, 0xDC00u,
                                        0x0001u, 0x0000u, 0x007Fu, 0x0041u};
        const std::string lone = normalizeLyricFileBytes(u16(true, loneUnits));
        check(lone == "\xE4\xBD\xA0\x41",
              "孤立代理 / C0 / DEL / NUL 一律丢弃，不产 U+FFFD");

        check(normalizeLyricFileBytes(std::string("\xFF\xFE\x00\x00", 4)).empty()
              && normalizeLyricFileBytes(
                     std::string("\x00\x00\xFE\xFF", 4)).empty(),
              "UTF-32 LE/BE BOM 不被误当 UTF-16 解成乱码");

        const std::string odd("\xFF\xFE\x41", 3);
        check(normalizeLyricFileBytes(odd).empty(),
              "UTF-16 半个字符（奇数长度）直接丢弃，不越界读");

        // ---- v1.107.0 无 BOM 的 UTF-16：NUL 是合法 UTF-8，旧版被原样放过 ----
        const std::string leNoBom = le.substr(2);
        const std::string beNoBom = be.substr(2);
        check(normalizeLyricFileBytes(leNoBom) == expectedLrc,
              "UTF-16LE 无 BOM 转 UTF-8（旧版整行都解析不出）");
        check(normalizeLyricFileBytes(beNoBom) == expectedLrc,
              "UTF-16BE 无 BOM 转 UTF-8");
        const auto lrcNoBom =
            parseLrcText(normalizeLyricFileBytes(leNoBom), d, 120, &dropped);
        check(dropped == 0 && lrcNoBom.size() == 1
              && lrcNoBom[0].text == "你好",
              "UTF-16LE 无 BOM 的 LRC 经归一后能出词");

        std::vector<unsigned> jsonUnits;
        for (char ch : std::string("[{\"start_beat\":0,\"text\":\""))
            jsonUnits.push_back((unsigned char)ch);
        jsonUnits.push_back(0x4F60u);  // 你
        jsonUnits.push_back(0x597Du);  // 好
        for (char ch : std::string("\"}]"))
            jsonUnits.push_back((unsigned char)ch);
        const std::string jsonNoBom = u16(true, jsonUnits).substr(2);
        const std::string jsonExpect = "[{\"start_beat\":0,\"text\":\"你好\"}]";
        check(normalizeLyricFileBytes(jsonNoBom) == jsonExpect,
              "UTF-16LE 无 BOM 的 JSON 字节归一成原文");
        const auto jsonParsed =
            parseLyricsText(normalizeLyricFileBytes(jsonNoBom), d, &dropped);
        check(dropped == 0 && jsonParsed.size() == 2
              && jsonParsed[0].text == "你",
              "UTF-16LE 无 BOM 的 JSON 归一后能出词");

        // 反例：嗅探只认「NUL 成密度且只挤在一侧」，这三类都不许被抢走。
        const std::string smallOk("A\0B\0C\0", 6);
        check(normalizeLyricFileBytes(smallOk) == "ABC",
              "小样本单侧 NUL（3/3）按 UTF-16 解");
        std::string sparseNul(40, 'a');
        sparseNul[3] = '\0';
        sparseNul[7] = '\0';
        check(normalizeLyricFileBytes(sparseNul) == sparseNul,
              "NUL 密度不足 1/8 的字节流不被误判成 UTF-16");
        const std::string twoSided("A\0\0B", 4);
        check(normalizeLyricFileBytes(twoSided) == twoSided,
              "样本过小且两侧都有 NUL 时不猜字节序");

        // ---- JSON 转义键名：findJsonKey 返回真实结束引号 ----
        const auto escText = parseLyricsText(
            "[{\"start_beat\":0,\"\\u0074ext\":\"\\u4F60\\u597D\"}]",
            d, &dropped);
        check(dropped == 0 && escText.size() == 2
              && escText[0].text == "你" && escText[1].text == "好",
              "JSON \"\\u0074ext\" 转义键名不再整行丢弃");

        const auto escBeat = parseLyricsText(
            "[{\"\\u0073tart_beat\":0,\"text\":\"你好\"}]", d, &dropped);
        check(dropped == 0 && escBeat.size() == 2
              && escBeat[0].text == "你",
              "JSON \"\\u0073tart_beat\" 转义键名也能定位冒号");

        const auto escBoth = parseLyricsText(
            "[{\"\\u0073tart_beat\":0,\"\\u0074ext\":\"你好\"},"
            "{\"start_beat\":4,\"text\":\"世界\"}]", d, &dropped);
        check(dropped == 0 && escBoth.size() == 4
              && escBoth[0].tick < escBoth[3].tick,
              "转义键名与普通键名混用，下一行 beat 间距仍正确");

        const auto escSpace = parseLyricsText(
            "[{\"start_beat\":0,\"text\" :  \"你好\"}]", d, &dropped);
        check(dropped == 0 && escSpace.size() == 2,
              "冒号两侧空白仍按 JSON 语义放行");

        const auto numText = parseLyricsText(
            "[{\"start_beat\":0,\"text\":123}]", d, &dropped);
        check(numText.empty() && dropped == 1,
              "v1.101 的 \"text\":123 畸形对象仍计入 dropped");

        const auto noQuote = parseLyricsText(
            "[{\"start_beat\":0,\"text\":", d, &dropped);
        check(noQuote.empty() && dropped == 1,
              "v1.101 的未闭合 JSON 仍不挂起、不吞源码字符");

        // ---- 裸控制字符：两个纯文本入口同口径 ----
        const std::string c0Lrc("[00:00.00]\xE4\xBD\xA0\x01\x7F\xE5\xA5\xBD\n");
        const auto cleanLrc = parseLrcText(c0Lrc, d, 120, &dropped);
        bool lrcOk = (dropped == 0 && cleanLrc.size() == 1
                      && cleanLrc[0].text == "你好");
        check(lrcOk, "LRC 歌词里的裸 C0 / DEL 被过滤，中文完整");

        const std::string c0Json(
            "[{\"start_beat\":0,\"text\":\"\xE4\xBD\xA0\x01\xE5\xA5\xBD\"}]");
        const auto cleanJson = parseLyricsText(c0Json, d, &dropped);
        bool jsonOk = (dropped == 0 && cleanJson.size() == 2
                       && cleanJson[0].text == "你"
                       && cleanJson[1].text == "好");
        check(jsonOk, "JSON 歌词里的裸 C0 被过滤，不再进 HTML");

        const std::string benign(
            "[00:00.00]\t你好\r\n[00:01.00]世界\n");
        const auto benignLines = parseLrcText(benign, d, 120, &dropped);
        check(dropped == 0 && benignLines.size() == 2,
              "tab / CR / LF 保留，正常歌词逐字节零回归");
    }

    // ------------------------------------------------------------------
    // 轨道诊断：MThd 的 16 位轨数不可信，一律以真实 MTrk 块为准
    // ------------------------------------------------------------------
    // 导出器合并轨后忘了改头、16 位计数溢出成 0、文件下载被截断、手工拼过
    // 的 MIDI……都会让头里的数字与文件里真实存在的 MTrk 块对不上。解析器
    // 本来就逐个 chunk 走（遇到非 MTrk 跳过、长度字段不对按 EOT 重同步），
    // 所以转换结果一直是对的；错的是诊断与网页的下拉框——它们读头部数字，
    // 于是同一份文件在命令行里显示「共 0 轨」，却还能 --track 3 转出声部。
    {
        SmfTrack ta, tb, tc;
        ta.at(0, ev({0xFF, 0x03, 0x05, 'V', 'o', 'c', 'a', 'l'}));
        ta.at(0, ev({0xC0, 40}));                    // 小提琴
        ta.at(0, ev({0x90, 60, 100}));
        ta.at(480, ev({0x80, 60, 0}));
        ta.at(480, ev({0xFF, 0x05, 0x02, 'l', 'a'})); // 内置歌词 1 个音节
        tb.at(0, ev({0xFF, 0x03, 0x05, 'P', 'i', 'a', 'n', 'o'}));
        tb.at(0, ev({0x90, 64, 90}));
        tb.at(240, ev({0x80, 64, 0}));
        tb.at(240, ev({0x90, 67, 90}));
        tb.at(480, ev({0x80, 67, 0}));
        tc.at(0, ev({0x99, 38, 100}));                // 通道 10 鼓件
        tc.at(120, ev({0x89, 38, 0}));

        // 头写 0 轨，文件里却有 3 个 MTrk 块
        auto zeroHdr = buildSmfFmt(1, 0, 480, {ta, tb, tc});
        MidiData d0;
        check(loadMidiFromMemory(zeroHdr.data(), zeroHdr.size(), d0),
              "头部写 0 轨的文件照常解析");
        check(d0.headerTrackCount == 0 && d0.trackCount == 3,
              "trackCount 按真实 MTrk 块报 3，头部那个 0 单存 headerTrackCount");

        const auto s0 = trackSummaries(d0);
        check(s0.size() == 3, "轨道诊断给出 3 条（不再按头部 0 条）");
        check(s0[0].index == 0 && s0[0].name == "Vocal" && s0[0].notes == 1 &&
              s0[0].instrument == "小提琴" && s0[0].lyrics == 1,
              "第 0 轨的轨名 / 音数 / 乐器 / 歌词字数各自归位");
        check(s0[0].channelInstruments.size() == 1 &&
              s0[0].channelInstruments[0].second == "小提琴",
              "单通道轨的通道级乐器名与主导乐器一致");
        check(s0[1].name == "Piano" && s0[1].notes == 2,
              "第 1 轨 2 个旋律音");
        // ---- 没有 0xC0 的轨：补一句默认值（v1.121）----
        // programAt 返回 -1 的含义是「文件没声明」，不是「读不出来」：GM 规范里
        // 这种通道就是 0 号音色，播放器也确实按钢琴发声。诊断留一整段空白会让
        // 用户以为解析失败；program 仍留 -1，机器照样能分辨「声明」与「未声明」。
        // 注意不能用上面 d0 的第 1 轨做样本：它与第 0 轨共用通道 0，而 0xC0 是
        // 按通道生效的，programAt 会回退到 channelProgram 拿到小提琴——这是
        // GM 的通道语义，不算「没声明」。
        {
            SmfTrack tp;
            tp.at(0, ev({0xFF, 0x03, 0x03, 'K', 'e', 'y'}));
            tp.at(0, ev({0x90, 60, 90}));
            tp.at(480, ev({0x80, 60, 0}));
            auto noPc = buildSmf(1, 480, {tp});
            MidiData dn;
            check(loadMidiFromMemory(noPc.data(), noPc.size(), dn),
                  "一个 Program Change 都没有的文件照常解析");
            const auto sn = trackSummaries(dn);
            check(sn[0].program == -1 &&
                  sn[0].instrument == "未指定（GM 默认为钢琴）",
                  "有旋律音却没有 0xC0 的轨：明说「未指定」，program 仍留 -1");
        }
        check(s0[2].instrument.empty(),
              "只有鼓件音的轨不补默认钢琴（打击乐没有 GM 旋律音色）");
        check(s0[0].program == 40 && s0[0].instrument == "小提琴",
              "写了 0xC0 的轨原样报乐器名，不会被默认值顶掉");
        check(s0[2].notes == 0 && s0[2].drumNotes == 1,
              "第 2 轨只有鼓件音：旋律 0 音、鼓件音 1，两者不混算");
        check(s0[2].drumInstruments.size() == 1 &&
              s0[2].drumInstruments[0].first == "军鼓" &&
              s0[2].drumInstruments[0].second == 1,
              "鼓件音 38 报成中文鼓名「军鼓」，不再只有一个总数");

        // ---- 鼓件名诊断（v1.119）----
        // 解析层按音高记数，诊断层统一映射成 GM 打击乐中文名。同族键位
        // （35/36 两个底鼓）合并计数，否则常见鼓件会被冷门键位挤到「等」后面。
        check(gmDrumName(36) == "底鼓" && gmDrumName(35) == "底鼓" &&
              gmDrumName(38) == "军鼓" && gmDrumName(42) == "闭镲" &&
              gmDrumName(46) == "开镲" && gmDrumName(82) == "鼓件 82" &&
              gmDrumName(20) == "鼓件 20",
              "GM 鼓件键位：同族共用中文名，表外音高回落成「鼓件 N」");
        {
            SmfTrack td;
            td.at(0, ev({0x99, 36, 100}));
            td.at(120, ev({0x89, 36, 0}));
            td.at(240, ev({0x99, 35, 100}));
            td.at(360, ev({0x89, 35, 0}));      // 底鼓 ×2（两个键位合并）
            for (int t = 480; t <= 960; t += 240) {
                td.at(t, ev({0x99, 42, 100}));
                td.at(t + 120, ev({0x89, 42, 0})); // 闭镲 ×3
            }
            td.at(1200, ev({0x99, 38, 100}));
            td.at(1320, ev({0x89, 38, 0}));      // 军鼓 ×1
            auto smf = buildSmfFmt(1, 1, 480, {td});
            MidiData dd;
            check(loadMidiFromMemory(smf.data(), smf.size(), dd),
                  "三种鼓件的样本照常解析");
            const auto sd = trackSummaries(dd);
            check(sd.size() == 1 && sd[0].drumNotes == 6 &&
                  sd[0].drumInstruments.size() == 3,
                  "6 个鼓件音按中文名聚合成三种，总数不丢");
            check(sd[0].drumInstruments[0].first == "闭镲" &&
                  sd[0].drumInstruments[0].second == 3 &&
                  sd[0].drumInstruments[1].first == "底鼓" &&
                  sd[0].drumInstruments[1].second == 2 &&
                  sd[0].drumInstruments[2].first == "军鼓" &&
                  sd[0].drumInstruments[2].second == 1,
                  "鼓件按次数降序，35/36 合并成「底鼓 2」");
            check(drumInstrumentList(sd[0]) == "闭镲 3, 底鼓 2, 军鼓 1" &&
                  drumInstrumentList(sd[0], 2, false) == "闭镲、底鼓 等",
                  "带次数给 CLI / 网页，不带次数给空轨提示，截断补「等」");

            // 完整诊断（--list-tracks / track_list）传全量，不能把第 5 种
            // 鼓件吞成一个「等」：sysex_ch9_normal.mid 就踩过这个坑。构造
            // 6 种不同鼓件，验证传 size() 时一种不漏、默认仍停在 4 项。
            {
                SmfTrack td6;
                const int pitches6[] = {36, 38, 42, 46, 60, 67};
                for (size_t i = 0; i < 6; i++) {
                    td6.at((long)i * 240, ev({0x99, (unsigned char)pitches6[i], 100}));
                    td6.at((long)i * 240 + 120, ev({0x89, (unsigned char)pitches6[i], 0}));
                }
                auto smf6 = buildSmfFmt(1, 1, 480, {td6});
                MidiData d6;
                check(loadMidiFromMemory(smf6.data(), smf6.size(), d6),
                      "六种鼓件的样本照常解析");
                const auto s6 = trackSummaries(d6);
                check(s6.size() == 1 && s6[0].drumInstruments.size() == 6,
                      "六种鼓件各自成一项，不和同族键位混算");
                const std::string all = drumInstrumentList(s6[0], s6[0].drumInstruments.size());
                check(all.find("等") == std::string::npos &&
                          all.find("高音阿哥哥") != std::string::npos,
                      "传全量时六种鼓件一个不漏，末尾没有「等」：" + all);
                check(drumInstrumentList(s6[0]).find("等") != std::string::npos,
                      "默认上限 4 项不变，空轨提示仍靠这个默认值不刷屏");
            }
            const std::string hd = emptyTrackHint(dd, 0);
            check(hd.find("只有 6 个鼓件音（闭镲、底鼓、军鼓") != std::string::npos &&
                      hd.find("简谱不支持鼓谱") != std::string::npos,
                  "空轨提示点出具体鼓件，仍保留简谱不支持鼓谱的说法：" + hd);
        }

        // ---- 轨号超过 255：音符归属（v1.124）----
        // active 表把 (通道, 音高, 轨号) 压成一个 64 位 key，轨号原本只占低
        // 8 位：第 256 条轨起，同一个 (通道, 音高) 会和轨 0 撞成同一个 key。
        // 症状是轨 0 报「2 音」、轨 256 报「0 音」，--track 256 说无音符，
        // 而全量转换把那个音并进轨 0（声部列表里干脆没有轨 256）。
        {
            std::vector<SmfTrack> many;
            for (int i = 0; i < 257; ++i) {
                SmfTrack t;   // 每条轨一个 C4，同一条通道、同一个 tick
                t.at(0, ev({0x90, 60, 90}));
                t.at(480, ev({0x80, 60, 0}));
                many.push_back(t);
            }
            auto smfMany = buildSmf(257, 480, many);
            MidiData dmany;
            check(loadMidiFromMemory(smfMany.data(), smfMany.size(), dmany),
                  "257 条 MTrk 的文件照常解析");
            check(dmany.trackCount == 257 && dmany.notes.size() == 257,
                  "257 轨各 1 个音，一个都不吞");
            std::vector<int> perTrack(257, 0);
            int outOfRange = 0;
            for (const auto& n : dmany.notes) {
                if (n.track >= 0 && n.track < 257) perTrack[(size_t)n.track]++;
                else outOfRange++;
            }
            int maxPerTrack = 0, wrongTracks = 0;
            for (int c : perTrack) {
                if (c > maxPerTrack) maxPerTrack = c;
                if (c != 1) wrongTracks++;
            }
            check(outOfRange == 0 && wrongTracks == 0 && maxPerTrack == 1,
                  "每轨恰好 1 个音：轨 0 不吞轨 256 的音符，轨号也不越界");
            const auto smany = trackSummaries(dmany);
            check(smany.size() == 257 && smany[0].notes == 1 &&
                  smany[256].notes == 1,
                  "诊断里轨 0 与轨 256 各报 1 音（旧实现报 2 与 0）");

            MidiData dfilter;
            check(loadMidiFromMemory(smfMany.data(), smfMany.size(), dfilter,
                                     false, 256),
                  "按轨隔离取第 256 轨能解析出内容");
            check(dfilter.notes.size() == 1 && dfilter.notes[0].track == 256,
                  "--track 256 拿到自己那个音（旧实现 0 个音、exit 4）");
        }

        // ---- 每轨的通道布局（v1.117）----
        // 一条轨混多个通道是常态：format 0 把整首曲子塞进一条轨，DAW 也常把
        // 主旋律与伴奏放进同一条轨的不同通道。诊断原来一个字都不提，于是
        // 「乐器: 钢琴」与谱面上的两种乐器对不上，用户也没有线索去查。
        {
            SmfTrack tmix;
            tmix.at(0, ev({0xFF, 0x03, 0x03, 'D', 'u', 'o'}));
            tmix.at(0, ev({0xC0, 0}));               // 通道 0 钢琴
            tmix.at(0, ev({0xC1, 40}));              // 通道 1 小提琴
            tmix.at(0, ev({0x90, 60, 100}));
            tmix.at(240, ev({0x80, 60, 0}));
            tmix.at(240, ev({0x91, 67, 90}));
            tmix.at(480, ev({0x81, 67, 0}));
            tmix.at(480, ev({0x90, 62, 100}));
            tmix.at(720, ev({0x80, 62, 0}));
            auto mixed = buildSmfFmt(1, 1, 480, {tmix});
            MidiData dm;
            check(loadMidiFromMemory(mixed.data(), mixed.size(), dm),
                  "一条轨里混两个通道的文件照常解析");
            const auto sm = trackSummaries(dm);
            check(sm.size() == 1 && sm[0].channels.size() == 2 &&
                  sm[0].channels[0].first == 0 && sm[0].channels[0].second == 2 &&
                  sm[0].channels[1].first == 1 && sm[0].channels[1].second == 1,
                  "逐轨通道表按通道号升序，各带自己的 note-on 数");
            check(sm[0].notes == 3,
                  "音数仍是 3（通道不参与音数统计）");
            check(sm[0].channelInstruments.size() == 2 &&
                  sm[0].channelInstruments[0].first == 0 &&
                  sm[0].channelInstruments[0].second == "钢琴" &&
                  sm[0].channelInstruments[1].first == 1 &&
                  sm[0].channelInstruments[1].second == "小提琴",
                  "每个通道按自己的首音时刻报 GM 乐器名，不再只写主导通道");

            // 通道中途换音色：通道级名字仍取该通道首音那一刻，不能被后来的
            // 0xC0 覆盖成「小提琴」，否则和谱面页眉的 Lead·钢琴又对不上。
            SmfTrack tmixSwap = tmix;
            tmixSwap.at(480, ev({0xC0, 40}));
            const auto dswap = buildSmfFmt(1, 1, 480, {tmixSwap});
            MidiData ds;
            check(loadMidiFromMemory(dswap.data(), dswap.size(), ds),
                  "通道中途换音色后照常解析");
            const auto ss = trackSummaries(ds);
            check(ss[0].channelInstruments.size() == 2 &&
                  ss[0].channelInstruments[0].second == "钢琴" &&
                  ss[0].channelInstruments[1].second == "小提琴",
                  "通道乐器名按通道首音取，不被后来的 0xC0 覆盖");

            // 鼓件音也要占一个通道位：否则纯鼓轨在诊断里成了「没有通道」。
            const auto sc = trackSummaries(d0);
            check(sc[2].channels.size() == 1 && sc[2].channels[0].first == 9 &&
                  sc[2].channels[0].second == 1,
                  "纯鼓轨的通道表里是通道 9（鼓件音同样计入）");
            check(sc[2].channelInstruments.empty(),
                  "鼓通道没有 GM 旋律音色名，不冒充成钢琴");

            // format 0：轨数只有 1，通道才是真正的分层
            auto f0 = buildSmfFmt(0, 1, 480, {tmix});
            MidiData df0;
            check(loadMidiFromMemory(f0.data(), f0.size(), df0),
                  "format 0 单轨文件照常解析");
            const auto sf = trackSummaries(df0);
            check(df0.format == 0 && sf.size() == 1 && sf[0].channels.size() == 2,
                  "format 0 的通道布局同样如实报出（共 1 轨、2 个通道）");

            // --track 只隔离演奏事件，通道布局仍按全轨统计：音符会被过滤掉，
            // 通道表不会——否则「按轨过滤后再说这个文件长什么样」就只剩谎话。
            MidiData dchan;
            check(loadMidiFromMemory(zeroHdr.data(), zeroHdr.size(), dchan,
                                     false, 0),
                  "--track 0 解析成功");
            check(dchan.channelNotesByTrack.size() == 3 &&
                  dchan.channelNotesByTrack.count(2) == 1,
                  "按轨过滤后通道布局仍覆盖全部轨（列表不会把别的轨写成 0 音）");
        }

        // 头写 9 轨，实际仍是 3 块：不能凭空多出 6 条空轨
        auto bigHdr = buildSmfFmt(1, 9, 480, {ta, tb, tc});
        MidiData d9;
        check(loadMidiFromMemory(bigHdr.data(), bigHdr.size(), d9),
              "头部写 9 轨的文件照常解析");
        check(d9.headerTrackCount == 9 && d9.trackCount == 3 &&
              trackSummaries(d9).size() == 3,
              "头部多写的轨道不在诊断里变成空轨");

        // 头写对了就没有那句「注意」，老文件的 --list-tracks 逐字节不变
        auto okHdr = buildSmfFmt(1, 3, 480, {ta, tb, tc});
        MidiData dok;
        check(loadMidiFromMemory(okHdr.data(), okHdr.size(), dok) &&
              dok.headerTrackCount == dok.trackCount,
              "头部轨数与真实块数一致时两者相等（提示不出现）");

        // --track 越界要能分清「没这条轨」与「这条轨是空的」
        MidiData dsel;
        check(loadMidiFromMemory(zeroHdr.data(), zeroHdr.size(), dsel,
                                 false, 5),
              "选一个不存在的轨号仍能走完解析（好给出可读的报错）");
        check(dsel.trackCount == 3,
              "按轨隔离时 trackCount 仍是全文件的真实块数，不被过滤成 1");
    }

    // ---- v1.125.0 delta-time 累加饱和 ----
    //
    // SMF 的 delta-time 上限是 4 字节 VLQ（0x0FFFFFFF）。解析循环旧写法
    // `absTick += (long)delta` 在 32 位 long 上累 18 次就跨过 2^31 翻负；
    // 负 tick 恰好躲过「tick >= cap」这道单侧闸，两个负 tick 之间 5 亿 tick
    // 的空档被输出层铺成一整行 670 万字符的横线。现在累加饱和到 cap。
    // 这些样本一律手工拼字节：buildSmf() 的 tick 是 long，在 64 位平台上
    // 根本表达不出「32 位翻负」这件事，也就抓不到这个缺陷。
    std::cout << "\n测试 delta-time 累加饱和（v1.125）\n";
    {
        auto pushHuge = [](std::vector<uint8_t>& b) {
            b.push_back(0xFF); b.push_back(0xFF);
            b.push_back(0xFF); b.push_back(0x7F);   // VLQ(0x0FFFFFFF)
        };
        // 拼一条「每条事件前都写满 4 字节 VLQ 上限」的单轨 SMF。
        // prefix 是轨首两对正常音（第二段测试要用），0 就纯坏文件。
        auto hugeDeltaSmf = [&pushHuge](int nNotes, bool warmUp) {
            std::vector<uint8_t> body;
            if (warmUp) {
                body.push_back(0x00); body.push_back(0x90); body.push_back(0x3C); body.push_back(100);
                putVlq(body, 480);    body.push_back(0x80); body.push_back(0x3C); body.push_back(0);
                body.push_back(0x00); body.push_back(0x90); body.push_back(0x3E); body.push_back(100);
                putVlq(body, 480);    body.push_back(0x80); body.push_back(0x3E); body.push_back(0);
            }
            for (int i = 0; i < nNotes; i++) {
                pushHuge(body);
                body.push_back(0x90); body.push_back((uint8_t)(64 + i)); body.push_back(100);
                pushHuge(body);
                body.push_back(0x80); body.push_back((uint8_t)(64 + i)); body.push_back(0);
            }
            body.push_back(0x00);
            body.push_back(0xFF); body.push_back(0x2F); body.push_back(0x00);

            std::vector<uint8_t> out;
            const char hdr[] = {'M','T','h','d'};
            out.insert(out.end(), hdr, hdr + 4);
            put32(out, 6);
            put16(out, 1); put16(out, 1); put16(out, 480);
            const char trk[] = {'M','T','r','k'};
            out.insert(out.end(), trk, trk + 4);
            put32(out, (uint32_t)body.size());
            out.insert(out.end(), body.begin(), body.end());
            return out;
        };

        // 1) 纯坏文件：每个音都落在 512 小节之外，多写几个 delta 不能
        //    「复活」任何一个音。旧实现在第 9 个 delta 之后翻负，谱里反而
        //    多出 4 个幽灵音（tick 是 -1879048200 这类负数）。
        const long kCap = 512L * 1920L;
        for (int n : {1, 2, 4, 5, 9}) {
            auto bytes = hugeDeltaSmf(n, false);
            MidiData d;
            check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
                  "巨额 delta 的 SMF 仍能解析（" + std::to_string(n) + " 个音）");
            check(d.notes.empty(),
                  "越界音一个都不留在谱里（" + std::to_string(n) + " 个音）, 实际: " +
                  std::to_string(d.notes.size()));
            check(d.timelineClamped == n,
                  "每个越界音各计一次截断（" + std::to_string(n) + " 个音）, 实际: " +
                  std::to_string(d.timelineClamped));
        }

        // 2) 前半正常、后半全是巨额 delta：正常音照常出谱，越界音照常丢弃。
        //    旧版页眉写「已截断 9 个越界音符」却又「共提取 4 个音符」，
        //    那 4 个正是翻负后的幽灵音——两个数加起来并不等于事件数。
        auto mixed = hugeDeltaSmf(9, true);
        MidiData dm;
        check(loadMidiFromMemory(mixed.data(), mixed.size(), dm),
              "前正常后越界的 SMF 解析成功");
        check(dm.notes.size() == 2,
              "只有开头两个正常音出谱, 实际: " + std::to_string(dm.notes.size()));
        check(dm.timelineClamped == 9,
              "9 个越界音各计一次, 实际: " + std::to_string(dm.timelineClamped));
        bool anyNegative = false, anyBeyondCap = false;
        long maxEnd = 0;
        for (const auto& n : dm.notes) {
            if (n.startTicks < 0) anyNegative = true;
            if (n.startTicks >= kCap) anyBeyondCap = true;
            maxEnd = std::max(maxEnd, n.startTicks + n.durationTicks);
        }
        check(!anyNegative, "谱面里没有任何负 tick 的音（旧版有 4 个）");
        check(!anyBeyondCap, "谱面里没有任何越过 512 小节的音");
        check(maxEnd <= kCap,
              "谱面末端收在 512 小节内, 实际: " + std::to_string(maxEnd));
    }

    // ---- v1.126.0 VLQ 最多 4 字节 ----
    //
    // SMF 规范：VLQ 上限 4 字节（28 位，0x0FFFFFFF）。旧实现 while 一路吃、
    // uint32 回绕：5 字节 VLQ 的真实 35 位值 0x1_0000_0005 被悄悄当成 5。
    // delta 回绕成小值就凭空造音符（rc=0 正常出谱），meta / SysEx 长度回绕
    // 就吞掉真实事件字节。现在 4 字节封顶，越界按损坏事件计数并停在本轨。
    std::cout << "\n测试 VLQ 四字节上限（v1.126）\n";
    {
        auto rawSmf = [](const std::vector<uint8_t>& body) {
            std::vector<uint8_t> out;
            const char hdr[] = {'M','T','h','d'};
            out.insert(out.end(), hdr, hdr + 4);
            put32(out, 6);
            put16(out, 1); put16(out, 1); put16(out, 480);
            const char trk[] = {'M','T','r','k'};
            out.insert(out.end(), trk, trk + 4);
            put32(out, (uint32_t)body.size());
            out.insert(out.end(), body.begin(), body.end());
            return out;
        };
        auto pushWrap5 = [](std::vector<uint8_t>& b) {
            // 5 字节 VLQ：35 位真实值 0x1_0000_0005，旧实现回绕成 5。
            b.push_back(0x90); b.push_back(0x80);
            b.push_back(0x80); b.push_back(0x80); b.push_back(0x05);
        };
        std::vector<uint8_t> goodNote;
        goodNote.push_back(0x00); goodNote.push_back(0x90);
        goodNote.push_back(0x3C); goodNote.push_back(100);
        putVlq(goodNote, 480);
        goodNote.push_back(0x80); goodNote.push_back(0x3C);
        goodNote.push_back(0x00);
        auto endMeta = [](std::vector<uint8_t>& b) {
            b.push_back(0x00); b.push_back(0xFF);
            b.push_back(0x2F); b.push_back(0x00);
        };

        // 1) delta 用回绕 VLQ：旧实现把非法文件当正常文件，凭空多出一个音
        //    （基线 v1.125.0 实测报「2 音符」且零诊断）。
        {
            std::vector<uint8_t> body = goodNote;
            pushWrap5(body);
            body.push_back(0x90); body.push_back(0x3E); body.push_back(100);
            endMeta(body);
            auto bytes = rawSmf(body);
            MidiData d;
            check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
                  "delta 用 5 字节 VLQ 的 SMF 仍能解析（不崩）");
            check(d.notes.size() == 1,
                  "非法 VLQ 之后的假音符不再出谱, 实际: " +
                  std::to_string(d.notes.size()));
            check(d.truncatedEvents == 1,
                  "非法 VLQ 按损坏事件计数, 实际: " +
                  std::to_string(d.truncatedEvents));
        }

        // 2) meta 长度用回绕 VLQ：旧实现轨名吞掉 note-on 头两字节、把数据
        //    字节当音符，轨名变成二进制垃圾（基线实测「\x90<d\xff」）。
        {
            std::vector<uint8_t> body = goodNote;
            body.push_back(0x00); body.push_back(0xFF); body.push_back(0x03);
            pushWrap5(body);
            body.push_back(0x90); body.push_back(0x3C); body.push_back(100);
            endMeta(body);
            auto bytes = rawSmf(body);
            MidiData d;
            check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
                  "meta 长度用 5 字节 VLQ 的 SMF 仍能解析（不崩）");
            check(d.notes.size() == 1,
                  "回绕的 meta 长度不再吞真实事件字节, 实际: " +
                  std::to_string(d.notes.size()));
            check(d.truncatedEvents == 1,
                  "meta 长度 VLQ 越界按损坏事件计数, 实际: " +
                  std::to_string(d.truncatedEvents));
            const auto sums = trackSummaries(d);
            // 默认轨名是空串（「旋律轨」是 CLI 展示层补的），关键是不混进事件字节。
            check(sums.size() == 1 && sums[0].name.empty(),
                  "轨名不再混进事件字节, 实际: '" + sums[0].name + "'");
        }

        // 3) SysEx 长度用回绕 VLQ：同样停在本轨并计数。
        {
            std::vector<uint8_t> body = goodNote;
            body.push_back(0x00); body.push_back(0xF0);
            pushWrap5(body);
            body.push_back(0x7E); body.push_back(0x7F);
            body.push_back(0x09); body.push_back(0xF7);
            endMeta(body);
            auto bytes = rawSmf(body);
            MidiData d;
            check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
                  "SysEx 长度用 5 字节 VLQ 的 SMF 仍能解析（不崩）");
            check(d.notes.size() == 1 && d.truncatedEvents == 1,
                  "SysEx 长度 VLQ 越界停轨并计数, 实际: " +
                  std::to_string(d.notes.size()) + " 音 " +
                  std::to_string(d.truncatedEvents) + " 损坏");
        }

        // 4) 对照：4 字节（含前导零组）仍是合法 VLQ，一个字节都不能误伤。
        {
            std::vector<uint8_t> body = goodNote;
            body.push_back(0x00); body.push_back(0xFF); body.push_back(0x03);
            body.push_back(0x80); body.push_back(0x80);
            body.push_back(0x80); body.push_back(0x05);   // VLQ(5)，4 字节
            const char name5[] = {'h','e','l','l','o'};
            body.insert(body.end(), name5, name5 + 5);
            endMeta(body);
            auto bytes = rawSmf(body);
            MidiData d;
            check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
                  "4 字节前导零 VLQ 仍是合法编码");
            check(d.notes.size() == 1 && d.truncatedEvents == 0,
                  "4 字节 VLQ 照常解析且零损坏计数, 实际: " +
                  std::to_string(d.notes.size()) + " 音 " +
                  std::to_string(d.truncatedEvents) + " 损坏");
            const auto sums = trackSummaries(d);
            check(sums.size() == 1 && sums[0].name == "hello",
                  "4 字节 VLQ 的轨名原样读出, 实际: '" + sums[0].name + "'");
        }

        // 5) VLQ 半途被轨末截断：旧实现靠「pos 越过轨尾」兜底计数，新实现
        //    从 readVarLen 的 ok 出参计数，行为保持一致。
        {
            std::vector<uint8_t> body = goodNote;
            body.push_back(0x80); body.push_back(0x80);   // delta 只写一半
            auto bytes = rawSmf(body);
            MidiData d;
            check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
                  "VLQ 半途截断的 SMF 仍能解析（不崩）");
            check(d.notes.size() == 1 && d.truncatedEvents == 1,
                  "半途截断的 VLQ 照旧计一次损坏事件, 实际: " +
                  std::to_string(d.notes.size()) + " 音 " +
                  std::to_string(d.truncatedEvents) + " 损坏");
        }
    }

    // ---- v1.127.0 极端移调按八度折回 ----
    //
    // ±60 半音（v1.96 的 CLI 上限）内仍可能推出 MIDI 音域：30-60 = -30、
    // 120+60 = 180。旧实现放任越界值流进下游：estimateKey 的
    // pitchWeights[pitch % 12] 用负下标越界写栈（-30 % 12 = -6，内存安全），
    // MusicXML 的 <octave> 写出 12（规范 0~9，记谱软件可能拒绝），负音高
    // 的 octave 又被向零截断写错八度（B-2 写成 B-1）。现在按整八度折回：
    // 音级不变，调性 / 和弦 / 唱名等一切按音级算的链路都不受影响。
    std::cout << "\n测试极端移调的八度折回（v1.127）\n";
    {
        MidiData d;
        d.division = 480;
        d.keySig = KeySignature{0, false, true};              // 1=C
        const int pitches[5] = {59, 60, 62, 100, 104};
        for (int i = 0; i < 5; i++) {
            NoteEvent m;
            m.startSeconds = i * 0.5;
            m.durationSeconds = 0.5;
            m.pitch = pitches[i];
            m.startTicks = i * 480;
            m.durationTicks = 480;
            m.rawDurationTicks = 480;
            m.channel = 0;
            m.track = 0;
            d.notes.push_back(m);
        }

        // 1) 向下移到界外：59-60 = -1 -> 折回 11；其余 0 / 2 / 40 / 44 界内。
        MidiData down = d;
        const int foldedDown = transposeData(down, -60);
        check(foldedDown == 1,
              "低音文件 -60 只折回 1 个音, 实际: " + std::to_string(foldedDown));
        check(down.notes[0].pitch == 11 && down.notes[1].pitch == 0 &&
              down.notes[2].pitch == 2 && down.notes[3].pitch == 40 &&
              down.notes[4].pitch == 44,
              "折回 = 原音高 + 移调量再按整八度归位");

        // 2) 向上移到界外：100+60 = 160 -> 124；104+60 = 164 -> 116；
        //    59/60/62 + 60 = 119/120/122 界内原样平移。
        MidiData up = d;
        const int foldedUp = transposeData(up, 60);
        check(foldedUp == 2,
              "高音文件 +60 折回 2 个音, 实际: " + std::to_string(foldedUp));
        check(up.notes[0].pitch == 119 && up.notes[1].pitch == 120 &&
              up.notes[2].pitch == 122 && up.notes[3].pitch == 124 &&
              up.notes[4].pitch == 116,
              "越界音折回、界内音原样平移");

        // 3) 折回只动八度不动音级：调性 / 和弦 / 唱名全链路不受影响。
        bool pcKept = true;
        for (size_t i = 0; i < d.notes.size(); i++)
            pcKept = pcKept && ((up.notes[i].pitch % 12 + 12) % 12) ==
                               ((d.notes[i].pitch + 60) % 12 + 12) % 12;
        check(pcKept, "折回保音级（新旧 pitch 对 12 同余）");
        check(up.keySig.sharpsFlats == 0 && down.keySig.sharpsFlats == 0,
              "整八度移调的调号不动（+60 / -60 仍是 1=C）");

        // 4) midiNoteName 对负音高按向下取整，不再越界读音名表。
        check(midiNoteName(-1) == "B-2",
              "-1 -> B-2（旧实现向零截断写成 B-1）, 实际: " + midiNoteName(-1));
        check(midiNoteName(-12) == "C-2" && midiNoteName(0) == "C-1" &&
              midiNoteName(60) == "C4",
              "音名八度在 0 与负半音区间逐点正确");

        // 5) 写手加固：负 pitch 的音（弯音可以把倚音推到 -1..-11）不再被
        //    向零截断写错八度。
        MidiData bad;
        bad.division = 480;
        NoteEvent n;
        n.startSeconds = 0;
        n.durationSeconds = 0.5;
        n.pitch = -1;                       // B-2
        n.startTicks = 0;
        n.durationTicks = 480;
        n.rawDurationTicks = 480;
        n.channel = 0;
        n.track = 0;
        bad.notes.push_back(n);
        const std::string xml = renderMusicXml(bad, estimateKey(bad));
        // 负音高在 <octave> 里同样表示不了（XSD 下界 0），v1.204.0 起按整八度
        // 折回到 0 起。但音级仍必须对得上：-1 是 B，不能因为 C++ 的向零截断
        //（-1 / 12 = 0）写成别的音级。
        check(xml.find("<step>B</step><octave>0</octave>") != std::string::npos,
              "负音高折回 0 起记谱，音级仍是 B 而不是被截断成别的音");
    }

    // v1.129.0 --player 自动停止要取「本轮全部音符的最晚结束时刻」。
    // evts 按 start 排序，末尾那个音未必最后结束：曲首 32 拍长音 + 第 21 拍
    // 起的 1 拍短音，旧条件在 10.5 秒就停，长音要到 16 秒才完（探针实测）。
    {
        MidiData sd;
        sd.division = 480;
        sd.timeSig.valid = true;
        NoteEvent a;
        a.track = 1; a.channel = 0; a.startTicks = 0;
        a.durationTicks = 32 * 480; a.pitch = 60;
        sd.notes.push_back(a);
        a.startTicks = 20 * 480; a.durationTicks = 480; a.pitch = 64;
        sd.notes.push_back(a);
        const std::string sh = renderHtml(sd, estimateKey(sd), "t", nullptr, true);
        check(sh.find("stopAt = 0;") != std::string::npos,
              "播放器初始化本轮停止时刻 stopAt");
        check(sh.find("if (e > stopAt) stopAt = e;") != std::string::npos,
              "每个播放事件按结束时刻刷新 stopAt（不按数组顺序取末尾）");
        check(sh.find("if (now > stopAt + 0.25)") != std::string::npos,
              "自动停止条件使用全部音符的最晚结束时刻");
        check(sh.find("evts[evts.length - 1].end + 0.25") == std::string::npos &&
              sh.find("now > evts.length") == std::string::npos,
              "不再拿排序后末尾事件 / 事件个数当停止时刻");
    }
    // v1.132.0 --player 的 secAt 必须用与 C++ TempoTimeline 同源的分段表：
    // 曲首默认 500000us，速度点只在自身 tick 起生效。旧版 us 初值取
    // tempo[0][1]，曲首无 set_tempo 时（首点落在 tick N>0）把 0..N 段
    // 按后面的速度换算，整首秒数整体偏移（探针实测 +1 秒）。
    {
        MidiData sd;
        sd.division = 480;
        sd.timeSig.valid = true;
        NoteEvent n;
        n.track = 1; n.channel = 0; n.startTicks = 0;
        n.durationTicks = 480; n.pitch = 60;
        sd.notes.push_back(n);
        // 第一个速度点落在 tick 960（曲首 0 没有 set_tempo）
        sd.tempoChanges.push_back({960, 60.0});
        const std::string sh = renderHtml(sd, estimateKey(sd), "t", nullptr, true);
        check(sh.find("var out = [[0, 0.0, 500000.0]]") != std::string::npos,
              "播放器预编译速度分段表，曲首默认 500000us(120BPM)");
        check(sh.find("if (segs[mid][0] <= tick) lo = mid; else hi = mid;") != std::string::npos,
              "secAt 二分查找所在速度分段（速度点只在自身 tick 起生效）");
        check(sh.find("if (out[out.length - 1][0] === cur) out[out.length - 1][2] = us;") != std::string::npos,
              "同 tick 速度点后写覆盖，与 C++ TempoTimeline 同源");
        check(sh.find("var s = 0, prev = 0, us = tempo[0][1]") == std::string::npos,
              "不再把首速度点当曲首默认速度");
    }
    // v1.133.0 --player 高亮按 tick 合并：同一 tick 有多个音符（和弦、或
    // 同轨不同声部的同起点音）时，它们共用 data-t，querySelectorAll 会取到
    // 该 tick 的全部列。旧版按事件逐个 push，短音先到 end 就把整列 playing
    // 清掉，长音列提前熄灯（polyphony.mid 实测 4 处提前 1.5 秒）。
    {
        MidiData sd;
        sd.division = 480;
        sd.timeSig.valid = true;
        NoteEvent n;
        n.track = 1; n.channel = 0; n.startTicks = 0;
        n.durationTicks = 480; n.pitch = 72;
        sd.notes.push_back(n);
        n.startTicks = 0; n.durationTicks = 1920; n.pitch = 48;
        sd.notes.push_back(n);
        const std::string sh = renderHtml(sd, estimateKey(sd), "t", nullptr, true);
        check(sh.find("var cur = litAt[ev.tick];") != std::string::npos,
              "mark 按 tick 查已有活跃项（同列不重复点亮）");
        check(sh.find("if (ev.end > cur.end) cur.end = ev.end;") != std::string::npos,
              "同一 tick 的熄灯时刻取最晚结束的音符");
        check(sh.find("delete litAt[active[i].tick];") != std::string::npos,
              "清除高亮时同步删掉 tick 索引");
        check(sh.find("var item = { tick: ev.tick, end: ev.end, els: ev.els };") != std::string::npos,
              "活跃项按 tick 记一份（旧版按事件逐个 push 已移除）");
    }
    // -------------------------------------------------------------------
    // MusicXML 谱头速度必须与文本谱 / HTML 同源（v1.130.0）
    // 旧实现谱头读 data.tempo——解析层取「排序后第一个有效点」，同 tick
    // 重复声明（多轨都在 tick0 写 set_tempo，format 1 很常见）时绕过
    // 后写覆盖，谱头比另两端慢一倍。现在统一取 tempoMarksOf 首项。
    // -------------------------------------------------------------------
    std::cout << "\n测试 MusicXML 谱头速度与三端同源 (v1.130.0)\n";
    {
        const KeyEstimate key{0, true};
        auto headBpm = [](const std::string& mx) {
            size_t p = mx.find("<per-minute>");
            if (p == std::string::npos) return -1;
            p += std::string("<per-minute>").size();
            size_t e = mx.find("</per-minute>", p);
            return e == std::string::npos ? -1 : std::atoi(mx.substr(p, e - p).c_str());
        };

        // 同 tick 重复声明：先 60 后 120，后写覆盖应得 120；data.tempo 故意
        // 留成旧口径的 60（1000000us），验证谱头不再读那个字段。
        MidiData dup;
        dup.division = 480;
        dup.timeSig.valid = true;
        dup.tempo = 1000000.0;                       // 旧口径：60 BPM 的微秒数
        dup.tempoChanges = {{0, 60.0}, {0, 120.0}};
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;
        n.startTicks = 0; n.durationTicks = 480; n.pitch = 60;
        dup.notes.push_back(n);
        const std::string mx = renderMusicXml(dup, key);
        const auto marks = tempoMarksOf(dup);
        check(!marks.empty() && marks[0].bpm == 120,
              "同 tick 重复 tempo 的折叠首项是后写的 120");
        check(headBpm(mx) == 120,
              "MusicXML 谱头取折叠首项 120，不是 data.tempo 的 60");
        check(mx.find("<sound tempo=\"120\"/>") != std::string::npos,
              "sound tempo 同样是 120，与 per-minute 一致");

        // 对照：单一速度时谱头仍取该值（防回归）
        MidiData one = dup;
        one.tempo = 500000.0;                        // 120 BPM
        one.tempoChanges = {{0, 120.0}};
        check(headBpm(renderMusicXml(one, key)) == 120,
              "单一速度时谱头仍取该速度（零回归对照）");
    }

    // -------------------------------------------------------------------
    // 被 0x58 截短的小节必须标 implicit="yes"（v1.134.0）
    //
    // barGridOf() 遇到「拍号落在小节中途」时有意在当前小节中间截断，让新
    // 拍号从事件 tick 起生效（导出器把拍号写歪很常见）。截出来的小节比它
    // 自己声明的拍号短，MusicXML 里只能用 implicit="yes" 表达——旧版只认
    // 弱起那一种，于是这种小节在导入器眼里时长对不上拍号，会被补一串休止
    // 撑满，节奏与屏幕上的简谱不一致。tests/check_xml_structure.py 的
    // 「逐声部时值 == 拍号长度」本来就能判它非法，只是素材库里没有这种文件。
    // -------------------------------------------------------------------
    std::cout << "\n测试变拍号截短小节的 implicit (v1.134.0)\n";
    {
        const KeyEstimate key{0, true};
        auto midBar = [](long changeTick) {
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;                 // 4/4
            d.tempoChanges = {{0, 120.0}};
            TimeSignature sixEight;
            sixEight.numerator = 6;
            sixEight.denomPow = 3;                  // 6/8
            sixEight.valid = true;
            d.timeSigChanges = {{0, d.timeSig}, {changeTick, sixEight}};
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 90;
            for (int i = 0; i < 8; i++) {
                n.pitch = 72 + i;
                n.startTicks = i * 480; n.durationTicks = 480;
                d.notes.push_back(n);
            }
            return d;
        };

        // 2880 落在第 2 小节（[1920,3840)）第 3 拍：第 2 小节只剩 2 拍。
        const std::string x1 = renderMusicXml(midBar(2880), key);
        check(x1.find("<measure number=\"2\" implicit=\"yes\">") != std::string::npos,
              "拍号落在小节中途时，截短的小节标 implicit=\"yes\"");
        check(occurrences(x1, "implicit=\"yes\"") == 1,
              "只有截短的那一小节标 implicit（首节满拍、6/8 小节都不标）");
        check(x1.find("<measure number=\"3\">") != std::string::npos &&
              x1.find("<time><beats>6</beats><beat-type>8</beat-type></time>") != std::string::npos,
              "新拍号仍从截断点之后的下一小节起生效（小节线不动）");

        // 对照：拍号正好落在小节线上时不产生短小节，一个 implicit 都不该有。
        const std::string x2 = renderMusicXml(midBar(3840), key);
        check(occurrences(x2, "implicit=\"yes\"") == 0,
              "拍号落在小节线上时没有截短小节，不标 implicit（零回归对照）");
    }

    // -------------------------------------------------------------------
    // 和弦列的歌词不能再被 HTML 吞掉（v1.137.0）
    //
    // 简谱里一列只有一个词位，MusicXML 把该列的歌词写在整列的第一个音上
    // （`!isChordMember`），两端落点本就一致。但 html_writer.cpp 的和弦分支
    // 一直把 chordColumn() 的歌词形参写死成空串——这个形参从 v1.8.0 引入
    // 和弦竖排起就没被赋过值。结果「主旋律轨本身就是和弦」的曲子（钢琴独奏、
    // 人声加一句双音、或用 --track 指到伴奏轨）在 HTML 里整行歌词凭空消失，
    // 命令行却照样报「挂上 N 字」，三端只剩 MusicXML 留着字。
    // -------------------------------------------------------------------
    std::cout << "\n测试和弦列的歌词落位 (v1.137.0)\n";
    {
        const KeyEstimate key{0, true};
        auto chordData = []() {
            // 4/4 两小节，每小节两个三音和弦（各 2 拍）：C 大三 / F 大三。
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.tempoChanges = {{0, 120.0}};
            d.trackNames[0] = "Piano";
            const int chords[4][3] = {{60, 64, 67}, {65, 69, 72},
                                      {67, 71, 74}, {60, 64, 67}};
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 90;
            for (int i = 0; i < 4; i++) {
                for (int k = 0; k < 3; k++) {
                    n.pitch = chords[i][k];
                    n.startTicks = (long)i * 960;
                    n.durationTicks = 960;
                    d.notes.push_back(n);
                }
            }
            return d;
        };
        // 只取非空的 .lyric 内容并按序拼起来（空列是延续段 / 休止，不该有词）
        auto htmlLyrics = [](const std::string& s) {
            std::string out;
            const std::string key = "class='lyric'>";
            size_t p = 0;
            while ((p = s.find(key, p)) != std::string::npos) {
                size_t b = p + key.size();
                size_t e = s.find('<', b);
                if (e == std::string::npos) break;
                out += s.substr(b, e - b);
                p = e;
            }
            return out;
        };
        auto xmlLyrics = [](const std::string& s) {
            std::string out;
            const std::string a = "<text>", b = "</text>";
            size_t p = 0;
            while ((p = s.find(a, p)) != std::string::npos) {
                size_t from = p + a.size();
                size_t to = s.find(b, from);
                if (to == std::string::npos) break;
                out += s.substr(from, to - from);
                p = to + b.size();
            }
            return out;
        };

        const MidiData d = chordData();
        // 没有歌词时整列照旧空着（零回归对照）
        const std::string plain = renderHtml(d, key, "t");
        check(occurrences(plain, "class='note chordcol") == 4,
              "素材确实是 4 个和弦列");
        check(htmlLyrics(plain).empty(), "不带歌词时和弦列照旧没有词");

        std::vector<LyricLine> lv = {{0, "甲乙丙丁"}};
        const std::string h = renderHtml(d, key, "t", &lv);
        check(occurrences(h, "class='note chordcol") == 4, "仍是 4 个和弦列");
        check(htmlLyrics(h) == "甲乙丙丁",
              "四个和弦列各挂一个字：旧版这里是空串 -> " + htmlLyrics(h));
        const std::string x = renderMusicXml(d, key, &lv);
        check(xmlLyrics(x) == "甲乙丙丁",
              "MusicXML 同样四个字：" + xmlLyrics(x));
        check(htmlLyrics(h) == xmlLyrics(x),
              "两端歌词序列逐字一致（和弦列不再单边丢词）");

        // 非主轨的和弦列仍然一个字都不挂：HTML 的 isMain 与 MusicXML 的
        // 「只给旋律轨建歌词分配」是同一条口径，别把词铺到伴奏轨上。
        MidiData two = chordData();
        two.trackNames[1] = "Comp";
        NoteEvent m;
        m.track = 1; m.channel = 1; m.velocity = 90;
        for (int i = 0; i < 16; i++) {
            m.pitch = 72 + (i % 4);
            m.startTicks = (long)i * 480;
            m.durationTicks = 480;
            two.notes.push_back(m);
        }
        std::vector<LyricLine> lv2 = {{0, "一二三四五六七八九十甲乙丙丁戊己"}};
        const std::string h2 = renderHtml(two, key, "t", &lv2);
        const std::string x2b = renderMusicXml(two, key, &lv2);
        check(htmlLyrics(h2) == xmlLyrics(x2b),
              "有伴奏轨时两端仍逐字一致 -> html=" + htmlLyrics(h2) +
              " xml=" + xmlLyrics(x2b));
        check(htmlLyrics(h2) == "一二三四五六七八九十甲乙丙丁戊己",
              "16 个音头各一个字：" + htmlLyrics(h2));
    }

    // -------------------------------------------------------------------
    // 带词的同音不再合并（v1.138.0）
    //
    // 同音合并（`5 5` -> `5 -`）是谱面可读性上的取舍，不带词时照旧。但简谱
    // 一列只有一个词位：第二个音自带音节时并进 `-`，那个字就无处可放——
    // 命令行照报「挂上 N 字」、MusicXML 也照样写满，只有 HTML 少一个字。
    // 一字多音（第二个音只是继续唱同一个字）不受影响：`lyrics.at` 里没有
    // 它自己的条目，合并后正好是这个字的长音。
    // -------------------------------------------------------------------
    std::cout << "\n测试带词的同音不再合并 (v1.138.0)\n";
    {
        const KeyEstimate key{0, true};
        auto retrigData = []() {
            // 4/4 一小节四个四分音符，头两个是同一个 C4（首尾相接）。
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.tempoChanges = {{0, 120.0}};
            d.trackNames[0] = "Vocal";
            const int pitches[4] = {60, 60, 62, 64};
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 90;
            n.durationTicks = 480;
            for (int i = 0; i < 4; i++) {
                n.pitch = pitches[i];
                n.startTicks = (long)i * 480;
                d.notes.push_back(n);
            }
            return d;
        };
        auto lyricSlots = [](const std::string& s) {
            const std::string key = "class='lyric'>";
            size_t p = 0, c = 0;
            while ((p = s.find(key, p)) != std::string::npos) { c++; p += key.size(); }
            return c;
        };
        auto htmlWords = [](const std::string& s) {
            std::string out;
            const std::string key = "class='lyric'>";
            size_t p = 0;
            while ((p = s.find(key, p)) != std::string::npos) {
                size_t b = p + key.size();
                size_t e = s.find('<', b);
                if (e == std::string::npos) break;
                out += s.substr(b, e - b);
                p = e;
            }
            return out;
        };
        auto xmlWords = [](const std::string& s) {
            std::string out;
            const std::string a = "<text>", b = "</text>";
            size_t p = 0;
            while ((p = s.find(a, p)) != std::string::npos) {
                size_t from = p + a.size();
                size_t to = s.find(b, from);
                if (to == std::string::npos) break;
                out += s.substr(from, to - from);
                p = to + b.size();
            }
            return out;
        };

        const MidiData d = retrigData();
        // 零回归对照：不带词时两个同音照旧并成一个两拍长音，只剩 3 个词位
        const std::string plain = renderHtml(d, key, "t");
        check(occurrences(plain, "class='note half") == 1 &&
              occurrences(plain, "class='note quarter") == 2,
              "不带词时同音照旧合并成一个长音（零回归对照）");
        check(lyricSlots(plain) == 3, "不带词时是 3 个词位");

        std::vector<LyricLine> lv = {{0, "甲乙丙丁"}};
        const std::string h = renderHtml(d, key, "t", &lv);
        check(lyricSlots(h) == 4 && occurrences(h, "class='note half") == 0,
              "第二个音自带音节时不合并：词位 3 -> 4");
        check(htmlWords(h) == "甲乙丙丁",
              "四个音各一个字：旧版这里少一个 -> " + htmlWords(h));
        const std::string x = renderMusicXml(d, key, &lv);
        check(xmlWords(x) == "甲乙丙丁", "MusicXML 同样是四个字：" + xmlWords(x));
        check(htmlWords(h) == xmlWords(x),
              "两端歌词序列逐字一致（HTML 不再被合并吞掉一个字）");

        // 一字多音：2 个字铺到 4 个音上，第二个音没有自己的字，仍应并成长音
        std::vector<LyricLine> melt = {{0, "甲乙"}};
        const std::string hm = renderHtml(d, key, "t", &melt);
        check(lyricSlots(hm) == 3 && htmlWords(hm) == "甲乙",
              "一字多音仍合并成 3 个词位、两个字：" + htmlWords(hm));
        check(htmlWords(hm) == xmlWords(renderMusicXml(d, key, &melt)),
              "一字多音下两端仍逐字一致");
    }

    // -------------------------------------------------------------------
    // 同轨复调：歌词要落到真正写着那个音的那一行（v1.139.0）
    //
    // assignLyrics 把一行词铺在「旋律轨的全部音头」上，但三个输出层只给
    // 声部 1 印词。同轨复调被拆成多行后，落在声部 2/3 上的字一个都印不出来，
    // 命令行却照报「挂上 N 字」——track_pedal.mid 的 8 个字只印出 3 个。
    // 现在按音头归行：字随音走，同一个音头两行都有音时只归最靠上的那行，
    // 一个字也不会画两遍。
    // -------------------------------------------------------------------
    std::cout << "\n测试同轨复调的歌词落位 (v1.139.0)\n";
    {
        const KeyEstimate key{0, true};
        auto htmlWords = [](const std::string& s) {
            std::string out;
            const std::string tag = "class='lyric'>";
            size_t p = 0;
            while ((p = s.find(tag, p)) != std::string::npos) {
                size_t b = p + tag.size();
                size_t e = s.find('<', b);
                if (e == std::string::npos) break;
                out += s.substr(b, e - b);
                p = e;
            }
            return out;
        };
        auto xmlWords = [](const std::string& s) {
            std::string out;
            const std::string a = "<text>", b = "</text>";
            size_t p = 0;
            while ((p = s.find(a, p)) != std::string::npos) {
                size_t from = p + a.size();
                size_t to = s.find(b, from);
                if (to == std::string::npos) break;
                out += s.substr(from, to - from);
                p = to + b.size();
            }
            return out;
        };
        // 逐字排序后比较：HTML 按声部成块、MusicXML 按小节 + 声部交错，
        // 两边的整体顺序本就不同，能对齐的是「字都在、且各出现一次」。
        auto sortedSyl = [](const std::string& s) {
            std::vector<std::string> v;
            for (size_t i = 0; i + 3 <= s.size(); i += 3) v.push_back(s.substr(i, 3));
            std::sort(v.begin(), v.end());
            std::string out;
            for (const auto& x : v) out += x;
            return out;
        };

        // 一条轨两个声部：声部1 是两个全音符（高音），声部2 是八个四分音符
        // （低音）。splitVoices 按「交叠」分道，正好分成两行。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges = {{0, 120.0}};
        d.trackNames[0] = "Piano";
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 90;
        n.pitch = 72; n.startTicks = 0;    n.durationTicks = 1920; d.notes.push_back(n);
        n.pitch = 74; n.startTicks = 1920; n.durationTicks = 1920; d.notes.push_back(n);
        for (int i = 0; i < 8; i++) {
            n.pitch = 48 + i;
            n.startTicks = (long)i * 480;
            n.durationTicks = 480;
            d.notes.push_back(n);
        }

        const std::string plain = renderHtml(d, key, "t");
        check(occurrences(plain, "class='voiceTag'") == 2,
              "素材被拆成两个声部（两行都带 voiceTag）");
        check(htmlWords(plain).empty(), "不带歌词时两行都没有词");

        std::vector<LyricLine> lv = {{0, "甲乙丙丁戊己庚辛"}};
        const std::string h = renderHtml(d, key, "t", &lv);
        const std::string x = renderMusicXml(d, key, &lv);
        check(htmlWords(h).size() == 24,
              "八行声部合起来一共八个字（旧版只印声部1 上的两个字）：" +
              std::to_string(htmlWords(h).size() / 3) + " 字");
        check(sortedSyl(htmlWords(h)) == sortedSyl("甲乙丙丁戊己庚辛"),
              "八个字一个不少：" + htmlWords(h));
        check(sortedSyl(xmlWords(x)) == sortedSyl("甲乙丙丁戊己庚辛"),
              "MusicXML 同样是八个字：" + xmlWords(x));
        // 同一个音头（tick 0 / 1920）两行都有音，只该印一次
        check(htmlWords(h).find("甲") != std::string::npos &&
              htmlWords(h).find("甲", htmlWords(h).find("甲") + 3) == std::string::npos,
              "同一音头两行都有音时那个字只印一次");
        check(htmlWords(h).size() == xmlWords(x).size(),
              "两端字数一致（HTML " + std::to_string(htmlWords(h).size() / 3) +
              " / XML " + std::to_string(xmlWords(x).size() / 3) + "）");

        // 对照：单声部轨仍是「一音一字」，落位与前两轮完全一样
        MidiData mono;
        mono.division = 480;
        mono.timeSig.valid = true;
        mono.tempoChanges = {{0, 120.0}};
        mono.trackNames[0] = "Vocal";
        for (int i = 0; i < 4; i++) {
            n.pitch = 60 + i;
            n.startTicks = (long)i * 480;
            n.durationTicks = 480;
            mono.notes.push_back(n);
        }
        std::vector<LyricLine> lv1 = {{0, "甲乙丙丁"}};
        check(htmlWords(renderHtml(mono, key, "t", &lv1)) == "甲乙丙丁",
              "单声部轨照旧一音一字、按时间顺序（零回归对照）");

        // ---- 倚音不占词位 ----
        // 倚音是主音前面的装饰，谱面上写成小字上标，不占一列。把它算进音头
        // 会让整句词从那里往后错开一个音，那个字还谁也印不出来。
        MidiData g;
        g.division = 480;
        g.timeSig.valid = true;
        g.tempoChanges = {{0, 120.0}};
        g.trackNames[0] = "Vocal";
        NoteEvent e;
        e.track = 0; e.channel = 0; e.velocity = 90;
        e.pitch = 62; e.startTicks = 0;  e.durationTicks = 30;  g.notes.push_back(e);
        e.pitch = 64; e.startTicks = 30; e.durationTicks = 480; g.notes.push_back(e);
        for (int i = 1; i <= 3; i++) {
            e.pitch = 64 + i * 2;
            e.startTicks = 30 + (long)i * 480;
            e.durationTicks = 480;
            g.notes.push_back(e);
        }
        std::vector<LyricLine> lvg = {{0, "甲乙丙丁"}};
        const std::string hg = renderHtml(g, key, "t", &lvg);
        const std::string xg = renderMusicXml(g, key, &lvg);
        check(htmlWords(hg) == "甲乙丙丁",
              "倚音不占词位，四个字落在四个真音上：" + htmlWords(hg));
        check(xmlWords(xg) == "甲乙丙丁", "MusicXML 同样四个字：" + xmlWords(xg));
        // v1.150.0：把 assignLyrics 与 writers 的 grace 口径钉死在同一处判定。
        // 三个输出层都走 ExpressionMap::isGraceNote；铺排器若另起一套「短音
        // 算不算音头」的启发式，字数就会与谱面分叉（v1.139.0 修过一次）。
        const LyricAssignment ga = assignLyrics(g, lvg, 0);
        check(ga.at.find(0) == ga.at.end(),
              "assignLyrics 的音头表不含倚音 tick 0（与 writers 同口径）");
        check(ga.charsPlaced == 4 && ga.charsSkipped() == 0,
              "挂上字数 4 == 谱面 4 字（口径一致不会分叉），实际: " +
                  std::to_string(ga.charsPlaced));

        // ---- 合法 MIDI 音高 0 也挂词（v1.141.0）----
        // 早期 HTML 渲染器拿 pitch 0 当休止符占位，留下 `n.pitch != 0`
        // 这道门槛。现在休止符是 restColumns() 单独成列，pitch 0 就是 C-1；
        // 命令行与 MusicXML 都认它，HTML 也必须认。
        MidiData z;
        z.division = 480;
        z.timeSig.valid = true;
        z.tempoChanges = {{0, 120.0}};
        z.trackNames[0] = "Vocal";
        NoteEvent zn;
        zn.track = 0; zn.channel = 0; zn.velocity = 96;
        for (int i = 0; i < 4; i++) {
            zn.pitch = i;                       // 0/1/2/3：第 0 个是合法 C-1
            zn.startTicks = (long)i * 480;
            zn.durationTicks = 480;
            z.notes.push_back(zn);
        }
        std::vector<LyricLine> lz = {{0, "甲乙丙丁"}};
        const std::string hz = renderHtml(z, key, "t", &lz);
        const std::string xz = renderMusicXml(z, key, &lz);
        check(htmlWords(hz) == "甲乙丙丁",
              "四个合法音高 0~3 各挂一字（旧版 HTML 丢掉「甲」）：" + htmlWords(hz));
        check(xmlWords(xz) == "甲乙丙丁", "MusicXML 同样四个字：" + xmlWords(xz));
        check(occurrences(hz, "<span class='lyric'></span>") == 0,
              "HTML 没有空词位，pitch 0 那列不再被吞");
        check(xz.find("<pitch><step>C</step><octave>0</octave></pitch>") !=
              std::string::npos && occurrences(xz, "<note>") == 4,
              "pitch 0 在 MusicXML 里折成 C0（合法八度），四个音一个不少");
        // 真曲子的 --transpose -60 会把 C4 降到 pitch 0，走的是同一条出口。
        MidiData tz = z;
        for (auto& n : tz.notes) n.pitch += 60;
        transposeData(tz, -60);
        const std::string htz = renderHtml(tz, key, "t", &lz);
        const std::string xtz = renderMusicXml(tz, key, &lz);
        check(htmlWords(htz) == "甲乙丙丁" && xmlWords(xtz) == "甲乙丙丁",
              "--transpose -60 降到 pitch 0 后两端仍各挂四字");
    }

    // ---- v1.144.0 HTML 倚音前面的空拍要补成休止列 ----
    {
        std::cout << "\n测试 HTML 倚音前的休止列\n";
        SmfTrack cond, mel;
        cond.at(0, ev({0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20}));   // 120BPM
        cond.at(0, ev({0xFF, 0x58, 0x04, 4, 2, 24, 8}));        // 4/4
        cond.at(0, ev({0xFF, 0x59, 0x02, 0, 0}));               // C 大调
        // 弱起小节：0~460 是空拍，460 处一颗 14 tick 的倚音，480 起主音。
        // 倚音本身不占列，但前面那 460 tick 必须补成休止，否则整个小节少一拍。
        mel.at(460, ev({0x90, 59, 90}));
        mel.at(474, ev({0x80, 59, 64}));
        mel.at(480, ev({0x90, 60, 90}));
        mel.at(960, ev({0x80, 60, 64}));
        mel.at(960, ev({0x90, 62, 90}));
        mel.at(1440, ev({0x80, 62, 64}));

        auto bytes = buildSmf(2, 480, {cond, mel});
        MidiData d;
        check(loadMidiFromMemory(bytes.data(), bytes.size(), d),
              "解析带倚音的弱起文件");
        const std::string h = renderHtml(d, estimateKey(d), "t");

        const size_t grace = h.find("class='grace'");
        const size_t rest = h.find("<span class='num'>0</span>");
        check(grace != std::string::npos, "倚音仍以小字上标呈现");
        check(rest != std::string::npos, "倚音前的空拍补成了 0 列");
        check(rest < grace, "0 列排在倚音之前（旧版整段没有这两列的前半）");

        // 倚音之前只有「0」这一列：补多了会把主音挤到下一拍
        int before = 0;
        for (size_t i = 0; (i = h.find("<span class='note ", i)) != std::string::npos &&
                            i < grace;
             i += 5)
            before++;
        check(before == 1,
              "倚音前面只有一列休止，实际: " + std::to_string(before));

        // 整份谱一共三列：0、主音、第二个音。补过头会多出列来。
        int totalCols = 0;
        for (size_t i = 0; (i = h.find("<span class='note ", i)) != std::string::npos;
             i += 5)
            totalCols++;
        check(totalCols == 3,
              "整份谱三列，没有补出多余的休止列，实际: " +
                  std::to_string(totalCols));
    }
    // ---- v1.145.0 --no-dynamics 不许抹掉 MusicXML 的速度 ----
    // 速度记号原先整块长在 emitDirections 里，而那个 lambda 的第一句是
    // `if (!expr.enabled()) return;`。于是关掉表情连速度轨一起没了：谱头印着
    // ♩=120，中途的 90 / 60 与 rit. 全被抹掉，MuseScore 一律按 120 播到底。
    {
        auto countOf = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        const KeyEstimate key{0, true};

        // 1) 两处阶跃变速 + 三档力度
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.tempoChanges = {{0, 120.0}, {1920, 90.0}, {3840, 60.0}};
        d.trackNames[0] = "Piano";
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;
        n.durationTicks = 480; n.startSeconds = 0; n.durationSeconds = 0.5;
        for (int i = 0; i < 16; i++) {
            n.pitch = 60 + (i % 4);
            n.startTicks = i * 480;
            d.notes.push_back(n);
        }
        d.dynamics = {{0, 20, 0}, {1920, 100, 0}, {3840, 60, 0}};

        const std::string on = renderMusicXml(d, key);
        MidiData off = d;
        off.useDynamics = false;
        const std::string no = renderMusicXml(off, key);

        check(countOf(on, "<sound tempo=") == 3,
              "开启表情时谱头 + 两处变速共 3 条 <sound tempo>，实际: " +
                  std::to_string(countOf(on, "<sound tempo=")));
        check(countOf(no, "<sound tempo=") == countOf(on, "<sound tempo="),
              "--no-dynamics 后速度一条不少（旧版只剩谱头 1 条），实际: " +
                  std::to_string(countOf(no, "<sound tempo=")));
        check(countOf(no, "<metronome>") == 3,
              "三条 <metronome> 都还在，实际: " +
                  std::to_string(countOf(no, "<metronome>")));
        check(no.find("<per-minute>90</per-minute>") != std::string::npos &&
                  no.find("<per-minute>60</per-minute>") != std::string::npos,
              "中途变速 90 / 60 仍在（旧版连它们一起被抹掉）");
        check(countOf(on, "<dynamics>") > 0 && countOf(no, "<dynamics>") == 0,
              "力度记号照旧被 --no-dynamics 关掉（本轮只放行速度）");

        // 2) 渐慢：rit. 的 <words> 与落定处的终点速度也是速度，不是表情
        MidiData r;
        r.division = 480;
        r.timeSig = TimeSignature{4, 2, true};
        r.trackNames[0] = "Piano";
        r.tempoChanges.push_back({0, 120.0});
        for (int k = 0; k <= 12; k++)
            r.tempoChanges.push_back({1920 + k * 240,
                                      120.0 - 60.0 * (double)k / 12.0});
        for (int i = 0; i < 24; i++) {
            n.pitch = 60 + (i % 5);
            n.startTicks = i * 240;
            r.notes.push_back(n);
        }
        MidiData roff = r;
        roff.useDynamics = false;
        const std::string rx = renderMusicXml(r, key);
        const std::string rn = renderMusicXml(roff, key);
        check(countOf(rn, "<sound tempo=") == countOf(rx, "<sound tempo="),
              "渐慢的每一条 <sound tempo> 都保留（含落定处的终点速度），实际: " +
                  std::to_string(countOf(rn, "<sound tempo=")) + " vs " +
                  std::to_string(countOf(rx, "<sound tempo=")));
        check(rn.find("<words>rit.</words>") != std::string::npos,
              "渐慢的 rit. 文字记号仍在（它是速度，不在 --no-dynamics 的范围内）");
    }

    // ---- v1.146.0 MusicXML 的短轨尾节必须补齐（各 part 等长） ----
    // score-partwise 是一张矩形谱：各 <part> 的 <measure> 按「在自己 part 里的
    // 第几个」对齐，小节数必须相同。渲染循环按片段推进，某条轨提前没音了它的
    // part 就停在那儿——sample.mid 的 Pad 只有 3 小节，Vocal / Piano 有 4 个，
    // 导入后那条谱表末尾凭空少一节。前导 / 中间空小节本来就有补齐，尾节漏了。
    {
        auto countOf = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) {
                n++; pos += sub.size();
            }
            return n;
        };
        auto partBody = [](const std::string& xml, int idx) -> std::string {
            const std::string open = "<part id=\"P" + std::to_string(idx) + "\">";
            size_t a = xml.find(open);
            if (a == std::string::npos) return std::string();
            size_t b = xml.find("</part>", a);
            return b == std::string::npos ? std::string() : xml.substr(a, b - a);
        };
        const KeyEstimate key{0, true};

        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.trackNames[0] = "Piano";
        d.trackNames[1] = "Flute";
        NoteEvent n;
        n.channel = 0;
        n.velocity = 96;
        n.durationTicks = 480;
        n.startSeconds = 0;
        n.durationSeconds = 0.5;
        // 轨 0：四小节都有音（全曲 4 小节）
        for (int i = 0; i < 16; i++) {
            n.track = 0; n.pitch = 60 + (i % 5); n.startTicks = i * 480;
            d.notes.push_back(n);
        }
        // 轨 1：只有第一小节有音，后面三小节是静音
        for (int i = 0; i < 4; i++) {
            n.track = 1; n.pitch = 72 + (i % 3); n.startTicks = i * 480;
            d.notes.push_back(n);
        }

        const std::string xml = renderMusicXml(d, key);
        const std::string p1 = partBody(xml, 1);
        const std::string p2 = partBody(xml, 2);
        check(countOf(xml, "<part id=") == 2, "两轨各一个 part");
        check(countOf(p1, "<measure number=") == 4,
              "长轨 4 小节，实际: " + std::to_string(countOf(p1, "<measure number=")));
        check(countOf(p2, "<measure number=") == 4,
              "短轨尾节补齐到 4 小节（旧版只有 1 小节），实际: " +
                  std::to_string(countOf(p2, "<measure number=")));
        check(countOf(p2, "<rest measure=\"yes\"/>") == 3,
              "短轨补出的三节都是整小节休止，实际: " +
                  std::to_string(countOf(p2, "<rest measure=\"yes\"/>")));

        // 单轨文件没有「别的 part 更长」这回事，不该凭空多出小节
        MidiData solo;
        solo.division = 480;
        solo.timeSig = TimeSignature{4, 2, true};
        solo.trackNames[0] = "Piano";
        for (const auto& e : d.notes)
            if (e.track == 0) solo.notes.push_back(e);
        const std::string sx = renderMusicXml(solo, key);
        check(countOf(sx, "<measure number=") == 4,
              "单轨不多补尾节，实际: " +
                  std::to_string(countOf(sx, "<measure number=")));
        check(countOf(sx, "<rest measure=\"yes\"/>") == 0,
              "单轨没有整小节休止（每节都有音）");
    }

    // ---- v1.147.0 内建自检：该报的必须报，不该报的绝不报 ----
    // --verify 的价值全在判据本身。下面每一条都手写一份畸形 MusicXML，确认
    // 它被抓到；最后再拿 renderMusicXml() 的真实输出确认零误报——否则
    // --verify 就成了一枚永远亮绿灯的装饰品。
    {
        auto measureXml = [](const std::string& num, const std::string& body,
                             bool implicit = false) {
            return "    <measure number=\"" + num + "\"" +
                   (implicit ? " implicit=\"yes\"" : "") + ">\n" + body +
                   "    </measure>\n";
        };
        auto attrBlock = []() {
            return "      <attributes><divisions>480</divisions>"
                   "<time><beats>4</beats><beat-type>4</beat-type></time>"
                   "</attributes>\n";
        };
        auto toneNote = [](int dur) {
            return "      <note><pitch><step>C</step><octave>4</octave></pitch>"
                   "<duration>" + std::to_string(dur) +
                   "</duration><voice>1</voice><type>quarter</type></note>\n";
        };
        auto wholeRest = []() {
            return "      <note><rest measure=\"yes\"/><duration>1920</duration>"
                   "<voice>1</voice><type>whole</type></note>\n";
        };
        auto plainRest = [](int dur) {
            return "      <note><rest/><duration>" + std::to_string(dur) +
                   "</duration><voice>1</voice><type>whole</type></note>\n";
        };
        // 4/4、division=480 的满小节：四个四分音符 = 1920 tick。
        auto fullBar = [&](const std::string& num, bool first) {
            std::string body = first ? attrBlock() : "";
            for (int i = 0; i < 4; i++) body += toneNote(480);
            return measureXml(num, body);
        };
        auto partXml = [](const std::string& id, const std::vector<std::string>& ms) {
            std::string s = "  <part id=\"" + id + "\">\n";
            for (const auto& m : ms) s += m;
            return s + "  </part>\n";
        };
        // 按 parts 里的 id 顺序拼 part-list，保证默认是合规的。
        auto doc = [&](const std::vector<std::string>& parts) {
            std::string s = "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
                            "<score-partwise version=\"3.1\">\n  <part-list>\n";
            for (const auto& p : parts) {
                const size_t a = p.find("id=\"") + 4;
                const size_t e = p.find('"', a);
                s += "    <score-part id=\"" + p.substr(a, e - a) +
                     "\"><part-name>x</part-name></score-part>\n";
            }
            s += "  </part-list>\n";
            for (const auto& p : parts) s += p;
            return s + "</score-partwise>\n";
        };
        auto hasIssue = [](const VerifyReport& r, const std::string& needle) {
            for (const auto& it : r.issues)
                if (it.what.find(needle) != std::string::npos) return true;
            return false;
        };
        // 只有一份 XML 时，文本谱 / HTML 传空串表示「没生成这一端」。
        auto auditXml = [](const std::string& xml) {
            return verifyOutputs(std::string(), std::string(), xml);
        };

        const std::string goodP1 = partXml("P1", {fullBar("1", true), fullBar("2", false)});
        const std::string goodP2 = partXml("P2", {fullBar("1", true), fullBar("2", false)});

        const VerifyReport ok = auditXml(doc({goodP1, goodP2}));
        check(ok.ok(), "等长、时值守恒的矩形谱应通过："
                       + (ok.ok() ? std::string() : ok.issues.front().what));
        check(ok.parts == 2 && ok.measures == 2,
              "自检统计 parts=2 / measures=2，实际: " + std::to_string(ok.parts) +
                  " / " + std::to_string(ok.measures));

        // 短轨：P2 只写了一小节
        const VerifyReport shortPart =
            auditXml(doc({goodP1, partXml("P2", {fullBar("1", true)})}));
        check(hasIssue(shortPart, "小节数与 P1 不同"),
              "短 track 的 part 小节数不等必须报错");

        // 小节号跳变
        const VerifyReport jump = auditXml(doc({partXml(
            "P1", {fullBar("1", true), fullBar("3", false)})}));
        check(hasIssue(jump, "小节号跳变 1 -> 3"), "小节号跳变必须报错");

        // 时值不守恒：3/4 小节的音符塞进 4/4 拍号
        const VerifyReport shortSum = auditXml(doc({partXml(
            "P1", {measureXml("1", attrBlock() + toneNote(480) + toneNote(480) +
                                     toneNote(480))})}));
        check(hasIssue(shortSum, "时值合计 1440 tick"),
              "小节时值不守恒必须报错");

        // 尾部写成普通休止（没有 measure="yes"）。v1.210.0 起判据扩到整条
        // 谱表：中间的空小节（长前奏、间奏、声部后来才进）与尾节是同一个
        // 导入问题，文案也从「尾节」改成「这一小节没有实音」。
        const VerifyReport plainTail = auditXml(doc({partXml(
            "P1", {fullBar("1", true), measureXml("2", plainRest(1920))})}));
        check(hasIssue(plainTail, "没有实音，却不是整小节休止"),
              "空小节缺 <rest measure=\"yes\"/> 必须报错");
        check(plainTail.emptyMeasures == 1,
              "核到 1 个无实音小节，实际 " +
                  std::to_string(plainTail.emptyMeasures));

        // 中间的空小节与尾节同一条判据（v1.210.0 之前只看尾部连续几节）
        const VerifyReport midPlain = auditXml(doc({partXml(
            "P1", {fullBar("1", true), measureXml("2", plainRest(1920)),
                   fullBar("3", true)})}));
        check(midPlain.issues.size() == 1 &&
              formatVerifyReport(midPlain, "").find("P1 第 2 小节") != std::string::npos,
              "夹在中间的空小节同样必须报错");

        // 尾节是整小节休止则合格
        const VerifyReport wholeTail = auditXml(doc({partXml(
            "P1", {fullBar("1", true), measureXml("2", wholeRest())})}));
        check(wholeTail.ok(), "尾节是整小节休止应通过");

        // part-list 声明了 P2，正文却没有
        {
            std::string xml = "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
                              "<score-partwise version=\"3.1\">\n  <part-list>\n"
                              "    <score-part id=\"P1\"/><score-part id=\"P2\"/>\n"
                              "  </part-list>\n" + goodP1 + "</score-partwise>\n";
            check(hasIssue(auditXml(xml), "正文却没有对应的 <part>"),
                  "part-list 声明但正文缺失的 part 必须报错");
        }
        // 正文有 P2，part-list 却没声明
        {
            std::string xml = "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
                              "<score-partwise version=\"3.1\">\n  <part-list>\n"
                              "    <score-part id=\"P1\"/>\n"
                              "  </part-list>\n" + goodP1 + goodP2 +
                              "</score-partwise>\n";
            check(hasIssue(auditXml(xml), "没有在 part-list 里声明"),
                  "正文有 part 但 part-list 没声明必须报错");
        }

        // 弱起小节本来就短：implicit="yes" 时不该被判成时值不守恒
        {
            std::string pickup = measureXml("0", attrBlock() + toneNote(480) +
                                                   toneNote(480), true);
            const VerifyReport r = auditXml(doc({partXml(
                "P1", {pickup, fullBar("1", false), fullBar("2", false)})}));
            check(r.ok(), "弱起 implicit 小节短于拍号不算错："
                          + (r.ok() ? std::string() : r.issues.front().what));
            check(r.implicitMeasures == 1, "弱起小节计数为 1，实际: " +
                                               std::to_string(r.implicitMeasures));
        }

        // 编码：三端任一出现 U+FFFD 都要报
        {
            const VerifyReport r = verifyOutputs(
                "共提取 1 个音符 \xEF\xBF\xBD", std::string(), std::string());
            check(hasIssue(r, "U+FFFD"), "文本谱里的 U+FFFD 必须报错");
        }

        // 报告文案：通过一行、失败逐条带 [FAIL]
        check(formatVerifyReport(ok, "x.mid").find("x.mid: 输出自检通过") == 0,
              "通过时报告以「<文件>: 输出自检通过」开头");
        check(formatVerifyReport(shortPart, "x.mid").find("[FAIL]") != std::string::npos,
              "失败时报告逐条列出 [FAIL]");

        // 真实输出零误报：两轨（其中一轨提前收尾）走一遍 renderMusicXml
        {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            d.trackNames[0] = "Piano";
            d.trackNames[1] = "Pad";
            NoteEvent n;
            n.channel = 0; n.velocity = 96; n.durationTicks = 480;
            for (int i = 0; i < 16; i++) {
                n.track = 0; n.pitch = 60 + (i % 5); n.startTicks = i * 480;
                d.notes.push_back(n);
            }
            for (int i = 0; i < 4; i++) {   // 只有第一小节有音
                n.track = 1; n.pitch = 72; n.startTicks = i * 480;
                d.notes.push_back(n);
            }
            const KeyEstimate k{0, true};
            const VerifyReport r =
                auditXml(renderMusicXml(d, k, nullptr));
            check(r.ok(), "真实导出的 XML 自检零问题："
                          + (r.ok() ? std::string() : r.issues.front().what));
            check(r.parts == 2 && r.measures == 4,
                  "真实导出 2 个 part × 4 小节，实际: " + std::to_string(r.parts) +
                      " × " + std::to_string(r.measures));
            // v1.210.0：结论句里的每个数都必须是真的核过。Pad 轨只写了第 1
            // 小节，后面 3 小节是补白——这三节才是「无实音小节」，而且真的
            // 核过；旧写法只数「尾部连续几节没实音」，两轨都提前收尾时才核
            // 得到东西。
            check(r.emptyMeasures == 3, "补白 3 小节被计入「核过的无实音小节」，实际 " +
                                            std::to_string(r.emptyMeasures));
            check(r.timeChecked == 8, "2 个 part × 4 小节全部核过时值，实际 " +
                                          std::to_string(r.timeChecked));
            check(r.lyricChecked == 0 && r.dirVoiceChecked == 0,
                  "这份谱没有歌词、方向记号也不带声部号");
            const std::string rep = formatVerifyReport(r, "x.mid");
            check(rep.find("无实音小节 3 个均为整小节休止") != std::string::npos,
                  "结论句报出核过几节空小节，实际: " + rep);
            check(rep.find("谱中无歌词") != std::string::npos,
                  "没有歌词就直说「谱中无歌词」，不冒充「写法合法」: " + rep);
            check(rep.find("无带声部号的方向记号") != std::string::npos,
                  "没有带声部号的方向记号时如实说，实际: " + rep);
            check(rep.find("2 条谱表逐节号对齐") != std::string::npos,
                  "两条谱表报「逐节号对齐」，实际: " + rep);
        }

        // v1.210.0：结论句的分支——「没有」必须说成没有，不能说成都合格。
        // 旧版的固定文案对 168 个 part 里的 159 个印「尾节均为整小节休止」，
        // 而那些 part 的末节全是实音，尾节判据一节都没核。
        {
            VerifyReport r0;
            r0.parts = 1; r0.measures = 2; r0.timeChecked = 2;
            r0.twoStaffParts = 1; r0.lyricChecked = 5; r0.dirVoiceChecked = 3;
            const std::string a = formatVerifyReport(r0, "");
            check(a.find("全谱无空小节") != std::string::npos,
                  "一节空小节都没有时说「全谱无空小节」: " + a);
            check(a.find("整小节休止") == std::string::npos,
                  "没有空小节时不许出现「整小节休止」的结论: " + a);
            check(a.find("单条谱表") != std::string::npos,
                  "单个 part 不说「逐节号对齐」: " + a);
            check(a.find("<lyric> 写法合法（5 处）") != std::string::npos,
                  "有歌词时报核过几处: " + a);
            check(a.find("方向记号的声部号有对应音符（3 处）") != std::string::npos,
                  "有方向记号时报核过几处: " + a);

            r0.timeChecked = 0;
            const std::string b = formatVerifyReport(r0, "");
            check(b.find("没有可核时值的小节，本次未核时值守恒") != std::string::npos,
                  "一节时值都没核时直说没核: " + b);
            check(b.find("小节时值守恒、") == std::string::npos,
                  "没核时不许把「时值守恒」当成结论印出来: " + b);

            r0.timeChecked = 2;
            r0.lyricChecked = 0;
            r0.dirVoiceChecked = 0;
            r0.twoStaffParts = 0;
            const std::string c = formatVerifyReport(r0, "");
            check(c.find("谱中无歌词") != std::string::npos &&
                  c.find("单行谱表（无跨谱表声部）") != std::string::npos &&
                  c.find("无带声部号的方向记号") != std::string::npos,
                  "三个「没有」分支都要如实说，实际: " + c);
        }
        // ⑤e v1.215.0：首小节号从来没被核过。下面的跳号循环从 k=1 起，
        // 只比**相邻两个号**，第一个号不在任何比较对里；报告却无条件印
        // 「小节号连续」。133 份素材里 49 份的每个谱表只有 1 节，一句话
        // 一对都没比过。同时 `number="0"` 的 implicit="yes" 也不是装饰——
        // 缺了它，导入器会把弱起当成正式的第 0 小节印出来。
        {
            const std::string oneBarOk = doc({partXml("P1", {fullBar("1", true)})});
            const VerifyReport r1 = auditXml(oneBarOk);
            const std::string rep1 = formatVerifyReport(r1, "one.mid");
            check(r1.ok() && r1.xmlBarPairs == 0 && r1.xmlFirstBars == 1,
                  "单小节谱表：0 对可比、首节号核过 1 次，实际对数 " +
                      std::to_string(r1.xmlBarPairs) + " / 首节 " +
                      std::to_string(r1.xmlFirstBars));
            check(rep1.find("小节号连续") == std::string::npos,
                  "一对都没比过时不许宣称「小节号连续」，实际: " + rep1);
            check(rep1.find("没有相邻两节可比") != std::string::npos,
                  "一对都没比过时要明说没有相邻两节，实际: " + rep1);

            const std::string twoBar = doc({partXml("P1", {fullBar("1", true),
                                                          fullBar("2", false)})});
            const VerifyReport r2 = auditXml(twoBar);
            check(r2.ok() && r2.xmlBarPairs == 1 && r2.xmlFirstBars == 1,
                  "两小节谱表只比 1 对，实际 " + std::to_string(r2.xmlBarPairs));
            check(formatVerifyReport(r2, "two.mid").find("小节号连续") !=
                      std::string::npos,
                  "真比过一对时照常报「小节号连续」");

            // 首节号 = 7：旧版一句话都不说（ok=1），新版必须报。
            const std::string badFirst = doc({partXml("P1", {fullBar("7", true)})});
            const VerifyReport r3 = auditXml(badFirst);
            check(!r3.ok() && hasIssue(r3, "只能是 1"),
                  "首小节号是 7 时必须报问题（旧版这里 ok=1）");

            // number="0" 不带 implicit：弱起标志丢了。
            const std::string noImplicit =
                doc({partXml("P1", {measureXml("0", attrBlock() + toneNote(1920)),
                                    fullBar("1", false)})});
            const VerifyReport r4 = auditXml(noImplicit);
            check(!r4.ok() && hasIssue(r4, "implicit"),
                  "小节号 0 缺 implicit 时必须报问题");

            // number="0" 带 implicit：弱起的正确写法，绝不误报。
            const std::string withImplicit =
                doc({partXml("P1", {measureXml("0", attrBlock() + toneNote(1920), true),
                                    fullBar("1", false)})});
            const VerifyReport r5 = auditXml(withImplicit);
            check(r5.ok() && r5.implicitMeasures == 1 && r5.xmlBarPairs == 1,
                  "弱起小节（0 + implicit）不误报，且 0->1 记 1 对");

            // HTML 侧的对数：首节号按设计不印，所以 N 节只有 N-1 个号、
            // N-2 对。两小节（只印「2」）→ 0 对；三小节（印 2、3）→ 1 对。
            // 这个差不是缺陷，但报告里必须如实——XML 说 1 对时 HTML 可能 0 对。
            const std::string html2 =
                "<div class='track'><div class='staff'>"
                "<span class='measure'><span class='barno'>2</span></span>"
                "</div></div>";
            const VerifyReport rh2 = verifyOutputs("", html2, "");
            check(rh2.ok() && rh2.htmlBarnos == 1 && rh2.htmlBarPairs == 0,
                  "HTML 两小节只有首节号，0 对可比，实际 " +
                      std::to_string(rh2.htmlBarPairs));
            const std::string repH2 = formatVerifyReport(rh2, "h2.mid");
            check(repH2.find("没有相邻对可比") != std::string::npos &&
                      repH2.find("小节号连续") == std::string::npos,
                  "HTML 只有首节号时不许说「连续」，实际: " + repH2);
            const std::string html3 =
                "<div class='track'><div class='staff'>"
                "<span class='measure'><span class='barno'>2</span></span>"
                "<span class='measure'><span class='barno'>3</span></span>"
                "</div></div>";
            check(verifyOutputs("", html3, "").htmlBarPairs == 1,
                  "HTML 三小节有 1 对可比");

            // ---- v1.226.0：结论句不许用固定文案代替实测量 ----
            // xmlFirstBars / xmlBarUnreadable / xmlPartAlign 三个数此前
            // 要么只有单测读、要么压根不存在，报告说「每个谱表只有 1 节、
            // 首节号已核」「N 条谱表逐节号对齐」是全凭分支的固定文案。
            {
                // 零小节：一个节号都没有，旧报告却说「只有 1 节、已核」，
                // 与同一行开头的「× 0 小节」互相打脸。
                const VerifyReport rz = auditXml(doc({partXml("P1", {})}));
                const std::string repz = formatVerifyReport(rz, "zero.mid");
                check(rz.ok() && rz.parts == 1 && rz.measures == 0 &&
                          rz.xmlFirstBars == 0,
                      "零小节谱表真核过 0 个首节号，实际 " +
                          std::to_string(rz.xmlFirstBars));
                check(repz.find("每个谱表只有 1 节") == std::string::npos &&
                          repz.find("首节号已核") == std::string::npos &&
                          repz.find("本次均未核") != std::string::npos,
                      "零小节不许说「只有 1 节、首节号已核」，实际: " + repz);
                check(repz.find("没有小节，本次未核空小节") != std::string::npos,
                      "零小节时空小节判据也要说未核，实际: " + repz);

                // 两小节、第二节号是合规的 xs:string "R2"：旧版静默
                // continue 后说「每个谱表只有 1 节」——把 2 节说成 1 节。
                const VerifyReport rs = auditXml(doc({partXml(
                    "P1", {fullBar("1", true), fullBar("R2", false)})}));
                const std::string reps = formatVerifyReport(rs, "sym.mid");
                check(rs.ok() && rs.measures == 2 && rs.xmlFirstBars == 1 &&
                          rs.xmlBarPairs == 0 && rs.xmlBarUnreadable == 1,
                      "读不出的节号记 1 对未核，实际 " +
                          std::to_string(rs.xmlBarUnreadable));
                check(reps.find("每个谱表只有 1 节") == std::string::npos &&
                          reps.find("1 对相邻节号读不出、本次未核") !=
                              std::string::npos,
                      "读不出的节号不许说成只有一节，实际: " + reps);

                // 单小节 / 两小节的正常报告也要报首节号实测量，而不是
                // 一句无宾语的「首节号已核」。
                check(rep1.find("1 个 part 首节号已核") != std::string::npos &&
                          formatVerifyReport(r2, "two.mid").find(
                              "1 个 part 首节号已核") != std::string::npos,
                      "有首节号时报出核过几个 part");

                // 多 part 的「逐节号对齐」同样要比较对：2 part × 2 节
                // 真比 2 处；全是零小节时一处都没比，不许说对齐。
                const std::string twoParts = doc({
                    partXml("P1", {fullBar("1", true), fullBar("2", false)}),
                    partXml("P2", {fullBar("1", true), fullBar("2", false)})});
                const VerifyReport ra = auditXml(twoParts);
                check(ra.ok() && ra.xmlPartAlign == 2,
                      "两条各两小节的谱表比过 2 处同位置号，实际 " +
                          std::to_string(ra.xmlPartAlign));
                check(formatVerifyReport(ra, "align.mid").find(
                          "核过 2 处同位置号") != std::string::npos,
                      "逐节号对齐报出核过几处");

                const VerifyReport rp = auditXml(doc({partXml("P1", {}),
                                                      partXml("P2", {})}));
                const std::string repp = formatVerifyReport(rp, "zero2.mid");
                check(rp.ok() && rp.xmlPartAlign == 0,
                      "两条零小节谱表比过 0 处，实际 " +
                          std::to_string(rp.xmlPartAlign));
                check(repp.find("但没有可比对的同位置小节号") !=
                          std::string::npos,
                      "没有比较对时不许说「逐节号对齐」，实际: " + repp);
            }

            // ---- v1.227.0：空串是「跳过这一端」，不是「这一端通过」 ----
            // verifyOutputs 的接口约定：空串表示本次没生成这一端。旧报告
            // 对三端全空照样印「输出自检通过：0 个 part × 0 小节，单条谱表…
            // 全谱无空小节」，一串没有对象的结论句（#30 / #35）。
            {
                const VerifyReport rz = verifyOutputs("", "", "");
                const std::string repz = formatVerifyReport(rz, "none.mid");
                check(rz.ok() && repz.find("未做自检（不是自检通过）") !=
                                     std::string::npos &&
                          repz.find("输出自检通过") == std::string::npos &&
                          repz.find("单条谱表") == std::string::npos &&
                          repz.find("无空小节") == std::string::npos,
                      "三端全空不许说通过，也不许带无对象的结论句，实际: " +
                          repz);
                check(formatVerifyReport(verifyOutputs("1=C 4/4\n1 - - - |",
                                                       "", ""),
                                         "text.mid").find("未做自检") !=
                          std::string::npos,
                      "只有文本谱时 HTML / XML 都没生成，同样说未做自检");

                // 只有 HTML：这一段要照常报核过的节号，但 XML 那几句
                // 「无歌词 / 单行谱表 / 全谱无空小节」一句都不许出现。
                const std::string html2 =
                    "<div class='track'><div class='staff'>"
                    "<span class='measure'><span class='barno'>2</span></span>"
                    "</div></div>";
                const VerifyReport rh = verifyOutputs("", html2, "");
                const std::string reph = formatVerifyReport(rh, "html.mid");
                check(rh.ok() && rh.htmlChecked &&
                          reph.find("输出自检通过（本次未生成 MusicXML，"
                                    "未核其结构）") != std::string::npos &&
                          reph.find("HTML 谱面只有首节号") != std::string::npos,
                      "只有 HTML 时如实说 XML 未生成、HTML 照报实测量，实际: " +
                          reph);
                check(reph.find("谱中无歌词") == std::string::npos &&
                          reph.find("单行谱表") == std::string::npos &&
                          reph.find("无空小节") == std::string::npos &&
                          reph.find("未核谱表对齐") != std::string::npos,
                      "没生成 XML 时不许出现无对象的 XML 结论句，实际: " +
                          reph);

                // 有 XML 时口径不变：传统的通过行仍带 part × 小节。
                const VerifyReport rx = auditXml(doc({goodP1}));
                check(formatVerifyReport(rx, "xml.mid").find(
                          "xml.mid: 输出自检通过：1 个 part ×") == 0,
                      "只生成 XML 时通过行不变");
            }

            // 真实输出上的恒等式：对数 == sum(每个 part 的小节数 - 1)，
            // 首节号核过的次数 == part 数。这条把「实测量」本身钉住——
            // 上面的措辞分支全靠这两个数说话。
            MidiData mv;
            mv.division = 480;
            mv.timeSig = TimeSignature{4, 2, true};
            for (int i = 0; i < 4; ++i) {
                NoteEvent nv;
                nv.startTicks = i * 1920;
                nv.durationTicks = 1920;
                nv.pitch = 60 + i;
                nv.track = 0;
                mv.notes.push_back(nv);
            }
            const VerifyReport real = verifyOutputs(
                "", "",
                renderMusicXml(mv, estimateKey(mv)));
            check(real.ok() && real.xmlBarPairs > 0 &&
                      real.xmlFirstBars == real.parts &&
                      real.xmlBarPairs == real.parts * (real.measures - 1),
                  "真实输出的首节号次数与对数自洽，实际 " +
                      std::to_string(real.parts) + " part / " +
                      std::to_string(real.measures) + " 小节 / " +
                      std::to_string(real.xmlFirstBars) + " 节 / " +
                      std::to_string(real.xmlBarPairs) + " 对");

            // ---- v1.216.0 ----
            // ① <octave> 的类型是 xs:integer，词法 `(\+|-)?[0-9]+`、whiteSpace
            //    collapse，所以 +4 / " 4 " / 04 / -0 四者官方 XSD 都判合法
            //    （.probe/v1216 用 lxml + musicxml.xsd 实测）。旧版逐字符判
            //    '0'..'9'，把前两个报成「XSD 会拒收整份文件」。
            {
                const std::string x = renderMusicXml(mv, estimateKey(mv));
                const std::string four = "<octave>4</octave>";
                const size_t at = x.find(four);
                check(at != std::string::npos,
                      "基准 XML 里应当有 <octave>4</octave>");
                auto swapped = [&](const char* to) {
                    std::string t = x;
                    if (at != std::string::npos) t.replace(at, four.size(), to);
                    return t;
                };
                const char* kGood[] = {"<octave>+4</octave>", "<octave> 4 </octave>",
                                       "<octave>04</octave>", "<octave>-0</octave>",
                                       "<octave>\t4\r\n</octave>"};
                for (const char* g : kGood) {
                    const VerifyReport rg = verifyOutputs("", "", swapped(g));
                    check(rg.ok(), std::string("XSD 合法的 <octave> 写法不许误报：") + g +
                                       (rg.issues.empty() ? std::string()
                                                          : (" -> " + rg.issues.front().what)));
                }
                const char* kBad[] = {"<octave>10</octave>", "<octave>4.0</octave>",
                                      "<octave></octave>", "<octave>+</octave>",
                                      "<octave>-1</octave>", "<octave>1e1</octave>"};
                for (const char* b : kBad) {
                    check(!verifyOutputs("", "", swapped(b)).ok(),
                          std::string("越界或非整数的 <octave> 必须报：") + b);
                }
                // 真核过几个就说几个：这个数就是「在 0~9 内」那句话的依据。
                const VerifyReport rc0 = verifyOutputs("", "", x);
                int expect = 0;
                for (size_t p = 0; (p = x.find("<octave>", p)) != std::string::npos;
                     p += 8)
                    ++expect;
                check(rc0.ok() && rc0.octaveChecked == expect && expect > 0,
                      "核过的 <octave> 个数与出现次数一致，实际 " +
                          std::to_string(rc0.octaveChecked) + " / 应为 " +
                          std::to_string(expect));
                // 每颗音都带 <voice>，跨谱表判据才真有对象可核。
                check(rc0.voiceStaffChecked == 4,
                      "4 个音都核过跨谱表判据，实际 " +
                          std::to_string(rc0.voiceStaffChecked));
            }

            // ② 全休止 + 声明两行谱：一个 <octave> 都没有、一个带 <voice>
            //    的音符也没有。这两句必须改口说「未核」，不许印「在 0~9 内」
            //    与「同一 <voice> 不跨两行谱」——那正是 v1.210.0 定的口径：
            //    前提（声明了两行谱）不等于实测量（真核过几个音符）。
            {
                const std::string restXml =
                    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
                    "<score-partwise version=\"3.1\">\n  <part-list>\n"
                    "    <score-part id=\"P1\"><part-name>x</part-name></score-part>\n"
                    "  </part-list>\n  <part id=\"P1\">\n"
                    "    <measure number=\"1\"><attributes><divisions>4</divisions>"
                    "<time><beats>4</beats><beat-type>4</beat-type></time>"
                    "<staves>2</staves></attributes>\n"
                    "      <note><rest measure=\"yes\"/><duration>16</duration></note>\n"
                    "    </measure>\n"
                    "    <measure number=\"2\">\n"
                    "      <note><rest measure=\"yes\"/><duration>16</duration></note>\n"
                    "    </measure>\n"
                    "  </part>\n</score-partwise>\n";
                const VerifyReport rr = verifyOutputs("", "", restXml);
                const std::string rep = formatVerifyReport(rr, "rest.mid");
                check(rr.ok() && rr.octaveChecked == 0 && rr.voiceStaffChecked == 0,
                      "全休止谱的两个实测量都该是 0，实际 octave=" +
                          std::to_string(rr.octaveChecked) + " voice=" +
                          std::to_string(rr.voiceStaffChecked));
                check(rep.find("在 0~9 内") == std::string::npos &&
                          rep.find("本次未核音高范围") != std::string::npos,
                      "一个 <octave> 都没核过时不许说「在 0~9 内」：" + rep);
                check(rep.find("同一 <voice> 不跨两行谱") == std::string::npos &&
                          rep.find("跨谱表判据本次未核") != std::string::npos,
                      "没有带声部号的音符时不许说「不跨两行谱」：" + rep);
                // 反向：同一份谱补上一颗带 voice 的音，两句都要恢复成「核过」。
                std::string withNote = restXml;
                const size_t rp = withNote.find("<note><rest measure=\"yes\"/>"
                                                "<duration>16</duration></note>");
                if (rp != std::string::npos)
                    withNote.replace(rp, 62,
                                     "<note><pitch><step>C</step><octave>4</octave>"
                                     "</pitch><duration>16</duration><voice>1</voice>"
                                     "<staff>1</staff></note>");
                const VerifyReport rn = verifyOutputs("", "", withNote);
                const std::string repn = formatVerifyReport(rn, "one.mid");
                check(rn.ok() && rn.octaveChecked == 1 && rn.voiceStaffChecked == 1 &&
                          repn.find("<octave> 1 处在 0~9 内") != std::string::npos &&
                          repn.find("核过 1 个带声部号的音符") != std::string::npos,
                      "补上一颗音后两句都要说核过 1 处：" + repn);
            }

            // ---- v1.217.0 ----
            // tagLong() 服务的元素在 schema 里类型各不相同，词法都比「一串数字」
            // 宽：<duration>/<divisions> 是 positive-divisions -> xs:decimal
            // （两端空白 + 可选正负号 + 可选小数），<staff> 是 xs:positiveInteger，
            // <voice>/<beats>/<beat-type> 是 xs:string（beats 允许 "4+3"）。
            // 旧实现见到 '+'、空白或 '.' 就 break，把合规文件读成「没有这个值」。
            {
                // 一小节：拍号 writing 可指定，notes 颗音共用一个 duration 写法。
                auto barXml = [](const char* beats, int notes, const char* durText,
                                 const char* voice, const char* staff) {
                    std::string s =
                        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
                        "<score-partwise version=\"3.1\">\n  <part-list>\n"
                        "    <score-part id=\"P1\"><part-name>x</part-name></score-part>\n"
                        "  </part-list>\n  <part id=\"P1\">\n    <measure number=\"1\">\n"
                        "      <attributes><divisions>480</divisions><time><beats>";
                    s += beats;
                    s += "</beats><beat-type>4</beat-type></time><staves>2</staves>"
                         "</attributes>\n";
                    for (int i = 0; i < notes; ++i) {
                        s += "      <note><pitch><step>C</step><octave>4</octave></pitch>"
                             "<duration>";
                        s += durText;
                        s += "</duration><voice>";
                        s += voice;
                        s += "</voice><staff>";
                        s += staff;
                        s += "</staff></note>\n";
                    }
                    s += "    </measure>\n  </part>\n</score-partwise>\n";
                    return s;
                };

                // ① 四种 XSD 合法的 duration 写法都必须读成 480，而不是 0。
                //    "480.5" 是另一类：读得出、但整 tick 记不下，见 ②。
                const char* kDurations[] = {"+480", " 480 ", "\t480\r\n", "480.0"};
                for (const char* dt : kDurations) {
                    const VerifyReport rd = verifyOutputs(
                        "", "", barXml("4", 4, dt, "1", "1"));
                    check(rd.ok() && rd.timeChecked == 1 && rd.issues.empty(),
                          std::string("XSD 合法的 <duration> 写法不许误报：") + dt +
                              "，timeChecked=" + std::to_string(rd.timeChecked) +
                              (rd.issues.empty() ? std::string()
                                                 : (" -> " + rd.issues.front().what)));
                }

                // ② 非零小数：合规、但半 tick 记不进游标。不许截断后照样「守恒」
                //    （旧版 480.5 读成 480，用错数据得出「正确」结论），也不许报错。
                {
                    const VerifyReport rf = verifyOutputs(
                        "", "", barXml("4", 4, "480.5", "1", "1"));
                    const std::string repf = formatVerifyReport(rf, "frac.mid");
                    check(rf.ok() && rf.timeChecked == 0 && rf.fracMeasures == 1,
                          "小数时值既不算核过也不报错，实际 timeChecked=" +
                              std::to_string(rf.timeChecked) + " frac=" +
                              std::to_string(rf.fracMeasures));
                    check(repf.find("含非零小数时值") != std::string::npos,
                          "含小数时值的小节要如实说没核：" + repf);
                }

                // ②b <divisions> 也是 xs:decimal：.0 照常核；非零小数截成整数
                //     会把整小节的 tick 基准歪掉，与 <duration> 同口径记未核。
                {
                    const std::string tag = "<divisions>480</divisions>";
                    auto withDiv = [&](const char* rep) {
                        std::string s = barXml("4", 4, "480", "1", "1");
                        const size_t at = s.find(tag);
                        if (at != std::string::npos)
                            s.replace(at, tag.size(), rep);
                        return s;
                    };
                    const VerifyReport rd0 =
                        verifyOutputs("", "", withDiv("<divisions>480.0</divisions>"));
                    check(rd0.ok() && rd0.timeChecked == 1 && rd0.fracMeasures == 0,
                          "<divisions> 的 .0 写法应照常核，实际 timeChecked=" +
                              std::to_string(rd0.timeChecked));
                    const VerifyReport rd5 =
                        verifyOutputs("", "", withDiv("<divisions>480.5</divisions>"));
                    check(rd5.ok() && rd5.timeChecked == 0 && rd5.fracMeasures == 1,
                          "小数 divisions 应记未核，实际 frac=" +
                              std::to_string(rd5.fracMeasures));
                }

                // ③ beats 两端空白 / 复合拍号求和。
                const char* kBeats[] = {" 4 ", "\t4\n", "+4", "2+2"};
                for (const char* bt : kBeats) {
                    const VerifyReport rb = verifyOutputs(
                        "", "", barXml(bt, 4, "480", "1", "1"));
                    check(rb.ok() && rb.timeChecked == 1,
                          std::string("XSD 合法的 <beats> 写法要读成 4 拍：") + bt +
                              "，timeChecked=" + std::to_string(rb.timeChecked));
                }

                // ④ 复合拍号的正负两个方向：7 拍写 4+3 必须过；4 拍写 4+3 必须报。
                {
                    const VerifyReport r7 = verifyOutputs(
                        "", "", barXml("4+3", 7, "480", "1", "1"));
                    check(r7.ok() && r7.timeChecked == 1,
                          "7 颗四分音符 + 拍号 4+3 应判守恒（旧版读成 4/4 误报）");
                    const VerifyReport r4 = verifyOutputs(
                        "", "", barXml("4+3", 4, "480", "1", "1"));
                    check(!r4.ok() && !r4.issues.empty() &&
                              r4.issues.front().what.find("拍号 7/4 要求 3360") !=
                                  std::string::npos,
                          "4 拍内容配 4+3 的拍号必须报差 1440（旧版读成 4 拍放过）");
                }

                // ⑤ 读不出来的拍号就弃权，不许拿「读到的部分」当结论。
                {
                    const VerifyReport rq = verifyOutputs(
                        "", "", barXml("4+", 4, "480", "1", "1"));
                    check(rq.ok() && rq.timeChecked == 0,
                          "尾部空段的拍号读不出来时应弃权（timeChecked=0），实际 " +
                              std::to_string(rq.timeChecked));
                }

                // ⑥ 坏掉的 <duration> 说「读不出来」，不许当 0 再说「时值少了一截」。
                {
                    const VerifyReport rb = verifyOutputs(
                        "", "", barXml("4", 4, "19x20", "1", "1"));
                    check(!rb.ok() && !rb.issues.empty() &&
                              rb.issues.front().what.find("读不出可用的数字") !=
                                  std::string::npos,
                          "坏掉的 <duration> 要报「读不出可用的数字」");
                    check(rb.issues.empty() ||
                              rb.issues.front().what.find("时值合计") == std::string::npos,
                          "坏值不许被当 0 报成「时值合计」");
                }

                // ⑦ 带正号的声部号/谱表号必须照样进跨谱表判据：旧版 voice=+1
                //    读成 -1，整条谱的 <voice> 全被丢弃，报告却说「没有带
                //    <voice> 的音符」；staff=+2 读成 -1 会退回 1，真冲突照不出来。
                {
                    const VerifyReport rv = verifyOutputs(
                        "", "", barXml("4", 2, "960", "+1", "+1"));
                    check(rv.ok() && rv.voiceStaffChecked == 2,
                          "带正号的 <voice> 仍要计入核过数，实际 " +
                              std::to_string(rv.voiceStaffChecked));
                    // 同一 voice 落在 +1 与 +2 两行谱：必须报跨谱表冲突。
                    std::string clash = barXml("4", 2, "960", "+1", "+1");
                    const std::string one = "<staff>+1</staff>";
                    const size_t last = clash.rfind(one);
                    check(last != std::string::npos, "构造跨谱表用例失败");
                    if (last != std::string::npos)
                        clash.replace(last, one.size(), "<staff>+2</staff>");
                    const VerifyReport rc2 = verifyOutputs("", "", clash);
                    check(!rc2.ok() && !rc2.issues.empty() &&
                              rc2.issues.front().what.find("voice") != std::string::npos,
                          "voice=+1 出现在 +2 行谱上要报跨谱表冲突（旧版读成 1 放过）");
                }
            }
        }

    }

    // ---- v1.148.0 文本谱拍数守恒（判据的基准是 BarGrid，不是页眉文字） ----
    //
    // 这里手写文本谱而不是走 formatJianpu()：要确认判据「该报的报、不该报的
    // 绝不报」，就必须能造出少一拍、多一拍、认不出的 token 这些畸形输入。
    {
        auto makeSong = [](int bars, const TimeSignature& sig) {
            MidiData d;
            d.division = 480;
            d.timeSig = sig;
            d.pickupTicks = 0;          // 关掉自动弱起判定，网格才是确定的
            d.trackNames[0] = "Vocal";
            NoteEvent n;
            n.channel = 0; n.velocity = 96;
            const long barLen = (long)std::llround(sig.barLengthTicks(480));
            const long unit = barLen / 4;
            for (int b = 0; b < bars; b++)
                for (int k = 0; k < 4; k++) {
                    n.track = 0; n.pitch = 60; n.durationTicks = unit;
                    n.startTicks = (long)b * barLen + (long)k * unit;
                    d.notes.push_back(n);
                }
            return d;
        };
        auto score = [](const std::string& count,
                        const std::vector<std::string>& bars) {
            std::string s = "[Vocal] (" + count + " 音符)\n";
            for (const auto& b : bars) s += b + "  |\n";
            return s;
        };
        const TimeSignature fourFour{4, 2, true};

        // 通过：两小节 4/4，末小节按惯例不判
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("8", {"1 2 3 4", "1 2 3 4"}), d, false);
            check(r.ok(), "文本谱 2 小节全满 -> 通过");
            check(r.bars == 1 && r.skipped == 1,
                  "末小节按设计不判：核对 " + std::to_string(r.bars) + " / 跳过 "
                      + std::to_string(r.skipped));
        }
        // 非末小节少一拍：必须抓到，并且报出印出几拍 / 应该几拍
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("8", {"1 2 3", "1 2 3 4"}), d, false);
            check(!r.ok() && r.issues.size() == 1, "第 1 小节少一拍必须报");
            if (!r.issues.empty()) {
                check(std::fabs(r.issues[0].printed - 3.0) < 1e-9 &&
                          std::fabs(r.issues[0].want - 4.0) < 1e-9,
                      "报告里的拍数：印出 " + std::to_string(r.issues[0].printed) +
                          " / 应 " + std::to_string(r.issues[0].want));
                check(r.issues[0].bar == 0 && r.issues[0].line == 1,
                      "定位到第 1 行谱第 1 小节");
            }
        }
        // 多一拍同样要报（不能只盯着「少了」）
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("8", {"1 2 3 4 5", "1 2 3 4"}), d, false);
            check(!r.ok() && r.issues.size() == 1 &&
                      std::fabs(r.issues[0].printed - 5.0) < 1e-9,
                  "多印一拍也要报");
        }
        // 末小节短一截：尾上休止按设计不补，不算错
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("8", {"1 2 3 4", "1 2 3"}), d, false);
            check(r.ok(), "末小节不满按惯例放行");
        }
        // 整条谱行一个小节都没印出来（v1.194.0）：
        // 小标题写着 N 音符、行里只有 ` |`。旧版把这种行整行跳过，报告只剩
        // 「没有可比对的小节，本次未做拍数核对」——谱面是空的，自检却说不出
        // 问题。同 tick 倚音误判把整组音连锅端（v1.193.0 及以前）正是这样
        // 拿到「自检通过」的。
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(score("8", {""}), d, false);
            check(!r.ok() && r.emptyLines.size() == 1,
                  "印出 0 个音的谱行必须报缺陷（旧版算通过）");
            const std::string rep = formatTextVerifyReport(r, "x.mid");
            check(rep.find("一个小节都没印出来") != std::string::npos &&
                      rep.find("每小节拍数守恒") == std::string::npos,
                  "报告不再宣称拍数守恒，实际: " + rep);
        }
        // 整节休止 `0 - - -` 不是空行：认得出小节就不判空
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("8", {"0 - - -", "1 2 3 4"}), d, false);
            check(r.emptyLines.empty(), "整节休止的谱行不算空行");
        }
        // 记法覆盖：三连音 / 和弦 / 休止 / 八分 / 附点与十六分
        {
            MidiData d = makeSong(2, fourFour);
            check(verifyTextScore(score("8", {"3(1 2 3 ) 2 3 4", "1 2 3 4"}),
                                  d, false).ok(),
                  "三连音 3(1 2 3) 记 1 拍");
            check(verifyTextScore(score("8", {"1,+3,+5, 2 3 4", "1 2 3 4"}),
                                  d, false).ok(),
                  "和弦 1,+3,+5, 整格只算一拍");
            check(verifyTextScore(score("8", {"0 - - -", "1 2 3 4"}),
                                  d, false).ok(),
                  "休止 0 - - - 记 4 拍");
            check(verifyTextScore(score("8", {"1_ 2_ 3_ 4_ 5_ 6_ 7_ 1'_",
                                             "1 2 3 4"}), d, false).ok(),
                  "八分音符 8 个记 4 拍");
            check(verifyTextScore(score("8", {"1. 2= 3= 4_ 5_", "1 2 3 4"}),
                                  makeSong(2, TimeSignature{3, 2, true}), false).ok(),
                  "附点四分 + 十六分 + 八分 合计 3 拍");
        }
        // 认不出的写法：整行放弃判定，不许当成 0 拍报错
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("8", {"1?? 2 3 4", "1 2 3 4"}), d, false);
            check(r.ok() && r.bars == 0, "认不出的 token 不判，也不报");
            // v1.211.0：没核到就是没核到，不能报成「按设计豁免」
            check(r.skipUnparsed == 1 && r.skipLastBar == 1 &&
                      r.uncheckedSkipped() == 1 && r.designSkipped() == 1,
                  "认不出的写法计入「本次未能核对」，末小节仍算设计豁免");
            const std::string rep = formatTextVerifyReport(r, "x.mid");
            check(rep.find("本次未能核对（不是按设计豁免）") != std::string::npos &&
                      rep.find("小节里有认不出的写法 1") != std::string::npos &&
                      rep.find("按设计不判：末小节 1") != std::string::npos,
                  "报告把认不出的写法说成没核到、末小节仍说按设计，实际: " + rep);
        }
        // 谱行小节数与全曲小节数对不上：起点无法确定，整行不判
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("8", {"1 2 3 4", "1 2 3 4", "1 2 3 4"}), d, false);
            check(r.ok() && r.bars == 0, "小节数对不上的谱行整行不判");
            // short_meter.mid 的真实成因：40 小节一行都没核，旧报告全归给
            // 「弱起/截短/末小节」，等于把没核说成按设计核不了。
            check(r.skipMisaligned == 3 && r.skipped == 3 &&
                      r.designSkipped() == 0 && r.uncheckedSkipped() == 3,
                  "小节数不符 3 节全计入未核，不计入设计豁免");
            const std::string rep = formatTextVerifyReport(r, "x.mid");
            check(rep.find("谱行小节数与模型不符 3") != std::string::npos &&
                      rep.find("这些小节的拍数本次未核") != std::string::npos &&
                      rep.find("按设计不判") == std::string::npos,
                  "报告不为没核到的小节找设计借口，实际: " + rep);
        }
        // 五种成因分开记账：按设计两组，未核三组，各自报出实测数
        {
            TextVerifyReport r;
            r.lines = 4; r.bars = 6;
            r.skipLastBar = 2; r.skipShortBar = 1;
            r.skipUnparsed = 5; r.skipMisaligned = 3; r.skipUnpaired = 4;
            r.skipped = r.designSkipped() + r.uncheckedSkipped();
            check(r.skipped == 15 && r.designSkipped() == 3 &&
                      r.uncheckedSkipped() == 12,
                  "五类豁免相加等于 skipped 总数");
            const std::string rep = formatTextVerifyReport(r, "x.mid");
            check(rep.find("另有 3 小节按设计不判：末小节 2、弱起/截短 1") !=
                      std::string::npos,
                  "设计豁免只报真正核过的成因与数量: " + rep);
            check(rep.find("另有 12 小节本次未能核对（不是按设计豁免）") !=
                      std::string::npos &&
                      rep.find("谱行小节数与模型不符 3") != std::string::npos &&
                      rep.find("谱行描述对不上唯一一条轨道 4") != std::string::npos &&
                      rep.find("小节里有认不出的写法 5") != std::string::npos,
                  "未核的三类成因逐项报数: " + rep);
        }
        // 一部分核过、一部分没核到：通过行不能既说「每小节守恒」又在下一行
        // 说「不能据此说全谱守恒」。同一事实两个相反结论，读者只能信一个。
        {
            MidiData d = makeSong(4, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("16", {"1 2 3 4 | 1 2 3 4",
                             "1?? 2 3 4 | 1?? 2 3 4"}), d, false);
            check(r.ok() && r.bars > 0 && r.uncheckedSkipped() > 0,
                  "混合谱有真核过的小节，也有没核到的小节：bars=" +
                      std::to_string(r.bars) + " unchecked=" +
                      std::to_string(r.uncheckedSkipped()));
            const std::string rep = formatTextVerifyReport(r, "x.mid");
            check(rep.find("每小节拍数守恒") == std::string::npos,
                  "有未核小节时不许说「每小节拍数守恒」: " + rep);
            check(rep.find(std::to_string(r.bars) + " 小节拍数守恒，另有 " +
                               std::to_string(r.uncheckedSkipped()) +
                               " 小节本次未核") != std::string::npos,
                  "通过行分账报出核过与未核的实测量: " + rep);
            check(rep.find("本次未能核对（不是按设计豁免）") != std::string::npos,
                  "未核成因提示保留，下游断言口径不变: " + rep);
        }
        // v1.265.0：有未核小节时，通过行也必须把「精确 / 近似」分开说。
        // 实测样本来自 600 例字节突变里的 k161（grace_hole_dev.mid 插一个
        // 字节）：旧报告写「8 小节拍数守恒」，紧接着又提示「3 处小节……属
        // 记谱精度极限」——同一份报告两句话相反。良构素材上「有未核」与
        // 「有近似」几乎不共现（133 份 × 两条路径 266 次一次都没撞上），
        // 所以这条措辞九年没人发现，直到分桶判据第一次跑在畸形输入上。
        {
            TextVerifyReport r;
            r.lines = 3; r.bars = 8; r.skipUnpaired = 5;
            for (int i = 0; i < 3; i++) {
                TextBarIssue is;
                is.line = 1;
                is.bar = i;
                is.printed = 3.875;
                is.want = 4.0;
                is.text = "1 2 3 4";
                r.approxHole.push_back(is);
            }
            check(r.uncheckedSkipped() == 5 && r.approxHole.size() == 3,
                  "构造：8 小节核过 / 5 小节未核 / 3 小节近似");
            const std::string rep = formatTextVerifyReport(r, "x.mid");
            check(rep.find("5 小节拍数精确守恒，3 小节只能近似记谱（见提示），"
                           "另有 5 小节本次未核") != std::string::npos,
                  "有未核时也必须分开说精确与近似: " + rep);
            check(rep.find("8 小节拍数守恒") == std::string::npos,
                  "不许再说「8 小节拍数守恒」（其中 3 小节只是近似）: " + rep);
        }
        // 手工构造的报告：不依赖 score() 的具体解析，直接锁 formatter 口径
        {
            TextVerifyReport r;
            r.lines = 2; r.bars = 6; r.skipUnparsed = 2;
            const std::string rep = formatTextVerifyReport(r, "x.mid");
            check(rep.find("6 小节拍数守恒，另有 2 小节本次未核") !=
                      std::string::npos &&
                      rep.find("每小节拍数守恒") == std::string::npos,
                  "formatter 按实测量分账，不写死结论: " + rep);
        }
        // 正常素材的通过行逐字节不变（零回归保护）
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("8", {"1 2 3 4", "1 2 3 4"}), d, false);
            const std::string rep = formatTextVerifyReport(r, "x.mid");
            check(r.uncheckedSkipped() == 0 &&
                      rep.find("每小节拍数守恒") != std::string::npos,
                  "全部核过时通过行仍说「每小节拍数守恒」: " + rep);
        }
        // 两条轨音数撞车：谱行按打印顺序与 RowSpan 直接配对，两行照判。
        // 单靠音数匹配会 hit=2 整行不判，守恒覆盖凭空掉一半（sample.mid
        // 的 Vocal/Piano 都是 15 音符，曾从「8 小节守恒」退化成 2 小节）。
        {
            MidiData d;
            d.division = 480;
            d.timeSig = fourFour;
            d.pickupTicks = 0;
            NoteEvent n;
            n.channel = 0; n.velocity = 96; n.pitch = 60; n.durationTicks = 480;
            for (int trk = 0; trk < 2; trk++)
                for (int k = 0; k < 8; k++) {
                    n.track = trk; n.startTicks = (long)k * 480;
                    d.notes.push_back(n);
                }
            d.trackNames[0] = "Vocal";
            d.trackNames[1] = "Piano";
            const TextVerifyReport r = verifyTextScore(
                "[Vocal] (8 音符)\n1 2 3 4  |\n1 2 3 4  |\n"
                "[Piano] (8 音符)\n1 2 3 4  |\n1 2 3 4  |\n", d, false);
            check(r.ok() && r.lines == 2 && r.bars == 2,
                  "音数撞车的两条轨按打印顺序配对，两行照判（行 " +
                      std::to_string(r.lines) + " / 核对小节 " +
                      std::to_string(r.bars) + "）");
        }
        // --no-quantize：拍数不满归到「提示」，不影响通过
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport r = verifyTextScore(
                score("8", {"1 2 3", "1 2 3 4"}), d, true);
            check(r.ok() && r.approx.size() == 1,
                  "--no-quantize 下不满只进提示");
            check(formatTextVerifyReport(r, "x.mid").find("近似记谱") !=
                      std::string::npos,
                  "提示里写明是 --no-quantize 的近似记谱");
        }
        // 报告文案
        {
            MidiData d = makeSong(2, fourFour);
            const TextVerifyReport ok = verifyTextScore(
                score("8", {"1 2 3 4", "1 2 3 4"}), d, false);
            check(formatTextVerifyReport(ok, "x.mid").find("x.mid: 文本谱核对") == 0,
                  "通过时报告以「<文件>: 文本谱核对」开头");
            const TextVerifyReport bad = verifyTextScore(
                score("8", {"1 2 3", "1 2 3 4"}), d, false);
            const std::string rep = formatTextVerifyReport(bad, "x.mid");
            check(rep.find("[FAIL]") != std::string::npos &&
                      rep.find("印出 3 拍") != std::string::npos,
                  "失败时逐条列出 [FAIL] 与拍数");
        }
        // 真实链路零误报：formatJianpu 的产物本身就是守恒的
        {
            MidiData d = makeSong(4, fourFour);
            const KeyEstimate k{0, true};
            const std::string txt = formatJianpu(d, k, false);
            const TextVerifyReport r = verifyTextScore(txt, d, false);
            check(r.ok(), "formatJianpu 的真实输出零误报"
                              + (r.ok() ? std::string()
                                        : ("：" + r.issues.front().text)));
            check(r.bars == 3, "4 小节里末小节不判，核对 3 小节，实际: " +
                                   std::to_string(r.bars));
        }
    }

    // ---- v1.149.0 八度点容器高度（3 个点起不再被 flex 压扁） ----
    //
    // CSS 的 .oct 写死 12px，正好塞两个点（5px×2 + 2px 间隙）。第三个点起
    // flex-shrink 把每个点压到不足 1px：五个点时（音高 127，C 调用 `5'''''`）
    // 每个点只剩 0.8px 高，八度记号等于被抹掉。修法是按整个声部最多的点数
    // 撑高容器，2 个点以内沿用 CSS 默认值（既有素材一个字节都不变）。
    {
        auto songOf = [](std::initializer_list<int> pitches,
                         long gapBeforeLast = 0) {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            d.pickupTicks = 0;
            d.trackNames[0] = "Vocal";
            NoteEvent n;
            n.channel = 0; n.velocity = 96; n.track = 0;
            n.durationTicks = 480;
            long t = 0;
            size_t i = 0;
            for (int p : pitches) {
                if (gapBeforeLast > 0 && i + 1 == pitches.size()) t += gapBeforeLast;
                n.pitch = p;
                n.startTicks = t;
                d.notes.push_back(n);
                t += 480;
                i++;
            }
            return d;
        };
        // 抽出 <span class='oct'...> / <span class='oct low'...> 的 (高度, 点数)
        struct OctSpan { int px; int dots; };
        auto scanOct = [](const std::string& h, bool low) {
            const std::string key = low ? "<span class='oct low'" : "<span class='oct'";
            std::vector<OctSpan> v;
            size_t p = 0;
            while ((p = h.find(key, p)) != std::string::npos) {
                const size_t gt = h.find('>', p);
                if (gt == std::string::npos) break;
                const std::string tag = h.substr(p, gt - p);
                int px = 0;
                const size_t hp = tag.find("height:");
                if (hp != std::string::npos) {
                    for (size_t i = hp + 7; i < tag.size() && tag[i] >= '0' && tag[i] <= '9'; i++)
                        px = px * 10 + (tag[i] - '0');
                }
                const size_t close = h.find("</span>", gt);
                int dots = 0;
                for (size_t i = gt; i + 3 <= close; i++)
                    if (h.compare(i, 3, "<i>") == 0) dots++;
                v.push_back({px, dots});
                p = close + 7;
            }
            return v;
        };
        const KeyEstimate cMajor{0, true};

        // 3 个点：CSS 默认 12px 塞不下（3×5 + 2×2 = 19），必须撑到 19px
        {
            const std::string h = renderHtml(songOf({96}), cMajor, "t");
            const auto hi = scanOct(h, false);
            check(hi.size() == 1 && hi[0].dots == 3,
                  "音高 96 是 3 个上八度点，实际: " +
                      std::to_string(hi.empty() ? -1 : hi[0].dots));
            check(!hi.empty() && hi[0].px == 19,
                  "3 个点的容器撑到 19px，实际: " +
                      std::to_string(hi.empty() ? -1 : hi[0].px));
        }
        // 4 个点 / 5 个点
        {
            const std::string h4 = renderHtml(songOf({108}), cMajor, "t");
            const auto a = scanOct(h4, false);
            check(!a.empty() && a[0].dots == 4 && a[0].px == 26,
                  "音高 108 是 4 个点 / 26px，实际: " +
                      std::to_string(a.empty() ? -1 : a[0].dots) + " / " +
                      std::to_string(a.empty() ? -1 : a[0].px));
            const std::string h5 = renderHtml(songOf({120}), cMajor, "t");
            const auto b = scanOct(h5, false);
            check(!b.empty() && b[0].dots == 5 && b[0].px == 33,
                  "音高 120 是 5 个点 / 33px，实际: " +
                      std::to_string(b.empty() ? -1 : b[0].dots) + " / " +
                      std::to_string(b.empty() ? -1 : b[0].px));
        }
        // 0/1/2 个点：不写 style，沿用 CSS 默认值（既有素材逐字节不变）
        {
            for (int p : {60, 72, 84}) {
                const std::string h = renderHtml(songOf({p}), cMajor, "t");
                check(h.find("style='height:") == std::string::npos,
                      "音高 " + std::to_string(p) + " 没超过 2 个点，不写内联高度");
            }
        }
        // 低声区同理：音高 12 是 4 个低音点
        {
            const std::string h = renderHtml(songOf({12}), cMajor, "t");
            const auto lo = scanOct(h, true);
            check(!lo.empty() && lo[0].dots == 4 && lo[0].px == 26,
                  "音高 12 是 4 个低音点 / 26px，实际: " +
                      std::to_string(lo.empty() ? -1 : lo[0].dots) + " / " +
                      std::to_string(lo.empty() ? -1 : lo[0].px));
        }
        // 同一行里休止符的 0 必须拿到和数字一样的高度，否则基线会错开
        {
            const std::string h = renderHtml(songOf({120, 120}, 480), cMajor, "t");
            const auto hi = scanOct(h, false);
            int rests = 0, tall = 0;
            for (const auto& s : hi) {
                if (s.dots == 0) rests++;
                if (s.px == 33) tall++;
            }
            check(rests >= 1, "中途空拍补出了休止列，实际: " + std::to_string(rests));
            check(!hi.empty() && tall == (int)hi.size(),
                  "带 5 个点的行里每一列（含休止）都是 33px："
                      + std::to_string(tall) + " / " + std::to_string(hi.size()));
        }
        // 文本谱的点数与 HTML 的点数必须逐列一致（同一个 splitOctaveDots）
        {
            auto textDots = [](const std::string& txt) {
                std::vector<int> v;
                // 只数谱面：页眉（1=C 大调 4/4 ♩=120 声部：…）与
                // 「[Vocal] (N 音符)」这类标题里的数字不能算成音符列。
                size_t ls = 0;
                while (ls <= txt.size()) {
                    const size_t le = txt.find('\n', ls);
                    const std::string line =
                        txt.substr(ls, (le == std::string::npos ? txt.size() : le) - ls);
                    ls = (le == std::string::npos) ? txt.size() + 1 : le + 1;
                    if (line.find("声部") != std::string::npos) continue;   // 页眉
                    if (!line.empty() && line[0] == '[') continue;          // 谱行标题
                    size_t i = 0;
                    while (i < line.size()) {
                        if (line[i] == '[') { i = line.find(']', i); i = (i == std::string::npos) ? line.size() : i + 1; continue; }
                        if (line[i] == ' ' || line[i] == '|') { i++; continue; }
                        const size_t st = i;
                        while (i < line.size() && line[i] != ' ' && line[i] != '|') i++;
                        const std::string tok = line.substr(st, i - st);
                        // 延音线「-」在 HTML 里也是 0 点的一列，照数
                        bool note = (tok == "-");
                        for (char c : tok)
                            if (c >= '0' && c <= '9') note = true;
                        if (!note) continue;
                        int dots = 0;
                        for (char c : tok) if (c == '\'' || c == ',') dots++;
                        v.push_back(dots);
                    }
                }
                return v;
            };
            MidiData d = songOf({96, 108, 120, 12});
            const std::string txt = formatJianpu(d, cMajor, false);
            const std::string h = renderHtml(d, cMajor, "t");
            const auto hi = scanOct(h, false);
            const auto lo = scanOct(h, true);
            std::vector<int> htmlDots;
            for (size_t k = 0; k < hi.size() && k < lo.size(); k++)
                htmlDots.push_back(hi[k].dots + lo[k].dots);
            const std::vector<int> td = textDots(txt);
            check(td == htmlDots,
                  "文本谱点数与 HTML <i> 点数逐列一致：文本 " +
                      std::to_string(td.size()) + " 列 / HTML " +
                      std::to_string(htmlDots.size()) + " 列");
        }
    }

    // ---- v1.150.0 和弦叠写的八度点容器高度（2 个点起不再被压扁） ----
    //
    // .tone .oct 只有 8px，点是 4px + 1px 间隙，2 个点要 9px——被 flex 压成
    // 薄片。按整列最大点数给所有 tone 同高，叠写行距才均匀。
    {
        // 同拍三音和弦：60=C4(0 点)、36=C2(2 个下点)、24=C1(3 个下点)
        auto chordOf = [](std::initializer_list<int> pitches) {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            d.pickupTicks = 0;
            d.trackNames[0] = "Vocal";
            NoteEvent n;
            n.channel = 0; n.velocity = 96; n.track = 0;
            n.startTicks = 0; n.durationTicks = 480;
            for (int p : pitches) { n.pitch = p; d.notes.push_back(n); }
            return d;
        };
        // 抽和弦列里每个 tone 的 (高度, 点数, 是否低音点)
        struct ToneSpan { int px; int dots; bool low; };
        auto scanTones = [](const std::string& h) {
            std::vector<ToneSpan> v;
            size_t p = 0;
            while ((p = h.find("class='tone", p)) != std::string::npos) {
                const size_t stackEnd = h.find("</span></span></span>", p);
                size_t q = p;
                for (int k = 0; k < 2; k++) {
                    const std::string key = k == 0 ? "<span class='oct'" : "<span class='oct low'";
                    const size_t at = h.find(key, q);
                    if (at == std::string::npos || (stackEnd != std::string::npos && at > stackEnd)) break;
                    const size_t gt = h.find('>', at);
                    const std::string tag = h.substr(at, gt - at);
                    int px = 0;
                    const size_t hp = tag.find("height:");
                    if (hp != std::string::npos)
                        for (size_t i = hp + 7; i < tag.size() && tag[i] >= '0' && tag[i] <= '9'; i++)
                            px = px * 10 + (tag[i] - '0');
                    const size_t close = h.find("</span>", gt);
                    int dots = 0;
                    for (size_t i = gt; i + 3 <= close; i++)
                        if (h.compare(i, 3, "<i>") == 0) dots++;
                    v.push_back({px, dots, k == 1});
                    q = close + 7;
                }
                p += 11;
            }
            return v;
        };
        const KeyEstimate cMajor{0, true};

        // 整列最大 3 个下点 -> 所有 tone 的低音容器都撑到 14px（5×3-1）
        {
            const std::string h = renderHtml(chordOf({60, 36, 24}), cMajor, "t");
            const auto tones = scanTones(h);
            int lowCount = 0;
            for (const auto& t : tones) if (t.low && t.dots > 0) lowCount++;
            check(lowCount >= 2, "和弦里确有两个带下点的 tone，实际: " + std::to_string(lowCount));
            bool allLow14 = true;
            for (const auto& t : tones) if (t.low && t.px != 14) allLow14 = false;
            check(allLow14, "整列低音容器同为 14px（3 点）：" +
                            std::to_string(tones.empty() ? -1 : tones[0].px));
            bool hiZero = true;
            for (const auto& t : tones) if (!t.low && t.px != 0) hiZero = false;
            check(hiZero, "无上点的和弦不写高度（沿用 CSS 默认 8px）");
        }
        // 整列最大 2 个下点 -> 9px；1 个点不写
        {
            const std::string h = renderHtml(chordOf({60, 36}), cMajor, "t");
            const auto tones = scanTones(h);
            bool low9 = false, allLow9 = true;
            for (const auto& t : tones) {
                if (t.low && t.dots == 2 && t.px == 9) low9 = true;
                // 整列同高：1 点的 tone 也拿到 9px，行距才均匀
                if (t.low && t.dots > 0 && t.px != 9) allLow9 = false;
            }
            check(low9, "2 个下点的 tone 撑到 9px");
            check(allLow9, "整列低音容器同为 9px（1 点的 tone 也同高，行距均匀）");
        }
        // 上点也要撑：音高 120 是 5 个上点 -> 24px（5×5-1）
        {
            const std::string h = renderHtml(chordOf({60, 120}), cMajor, "t");
            const auto tones = scanTones(h);
            bool high24 = false;
            for (const auto& t : tones) if (!t.low && t.dots == 5 && t.px == 24) high24 = true;
            check(high24, "5 个上点的 tone 撑到 24px");
        }
        // 全 0 点：不写任何高度（最常见情形，逐字节零回归）
        {
            const std::string h = renderHtml(chordOf({60, 64, 67}), cMajor, "t");
            const auto tones = scanTones(h);
            bool allZero = true;
            for (const auto& t : tones) if (t.px != 0) allZero = false;
            check(!tones.empty() && allZero, "全无八度点和弦不写任何高度");
        }
    }

    // ---- v1.151.0 连减时线随撑高的八度点下移 ----
    //
    // .bgrp::after 的 top 原写死 12px（八度点区）+ 数字行高。v1.149 把 .oct
    // 撑到 19/26/33px 后数字随之下移，减时线若不同步就浮到数字上方、画进
    // 八度点区。修复给 bgrp 写 --oct-h（仅 highPx>0），CSS 用 var 回退 12px。
    {
        const KeyEstimate cMajor{0, true};
        // 一拍里两个八分音符首尾相接 -> 一条连减时线 bgrp。
        auto beamData = [](int p1, int p2) {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            d.pickupTicks = 0;
            d.trackNames[0] = "Vocal";
            NoteEvent a;
            a.channel = 0; a.velocity = 96; a.track = 0;
            a.startTicks = 0; a.durationTicks = 240; a.pitch = p1;
            NoteEvent b = a;
            b.startTicks = 240; b.pitch = p2;
            d.notes.push_back(a);
            d.notes.push_back(b);
            return d;
        };
        // 高八度点：120 是 C 大调 5 个上点 -> oct 撑到 33px -> bgrp 写 --oct-h:33px
        {
            const std::string h = renderHtml(beamData(120, 108), cMajor, "t");
            check(h.find("class='bgrp' style='--oct-h:33px'") != std::string::npos,
                  "高八度点的连减时线组带 --oct-h:33px（减时线随数字下移）");
            check(h.find("height:33px") != std::string::npos,
                  "同一声部的 .oct 也确实撑到 33px（两者同源）");
            check(h.find("top:calc(var(--oct-h, 12px)") != std::string::npos,
                  "CSS 的减时线定位用 var(--oct-h) 回退 12px");
            check(h.find("class='bgrp style=") == std::string::npos,
                  "bgrp 的引号顺序正确，不出现畸形属性");
        }
        // 3 个点：96 是 C 大调 3 个上点 -> 19px
        {
            const std::string h = renderHtml(beamData(96, 103), cMajor, "t");
            check(h.find("class='bgrp' style='--oct-h:19px'") != std::string::npos,
                  "3 个上点的连减时线组带 --oct-h:19px");
        }
        // 普通音高（0 个点）：bgrp 不写 style，逐字节零回归
        {
            const std::string h = renderHtml(beamData(60, 64), cMajor, "t");
            check(h.find("class='bgrp'>") != std::string::npos,
                  "无八度点的连减时线组保持 <span class='bgrp'>（不写 style）");
            check(h.find("--oct-h") != std::string::npos,
                  "CSS 仍带 var(--oct-h) 声明（与是否写属性无关）");
            // 数值属性只可能来自 bgrp 的 --oct-h；这里确认没有任何 height:NNpx
            check(h.find("height:19px") == std::string::npos &&
                  h.find("height:26px") == std::string::npos &&
                  h.find("height:33px") == std::string::npos,
                  "无八度点的声部不撑高任何 .oct");
        }
    }

    // ---- v1.152.0 大拍号整小节长音：HTML 时值不再吸附成 6 拍 ----
    //
    // durStyleOf() 表最大只到 6 拍，小节内不切分的长音（12/4、16/4 整小节
    // 一个音）被吸附到 6 拍档，只画 5 条延长线；文本 durationSuffix() 用
    // lround(beats)-1 条、XML 用精确 <duration>，三端分叉。修复后 HTML 也
    // 按 lround(beats)-1 条输出，4.5 拍及以下走原表逐字节零回归。
    {
        const KeyEstimate cMajor{0, true};
        // 一小节一个整拍长音：numer 拍，4/4 的分母指数 2
        auto longBarData = [](int numer) {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{numer, 2, true};
            d.pickupTicks = 0;
            d.trackNames[0] = "Vocal";
            NoteEvent a;
            a.channel = 0; a.velocity = 96; a.track = 0;
            a.startTicks = 0; a.durationTicks = (long)numer * 480; a.pitch = 72;
            d.notes.push_back(a);
            return d;
        };
        // 超长音：延长线数 = 拍数 - 1，与文本谱 durationSuffix 同口径
        for (int numer : {8, 12, 16}) {
            const std::string h = renderHtml(longBarData(numer), cMajor, "t");
            const std::string want = "--n:" + std::to_string(numer - 1);
            check(h.find(want) != std::string::npos,
                  std::to_string(numer) + " 拍整小节长音的 HTML 延长线数 = " +
                  std::to_string(numer - 1) + "（不再吸附 6 拍）");
            // ext 元素个数必须真的等于延长线数，不只是 --n 属性
            const std::string marker = "<span class='ext'>";
            size_t extBegin = h.find("<span class='exts'>");
            if (extBegin != std::string::npos) {
                size_t extEnd = h.find("</span></span>", extBegin);
                std::string seg = h.substr(extBegin, extEnd == std::string::npos
                                           ? std::string::npos : extEnd - extBegin);
                int n = 0;
                size_t p = 0;
                while ((p = seg.find(marker, p)) != std::string::npos) { n++; p += marker.size(); }
                check(n == numer - 1, std::to_string(numer) + " 拍长音实际渲染出 " +
                      std::to_string(n) + " 条 ext 线");
            } else {
                check(false, std::to_string(numer) + " 拍长音应渲染 exts 容器");
            }
        }
        // 6 拍及以下：走原表，逐字节零回归（4 拍=3 线、6 拍=5 线）
        {
            const std::string h4 = renderHtml(longBarData(4), cMajor, "t");
            check(h4.find("--n:3") != std::string::npos,
                  "4 拍整小节长音仍画 3 条延长线（原表档位不变）");
            const std::string h6 = renderHtml(longBarData(6), cMajor, "t");
            check(h6.find("--n:5") != std::string::npos,
                  "6 拍整小节长音仍画 5 条延长线（原表档位不变）");
        }
        // MusicXML 同口径：12 拍整小节长音切成 3 段 whole（4 拍）+ tie 链，
        // 每段 duration/type 严格一致，不再出现单个 12 拍 whole。
        {
            const std::string mx = renderMusicXml(longBarData(12), cMajor);
            int wholeSegs = 0;
            for (size_t p = 0; (p = mx.find("<duration>1920</duration>", p)) != std::string::npos;
                 p += 10) wholeSegs++;
            check(wholeSegs == 3, "12 拍长音在 XML 里切成 3 段 whole（4 拍/段）");
            check(mx.find("<duration>5760</duration><type>whole</type>") == std::string::npos,
                  "XML 不再出现 12 拍单段 whole（duration/type 冲突）");
            int tieStarts = 0;
            for (size_t p = 0; (p = mx.find("<tie type=\"start\"/>", p)) != std::string::npos;
                 p += 6) tieStarts++;
            check(tieStarts >= 2, "XML 超长音用 tie 链连接各 whole 段");
        }
    }

    // ---- v1.153.0 段落名里的文本谱结构字符：不得造出伪小节线 ----
    //
    // 段落名来自 MIDI 0x06 marker（文件内容），会被拼进文本谱的 `[名字] `。
    // '|' 是文本谱的小节线、'[' ']' 是行内标记定界符、换行是行分隔。旧版把
    // 段落名原样写进去："[Verse|Chorus]" 被 --verify 按 '|' 切成两段、两段
    // 都认不出，于是「核对 0 小节却宣布守恒」的假通过；读谱人也会误读小节。
    // 修复：写文本谱时把这些字符折叠成视觉等价的全角形式，HTML/XML 各自的
    // 转义层不动，故只对文本谱生效。
    {
        const KeyEstimate cMajor{0, true};
        auto markData = [](const std::string& name) {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            d.pickupTicks = 0;
            d.trackNames[0] = "Melody";
            d.markers.push_back({0, name});
            for (int i = 0; i < 8; i++) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.velocity = 90;
                n.startTicks = i * 480; n.durationTicks = 480; n.pitch = 72;
                d.notes.push_back(n);
            }
            return d;
        };
        // 文本谱：竖线折叠成全角 ｜，一行里的小节线计数不能变多。
        const std::string jp = formatJianpu(markData("Verse|Chorus"), cMajor);
        check(jp.find("Verse|Chorus") == std::string::npos,
              "文本谱段落名不再含半角 |（不会造出伪小节线）");
        check(jp.find(std::string("Verse\xEF\xBD\x9C") + "Chorus") != std::string::npos,
              "竖线折叠成全角 ｜，段落名仍可读");
        int bars = 0;
        for (size_t p = 0; (p = jp.find('|', p)) != std::string::npos; p++) bars++;
        check(bars == 2, "两小节谱仍只有 2 条小节线，实际: " + std::to_string(bars));
        // 拍数守恒自检：折叠后真的判到 1 小节（另 1 小节是末小节、按设计不判），
        // 而不是修复前的「核对 0 小节却宣布守恒」。
        const MidiData tvData = markData("Verse|Chorus");
        TextVerifyReport tv = verifyTextScore(formatJianpu(tvData, cMajor), tvData, false);
        check(tv.ok(), "含 | 段落名的文本谱自检通过（是真判过、不是跳过）");
        check(tv.bars >= 1, "自检至少真判 1 小节，不再 0 小节假通过");
        // HTML / MusicXML 不受影响：' |' 在它们里面本就没有语法含义，保持原文。
        check(renderHtml(markData("Verse|Chorus"), cMajor, "t").find("Verse|Chorus")
                  != std::string::npos,
              "HTML 段落名保留原始竖线（htmlEscape 层照旧）");
        check(renderMusicXml(markData("Verse|Chorus"), cMajor).find("Verse|Chorus")
                  != std::string::npos,
              "MusicXML 段落名保留原始竖线（xmlEscape 层照旧）");
        // 方括号与换行同样折叠。
        check(formatJianpu(markData("A]B"), cMajor).find("A]B") == std::string::npos,
              "段落名里的 ] 折叠，stripMarks 不会提前收尾");
        {
            const std::string jpNl = formatJianpu(markData("A\nB"), cMajor);
            const size_t markPos = jpNl.find("[A B]");
            check(markPos != std::string::npos,
                  "段落名里的换行折成空格，仍写作 [A B]");
            if (markPos != std::string::npos) {
                const size_t nl = jpNl.find('\n', markPos);
                const size_t bar = jpNl.find('|', markPos);
                check(bar != std::string::npos && (nl == std::string::npos || bar < nl),
                      "段落名与小节线之间没有换行（谱面行不被撕开）");
            }
        }
    }

    // ---- v1.154.0 自检与统计不再说假话 ----
    //
    // ① 段落名里带「(N 音符)」时，旧版 isTrackHeader 把整条谱行当成声部小标题
    //    吞掉：核对的小节数从 2 变 0，坏谱反而报「每小节拍数守恒」。
    // ② 一个小节都没真判时（单小节文件整篇是「末小节」），旧版照样印「守恒」。
    // ③ 内置歌词不跳过倚音：第一个字挂在谁也不印的倚音上，命令行却记成「挂上」。
    {
        // ① 段落名含「(8 音符)」不再把谱行吞成小标题
        {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            d.trackNames[0] = "Melody";
            for (int i = 0; i < 8; i++) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.velocity = 90;
                n.startTicks = (long)i * 480; n.durationTicks = 480; n.pitch = 72;
                d.notes.push_back(n);
            }
            const std::string text =
                "[Melody] (8 音符)\n"
                "[合唱段 (8 音符)] 1 2 3  | 1 2 3 4  |\n";
            const TextVerifyReport tv = verifyTextScore(text, d, false);
            check(tv.bars == 1,
                  "段落名含「(8 音符)」的那一行仍按谱行核对（不再被当成小标题吞掉）");
            check(tv.issues.size() == 1 && tv.issues[0].bar == 0,
                  "被段落名遮住的残缺小节照样报出来（印 3 拍 / 应 4 拍）");
        }

        // ② 0 小节时不得宣称守恒
        {
            TextVerifyReport r;
            r.lines = 1;
            r.bars = 0;
            r.skipped = 1;
            const std::string rep = formatTextVerifyReport(r, "x.mid");
            check(rep.find("每小节拍数守恒") == std::string::npos,
                  "一个小节都没核对时不印「每小节拍数守恒」");
            check(rep.find("未做拍数核对") != std::string::npos,
                  "改为直说本次未做拍数核对");
        }

        // ③ 内置歌词跳过倚音
        {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            auto add = [&](long st, long dur, int pitch) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.velocity = 90;
                n.startTicks = st; n.durationTicks = dur; n.pitch = pitch;
                d.notes.push_back(n);
            };
            add(0, 10, 60);        // 倚音：极短、紧贴主音
            add(10, 480, 64);
            add(490, 480, 67);
            add(970, 480, 72);
            d.midiLyrics = {{0, "春", 0}, {490, "秋", 0}, {970, "冬", 0}};
            const LyricAssignment m = assignMidiLyrics(d, 0);
            check(m.charsTotal == 3 && m.charsPlaced == 3,
                  "三个音节全部挂上（分母与分子同源）");
            check(m.at.find(0) == m.at.end(),
                  "第一个字不再挂在倚音的音头上（倚音不占列，挂上也没人印）");
            check(m.at.count(10) == 1,
                  "第一个字挂到主音的音头（音头表已排除倚音）");
        }
    }

    // ---- v1.155.0 时值表装不下的档位：三端按可记谱档位拆段 ----
    //
    // 1.25 / 1.75 / 2.5 / 3.5 / 4.5 拍单一符号写不出来（1.25 不是
    // 2^k×{1,1.5,1.75}，2.5 / 4.5 超出延长线能加的整拍数），旧版量化时
    // 把它们吸成 1 / 1.5 / 2 / 3 / 4 拍：5/16、7/16、9/8 拍号里「整小节
    // 一个音」就此少 0.25~0.5 拍，`--verify` 只能报「拍数不守恒」。
    // 现在量化保住原值，三端统一拆成「可记谱档 + 余数」用延音线分写。
    {
        auto ticks = [](std::initializer_list<long> xs) {
            return std::vector<long>(xs);
        };
        check(splitNotatableTicks(480, 480) == ticks({}),
              "1 拍精确可表，不拆段（既有输出不变）");
        check(splitNotatableTicks(1920, 480) == ticks({}),
              "4 拍精确可表，不拆段");
        check(splitNotatableTicks(400, 480) == ticks({}),
              "0.833 拍拆不干净（余 40 tick 不足 32 分），退回最近档 '1_.'");
        check(splitNotatableTicks(600, 480) == ticks({480, 120}),
              "1.25 拍拆成 1 拍 + 十六分");
        check(splitNotatableTicks(840, 480) == ticks({720, 120}),
              "1.75 拍拆成附点四分 + 十六分");
        check(splitNotatableTicks(1200, 480) == ticks({960, 240}),
              "2.5 拍拆成二分 + 八分");
        check(splitNotatableTicks(1680, 480) == ticks({1440, 240}),
              "3.5 拍拆成三拍 + 八分");
        check(splitNotatableTicks(2160, 480) == ticks({1920, 240}),
              "4.5 拍拆成全音符 + 八分");

        // 5/16 整小节一个音：文本谱 / HTML / MusicXML 三端都要把 1.25 拍写全。
        auto oddBar = [](int num, int denPow, long barTicks) {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{num, denPow, true};
            d.pickupTicks = 0;
            d.trackNames[0] = "Odd";
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 90;
            n.startTicks = 0; n.durationTicks = barTicks; n.pitch = 60;
            d.notes.push_back(n);
            return d;
        };
        const KeyEstimate cMajor{0, true};
        const MidiData d516 = oddBar(5, 4, 600);
        const std::string jp516 = formatJianpu(d516, cMajor);
        check(jp516.find("1 -=") != std::string::npos,
              "文本谱 5/16 整小节音写作 `1 -=`（1 拍 + 续写十六分），实际: "
                  + jp516.substr(0, 120));
        const MidiData d716 = oddBar(7, 4, 840);
        check(formatJianpu(d716, cMajor).find("1. -=") != std::string::npos,
              "文本谱 7/16 整小节音写作 `1. -=`（附点四分 + 续写十六分）");
        const MidiData d98 = oddBar(9, 3, 2160);
        check(formatJianpu(d98, cMajor).find("1 - - - -_") != std::string::npos,
              "文本谱 9/8 整小节音写作 `1 - - - -_`（全音符 + 续写八分）");

        // 拍数守恒：单小节按设计是末小节不判，所以补一个 4/4 小节里的切分，
        // 让真正参与核对的小节带上这些档位。
        {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            d.pickupTicks = 0;
            d.trackNames[0] = "Sync";
            auto add = [&](long st, long dur, int pitch) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.velocity = 90;
                n.startTicks = st; n.durationTicks = dur; n.pitch = pitch;
                d.notes.push_back(n);
            };
            add(0, 600, 60);            // 1.25 拍
            add(600, 360, 62);          // 0.75 拍 -> 合计 2 拍
            add(960, 840, 64);          // 1.75 拍
            add(1800, 120, 65);         // 0.25 拍 -> 合计 4 拍
            add(1920, 1920, 60);        // 第 2 小节：4 拍整
            const std::string jp = formatJianpu(d, cMajor);
            check(jp.find("1 -= 2_. 3. -= 4=") != std::string::npos,
                  "4/4 切分音逐段记谱，四段相加正好 4 拍，实际: "
                      + jp.substr(0, 120));
            TextVerifyReport tv = verifyTextScore(jp, d, false);
            check(tv.ok(), "含 1.25 / 1.75 拍切分音的文本谱自检通过");
            check(tv.bars >= 1, "自检真判了 1 个小节（不是 0 小节假通过）");
        }

        // MusicXML：<duration> 与 <type>/<dot> 必须严格一致，段间用 <tie> 连。
        {
            const std::string xml = renderMusicXml(d516, cMajor);
            check(xml.find("<duration>480</duration>") != std::string::npos &&
                      xml.find("<type>quarter</type>") != std::string::npos,
                  "MusicXML 首段是 480 tick 的 quarter");
            check(xml.find("<duration>120</duration>") != std::string::npos &&
                      xml.find("<type>16th</type>") != std::string::npos,
                  "MusicXML 续段是 120 tick 的 16th（duration 与 type 一致）");
            check(xml.find("<tie type=\"start\"/>") != std::string::npos &&
                      xml.find("<tie type=\"stop\"/>") != std::string::npos,
                  "两段之间用 <tie> 连接");
            check(xml.find("<rest/>") == std::string::npos,
                  "1.25 拍不再写成「1 拍音 + 0.25 拍休止」");
        }

        // HTML：首列 quarter 带数字，续列 sixteenth 用 '-' 头。
        {
            const std::string html = renderHtml(d516, cMajor, "t");
            check(html.find("class='note quarter'") != std::string::npos,
                  "HTML 首列是 quarter");
            check(html.find("class='note sixteenth'") != std::string::npos,
                  "HTML 续列是 sixteenth（续写十六分）");
            int dash = 0;
            for (size_t p = 0; (p = html.find("<span class='num'>-</span>", p)) != std::string::npos;
                 p += 8)
                dash++;
            check(dash == 1, "续列只有一个 '-'（不是把 1.25 拍画成 1 拍），实际: "
                                 + std::to_string(dash));
        }
    }

    // ---- v1.156.0：HTML 页眉的调号来源必须与终端页眉同口径 ----
    // 页眉原来只看 data.keySig.valid，于是 --key / --gong / --transpose 之后
    // 导出的 HTML 仍宣称这个调「是 MIDI 文件里写的」，终端却说「手动指定」。
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.keySig = KeySignature{0, false, true};   // 文件里明写着 1=C
        d.trackNames[0] = "Vocal";
        auto add = [&](long st, long dur, int pitch) {
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 90;
            n.startTicks = st; n.durationTicks = dur; n.pitch = pitch;
            d.notes.push_back(n);
        };
        add(0, 480, 60); add(480, 480, 62); add(960, 960, 64);

        const KeyEstimate k = estimateKey(d);
        auto meta = [](const std::string& html) {
            const size_t a = html.find("<div class=\"meta\">");
            if (a == std::string::npos) return std::string();
            const size_t b = html.find("</div>", a);
            return html.substr(a, b - a);
        };

        // ① 没改过调：沿用旧判定，措辞与旧版逐字节相同。
        const std::string h0 = meta(renderHtml(d, k, "t"));
        check(h0.find("MIDI调号") != std::string::npos &&
                  h0.find("手动指定") == std::string::npos,
              "没改过调时页眉照旧写 MIDI调号，实际: " + h0);

        // ② --key：调是人选的，不能再记到 MIDI 文件头上。
        const std::string hKey = meta(renderHtml(d, k, "t", nullptr, false, 0,
                                                 "手动指定 D"));
        check(hKey.find("手动指定 D") != std::string::npos,
              "--key 之后页眉写「手动指定 D」，实际: " + hKey);
        check(hKey.find("MIDI调号") == std::string::npos,
              "--key 之后页眉不再谎称 MIDI调号");

        // ③ --transpose 平移过调号：要说清楚「已随移调平移」，不能只说一半。
        const std::string hTr = meta(renderHtml(d, k, "t", nullptr, false, 0,
                                                "MIDI调号，已随移调平移"));
        check(hTr.find("MIDI调号，已随移调平移") != std::string::npos,
              "移调后页眉点明调号已平移，实际: " + hTr);

        // ④ 文件里没有 0x59、用户又指定了调：不能退回「自动猜测」。
        MidiData noKey = d;
        noKey.keySig = KeySignature{};
        const std::string hMk = meta(renderHtml(noKey, estimateKey(noKey), "t",
                                                nullptr, false, 0, "手动指定 D"));
        check(hMk.find("手动指定 D") != std::string::npos &&
                  hMk.find("自动猜测") == std::string::npos,
              "无调号文件 + --key 时页眉写手动指定而不是自动猜测，实际: " + hMk);

        // ⑤ 这句话最终来自命令行参数，进 HTML 前必须转义。
        const std::string hEsc = meta(renderHtml(d, k, "t", nullptr, false, 0,
                                                 "手动<b>指定"));
        check(hEsc.find("&lt;b&gt;") != std::string::npos &&
                  hEsc.find("<b>") == std::string::npos,
              "调号来源里的尖括号被转义，实际: " + hEsc);
    }

    std::cout << "\n测试 v1.157.0：四分三连音 / 变拍号吸附 / 增强 LRC / HTML 自检\n";
    {
        // ① 四分三连音在文本谱里必须写成 3( ... )，且拍数核对能过。
        MidiData td;
        td.division = 480;
        td.timeSig = TimeSignature{4, 2, true};
        int pitches[14] = {60, 62, 64, 65, 67, 69,
                           71, 72, 74, 76, 60, 62, 64, 65};
        int starts[14] = {0, 320, 640, 960, 1560, 1800,
                          1920, 2160, 2400, 2640, 2880, 3120, 3360, 3600};
        // 第 1 小节：四分三连音（3×320）+ 1.25 拍（600）+ 八分 + 十六分；
        // 第 2 小节铺满八分，收在小节线上，免得被弱起判定当成煞尾。
        int durs[14] = {320, 320, 320, 600, 240, 120,
                        240, 240, 240, 240, 240, 240, 240, 240};
        for (int i = 0; i < 14; i++) {
            NoteEvent n;
            n.startTicks = starts[i];
            n.durationTicks = durs[i];
            n.pitch = pitches[i];
            n.track = 0;
            n.channel = 0;
            td.notes.push_back(n);
        }
        std::string tj = formatJianpu(td, estimateKey(td));
        check(tj.find("3(") != std::string::npos,
              "四分三连音印出 3( 分组，实际: " + tj);
        const TextVerifyReport tvr = verifyTextScore(tj, td, false);
        check(tvr.ok() && tvr.bars > 0,
              "四分三连音小节拍数守恒（不再报 4.25/4）");

        // ② 三连音的 <type> 必须是名义时值：2/3 拍 × 1.5 = 四分。
        const std::string tx = renderMusicXml(td, estimateKey(td));
        check(tx.find("<duration>320</duration>") != std::string::npos &&
                  tx.find("<time-modification><actual-notes>3</actual-notes>")
                      != std::string::npos,
              "MusicXML 四分三连音带 time-modification");
        const size_t tp = tx.find("<duration>320</duration>");
        check(tp != std::string::npos &&
                  tx.find("<type>quarter</type>", tp) != std::string::npos,
              "四分三连音的 <type> 是 quarter（不是 eighth）");

        // ③ 0x58 写在小节线前 1 tick：吸附到 3839→3840，不再截出 1919 tick
        //    的半小节（否则后面每小节都从 3839 起算，音符被拆出 40 tick 残片）。
        MidiData md;
        md.division = 480;
        md.timeSig = TimeSignature{4, 2, true};
        TimeSigPoint t0;
        t0.tick = 0;
        t0.sig = TimeSignature{4, 2, true};
        md.timeSigChanges.push_back(t0);
        TimeSigPoint t1;
        t1.tick = 3839;                        // 差 1 tick
        t1.sig = TimeSignature{5, 4, true};    // 5/16
        md.timeSigChanges.push_back(t1);
        NoteEvent a;
        a.startTicks = 0; a.durationTicks = 1920; a.pitch = 60; a.track = 0;
        NoteEvent b;
        b.startTicks = 1920; b.durationTicks = 1920; b.pitch = 62; b.track = 0;
        md.notes = {a, b};
        const std::vector<TimeSigPoint> mc = meterChangesOf(md);
        check(mc.size() == 1 && mc[0].tick == 3840,
              "写在小节线前 1 tick 的 0x58 被吸附到小节线");
        const BarGrid mg = barGridOf(md);
        check(mg.barSpan(1) == 1920, "第 2 小节仍是完整的 4 拍（不被截短）");

        // ④ 增强 LRC：未闭合的 `<数字…:` 只丢标签本体，后面的正文必须留下。
        std::vector<LyricLine> ll = parseLrcText(
            "[00:01.00]<3 心:跳一下\n[00:03.00]前半<00:03.50后半\n", md, nullptr);
        std::string joined;
        for (const auto& l : ll) joined += l.text;
        check(joined.find("心") != std::string::npos &&
                  joined.find("跳一下") != std::string::npos,
              "`<3 心:跳一下` 整句保留（不再吞成空行），实际: " + joined);
        check(joined.find("后半") != std::string::npos,
              "`前半<00:03.50后半` 的后半句保留，实际: " + joined);

        // ⑤ HTML 小节号自检：跳号必须报出来。
        const std::string badHtml =
            "<div class='track'><div class='staff'>"
            "<span class='measure'><span class='barno'>2</span></span>"
            "<span class='measure'><span class='barno'>3</span></span>"
            "<span class='measure'><span class='barno'>5</span></span>"
            "</div></div>";
        const VerifyReport vr = verifyOutputs("", badHtml, "");
        check(!vr.ok() && vr.htmlChecked, "HTML 小节号跳号被自检抓出");
        const std::string okHtml =
            "<div class='track'><div class='staff'>"
            "<span class='measure'><span class='barno'>2</span></span>"
            "<span class='measure'><span class='barno'>3</span></span>"
            "<span class='measure'><span class='barno'>4</span></span>"
            "</div></div>";
        const VerifyReport vr2 = verifyOutputs("", okHtml, "");
        check(vr2.ok(), "HTML 小节号连续时不误报");

        // ⑤b v1.197.0：单小节曲子按设计不印首节号，HTML 里一个小节号都没有。
        // 旧版照样把「MusicXML 与 HTML 的小节号均连续」印出去——核了个空还
        // 宣称核过（128 份素材里 48 份踩这条）。已核的必须与未核的分开说。
        const std::string oneBarHtml =
            "<div class='track'><div class='staff'>"
            "<span class='measure'><span class='notes'>1</span></span>"
            "</div></div>";
        const VerifyReport vr3 = verifyOutputs("", oneBarHtml, "");
        {
            const std::string rep = formatVerifyReport(vr3, "one.mid");
            check(vr3.ok() && vr3.htmlChecked && vr3.htmlBarnos == 0 &&
                      vr3.htmlTracks == 1,
                  "单小节 HTML 被认成「有谱轨、没有小节号」");
            check(rep.find("HTML 的小节号均连续") == std::string::npos,
                  "没有小节号可核时不许宣称「HTML 的小节号均连续」，实际: " + rep);
            check(rep.find("没有可比对的号") != std::string::npos,
                  "没有小节号可核时要说清未核，实际: " + rep);
        }

        // ⑤c 某条声部行一个小节都没铺出来 = 那一轨的音符无处可写。
        const std::string noBarHtml =
            "<div class='track'><div class='staff'></div></div>";
        const VerifyReport vr4 = verifyOutputs("", noBarHtml, "");
        check(!vr4.ok(), "整条声部行没有小节时自检必须报问题");
        check(formatVerifyReport(vr4, "x.mid").find("一个小节都没铺出来") !=
                  std::string::npos,
              "空声部行的问题文案指向「一个小节都没铺出来」");

        // ⑤d HTML 铺出的小节数不许超过全曲小节数（多铺 = 后面整体错位）。
        {
            MidiData m1;
            m1.division = 480;
            m1.timeSig = TimeSignature{4, 2, true};
            NoteEvent n1;
            n1.startTicks = 0; n1.durationTicks = 1920; n1.pitch = 60; n1.track = 0;
            m1.notes = {n1};
            const std::string x1 = renderMusicXml(m1, estimateKey(m1));
            const std::string twoBarHtml =
                "<div class='track'><div class='staff'>"
                "<span class='measure'></span><span class='measure'></span>"
                "</div></div>";
            const VerifyReport vr5 = verifyOutputs("", twoBarHtml, x1);
            check(!vr5.ok() && formatVerifyReport(vr5, "y.mid").find("多铺出来的小节") !=
                      std::string::npos,
                  "HTML 铺出的小节比全曲多时自检报错");
            const std::string oneBarHtml2 =
                "<div class='track'><div class='staff'>"
                "<span class='measure'></span></div></div>";
            check(verifyOutputs("", oneBarHtml2, x1).ok(),
                  "HTML 小节数等于全曲小节数时不误报");
        }

        // ⑥ 兜底 <type> 也要比附点档：624 tick（1.3 拍）离附点四分更近。
        MidiData dd;
        dd.division = 480;
        dd.timeSig = TimeSignature{4, 2, true};
        NoteEvent dn;
        dn.startTicks = 0; dn.durationTicks = 624; dn.pitch = 60; dn.track = 0;
        dd.notes = {dn};
        const std::string dx = renderMusicXml(dd, estimateKey(dd));
        check(dx.find("<duration>624</duration><tie type=\"start\"/>") !=
                      std::string::npos ||
                  dx.find("<duration>624</duration>") != std::string::npos,
              "624 tick 音符的 duration 保留原值");
        const size_t dp = dx.find("<duration>624</duration>");
        check(dp != std::string::npos &&
                  dx.find("<type>quarter</type><dot/>", dp) != std::string::npos,
              "624 tick（1.3 拍）兜底选附点四分而不是四分");
    }

    std::cout << "\n测试 v1.158.0：非 1/8 拍网格上的音头（休止符只能近似记谱）\n";
    {
        // ① 3.708 拍（1780 tick）的休止不再印成 `0 - - -`（4 拍）。
        // 旧版按最近档上取整，一小节读出 4.25 拍，后面的音头整体被推后。
        MidiData td;
        td.division = 480;
        td.timeSig = TimeSignature{4, 2, true};
        auto addNote = [&](long s, long d, int p) {
            NoteEvent n;
            n.startTicks = s; n.durationTicks = d; n.pitch = p;
            n.track = 0; n.channel = 0;
            td.notes.push_back(n);
        };
        addNote(480 * 4 + 1780, 140, 60);       // 第 2 小节 3.708 拍才进来
        for (int i = 0; i < 8; i++)             // 第 3 小节铺满八分
            addNote(480 * 8 + i * 240, 240, 62 + i);
        std::string tj = formatJianpu(td, estimateKey(td));
        check(tj.find("0 - - - 1=") == std::string::npos,
              "3.708 拍的休止不再印成 4 拍（`0 - - - 1=`），实际: " + tj);
        check(tj.find("0 - - -_ -%%") != std::string::npos,
              "拆成 `0 - - -_ -%%`（3.625 拍）+ 余量留成小洞，实际: " + tj);
        // 没量化时余量正好被下一列吃掉，这一小节仍然精确守恒。
        const TextVerifyReport exact = verifyTextScore(tj, td, false);
        check(exact.ok() && exact.approxGrid.empty(),
              "余量被下一列吸收后仍精确守恒（不报近似）");

        // ② 走过量化（CLI 的真实路径）后 140 tick 被吸成 120，余下的洞
        //    补不上——自检把它记成「只能近似记谱」，不是缺陷。
        MidiData qd = td;
        quantizeTiming(qd);
        const std::string qj = formatJianpu(qd, estimateKey(qd));
        const TextVerifyReport tvr = verifyTextScore(qj, qd, false);
        check(tvr.ok(), "音头不在 1/8 拍网格上时不再判成缺陷（rc 仍为 0）");
        // v1.245.0：这一处的差额本来就逐 tick 对上账，成因是「印不出来的
        // 空档」。旧版量化这条路径先问「方向 + 量级」，把它记成「档位
        // 吸附」；两条路径的归因必须一致（同一条判据、同一个名字）。
        check(tvr.approxHole.size() == 1 && tvr.issues.empty(),
              "该小节进「记谱极限」桶，实际 issues=" +
                  std::to_string(tvr.issues.size()) + " approxHole=" +
                  std::to_string(tvr.approxHole.size()) + " approxGrid=" +
                  std::to_string(tvr.approxGrid.size()));
        const std::string rep = formatTextVerifyReport(tvr, "offgrid.mid");
        check(rep.find("每小节拍数守恒") == std::string::npos,
              "有近似小节时不印「每小节拍数守恒」，实际: " + rep);
        check(rep.find("只能近似记谱") != std::string::npos &&
                  rep.find("印不出来的空档") != std::string::npos,
              "近似提示写明成因（印不出来的空档），实际: " + rep);

        // ③ 印多了永远是缺陷：4/4 的小节印成 4.25 拍必须报，不进近似桶。
        const std::string over =
            "1=C 大调    4/4    声部：X\n"
            "[X] (2 音符)\n"
            "0 - - - 1=  |\n"
            "2 - - -  |\n";
        MidiData od;
        od.division = 480;
        od.timeSig = TimeSignature{4, 2, true};
        auto add2 = [&](long s, long d) {
            NoteEvent n;
            n.startTicks = s; n.durationTicks = d; n.pitch = 60;
            n.track = 0; n.channel = 0;
            od.notes.push_back(n);
        };
        add2(1780, 140);        // 第 1 小节：3.708 拍才进来
        add2(1920, 1920);       // 第 2 小节整小节一个音
        const TextVerifyReport ovr = verifyTextScore(over, od, false);
        check(!ovr.ok(), "一小节印出 4.25 拍仍然报缺陷（印多了不放行）");
        check(ovr.approxGrid.empty(),
              "印多了不进近似桶，实际 approxGrid=" +
                  std::to_string(ovr.approxGrid.size()));

        // ④ 1/8 拍门限：最近档只长出不到 1/8 拍的休止仍记成一列 `0`
        //    （观感优先，误差在记谱精度以内），不拆成 `0_. -%%`。
        MidiData small;
        small.division = 480;
        small.timeSig = TimeSignature{4, 2, true};
        NoteEvent s1;
        s1.startTicks = 0; s1.durationTicks = 120; s1.pitch = 60;
        s1.track = 0; s1.channel = 0;
        NoteEvent s2;
        s2.startTicks = 580; s2.durationTicks = 1340; s2.pitch = 62;
        s2.track = 0; s2.channel = 0;
        small.notes = {s1, s2};
        const std::string sj = formatJianpu(small, estimateKey(small));
        check(sj.find("1= 0 2") != std::string::npos &&
                  sj.find("0_. -%%") == std::string::npos,
              "0.958 拍的休止仍记成一列 `0`（不碎片化），实际: " + sj);

        // ⑤ canNotateExactly 的口径：能一段不差记出来的才为真。
        check(canNotateExactly(480, 480) && canNotateExactly(180, 480) &&
                  canNotateExactly(660, 480),
              "精确档 / 附点十六分 / 可拼段都算「能记出来」");
        check(!canNotateExactly(1780, 480) && !canNotateExactly(400, 480),
              "1780 / 400 tick 拆不干净，算「记不出来」");
    }

    std::cout << "\n测试 v1.160.0：三连音每组独立开合 + 倚音时值计入自检偏差\n";
    {
        auto countSub = [](const std::string& s, const std::string& needle) {
            size_t n = 0, p = 0;
            while ((p = s.find(needle, p)) != std::string::npos) {
                ++n; p += needle.size();
            }
            return n;
        };

        // ① 连续 12 组八分三连音：旧版只开一个巨型 3(...)，中间行丢掉
        //    左括号后被读成 12 拍；新版每组 3 音各自开合。
        MidiData td;
        td.division = 480;
        td.timeSig = TimeSignature{4, 2, true};
        for (int i = 0; i < 36; i++) {
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 90;
            n.pitch = 60 + i % 3;
            n.startTicks = (long)i * 160;
            n.durationTicks = 160;
            td.notes.push_back(n);
        }
        const std::string tj = formatJianpu(td, estimateKey(td));
        check(countSub(tj, "3(") == 12 && countSub(tj, ") ") == 12,
              "12 组三连音各开各合（3( x" + std::to_string(countSub(tj, "3(")) +
                  " / ) x" + std::to_string(countSub(tj, ") ")) + "）");
        check(tj.find("3(1 #1 2 ) 3(") != std::string::npos,
              "相邻两组之间先闭后开，不再合成跨行巨型括号");
        const TextVerifyReport tv = verifyTextScore(tj, td, false);
        check(tv.ok() && tv.issues.empty(),
              "连续三连音的真实输出不再被自检误报拍数缺陷");
        const std::string th = renderHtml(td, estimateKey(td), "t");
        check(countSub(th, "class='trip'") == 12,
              "HTML 同样 12 个「3」标记，与文本谱逐组对齐（实际 " +
                  std::to_string(countSub(th, "class='trip'")) + "）");

        // ② 倚音列占真实 tick 却不在谱面占格：自检必须把 c.dur 记进
        //    期望偏差，否则 4 列主音被读成 3 拍，合法记谱极限被误报为缺陷。
        MidiData gd;
        gd.division = 480;
        gd.timeSig = TimeSignature{4, 2, true};
        for (int k = 0; k < 16; k++) {
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 90;
            if (k < 4) {
                n.pitch = 60; n.startTicks = (long)k * 480;
                n.durationTicks = 480;
                gd.notes.push_back(n);
            } else {
                const long base = 1920 + (long)(k - 4) * 480;
                n.pitch = 61; n.startTicks = base;
                n.durationTicks = 30;                 // 倚音
                gd.notes.push_back(n);
                n.pitch = 62; n.startTicks = base + 60;
                n.durationTicks = 420;                // 主音
                gd.notes.push_back(n);
            }
        }
        const std::string gj = formatJianpu(gd, estimateKey(gd));
        check(countSub(gj, "(#1)2_.") == 12,
              "倚音前缀 (#1) 带升降号时仍逐列写出（x" +
                  std::to_string(countSub(gj, "(#1)2_.")) + "）");
        const TextVerifyReport gr = verifyTextScore(gj, gd, false);
        check(gr.ok() && gr.issues.empty(),
              "倚音+空隙样本的 --verify 不再误报「印出 3 拍 / 应 4 拍」");
        // v1.245.0：这两小节的差额逐 tick 对上账，归「记谱极限」（旧版
        // 量化路径按「方向 + 量级」先判，把它们记成了「档位吸附」）。
        check(gr.approxHole.size() == 2,
              "第 2/3 小节归到记谱极限桶（实际 approxHole=" +
                  std::to_string(gr.approxHole.size()) + " approxGrid=" +
                  std::to_string(gr.approxGrid.size()) + "）");
        const std::string greport = formatTextVerifyReport(gr, "grace.mid");
        check(greport.find("只能近似记谱") != std::string::npos &&
                  greport.find("每小节拍数守恒") == std::string::npos,
              "报告如实分开「精确核过」与「只能近似」");
    }

    std::cout << "\n测试 v1.161.0：三连音组被小节线切开时括号不跨行\n";
    {
        auto countSub = [](const std::string& s, const std::string& needle) {
            size_t n = 0, p = 0;
            while ((p = s.find(needle, p)) != std::string::npos) {
                ++n; p += needle.size();
            }
            return n;
        };
        // 半拍弱起（240 tick）让 4/4 的小节线不再落在 3 音组的边界上：
        // 每组三连音音头在 0,160,320,... 而小节线在 240,2160,...，
        // 于是第 1 组被切成「弱起 2 音 + 次小节开头 1 音」。旧版把
        // `3(` 留在弱起行、`)` 甩到下一行，读者与 --verify 都读不懂，
        // 报「印出 4.667 拍 / 应 4 拍」。修复后换行处先闭合再重开。
        MidiData pd;
        pd.division = 480;
        pd.timeSig = TimeSignature{4, 2, true};
        pd.pickupTicks = 240;                        // 半拍弱起（手动指定）
        for (int i = 0; i < 36; i++) {
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 90;
            n.pitch = 60 + i % 3;
            n.startTicks = (long)i * 160;
            n.durationTicks = 160;
            pd.notes.push_back(n);
        }
        const std::string pj = formatJianpu(pd, estimateKey(pd));
        // 逐行检查：每一行的 3( 与 ) 数量必须相等，括号不跨行。
        bool balanced = true;
        size_t pos = 0;
        while (pos < pj.size()) {
            const size_t e = pj.find('\n', pos);
            const std::string line = pj.substr(pos, e == std::string::npos
                                                  ? std::string::npos : e - pos);
            // 只看真正的三连音谱行（含 3(）；页眉里的 (自动猜测) 不算。
            if (line.find("3(") != std::string::npos) {
                if (countSub(line, "3(") != countSub(line, ")")) balanced = false;
            }
            if (e == std::string::npos) break;
            pos = e + 1;
        }
        check(balanced, "三连音组跨小节线时每行 3( 与 ) 配对（括号不跨行）");
        // v1.240.0：跨过小节线的组不再标三连音，弱起小节里那两颗音改
        // 成按真实 tick 记。旧版印 `3(1 #1 )` = 2/3 拍，可这一小节只有
        // 0.5 拍——跨线那颗在本小节里只剩 80 tick，却按 1/3 拍记账。
        check(pj.find("3(1 #1 )") == std::string::npos &&
                  pj.find("3(2 1 #1 )") != std::string::npos,
              "跨线的小组不再当三连音（越线那颗按真实 tick 记），本小节内的组照旧");
        const TextVerifyReport pr = verifyTextScore(pj, pd, false);
        check(pr.ok() && pr.issues.empty(),
              "半拍弱起+三连音的真实输出不再被自检误报「4.667 拍 / 应 4 拍」");
        // HTML 的「3」标记贴在音符列上，不受文本换行分组影响，仍是 12 组。
        const std::string ph = renderHtml(pd, estimateKey(pd), "p");
        // 12 → 9：三组跨过小节线的组在三端都不再算三连音。文本 / HTML /
        // MusicXML 必须用同一张网格判，否则同一份 MIDI 在三端会分叉。
        check(countSub(ph, "class='trip'") == 9,
              "HTML 三连音标记与文本端同一判据（实际 " +
                  std::to_string(countSub(ph, "class='trip'")) + "）");
    }

    std::cout << "\n测试 v1.183.0：外部歌词时文本谱和弦与 HTML/XML 同一旋律轨\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.trackNames[1] = "Acc";
        d.trackNames[2] = "Vox";
        d.trackNames[3] = "Piano";
        // Acc 音多但出现得晚，不可能被歌词行首对齐；无歌词时它赢。
        const int accPitches[6] = {60, 62, 64, 65, 67, 69};
        for (int i = 0; i < 24; i++) {
            NoteEvent n;
            n.track = 1; n.channel = 0; n.velocity = 90;
            n.pitch = accPitches[i % 6];
            n.startTicks = 4800L + (long)i * 240;
            n.durationTicks = 220;
            d.notes.push_back(n);
        }
        // Vox 音少，但六个音头与 LRC 行首逐一对齐；有歌词时它赢。
        const int voxPitches[6] = {72, 74, 76, 74, 72, 71};
        for (int i = 0; i < 6; i++) {
            NoteEvent n;
            n.track = 2; n.channel = 0; n.velocity = 90;
            n.pitch = voxPitches[i];
            n.startTicks = (long)i * 480;
            n.durationTicks = 440;
            d.notes.push_back(n);
        }
        // Piano 柱式和弦给 detectChords 提供证据。
        const long bases[3] = {0, 960, 1920};
        const int chords[3][3] = {{60, 64, 67}, {55, 59, 62}, {57, 60, 64}};
        for (int b = 0; b < 3; b++) {
            for (int k = 0; k < 3; k++) {
                NoteEvent n;
                n.track = 3; n.channel = 0; n.velocity = 80;
                n.pitch = chords[b][k];
                n.startTicks = bases[b];
                n.durationTicks = 480;
                d.notes.push_back(n);
            }
        }
        std::vector<LyricLine> lines;
        const char* words[6] = {"春", "夏", "秋", "冬", "风", "雨"};
        for (int i = 0; i < 6; i++)
            lines.push_back({(long)i * 480, words[i]});

        const KeyEstimate k = estimateKey(d);
        const std::string plain = formatJianpu(d, k, false, nullptr);
        check(plain.find("[Acc] (24 音符) · 和弦: 3 个") != std::string::npos,
              "无歌词时文本谱和弦标在音符最多的 Acc 轨");
        const std::string withLyrics = formatJianpu(d, k, false, &lines);
        // v1.196.0：声明数改成「Vox 这条谱行真画出去的和弦」= 3。Vox 只唱 2 小节，
        // 第 4 个和弦落在它收尾之后的伴奏区，文本谱按设计不补尾休止，那里不印。
        check(withLyrics.find("[Vox] (6 音符) · 和弦: 3 个") != std::string::npos,
              "外部歌词时文本谱和弦改标在歌词对齐的 Vox 轨，声明数与谱面一致");
        check(withLyrics.find("[Acc] (24 音符) · 和弦") == std::string::npos,
              "外部歌词时文本谱不再把和弦留在 Acc 轨");

        const std::string html = renderHtml(d, k, "t", &lines, false);
        const size_t vh = html.find("<h3>Vox");
        const size_t vhend = html.find("<h3>", vh + 1);
        check(vh != std::string::npos && vhend != std::string::npos &&
                  html.substr(vh, vhend - vh).find("class='chordx'") != std::string::npos,
              "HTML 的和弦标记同样落在 Vox 轨");

        const std::string xml = renderMusicXml(d, k, &lines);
        const size_t p2 = xml.find("<part id=\"P2\">");
        const size_t p3 = xml.find("<part id=\"P3\">");
        check(p2 != std::string::npos && p3 != std::string::npos &&
                  xml.substr(p2, p3 - p2).find("<harmony>") != std::string::npos,
              "MusicXML 的 <harmony> 同样落在 Vox 轨");
    }

    std::cout << "\n测试 v1.185.0：同音不同字与倚音弯音的三端同源\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.trackNames[1] = "Vox";
        auto countSub = [](const std::string& s, const std::string& needle) {
            size_t n = 0, p = 0;
            while ((p = s.find(needle, p)) != std::string::npos) {
                ++n; p += needle.size();
            }
            return n;
        };
        auto addNote = [&](long tick, int pitch) {
            NoteEvent n;
            n.track = 1; n.channel = 0; n.velocity = 90;
            n.pitch = pitch; n.startTicks = tick; n.durationTicks = 480;
            d.notes.push_back(n);
        };
        const int pitches[8] = {60, 60, 62, 64, 65, 67, 69, 71};
        const char* words[8] = {"甲", "乙", "丙", "丁", "戊", "己", "庚", "辛"};
        for (int i = 0; i < 8; i++) {
            addNote((long)i * 480, pitches[i]);
            d.midiLyrics.push_back({(long)i * 480, words[i], 1});
        }
        KeyEstimate k;
        k.tonicPitchClass = 0; k.isMajor = true; k.fifthsHint = 0;
        const std::string txt = formatJianpu(d, k, false, nullptr);
        check(txt.find("1 1 2 3") != std::string::npos,
              "同音不同字时文本谱保留两次起音");
        check(txt.find("1 - 2 3") == std::string::npos,
              "同音不同字不再被文本谱并成一颗长音");
        const std::string html = renderHtml(d, k, "t");
        check(countSub(html, "<span class='lyric'>甲</span>") == 1 &&
                  countSub(html, "<span class='lyric'>乙</span>") == 1,
              "HTML 的两个字仍各挂各的音头");
        const std::string xml = renderMusicXml(d, k);
        check(countSub(xml, "<text>甲</text>") == 1 &&
                  countSub(xml, "<text>乙</text>") == 1,
              "MusicXML 的两个字仍各挂各的音头");
        MidiData plain = d;
        plain.midiLyrics.clear();
        const std::string merged = formatJianpu(plain, k, false, nullptr);
        check(merged.find("1 - 2 3") != std::string::npos,
              "没有歌词的同音相邻仍照旧合并（零回归）");
    }
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.trackNames[1] = "Mel";
        auto countSub = [](const std::string& s, const std::string& needle) {
            size_t n = 0, p = 0;
            while ((p = s.find(needle, p)) != std::string::npos) {
                ++n; p += needle.size();
            }
            return n;
        };
        auto addNote = [&](long tick, int pitch, long dur) {
            NoteEvent n;
            n.track = 1; n.channel = 0; n.velocity = 90;
            n.pitch = pitch; n.startTicks = tick; n.durationTicks = dur;
            d.notes.push_back(n);
        };
        addNote(20, 62, 40);    // D4 倚音
        addNote(41, 60, 480);   // C4 主音
        const int tail[6] = {64, 65, 67, 69, 71, 72};
        for (int i = 0; i < 6; i++)
            addNote((long)(i + 2) * 480, tail[i], 480);
        PitchBendPoint pb;
        pb.tick = 20; pb.value = 16383; pb.channel = 0; pb.range = 2.0;
        d.pitchBends.push_back(pb);
        const KeyEstimate k = estimateKey(d);
        const std::string txt = formatJianpu(d, k, false, nullptr);
        check(txt.find("(3)") != std::string::npos &&
                  txt.find("(2)") == std::string::npos,
              "满弯音下文本谱倚音写弯后音高 E（3），不是裸 D（2）");
        const std::string html = renderHtml(d, k, "t");
        check(countSub(html, "<span class='grace'>3</span>") == 1,
              "HTML 倚音列同样写弯后音高");
        const std::string xml = renderMusicXml(d, k);
        check(xml.find("<grace/><pitch><step>E</step>") != std::string::npos,
              "MusicXML 倚音仍是弯后 E，与文本/HTML 同高");
        MidiData noBend = d;
        noBend.pitchBends.clear();
        const std::string plain = formatJianpu(noBend, estimateKey(noBend), false, nullptr);
        check(plain.find("(2)") != std::string::npos,
              "无弯音时倚音仍写裸 D，零回归");
    }

    // v1.213.0：倚音的弯音必须取它自己的发声区间。旧版用主音前的
    // [mainTick-div/16, mainTick] 猜，把倚音结束后才落下的弯音算到倚音头上，
    // 三端谱面写 E4 而试听播放 D4。
    std::cout << "\n测试 v1.213.0：倚音自己的弯音窗口\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.trackNames[1] = "Mel";
        auto addNote = [&](long tick, int pitch, long dur) {
            NoteEvent n;
            n.track = 1; n.channel = 0; n.velocity = 90;
            n.pitch = pitch; n.startTicks = tick; n.durationTicks = dur;
            d.notes.push_back(n);
        };
        addNote(20, 62, 40);    // D4 倚音，[20,60)
        addNote(70, 60, 480);   // C4 主音，gap = 10（合法倚音）
        const int tail[6] = {64, 65, 67, 69, 71, 72};
        for (int i = 0; i < 6; i++)
            addNote((long)(i + 2) * 480, tail[i], 480);
        PitchBendPoint pb;
        pb.tick = 65; pb.value = 16383; pb.channel = 0; pb.range = 2.0;
        d.pitchBends.push_back(pb);   // 倚音放完后才推满弯音

        ExpressionMap em(d);
        const NoteExpression ne = em.noteAt(70, 0);
        check(ne.hasGrace() && ne.graceTicks == 20 && ne.graceTicksEnd == 60,
              "倚音记下自己的起止 tick（20~60），不借主音窗口");
        check(correctedGracePitch(ne, d, 0) == 62,
              "倚音结束后的弯音不算在倚音上（仍是 D4/62）");

        const KeyEstimate k = estimateKey(d);
        const std::string txt = formatJianpu(d, k, false, nullptr);
        check(txt.find("(2)") != std::string::npos &&
                  txt.find("(3)") == std::string::npos,
              "文本谱倚音写裸 D（2），与试听一致");
        const std::string html = renderHtml(d, k, "t");
        check(html.find("<span class='grace'>2</span>") != std::string::npos &&
                  html.find("<span class='grace'>3</span>") == std::string::npos,
              "HTML 倚音列同样是裸 D");
        const std::string xml = renderMusicXml(d, k);
        check(xml.find("<grace/><pitch><step>D</step>") != std::string::npos &&
                  xml.find("<grace/><pitch><step>E</step>") == std::string::npos,
              "MusicXML 倚音也是 D，三端不再与试听分叉");

        MidiData during = d;
        during.pitchBends[0].tick = 30;   // 弯音落在倚音发声期间
        ExpressionMap em2(during);
        check(correctedGracePitch(em2.noteAt(70, 0), during, 0) == 64,
              "弯音落在倚音自己区间内仍算数（E4/64）");
    }

    std::cout << "\n测试 v1.186.0：外部歌词改选旋律轨后和弦检测同步排除人声\n";
    {
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        auto addNote = [&](int track, long tick, int pitch, long dur) {
            NoteEvent n;
            n.track = track; n.channel = 0; n.velocity = 80;
            n.pitch = pitch; n.startTicks = tick; n.durationTicks = dur;
            d.notes.push_back(n);
        };
        // Acc：24 个 C/E/G，从第 3 小节才进；无歌词时它音符最多，是旧旋律轨。
        const int accPitches[3] = {60, 64, 67};
        for (int i = 0; i < 24; i++)
            addNote(1, 4800L + (long)i * 240, accPitches[i % 3], 200);
        // Vox：六个 F#，与 LRC 行首对齐；贴歌词后它成为旋律轨。
        for (int i = 0; i < 6; i++) addNote(2, (long)i * 480, 66, 400);
        // Piano：C / F / G / C 四个柱式和弦。
        const long bases[4] = {0, 960, 1920, 2880};
        const int chords[4][3] = {{60, 64, 67}, {65, 69, 72},
                                  {55, 59, 62}, {60, 64, 67}};
        for (int b = 0; b < 4; b++)
            for (int k = 0; k < 3; k++)
                addNote(3, bases[b], chords[b][k], 480);

        std::vector<LyricLine> lines;
        for (int i = 0; i < 6; i++) lines.push_back({(long)i * 480, "词"});
        KeyEstimate k;
        k.tonicPitchClass = 0; k.isMajor = true; k.fifthsHint = 0;

        auto namesOf = [](const std::vector<ChordMark>& cs) {
            std::string s;
            for (const auto& c : cs) s += c.name + ";";
            return s;
        };
        const std::string plain = namesOf(detectChords(d, k));
        const std::string withLyrics = namesOf(detectChords(d, k, &lines));
        check(plain.find("F#dim") != std::string::npos,
              "无歌词时旧旋律轨 Acc 被排除，人声 F# 仍参与和声（F#dim）");
        check(withLyrics.find("F#dim") == std::string::npos,
              "外部歌词改选 Vox 后和弦检测排除人声，F#dim 消失");
        check(withLyrics.find("C;") != std::string::npos &&
                  withLyrics.find("F;") != std::string::npos &&
                  withLyrics.find("G;") != std::string::npos,
              "排除人声后和弦恢复为 C / F / G");
    }

    std::cout << "\n测试 v1.187.0：量化合并音头后歌词落位数必须跟着变\n";
    {
        // 网页的歌词体检过去只落渲染开关、不落 quantizeTiming，于是它按
        // 「未量化」的 6 个音头报「挂上 6 字」，而同页谱面按量化后的 5 个
        // 音头只印得出 5 个字。这里把两条口径都摊开：量化确实会合并音头，
        // 落字数也必须跟着降。
        auto build = []() {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 2, true};
            const long ticks[6] = {0, 240, 246, 480, 720, 960};
            const int pitches[6] = {60, 64, 67, 62, 65, 69};
            const long durs[6] = {240, 240, 234, 240, 240, 960};
            for (int i = 0; i < 6; i++) {
                NoteEvent n;
                n.track = 1; n.channel = 0; n.velocity = 0x5A;
                n.pitch = pitches[i];
                n.startTicks = ticks[i];
                n.durationTicks = durs[i];
                d.notes.push_back(n);
            }
            return d;
        };
        auto uniqueOnsets = [](const MidiData& d) {
            std::set<long> s;
            for (const auto& n : d.notes) s.insert(n.startTicks);
            return s.size();
        };
        std::vector<LyricLine> lines;
        lines.push_back({0, "一二三四五六"});   // 一行六字，正好用满未量化的音头

        MidiData raw = build();
        const LyricAssignment a0 = assignLyrics(raw, lines, 1);
        MidiData q = build();
        const QuantizeReport rep = quantizeTiming(q);
        const LyricAssignment a1 = assignLyrics(q, lines, 1);

        check(uniqueOnsets(raw) == 6, "素材未量化时有 6 个唯一音头");
        check(uniqueOnsets(q) == 5, "量化后 246 与 240 并入同一格，唯一音头降到 5");
        check(rep.adjusted >= 2, "量化报告如实记下被挪动的音符数");
        check(a0.charsPlaced == 6, "未量化：六个字全部挂上");
        check(a1.charsPlaced == 5, "量化后只挂得上 5 字");
        check(a1.charsTotal == 6, "挂不上的第 6 个字必须记进 charsTotal，不许静默吞掉");
        check(a1.charsSkipped() == 1, "charsSkipped() 报出那 1 个字");
    }

    std::cout << "\n测试 v1.190.0：同轨复调三连音 MusicXML 必须逐声部检测\n";
    {
        auto countSub = [](const std::string& s, const std::string& needle) {
            size_t n = 0, p = 0;
            while ((p = s.find(needle, p)) != std::string::npos) {
                ++n; p += needle.size();
            }
            return n;
        };
        // 同轨两声部：声部 A 三连音 t=0/160/320；声部 B 长音 t=0/320/640，
        // 音头 320 插进三连音组，整轨相邻三音不再首尾相接。整轨检测会把第一组
        // 写成附点十六分；逐声部检测两组都能标成 3:2 time-modification。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        auto addN = [&](int ch, int pitch, long start, long dur) {
            NoteEvent n;
            n.track = 1; n.channel = ch; n.velocity = 0x5A;
            n.pitch = pitch; n.startTicks = start; n.durationTicks = dur;
            d.notes.push_back(n);
        };
        addN(0, 72, 0, 160); addN(0, 74, 160, 160); addN(0, 76, 320, 160);
        addN(1, 60, 0, 480); addN(1, 62, 320, 480); addN(1, 64, 640, 480);
        addN(0, 77, 1440, 160); addN(0, 79, 1600, 160); addN(0, 81, 1760, 160);
        for (int i = 0; i < 8; i++) addN(2, 48 + (i % 3) * 4, i * 480, 480);
        const KeyEstimate key = estimateKey(d);

        const std::string xml = renderMusicXml(d, key);
        check(countSub(xml, "<time-modification>") == 6,
              "两组复调三连音都写 time-modification（实际 " +
                  std::to_string(countSub(xml, "<time-modification>")) + "）");
        check(countSub(xml, "<type>16th</type><dot/>") == 0,
              "第一组不再被写成附点十六分");
        check(countSub(xml, "<voice>1</voice>") > 0 &&
                  countSub(xml, "<voice>2</voice>") > 0,
              "两个声部各自成 <voice>");
        const std::string tj = formatJianpu(d, key);
        check(countSub(tj, "3(") == 2,
              "文本谱仍是两组 3(...)（三端同源）");
        const std::string th = renderHtml(d, key, "t");
        check(countSub(th, "class='trip'") == 2,
              "HTML 仍是两组三连音标记（三端同源）");
    }

    std::cout << "\n测试 v1.191.0/v1.192.0：外部歌词让位提示 CLI/网页共用同一句，"
                 "按轨选择时不再建议「选回自动」\n";
    {
        MidiData d;
        d.division = 480;
        LyricEvent evIn;
        evIn.tick = 0; evIn.text = "内置"; evIn.track = 1;
        d.midiLyrics.push_back(evIn);
        const std::string phrase = "外部歌词优先，MIDI 内置歌词已让位";
        check(externalLyricYieldHint(d) == phrase,
              "文件带内置歌词时给出让位说明（与 CLI 逐字相同）");
        MidiData off = d;
        off.midiLyrics.clear();   // 模拟 --no-midi-lyrics / 网页关内置歌词
        check(externalLyricYieldHint(off).empty(),
              "关掉内置歌词后不再声称有词让位");
        MidiData none;
        check(externalLyricYieldHint(none).empty(),
              "文件本来无词时不说让位");
    }

    std::cout << "\n测试 v1.204.0：MusicXML 的两条 XSD 硬约束（<extend> 内容模型、"
                 "<octave> 取值 0~9）\n";
    {
        // 取证：用官方 musicxml.xsd（w3c/musicxml）+ lxml 逐份校验 130 份素材，
        // 4 份被判非法，两类原因——一字多音的延续音写成
        // <syllabic>end</syllabic><extend/>，以及 MIDI 0~11 写成 <octave>-1</octave>。
        // MuseScore 两种都容忍，所以只看「我这儿能打开」发现不了。
        auto countSub = [](const std::string& s, const std::string& needle) {
            size_t n = 0, p = 0;
            while ((p = s.find(needle, p)) != std::string::npos) { ++n; p += needle.size(); }
            return n;
        };

        // ---- 1. <octave>：MIDI 音高 0~11 在格式里表示不了，按整八度折回 ----
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        NoteEvent n;
        n.track = 1; n.channel = 0; n.durationTicks = 480;
        const int kPitches[4] = {0, 11, 12, 60};   // C-1, B-1, C0, C4
        for (int i = 0; i < 4; i++) {
            n.startTicks = (long)i * 480;
            n.pitch = kPitches[i];
            d.notes.push_back(n);
        }
        int folded = -1;
        const std::string mx = renderMusicXml(d, estimateKey(d), nullptr, &folded);
        check(mx.find("<pitch><step>C</step><octave>0</octave></pitch>")
                  != std::string::npos,
              "pitch 0 折成 C0（旧写法 <octave>-1</octave> 越过 XSD 的 0 下界）");
        check(mx.find("<octave>-1</octave>") == std::string::npos,
              "整份文档里再没有负的 <octave>");
        check(folded == 2, "只折低于 C0 的两个音（0 与 11），C0/C4 原样（folded="
                               + std::to_string(folded) + "）");
        check(mx.find("<pitch><step>B</step><octave>0</octave></pitch>")
                  != std::string::npos,
              "音高 11（B-1）折成 B0，音级不变");
        check(mx.find("<pitch><step>C</step><octave>4</octave></pitch>")
                  != std::string::npos,
              "正常音域里的 C4 不受影响");

        // ---- 2. <lyric>：<extend/> 独占时不能再带 <syllabic> ----
        // 6 个音、2 个字 -> 每字拖 3 个音：首音 text，中间音 <extend/>，
        // 末音 <extend type="stop"/>，两条分支都要覆盖到。
        MidiData ld;
        ld.division = 480;
        ld.timeSig.valid = true;
        NoteEvent m;
        m.track = 1; m.channel = 0; m.durationTicks = 480;
        for (int i = 0; i < 6; i++) {
            m.startTicks = (long)i * 480;
            m.pitch = 60 + i;
            ld.notes.push_back(m);
        }
        std::vector<LyricLine> lines = {{0, "一"}, {1440, "二"}};
        const std::string lx = renderMusicXml(ld, estimateKey(ld), &lines);
        check(lx.find("<syllabic>begin</syllabic><text>一</text>")
                  != std::string::npos,
              "一字多音的首音仍写 syllabic=begin + <text>");
        check(countSub(lx, "<lyric number=\"1\"><extend/></lyric>") == 2,
              "中间音的 <extend/> 独占（不带 syllabic）");
        check(countSub(lx, "<lyric number=\"1\"><extend type=\"stop\"/></lyric>") == 2,
              "末音的 <extend type=\"stop\"/> 独占");
        check(lx.find("<syllabic>end</syllabic><extend") == std::string::npos
                  && lx.find("<syllabic>middle</syllabic><extend") == std::string::npos,
              "XSD 里没有「syllabic + extend 而无 text」这条组合（旧写法整份非法）");
        check(countSub(lx, "<slur type=\"start\"") == 2
                  && countSub(lx, "<slur type=\"stop\"") == 2,
              "slur 起止仍是各 2 个，起止配对没被改坏");

        // ---- 3. 自检要能当场照出这两类写法（用户的 MIDI 也享受得到）----
        auto hasIssue = [](const VerifyReport& r, const char* needle) {
            for (const auto& it : r.issues)
                if (it.what.find(needle) != std::string::npos) return true;
            return false;
        };
        check(verifyOutputs("", "", lx).ok(), "新写法本身通过自检");
        std::string badOct = lx;
        const size_t op = badOct.find("<octave>4</octave>");
        check(op != std::string::npos, "样本里能找到一处合法 <octave> 做替换");
        if (op != std::string::npos) {
            badOct.replace(op, std::string("<octave>4</octave>").size(),
                           "<octave>-1</octave>");
            const VerifyReport r = verifyOutputs("", "", badOct);
            check(!r.ok() && hasIssue(r, "<octave>"),
                  "自检报出越界的 <octave>（旧实现照单放行）");
        }
        std::string badLyric = lx;
        const size_t lp = badLyric.find("<lyric number=\"1\"><extend type=\"stop\"/>");
        check(lp != std::string::npos, "样本里能找到一处延续音歌词做替换");
        if (lp != std::string::npos) {
            badLyric.replace(lp,
                             std::string("<lyric number=\"1\"><extend type=\"stop\"/>").size(),
                             "<lyric number=\"1\"><syllabic>end</syllabic><extend/></lyric>");
            const VerifyReport r = verifyOutputs("", "", badLyric);
            check(!r.ok() && hasIssue(r, "<syllabic>"),
                  "自检报出「有 syllabic 没 text」的 <lyric>");
        }
    }

    std::cout << "\n测试 MusicXML 大谱表声部号跨谱表冲突 (v1.206.0)\n";
    {
        auto countSub = [](const std::string& s, const std::string& needle) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(needle, pos)) != std::string::npos) {
                n++; pos += needle.size();
            }
            return n;
        };
        const KeyEstimate key{0, true};

        // 单声部钢琴，音高在 C2/C6 之间来回跳：同一原始 voice 同时落在
        // 上下两行谱。旧版两行都写 <voice>1</voice>，backup 回退后两条
        // 时间线共用一个声部号；现在下行谱换独立号。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Piano";
        d.channelProgram[0] = 0;
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 90; n.durationTicks = 480;
        const int pitches[4] = {72, 36, 84, 48};
        for (int i = 0; i < 4; i++) {
            n.pitch = pitches[i]; n.startTicks = (long)i * 480;
            d.notes.push_back(n);
        }
        const std::string xml = renderMusicXml(d, key);
        check(xml.find("<staves>2</staves>") != std::string::npos,
              "跨中音 C 的宽音域钢琴判成大谱表");
        check(countSub(xml, "<voice>2</voice><type>quarter</type><staff>2</staff>") == 4,
              "下行谱的四个音都写 <voice>2</voice>");
        check(countSub(xml, "<voice>1</voice><type>quarter</type><staff>1</staff>") == 4,
              "上行谱仍写 <voice>1</voice>（含休止）");
        check(xml.find("<voice>1</voice><type>quarter</type><staff>2</staff>")
                  == std::string::npos,
              "上行谱的声部号不再串到下行谱");
        check(verifyOutputs("", "", xml).ok(), "修复后的 MusicXML 通过 --verify");

        // 把下行谱的号改回 1，自检必须当场照出来——判据是从生成好的
        // 文本重扫，而不是复用 writer 的中间量。
        std::string bad = xml;
        const std::string from = "<voice>2</voice><type>quarter</type><staff>2</staff>";
        const std::string to = "<voice>1</voice><type>quarter</type><staff>2</staff>";
        size_t p = 0;
        while ((p = bad.find(from, p)) != std::string::npos) {
            bad.replace(p, from.size(), to); p += to.size();
        }
        const VerifyReport r = verifyOutputs("", "", bad);
        check(!r.ok(), "旧写法（两行谱同用 voice 1）被自检判红");
        bool hit = false;
        for (const auto& it : r.issues)
            if (it.what.find("同一小节里同时写在两行谱上") != std::string::npos)
                hit = true;
        check(hit, "自检明确指出 voice 同时写在两行谱上");

        // 单谱表不受影响：非键盘音色即使音域宽也保持单 voice。
        MidiData v = d;
        v.trackNames[0] = "Violin"; v.channelProgram[0] = 40;
        const std::string vx = renderMusicXml(v, key);
        check(vx.find("<staves>") == std::string::npos
              && vx.find("<staff>") == std::string::npos,
              "非键盘音色不排大谱表、不引入 voice 2");
        check(vx.find("<voice>2</voice>") == std::string::npos,
              "单谱表输出不出现额外的声部号");

        // 小节内休止也要按谱表沿用各自的声部号：低音谱表那段空白不能
        // 写成 voice 1，否则又和上行谱的时间线并成一条。
        MidiData e = d;
        e.notes.clear();
        n.pitch = 84; n.startTicks = 0; n.durationTicks = 480;
        e.notes.push_back(n);
        n.pitch = 36; n.startTicks = 480; n.durationTicks = 480;
        e.notes.push_back(n);
        // 第 4 小节留一颗音，第 2/3 小节就会由「补齐中间空小节」补成整小节休止。
        n.pitch = 84; n.startTicks = 3840; n.durationTicks = 480;
        e.notes.push_back(n);
        const std::string ex = renderMusicXml(e, key);
        check(ex.find("<voice>2</voice><type>quarter</type><staff>2</staff>")
                  != std::string::npos
              && ex.find("<voice>1</voice><type>quarter</type><staff>2</staff>")
                     == std::string::npos,
              "低音谱表的休止也写独立声部号，不与上行谱并线");
    }

    // ---- v1.207 大谱表多声部的方向记号 <voice> 必须跟对下行谱 ----
    std::cout << "\n测试 MusicXML 大谱表方向记号声部号 (v1.207.0)\n";
    {
        auto measureBody = [](const std::string& xml, int num) {
            const std::string tag = "<measure number=\"" + std::to_string(num) + "\">";
            const size_t a = xml.find(tag);
            if (a == std::string::npos) return std::string();
            const size_t b = xml.find("</measure>", a);
            return xml.substr(a, b == std::string::npos ? std::string::npos : b - a);
        };
        const KeyEstimate kx{0, true};
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Piano";
        d.channelProgram[0] = 0;
        NoteEvent n;
        n.track = 0; n.velocity = 90;
        // 声部 0（lane 0，ch0）：四分序列跨中音 C，第 2 小节开头就是低音 36。
        // 这些音互不重叠，全进 lane 0；v1.206 会给它的下行谱另分配 voice 号。
        n.channel = 0; n.durationTicks = 480;
        const int seq0[8] = {84, 36, 84, 36, 36, 84, 36, 84};
        for (int i = 0; i < 8; i++) {
            n.pitch = seq0[i]; n.startTicks = (long)i * 480;
            d.notes.push_back(n);
        }
        // 声部 1（lane 1，ch1）：一条长音与声部 0 全程交叠，把声部数撑到 2。
        n.channel = 1; n.pitch = 60; n.startTicks = 0; n.durationTicks = 3840;
        d.notes.push_back(n);
        // 力度写在声部 0 的通道 0：第 2 小节开头 tick 1920 落在下行谱。
        d.dynamics.push_back({0, 60, 0});
        d.dynamics.push_back({1920, 100, 0});

        const std::string xml = renderMusicXml(d, kx);
        const std::string m2 = measureBody(xml, 2);
        check(xml.find("<staves>2</staves>") != std::string::npos,
              "跨中音 C 的多声部钢琴判成大谱表");
        check(m2.find("<voice>3</voice>\n        <staff>2</staff>")
                  != std::string::npos,
              "力度记号的 voice 号跟随下行谱音符（voice 3 / staff 2）");
        check(m2.find("<voice>1</voice>\n        <staff>2</staff>")
                  == std::string::npos,
              "力度记号不再写上行谱的 voice 1 到下行谱上");
        check(verifyOutputs("", "", xml).ok(),
              "修复后的 MusicXML 通过 --verify");

        // 把方向记号的 voice 改回旧口径 v+1，自检必须当场照出来。
        std::string bad = xml;
        const std::string from = "<voice>3</voice>\n        <staff>2</staff>";
        const std::string to = "<voice>1</voice>\n        <staff>2</staff>";
        size_t p = bad.find(from);
        if (p != std::string::npos) bad.replace(p, from.size(), to);
        const VerifyReport r = verifyOutputs("", "", bad);
        check(!r.ok(), "旧写法（记号 voice 落在空时间线）被自检判红");
        bool hit = false;
        for (const auto& it : r.issues)
            if (it.what.find("记号落在空时间线上") != std::string::npos)
                hit = true;
        check(hit, "自检明确指出方向记号的声部号没有对应音符");
    }

    // ---- v1.208 PPQ 不被 24 整除时，音头吸附不许逐拍累积相位差 ----
    std::cout << "\n测试 PPQ 非 24 整数倍的音头吸附 (v1.208.0)\n";
    {
        const KeyEstimate kc{0, true};
        auto countSub = [](const std::string& s, const std::string& needle) {
            size_t n = 0, p = 0;
            while ((p = s.find(needle, p)) != std::string::npos) { ++n; p += needle.size(); }
            return n;
        };
        // 1024 与 1000（SMPTE 25fps×80 在 ♩=120 折算出的每拍 tick）都不被 24
        // 整除：grid = div/24 是截断值，24 格拼不回一拍。旧实现对 tick 取模，
        // 每拍留下 (div-24*grid)/24 tick 的单向误差，八个四分音符走完两小节
        // 就被推歪上百 tick，量化器把歪出的交叠当成复调证据，一条单旋律被
        // 拆成两个声部、时值碎成 1034/6/20/26 这种记不出来的数。
        for (int div : {1024, 1000}) {
            const std::string tag = "div=" + std::to_string(div);
            MidiData d;
            d.division = div;
            d.timeSig = TimeSignature{4, 2, true};
            d.trackNames[0] = "PPQ";
            const int scale[8] = {60, 62, 64, 65, 67, 69, 71, 72};
            for (int i = 0; i < 8; i++) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.velocity = 90;
                n.pitch = scale[i];
                n.startTicks = (long)i * div;
                n.durationTicks = div;
                d.notes.push_back(n);
            }
            const QuantizeReport rep = quantizeTiming(d);
            check(rep.adjusted == 0,
                  tag + " 的整拍音头不被量化器推动，实际修正 " +
                      std::to_string(rep.adjusted));

            bool intact = d.notes.size() == 8;
            for (size_t i = 0; i < d.notes.size(); i++)
                if (d.notes[i].startTicks != (long)i * div ||
                    d.notes[i].durationTicks != div)
                    intact = false;
            check(intact, tag + " 的八个四分音符位置与时值原样保留");

            const std::string jp = formatJianpu(d, kc);
            check(jp.find("1 2 3 4  |") != std::string::npos &&
                      jp.find("5 6 7 1'  |") != std::string::npos,
                  tag + " 的文本谱是两小节直排四分音符：" + jp);
            check(jp.find("声部2") == std::string::npos,
                  tag + " 的单旋律不被拆成两个声部");

            const std::string xml = renderMusicXml(d, kc);
            check(countSub(xml, "<type>quarter</type>") == 8,
                  tag + " 的 MusicXML 写出 8 个四分音符，实际 " +
                      std::to_string(countSub(xml, "<type>quarter</type>")));
            check(xml.find("<rest/>") == std::string::npos,
                  tag + " 的 MusicXML 不补出虚假休止符");
        }

        // 反向约束：离拍 10 tick 的音头仍要吸回拍上，而且误差不跨拍累积
        // （按拍换算后每拍都从整拍重新起算，不会像逐拍取模那样越走越偏）。
        MidiData e;
        e.division = 1024;
        e.timeSig = TimeSignature{4, 2, true};
        e.trackNames[0] = "PPQ";
        for (int i = 0; i < 8; i++) {
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 90;
            n.pitch = 60 + 2 * i;
            n.startTicks = (long)i * 1024 + 10;
            n.durationTicks = 1004;
            e.notes.push_back(n);
        }
        quantizeTiming(e);
        bool snapped = e.notes.size() == 8;
        for (size_t i = 0; i < e.notes.size(); i++)
            if (e.notes[i].startTicks != (long)i * 1024) snapped = false;
        check(snapped, "离拍 10 tick 的音头吸回整拍，不出现逐拍漂移");
    }

    std::cout << "\n测试 v1.225.0：文本谱自检的近似豁免必须同向，三连音小节不给豁免\n";
    {
        // 共用一份 MIDI：第 1 小节里有一处 216 tick 的空档（短于半拍印不出
        // 休止符）与 24 tick 的时值余量，列级模型算出的期望偏差是 +240 tick
        // ——「writer 会少印 240 tick」。第 2 小节整节一个音，偏差恒 0。
        MidiData od;
        od.division = 480;
        od.timeSig = TimeSignature{4, 2, true};
        auto addN = [&](long s, long d, int p) {
            NoteEvent n;
            n.startTicks = s; n.durationTicks = d; n.pitch = p;
            n.track = 0; n.channel = 0;
            od.notes.push_back(n);
        };
        addN(0, 240, 60);      // 0 .. 240
        addN(456, 1464, 62);   // 空档 216 tick(< 半拍) = 必然的洞
        addN(1920, 1920, 64);  // 第 2 小节整节

        // ① 同向：谱面印 3.75 拍（少 0.25 = 120 tick），方向与期望偏差一致
        //    → 按设计进「近似记谱」桶，不是缺陷。
        const std::string under =
            "1=C 大调    4/4    声部：X\n"
            "[X] (3 音符)\n"
            "0 - - 1_.  |\n"
            "2 - - -  |\n";
        const TextVerifyReport rUnder = verifyTextScore(under, od, false);
        check(rUnder.ok() && rUnder.issues.empty() && rUnder.approxGrid.size() == 1,
              "印少的量与期望偏差同向时进近似桶，实际 issues=" +
                  std::to_string(rUnder.issues.size()) + " approxGrid=" +
                  std::to_string(rUnder.approxGrid.size()));

        // ② 反号：谱面印 4.25 拍（多 0.25），量级同样落在 allowance 之内，
        //    但方向反了 —— 模型说少印、谱面却多印，是分叉不是记谱极限。
        //    v1.225.0 之前对 devByBar 取绝对值，这里会印「这是记谱精度本身
        //    的极限，不是缺陷」并 rc=0（.probe/v1225 实测）。
        const std::string over =
            "1=C 大调    4/4    声部：X\n"
            "[X] (3 音符)\n"
            "0 - - - 1=  |\n"
            "2 - - -  |\n";
        const TextVerifyReport rOver = verifyTextScore(over, od, false);
        check(!rOver.ok() && rOver.issues.size() == 1 && rOver.approxGrid.empty(),
              "印多了（4/4 印成 4.25 拍）必须报缺陷，实际 issues=" +
                  std::to_string(rOver.issues.size()) + " approxGrid=" +
                  std::to_string(rOver.approxGrid.size()));
        const std::string overRep = formatTextVerifyReport(rOver, "over.mid");
        check(overRep.find("只能近似记谱") == std::string::npos &&
                  overRep.find("记谱精度本身的极限") == std::string::npos,
              "印多了不能印成「记谱极限」，实际: " + overRep);

        // ③ 三连音小节不给近似豁免：6 颗四分三连音（320 tick，整 4 拍）被
        //    写成「两组三连音 + 一个四分音符」。主口径算 3 拍、2/3 口径算 5
        //    拍，都不等于 4；期望偏差 +960 tick 比 deficit 480 还大，方向和
        //    量级都够，唯一能拦住它的就是 PrintedBar::triplet。
        MidiData td;
        td.division = 480;
        td.timeSig = TimeSignature{4, 2, true};
        auto addT = [&](long s, long d, int p) {
            NoteEvent n;
            n.startTicks = s; n.durationTicks = d; n.pitch = p;
            n.track = 0; n.channel = 0;
            td.notes.push_back(n);
        };
        for (int i = 0; i < 6; i++) addT(i * 320L, 320, 60 + i);
        addT(1920, 1920, 72);
        const std::string trip =
            "1=C 大调    4/4    声部：X\n"
            "[X] (7 音符)\n"
            "3(1 1 1 ) 3(1 1 1 ) 1  |\n"
            "2 - - -  |\n";
        const TextVerifyReport rTrip = verifyTextScore(trip, td, false);
        check(!rTrip.ok() && rTrip.issues.size() == 1 && rTrip.approxGrid.empty(),
              "三连音小节印错必须报缺陷（v1.158.0 的规矩在 v1.159.0 丢过读者），"
              "实际 issues=" + std::to_string(rTrip.issues.size()) +
                  " approxGrid=" + std::to_string(rTrip.approxGrid.size()));

        // ④ 三连音判据读的是**去掉 [..] 标记之后**的内容：段落名里的 `3(`
        //    不是三连音，不能被当成「不给豁免」的理由。同一份谱面加上
        //    `[第3(段)]` 后仍应进近似桶（与 ① 同一结论）。
        const std::string marked =
            "1=C 大调    4/4    声部：X\n"
            "[X] (3 音符)\n"
            "[第3(段)] 0 - - 1_.  |\n"
            "2 - - -  |\n";
        const TextVerifyReport rMark = verifyTextScore(marked, od, false);
        check(rMark.ok() && rMark.approxGrid.size() == 1,
              "标记里的 `3(` 不算三连音，实际 issues=" +
                  std::to_string(rMark.issues.size()) + " approxGrid=" +
                  std::to_string(rMark.approxGrid.size()));
    }

    std::cout << "\n测试 v1.232.0：写不出休止符的空档（记谱极限，不是谱面错）\n";
    {
        auto addQ = [](MidiData& d, long s, long dur, int p) {
            NoteEvent n;
            n.startTicks = s; n.durationTicks = dur; n.pitch = p;
            n.track = 0; n.channel = 0;
            d.notes.push_back(n);
        };
        // 三小节 4/4 单声部。第 2 小节 60 tick（1/8 拍）才进来——不足半拍
        // 的空档一律不记休止符，那 60 tick 既没有音也没有休止符，这一小节
        // 必然短一截。旧版对**三连音小节**整类不给近似豁免（理由本来没错：
        // 3(...) 的音头就在 1/3 拍网格上），于是「人性化音头 + 三连音」的
        // 合法 MIDI 被判不守恒、退出码 5，谱面一个字都没写错（v1.232 随机
        // 小曲守卫实测：24 份里 6 份）。
        //
        // 刻意做成**单声部**（monophonic）：第 2 小节里若再有叠音，
        // splitVoices 会把这条轨拆成「· 声部k」两条谱行，小标题写的 N
        // 对不上整轨，整行退化为「未核」——那样测的就不是这一桶了。
        MidiData hd;
        hd.division = 480;
        hd.timeSig = TimeSignature{4, 2, true};
        for (int i = 0; i < 4; i++) addQ(hd, (long)i * 480, 480, 60 + i * 2);
        addQ(hd, 1980, 160, 67);             // 第 2 小节晚进 60 tick + 三连音组
        addQ(hd, 2140, 160, 69);
        addQ(hd, 2300, 160, 71);
        addQ(hd, 2460, 480, 72);
        addQ(hd, 2940, 480, 74);
        addQ(hd, 3420, 420, 76);             // 末音 420 tick（表外）→ 印 0.75 拍
        for (int i = 0; i < 4; i++) addQ(hd, 3840 + (long)i * 480, 480, 77 + i * 2);

        // 谱面一律取**真实 writer 输出**，不手写：手写谱面里 `(N 音符)` 的音
        // 数、小节数只要有一处与 RowSpan 对不上，整行就退化为「未核」，
        // 而这个桶要的恰好是「核过且逐 tick 对上账」——手写的代价是测试以
        // 「什么都没测到」的形式失败（.probe/v1232/probe_hole_text.py 取的
        // 就是下面这份谱：`[Lead] (14 音符)` / 三行 / 每行一小节）。
        const std::string hole = formatJianpu(hd, estimateKey(hd));
        const TextVerifyReport rh = verifyTextScore(hole, hd, false);
        check(rh.ok() && rh.issues.empty(),
              "缺口与期望偏差对上账时不判缺陷（issues=" +
                  std::to_string(rh.issues.size()) + "）");
        check(rh.approxHole.size() == 1,
              "该小节进「记谱极限」桶（实际 approxHole=" +
                  std::to_string(rh.approxHole.size()) + " approxGrid=" +
                  std::to_string(rh.approxGrid.size()) + "）");
        const std::string hrep = formatTextVerifyReport(rh, "hole.mid");
        check(hrep.find("印不出来的空档") != std::string::npos,
              "报告写明成因（印不出来的空档），实际: " + hrep);
        check(hrep.find("每小节拍数守恒") == std::string::npos,
              "不把「只能近似」说成「守恒」，实际: " + hrep);

        // 反向：这一桶要求**逐 tick 相等**，不是「差多少都给过」。把第 2
        // 小节的最后一列从谱面上抹掉（真的少印一拍），必须回到 issues。
        // 删的是「最后一个空白分隔的 token」，不认它的具体字形——pitch 与
        // 调号由 estimateKey 决定，写死 token 等于把测试钉在调性上。
        std::string wrong = hole;
        size_t bar2 = wrong.find('|');                  // 第 1 条小节线
        bar2 = wrong.find('|', bar2 + 1);               // 第 2 条
        size_t tokEnd = bar2;
        while (tokEnd > 0 && wrong[tokEnd - 1] == ' ') tokEnd--;
        size_t tokBeg = tokEnd;
        while (tokBeg > 0 && wrong[tokBeg - 1] != ' ') tokBeg--;
        wrong.erase(tokBeg, tokEnd - tokBeg);
        const TextVerifyReport rw = verifyTextScore(wrong, hd, false);
        check(!rw.ok() && rw.approxHole.empty(),
              "缺口超过期望偏差时仍报缺陷（issues=" +
                  std::to_string(rw.issues.size()) + " approxHole=" +
                  std::to_string(rw.approxHole.size()) + "）");

        // 同一桶的另一个方向：档位表里没有的音长会**向上**取整，于是同一
        // 小节反过来「印多了」。3/4 里一条 20 tick 的跨小节尾巴印成 `-%%`
        // （0.125 拍）、220 tick 收成 `4_`（0.5 拍），合计多 0.125 拍，而
        // 模型算出的期望偏差也正好是 -0.125 拍——「模型早就说明会这样印」，
        // 不是分叉（.probe/v1232/probe_over_text.py 与随机小曲守卫 p010
        // 实测同一形状）。v1.225.0 那条「印多了必报」不受影响：它说的是
        // 「模型说少印、谱面却多印」，靠 sameDir 判两边的符号。
        MidiData ho;
        ho.division = 480;
        ho.timeSig = TimeSignature{3, 2, true};
        for (int i = 0; i < 3; i++) addQ(ho, (long)i * 480, 480, 62 + i * 2);
        addQ(ho, 1440, 480, 67);
        addQ(ho, 1920, 480, 69);
        addQ(ho, 2400, 500, 71);             // 尾巴伸进第 3 小节 20 tick
        addQ(ho, 2900, 480, 72);
        addQ(ho, 3380, 120, 74);
        for (int i = 0; i < 3; i++)          // 三连音组 1 拍
            addQ(ho, 3500 + (long)i * 160, 160, 76 + i);
        addQ(ho, 3980, 120, 81);
        addQ(ho, 4100, 220, 83);             // 表外时值 → 印 0.5 拍
        for (int i = 0; i < 3; i++) addQ(ho, 4320 + (long)i * 480, 480, 60 + i);
        const std::string over = formatJianpu(ho, estimateKey(ho));
        const TextVerifyReport ro = verifyTextScore(over, ho, false);
        check(ro.ok() && ro.approxHole.size() == 1,
              "印多了但期望偏差也是正的，仍进「记谱极限」桶（issues=" +
                  std::to_string(ro.issues.size()) + " approxHole=" +
                  std::to_string(ro.approxHole.size()) + " 谱面: " + over +
                  "）");

        // v1.244.0：--no-quantize 下也按成因分桶。同一份谱面、同一份数据，
        // 只把 allowApprox 打开——差额与模型逐 tick 对上账的那一小节必须
        // 进「记谱极限」桶。旧版把它整块倒进 approx，报告于是只剩一句
        // 「记谱只能吸附到最近档」，而成因根本不是吸附。
        const TextVerifyReport rhnq = verifyTextScore(hole, hd, true);
        check(rhnq.ok() && rhnq.approxHole.size() == 1 && rhnq.approx.empty(),
              "--no-quantize 下逐 tick 对上账的仍进「记谱极限」桶（approxHole=" +
                  std::to_string(rhnq.approxHole.size()) + " approx=" +
                  std::to_string(rhnq.approx.size()) + "）");
        const std::string hnq = formatTextVerifyReport(rhnq, "hole.mid");
        check(hnq.find("印不出来的空档") != std::string::npos &&
                  hnq.find("吸附到最近档") == std::string::npos,
              "--no-quantize 的报告照实说成因，不猜成「吸附」: " + hnq);
        // 反方向同上：印多了、dev 也是负的，逐 tick 对上账。
        const TextVerifyReport ronq = verifyTextScore(over, ho, true);
        check(ronq.ok() && ronq.approxHole.size() == 1 && ronq.approx.empty(),
              "印多了但逐 tick 对上账，--no-quantize 下同样进「记谱极限」桶"
              "（approxHole=" + std::to_string(ronq.approxHole.size()) +
                  " approx=" + std::to_string(ronq.approx.size()) + "）");
        // 归不了因的仍只作提示（判据强度没变），但提示语必须说清是
        // 「对不上账」，不能再声称成因是吸附。
        const TextVerifyReport rznq = verifyTextScore(wrong, hd, true);
        check(rznq.ok() && rznq.approx.size() == 1 && rznq.approxHole.empty(),
              "归不了因的小节 --no-quantize 下仍只进提示（approx=" +
                  std::to_string(rznq.approx.size()) + " approxHole=" +
                  std::to_string(rznq.approxHole.size()) + "）");
        const std::string znq = formatTextVerifyReport(rznq, "hole.mid");
        check(znq.find("都对不上账") != std::string::npos,
              "提示语说清「对不上账」，不替用户猜成因: " + znq);
    }

    std::cout << "\n测试 v1.245.0：倚音压在主音头上时，偏差只记「真正多出来的那一段」\n";
    {
        auto addQ = [](MidiData& d, long s, long dur, int p) {
            NoteEvent n;
            n.startTicks = s; n.durationTicks = dur; n.pitch = p;
            n.track = 0; n.channel = 0;
            d.notes.push_back(n);
        };
        // 两小节 4/4。第 2 小节第一颗是倚音（40 tick），下一颗三连音从
        // 1940 起——与倚音重叠 20 tick。倚音不占字形，但它真正多占的时间
        // 只有 20 tick，另外 20 tick 已被主音盖住（`(#5)5` 这种写法在
        // 生成器与真实演奏里都常见）。旧版按整颗 dur 记账，期望偏差比谱面
        // 实际差多 20 tick；非三连音小节走「方向 + 量级」还能放行，三连音
        // 小节要求逐 tick 相等，于是整类判成不守恒、退出码 5
        // （.probe/v1245 扩扫 1920 份实测 4 份，四份都因此变红）。
        MidiData gd;
        gd.division = 480;
        gd.timeSig = TimeSignature{4, 2, true};
        for (int i = 0; i < 4; i++) addQ(gd, (long)i * 480, 480, 60 + i * 2);
        addQ(gd, 1920, 40, 55);              // 倚音：不印，被主音盖掉 20 tick
        addQ(gd, 1940, 160, 67);             // 三连音第 1 颗（与倚音重叠）
        addQ(gd, 2100, 160, 69);
        addQ(gd, 2260, 160, 71);
        addQ(gd, 2420, 480, 72);
        addQ(gd, 2900, 480, 74);
        addQ(gd, 3380, 400, 76);             // 表外时值 → 拆段后仍剩 40 tick
        for (int i = 0; i < 4; i++) addQ(gd, 3840 + (long)i * 480, 480, 77 + i * 2);

        const std::string gtext = formatJianpu(gd, estimateKey(gd));
        const TextVerifyReport rg = verifyTextScore(gtext, gd, false);
        check(rg.ok() && rg.issues.empty(),
              "倚音与主音重叠时不再多记偏差（issues=" +
                  std::to_string(rg.issues.size()) + " 谱面: " + gtext + "）");
        check(rg.approxHole.size() == 1,
              "该小节仍按「逐 tick 对上账」进记谱极限桶（approxHole=" +
                  std::to_string(rg.approxHole.size()) + " approxGrid=" +
                  std::to_string(rg.approxGrid.size()) + "）");
    }

    std::cout << "\n测试 v1.245.0：近似小节的成因不随 --no-quantize 变\n";
    {
        auto addQ = [](MidiData& d, long s, long dur, int p) {
            NoteEvent n;
            n.startTicks = s; n.durationTicks = dur; n.pitch = p;
            n.track = 0; n.channel = 0;
            d.notes.push_back(n);
        };
        // 第 2 小节晚进 60 tick（1/8 拍）：不足半拍的空档写不出休止符，
        // 差额与模型算的期望偏差逐 tick 相等。两条路径必须给出同一个成因
        // 名字——v1.244 量化那条先问「方向 + 量级」、--no-quantize 那条先
        // 问「逐 tick」，同一个小节在两条路径下拿到了两个不同的桶
        // （rest_hole_nextbar.mid 第 6 小节，dev=15 tick / 差 0.125 拍）。
        MidiData sd;
        sd.division = 480;
        sd.timeSig = TimeSignature{4, 2, true};
        for (int i = 0; i < 4; i++) addQ(sd, (long)i * 480, 480, 60 + i * 2);
        for (int i = 0; i < 3; i++)
            addQ(sd, 1980 + (long)i * 480, 480, 67 + i * 2);
        addQ(sd, 3420, 420, 74);             // 表外时值，用满本小节余量
        for (int i = 0; i < 4; i++) addQ(sd, 3840 + (long)i * 480, 480, 77 + i * 2);

        const std::string stext = formatJianpu(sd, estimateKey(sd));
        const TextVerifyReport sq = verifyTextScore(stext, sd, false);
        const TextVerifyReport sn = verifyTextScore(stext, sd, true);
        check(sq.ok() && sq.approxHole.size() == 1 && sq.approxGrid.empty(),
              "量化路径：逐 tick 对上账的进记谱极限桶（hole=" +
                  std::to_string(sq.approxHole.size()) + " grid=" +
                  std::to_string(sq.approxGrid.size()) + " issues=" +
                  std::to_string(sq.issues.size()) + "）");
        check(sn.ok() && sn.approxHole.size() == 1 && sn.approxGrid.empty(),
              "--no-quantize 路径：同一小节进同一个桶（hole=" +
                  std::to_string(sn.approxHole.size()) + " grid=" +
                  std::to_string(sn.approxGrid.size()) + " issues=" +
                  std::to_string(sn.issues.size()) + "）");
    }


    std::cout << "\n测试 v1.240.0：一组三连音不许跨小节线\n";
    {
        auto addQ = [](MidiData& d, long s, long dur, int p) {
            NoteEvent n;
            n.startTicks = s; n.durationTicks = dur; n.pitch = p;
            n.track = 0; n.channel = 0;
            d.notes.push_back(n);
        };
        // `3(...)` 的记账方式是「组内每个音头 = 1/3 拍」：只有三颗都在同一
        // 小节里，这一组印出来的拍数才恰好等于真实 tick 数。组被小节线切开
        // 时前半截只剩一部分 tick，本小节凭空多拍、下一小节少同样多。
        //
        // 这种组本来也不是三连音：量化把音尾拉到下一个音头之后，前后三颗
        // 「等长且相接」的普通音就会凑出 1/3 拍的样子，跨不跨线只是巧合。
        // 随机小曲守卫实测（1920 份 / 8 处 `--verify` 红）：拒绝跨线组之后，
        // seed 129/132/137/144/147/152/158 的七份全部回到 rc=0。
        auto makeData = [&](long base) {
            MidiData d;
            d.division = 480;
            d.timeSig = TimeSignature{4, 4, true};
            for (int i = 0; i < 3; i++) addQ(d, (long)i * 480, 480, 60 + i);
            for (int i = 0; i < 3; i++)          // 三颗 1/3 拍，首尾相接
                addQ(d, base + (long)i * 160, 160, 72 + i);
            return d;
        };

        // ① 整组落在第 1 小节内（1440 = 3 拍，1440..1920）：仍然判三连音。
        const MidiData inside = makeData(1440);
        const BarGrid gi = barGridOf(inside);
        const std::vector<bool> ti = detectTriplets(inside.notes, 480, &gi);
        check(ti.size() == 6 && !ti[2] && ti[3] && ti[4] && ti[5],
              "整组落在同一小节内仍判三连音（否则真三连音会被写成三个附点）");

        // ② 同一组整体后移 80 tick（1520..2000），末音越过小节线 80 tick：
        //    不许再判三连音——第 1 小节只装得下这一组的 400 tick，按 1/3 拍
        //    记账就多印 1/12 拍，--verify 报「印出 4.083 拍 / 拍号应 4 拍」。
        const MidiData cross = makeData(1520);
        const BarGrid gc = barGridOf(cross);
        const std::vector<bool> tc = detectTriplets(cross.notes, 480, &gc);
        bool anyCross = false;
        for (bool v : tc) anyCross = anyCross || v;
        check(!anyCross,
              "组跨过小节线不判三连音（拒绝后越线那颗走「写满本小节 + 延长线续上」）");

        // ③ 不传网格 = 旧口径：默认参数保证其余调用方（以及旧调用点）不受影响。
        const std::vector<bool> tn = detectTriplets(cross.notes, 480);
        check(tn[3] && tn[4] && tn[5], "不传网格时保持旧口径，向后兼容");

        // ④ 端到端：跨线的那份谱面里一颗 `3(` 都不该出现（曾经的形态是行尾
        //    挂一个单颗 `3(7 )`，读出来正好 1/3 拍，可它在小节里只剩 100 tick）。
        const std::string sCross = formatJianpu(cross, estimateKey(cross));
        check(sCross.find("3(") == std::string::npos,
              "跨线组的谱面不出现 3(...)，谱面: " + sCross);
    }

    std::cout << "\n测试 v1.243.0：小节线前的碎屑音头归位\n";
    {
        auto addQ = [](MidiData& d, long s, long dur, int p) {
            NoteEvent n;
            n.startTicks = s; n.durationTicks = dur; n.pitch = p;
            n.track = 0; n.channel = 0;
            d.notes.push_back(n);
        };
        // div=192、4/8（一小节 384 tick）。随机小曲守卫的 seed 121 第 38 份
        // 就是这个形状：前几列 48 + 72 + 72 + 192 已经正好 384，末尾那颗落在
        // 小节线前 16 tick、又要跨线续写的音再被印成 `%%`（24 tick），一小节
        // 变成 2.125 拍。16 tick = 1/12 拍，时值表里没有这一档，写不出来。
        auto makeData = [&](long sliverStart, bool withPrev) {
            MidiData d;
            d.division = 192;
            d.timeSig = TimeSignature{4, 3, true};   // 4/8：一小节 384 tick
            addQ(d, 0, 48, 60);
            addQ(d, 48, 64, 62);                     // 1/3 拍：只在 1/24 网格上
            addQ(d, 112, 64, 64);
            addQ(d, 176, sliverStart - 176, 65);     // 收在碎屑音头上
            if (withPrev || sliverStart != 368) { }
            addQ(d, sliverStart, 24, 67);            // 碎屑音头：只剩 384-sliverStart
            addQ(d, 448, 320, 69);                   // 下一小节的第一颗音
            return d;
        };

        MidiData ok = makeData(368, true);
        const QuantizeReport ro = quantizeTiming(ok);
        long s67 = -1, d67 = 0, d65 = 0;
        for (const auto& n : ok.notes) {
            if (n.pitch == 67) { s67 = n.startTicks; d67 = n.durationTicks; }
            if (n.pitch == 65) d65 = n.durationTicks;
        }
        check(s67 == 384,
              "碎屑音头归到小节线（4/8 = 384 tick），实际 " + std::to_string(s67));
        check(d67 == 8, "音尾不动、时值相应缩短，实际 " + std::to_string(d67));
        check(d65 == 208, "上一颗收在同一点上的音补满到小节线，实际 " + std::to_string(d65));
        check(ro.adjusted > 0, "修正记进了 QuantizeReport::adjusted");

        // 端到端：归位之后这一小节正好 2 拍，自检不再报「印出 2.125 拍」。
        const std::string txt = formatJianpu(ok, estimateKey(ok));
        const TextVerifyReport vr = verifyTextScore(txt, ok, false);
        check(vr.ok(), "归位后文本谱自检通过，报告: " + formatTextVerifyReport(vr, "t"));

        // 负例①：碎屑本身能写成休止符（div/8 = 24 tick）时是**真休止**，
        // 不许挪——挪了就把一小节开头的空拍印丢。
        MidiData rest24 = makeData(360, true);
        quantizeTiming(rest24);
        long s67b = -1;
        for (const auto& n : rest24.notes)
            if (n.pitch == 67) s67b = n.startTicks;
        check(s67b == 360, "能写成休止符的 24 tick 空档不动，实际 " + std::to_string(s67b));

        // 负例②：本小节没有「正好收在碎屑音头上」的上一颗音时不动——
        // 那种情形小节末尾本来就空着，是另一道判据（小节开头归位遍）的事。
        MidiData alone = makeData(368, false);
        alone.notes.erase(std::remove_if(alone.notes.begin(), alone.notes.end(),
                                         [](const NoteEvent& n) { return n.pitch == 65; }),
                          alone.notes.end());
        quantizeTiming(alone);
        long s67c = -1;
        for (const auto& n : alone.notes)
            if (n.pitch == 67) s67c = n.startTicks;
        check(s67c == 368, "没有收在同一点上的上一颗音时不动，实际 " + std::to_string(s67c));
    }

    std::cout << "\n测试 段落名跟着旋律声部走 (v1.270.0)\n";
    {
        // 两条轨：Pad 每小节一个整小节柱式和弦（音符少），Vocal 每拍一个
        // 八分音符（音符多 -> 旋律轨），段落名写在整份文件上。旋律不在第一
        // 条轨是 DAW 导出最常见的排法（第 1 轨钢琴、第 2 轨人声）。文本谱
        // 一直把段落名印在旋律行；HTML / MusicXML 旧版按「第一行谱 / 第一个
        // part」落笔，段落名因此挂到 Pad 行（v1.270.0）。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Pad";
        d.trackNames[1] = "Vocal";
        d.channelProgram[0] = 0;
        d.channelProgram[1] = 54;
        for (int bar = 0; bar < 2; bar++) {
            for (int p : {48, 52, 55}) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.pitch = p; n.velocity = 70;
                n.startTicks = (long)bar * 1920; n.durationTicks = 1920;
                n.rawDurationTicks = 1920;
                d.notes.push_back(n);
            }
            for (int i = 0; i < 8; i++) {
                NoteEvent n;
                n.track = 1; n.channel = 1; n.pitch = 60 + i; n.velocity = 90;
                n.startTicks = (long)bar * 1920 + (long)i * 240;
                n.durationTicks = 240; n.rawDurationTicks = 240;
                d.notes.push_back(n);
            }
        }
        d.markers = {{0, "Intro"}, {1920, "Chorus"}};
        const KeyEstimate key{0, true};

        const std::string jp = formatJianpu(d, key);
        const std::string xml = renderMusicXml(d, key);
        const std::string html = renderHtml(d, key, "t.mid");

        // 文本谱：段落名在 Vocal 行，Pad 行一个都没有。
        const size_t jpPad = jp.find("[Pad]");
        const size_t jpVocal = jp.find("[Vocal]");
        check(jpPad != std::string::npos && jpVocal != std::string::npos &&
              jpPad < jpVocal,
              "测试样本的第一行是伴奏 Pad、第二行才是旋律 Vocal");
        if (jpPad != std::string::npos && jpVocal != std::string::npos) {
            check(jp.substr(jpPad, jpVocal - jpPad).find("[Intro]") ==
                      std::string::npos,
                  "文本谱：Pad 行没有段落名");
            check(jp.substr(jpVocal).find("[Intro]") != std::string::npos &&
                  jp.substr(jpVocal).find("[Chorus]") != std::string::npos,
                  "文本谱：两个段落名都印在 Vocal 行");
        }

        // MusicXML：<words> 必须落在 P2（Vocal），P1 一条都不许有。
        const size_t p1 = xml.find("<part id=\"P1\">");
        const size_t p2 = xml.find("<part id=\"P2\">");
        check(p1 != std::string::npos && p2 != std::string::npos && p1 < p2,
              "MusicXML 两个 part 按轨序写出（P1=Pad、P2=Vocal）");
        if (p1 != std::string::npos && p2 != std::string::npos) {
            check(xml.substr(p1, p2 - p1).find("<words>") == std::string::npos,
                  "MusicXML：段落名不写在第一个 part（旧版挂在伴奏上）");
            const std::string tail = xml.substr(p2);
            check(tail.find("<words>Intro</words>") != std::string::npos &&
                  tail.find("<words>Chorus</words>") != std::string::npos,
                  "MusicXML：两个段落名都写在 Vocal 那个 part");
        }

        // HTML：.section 只出现在 Vocal 那个 track 块里。
        const size_t hPad = html.find("<h3>Pad");
        const size_t hVocal = html.find("<h3>Vocal");
        check(hPad != std::string::npos && hVocal != std::string::npos &&
              hPad < hVocal,
              "HTML 第一行是 Pad、第二行是 Vocal");
        if (hPad != std::string::npos && hVocal != std::string::npos) {
            check(html.substr(hPad, hVocal - hPad).find("class='section'") ==
                      std::string::npos,
                  "HTML：段落名不印在第一行谱（旧版 showTempo 门控）");
            check(html.substr(hVocal).find("class='section'>Intro") !=
                      std::string::npos,
                  "HTML：段落名印在旋律行");
        }
    }

    std::cout << "\n测试 变拍号 / 转调的标记逐行落点 (v1.271.0)\n";
    {
        // 与上一个测试同一套两条轨（Pad 伴奏、Vocal 旋律，旋律不在第一条轨），
        // 但这次中段既变拍号（4/4 → 3/4）又转调（1=C → 1=D），还带一个段落名。
        // 三种全局标记的落点各不相同，正是本测试要钉死的对照：
        //   * 变拍号 / 转调：改变的是「这一行每个数字怎么读」，**每一行都要标**；
        //   * 段落名：只是「从这里开始是新段落」，与哪一行无关，只在旋律行标一次。
        // 旧版文本谱把前两条也写在 `if (chords && ...)` 里（chords 只给旋律行），
        // HTML 的 .meter 门控在 showTempo（第一行谱）上，伴奏行因此整段没有任何
        // 变拍号 / 转调标记，而 MusicXML 每个 part 都重写了 <key> / <time>。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.keySig = KeySignature{0, false, true};
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Pad";
        d.trackNames[1] = "Vocal";
        d.channelProgram[0] = 0;
        d.channelProgram[1] = 54;
        // 第 0~1 小节 4/4（1920 tick），第 2 小节起 3/4（1440 tick）。
        d.timeSigChanges.push_back({0, TimeSignature{4, 2, true}});
        d.timeSigChanges.push_back({3840, TimeSignature{3, 2, true}});
        d.keySigChanges.push_back({0, KeySignature{0, false, true}});
        d.keySigChanges.push_back({3840, KeySignature{2, false, true}});   // 1=D
        const long barStart[4] = {0, 1920, 3840, 5280};
        const int barBeats[4] = {4, 4, 3, 3};
        for (int bar = 0; bar < 4; bar++) {
            const long len = (long)barBeats[bar] * 480;
            for (int p : {48, 52, 55}) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.pitch = p; n.velocity = 70;
                n.startTicks = barStart[bar]; n.durationTicks = len;
                n.rawDurationTicks = len;
                d.notes.push_back(n);
            }
            for (int i = 0; i < barBeats[bar]; i++) {
                NoteEvent n;
                n.track = 1; n.channel = 1; n.pitch = 62; n.velocity = 90;
                n.startTicks = barStart[bar] + (long)i * 480;
                n.durationTicks = 480; n.rawDurationTicks = 480;
                d.notes.push_back(n);
            }
        }
        d.markers = {{0, "Intro"}, {3840, "Chorus"}};
        const KeyEstimate key{0, true};

        const std::string jp = formatJianpu(d, key);
        const std::string xml = renderMusicXml(d, key);
        const std::string html = renderHtml(d, key, "t.mid");

        const size_t jpPad = jp.find("[Pad]");
        const size_t jpVocal = jp.find("[Vocal]");
        check(jpPad != std::string::npos && jpVocal != std::string::npos &&
              jpPad < jpVocal,
              "样本第一行是伴奏 Pad、第二行才是旋律 Vocal");
        if (jpPad != std::string::npos && jpVocal != std::string::npos) {
            const std::string padSeg = jp.substr(jpPad, jpVocal - jpPad);
            const std::string vocSeg = jp.substr(jpVocal);
            check(padSeg.find("[3/4]") != std::string::npos,
                  "文本谱：伴奏行也标了变拍号（旧版只标旋律行）");
            check(padSeg.find("[转1=D]") != std::string::npos,
                  "文本谱：伴奏行也标了转调（同一串数字换含义却无提示）");
            check(vocSeg.find("[3/4]") != std::string::npos &&
                  vocSeg.find("[转1=D]") != std::string::npos,
                  "文本谱：旋律行照旧标变拍号与转调");
            check(padSeg.find("[Intro]") == std::string::npos &&
                  padSeg.find("[Chorus]") == std::string::npos,
                  "文本谱：段落名仍然只在旋律行（全局一次，不跟着逐行复制）");
            check(vocSeg.find("[Chorus]") != std::string::npos,
                  "文本谱：旋律行有第二个段落名");
        }

        // MusicXML：每个 part 各重写一次 <key>（1=D = 两个升号）与 <time>（3/4）。
        const size_t p1 = xml.find("<part id=\"P1\">");
        const size_t p2 = xml.find("<part id=\"P2\">");
        check(p1 != std::string::npos && p2 != std::string::npos && p1 < p2,
              "MusicXML 两个 part 按轨序写出");
        if (p1 != std::string::npos && p2 != std::string::npos) {
            const std::string sx1 = xml.substr(p1, p2 - p1);
            const std::string sx2 = xml.substr(p2);
            check(sx1.find("<fifths>2</fifths>") != std::string::npos &&
                  sx2.find("<fifths>2</fifths>") != std::string::npos,
                  "MusicXML：两个 part 都写了转调后的 <key>");
            check(sx1.find("<beats>3</beats>") != std::string::npos &&
                  sx2.find("<beats>3</beats>") != std::string::npos,
                  "MusicXML：两个 part 都写了变拍号后的 <time>");
        }

        // HTML：伴奏块里两条标记都在（旧版 .meter 被 showTempo 吞掉）。
        const size_t hPad = html.find("<h3>Pad");
        const size_t hVocal = html.find("<h3>Vocal");
        check(hPad != std::string::npos && hVocal != std::string::npos &&
              hPad < hVocal,
              "HTML 第一行是 Pad、第二行是 Vocal");
        if (hPad != std::string::npos && hVocal != std::string::npos) {
            const std::string hPadSeg = html.substr(hPad, hVocal - hPad);
            const std::string hVocSeg = html.substr(hVocal);
            check(hPadSeg.find("class='meter'>3/4") != std::string::npos,
                  "HTML：伴奏行的标记行有变拍号");
            check(hPadSeg.find("class='keychg'>转 1=D") != std::string::npos,
                  "HTML：伴奏行的标记行有转调");
            check(hPadSeg.find("class='section'") == std::string::npos,
                  "HTML：段落名不跟着逐行复制");
            check(hVocSeg.find("class='section'>Chorus") != std::string::npos,
                  "HTML：段落名在旋律行");
        }
    }

    std::cout << "\n测试 同一小节内多次变速的 HTML 标记行 (v1.272.0)\n";
    {
        // MIDI 的 tempo map 允许同一小节里变几次速：产品自带素材 midtempo.mid
        // 第 1 小节就是 120（tick 0）-> 90（tick 480）-> 60（tick 1440）。
        // 页眉链列全 4 个记号、MusicXML 在 measure 1 写 3 个 <metronome>，
        // 旧版 HTML 的 tempoAtBar 用 map<long,size_t> 每小节只留第一个，
        // 于是标记行只印 ♩=120，90 / 60 整条消失，照 HTML 唱的人从头到尾 120。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.keySig = KeySignature{0, false, true};
        d.tempoChanges = {{0, 120.0}, {480, 90.0}, {1440, 60.0}, {5760, 120.0}};
        d.trackNames[0] = "Vocal";
        d.channelProgram[0] = 54;
        for (int i = 0; i < 16; i++) {
            NoteEvent n;
            n.track = 0; n.channel = 0; n.pitch = 60 + (i % 4); n.velocity = 90;
            n.startTicks = (long)i * 480; n.durationTicks = 480;
            n.rawDurationTicks = 480;
            d.notes.push_back(n);
        }
        const KeyEstimate key{0, true};
        const std::string html = renderHtml(d, key, "t.mid");
        const std::string xml = renderMusicXml(d, key);
        const std::string txt = formatJianpu(d, key);
        auto count = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) { ++n; pos += sub.size(); }
            return n;
        };

        check(txt.find("♩=120 -> 90") != std::string::npos ||
              txt.find("♩=120 → 90") != std::string::npos,
              "文本谱页眉列出第 1 小节内的 120 -> 90");
        check(count(txt, "(第1小节)") == 2,
              "页眉把同小节两次变速都标了小节号");
        check(count(xml, "<metronome>") == 4,
              "MusicXML 第 1 小节 3 个 + 第 4 小节 1 个共 4 个速度记号");
        check(count(html, "class='tempo'>") == 4,
              "HTML 标记行印出 4 个速度记号（旧版只印 2 个，吞掉 90/60）");
        check(html.find("class='tempo'>♩=90</span>") != std::string::npos &&
              html.find("class='tempo'>♩=60</span>") != std::string::npos,
              "HTML 第 1 小节内两个中途变速都印出来了");
    }

    std::cout << "\n测试 空小节里的变速也要印到 HTML 标记行 (v1.273.0)\n";
    {
        // 第 2 小节没有任何音符，tempo map 却在它的小节线上由 120 改 90。
        // 页眉链与 MusicXML 都有这一条，旧版 HTML 的「补齐完全空的小节」
        // 路径只印小节号 / 拍号 / 段落 / 楔形 / 和弦 / 力度，唯独漏了速度，
        // 于是照 HTML 唱的人在第 2 小节仍按 120。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.keySig = KeySignature{0, false, true};
        d.tempoChanges = {{0, 120.0}, {1920, 90.0}};
        d.trackNames[0] = "Melody";
        d.channelProgram[0] = 0;
        for (int bar : {0, 2, 3}) {
            for (int i = 0; i < 4; i++) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.pitch = 60 + i; n.velocity = 90;
                n.startTicks = (long)bar * 1920 + (long)i * 480;
                n.durationTicks = 480; n.rawDurationTicks = 480;
                d.notes.push_back(n);
            }
        }
        const KeyEstimate key{0, true};
        const std::string html = renderHtml(d, key, "t.mid");
        const std::string xml = renderMusicXml(d, key);
        const std::string txt = formatJianpu(d, key);
        auto count = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) { ++n; pos += sub.size(); }
            return n;
        };

        check(txt.find("90(第2小节)") != std::string::npos,
              "文本页眉把变速标在第 2 小节");
        check(count(xml, "<metronome>") == 2,
              "MusicXML 两个小节各有一个速度记号");
        const size_t x2 = xml.find("<measure number=\"2\">");
        check(x2 != std::string::npos &&
              xml.find("<per-minute>90</per-minute>", x2) != std::string::npos,
              "MusicXML measure 2 写着 90");
        check(count(html, "class='tempo'>") == 2,
              "HTML 标记行印出两条速度（旧版只有曲首 120）");
        const size_t h2 = html.find("<span class='barno'>2</span>");
        check(h2 != std::string::npos &&
              html.find("class='tempo'>♩=90</span>", h2) != std::string::npos,
              "HTML 空小节第 2 小节印出 ♩=90");
    }

    std::cout << "\n测试 空小节里的力度档位也要印到 HTML 标记行 (v1.274.0)\n";
    {
        // 第 2 小节没有任何音符，CC11 却在它的小节线把 f 改成 p（第 3 小节
        // 再改 ff）。文本谱在静默小节印 [p] 0 - - -、MusicXML 在 measure 2
        // 写 <dynamics><p/>；旧版 HTML 的补齐路径只印小节号 / 拍号 / 段落 /
        // 楔形 / 和弦 / 速度，小节起点力度整条丢失（同 v1.273.0 的速度）。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.keySig = KeySignature{0, false, true};
        d.trackNames[0] = "Melody";
        d.channelProgram[0] = 0;
        d.dynamics = {{0, 90, 0}, {1920, 20, 0}, {3840, 110, 0}};
        for (int bar : {0, 2}) {
            for (int i = 0; i < 4; i++) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.pitch = 60 + i; n.velocity = 90;
                n.startTicks = (long)bar * 1920 + (long)i * 480;
                n.durationTicks = 480; n.rawDurationTicks = 480;
                d.notes.push_back(n);
            }
        }
        const KeyEstimate key{0, true};
        const std::string html = renderHtml(d, key, "t.mid");
        const std::string xml = renderMusicXml(d, key);
        const std::string txt = formatJianpu(d, key);
        auto count = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) { ++n; pos += sub.size(); }
            return n;
        };

        check(txt.find("[p] 0 - - -") != std::string::npos,
              "文本谱在静默小节印 [p] 加整小节休止");
        const size_t x2 = xml.find("<measure number=\"2\">");
        check(x2 != std::string::npos &&
              xml.find("<dynamics><p/></dynamics>", x2) != std::string::npos,
              "MusicXML measure 2 写着 <p/>");
        check(count(xml, "<dynamics>") == 3,
              "MusicXML 三小节各一个力度记号");
        check(count(html, "class='dyn'>") == 3,
              "HTML 标记行印出三个力度（旧版只有 f / ff 两个）");
        const size_t h2 = html.find("<span class='barno'>2</span>");
        check(h2 != std::string::npos &&
              html.find("class='dyn'>p</span>", h2) != std::string::npos,
              "HTML 静默小节第 2 小节印出 p");
    }

    std::cout << "\n测试 换档落在休止段起点时文本谱也要印在本小节 (v1.275.0)\n";
    {
        // 第 1 小节只有一颗四分音符，第 2 拍起是休止；CC11 正好在**音符收尾**
        // 那一 tick 把 ff 改成 p——那一 tick 既是休止段的起点，又不是小节线。
        // dynamicStepsInside 原来按「from 是小节线」的口径把 tick == from 排除，
        // 这一档于是整条消失，最后被下一小节的 switchToBar 顶出来：文本谱晚
        // 一整行，而 MusicXML 的 <offset>、HTML 的 .dynx 都在本小节原位。
        // 第 3 小节同一个形状换到第 3 拍（p→f），钉住「from 落在拍中间」。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{4, 2, true};
        d.keySig = KeySignature{0, false, true};
        d.trackNames[0] = "Melody";
        d.channelProgram[0] = 0;
        d.dynamics = {{0, 100, 0}, {480, 20, 0}, {4800, 90, 0}};

        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 90;
        n.pitch = 60; n.startTicks = 0; n.durationTicks = 480;
        n.rawDurationTicks = 480;
        d.notes.push_back(n);
        for (int i = 0; i < 4; i++) {
            NoteEvent a;
            a.track = 0; a.channel = 0; a.velocity = 90;
            a.pitch = 62 + i; a.startTicks = 1920 + (long)i * 480;
            a.durationTicks = 480; a.rawDurationTicks = 480;
            d.notes.push_back(a);
        }
        NoteEvent half;
        half.track = 0; half.channel = 0; half.velocity = 90;
        half.pitch = 69; half.startTicks = 3840; half.durationTicks = 960;
        half.rawDurationTicks = 960;
        d.notes.push_back(half);
        for (int i = 0; i < 4; i++) {
            NoteEvent b;
            b.track = 0; b.channel = 0; b.velocity = 90;
            b.pitch = 72 - i; b.startTicks = 5760 + (long)i * 480;
            b.durationTicks = 480; b.rawDurationTicks = 480;
            d.notes.push_back(b);
        }

        const KeyEstimate key{0, true};
        const std::string txt = formatJianpu(d, key);
        const std::string xml = renderMusicXml(d, key);
        const std::string html = renderHtml(d, key, "t.mid");
        auto count = [](const std::string& s, const std::string& sub) {
            size_t n = 0, pos = 0;
            while ((pos = s.find(sub, pos)) != std::string::npos) { ++n; pos += sub.size(); }
            return n;
        };

        check(txt.find("[ff] 1 [p] 0 - -") != std::string::npos,
              "文本谱第 1 小节：休止段起点换档印在同一行");
        check(txt.find("\n[p]") == std::string::npos,
              "文本谱不许把 p 推到下一小节行首");
        check(txt.find("6 - [f] 0 -") != std::string::npos,
              "文本谱第 3 小节：第 3 拍的换档印在本小节");
        check(txt.find("\n[f]") == std::string::npos,
              "文本谱不许把 f 推到下一小节行首");
        check(count(txt, "[p]") == 1 && count(txt, "[f]") == 1,
              "两处换档各印一次，不重复也不丢");
        const size_t x1 = xml.find("<measure number=\"1\">");
        const size_t x3 = xml.find("<measure number=\"3\">");
        check(x1 != std::string::npos &&
              xml.find("<dynamics><p/></dynamics>", x1) != std::string::npos &&
              xml.find("<offset>480</offset>", x1) != std::string::npos,
              "MusicXML measure 1 的 p 落在 <offset>480");
        check(x3 != std::string::npos &&
              xml.find("<dynamics><f/></dynamics>", x3) != std::string::npos &&
              xml.find("<offset>960</offset>", x3) != std::string::npos,
              "MusicXML measure 3 的 f 落在 <offset>960");
        check(count(html, "class='dynx'>") == 2,
              "HTML 两处换档都走 .dynx（休止列上），不是小节起点那一类");
    }

    // ---- v1.278.0：没有音头的支路里，一段挤着多条换档也不能只印第一条 ----
    //
    // 缺陷一（整小节休止）：旧版扫记号的循环体末尾**无条件 break**，第一条记号
    // 若 `pickMarkCut` 交不出合格切点（+7 / +50 tick 这种折算不出精确时值的位置），
    // 它退到段头印、整段画完就收工，同一段后面的档位一次都没被看——文本谱只剩
    // 一条、另两条被下一小节 switchToBar 顶到行首，而 HTML 画 3 列、MusicXML
    // 写 3 条 <offset>。页眉那个「力度 N」跟着实印降，看不出少了。
    //
    // 缺陷二（跨小节长音的**首**小节）：那一段过去由一次 emitDurationTokens
    // 直画，中间的换档既没有音头可挂、也没有切点可落，整条消失（v1.268 修的
    // 是第二小节起的延伸段，首小节一直是盲区）。
    {
        const KeyEstimate key{0, true};
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;
        n.durationSeconds = 0.5; n.durationTicks = 480;

        // 缺陷一：第 2 小节整小节休止，三档挤在里面（前两条切不开）。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Piano";
        for (int i = 0; i < 4; i++) {
            n.pitch = 60 + i; n.startTicks = i * 480; n.startSeconds = i * 0.5;
            d.notes.push_back(n);
        }
        for (int i = 0; i < 4; i++) {
            n.pitch = 67 - i; n.startTicks = 3 * 1920 + i * 480;
            n.startSeconds = (3 * 1920 + i * 480) / 960.0;
            d.notes.push_back(n);
        }
        d.dynamics.push_back({0, 90, 0});       // f
        d.dynamics.push_back({1927, 20, 0});    // p  （第 2 小节 +7 tick，切不开）
        d.dynamics.push_back({1970, 70, 0});    // mf （+50 tick，切不开）
        d.dynamics.push_back({2640, 50, 0});    // mp （+720 tick = 第 2 小节 1.5 拍）

        const std::string txt = formatJianpu(d, key);
        check(occurrences(txt, "[p]") == 1 && occurrences(txt, "[mf]") == 1 &&
              occurrences(txt, "[mp]") == 1,
              "整小节休止里三档各印一次：切不开的两条退到段头，不许被吞");
        const size_t b1 = txt.find('|');
        const size_t b2 = txt.find('|', b1 + 1);
        const size_t pAt = txt.find("[p]");
        const size_t mfAt = txt.find("[mf]");
        const size_t mpAt = txt.find("[mp]");
        check(pAt != std::string::npos && mfAt != std::string::npos &&
              mpAt != std::string::npos && pAt > b1 && mfAt < b2 && mpAt < b2,
              "三档都落在第 2 小节内，不被下一小节顶到行首");
        check(pAt < mfAt && mfAt < mpAt, "段头两档按 tick 顺序印");

        const std::string htm = renderHtml(d, key, "t");
        check(occurrences(htm, "class='dynx") == 3,
              "HTML 同一小节画三列，各带一档");
        const std::string dx = renderMusicXml(d, key);
        check(occurrences(dx, "<offset>") == 3,
              "MusicXML 同一小节写三条 <offset>");

        // 缺陷二：第 2 小节一颗 8 拍长音，前两档都在它的首小节内部。
        MidiData h;
        h.division = 480;
        h.timeSig.valid = true;
        h.trackNames[0] = "Piano";
        for (int i = 0; i < 4; i++) {
            n.pitch = 60 + i; n.startTicks = i * 480; n.startSeconds = i * 0.5;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            h.notes.push_back(n);
        }
        n.pitch = 67; n.startTicks = 1920; n.startSeconds = 2.0;
        n.durationTicks = 3840; n.durationSeconds = 4.0;
        h.notes.push_back(n);
        for (int i = 0; i < 4; i++) {
            n.pitch = 72 - i; n.startTicks = 4 * 1920 + i * 480;
            n.startSeconds = (4 * 1920 + i * 480) / 960.0;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            h.notes.push_back(n);
        }
        h.dynamics.push_back({0, 90, 0});       // f
        h.dynamics.push_back({2400, 110, 0});   // ff（第 2 小节第 2 拍）
        h.dynamics.push_back({3360, 50, 0});    // mp（第 2 小节第 4 拍）

        const std::string htxt = formatJianpu(h, key);
        check(htxt.find("5 [ff] - - [mp] -") != std::string::npos,
              "跨小节长音的首小节里，两处换档印在延长线上");
        check(occurrences(htxt, "[ff]") == 1 && occurrences(htxt, "[mp]") == 1,
              "首小节两档各印一次，不重复");
        check(htxt.find("\n[mp]") == std::string::npos,
              "首小节的 mp 不许被推到下一小节行首");
        const std::string hdx = renderMusicXml(h, key);
        check(occurrences(hdx, "<offset>") == 2, "MusicXML 两条 <offset>");
    }

    // ---- v1.279.0：同小节长音里一条直画也只印第一条（含补洞支路） ----
    //
    // 缺陷三：第三条「没有音头」的支路——noteEnd <= barEnd 的整颗长音——仍
    // 只看 firstMark 交回的第一条。第一条 +7 tick 切不开就印段头、整颗画完，
    // mf 被下一小节音头顶出来、mp 又被同名去重吞掉。带上一段留下的洞时
    // （printShift != 0）旧版连 firstMark 都不调，三档全被推迟。
    {
        const KeyEstimate key{0, true};
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;

        // K5：第 2 小节一颗全音符，三档挤在它内部。
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Piano";
        for (int i = 0; i < 4; i++) {
            n.pitch = 60 + i; n.startTicks = i * 480; n.startSeconds = i * 0.5;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            d.notes.push_back(n);
        }
        n.pitch = 67; n.startTicks = 1920; n.startSeconds = 2.0;
        n.durationTicks = 1920; n.durationSeconds = 2.0;
        d.notes.push_back(n);
        for (int i = 0; i < 4; i++) {
            n.pitch = 67 - i; n.startTicks = 3 * 1920 + i * 480;
            n.startSeconds = (3 * 1920 + i * 480) / 960.0;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            d.notes.push_back(n);
        }
        d.dynamics.push_back({0, 90, 0});        // f
        d.dynamics.push_back({1927, 20, 0});     // p   +7，切不开
        d.dynamics.push_back({1970, 70, 0});     // mf  +50，切不开
        d.dynamics.push_back({3360, 50, 0});     // mp  +1440 = 第 4 拍

        const std::string txt = formatJianpu(d, key);
        check(txt.find("[p] [mf] 5 - - [mp] -") != std::string::npos,
              "同小节长音里前两档退段头、第三档切在延长线上");
        const size_t b1 = txt.find('|');
        const size_t b2 = txt.find('|', b1 + 1);
        check(txt.find("[mf]") < b2 && txt.find("[mp]") < b2,
              "两条后档都留在第 2 小节，不许被下一小节顶走");
        check(occurrences(txt, "[p]") == 1 && occurrences(txt, "[mf]") == 1 &&
              occurrences(txt, "[mp]") == 1,
              "三档各印一次，同名去重不许把 mf 吞掉");
        check(occurrences(renderHtml(d, key, "t"), "class='dynx") == 3,
              "HTML 同一小节三列各带一档");
        check(occurrences(renderMusicXml(d, key), "<offset>") == 3,
              "MusicXML 三条 <offset> 都落在原小节");

        // K6：上一列留 7 tick 洞、补进长音第一列——另一条独立支路。
        MidiData h;
        h.division = 480;
        h.timeSig.valid = true;
        h.trackNames[0] = "Piano";
        n.pitch = 60; n.startTicks = 0; n.startSeconds = 0;
        n.durationTicks = 480; n.durationSeconds = 0.5;
        h.notes.push_back(n);
        n.pitch = 67; n.startTicks = 1927; n.startSeconds = 1927 / 960.0;
        n.durationTicks = 1913; n.durationSeconds = 1913 / 960.0;
        h.notes.push_back(n);
        for (int i = 0; i < 4; i++) {
            n.pitch = 67 - i; n.startTicks = 3 * 1920 + i * 480;
            n.startSeconds = (3 * 1920 + i * 480) / 960.0;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            h.notes.push_back(n);
        }
        h.dynamics.push_back({0, 90, 0});        // f
        h.dynamics.push_back({1934, 20, 0});     // p   （补洞后 +7）
        h.dynamics.push_back({1977, 70, 0});     // mf
        h.dynamics.push_back({3367, 50, 0});     // mp

        const std::string htxt = formatJianpu(h, key);
        check(htxt.find("[p] [mf] [mp]") != std::string::npos,
              "补洞支路也按段头队列把三档留在同一小节（不许推到下一小节）");
        const size_t h2 = htxt.find('|', htxt.find('|') + 1);
        check(htxt.find("[mf]") < h2 && htxt.find("[mp]") < h2,
              "补洞时两条后档也不许被推到下一小节");
        check(occurrences(renderHtml(h, key, "t"), "class='dynx") == 3,
              "补洞样本 HTML 同样三列");
        check(occurrences(renderMusicXml(h, key), "<offset>") == 3,
              "补洞样本 MusicXML 同样三条 <offset>");
    }

    // ---- v1.280.0：段头队列的同名去重按「已经决定要印的最后一档」 ----
    // 整小节静默里 f→ff→f→ff：回返的 f 与段首 f 同名，但中间已经攒了
    // 一个 ff。旧版拿 lastDyn（出循环后才更新）去重，把回返档整条吞掉；
    // HTML 三列 / XML 三条 offset 都在原小节，只有文本谱丢档。
    {
        const KeyEstimate key{0, true};
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.trackNames[0] = "Piano";
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;
        for (int i = 0; i < 4; i++) {
            n.pitch = 60 + i; n.startTicks = i * 480; n.startSeconds = i * 0.5;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            d.notes.push_back(n);
        }
        // 第 2 小节整小节静默，没有任何音头
        for (int i = 0; i < 4; i++) {
            n.pitch = 60 + i; n.startTicks = 2 * 1920 + i * 480;
            n.startSeconds = (2 * 1920 + i * 480) / 960.0;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            d.notes.push_back(n);
        }
        for (int i = 0; i < 4; i++) {
            n.pitch = 67 - i; n.startTicks = 3 * 1920 + i * 480;
            n.startSeconds = (3 * 1920 + i * 480) / 960.0;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            d.notes.push_back(n);
        }
        d.dynamics.push_back({0, 90, 0});          // f
        d.dynamics.push_back({1920 + 50, 110, 0});  // ff
        d.dynamics.push_back({1920 + 240, 90, 0});  // f：回到段首那一档
        d.dynamics.push_back({1920 + 720, 110, 0}); // ff

        const std::string txt = formatJianpu(d, key);
        check(txt.find("[ff] 0_ [f] 0 [ff] 0 - -_") != std::string::npos,
              "往返三档都留在静默小节 GOT=" + txt);
        const size_t b2 = txt.find('|', txt.find('|') + 1);
        check(txt.find("[ff]") < b2 && txt.find("[f]", txt.find("[ff]")) < b2,
              "回返的 f 不许被推到下一小节行首");
        check(occurrences(txt, "[f]") == 2 && occurrences(txt, "[ff]") == 2,
              "四档各印一次，段头队列去重不许吞掉回返档");
        check(occurrences(renderHtml(d, key, "t"), "class='dynx") == 3,
              "HTML 同一小节三列各带一档");
        check(occurrences(renderMusicXml(d, key), "<offset>") == 3,
              "MusicXML 三条 <offset> 都落在原小节");
    }

    // ---- v1.281.0：力度往返在 HTML 列与切点退路上的两处吞档 ----
    // A) 四分音符列三次往返 f→ff→f→ff→f：HTML writer 的 dynMarkFor /
    //    planLongColumn 拿入口时那把过期的 lastDyn 去重，回返档与入口
    //    同名被跳过，文本谱 / XML 五档都在原小节，HTML 只剩三档。
    // B) +7t 的 ff 切到 +60t，中间的 +50t 回返 f 被 emitMarkedSpan
    //    的 markFrom = cut 整条吞掉，文本谱两档、HTML / XML 四档。
    {
        const KeyEstimate key{0, true};
        auto base = [&]() {
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.trackNames[0] = "Piano";
            NoteEvent n;
            n.track = 0; n.channel = 0; n.velocity = 96;
            n.pitch = 60; n.startTicks = 0; n.startSeconds = 0;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            d.notes.push_back(n);
            for (int i = 0; i < 4; i++) {
                n.pitch = 60 + i; n.startTicks = 1920 + i * 480;
                n.startSeconds = (1920 + i * 480) / 960.0;
                n.durationTicks = 480; n.durationSeconds = 0.5;
                d.notes.push_back(n);
            }
            for (int i = 0; i < 4; i++) {
                n.pitch = 67 - i; n.startTicks = 2 * 1920 + i * 480;
                n.startSeconds = (2 * 1920 + i * 480) / 960.0;
                n.durationTicks = 480; n.durationSeconds = 0.5;
                d.notes.push_back(n);
            }
            d.dynamics.push_back({0, 90, 0});  // 曲首 f
            return d;
        };
        // A：四次换档全在第 2 小节，HTML 四处带记号的列
        {
            MidiData d = base();
            d.dynamics.push_back({1920 + 50, 110, 0});   // ff
            d.dynamics.push_back({1920 + 240, 90, 0});   // f
            d.dynamics.push_back({1920 + 480, 110, 0});  // ff
            d.dynamics.push_back({1920 + 720, 90, 0});   // f
            const std::string txt = formatJianpu(d, key);
            const std::string html = renderHtml(d, key, "t");
            const std::string xml = renderMusicXml(d, key);
            check(occurrences(txt, "[f]") == 3 && occurrences(txt, "[ff]") == 2,
                  "三次往返五档都在文本谱 GOT=" + txt);
            check(occurrences(html, "class='dynx") == 4,
                  "HTML 四次往返换档各占一列（旧版只印两条）");
            check(occurrences(xml, "<offset>") == 4,
                  "MusicXML 四条 <offset> 都在原小节");
            const size_t b2 = txt.find('|', txt.find('|') + 1);
            check(occurrences(txt.substr(0, b2), "[ff]") == 2,
                  "回返的 ff 不许被推迟到下一小节行首");
        }
        // B：+7t 的 ff 与 +50t 的回返 f 挤在同一个网格里
        {
            MidiData d = base();
            d.dynamics.push_back({1920 + 7, 110, 0});    // ff
            d.dynamics.push_back({1920 + 50, 90, 0});    // f（回返档）
            d.dynamics.push_back({1920 + 480, 110, 0});  // ff
            const std::string txt = formatJianpu(d, key);
            const std::string html = renderHtml(d, key, "t");
            const std::string xml = renderMusicXml(d, key);
            check(occurrences(txt, "[f]") == 2 && occurrences(txt, "[ff]") == 2,
                  "切点之后的回返档不被 markFrom=cut 吞掉 GOT=" + txt);
            check(occurrences(html, "class='dynx") == 3,
                  "HTML 三列各带一档");
            check(occurrences(xml, "<offset>") == 3,
                  "MusicXML 三条 <offset> 都在原小节");
            const size_t b2 = txt.find('|', txt.find('|') + 1);
            check(txt.find("[f]") < b2,
                  "回返的 f 不许被推到下一小节行首");
        }
    }

    // ---- v1.283.0：末小节之后的记号不进页眉摘要 / 声明 / 诊断计数 ----
    // 只有第 1 小节 4 个四分音符；tempo/key/meter/marker/CC11 全落在 tick
    // 1920（第 2 小节线），三端谱面只画到第 1 小节，这些记号没有任何一端
    // 承载。旧版摘要按整份 MIDI 网格算小节号，写出「♩=120 → 90(第2小节)」
    // 「1=C → 1=G(第2小节)」「4/4 → 3/4(第2小节)」「力度 3 · 渐强 1 · 段落 2」。
    {
        const KeyEstimate key{0, true};
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.timeSig = TimeSignature{4, 2, true};
        d.keySig = KeySignature{0, false, true};
        d.applyKeyChanges = true;
        d.trackNames[0] = "Piano";
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;
        for (int i = 0; i < 4; i++) {
            n.pitch = 60 + i; n.startTicks = i * 480; n.startSeconds = i * 0.5;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            d.notes.push_back(n);
        }
        d.tempoChanges = {{0, 120.0}, {1920, 90.0}};
        d.keySigChanges = {{0, KeySignature{0, false, true}},
                           {1920, KeySignature{1, false, true}}};
        d.timeSigChanges = {{0, TimeSignature{4, 2, true}},
                            {1920, TimeSignature{3, 2, true}}};
        d.markers = {{0, "Intro"}, {1920, "Tail"}};
        d.dynamics = {{1920, 60, 0}, {2160, 90, 0}, {2400, 110, 0}};

        const BarGrid g = barGridOf(d);
        check(notatedSpanEnd(d, g) == 1920,
              "notatedSpanEnd 是最后一个小节（含音）的右端 1920");
        check(tempoSummary(d) == "♩=120",
              "末小节之后的变速不进页眉摘要: " + tempoSummary(d));
        check(tempoChangeCount(d) == 0, "末小节之后的变速不计入变速处数");
        check(meterSummary(d) == "4/4",
              "末小节之后的变拍不进页眉摘要: " + meterSummary(d));
        const KeyMap keys(d, key);
        check(keys.summary(g) == "1=C 大调" && !keys.hasChange(),
              "末小节之后的转调不进页眉摘要: " + keys.summary(g));
        const ExpressionMap em(d);
        check(em.summary() == "段落 1",
              "末小节之后的力度/楔形/段落不进声明: " + em.summary());
        const std::string txt = formatJianpu(d, key);
        check(txt.find("第2小节") == std::string::npos &&
              txt.find("♩=120 →") == std::string::npos,
              "文本谱页眉不出现不存在的第 2 小节记号");
        check(renderHtml(d, key, "t").find("1=G(第2小节)") == std::string::npos,
              "HTML 页眉不出现不存在的第 2 小节转调");
        check(renderMusicXml(d, key).find("<fifths>1</fifths>") == std::string::npos,
              "MusicXML 仍只有曲首调号");

        // 同小节里 C→G→C：吸附到小节线后终值落回曲首调，那不是转调，
        // 摘要不能写成「1=C 大调 → 1=C(第1小节)」。
        MidiData rt = d;
        rt.tempoChanges.clear();
        rt.timeSigChanges.clear();
        rt.markers.clear();
        rt.dynamics.clear();
        rt.keySigChanges = {{0, KeySignature{0, false, true}},
                            {480, KeySignature{1, false, true}},
                            {960, KeySignature{0, false, true}}};
        const KeyMap rtKeys(rt, key);
        check(rtKeys.summary(g) == "1=C 大调",
              "同小节转回调不写出 1=C → 1=C(第1小节): " + rtKeys.summary(g));
    }

    // ---- v1.284.0：转调 / 渐慢统计接口与实印记号同口径 ----
    // A 同小节 C→G→C：两次转调吸附到小节线后终值落回曲首调，页眉与三端实印
    //   0 处；旧版 CLI 诊断与网页 key_change_count 按原始 0x59 事件数报 2 处。
    // B 末小节之后的转调 / 渐慢：v1.283.0 已裁页眉与 CLI 诊断，但网页提示用
    //   的 key_change_count / tempo_ramp_count 仍把尾后记号算进去。
    {
        const KeyEstimate key{0, true};
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.timeSig = TimeSignature{4, 2, true};
        d.keySig = KeySignature{0, false, true};
        d.applyKeyChanges = true;
        d.trackNames[0] = "Piano";
        NoteEvent n;
        n.track = 0; n.channel = 0; n.velocity = 96;
        for (int i = 0; i < 4; i++) {
            n.pitch = 60 + i; n.startTicks = i * 480; n.startSeconds = i * 0.5;
            n.durationTicks = 480; n.durationSeconds = 0.5;
            d.notes.push_back(n);
        }
        // A 同小节往返
        MidiData rt = d;
        rt.tempoChanges = {{0, 120.0}};
        rt.keySigChanges = {{0, KeySignature{0, false, true}},
                            {960, KeySignature{1, false, true}},
                            {1440, KeySignature{0, false, true}}};
        const BarGrid rg = barGridOf(rt);
        check(KeyMap(rt, key).summary(rg) == "1=C 大调",
              "同小节转调往返摘要不写 1=C → 1=C(第1小节)");
        check(keyModulationCount(rt) == 0,
              "同小节 C→G→C 吸附后实印 0 处转调: " + std::to_string(keyModulationCount(rt)));
        // 跨小节前的第 1 小节内真转调仍计 1 处
        MidiData one = d;
        one.tempoChanges = {{0, 120.0}};
        one.keySigChanges = {{0, KeySignature{0, false, true}},
                             {960, KeySignature{1, false, true}}};
        check(keyModulationCount(one) == 1, "小节内一次真转调仍计 1 处");
        // B 尾后转调：共享计数为 0（v1.283 已裁页眉，这里钉住同一份计数）
        MidiData tailKey = d;
        tailKey.tempoChanges = {{0, 120.0}, {1920, 90.0}};
        tailKey.keySigChanges = {{0, KeySignature{0, false, true}},
                                 {1920, KeySignature{1, false, true}}};
        check(keyModulationCount(tailKey) == 0,
              "末小节之后的转调不计入实印转调点数");
        check(KeyMap(tailKey, key).summary(barGridOf(tailKey)) == "1=C 大调",
              "尾后转调不进页眉转调链");

        // C 尾后渐慢：小节内 90@960 是真变速（计 1），tick 1920 起连续
        //   9 个节点 100→60 的 rit. 没有谱行承载（渐变计 0）。
        MidiData ramp = d;
        ramp.tempoChanges = {{0, 120.0}, {960, 90.0}};
        for (int k = 0; k < 9; k++)
            ramp.tempoChanges.push_back({1920 + k * 120, 100.0 - k * 5.0});
        check(tempoChangeCount(ramp) == 1,
              "尾后渐慢不改变小节内那一次变速的处数: " + std::to_string(tempoChangeCount(ramp)));
        check(tempoRampCount(ramp) == 0,
              "末小节之后的 rit. 不计入实印渐慢记号数: " + std::to_string(tempoRampCount(ramp)));
        check(tempoSummary(ramp) == "♩=120 → 90(第1小节)",
              "尾后渐慢不进页眉速度链: " + tempoSummary(ramp));
        const std::string rh = renderHtml(ramp, key, "t");
        check(rh.find("rit.") == std::string::npos &&
              rh.find("accel.") == std::string::npos,
              "尾后渐慢不在 HTML 谱面印 rit./accel.");
        // D 小节内真实渐快仍计 1（反向：裁切不许把谱面内那段也吃掉）
        MidiData up = d;
        up.tempoChanges = {{0, 120.0}};
        for (int k = 0; k < 6; k++)
            up.tempoChanges.push_back({480 + k * 120, 125.0 + k * 5.0});
        check(tempoRampCount(up) == 1,
              "小节内真渐快仍计 1 处: " + std::to_string(tempoRampCount(up)));
    }

    // ---- v1.299.0：SVG 五线谱从 MusicXML 同一份产物渲染 ----
    // 只从 renderMusicXml() 的文本出发，不另开一条 MidiData 判据；否则音名
    // 拼写 / 连音 / 歌词在两条路上各自正确也会彼此说谎（#66/#70）。
    {
        check(renderStaffSvg("").empty(), "空输入不交出半张谱");
        check(renderStaffSvg("<score-partwise><part/></score-partwise>").empty(),
              "没有 measure 的 XML 不交出空谱");

        const KeyEstimate ck{0, true};
        MidiData dm;
        dm.division = 480;
        dm.timeSig.valid = true;
        dm.timeSig = TimeSignature{4, 2, true};
        dm.keySig = KeySignature{0, false, true};
        dm.trackNames[0] = "Vocal";
        NoteEvent cn;
        cn.track = 0; cn.channel = 0; cn.velocity = 96; cn.durationTicks = 480;
        for (int i = 0; i < 4; ++i) {
            cn.pitch = 60 + i; cn.startTicks = i * 480;
            cn.startSeconds = i * 0.5; cn.durationSeconds = 0.5;
            dm.notes.push_back(cn);
        }
        const std::string cx = renderMusicXml(dm, ck);
        const std::string cs = renderStaffSvg(cx);
        check(cs.find("<svg xmlns=") != std::string::npos &&
              cs.find("</svg>\n") != std::string::npos,
              "生成的 SVG 是完整文档");
        check(cs == renderStaffSvg(cx), "同一份 MusicXML 逐字节同输出（无时间戳）");
        auto countOf = [](const std::string& s, const std::string& needle) {
            size_t n = 0, p = 0;
            while ((p = s.find(needle, p)) != std::string::npos) { ++n; p += needle.size(); }
            return n;
        };
        check(countOf(cs, "class=\"notehead\"") == 4,
              "四颗音画出四个符头，实际 " + std::to_string(countOf(cs, "class=\"notehead\"")));
        check(countOf(cs, "class=\"staff\"") == 5,
              "一小节五行谱线，实际 " + std::to_string(countOf(cs, "class=\"staff\"")));
        check(countOf(cs, "class=\"clef\"") == 1, "高音谱号画在谱首");
        check(countOf(cs, "class=\"timesig\"") == 2, "拍号上下两个数字");

        // 手写 XML 把「连梁 / 歌词 / 延音线 / 和弦名 / 休止符」五种符号
        // 各放一份，钉住 SVG 元素数 == XML 标记数，而不是只数符头。
        const std::string hand =
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            "<score-partwise version=\"3.1\"><part-list><score-part id=\"P1\">"
            "<part-name>V</part-name></score-part></part-list>"
            "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
            "<key><fifths>0</fifths></key><time><beats>4</beats><beat-type>4</beat-type></time>"
            "<clef><sign>G</sign><line>2</line></clef></attributes>"
            "<harmony><root><root-step>C</root-step></root><kind>major</kind></harmony>"
            "<note><pitch><step>C</step><octave>4</octave></pitch><duration>240</duration>"
            "<voice>1</voice><type>eighth</type><beam number=\"1\">begin</beam>"
            "<tie type=\"start\"/><lyric number=\"1\"><syllabic>single</syllabic>"
            "<text>春</text></lyric></note>"
            "<note><pitch><step>D</step><octave>4</octave></pitch><duration>240</duration>"
            "<voice>1</voice><type>eighth</type><beam number=\"1\">end</beam>"
            "<tie type=\"stop\"/></note>"
            "<note><rest/><duration>480</duration><voice>1</voice><type>quarter</type></note>"
            "</measure></part></score-partwise>";
        const std::string hs = renderStaffSvg(hand);
        check(!hs.empty(), "手写 MusicXML 子集能出谱");
        check(countOf(hs, "class=\"notehead\"") == 2, "两个符头");
        // v1.312.0 起 <beam> 的 begin/end 状态连成一条横跨全组的梁（#124）：
        // 两颗八分 x=246/271（符干 x=240/265），符干朝上末端 76/71。
        check(countOf(hs, "class=\"beam\"") == 1 &&
              hs.find("data-level=\"1\" data-role=\"run\" "
                      "x1=\"240\" y1=\"76\" x2=\"265\" y2=\"71\"") !=
                  std::string::npos,
              "两个 <beam> 状态连成一条横跨组首尾符干的梁");
        check(countOf(hs, "class=\"tie\"") == 1, "一对 tie 画出一条弧线");
        check(countOf(hs, "class=\"lyric\"") == 1, "歌词挂到对应音符下");
        check(countOf(hs, "class=\"harmony\"") == 1 && countOf(hs, "class=\"rest\"") == 1,
              "和弦名与休止符都不丢");
        check(hs.find("春") != std::string::npos, "中文歌词原样写进 SVG");

        // v1.300.0：谱号 / 调号 / 拍号只在「每行首小节」与「记号变化的
        // 小节」画。早先每小节重复画一遍，16 小节会贴 16 把谱号、32 个
        // 拍号数字——数得对，谱面却不是给人读的五线谱（#70 同数≠同义）。
        auto mkMeasures = [](int n, bool vary) {
            std::string s = "<score-partwise version=\"3.1\"><part id=\"P1\">";
            for (int i = 1; i <= n; ++i) {
                s += "<measure number=\"" + std::to_string(i) + "\">";
                if (i == 1)
                    s += "<attributes><divisions>480</divisions><key><fifths>0</fifths>"
                         "</key><time><beats>4</beats><beat-type>4</beat-type></time>"
                         "<clef><sign>G</sign><line>2</line></clef></attributes>";
                if (vary && i == 2)
                    s += "<attributes><time><beats>3</beats>"
                         "<beat-type>4</beat-type></time></attributes>";
                s += "<note><pitch><step>C</step><octave>4</octave></pitch>"
                     "<duration>480</duration><type>quarter</type></note></measure>";
            }
            return s + "</part></score-partwise>";
        };
        const std::string five = renderStaffSvg(mkMeasures(5, false));
        check(countOf(five, "class=\"clef\"") == 2,
              "五小节跨两行谱，谱号只在每行首画一次");
        check(countOf(five, "class=\"timesig\"") == 4,
              "五小节跨两行谱，拍号只在每行首画一次");
        const std::string vary = renderStaffSvg(mkMeasures(2, true));
        check(countOf(vary, "class=\"clef\"") == 2,
              "变拍号小节补画谱号");
        check(countOf(vary, "class=\"timesig\"") == 4,
              "变拍号小节补画拍号");

        // v1.301.0：符干方向按五线谱惯例——中线以上朝下、以下朝上。
        // 高音谱表 sy=40、中线=60：C5(cy≈35) 应朝下(y2>y1)，
        // F4(cy≈75) 应朝上(y2<y1)。用已知音高钉住，不靠数符头个数。
        const std::string stemXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><divisions>480</divisions><key><fifths>0</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<clef><sign>G</sign><line>2</line></clef></attributes>"
            "<note><pitch><step>C</step><octave>5</octave></pitch>"
            "<duration>480</duration><type>quarter</type></note>"
            "<note><pitch><step>F</step><octave>4</octave></pitch>"
            "<duration>480</duration><type>quarter</type></note>"
            "</measure></part></score-partwise>";
        const std::string stems = renderStaffSvg(stemXml);
        auto stemDir = [](const std::string& s, size_t from) {
            size_t p = s.find("<line class=\"stem\"", from);
            if (p == std::string::npos) return 0;
            size_t a = s.find("y1=\"", p), b = s.find("y2=\"", p);
            if (a == std::string::npos || b == std::string::npos) return 0;
            int y1 = std::atoi(s.c_str() + a + 4), y2 = std::atoi(s.c_str() + b + 4);
            return y2 > y1 ? 1 : (y2 < y1 ? -1 : 0);  // +1 下 / -1 上
        };
        check(stemDir(stems, 0) == 1,
              "C5 在中线以上，符干朝下");
        check(stemDir(stems, stems.find("<line class=\"stem\"") + 1) == -1,
              "F4 在中线以下，符干朝上");

        // v1.302.0：<staff> 是 MusicXML 的子元素，不是 <note> 的属性。
        // 此前按属性读恒取 1，大谱表下行谱音符被当上行谱画到 treble 位置。
        // 大谱表 staff=2 的 C2：sy=yTop+64=124，bass 底线 G2=18，
        // 音级 14 → cy=124+40-(14-18)*5=184；若误读成 staff=1 则是 180。
        const std::string grandXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><divisions>480</divisions><key><fifths>0</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<staves>2</staves>"
            "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
            "<clef number=\"2\"><sign>F</sign><line>4</line></clef></attributes>"
            "<note><pitch><step>C</step><octave>5</octave></pitch>"
            "<duration>480</duration><type>quarter</type><staff>1</staff></note>"
            "<note><pitch><step>C</step><octave>2</octave></pitch>"
            "<duration>480</duration><type>quarter</type><staff>2</staff></note>"
            "</measure></part></score-partwise>";
        const std::string grand = renderStaffSvg(grandXml);
        auto headCy = [](const std::string& s, size_t from) {
            size_t p = s.find("<ellipse class=\"notehead\"", from);
            if (p == std::string::npos) return -1;
            size_t a = s.find("cy=\"", p);
            return a == std::string::npos ? -1 : std::atoi(s.c_str() + a + 4);
        };
        const size_t second = grand.find("<ellipse class=\"notehead\"") + 1;
        check(headCy(grand, 0) == 75,
              "大谱表上行谱 C5 落在 treble 位置 cy=75");
        check(headCy(grand, second) == 184,
              "大谱表下行谱 C2 落在 bass 位置 cy=184（不是误读的 180）");

        // v1.303.0：休止符没有音高，不能再按默认 step=""/octave=4 走音高
        // 映射（旧版高音谱表算到 staffY+50、低音谱表算到 staffY-10，随谱号
        // 翻转）。非全休止符画在本谱表中线 sy+20：quarter path 起点 y=66。
        const std::string restXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<note><rest/><duration>480</duration><type>quarter</type></note>"
            "</measure></part></score-partwise>";
        const std::string bassRestXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><clef><sign>F</sign><line>4</line></clef></attributes>"
            "<note><rest/><duration>480</duration><type>quarter</type></note>"
            "</measure></part></score-partwise>";
        auto restPathY = [](const std::string& s) {
            size_t p = s.find("<path class=\"rest\"");
            if (p == std::string::npos) return -1;
            size_t d = s.find(" d=\"M", p);
            if (d == std::string::npos) return -1;
            // d="M266 66l..."：跳过 x，取空格后的 y
            size_t sp = s.find(' ', d + 5);
            return sp == std::string::npos ? -1 : std::atoi(s.c_str() + sp + 1);
        };
        check(restPathY(renderStaffSvg(restXml)) == 66,
              "高音谱表休止符落在谱表中线（quarter path y=66）");
        check(restPathY(renderStaffSvg(bassRestXml)) == 66,
              "低音谱表休止符同样落在谱表中线（不随谱号翻转）");

        // v1.307.0：休止符几何按规范重钉（#119）：五线谱的线从下往上数，
        // 全休止符挂在第 4 线（treble sy+10=70）下方——矩形 70..77，path y=70；
        // 二分休止符坐在第 3 线（sy+20=80）上方——矩形 73..80，path y=73。
        // v1.304 曾把第 4 线当成 sy+30（path y=82，落到第二间），二分跨中线
        // （path y=77，矩形 77..84）。
        const std::string wholeRestXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<note><rest/><duration>1920</duration><type>whole</type></note>"
            "</measure></part></score-partwise>";
        check(restPathY(renderStaffSvg(wholeRestXml)) == 70,
              "全休止符挂第 4 线下方（whole path y=70，矩形 70..77）");
        const std::string halfRestXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<note><rest/><duration>960</duration><type>half</type></note>"
            "</measure></part></score-partwise>";
        check(restPathY(renderStaffSvg(halfRestXml)) == 73,
              "二分休止符坐第 3 线上方（half path y=73，矩形 73..80）");

        // v1.307.0：附点必须落在间里（不能压线）。压线音取上方一间、间中音
        // 取同一间；带附点的休止符画附点于第三间（sy+15=75）。旧版一律 y-3
        // （57/72），且 drawRest() 根本不画休止符的附点。
        auto dotCys = [](const std::string& s) {
            std::vector<int> ys;
            size_t p = 0;
            while ((p = s.find("<circle class=\"dot\"", p)) != std::string::npos) {
                size_t y = s.find("cy=\"", p);
                if (y == std::string::npos) break;
                ys.push_back(std::atoi(s.c_str() + y + 4));
                p = y;
            }
            return ys;
        };
        const std::string dottedLineXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<note><pitch><step>F</step><octave>5</octave></pitch>"
            "<duration>720</duration><type>quarter</type><dot/></note>"
            "</measure></part></score-partwise>";
        check(dotCys(renderStaffSvg(dottedLineXml)) == std::vector<int>({55}),
              "压顶线音 F5（ny=60）的附点放上方一间（cy=55），不压线");
        const std::string dottedSpaceXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<note><pitch><step>C</step><octave>5</octave></pitch>"
            "<duration>720</duration><type>quarter</type><dot/></note>"
            "</measure></part></score-partwise>";
        check(dotCys(renderStaffSvg(dottedSpaceXml)) == std::vector<int>({75}),
              "间中音 C5（ny=75）的附点留在同一间（cy=75）");
        const std::string dottedRestXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<note><rest/><duration>720</duration><type>quarter</type><dot/></note>"
            "</measure></part></score-partwise>";
        check(dotCys(renderStaffSvg(dottedRestXml)) == std::vector<int>({75}),
              "带附点的休止符画出附点，落在第三间（sy+15=75）而不是留空");

        // v1.305.0：调号按本谱表线间落位，不能按 i%3 排螺旋（3 个降号第 2 个
        // 就掉出谱表底线），低音谱表也不能照搬高音位置。sy=60：treble 2 个
        // 升号 F5/C5 中心在 60/75（基线 +5 → 65/80）；bass 3 个降号 B2/E3/A2
        // 中心在 90/75/95（基线 95/80/100）。
        auto keyYs = [](const std::string& s) {
            std::vector<int> ys;
            size_t p = 0;
            while ((p = s.find("<text class=\"keysig\"", p)) != std::string::npos) {
                size_t y = s.find("y=\"", p);
                if (y == std::string::npos) break;
                ys.push_back(std::atoi(s.c_str() + y + 3));
                p = y;
            }
            return ys;
        };
        const std::string keyTrebleXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><key><fifths>2</fifths></key>"
            "<clef><sign>G</sign><line>2</line></clef></attributes>"
            "</measure></part></score-partwise>";
        check(keyYs(renderStaffSvg(keyTrebleXml)) == std::vector<int>({65, 80}),
              "高音谱表 2 个升号落在 F5/C5 线间（y=65/80）");
        const std::string keyBassXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><key><fifths>-3</fifths></key>"
            "<clef><sign>F</sign><line>4</line></clef></attributes>"
            "</measure></part></score-partwise>";
        check(keyYs(renderStaffSvg(keyBassXml)) == std::vector<int>({95, 80, 100}),
              "低音谱表 3 个降号按低音线间落位（y=95/80/100）");
        const std::string keyGrandXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><staves>2</staves><key><fifths>1</fifths></key>"
            "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
            "<clef number=\"2\"><sign>F</sign><line>4</line></clef></attributes>"
            "</measure></part></score-partwise>";
        check(keyYs(renderStaffSvg(keyGrandXml)) == std::vector<int>({65, 139}),
              "大谱表两行调号各按本行谱号落位（y=65/139）");

        // v1.306.0：加线只画到符头压住的那条线，不再为谱表外第一间的音符
        // 多补一条。旧版循环用 y-5 / y+5 的余量，G5（sy-5）与 D4（sy+45）
        // 这类不压线的音也被补出假加线；A5/C4 的合法加线必须保留。
        auto ledgerYs = [](const std::string& s) {
            std::vector<int> ys;
            size_t p = 0;
            while ((p = s.find("<line class=\"ledger\"", p)) != std::string::npos) {
                size_t y = s.find("y1=\"", p);
                if (y == std::string::npos) break;
                ys.push_back(std::atoi(s.c_str() + y + 4));
                p = y;
            }
            return ys;
        };
        auto onePitchXml = [](const char* step, int oct) {
            return std::string(
                "<score-partwise><part id=\"P1\"><measure number=\"1\">"
                "<note><pitch><step>") + step + "</step><octave>" +
                std::to_string(oct) + "</octave></pitch>"
                "<duration>480</duration><type>quarter</type></note>"
                "</measure></part></score-partwise>";
        };
        check(ledgerYs(renderStaffSvg(onePitchXml("G", 5))).empty(),
              "高音谱表 G5 悬在顶线上方第一间，不画加线");
        check(ledgerYs(renderStaffSvg(onePitchXml("D", 4))).empty(),
              "高音谱表 D4 悬在底线下第一间，不画加线");
        check(ledgerYs(renderStaffSvg(onePitchXml("A", 5))) == std::vector<int>({50}),
              "压在加线上的 A5 保留一条加线（y=50）");
        check(ledgerYs(renderStaffSvg(onePitchXml("C", 4))) == std::vector<int>({110}),
              "C4 下加一线保留（y=110）");
        check(ledgerYs(renderStaffSvg(onePitchXml("C", 6))) == std::vector<int>({50, 40}),
              "C6 两条加线都画全（y=50/40）");

        // v1.308.0：演奏法记号（#120）。旧版把 MusicXML 元素名当文字印出来
        // （谱面上写着 staccatissimo），且一颗音只能留一个记号（后一个覆盖
        // 前一个）。现在画成图形符号并带 data-mark；同音多个记号沿 x 并排
        // 14px，落在符干对侧。F4（cy=95，朝上符干）双记号在下；C5（cy=75，
        // 朝下符干）的 staccatissimo 在上方、楔尖朝符头，trill 印 tr 文本。
        const std::string articTwoXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><divisions>480</divisions><key><fifths>0</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<clef><sign>G</sign><line>2</line></clef></attributes>"
            "<note><pitch><step>F</step><octave>4</octave></pitch>"
            "<duration>480</duration><type>quarter</type><notations><articulations>"
            "<staccato/><tenuto/></articulations></notations></note>"
            "<note><pitch><step>C</step><octave>5</octave></pitch>"
            "<duration>480</duration><type>quarter</type><notations><articulations>"
            "<staccatissimo/></articulations><ornaments><trill-mark/></ornaments>"
            "</notations></note>"
            "</measure></part></score-partwise>";
        const std::string at = renderStaffSvg(articTwoXml);
        auto numAt = [](const std::string& s, size_t pos, const char* key) {
            const std::string k = std::string(key) + "=\"";
            const size_t p = s.find(k, pos);
            return p == std::string::npos ? -999 : std::atoi(s.c_str() + p + k.size());
        };
        const size_t pSt = at.find("data-mark=\"staccato\"");
        const size_t pTe = at.find("data-mark=\"tenuto\"");
        check(countOf(at, "class=\"artic\"") == 4 &&
              pSt != std::string::npos && pTe != std::string::npos && pSt < pTe,
              "同音两个记号都保留且按 XML 顺序输出，实际 " +
              std::to_string(countOf(at, "class=\"artic\"")));
        check(at.find("data-mark=\"staccatissimo\"") != std::string::npos &&
              at.find(">staccatissimo</text>") == std::string::npos &&
              at.find(">staccato</text>") == std::string::npos &&
              at.find(">tenuto</text>") == std::string::npos,
              "演奏法画成符号，不把元素名当文字印出来");
        const int scx = numAt(at, pSt, "cx");
        const int teMid = (numAt(at, pTe, "x1") + numAt(at, pTe, "x2")) / 2;
        check(scx == 239 && teMid == 253 && numAt(at, pSt, "cy") == 111 &&
              numAt(at, pTe, "y1") == 111,
              "同音双记号在符干下方并排 14px（x=239/253, y=111）");
        const size_t pSs = at.find("data-mark=\"staccatissimo\"");
        check(pSs != std::string::npos &&
              at.find("points=\"286,55 292,55 289,63\"", pSs) != std::string::npos,
              "staccatissimo 在符头上方（y=59）且楔尖朝下（63）指向符头");
        check(at.find(">tr</text>", at.find("data-mark=\"trill-mark\"")) != std::string::npos &&
              at.find(">trill-mark</text>") == std::string::npos,
              "颤音记号印 tr 文本，不印英文原名");

        // v1.309.0：符尾（#121）。旧版只画符干不画符尾，无连梁的八分/十六分
        // 音符与四分音符长得一样。六颗音里只有三颗该挂符尾：无梁八分、无梁
        // 十六分、以及符干朝下的八分（C5 在中线及以上）；带 <beam> 的两颗与
        // 四分音符一颗都不许挂。符尾挂在符干末端、每条沿符干朝符头挪 8px、
        // 永远朝符干右侧弯（符干朝下时朝右上弯）。
        const std::string flagXml =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><divisions>480</divisions><key><fifths>0</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<clef><sign>G</sign><line>2</line></clef></attributes>"
            "<note><pitch><step>F</step><octave>4</octave></pitch>"
            "<duration>240</duration><type>eighth</type></note>"
            "<note><pitch><step>E</step><octave>4</octave></pitch>"
            "<duration>120</duration><type>16th</type></note>"
            "<note><pitch><step>D</step><octave>4</octave></pitch>"
            "<duration>120</duration><type>16th</type>"
            "<beam number=\"1\">begin</beam></note>"
            "<note><pitch><step>E</step><octave>4</octave></pitch>"
            "<duration>120</duration><type>16th</type>"
            "<beam number=\"1\">end</beam></note>"
            "<note><pitch><step>G</step><octave>4</octave></pitch>"
            "<duration>480</duration><type>quarter</type></note>"
            "<note><pitch><step>C</step><octave>5</octave></pitch>"
            "<duration>240</duration><type>eighth</type></note>"
            "</measure></part></score-partwise>";
        const std::string fl = renderStaffSvg(flagXml);
        auto flagD = [&fl](const std::string& key) {
            const size_t p = fl.find(key);
            if (p == std::string::npos) return std::string();
            const size_t d = fl.find("d=\"", p);
            if (d == std::string::npos) return std::string();
            return fl.substr(d + 3, fl.find('"', d + 3) - d - 3);
        };
        auto mCount = [](const std::string& d) {
            int c = 0;
            for (char ch : d) if (ch == 'M') ++c;
            return c;
        };
        const std::string d16 = flagD("data-flags=\"2\" data-type=\"16th\"");
        const std::string d8a = flagD("data-flags=\"1\" data-type=\"eighth\"");
        check(countOf(fl, "class=\"flag\"") == 3 &&
              fl.find("data-type=\"quarter\"") == std::string::npos &&
              mCount(d16) == 2 && !d8a.empty(),
              "只有无梁的八分/十六分与朝下八分挂符尾（共 3 条），四分与连梁音不挂");
        int x1 = 0, y1 = 0, x2 = 0, y2 = 0;
        const size_t p2 = d16.find('M', d16.find('M') + 1);
        if (sscanf(d16.c_str(), "M%d %d", &x1, &y1) == 2 && p2 != std::string::npos)
            sscanf(d16.c_str() + p2, "M%d %d", &x2, &y2);
        check(!d16.empty() && p2 != std::string::npos && x2 == x1 && y2 == y1 + 8 &&
              d16.find("q12 5 7 13") != std::string::npos,
              "十六分两条符尾同挂在符干上、每条朝符头挪 8px 且朝右下方弯");
        check(fl.find("q12 -5 7 -13") != std::string::npos,
              "符干朝下（C5）的符尾挂在下方末端、朝右上方弯");

        // v1.310.0：连音线（#122）。旧版固定画在符头上方 y-20、控制点只按
        // 起音 y1-36（两音符干朝上时弧线从符干中间穿过，7 处素材 6 处弧顶偏
        // 高）；只存两个 bool、按 voice 单键，嵌套 number 互相覆盖；换行清空。
        // 下面三份 XML 都是两颗四分音（C4=110、D4=105，x=246/296，谱表
        // y_top=60）。带歌词/无歌词/placement 各核一次落侧与弧顶。
        const std::string slHead =
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><divisions>480</divisions><key><fifths>0</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<clef><sign>G</sign><line>2</line></clef></attributes>";
        const std::string slTail = "</measure></part></score-partwise>";
        const std::string c4Lyr =
            "<note><pitch><step>C</step><octave>4</octave></pitch>"
            "<duration>480</duration><voice>1</voice><type>quarter</type>"
            "<lyric><syllabic>begin</syllabic><text>a</text></lyric>"
            "<notations><slur type=\"start\" number=\"1\"/></notations></note>";
        const std::string d4Lyr =
            "<note><pitch><step>D</step><octave>4</octave></pitch>"
            "<duration>480</duration><voice>1</voice><type>quarter</type>"
            "<lyric><extend/></lyric>"
            "<notations><slur type=\"stop\" number=\"1\"/></notations></note>";
        const std::string c4Free =
            "<note><pitch><step>C</step><octave>4</octave></pitch>"
            "<duration>480</duration><voice>1</voice><type>quarter</type>"
            "<notations><slur type=\"start\" number=\"1\"/></notations></note>";
        const std::string d4Free =
            "<note><pitch><step>D</step><octave>4</octave></pitch>"
            "<duration>480</duration><voice>1</voice><type>quarter</type>"
            "<notations><slur type=\"stop\" number=\"1\"/></notations></note>";
        const std::string slLyr = renderStaffSvg(slHead + c4Lyr + d4Lyr + slTail);
        check(countOf(slLyr, "class=\"slur\"") == 1 &&
              slLyr.find("d=\"M246 90 Q271 69 296 85\"") != std::string::npos,
              "带歌词起音的连音线在符头上方 20px、弧顶按两端更低侧再外移 16px 且居中");
        const std::string slFree = renderStaffSvg(slHead + c4Free + d4Free + slTail);
        check(slFree.find("d=\"M246 130 Q271 146 296 125\"") != std::string::npos,
              "无歌词、符干朝上的音，连音线落在符头下方（不再压住符干）");
        const std::string c4Up =
            "<note><pitch><step>C</step><octave>4</octave></pitch>"
            "<duration>480</duration><voice>1</voice><type>quarter</type>"
            "<lyric><syllabic>begin</syllabic><text>a</text></lyric>"
            "<notations><slur type=\"start\" number=\"1\" placement=\"above\"/>"
            "</notations></note>";
        const std::string c4Down =
            "<note><pitch><step>C</step><octave>4</octave></pitch>"
            "<duration>480</duration><voice>1</voice><type>quarter</type>"
            "<notations><slur type=\"start\" number=\"1\" placement=\"below\"/>"
            "</notations></note>";
        check(renderStaffSvg(slHead + c4Up + d4Lyr + slTail)
                  .find("d=\"M246 90 Q271 69 296 85\"") != std::string::npos &&
              renderStaffSvg(slHead + c4Down + d4Free + slTail)
                  .find("d=\"M246 130 Q271 146 296 125\"") != std::string::npos,
              "placement=above/below 显式指定压过「带歌词一律上方」与符干对侧规则");
        // 嵌套：同声部 number 1（C4→F4）与 number 2（D4→E4）并行，内圈先合拢。
        auto qn = [](const char* step, const char* slurXml) {
            return std::string("<note><pitch><step>") + step +
                   "</step><octave>4</octave></pitch><duration>480</duration>"
                   "<voice>1</voice><type>quarter</type>" + slurXml + "</note>";
        };
        const std::string slNest = renderStaffSvg(
            slHead + qn("C", "<notations><slur type=\"start\" number=\"1\"/></notations>") +
            qn("D", "<notations><slur type=\"start\" number=\"2\"/></notations>") +
            qn("E", "<notations><slur type=\"stop\" number=\"2\"/></notations>") +
            qn("F", "<notations><slur type=\"stop\" number=\"1\"/></notations>") + slTail);
        const size_t nInner = slNest.find("d=\"M271 125 Q283 141 296 120\"");
        const size_t nOuter = slNest.find("d=\"M246 130 Q283 146 321 115\"");
        check(countOf(slNest, "class=\"slur\"") == 2 && nInner != std::string::npos &&
              nOuter != std::string::npos && nInner < nOuter,
              "同声部两条嵌套连音线按 number 各自配对成弧、内圈先输出");
        // 孤立 stop：无起音不画幽灵弧（旧版补一段 nx-24 短弧）。
        const std::string slOrphan = renderStaffSvg(
            slHead + d4Free + slTail);
        check(countOf(slOrphan, "class=\"slur\"") == 0,
              "只有 stop 没有 start 的孤立连音线不画幽灵弧");
        // 跨小节（同一行）：m1 的 C4 起弧到 m2 的 D4（x=456）收尾。
        const std::string slCrossM = renderStaffSvg(
            slHead + c4Free +
            "<note><rest/><duration>480</duration><voice>1</voice>"
            "<type>quarter</type></note></measure>"
            "<measure number=\"2\">" + d4Free + "</measure>"
            "</part></score-partwise>");
        check(countOf(slCrossM, "class=\"slur\"") == 1 &&
              slCrossM.find("d=\"M246 130 Q351 146 456 125\"") != std::string::npos,
              "跨小节连音线按第二小节符头 x=456 收尾、弧顶仍在正中");
        // 跨谱行：第 4 小节 C4 起弧，第 5 小节（第二行 y_top=250）D4 收弧。
        const std::string slCrossS = renderStaffSvg(
            slHead +
            "<note><rest/><duration>1920</duration><voice>1</voice><type>whole</type>"
            "</note></measure><measure number=\"2\">"
            "<note><rest/><duration>1920</duration><voice>1</voice><type>whole</type>"
            "</note></measure><measure number=\"3\">"
            "<note><rest/><duration>1920</duration><voice>1</voice><type>whole</type>"
            "</note></measure><measure number=\"4\">" + c4Free + "</measure>"
            "<measure number=\"5\">" + d4Free + "</measure></part></score-partwise>");
        const std::string xsOut = "d=\"M876 130 Q927 146 978 130\"";
        const std::string xsIn = "d=\"M234 320 Q240 336 246 315\"";
        check(countOf(slCrossS, "class=\"slur\"") == 2 &&
              slCrossS.find(xsOut) != std::string::npos &&
              slCrossS.find(xsIn) != std::string::npos &&
              slCrossS.find(xsOut) < slCrossS.find(xsIn),
              "跨谱行连音线在行末画到右边界内 12px、下一行从记谱区左端续接成第二段");

        // v1.311.0：延音线（#123）。旧版固定画在符头上方 y-14、按 voice 单键
        // 且每换谱行清空：符干朝上的音弧线压符干、跨谱行只剩 nx-24 幽灵弧、
        // 和弦同声部各音互相顶掉。坐标同 v1.310 连音线用例（C4=110、E4=100、
        // 跨小节 x=246/456），端点外移 14px、弧顶再外移 14px，落符干对侧。
        const std::string tnS =
            "<tie type=\"start\"/><notations><tied type=\"start\"/></notations>";
        const std::string tnE =
            "<tie type=\"stop\"/><notations><tied type=\"stop\"/></notations>";
        auto tn = [](const char* step, const char* octv, bool chord,
                     const std::string& ties) {
            return std::string("<note>") + (chord ? "<chord/>" : "") +
                   "<pitch><step>" + step + "</step><octave>" + octv +
                   "</octave></pitch><duration>480</duration><voice>1</voice>"
                   "<type>quarter</type>" + ties + "</note>";
        };
        const std::string tieUp = renderStaffSvg(
            slHead + tn("C", "4", false, tnS) + "</measure>"
            "<measure number=\"2\">" + tn("C", "4", false, tnE) + slTail);
        check(countOf(tieUp, "class=\"tie\"") == 1 &&
              tieUp.find("d=\"M246 124 Q351 138 456 124\"") != std::string::npos,
              "符干朝上的延音线落在符头下方 14px、弧顶按两端更外一侧再外移 14px");
        const std::string tieLyr = renderStaffSvg(
            slHead + tn("C", "4", false,
                        "<lyric><syllabic>begin</syllabic><text>a</text></lyric>" + tnS) +
            "</measure><measure number=\"2\">" +
            tn("C", "4", false, tnE) + slTail);
        check(tieLyr.find("d=\"M246 96 Q351 82 456 96\"") != std::string::npos,
              "起音带歌词时延音线一律上方（不被下方歌词占位顶下去）");
        const std::string tieChord = renderStaffSvg(
            slHead + tn("C", "4", false, tnS) + tn("E", "4", true, tnS) +
            "</measure><measure number=\"2\">" +
            tn("C", "4", false, tnE) + tn("E", "4", true, tnE) + slTail);
        check(countOf(tieChord, "class=\"tie\"") == 2 &&
              tieChord.find("d=\"M246 124 Q351 138 456 124\"") != std::string::npos &&
              tieChord.find("d=\"M246 114 Q351 128 456 114\"") != std::string::npos,
              "和弦同声部两颗音各按 (音高, number) 配对成弧，不互相顶掉起音");
        const std::string tieCross = renderStaffSvg(
            slHead +
            "<note><rest/><duration>1920</duration><voice>1</voice><type>whole</type>"
            "</note></measure><measure number=\"2\">"
            "<note><rest/><duration>1920</duration><voice>1</voice><type>whole</type>"
            "</note></measure><measure number=\"3\">"
            "<note><rest/><duration>1920</duration><voice>1</voice><type>whole</type>"
            "</note></measure><measure number=\"4\">" + tn("C", "4", false, tnS) +
            "</measure><measure number=\"5\">" + tn("C", "4", false, tnE) +
            "</measure></part></score-partwise>");
        check(countOf(tieCross, "class=\"tie\"") == 2 &&
              tieCross.find("d=\"M876 124 Q927 138 978 124\"") != std::string::npos &&
              tieCross.find("d=\"M234 314 Q240 328 246 314\"") != std::string::npos,
              "跨谱行延音线在行末画到右边界内 12px、下一行从记谱区左端续接成第二段");
        // v1.312.0：连梁（#124）。旧版每个 <beam> 画一条固定 [nx, nx+22] 的水平
        // 短线：组内各音互不相连、多级梁叠在同一条 y、钩形梁不认、和弦重复写
        // 的 beam 叠画、混向组里梁落到符干另一侧。坐标同 v1.310/311 用例
        // （y_top=60、C4=110、D4=105、G4=90、A4=85、C5=75；符干朝上贴 x-6、
        // 末端 y-34；多级梁向符头方向偏 8px）。
        auto bn = [](const char* step, const char* octv, int dur,
                     const std::string& beams, bool chord = false) {
            return std::string("<note>") + (chord ? "<chord/>" : "") +
                   "<pitch><step>" + step + "</step><octave>" + octv +
                   "</octave></pitch><duration>" + std::to_string(dur) +
                   "</duration><voice>1</voice><type>eighth</type>" +
                   beams + "</note>";
        };
        const std::string bBegin = "<beam number=\"1\">begin</beam>";
        const std::string bCont = "<beam number=\"1\">continue</beam>";
        const std::string bEnd = "<beam number=\"1\">end</beam>";
        const std::string beamGrp = renderStaffSvg(
            slHead + bn("C", "4", 240, bBegin) + bn("C", "4", 240, bCont) +
            bn("D", "4", 240, bEnd) + slTail);
        check(countOf(beamGrp, "class=\"beam\"") == 1 &&
              beamGrp.find("data-level=\"1\" data-role=\"run\" "
                           "x1=\"240\" y1=\"76\" x2=\"306\" y2=\"71\"") !=
                  std::string::npos,
              "3 个 <beam> 状态连成 1 条横跨组首尾符干的斜梁（不再各画 22px 短线）");
        const std::string beam16 = renderStaffSvg(
            slHead +
            bn("C", "4", 120, "<beam number=\"1\">begin</beam>"
                              "<beam number=\"2\">begin</beam>") +
            bn("D", "4", 120, "<beam number=\"1\">end</beam>"
                              "<beam number=\"2\">end</beam>") + slTail);
        check(countOf(beam16, "class=\"beam\"") == 2 &&
              beam16.find("data-level=\"1\" data-role=\"run\" "
                          "x1=\"240\" y1=\"76\" x2=\"290\" y2=\"71\"") !=
                  std::string::npos &&
              beam16.find("data-level=\"2\" data-role=\"run\" "
                          "x1=\"240\" y1=\"84\" x2=\"290\" y2=\"79\"") !=
                  std::string::npos,
              "十六分音符第 2 级梁向符头方向偏 8px，不再与第 1 级梁叠在同一 y");
        const std::string beamHook = renderStaffSvg(
            slHead +
            bn("C", "4", 120, "<beam number=\"1\">begin</beam>"
                              "<beam number=\"2\">forward hook</beam>") +
            bn("C", "4", 240, bCont) +
            bn("C", "4", 120, "<beam number=\"1\">end</beam>"
                              "<beam number=\"2\">backward hook</beam>") + slTail);
        check(countOf(beamHook, "class=\"beam\"") == 3 &&
              beamHook.find("data-level=\"2\" data-role=\"forward hook\" "
                            "x1=\"240\" y1=\"84\" x2=\"252\" y2=\"84\"") !=
                  std::string::npos &&
              beamHook.find("data-level=\"2\" data-role=\"backward hook\" "
                            "x1=\"303\" y1=\"84\" x2=\"315\" y2=\"84\"") !=
                  std::string::npos,
              "16-8-16 的次梁两端各成钩形：forward 向右 12px、backward 向左 12px");
        const std::string beamMixed = renderStaffSvg(
            slHead + bn("A", "4", 240, bBegin) + bn("C", "5", 240, bEnd) + slTail);
        check(countOf(beamMixed, "class=\"beam\"") == 1 &&
              beamMixed.find("data-level=\"1\" data-role=\"run\" "
                             "x1=\"240\" y1=\"51\" x2=\"290\" y2=\"41\"") !=
                  std::string::npos &&
              beamMixed.find("<line class=\"stem\" x1=\"240\" y1=\"85\" "
                             "x2=\"240\" y2=\"51\" stroke-width=\"1\"/>") !=
                  std::string::npos &&
              beamMixed.find("<line class=\"stem\" x1=\"290\" y1=\"75\" "
                             "x2=\"290\" y2=\"41\" stroke-width=\"1\"/>") !=
                  std::string::npos,
              "A4+C5 混向组按离中线最远者统一符干：平手取 A4 → 两颗都朝上、符干伸到梁线");
        const std::string beamChord2 = renderStaffSvg(
            slHead + bn("C", "4", 240, bBegin) +
            bn("E", "4", 240, bBegin, true) + bn("D", "4", 240, bEnd) + slTail);
        check(countOf(beamChord2, "class=\"beam\"") == 1 &&
              beamChord2.find("data-level=\"1\" data-role=\"run\" "
                              "x1=\"240\" y1=\"76\" x2=\"290\" y2=\"71\"") !=
                  std::string::npos,
              "和弦成员重复写的 <beam> 合并进主音事件，只画一条梁");
        const std::string beamClear = renderStaffSvg(
            slHead + bn("C", "4", 240, bBegin) + bn("G", "4", 240, bCont) +
            bn("C", "4", 240, bEnd) + slTail);
        check(countOf(beamClear, "class=\"beam\"") == 1 &&
              beamClear.find("data-level=\"1\" data-role=\"run\" "
                             "x1=\"240\" y1=\"56\" x2=\"306\" y2=\"56\"") !=
                  std::string::npos &&
              beamClear.find("<line class=\"stem\" x1=\"273\" y1=\"90\" "
                             "x2=\"273\" y2=\"56\" stroke-width=\"1\"/>") !=
                  std::string::npos,
              "组内 G4 更高时整条梁外移到 y=56 让开它，不从符干中间穿过");
        // v1.313.0：歌词 / 和弦名 / 方向记号的落位与避让（#125）。
        // 坐标口径同 v1.310~312 用例：y_top=60、小节 x0=150、4/4 四颗四分音
        // 的锚点 x=246/271/296/346；注记第 0 行基线 y=38、多一行上移 14px。
        // 注记落位用中音区（C5~F5）：C6 的上加线会触发 #140 的注记抬升，
        // 那不是这几条注记坐标断言要测的形状（#140 另有独立用例）。
        auto q4 = [](const char* step, const std::string& extra = "", int octv = 5) {
            return std::string("<note><pitch><step>") + step +
                   "</step><octave>" + std::to_string(octv) +
                   "</octave></pitch><duration>480</duration>"
                   "<voice>1</voice><type>quarter</type>" + extra + "</note>";
        };
        const std::string hAnn = renderStaffSvg(
            slHead +
            "<harmony><root><root-step>C</root-step></root><kind>major</kind></harmony>" +
            q4("C") +
            "<harmony><root><root-step>G</root-step></root><kind>major</kind></harmony>" +
            q4("D") +
            "<harmony><root><root-step>A</root-step></root><kind>minor</kind>"
            "<offset>960</offset></harmony>" +
            q4("E") + q4("F") + slTail);
        check(countOf(hAnn, "class=\"harmony\"") == 3 &&
              hAnn.find("<text class=\"harmony\" x=\"246\" y=\"38\" font-size=\"11\" "
                        "data-kind=\"harmony\" data-tick=\"0\" data-offset=\"0\" "
                        "data-row=\"0\" data-staff=\"1\">C major</text>") !=
                  std::string::npos &&
              hAnn.find("x=\"298\" y=\"38\"") != std::string::npos &&
              hAnn.find("<text class=\"harmony\" x=\"309\" y=\"24\" font-size=\"11\" "
                        "data-kind=\"harmony\" data-tick=\"1920\" data-offset=\"960\" "
                        "data-row=\"1\" data-staff=\"1\">A minor</text>") !=
                  std::string::npos,
              "和弦名按 tick 落 x：锚点冲突右移 3px、<offset> 计入 tick、行尾换行的长名左移保留全文");
        const std::string dAnn = renderStaffSvg(
            slHead +
            "<direction placement=\"above\"><direction-type><metronome>"
            "<beat-unit>quarter</beat-unit><per-minute>120</per-minute></metronome>"
            "</direction-type></direction>"
            "<direction placement=\"above\"><direction-type>"
            "<wedge type=\"crescendo\" number=\"1\"/></direction-type></direction>"
            "<direction placement=\"above\"><direction-type>"
            "<wedge type=\"stop\" number=\"1\"/></direction-type></direction>" +
            q4("C") +
            "<direction placement=\"above\"><direction-type><dynamics><p/></dynamics>"
            "</direction-type><offset>480</offset></direction>" +
            q4("D") +
            "<direction placement=\"above\"><direction-type><words>Outro</words>"
            "</direction-type></direction>" +
            q4("E") + q4("F") + slTail);
        check(countOf(dAnn, "class=\"wedge\"") == 1 &&
              dAnn.find("<path class=\"wedge\" data-kind=\"wedge\" "
                        "data-wedge=\"crescendo\" data-tick=\"0\" data-offset=\"0\" "
                        "data-row=\"0\" data-staff=\"1\" fill=\"none\" "
                        "d=\"M284 34 L302 29 M284 34 L302 39\"/>") !=
                  std::string::npos,
              "楔形记号按起音落「<」两段斜线，stop 只收束不落笔（旧版 24 条水平短线）");
        check(dAnn.find("<text class=\"direction\" x=\"305\" y=\"38\" font-size=\"11\" "
                        "data-kind=\"dynamics\" data-tick=\"960\" data-offset=\"480\" "
                        "data-row=\"0\" data-staff=\"1\">p</text>") != std::string::npos &&
              dAnn.find("<text class=\"direction\" x=\"315\" y=\"38\" font-size=\"11\" "
                        "data-kind=\"words\" data-tick=\"960\" data-offset=\"0\" "
                        "data-row=\"0\" data-staff=\"1\">Outro</text>") != std::string::npos,
              "方向记号按拍位依次避让：力度(offset 480→tick 960)与词排在速度/楔形之后");
        const std::string lAnn = renderStaffSvg(
            slHead +
            q4("C", "<lyric number=\"1\"><text>春</text></lyric>"
                    "<lyric number=\"2\"><text>spring</text></lyric>", 6) +
            q4("D", "<lyric number=\"1\"><extend/></lyric>", 6) + slTail);
        check(countOf(lAnn, "class=\"lyric\"") == 3 &&
              lAnn.find("<text class=\"lyric\" x=\"240\" y=\"122\" font-size=\"13\" "
                        "data-verse=\"1\" data-row=\"0\">春</text>") != std::string::npos &&
              lAnn.find("<text class=\"lyric\" x=\"240\" y=\"136\" font-size=\"13\" "
                        "data-verse=\"2\" data-row=\"1\">spring</text>") != std::string::npos &&
              lAnn.find("<text class=\"lyric\" x=\"292\" y=\"122\" font-size=\"13\" "
                        "data-verse=\"1\" data-row=\"0\">—</text>") != std::string::npos,
              "歌词挂在符头正下方：多段按 number 分行(下移 14px)、extend 补位「—」x-4");
        const std::string rAnn = renderStaffSvg(
            "<score-partwise><part id=\"P1\"><measure number=\"1\">"
            "<attributes><divisions>480</divisions><key><fifths>0</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<clef><sign>G</sign><line>2</line></clef>"
            "<clef number=\"2\"><sign>F</sign><line>4</line></clef>"
            "<staves>2</staves></attributes>"
            "<direction placement=\"above\"><direction-type><dynamics><ff/></dynamics>"
            "</direction-type><staff>2</staff></direction>"
            "<note><rest/><duration>480</duration><voice>1</voice><type>quarter</type>"
            "<lyric><text>啊</text></lyric></note>" + slTail);
        check(rAnn.find("<text class=\"direction\" x=\"246\" y=\"38\" font-size=\"11\" "
                        "data-kind=\"dynamics\" data-tick=\"0\" data-offset=\"0\" "
                        "data-row=\"0\" data-staff=\"2\">ff</text>") != std::string::npos &&
              rAnn.find("<text class=\"lyric\" x=\"240\" y=\"122\" font-size=\"13\" "
                        "data-verse=\"1\" data-row=\"0\">啊</text>") != std::string::npos,
              "第二谱表方向记号保留 data-staff=2；休止符上挂的歌词不再丢");
        auto longWord = [](const std::string& w) {
            return "<direction placement=\"above\"><direction-type><words>" + w +
                   "</words></direction-type></direction>";
        };
        const std::string many = renderStaffSvg(
            slHead + longWord("AAAAAAAAAAAAAAAAAA") + longWord("BBBBBBBBBBBBBBBBBB") +
            longWord("CCCCCCCCCCCCCCCCCC") + longWord("DDDDDDDDDDDDDDDDDD") +
            q4("C") + slTail);
        check(many.find("<text class=\"direction\" x=\"246\" y=\"9\" font-size=\"11\" "
                        "data-kind=\"words\" data-tick=\"0\" data-offset=\"0\" "
                        "data-row=\"3\" data-staff=\"1\">DDDDDDDDDDDDDDD…</text>") !=
                  std::string::npos &&
              many.find("<line class=\"staff\" x1=\"150\" y1=\"73\" x2=\"360\" y2=\"73\" "
                        "stroke-width=\"1\"/>") != std::string::npos &&
              many.find("height=\"283\"") != std::string::npos,
              "四行长注记把系统整体下移 13px（yTop=73、第 4 行 y=9），字顶不被页面裁切");
        // v1.314.0：调号横排、临时记号按调号/小节作用域落位避让（#126）。
        auto keyHead = [&](int fifths) {
            return std::string(
                "<score-partwise><part id=\"P1\"><measure number=\"1\">"
                "<attributes><divisions>480</divisions><key><fifths>") +
                std::to_string(fifths) +
                "</fifths></key><time><beats>4</beats><beat-type>4</beat-type></time>"
                "<clef><sign>G</sign><line>2</line></clef></attributes>";
        };
        auto qnA = [](const char* step, int alter, const std::string& extra = "") {
            return std::string("<note><pitch><step>") + step + "</step><alter>" +
                   std::to_string(alter) + "</alter><octave>4</octave></pitch>"
                   "<duration>480</duration><voice>1</voice><type>quarter</type>" +
                   extra + "</note>";
        };
        const std::string key2 = renderStaffSvg(keyHead(2) + slTail);
        check(key2.find("<text class=\"keysig\" x=\"194\" y=\"65\" font-size=\"14\">#</text>") !=
                  std::string::npos &&
              key2.find("<text class=\"keysig\" x=\"203\" y=\"80\" font-size=\"14\">#</text>") !=
                  std::string::npos &&
              key2.find("<text class=\"timesig\" x=\"224\" y=\"80\" font-size=\"13\">4</text>") !=
                  std::string::npos,
              "调号逐枚右移 9px 横排（x=194/203），拍号接在调号后 x=224");
        const std::string accSeq = renderStaffSvg(
            keyHead(0) + qnA("C", 1) + qnA("C", 0) + slTail);
        check(countOf(accSeq, "class=\"accidental\"") == 2 &&
              accSeq.find("<text class=\"accidental\" x=\"227\" y=\"115\" font-size=\"15\" "
                          "data-acc=\"sharp\">#</text>") != std::string::npos &&
              accSeq.find("<text class=\"accidental\" x=\"277\" y=\"115\" font-size=\"15\" "
                          "data-acc=\"natural\">&#x266E;</text>") != std::string::npos,
              "同小节 C# 后回 C 自然：印升号与还原号（x-19），不再只画 alter==±1");
        const std::string accKey = renderStaffSvg(
            keyHead(-3) + qnA("E", -1) + qnA("E", 0) + slTail);
        check(countOf(accKey, "class=\"accidental\"") == 1 &&
              accKey.find("<text class=\"accidental\" x=\"277\" y=\"105\" font-size=\"15\" "
                          "data-acc=\"natural\">&#x266E;</text>") != std::string::npos,
              "Eb 调：调号已含的降 E 不重复印，E 自然要印还原号");
        const std::string accDbl = renderStaffSvg(
            keyHead(0) + qnA("C", 2) + qnA("D", -2) + slTail);
        check(accDbl.find("<text class=\"accidental\" x=\"227\" y=\"115\" font-size=\"15\" "
                          "data-acc=\"double-sharp\">&#x1D12A;</text>") != std::string::npos &&
              accDbl.find("<text class=\"accidental\" x=\"277\" y=\"110\" font-size=\"15\" "
                          "data-acc=\"double-flat\">&#x1D12B;</text>") != std::string::npos,
              "重升 / 重降按专用字形与 data-acc 落位（旧版直接丢）");
        const std::string accChord = renderStaffSvg(
            keyHead(0) + qnA("C", 1) + qnA("D", 1, "<chord/>") + slTail);
        check(countOf(accChord, "class=\"accidental\"") == 2 &&
              accChord.find("<text class=\"accidental\" x=\"227\" y=\"115\" font-size=\"15\" "
                            "data-acc=\"sharp\">#</text>") != std::string::npos &&
              accChord.find("<text class=\"accidental\" x=\"218\" y=\"110\" font-size=\"15\" "
                            "data-acc=\"sharp\">#</text>") != std::string::npos,
              "和弦同 x 两枚临时记号：后一枚左移 9px 让开");
        const std::string accRep = renderStaffSvg(
            keyHead(0) + qnA("C", 1) + qnA("C", 1) + slTail);
        check(countOf(accRep, "class=\"accidental\"") == 1 &&
              accRep.find("<text class=\"accidental\" x=\"227\" y=\"115\" font-size=\"15\" "
                          "data-acc=\"sharp\">#</text>") != std::string::npos,
              "同小节同音高第二次 C# 不重复印（旧版每颗都印）");
        // v1.315.0：谱名超宽截断避让 / 小节号 / 小节线（框架族，#127）。
        auto pnXml = [](const std::string& name, int measures = 1) {
            std::string s =
                "<score-partwise><part-list><score-part id=\"P1\"><part-name>" +
                name + "</part-name></score-part></part-list>"
                "<part id=\"P1\">";
            for (int i = 1; i <= measures; ++i) {
                s += "<measure number=\"" + std::to_string(i) + "\">"
                     "<attributes><divisions>480</divisions><key><fifths>0</fifths></key>"
                     "<time><beats>4</beats><beat-type>4</beat-type></time>"
                     "<clef><sign>G</sign><line>2</line></clef></attributes>"
                     "<note><pitch><step>C</step><octave>4</octave></pitch>"
                     "<duration>480</duration><voice>1</voice><type>quarter</type></note>"
                     "</measure>";
            }
            return s + "</part></score-partwise>";
        };
        const std::string pnShort = renderStaffSvg(pnXml("Vocal"));
        check(pnShort.find("<text class=\"partname\" x=\"40\" y=\"66\" font-size=\"13\">Vocal</text>") !=
                  std::string::npos &&
              pnShort.find("<text class=\"measureno\" x=\"154\" y=\"52\" font-size=\"10\">1</text>") !=
                  std::string::npos &&
              pnShort.find("<line class=\"barline\" x1=\"360\" y1=\"60\" x2=\"360\" y2=\"100\" "
                           "stroke-width=\"3\"/>") != std::string::npos &&
              pnShort.find("<line class=\"barline\" x1=\"355\" y1=\"60\" x2=\"355\" y2=\"100\" "
                           "stroke-width=\"1\"/>") != std::string::npos,
              "短谱名原样显示；小节号 x=154、终线粗 x=360 + 细 x=355 逐条落位");
        const std::string pnLong = renderStaffSvg(pnXml("Aftertouch Vocal"));
        check(pnLong.find("<text class=\"partname\" x=\"40\" y=\"66\" font-size=\"13\">"
                          "Aftertouch Vo…</text>") != std::string::npos &&
              pnLong.find("Aftertouch Vocal</text>") == std::string::npos,
              "超宽英文谱名按 7px/字符截断并补省略号，不再压住第一小节");
        const std::string pnCjk = renderStaffSvg(pnXml("长长长长长长长长长长长长长长长长长长长长"));
        check(pnCjk.find(">长长长长长长长长…</text>") != std::string::npos &&
              pnCjk.find("长长长长长长长长长长长长</text>") == std::string::npos,
              "超宽中文谱名按 11px/字截断并补省略号");
        const std::string pnCtrl = renderStaffSvg(pnXml("Line\nBreak"));
        check(pnCtrl.find(">Line Break</text>") != std::string::npos &&
              pnCtrl.find("\nBreak") == std::string::npos,
              "谱名里的换行折成空格，不在 SVG <text> 中拆行");
        const std::string pnTwo = renderStaffSvg(pnXml("Vocal", 2));
        check(countOf(pnTwo, "class=\"measureno\"") == 2 &&
              pnTwo.find("<text class=\"measureno\" x=\"364\" y=\"52\" font-size=\"10\">2</text>") !=
                  std::string::npos &&
              pnTwo.find("<line class=\"barline\" x1=\"360\" y1=\"60\" x2=\"360\" y2=\"100\" "
                         "stroke-width=\"1\"/>") != std::string::npos &&
              pnTwo.find("<line class=\"barline\" x1=\"570\" y1=\"60\" x2=\"570\" y2=\"100\" "
                         "stroke-width=\"3\"/>") != std::string::npos,
              "两小节：中间小节线为细线、末小节线为粗线，小节号按列右移 210px");
        // v1.316.0：SVG 文本族控制字符在 <text> 里折成空格（不拆行、不留不可见字节）。
        {
            const std::string h = "<score-partwise><part id=\"P1\"><measure number=\"1\">"
                "<attributes><divisions>480</divisions></attributes>"
                "<direction><direction-type><words>W\nA\tB\x7f" "C</words></direction-type></direction>"
                "<harmony><root><root-step>D</root-step></root><kind text=\"\r7\">major</kind></harmony>"
                "<note><pitch><step>C</step><octave>4</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type>"
                "<lyric number=\"1\"><text>L\tM\nN</text></lyric></note>"
                "</measure></part></score-partwise>";
            const std::string svg = renderStaffSvg(h);
            check(svg.find(">W A B C</text>") != std::string::npos,
                  "方向记词里的换行/TAB/DEL 在 SVG 中折成空格");
            check(svg.find(">D 7</text>") != std::string::npos,
                  "和弦名 kind 属性里的回车在 SVG 中折成空格");
            check(svg.find(">L M N</text>") != std::string::npos &&
                  svg.find("L\tM\nN") == std::string::npos,
                  "歌词里的 TAB/换行折成空格，SVG 不再嵌入原样控制字符");
        }
        // v1.317.0：长注记按小节右边界收敛（#129，短名左移保留、超长截断补 …）。
        {
            const std::string head =
                "<score-partwise><part id=\"P1\"><measure number=\"1\">"
                "<attributes><divisions>480</divisions></attributes>";
            const std::string whole =
                "<note><pitch><step>C</step><octave>4</octave></pitch>"
                "<duration>1920</duration><voice>1</voice><type>whole</type></note>"
                "</measure></part></score-partwise>";
            const std::string longWords =
                "\xe8\xb6\x85\xe9\x95\xbf\xe4\xb8\xad\xe6\x96\x87\xe6\xae\xb5\xe8\x90\xbd\xe5\x90\x8d\xe7\xa7\xf0"
                "\xe8\xb6\x85\xe9\x95\xbf\xe4\xb8\xad\xe6\x96\x87\xe6\xae\xb5\xe8\x90\xbd\xe5\x90\x8d\xe7\xa7\xf0"
                "\xe8\xb6\x85\xe9\x95\xbf\xe4\xb8\xad\xe6\x96\x87\xe6\xae\xb5\xe8\x90\xbd\xe5\x90\x8d\xe7\xa7\xf0"
                "\xe8\xb6\x85\xe9\x95\xbf\xe4\xb8\xad\xe6\x96\x87\xe6\xae\xb5\xe8\x90\xbd\xe5\x90\x8d\xe7\xa7\xf0"
                "\xe8\xb6\x85\xe9\x95\xbf\xe4\xb8\xad\xe6\x96\x87\xe6\xae\xb5\xe8\x90\xbd\xe5\x90\x8d\xe7\xa7\xf0";
            const std::string svgLong = renderStaffSvg(
                head + "<direction><direction-type><words>" + longWords +
                "</words></direction-type></direction>" + whole);
            check(svgLong.find("<text class=\"direction\" x=\"246\" y=\"38\" font-size=\"11\" "
                               "data-kind=\"words\" data-tick=\"0\" data-offset=\"0\" "
                               "data-row=\"0\" data-staff=\"1\">"
                               "\xe8\xb6\x85\xe9\x95\xbf\xe4\xb8\xad\xe6\x96\x87\xe6\xae\xb5\xe8\x90\xbd\xe5\x90\x8d\xe7\xa7\xf0\xe8\xb6\x85\xe2\x80\xa6</text>") !=
                      std::string::npos &&
                  svgLong.find(longWords) == std::string::npos,
                  "40 字方向记词按 112px 截断补省略号，不再越过小节右边界");
            const std::string svgShort = renderStaffSvg(
                head + "<direction><direction-type><words>Outro</words>"
                "</direction-type></direction>" + whole);
            check(svgShort.find("<text class=\"direction\" x=\"246\" y=\"38\" font-size=\"11\" "
                                "data-kind=\"words\" data-tick=\"0\" data-offset=\"0\" "
                                "data-row=\"0\" data-staff=\"1\">Outro</text>") !=
                      std::string::npos &&
                  svgShort.find("\xe2\x80\xa6") == std::string::npos,
                  "短方向记词维持原文，不无谓补省略号");
            const std::string svgChord = renderStaffSvg(
                head + "<harmony><root><root-step>C</root-step></root>"
                "<kind text=\"sus4/G\">sus4</kind><offset>1440</offset></harmony>" + whole);
            check(svgChord.find("<text class=\"harmony\" x=\"309\" y=\"38\" font-size=\"11\" "
                                "data-kind=\"harmony\" data-tick=\"1440\" data-offset=\"1440\" "
                                "data-row=\"0\" data-staff=\"1\">Csus4/G</text>") !=
                      std::string::npos &&
                  svgChord.find("x=\"346\"") == std::string::npos,
                  "行尾短和弦名左移到 x=309 保留全文（旧版 x=346 越出小节 10px）");
        }
        // v1.318.0：歌词超宽按小节可用宽度夹回/截断（#130）。
        {
            const std::string head =
                "<score-partwise><part id=\"P1\"><measure number=\"1\">"
                "<attributes><divisions>480</divisions></attributes>";
            auto noteWithLyric = [&](const char* step, const std::string& lyric) {
                return std::string("<note><pitch><step>") + step +
                    "</step><octave>6</octave></pitch><duration>480</duration>"
                    "<voice>1</voice><type>quarter</type><lyric number=\"1\"><text>" +
                    lyric + "</text></lyric></note>";
            };
            const std::string fat(60, 'A');
            const std::string svgFat = renderStaffSvg(
                head + noteWithLyric("C", fat) + "</measure></part></score-partwise>");
            // x=156 起、196px 宽（27 个 A + …），右缘 352 <= 358。
            check(svgFat.find("<text class=\"lyric\" x=\"156\" y=\"122\" font-size=\"13\" "
                              "data-verse=\"1\" data-row=\"0\">"
                              "AAAAAAAAAAAAAAAAAAAAAAAAAAA\xe2\x80\xa6</text>") !=
                      std::string::npos &&
                  svgFat.find(fat) == std::string::npos,
                  "60 个 A 的长音节夹到 x=156 后按 362px 截断补省略号");
            const std::string svgShort = renderStaffSvg(
                head + noteWithLyric("C", "\xe6\x98\xa5") +
                "</measure></part></score-partwise>");
            check(svgShort.find("<text class=\"lyric\" x=\"240\" y=\"122\" font-size=\"13\" "
                                "data-verse=\"1\" data-row=\"0\">\xe6\x98\xa5</text>") !=
                      std::string::npos &&
                  svgShort.find("\xe2\x80\xa6") == std::string::npos,
                  "短歌词维持原文 x=240、不无谓补省略号");
            const std::string svgTwo = renderStaffSvg(
                head + noteWithLyric("A", std::string(40, 'a')) +
                noteWithLyric("B", std::string(40, 'b')) +
                "</measure></part></score-partwise>");
            // 首条夹回 156 按 202px 截断成 27 个 a + …（196px，区间 [156,352)）；
            // 次条右移放不下（352+1+280 > 358）→ 夹回 156 撞前段 → 截到前段右缘 +1
            // （x=353），余 5px 连省略号（7px）都放不下 → 溢出换到下一视觉行（#133），
            // 独占可用宽度 202px，不再输出空串吞掉整条歌词。
            check(svgTwo.find("<text class=\"lyric\" x=\"156\" y=\"122\" font-size=\"13\" "
                              "data-verse=\"1\" data-row=\"0\">"
                              "aaaaaaaaaaaaaaaaaaaaaaaaaaa\xe2\x80\xa6</text>") !=
                      std::string::npos &&
                  svgTwo.find("<text class=\"lyric\" x=\"156\" y=\"136\" font-size=\"13\" "
                              "data-verse=\"1\" data-row=\"1\">"
                              "bbbbbbbbbbbbbbbbbbbbbbbbbbb\xe2\x80\xa6</text>") !=
                      std::string::npos,
                  "两条 280px 长歌词：首条夹回截断，次条溢出换到下一行并印出文字");
            const std::string svgEdge = renderStaffSvg(
                head + noteWithLyric("C", "1") + noteWithLyric("D", "2") +
                noteWithLyric("E", "3") + noteWithLyric("F", std::string(30, 'z')) +
                "</measure></part></score-partwise>");
            // 第 4 个符头 x=298 → 歌词起笔 292；30 个 z 宽 210px、292+210 > 358：
            // 先只夹左缘到 maxLeft=156，右缘 292+210 仍 > 358 → 按剩余 202px 截断成
            // 27 个 z + …（196px，右缘 352 <= 358）。
            check(svgEdge.find("<text class=\"lyric\" x=\"298\" y=\"122\" font-size=\"13\" "
                              "data-verse=\"1\" data-row=\"0\">"
                              "zzzzzzz\xe2\x80\xa6</text>") !=
                      std::string::npos && svgEdge.find(">zzzzzzzzzzzzzzzzzzzzzzzzzzzz\xe2\x80\xa6") == std::string::npos,
                  "贴右缘第 4 颗歌词只留前段右缘后 x=298 起按 54px 截断补省略号（7 个 z + …）");
            const std::string svgExact = renderStaffSvg(
                head + noteWithLyric("C", std::string(50, 'q')) +
                "</measure></part></score-partwise>");
            check(svgExact.find(">qqqqqqqqqqqqqqqqqqqqqqqqqqq\xe2\x80\xa6</text>") !=
                      std::string::npos,
                  "350px 歌词夹回后不被无谓裁短（截断后仍 196px）");
        }
        // v1.319.0：SVG 属性值（data-*）统一转义 + 折控制字符（#131）。
        {
            const std::string head =
                "<score-partwise><part id=\"P1\"><measure number=\"1\">"
                "<attributes><divisions>480</divisions></attributes>";
            const std::string whole =
                "<note><pitch><step>C</step><octave>4</octave></pitch>"
                "<duration>1920</duration><voice>1</voice><type>quarter</type></note>";
            // <wedge type> 是任意字符串：带 < & > " 时必须按属性值口径转义，
            // 否则 d="..." 之后第一个裸 " 就把属性截断、整份 SVG 解析都过不去。
            const std::string svgWedge = renderStaffSvg(
                head + "<direction><direction-type>"
                "<wedge type=\"a&lt;b&amp;c&gt;&quot;d\"/></direction-type>"
                "</direction>" + whole + "</measure></part></score-partwise>");
            check(svgWedge.find("data-wedge=\"a&lt;b&amp;c&gt;&quot;d\"") !=
                      std::string::npos &&
                  svgWedge.find("data-wedge=\"a<b&c>\"") == std::string::npos,
                  "楔形 type 里的 < & > \" 按属性值口径转义（data-wedge 不再是裸串）");
            // 属性值里的控制字符与 <text> 同一口径折空格（不是丢掉、不是原样）。
            const std::string svgCtl = renderStaffSvg(
                head + "<direction><direction-type>"
                "<wedge type=\"a&#9;b&#10;c&#13;d\"/></direction-type>"
                "</direction>" + whole + "</measure></part></score-partwise>");
            check(svgCtl.find("data-wedge=\"a b c d\"") != std::string::npos &&
                  svgCtl.find("a\tb") == std::string::npos &&
                  svgCtl.find("a\nb") == std::string::npos &&
                  svgCtl.find("a\rb") == std::string::npos,
                  "楔形 type 里的制表/换行/回车直接折成空格（XML 属性值归一，不留实体）");
            // 演奏法名来自 XML 标签名（任意名字）：data-mark 同样走属性值口径。
            const std::string svgArtic = renderStaffSvg(
                head + "<note><pitch><step>C</step><octave>4</octave></pitch>"
                "<duration>1920</duration><voice>1</voice><type>quarter</type>"
                "<notations><articulations><x-a/></articulations></notations></note>"
                "</measure></part></score-partwise>");
            check(svgArtic.find("data-mark=\"x-a\"") != std::string::npos,
                  "演奏法 data-mark 合法名原样保留（不被新口径改坏）");
            // 控制字符折后在 <text> 里是空格、属性里也是空格：同一把尺子。
            const std::string svgWords = renderStaffSvg(
                head + "<direction><direction-type><words>a&#9;b</words>"
                "</direction-type></direction>" + whole +
                "</measure></part></score-partwise>");
            check(svgWords.find(">a b</text>") != std::string::npos,
                  "方向文字里的制表符仍按 svgText 折空格（回归钉）");
        }
        // v1.320.0：歌词基线按谱表下方最低墨迹避让（#132）。
        {
            const std::string head =
                "<score-partwise><part id=\"P1\"><measure number=\"1\">"
                "<attributes><divisions>480</divisions></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto lyrNote = [](const char* step, int oct, const char* txt) {
                return std::string("<note><pitch><step>") + step +
                    "</step><octave>" + std::to_string(oct) +
                    "</octave></pitch><duration>1920</duration>"
                    "<voice>1</voice><type>quarter</type>"
                    "<lyric number=\"1\"><text>" + txt + "</text></lyric></note>";
            };
            // C4 在谱表下方第一加线（cy=110），旧版歌词基线 122 压住符头与加线；
            // 下移 8px 后字顶 118 离符头下缘 115 留出 3px。
            const std::string c4 = renderStaffSvg(
                head + lyrNote("C", 4, "你") + tail);
            check(c4.find("class=\"lyric\" x=\"240\" y=\"130\"") !=
                      std::string::npos &&
                  c4.find("class=\"ledger\" x1=\"236\" y1=\"110\"") !=
                      std::string::npos &&
                  c4.find("data-verse=\"1\" data-row=\"0\">你</text>") !=
                      std::string::npos,
                  "C4 低音带歌词时基线从 122 下移到 130（离符头/加线 3px）");
            // A3 多两条加线（110/120）、符头 cy=120，歌词再下移到 140。
            const std::string a3 = renderStaffSvg(
                head + lyrNote("A", 3, "低") + tail);
            check(a3.find("class=\"lyric\" x=\"240\" y=\"140\"") !=
                      std::string::npos &&
                  a3.find("class=\"ledger\" x1=\"236\" y1=\"120\"") !=
                      std::string::npos,
                  "A3 更低音多两条加线时歌词基线继续下移到 140");
            // 高音（C6）不需要下移，基线仍 122（不无谓挪动其他谱面）。
            const std::string c6 = renderStaffSvg(
                head + lyrNote("C", 6, "高") + tail);
            check(c6.find("class=\"lyric\" x=\"240\" y=\"122\"") !=
                      std::string::npos,
                  "高音带歌词维持基线 122（不无谓下移）");
        }
        // v1.321.0：同小节同行超宽歌词溢出换行，不再空串占位丢字（#133）。
        {
            const std::string head =
                "<score-partwise><part id=\"P1\"><measure number=\"1\">"
                "<attributes><divisions>480</divisions></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto wideNote = [](char ch) {
                return std::string("<note><pitch><step>C</step><octave>6</octave>"
                    "</pitch><duration>480</duration><voice>1</voice>"
                    "<type>quarter</type><lyric number=\"1\"><text>") +
                    std::string(40, ch) + "</text></lyric></note>";
            };
            const std::string two = renderStaffSvg(
                head + wideNote('a') + wideNote('b') + tail);
            check(two.find("<text class=\"lyric\" x=\"156\" y=\"122\" font-size=\"13\" "
                           "data-verse=\"1\" data-row=\"0\">"
                           "aaaaaaaaaaaaaaaaaaaaaaaaaaa\xe2\x80\xa6</text>") !=
                      std::string::npos &&
                  two.find("<text class=\"lyric\" x=\"156\" y=\"136\" font-size=\"13\" "
                           "data-verse=\"1\" data-row=\"1\">"
                           "bbbbbbbbbbbbbbbbbbbbbbbbbbb\xe2\x80\xa6</text>") !=
                      std::string::npos &&
                  two.find("data-row=\"0\"></text>") == std::string::npos,
                  "两条 40 字符歌词：首条夹回 156，次条溢出换到下一行并印出文字");
            const std::string three = renderStaffSvg(
                head + wideNote('a') + wideNote('b') + wideNote('c') + tail);
            check(three.find("data-row=\"2\">ccccccccccccccccccccccccccc\xe2\x80\xa6</text>") !=
                      std::string::npos &&
                  three.find("class=\"lyric\" x=\"156\" y=\"150\"") !=
                      std::string::npos,
                  "三条超宽歌词依次落到第 0/1/2 视觉行");
            const std::string shortTail = renderStaffSvg(
                head + wideNote('a') +
                "<note><pitch><step>C</step><octave>6</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type>"
                "<lyric number=\"1\"><text>Hi</text></lyric></note>" + tail);
            check(shortTail.find("class=\"lyric\" x=\"290\" y=\"136\" font-size=\"13\" "
                                 "data-verse=\"1\" data-row=\"1\">Hi</text>") !=
                      std::string::npos,
                  "短歌词右侧余宽不足省略号时也换到下一行并印出全文");
        }
        // v1.324.0: 歌词同行避让右移后复检收敛（#136）。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto sn = [](const char* step, int octv, int voice, const std::string& txt) {
                return std::string("<note><pitch><step>") + step + "</step><octave>" +
                    std::to_string(octv) + "</octave></pitch><duration>120</duration><voice>" +
                    std::to_string(voice) + "</voice><type>16th</type><staff>1</staff>"
                    "<lyric number=\"1\"><syllabic>single</syllabic><text>" + txt +
                    "</text></lyric></note>";
            };
            const char* st[8] = {"C", "D", "E", "F", "G", "A", "B", "C"};
            const char* w1[8] = {"\xe4\xb8\x80", "\xe4\xba\x8c", "\xe4\xb8\x89", "\xe5\x9b\x9b",
                                 "\xe4\xba\x94", "\xe5\x85\xad", "\xe4\xb8\x83", "\xe5\x85\xab"};
            const char* w2[8] = {"\xe5\xad\x90", "\xe4\xb8\x91", "\xe5\xaf\x85", "\xe5\x8d\xaf",
                                 "\xe8\xbe\xb0", "\xe5\xb7\xb3", "\xe5\x8d\x88", "\xe6\x9c\xaa"};
            std::string body;
            for (int i = 0; i < 8; ++i) body += sn(st[i], 5, 1, w1[i]);
            body += "<backup><duration>960</duration></backup>";
            for (int i = 0; i < 8; ++i) body += sn(st[i], 4, 2, w2[i]);
            const std::string svg = renderStaffSvg(head + body + tail);
            check(svg.find("data-row=\"0\">\xe4\xb8\x80</text>") != std::string::npos &&
                  svg.find("data-row=\"0\">\xe4\xba\x8c</text>") != std::string::npos &&
                  svg.find("data-row=\"1\">\xe5\xaf\x85</text>") != std::string::npos &&
                  svg.find("x=\"351\" y=\"130\" font-size=\"13\" data-verse=\"1\" "
                           "data-row=\"0\">\xe2\x80\xa6</text>") != std::string::npos,
                  "密集双声部歌词右移后复检：溢出换到 row 1、放不下截断补省略号，不再叠字");
            check(svg.find("x=\"240\" y=\"130\"") != std::string::npos &&
                  svg.find("x=\"252\" y=\"130\"") != std::string::npos &&
                  svg.find("x=\"339\" y=\"130\"") != std::string::npos &&
                  svg.find("x=\"265\" y=\"144\"") != std::string::npos &&
                  svg.find("x=\"327\" y=\"144\"") != std::string::npos &&
                  svg.find("data-row=\"2\"") == std::string::npos,
                  "密集双声部歌词：row 0 / row 1 精确落位，不需要第三行");
            // 独立几何尺子：同 y 的歌词按 x 排序后相邻不得叠字，也不得空串。
            auto lyricW = [](const std::string& s) {
                int w = 0;
                for (size_t i = 0; i < s.size();) {
                    const unsigned char c = (unsigned char)s[i];
                    int cp = c, len = 1;
                    if ((c & 0xE0) == 0xC0) { cp = c & 0x1F; len = 2; }
                    else if ((c & 0xF0) == 0xE0) { cp = c & 0x0F; len = 3; }
                    else if ((c & 0xF8) == 0xF0) { cp = c & 0x07; len = 4; }
                    for (int k = 1; k < len && i + (size_t)k < s.size(); ++k)
                        cp = (cp << 6) | ((unsigned char)s[i + k] & 0x3F);
                    w += (cp >= 0x2E80) ? 11 : 7;
                    i += (size_t)len;
                }
                return w;
            };
            std::vector<std::pair<int, int>> boxes[2];
            size_t pos = 0;
            int count = 0, empty = 0;
            while ((pos = svg.find("class=\"lyric\"", pos)) != std::string::npos) {
                size_t xe = svg.find("\"", svg.find("x=\"", pos) + 3);
                size_t ye = svg.find("\"", svg.find("y=\"", pos) + 3);
                size_t te = svg.find("</text>", pos);
                if (xe == std::string::npos || ye == std::string::npos ||
                    te == std::string::npos) break;
                const int x = std::atoi(svg.c_str() + svg.find("x=\"", pos) + 3);
                const int y = std::atoi(svg.c_str() + svg.find("y=\"", pos) + 3);
                const size_t ts = svg.rfind(">", te);
                const std::string txt = ts == std::string::npos ? "" : svg.substr(ts + 1, te - ts - 1);
                if (txt.empty()) ++empty;
                const int ri = (y == 130) ? 0 : ((y == 144) ? 1 : -1);
                if (ri >= 0) boxes[ri].push_back(std::make_pair(x, x + lyricW(txt)));
                ++count;
                pos = te + 7;
            }
            int overlaps = 0;
            for (int ri = 0; ri < 2; ++ri) {
                std::sort(boxes[ri].begin(), boxes[ri].end());
                for (size_t i = 1; i < boxes[ri].size(); ++i)
                    if (boxes[ri][i].first < boxes[ri][i - 1].second) ++overlaps;
            }
            check(count == 16 && empty == 0 && overlaps == 0,
                  "密集双声部 16 字全印且不空串、同视觉行相邻不叠字");
            check(svg.find("x=\"240\" y=\"130\" font-size=\"13\" data-verse=\"1\" "
                           "data-row=\"0\">\xe4\xb8\x80</text>") != std::string::npos &&
                  svg.find("x=\"265\" y=\"144\" font-size=\"13\" data-verse=\"1\" "
                           "data-row=\"1\">\xe5\xaf\x85</text>") != std::string::npos,
                  "密集双声部首字与换行首字精确坐标（复检收敛后不回退到旧叠字位）");
        }
        // v1.326.0: 跨谱表避让（#138）：上一行谱表歌词带不得被下一行谱表
        // 向上越出顶线的墨迹（低音谱表朝上符干 / 符头）穿过。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
                "<staves>2</staves>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
                "<clef number=\"2\"><sign>F</sign><line>4</line></clef></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto note = [](const char* step, int octv, int voice, int staff,
                           const std::string& txt) {
                return std::string("<note><pitch><step>") + step + "</step><octave>" +
                    std::to_string(octv) + "</octave></pitch><duration>480</duration><voice>" +
                    std::to_string(voice) + "</voice><type>quarter</type><staff>" +
                    std::to_string(staff) + "</staff>" +
                    (txt.empty() ? std::string()
                                 : std::string("<lyric number=\"1\"><syllabic>single</syllabic>"
                                               "<text>") + txt + "</text></lyric>") +
                    "</note>";
            };
            // 甲：谱表 2 的 C3 朝上符干越出顶线（top=-10），正落在谱表 1 歌词
            //     带（x≈236..247）横向范围内 → gap 从 64 撑到 80。
            const std::string hit = head +
                note("C", 5, 1, 1, "\xe4\xba\x94") +
                "<backup><duration>480</duration></backup>" +
                note("C", 3, 2, 2, "") + tail;
            const std::string hitSvg = renderStaffSvg(hit);
            // 谱表 2 顶线 = 谱表 1 顶线(60) + gap：gap=80 → 140 起（五线谱 140..180）
            check(hitSvg.find("class=\"staff\" x1=\"150\" y1=\"140\"") != std::string::npos &&
                  hitSvg.find("class=\"staff\" x1=\"150\" y1=\"160\"") != std::string::npos,
                  "下一谱表朝上符干压到上一谱表歌词带时 gap 撑到 80（staff2 顶线 140）");
            check(hitSvg.find("class=\"lyric\" x=\"240\" y=\"125\"") != std::string::npos,
                  "跨谱表避让不改上一谱表歌词基线（staffY+65=125）");
            // 乙：同一列换到 C2（符干朝下、不越顶线）→ 不再由碰撞撑 gap，但
            // #150 起 C5 符干朝下把歌词推低 drop=3，歌词带下沿 +4 撑到 71
            // （staff2 顶线 131；旧版 maxStaves=1 跳过，停在 124 时歌词底 67
            // 已压线）。
            const std::string miss = head +
                note("C", 5, 1, 1, "\xe4\xba\x94") +
                "<backup><duration>480</duration></backup>" +
                note("C", 2, 2, 2, "") + tail;
            const std::string missSvg = renderStaffSvg(miss);
            check(missSvg.find("class=\"staff\" x1=\"150\" y1=\"131\"") != std::string::npos &&
                  missSvg.find("class=\"staff\" x1=\"150\" y1=\"151\"") != std::string::npos,
                  "没有向上越出顶线的墨迹时 gap 按歌词带下沿 +4 撑到 71（staff2 顶线 131）");
            // 丙：谱表 1 没歌词时也没有带可撞，gap 保持 64。
            const std::string noLy = head +
                note("C", 5, 1, 1, "") +
                "<backup><duration>480</duration></backup>" +
                note("C", 3, 2, 2, "") + tail;
            const std::string noLySvg = renderStaffSvg(noLy);
            check(noLySvg.find("class=\"staff\" x1=\"150\" y1=\"124\"") != std::string::npos,
                  "上一谱表无歌词时不撑 gap（staff2 顶线 124）");
        }
        // v1.327.0: 块高必须兜住最底下一行谱表的墨迹（#139）：#138 撑开 gap
        // 后底部谱表整块下移，但 part_h 只在「底谱表自己有歌词且 drop>0」时
        // 才重算——外部 LRC 全挂 staff 1 时 part_h 仍是 150，低音 C2 的下加线
        // 掉到块底之外压进 SYSTEM_GAP。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
                "<staves>2</staves>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
                "<clef number=\"2\"><sign>F</sign><line>4</line></clef></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto note = [](const char* step, int octv, int voice, int staff,
                           const std::string& txt) {
                return std::string("<note><pitch><step>") + step + "</step><octave>" +
                    std::to_string(octv) + "</octave></pitch><duration>480</duration><voice>" +
                    std::to_string(voice) + "</voice><type>quarter</type><staff>" +
                    std::to_string(staff) + "</staff>" +
                    (txt.empty() ? std::string()
                                 : std::string("<lyric number=\"1\"><syllabic>single</syllabic>"
                                               "<text>") + txt + "</text></lyric>") +
                    "</note>";
            };
            auto heightOf = [](const std::string& svg) {
                const size_t p = svg.find("height=\"");
                return p == std::string::npos ? -1 : std::atoi(svg.c_str() + p + 8);
            };
            // 甲：staff1 带词（C5/D5）+ staff2 C3 朝上符干撑开 gap 到 80，
            //     staff2 只有中音区音 → 块高仍由默认 part_h 150 给出。
            const std::string shallow = head +
                note("C", 5, 1, 1, "\xe4\xba\x94") +
                note("D", 5, 1, 1, "\xe5\x85\xad") +
                "<backup><duration>960</duration></backup>" +
                note("C", 3, 2, 2, "") +
                "<note><rest/><duration>480</duration><voice>2</voice>"
                "<type>quarter</type><staff>2</staff></note>" + tail;
            const std::string shallowSvg = renderStaffSvg(shallow);
            // 乙：同一位置换成 C2（低音谱表下加两线，墨迹掉到 y=200）→ 块高
            //     必须长大到 169（块底 40+169=209），否则 205 的下沿越出 190。
            const std::string deep = head +
                note("C", 5, 1, 1, "\xe4\xba\x94") +
                note("D", 5, 1, 1, "\xe5\x85\xad") +
                "<backup><duration>960</duration></backup>" +
                note("C", 3, 2, 2, "") +
                note("C", 2, 2, 2, "") + tail;
            const std::string deepSvg = renderStaffSvg(deep);
            check(deepSvg.find("class=\"staff\" x1=\"150\" y1=\"140\"") != std::string::npos &&
                  deepSvg.find("class=\"staff\" x1=\"150\" y1=\"180\"") != std::string::npos,
                  "底谱表有低音时 gap 仍由 #138 撑到 80（staff2 顶线 140）");
            check(deepSvg.find("class=\"ledger\" x1=\"286\" y1=\"200\"") != std::string::npos,
                  "C2 的下加线落在 y=200（块底之外，需块高兜住）");
            const int hs = heightOf(shallowSvg), hd = heightOf(deepSvg);
            check(hs == 270, "无低音时块高仍是默认 150（SVG 高 270）");
            check(hd == 289, "底谱表墨迹更深时块高撑到 169（SVG 高 289，比默认多 19）");
        }
        // v1.328.0: 系统块顶必须兜住顶谱表最高墨迹（#140）：与 #139 的
        // 底沿对称。高音上方加线越出 yTop 达 95px 时，旧版直接把符头/加线
        // 画到画布顶部之外（y=-90），还穿过 y=24/38 的注记行。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>"
                "<direction placement=\"above\"><direction-type><metronome>"
                "<beat-unit>quarter</beat-unit><per-minute>120</per-minute>"
                "</metronome></direction-type><sound tempo=\"120\"/></direction>";
            const std::string tail = "</measure></part></score-partwise>";
            auto whole = [](int octv) {
                return std::string("<note><pitch><step>C</step><octave>") +
                    std::to_string(octv) + "</octave></pitch><duration>1920</duration>"
                    "<voice>1</voice><type>whole</type></note>";
            };
            auto heightOf = [](const std::string& svg) {
                const size_t p = svg.find("height=\"");
                return p == std::string::npos ? -1 : std::atoi(svg.c_str() + p + 8);
            };
            const std::string c5Svg = renderStaffSvg(head + whole(5) + tail);
            const std::string c8Svg = renderStaffSvg(head + whole(8) + tail);
            check(c5Svg.find("class=\"staff\" x1=\"150\" y1=\"60\"") != std::string::npos &&
                  c5Svg.find("class=\"direction\" x=\"246\" y=\"38\"") != std::string::npos &&
                  heightOf(c5Svg) == 270,
                  "中音区 C5 的注记与块高保持默认（y=38，SVG 高 270）");
            check(heightOf(c8Svg) == 336,
                  "C8 上方加线撑开系统 66px（SVG 高 336）");
            check(c8Svg.find("cy=\"-") == std::string::npos &&
                  c8Svg.find("y1=\"-") == std::string::npos &&
                  c8Svg.find("class=\"ledger\" x1=\"236\" y1=\"36\"") != std::string::npos,
                  "C8 最高加线落在 y=36，无负坐标墨迹被画布裁切");
            check(c8Svg.find("class=\"direction\" x=\"246\" y=\"9\"") != std::string::npos,
                  "注记抬到 C8 最高墨迹之上（基线 9，字顶 0 ≤ 墨迹上沿 31）");
        }
        // v1.329.0: 系统上方避让纳入连音线 / 延音线弧顶（#141）：#140 的
        // staffUpInk 只含符头 / 加线 / 符干，外部 LRC 下 11 处注记被上方
        // slur 弧顶穿过。弧线计划抽成共用 planArcs，绘制与预排同尺子。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>"
                "<direction placement=\"above\"><direction-type><words>ff</words>"
                "</direction-type></direction>";
            const std::string tail = "</measure></part></score-partwise>";
            auto pair = [](int octv, bool slur) {
                std::string s;
                for (int i = 0; i < 2; ++i) {
                    s += "<note><pitch><step>C</step><octave>" + std::to_string(octv) +
                         "</octave></pitch><duration>960</duration><voice>1</voice>"
                         "<type>quarter</type>";
                    if (slur)
                        s += std::string("<notations><slur type=\"") +
                             (i == 0 ? "start" : "stop") + "\"/></notations>";
                    s += "</note>";
                }
                return s;
            };
            auto heightOf = [](const std::string& svg) {
                const size_t p = svg.find("height=\"");
                return p == std::string::npos ? -1 : std::atoi(svg.c_str() + p + 8);
            };
            const std::string c6No = renderStaffSvg(head + pair(6, false) + tail);
            const std::string c6Sl = renderStaffSvg(head + pair(6, true) + tail);
            const std::string c8No = renderStaffSvg(head + pair(8, false) + tail);
            const std::string c8Sl = renderStaffSvg(head + pair(8, true) + tail);
            check(heightOf(c6No) == 270 &&
                  c6No.find("class=\"direction\" x=\"246\" y=\"13\"") != std::string::npos,
                  "C6 无连音线时注记与块高保持 #140 口径（y=13，SVG 高 270）");
            check(heightOf(c6Sl) == 289 &&
                  c6Sl.find("class=\"direction\" x=\"246\" y=\"9\"") != std::string::npos &&
                  c6Sl.find("class=\"slur\" d=\"M246 39 Q271 23 296 39\"") != std::string::npos,
                  "C6 上方连音线把系统撑到 289，注记抬到 y=9");
            check(c6Sl.find("y=\"-") == std::string::npos &&
                  c6Sl.find("cy=\"-") == std::string::npos,
                  "连音线弧顶与注记零碰撞且不越画布顶（弧顶约 31 > 注记盒下沿 11）");
            check(heightOf(c8Sl) == 359 && heightOf(c8No) == 336,
                  "C8 弧顶比最高加线更高时一并纳入上沿预算（336 → 359）");
        }
        // v1.330.0: 演奏法记号纳入四向墨迹预算与避让（#142）：符干对侧的
        // 演奏法记号此前不在 staffLowestInk / staffUpInk 里，歌词下移、系统
        // 块底/块顶都看不见它；与延音线同侧时记号也压在弧线上。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto note = [](const char* step, int octv, const char* type, int dur,
                           const char* art, const char* tie,
                           const char* lyric) {
                std::string s = std::string("<note><pitch><step>") + step +
                    "</step><octave>" + std::to_string(octv) +
                    "</octave></pitch><duration>" + std::to_string(dur) +
                    "</duration><voice>1</voice><type>" + type + "</type>";
                if (tie && *tie)
                    s += std::string("<tie type=\"") + tie + "\"/>";
                std::string nots;
                if (tie && *tie)
                    nots += std::string("<tied type=\"") + tie + "\"/>";
                if (art && *art)
                    nots += std::string("<articulations><") + art + "/></articulations>";
                if (!nots.empty()) s += "<notations>" + nots + "</notations>";
                if (lyric && *lyric)
                    s += std::string("<lyric number=\"1\"><text>") + lyric +
                         "</text></lyric>";
                return s + "</note>";
            };
            auto heightOf = [](const std::string& svg) {
                const size_t p = svg.find("height=\"");
                return p == std::string::npos ? -1 : std::atoi(svg.c_str() + p + 8);
            };
            const std::string artLy = renderStaffSvg(
                head + note("E", 4, "quarter", 480, "staccatissimo", "", "\xE4\xB8\x80") + tail);
            const std::string noArtLy = renderStaffSvg(
                head + note("E", 4, "quarter", 480, "", "", "\xE4\xB8\x80") + tail);
            check(artLy.find("class=\"lyric\" x=\"240\" y=\"135\"") != std::string::npos &&
                  noArtLy.find("class=\"lyric\" x=\"240\" y=\"122\"") != std::string::npos &&
                  artLy.find("points=\"243,120 249,120 246,112\"") != std::string::npos,
                  "符干朝上的 staccatissimo 计入向下墨迹，歌词基线由 122 推到 135");
            const std::string tieArt = renderStaffSvg(
                head + note("E", 4, "quarter", 480, "staccatissimo", "start", "") +
                note("E", 4, "quarter", 480, "", "stop", "") +
                note("E", 4, "quarter", 480, "", "", "") +
                note("E", 4, "quarter", 480, "", "", "") + tail);
            check(tieArt.find("points=\"243,128 249,128 246,120\"") != std::string::npos &&
                  tieArt.find("class=\"tie\" d=\"M246 114 Q258 128 271 114\"") != std::string::npos,
                  "同侧延音线按 #148 真实弧面 + #149 精确盒把记号推到外侧（y=120..128）");
            const std::string dir = "<direction placement=\"above\"><direction-type>"
                                    "<words>ff</words></direction-type></direction>";
            const std::string hiArt = renderStaffSvg(
                head + dir + note("C", 8, "whole", 1920, "accent", "", "") + tail);
            const std::string hiNoArt = renderStaffSvg(
                head + dir + note("C", 8, "whole", 1920, "", "", "") + tail);
            check(heightOf(hiArt) == 351 && heightOf(hiNoArt) == 336 &&
                  hiArt.find("class=\"direction\" x=\"246\" y=\"9\"") != std::string::npos,
                  "符干朝下的 accent 计入向上墨迹：块顶预算 336 → 351");
            const std::string lowArt = renderStaffSvg(
                head + note("C", 2, "whole", 1920, "staccatissimo", "", "") + tail);
            const std::string lowNoArt = renderStaffSvg(
                head + note("C", 2, "whole", 1920, "", "", "") + tail);
            check(heightOf(lowArt) == 284 && heightOf(lowNoArt) == 270 &&
                  lowArt.find("points=\"243,200 249,200 246,192\"") != std::string::npos,
                  "极低音下方的 staccatissimo 计入块底墨迹：SVG 高 270 → 284（加 14）");
        }
        // v1.331.0: 歌词基线避让纳入向下弧线（#143）：向下延音线 / 连音线
        // 此前不在 staffLowestInk 的预算里（符头/加线/符干/演奏法记号之后的
        // 又一层下方墨迹），外部 LRC 下 poly_triplet / voice_trio 各有歌词
        // 被下方延音线穿过。弧线最低点按「两端较低者 + GAP + ARCH/2」计入。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto note = [](const char* step, int octv, const std::string& mid,
                           const char* lyric) {
                std::string s = std::string("<note><pitch><step>") + step +
                    "</step><octave>" + std::to_string(octv) +
                    "</octave></pitch><duration>480</duration><voice>1</voice>"
                    "<type>quarter</type>" + mid;
                if (lyric && *lyric)
                    s += std::string("<lyric number=\"1\"><text>") + lyric +
                         "</text></lyric>";
                return s + "</note>";
            };
            const std::string tieSt =
                "<tie type=\"start\"/><notations><tied type=\"start\"/></notations>";
            const std::string tieSp =
                "<tie type=\"stop\"/><notations><tied type=\"stop\"/></notations>";
            const std::string slurSt = "<notations><slur type=\"start\"/></notations>";
            const std::string slurSp = "<notations><slur type=\"stop\"/></notations>";
            const std::string lyOnly = renderStaffSvg(
                head + note("E", 4, "", "\xE4\xB8\x80") + tail);
            const std::string tieLy = renderStaffSvg(
                head + note("E", 4, tieSt, "") +
                note("E", 4, tieSp, "\xE4\xB8\x80") + tail);
            check(lyOnly.find("class=\"lyric\" x=\"240\" y=\"122\"") != std::string::npos &&
                  tieLy.find("class=\"lyric\" x=\"290\" y=\"136\"") != std::string::npos &&
                  tieLy.find("class=\"tie\" d=\"M246 114 Q271 128 296 114\"") != std::string::npos,
                  "向下的延音线计入下方墨迹，歌词基线由 122 推到 136（弧顶 121）");
            const std::string slurLy = renderStaffSvg(
                head + note("E", 4, slurSt, "") +
                note("E", 4, slurSp, "\xE4\xB8\x80") + tail);
            check(slurLy.find("class=\"lyric\" x=\"290\" y=\"143\"") != std::string::npos &&
                  slurLy.find("class=\"slur\" d=\"M246 120 Q271 136 296 120\"") != std::string::npos,
                  "向下的连音线计入下方墨迹，歌词基线推到 143（弧顶 128）");
            const std::string upTie = renderStaffSvg(
                head + note("C", 5, tieSt, "") +
                note("C", 5, tieSp, "\xE4\xB8\x80") + tail);
            const std::string upPlain = renderStaffSvg(
                head + note("C", 5, "", "\xE4\xB8\x80") + tail);
            check(upTie.find("class=\"lyric\" x=\"290\" y=\"125\"") != std::string::npos &&
                  upPlain.find("class=\"lyric\" x=\"240\" y=\"125\"") != std::string::npos &&
                  upTie.find("class=\"tie\" d=\"M246 61 Q271 47 296 61\"") != std::string::npos,
                  "向上的延音线不改变歌词基线（仍为 125）");
        }
        // v1.323.0: 歌词同行避让两处修正（#135）。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto qn = [](const char* step, int octv, int staff, int voice, const std::string& txt) {
                return std::string("<note><pitch><step>") + step + "</step><octave>" +
                    std::to_string(octv) + "</octave></pitch><duration>480</duration><voice>" +
                    std::to_string(voice) + "</voice><type>quarter</type><staff>" +
                    std::to_string(staff) + "</staff><lyric number=\"1\"><syllabic>single"
                    "</syllabic><text>" + txt + "</text></lyric></note>";
            };
            const std::string body = qn("C", 5, 1, 1, "\xe6\x98\xa5") + qn("D", 5, 1, 1, "\xe5\xa4\x8f") +
                qn("E", 5, 1, 1, "\xe7\xa7\x8b") + qn("F", 5, 1, 1, "\xe5\x86\xac") +
                "<backup><duration>1920</duration></backup>" +
                qn("G", 4, 1, 2, "\xe7\x94\xb2") + qn("A", 4, 1, 2, "\xe4\xb9\x99") +
                qn("B", 4, 1, 2, "\xe4\xb8\x99") + qn("C", 5, 1, 2, "\xe4\xb8\x81");
            const std::string svg1 = renderStaffSvg(head + body + tail);
            check(svg1.find("class=\"lyric\" x=\"240\" y=\"130\" font-size=\"13\" "
                           "data-verse=\"1\" data-row=\"0\">\xe6\x98\xa5</text>") != std::string::npos &&
                  svg1.find("class=\"lyric\" x=\"252\" y=\"130\" font-size=\"13\" "
                           "data-verse=\"1\" data-row=\"0\">\xe7\x94\xb2</text>") != std::string::npos &&
                  svg1.find("class=\"lyric\" x=\"327\" y=\"130\" font-size=\"13\" "
                           "data-verse=\"1\" data-row=\"0\">\xe4\xb8\x81</text>") != std::string::npos,
                  "同谱表同视觉行双声部：第二声部首字避到 252（不再叠在春的 240 上）");
            check(svg1.find("class=\"lyric\" x=\"240\"") != std::string::npos &&
                  svg1.find("class=\"lyric\" x=\"252\"") != std::string::npos &&
                  svg1.find("class=\"lyric\" x=\"277\"") != std::string::npos &&
                  svg1.find("class=\"lyric\" x=\"302\"") != std::string::npos &&
                  svg1.find("class=\"lyric\" x=\"327\"") != std::string::npos &&
                  svg1.find("data-row=\"100\"") == std::string::npos &&
                  svg1.find("data-row=\"1\"") == std::string::npos,
                  "同谱表双声部八词全落在 row 0（含 staff 的键只在内部用，不印进 data-row）");

            const std::string head2 =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes><divisions>480</divisions>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
                "<clef number=\"2\"><sign>F</sign><line>4</line></clef>"
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>";
            const std::string body2 = qn("C", 5, 1, 1, "\xe6\x98\xa5") + qn("D", 5, 1, 1, "\xe5\xa4\x8f") +
                qn("E", 5, 1, 1, "\xe7\xa7\x8b") + qn("F", 5, 1, 1, "\xe5\x86\xac") +
                "<backup><duration>1920</duration></backup>" +
                qn("C", 2, 2, 2, "\xe7\x94\xb2") + qn("D", 2, 2, 2, "\xe4\xb9\x99") +
                qn("E", 2, 2, 2, "\xe4\xb8\x99") + qn("G", 2, 2, 2, "\xe4\xb8\x81");
            const std::string svg2 = renderStaffSvg(head2 + body2 + tail);
            check(svg2.find("class=\"lyric\" x=\"240\" y=\"264\" font-size=\"13\" "
                           "data-verse=\"1\" data-row=\"0\">\xe7\x94\xb2</text>") != std::string::npos &&
                  svg2.find("class=\"lyric\" x=\"265\" y=\"264\"") != std::string::npos &&
                  svg2.find("class=\"lyric\" x=\"290\" y=\"264\"") != std::string::npos &&
                  svg2.find("class=\"lyric\" x=\"315\" y=\"264\"") != std::string::npos,
                  "大谱表两行歌词：低音行自 240/265/290/315 起排（不再被高音行挤到 252/259 多档）");
            check(svg2.find("class=\"lyric\" x=\"240\" y=\"125\"") != std::string::npos &&
                  svg2.find("class=\"lyric\" x=\"240\" y=\"264\"") != std::string::npos &&
                  svg2.find("data-row=\"0\">\xe6\x98\xa5</text>") != std::string::npos &&
                  svg2.find("data-row=\"0\">\xe7\x94\xb2</text>") != std::string::npos,
                  "大谱表两行歌词各自 data-row 0（staff 1 与 staff 2 各从行 0 起排）");
        }
        // v1.322.0：三端页眉谱名统一折叠（#134）。
        {
            // 共享口径本身：丢控制字符（C0 除 \t\n\r 与 DEL）、空白压成单空格去首尾。
            check(displayName("  Line\nBreak\t\tQ  ") == "Line Break Q",
                  "displayName：换行/TAB/连续空格压成单空格并去首尾");
            check(displayName(std::string("A\x1b[31m") + "B\x01" "C\x7f D") == "A[31mBC D",
                  "displayName：ESC / 0x01 / DEL 丢掉，可见文字一个不少");
            check(displayName("Vocal") == "Vocal" && displayName("") == "",
                  "displayName：短名与空串原样");
            // 同一轨名进三端：MusicXML <part-name> 与 HTML <h3> 必须与文本谱页眉同形。
            MidiData dn;
            dn.division = 480;
            dn.timeSig.valid = true;
            dn.trackNames[0] = std::string("Line\nBreak ") + "\x1b[31m" + "RED";
            NoteEvent dnNote;
            dnNote.track = 0; dnNote.channel = 0; dnNote.startTicks = 0;
            dnNote.durationTicks = 480; dnNote.pitch = 60; dnNote.velocity = 90;
            dn.notes.push_back(dnNote);
            const KeyEstimate dk = estimateKey(dn);
            check(partSummary(dn) == "声部：Line Break [31mRED",
                  "文本谱页眉：换行压单空格、ESC 丢弃，实际: " + partSummary(dn));
            const std::string dnXml = renderMusicXml(dn, dk);
            check(dnXml.find("<part-name>Line Break [31mRED</part-name>") != std::string::npos &&
                  dnXml.find("Line\nBreak") == std::string::npos &&
                  dnXml.find("\x1b") == std::string::npos,
                  "MusicXML <part-name> 与文本谱页眉同形（不再原样保留换行/ESC）");
            const std::string dnHtml = renderHtml(dn, dk, "t.mid");
            check(dnHtml.find("<h3>Line Break [31mRED <small>") != std::string::npos &&
                  dnHtml.find("<h3>Line\nBreak") == std::string::npos &&
                  dnHtml.find("\x1b") == std::string::npos,
                  "HTML <h3> 与文本谱页眉同形（换行不再把标题拆成两行）");
            // 正常短名三端逐字一致、不被新口径改坏。
            MidiData dn2 = dn;
            dn2.trackNames[0] = "Vocal";
            const std::string h2 = renderHtml(dn2, dk, "t.mid");
            check(h2.find("<h3>Vocal <small>") != std::string::npos &&
                  partSummary(dn2) == "声部：Vocal" &&
                  renderMusicXml(dn2, dk).find("<part-name>Vocal</part-name>") != std::string::npos,
                  "正常短名三端原样（Vocal 不被改坏）");
        }
        // v1.332.0：三处 HTML 小节拍数（--pickup 下三端分叉的根因）。
        {
            // (1) 上一小节尾巴不足半拍：门限按「整段 gap」判（与文本谱
            // emitRestUntil 同口径），整段 >= 门限就进入、逐小节切出来的
            // 段哪怕是 120 tick（0.25 拍）也要补进上一小节。旧版拿 tailGap
            // 单独比门限，bar0 末 0.25 拍被吞，整小节读成 3.75 拍。
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.timeSig.numerator = 4;
            d.timeSig.denomPow = 2;
            d.pickupTicks = 0;
            auto add = [&](long s, long du, int pitch) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.startTicks = s;
                n.durationTicks = du; n.pitch = pitch; n.velocity = 90;
                d.notes.push_back(n);
            };
            add(0, 480, 60);      // bar0 [0,480)
            add(1320, 480, 62);   // bar0 [1320,1800)
            add(2280, 480, 64);   // bar1 [2280,2760) = 1920+360
            const std::string ht = renderHtml(d, KeyEstimate{0, true}, "t.mid");
            // bar0 列：quarter 1.0 + quarter dotted 1.5 + sixteenth 0.25
            //          + quarter 1.0 + sixteenth 0.25 = 4.0（旧版少最后那列）
            // bar0 5 列 + bar1 2 列：quarter 3、quarter dotted 1、sixteenth 2。
            check(occurrences(ht, "class='note quarter'") == 3 &&
                  occurrences(ht, "class='note quarter dotted'") == 1 &&
                  occurrences(ht, "class='note sixteenth'") == 2,
                  "尾休止不足半拍但整段 gap 达标时照样补进上一小节（bar0 读 4.0）");
        }
        {
            // (2) 倚音跨小节切开后的续段：grace 标志按**原始音符**判，再按
            // 续段自己的 startTicks 去查 graceNotes_ 查不到，续段会被画成
            // 普通列 `-%%`（parts.mid --pickup 1 第 2 小节读成 4.125 拍）。
            MidiData d;
            d.division = 480;
            d.timeSig.valid = true;
            d.timeSig.numerator = 4;
            d.timeSig.denomPow = 2;
            d.pickupTicks = 480;   // 弱起 1 拍：bar0 = [0,480)
            auto add = [&](long s, long du, int pitch) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.startTicks = s;
                n.durationTicks = du; n.pitch = pitch; n.velocity = 90;
                d.notes.push_back(n);
            };
            add(460, 40, 59); d.notes.back().rawDurationTicks = 20;  // 倚音
            add(480, 480, 60);   // 主音（与倚音尾部同步）
            add(960, 480, 62);
            add(1440, 480, 64);
            add(1920, 480, 65);
            const ExpressionMap ex(d);
            check(ex.isGraceNote(460, 0) && !ex.isGraceNote(480, 0),
                  "前置：460 判成倚音、续段 480 不在 grace 表里");
            const std::string ht = renderHtml(d, KeyEstimate{0, true}, "t.mid");
            check(ht.find("class='note thirtysecond'") == std::string::npos &&
                  occurrences(ht, "class='note quarter'") == 5,
                  "倚音跨小节续段不出列（bar1 = 4 个 quarter 读 4.0，无 0.125 列）");
        }
        {
            // (3) 尾休止（barFinal）不许「吸到最近档」超过 1/8 拍：3/2 小节
            // 尾巴 335 tick（2.79 拍）旧版吸到 3 拍（half --n:2），整小节
            // 读成 6.125 拍；文本谱 exactRest 那边拆成 2.0 + 0.75 = 2.75 拍
            // 留一个不足 1/8 拍的洞。
            MidiData d;
            d.division = 120;
            d.timeSig.valid = true;
            d.timeSig.numerator = 3;
            d.timeSig.denomPow = 1;   // 3/2：一小节 6 拍 = 720 tick
            d.pickupTicks = 0;
            auto add = [&](long s, long du, int pitch) {
                NoteEvent n;
                n.track = 0; n.channel = 0; n.startTicks = s;
                n.durationTicks = du; n.pitch = pitch; n.velocity = 90;
                d.notes.push_back(n);
            };
            add(265, 120, 74);   // bar0 [265,385)
            add(820, 120, 73);   // bar1
            const std::string ht = renderHtml(d, KeyEstimate{0, true}, "t.mid");
            check(ht.find("class='note half' style='--n:2'") == std::string::npos &&
                  ht.find("class='note eighth dotted'") != std::string::npos,
                  "尾休止 335 tick 拆成 2.0+0.75（不吸到 3 拍，小节读 5.875 而非 6.125）");
        }
        // v1.333.0: SVG 临时记号不退回压进头部区（#145）。首音临时记号 x = nx-19
        // = 227，旧版直接落在 x=227 处；降 B 调（fifths=-2）tsx = 150+44+2*9+12
        // = 224、拍号数字右缘 234，字盒恰好与还原号交叠。头部右缘 = max(谱号占位,
        // 调号最右一枚, tsx+10) 之后，首音记号夹到 234。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes>"
                "<divisions>480</divisions><key><fifths>-2</fifths></key>"
                "<time><beats>4</beats><beat-type>4</beat-type></time>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            const std::string nat =
                "<note><pitch><step>E</step><alter>0</alter><octave>4</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type></note>";
            const std::string svg = renderStaffSvg(head + nat + tail);
            check(svg.find("class=\"accidental\" x=\"234\"") != std::string::npos &&
                  svg.find("class=\"accidental\" x=\"227\"") == std::string::npos,
                  "降 B 调首音 E 还原号夹到 x=234（不压拍号「4」右缘）");
            // 无调号（fifths=0）时 tsx = 194、右缘 204，x=227 不触发夹取。
            const std::string headC =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes>"
                "<divisions>480</divisions><time><beats>4</beats><beat-type>4</beat-type></time>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>";
            const std::string cs =
                "<note><pitch><step>C</step><alter>1</alter><octave>5</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type></note>";
            const std::string svgC = renderStaffSvg(headC + cs + tail);
            check(svgC.find("class=\"accidental\" x=\"227\"") != std::string::npos,
                  "无调号时首音升号保持 x=227（头部右缘 204 不触发夹取）");
        }
        // v1.334.0: 两位数拍号（12/8）的头部右缘按位数算，不再把拍号宽度写死 10px（#146）。
        // -5 调号下 tsx = 150+44+5*9+12 = 251；「12」按 13px 字号 0.55em 占 14.3px，
        // 旧版头部右缘 tsx+10 = 261 让首音还原号压住「12」右半，两位起每位 8px → 267。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes>"
                "<divisions>480</divisions><key><fifths>-5</fifths></key>"
                "<time><beats>12</beats><beat-type>8</beat-type></time>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            const std::string nat =
                "<note><pitch><step>E</step><alter>0</alter><octave>4</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type></note>";
            const std::string svg = renderStaffSvg(head + nat + tail);
            check(svg.find("class=\"accidental\" x=\"267\"") != std::string::npos &&
                  svg.find("class=\"accidental\" x=\"261\"") == std::string::npos,
                  "12/8 五位降号首音还原号夹到 x=267（不压两位拍号「12」）");
            // 一位数拍号沿用 10px 余量：tsx=251、右缘 261，不必要右推到 267。
            const std::string head4 =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes>"
                "<divisions>480</divisions><key><fifths>-5</fifths></key>"
                "<time><beats>4</beats><beat-type>4</beat-type></time>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>";
            const std::string svg4 = renderStaffSvg(head4 + nat + tail);
            check(svg4.find("class=\"accidental\" x=\"261\"") != std::string::npos,
                  "4/4 五位降号首音还原号保持 x=261（一位数拍号沿用 10px）");
        }
        // v1.335.0: #142 演奏法外推量并入块高预算（#147）。低音谱表 C2 的
        // trill-mark 同侧有延音线时外推 13px，旧版预算仍按未外推的 ART_GAP+ext，
        // 记号被推出块底（seed 18010：384 > 380）；五小节两系统下第二系统 y1
        // #148 精确弧面下由 270 抬到 279，画布高度 500 → 518。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>P</part-name></score-part></part-list>"
                "<part id=\"P1\">";
            const std::string attrs =
                "<attributes><divisions>480</divisions><staves>2</staves>"
                "<time><beats>4</beats><beat-type>4</beat-type></time>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
                "<clef number=\"2\"><sign>F</sign><line>4</line></clef></attributes>";
            const std::string noteHead =
                "<note><pitch><step>C</step><octave>2</octave></pitch>"
                "<duration>1920</duration><voice>1</voice><staff>2</staff>"
                "<type>half</type>";
            const std::string noteTail =
                "<notations><ornaments><trill-mark/></ornaments></notations></note>";
            std::string a = head, b = head;
            for (int i = 1; i <= 5; ++i) {
                const std::string m = "<measure number=\"" + std::to_string(i) + "\">" + attrs;
                a += m + noteHead + "<tie type=\"start\"/>"
                     "<notations><tied type=\"start\"/>"
                     "<ornaments><trill-mark/></ornaments></notations></note></measure>";
                b += m + noteHead + noteTail + "</measure>";
            }
            const std::string sa = renderStaffSvg(a + "</part></score-partwise>");
            const std::string sb = renderStaffSvg(b + "</part></score-partwise>");
            check(sa.find("y1=\"281\"") != std::string::npos &&
                  sa.find("viewBox=\"0 0 1030 522\"") != std::string::npos,
                  "下方延音线外推的 trill-mark 并入块高（#148/#149 精确几何）：第二系统 y1=281 / 高 522");
            check(sb.find("y1=\"270\"") != std::string::npos &&
                  sb.find("viewBox=\"0 0 1030 500\"") != std::string::npos,
                  "无同侧弧线时块高不变：第二系统 y1=270 / 画布高 500");
        }
        // v1.336.0: #148 相邻弧线压住演奏法 / 注记。旧版只看本音自己的
        // ArcEvent 并按 ARCH/2 固定外推，且注记与弧的判据把端点相接当分离
        // （随机 200 份 8 处红项）。现在按同小节同谱表全部弧的真实二次贝塞尔
        // 几何迭代到不动点，注记按闭区间判相交。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>P</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes>"
                "<divisions>480</divisions><time><beats>4</beats><beat-type>4</beat-type></time>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            const std::string noteA =
                "<note><pitch><step>C</step><octave>5</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type>"
                "<tie type=\"start\"/><notations><tied type=\"start\"/></notations></note>";
            const std::string noteB =
                "<note><pitch><step>C</step><octave>5</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type>"
                "<tie type=\"stop\"/><notations><tied type=\"stop\"/>"
                "<articulations><accent/></articulations></notations></note>";
            const std::string noteB0 =
                "<note><pitch><step>C</step><octave>5</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type>"
                "<notations><articulations><accent/></articulations></notations></note>";
            const std::string sa = renderStaffSvg(head + noteA + noteB + tail);
            const std::string sb = renderStaffSvg(head + noteA + noteB0 + tail);
            check(sa.find("points=\"291,47 301,51 291,55\"") != std::string::npos &&
                  sb.find("points=\"291,55 301,59 291,63\"") != std::string::npos,
                  "同侧延音线按真实弧面外推重音（旧版固定 ARCH/2 多推 4px）");
            const std::string noteT =
                "<note><pitch><step>C</step><octave>5</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type>"
                "<tie type=\"stop\"/><notations><tied type=\"stop\"/>"
                "<ornaments><trill-mark/></ornaments></notations></note>";
            const std::string noteT0 =
                "<note><pitch><step>C</step><octave>5</octave></pitch>"
                "<duration>480</duration><voice>1</voice><type>quarter</type>"
                "<notations><ornaments><trill-mark/></ornaments></notations></note>";
            const std::string st = renderStaffSvg(head + noteA + noteT + tail);
            const std::string st0 = renderStaffSvg(head + noteA + noteT0 + tail);
            check(st.find("data-mark=\"trill-mark\" x=\"296\" y=\"56\"") != std::string::npos &&
                  st0.find("data-mark=\"trill-mark\" x=\"296\" y=\"49\"") != std::string::npos,
                  "文字类记号按 ay-6..ay+5 真实盒外推 7px（#149 精确盒，旧版对称盒偏 1px）");
        }
        // v1.337.0: #149 演奏法外推上限 14px（距符头 <=30px）+ 精确记号盒 +
        // 横向让位。两颗邻音和弦各带一条同侧 tie 时，旧版按对称盒把 trill-mark
        // 一路推出 30px 以外（dy=34/30），新版用实际文字盒 [cx,cx+14]×[ay-6,ay+5]
        // 把记号留在符头附近。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>P</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes>"
                "<divisions>480</divisions><time><beats>4</beats><beat-type>4</beat-type></time>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto n149 = [](const char* step, int octv, int voice, const char* tie,
                           int dur, const char* type, bool dot, bool trill) {
                std::string z = std::string("<note><pitch><step>") + step +
                    "</step><octave>" + std::to_string(octv) +
                    "</octave></pitch><duration>" + std::to_string(dur) +
                    "</duration><voice>" + std::to_string(voice) +
                    "</voice><type>" + type + "</type>";
                if (dot) z += "<dot/>";
                if (tie && *tie)
                    z += std::string("<tie type=\"") + tie +
                         "\" placement=\"below\"/>";
                std::string nots;
                if (tie && *tie)
                    nots += std::string("<tied type=\"") + tie + "\"/>";
                if (trill) nots += "<ornaments><trill-mark/></ornaments>";
                if (!nots.empty()) z += "<notations>" + nots + "</notations>";
                return z + "</note>";
            };
            std::string a = head
                + n149("G", 1, 1, "", 96, "64th", false, true)
                + n149("F", 1, 2, "start", 96, "64th", false, false)
                + n149("C", 1, 3, "start", 96, "64th", false, false)
                + n149("F", 1, 2, "stop", 96, "64th", false, false)
                + n149("C", 1, 3, "stop", 96, "64th", false, false)
                + "<note><rest/><duration>1440</duration><voice>1</voice><type>half</type></note>"
                + tail;
            check(renderStaffSvg(a).find(
                      "data-mark=\"trill-mark\" x=\"252\" y=\"226\"") != std::string::npos,
                  "同侧叠弧按精确文字盒外推 12px，距符头 28px 不脱离（旧版推 34px）");
            std::string b = head
                + n149("G", 1, 1, "", 576, "eighth", true, true)
                + n149("F", 1, 2, "start", 576, "eighth", true, false)
                + n149("C", 1, 3, "start", 576, "eighth", true, false)
                + n149("F", 1, 2, "stop", 576, "eighth", true, false)
                + n149("C", 1, 3, "stop", 576, "eighth", true, false)
                + "<note><rest/><duration>192</duration><voice>1</voice><type>16th</type></note>"
                + tail;
            check(renderStaffSvg(b).find(
                      "data-mark=\"trill-mark\" x=\"250\" y=\"214\"") != std::string::npos,
                  "纵向外推超 14px 时横向让位 +4px，不把记号推出 30px（旧版推 30px）");
        }

        // v1.338.0: #150 大谱表 staff1 的歌词换行出第二视觉行时必须撑开 gap。
        // 旧版 `drop > 0 && st < maxStaves`：staff2 没有歌词时 maxStaves=1，
        // 整段跳过，staff2 顶线停在 +64（y=124），而第二行歌词 y=136 直接压进
        // 低音谱表；新版按 staffCount 且只要歌词带底 +4 超出现有 gap 就撑
        // （gap 82 → staff2 顶 y=142）。无歌词 / 单谱表两个对照不误撑。
        {
            auto glNote = [](const char* lyr) {
                std::string z = "<note><pitch><step>G</step><octave>4</octave></pitch>"
                    "<duration>480</duration><voice>1</voice><type>quarter</type>"
                    "<staff>1</staff>";
                if (lyr && *lyr)
                    z += std::string("<lyric number=\"1\"><text>") + lyr + "</text></lyric>";
                return z + "</note>";
            };
            auto glXml = [&](bool two, bool lyr) {
                std::string x =
                    "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                    "<part-name>G</part-name></score-part></part-list>"
                    "<part id=\"P1\"><measure number=\"1\"><attributes>"
                    "<divisions>480</divisions><time><beats>4</beats><beat-type>4</beat-type></time>"
                    "<clef number=\"1\"><sign>G</sign><line>2</line></clef>";
                if (two) x += "<clef number=\"2\"><sign>F</sign><line>4</line></clef>";
                x += two ? "<staves>2</staves>" : "<staves>1</staves>";
                x += "</attributes>";
                if (lyr) {
                    x += glNote("超长的歌词句子用来把歌词带撑到特别宽看看");
                    x += glNote("二") + glNote("三") + glNote("四");
                } else {
                    x += glNote("") + glNote("") + glNote("") + glNote("");
                }
                if (two) {
                    x += "<backup><duration>1920</duration></backup>"
                         "<note><pitch><step>C</step><octave>3</octave></pitch>"
                         "<duration>1920</duration><voice>2</voice><type>whole</type>"
                         "<staff>2</staff></note>";
                }
                return x + "</measure></part></score-partwise>";
            };
            const std::string twoLyr = renderStaffSvg(glXml(true, true));
            check(twoLyr.find("class=\"staff\" x1=\"150\" y1=\"142\"") != std::string::npos &&
                  twoLyr.find("class=\"staff\" x1=\"150\" y1=\"124\"") == std::string::npos,
                  "大谱表 staff1 两视觉行歌词撑开 gap 82：第二谱表顶 142（旧版 124 被压）");
            check(twoLyr.find("data-row=\"1\">三") != std::string::npos,
                  "第二视觉行歌词照常印出（不因撑 gap 消失）");
            const std::string twoNo = renderStaffSvg(glXml(true, false));
            check(twoNo.find("class=\"staff\" x1=\"150\" y1=\"124\"") != std::string::npos,
                  "大谱表无歌词对照：gap 保持 64（staff2 顶 124）不误撑");
            const std::string oneLyr = renderStaffSvg(glXml(false, true));
            check(oneLyr.find("viewBox=\"0 0 1030 270\"") != std::string::npos &&
                  oneLyr.find("data-row=\"1\">三") != std::string::npos,
                  "单谱表多视觉行歌词不触发 gap 撑开（画布高仍 270）");
        }
        // v1.339.0: #151 跨声部避让——上一声部歌词带不得压住下一声部向上的墨迹。
        // 旧版 part 与 part 之间没有避让（只有 part_h 的固定算式 20+底沿+4 /
        // PART_H=150）：seed 50031 上声部歌词 y=808 直接压进下一声部高音谱的
        // 符头/加线/符干/弧线。新版按「歌词带底 + CLEAR - 向上墨迹顶」把上一
        // part 的块高提到 need，下一声部及其后整体下移。
        {
            auto twoPart = [](const char* p2step, int p2oct, bool lyr) {
                std::string x =
                    "<score-partwise version=\"4.0\"><part-list>"
                    "<score-part id=\"P1\"><part-name>A</part-name></score-part>"
                    "<score-part id=\"P2\"><part-name>B</part-name></score-part>"
                    "</part-list><part id=\"P1\"><measure number=\"1\"><attributes>"
                    "<divisions>480</divisions>"
                    "<clef number=\"1\"><sign>F</sign><line>4</line></clef>"
                    "</attributes><note><pitch><step>C</step><octave>0</octave></pitch>"
                    "<duration>480</duration><voice>1</voice><type>quarter</type>"
                    "<staff>1</staff>";
                if (lyr) x += "<lyric number=\"1\"><text>五</text></lyric>";
                x += "</note></measure></part><part id=\"P2\"><measure number=\"1\">"
                     "<attributes><divisions>480</divisions>"
                     "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>"
                     "<note><pitch><step>" + std::string(p2step) + "</step><octave>" +
                     std::to_string(p2oct) + "</octave></pitch><duration>480</duration>"
                     "<voice>1</voice><type>whole</type><staff>1</staff></note>"
                     "</measure></part></score-partwise>";
                return x;
            };
            const std::string cpPos = renderStaffSvg(twoPart("C", 6, true));
            check(cpPos.find("class=\"staff\" x1=\"150\" y1=\"240\"") != std::string::npos &&
                  cpPos.find("class=\"staff\" x1=\"150\" y1=\"236\"") == std::string::npos,
                  "跨声部：下一声部高音 C6 向上墨迹把上一声部块高撑到 180（顶 240，旧版 236）");
            check(cpPos.find("data-verse=\"1\" data-row=\"0\">五") != std::string::npos,
                  "跨声部撑开后上一声部歌词照常印出");
            const std::string cpCtl = renderStaffSvg(twoPart("C", 4, true));
            check(cpCtl.find("class=\"staff\" x1=\"150\" y1=\"236\"") != std::string::npos,
                  "跨声部对照：下一声部低音 C4 无向上墨迹，块高保持 176（顶 236）不误撑");
            const std::string cpNo = renderStaffSvg(twoPart("C", 6, false));
            // #159：无歌词时上一 part 的向下墨迹（C0 符头下缘 135）与下一
            // part 的向上墨迹（C6 顶 -25）在旧块高 159 下本就重叠 1px，旧版
            // 没有这把尺子；#159 提到 163（顶 223）。
            check(cpNo.find("class=\"staff\" x1=\"150\" y1=\"223\"") != std::string::npos,
                  "跨声部无歌词对照：低音墨迹 vs 高音墨迹也兜住（#159 块高 163，顶 223）");
        }
        // #151 之二：#138 判据方向修正——歌词带下沿 + CLEAR <= 墨迹顶才跳过。
        // 旧版写成 lyricBottom <= inkTop + CLEAR（允许 3px 重叠仍跳过），
        // seed 50035 的 accent 顶 698、歌词带底 699 只压 1px 就漏撑。
        // 样例：第 1 小节两视觉行歌词把 gap 撑到 85；第 2 小节低音谱 A3 顶 -5
        // 与末行歌词带底 81 相接，旧版停在 145，新版撑到 89（谱表顶 149）。
        {
            std::string z =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>G</part-name></score-part></part-list><part id=\"P1\">"
                "<measure number=\"1\"><attributes><divisions>480</divisions>"
                "<time><beats>4</beats><beat-type>4</beat-type></time>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
                "<clef number=\"2\"><sign>F</sign><line>4</line></clef>"
                "<staves>2</staves></attributes>";
            for (int i = 0; i < 4; ++i)
                z += "<note><pitch><step>C</step><octave>5</octave></pitch>"
                     "<duration>480</duration><voice>1</voice><type>quarter</type>"
                     "<staff>1</staff><lyric number=\"1\"><text>春</text></lyric>"
                     "<lyric number=\"2\"><text>风</text></lyric></note>";
            z += "<backup><duration>1920</duration></backup>"
                 "<note><pitch><step>C</step><octave>3</octave></pitch>"
                 "<duration>1920</duration><voice>2</voice><type>whole</type>"
                 "<staff>2</staff></note></measure>"
                 "<measure number=\"2\"><attributes><divisions>480</divisions></attributes>"
                 "<note><pitch><step>C</step><octave>5</octave></pitch><duration>480</duration>"
                 "<voice>1</voice><type>quarter</type><staff>1</staff>"
                 "<lyric number=\"1\"><text>月</text></lyric>"
                 "<lyric number=\"2\"><text>风</text></lyric></note>"
                 "<forward><duration>1440</duration></forward>"
                 "<backup><duration>1920</duration></backup>"
                 "<note><pitch><step>A</step><octave>3</octave></pitch>"
                 "<duration>1920</duration><voice>2</voice><type>whole</type>"
                 "<staff>2</staff></note></measure></part></score-partwise>";
            const std::string sg = renderStaffSvg(z);
            check(sg.find("class=\"staff\" x1=\"150\" y1=\"149\"") != std::string::npos &&
                  sg.find("class=\"staff\" x1=\"150\" y1=\"145\"") == std::string::npos,
                  "#138 判据方向：歌词带底 81 与 A3 墨迹顶 -5 仅差 CLEAR，新撑 gap 89（顶 149，旧版 145）");
        }
        // v1.340.0: #152 注记抬升按 part 自身墨迹。
        // 旧版 annLift 是整个系统一把尺子（sysTopInk 取所有 part 向上墨迹的
        // max）：只要系统里任一 part 有高音越出顶线，每个 part 的注记都被按它
        // 抬走——seed 50031 的 part1 自己的上沿只有 -20，ff 却被 part0 的
        // 高音抬到 y=230 压住本 part 的符头/加线；seed 50037 的 p 被抬 40
        // 压住本 part tie。新版按 part 汇总各自的向上墨迹与本 part 上方弧线，
        // 只有本 part 的墨迹与注记真交叠才抬本 part 的注记。
        {
            auto annParts = [](const std::string& p1, const std::string& p2) {
                std::string x =
                    "<score-partwise version=\"4.0\"><part-list>"
                    "<score-part id=\"P1\"><part-name>A</part-name></score-part>"
                    "<score-part id=\"P2\"><part-name>B</part-name></score-part>"
                    "</part-list>";
                auto body = [](const char* id, const std::string& dir,
                               const std::string& notes) {
                    std::string b = "<part id=\"";
                    b += id;
                    b += "\"><measure number=\"1\"><attributes><divisions>480"
                         "</divisions><clef number=\"1\"><sign>G</sign><line>2"
                         "</line></clef></attributes>";
                    b += dir;
                    b += notes;
                    b += "</measure></part>";
                    return b;
                };
                const std::string ff =
                    "<direction placement=\"above\"><direction-type><words>ff"
                    "</words></direction-type></direction>";
                x += body("P1", "", p1);
                x += body("P2", ff, p2);
                x += "</score-partwise>";
                return x;
            };
            auto whole = [](const char* step, int oct) {
                std::string s = "<note><pitch><step>";
                s += step;
                s += "</step><octave>";
                s += std::to_string(oct);
                s += "</octave></pitch><duration>1920</duration><voice>1"
                     "</voice><type>whole</type><staff>1</staff></note>";
                return s;
            };
            // 对照：part0 高音 C7（上伸 60）撑系统顶墨迹，part1 自己的 C5 顶 -12
            // 与 ff 字盒底 -20 不相交 → part1 不抬，ff 落 y=192（旧版 159）。
            const std::string a1 =
                renderStaffSvg(annParts(whole("C", 7), whole("C", 5)));
            check(a1.find("data-kind=\"words\" data-tick=\"0\" data-offset=\"0\" "
                          "data-row=\"0\" data-staff=\"1\">ff</text>") != std::string::npos &&
                  a1.find("x=\"246\" y=\"192\"") != std::string::npos &&
                  a1.find("x=\"246\" y=\"159\"") == std::string::npos,
                  "#152 对照：part0 高音不把 part1 的 ff 抬高（落 y=192，旧版 159）");
            // part1 自己的 C7（上伸 60）与 ff 真交叠 → part1 抬 60，y=159。
            const std::string a2 =
                renderStaffSvg(annParts(whole("C", 5), whole("C", 7)));
            check(a2.find("x=\"246\" y=\"159\"") != std::string::npos &&
                  a2.find("viewBox=\"0 0 1030 451\"") != std::string::npos,
                  "#152：part1 自己的 C7 与 ff 交叠 → 按 part 抬 60（y=159，画布 451）");
            // 两边都有高音：part0 C8（-95）、part1 C7（-60）→ part1 只按自己的
            // 60 抬（y=167），旧版整系统 95 把它多抬 35px 到 y=132。
            const std::string a3 =
                renderStaffSvg(annParts(whole("C", 8), whole("C", 7)));
            check(a3.find("x=\"246\" y=\"167\"") != std::string::npos &&
                  a3.find("viewBox=\"0 0 1030 459\"") != std::string::npos,
                  "#152：两边高音时 part1 只按自己 60 抬（y=167，旧版 132）");
            // part0 高音 + part1 低音 C4（无向上墨迹）：part1 不抬，y=192。
            const std::string a4 =
                renderStaffSvg(annParts(whole("C", 7), whole("C", 4)));
            check(a4.find("x=\"246\" y=\"192\"") != std::string::npos &&
                  a4.find("viewBox=\"0 0 1030 424\"") != std::string::npos,
                  "#152 对照：part1 音符不高（C4）时即便 part0 高音也不抬（y=192）");
        }
        // v1.340.1: #153 注记抬升按 part 自身弧线（v1.340.0 回归）。
        // v1.340.0 把上方弧线混进系统级 arcInk[sys]（top 已加 partOffset），
        // 注记抬升段又按 part 迭代并减回 partOffset：part1 的弧顶（绝对位）
        // 被 part2 的 partOffset 减成 -232，pTop 暴涨、系统整块下移 177px
        // （seed 50041，281 处坐标错）。现在按 (sys, pi) 分开存，判注记只
        // 看本 part 自己上方弧线；弧顶计入系统顶墨迹仍按 partOffset 统一。
        {
            auto arcParts = [](const std::string& p1, const std::string& p2) {
                std::string x =
                    "<score-partwise version=\"4.0\"><part-list>"
                    "<score-part id=\"P1\"><part-name>A</part-name></score-part>"
                    "<score-part id=\"P2\"><part-name>B</part-name></score-part>"
                    "</part-list>";
                auto body = [](const char* id, const std::string& notes) {
                    std::string b = "<part id=\"";
                    b += id;
                    b += "\"><measure number=\"1\"><attributes><divisions>480"
                         "</divisions><clef number=\"1\"><sign>G</sign><line>2"
                         "</line></clef></attributes>";
                    b += notes;
                    b += "</measure></part>";
                    return b;
                };
                x += body("P1", p1);
                x += body("P2", p2);
                x += "</score-partwise>";
                return x;
            };
            auto halfTie = [](const char* step, int oct, const char* typ) {
                std::string s = "<note><pitch><step>";
                s += step;
                s += "</step><octave>";
                s += std::to_string(oct);
                s += "</octave></pitch><duration>960</duration><voice>1</voice>"
                     "<type>half</type><staff>1</staff>"
                     "<stem>up</stem><tie type=\"";
                s += typ;
                s += "\"/><notations><tied type=\"";
                s += typ;
                s += "\"/></notations></note>";
                return s;
            };
            auto half = [](const char* step, int oct) {
                std::string s = "<note><pitch><step>";
                s += step;
                s += "</step><octave>";
                s += std::to_string(oct);
                s += "</octave></pitch><duration>960</duration><voice>1</voice>"
                     "<type>half</type><staff>1</staff>"
                     "<stem>up</stem></note>";
                return s;
            };
            const std::string ff =
                "<direction placement=\"above\"><direction-type><words>ff"
                "</words></direction-type></direction>";
            // part1 两个 C7 半音上行 tie（朝上弧顶 -76 越出顶线）；part2 的 ff
            // 在 x=296 与弧相接，跨 part 的弧不能把 part2 抬走 → y=208、画布 440。
            const std::string b1 = renderStaffSvg(arcParts(
                halfTie("C", 7, "start") + halfTie("C", 7, "stop"),
                ff + half("C", 5) + half("C", 5)));
            check(b1.find("data-kind=\"words\" data-tick=\"0\" data-offset=\"0\" "
                          "data-row=\"0\" data-staff=\"1\">ff</text>") != std::string::npos &&
                  b1.find("x=\"246\" y=\"208\"") != std::string::npos &&
                  b1.find("x=\"246\" y=\"159\"") == std::string::npos &&
                  b1.find("viewBox=\"0 0 1030 440\"") != std::string::npos &&
                  b1.find("class=\"tie\" d=\"M246 11 Q271 -3 296 11\"") != std::string::npos,
                  "#153：part1 的上方弧不把 part2 的 ff 抬高（y=208，画布 440，旧版 159/617）");
            // 对照：part2 自己的 C7 也越出顶线（ff 与自己的高音相交）→ 仍按
            // 自己 part 的墨迹抬（y=111，lift=83）。
            const std::string b2 = renderStaffSvg(arcParts(
                halfTie("C", 7, "start") + halfTie("C", 7, "stop"),
                ff + half("C", 7) + half("C", 7)));
            check(b2.find("x=\"246\" y=\"159\"") != std::string::npos &&
                  b2.find("viewBox=\"0 0 1030 451\"") != std::string::npos,
                  "#153 对照：part2 自己高音时按本 part 抬 60（y=159，画布 451）");
        }
        // v1.341.0: #154 下一 part 的注记带避开上一 part 向下墨迹。
        // part0 大谱表低音 C2（下加线底 129、符头底 129 相对顶谱表顶线）；
        // part1 同一 x=246 有 harmony（row0）+ ff（row1）。旧版 part_h=153，
        // ff y=177（盒 168..179）压住下加线 y=174，和弦名 y=191 压住符头
        // y=184 与加线共 3 处；#154 按 need=177 撑开上一 part 块高。
        {
            const std::string downXml =
                "<score-partwise version=\"4.0\"><part-list>"
                "<score-part id=\"P1\"><part-name>Piano</part-name></score-part>"
                "<score-part id=\"P2\"><part-name>Chorus</part-name></score-part>"
                "</part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes>"
                "<divisions>480</divisions>"
                "<time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
                "<clef number=\"2\"><sign>F</sign><line>4</line></clef></attributes>"
                "<note><rest/><duration>1920</duration><voice>1</voice><type>whole</type>"
                "<staff>1</staff></note>"
                "<note><pitch><step>C</step><octave>2</octave></pitch>"
                "<duration>1920</duration><voice>2</voice><type>whole</type>"
                "<staff>2</staff></note></measure></part>"
                "<part id=\"P2\"><measure number=\"1\"><attributes>"
                "<divisions>480</divisions>"
                "<time><beats>4</beats><beat-type>4</beat-type></time>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>"
                "<harmony><root><step>C</step></root><kind>major</kind></harmony>"
                "<direction placement=\"above\"><direction-type><words>ff</words>"
                "</direction-type></direction>"
                "<note><pitch><step>C</step><octave>5</octave></pitch>"
                "<duration>1920</duration><voice>1</voice><type>whole</type>"
                "<staff>1</staff></note></measure></part></score-partwise>";
            const std::string d = renderStaffSvg(downXml);
            check(d.find("viewBox=\"0 0 1030 447\"") != std::string::npos &&
                  d.find("x=\"246\" y=\"201\"") != std::string::npos &&
                  d.find("x=\"246\" y=\"215\"") != std::string::npos,
                  "#154：下一 part 注记带避开上一 part 下加线 / 符头（ff y=201，旧版 177）");
        }
        // v1.342.0: #155 跨谱表 / 同谱表反向弧线避让。
        {
            const std::string head =
                "<score-partwise version=\"4.0\"><part-list><score-part id=\"P1\">"
                "<part-name>Piano</part-name></score-part></part-list>"
                "<part id=\"P1\"><measure number=\"1\"><attributes>"
                "<divisions>480</divisions>"
                "<time><beats>4</beats><beat-type>4</beat-type></time>";
            const std::string grand =
                "<staves>2</staves>"
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef>"
                "<clef number=\"2\"><sign>F</sign><line>4</line></clef>";
            const std::string gclef =
                "<clef number=\"1\"><sign>G</sign><line>2</line></clef></attributes>";
            const std::string tail = "</measure></part></score-partwise>";
            auto noteXml = [](const char* step, int octv, int dur,
                              const char* ty, int voice, int st,
                              const std::string& extra) {
                return std::string("<note><pitch><step>") + step +
                       "</step><octave>" + std::to_string(octv) + "</octave></pitch>"
                       "<duration>" + std::to_string(dur) + "</duration><voice>" +
                       std::to_string(voice) + "</voice><type>" + ty +
                       "</type><staff>" + std::to_string(st) + "</staff>" +
                       extra + "</note>";
            };
            const std::string tieUp =
                "<notations><tied type=\"start\" placement=\"above\"/></notations>";
            const std::string tieStop = "<notations><tied type=\"stop\"/></notations>";
            // A: staff2 的 F3 上方 tie 弧顶越出本谱表顶线、钻进 staff1 歌词
            // 「春」字盒 (240..251, 118..132)。旧版 tie M246 132 Q271 118 296 132
            // 与字盒相交；#155 把 gap +4 → M246 136 Q271 122 296 132（底 136）。
            const std::string a = renderStaffSvg(
                head + grand + "</attributes>" +
                noteXml("C", 4, 1920, "whole", 1, 1,
                        "<lyric number=\"1\"><syllabic>single</syllabic>"
                        "<text>春</text></lyric>") +
                noteXml("F", 3, 960, "half", 2, 2, tieUp) +
                noteXml("F", 3, 960, "half", 2, 2, tieStop) + tail);
            check(a.find("class=\"tie\" d=\"M246 136 Q271 122 296 136\"") !=
                      std::string::npos &&
                  a.find("x=\"240\" y=\"130\"") != std::string::npos &&
                  a.find("viewBox=\"0 0 1030 270\"") != std::string::npos,
                  "#155 A：下一谱表上方 tie 不压上一谱表歌词（旧版 132/118 相交）");
            // B: staff1 的 C4 下方 accent (241..251, 122..130) 被 staff2 的
            // E3 上方 tie 穿过；#155 撑 gap，#159 起外推量按合并后的跨谱表
            // 弧算（同小节全部谱表），gap 73 → 79，tie 下移到 140，
            // 记号盒不变、与弧面净空更大。
            const std::string b = renderStaffSvg(
                head + grand + "</attributes>" +
                noteXml("C", 4, 1920, "whole", 1, 1,
                        "<notations><articulations><accent/></articulations>"
                        "</notations>") +
                noteXml("E", 3, 960, "half", 2, 2, tieUp) +
                noteXml("E", 3, 960, "half", 2, 2, tieStop) + tail);
            check(b.find("class=\"tie\" d=\"M246 140 Q271 126 296 140\"") !=
                      std::string::npos &&
                  b.find("points=\"241,122 251,126 241,130\"") != std::string::npos,
                  "#155 B：下一谱表上方 tie 不压上一谱表下方 accent（#159 gap=79）");
            // C: 同谱表低音 E3 的上方 tie M246 121 Q271 107 296 121 扫过
            // 同一 x 上和弦高音 D4 的下方 accent（旧版 117..125）；#155
            // 取消 artPushNeed 的同侧过滤，记号外推 +7 → 盒 124..132。
            const std::string c = renderStaffSvg(
                head + gclef +
                noteXml("E", 3, 960, "half", 1, 1, tieUp) +
                noteXml("E", 3, 960, "half", 1, 1, tieStop) +
                "<note><chord/><pitch><step>D</step><octave>4</octave></pitch>"
                "<duration>960</duration><voice>1</voice><type>half</type>"
                "<staff>1</staff><notations><articulations><accent/>"
                "</articulations></notations></note>" + tail);
            check(c.find("class=\"tie\" d=\"M246 121 Q271 107 296 121\"") !=
                      std::string::npos &&
                  c.find("points=\"291,124 301,128 291,132\"") != std::string::npos,
                  "#155 C：反向侧同谱表 tie 推开下方 accent（旧版 117..125）");
            // D: staff1 的歌词「春」字盒左缘 271 恰好等于 staff2 上方 tie
            // 的右端点 x=271（M246 132 Q258 118 271 132）。旧版 #155 弧段用
            // 开区间（bx1 >= ix2）把端点相接的组合跳过，tie 与字盒真实
            // 相交；#157 按对账判据的闭区间口径撑 gap → tie 下移到 136。
            const std::string dd = renderStaffSvg(
                head + grand + "</attributes>" +
                noteXml("C", 4, 1200, "quarter", 1, 1, "") +
                noteXml("D", 4, 2640, "half", 1, 1,
                        "<lyric number=\"1\"><syllabic>single</syllabic>"
                        "<text>春</text></lyric>") +
                noteXml("F", 3, 960, "half", 2, 2, tieUp) +
                noteXml("F", 3, 960, "half", 2, 2, tieStop) + tail);
            check(dd.find("class=\"tie\" d=\"M246 136 Q258 122 271 136\"") !=
                      std::string::npos &&
                  dd.find("x=\"271\" y=\"130\"") != std::string::npos &&
                  dd.find("viewBox=\"0 0 1030 270\"") != std::string::npos,
                  "#157 D：tie 终点 x 恰在歌词字盒边缘也撑开（旧开区间 132 相交）");
        }
        // v1.351.0: #164 弧极值解析（arcYExtent）+ 预算侧符干方向与连梁同源。
        {
            // A：短弧的峰顶常落在 8 等分外推采样点之间。这里是一根 8px 的 tie，
            // 与 accent 盒交叠区间 [335,340]，真实峰顶在 x=339（y=106.0），
            // 采样最大只读到 105.97 → ceil 后外推少 3px（accent 106 vs 109）。
            const char* kA = R"XML(<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>Lead</part-name></score-part></part-list><part id="P1"><measure number="5"><note><pitch><step>A</step><octave>4</octave></pitch><duration>360</duration><voice>1</voice><type>eighth</type><dot /></note><note><pitch><step>G</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><type>quarter</type></note><note><pitch><step>F</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><type>quarter</type><notations><articulations><accent /></articulations></notations></note><note><rest /><duration>60</duration><voice>1</voice><type>32nd</type></note><note><pitch><step>A</step><octave>4</octave></pitch><duration>240</duration><voice>1</voice><type>eighth</type></note><note><pitch><step>A</step><octave>3</octave></pitch><duration>960</duration><tie type="start" /><voice>1</voice><type>half</type><notations><tied type="start" /></notations></note><note><chord /><pitch><step>A</step><octave>4</octave></pitch><duration>960</duration><tie type="start" /><voice>1</voice><type>half</type><notations><tied type="start" /></notations></note><note><pitch><step>A</step><octave>3</octave></pitch><duration>240</duration><tie type="stop" /><voice>1</voice><type>eighth</type><notations><tied type="stop" /></notations></note><note><chord /><pitch><step>A</step><octave>4</octave></pitch><duration>240</duration><tie type="stop" /><voice>1</voice><type>eighth</type><notations><tied type="stop" /></notations></note><note><rest /><duration>1920</duration><voice>2</voice><type>whole</type></note><note><rest /><duration>480</duration><voice>2</voice><type>quarter</type></note><note><rest /><duration>180</duration><voice>2</voice><type>16th</type><dot /></note><note><pitch><step>A</step><alter>-1</alter><octave>4</octave></pitch><duration>240</duration><tie type="start" /><voice>2</voice><type>eighth</type><beam number="1">begin</beam><notations><tied type="start" /><articulations><accent /></articulations></notations></note><note><pitch><step>A</step><alter>-1</alter><octave>4</octave></pitch><duration>60</duration><tie type="stop" /><tie type="start" /><voice>2</voice><type>32nd</type><beam number="1">end</beam><beam number="2">backward hook</beam><beam number="3">backward hook</beam><notations><tied type="stop" /><tied type="start" /></notations></note></measure></part></score-partwise>)XML";
            const std::string sa = renderStaffSvg(kA);
            check(sa.find("class=\"artic\" data-mark=\"accent\" fill=\"none\" "
                          "points=\"330,109 340,113 330,117\"") != std::string::npos &&
                  sa.find("points=\"330,106 340,110 330,114\"") == std::string::npos,
                  "#164 A：短弧极值走解析解（accent y=109，旧采样 106）");
            // B：连梁把整组符干统一翻向（B4 八分单音朝下、连梁后朝上），预算侧
            // 若仍按单音方向算，把 accent 的外推量取到另一侧的弧线上，块底多撑
            // 2px，整条歌词带被推下去（y=125 vs 旧 127）。
            const char* kB = R"XML(<?xml version="1.0" encoding="UTF-8"?><score-partwise version="3.1"><part-list><score-part id="P1"><part-name>Vocal</part-name><score-instrument id="P1-I1"><instrument-name>钢琴</instrument-name></score-instrument></score-part><score-part id="P2"><part-name>Piano</part-name><score-instrument id="P2-I2"><instrument-name>钢琴</instrument-name></score-instrument></score-part><score-part id="P3"><part-name>Bass</part-name><score-instrument id="P3-I3"><instrument-name>原声贝斯</instrument-name></score-instrument></score-part><score-part id="P4"><part-name>Trio</part-name><score-instrument id="P4-I4"><instrument-name>钢琴</instrument-name></score-instrument></score-part></part-list><part id="P1"><measure number="3"><attributes><time><beats>3</beats><beat-type>4</beat-type></time></attributes><direction placement="above"><direction-type><metronome><beat-unit>quarter</beat-unit><per-minute>133</per-minute></metronome></direction-type><offset>1440</offset><sound tempo="133"/></direction><direction placement="above"><direction-type><words>Verse</words></direction-type></direction><harmony><root><root-step>C</root-step><root-alter>1</root-alter></root><kind text="7">dominant</kind></harmony><note><pitch><step>A</step><octave>4</octave></pitch><duration>2880</duration><voice>1</voice><type>half</type><dot/><staff>1</staff><notations><slur type="start" number="1"/><articulations><accent/></articulations></notations><lyric number="1"><syllabic>begin</syllabic><text>南</text></lyric></note></measure><measure number="4"><attributes><time><beats>2</beats><beat-type>4</beat-type></time></attributes><harmony><root><root-step>C</root-step></root><kind>major</kind><bass><bass-step>E</bass-step></bass></harmony><note><pitch><step>B</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><type>eighth</type><staff>1</staff><beam number="1">begin</beam><notations><slur type="stop" number="1"/><articulations><accent/></articulations></notations><lyric number="1"><extend type="stop"/></lyric></note><note><pitch><step>E</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><type>eighth</type><staff>1</staff><beam number="1">end</beam><lyric number="1"><syllabic>single</syllabic><text>乡</text></lyric></note><note><rest/><duration>480</duration><voice>1</voice><type>eighth</type><staff>1</staff></note><note><pitch><step>C</step><alter>1</alter><octave>5</octave></pitch><duration>480</duration><voice>1</voice><type>eighth</type><staff>1</staff><notations><articulations><accent/></articulations></notations><lyric number="1"><extend/></lyric></note><backup><duration>1920</duration></backup><note><rest/><duration>960</duration><voice>3</voice><type>quarter</type><staff>2</staff></note><note><pitch><step>B</step><octave>0</octave></pitch><duration>480</duration><voice>3</voice><type>eighth</type><staff>2</staff><notations><slur type="start" number="1"/></notations><lyric number="1"><syllabic>begin</syllabic><text>风</text></lyric></note><note><rest/><duration>480</duration><voice>3</voice><type>eighth</type><staff>2</staff></note></measure></part></score-partwise>)XML";
            const std::string sb = renderStaffSvg(kB);
            check(sb.find("<text class=\"lyric\" x=\"240\" y=\"125\"") !=
                      std::string::npos &&
                  sb.find("<text class=\"lyric\" x=\"240\" y=\"127\"") ==
                      std::string::npos,
                  "#164 B：预算侧符干方向与连梁同源（歌词带 y=125，旧 127）");
        }
        check(renderStaffSvg("<score-partwise>broken").empty(),
              "未闭合的 XML 不交出半张谱");
    }

    {
        // #163：文本谱 writer 的「同音不同字不合并」闸门（v1.185.0）必须
        // 在 verifyTextScore 的列级模型里同口径复刻。两颗各带一个字的同音
        // 相邻音 600+80=680 tick 不能并成 720（1.5 拍）；旧模型误并后算出
        // 期望偏差 -40 tick，与谱面实际缺口 +60 tick 对不上账而误报 rc=5。
        MidiData d;
        d.division = 480;
        d.timeSig = TimeSignature{2, 2, true};
        auto addNote = [&](long on, long dur, int pitch) {
            NoteEvent n;
            n.track = 1; n.channel = 0; n.startTicks = on;
            n.durationTicks = dur; n.pitch = pitch; n.velocity = 90;
            d.notes.push_back(n);
        };
        addNote(0, 600, 69);
        addNote(600, 80, 69);
        addNote(960, 480, 72);
        addNote(1440, 480, 74);
        d.midiLyrics = {{0, "甲", 1}, {600, "乙", 1}};
        const KeyEstimate k = estimateKey(d);
        const std::string txt = formatJianpu(d, k);
        const TextVerifyReport rep = verifyTextScore(txt, d, false);
        check(rep.ok() && rep.issues.empty() && rep.approxHole.size() == 1,
              "#163 A：内置歌词同音不同字不合并，列级模型逐 tick 对上账");

        // 外部歌词同样走第 4 参（CLI --lyrics 的口径）。
        const std::vector<LyricLine> ext = {{0, "甲"}, {600, "乙"}};
        MidiData de = d; de.midiLyrics.clear();
        const std::string etxt = formatJianpu(de, estimateKey(de), false, &ext);
        const TextVerifyReport erep = verifyTextScore(etxt, de, false, &ext);
        check(erep.ok() && erep.issues.empty() && erep.approxHole.size() == 1,
              "#163 B：外部歌词同音不同字不合并，列级模型逐 tick 对上账");

        // 反向：没有各自的字时照旧合并，不能把判据放宽成一律放行。
        const std::string ntxt = formatJianpu(de, estimateKey(de));
        const TextVerifyReport nrep = verifyTextScore(ntxt, de, false);
        check(nrep.ok() && nrep.issues.empty(),
              "#163 C：无各自歌词的同音相邻照常合并且守恒");
    }

    // ---- v1.351.0: #164 跨小节楔形 stop 不得留在本小节没有音符的谱表 ----
    {
        // 大谱表下同一声部可以在小节之间换谱表：第 1 小节高低音交替（低音
        // 落在低音谱表），第 2 小节全在高音谱表。渐强从第 1 小节的低音起、
        // 跨到第 2 小节收；stop 若照旧复用上一小节的锚定 <staff>2</staff>，
        // 那个 (voice 3, staff 2) 在第 2 小节是空时间线，自检当场判红。
        const KeyEstimate kx{0, true};
        MidiData d;
        d.division = 480;
        d.timeSig.valid = true;
        d.tempoChanges.push_back({0, 120.0});
        d.trackNames[0] = "Piano";
        d.channelProgram[0] = 0;
        NoteEvent n;
        n.track = 0; n.velocity = 90;
        n.channel = 0; n.durationTicks = 480;
        const int seq0[8] = {84, 36, 84, 36, 84, 84, 84, 84};
        for (int i = 0; i < 8; i++) {
            n.pitch = seq0[i]; n.startTicks = (long)i * 480;
            d.notes.push_back(n);
        }
        n.channel = 1; n.pitch = 60; n.startTicks = 0; n.durationTicks = 3840;
        d.notes.push_back(n);
        // 连续 3 个同向点、跨度 60 → 一条渐强（tick 480 起、2400 收）。
        d.dynamics.push_back({480, 40, 0});
        d.dynamics.push_back({1440, 70, 0});
        d.dynamics.push_back({2400, 100, 0});
        const std::string wx = renderMusicXml(d, kx);
        check(wx.find("<wedge type=\"crescendo\" number=\"1\"") != std::string::npos &&
                  wx.find("<wedge type=\"stop\" number=\"1\"") != std::string::npos,
              "#164 C：这条渐强确实跨小节（第 1 小节起、第 2 小节收）");
        const VerifyReport wr = verifyOutputs("", "", wx);
        check(wr.ok(),
              "#164 C：跨小节楔形 stop 退回本小节音头谱表，不落在空时间线上："
              + (wr.ok() ? std::string("通过") : wr.issues.front().what));
    }

    std::cout << "共 " << total << " 项，失败 " << failures << " 项 -> "
              << (failures == 0 ? "全部通过" : "有失败") << "\n";
    return failures == 0 ? 0 : 1;
}