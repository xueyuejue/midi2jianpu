// notation.cpp - 调性识别与简谱转换实现
#include "midi2jianpu/notation.hpp"

#include "text_encoding.hpp"

#include <array>
#include <algorithm>
#include <cctype>
#include <climits>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <iomanip>
#include <map>
#include <set>
#include <sstream>
#include <vector>

namespace m2j {

static const char* NOTE_NAMES[12] = {
    "C", "C#", "D", "D#", "E", "F",
    "F#", "G", "G#", "A", "A#", "B"
};

// 自然大调/小调各级相对主音的半音距离（7个音级）
static const std::array<int, 7> MAJOR = {0, 2, 4, 5, 7, 9, 11};
static const std::array<int, 7> MINOR = {0, 2, 3, 5, 7, 8, 10};

std::string midiNoteName(int pitch) {
    // pitch 在合法 MIDI 范围（0~127）内时 pc 恒非负；负值来自移调折回前
    // 的极端输入或未来的音高改写路径，归一后 (pitch - pc) 是 12 的整倍数，
    // 除法不再受「向零截断」影响（-1/12 = 0 会把 B-2 写成 B-1）。
    int pc = pitch % 12;
    if (pc < 0) pc += 12;
    std::ostringstream os;
    os << NOTE_NAMES[pc] << ((pitch - pc) / 12 - 1);
    return os.str();
}

// 五度圈折回 [-6,6]（定义在文件后半段，这里先用）。
static int normalizeFifths12(int f);

KeyEstimate estimateKey(const MidiData& data) {
    // 1) 优先用 MIDI 内置调号事件
    if (data.keySig.valid) {
        int sf = data.keySig.sharpsFlats;
        // 大调主音: C=0, 每升一个调号主音上移纯五度(+7半音)
        int majorTonic = ((7 * sf) % 12 + 12) % 12;
        KeyEstimate r;
        r.isMajor = !data.keySig.isMinor;
        r.tonicPitchClass = r.isMajor ? majorTonic
                                       : (majorTonic - 3 + 12) % 12;
        // 文件里写的升降数就是权威：-6 就是六个降号（Gb），不能因为
        // 「F# 也只要六个升号」就翻到升号侧去。
        // 七降（-7 = Cb）是个例外：调名表没有 Cb 字形，留着会印出「1=B 大调」
        // 配 <fifths>-7</fifths> 的自相矛盾；换成升号侧的等音 +5（B），页眉与
        // 调号才说同一个调。非法大值仍夹到 +7（七个升号有字形：C#）。
        r.fifthsHint = sf < -6 ? normalizeFifths12(sf) : (sf > 7 ? 7 : sf);
        return r;
    }

    // 2) Krumhansl-Schmuckler 调性检测算法
    // 只用旋律轨，避免伴奏和弦把音级分布拉平（判定逻辑见 pickMelodyTrack）
    int mainTrack = pickMelodyTrack(data, nullptr);

    // Krumhansl-Schmuckler 特征轮廓 (C大调/C小调基准)
    static const double MAJOR_PROFILE[12] = {
        6.35, 2.23, 3.48, 2.33, 4.38, 4.09,
        2.52, 5.19, 2.39, 3.66, 2.29, 2.88
    };
    static const double MINOR_PROFILE[12] = {
        6.33, 2.68, 3.52, 5.38, 2.60, 3.53,
        2.54, 4.75, 3.98, 2.69, 3.34, 3.17
    };

    // 统计每个音级的权重
    //
    // 除了时长，还要给终止音加权。Krumhansl-Schmuckler 轮廓假定旋律是完整的
    // 七声音阶，遇到五声/六声旋律会判偏：本仓库测试用的《蝶衣碎雪》只用了
    // A B C D E G 六个音，纯时长算出来是 E 小调，但 E 小调必须有 F#，
    // 全曲一个 F# 都没有。终止音（finalis）是调性最强的证据，加权后回到
    // 正确的 a 小调。
    long lastTick = -1;
    for (const auto& note : data.notes) {
        if (note.track != mainTrack) continue;
        if (note.startTicks > lastTick) lastTick = note.startTicks;
    }

    std::array<double, 12> pitchWeights{};
    double totalWeight = 0;
    for (const auto& note : data.notes) {
        if (note.track != mainTrack) continue;
        double w = note.durationSeconds;
        if (note.startTicks == lastTick) w *= 5.0;   // 终止音
        // 移调折回后 pitch 已在 0~127，这里按音级取模仍是防御：负 pitch
        // 的 % 12 是负下标，对栈上数组是越界写，宁可多一次归一。
        int wPc = note.pitch % 12;
        if (wPc < 0) wPc += 12;
        pitchWeights[wPc] += w;
        totalWeight += w;
    }
    if (totalWeight <= 0) return KeyEstimate{};

    // 归一化
    for (auto& w : pitchWeights) w /= totalWeight;

    // 计算与每个调性的相关性
    double bestCorr = -1e9;
    int bestTonic = 0;
    bool bestIsMajor = true;

    for (int tonic = 0; tonic < 12; tonic++) {
        // 计算与大调轮廓的相关性
        double corrMajor = 0;
        double corrMinor = 0;
        double meanPitch = 0, meanMajor = 0, meanMinor = 0;
        for (int i = 0; i < 12; i++) {
            meanPitch += pitchWeights[i];
            meanMajor += MAJOR_PROFILE[i];
            meanMinor += MINOR_PROFILE[i];
        }
        meanPitch /= 12; meanMajor /= 12; meanMinor /= 12;

        double covMajor = 0, covMinor = 0;
        double varPitch = 0, varMajor = 0, varMinor = 0;
        for (int i = 0; i < 12; i++) {
            int shifted = ((i - tonic) + 12) % 12;
            double dPitch = pitchWeights[i] - meanPitch;
            double dMajor = MAJOR_PROFILE[shifted] - meanMajor;
            double dMinor = MINOR_PROFILE[shifted] - meanMinor;
            covMajor += dPitch * dMajor;
            covMinor += dPitch * dMinor;
            varPitch += dPitch * dPitch;
            varMajor += dMajor * dMajor;
            varMinor += dMinor * dMinor;
        }
        corrMajor = covMajor / (sqrt(varPitch * varMajor) + 1e-9);
        corrMinor = covMinor / (sqrt(varPitch * varMinor) + 1e-9);

        if (corrMajor > bestCorr) {
            bestCorr = corrMajor;
            bestTonic = tonic;
            bestIsMajor = true;
        }
        if (corrMinor > bestCorr) {
            bestCorr = corrMinor;
            bestTonic = tonic;
            bestIsMajor = false;
        }
    }

    KeyEstimate r;
    r.tonicPitchClass = bestTonic;
    r.isMajor = bestIsMajor;

    // 3) 五声调式校正：KS 用的是七声轮廓，遇到纯五声会把宫音（简谱的 1）
    // 判到终止音上。只在没有 0x59 调号、检测高置信、且宫音与 KS 结果冲突时
    // 才改写；宫音一致时保留原大小调描述，只补一条调式说明——这样普通
    // 流行歌和 a 小调式羽调旋律的唱名一个字都不会变。
    if (data.usePentatonic) {
        const PentatonicEstimate p = detectPentatonic(data);
        if (p.detected) {
            r.scaleLabel = p.label();
            if (notationDoPitchClass(r) != p.gongPitchClass) {
                r.tonicPitchClass = p.gongPitchClass;
                r.isMajor = true;   // 按宫音记谱，do 才落在宫音上
            }
        }
    }
    return r;
}

// ---- 移调 ----

// 调号升降数随移调平移。
//
// 音高移 N 个半音，等价于在五度圈上走 7N 步（纯五度 = 7 半音，且
// 7 x 7 ≡ 1 (mod 12)，所以「7N mod 12」就是所需步数）。步数取 [-5, 6]
// 中最短的等价写法，跨过零点的移调才不会写出 12 个升号的怪调：
//   C(0) +2 -> +2  D       C(0) +1 -> -5  Db（而不是 7 个升号的 C#）
//   C(0) -2 -> -2  Bb      C(0) +7 -> +1  G（纯五度只差一个升号）
// 结果再归一化到 [-6, 6]：C# 大调(7) +6 会算出 13，等价写法 Db 只差 5 个降号。
//
// 注意「已在 [-6,6] 内就原样返回」这一步不能省：-6 与 +6 在模 12 下同余，
// 先取模再折半会把它变成 +6，六个降号的 Gb 大调就被悄悄写成了六个升号。
// 只有真正越界的值（12、13、-7、-11……）才需要折。
static int normalizeFifths12(int f) {
    if (f >= -6 && f <= 6) return f;
    int m = ((f % 12) + 12) % 12;
    if (m > 6) m -= 12;
    return m;
}

int transposeFifths(int fifths, int semitones) {
    const int n = ((semitones % 12) + 12) % 12;
    int d = (7 * n) % 12;          // 0..11
    if (d > 6) d -= 12;            // -5..6：少写临时记号的等价写法
    return normalizeFifths12(fifths + d);
}

int transposeData(MidiData& data, int semitones) {
    if (semitones == 0) return 0;
    // ±60 半音（v1.96 设的 CLI 上限）内，极端移调仍可能把音符推出 MIDI
    // 音域：30 + (-60) = -30，120 + 60 = 180。旧实现放任越界值流进下游，
    // 两个后果：estimateKey 的 pitchWeights[pitch % 12] 用负下标越界写栈
    // （内存安全），MusicXML 的 <octave> 写出 12 或 -5（越过规范 0~9，
    // 记谱软件可能拒绝）。按整八度折回：音级不变，调性 / 和弦 / 唱名等
    // 一切按音级算的链路都不受影响，页眉如实报告折回数。
    int folded = 0;
    for (auto& n : data.notes) {
        n.pitch += semitones;
        if (n.pitch > 127 || n.pitch < 0) {
            while (n.pitch > 127) n.pitch -= 12;
            while (n.pitch < 0) n.pitch += 12;
            folded++;
        }
    }
    // 调号必须跟着走：estimateKey() 优先采信 MIDI 内置调号，只移音不移调号
    // 会让 --transpose +2 输出的谱面「音符在 D 大调、调号还是 1=C」，
    // 简谱唱名全变成 2 3 #4，MusicXML 的 <fifths> 也留在 0，MuseScore 里
    // 整首曲子挂满临时记号。
    if (data.keySig.valid)
        data.keySig.sharpsFlats = transposeFifths(data.keySig.sharpsFlats, semitones);
    for (auto& p : data.keySigChanges)
        p.sig.sharpsFlats = transposeFifths(p.sig.sharpsFlats, semitones);
    return folded;
}

KeyEstimate transposeKey(const KeyEstimate& key, int semitones) {
    if (semitones == 0) return key;
    // 走调号而不是直接 tonic+半音：后者会把 C+3 写成「D# 大调」（9 个升号），
    // 走五度圈才能落到「Eb 大调」（3 个降号）这种真正好读的写法。
    const int sf = transposeFifths(keyFifths(key), semitones);
    const int majorTonic = ((7 * sf) % 12 + 12) % 12;
    KeyEstimate r = key;
    r.tonicPitchClass = key.isMajor ? majorTonic : (majorTonic - 3 + 12) % 12;
    // 移调后的调号是算出来的确定值，直接当 hint 记下来：否则 Gb(-6) 移一个
    // 八度回到同一个音级，又会退化成查表的 +6。
    r.fifthsHint = sf;
    return r;
}

// ---- 五声调式（宫商角徵羽）----
static const char* SHARP_PC[12] = {
    "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"
};
static const char* FLAT_PC[12] = {
    "C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"
};

static std::string pitchClassName(int pc, bool flat) {
    pc = ((pc % 12) + 12) % 12;
    return flat ? FLAT_PC[pc] : SHARP_PC[pc];
}

std::string pentatonicModeName(PentatonicMode mode) {
    switch (mode) {
        case PentatonicMode::Gong:  return "宫";
        case PentatonicMode::Shang: return "商";
        case PentatonicMode::Jue:   return "角";
        case PentatonicMode::Zhi:   return "徵";
        case PentatonicMode::Yu:    return "羽";
        default:                    return "";
    }
}

static PentatonicMode modeOfFinal(int gong, int finalPc) {
    switch (((finalPc - gong) % 12 + 12) % 12) {
        case 0:  return PentatonicMode::Gong;
        case 2:  return PentatonicMode::Shang;
        case 4:  return PentatonicMode::Jue;
        case 7:  return PentatonicMode::Zhi;
        case 9:  return PentatonicMode::Yu;
        default: return PentatonicMode::None;
    }
}

static std::string makeScaleLabel(int gong, int finalPc, PentatonicMode mode,
                                  int fifthsHint = kFifthsAuto) {
    KeyEstimate k;
    k.tonicPitchClass = ((gong % 12) + 12) % 12;
    k.isMajor = true;
    // 宫音音级 6 有 Gb 与 F# 两种写法，标注里的升降号必须跟调用方一致，
    // 否则会出现「宫音 Gb」但页眉另一处写 F# 的自相矛盾。
    k.fifthsHint = fifthsHint;
    const bool flat = keyFifths(k) < 0;
    std::ostringstream os;
    os << pitchClassName(finalPc >= 0 ? finalPc : gong, flat)
       << " " << pentatonicModeName(mode) << "调式（宫音 "
       << pitchClassName(gong, flat) << "）";
    return os.str();
}

// 相对宫音的半音数 -> 传统七声里的偏音名。
//
// 只认四个有固定写法的偏音：清角(5)、变徵(6)、闰(10)、变宫(11)。
// 差半音的关系（1 / 3 / 8）在十二律里没有名字——那种情形基本可以断定是
// 宫音选错了半音，硬给个名字反而像在替用户圆场。
static const char* pentatonicBiasName(int rel) {
    switch (rel) {
        case 5:  return "清角";
        case 6:  return "变徵";
        case 10: return "闰";
        case 11: return "变宫";
        default: return nullptr;
    }
}

// --gong 是用户硬指定的宫音，曲子却未必落在这个宫系统上。
//
// pentatonic.mid 的落音是 G；指定 --gong D 时 G 是清角，不在 D 宫五声里。
// 旧实现照旧写成「G 宫调式（宫音 D）」——宫调式的主音必须就是宫音，
// 这不是措辞难看的问题，是两个互相打架的断言：真按宫调式唱，落音该是 D。
// 12 个宫音里有 7 个会撞出这种标签。所以落音是偏音时不再给调式名，
// 直接说清「落音是哪个偏音、不在五声内」，由用户判断是宫音选错了还是
// 这首本来就不是五声。
static std::string makeGongMismatchLabel(int gong, int finalPc, int fifthsHint) {
    KeyEstimate k;
    k.tonicPitchClass = ((gong % 12) + 12) % 12;
    k.isMajor = true;
    k.fifthsHint = fifthsHint;
    const bool flat = keyFifths(k) < 0;
    const int rel = ((finalPc - gong) % 12 + 12) % 12;
    std::ostringstream os;
    os << "宫音 " << pitchClassName(gong, flat) << "（落音 "
       << pitchClassName(finalPc, flat);
    if (const char* bias = pentatonicBiasName(rel))
        os << " 是" << bias;
    os << "，不在五声内）";
    return os.str();
}

std::string PentatonicEstimate::label() const {
    if (!detected) return {};
    return makeScaleLabel(gongPitchClass, finalPitchClass, mode);
}

// 旋律轨的音级时长分布。权重口径与 estimateKey 完全一致（终止音 ×5），
// 两个判定看到的证据才不会互相打架。
struct PitchProfile {
    std::array<double, 12> weight{};
    double total = 0;
    int finalPc = -1;
    int distinct = 0;
};

static PitchProfile melodyPitchProfile(const MidiData& data) {
    PitchProfile r;
    const int mainTrack = pickMelodyTrack(data, nullptr);
    long lastTick = -1;
    for (const auto& n : data.notes)
        if (n.track == mainTrack && n.startTicks > lastTick) lastTick = n.startTicks;
    if (lastTick < 0) return r;

    // 终止音取最后一拍里最低的那个音：旋律落音通常是调式主音，柱式终止
    // 和弦取最低音也符合歌本习惯。
    int finalPitch = 1 << 30;
    for (const auto& n : data.notes) {
        if (n.track != mainTrack) continue;
        double w = (n.durationSeconds > 0) ? n.durationSeconds : 1.0;
        if (n.startTicks == lastTick) {
            w *= 5.0;
            if (n.pitch < finalPitch) {
                finalPitch = n.pitch;
                r.finalPc = ((n.pitch % 12) + 12) % 12;
            }
        }
        r.weight[((n.pitch % 12) + 12) % 12] += w;
        r.total += w;
    }
    if (r.total <= 0 || r.finalPc < 0) return r;
    for (double w : r.weight)
        if (w > r.total * 0.005) r.distinct++;
    return r;
}

PentatonicEstimate detectPentatonic(const MidiData& data) {
    PentatonicEstimate r;
    const PitchProfile prof = melodyPitchProfile(data);
    r.distinctPitchClasses = prof.distinct;
    if (prof.distinct < 4 || prof.distinct > 6) return r;  // 音太少定不了调式；≥7 是七声
    if (prof.finalPc < 0) return r;

    static const int PENTA[5] = {0, 2, 4, 7, 9};  // 宫 商 角 徵 羽
    // 六声里允许出现的偏音（相对宫音）：清角 4、闰 b7、变徵 #4、变宫 7
    static const int BIAS[4] = {5, 10, 6, 11};

    double bestCov = -1, secondCov = -1, bestOutside = 0;
    int bestGong = -1;
    for (int g = 0; g < 12; g++) {
        bool in[12] = {};
        for (int d : PENTA) in[(g + d) % 12] = true;
        if (!in[prof.finalPc]) continue;   // 终止音必须是正音，否则不是这个宫系统

        double outside = 0;
        int outsidePc = -1, outsideCount = 0;
        for (int i = 0; i < 12; i++) {
            if (in[i]) continue;
            outside += prof.weight[i];
            if (prof.weight[i] > prof.total * 0.005) { outsideCount++; outsidePc = i; }
        }
        if (outsideCount > 1) continue;     // 两个以上偏音 = 七声，交回 KS
        if (outsideCount == 1) {
            const int rel = ((outsidePc - g) % 12 + 12) % 12;
            bool allowed = false;
            for (int b : BIAS) if (rel == b) allowed = true;
            if (!allowed) continue;
        }
        const double cov = 1.0 - outside / prof.total;
        if (cov < 0.92) continue;          // 偏音占比过高，不能算五声/六声
        if (cov > bestCov) { secondCov = bestCov; bestCov = cov; bestGong = g; bestOutside = outside; }
        else if (cov > secondCov) secondCov = cov;
    }
    if (bestGong < 0) return r;
    // 只用四五个音级时可能有两个宫系统都完全覆盖（例如 C D G A 既像
    // C 宫也像 F 宫）。宁可不报，也不要把 1 定错。
    if (secondCov > 0 && bestCov - secondCov < 0.004) return r;

    const PentatonicMode mode = modeOfFinal(bestGong, prof.finalPc);
    if (mode == PentatonicMode::None) return r;
    r.detected = true;
    r.mode = mode;
    r.gongPitchClass = bestGong;
    r.finalPitchClass = prof.finalPc;
    r.confidence = bestCov;
    r.outsideWeight = bestOutside / prof.total;
    return r;
}

KeyEstimate keyFromGong(const MidiData& data, int gongPitchClass, int fifthsHint) {
    KeyEstimate k;
    k.tonicPitchClass = ((gongPitchClass % 12) + 12) % 12;
    k.isMajor = true;
    // 宫音本身没有升降号信息，--gong Gb 与 --gong F# 传进来都是音级 6；
    // 由调用方（parseKey 认得 'b' 后缀）把降号侧传下来，否则五声调式
    // 也会把 Gb 宫写成 F# 宫。
    k.fifthsHint = fifthsHint;
    const PitchProfile prof = melodyPitchProfile(data);
    PentatonicMode mode = PentatonicMode::Gong;
    int finalPc = -1;
    // 落音是正音才敢报调式名。没有音符（finalPc 拿不到）时保持宫调式：
    // 那不是「不匹配」，只是没有证据，写「宫音 X（…不在五声内）」反而像报错。
    bool matched = true;
    if (prof.finalPc >= 0) {
        finalPc = prof.finalPc;
        const PentatonicMode m = modeOfFinal(k.tonicPitchClass, finalPc);
        if (m != PentatonicMode::None) mode = m;
        else matched = false;
    }
    k.scaleLabel = matched
                       ? makeScaleLabel(k.tonicPitchClass, finalPc, mode, fifthsHint)
                       : makeGongMismatchLabel(k.tonicPitchClass, finalPc, fifthsHint);
    return k;
}

KeyEstimate keyFromGongTransposed(const MidiData& data, int gongPc,
                                  int fifthsHint, int semis) {
    // 整八度平移不动宫音，也不动升降号侧（C 宫升 12 半音还是 C 宫）。
    if (semis == 0 || semis % 12 == 0)
        return keyFromGong(data, gongPc, fifthsHint);
    const int movedPc = ((gongPc % 12) + semis % 12 + 12) % 12;
    const int movedHint = fifthsHint == kFifthsAuto
                              ? kFifthsAuto
                              : transposeFifths(fifthsHint, semis);
    return keyFromGong(data, movedPc, movedHint);
}

// 大调主音音级 -> 调号升降数（取绝对值最小的等音写法）
// C=0, C#/Db=-5, D=2, D#/Eb=-3, E=4, F=-1, F#/Gb=6, G=1, G#/Ab=-4, A=3, A#/Bb=-2, B=5
static const int MAJOR_FIFTHS[12] = {0, -5, 2, -3, 4, -1, 6, 1, -4, 3, -2, 5};

// 音级归一化到 0..11。这里是「主音音级」的唯一收口：外面填进来的
// tonicPitchClass 不保证在范围内——WASM 导出的 keyPitch 是 JS 侧随手传的
// int，第三方也可以直接构造 KeyEstimate。v1.199 之前 keyFifths/keyName
// 拿裸下标查 MAJOR_FIFTHS / SHARP_NAMES：keyPitch=12 读穿常量表直接
// `Aborted()` 崩掉整页，=100 则把相邻内存里的音色名当调名印出来
// （页眉出现「1=弦乐合奏」），MusicXML 还会写出 <fifths>-1870628864</fifths>。
// 音级本就是模 12 的量（同调号音高差八度），归一化比拒绝更符合语义，
// 也与 keyFifthsOfFlatSpelling / pitchClassName 早就在用的写法一致。
static int normalizePitchClass(int pc) { return ((pc % 12) + 12) % 12; }

int keyFifths(const KeyEstimate& key) {
    // 有权威来源（MIDI 调号 / --key 的升降写法 / 转调点）就直接采信：
    // 音级查表分不出 Gb 大调与 F# 大调，只能挑较短的一侧。
    if (key.fifthsHint != kFifthsAuto) return key.fifthsHint;
    const int pc = normalizePitchClass(key.tonicPitchClass);
    if (key.isMajor) return MAJOR_FIFTHS[pc];
    // 关系小调的主音比关系大调高小三度
    return MAJOR_FIFTHS[(pc + 3) % 12];
}

int keyFifthsOfFlatSpelling(int pitchClass) {
    const int pc = normalizePitchClass(pitchClass);
    // 降号写法里六降与六升打平（Gb/F#），表里默认给了 +6，这里按字面取 -6；
    // 其余（Db -5 / Eb -3 / Ab -4 / Bb -2）本来就是表里那个更短的写法。
    //
    // 七降（Cb）不在其中：keyFifths 的值域虽然到 -7，可调名表是 12 个音级
    // 各自一个升号写法 + 一个降号写法，没有 Cb/Fb 这两个字形。给了 -7 就会
    // 印出「1=B 大调」却写着 <fifths>-7</fifths> 的自相矛盾，所以降号侧最多
    // 到六降，pc11 退回表的 +5（B）——降号侧写不出来时换升号侧的等音。
    return pc == 6 ? -6 : MAJOR_FIFTHS[pc];
}

int keyFifthsOfSharpSpelling(int pitchClass) {
    const int pc = normalizePitchClass(pitchClass);
    // 升号侧的完整调号。只有 C#(+7) 与 F#(+6) 落在 -7..+7 之内；D#/G#/A#
    // 要 9/8/10 个升号，记谱法里没有这种调号，返回 kFifthsAuto 让调用方
    // 退回查表的较短写法（Eb/Ab/Bb）——那一侧不是被丢掉，是真的写不出来。
    static const int SHARP_FIFTHS[12] = {0, 7, 2, 9, 4, -1, 6, 1, 8, 3, 10, 5};
    const int sf = SHARP_FIFTHS[pc];
    return sf > 7 ? kFifthsAuto : sf;
}

int keyFifthsOfSpelling(int pitchClass, bool isMajor, bool flatSide) {
    // 小调先换成关系大调：简谱的 1 就是关系大调主音，MusicXML 的 <fifths>
    // 记的也是关系大调调号（a 小调 → 0、Eb 小调 → -6）。
    const int majorPc = isMajor ? normalizePitchClass(pitchClass)
                                : (normalizePitchClass(pitchClass) + 3) % 12;
    const int sf = flatSide ? keyFifthsOfFlatSpelling(majorPc)
                            : keyFifthsOfSharpSpelling(majorPc);
    // 关系大调那一侧也写不出来时（Db 小调的关系大调是 Fb，八个降号）退回自动表，
    // 页眉会照实印落到的那条等音调——根音名仍然保留用户写的那个。
    return sf == kFifthsAuto ? kFifthsAuto : sf;
}

bool prefersFlats(const KeyEstimate& key) {
    return keyFifths(key) < 0;
}

int notationDoPitchClass(const KeyEstimate& key) {
    // 首调：大调的 1 就是主音；小调的 1 是关系大调主音（主音高小三度）
    const int pc = normalizePitchClass(key.tonicPitchClass);
    return key.isMajor ? pc : (pc + 3) % 12;
}

std::string keyName(const KeyEstimate& key) {
    static const char* SHARP_NAMES[12] = {"C","C#","D","D#","E","F","F#","G","G#","A","A#","B"};
    static const char* FLAT_NAMES[12]  = {"C","Db","D","Eb","E","F","Gb","G","Ab","A","Bb","B"};
    int pc = notationDoPitchClass(key);
    return prefersFlats(key) ? FLAT_NAMES[pc] : SHARP_NAMES[pc];
}

// 主音音名：与 keyName 共用同一套升降号偏好，只是取主音而不是首调 do。
std::string keyTonicName(const KeyEstimate& key) {
    static const char* SHARP_NAMES[12] = {"C","C#","D","D#","E","F","F#","G","G#","A","A#","B"};
    static const char* FLAT_NAMES[12]  = {"C","Db","D","Eb","E","F","Gb","G","Ab","A","Bb","B"};
    const int pc = normalizePitchClass(key.tonicPitchClass);
    return prefersFlats(key) ? FLAT_NAMES[pc] : SHARP_NAMES[pc];
}

std::string keyDescription(const KeyEstimate& key) {
    std::ostringstream os;
    os << "1=" << keyName(key);
    if (key.isMajor) {
        os << " 大调";
    } else {
        os << " (" << keyTonicName(key) << "小调, 主音=6)";
    }
    if (!key.scaleLabel.empty()) os << " · " << key.scaleLabel;
    return os.str();
}

std::string pitchToJianpu(int pitch, const KeyEstimate& key) {
    // 首调唱名：小调也按关系大调的音阶来数。小调音阶与关系大调本就是同一组音，
    // 只是主音落在 6 上。这样 a 小调写成 1=C、主音 A 记作 6，与简谱歌本一致；
    // 和声小调的升七级会自然落进下面的变音分支，记作 #5。
    const int doPc = notationDoPitchClass(key);
    const auto& scale = MAJOR;
    int semi = ((pitch - doPc) % 12 + 12) % 12;

    // 八度以"do 所在的中音区"为基准（旧实现以 C4=60 为基准，
    // 导致主音高于 C 的调性整体高一个八度点）
    int tonicRef = 60 + doPc;
    int diff = pitch - tonicRef;
    int octave = (diff >= 0) ? (diff / 12) : -(((-diff) + 11) / 12);

    int degree = -1;
    std::string accidental;
    for (int i = 0; i < 7; i++) {
        if (scale[i] == semi) { degree = i; break; }
    }
    if (degree < 0) {
        // 非音阶音：找出上下相邻的两个音级，按调性习惯决定用 # 还是 b
        int lower = -1, upper = -1;
        for (int i = 0; i < 7; i++) if (scale[i] < semi) lower = i;
        for (int i = 0; i < 7; i++) if (scale[i] > semi) { upper = i; break; }

        bool useFlat = false;
        // 降号调优先用"降某音级"的写法；但主音上方半音习惯写成 #1 而不是 b2
        if (upper >= 0 && scale[upper] - semi == 1 && prefersFlats(key) && lower != 0) useFlat = true;
        if (upper >= 0 && scale[upper] - semi == 1 && lower < 0) useFlat = true;

        if (useFlat) { degree = upper; accidental = "b"; }
        else if (lower >= 0) { degree = lower; accidental = (semi == scale[lower] + 1) ? "#" : "b"; }
        else { degree = upper >= 0 ? upper : 0; accidental = "b"; }
    }

    std::string s = accidental + std::to_string(degree + 1);
    if (octave > 0) s.append(octave, '\'');
    else if (octave < 0) s.append(-octave, ',');
    return s;
}

// 文本简谱记法（与 HTML 版的视觉记法一一对应）：
//   延长线 "-"  每多一拍加一条
//   下划线 "_" 表示八分，"=" 表示十六分，"%%" 表示三十二分
//   附点在数字右侧用 "." 表示
struct DurEntry { double beats; const char* suffix; };
static const DurEntry DUR_TABLE[] = {
    {0.125, "%%"},   // 三十二分
    {0.25,  "="},    // 十六分
    {0.375, "=."},   // 附点十六分
    {0.5,   "_"},    // 八分
    {0.75,  "_."},   // 附点八分
    {1.0,   ""},     // 四分
    {1.5,   "."},    // 附点四分
    {2.0,   "-"},    // 二分
    {3.0,   "--"},   // 附点二分
    {4.0,   "---"},  // 全音符
};

// 谱面「写不出来」的空档门槛：不足半拍（八分休止）的空白一律不记休止符。
// 文本谱与 HTML 都按这个门槛补休止符，时值量化也必须用同一个值把音符
// 补到下一个音头（见 quantizeTiming），否则那段时间会被两边各吃一次：
// 谱面少拍，MusicXML 却单独补出 16 分休止。
long restGateTicks(int division) {
    return division > 0 ? std::max<long>(1, division / 2) : 1;
}

std::string durationSuffix(long durationTicks, int division) {
    if (division <= 0) return "";
    double beats = (double)durationTicks / division;

    if (beats > 4.5) {  // 超长音符退化为延长线计数
        int n = (int)std::lround(beats) - 1;
        return std::string(n > 0 ? n : 0, '-');
    }

    const char* best = "";
    double bestDist = 1e9;
    for (const auto& d : DUR_TABLE) {
        double dist = std::abs(beats - d.beats);
        if (dist < bestDist) { bestDist = dist; best = d.suffix; }
    }
    return best;
}

// durationSuffix() 会把表外时值吸附到最近档，落在两档之间时可能向上取整。
// 这里给出「按最近档折算后的实际 tick 数」，口径必须与 durationSuffix 一致，
// 供记谱出口判断有没有发生上取整（原来的 3.75 拍被记成 4 拍就是这么来的）。
long nearestNotatableTicks(long durationTicks, int division) {
    if (division <= 0) return durationTicks;
    double beats = (double)durationTicks / division;
    if (beats > 4.5)                       // 与上面的「退化为延长线」同口径
        return (long)std::lround(beats) * division;
    double bestDist = 1e9;
    long best = durationTicks;
    for (const auto& d : DUR_TABLE) {
        double dist = std::abs(beats - d.beats);
        if (dist < bestDist) {
            bestDist = dist;
            best = (long)std::lround(d.beats * division);
        }
    }
    return best;
}

// 不超过 ticks 的最大可记谱时值，用来把超长时值拆成多段「宁短不长」的记法。
long largestNotatableTicks(long ticks, int division) {
    if (division <= 0) return ticks;
    long best = 0;
    for (const auto& d : DUR_TABLE) {
        long len = (long)std::lround(d.beats * division);
        if (len > 0 && len <= ticks && len > best) best = len;
    }
    return best;
}

std::vector<long> splitNotatableTicks(long ticks, int division) {
    std::vector<long> out;
    if (ticks <= 0 || division <= 0) return out;
    // 精确可表（量化后的绝大多数音符都落在这里）：不拆，既有输出一字不变。
    if (nearestNotatableTicks(ticks, division) == ticks) return out;
    long left = ticks;
    while (left > 0) {
        long part = largestNotatableTicks(left, division);
        if (part <= 0) { out.clear(); return out; }   // 余量不足 1/32 拍：交回最近档兜底
        out.push_back(part);
        left -= part;
    }
    if (out.size() < 2) { out.clear(); return out; }
    return out;
}

// 这个时值能不能「一段不差地」记出来：要么本身就是一个可记谱档位，要么能
// 由若干档位贪心拼成（文本谱写 `1 -=`、HTML 首列 + 续列、MusicXML 用
// <tie> 连段）。量化时用它判断「保住原值会不会让谱面记不出」。
bool canNotateExactly(long ticks, int division) {
    if (ticks <= 0 || division <= 0) return false;
    if (nearestNotatableTicks(ticks, division) == ticks) return true;
    const std::vector<long> parts = splitNotatableTicks(ticks, division);
    long sum = 0;
    for (long p : parts) sum += p;
    return !parts.empty() && sum == ticks;
}

// ---- 时值量化 ----
// 合法的记谱时值（单位为拍，1 拍 = 四分音符）。
// 同时包含二进制细分与三连音两套体系，量化时取最近者。
//
// 1.25 / 1.75 / 2.5 / 3.5 这四个档位单一符号写不出来，却是真实存在的
// 音长：5/16 拍号整小节一个音是 1.25 拍、7/16 是 1.75 拍、4/4 里的
// 「二分 + 八分」切分是 2.5 拍。不列进来就会被吸成 1 / 1.5 / 2 / 3 拍，
// 谱面每小节凭空少 0.25~0.5 拍，`--verify` 只能报错、没法修。
// 量化保住原值，切分交给 splitNotatableTicks() 用延音线分写。
static const double NOTATABLE_BEATS[] = {
    1.0 / 12, 1.0 / 8, 1.0 / 6, 1.0 / 4, 1.0 / 3, 3.0 / 8, 1.0 / 2, 2.0 / 3,
    3.0 / 4, 1.0, 1.25, 3.0 / 2, 1.75, 2.0, 2.5, 3.0, 3.5, 4.0
};

static double snapBeats(double beats) {
    if (beats <= 0) return NOTATABLE_BEATS[0];
    const int n = (int)(sizeof(NOTATABLE_BEATS) / sizeof(NOTATABLE_BEATS[0]));
    // 长于全音符：这张表是「一个音符符号能表示的时值」，到这里就装不下了。
    //
    // 旧实现在这里 return 4.0，等于把一个 6 拍的长音截成 4 拍。音符的
    // durationTicks 被就地改小，后面的时间就成了空洞，三个输出层只好在
    // 下一小节补一个休止符——`| 3 - - - | 0 - 4 5 |`，唱到一半凭空静音两拍。
    //
    // 长音本来就该靠延音线跨小节分写（文本/HTML 的 `-`、MusicXML 的
    // <tie>），切分逻辑早就写好了。这里只把拍数吸附到 1/4 拍，时值必须保住。
    if (beats >= NOTATABLE_BEATS[n - 1]) return std::round(beats * 4.0) / 4.0;
    double best = NOTATABLE_BEATS[0];
    double bestDist = 1e9;
    for (int i = 0; i < n; i++) {
        double d = std::abs(beats - NOTATABLE_BEATS[i]);
        // 距离相同时取较短的那个：宁可写成八分+休止，也别硬拉成附点四分
        if (d < bestDist - 1e-9) { bestDist = d; best = NOTATABLE_BEATS[i]; }
    }
    return best;
}

// 音头吸附：格宽是 1/24 拍，但换算走「tick → 拍 → 格 → tick」，不是对 tick 取模。
//
// grid = div/24 是整数截断，只有 div 被 24 整除时 24*grid 才等于 div。div=1024
// （部分 DAW / 硬件）与 SMPTE 折算出的 1000 都属于「24 格拼不回一拍」：按
// `llround(tick/grid)*grid` 吸附，每拍都会留下 (div-24*grid)/24 tick 的相位差，
// 而且是单向累积的——八个四分音符走完两小节，音头已经被推歪上百 tick，量化器
// 再把歪出来的交叠当成复调证据，一条单旋律被拆成两个声部、时值碎成
// `1034/6/20/26` 这种记不出来的数（v1.208 之前的实际输出）。
// 按拍换算后，拍边界恒定落在整 tick 上，误差不跨拍累积；div 是 24 的倍数时
// 两种写法逐 tick 等价，既有素材不受影响。
static long snapOnsetTicks(long tick, int division) {
    if (division <= 0 || tick <= 0) return tick;
    const double beats = (double)tick / (double)division;
    const long step = (long)std::llround(beats * 24.0);
    return (long)std::llround((double)step * (double)division / 24.0);
}

// 把同轨音符拆成互不重叠的「声部」（lane）。口径与 splitVoices() 一致：
// 同拍同值算和弦共用一个 lane，其余优先复用已经收尾的 lane。
// 第一遍估门限因子与第二遍补空档都用它，保证两边看到的是同一套声部。
struct LaneLayout {
    std::vector<int> laneOf;                    // 按 data.notes 的全局索引
    std::vector<long> laneNext;                // 本声部的下一个音头（无则 0）
    std::vector<std::vector<long>> laneOnsets; // 按 lane 编号
};

static LaneLayout buildLaneLayout(const MidiData& data,
                                  const std::vector<size_t>& idxs) {
    struct Lane { long start = -1; long end = -1; };
    LaneLayout out;
    out.laneOf.assign(data.notes.size(), 0);
    out.laneNext.assign(data.notes.size(), 0);
    std::vector<Lane> lanes;
    for (size_t i : idxs) {
        const long s = data.notes[i].startTicks;
        const long dd = std::max<long>(data.notes[i].durationTicks, 1);
        int chosen = -1;
        for (size_t v = 0; v < lanes.size(); v++)
            if (lanes[v].start == s && lanes[v].end - lanes[v].start == dd) {
                chosen = (int)v; break;
            }
        if (chosen < 0)
            for (size_t v = 0; v < lanes.size(); v++)
                if (lanes[v].end <= s) { chosen = (int)v; break; }
        if (chosen < 0) { lanes.push_back(Lane()); chosen = (int)lanes.size() - 1; }
        out.laneOf[i] = chosen;
        lanes[chosen].start = s;
        lanes[chosen].end = std::max(lanes[chosen].end, s + dd);
    }
    out.laneOnsets.resize(lanes.size());
    for (size_t i : idxs) {
        auto& o = out.laneOnsets[out.laneOf[i]];
        if (o.empty() || o.back() != data.notes[i].startTicks)
            o.push_back(data.notes[i].startTicks);
    }
    for (size_t i : idxs) {
        const auto& o = out.laneOnsets[out.laneOf[i]];
        const long s = data.notes[i].startTicks;
        for (size_t k = 0; k + 1 < o.size(); k++)
            if (o[k] == s) { out.laneNext[i] = o[k + 1]; break; }
    }
    return out;
}

// 按 0.02 分桶取众数估门限因子；样本不足或众数不显著时返回 1.0（不还原）。
static double estimateGate(const std::vector<double>& ratios) {
    if (ratios.size() < 8) return 1.0;
    std::map<int, int> hist;
    for (double r : ratios) hist[(int)std::lround(r * 50)]++;
    int bestBin = -1, bestCnt = 0;
    for (auto& kv : hist) if (kv.second > bestCnt) { bestCnt = kv.second; bestBin = kv.first; }
    if (bestCnt * 4 < (int)ratios.size()) return 1.0;   // 没有统一门限
    double gate = bestBin / 50.0;
    if (gate < 0.45 || gate > 1.0) return 1.0;
    return gate;
}

QuantizeReport quantizeTiming(MidiData& data) {
    QuantizeReport rep;
    if (data.division <= 0 || data.notes.empty()) return rep;

    const int div = data.division;
    // 音头网格取 1/24 拍：32 分音符 = 3 格，十六分三连音 = 4 格，八分三连音 = 8 格，
    // 两套细分体系都能落格。
    long grid = div / 24;
    if (grid < 1) grid = 1;
    rep.gridTicks = grid;

    std::map<int, std::vector<size_t>> byTrack;
    for (size_t i = 0; i < data.notes.size(); i++)
        byTrack[data.notes[i].track].push_back(i);

    // ---- 第一遍：全曲估计门限因子 ----
    // 录音 MIDI 的 note-off 会提前，且门限时间通常是 DAW 里的一个全局常数，
    // 所以取 dur/ioi 的众数最稳；中位数会被"音符后面跟着长休止"的样本拉低。
    // 整轨口径（旧行为，逐字节保留）之外，额外记下「被别的声部音头挡住」的音。
    // 复调轨里别的声部的音头会插进本声部两个音头之间，整轨 ioi 被切短，
    // 本声部的门限音于是算出 dur/ioi > 1 而被当作无效样本丢掉；更糟的是
    // 连奏声部（dur == ioi，r = 1.0）会把众数锁死在 1.0，门限彻底估不出来。
    // 例如钢琴左手八分连奏 + 右手 0.7 门限四分音符：整轨音头每 240 tick，
    // 右手 336/240 = 1.4 被丢、左手 240/240 = 1.0 灌满样本，gate 落到 1.0，
    // 右手 12 个四分音符全被写成附点八分，MusicXML 补出 12 个 16 分休止。
    // 修法不改全局 gate：只对这批被误丢的音，另按本声部口径估一个 laneGate
    // 并单独还原。其余音符仍走原来的 gate，既有素材因此逐字节不变。
    std::vector<double> ratios, laneRatios;
    std::vector<char> laneOnlyNotes(data.notes.size(), 0);
    for (auto& kv : byTrack) {
        auto& idxs = kv.second;
        // 同刻多音必须有全序：只比 startTicks 时，等价元素的先后由标准库实现
        // 自行决定。libstdc++ 与 MSVC STL 在 poly p016（同一 tick 上低音与旋律
        // 同起）给出的次序不同，下面的 buildLaneLayout() 分道随之不同，门限
        // 还原便把同一份 MIDI 写成不同音长（CI 红、本机绿的根因，v1.251）。
        // 与第二遍排序同口径，末尾再按原始下标定序。
        std::sort(idxs.begin(), idxs.end(), [&](size_t a, size_t b) {
            if (data.notes[a].startTicks != data.notes[b].startTicks)
                return data.notes[a].startTicks < data.notes[b].startTicks;
            if (data.notes[a].pitch != data.notes[b].pitch)
                return data.notes[a].pitch < data.notes[b].pitch;
            return a < b;
        });
        std::vector<long> onsets;
        for (size_t i : idxs) {
            long s = data.notes[i].startTicks;
            if (onsets.empty() || onsets.back() != s) onsets.push_back(s);
        }
        for (size_t k = 0; k + 1 < onsets.size(); k++) {
            long ioi = onsets[k + 1] - onsets[k];
            if (ioi <= 0) continue;
            for (size_t i : idxs) {
                if (data.notes[i].startTicks != onsets[k]) continue;
                double r = (double)data.notes[i].durationTicks / ioi;
                if (r > 0.2 && r <= 1.0) ratios.push_back(r);
            }
        }
        std::map<long, long> wholeNext;
        for (size_t k = 0; k + 1 < onsets.size(); k++) wholeNext[onsets[k]] = onsets[k + 1];
        const LaneLayout lay = buildLaneLayout(data, idxs);
        for (size_t i : idxs) {
            const long s = data.notes[i].startTicks;
            const long ln = lay.laneNext[i];
            if (ln <= s) continue;
            auto it = wholeNext.find(s);
            const long wn = (it == wholeNext.end()) ? 0 : it->second;
            if (wn > s && wn < ln) {
                laneOnlyNotes[i] = 1;
                // 连奏音（r 接近 1）不携带门限信息，不能参与门限众数。
                double r = (double)data.notes[i].durationTicks / (ln - s);
                if (r > 0.2 && r < 0.98) laneRatios.push_back(r);
            }
        }
    }
    const double gate = estimateGate(ratios);
    const double laneGate = estimateGate(laneRatios);
    // 只有当本声部口径确实估出「更短、更真实」的门限时才启用这条支路。
    const bool laneEffective = laneGate < gate - 0.02;
    rep.gate = gate;
    rep.laneGate = laneEffective ? laneGate : 1.0;

    // ---- 第二遍：吸附音头与音尾 ----
    //
    // 音尾正好落在小节线上时不能乱吸：0x58 写在半小节中间会截出一个 2.25 拍
    // 的短小节，里面的音确实「填满到小节末」，吸附到 2 拍会让那 0.25 拍凭空
    // 消失（文本谱少拍，MusicXML 按小节末补齐，三端分叉）。只有存在变拍号时
    // 才会出现这种短小节，所以网格按需建，没有变拍号的素材完全走老路径。
    const bool hasMeterChange = !meterChangesOf(data).empty();
    BarGrid qgrid;
    bool qgridReady = false;
    auto barEndOf = [&](long tick) -> long {
        if (!hasMeterChange) return -1;
        if (!qgridReady) { qgrid = barGridOf(data); qgridReady = true; }
        if (qgrid.starts.empty()) return -1;
        return qgrid.barEnd(qgrid.barIndex(tick));
    };
    for (auto& kv : byTrack) {
        auto& idxs = kv.second;
        std::sort(idxs.begin(), idxs.end(), [&](size_t a, size_t b) {
            if (data.notes[a].startTicks != data.notes[b].startTicks)
                return data.notes[a].startTicks < data.notes[b].startTicks;
            if (data.notes[a].pitch != data.notes[b].pitch)
                return data.notes[a].pitch < data.notes[b].pitch;
            return a < b;
        });

        for (size_t i : idxs) {
            // 音头按拍吸附（见 snapOnsetTicks）：div 不被 24 整除时，
            // 对 tick 取模会让相位误差逐拍累积，把单旋律推成复调。
            long q = snapOnsetTicks(data.notes[i].startTicks, div);
            if (q != data.notes[i].startTicks) {
                data.notes[i].startTicks = q;
                rep.adjusted++;
            }
        }

        std::vector<long> onsets;
        for (size_t i : idxs) {
            long s = data.notes[i].startTicks;
            if (onsets.empty() || onsets.back() != s) onsets.push_back(s);
        }
        // 本声部（lane）内的下一个音头：复调轨里不能用整轨 onsets 当本音的
        // 收尾，否则左手按住的长音会被右手的音头截断（见 v1.55.0）。
        const LaneLayout lay = buildLaneLayout(data, idxs);

        // 该轨是否单声部：不同音头的音之间没有交叠，才敢用"到下一音头的间隔"当音值。
        // 钢琴这类复调轨一旦套用，左手长音会被右手音头截断。
        bool monophonic = true;
        {
            std::vector<long> ends(onsets.size(), 0);
            for (size_t i : idxs) {
                for (size_t k = 0; k < onsets.size(); k++) {
                    if (data.notes[i].startTicks != onsets[k]) continue;
                    long e = data.notes[i].startTicks + data.notes[i].durationTicks;
                    if (e > ends[k]) ends[k] = e;
                    break;
                }
            }
            for (size_t k = 0; k + 1 < onsets.size(); k++)
                if (ends[k] > onsets[k + 1] + grid / 2) { monophonic = false; break; }
        }

        for (size_t k = 0; k < onsets.size(); k++) {
            long s = onsets[k];
            long ioi = (k + 1 < onsets.size()) ? onsets[k + 1] - s : 0;

            for (size_t i : idxs) {
                if (data.notes[i].startTicks != s) continue;
                long oldDur = data.notes[i].durationTicks;
                // 门限还原只对「断奏音」成立：门限因子来自 dur/ioi 的众数，
                // 描述的是音符提前收尾、留出气口的那种演奏习惯。
                // 长音（附点二分及以上）是按住不放的，note-off 就是真实收尾，
                // 再按 1/0.86 放大只会让它虚增 16%（4 拍 → 4.65 拍）。
                // 单声部轨还能靠「响到下一音头」兜回来，柱式和弦的钢琴轨
                // （复调，monophonic=false）没有这层兜底，虚增会真的落进谱面：
                // 一个 4 拍的和弦被写成 4 拍 + 0.75 拍延音，整段小节线错位。
                const bool heldNote = oldDur >= 3L * div;
                const long laneIoi = (lay.laneNext[i] > s) ? lay.laneNext[i] - s : 0;
                double est;
                if (heldNote) {
                    est = (double)oldDur;
                } else if (laneEffective && laneOnlyNotes[i]) {
                    // 本声部口径还原必须有「本声部下一个音头」作参照：末音
                    // 没有参照，除一次 gate 会把 480 tick 虚增成 720、谱面
                    // 凭空多一小节；连奏音与长于间隔的复调音同理都不还原。
                    const bool eligible = laneIoi > 0 && oldDur < laneIoi &&
                                         oldDur >= 0.45 * laneIoi;
                    est = eligible ? (double)oldDur / laneGate : (double)oldDur;
                } else {
                    est = (double)oldDur / gate;   // 旧行为，逐字节保留
                }

                long dur;
                if (monophonic && ioi > 0 && est >= 0.9 * ioi) {
                    // 连奏：音符一直响到下一个音头
                    dur = ioi;
                } else {
                    dur = (long)std::llround(snapBeats(est / div) * div);
                }
                if (monophonic && ioi > 0 && dur > ioi) dur = ioi;

                // 门限衰减留下的空档要并进前一个音。
                // 真实演奏的 note-off 普遍早于下一个音头（DAW 门限 85% 是常见
                // 默认值），谱面上不足半拍的空档写不出休止符、一律省略，于是
                // 那段时间必须由音符本身占掉：400/480 的四分音符旋律，一小节
                // 4 拍会被记成「附点八分 + 看不见的十六分休止」，文本谱只剩 3
                // 拍，而 MusicXML 另走一条路补出真的 16 分休止——三端就此分叉。
                // v1.55.0：空档按「本声部下一个音头」算（laneNext），不再被整轨
                // `monophonic` 判定一刀切。补到的是同声部的下一个音头，绝不会截断别的
                // 声部的长音；连奏判定与 dur > ioi 的截短仍走整轨口径，保持既有
                // 复调素材的排版不变。
                //
                // 再加一道相对门槛（空档不到音长三分之一，即门限 >= 3/4）：
                // 一半音长就收尾的那种是刻意的断奏 / 打击乐击打，120 tick 的
                // 鼓点占 240 tick 的格，拉成八分会把十六分音符写丢。
                const long nextInLane = lay.laneNext[i];
                const long gap = (nextInLane > s) ? nextInLane - s - oldDur : 0;
                if (gap > 0 && gap < restGateTicks(div) && gap * 3 <= oldDur &&
                    nextInLane - s > dur)
                    dur = nextInLane - s;

                long snapped = (long)std::llround(snapBeats((double)dur / div) * div);
                // 填满截短小节的音：音尾压在小节线上、且时值能被可记谱档位
                // 精确拼出（2.25 拍 = 二分 + 十六分），就是真实音长，
                // 吸附只会把它削成 2 拍。其余情况照旧吸附。
                const long be = barEndOf(s);
                const bool barAligned =
                    be > 0 && s + dur == be && canNotateExactly(dur, div);
                if (snapped > 0 && !barAligned) dur = snapped;
                if (dur < 1) dur = 1;

                if (dur != oldDur) {
                    data.notes[i].durationTicks = dur;
                    rep.adjusted++;
                }
            }
        }
    }

    // ---- 小节线归位：空档不许跨过小节线 ----
    // 人只会晚到：上一颗音收在小节线上、下一小节的第一颗音又晚了一点点时，
    // 这段空档是量化相位的错觉。上面的 gate 空档合并会把前一颗音拉过去补洞，
    // 音尾于是越过小节线——前一小节凭空多出 1/12 拍、后一小节少同样多，
    // --verify 只能报「印出 3.583 拍 / 拍号应 3.5 拍」。
    //
    // 归位放在**量化之后**：小节网格要按量化后的音长算，才与输出层
    // barGridOf() 看到的是同一张（弱起判定依赖音长，量化前算会差一格）。
    // 做法：把本小节起音的音头整体前移这段空档、本小节最后一颗音补回同样
    // 多，上一小节那颗被拉长的音缩回小节线。小节两端都落在小节线上。
    //
    // 判据只认「写不出休止符的空档」：空档本身是 1/8 / 1/4 / 3/8 拍时，谱面
    // 用 `0%%` `0=` 这类休止符就能如实写出来，那是**真休止**（弱起之后的
    // 空拍、乐句呼吸），一律不许动。写不出来的空档（1/12、1/16 拍这种）反
    // 正印不出来，只能归位，否则那几 tick 既没音符也没休止符。
    {
        const BarGrid aGrid = barGridOf(data);
        auto writableRest = [&](long ticks) {
            // 文本/HTML 的休止符字形：1/8、1/4、3/8、1/2 拍（更长的过不了
            // restGate 那道门，不在这里列）。
            return ticks == div / 8 || ticks == div / 4 || ticks == (div * 3) / 8;
        };
        std::map<int, std::vector<size_t>> byTrack2;
        for (size_t i = 0; i < data.notes.size(); i++)
            byTrack2[data.notes[i].track].push_back(i);
        for (auto& tkv : byTrack2) {
            auto& idxs = tkv.second;
            std::map<long, std::vector<size_t>> barNotes;
            for (size_t i : idxs)
                barNotes[aGrid.barIndex(data.notes[i].startTicks)].push_back(i);
            for (auto& bkv : barNotes) {
                auto& group = bkv.second;
                if (group.empty() || bkv.first == 0) continue;  // 首小节没有上一小节线
                const long barStart = aGrid.barStart(bkv.first);
                const long barEnd = aGrid.barEnd(bkv.first);
                long minStart = -1;
                long maxEnd = 0;
                for (size_t i : group) {
                    const long s = data.notes[i].startTicks;
                    if (minStart < 0 || s < minStart) minStart = s;
                    maxEnd = std::max(maxEnd, s + data.notes[i].durationTicks);
                }
                const long hole = minStart - barStart;
                if (hole <= 0 || hole >= restGateTicks(div)) continue;
                if (writableRest(hole)) continue;
                // 上一小节必须是「满的」：最后一颗音正好收在小节线上（没被
                // 拉过去补洞），或者已经被拉到了本小节第一颗音的音头上。
                // 上一小节自己就提前收尾时，这段空白是小节开头的真休止。
                long prevEnd = -1;
                for (size_t i : idxs) {
                    const long s = data.notes[i].startTicks;
                    if (s >= barStart) continue;
                    prevEnd = std::max(prevEnd,
                                       s + data.notes[i].durationTicks);
                }
                if (prevEnd != barStart && prevEnd != minStart) continue;

                // 被拉过小节线的那颗缩回小节线：本小节前移多少，它就短多少。
                for (size_t i : idxs) {
                    const long s = data.notes[i].startTicks;
                    if (s >= barStart) continue;
                    if (s + data.notes[i].durationTicks <= barStart) continue;
                    data.notes[i].durationTicks = barStart - s;
                }
                for (size_t i : group) data.notes[i].startTicks -= hole;
                // 本小节最后一颗音补回同样多，小节总长才不变；不许补过小节线。
                for (size_t i : group) {
                    if (data.notes[i].startTicks + data.notes[i].durationTicks != maxEnd - hole)
                        continue;
                    const long room = barEnd - data.notes[i].startTicks;
                    if (room > 0 && data.notes[i].durationTicks + hole <= room)
                        data.notes[i].durationTicks += hole;
                    break;
                }
                rep.adjusted += (int)group.size() + 1;
            }
        }
    }

    // ---- 小节尾的碎屑音头归位（v1.243.0） ----
    // 上一段处理「下一小节晚到」，这一段是它的镜像：**本小节末尾早到**。
    // 一颗音头落在小节线前不足 1/8 拍的位置，而且它自己要跨过小节线续写，
    // 那几 tick 既没有音符字形（时值表里没有 1/24 拍这一档，只能按最近的
    // `%%` 记、凭空多印 1/8 拍），也写不出休止符——这一小节必然印多。
    // 随机小曲守卫的 seed 121 第 38 份（div=192、4/8 小节）就是这样：
    // 48 + 72 + 72 + 192 已经正好 384 tick，末尾那颗 8 tick 的碎屑再印成
    // `%%` 就变成 2.125 拍（v1.241 登记成已知边界的那一处）。
    //
    // 做法：把这颗音头后移到小节线上（等于让它成为下一小节的第一列），音尾
    // 不动、时值相应缩短；上一颗收在同一个 tick 上的音补满到小节线，于是本
    // 小节正好满拍，碎屑不再被写成字形。音尾不变 = 听见的长度不变。
    {
        const BarGrid cGrid = barGridOf(data);
        // 只有**写不出来**的碎屑才动：能写成休止符（1/8、1/4、3/8 拍）或者
        // 本身就是一个可记谱档位的，谱面如实记出来即可，不需要归位。
        auto writableSliver = [&](long ticks) {
            return ticks <= 0 ||
                   ticks == div / 8 || ticks == div / 4 || ticks == (div * 3) / 8 ||
                   canNotateExactly(ticks, div);
        };
        std::map<int, std::vector<size_t>> byTrack3;
        for (size_t i = 0; i < data.notes.size(); i++)
            byTrack3[data.notes[i].track].push_back(i);
        for (auto& tkv : byTrack3) {
            const auto& idxs = tkv.second;
            // 同一起音的音符（和弦 / 同轨叠音）必须一起挪，否则挪走一颗之后
            // 另一颗在同一位置仍然跨线，判据会因为它不再是「碎屑」而放过。
            std::map<long, std::vector<size_t>> byStart;
            for (size_t j : idxs) byStart[data.notes[j].startTicks].push_back(j);
            for (auto& skv : byStart) {
                const long s = skv.first;
                auto& same = skv.second;
                const long bar = cGrid.barIndex(s);
                const long barStart = cGrid.barStart(bar);
                const long barEnd = cGrid.barEnd(bar);
                const long sliver = barEnd - s;
                if (sliver <= 0 || s <= barStart) continue;         // 不在本小节内部
                if (sliver >= restGateTicks(div)) continue;         // 空档够大，另有判据
                if (writableSliver(sliver)) continue;
                if (cGrid.barIndex(barEnd) <= bar) continue;        // 小节线之外没有下一小节
                bool crosses = false;
                long endTick = 0;
                for (size_t j : same) {
                    const long e = data.notes[j].startTicks + data.notes[j].durationTicks;
                    if (e > barEnd) crosses = true;
                    endTick = std::max(endTick, e);
                }
                if (!crosses) continue;
                // 挪过去之后不许紧贴着下一个音头：那正是 v1.239.0 立下的
                // 「倚音」判据（前导音极短且紧贴主音头部）。真的紧贴时说明
                // 这颗音本来就是下一个音的装饰前缀，挪到小节线后会被读成
                // `(1)b6,` 这种倚音——v1.243 实测踩到过：cross_bar_grace
                // 那份谱面本来印 `1%%` + `-%%` 续写，挪完变成了倚音。
                // 这一支不挪，退回原来的记法（那一小节仍按近似记谱如实报）。
                long nextOn = -1;
                for (size_t j : idxs) {
                    const long t = data.notes[j].startTicks;
                    if (t <= s) continue;
                    if (nextOn < 0 || t < nextOn) nextOn = t;
                }
                if (nextOn >= 0 && nextOn - endTick < div / 8) continue;
                // 上一颗音必须正好收在这个 tick 上：它补满到小节线后，本小节
                // 从头到尾不留洞。收得更早说明小节末尾本来就空着（真休止），
                // 那段空白由上面的归位遍按休止符口径处理，不归这里管。
                std::vector<size_t> prevs;
                for (size_t j : idxs) {
                    const NoteEvent& p = data.notes[j];
                    if (p.startTicks >= s || p.startTicks < barStart) continue;
                    if (p.startTicks + p.durationTicks == s) prevs.push_back(j);
                }
                if (prevs.empty()) continue;
                for (size_t j : prevs) data.notes[j].durationTicks += sliver;
                for (size_t j : same) {
                    data.notes[j].startTicks = barEnd;
                    data.notes[j].durationTicks -= sliver;   // 音尾不动
                }
                rep.adjusted += (int)(prevs.size() + same.size());
            }
        }
    }

    // 音头被吸附后顺序可能变化，重新排一次
    std::stable_sort(data.notes.begin(), data.notes.end(),
                     [](const NoteEvent& a, const NoteEvent& b) {
                         if (a.startTicks != b.startTicks) return a.startTicks < b.startTicks;
                         return a.pitch < b.pitch;
                     });
    return rep;
}

// CC11 / note velocity 的取值 -> 六档简谱力度记号。
// ExpressionMap 与三个输出层共用这一张表，避免 HTML 写一套、文本写一套。
static std::string dynamicLevel(int val) {
    if (val < 0) return "";
    if (val < 20) return "pp";
    if (val < 40) return "p";
    if (val < 60) return "mp";
    if (val < 80) return "mf";
    if (val < 100) return "f";
    return "ff";
}

// 检测三连音: 返回每个音符是否属于三连音组
//
// 旧实现只判断"连续三个时值相近的音符"，于是任何八分音符连奏都会被误判，
// 整份谱子被 3( ... ) 包住。三连音的时值必然属于 1/3 拍体系，而这个区间
// 又和二分数值明显不同，据此判断才可靠。
//
// 表里必须同时有 1/3 与 2/3：八分三连音每个占 1/3 拍，四分三连音每个占
// 2/3 拍。漏掉 2/3 的后果不是"少标一个 3("，而是那组音被当成附点八分
// （0.75 拍）写出去，一小节四拍的三连音变成 2.25 拍，整份谱每过一组就
// 多出 0.25 拍——`--verify` 只能报「印出 4.25 拍 / 拍号应 4 拍」。
std::vector<bool> detectTriplets(const std::vector<NoteEvent>& notes, int division,
                                 const BarGrid* grid) {
    std::vector<bool> isTriplet(notes.size(), false);
    if (division <= 0 || notes.size() < 3) return isTriplet;

    static const double TERNARY[] = {1.0 / 3, 2.0 / 3, 1.0 / 6, 1.0 / 12};
    static const double BINARY[]  = {3.0 / 2, 1.0, 3.0 / 4, 1.0 / 2, 3.0 / 8, 1.0 / 4, 1.0 / 8};

    auto relErr = [](double v, const double* arr, int n) {
        double best = 1e9;
        for (int i = 0; i < n; i++)
            best = std::min(best, std::abs(v - arr[i]) / arr[i]);
        return best;
    };

    long tol = std::max<long>(2, division / 40);
    for (size_t i = 0; i + 2 < notes.size(); i++) {
        double d1 = (double)notes[i].durationTicks / division;
        double d2 = (double)notes[i + 1].durationTicks / division;
        double d3 = (double)notes[i + 2].durationTicks / division;
        if (d1 <= 0) continue;

        // 三音等长
        if (std::abs(d1 - d2) / d1 > 0.12) continue;
        if (std::abs(d2 - d3) / d2 > 0.12) continue;
        // 时值必须贴近 1/3 体系，且不能同时贴近二分数值
        if (relErr(d1, TERNARY,
                   (int)(sizeof(TERNARY) / sizeof(TERNARY[0]))) > 0.12) continue;
        if (relErr(d1, BINARY, (int)(sizeof(BINARY) / sizeof(BINARY[0]))) < 0.10)
            continue;
        // 三个音首尾相接，无间隙
        if (std::abs((notes[i + 1].startTicks - notes[i].startTicks)
                     - notes[i].durationTicks) > tol) continue;
        if (std::abs((notes[i + 2].startTicks - notes[i + 1].startTicks)
                     - notes[i + 1].durationTicks) > tol) continue;

        // 一组三连音必须落在同一小节内（v1.240.0）。
        // `3(...)` 的记账方式是「组内每个音头 = 1/3 拍」，只有三颗都在同一小节
        // 里，一组的印出拍数才恰好等于它的真实 tick 数。组一旦被小节线切开，
        // 前半截按 1/3 拍印、可它在本小节里只剩一部分 tick，本小节凭空多拍、
        // 下一小节少同样的量，`--verify` 报「印出 5.083 拍 / 拍号应 5 拍」。
        // 这种组本来也不是三连音：量化把音尾拉到下一音头之后，前后三颗「等长
        // 且相接」的普通音就会凑出 1/3 拍的样子，跨不跨线只是巧合。判据与
        // #46 同族——记谱表达与守恒判据打架时以小节线为准，别在字形层补括号。
        // 拒绝这一组之后，越线那颗音会走普通长音的「先写满本小节再用延长线
        // 续上」路径，按真实 tick 记账。
        if (grid) {
            const long gStart = notes[i].startTicks;
            const long gEnd = notes[i + 2].startTicks + notes[i + 2].durationTicks;
            if (grid->barIndex(gStart) != grid->barIndex(gEnd - 1)) continue;
        }

        isTriplet[i] = isTriplet[i + 1] = isTriplet[i + 2] = true;
        i += 2;
    }
    return isTriplet;
}

// 见头文件注释：声部主导通道是力度 / 楔形记号的唯一取用口径。
int dominantChannel(const std::vector<NoteEvent>& notes) {
    std::map<int, int> counts;
    for (const auto& n : notes) counts[n.channel]++;
    int best = -1, bestCount = 0;
    for (const auto& n : notes) {
        const int c = counts[n.channel];
        if (c > bestCount) { bestCount = c; best = n.channel; }
    }
    return best;
}

// 同轨复调拆分。见头文件注释：同拍同值算和弦，其余重叠音分到不同声部。
std::vector<int> splitVoices(std::vector<NoteEvent>& notes, int maxVoices,
                             const std::function<bool(const NoteEvent&)>& skip) {
    std::vector<int> voice(notes.size(), 0);
    if (notes.empty()) return voice;
    if (maxVoices < 1) maxVoices = 1;

    // 每个声部的「上一个音」状态：用它判断同拍和弦与是否已经空出来。
    struct Lane { long start = -1; long end = -1; };
    std::vector<Lane> lanes;

    std::vector<size_t> order(notes.size());
    for (size_t i = 0; i < notes.size(); i++) order[i] = i;
    // 先按音头排，同拍时高音在前 —— 声部号越小越靠上，谱面读起来才顺。
    std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) {
        if (notes[a].startTicks != notes[b].startTicks)
            return notes[a].startTicks < notes[b].startTicks;
        return notes[a].pitch > notes[b].pitch;
    });

    for (size_t idx : order) {
        // 倚音不占独立声部：它只是主音前面的装饰，留在声部 0 里由输出层跳过。
        if (skip && skip(notes[idx])) { voice[idx] = 0; continue; }

        const long start = notes[idx].startTicks;
        const long dur = std::max<long>(notes[idx].durationTicks, 1);
        const long end = start + dur;
        int chosen = -1;

        // 1. 同拍同值：这是一个真和弦，几个音共用一格，写成 <chord/> 才对。
        for (size_t v = 0; v < lanes.size(); v++) {
            if (lanes[v].start == start && lanes[v].end - lanes[v].start == dur) {
                chosen = (int)v;
                break;
            }
        }
        // 2. 上一个音已经收尾的声部可以直接接上。
        if (chosen < 0) {
            for (size_t v = 0; v < lanes.size(); v++) {
                if (lanes[v].end <= start) { chosen = (int)v; break; }
            }
        }
        // 3. 都占着：开新声部；到上限就并进最早结束的那个。
        if (chosen < 0) {
            if ((int)lanes.size() < maxVoices) {
                lanes.push_back(Lane());
                chosen = (int)lanes.size() - 1;
            } else {
                size_t best = 0;
                for (size_t v = 1; v < lanes.size(); v++)
                    if (lanes[v].end < lanes[best].end) best = v;
                chosen = (int)best;
            }
        }

        voice[idx] = chosen;
        lanes[chosen].start = start;
        lanes[chosen].end = std::max(lanes[chosen].end, end);
    }

    // 合并进同一声部的溢出音可能和里面的音重叠。同声部一旦重叠，输出层就会
    // 把长音当和弦写、把小节撑爆，所以这里统一收口：
    //   1. 同拍不同值 -> 全部取最小值，变成时值一致的（真）和弦
    //   2. 还和后面的音头重叠 -> 截短到下一个音头
    // 同拍同值的正常和弦不受影响（这一步对它们是无操作）。
    std::map<int, std::vector<size_t>> byVoice;
    for (size_t i = 0; i < notes.size(); i++) byVoice[voice[i]].push_back(i);
    for (auto& kv : byVoice) {
        auto& v = kv.second;
        std::stable_sort(v.begin(), v.end(), [&](size_t a, size_t b) {
            return notes[a].startTicks < notes[b].startTicks;
        });
        // 1. 同拍对齐时值
        for (size_t k = 0; k < v.size();) {
            size_t j = k;
            long minDur = LONG_MAX;
            while (j < v.size() && notes[v[j]].startTicks == notes[v[k]].startTicks) {
                if (!(skip && skip(notes[v[j]])))
                    minDur = std::min(minDur, std::max<long>(notes[v[j]].durationTicks, 1));
                j++;
            }
            if (minDur != LONG_MAX) {
                for (size_t m = k; m < j; m++)
                    if (!(skip && skip(notes[v[m]])) && notes[v[m]].durationTicks > minDur)
                        notes[v[m]].durationTicks = minDur;
            }
            k = j;
        }
        // 2. 截短到下一个（更晚的）音头
        for (size_t k = 0; k < v.size(); k++) {
            const size_t i = v[k];
            if (skip && skip(notes[i])) continue;   // 倚音保持原样
            long nextStart = LONG_MAX;
            for (size_t j = k + 1; j < v.size(); j++) {
                if (notes[v[j]].startTicks > notes[i].startTicks) {
                    nextStart = notes[v[j]].startTicks;
                    break;
                }
            }
            if (nextStart == LONG_MAX) continue;
            const long end = notes[i].startTicks + notes[i].durationTicks;
            if (end > nextStart)
                notes[i].durationTicks = std::max<long>(1, nextStart - notes[i].startTicks);
        }
    }
    return voice;
}

// 实质性的拍号变化：排序、去掉多轨重复声明、去掉与当前生效拍号相同的事件。
// format 1 的 conductor 轨和乐器轨经常各自写一遍 4/4，那不是变拍号。
std::vector<TimeSigPoint> meterChangesOf(const MidiData& data) {
    if (data.timeSigChanges.empty()) return {};
    std::vector<TimeSigPoint> v = data.timeSigChanges;
    // 同 tick 后写覆盖：与 midifile.cpp 的 normalizeMeterMap 同口径，必须稳定排序。
    std::stable_sort(v.begin(), v.end(),
              [](const TimeSigPoint& a, const TimeSigPoint& b) { return a.tick < b.tick; });
    std::vector<TimeSigPoint> uniq;
    uniq.reserve(v.size());
    for (const auto& p : v) {
        if (!uniq.empty() && uniq.back().tick == p.tick) uniq.back() = p;
        else uniq.push_back(p);
    }
    TimeSignature cur = data.timeSig.valid ? data.timeSig : uniq.front().sig;
    std::vector<TimeSigPoint> out;
    // 拍号应当落在小节线上，可导出器常常写早 / 写晚几个 tick（3839 写、
    // 3840 才是小节线）。旧实现照单全收，于是第 2 小节被截成 1919 tick 的
    // 半小节：后面每一小节都从 3839 起算，音符跨在那 1 tick 上被量化器拆成
    // 「整段 + 40 tick 残片」，谱面打出 `-%%` 这种一个三十二分的尾巴，
    // `--verify` 只能报「印出 1.125 拍 / 拍号应 1.25 拍」。
    //
    // 判据：离最近的小节线不超过 1/8 拍就吸附过去。真的写在半小节中间的
    // （作者的意图就是从这里换拍）仍按原来「从事件 tick 截断」处理——
    // 那种情况下截断是对的，barGridOf 会把它标成 implicit 短小节。
    long curBarStart = 0;
    auto lenOf = [&](const TimeSignature& s) -> long {
        long l = (long)std::llround(s.barLengthTicks(data.division));
        return l > 0 ? l : (long)data.division * 4;
    };
    long curLen = lenOf(cur);
    for (const auto& p : uniq) {
        if (p.tick <= 0) {   // tick 0 是曲首拍号
            cur = p.sig;
            curLen = lenOf(cur);
            continue;
        }
        if (p.sig.toString() == cur.toString()) continue;
        long tick = p.tick;
        if (curLen > 0) {
            const long tol = std::max<long>(1, data.division / 8);
            const long k = (long)std::llround((double)(tick - curBarStart) / (double)curLen);
            const long candidate = curBarStart + k * curLen;
            if (candidate >= 0 && std::labs(tick - candidate) <= tol) tick = candidate;
        }
        TimeSigPoint np = p;
        np.tick = tick;
        out.push_back(np);
        // 下一段网格的锚点：吸附过就是那条小节线，没吸附就是截短小节的起点。
        curBarStart = tick;
        cur = p.sig;
        curLen = lenOf(cur);
    }
    return out;
}

// 拍号变化摘要。无变化时就是曲首拍号，调用方可以直接替换原来的 toString()。
std::string meterSummary(const MidiData& data) {
    TimeSignature first = data.timeSig.valid ? data.timeSig : TimeSignature{4, 2, true};
    std::ostringstream os;
    os << first.toString();
    const BarGrid grid = barGridOf(data);
    const long spanEnd = notatedSpanEnd(data, grid);
    std::vector<TimeSigPoint> changes;
    for (const auto& c : meterChangesOf(data))
        if (c.tick < spanEnd) changes.push_back(c);   // 末小节之后没有谱行承载（v1.283.0）
    if (changes.empty()) return os.str();

    for (size_t i = 0; i < changes.size() && i < 4; i++) {
        long bar = grid.barIndex(changes[i].tick);
        os << " → " << changes[i].sig.toString()
           << "(第" << grid.measureNumber(bar) << "小节)";
    }
    if (changes.size() > 4) os << " → …";
    return os.str();
}

// ---- 弱起小节 ----
//
// 判定见 notation.hpp 的注释：只用「从 tick 0 起唱」+「末音收在小节线上」两条
// 硬证据。两条都成立时，弱起长度只有一种解释，才敢改网格。
BarGrid barGridOf(const MidiData& data) {
    BarGrid g;
    TimeSignature first = data.timeSig.valid ? data.timeSig : TimeSignature{4, 2, true};
    auto lenOf = [&](const TimeSignature& s) -> long {
        long l = (long)std::llround(s.barLengthTicks(data.division));
        if (l <= 0) l = (long)data.division * 4;
        return l > 0 ? l : 1920;
    };
    long bl = lenOf(first);
    g.barLen = bl;
    g.beatsPerBar = first.numerator > 0 ? first.numerator : 4;
    g.tailBarLen = bl;
    g.pickup = effectivePickupTicks(data);
    // 弱起不可能有小节那么长；越界的值一律按「没有弱起」处理，
    // 否则后面 barIndex/barStart 会算出负的小节
    if (g.pickup < 0 || g.pickup >= g.barLen) g.pickup = 0;

    const auto changes = meterChangesOf(data);

    // 边界表要铺到最后一个音之后再多一节，延长段才不会跨出表尾。
    // v1.89：与解析层共用同一个时间轴上限。只按 songEnd 铺表时，极小的
    // curLen 能把 horizon 里每一节压到 8 tick，撞上 20000 的硬保险就产出
    // 几十 MB 空谱；钳到 cap 之后两端口径一致，正常文件 songEnd 远小于 cap。
    long songEnd = 0;
    for (const auto& n : data.notes)
        songEnd = std::max(songEnd, n.startTicks + std::max<long>(n.durationTicks, 1));
    const long horizon = std::min(songEnd + bl, timelineCapTicks(data.division));

    long cur = 0;
    size_t ci = 0;
    TimeSignature sig = first;
    long curLen = bl;
    if (g.pickup > 0) {
        g.starts.push_back(0);          // bar 0 = 弱起那一小截
        g.sigs.push_back(first);
        cur = g.pickup;
    }
    // 上限防止坏文件里「极小 barLen + 巨大 tick」把内存吃光
    while (cur <= horizon && g.starts.size() < 20000) {
        while (ci < changes.size() && changes[ci].tick <= cur) {
            sig = changes[ci].sig;
            curLen = lenOf(sig);
            ci++;
        }
        g.starts.push_back(cur);
        g.sigs.push_back(sig);
        g.tailBarLen = curLen;
        long nxt = cur + curLen;
        // 0x58 应该落在小节线上，但导出器写歪的很常见：此时在当前小节中间
        // 截断，让新拍号从事件 tick 起生效，比把它推迟一整节更接近作者意图。
        if (ci < changes.size() && changes[ci].tick > cur && changes[ci].tick < nxt)
            nxt = changes[ci].tick;
        cur = nxt;
    }
    if (g.starts.empty()) { g.starts.push_back(0); g.sigs.push_back(first); }
    return g;
}

// 谱面真正画到的最后位置：最后一个音所在小节的右端。落在 >= 这个 tick 的
// 记号在文本谱 / HTML / MusicXML 里都没有承载它的栏位——三端只画到最后一个
// 音所在的小节。摘要与诊断却过去按整份 MIDI 的网格算小节号：一份只有第 1
// 小节 4 个音、末尾 tempo/key/meter/marker/CC 全在 tick 1920（第 2 小节线）
// 的文件，页眉会写「♩=120 → 90(第2小节)」「1=C → 1=G(第2小节)」「段落 2」
// 并计进「拍号变化 1 处 / 转调 1 处」，而谱面一个记号都没有（v1.283.0）。
// 没有音符时没有「末小节」可裁，返回 LONG_MAX 保持原口径。
long notatedSpanEnd(const MidiData& data, const BarGrid& grid) {
    long maxEnd = 0;
    for (const auto& n : data.notes)
        maxEnd = std::max(maxEnd, n.startTicks + std::max<long>(n.durationTicks, 1));
    if (maxEnd <= 0) return LONG_MAX;
    return grid.barEnd(grid.barIndex(maxEnd - 1));
}

long effectivePickupTicks(const MidiData& data) {
    if (data.pickupTicks >= 0) return data.pickupTicks;   // 手动指定
    return detectPickupTicks(data);
}

long detectPickupTicks(const MidiData& data) {
    if (data.division <= 0 || data.notes.empty()) return 0;
    // 拍号会变的曲子里，「末音 mod 小节长 = 弱起长度」这个公式根本不成立：
    // 总长是各段小节长之和，不再是某个常量的整数倍。探针里 4/4→3/4→6/8
    // 就被算成「弱起 4 拍」，网格又整体平移一次，错得比不改还离谱。
    // 宁可不判（用户还能 --pickup 手动指定），也不能拿来路不明的弱起。
    if (!meterChangesOf(data).empty()) return 0;
    double barLenD = data.timeSig.barLengthTicks(data.division);
    if (!(barLenD > 0)) return 0;
    long barLen = (long)std::llround(barLenD);
    int beats = data.timeSig.numerator > 0 ? data.timeSig.numerator : 4;
    if (beats < 2 || barLen <= 0) return 0;
    long beatLen = barLen / beats;
    if (beatLen <= 0) return 0;

    long firstOnset = -1;
    long lastEnd = 0;
    for (const auto& n : data.notes) {
        if (firstOnset < 0 || n.startTicks < firstOnset) firstOnset = n.startTicks;
        lastEnd = std::max(lastEnd, n.startTicks + std::max<long>(n.durationTicks, 1));
    }
    // 条件 1：曲子必须从开头直接起唱。开头若干小节空白是前奏休止，不是弱起
    if (firstOnset < 0 || firstOnset > beatLen / 8) return 0;

    // 条件 2：末音收在小节线上。弱起的总长 = P + N*小节长，
    // 所以 lastEnd mod 小节长 就是弱起长度，就近吸附到整拍。
    long rem = lastEnd % barLen;
    long tol = beatLen / 4;        // 允许收尾差四分之一拍（门限衰减、气口）
    long bestP = 0;
    long bestErr = barLen;
    for (int k = 1; k < beats; k++) {
        long p = beatLen * k;
        long err = rem >= p ? rem - p : p - rem;
        if (err < bestErr) { bestErr = err; bestP = p; }
    }
    if (bestP <= 0 || bestErr > tol) return 0;

    // 条件 3：弱起之后的第一拍必须真有音起。弱起是「引向下一小节强拍的几个音」，
    // 下一小节的强拍如果没有音起（只是上一个音在延续），那说明根本没有弱起，
    // 只是最后一个音停在了小节中间——这正是误判最常发生的样子。
    bool onsetAtDownbeat = false;
    for (const auto& n : data.notes) {
        if (std::labs(n.startTicks - bestP) <= beatLen / 8) { onsetAtDownbeat = true; break; }
    }
    if (!onsetAtDownbeat) return 0;

    // 弱起之后至少要有一个完整小节，否则「弱起」和「整曲只有一小节」分不开
    if (lastEnd < bestP + barLen) return 0;
    return bestP;
}

// 弱起的小节数按「拍」来报：简谱读者想的是一共少了几拍，不是几百个 tick。
// 弱起说明与 --pickup 的报错文案共用，避免出现「弱起 1.0 拍」这种不一致写法。
//
// 显示口径（v1.195.0 收紧）：整数就写整数，否则写到谱面能表达的那一位。
// 一、整数容差只留浮点误差的量级（1e-6）。旧版是 0.05 拍，于是 `--pickup 3.96`
//     的页眉写「弱起 4 拍」——而 pickupArgError() 明令拒绝「弱起 4 拍」（弱起
//     必须短于小节）。同一份输出里页眉说 4 拍、报错文案说 4 拍非法，读者
//     无从判断该信哪句。3.96 与 4 的差是 0.04，正好被旧容差放过。
//     容差也不能取 0.005 这种「看着很小」的值：弱起长度是 tick 折回来的，
//     整拍时本来就精确相等，1 tick（0.0021 拍）会被 0.005 吞成「0 拍」、
//     1919 tick（3.9979 拍）会被吞成「4 拍」，两头都是同一类谎话。
// 二、小数位从两位起步。旧版固定一位，十六分弱起（0.25 拍）被写成「0.2 拍」，
//     与谱面印出的 `1'=`（十六分，0.25 拍）对不上；0.75 / 1.25 / 1.75 / 3.75
//     同理全被说错。以四分音符为分母的弱起两位小数就能写准。
// 三、宁可多写几位也不许抹成 0 或退化成整数。0.0021 拍写两位小数是「0.00」，
//     等于说「有弱起，长度是 0 拍」；3.9979 拍写两位小数又变成「4.00」，位数
//     变多却回到问题一。两种情况各加位重试。
// check_bar_beats.py 把页眉这个数当作首小节期望拍数，写错会连带把守护脚本
// 判歪，所以这里不只是文案。
static std::string formatBeatCount(double beats) {
    // 超大值不许送进 llround()（v1.214.0）：超出 long long 表示范围是未定义
    // 行为，实测 1e19 折回 0、9223372036854775807 折回 -9223372036854775808，
    // 报错文案于是印成「弱起 0 拍不小于整小节 4 拍」与「弱起 -9223372036854775808
    // 拍不小于整小节 4 拍」——同一句话里的两个数字互相打脸。
    // 阈值取 9.0e18（< LLONG_MAX 9.223e18，留一位余量）。这类值只有报错文案
    // 会碰到（合法弱起受 tick 与拍号分子限制，量级在几十以内），如实按定点
    // 整数打印即可：不追求好看，只求不自相矛盾。
    if (std::fabs(beats) >= 9.0e18) {
        std::ostringstream os;
        os.setf(std::ios::fixed);
        os.precision(0);
        os << beats;
        return os.str();
    }
    if (std::fabs(beats - std::round(beats)) < 1e-6)
        return std::to_string((long long)std::llround(beats));
    static const int precs[] = {2, 4, 6};
    for (int prec : precs) {
        std::ostringstream os;
        os.setf(std::ios::fixed);
        os.precision(prec);
        os << beats;
        std::string s = os.str();
        // 全 0（写成「0.00」）与退化成整数（写成「4.00」）都不算写准。
        const bool allZero = s.find_first_not_of("0.") == std::string::npos;
        const bool integral =
            s.size() > 3 && s.compare(s.size() - 3, 3, ".00") == 0;
        if (allZero || integral) continue;
        while (!s.empty() && s.back() == '0') s.pop_back();
        if (!s.empty() && s.back() == '.') s.pop_back();
        return s;
    }
    // 到不了：tick 至少 1，拍长最大也就几千，两位小数已能写非零值。
    // 上面已把超出 long long 的量提前打印掉了，这里的 llround() 一定安全。
    return std::to_string((long long)std::llround(beats));
}

std::string pickupLabel(const MidiData& data) {
    BarGrid grid = barGridOf(data);
    if (grid.pickup <= 0) return std::string();
    long beatLen = grid.barLen / std::max(1, grid.beatsPerBar);
    if (beatLen <= 0) return std::string();
    double beats = (double)grid.pickup / (double)beatLen;
    return "弱起 " + formatBeatCount(beats) + " 拍";
}

std::string pickupArgError(double beats, const TimeSignature& sig) {
    // 0 拍是 --no-pickup 的语义，不是「长度为零的弱起」；负数早已被参数
    // 解析拦下，这里仍然兜一次，免得以后有别的调用方绕过 parseBeats。
    if (!(beats > 0.0))
        return "弱起长度必须大于 0 拍（不要弱起请用 --no-pickup）";
    const int num = sig.numerator > 0 ? sig.numerator : 4;
    // 容差取 1e-9：3.9999999 拍在 4/4 里就是整整一小节，不能被浮点误差放过；
    // 而 3.9 拍仍然合法（简谱里确实有 3.9 拍的弱起）。
    if (beats >= (double)num - 1e-9) {
        std::ostringstream os;
        os << "弱起 " << formatBeatCount(beats) << " 拍不小于整小节 "
           << num << " 拍（弱起必须短于小节）";
        return os.str();
    }
    return std::string();
}

std::string applyPickupOption(MidiData& data, double beats, bool noPickup) {
    if (noPickup) {
        data.pickupTicks = 0;             // --no-pickup / 网页「无弱起」
        return std::string();
    }
    if (beats < 0) return std::string();  // 没指定：沿用自动判定
    // beats == 0 走下面的 pickupArgError 报错：CLI 的 --pickup 0 要明确
    // 引导用户改用 --no-pickup，绝不能在这里当成「关闭」静默放行。
    // 与 CLI 原实现逐字同源：先按拍数校验，再换算成 tick，最后兜一次取整
    // 顶满小节的情况（barGridOf 会把这种值钳成 0，不能让它静默发生）。
    // 校验全部通过后才写 data.pickupTicks：网页端拿到错误要退回自动判定，
    // 绝不能留下一个半设置的越界值（CLI 是直接 rc=1 退出，无须回滚）。
    const std::string pe = pickupArgError(beats, data.timeSig);
    if (!pe.empty()) return pe;
    double beatLen = data.division * 4.0 / (double)(1 << data.timeSig.denomPow);
    if (!(beatLen > 0)) beatLen = data.division;
    const long ticks = (long)std::llround(beats * beatLen);
    const long barLen = (long)std::llround(data.timeSig.barLengthTicks(data.division));
    if (barLen > 0 && ticks >= barLen)
        return "弱起拍数换算成 tick 后顶满整小节（弱起必须短于小节）";
    data.pickupTicks = ticks;
    return std::string();
}

// 输出一个音符记号：延长线拆成独立 token，读起来是 "1 - -" 而不是 "1--"
static void emitNoteToken(std::ostringstream& os, const std::string& head,
                          const std::string& dur, const std::string& art = "") {
    os << head;
    bool onlyDashes = !dur.empty() &&
                      dur.find_first_not_of('-') == std::string::npos;
    if (onlyDashes) {
        for (size_t i = 0; i < dur.size(); i++) os << " -";
    } else {
        os << dur;
    }
    // 演奏法记号紧跟数字，不插空格：文本谱里 `5·` 才看得出是这一个音断奏。
    os << art << " ";
}

// 时值记号的统一出口。durationSuffix() 取最近档，表外时值可能向上取整：
// 3.75 拍记成 4 拍（`---`）。只要多出来的那点还没越过小节线，就照最近档记
// （读起来干净，`1.4` 拍记 `1.` 也是这个道理）；一旦会把这一小节撑过拍号，
// 就拆成多段「宁短不长」的记法——`0 - -` 再补一条 `-_.`，总长正好 3.75 拍。
// 撑爆小节不是排版小事：它把后面每一小节的拍位整体推后，读者也没法判断
// 到底空了几拍（pedal_channels.mid 第 2 小节因此读成 4.25 拍）。
//
// exactRest 是休止符专用口径：间隙后面紧跟着一个音头，时间位置是定死的，
// 吸附（无论向上还是向下）都会让谱面拍数与真实时间错位——1.75 拍记成
// 0.(1.5 拍)、1.25 拍记成 0(1 拍)，4/4 的一小节只读出 3.5 拍。休止符
// 只有精确档才照记，表外档一律拆成多段「宁短不长」的记法。
//
// v1.158.0：休止符的兜底不再允许上取整。MIDI 里的音头落在 1780 tick 这种
// 位置是常事（人性化演奏、晚进声部），它前面的间隙 3.708 拍在时值表里没有
// 对应档——吸附到 4 拍就把这一小节印成 4.25 拍，后面每个音头都被推后一位。
// 现在一律按「贪心拆段 + 余量留成看不见的小洞」记，并把余量作为返回值交给
// 调用方补给同一小节的下一列（那一列补上后正好回到真实时间轴）。
// 返回值 = 本次比真实时值少印的 tick 数（0 = 没留洞）。
static long emitDurationTokens(std::ostringstream& os, const std::string& head,
                               long ticks, long startTick, long barEnd,
                               int division, const std::string& art = "",
                               bool exactRest = false, bool mayFillBar = false) {
    if (ticks <= 0) { emitNoteToken(os, head, "", art); return 0; }
    const long snapped = nearestNotatableTicks(ticks, division);
    // 最小可记时值单位（1/8 拍）。最近档比真实值长出的量不超过这个单位时，
    // 仍按最近档记干净的一列：`0.958 拍` 记成 `0` 比 `0_. -%%` 两列好读得多，
    // 误差也在记谱精度以内。超出这个幅度就必须拆段——1780 tick 记成 4 拍，
    // 一小节会明显超拍，后面每个音头都被推后一位（v1.158.0）。
    const long unit = std::max<long>(1, division / 8);
    const bool smallOver = snapped > ticks && (snapped - ticks) <= unit;

    // 时值表装不下的档位（1.25 / 1.75 / 2.5 / 3.5 / 4.5 拍）：吸附到最近档
    // 会让谱面凭空少 0.25~0.5 拍。5/16、7/16、9/8 拍号里「整小节一个音」
    // 就是这种时值，旧版记成 1 / 1.5 / 4 拍，`--verify` 直接报拍数不守恒。
    // 只要贪心拆段能整除（`1 -=` / `1. =` / `1 - _` / `1 - - _` / `1 - - - _`），
    // 就按段记；拆不干净的（400 tick 这类门限还原值）仍走下面的最近档，
    // `1_.` 那种刻意保留的干净写法不变。
    if (!exactRest && snapped != ticks) {
        const std::vector<long> parts = splitNotatableTicks(ticks, division);
        if (!parts.empty()) {
            long sum = 0;
            for (size_t i = 0; i < parts.size(); i++) {
                emitNoteToken(os, i == 0 ? head : "-",
                              durationSuffix(parts[i], division),
                              i == 0 ? art : "");
                sum += parts[i];
            }
            return ticks - sum;
        }
    }

    // 休止符：能拆几段就印几段，**只有延伸到小节末的那一段才许上取整**。
    // 中间列上取整等于把同一小节后面的音头整体推后，小节拍数超过拍号。
    //
    // 「允许填满小节」只对**上取整**成立（v1.277.0）。延伸小节末的休止若被
    // 吸附到更短的档位（2.5 拍 -> 半个音符 2 拍、3.5 -> 3），小节就凭空短
    // 半拍：5/8 的空小节读成 2 拍、XML 却是 1200 tick，--verify 的空档模型
    // 还按同一把尺子把这半拍记成「印不出来的空档」放过。下取整一律拆段，
    // 与音符那一支（splitNotatableTicks）同一口径。
    const bool fillsUp = mayFillBar && snapped >= ticks;
    if (exactRest && snapped != ticks && !smallOver && !fillsUp) {
        std::vector<long> parts;
        long left = ticks;
        while (left > 0) {
            long part = largestNotatableTicks(left, division);
            if (part <= 0) break;
            parts.push_back(part);
            left -= part;
        }
        if (!parts.empty()) {
            for (size_t i = 0; i < parts.size(); i++)
                emitNoteToken(os, i == 0 ? head : "-",
                              durationSuffix(parts[i], division),
                              i == 0 ? art : "");
            return left;      // 余量（不足 1/8 拍）留成看不见的小洞
        }
    }

    // 音符（以及延伸到小节末的休止符）沿用旧口径：只在「这一列就是本小节
    // 的最后一列」时才允许按最近档上取整把小节填满，中间列一律拆段。
    if (snapped <= ticks || smallOver ||
        (mayFillBar && startTick + snapped <= barEnd)) {
        emitNoteToken(os, head, durationSuffix(ticks, division), art);
        return snapped < ticks ? ticks - snapped : 0;
    }
    long left = ticks;
    bool first = true;
    while (left > 0) {
        long part = largestNotatableTicks(left, division);
        if (part <= 0) break;
        // 首段带音头与演奏记号，后续段用 "-" 续写（与跨小节续写同一套记号）
        emitNoteToken(os, first ? head : "-", durationSuffix(part, division),
                      first ? art : "");
        first = false;
        left -= part;
    }
    // 连最小档都放不下（不足 1/32 拍）：退回老写法，别把音头整个丢掉。
    if (first) { emitNoteToken(os, head, durationSuffix(ticks, division), art); return 0; }
    return left;
}

// ---- 记号切点（延长线 / 休止里换档） ----

// 力度换档、换和弦要「印在它生效的那一栏」，就得把延长线或整段休止按记号的
// tick 切开。但切开以后每一段都要各自折算成谱面时值，而**两段取整之和未必
// 等于整段**：切在记号的原 tick 上，前段可能只剩十几个 tick（`.047 拍`），
// 折算时被吸到最近的 1/32 拍（`0%%`），凭空多印 0.078 拍；后段再按「填满
// 小节」折算，这一小节就印成 4.125 拍，`--verify` 直接报「拍数不守恒」。
// 这是 v1.268.0 加切分时在突变趟（`dyn_step.mid` flip_bit 那一例，division
// 480、记号落在非网格 tick 上）撞出来的：产品自己判自己「缺陷」。
//
// 所以切点必须落在「两段各自都印得一个 tick 不差」的位置，判据是下面的
// `cutSidePrintsExactly()`。旧判据只认单档（`nearestNotatableTicks(p) == p`），
// 比发射器严一档，于是把「后段 2.5 拍」这种本来就能印成 `2 + 0.5` 两列的
// 切点整批拒掉（v1.277.0：5/8 空小节里 1.5 拍换档，文本谱的记号退回段头、
// ff 还被顶到下一小节行首）。
//
// 找不到合格切点就返回 0，由调用方退回「整段不切、记号印在这一段开头」——
// 位置误差不超过一段，但始终落在同一小节里（本函数只在小节内用），时值流
// 一个 tick 都不动，下游的空档模型也就不必跟着改。
//
// 切出来的这一段，`emitDurationTokens()` 会不会一个 tick 不差地印出来？
// 光看 `canNotateExactly()` 不够：休止符那一支带 `smallOver` 容差——最近档
// 比真实值长出不到 1/8 拍时，它宁可印一列干净的休止符而不拆段（多印那点
// 在记谱精度以内）。division=425 时 `1647 tick` 恰好落在容差里：判据说
// 「可拆成 3 + 0.75 + 0.125、拼回去分毫不差」，发射器却直接印 4 拍整，切点
// 旁边凭空多出 0.125 拍（v1.277.0 实测：第 2 小节印成 4.125 拍，产品自判
// 「拍数不守恒」）。所以容差档也算「印不准」，判据与发射器逐句对齐。
static bool cutSidePrintsExactly(long ticks, int division) {
    if (ticks <= 0 || division <= 0) return false;
    const long snapped = nearestNotatableTicks(ticks, division);
    const long unit = std::max<long>(1, division / 8);
    if (snapped > ticks && snapped - ticks <= unit) return false;
    return canNotateExactly(ticks, division);
}

long pickMarkCut(long t, long end, long markTick, int division) {
    if (division <= 0 || markTick <= t || markTick >= end) return 0;
    const long unit = std::max<long>(1, division / 8);
    const long k = (markTick - t) / unit;          // 向下取整的网格点
    const long cand[2] = {t + k * unit, t + (k + 1) * unit};
    long best = 0;
    long bestDist = -1;
    for (int i = 0; i < 2; i++) {
        const long T = cand[i];
        if (T <= t || T >= end) continue;
        const long dist = std::abs(T - markTick);
        if (bestDist >= 0 && dist >= bestDist) continue;  // 另一个更近且合格
        if (!cutSidePrintsExactly(T - t, division)) continue;
        if (!cutSidePrintsExactly(end - T, division)) continue;
        best = T;
        bestDist = dist;
    }
    return best;
}

// ---- 调性 map（中途转调） ----

std::vector<KeySigPoint> keyChangesOf(const MidiData& data) {
    std::vector<KeySigPoint> out;
    if (!data.applyKeyChanges || data.keySigChanges.size() < 2) return out;
    // 与「当前生效调号」比较而不是与曲首比较：C→D→C 的最后一次是转回原调，
    // 相对曲首没变，但谱面上必须再写一次 1=C。
    int cur = data.keySigChanges.front().sig.sharpsFlats;
    for (size_t i = 1; i < data.keySigChanges.size(); i++) {
        const auto& p = data.keySigChanges[i];
        if (p.sig.sharpsFlats == cur) continue;   // 重复声明，不是转调
        out.push_back(p);
        cur = p.sig.sharpsFlats;
    }
    return out;
}

KeyMap::KeyMap(const MidiData& data, const KeyEstimate& base) : base_(base) {
    const auto pts = keyChangesOf(data);
    if (pts.empty()) return;

    const BarGrid grid = barGridOf(data);
    const long spanEnd = notatedSpanEnd(data, grid);
    const int sf0 = data.keySigChanges.front().sig.sharpsFlats;
    const int doPc0 = notationDoPitchClass(base);
    // 转调点也该记住自己的升降号侧，否则中间转进 Gb 的那一段照样会被
    // 印成 F#。base 可能被 --key 手工平移过，所以先把「曲首偏移」算出来：
    // 文件里写的 sf 加上这个偏移，才是输出该用的绝对调号。
    const int sfShift = keyFifths(base) - normalizeFifths12(sf0);
    int curDo = doPc0;

    for (const auto& p : pts) {
        // 首调 do 只由调号的升降数决定，与大小调无关（a 小调与 C 大调同是
        // 1=C）。五度循环里每多一个升号，do 上移 7 个半音。所以转调幅度是
        // 一个「相对量」：用户 --key 手工指定曲首时，整条转调链跟着平移，
        // 而不是跳回 MIDI 文件写的绝对调号。
        int d = (7 * (p.sig.sharpsFlats - sf0)) % 12;
        if (d < 0) d += 12;
        const int doPc = (doPc0 + d) % 12;
        if (doPc == curDo) continue;   // 等音/绕回原调，唱名没变

        KeyEstimate k;
        k.tonicPitchClass = base.isMajor ? doPc : (doPc - 3 + 12) % 12;
        k.isMajor = base.isMajor;      // mode 继承曲首，见头文件说明
        k.fifthsHint = normalizeFifths12(p.sig.sharpsFlats + sfShift);
        // 吸附到小节起点：简谱的转调标记落在小节线上，不允许一小节里
        // 前半用旧唱名、后半用新唱名。
        const long tick = grid.barStart(grid.barIndex(p.tick));
        if (tick >= spanEnd) continue;   // 末小节之后的转调没有谱行承载（v1.283.0）
        KeyChange ch{tick, k, d, "1=" + keyName(k)};
        if (!changes_.empty() && changes_.back().tick >= tick) changes_.back() = ch;
        else changes_.push_back(ch);
        curDo = doPc;
    }
    // 同小节里两次转调经「吸附到小节线」后只剩最后一次：若它正好落回曲首
    // 调（C→G→C 同小节），替换出来的终值与 base 相同——那不是转调，摘要
    // 不能写成「1=C 大调 → 1=C(第1小节)」（v1.283.0 顺带修）。
    if (!changes_.empty()) {
        std::vector<KeyChange> keep;
        int prevDo = doPc0;
        for (const auto& c : changes_) {
            const int pc = notationDoPitchClass(c.key);
            if (pc == prevDo) continue;
            keep.push_back(c);
            prevDo = pc;
        }
        changes_.swap(keep);
    }
}

size_t keyModulationCount(const MidiData& data) {
    // 与页眉转调链 / 谱面「转 1=X」同一份结果：KeyMap 已按 notatedSpanEnd
    // 裁切、吸附小节线、同小节合并并去掉相对前一档同音级的 no-op。计数与
    // base 无关（base 只平移绝对音名，不决定两档是否同音级），用中性 base
    // 拿同一份 changes_（v1.284.0）。
    KeyEstimate neutral;
    return KeyMap(data, neutral).changes().size();
}

KeyEstimate KeyMap::at(long tick) const {
    KeyEstimate k = base_;
    for (const auto& c : changes_) {
        if (c.tick > tick) break;
        k = c.key;
    }
    return k;
}

bool KeyMap::keyChangedAtBar(long bar, const BarGrid& grid) const {
    if (bar <= 0 || changes_.empty()) return false;
    return notationDoPitchClass(keyAtBar(bar, grid)) !=
           notationDoPitchClass(keyAtBar(bar - 1, grid));
}

std::string KeyMap::summary(const BarGrid& grid) const {
    std::ostringstream os;
    os << keyDescription(base_);
    for (const auto& c : changes_) {
        os << " → " << c.label << "(第"
           << grid.measureNumber(grid.barIndex(c.tick)) << "小节)";
    }
    return os.str();
}

// 输出单个轨的简谱，返回该轨输出文本
//
// usedChords（v1.196.0）：这条谱行**真印出去**的和弦名集合。小标题的
// 「· 和弦: N 个」过去按整张和弦表去数（distinctChordCount），于是把这条谱行
// 根本画不到的和弦也算进声明里：带 --lyrics 时旋律轨改挂到人声轨，人声轨
// 收尾之后伴奏还在换和弦，那片区域文本谱与 HTML 都不画（两端按设计不补尾
// 休止），声明数就比读者能数到的多一个。改成让绘制方回报自己印了哪些，
// 声明与谱面自然恒等——和弦若被将来的排版改动漏掉，声明数跟着变，不会再
// 出现「声明 3、谱面 2」这种只有读者为难的局面。
static std::string formatTrack(
    const std::vector<NoteEvent>& notes,
    const KeyMap& keys, const MidiData& data, const ExpressionMap& expr,
    const std::map<long, std::string>* chords = nullptr,
    bool barNumbers = false,
    const std::set<long>* syllableTicks = nullptr,
    std::set<std::string>* usedChords = nullptr,
    int* usedNotes = nullptr) {

    std::ostringstream os;
    int currentBar = -1;
    bool started = false;
    long prevEnd = 0;
    // 上一列因为时值表里没有对应档位而少印的 tick 数，以及它落在哪一小节。
    // 只补给**同一小节**的下一列：跨过小节线补给下一小节，会让本小节短一截、
    // 下一小节长一截，两头都不守恒。
    long holeTicks = 0;
    long holeBar = -1;
    std::string lastDyn;
    // 力度口径已经印到哪个 tick：小节内换档要接着这个位置往后找，
    // 否则同一处变化会被相邻两个音头各印一遍（或者整条漏掉）。
    long lastDynTick = 0;
    // 这一行谱的通道口径：力度档位与渐强渐弱都按它取，不能随小节首音符变。
    const int partChannel = dominantChannel(notes);

    // 先合并"同音高、首尾相接"的连续音符（1 1 1 → 1 - -）。
    // 三连音组内的音符不参与合并，否则会把三连音拆成普通长音。
    //
    // 还要排除多声部：C 和弦的 5 与紧接的 G 和弦的 5 音高相同、时间也相接，
    // 合并后 G 和弦会凭空少一个音。只在两处都是单声部时才允许合并。
    // 小节网格要早于三连音判定：一组 `3(...)` 不许跨小节线，判据需要小节号。
    const BarGrid grid = barGridOf(data);
    auto trip0 = detectTriplets(notes, data.division, &grid);
    std::map<long, int> onsetCount;
    for (const auto& n : notes) onsetCount[n.startTicks]++;
    auto isSingle = [&](long tick) {
        auto cit = onsetCount.find(tick);
        return cit == onsetCount.end() || cit->second <= 1;
    };

    std::vector<NoteEvent> merged;
    merged.reserve(notes.size());
    auto barIndexOf = [&](long tick) { return grid.barIndex(tick); };
    for (size_t i = 0; i < notes.size(); i++) {
        if (i > 0 && !trip0[i] && !trip0[i - 1] && !merged.empty() &&
            notes[i].pitch == merged.back().pitch &&
            notes[i].startTicks == merged.back().startTicks + merged.back().durationTicks &&
            isSingle(notes[i].startTicks) && isSingle(merged.back().startTicks) &&
            // 同音不同字不合并（v1.185.0）：HTML 早有这道闸门，文本谱过去
            // 把两颗带各自歌词的同音并成一颗长音，第二个字在文本侧无处可放，
            // 而 HTML/XML 都保留两次起音。一字多音没有自己的 at 条目，照常合并。
            !(syllableTicks && (syllableTicks->count(notes[i].startTicks) ||
                                syllableTicks->count(merged.back().startTicks))) &&
            // 不跨小节线合并：真实演奏里同音相邻几乎都是两次发音而不是延音，
            // 合并后会把小节线上的音吞掉（第 15 小节开头的 6 变成 `-`）。
            // 跨小节的长音本来就该显式切分。
            barIndexOf(notes[i].startTicks) == barIndexOf(merged.back().startTicks)) {
            merged.back().durationTicks += notes[i].durationTicks;
            merged.back().durationSeconds += notes[i].durationSeconds;
            continue;
        }
        merged.push_back(notes[i]);
    }
    // usedNotes（v1.201.0）：这条谱行真要画的音头数。同音首尾相接时上面会把
    // 两颗音并成一颗长音（`1 1` → `1 -`），小标题过去却按未合并的 ns.size()
    // 报数：retrigger.mid 声明 8 颗、谱面只有 7 颗，HTML 用合并后的数目报 7，
    // 同一份文件两端就对不上。和 usedChords 同一个道理——声明由绘制方回报。
    // v1.247.0 改成逐音头累加：合并只解释得了「少画」，
    // 解释不了「画在别人行里」。同轨复调里倚音落在 1 声部、
    // 它的主音落在 3 声部时（splitVoices 按音头分声部，
    // 倚音与主音本来就分得开），1 声部那一组
    // 「整组都是倚音」被跳过、一个音头都没画，
    // 却仍按 merged.size() 记了一颗；3 声部替它印出
    // `(#4,)`，自己又没记这颗。实测
    // `.probe/v1247/p006poly.mid` 声明 23/2/4/3、实画 22/2/5/3
    // ——两行各自错一颗、总数却是对的，只有逐行
    // 对账才看得见（#1：声明数由绘制方回报）。
    // 改成累加之后声明数与纸面逐行相等。
    int drawnNotes = 0;
    auto triplets = detectTriplets(merged, data.division, &grid);
    bool inTriplet = false;
    int tripCount = 0;   // 当前 3(...) 里已经写了几个三连音音头（每 3 音一组）

    // ---- 小节线推进 ----
    // 关键：小节线只能由「拍子位置」决定，不能只在音符音头处切换。
    // 否则整段前奏（没有任何音符）会全部堆进第 1 小节，挤出一串十几个 '-'
    // 而丢掉 3 条小节线；跨小节的长音同样会溢出到下一小节之外。
    auto barOf = [&](long tick) -> long { return grid.barIndex(tick); };
    std::string lastChord;
    long lastChordTick = -1;   // 已经处理过的和弦位置，避免同一和弦标两次
    auto switchToBar = [&](long bar, long atTick, int channel) {
        if ((int)bar == currentBar) return;
        // 三连音组的 3( ... ) 不能跨行：弱起或变拍号会让小节线正好切在
        // 3 音组的中间，若在这里直接换行，下一行段首就丢了 3( 上下文——
        // 读者看到光秃秃的 `2 )` 无从知道它是三连音，--verify 的逐段
        // 解析也会把这颗 1/3 拍的音读成整拍（报 4.667 拍 / 应 4 拍）。
        // v1.160 的「每 3 音独立开合」只解决了连续多组共用一对括号，
        // 没解决单组被小节线切开。换行前先闭合未完的组，下一行首音
        // 由主循环的 `triplets[idx] && !inTriplet` 重新开 3(，于是每个
        // 行段都是自包含的三连音组。
        if (inTriplet) { os << ") "; inTriplet = false; tripCount = 0; }
        if (currentBar >= 0) os << " |\n";
        currentBar = (int)bar;
        // 小节号：与 HTML 的 .barno 同一口径——弱起小节不编号，第一个
        // 完整小节才是 1，这样两端的「第几小节」永远指同一段音乐。
        if (barNumbers && bar > 0)
            os << "[" << grid.measureNumber(bar) << "] ";
        // 变拍号处把新拍号印在谱面上，**每一行都印**：变拍号改变的是「这一行
        // 每小节有几拍」，伴奏行的小节线同样按新拍子划，不标就只剩「一行 4 个
        // 音、下一行 3 个音」而无从解释。旧版与转调一起写在 `if (chords &&`
        // 里（chords 只给旋律行），伴奏行整段没有标记，而 MusicXML 每个 part
        // 都重写了 <time>（v1.271.0）。
        // 页眉的摘要说明「什么时候变」，这里说明「从哪一栏开始按新拍子数」。
        if (grid.meterChangedAt(bar))
            os << "[" << grid.sigForBar(bar).toString() << "] ";
        // 转调标记落在起作用的那一小节，同样**每一行都印**：简谱的数字是首调
        // 唱名，转调后同一串数字换了音高——`1,+3,+5,` 在 1=C 是 C 大三和弦、
        // 在 1=F 是 F 大三和弦。只标旋律行的话，伴奏行读到转调处一个字都没有，
        // 同一行的 `1` 换了含义却毫无提示；而 MusicXML 每个 part、HTML 每个块
        // 都标了（v1.271.0）。用「转」字与 [3/4] 拍号、[C] 和弦区分开，
        // 纯文本里也不会看混。
        if (keys.keyChangedAtBar(bar, grid))
            os << "[转" << ("1=" + keyName(keys.keyAtBar(bar, grid))) << "] ";
        // 段落名是整份谱的全局标记，只印主声部一次；渐强渐弱是通道级
        // 演奏表情，每个声部都要按自己的主导通道各印一次。旧版把两者一起
        // 塞进 if (chords)，伴奏声部（乃至第二条轨）的 cresc. 全被吞掉。
        for (const auto& m : expr.inRange(grid.barStart(bar), grid.barEnd(bar), channel)) {
            if (chords && !m.section.empty())
                os << "[" << escapeForTextScore(m.section) << "] ";
            if (m.wedge > 0) os << "[cresc.] ";
            else if (m.wedge < 0) os << "[dim.] ";
        }
        // 和弦标记只标在旋律轨上，避免伴奏轨重复标注；
        // 连续小节是同一个和弦时不重复写——歌本里和弦只在变化处标注
        if (chords) {
            auto it = chords->find(grid.barStart(bar));
            if (it != chords->end() && it->second != lastChord) {
                os << "[" << it->second << "] ";
                if (usedChords) usedChords->insert(it->second);
                lastChord = it->second;
            }
            lastChordTick = std::max(lastChordTick, grid.barStart(bar));
        }
        std::string d = expr.dynamicAt(atTick, channel);
        if (!d.empty() && d != lastDyn) {
            os << "[" << d << "] ";
            lastDyn = d;
        }
        // 小节线这一栏已经按 atTick 的口径标过，游标推到这里；
        // 小节内更晚会由下面的 dynamicStepsInside 接着往后补。
        lastDynTick = atTick;
    };
    // 时值流里「下一个记号」：和弦与力度取更早的那个（同一 tick 上两个都印，
    // 和弦在前、力度在后，与音头处的次序一致）。返回 0 = 这一段里没有记号。
    //
    // 三条「没有音头」的支路——整小节休止（emitRestUntil）、跨小节延长线
    // （emitHeld）、**同小节内延长线**（下面 noteEnd <= barEnd 那一支）——
    // 必须共用同一套找记号的规则。前两条分别被和弦（v1.196 / v1.266）与
    // 力度（v1.268）咬过，第三条一直没补：一颗长音在小节内画完时，它的
    // `-` 全部由一次 emitDurationTokens 吐出来，中间的记号既没有音头可挂、
    // 也没有切点可落，只能推迟到下一个音头（v1.269.0）。
    auto firstMark = [&](long from, long to, long& tick,
                         std::string& chord, std::string& dyn) {
        tick = 0;
        chord.clear();
        dyn.clear();
        // atFrom = true：from 是这一段的起点（长音/延长线的段头），换档正好
        // 落在这一 tick 上时算本段的记号——与 emitRestUntil 同一口径（v1.275.0）。
        // from 真在小节线上时 switchToBar 已经印过同一档，lastDyn 那把闸门挡住。
        for (const auto& m : expr.dynamicStepsInside(from, to, partChannel, true)) {
            if (m.dynamic.empty() || m.dynamic == lastDyn) continue;
            tick = m.tick;
            dyn = m.dynamic;
            break;
        }
        if (chords) {
            // 和弦表按 tick 升序，取第一个「名字和上一次不同」的落点。
            for (auto it = chords->upper_bound(from);
                 it != chords->end() && it->first < to; ++it) {
                if (it->second == lastChord) continue;
                if (tick == 0 || it->first < tick) {
                    tick = it->first;
                    chord = it->second;
                    dyn.clear();        // 力度记号在更后面，交给下一轮
                } else if (it->first == tick) {
                    chord = it->second;
                }
                break;
            }
        }
        return tick;
    };

    // 一段时值流上的记号落点：所有「没有音头」的支路共用这一把尺子（v1.279.0）。
    // v1.269 给同小节长音、v1.268 给延长线/休止各写了一遍「找记号 →
    // pickMarkCut → 印在这一栏」；v1.278 把休止与延长线改成扫到底，同小节
    // 长音仍是一次 emitDurationTokens 直画，只处理 firstMark 交回的第一条：
    // 第一档切不开（+7 / +50 tick）就印段头、整颗画完，后面的档位全丢，
    // 被推迟到下一小节行首——HTML 3 列 / XML 3 条 <offset> 都留在原小节。
    // 带上一段留下的洞（printShift != 0）时旧版连 firstMark 都不调，整段
    // 一条不处理。现在两族共用同一个扫描器（#81 公共算术进一处）：
    // 能切的立刻切一刀（切点之后留给下一轮），切不开的印在这一段段头、
    // markFrom 越过它继续扫——段内每条都过一遍（#90）。
    auto printMarkAt = [&](long at, const std::string& chord, const std::string& dyn) {
        if (!chord.empty() && chord != lastChord) {
            os << "[" << chord << "] ";
            if (usedChords) usedChords->insert(chord);
            lastChord = chord;
        }
        if (!dyn.empty() && dyn != lastDyn) {
            os << "[" << dyn << "] ";
            lastDyn = dyn;
        }
        lastChordTick = std::max(lastChordTick, at);
        lastDynTick = std::max(lastDynTick, at);
    };
    // headShift：上一列留下的洞补进第一列时要前移的 tick（同小节长音专用）。
    // 返回这一段发射器报出的洞（不足 1/32 拍的余量），由调用方决定记不记账。
    auto emitMarkedSpan = [&](long from, long to, long barEndTick,
                              const std::string& headTok, const std::string& artTok,
                              long headShift, bool fillLast) -> long {
        long hole = 0;
        long cur = from;
        long markFrom = from;
        bool first = true;
        const bool lastSpan = (to == barEndTick);
        while (cur < to) {
            long markTick = 0;
            std::string chord, dyn;
            const bool hasMark = (firstMark(markFrom, to, markTick, chord, dyn) > 0);
            long cut = to;
            if (hasMark) {
                cut = pickMarkCut(cur, to, markTick, data.division);
                if (cut == 0) {
                    // 切点会印歪这一小节的拍数：记号印在段头，继续找后面的。
                    // markTick + 1 保证 markFrom 严格递增，不会原地打转。
                    printMarkAt(cur, chord, dyn);
                    markFrom = markTick + 1;
                    continue;
                }
            }
            const long seg = cut - cur;
            if (seg > 0) {
                const long shift = first ? headShift : 0;
                if (!first && seg % data.division == 0) {
                    for (long k = 0; k < seg / data.division; ++k) os << "- ";
                } else {
                    const bool fills = first ? (cut == to && fillLast) : lastSpan;
                    const long h = emitDurationTokens(
                        os, first ? headTok : std::string("-"), seg + shift, cur - shift,
                        barEndTick, data.division, first ? artTok : std::string(),
                        false, fills);
                    if (h > 0) hole = h;
                }
            }
            if (!hasMark) break;
            printMarkAt(cut, chord, dyn);
            cur = cut;
            // markFrom 只越过「刚处理的那一条」，不能跳到 cut（v1.281.0）：
            // cut 是 pickMarkCut 找的记谱网格点，可能落在下一条记号的后面
            // （+7t 的 ff 切到 +60t，而 +50t 就有一条回返的 f）。旧版直接
            // markFrom = cut 把中间那条整条吞掉，文本谱少档、HTML / XML
            // 照 tick 全印，三端不同批。交给下一轮时 markTick <= cur 会走
            // cut==0 的退路，把吞掉的档印在 cur（这一段段头），一条不丢。
            markFrom = markTick + 1;
            first = false;
        }
        return hole;
    };

    // 跨小节时，后段用延长线续写：整拍输出 "-"，不足一拍带时值后缀。
    // headTok：这一段的头一个 token。跨小节长音的**首小节**走这里时它是
    // 长音的数字（`5`）与演奏法记号，其余延伸段一律 `-`（v1.278.0）。
    auto emitHeld = [&](long segTicks, long atTick, long barEndTick,
                        const std::string& headTok = std::string("-"),
                        const std::string& artTok = std::string()) {
        if (segTicks <= 0) return;
        const long end = atTick + segTicks;
        // 延长线支路沿用旧口径：发射器报出的小洞不记账（时值流一格不动）。
        (void)emitMarkedSpan(atTick, end, barEndTick, headTok, artTok, 0,
                             end == barEndTick);
    };

    // 同拍的一组音是和弦（splitVoices 已把同拍同值的音放进同一声部）。
    // 旧实现一个音印一个 token 顺着排下去：`sample.mid` 钢琴左手的 C-E-G
    // 三个全音符被印成 `1, - - - 3, - - - 5, - - -`，4/4 的一小节读出 12
    // 拍，后面每一小节的拍位跟着错位。简谱里和弦是竖排的，文本谱没有竖排，
    // 这里用 `+` 把同一拍的音并成一个 token（`1,+3,+5,`），时值只写一次，
    // 拍数才与拍号对得上。`+` 也不会和 [C] 和弦名、3(...) 三连音、
    // (...)5 倚音这三种记号混淆。
    size_t idx = 0;
    while (idx < merged.size()) {
        size_t grpEnd = idx + 1;
        while (grpEnd < merged.size() &&
               merged[grpEnd].startTicks == merged[idx].startTicks)
            grpEnd++;
        const NoteEvent& n = merged[idx];
        // 组的时值取最短：splitVoices 已把同拍音对齐，这里只是防御。
        long groupDur = std::max<long>(n.durationTicks, 1);
        for (size_t k = idx + 1; k < grpEnd; k++)
            groupDur = std::min(groupDur, std::max<long>(merged[k].durationTicks, 1));

        // 右括号必须先于休止输出，否则 3(5 5 5 0 ) 会把休止吞进三连音组
        if (!triplets[idx] && inTriplet) { os << ") "; inTriplet = false; tripCount = 0; }

        // 休止：按小节切开输出，长前奏才能写成每小节一个 "0 - - -"。
        // 抽成 lambda 是因为倚音也要用：倚音整颗不占格，但它前面的空白
        // （弱起小节开头、小节中段的休止）不能跟着一起被吞掉——旧实现先
        // 跳过倚音再算 gap，那一段空白既没有音头也没有休止，直接消失，
        // parts.mid 的 2 拍弱起小节因此只读出 1 拍。
        // 休止按小节切开输出，长前奏才能写成每小节一个 "0 - - -"。返回的
        // 洞**记在产生它的那一小节**：收尾休止被最近档吸短留下的洞属于本
        // 小节——把它补给下一小节的音头（起点前移）会让上一小节短一截、
        // 下一小节长一截，总数对了但两头都不守恒（v1.159.0）。
        auto emitRestUntil = [&](long endTick) {
            long gap = endTick - prevEnd;
            if (gap < restGateTicks(data.division)) return;
            if (!started && endTick <= 0) return;
            long t = prevEnd;
            while (t < endTick) {
                long bar = barOf(t);
                switchToBar(bar, t, partChannel);
                const long barEnd = grid.barEnd(bar);
                long segEnd = std::min(endTick, barEnd);
                if (segEnd <= t) break;                 // 防御：避免死循环
                // 休止里换和弦（v1.196.0）：和弦标记只挂在音头上（下面音符循环
                // 里那段 upper_bound 补小节中段的换和弦），整段休止里没有任何
                // 音头，落在休止中间的换和弦就被整条吞掉——而小标题的
                // 「和弦: N 个」按整张和弦表去数，把它算进去了，于是声明 3 个、
                // 谱面只画出 2 个。这里按和弦 tick 把休止切开，让每个和弦都有
                // 落点；切出来的每一小段仍按原来的档位规则折算是休止符。
                // 休止里换记号（v1.196.0 和弦 / v1.268.0 力度档）：整段休止里
                // 没有任何音头，落在休止中间的记号会被整条吞掉，或者被推迟到
                // 下一个音头——跨小节就整条落到下一行，而 MusicXML 用 <offset>、
                // HTML 用 .dynx 都标在原小节。按记号 tick 把休止切开，切出来的
                // 每一小段仍按原来的档位规则折算是休止符。
                for (;;) {
                    long cut = segEnd;
                    if (chords) {
                        auto cit = chords->upper_bound(t);
                        if (cit != chords->end() && cit->first < cut) cut = cit->first;
                    }
                    // 力度换档：切点交给 pickMarkCut——切出来的两段都得是精确
                    // 可记的时值，否则这一小节会被两段各自吸附、印成 4.125 拍。
                    // 找不到合格切点就整段不切，记号退到这一段开头印（v1.268.0）。
                    //
                    // atFrom = true（v1.275.0）：t 是**这一段**的起点，不一定是
                    // 小节线（上一颗音收尾在拍中间时，t 就在拍中间）。CC11 的
                    // 采样点常画在音符收尾处，换档正好落在 t 上——按「小节线」
                    // 口径排除会让它既不在段内、也不在小节线上，整条消失，
                    // 最后被下一小节的 switchToBar 顶出来：文本谱晚一整行，
                    // HTML 的 .dynx 与 XML 的 <offset> 都在原位。
                    //
                    // 扫全部记号、不是只看第一条（v1.278.0）。旧版循环体末尾
                    // 无条件 break：第一条记号若 `pickMarkCut` 交不出合格切点，
                    // 它退到段头印、整段画完就收工，**同一段后面的记号一次都
                    // 没被看**。CC11 是连续控制量，一个空小节里挤三档是常态
                    // （`.probe/v1278/repro_multi_dyn.py`：4/4 空小节 +7t→p、
                    // +50t→mf、+720t→p，前两条都折算不出精确时值）。实测文本谱
                    // 只印第一条、后两条被下一小节 switchToBar 顶到行首（跨小节
                    // 就整行挪位），页眉声明「力度 4」而谱面数得出 2 条；同一份
                    // 谱 HTML 画 3 列、MusicXML 写 3 条 <offset>。三端不同批，
                    // 只有「声明数 == 实印数」这一把尺子抓不到（声明跟着实印降，
                    // #70 同数不等于同义）。
                    //
                    // 现在的口径：能切就切一刀（break，剩余留给下一轮）；
                    // 切不了的按 tick 顺序攒进段头队列，**继续往后扫**，直到
                    // 遇见第一个能切的记号。段头能印几档就印几档——位置误差
                    // 不超过一段（本函数只在小节内用），但一条都不吞，与
                    // HTML 的列、MusicXML 的 <offset> 条数对得上（#89：退路
                    // 要同时保住「记号不被吞」与「这一小节不被印超拍」）。
                    std::vector<std::string> headDyn;
                    for (const auto& m : expr.dynamicStepsInside(t, segEnd, partChannel,
                                                                 true)) {
                        // 同名去重要按「这一段已经决定要印的最后一档」来比：
                        // headDyn 里的档位只是还没落到纸上，lastDyn 要等出循环
                        // 之后才跟着更新。旧版拿 lastDyn 比，一段里 f->ff->f
                        // 往返时回返的 f 与段首 f 同名被跳过，尽管中间已经攒了
                        // 一个 ff：文本谱丢档（或把 f 顶到下一小节音头），HTML
                        // 与 XML 按真实 tick 照印，三端不同批（v1.280.0）。
                        const std::string& curDyn = headDyn.empty() ? lastDyn : headDyn.back();
                        if (m.dynamic.empty() || m.dynamic == curDyn) continue;
                        if (m.tick >= cut) break;      // 已在切点之后，留给下一轮
                        const long c = pickMarkCut(t, segEnd, m.tick, data.division);
                        if (c > t && c < cut) { cut = c; break; }   // 这一刀切这儿
                        headDyn.push_back(m.dynamic);               // 退到段头印
                    }
                    for (const auto& d : headDyn) {
                        if (d.empty() || d == lastDyn) continue;
                        os << "[" << d << "] ";
                        lastDyn = d;
                    }
                    if (cut > t) {
                        // 这一段延伸到小节末 = 后面没有别的列，按最近档把小节
                        // 填满只是观感上的事；否则上取整会把后面的音头整体
                        // 推后一位。
                        const bool fills = (cut == barEnd);
                        const long h = emitDurationTokens(os, "0", cut - t, t, barEnd,
                                                          data.division, "", true, fills);
                        if (h > 0) { holeTicks = h; holeBar = bar; }
                        t = cut;
                    }
                    if (t >= segEnd) break;             // 本小节画完了
                    if (chords) {
                        auto cit = chords->find(t);
                        if (cit != chords->end()) {
                            if (cit->second != lastChord) {
                                os << "[" << cit->second << "] ";
                                if (usedChords) usedChords->insert(cit->second);
                                lastChord = cit->second;
                            }
                            lastChordTick = std::max(lastChordTick, t);
                        }
                    }
                    const std::string d = expr.dynamicAt(t, partChannel);
                    if (!d.empty() && d != lastDyn) {
                        os << "[" << d << "] ";
                        lastDyn = d;
                    }
                    lastDynTick = std::max(lastDynTick, t);
                }
            }
        };

        // 倚音（装饰音）：本身不单独占一格，改挂到紧随其后的主音上。这里整颗
        // 跳过，只把结束位置推进到倚音尾部，避免主音的休止计算把它算成空拍。
        if (expr.isGraceNote(n.startTicks, n.channel)) {
            emitRestUntil(n.startTicks);
            started = true;
            prevEnd = n.startTicks + groupDur;
            idx = grpEnd;
            continue;
        }

        emitRestUntil(n.startTicks);

        switchToBar(barOf(n.startTicks), n.startTicks, partChannel);

        // 小节内换和弦（第 3 拍、6/8 的第二个附点四分……）。
        // 只在小节起点找和弦会把这类变化整个漏掉——而流行歌里一小节两个
        // 和弦比一小节一个更常见。跨过多个和弦时只留最后一个：文本谱一行
        // 挤三个 [C][Am][F] 反而看不出位置。
        if (chords) {   // 传进来的和弦表本来就是 nullptr（非旋律轨）
            std::string pending;
            auto cit = chords->upper_bound(lastChordTick);
            for (; cit != chords->end() && cit->first <= n.startTicks; ++cit) {
                if (cit->second != lastChord) pending = cit->second;
                lastChordTick = cit->first;
            }
            if (!pending.empty()) {
                os << "[" << pending << "] ";
                if (usedChords) usedChords->insert(pending);
                lastChord = pending;
            }
        }

        // 小节内换力度档：与上面的和弦同理，标记必须跟着音头走。
        // 旧实现只在 switchToBar 里取一次 dynamicAt，小节中途的换档既没有
        // 位置也没有出口——第 2 拍 ff→p、第 4 拍 p→f 时，p 整条消失、f 被
        // 推迟到下一小节开头才印出来，谱面与听到的力度差三拍。
        // 渐变段内部的中间档位不在这里印（由 [cresc.]/[dim.] 表达），
        // dynamicStepsInside 已按楔形区间排除，三端（文本谱 / HTML /
        // MusicXML）共用同一份判定。
        for (const auto& m : expr.dynamicStepsInside(lastDynTick, n.startTicks + 1, partChannel)) {
            lastDynTick = std::max(lastDynTick, m.tick);
            if (m.dynamic.empty() || m.dynamic == lastDyn) continue;
            os << "[" << m.dynamic << "] ";
            lastDyn = m.dynamic;
        }

        // 左括号放在小节线之后，否则 "3(" 会留在上一行末。
        // 三连音按每 3 音一组独立开合：连续两组写成 `3(1 2 3) 3(4 5 6)`，
        // 而不是一个跨整段、跨小节的巨型 `3(1 2 3 4 5 6 ...)`——后者在换行后
        // 中间行没有左括号，读者和 --verify 都把整行当普通 1 拍音符读。
        if (triplets[idx] && !inTriplet) {
            os << "3("; inTriplet = true; tripCount = 0;
        }

        // 三连音组内的音符不标时值后缀（"3(...)" 已表达节奏）
        // 倚音（装饰音）写成 (装饰音数字) 直接贴在主音数字前，例如 (3)5
        // 表示先快速滑/弹一个 3 再落到主音 5；括号把它和正式音区分开，
        // 也避免与和弦 [..]、三连音 3(..) 等记号混淆。
        const NoteExpression ne = expr.noteAt(n.startTicks, n.channel);
        // 和弦音按音高从低到高用 `+` 串起来；每个音各带自己的八度记号，
        // 所以 `1,+3,+5,` 里三个逗号分别管自己那个音。
        std::string head;
        if (ne.hasGrace())
            head = "(" + pitchToJianpu(
                             correctedGracePitch(ne, data, n.channel),
                             keys.at(n.startTicks)) + ")";
        int tones = 0;
        for (size_t k = idx; k < grpEnd; k++) {
            const auto& cn = merged[k];
            if (expr.isGraceNote(cn.startTicks, cn.channel)) continue;
            if (tones > 0) head += "+";
            head += pitchToJianpu(cn.pitch, keys.at(n.startTicks));
            tones++;
        }
        if (tones == 0) {            // 整组都是倚音：没有可印的音头
            idx = grpEnd;
            continue;
        }
        // 声明数 = 这一行真画出来的音头：和弦音各算一个，
        // 倚音也算一个（它印在主音前面，读者看到的
        // 就是两个数字）。
        drawnNotes += tones + (ne.hasGrace() ? 1 : 0);
        // 断音 / 重音 / 滑音 / 颤音只挂在真实音头上，延续段的 "-" 不带记号。
        const std::string art = ne.symbol();
        long noteEnd = n.startTicks + groupDur;
        long barEnd = grid.barEnd(barOf(n.startTicks));
        // 这一列是不是本小节的最后一列（后面没有别的音头落在这里）。只有它
        // 才允许「按最近档上取整把小节填满」——中间列一旦印长，后面的音头
        // 整体被推后一位，这一小节就会超过拍号。
        const bool lastInBar = (grpEnd >= merged.size()) ||
                               merged[grpEnd].startTicks >= barEnd;
        // 上一列（休止符或拆段没拆干净的音符）少印的那点 tick 补给这一列：
        // 它的印出时长 + 洞正好等于真实时值，本小节回到精确，位置也不会越位。
        long printDur = groupDur;
        long printShift = 0;      // 印出起点相对真实起点前移的量（= 洞）
        if (holeTicks > 0 && holeBar == barOf(n.startTicks)) {
            const long want = groupDur + holeTicks;
            if (canNotateExactly(want, data.division)) {
                printDur = want;
                printShift = holeTicks;
                holeTicks = 0;
            }
        }
        if (triplets[idx] || noteEnd <= barEnd) {
            if (triplets[idx])
                emitNoteToken(os, head, "", art);        // 节奏由 3(...) 表达
            else {
                // 同小节内一颗长音的延长线（整小节一颗、或小节后半截一颗）。
                // v1.269 只处理 firstMark 交回的第一条；v1.278 修了另两条
                // 「没有音头」支路，这一条仍是「一次 emitDurationTokens 直画」
                // ——第一档切不开就印段头、整颗画完，后面的档位全被顶到下一
                // 小节（带上一段的洞时连 firstMark 都不调）。现在与跨小节
                // 延长线共用 emitMarkedSpan，扫到底、退路按条走（#90）。
                // printShift 只加在第一段的时值上，洞只记一次。
                const long h = emitMarkedSpan(n.startTicks, noteEnd, barEnd,
                                              head, art, printShift, lastInBar);
                if (h > 0) { holeTicks = h; holeBar = barOf(n.startTicks); }
            }
        } else {
            // 长音跨小节：先写满本小节，再逐小节用延长线续上。
            //
            // 首小节这一段也走 emitHeld（v1.278.0）。旧版直接一次
            // emitDurationTokens 画到底：一颗 8 拍长音的**首**小节里若有力度
            // 换档或换和弦（CC11 是连续控制量，前奏长音上常有），那些记号
            // 既没有音头可挂、也没有切点可落，整条消失；switchToBar 又只在
            // 小节线取样，于是它被推迟到**下一小节行首**才印出来——文本谱
            // 晚一整行，而 HTML 的 .dynx 与 MusicXML 的 <offset> 都在原位。
            // v1.268 修的是延长线的后续小节（第二小节起），首小节这一段一直
            // 是盲区（#86：一族内部要分「小节线换档 vs 小节内换档」两条子路）。
            // 没有记号时 emitSpan 走的那次调用与旧版逐字相同，输出不变。
            emitHeld(barEnd - n.startTicks, n.startTicks, barEnd, head, art);
            long t = barEnd;
            while (t < noteEnd) {
                long bar = barOf(t);
                switchToBar(bar, t, partChannel);
                const long segEnd = std::min(noteEnd, grid.barEnd(bar));
                // 一颗长音跨小节时，和弦可能在这颗音**内部**换档（弱起把小节线
                // 挪开后尤其常见）。switchToBar 只在小节起点查一次 chordByBar，
                // emitHeld 又只画延长线，于是这些中段和弦在文本谱上整条消失，
                // 而 MusicXML / HTML 都按 tick 把它们写出来了——同一份谱三端
                // 不同批。这里按和弦 tick 把延长线切开，与 emitRestUntil 的
                // 休止里换和弦同一口径；切出来的每一段仍只画 '-'，拍数不变。
                if (chords) {
                    for (;;) {
                        auto cit = chords->upper_bound(t);
                        if (cit == chords->end() || cit->first >= segEnd) break;
                        const long ct = cit->first;
                        if (ct > t) emitHeld(ct - t, t, grid.barEnd(bar));
                        if (cit->second != lastChord) {
                            os << "[" << cit->second << "] ";
                            if (usedChords) usedChords->insert(cit->second);
                            lastChord = cit->second;
                        }
                        lastChordTick = std::max(lastChordTick, ct);
                        t = ct;
                    }
                }
                long seg = segEnd - t;
                if (seg <= 0) continue;                 // 防御：推进到下一小节
                emitHeld(seg, t, grid.barEnd(bar));
                t += seg;
            }
        }
        started = true;
        prevEnd = noteEnd;
        // 每写完一个三连音音头就计数，满 3 个闭括号；下一组会从 3( 重开。
        // 这样括号不跨行、不吞休止，段解析按行也能算出正确的三连音拍数。
        if (triplets[idx]) {
            if (++tripCount >= 3) { os << ") "; inTriplet = false; tripCount = 0; }
        }
        idx = grpEnd;
    }
    if (inTriplet) os << ")";
    os << " |\n";
    if (usedNotes) *usedNotes = drawnNotes;
    return os.str();
}

// 速度摘要：单一速度写 "♩=120"，变速曲目写 "♩=120 → 90(第5小节)"。
// 只写第一个速度是错的：后半首按 90 唱，谱面却还印着 120。
//
// 变速点一律走 tempoMarksOf 的折叠结果。旧版直接遍历 tempoChanges 取前 5 个，
// 遇到渐慢（MIDI 里是几十个连续 set_tempo）会写成
// 「♩=120 → 120(第3小节) → 116(第3小节) → 113(第3小节) → 109(第3小节) → …」，
// 五条全指同一小节，读者拿不到任何信息；折叠后同样一段渐慢只写一个
// 「rit. 120→60(第3小节)」。
std::string tempoSummary(const MidiData& data) {
    std::vector<TempoMark> marks = tempoMarksOf(data);
    const BarGrid grid = barGridOf(data);
    // 末小节之后的变速没有谱行承载（v1.283.0）：摘要的小节号按整份 MIDI
    // 的网格算，落在第 2 小节而谱面只有第 1 小节时会凭空多出一条。
    const long spanEnd = notatedSpanEnd(data, grid);
    marks.erase(std::remove_if(marks.begin(), marks.end(),
                               [spanEnd](const TempoMark& m) {
                                   return m.tick >= spanEnd;
                               }),
                marks.end());
    if (marks.empty()) return std::string();

    std::ostringstream os;
    os << "♩=" << marks[0].bpm;
    if (marks.size() > 1) {
        // 小节号走网格换算：弱起曲目里 tick/小节长 会整体偏一号
        for (size_t i = 1; i < marks.size() && i <= 4; i++) {
            const TempoMark& m = marks[i];
            const long bar = grid.measureNumber(grid.barIndex(m.tick));
            os << " → ";
            if (m.kind == TempoMarkKind::Ritardando)
                os << "rit. " << m.bpm << "→" << m.toBpm << "(第" << bar << "小节)";
            else if (m.kind == TempoMarkKind::Accelerando)
                os << "accel. " << m.bpm << "→" << m.toBpm << "(第" << bar << "小节)";
            else
                os << m.bpm << "(第" << bar << "小节)";
        }
        if (marks.size() > 5) os << " → …";
    }
    return os.str();
}

// ---- 声部 / 乐器标注 ----
// GM 标准 128 个音色号的英文全名；中文曲 MIDI 常常把民族乐器映射到 Flute /
// Harp / Tremolo Strings 等通用音色，所以这里只给标准 GM 集做中文译名覆盖，
// 不会凭空造出「笛子/二胡」这种名字误导用户。查不到（>=128）回落到空串。
static const char* GM_NAMES[128] = {
    "Acoustic Grand Piano", "Bright Acoustic Piano", "Electric Grand Piano",
    "Honky-tonk Piano", "Electric Piano 1", "Electric Piano 2",
    "Harpsichord", "Clavinet", "Celesta", "Glockenspiel",
    "Music Box", "Vibraphone", "Marimba", "Xylophone",
    "Tubular Bells", "Dulcimer", "Drawbar Organ", "Percussive Organ",
    "Rock Organ", "Church Organ", "Reed Organ", "Accordion",
    "Harmonica", "Tango Accordion", "Acoustic Guitar (nylon)",
    "Acoustic Guitar (steel)", "Electric Guitar (jazz)",
    "Electric Guitar (clean)", "Electric Guitar (muted)",
    "Overdriven Guitar", "Distortion Guitar", "Guitar Harmonics",
    "Acoustic Bass", "Electric Bass (finger)", "Electric Bass (pick)",
    "Fretless Bass", "Slap Bass 1", "Slap Bass 2", "Synth Bass 1",
    "Synth Bass 2", "Violin", "Viola", "Cello",
    "Contrabass", "Tremolo Strings", "Pizzicato Strings",
    "Orchestral Harp", "Timpani", "String Ensemble 1",
    "String Ensemble 2", "Synth Strings 1", "Synth Strings 2",
    "Choir Aahs", "Voice Oohs", "Synth Voice", "Orchestra Hit",
    "Trumpet", "Trombone", "Tuba", "Muted Trumpet",
    "French Horn", "Brass Section", "Synth Brass 1", "Synth Brass 2",
    "Soprano Sax", "Alto Sax", "Tenor Sax", "Baritone Sax",
    "Oboe", "English Horn", "Bassoon", "Clarinet",
    "Piccolo", "Flute", "Recorder", "Pan Flute",
    "Blown Bottle", "Shakuhachi", "Whistle", "Ocarina",
    "Lead 1 (square)", "Lead 2 (sawtooth)", "Lead 3 (calliope)",
    "Lead 4 (chiff)", "Lead 5 (charang)", "Lead 6 (voice)",
    "Lead 7 (fifths)", "Lead 8 (bass + lead)", "Pad 1 (new age)",
    "Pad 2 (warm)", "Pad 3 (polysynth)", "Pad 4 (choir)",
    "Pad 5 (bowed)", "Pad 6 (metallic)", "Pad 7 (halo)",
    "Pad 8 (sweep)", "FX 1 (rain)", "FX 2 (soundtrack)",
    "FX 3 (crystal)", "FX 4 (atmosphere)", "FX 5 (brightness)",
    "FX 6 (goblins)", "FX 7 (echoes)", "FX 8 (sci-fi)",
    "Sitar", "Banjo", "Shamisen", "Koto",
    "Kalimba", "Bagpipe", "Fiddle", "Shanai",
    "Tinkle Bell", "Agogo", "Steel Drums", "Woodblock",
    "Taiko Drum", "Melodic Tom", "Synth Drum", "Reverse Cymbal",
    "Guitar Fret Noise", "Breath Noise", "Seashore", "Bird Tweet",
    "Telephone Ring", "Helicopter", "Applause", "Gunshot"
};

// 常用音色的中文译名覆盖（其余回落到上面的英文全名）。
static const char* GM_CN[128] = {
    "钢琴", nullptr, nullptr, nullptr, nullptr, nullptr, "拨弦键琴", "击弦键琴",
    nullptr, "钟琴", "八音盒", "电颤琴", "马林巴", "木琴", "管钟", nullptr,
    "管风琴", "打击风琴", nullptr, "教堂管风琴", "簧风琴", "手风琴", "口琴",
    nullptr, "尼龙弦吉他", "钢弦吉他", "爵士吉他", "清音电吉他", "闷音电吉他",
    "过载吉他", "失真吉他", nullptr, "原声贝斯", "电贝斯", nullptr, "无品贝斯",
    nullptr, nullptr, "合成贝斯", nullptr, "小提琴", "中提琴", "大提琴",
    "低音提琴", "颤音弦乐", "拨奏弦乐", "竖琴", "定音鼓", "弦乐合奏", nullptr,
    "合成弦乐", nullptr, "合唱啊", "人声呜", "合成人声", "乐团击奏", "小号",
    "长号", "大号", "弱音小号", "圆号", "铜管组", nullptr, nullptr, "高音萨克斯",
    "中音萨克斯", "次中音萨克斯", "上低音萨克斯", "双簧管", nullptr, "大管",
    "单簧管", "短笛", "长笛", "竖笛", "排箫", nullptr, "尺八", "哨子", "陶笛",
    nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr,
    nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr,
    nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr,
    nullptr, "西塔琴", "班卓琴", "三味线", "筝", "卡林巴", "风笛", "民间提琴", "唢呐",
    nullptr, nullptr, "钢鼓", nullptr, nullptr, nullptr, nullptr, nullptr,
    nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr
};

std::string gmInstrumentName(int prog) {
    if (prog < 0 || prog >= 128) return std::string();
    if (GM_CN[prog]) return std::string(GM_CN[prog]);
    return std::string(GM_NAMES[prog]);
}

// GM Level 1 打击乐键位 35..81 的中文名。同族键位刻意共用一名：诊断要回答的是
// 「这段鼓里有什么」，35/36 两个底鼓分开报只会把清单撑长、把常见鼓件挤到「等」
// 后面。未定义的键位（比如 GM2 扩展的 82 以后）由 gmDrumName 回落成「鼓件 N」。
static const char* GM_DRUM_NAMES[] = {
    /*35*/ "底鼓", "底鼓", "边击", "军鼓", "拍手", "军鼓",
    /*41*/ "低音嗵鼓", "闭镲", "低音嗵鼓", "脚踏镲", "中音嗵鼓", "开镲",
    /*47*/ "中音嗵鼓", "高音嗵鼓", "碎音镲", "高音嗵鼓", "叮叮镲", "中国镲",
    /*53*/ "叮叮铃", "铃鼓", "水镲", "牛铃", "碎音镲", "颤音器",
    /*59*/ "叮叮镲", "高音邦戈", "低音邦戈", "弱音康加", "开放康加", "低音康加",
    /*65*/ "高音小鼓", "低音小鼓", "高音阿哥哥", "低音阿哥哥", "沙锤", "沙球",
    /*71*/ "短哨", "长哨", "短刮器", "长刮器", "响棒", "高音木鱼",
    /*77*/ "低音木鱼", "弱音刮葫芦", "开放刮葫芦", "弱音三角铁", "开放三角铁"
};

std::string gmDrumName(int note) {
    if (note < 35 || note > 81) return "鼓件 " + std::to_string(note);
    return std::string(GM_DRUM_NAMES[note - 35]);
}

std::map<int, int> partPrograms(const MidiData& data) {
    // 统计每条声部轨的主导通道与首音 tick。
    // 这张表是谱面页眉与 --list-tracks 诊断唯一的乐器名来源，两边都不能
    // 再各自去读 channelProgram，否则中途换音色的曲子会出现「诊断说小提琴、
    // 谱面写钢琴」这种自相矛盾的输出。
    //
    // 这里**不**再按通道 9 过滤（v1.198.0）：真正的鼓件音早在 applySysExDrumMode()
    // 里就被移出 data.notes、记进 drumNotesByTrack，能留在这里的通道 9 音符必然是
    // 被 GS/XG 恢复成普通乐器的旋律音。旧版有一句「鼓轨已在解析阶段丢弃，防御性
    // 再跳一次」，在 sysex_ch9_normal.mid 这种「中途把通道 10 改回普通乐器」的曲目
    // 上反而把整条声部从页眉里抹掉：谱面照常打出 `[Ch9 Piano] (8 音符)`，页眉却
    // 只剩 `Melody`，`--track 1` 时连「声部：」都不印。没被丢掉的音符就不是鼓音，
    // 派生的视图不该把上游已经做过的判断再拍一遍。
    std::map<int, std::map<int, int>> trackChanCount;  // track -> channel -> count
    std::map<int, long> trackFirstTick;                 // track -> 首音 tick
    for (const auto& n : data.notes) {
        trackChanCount[n.track][n.channel]++;
        auto fit = trackFirstTick.find(n.track);
        if (fit == trackFirstTick.end() || n.startTicks < fit->second)
            trackFirstTick[n.track] = n.startTicks;
    }
    std::map<int, int> out;
    for (auto& [tr, chans] : trackChanCount) {
        if (chans.empty()) continue;
        // 取音符最多的通道作为该声部的代表通道
        int bestCh = chans.begin()->first, bestN = -1;
        for (auto& [ch, c] : chans)
            if (c > bestN) { bestN = c; bestCh = ch; }
        // 按声部首音那一刻生效的音色取名：一首曲子中途 0xC0 换乐器时，
        // 前半首不该被标成最后那件乐器。没有时间轴记录时 programAt 会
        // 自动回退到 channelProgram，普通 GM 文件行为逐字节不变。
        const long firstTick = trackFirstTick.count(tr) ? trackFirstTick[tr] : 0;
        out[tr] = programAt(data, bestCh, firstTick);
    }
    return out;
}

std::vector<std::pair<std::string, std::string>> listParts(const MidiData& data) {
    const auto progs = partPrograms(data);
    std::vector<std::pair<std::string, std::string>> out;
    for (const auto& [tr, prg] : progs) {
        std::string name;
        auto it = data.trackNames.find(tr);
        if (it != data.trackNames.end() && !it->second.empty()) name = it->second;
        else name = "轨 " + std::to_string(tr);
        std::string inst;
        if (prg >= 0) inst = gmInstrumentName(prg);
        out.emplace_back(std::move(name), std::move(inst));
    }
    return out;
}

std::string dropControlChars(const std::string& s);
std::string squeezeWhitespace(const std::string& s);

// 页眉谱名显示口径（v1.322.0，#134）：三端（文本谱 / HTML <h3> / MusicXML
// <part-name> / SVG partname）共用同一把尺子——先丢控制字符（C0 除 \t\n\r
// 与 DEL），再把任意空白串（含换行 / TAB / 连续空格）压成一个空格并去首尾。
// 名字是文件内容，三端各写一套折叠就会给出三种形状：文本谱折好了、HTML 还
// 把换行原样印成两行、MusicXML 原样保留。SVG 在这一串之上再按像素宽度截断。
std::string displayName(const std::string& s) {
    return squeezeWhitespace(dropControlChars(s));
}

// 单行摘要里容不下换行：把任意空白串压成一个空格，并去掉首尾空白。
// HTML 本来就会这么折叠，文本谱不会——两端口径在这里对齐。
// （v1.322.0 起提到 notation.hpp 供三端页眉谱名共享，见 displayName。）
std::string squeezeWhitespace(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    bool pending = false;   // 前面已经有字，遇到空白就先记一笔
    for (char c : s) {
        if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
            if (!out.empty()) pending = true;
            continue;
        }
        if (pending) { out += ' '; pending = false; }
        out += c;
    }
    return out;
}

std::string partSummary(const MidiData& data) {
    auto parts = listParts(data);
    if (parts.empty()) return std::string();
    std::ostringstream os;
    os << "声部：";
    for (size_t i = 0; i < parts.size(); i++) {
        if (i) os << "，";
        // 轨名是文件里的裸字节：带换行就会把这个单行页眉撕成两半，
        // 带 ESC 就会在终端里执行。文档口径是丢掉，不是转义；再把剩下的
        // 空白压成一个空格，让文本谱和网页对同一个名字给出同样的形状
        // （HTML 本来就会把连续空白折叠成一个空格）。
        os << displayName(parts[i].first);
        if (!parts[i].second.empty()) os << "·" << parts[i].second;
    }
    return os.str();
}

std::vector<TrackSummary> trackSummaries(const MidiData& data) {
    std::vector<TrackSummary> out;
    const int n = data.trackCount > 0 ? data.trackCount : 0;
    if (n <= 0) return out;

    // 音色表必须与谱面页眉同源（partPrograms 的按轨音色时间轴），
    // 否则诊断说「小提琴」而谱面写「钢琴」，用户照诊断选轨会被误导。
    const auto progs = partPrograms(data);
    out.reserve((size_t)n);
    for (int t = 0; t < n; t++) {
        TrackSummary s;
        s.index = t;
        auto nit = data.trackNames.find(t);
        if (nit != data.trackNames.end()) s.name = nit->second;
        auto dit = data.drumNotesByTrack.find(t);
        if (dit != data.drumNotesByTrack.end()) s.drumNotes = dit->second;
        // 丢弃数来自解析层的逐颗计数（remove_if 里记的），不是「总的鼓通道
        // 音数」：恢复成普通乐器的音两颗都算，读错了就会把留下的音说成跳过。
        auto ddit = data.drumDroppedByTrack.find(t);
        if (ddit != data.drumDroppedByTrack.end()) s.drumDropped = ddit->second;
        // 鼓件名在这里统一映射：解析层只认音高，CLI、网页下拉框、空轨提示
        // 若各查一张表，同一份文件会报出三种鼓名。同族键位合并计数后按
        // 次数降序排，让最常听到的鼓件排在清单前面。
        auto dpit = data.drumPitchesByTrack.find(t);
        if (dpit != data.drumPitchesByTrack.end()) {
            std::map<std::string, int> byName;
            for (const auto& kv : dpit->second) {
                if (kv.second <= 0) continue;
                byName[gmDrumName(kv.first)] += kv.second;
            }
            for (const auto& kv : byName)
                s.drumInstruments.emplace_back(kv.first, kv.second);
            std::stable_sort(s.drumInstruments.begin(), s.drumInstruments.end(),
                             [](const auto& a, const auto& b) {
                                 if (a.second != b.second) return a.second > b.second;
                                 return a.first < b.first;
                             });
        }
        auto pit = progs.find(t);
        if (pit != progs.end() && pit->second >= 0) {
            s.program = pit->second;
            s.instrument = gmInstrumentName(pit->second);
        }
        out.push_back(std::move(s));
    }

    // 一次线性扫描把音符与歌词按轨归位：轨数是几十的量级，但文件可能有
    // 上万个音符，逐轨重扫就是 O(轨 × 音)。顺手记下每轨每通道的首音 tick：
    // 通道级乐器名要和 partPrograms 一样按时间轴取，不能读 channelProgram 末值。
    std::map<int, std::map<int, long>> trackChanFirstTick;
    for (const auto& nt : data.notes) {
        if (nt.track >= 0 && nt.track < n) {
            out[(size_t)nt.track].notes++;
            auto& cm = trackChanFirstTick[nt.track];
            auto it = cm.find(nt.channel);
            if (it == cm.end() || nt.startTicks < it->second)
                cm[nt.channel] = nt.startTicks;
        }
    }
    // 有旋律音却没有 0xC0 的轨：programAt 返回 -1 不是「读不出来」，而是
    // 「文件没声明」——按 GM 规范这种通道就是 0 号音色（钢琴），播放器也
    // 确实这么响。诊断里留一整段空白，用户会以为工具解析失败，所以把默认值
    // 写明；program 仍保持 -1，机器照样能区分「声明了」和「没声明」。
    // 这与 channelInstruments 不矛盾：那里答「各通道各自声明了什么」（空数组
    // ＝都没声明），这里答「这条轨听起来是什么」。
    for (auto& s : out) {
        if (s.notes > 0 && s.program < 0) s.instrument = "未指定（GM 默认为钢琴）";
    }
    // 歌词按「可唱音节」计，不数 0x05 事件：一条事件里写「春江花月夜」是 5 个字，
    // 而「@KMIDI」「-」「_」这些元数据 / 延续符一个字都不唱。此前直接数事件，
    // karaoke.mid 的 Vocal 轨有 9 条事件却只有 5 个音节，诊断写着「歌词 9 字」。
    for (const auto& c : lyricSyllablesByTrack(data)) {
        if (c.first >= 0 && c.first < n) out[(size_t)c.first].lyrics = c.second;
    }
    // 通道布局来自解析层（std::map 已按通道号升序）。note-on 数为 0 的通道
    // 理论上不会进表，这里仍挡一道，免得将来改成「记 0xC0 的通道」时冒出空项。
    for (const auto& kv : data.channelNotesByTrack) {
        if (kv.first < 0 || kv.first >= n) continue;
        for (const auto& ch : kv.second) {
            if (ch.second <= 0) continue;
            out[(size_t)kv.first].channels.push_back(ch);
            // 鼓件音也占一个通道位，但打击乐没有 GM 旋律音色名，别把通道 9
            // 标成「钢琴」（默认 program 0）——那比不说还误导。
            if ((ch.first & 0x0F) == 9) continue;
            long firstTick = 0;
            auto tit = trackChanFirstTick.find(kv.first);
            if (tit != trackChanFirstTick.end()) {
                auto cit = tit->second.find(ch.first);
                if (cit != tit->second.end()) firstTick = cit->second;
            }
            const std::string nm =
                gmInstrumentName(programAt(data, ch.first, firstTick));
            if (!nm.empty())
                out[(size_t)kv.first].channelInstruments.emplace_back(ch.first, nm);
        }
    }
    return out;
}

std::string drumInstrumentList(const TrackSummary& s, size_t maxItems,
                               bool withCount) {
    std::string out;
    const size_t n = std::min(maxItems, s.drumInstruments.size());
    for (size_t i = 0; i < n; i++) {
        if (i) out += withCount ? ", " : "、";
        out += s.drumInstruments[i].first;
        if (withCount) out += " " + std::to_string(s.drumInstruments[i].second);
    }
    if (s.drumInstruments.size() > n) out += " 等";
    return out;
}

double pitchBendOffset(const MidiData& data, long start, long end, int channel) {
    if (data.pitchBends.empty()) return 0.0;
    double sum = 0.0;
    int count = 0;
    for (const auto& pb : data.pitchBends) {
        if (pb.channel == channel && pb.tick >= start && pb.tick <= end) {
            sum += (pb.value - 8192) / 8192.0 * pb.range;
            count++;
        }
    }
    if (count > 0) return sum / count;
    // 区间内一个弯音事件都没有——不等于「此刻没有弯音」。0xE0 是**电平**不是
    // 脉冲：一条消息设定的值一直保持到同通道的下一条消息，所以音头之前设定、
    // 之后没再动过的弯音，整颗音都是按那个值发声的。v1.234.0 之前这里直接返回
    // 0（把「按住不放」当没发生）：`track_rpn_setup.mid` 的 RPN 把范围设成 ±12
    // 后满弯按住，4 颗音里后 3 颗谱面记 62/64/66，而任何播放器都响 74/76/78
    // ——整八度；`grace_bend.mid` / `edge/grace_bend_after.mid` 的 7 颗主音各低
    // 一个全音；`track_leak.mid` 的 ch1 那 7 颗同病。四份素材共 24 颗音、半音差
    // 合计 78。区间内**有**事件时仍按原口径取平均（滑音 / 揉弦的整体印象），
    // 只有「保持值」这一种形状走回落，滑音行为一个字节没动。
    double held = 0.0;
    long heldTick = -1;
    for (const auto& pb : data.pitchBends) {
        if (pb.channel != channel) continue;
        if (pb.tick >= start) continue;          // tick == start 已在上面的均值里
        if (pb.tick >= heldTick) {               // 升序表，同 tick 后者覆盖前者
            heldTick = pb.tick;
            held = (pb.value - 8192) / 8192.0 * pb.range;
        }
    }
    // CC121 归中：复位信号不进上面的均值表，但音头之前的复位要盖掉保持值。
    // 同 tick 归零优先——文件里 CC121 与弯音同 tick 时，回退场景下按
    // 「复位优先」处理，宁可记成没弯，也不能整份谱高一个八度。
    for (const auto& rs : data.bendResets) {
        if (rs.channel != channel || rs.tick >= start) continue;
        if (rs.tick >= heldTick) {
            heldTick = rs.tick;
            held = 0.0;
        }
    }
    return held;
}

void bendWindow(const NoteEvent& n, long* start, long* end) {
    // soundStartTicks < 0 表示这份数据没有走过解析层（单测直接构造的 MidiData，
    // 或走的是不经过 applyControllerSemantics 的入口）：退回记谱区间，与
    // v1.248 及以前完全一致，不会把老调用点的行为改掉。
    if (n.soundStartTicks >= 0) {
        *start = n.soundStartTicks;
        *end = n.soundStartTicks +
               (n.soundDurationTicks > 0 ? n.soundDurationTicks
                                         : std::max<long>(n.durationTicks, 1));
        return;
    }
    *start = n.startTicks;
    *end = n.startTicks + n.durationTicks;
}

int foldBendPitch(int pitch, double off, bool* folded) {
    if (folded) *folded = false;
    // NaN 安全：std::abs(NaN) >= 0.5 为假，直接原样返回——绝不能落到
    // `pitch += (int)round(NaN)`（未定义行为，MSVC 上得到 INT_MIN）。
    if (!(std::abs(off) >= 0.5)) return pitch;
    int p = pitch + (int)std::round(off);
    if (p >= 0 && p <= 127) return p;
    while (p > 127) p -= 12;
    while (p < 0) p += 12;
    if (folded) *folded = true;
    return p;
}

int correctedGracePitch(const NoteExpression& ne, const MidiData& data,
                        int channel) {
    if (!ne.hasGrace()) return ne.gracePitch;
    // 倚音自己的发声区间；与主音的 pitchBendOffset(start, start+duration)
    // 同口径。绝不再用「主音前 division/16」猜——那会把倚音结束后才落下的
    // 弯音算进倚音，谱面写 E4 而耳朵听到 D4（v1.213.0）。
    const double off = pitchBendOffset(data, ne.graceTicks, ne.graceTicksEnd,
                                       channel);
    return foldBendPitch(ne.gracePitch, off);
}

std::string formatJianpu(const MidiData& data, const KeyEstimate& key,
                           bool barNumbers, const std::vector<LyricLine>* lyrics) {
    const KeyMap keys(data, key);
    const BarGrid grid = barGridOf(data);
    const ExpressionMap expr(data);
    std::ostringstream os;
    // 按 track 分组（应用弯音修正，偏移口径与 HTML / MusicXML / 试听共用）。
    // 放在页眉之前：弯音修正可能把音推出 MIDI 音域并按八度折回，这件事必须
    // 写进页眉（网页版也能看到），而页眉是逐段拼出去的。
    int bendFolded = 0;
    std::map<int, std::vector<NoteEvent>> byTrack;
    for (auto n : data.notes) {
        bool folded = false;
        long bs = 0, be = 0;
        bendWindow(n, &bs, &be);
        n.pitch = foldBendPitch(n.pitch,
                                pitchBendOffset(data, bs, be, n.channel),
                                &folded);
        if (folded) ++bendFolded;
        byTrack[n.track].push_back(n);
    }
    os << keys.summary(grid)
       << "    " << meterSummary(data);
    std::string tempo = tempoSummary(data);
    if (!tempo.empty()) os << "    " << tempo;
    std::string parts = partSummary(data);
    if (!parts.empty()) os << "    " << parts;
    std::string pickup = pickupLabel(data);
    if (!pickup.empty()) os << "    " << pickup;
    const std::string exprSum = expr.summary();
    if (!exprSum.empty()) os << "    " << exprSum;
    // 鼓轨被丢弃这件事必须让用户看见，否则会以为谱子漏了内容。
    // 写进谱面头部而不是只打在命令行，网页版（WASM）才同样能看到。
    if (data.drumNotesSkipped > 0) {
        os << "    (已跳过 " << data.drumNotesSkipped << " 个打击乐音符)";
    }
    if (bendFolded > 0) {
        os << "    (弯音修正后有 " << bendFolded
           << " 个音越出 MIDI 音域，已按八度折回记谱)";
    }
    os << "\n----------------------------------------\n";

    // 选出旋律轨：和弦标记只给它。外部歌词（LRC/JSON）与 HTML/XML 走同一份
    // 证据；不传时 profileTracks 仍会读 data.midiLyrics，内置歌词口径不变。
    int mainTrack = pickMelodyTrack(data, lyrics);

    // 歌词归属（v1.185.0）：文本谱不印词，但「同音不同字」是否合并必须和
    // HTML/XML 读同一份分配结果。无歌词时为空，原有合并逻辑逐字不变。
    LyricAssignment lyricAssign;
    if (mainTrack >= 0) lyricAssign = resolveLyrics(data, lyrics, mainTrack);

    // 检测和弦(按小节)
    auto chords = detectChords(data, key, lyrics);
    std::map<long, std::string> chordByBar;
    for (const auto& c : chords) {
        chordByBar[c.startTick] = c.name;
    }

    // 同轨复调：一条轨常常同时装着两个声部（钢琴左右手写在同一个轨里、
    // 伴奏垫在人声轨下面）。简谱一行写不下两个声部，所以按声部拆成独立的
    // 谱行。单声部轨（绝大多数文件）走原样，输出与旧版逐字一致。
    struct PartView {
        int track = 0;
        int voice = 0;
        int voiceCount = 1;
        std::vector<NoteEvent> notes;
    };
    std::vector<PartView> partViews;
    for (auto& [t, ns] : byTrack) {
        const std::vector<int> vo = splitVoices(
            ns, 3, [&](const NoteEvent& n) { return expr.isGraceNote(n.startTicks, n.channel); });
        int voiceCount = 0;
        for (int v : vo) voiceCount = std::max(voiceCount, v + 1);
        if (voiceCount <= 1) {
            partViews.push_back({t, 0, 1, std::move(ns)});
            continue;
        }
        for (int v = 0; v < voiceCount; v++) {
            PartView pv;
            pv.track = t;
            pv.voice = v;
            pv.voiceCount = voiceCount;
            for (size_t i = 0; i < ns.size(); i++)
                if (vo[i] == v) pv.notes.push_back(ns[i]);
            if (!pv.notes.empty()) partViews.push_back(std::move(pv));
        }
    }

    // 一个音头上的字归最靠上的声部，和 HTML 的 wordVoice 同口径。
    // 文本谱虽不印词，合并闸门要知道哪两颗音各有自己的字。
    std::map<long, int> wordVoice;
    if (mainTrack >= 0)
        for (const auto& pv : partViews) {
            if (pv.track != mainTrack) continue;
            for (const auto& n : pv.notes) {
                auto wit = wordVoice.find(n.startTicks);
                if (wit == wordVoice.end() || pv.voice < wit->second)
                    wordVoice[n.startTicks] = pv.voice;
            }
        }

    for (const auto& pv : partViews) {
        const int t = pv.track;
        const auto& ns = pv.notes;
        // 旋律声部的「主要那条」才挂和弦与歌词：第二个声部跟着标一遍只是噪音。
        const bool isMain = (t == mainTrack && pv.voice == 0);
        // 轨名按「轨」判定，不按声部：否则主旋律的第二声部会被叫成「伴奏轨0」。
        const bool isMainTrack = (t == mainTrack);
        std::string label;
        auto it = data.trackNames.find(t);
        if (it != data.trackNames.end() && !it->second.empty()) {
            // 文档口径：控制字符丢掉、空白压成单空格。这是文本谱里的小标题，
            // 一行一条声部；轨名里的换行/ESC 会把它拆成两行、或把终端染红。
            label = displayName(it->second);
        } else {
            label = isMainTrack ? "旋律轨" : "伴奏轨" + std::to_string(t);
        }
        if (pv.voiceCount > 1)
            label += " · 声部" + std::to_string(pv.voice + 1);
        std::set<long> ownedSyllables;
        if (t == mainTrack)
            for (const auto& n : ns) {
                auto wit = wordVoice.find(n.startTicks);
                if (wit != wordVoice.end() && wit->second == pv.voice &&
                    lyricAssign.at.find(n.startTicks) != lyricAssign.at.end())
                    ownedSyllables.insert(n.startTicks);
            }
        // 先画谱行，再写小标题（v1.196.0）：标题里的「和弦: N 个」要报这条
        // 谱行**真印出去**的和弦个数，不能事后按整张和弦表去猜。
        std::set<std::string> usedChords;
        int usedNotes = 0;
        const std::string body =
            formatTrack(ns, keys, data, expr, isMain ? &chordByBar : nullptr,
                        barNumbers, &ownedSyllables,
                        isMain ? &usedChords : nullptr, &usedNotes);
        os << "[" << label << "] (" << usedNotes << " 音符)";
        if (isMain && !usedChords.empty()) {
            os << " · 和弦: " << usedChords.size() << " 个";
        }
        os << "\n" << body;
    }
    return os.str();
}

// ---- 旋律轨判定 ----
std::vector<TrackProfile> profileTracks(const MidiData& data,
                                       const std::vector<LyricLine>* lyrics) {
    std::vector<TrackProfile> out;
    std::map<int, std::vector<const NoteEvent*>> byTrack;
    for (const auto& n : data.notes) byTrack[n.track].push_back(&n);

    double barLen = data.timeSig.barLengthTicks(data.division);
    if (!(barLen > 0)) barLen = data.division * 4.0;

    // 内置歌词事件所在的轨是文件作者明确标出来的「人声轨」，比按音符数、
    // 单音率猜都可靠。format 0 或歌词分散在多轨时退回软证据：把歌词 tick
    // 当作行首，走下面原有的对齐打分。
    const int builtinLyricTrack = midiLyricTrack(data);
    std::vector<LyricLine> hints;
    if (lyrics && !lyrics->empty()) {
        hints = *lyrics;
    } else if (!data.midiLyrics.empty()) {
        for (const auto& s : normalizeMidiLyrics(data)) hints.push_back({s.tick, s.text});
    }

    for (auto& kv : byTrack) {
        const auto& ns = kv.second;
        TrackProfile p;
        p.track = kv.first;
        p.noteCount = ns.size();

        std::set<long> onsets;
        std::set<int> pitches;
        long sumPitch = 0;
        p.minPitch = 127;
        p.maxPitch = 0;
        for (const auto* n : ns) {
            onsets.insert(n->startTicks);
            pitches.insert(n->pitch);
            sumPitch += n->pitch;
            p.minPitch = std::min(p.minPitch, n->pitch);
            p.maxPitch = std::max(p.maxPitch, n->pitch);
        }
        p.onsetCount = onsets.size();
        p.distinctPitches = pitches.size();
        p.avgPitch = ns.empty() ? 0.0 : (double)sumPitch / (double)ns.size();
        p.polyphony = onsets.empty() ? 1.0 : (double)ns.size() / (double)onsets.size();

        // 歌词对齐：歌词行首的 tick 落在该轨某个音符的半个小节内，算命中一行。
        // LRC 的时间戳精度只到 10ms，且常与 MIDI 有几十毫秒偏差，容差不能太紧。
        if (!hints.empty()) {
            size_t hit = 0;
            for (const auto& line : hints) {
                for (const auto* n : ns) {
                    if (std::fabs((double)n->startTicks - (double)line.startTick) <= barLen * 0.5) {
                        hit++;
                        break;
                    }
                }
            }
            p.lyricAligned = hit * 2 >= hints.size();
        }

        double s = std::log((double)p.noteCount + 1.0);
        s -= (p.polyphony - 1.0) * 4.0;                       // 复音惩罚
        s += std::min<size_t>(p.distinctPitches, 12) * 0.25;  // 音高丰富度
        int range = p.maxPitch - p.minPitch;
        s += (range >= 12) ? 1.0 : range / 12.0;              // 音域
        if (p.lyricAligned) s += 4.0;
        if (p.track == builtinLyricTrack) s += 5.0;   // 文件自己标的人声轨，最强证据
        if (p.avgPitch < 48) s -= 1.5;                        // 低音区多半是贝斯
        p.score = s;
        out.push_back(p);
    }
    return out;
}

int pickMelodyTrack(const MidiData& data, const std::vector<LyricLine>* lyrics) {
    int best = -1;
    double bestScore = -1e9;
    for (const auto& p : profileTracks(data, lyrics)) {
        if (p.score > bestScore) { bestScore = p.score; best = p.track; }
    }
    return best;
}

// ---- 外部 JSON 歌词（v1.101.0：有界对象扫描，不再"找字面量"）----
// 宽松数字解析（定义见文件下方）。WASM 版默认关闭 C++ 异常，
// std::stoi / std::stod 遇到畸形输入会直接 abort 整个页面，故统一用它。
static double parseNum(const std::string& s, size_t from, size_t to);

// UTF-8 BOM（EF BB BF）：Windows 记事本存 UTF-8 时会自动加。LRC 逐行解析
// 要求 line[0]=='['，BOM 占掉首字节后整行歌词被静默丢掉；JSON 虽不受影响
// （find('{') 会跳过前缀），两个入口仍统一剥掉，保证 CLI / WASM / 单测同口径。
static void stripUtf8Bom(std::string& s) {
    if (s.size() >= 3 &&
        (unsigned char)s[0] == 0xEF &&
        (unsigned char)s[1] == 0xBB &&
        (unsigned char)s[2] == 0xBF)
        s.erase(0, 3);
}

// 歌词正文里裸 C0 控制字符（除 tab/LF/CR）与 DEL：MusicXML 的 xmlEscape()
// 会丢，JSON 的 \u0000 解码分支也会丢，唯独 HTML 页眉转义不会 —— 同一份
// 歌词三端口径不一致。两个纯文本入口统一过滤；正常文件不含这些字节，
// 输出逐字节零回归。
static void sanitizeLyricControls(std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (unsigned char c : s) {
        if (c == '\t' || c == '\n' || c == '\r' ||
            (c >= 0x20u && c != 0x7Fu))
            out.push_back((char)c);
    }
    if (out.size() != s.size()) s.swap(out);
}

static bool isJsonSpace(char ch) {
    return ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n';
}


// 读 4 位十六进制；任何一位非法都返回 false，绝不越界读。
static bool jsonHex4(const std::string& c, size_t p, unsigned& v) {
    if (p + 4 > c.size()) return false;
    unsigned r = 0;
    for (size_t k = 0; k < 4; ++k) {
        const char ch = c[p + k];
        unsigned d;
        if (ch >= '0' && ch <= '9')      d = (unsigned)(ch - '0');
        else if (ch >= 'a' && ch <= 'f') d = (unsigned)(ch - 'a') + 10u;
        else if (ch >= 'A' && ch <= 'F') d = (unsigned)(ch - 'A') + 10u;
        else return false;
        r = (r << 4) | d;
    }
    v = r;
    return true;
}

static void appendUtf8(std::string& out, unsigned cp) {
    if (cp < 0x80u) {
        out.push_back((char)cp);
    } else if (cp < 0x800u) {
        out.push_back((char)(0xC0u | (cp >> 6)));
        out.push_back((char)(0x80u | (cp & 0x3Fu)));
    } else if (cp < 0x10000u) {
        out.push_back((char)(0xE0u | (cp >> 12)));
        out.push_back((char)(0x80u | ((cp >> 6) & 0x3Fu)));
        out.push_back((char)(0x80u | (cp & 0x3Fu)));
    } else {
        out.push_back((char)(0xF0u | (cp >> 18)));
        out.push_back((char)(0x80u | ((cp >> 12) & 0x3Fu)));
        out.push_back((char)(0x80u | ((cp >> 6) & 0x3Fu)));
        out.push_back((char)(0x80u | (cp & 0x3Fu)));
    }
}

// UTF-16 LE/BE → UTF-8。代理对合成 U+10000..U+10FFFF，孤立代理与 C0/DEL
// 一律丢弃（与 skipJsonString 的 \uXXXX 分支同口径），任何分支都不产 U+FFFD。
// start 是首个码元的偏移：带 BOM 时 2（跳过 FF FE / FE FF），无 BOM 时 0。
// 尾部残缺的半个码元（奇数长度）直接忽略，不越界读。
static std::string decodeUtf16(const std::string& raw, size_t start,
                               bool littleEndian) {
    std::string out;
    unsigned high = 0;
    for (size_t i = start; i + 1 < raw.size(); i += 2) {
        const unsigned a = (unsigned char)raw[i];
        const unsigned b = (unsigned char)raw[i + 1];
        unsigned cp = littleEndian ? (a | (b << 8)) : ((a << 8) | b);
        if (high) {
            if (cp >= 0xDC00u && cp <= 0xDFFFu) {
                cp = 0x10000u + ((high - 0xD800u) << 10) + (cp - 0xDC00u);
                appendUtf8(out, cp);
                high = 0;
                continue;
            }
            high = 0;                         // 孤立高代理丢弃
        }
        if (cp >= 0xD800u && cp <= 0xDBFFu) { high = cp; continue; }
        if (cp >= 0xDC00u && cp <= 0xDFFFu) continue;  // 孤立低代理丢弃
        if (cp == 0u ||
            (cp < 0x20u && cp != '\t' && cp != '\n' && cp != '\r') ||
            cp == 0x7Fu) continue;
        appendUtf8(out, cp);
    }
    return out;
}

// 无 BOM UTF-16 的字节签名嗅探。UTF-16 里的 ASCII 段（LRC 时间戳、JSON 键名
// 与标点）形如 `5B 00` / `00 5B`——NUL 全挤在同一个奇偶位上。而合法 UTF-8 /
// GBK / Shift-JIS 歌词一个 NUL 都没有（真含 NUL 已是病态输入），所以「NUL
// 成密度且只在一侧」这个判据零误判，不会像「按字节对打分」那样把 GBK 抢走。
// 纯汉字的无 ASCII 文件（整份只有汉字、没有时间戳或键名）认不出来——那种内容
// 本来就不符合 LRC / JSON 语法，硬猜只会伤到 GBK。
// 样本量门槛不能省：4 字节 2 个 NUL 的碎片一眼看是 50%，按 90% 算却「达标」。
// 小样本只认 100% 单侧，样本够大（>= 8 个 NUL）才放宽到 90%——因为 U+4E00「一」
// 这类低字节为 0 的汉字会在**另一侧**留下 NUL，真实文件往往不是干净的一半一半。
static bool sniffUtf16NoBom(const std::string& raw, bool& littleEndian) {
    if (raw.size() < 6) return false;
    size_t nulEven = 0, nulOdd = 0;
    for (size_t i = 0; i < raw.size(); ++i) {
        if (raw[i] != '\0') continue;
        if (i & 1u) ++nulOdd; else ++nulEven;
    }
    const size_t total = nulEven + nulOdd;
    if (total < 3 || total * 8 < raw.size()) return false;
    if (nulOdd == total)  { littleEndian = true;  return true; }
    if (nulEven == total) { littleEndian = false; return true; }
    if (total >= 8) {
        if (nulOdd * 10 >= total * 9)  { littleEndian = true;  return true; }
        if (nulEven * 10 >= total * 9) { littleEndian = false; return true; }
    }
    return false;                                  // 两侧都有，当普通字节流
}

// 外部歌词文件的唯一字节归一入口：UTF-16 BOM 先转 UTF-8，其次识别无 BOM 的
// UTF-16，其余交给 textenc::normalize()（严格 UTF-8 原样返回，否则 GBK /
// Shift-JIS 打分，再不行按 CP1252 逐字节折叠）。LRC 的 readTextFile() 与
// JSON 的 parseLyrics() 都走这里，避免「同一份 GBK 歌词另存成 .json 就产出
// 非法 UTF-8 的 HTML 和打不开的 MusicXML」。
// 注意：纯文本入口（WASM set_lyrics 收到的 JS 字符串已是 Unicode）不做
// 字节转码，只走 stripUtf8Bom + sanitizeLyricControls。
std::string normalizeLyricFileBytes(const std::string& raw) {
    if (raw.size() >= 2) {
        const unsigned char a = (unsigned char)raw[0];
        const unsigned char b = (unsigned char)raw[1];
        if (a == 0xFFu && b == 0xFEu) {
            // FF FE 00 00 是 UTF-32LE BOM；按 UTF-16 解会变成满屏 NUL。
            // 不支持就干脆给空文本，让上层明确报「没解析出歌词行」。
            if (raw.size() >= 4 && (unsigned char)raw[2] == 0x00u &&
                (unsigned char)raw[3] == 0x00u) return {};
            return decodeUtf16(raw, 2, true);
        }
        if (a == 0xFEu && b == 0xFFu) return decodeUtf16(raw, 2, false);
        if (a == 0x00u && b == 0x00u && raw.size() >= 4 &&
            (unsigned char)raw[2] == 0xFEu && (unsigned char)raw[3] == 0xFFu)
            return {};                        // UTF-32BE BOM，同上
    }
    // 无 BOM 的 UTF-16（部分工具 / 脚本拼出来的 LRC、JSON）：NUL 是合法
    // UTF-8，不拦就会被 isValidUtf8() 放过，时间戳里全是 NUL、一行都解析不出。
    bool noBomLe = true;
    if (sniffUtf16NoBom(raw, noBomLe)) return decodeUtf16(raw, 0, noBomLe);
    return textenc::normalize(raw);
}

// 读一个 JSON 字符串字面量：q 必须指向起始 '"'，返回结束引号位置；out 非空时
// 写入解码后的内容。没有闭合引号一律返回 npos——旧版在 npos 上继续做 +1，
// 回绕成 0 后 pos 不再前进，形成无限循环并把整份文件逐字塞进谱面。
static size_t skipJsonString(const std::string& c, size_t q, std::string* out) {
    if (out) out->clear();
    if (q >= c.size() || c[q] != '"') return std::string::npos;
    for (size_t i = q + 1; i < c.size(); ++i) {
        const char ch = c[i];
        if (ch == '"') return i;
        if (ch == '\\' && i + 1 < c.size()) {
            const char e = c[++i];
            if (!out) continue;
            switch (e) {
                case '"':  out->push_back('"');  break;
                case '\\': out->push_back('\\'); break;
                case '/':  out->push_back('/');  break;
                case 'n':  out->push_back('\n'); break;
                case 'r':  out->push_back('\r'); break;
                case 't':  out->push_back('\t'); break;
                case 'b':  out->push_back('\b'); break;
                case 'f':  out->push_back('\f'); break;
                case 'u': {
                    // JSON 标准 \uXXXX：很多歌词工具默认把非 ASCII 转成它。
                    // 旧版走 default 只收下 'u'，后面 4 位 hex 当普通字符，
                    // 「你」变成字面 "u4F60" 印进谱面。
                    unsigned cp = 0;
                    if (jsonHex4(c, i + 1, cp)) {
                        i += 4;                 // i 指向第 4 位 hex
                        if (cp >= 0xD800u && cp <= 0xDBFFu) {
                            unsigned lo = 0;
                            if (i + 6 < c.size() && c[i + 1] == '\\' &&
                                c[i + 2] == 'u' && jsonHex4(c, i + 3, lo) &&
                                lo >= 0xDC00u && lo <= 0xDFFFu) {
                                cp = 0x10000u + ((cp - 0xD800u) << 10)
                                     + (lo - 0xDC00u);
                                i += 6;
                            } else {
                                cp = 0;         // 孤立高代理，丢弃
                            }
                        } else if (cp >= 0xDC00u && cp <= 0xDFFFu) {
                            cp = 0;             // 孤立低代理，丢弃
                        }
                        // \u0000 等 C0 控制字符不能变成 NUL 塞进 HTML /
                        // MusicXML；DEL 与孤立代理（cp=0）一并丢弃。绝不产 U+FFFD。
                        if (cp >= 0x20u && cp != 0x7Fu && cp <= 0x10FFFFu)
                            appendUtf8(*out, cp);
                    } else {
                        out->push_back('u');   // 畸形 \u 按字面降级
                    }
                    break;
                }
                default:   out->push_back(e);   break;  // 未知转义按字面收下
            }
        } else if (out) {
            out->push_back(ch);
        }
    }
    return std::string::npos;
}

// 在 [from, to) 内找 JSON key 字面量，跳过所有字符串值。单纯 find() 会把歌词
// 正文里出现的 "start_beat" 当成下一个字段，进而把词挂错位置。
// endOut 返回该 key 的**结束引号**位置：键名可能是 "\u0074ext" 这类转义形式，
// 长度不能按字面量写死，冒号和值引号一律从 endOut+1 开始找。
static size_t findJsonKey(const std::string& c, const char* name,
                          size_t from, size_t to,
                          size_t* endOut = nullptr) {
    if (endOut) *endOut = std::string::npos;
    if (to > c.size()) to = c.size();
    for (size_t i = from; i < to;) {
        if (c[i] != '"') { ++i; continue; }
        std::string s;
        const size_t e = skipJsonString(c, i, &s);
        if (e == std::string::npos) return std::string::npos;
        if (s == name) {
            if (endOut) *endOut = e;
            return i;
        }
        i = e + 1;
        if (i >= to) break;
    }
    return std::string::npos;
}

// 找对象的结束 '}'，跳过字符串里的花括号（歌词 "世}界" 不该切断对象）。
static size_t findObjectEnd(const std::string& c, size_t objStart) {
    for (size_t i = objStart + 1; i < c.size();) {
        if (c[i] == '"') {
            const size_t e = skipJsonString(c, i, nullptr);
            if (e == std::string::npos) return c.size();
            i = e + 1;
            continue;
        }
        if (c[i] == '}') return i;
        ++i;
    }
    return c.size();
}

// 取扩展名并转小写。点必须落在最后一段路径里，否则 "a.dir/b" 会把
// ".dir/b" 当成扩展名（Windows 上还可能是反斜杠分隔）。
static std::string lyricExtLower(const std::string& path) {
    const size_t slash = path.find_last_of("/\\");
    const size_t dot = path.find_last_of('.');
    if (dot == std::string::npos) return {};
    if (slash != std::string::npos && dot < slash) return {};
    std::string ext = path.substr(dot);
    for (char& c : ext) c = (char)std::tolower((unsigned char)c);
    return ext;
}

// 内容嗅探：只读第一个标签/括号，不做全文猜测。
//   [00:12.00] / [ti:…] / [offset:±500]  → LRC（标签里有冒号）
//   [{…}] / ["…"] / [1,2]                → JSON（第一个有效字符不是标签）
//   不以 [ 开头                          → JSON
// 判据只看「第一个 ] 之前有没有冒号」，几十字节就够，不会把长文件读两遍。
static bool lyricLooksLikeLrc(const std::string& text) {
    size_t i = 0;
    if (text.size() >= 3 && (unsigned char)text[0] == 0xEF &&
        (unsigned char)text[1] == 0xBB && (unsigned char)text[2] == 0xBF)
        i = 3;                                     // 自带 BOM 的文本
    while (i < text.size() && (text[i] == ' ' || text[i] == '\t' ||
                               text[i] == '\r' || text[i] == '\n'))
        ++i;                                       // 前导空行
    if (i >= text.size() || text[i] != '[') return false;
    ++i;
    while (i < text.size() && (text[i] == ' ' || text[i] == '\t')) ++i;
    if (i >= text.size()) return false;
    const char c = text[i];
    if (c == '{' || c == '"' || c == ']') return false;   // 是 JSON 数组/对象
    const size_t close = text.find(']', i);
    if (close == std::string::npos || close - i > 64) return false;
    return text.find(':', i) < close;
}

LyricFormat detectLyricFormat(const std::string& path, const std::string& content) {
    const std::string ext = lyricExtLower(path);
    if (ext == ".lrc") return LyricFormat::Lrc;
    if (ext == ".json") return LyricFormat::Json;
    // 扩展名不认识（含没有扩展名）：按内容判定，绝不让文件名决定命运。
    return lyricLooksLikeLrc(content) ? LyricFormat::Lrc : LyricFormat::Json;
}

// 解析 JSON 歌词文本本身（纯逻辑，便于单测）。文件入口 parseLyrics 只负责读盘。
std::vector<LyricSyllable> parseLyricsText(const std::string& contentRaw, int division,
                                            size_t* dropped) {
    if (dropped) *dropped = 0;       // 输出参数，入口清零
    std::string content = contentRaw;
    stripUtf8Bom(content);
    sanitizeLyricControls(content);
    std::vector<LyricSyllable> result;

    // start_beat 是用户给的外部数字。判据沿用 v1.100.1 的平台无关 512 小节
    // cap（Linux 的 long 是 64 位，绝不能拿 LONG_MAX 当业务上界）。
    const int safeDiv = std::max(std::abs(division), 1);
    const double unit = (double)safeDiv;
    const double capTicks = (double)timelineCapTicks(safeDiv);
    const double maxBeat = capTicks / unit;

    size_t pos = 0;
    while (pos < content.size()) {
        const size_t objStart = content.find('{', pos);
        if (objStart == std::string::npos) break;
        const size_t objEnd = findObjectEnd(content, objStart);
        // 每轮严格前进：objEnd 可能是 content.size()（未闭合对象），也不能让
        // 下一轮又命中同一个 '{'。这是 P0「畸形 JSON 挂起」的硬保障。
        size_t nextPos = (objEnd < content.size()) ? objEnd + 1 : content.size();
        if (nextPos <= objStart) nextPos = objStart + 1;

        size_t keyEnd = std::string::npos, textEnd = std::string::npos;
        const size_t key = findJsonKey(content, "start_beat", objStart, objEnd,
                                       &keyEnd);
        const size_t textPos = findJsonKey(content, "text", objStart, objEnd,
                                           &textEnd);
        // 没有这两个字段的对象不是歌词行（例如外层元数据），静默跳过。
        if (key == std::string::npos || textPos == std::string::npos ||
            keyEnd == std::string::npos || textEnd == std::string::npos) {
            pos = nextPos;
            continue;
        }
        auto dropOne = [&]() {
            if (dropped) ++*dropped;
            pos = nextPos;
        };

        // "start_beat" 后面必须是冒号 + 数字，数字只在该对象内取。
        // 从真实结束引号之后找，键名写成 "\u0073tart_beat" 也能正确定位。
        const size_t colon = content.find(':', keyEnd + 1);
        if (colon == std::string::npos || colon >= objEnd) { dropOne(); continue; }
        size_t end = content.find_first_of(",}", colon + 1);
        if (end == std::string::npos || end > objEnd) end = objEnd;
        const double beatNum = parseNum(content, colon + 1, end);

        // "text" 后面只允许「空白 + 恰好一个冒号 + 空白 + 字符串字面量」。
        // 旧版按字面量长度 find('"')，遇到 "text":123 会抓到下一个对象里的
        // 引号，把 JSON 源码字符 s/t/a/r/t 当歌词印进谱面；键名被写成
        // "\u0074ext" 时更会连冒号都找不到，整行被静默丢弃。
        size_t q1 = std::string::npos;
        if (textEnd < objEnd) {
            size_t j = textEnd + 1;
            while (j < objEnd && isJsonSpace(content[j])) ++j;
            if (j < objEnd && content[j] == ':') {
                ++j;
                while (j < objEnd && isJsonSpace(content[j])) ++j;
                if (j < objEnd && content[j] == '"') q1 = j;
            }
        }
        const bool shapeOk = (q1 != std::string::npos);
        std::string line;
        const size_t q2 = shapeOk ? skipJsonString(content, q1, &line)
                                  : std::string::npos;
        if (q2 == std::string::npos || q2 >= objEnd) { dropOne(); continue; }

        if (!std::isfinite(beatNum) || beatNum < -maxBeat || beatNum > maxBeat) {
            dropOne();
            continue;
        }
        const long beat = (long)beatNum;
        double startD = (double)beat * division;
        if (startD > capTicks) startD = capTicks;
        if (startD < -capTicks) startD = -capTicks;

        // 按字拆分，每个字分配一个 tick（均匀分布在该行的 beat 范围内）。
        const long startTick = (long)startD;
        size_t nextKeyEnd = std::string::npos;
        const size_t nextStart = findJsonKey(content, "start_beat",
                                             objEnd, content.size(),
                                             &nextKeyEnd);
        long lineLenTicks = division * 4;  // 默认 4 拍
        if (nextStart != std::string::npos && nextKeyEnd != std::string::npos) {
            const size_t nc = content.find(':', nextKeyEnd + 1);
            if (nc != std::string::npos) {
                size_t ne = content.find_first_of(",}", nc + 1);
                if (ne == std::string::npos) ne = content.size();
                const double nextNum = parseNum(content, nc + 1, ne);
                // 下一行 beat 离谱 / 倒序时退回默认 4 拍，不做溢出减法。
                const double spanD = (nextNum - beatNum) * division;
                if (std::isfinite(spanD) && spanD >= 0 && spanD <= capTicks)
                    lineLenTicks = (long)spanD;
            }
        }
        if (lineLenTicks < 0) lineLenTicks = 0;
        const long maxSpan = LONG_MAX - startTick;
        if (lineLenTicks > maxSpan) lineLenTicks = maxSpan;
        const long perChar = lineLenTicks / std::max((int)line.size(), 1);
        for (size_t i = 0; i < line.size(); i++) {
            // UTF-8 中文字符：每个字 3 字节
            size_t charLen = 1;
            const unsigned char c = (unsigned char)line[i];
            if ((c & 0xE0) == 0xC0) charLen = 2;
            else if ((c & 0xF0) == 0xE0) charLen = 3;
            else if ((c & 0xF8) == 0xF0) charLen = 4;
            if (i + charLen > line.size()) break;
            result.push_back({startTick + (long)i * perChar, line.substr(i, charLen)});
            i += charLen - 1;
        }
        pos = nextPos;
    }
    return result;
}

std::vector<LyricSyllable> parseLyrics(const std::string& jsonPath, int division,
                                       size_t* dropped) {
    std::ifstream f(jsonPath);
    if (!f.is_open()) {
        if (dropped) *dropped = 0;
        return {};
    }
    std::string content((std::istreambuf_iterator<char>(f)),
                        std::istreambuf_iterator<char>());
    // 与 LRC 的 readTextFile() 同口径：GBK / Shift-JIS / CP1252 / UTF-16 BOM
    // 都在这里归一成合法 UTF-8，parseLyricsText 只看纯文本。
    return parseLyricsText(normalizeLyricFileBytes(content), division, dropped);
}

// 解析LRC歌词文件: [mm:ss.xx]歌词
// ---- LRC 解析（秒 -> tick 一律走 TempoTimeline）----
// 宽松数字解析。WASM 版默认关闭 C++ 异常，std::stoi / std::stod 遇到畸形输入
// 会直接 abort（整个页面崩掉），所以这里手写一个不抛异常的版本，非法内容按 0 处理。
static double parseNum(const std::string& s, size_t from, size_t to) {
    if (to > s.size()) to = s.size();
    size_t i = from;
    while (i < to && (s[i] == ' ' || s[i] == '\t')) i++;
    bool neg = false;
    if (i < to && (s[i] == '-' || s[i] == '+')) { neg = (s[i] == '-'); i++; }
    double v = 0;
    bool frac = false;
    double scale = 1;
    for (; i < to; i++) {
        char c = s[i];
        if (c >= '0' && c <= '9') {
            if (frac) { scale /= 10.0; v += (c - '0') * scale; }
            else v = v * 10.0 + (c - '0');
        } else if (c == '.') {
            if (frac) break;
            frac = true;
        } else {
            break;
        }
    }
    return neg ? -v : v;
}

static std::string lowerAscii(std::string v) {
    for (char& c : v) if (c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
    return v;
}

// [offset:±毫秒] 是所有时间戳的整体平移量（正=歌词延后）。多个取最后一个，
// 这与主流播放器的「最后一个生效」一致；毫秒值只在这里换成秒，不碰 tick。
static double lrcOffsetSeconds(const std::string& lrc) {
    double off = 0.0;
    size_t pos = 0;
    while (pos < lrc.size()) {
        size_t nl = lrc.find('\n', pos);
        if (nl == std::string::npos) nl = lrc.size();
        const std::string line = lowerAscii(lrc.substr(pos, nl - pos));
        size_t p = 0;
        while ((p = line.find("[offset:", p)) != std::string::npos) {
            size_t close = line.find(']', p);
            if (close == std::string::npos) break;
            off = parseNum(lrc, pos + p + 8, pos + close) / 1000.0;
            p = close + 1;
        }
        pos = (nl >= lrc.size()) ? lrc.size() : nl + 1;
    }
    return off;
}

// 小数位按「位数」定权重：1 位 = 十分之一、2 位 = 百分之一、3 位 = 毫秒。
// LRC 里 .5 / .50 / .500 都是 0.5 秒，写 4 位以上只取前 3 位。
static double lrcFraction(const std::string& digits) {
    double v = 0.0, scale = 1.0;
    const size_t n = digits.size() > 3 ? 3 : digits.size();
    for (size_t i = 0; i < n; i++) {
        scale /= 10.0;
        v += (digits[i] - '0') * scale;
    }
    return v;
}

static bool lrcAllDigits(const std::string& s) {
    if (s.empty()) return false;
    for (char c : s) if (c < '0' || c > '9') return false;
    return true;
}

// 把一段「整数[.小数]」拆成整数值与小数位字符串。整数位允许为空（`.50` = 0.5），
// 这是旧版 parseNum 就接受过的写法，不趁这次收紧。
static bool lrcSplitNumber(const std::string& s, double& whole,
                           std::string& frac) {
    const size_t dot = s.find('.');
    const std::string w = (dot == std::string::npos) ? s : s.substr(0, dot);
    frac = (dot == std::string::npos) ? std::string() : s.substr(dot + 1);
    if (!w.empty() && !lrcAllDigits(w)) return false;
    if (w.empty() && frac.empty()) return false;
    if (!frac.empty() && !lrcAllDigits(frac)) return false;
    // 用 double 累加：畸形文件里可能出现几十位数字，整数累加会溢出成 UB，
    // 而这里最终只要能算出秒数再由 secondsToTickChecked 判上限即可。
    whole = 0.0;
    for (char c : w) whole = whole * 10.0 + (c - '0');
    return true;
}

// 解析一个时间戳标签（已去掉方括号）。返回 false = 不是时间戳（元数据 / 畸形）。
//
// LRC 的规范单元是 mm:ss[.xx]，但真实文件里长出了几种写法。旧版只按「第一个
// 冒号」切一刀，后半段交给 parseNum —— 而 parseNum 见到第二个冒号就停：
//   [00:05:50]    冒号式百分秒（部分播放器 / 导出工具这么写）-> 5.00s，慢半秒
//   [00:00:05.00] 小时级时间戳                                 -> 0.00s，整首堆到曲首
// 两种都是静默失准，谁也不报错。这里按「冒号段数 + 末段有没有小数点」显式分派：
//   2 段  mm:ss[.frac]                    规范写法
//   3 段  · 末段带 '.' → hh:mm:ss[.frac]  超过一小时的录音
//         · 末段纯数字 → mm:ss:cc         冒号式百分秒
// 括号内两侧空白（[ 00:05.00 ]）也一并接受——旧版会连整行一起丢掉。
static bool parseLrcTimestamp(const std::string& tag, double& outSec) {
    size_t a = 0, b = tag.size();
    while (a < b && (tag[a] == ' ' || tag[a] == '\t')) a++;
    while (b > a && (tag[b - 1] == ' ' || tag[b - 1] == '\t')) b--;
    if (a >= b) return false;
    // 必须数字开头：ti: / ar: / offset: 这类元数据在这里一律不是时间戳
    if (tag[a] < '0' || tag[a] > '9') return false;

    std::vector<std::string> seg;
    size_t start = a;
    for (size_t i = a; i < b; i++) {
        if (tag[i] != ':') continue;
        seg.push_back(tag.substr(start, i - start));
        start = i + 1;
        if (seg.size() > 2) return false;   // [a:b:c:d] 没有公认含义
    }
    seg.push_back(tag.substr(start, b - start));
    if (seg.size() < 2) return false;       // 没有冒号就不是时间戳

    double first = 0;
    std::string firstFrac;
    if (!lrcSplitNumber(seg[0], first, firstFrac) || !firstFrac.empty())
        return false;                       // 首段只许整数

    if (seg.size() == 2) {
        double ss = 0;
        std::string frac;
        if (!lrcSplitNumber(seg[1], ss, frac)) return false;
        outSec = first * 60.0 + ss + lrcFraction(frac);
        return true;
    }

    double mid = 0;
    std::string midFrac;
    if (!lrcSplitNumber(seg[1], mid, midFrac) || !midFrac.empty())
        return false;                       // 中段只许整数
    if (seg[2].find('.') != std::string::npos) {
        double ss = 0;
        std::string frac;
        if (!lrcSplitNumber(seg[2], ss, frac)) return false;
        outSec = first * 3600.0 + mid * 60.0 + ss + lrcFraction(frac);
        return true;
    }
    if (!lrcAllDigits(seg[2])) return false;   // 冒号式百分秒，纯数字
    outSec = first * 60.0 + mid + lrcFraction(seg[2]);
    return true;
}

// 增强型 LRC（Enhanced LRC / A2 扩展）在行内用 <mm:ss.xx> 标每个字的时刻：
//   [00:12.00]<00:12.00>你<00:12.40>好<00:12.80>吗
// 这些标签不是歌词字。旧版把行内剩余原串整段当文字，于是 <00:00.00> 被拆成
// 一串 "<" "0" "0" ":" 音节印进谱面（HTML 里能看到 &lt; 0 0 :），还把「共 N
// 字」撑大——实测 8 个字变 36 个字，连带触发「这一段的字比旋律音多」误报。
// 这里只剥掉**能解析成时间戳**的尖括号标签；歌词正文里偶尔出现的其它尖括号
// 原样保留，不擅自吞字符。
// 从 p 起是不是一个（可能被截断的）LRC 时间标签本体：mm:ss / h:mm:ss，
// 允许带毫秒。只认「数字 + 冒号 + 数字」这种紧邻形状，中间有空格或汉字就
// 不算——`<3 心:跳` 里的冒号在三个字之外，不该被当成标签。
static bool lrcTagPrefixAt(const std::string& s, size_t p, size_t& after) {
    size_t i = p;
    int n = 0;
    while (i < s.size() && s[i] >= '0' && s[i] <= '9' && n < 3) { ++i; ++n; }
    if (n == 0 || i >= s.size() || s[i] != ':') return false;
    ++i;
    n = 0;
    while (i < s.size() && s[i] >= '0' && s[i] <= '9' && n < 2) { ++i; ++n; }
    if (n == 0) return false;
    if (i < s.size() && s[i] == '.') {
        size_t j = i + 1;
        int m = 0;
        while (j < s.size() && s[j] >= '0' && s[j] <= '9' && m < 3) { ++j; ++m; }
        if (m > 0) i = j;
    }
    after = i;
    return true;
}

static std::string stripEnhancedLrcTags(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    size_t i = 0;
    while (i < s.size()) {
        if (s[i] != '<') {
            out.push_back(s[i++]);
            continue;
        }
        const size_t close = s.find('>', i + 1);
        if (close == std::string::npos) {
            // 没有右尖括号的截断标签（`<00:00.50`）。旧实现只要「数字打头且
            // 后面出现过冒号」就把**整行剩下的字**全丢掉：`[00:01.00]<3 心:跳`
            // 直接变成空行（控制台报「歌词已加载: 0 行」），`前半<00:01.5后半`
            // 丢掉后半句。
            //
            // 现在只按形状认标签：真的像时间标签（数字:数字，中间无空白）就
            // 跳过标签本体、继续处理后面的正文；不像的就当普通字符输出。
            size_t after = 0;
            if (lrcTagPrefixAt(s, i + 1, after)) {
                i = after;
                continue;
            }
            out.push_back(s[i++]);
            continue;
        }
        double sec = 0;
        if (parseLrcTimestamp(s.substr(i + 1, close - i - 1), sec)) {
            i = close + 1;                     // 逐字时间标签：丢掉
            continue;
        }
        out.push_back(s[i++]);                 // 不是时间戳，按普通字符处理
    }
    return out;
}

// 一行里可以有多个 [mm:ss.xx]（同一句词在副歌重复出现），也可以有
// [ti:] / [ar:] / [offset:] 这类元数据。首个标签不是时间戳时整行跳过。
static void lrcTimestamps(const std::string& line,
                          std::vector<double>& secs, std::string& text) {
    size_t p = 0;
    while (p < line.size() && line[p] == '[') {
        size_t close = line.find(']', p);
        if (close == std::string::npos) break;
        const std::string tag = line.substr(p + 1, close - p - 1);
        double sec = 0;
        if (parseLrcTimestamp(tag, sec)) {
            secs.push_back(sec);
        } else if (secs.empty()) {
            return;  // 元数据行 / 畸形行，不当歌词
        }
        p = close + 1;
    }
    text = stripEnhancedLrcTags(line.substr(p));
    while (!text.empty() &&
           (text.back() == '\r' || text.back() == ' ' || text.back() == '\t'))
        text.pop_back();
}

// 唯一的时间戳换算点：offset 先叠到秒上，再由 tempo map 反解成 tick。
static std::vector<LyricLine> parseLrcTextImpl(const std::string& lrcRaw,
                                               const TempoTimeline& tl,
                                               size_t* dropped) {
    if (dropped) *dropped = 0;   // 输出参数，见 parseLyrics
    std::string lrc = lrcRaw;
    stripUtf8Bom(lrc);
    sanitizeLyricControls(lrc);
    const double off = lrcOffsetSeconds(lrc);
    std::vector<LyricLine> out;
    size_t pos = 0;
    while (pos < lrc.size()) {
        size_t nl = lrc.find('\n', pos);
        if (nl == std::string::npos) nl = lrc.size();
        std::string line = lrc.substr(pos, nl - pos);
        pos = (nl >= lrc.size()) ? lrc.size() : nl + 1;
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty() || line[0] != '[') continue;

        std::vector<double> secs;
        std::string text;
        lrcTimestamps(line, secs, text);
        if (text.empty()) continue;
        for (double s : secs) {
            long tick = 0;
            if (!tl.secondsToTickChecked(s + off, tick)) {
                // 秒数换算成 tick 会溢出 32 位 long：留着只会让歌词被静默
                // 挂到曲首（或整行消失）。显式丢弃，由调用方提示用户。
                if (dropped) ++*dropped;
                continue;
            }
            out.push_back({tick, text});
        }
    }
    // 多时间戳 + offset 可能让行顺序打乱，下游 assignLyrics 依赖升序
    std::stable_sort(out.begin(), out.end(),
                     [](const LyricLine& a, const LyricLine& b) {
                         return a.startTick < b.startTick;
                     });
    return out;
}

static std::string readTextFile(const std::string& path) {
    std::ifstream f(path);
    if (!f.is_open()) return {};
    const std::string raw((std::istreambuf_iterator<char>(f)),
                          std::istreambuf_iterator<char>());
    // 老 LRC 常见 GBK / Shift-JIS / UTF-16 BOM；归一后再交给按字节切行的
    // 解析器，否则中文歌词会以非法 UTF-8 混进 HTML / MusicXML。
    // 与 parseLyrics() 共用同一个入口，JSON / LRC 不再两套口径。
    return normalizeLyricFileBytes(raw);
}

std::vector<LyricLine> parseLrcText(const std::string& lrc, const MidiData& data,
                                    size_t* dropped) {
    return parseLrcTextImpl(lrc, TempoTimeline(data), dropped);
}

std::vector<LyricLine> parseLrcText(const std::string& lrc, int division, int bpm,
                                    size_t* dropped) {
    if (division <= 0 || bpm <= 0) return {};
    // 旧签名没有 tempo map，按曲首单速构造一条等价时间轴
    const std::vector<TempoPoint> one{{0, (double)bpm}};
    return parseLrcTextImpl(lrc, TempoTimeline(one, division), dropped);
}

std::vector<LyricLine> parseLrcLines(const std::string& lrcPath, const MidiData& data,
                                     size_t* dropped) {
    return parseLrcTextImpl(readTextFile(lrcPath), TempoTimeline(data), dropped);
}

std::vector<LyricLine> parseLrcLines(const std::string& lrcPath, int division, int bpm,
                                     size_t* dropped) {
    return parseLrcText(readTextFile(lrcPath), division, bpm, dropped);
}

// 按字拆成音节（旧接口）。行长按「4 秒」换算：用时间轴双向查询，
// 变速段里 4 秒对应的 tick 数会跟着变，不会像固定 secPerBeat 那样失真。
static std::vector<LyricSyllable> parseLrcSyllables(const std::string& lrc,
                                                    const TempoTimeline& tl,
                                                    size_t* dropped) {
    std::vector<LyricSyllable> result;
    const auto lines = parseLrcTextImpl(lrc, tl, dropped);
    for (const auto& ln : lines) {
        int charCount = 0;
        for (size_t i = 0; i < ln.text.size(); ) {
            unsigned char c = ln.text[i];
            int charLen = (c & 0xE0) == 0xC0 ? 2 : (c & 0xF0) == 0xE0 ? 3
                        : (c & 0xF8) == 0xF0 ? 4 : 1;
            if (i + charLen > ln.text.size()) break;
            charCount++;
            i += charLen;
        }
        if (charCount == 0) continue;
        long endTick = 0;
        if (!tl.secondsToTickChecked(tl.tickToSeconds(ln.startTick) + 4.0, endTick))
            continue;
        const long perChar = std::max<long>(0, endTick - ln.startTick) / charCount;
        long idx = 0;
        for (size_t i = 0; i < ln.text.size(); ) {
            unsigned char c = ln.text[i];
            int charLen = (c & 0xE0) == 0xC0 ? 2 : (c & 0xF0) == 0xE0 ? 3
                        : (c & 0xF8) == 0xF0 ? 4 : 1;
            if (i + charLen > ln.text.size()) break;
            result.push_back({ln.startTick + idx * perChar, ln.text.substr(i, charLen)});
            i += charLen;
            idx++;
        }
    }
    return result;
}

std::vector<LyricSyllable> parseLrc(const std::string& lrcPath, const MidiData& data,
                                    size_t* dropped) {
    return parseLrcSyllables(readTextFile(lrcPath), TempoTimeline(data), dropped);
}

std::vector<LyricSyllable> parseLrc(const std::string& lrcPath, int division, int bpm,
                                    size_t* dropped) {
    if (division <= 0 || bpm <= 0) return {};
    const std::vector<TempoPoint> one{{0, (double)bpm}};
    return parseLrcSyllables(readTextFile(lrcPath), TempoTimeline(one, division), dropped);
}

int tempoChangeCount(const MidiData& data) {
    // 折叠后的记号数减掉曲首那一个，才是「中途变了几次速」。
    // 一段渐慢从 17 个事件收敛成 1 个记号，提示语里的数字才对得上读者
    // 在谱面上数得到的标记。末小节之后的变速没有谱行承载，不计入（v1.283.0）。
    const BarGrid grid = barGridOf(data);
    const long spanEnd = notatedSpanEnd(data, grid);
    size_t n = 0;
    for (const auto& m : tempoMarksOf(data))
        if (m.tick < spanEnd) n++;
    return n > 0 ? (int)n - 1 : 0;
}

int tempoRampCount(const MidiData& data) {
    // 与 tempoChangeCount 同一把尺子（v1.284.0）：末小节之后那段渐快 / 渐慢
    // 没有谱行承载，web 提示不能再说「其中 N 处渐快渐慢，谱面按 rit./accel.
    // 收成一个记号」——三端谱面一处都没有。旧版直接遍历 tempoMarksOf 的
    // 非 Step 记号，尾巴上多长一段 rit. 就多报一处。
    const BarGrid grid = barGridOf(data);
    const long spanEnd = notatedSpanEnd(data, grid);
    int n = 0;
    for (const auto& m : tempoMarksOf(data))
        if (m.tick < spanEnd && m.kind != TempoMarkKind::Step) n++;
    return n;
}

// ---- 速度标记折叠 ----
//
// 时间轴（TempoTimeline）必须逐点保留 —— 几十个自动化节点是算准秒数的唯一
// 依据。但谱面只该有 `rit.` / `accel.` 一个记号（见 notation.hpp 的说明）。
// 这里做的是「事件 -> 符号」的收敛，不改 data 里的任何东西。
std::vector<TempoMark> tempoMarksOf(const MidiData& data) {
    std::vector<TempoMark> marks;

    // 先归一化：排序、同 tick 后写覆盖、丢弃非法 BPM。与 TempoTimeline 用
    // 同一套规则，否则「时间轴按 3 个点算、谱面按 4 个点标」这种错位迟早出现。
    std::vector<TempoPoint> pts = data.tempoChanges;
    std::stable_sort(pts.begin(), pts.end(),
                     [](const TempoPoint& a, const TempoPoint& b) { return a.tick < b.tick; });
    std::vector<TempoPoint> uniq;
    for (const auto& p : pts) {
        if (p.bpm <= 0 || p.tick < 0) continue;
        if (!uniq.empty() && uniq.back().tick == p.tick) uniq.back() = p;
        else uniq.push_back(p);
    }
    if (uniq.empty()) return marks;

    // 曲首速度永远是独立记号：不管它后面接的是渐慢还是保持，读者都得先知道
    // 「从多快开始」。这样也保证 marks 的第一个元素 tick 恒为 uniq[0].tick。
    marks.push_back({uniq[0].tick, uniq[0].tick, (int)std::lround(uniq[0].bpm),
                     (int)std::lround(uniq[0].bpm), TempoMarkKind::Step, 1});
    if (uniq.size() < 2) return marks;

    // 聚簇：相邻间隔**小于** 1 拍的事件属于同一次速度变化。
    //
    // 为什么阈值是「一拍」而不是拍内的几分之一：DAW 的 tempo 自动化节点再密
    // 也不会密过 1/16 拍，而两次**独立**的阶跃变速不可能挤在一拍之内——那在
    // 音乐上没有意义（拍子还没走完就换两次速度）。所以一拍是个安全的分界：
    // 单点阶跃（120→90）自己成簇，一整段渐变曲线（几十个点）合成一个簇。
    //
    // 边界必须是「小于」不是「小于等于」（v1.282.0）：相邻两拍各变一次速
    // （120@拍1 → 140@拍2 → 120@拍3，间隔正好 480 tick）是两次独立的阶跃，
    // 不是「挤在一拍之内」的自动化抖动。旧版用 <= 把后两次并成同一簇，簇里
    // 只有 2 个点、又不单调，落进「抖动取末值」分支——中间的 140 整条消失，
    // 第二个 120 还顶到本簇末点的 tick；四步每拍一变时更只剩首尾两档。
    // 一拍网格上的渐变（相邻节点正好间隔 1 拍）随之按阶跃逐拍标出，
    // 三端与真实 tempo map 一致。
    const long gap = data.division > 0 ? (long)data.division : 480L;

    size_t i = 1;
    while (i < uniq.size()) {
        size_t j = i;
        while (j + 1 < uniq.size() && uniq[j + 1].tick - uniq[j].tick < gap) j++;
        // 簇是 uniq[i..j]，共 j-i+1 个点
        const size_t n = j - i + 1;

        const int firstBpm = (int)std::lround(uniq[i].bpm);
        const int lastBpm  = (int)std::lround(uniq[j].bpm);

        // 单调性：全升 / 全降（允许持平，自动化曲线里常见平台）
        bool nonDecreasing = true, nonIncreasing = true;
        for (size_t k = i; k < j; k++) {
            const int a = (int)std::lround(uniq[k].bpm);
            const int b = (int)std::lround(uniq[k + 1].bpm);
            if (b < a) nonDecreasing = false;
            if (b > a) nonIncreasing = false;
        }

        // 跨度太小（< 5%）不当作渐变：120→118 这种抖动写成 rit. 是误导。
        const int prevBpm = (int)std::lround(uniq[i > 0 ? i - 1 : 0].bpm);
        const double span = prevBpm > 0
                          ? std::fabs((double)(lastBpm - firstBpm)) / (double)prevBpm
                          : 0.0;

        const bool isRamp = (n >= 3) && (nonDecreasing || nonIncreasing) && span >= 0.05;

        if (isRamp) {
            marks.push_back({uniq[i].tick, uniq[j].tick, firstBpm, lastBpm,
                             nonDecreasing ? TempoMarkKind::Accelerando
                                           : TempoMarkKind::Ritardando,
                             (int)n});
        } else {
            // 阶跃 / 抖动：只保留这一簇的最终速度。抖动（自动化曲线来回拉）
            // 在谱面上没有对应记号，取末值至少保证「后面按这个速度唱」是对的。
            marks.push_back({uniq[j].tick, uniq[j].tick, lastBpm, lastBpm,
                             TempoMarkKind::Step, (int)n});
        }
        i = j + 1;
    }
    return marks;
}

// ---- 和弦检测 ----
//
// 粒度是一个「和声窗」，不是一整小节。
//
// 早先按小节汇总伴奏音，一小节只出一个和弦。真实流行歌最常见的写法恰恰是
// 一小节两个和弦（`| C  Am |`、`| F  G |`），按小节汇总会把后半小节的和声
// 整个吞掉；更糟的是整小节混池之后，「和弦各音都在场」的判定会把 C 与 Am
// 的音凑成 Cmaj7 之类的假和弦——谱面上是错的，而且看不出来错。
//
// 窗口取法跟着拍号走：4/4 取半小节、6/8 取附点四分、3/4 取整小节。
// 相邻窗口同名就合并，所以和声不变的地方不会多出标记。
static long chordWindowFor(const TimeSignature& sig, int division) {
    double barLen = sig.barLengthTicks(division);
    if (!(barLen > 0)) barLen = division * 4.0;
    long barLenI = std::max<long>(1, (long)std::llround(barLen));
    int beats = sig.numerator > 0 ? sig.numerator : 4;
    // 偶数拍（4/4、6/8、12/8）折半：和弦常在第三拍或第二个附点四分处换。
    // 奇数拍（3/4、3/8）本来就是一小节一个和声，再细分只会放大噪声。
    int k = (beats % 2 == 0) ? 2 : 1;
    return std::max<long>(1, barLenI / k);
}

long chordWindowTicks(const MidiData& data) {
    return chordWindowFor(data.timeSig, data.division);
}

std::vector<ChordMark> detectChords(const MidiData& data, const KeyEstimate& key,
                                    const std::vector<LyricLine>* lyrics) {
    // 和弦根名用绝对音名，但等音写法要跟「当前小节的调」走：转进降号调后
    // 该写 Bb 而不是 A#。无转调时 KeyMap 只有一个点，与旧行为完全一致。
    const KeyMap keys(data, key);
    std::vector<ChordMark> chords;
    if (data.division <= 0 || data.notes.empty()) return chords;

    // 旋律轨不参与和声判定：它自带经过音与装饰音，会把和弦算歪。
    // 外部歌词可能把旋律轨改到人声轨，这里必须和三个输出层读同一份证据
    // （v1.186.0）；没有歌词时 pickMelodyTrack(data,nullptr) 行为不变。
    int mainTrack = pickMelodyTrack(data, lyrics);
    const long win = chordWindowTicks(data);
    const BarGrid grid = barGridOf(data);

    // 和声窗的起点要跟着小节网格走。弱起曲目若还按 `tick / win` 切窗，
    // 每个窗都错开半拍，小节开头的和弦会被算到上一个窗里，
    // 谱面上第一个和弦就往左挪了一拍。变拍号曲目还要按该小节的拍号取窗长，
    // 否则 3/4 段的和弦会被 4/4 的半小节窗切碎。
    auto windowOf = [&](long tick) -> long {
        const long bar = grid.barIndex(tick);
        if (grid.pickup > 0 && bar == 0) return 0;    // 弱起整段算一个窗
        const long bs = grid.barStart(bar);
        const long w = grid.hasMeterChange()
                     ? chordWindowFor(grid.sigForBar(bar), data.division) : win;
        long local = tick - bs;
        if (local < 0) local = 0;
        return bs + (local / w) * w;
    };

    // 每个和声窗既要统计音级，也要记住「最低音」——转位（C/E、G/B）只能由
    // 低音判定：C E G 三个音无论怎么排列，音级集合都一样，只有最低音能说明
    // 作曲家把哪个音放在低音部。低音常常来自独立的贝斯轨，所以这里把所有
    // 非旋律轨的音一起收进来，跟和弦音的统计口径保持一致。
    struct WinInfo {
        std::map<int, int> pitchCount;  // 音级 -> 次数
        int lowestPitch = 1000;         // 窗口内最低的 MIDI 音高
    };
    std::map<long, WinInfo> winInfo;  // 窗口起点 -> 统计
    for (const auto& note : data.notes) {
        if (note.track == mainTrack) continue;
        int pc = note.pitch % 12;
        if (pc < 0) pc += 12;
        WinInfo& w = winInfo[windowOf(note.startTicks)];
        w.pitchCount[pc]++;
        if (note.pitch < w.lowestPitch) w.lowestPitch = note.pitch;
    }

    struct ChordType {
        const char* suffix;
        std::vector<int> intervals;
        const char* kind;   // MusicXML <kind> 的标准取值
    };
    // 顺序有讲究：同分时先命中者胜，所以三和弦排在七和弦之前，
    // 只有在第三个音之外还多出一个「特征音」时才会升格成七和弦。
    const std::vector<ChordType> chordTypes = {
        {"",      {0, 4, 7},     "major"},              // 大三和弦
        {"m",     {0, 3, 7},     "minor"},              // 小三和弦
        {"7",     {0, 4, 7, 10}, "dominant"},           // 属七和弦
        {"m7",    {0, 3, 7, 10}, "minor-seventh"},      // 小七和弦
        {"maj7",  {0, 4, 7, 11}, "major-seventh"},      // 大七和弦
        {"dim",   {0, 3, 6},     "diminished"},         // 减三和弦
        {"aug",   {0, 4, 8},     "augmented"},          // 增三和弦
        {"sus4",  {0, 5, 7},     "suspended-fourth"},   // 挂四和弦
        {"sus2",  {0, 2, 7},     "suspended-second"},   // 挂二和弦
        {"m7b5",  {0, 3, 6, 10}, "half-diminished"},    // 半减七（Bm7b5）
        {"7sus4", {0, 5, 7, 10}, "suspended-fourth"},   // 挂四七（G7sus4）
    };

    static const char* NOTE_NAMES_SHARP[12] = {
        "C", "C#", "D", "D#", "E", "F",
        "F#", "G", "G#", "A", "A#", "B"
    };
    static const char* NOTE_NAMES_FLAT[12] = {
        "C", "Db", "D", "Eb", "E", "F",
        "Gb", "G", "Ab", "A", "Bb", "B"
    };

    // 单个窗口里最可能的和弦；证据不足时返回空 Pick（root < 0）。
    // 打分仍是「和弦各音出现次数之和」，4 音和弦只有在三个音都在场、
    // 且多出的那个特征音也真出现时才压过同根音的三和弦。
    struct Pick { int root = -1; int type = -1; int score = 0; };
    auto bestPickOf = [&](const std::map<int, int>& pitchCount) -> Pick {
        if (pitchCount.size() < 2) return Pick{};   // 只有一个音级不构成和弦

        Pick best;
        for (const auto& kv : pitchCount) {
            const int root = kv.first;
            for (size_t ti = 0; ti < chordTypes.size(); ti++) {
                int score = 0;
                bool allPresent = true;
                for (int interval : chordTypes[ti].intervals) {
                    auto f = pitchCount.find((root + interval) % 12);
                    if (f == pitchCount.end()) { allPresent = false; break; }
                    score += f->second;
                }
                if (allPresent && score > best.score) {
                    best = Pick{root, (int)ti, score};
                }
            }
        }
        return best.score >= 3 ? best : Pick{};
    };

    // 相邻同名合并。空窗口不改 prevName，所以「C · 空 · C」不会标两次。
    std::string prevName;
    for (const auto& kv : winInfo) {
        const WinInfo& wi = kv.second;
        const Pick pick = bestPickOf(wi.pitchCount);
        if (pick.root < 0) continue;

        const char* const* names = prefersFlats(keys.at(kv.first))
                                 ? NOTE_NAMES_FLAT : NOTE_NAMES_SHARP;
        const ChordType& ct = chordTypes[pick.type];

        std::string name = std::string(names[pick.root]) + ct.suffix;
        int bassPc = -1;
        // 转位：最低音是「和弦音」但不是根音时写成 C/E。低音落在和弦外
        // （经过音、持续音）时不写斜杠——那不是转位，写出来反而是错的。
        if (wi.lowestPitch < 1000) {
            int bp = wi.lowestPitch % 12;
            if (bp < 0) bp += 12;
            bool isChordTone = false;
            for (int interval : ct.intervals)
                if ((pick.root + interval) % 12 == bp) { isChordTone = true; break; }
            if (isChordTone && bp != pick.root) {
                bassPc = bp;
                name += "/";
                name += names[bp];
            }
        }

        if (name == prevName) continue;
        ChordMark cm;
        cm.startTick = kv.first;
        cm.name = name;
        cm.rootPc = pick.root;
        cm.kind = ct.kind;
        cm.kindText = ct.suffix;
        cm.bassPc = bassPc;
        chords.push_back(std::move(cm));
        prevName = name;
    }
    return chords;
}

// UTF-8 按「字」拆开：中文三字节、英文一字节都算一个音节。
// 按字节切会把一个汉字拆成三个音节，歌词数直接翻三倍。
static std::vector<std::string> splitUtf8(const std::string& s) {
    std::vector<std::string> out;
    for (size_t i = 0; i < s.size();) {
        unsigned char c = (unsigned char)s[i];
        int len = 1;
        if ((c & 0xE0) == 0xC0) len = 2;
        else if ((c & 0xF0) == 0xE0) len = 3;
        else if ((c & 0xF8) == 0xF0) len = 4;
        if (i + len > s.size()) break;      // 截断的多字节序列，丢掉比拆碎好
        out.push_back(s.substr(i, len));
        i += len;
    }
    return out;
}

// 把一行文字铺到 onsets 的 [a0, a1) 这段音头上。
//
// tailEnd 是这一行右端的收尾位置（下一组歌词的起点或全曲末音之后）。
static void placeLyricLine(LyricAssignment& out, const std::string& text,
                           const std::vector<long>& onsets,
                           size_t a0, size_t a1, long tailEnd) {
    const auto syls = splitUtf8(text);
    const size_t n = a1 - a0, m = syls.size();
    if (n == 0 || m == 0) return;
    // 分母在铺排开始时就记好：m > n 时循环会 break，剩下的字根本不会进
    // 循环体，靠循环次数是数不出来的。
    out.charsTotal += m;

    // 第 i 个字覆盖的音符区间是 [startOf(i), startOf(i+1))。
    // n > m 时按 floor(i*n/m) 均匀分布，让一行词铺满自己的时间跨度；
    // 早先「第 k 个音领第 k 个字」会把 7 个字在第一小节一口气用完。
    auto startOf = [&](size_t i) -> size_t {
        if (i >= m) return n;
        if (n > m) {
            size_t v = (size_t)((unsigned long long)i * n / m);
            return v < n ? v : n - 1;
        }
        return i < n ? i : n;
    };

    for (size_t i = 0; i < m; i++) {
        size_t a = startOf(i);
        if (a >= n) break;                  // 音不够，剩下的字没地方挂
        size_t b = startOf(i + 1);
        if (b <= a) b = a + 1;
        if (b > n) b = n;

        LyricPlacement pl;
        pl.text = syls[i];
        pl.tick = onsets[a0 + a];
        pl.noteCount = (int)(b - a);
        pl.lastNoteTick = onsets[a0 + b - 1];
        // 右端不能越过下一行歌词的起点，否则连音线会拖进下一句
        pl.spanEnd = (b < n) ? onsets[a0 + b] : tailEnd;
        if (pl.spanEnd <= pl.tick) pl.spanEnd = pl.tick + 1;

        out.at[pl.tick] = pl;
        if (pl.noteCount >= 2) out.melismas.push_back(pl);
        ++out.charsPlaced;
    }
}

LyricAssignment assignLyrics(const MidiData& data,
                             const std::vector<LyricLine>& lines,
                             int mainTrack) {
    LyricAssignment out;
    if (mainTrack < 0 || lines.empty()) return out;

    // 只统计旋律轨的音头。伴奏的和弦音也在同一 tick 上，混进来会让「一字
    // 多音」的组数翻倍——柱式伴奏三个音就是三个 onset（去重后虽仍是一个，
    // 但换轨会让歌词挂到错误的声部上）。
    //
    // 倚音不算音头（v1.139.0）：它是主音前面的装饰，谱面上写成小字上标，
    // 压根不占一列（三个输出层都跳过它）。把它算进音头会让整句词从那里往后
    // 错开一个音——那个字还谁也印不出来，命令行却把它记成「挂上」。
    const ExpressionMap expr(data);
    std::vector<long> onsets;
    long songEnd = 0;
    for (const auto& n : data.notes) {
        if (n.track != mainTrack) continue;
        if (expr.isGraceNote(n.startTicks, n.channel)) continue;
        onsets.push_back(n.startTicks);
        songEnd = std::max(songEnd, n.startTicks + std::max<long>(n.durationTicks, 1));
    }
    if (onsets.empty()) return out;
    std::sort(onsets.begin(), onsets.end());
    onsets.erase(std::unique(onsets.begin(), onsets.end()), onsets.end());

    for (size_t li = 0; li < lines.size(); ) {
        // 同一时间戳的连续行算一组。双语 LRC（原文一行、译文一行共用同一个
        // [mm:ss.xx]）非常普遍；旧版把每行的右端直接取成下一行的起点，同戳时
        // to == from，这一行一个音头都拿不到就 continue，整句文字被静默吞掉，
        // 页面上只剩后一行。
        size_t gEnd = li + 1;
        while (gEnd < lines.size() &&
               lines[gEnd].startTick == lines[li].startTick) gEnd++;
        const long from = lines[li].startTick;
        // 最后一行的右端取「全曲最后一个音之后」，保证末字也能覆盖到尾音
        const long to = (gEnd < lines.size()) ? lines[gEnd].startTick : songEnd + 1;

        std::vector<long> inLine;
        for (long t : onsets) if (t >= from && t < to) inLine.push_back(t);

        const size_t n = inLine.size();
        const size_t k = gEnd - li;
        // 组内音头按行均分：第 j 行拿 [j*n/k, (j+1)*n/k)。k == 1 时与旧版
        // 逐字节等价；k > 1 时每一行都有自己的音头（行数多于音头时后面几行
        // 确实无处可挂，这是谱面容量问题，不是解析丢失）。
        for (size_t j = 0; j < k; j++) {
            const size_t a0 = (size_t)((unsigned long long)j * n / k);
            const size_t a1 = (size_t)((unsigned long long)(j + 1) * n / k);
            if (a1 <= a0) {
                // 这一行一个音头都没分到（组内行数多于音头数，或整行的
                // 时间戳落在全曲最后一个音之后）。整行不出现，但必须记进
                // 统计——否则「歌词已加载: 12 行」与实际印出来的 8 行
                // 对不上，用户只能猜是自己的文件坏了还是程序漏了。
                const size_t missed = splitUtf8(lines[li + j].text).size();
                if (missed > 0) {
                    out.charsTotal += missed;
                    ++out.linesEmpty;
                }
                continue;
            }
            placeLyricLine(out, lines[li + j].text, inLine, a0, a1,
                           (j + 1 < k) ? inLine[a1] : to);
        }
        li = gEnd;
    }
    return out;
}

// ---- MIDI 内置歌词（0x05 lyric meta） ----

// 拆成「可唱单位」：中文一个汉字、英文一个连续单词。
// assignLyrics 用的 splitUtf8 是按字节序列逐字拆的，套到英文歌词上会把
// "Hello" 拆成 5 个音节；英文 .mid 里一个单词通常就是一个 lyric 事件。
static std::vector<std::string> splitMidiSyllables(const std::string& s) {
    std::vector<std::string> out;
    auto isWordChar = [](unsigned char c) {
        return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
               (c >= '0' && c <= '9') || c == '\'';
    };
    static const std::set<std::string> kPunct = {
        "，", "。", "！", "？", "、", "；", "：", "“", "”", "‘", "’",
        "（", "）", "【", "】", "…", "—", "～", "·", "《", "》", "「", "」"
    };
    for (size_t i = 0; i < s.size();) {
        unsigned char c = (unsigned char)s[i];
        if (c < 0x80) {
            if (isWordChar(c)) {
                size_t j = i;
                while (j < s.size() && isWordChar((unsigned char)s[j])) j++;
                out.push_back(s.substr(i, j - i));
                i = j;
            } else {
                i++;   // 空格、ASCII 标点、'-' '_' '/' 一律不占音节
            }
            continue;
        }
        int len = 1;
        if ((c & 0xE0) == 0xC0) len = 2;
        else if ((c & 0xF0) == 0xE0) len = 3;
        else if ((c & 0xF8) == 0xF0) len = 4;
        if (i + len > s.size()) break;        // 截断的多字节序列，丢掉比拆碎好
        std::string u = s.substr(i, len);
        if (!kPunct.count(u)) out.push_back(u);
        i += len;
    }
    return out;
}

// 规整「单条轨」上的 0x05 事件。normalizeMidiLyrics 拿它的结果，
// pickMidiLyricTrack 只借用它数音节——两条通路共用一个规整口径，
// 否则「哪条轨音节多」的判断会和实际印出来的字对不上。
static std::vector<MidiSyllable> normalizeLyricEvents(std::vector<const LyricEvent*> evs) {
    std::vector<MidiSyllable> out;
    if (evs.empty()) return out;
    // 稳定排序：同一 tick 上多个事件的先后由文件顺序决定，不能打乱歌词次序
    std::stable_sort(evs.begin(), evs.end(),
                     [](const LyricEvent* a, const LyricEvent* b) { return a->tick < b->tick; });

    struct Batch { long tick; std::vector<std::string> syls; };
    std::vector<Batch> batches;
    for (const auto* e : evs) {
        std::string text;
        for (char ch : e->text) {
            if (ch != '\r' && ch != '\n') text.push_back(ch);
        }
        // trim 首尾空白（"Hello " / " 你" 都很常见）
        size_t b = 0, z = text.size();
        while (b < z && (text[b] == ' ' || text[b] == '\t')) b++;
        while (z > b && (text[z - 1] == ' ' || text[z - 1] == '\t')) z--;
        text = text.substr(b, z - b);

        if (text.empty() || text[0] == '@') continue;   // @KMIDI / @TITLE 等元数据
        if (text[0] == '+') {                           // 续行标记
            text.erase(0, 1);
            if (text.empty()) continue;
        }
        // "-" / "_" / "/" / "\" 组成的事件是延续或换行，不产生新音节。
        // 跳过之后，前一个字的 spanEnd 自然延长到下一个有效事件 —— 这正是
        // 简谱里「一个字拖过几个音」要画连音线的地方。
        bool onlyMarks = true;
        for (char ch : text) {
            if (ch != '-' && ch != '_' && ch != '/' && ch != '\\' &&
                ch != ' ' && ch != '\t') { onlyMarks = false; break; }
        }
        if (onlyMarks) continue;

        auto syls = splitMidiSyllables(text);
        if (syls.empty()) continue;
        if (!batches.empty() && batches.back().tick == e->tick) {
            auto& last = batches.back().syls;
            last.insert(last.end(), syls.begin(), syls.end());
        } else {
            batches.push_back({e->tick, syls});
        }
    }

    for (size_t i = 0; i < batches.size(); i++) {
        // 末批 spanEnd = 0，由 assignMidiLyrics 填「曲终之后」
        const long right = (i + 1 < batches.size()) ? batches[i + 1].tick : 0;
        for (const auto& s : batches[i].syls)
            out.push_back({batches[i].tick, s, right});
    }
    return out;
}

std::vector<std::pair<int, int>> lyricSyllablesByTrack(const MidiData& data) {
    std::vector<std::pair<int, int>> out;
    if (data.midiLyrics.empty()) return out;
    std::map<int, std::vector<const LyricEvent*>> byTrack;
    for (const auto& e : data.midiLyrics) byTrack[e.track].push_back(&e);
    // std::map 保证按轨号升序，调用方可以直接依赖这个次序做「并列取轨号小」
    for (const auto& kv : byTrack) {
        const int n = (int)normalizeLyricEvents(kv.second).size();
        if (n > 0) out.push_back({kv.first, n});   // 只有元数据 / 延续符的轨不占位
    }
    return out;
}

LyricTrackPick pickMidiLyricTrack(const MidiData& data) {
    LyricTrackPick pick;
    const std::vector<std::pair<int, int>> counts = lyricSyllablesByTrack(data);
    for (const auto& c : counts) {
        // 用严格大于比较，并列时自然保住轨号小的那条
        if (c.second > pick.syllables) { pick.syllables = c.second; pick.track = c.first; }
    }
    if (pick.track < 0 || pick.syllables == 0) return LyricTrackPick{};
    for (const auto& c : counts) {
        if (c.first == pick.track) continue;
        pick.droppedTracks++;
        pick.droppedSyllables += c.second;
    }
    return pick;
}

// 内置歌词在当前渲染口径下挂上几个字。主旋律轨由 pickMelodyTrack 给出，
// 所选轨模式直接看所选轨——两者都走 resolveLyrics 的同一条内置歌词通路，
// 与三个输出层画歌词用的是同一次铺排。传 -1 或没有音头时返回空统计。
LyricAssignment midiLyricPlacement(const MidiData& data, int selectedTrack) {
    int main = selectedTrack;
    if (main < 0) main = pickMelodyTrack(data, nullptr);
    return resolveLyrics(data, nullptr, main);
}

// 「，挂上 8 字，2 字没有音头可挂」：只有在真有字挂不上时才说。
// 全部挂上时「有个音节」已经与实印字数相等，不追加后半句，既有页眉逐字节不变。
// 这段话与 CLI 的 stderr 警告（共 X 字，挂上 Y 字）以及外部歌词体检的
// 「挂上 M 字」同一把尺子（v1.285.0）。
static std::string placedLyricNote(const LyricAssignment& la) {
    if (la.charsTotal == 0 || la.charsPlaced >= la.charsTotal) return std::string();
    return "，挂上 " + std::to_string(la.charsPlaced) + " 字，" +
           std::to_string(la.charsSkipped()) + " 字没有音头可挂";
}

std::string midiLyricHint(const MidiData& data, int selectedTrack,
                          bool useMidiLyrics, bool externalLyricsActive,
                          const LyricAssignment* placement,
                          int renderedLyricEvents,
                          bool builtinLyricsInScope,
                          int renderedLyricSyllables) {
    // 关掉内置歌词后必须改口：这开关在解析层把 midiLyrics 清空了，谱面已经
    // 没词。若提示里还说「自带 N 个音节」「把轨道选回自动才会用上」，用户
    // 会按提示去翻轨道，却发现怎么选都没有词——CLI --no-midi-lyrics 早就
    // 改口「已忽略 … N 个事件」，网页提示栏必须同一口径。
    // 事件数取原始 0x05 事件总数，与 CLI 的 builtinLyricEvents 同源。
    // v1.292.0：调用方给出渲染口径事件数时以它为准。传进来的 data 是全曲
    // 解析，直接数会把别的轨、别的独立序列里的歌词也算成「这次被忽略」。
    // 默认 -1 让旧调用点（CLI 侧自己构造 data 的单测）行为逐字节不变。
    // v1.295.0：同一个数也供下面「无可唱音节」分支用——那句过去直接数
    // data.midiLyrics，选了轨或 format 2 只转第一段时就报成全曲条数。
    const size_t scopeEvents = renderedLyricEvents >= 0
        ? (size_t)renderedLyricEvents : data.midiLyrics.size();
    if (!useMidiLyrics) {
        const size_t ignored = scopeEvents;
        // 当前段 0 条：全曲真没词时维持原句；词在别的轨 / 别的独立序列时
        // 一句话都不说——CLI 的 builtinLyricEvents==0 就不印这一行，网页
        // 也不该报「已忽略 0 个事件」或谎称「此文件没有内置歌词」，更不能
        // 诱导用户「把轨道选回自动」（v1.192 / v1.290 / v1.292）。
        if (ignored == 0)
            return data.midiLyrics.empty() ? "此文件没有内置歌词" : std::string();
        return "已忽略 MIDI 内置歌词: " + std::to_string(ignored) + " 个事件";
    }
    const std::vector<std::pair<int, int>> counts = lyricSyllablesByTrack(data);
    // v1.298.0：「当前渲染范围有没有可唱音节」不能用全曲 counts 判断。
    // counts 是为「词在哪条轨」服务的，轨 0 有真词、轨 1 只有 @KMIDI 与
    // 延续符时 counts 非空，选轨 1 就永远走不到下面这一支，反而落到末尾
    // 「轨 1 没有歌词；文件的 5 个音节在轨 0，选回自动才会用上」——CLI 对
    // 同一个文件说的是「3 条事件里没有可唱音节」，照网页的建议选回自动
    // 也印不出那三条事件。
    //
    // 只补这一种形状：本范围**有事件**且渲染口径可唱音节数为 0，而全曲
    // 别处有真词。本范围连事件都没有（scopeEvents==0）时必须落到下面的
    // 「轨 N 没有歌词；词在轨 X」给路，不能吞掉已有提示（#106/#108 同族）。
    if (renderedLyricSyllables == 0 && scopeEvents > 0 && !counts.empty())
        return "MIDI 内置歌词: " + std::to_string(scopeEvents) +
               " 条事件里没有可唱音节（@KMIDI 等元数据与延续符不计）";
    if (counts.empty()) {
        // 「一条 0x05 都没有」和「有歌词事件、但全是 @KMIDI / @TITLE 之类
        // 元数据和 - / _ / / / + 这些延续前缀」是两种「没有」：CLI 在
        // main.cpp 里分得清（后者印「N 条事件里没有可唱音节」），网页提示
        // 过去却一律说「此文件没有内置歌词」，明明文件里埋着歌词事件，
        // 用户据此去翻一个根本不存在的 LRC（#35/36/37 三种没有分开）。
        // 条数走与 CLI builtinLyricEvents 相同的渲染口径（当前轨 / format 2
        // 当前段）；全曲别处即使埋着更多不可唱事件，这次渲染也没读到它们。
        // v1.296.0：0 条还要分「文件里真的一条 0x05 都没有」与「事件在别的
        // 轨 / 别的段」——后者 CLI 的 builtinLyricEvents==0 一声不吭，网页
        // 不能拿别处那些不可唱事件反过来断言整个文件没歌词（#35/36/37、
        // #104/#106 同族）。与上面关歌词分支用同一把「文件事实」尺子。
        if (scopeEvents == 0)
            return data.midiLyrics.empty() ? "此文件没有内置歌词" : std::string();
        return "MIDI 内置歌词: " + std::to_string(scopeEvents) +
               " 条事件里没有可唱音节（@KMIDI 等元数据与延续符不计）";
    }

    // 外部歌词已经在用时，内置歌词一律不参与——不管它落在哪条轨。
    // 追加的这句话与 CLI「外部歌词优先，MIDI 内置歌词已让位」逐字相同，
    // 放在内置歌词那条提示里，用户不必把两条提示拼起来猜谁生效。
    // v1.293.0：只问当前渲染口径里有没有词。data 是全曲解析，format 2
    // 默认段或所选轨本身没词时，别处的词根本没被这次渲染读到，CLI 的
    // externalLyricYieldHint(data) 也返回空串；网页不能凭空说「已让位」。
    const std::string yieldNote =
        (externalLyricsActive && builtinLyricsInScope)
            ? "；" + externalLyricYieldHint(data) : std::string();

    const LyricTrackPick pick = pickMidiLyricTrack(data);
    // v1.290.0：format 2 的每条轨是独立序列，默认 / 自动只转第一段。
    // 「把轨道选回「自动」才会用上」在普通文件里成立（自动模式仍把别的轨
    // 歌词当证据选旋律轨）；format 2 下自动也只转第一段，词若在别的段，
    // 照做一句都印不出来。这里按文件格式分岔，普通文件文案逐字节不变。
    const bool separateSequences =
        data.format == 2 && data.format2SequenceCount > 1;
    if (selectedTrack < 0) {
        // 自动（全部轨）：只有一条轨的词会被采用，其余整轨忽略——必须说出来，
        // 否则「自带 10 个音节」看起来像全曲只有 10 个字。外部歌词在场时
        // 「其余整轨忽略」已经是次要信息，改成直接说内置歌词整体让位。
        //
        // 落位（v1.285.0）：光说「自带 10 个音节」而谱面只印 8 个字，看起来
        // 像少了两个字；量化把音头并掉后更明显。挂上数与页眉同源；外部歌词
        // 在场时内置歌词整体让位，挂上几字已无意义，不再报。
        std::string s = "此文件自带 " + std::to_string(pick.syllables) +
                        " 个歌词音节（轨 " + std::to_string(pick.track) + "）";
        if (!externalLyricsActive) {
            const LyricAssignment la = placement
                ? *placement : midiLyricPlacement(data, selectedTrack);
            s += placedLyricNote(la);
        }
        std::string tail = externalLyricsActive ? yieldNote : droppedLyricNote(data);
        if (!externalLyricsActive && separateSequences &&
            pick.track != data.format2UsedTrack) {
            // droppedLyricNote() 已经以「，另 N 轨…」结尾，这里统一用「；」
            // 接上选段建议；v1.290.0 两套标点叠加会拼出「，；」（v1.291.0）。
            tail += "；这些词在另一段，选到轨 " +
                    std::to_string(pick.track) + " 才会用上";
        }
        return s + tail;
    }

    int mine = 0;
    for (const auto& c : counts)
        if (c.first == selectedTrack) mine = c.second;
    if (mine > 0) {
        // 单轨模式只取所选轨：别的轨上的词这次不参与，说清楚免得下一次换轨后
        // 「音节数怎么变了」。
        int others = 0, otherSyllables = 0;
        for (const auto& c : counts) {
            if (c.first == selectedTrack) continue;
            others++;
            otherSyllables += c.second;
        }
        std::string s = "轨 " + std::to_string(selectedTrack) + " 自带 " +
                        std::to_string(mine) + " 个歌词音节";
        if (others > 0)
            s += "，另 " + std::to_string(others) + " 轨的 " +
                 std::to_string(otherSyllables) + " 个音节不参与（只取所选轨）";
        if (!externalLyricsActive) {
            const LyricAssignment la = placement
                ? *placement : midiLyricPlacement(data, selectedTrack);
            s += placedLyricNote(la);
        }
        return s + yieldNote;
    }
    // 所选轨一个字都没有，但文件别处有词：这时绝不能说「此文件没有内置歌词」，
    // 用户会以为这份 MIDI 压根不带词，转而去翻一个根本不存在的 LRC。
    // 但外部歌词在场时也绝不能说「把轨道选回「自动」才会用上」——自动模式
    // 依然优先外部歌词，照做只会把旋律轨换掉，内置歌词还是不会生效（v1.192）。
    std::string advice = "，把轨道选回「自动」才会用上";
    if (separateSequences)
        advice = "，把轨道选到轨 " + std::to_string(pick.track) +
                 " 才会用上（format 2 各段独立）";
    return "轨 " + std::to_string(selectedTrack) + " 没有歌词；文件的 " +
           std::to_string(pick.syllables) + " 个音节在轨 " +
           std::to_string(pick.track) +
           (externalLyricsActive ? yieldNote : advice);
}

std::string droppedLyricNote(const MidiData& data) {
    const LyricTrackPick pick = pickMidiLyricTrack(data);
    if (pick.droppedTracks <= 0) return std::string();
    return "，另 " + std::to_string(pick.droppedTracks) + " 轨的 " +
           std::to_string(pick.droppedSyllables) + " 个音节已忽略";
}

std::string externalLyricYieldHint(const MidiData& data) {
    // 这句话只在「外部歌词真的被采用、而文件本来带词」时成立。调用方
    // （CLI 读完 --lyrics、网页 lyric_info）都必须先按各自的关内置歌词
    // 开关清过 midiLyrics：清掉后本函数返回空串，不会白说一句让位。
    // 两处共用同一份字面文案，日后改口不必分别记着改 CLI 和网页。
    if (data.midiLyrics.empty()) return std::string();
    return "外部歌词优先，MIDI 内置歌词已让位";
}

std::string emptyTrackHint(const MidiData& data, int track) {
    const std::vector<TrackSummary> tracks = trackSummaries(data);
    const TrackSummary* mine = nullptr;
    for (const auto& t : tracks)
        if (t.index == track) mine = &t;

    // 这条轨根本不存在：用户照着文件头部那个 16 位轨数敲了 --track 9，
    // 只说「无音符」会让他以为轨存在、只是空的。
    if (!mine) {
        if (tracks.empty()) return "本文件没有解析到任何轨道";
        return "本文件实际只有 " + std::to_string(tracks.size()) + " 轨（0~" +
               std::to_string((int)tracks.size() - 1) + "）";
    }
    if (mine->notes > 0) return std::string();  // 有旋律音符，不该走到这里

    // 这条轨里到底有什么。鼓件音和歌词音节都不是「音符」，但都不是「什么都没有」：
    // 一条只带 10 个字的歌词轨被 --track 选中时，说「无音符」等于什么也没说。
    std::string s;
    if (mine->drumNotes > 0) {
        s = "该轨只有 " + std::to_string(mine->drumNotes) + " 个鼓件音";
        // 光说「有鼓件音」还是不知道丢的是什么；这里把最多的三种鼓件点出来。
        const std::string detail = drumInstrumentList(*mine, 4, false);
        s += "（" + (detail.empty() ? std::string("简谱不支持鼓谱")
                                    : detail + "；简谱不支持鼓谱") + "）";
    }
    if (mine->lyrics > 0) {
        if (s.empty()) s = "该轨只有 ";
        else s += "和 ";
        s += std::to_string(mine->lyrics) + " 个歌词音节";
    }

    // 旋律在哪：音符最多的一条，并列取轨号小的（与 --list-tracks 的列出顺序一致，
    // 也让结果与遍历顺序无关）。
    const TrackSummary* best = nullptr;
    for (const auto& t : tracks) {
        if (t.index == track || t.notes <= 0) continue;
        if (!best || t.notes > best->notes) best = &t;
    }
    if (best) {
        const std::string where = "旋律在轨 " + std::to_string(best->index) + "（" +
                                  std::to_string(best->notes) + " 音）";
        if (s.empty()) s = where;
        else s += "，" + where;
    }
    return s;
}

std::vector<MidiSyllable> normalizeMidiLyrics(const MidiData& data) {
    if (data.midiLyrics.empty()) return std::vector<MidiSyllable>();
    // 多轨歌词只取一条：两段词各占一轨时合并会把两段词交错成乱码
    const LyricTrackPick pick = pickMidiLyricTrack(data);
    if (pick.track < 0) return std::vector<MidiSyllable>();
    std::vector<const LyricEvent*> evs;
    evs.reserve(data.midiLyrics.size());
    for (const auto& e : data.midiLyrics)
        if (e.track == pick.track) evs.push_back(&e);
    return normalizeLyricEvents(std::move(evs));
}

LyricAssignment assignMidiLyrics(const MidiData& data, int mainTrack) {
    LyricAssignment out;
    const std::vector<MidiSyllable> syls = normalizeMidiLyrics(data);
    if (mainTrack < 0 || syls.empty()) return out;

    // 倚音不算音头（v1.154.0）：与 assignLyrics 同一口径。三个输出层都把
    // 倚音写成小字上标、不占一列，把它算进音头会让整句词从这里往后错开
    // 一个音——那个字谁也印不出来，命令行还把它记成「挂上」。
    const ExpressionMap expr(data);
    std::vector<long> onsets;
    long songEnd = 0;
    for (const auto& n : data.notes) {
        if (n.track != mainTrack) continue;
        if (expr.isGraceNote(n.startTicks, n.channel)) continue;
        onsets.push_back(n.startTicks);
        songEnd = std::max(songEnd, n.startTicks + std::max<long>(n.durationTicks, 1));
    }
    if (onsets.empty()) return out;
    std::sort(onsets.begin(), onsets.end());
    onsets.erase(std::unique(onsets.begin(), onsets.end()), onsets.end());

    // 同 tick 的几个音节是一批（一个事件里写了多个字），共享覆盖区间
    for (size_t i = 0; i < syls.size();) {
        size_t j = i;
        while (j < syls.size() && syls[j].tick == syls[i].tick) j++;
        const long from = syls[i].tick;
        const long to = (syls[i].spanEnd > from) ? syls[i].spanEnd : songEnd + 1;
        const size_t m = j - i;
        // 与 assignLyrics 同一口径：先记分母，循环里的 break / continue
        // 会让「想挂几个」和「挂上几个」分道扬镳。
        out.charsTotal += m;

        std::vector<long> inLine;
        for (long t : onsets) if (t >= from && t < to) inLine.push_back(t);
        if (inLine.empty()) {
            // 歌词事件偶尔写在音符前一两 tick，或挤在末音之后。宁可挂到
            // 最近的下一个音头，也不要整段歌词凭空消失。
            auto it = std::lower_bound(onsets.begin(), onsets.end(), from);
            if (it != onsets.end()) inLine.push_back(*it);
        }
        if (!inLine.empty()) {
            const size_t n = inLine.size();
            auto startOf = [&](size_t k) -> size_t {
                if (k >= m) return n;
                if (m == 1) return 0;          // 单音节：整段都归它唱
                size_t v = (size_t)((unsigned long long)k * n / m);
                return v < n ? v : n - 1;
            };
            for (size_t k = 0; k < m; k++) {
                size_t a = startOf(k);
                if (a >= n) break;
                size_t b = startOf(k + 1);
                if (b <= a) b = a + 1;
                if (b > n) b = n;

                LyricPlacement pl;
                pl.text = syls[i + k].text;
                pl.tick = inLine[a];
                pl.noteCount = (int)(b - a);
                pl.lastNoteTick = inLine[b - 1];
                pl.spanEnd = (b < n) ? inLine[b] : to;
                if (pl.spanEnd <= pl.tick) pl.spanEnd = pl.tick + 1;
                if (out.at.count(pl.tick)) continue;   // 同音头不重复挂词
                out.at[pl.tick] = pl;
                if (pl.noteCount >= 2) out.melismas.push_back(pl);
                ++out.charsPlaced;
            }
        }
        i = j;
    }
    return out;
}

int midiLyricTrack(const MidiData& data) {
    // 只有元数据 / 延续符的文件（例如拿 0x05 存段落标记）没有可唱音节，
    // 这种「歌词轨」不能拿来给旋律轨加分。
    const LyricTrackPick pick = pickMidiLyricTrack(data);
    if (pick.track < 0) return -1;
    std::set<int> noteTracks;
    for (const auto& n : data.notes) noteTracks.insert(n.track);
    // format 0 只有一条轨，歌词轨号不携带任何信息
    if (noteTracks.size() < 2) return -1;
    // 歌词分散在多轨时以前一律返回 -1（怕认错轨），现在 pickMidiLyricTrack
    // 已经定下「实际唱的是哪条」，只要那条轨真有音符就敢用。
    if (!noteTracks.count(pick.track)) return -1;
    return pick.track;
}

LyricSource lyricSourceOf(const MidiData& data, const std::vector<LyricLine>* external) {
    if (external && !external->empty()) return LyricSource::External;
    if (!normalizeMidiLyrics(data).empty()) return LyricSource::Midi;
    return LyricSource::None;
}

std::string lyricSourceLabel(const MidiData& data,
                             const std::vector<LyricLine>* external,
                             LyricFormat externalFormat) {
    switch (lyricSourceOf(data, external)) {
        case LyricSource::External: {
            // 格式必须说对（v1.286.0）：外部 JSON 歌词被页眉写成「外部 LRC」
            // 与同页提示栏「按 JSON 解析」自相矛盾（v1.175.0 修过网页端
            // 同一句话，页眉这边漏了）。格式由调用方按实际解析器传入——
            // CLI 还有扩展名与内容不符时的回退，不能再靠扩展名或重新嗅探。
            std::string s = std::string("歌词：外部 ") +
                (externalFormat == LyricFormat::Json ? "JSON" : "LRC");
            // 挂上几字（v1.286.0）：与内置歌词同句式，真丢字时才追加括号，
            // 全部挂上时维持原句（既有 LRC 页眉逐字节不变）。落位与 HTML 实印
            // 走同一条 resolveLyrics 铺排，与 CLI stderr 警告同源。
            const LyricAssignment la = resolveLyrics(
                data, external, pickMelodyTrack(data, external));
            if (la.charsTotal > 0 && la.charsPlaced < la.charsTotal)
                s += "（" + std::to_string(la.charsTotal) + " 字" +
                     placedLyricNote(la) + "）";
            return s;
        }
        case LyricSource::Midi:
            // 页眉自称「MIDI 内置（10 音节）」而谱面只剩 8 个字时，用户只能
            // 自己猜是不是漏印了（v1.285.0）。落位由渲染用的同一份 data 算出，
            // 与提示栏、CLI 警告同源；全部挂上时不追加后半句，既有页眉不变。
            return "歌词：MIDI 内置（" +
                   std::to_string(pickMidiLyricTrack(data).syllables) + " 音节" +
                   placedLyricNote(midiLyricPlacement(data, -1)) +
                   droppedLyricNote(data) + "）";
        default: return std::string();
    }
}

LyricAssignment resolveLyrics(const MidiData& data,
                              const std::vector<LyricLine>* external,
                              int mainTrack) {
    if (external && !external->empty()) return assignLyrics(data, *external, mainTrack);
    return assignMidiLyrics(data, mainTrack);
}

// ---------------------------------------------------------------------------
// 演奏表情分析
// ---------------------------------------------------------------------------

std::string NoteExpression::symbol() const {
    std::string s;
    if (staccatissimo) s += "▼";
    else if (staccato) s += "·";
    if (accent) s += ">";
    switch (bend) {
        case BendMark::SlideUp:   s += "↗"; break;
        case BendMark::SlideDown: s += "↘"; break;
        case BendMark::Trill:     s += "tr"; break;
        default: break;
    }
    return s;
}

int dynamicToMidiVolume(const std::string& dyn) {
    if (dyn == "pp") return 30;
    if (dyn == "p")  return 45;
    if (dyn == "mp") return 60;
    if (dyn == "mf") return 75;
    if (dyn == "f")  return 95;
    if (dyn == "ff") return 100;  // <sound dynamics> 按百分比，上限 100
    return 80;
}

static std::string trimSectionText(const std::string& s) {
    size_t a = 0, b = s.size();
    while (a < b && (unsigned char)s[a] <= ' ') a++;
    while (b > a && (unsigned char)s[b - 1] <= ' ') b--;
    return s.substr(a, b - a);
}

// 段落名按「字符」截断，绝不在 UTF-8 序列中间下刀。
//
// 旧写法是 `text.substr(0, 40)` —— 按字节切。一个汉字占 3 字节，于是：
//   1) 中文段落名只显示 13 个字（40/3），英文却是 40 个字，两种语言两种待遇；
//   2) 40 不是 3 的倍数，最后一个字被劈成半截，剩下的孤立续字节（0x80..0xBF）
//      让整份 HTML / MusicXML 变成**非法 UTF-8**。XML 尤其致命：解析器在第一
//      个非法字节就报错，MuseScore 拒绝打开整份谱，而不是只丢一个段落名。
// 所以上限取 40 个字符（码点），截断点回退到序列首字节，半个字整个丢掉。
static std::string truncateUtf8Chars(const std::string& s, size_t maxChars) {
    size_t i = 0, chars = 0;
    while (i < s.size() && chars < maxChars) {
        const unsigned char c = (unsigned char)s[i];
        size_t len = 1;
        if ((c & 0xE0) == 0xC0) len = 2;
        else if ((c & 0xF0) == 0xE0) len = 3;
        else if ((c & 0xF8) == 0xF0) len = 4;
        // 尾部残缺的序列（上游数据本身被截过）也不留下来。
        if (i + len > s.size()) break;
        i += len;
        chars++;
    }
    return s.substr(0, i);
}

// 见 notation.hpp「自由文本的显示安全」。两条口径刻意分开：
// 文档输出丢字符（不把噪声塞进谱面），诊断输出转义成看得见的写法
// （它要回答「这个名字里到底有什么」）。
std::string dropControlChars(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (unsigned char c : s) {
        // \t \n \r 三种空白在文本谱 / HTML / XML 里都合法（HTML 折叠成空格、
        // XML 原样保留），其余 C0 与 DEL 一律丢掉：XML 1.0 明文禁止 C0，
        // HTML 遇到它们是解析错误，终端则会把 ESC 当命令执行、把 DEL 当退格
        // （0x7F 在 XML 里其实合法，但它在三种载体里都不可见，留它只会让
        // 「名字里到底有什么」更难查，索性一并丢掉）。
        if (c < 0x20 && c != '\t' && c != '\n' && c != '\r') continue;
        if (c == 0x7F) continue;
        out += (char)c;
    }
    return out;
}


std::string escapeForTerminal(const std::string& s, size_t maxChars) {
    // 先按字符（不是字节）截断，再转义：转义后的 `\x1b` 是 4 个字符，
    // 若反过来做，截断点会落在转义序列中间，输出就成了新的乱码。
    const std::string src = maxChars ? truncateUtf8Chars(s, maxChars) : s;
    static const char* HEX = "0123456789abcdef";
    std::string out;
    out.reserve(src.size() + 8);
    for (unsigned char c : src) {
        switch (c) {
            case '\\': out += "\\\\"; break;
            case '"':  out += "\\\""; break;
            case '\n': out += "\\n";  break;
            case '\r': out += "\\r";  break;
            case '\t': out += "\\t";  break;
            default:
                if (c < 0x20 || c == 0x7F) {
                    // 不写 snprintf 是为了不被本地化的格式串 / 缓冲区长度
                    // 绊住；这里只有两位十六进制，手写更快也更清楚。
                    out += "\\x";
                    out += HEX[(c >> 4) & 0xF];
                    out += HEX[c & 0xF];
                } else {
                    out += (char)c;
                }
        }
    }
    // 截断要留痕：静默砍掉半个名字，用户会以为文件里就叫这个。
    if (src.size() < s.size()) out += "…";
    return out;
}

// 见 notation.hpp「自由文本的显示安全」：文本谱专用的结构字符折叠。
// 全角形式与半角字形几乎一样，但在文本谱里没有语法含义（不是小节线、
// 不是标记定界符），stripMarks / 小节切分 / 拍数解析都把它当普通文字。
//
// 用字节串而不是直接写全角字面量：源码编码虽有 BOM/UTF-8 判定，但这里是
// 逐字节拼装，写死 UTF-8 字节可避免任何编译期编码歧义。
std::string escapeForTextScore(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (unsigned char c : s) {
        switch (c) {
            case '|': out += "\xEF\xBD\x9C"; break;  // ｜ U+FF5C
            case '[': out += "\xEF\xBC\xBB"; break;  // ［ U+FF3B
            case ']': out += "\xEF\xBC\xBD"; break;  // ］ U+FF3D
            case '\n':                                // 换行会把这一行谱撕成两行
            case '\r': out += ' '; break;
            default:  out += (char)c; break;
        }
    }
    return out;
}

// 从某个音的弯音事件序列里判断滑音 / 颤音。
//
// 现有三个输出层都把弯音「取平均后改音高」，那是给没有弯音记号时的兜底；
// 这里不改音高，只判断形状：单调爬升/下降是滑音，来回穿越是颤音。
// 判据故意收紧（>=3 个点、幅度 >=0.4 半音），宁可漏标也不能把普通的
// vibrato 尾巴或校正用的回中事件当装饰音。
static BendMark bendMarkFor(const NoteEvent& n, const MidiData& data,
                            const std::vector<PitchBendPoint>& bends) {
    long raw = n.rawDurationTicks > 0 ? n.rawDurationTicks : n.durationTicks;
    long end = n.startTicks + std::max<long>(raw, 1);
    std::vector<double> offs;
    for (const auto& pb : bends) {
        if (pb.tick > end) break;             // bends 已按 tick 排序
        if (pb.channel == n.channel && pb.tick >= n.startTicks)
            offs.push_back((pb.value - 8192) / 8192.0 * pb.range);
    }
    if (offs.size() < 3) return BendMark::None;

    double lo = offs[0], hi = offs[0];
    for (double v : offs) { lo = std::min(lo, v); hi = std::max(hi, v); }
    const double span = hi - lo;
    if (span < 0.4) return BendMark::None;

    int flips = 0, lastSign = 0;
    for (size_t i = 1; i < offs.size(); i++) {
        double d = offs[i] - offs[i - 1];
        if (std::abs(d) < 0.08) continue;     // 平台期不算方向变化
        int sg = d > 0 ? 1 : -1;
        if (lastSign != 0 && sg != lastSign) flips++;
        lastSign = sg;
    }
    if (flips >= 2) return BendMark::Trill;

    const double net = offs.back() - offs.front();
    if (flips <= 1 && std::abs(net) >= 0.4)
        return net > 0 ? BendMark::SlideUp : BendMark::SlideDown;
    return BendMark::None;
}

ExpressionMap::ExpressionMap(const MidiData& data) {
    if (!data.useDynamics) return;
    enabled_ = true;

    const int div = data.division > 0 ? data.division : 480;

    // 末小节之后的力度 / 楔形 / 段落事件没有谱行承载（v1.283.0）：先按
    // 「谱面真正画到的位置」裁掉，摘要才不会再对着一份 1 小节的谱报
    // 「力度 3 · 渐强 1 · 段落 2」。
    const long spanEnd = notatedSpanEnd(data, barGridOf(data));

    // 解析层已经按 tick 排过序，但单元测试直接构造 MidiData 时不保证有序，
    // 这里再排一次（stable：同 tick 后写覆盖的语义不变）。
    dyn_ = data.dynamics;
    std::stable_sort(dyn_.begin(), dyn_.end(),
                     [](const DynPoint& a, const DynPoint& b) { return a.tick < b.tick; });
    dyn_.erase(std::remove_if(dyn_.begin(), dyn_.end(),
                              [spanEnd](const DynPoint& p) { return p.tick >= spanEnd; }),
               dyn_.end());
    std::vector<PitchBendPoint> bends = data.pitchBends;
    std::stable_sort(bends.begin(), bends.end(),
                     [](const PitchBendPoint& a, const PitchBendPoint& b) { return a.tick < b.tick; });
    bends.erase(std::remove_if(bends.begin(), bends.end(),
                               [spanEnd](const PitchBendPoint& p) { return p.tick >= spanEnd; }),
                bends.end());
    std::vector<MarkerEvent> markers = data.markers;
    std::stable_sort(markers.begin(), markers.end(),
                     [](const MarkerEvent& a, const MarkerEvent& b) { return a.tick < b.tick; });
    markers.erase(std::remove_if(markers.begin(), markers.end(),
                                 [spanEnd](const MarkerEvent& m) { return m.tick >= spanEnd; }),
                  markers.end());

    // ---- 1. CC11 Expression：档位变化 + 单调渐变段 ----
    // 力度是按通道的：伴奏轨的渐强不能标到旋律谱上。
    std::map<int, std::vector<DynPoint>> byChannel;
    for (const auto& p : dyn_) byChannel[p.channel].push_back(p);
    for (auto& [ch, v] : byChannel) {
        std::vector<DynPoint> u;
        for (const auto& p : v) {
            if (!u.empty() && u.back().tick == p.tick) u.back().value = p.value;
            else u.push_back(p);
        }
        // 跨档才写一次力度记号；同档内的小抖动不产生噪音。
        std::string prevLevel;
        for (const auto& p : u) {
            const std::string lv = dynamicLevel(p.value);
            if (lv != prevLevel) {
                ExpressionMark m;
                m.tick = p.tick;
                m.channel = ch;
                m.dynamic = lv;
                marks_.push_back(m);
                nDynamic_++;
                prevLevel = lv;
            }
        }
        // 连续 >=3 个点、同向、跨度 >=24（约一档）才叫渐强/渐弱。
        size_t i = 0;
        while (i + 2 < u.size()) {
            int dir = 0;
            size_t j = i + 1;
            for (; j < u.size(); j++) {
                int d = u[j].value - u[j - 1].value;
                if (d == 0) continue;
                int sg = d > 0 ? 1 : -1;
                if (dir == 0) dir = sg;
                else if (sg != dir) break;
            }
            size_t last = j - 1;
            if (last - i + 1 >= 3 && std::abs(u[last].value - u[i].value) >= 24 &&
                u[last].tick > u[i].tick) {
                ExpressionMark a;
                a.tick = u[i].tick;
                a.channel = ch;
                a.wedge = dir;
                ExpressionMark b;
                b.tick = u[last].tick;
                b.channel = ch;
                b.wedgeStop = true;
                marks_.push_back(a);
                marks_.push_back(b);
                if (dir > 0) nCresc_++; else nDim_++;
                i = last + 1;
            } else {
                i++;
            }
        }
    }

    // ---- 2. 0x06 marker：段落名 ----
    for (const auto& mk : markers) {
        // 0x06 段落名同样是文件里的裸字节。这里是它进三端之前的唯一入口：
        // 在源头上过滤，文本谱 / HTML / MusicXML 就都干净（HTML 与 XML 各自的
        // 转义层只是第二道保险，不是唯一一道）。
        std::string text = trimSectionText(dropControlChars(mk.text));
        if (text.empty()) continue;
        text = truncateUtf8Chars(text, 40);
        ExpressionMark m;
        m.tick = mk.tick;
        m.section = text;
        marks_.push_back(m);
        nSection_++;
    }

    // 同一 tick 的多个事件并成一个标记行条目，但**只在同一通道内**合并：
    // ch0 的渐弱与 ch1 的渐强合成一条时 wedge 会互相覆盖（探针
    // dynch_both 里旋律力度写 [ff]→[pp]、谱面却印 [cresc.] 就是这么来的）。
    // 全局(-1)的段落名排在同 tick 最前，保持「段落名 → 渐变」的旧输出顺序。
    std::stable_sort(marks_.begin(), marks_.end(),
                     [](const ExpressionMark& a, const ExpressionMark& b) {
                         if (a.tick != b.tick) return a.tick < b.tick;
                         const bool ga = (a.channel < 0), gb = (b.channel < 0);
                         if (ga != gb) return ga;
                         return false;   // 同 tick 其余保持生成顺序
                     });
    std::vector<ExpressionMark> merged;
    for (const auto& m : marks_) {
        if (!merged.empty() && merged.back().tick == m.tick &&
            merged.back().channel == m.channel) {
            ExpressionMark& b = merged.back();
            if (!m.dynamic.empty()) b.dynamic = m.dynamic;
            if (m.wedge != 0) b.wedge = m.wedge;
            b.wedgeStop = b.wedgeStop || m.wedgeStop;
            if (!m.section.empty()) b.section = m.section;
        } else {
            merged.push_back(m);
        }
    }
    marks_.swap(merged);

    // ---- 3. 音头上的演奏法 ----
    // 力度方差太小说明这份 MIDI 是「一个 velocity 写到底」的合成文件，
    // 此时不判重音：否则每个稍微响一点的音都会被印上 `>`。
    int minVel = 127, maxVel = 0;
    for (const auto& n : data.notes) {
        minVel = std::min(minVel, n.velocity);
        maxVel = std::max(maxVel, n.velocity);
    }
    const bool velVar = (maxVel - minVel) >= 24;

    std::map<int, std::vector<const NoteEvent*>> byTrack;
    for (const auto& n : data.notes) byTrack[n.track].push_back(&n);

    for (auto& [tr, ns] : byTrack) {
        (void)tr;
        std::stable_sort(ns.begin(), ns.end(),
                         [](const NoteEvent* a, const NoteEvent* b) {
                             return a->startTicks < b->startTicks;
                         });

        // ---- 断奏判据：相对该轨的「常态门限」----
        // ratio = 原始发声时长 / 到下一个音头的间隔。真实录音 MIDI 里
        // DAW 会有统一门限（常见 0.85 左右），断奏音是明显低于这个常态的
        // 少数派。绝对阈值不行：句尾「八分音符 + 八分休止」的 ratio 也有
        // 0.5，会被整首标满 `▼`；相对中位数则把这类普通短音符排除掉。
        std::vector<long> onsets, rawMax;
        for (const NoteEvent* p : ns) {
            const long r = p->rawDurationTicks > 0
                         ? p->rawDurationTicks : p->durationTicks;
            if (onsets.empty() || onsets.back() != p->startTicks) {
                onsets.push_back(p->startTicks);
                rawMax.push_back(r);
            } else {
                rawMax.back() = std::max(rawMax.back(), r);
            }
        }
        // 末音单独处理（v1.209.0）：它后面没有音头，gate（发声时长 / 到下一个
        // 音头的间隔）根本无从测量。旧实现拿 `max(原始时值, 一拍)` 顶替分母，
        // 于是分母永远 >= 一拍，八分音符的末音 ratio 恒为 0.5、十六分恒为 0.25
        // ——只要整轨是等间隔流，末音就必然比常态「短」，凭空多出一个断奏。
        // 反过来，真断奏流的 base 也是 0.5，末音 ratio 0.25 反而成了全轨唯一
        // 的 `rel <= 0.55`，同样凭空多一个记号。两种情形方向相反，说明这个
        // 分母不是估计偏差，而是编出来的。现在末音不进样本、也不进判据：
        // ratios 初值 1.0，`rel = 1/base >= 0.9`，无论如何都不会被标成断奏。
        std::vector<double> ratios(onsets.size(), 1.0), samples;
        std::map<long, int> gapHist;
        for (size_t k = 0; k + 1 < onsets.size(); k++) {
            const long ioi = onsets[k + 1] - onsets[k];
            gapHist[ioi]++;
            if (ioi >= div / 4) {
                ratios[k] = (double)rawMax[k] / (double)ioi;
                samples.push_back(ratios[k]);
            }
        }
        double base = 1.0;
        if (samples.size() >= 6) {
            std::sort(samples.begin(), samples.end());
            base = samples[samples.size() / 2];
            if (base < 0.35 || base > 1.1) base = 1.0;  // 样本异常时退回绝对判据
        }
        // 最后一道、也是最关键的一道闸门：只在「等间隔音符流」里判断奏。
        //
        // MIDI 没有任何显式的 staccato 事件，短 note-off 既可能是断奏，
        // 也可能只是「八分音符 + 休止」——信息上无法区分。但整轨音头
        // 间隔几乎一致时，谱面上不存在休止，短 gate 就只剩断奏一种解释。
        // 真实人声 MIDI 的间隔是 0.5/1/1.5/2 拍混合，这里会整轨拒绝，
        // 于是不会像早期版本那样每小节冒出一个假的 `▼`。
        bool uniform = false;
        if (!gapHist.empty() && onsets.size() >= 6) {
            int best = 0;
            for (const auto& [gap, cnt] : gapHist) {
                (void)gap;
                best = std::max(best, cnt);
            }
            uniform = best * 10 >= (int)(onsets.size() - 1) * 9;  // >= 90%
        }

        for (size_t k = 0; k < ns.size(); k++) {
            const NoteEvent& n = *ns[k];
            auto oit = std::lower_bound(onsets.begin(), onsets.end(), n.startTicks);
            const size_t oi = (size_t)(oit - onsets.begin());
            const double ratio = (oi < ratios.size()) ? ratios[oi] : 1.0;
            const double rel = base > 0 ? ratio / base : 1.0;

            NoteExpression e;
            // 三道闸门：等间隔流 + 相对常态足够短 + 绝对门限也确实短。
            if (uniform && rel <= 0.30 && ratio <= 0.40) e.staccatissimo = true;
            else if (uniform && rel <= 0.55 && ratio <= 0.60) e.staccato = true;

            if (velVar && n.velocity >= 90) {
                double sum = 0; int cnt = 0;
                const size_t lo = k > 4 ? k - 4 : 0;
                const size_t hi = std::min(ns.size(), k + 5);
                for (size_t q = lo; q < hi; q++) {
                    if (q == k) continue;
                    sum += ns[q]->velocity;
                    cnt++;
                }
                if (cnt > 0 && n.velocity - sum / cnt >= 24.0) e.accent = true;
            }
            e.bend = bendMarkFor(n, data, bends);

            if (e.any()) {
                NoteExpression& dst = notes_[{n.startTicks, n.channel}];
                dst.staccato = dst.staccato || e.staccato;
                dst.staccatissimo = dst.staccatissimo || e.staccatissimo;
                dst.accent = dst.accent || e.accent;
                if (dst.bend == BendMark::None) dst.bend = e.bend;
            }
        }

        // ---- 4. 倚音（装饰音）检测 ----
        // MIDI 没有显式的 grace note 事件，只能从「极短的前导音 + 紧邻的长音」
        // 推断。判据刻意收紧，宁可漏标也不把快速经过音、十六分音符流误判成倚音：
        //   - 前导音原始时长 < 1/8 拍（比十六分音符还短，真正的快速经过音极少这么短）
        //   - 主音原始时长 >= 1/4 拍，且至少是前导音的 4 倍长（短前长后）
        //   - 前导音的尾部紧贴主音头部（间隔在 [-1/8, 1/16] 拍内，容错重叠/量化）
        //   - 前导音与主音不同音高（同音高是倚音无意义，也会和同音合并逻辑打架）
        // 按通道判定：旋律和伴奏各自独立，跨通道误连不会出现。
        std::map<int, std::vector<const NoteEvent*>> byCh;
        for (const auto* p : ns) byCh[p->channel].push_back(p);
        // 倚音不许跨过小节线（v1.239）。跨线的音不是「指向下一音的装饰音」，
        // 而是它自己的尾巴：判成倚音会**整颗**被跳过（不占拍），上一小节因此
        // 少拍，`--verify` 报「印出 4.75 拍 / 拍号应 5 拍」并以 5 退出。
        // 这个形状只有跨小节长音真出现在样本里才会暴露——随机小曲守卫此前
        // 把音长夹在小节线内，一颗都没造过（.probe/v1239/scan_tie.py）。
        const BarGrid gGrace = barGridOf(data);
        for (auto& [ch, chv] : byCh) {
            (void)ch;
            std::stable_sort(chv.begin(), chv.end(),
                             [](const NoteEvent* a, const NoteEvent* b) {
                                 return a->startTicks < b->startTicks;
                             });
            for (size_t i = 1; i < chv.size(); i++) {
                const NoteEvent* prev = chv[i - 1];
                const NoteEvent* cur = chv[i];
                if (cur->pitch == prev->pitch) continue;
                const long prevRaw = prev->rawDurationTicks > 0
                                   ? prev->rawDurationTicks : prev->durationTicks;
                const long curRaw = cur->rawDurationTicks > 0
                                  ? cur->rawDurationTicks : cur->durationTicks;
                if (prevRaw <= 0 || prevRaw >= div / 8) continue;   // 前导音必须极短
                if (curRaw < div / 4) continue;                    // 主音必须够长
                if (curRaw < 4 * prevRaw) continue;                // 短前长后
                // 倚音必须「在」主音之前，且那一刻只有它自己：
                //   同 tick 的一短一长是和弦成员（导出器把 note-off 与下一颗
                //   note-on 写成同一 tick 时也会留下极短音），三个输出层碰到
                //   倚音是「整组同 tick 音一起跳过」，判成倚音就把同 tick 的长音
                //   一起删掉——整小节变空、--verify 还报自检通过。
                //   同 tick 上另有一颗音时同理：跳过整组会连那颗一起吞掉。
                // 显式排除这两种情况，倚音位永远只剩它自己，整组跳过才是安全的。
                if (cur->startTicks <= prev->startTicks) continue;
                if (i >= 2 && chv[i - 2]->startTicks == prev->startTicks) continue;
                const long gap = cur->startTicks - (prev->startTicks + prevRaw);
                if (gap < -div / 8 || gap > div / 16) continue;    // 紧贴主音头部
                // 跨过小节线的音不许当倚音（见上面的说明）：它自己就是主音，
                // 整颗跳过会把上一个音节拍吃掉。
                if (prev->startTicks + prevRaw >
                        gGrace.barEnd(gGrace.barIndex(prev->startTicks)))
                    continue;
                graceNotes_.insert({prev->startTicks, prev->channel});
                NoteExpression& dst = notes_[{cur->startTicks, cur->channel}];
                dst.gracePitch = prev->pitch;
                dst.graceTicks = prev->startTicks;
                // 与主音一致用 durationTicks（不是 rawDurationTicks）：
                // 弯音窗口问的是「这颗音实际占的区间」。
                dst.graceTicksEnd = prev->startTicks
                                  + (prev->durationTicks > 0 ? prev->durationTicks : prevRaw);
            }
        }
    }
    for (const auto& kv : notes_) {
        const NoteExpression& e = kv.second;
        if (e.staccato || e.staccatissimo || e.accent || e.hasGrace()) nArtic_++;
        if (e.bend != BendMark::None) nBend_++;
    }
}

std::string ExpressionMap::dynamicAt(long tick, int channel) const {
    if (!enabled_) return "";
    int val = -1;
    for (const auto& dp : dyn_) {
        if (dp.tick > tick) break;
        if (dp.channel == channel) val = dp.value;
    }
    return dynamicLevel(val);
}

NoteExpression ExpressionMap::noteAt(long tick, int channel) const {
    auto it = notes_.find({tick, channel});
    return it == notes_.end() ? NoteExpression{} : it->second;
}

bool ExpressionMap::isGraceNote(long tick, int channel) const {
    return graceNotes_.find({tick, channel}) != graceNotes_.end();
}

std::vector<ExpressionMark> ExpressionMap::inRange(long from, long to,
                                                  int channel) const {
    std::vector<ExpressionMark> out;
    for (const auto& m : marks_) {
        if (m.tick < from || m.tick >= to) continue;
        // 全局标记（0x06 段落名）对每一行谱都生效；通道级标记只给所属行。
        if (channel >= 0 && m.channel >= 0 && m.channel != channel) continue;
        out.push_back(m);
    }
    return out;
}

std::vector<ExpressionMark> ExpressionMap::dynamicStepsInside(long from, long to,
                                                             int channel,
                                                             bool atFrom) const {
    std::vector<ExpressionMark> out;
    if (!enabled_) return out;

    // 先按通道收出全部渐变段（wedge 起点 -> 对应 wedgeStop）。marks_ 已按
    // tick 升序，顺序扫一遍即可配对；同一段内的中间档位由楔形表达，不再
    // 逐个印力度记号，否则每个 CC11 采样点都会多一条 <direction>。
    std::vector<std::pair<long, long>> spans;
    long openTick = -1;
    for (const auto& m : marks_) {
        if (m.channel < 0) continue;                 // 全局标记（段落名）与力度无关
        if (channel >= 0 && m.channel != channel) continue;
        if (m.wedge != 0 && openTick < 0) {
            openTick = m.tick;
        } else if (m.wedgeStop && openTick >= 0) {
            spans.push_back({openTick, m.tick});
            openTick = -1;
        }
    }

    for (const auto& m : marks_) {
        if (m.dynamic.empty() || m.channel != channel) continue;
        // 边界口径（v1.275.0）：from 这一 tick 上的换档默认不算——HTML /
        // MusicXML 传的是小节起点，那一档由小节起点力度单独印。文本谱传的是
        // 段起点（可能是音符收尾），属于这一段的换档，必须算进来，否则它
        // 既不在段内、也不在小节线上，整条消失后被下一小节的小节起点顶出来。
        if (atFrom ? (m.tick < from) : (m.tick <= from)) continue;
        if (m.tick >= to) continue;
        bool inRamp = false;
        for (const auto& s : spans) {
            // 区间取闭：渐变起点的换档由楔形本身表达，不重复印档位。
            if (m.tick >= s.first && m.tick <= s.second) { inRamp = true; break; }
        }
        if (!inRamp) out.push_back(m);
    }
    return out;
}

std::string ExpressionMap::summary() const {
    if (!enabled_ || totalCount() == 0) return "";
    std::vector<std::string> parts;
    auto add = [&](int n, const char* label) {
        if (n > 0) parts.push_back(std::string(label) + " " + std::to_string(n));
    };
    add(nDynamic_, "力度");
    add(nCresc_, "渐强");
    add(nDim_, "渐弱");
    add(nArtic_, "断音/重音");
    add(nBend_, "滑音/颤音");
    add(nSection_, "段落");
    std::string out;
    for (size_t i = 0; i < parts.size(); i++) {
        if (i) out += " · ";
        out += parts[i];
    }
    return out;
}

} // namespace m2j
