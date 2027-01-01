// text_verify.cpp - 文本谱拍数守恒（判据见 text_verify.hpp 顶部的说明）
//
// 实现上刻意只做两件事：**按文本谱自己的记法把一小节印出来的拍数加起来**，
// 再**拿 BarGrid 里这一小节的拍号去对**。两边都不复用 writer 的中间量：
// 写法错、网格错，这一对就对不上。
#include "midi2jianpu/text_verify.hpp"

#include "midi2jianpu/notation.hpp"

#include <cmath>
#include <cstdio>
#include <cstring>
#include <map>
#include <set>
#include <string>
#include <vector>

namespace m2j {
namespace {

constexpr double kTol = 1e-6;

// ---- 文本谱 token 语法 ----
// 一个 token 由这几段拼成（顺序与 notation.cpp 的写出顺序一致）：
//   [#|b]   升降号
//   <core>  度数 0-7，或延长线 '-' 的重复
//   [',]*   八度记号（' 高八度、, 低八度）
//   <suf>   时值后缀（见 kSuf）
//   <art>   演奏法 ▼ · > ↗ ↘ tr（只出现在音头上，不影响拍数）
//
// 和弦用 '+' 把同拍的音串起来（`1,+3,+5,`），整格只算一次时值——后缀写在
// 最后一个音上，所以取最后一个分量。三连音写成 `3(5 5 5 )`，倚音写成
// `(3)5` 贴在主音前。小节线是 '|'，一小节一行。

struct Suf {
    const char* txt;
    double beats;
};

// 长后缀必须排在短后缀前面（"=." 先于 "="、"%%" 先于两边）。表里没有
// '-'：二分音符以上的延长线由 emitNoteToken 拆成独立的 `-` token，
// 所以 `-` 单独出现时就是一拍，带着后缀才是「不足一拍的续写」。
const Suf kSuf[] = {
    {"%%", 0.125},  // 三十二分
    {"=.", 0.375},  // 附点十六分
    {"_.", 0.75},   // 附点八分
    {"=", 0.25},    // 十六分
    {"_", 0.5},     // 八分
    {".", 1.5},     // 附点四分
    {"", 1.0},      // 四分
};

bool isDigitChar(char c) { return c >= '0' && c <= '9'; }

// 演奏法记号：全是「贴在这个音上、不占拍」的字符，只要求能认出来并丢掉。
// ▼ · ↗ ↘ 是多字节 UTF-8，按字节前缀识别。
bool isArtTail(const std::string& s) {
    size_t i = 0;
    while (i < s.size()) {
        const unsigned char c = (unsigned char)s[i];
        if (c == 't' || c == 'r' || c == '>' || c == ',' || c == '\'') { i++; continue; }
        if (c == 0xE2 && i + 2 < s.size()) {          // ▼ · ↗ ↘
            const unsigned char a = (unsigned char)s[i + 1];
            const unsigned char b = (unsigned char)s[i + 2];
            const bool ok = (a == 0x96 && b == 0xBC)    // ▼
                         || (a == 0x86 && (b == 0x97 || b == 0x98));  // ↗ ↘
            if (ok) { i += 3; continue; }
        }
        if (c == 0xC2 && i + 1 < s.size() && (unsigned char)s[i + 1] == 0xB7) {
            i += 2;                                    // ·（U+00B7）
            continue;
        }
        return false;
    }
    return true;
}

// 一个音（或一条 '--' 延长线）的拍数。认不出来返回 false。
// tripletUnit：三连音组里每个音的名义拍数——八分三连音 1/3 拍、四分三连音
// 2/3 拍。文本谱统一写成 `3(1 1 1 )`，两种单位在字形上分不出来，所以调用方
// 两种都算一遍，能对上哪一个就认哪一个。
bool componentBeats(const std::string& t, bool triplet, double tripletUnit,
                    double* out) {
    std::string s = t;
    if (s.empty()) return false;
    if (s[0] == '#' || s[0] == 'b') s.erase(0, 1);
    if (s.empty()) return false;
    size_t i = 0;
    if (s[0] == '-') {
        while (i < s.size() && s[i] == '-') i++;
    } else if (s[0] >= '0' && s[0] <= '7') {
        i = 1;
    } else {
        return false;
    }
    const std::string core = s.substr(0, i);
    // 八度记号
    size_t j = i;
    while (j < s.size() && (s[j] == '\'' || s[j] == ',')) j++;
    // 时值后缀（长档优先，空后缀在表尾兜底）
    double sufBeats = 1.0;
    for (const auto& d : kSuf) {
        const size_t n = std::strlen(d.txt);
        if (n > 0 && s.compare(j, n, d.txt) == 0) {
            sufBeats = d.beats;
            j += n;
            break;
        }
        if (n == 0) sufBeats = d.beats;
    }
    // 余下只能是演奏法记号
    if (j < s.size() && !isArtTail(s.substr(j))) return false;

    const bool isHeld = (core[0] == '-');
    if (isHeld) {
        // `-` 单独出现是一拍；`-_.` 这种带后缀的是「不足一拍的续写」
        if (j == i) {
            *out = (double)core.size();
        } else {
            *out = sufBeats;
        }
        return true;
    }
    if (triplet) {
        *out = tripletUnit;
        return true;
    }
    *out = sufBeats;
    return true;
}

// 去掉 [..] 标记（和弦名、段落名、力度、拍号、转调、小节号都在里面）。
// 标记里不会有 ']'，所以找到就跳过即可。
std::string stripMarks(const std::string& s) {
    std::string out;
    size_t i = 0;
    while (i < s.size()) {
        if (s[i] == '[') {
            const size_t e = s.find(']', i + 1);
            if (e == std::string::npos) break;
            i = e + 1;
            out.push_back(' ');
            continue;
        }
        out.push_back(s[i++]);
    }
    return out;
}

std::vector<std::string> splitWs(const std::string& s) {
    std::vector<std::string> out;
    size_t i = 0;
    while (i < s.size()) {
        while (i < s.size() && (unsigned char)s[i] <= ' ') i++;
        const size_t b = i;
        while (i < s.size() && (unsigned char)s[i] > ' ') i++;
        if (i > b) out.push_back(s.substr(b, i - b));
    }
    return out;
}

// 一小节（'|' 之前的那一段）印出来的拍数。
// ok=false 表示这一行里有认不出的写法，本行放弃判定。
bool segmentBeats(const std::string& seg, double* beats, bool* any,
                  double tripletUnit = 1.0 / 3.0) {
    *beats = 0.0;
    *any = false;
    const std::vector<std::string> toks = splitWs(stripMarks(seg));
    bool triplet = false;
    for (std::string t : toks) {
        if (t == ")") { triplet = false; continue; }
        // 三连音前缀 3( 可能连着好几个（嵌套时 writer 不会产生，防御）
        while (t.size() >= 2 && t[0] == '3' && t[1] == '(') {
            triplet = true;
            t.erase(0, 2);
        }
        // 倚音前缀 (3) / (7,)：整颗不占拍，只是一个装饰
        while (!t.empty() && t[0] == '(') {
            const size_t e = t.find(')');
            if (e == std::string::npos) return false;
            t.erase(0, e + 1);
        }
        if (t.empty()) continue;
        // 和弦：整格只算一次时值，取最后一个分量的后缀
        const size_t plus = t.rfind('+');
        if (plus != std::string::npos) t = t.substr(plus + 1);
        double b = 0.0;
        if (!componentBeats(t, triplet, tripletUnit, &b)) return false;
        *beats += b;
        *any = true;
    }
    return true;
}

bool isTrackHeader(const std::string& l, long* noteCount = nullptr,
                   int* voiceTag = nullptr) {
    if (l.empty() || l[0] != '[') return false;
    const std::string key = " 音符)";
    // 取**最后**一个「 音符)」：轨名里可能自带这串字（`X (200 音符)`），
    // 取第一个会把名字里那个数字当成本声部的音数，进而算错这条谱行该有
    // 几小节、整行被判不判。
    const size_t p = l.rfind(key);
    if (p == std::string::npos || p == 0) return false;
    // 「 音符)」之后只允许两种：行尾，或「 · 和弦: N 个」。别的都是谱行
    // 内容——段落名印在小节首（`[合唱段 (8 音符)] - - - 5_  |`），把它当
    // 小标题会把整条谱行吞掉，核对的小节数从「有」变「0」，坏谱反而通过。
    const size_t after = p + key.size();
    if (after < l.size()) {
        const std::string chord = " · 和弦: ";
        if (l.compare(after, chord.size(), chord) != 0) return false;
        size_t q = after + chord.size();
        const size_t dig = q;
        while (q < l.size() && isDigitChar(l[q])) q++;
        const std::string suffix = " 个";
        if (q == dig || l.compare(q, suffix.size(), suffix) != 0 ||
            q + suffix.size() != l.size())
            return false;
    }
    size_t b = p;
    while (b > 0 && isDigitChar(l[b - 1])) b--;
    if (!(b < p && b > 0 && l[b - 1] == '(')) return false;
    // 小标题的「(」紧跟在方括号收尾之后：`[声部名] (N 音符)`。轨名里可以
    // 带括号，但小标题这一个括号一定落在 `] ` 后面。
    if (!(b >= 3 && l[b - 2] == ' ' && l[b - 3] == ']')) return false;
    // 识别「· 声部k」后缀：同轨复调拆出的谱行（`[X · 声部2] (N 音符)`）。
    // 取方括号内容里**最后**一个后缀——轨名自己也可能以这串字结尾，但
    // writer 会把真实声部号接在它后面（`X · 声部2 · 声部1`），最后一个
    // 才是真的。
    if (voiceTag) {
        *voiceTag = 0;
        const size_t close = b - 3;              // ']' 的下标
        size_t open = close;
        while (open > 0 && l[open] != '[') open--;
        if (l[open] == '[') {
            // ']' 前面的数字串
            size_t dBegin = close;
            while (dBegin > open + 1 && isDigitChar(l[dBegin - 1])) dBegin--;
            static const char mark[] = "\xC2\xB7 \xE5\xA3\xB0\xE9\x83\xA8"; // · 声部
            const size_t markLen = sizeof mark - 1;
            if (dBegin < close && dBegin >= open + 1 + markLen &&
                l.compare(dBegin - markLen, markLen, mark) == 0)
                *voiceTag = (int)std::atol(l.substr(dBegin, close - dBegin).c_str());
        }
    }
    if (noteCount) {
        long v = 0;
        bool any = false;
        for (size_t i = b; i < p; i++) {
            if (v > 100000000L) { v = 100000000L; break; }   // 防御：坏文本
            v = v * 10 + (l[i] - '0');
            any = true;
        }
        *noteCount = any ? v : -1;
    }
    return true;
}

std::string fmtBeats(double b) {
    char buf[32];
    std::snprintf(buf, sizeof buf, "%.3f", b);
    std::string s(buf);
    while (!s.empty() && s.back() == '0') s.pop_back();
    if (!s.empty() && s.back() == '.') s.pop_back();
    return s.empty() ? std::string("0") : s;
}

std::string clip(const std::string& s, size_t n) {
    if (s.size() <= n) return s;
    // 别把 UTF-8 序列劈成两半
    size_t cut = n;
    while (cut > 0 && ((unsigned char)s[cut] & 0xC0) == 0x80) cut--;
    return s.substr(0, cut) + "…";
}

struct PrintedBar {
    double beats = 0.0;
    // 同一小节按「四分三连音（2/3 拍）」重算的拍数。`3(1 1 1 )` 这种写法里
    // 看不出每组是八分三连音还是四分三连音，两种都能与字形相容；判定时
    // 只要有一种能与拍号对上就算守恒，避免把正常的四分三连音报成少拍。
    double beatsAlt = 0.0;
    bool ok = false;      // 认得出这一节的每一个 token
    bool okAlt = false;   // 同上，按 2/3 拍的三连音单位
    // 这一小节里出现过 `3(`。三连音的音头本来就落在 1/3 拍网格上，
    // 「音头不在 1/8 拍网格」这条近似理由对它不成立——有它就别放行，否则
    // 三连音少拍这类真缺陷会被记成「记谱极限」而静默通过。
    // 读者在 verifyTextScore 的「近似记谱」分桶处（!pb.triplet）；v1.159.0
    // 升级判据时丢过一次，v1.225.0 接回——这个字段没有读者就等于这条规矩不存在。
    bool triplet = false;
    std::string text;     // 原文（给报告用）
};

struct PrintedTrack {
    long noteCount = -1;          // 小标题里写的「N 音符」
    int voiceTag = 0;             // 小标题里的「· 声部k」（0 = 没有这个后缀）
    std::string header;           // 小标题原文（报告里指认空行用）
    std::vector<PrintedBar> bars;
};

}  // namespace

TextVerifyReport verifyTextScore(const std::string& text, const MidiData& data,
                                 bool allowApprox,
                                 const std::vector<LyricLine>* lyrics) {
    TextVerifyReport r;
    const BarGrid grid = barGridOf(data);
    const long division = data.division > 0 ? data.division : 480;

    // 1) 切出每条谱行、每行的小节
    std::vector<PrintedTrack> tracks;
    bool sawHeader = false;
    size_t pos = 0;
    while (pos <= text.size()) {
        const size_t nl = text.find('\n', pos);
        const size_t end = (nl == std::string::npos) ? text.size() : nl;
        std::string line = text.substr(pos, end - pos);
        if (!line.empty() && line.back() == '\r') line.pop_back();
        pos = (nl == std::string::npos) ? text.size() + 1 : nl + 1;

        long ncount = -1;
        int vtag = 0;
        if (isTrackHeader(line, &ncount, &vtag)) {
            PrintedTrack pt;
            pt.noteCount = ncount;
            pt.voiceTag = vtag;
            pt.header = line;
            tracks.push_back(pt);
            sawHeader = true;
            continue;
        }
        if (!sawHeader || tracks.empty()) continue;
        if (line.find('|') == std::string::npos) continue;

        // 一行里可能有多条小节线；空段（行末那个 ' |' 的尾巴）不算小节
        size_t s = 0;
        while (true) {
            const size_t bar = line.find('|', s);
            if (bar == std::string::npos) break;
            const std::string seg = line.substr(s, bar - s);
            s = bar + 1;
            PrintedBar pb;
            bool any = false, anyAlt = false;
            const bool parsed = segmentBeats(seg, &pb.beats, &any);
            const bool parsedAlt = segmentBeats(seg, &pb.beatsAlt, &anyAlt,
                                                2.0 / 3.0);
            pb.ok = parsed && any;
            pb.okAlt = parsedAlt && anyAlt;
            // 三连音判据读「去掉 [..] 标记之后」的谱面内容——和弦名、段落名
            // 落在方括号里，里面的 `3(` 不是三连音（与 segmentBeats 同源，
            // v1.225.0）。原来读原始 seg，`[第3(段)]` 会把整小节误判成三连音。
            const std::string plain = stripMarks(seg);
            pb.triplet = plain.find("3(") != std::string::npos;
            pb.text = clip(plain, 60);
            // 去掉首尾空白，报告里好看一点
            size_t a = 0, b = pb.text.size();
            while (a < b && (unsigned char)pb.text[a] <= ' ') a++;
            while (b > a && (unsigned char)pb.text[b - 1] <= ' ') b--;
            pb.text = pb.text.substr(a, b - a);
            if (pb.text.empty() && !pb.ok) continue;    // 纯空白段
            tracks.back().bars.push_back(pb);
        }
    }

    // 1b) 整行印出 0 个音的谱行
    //
    // 小标题写着「N 音符」，行里却一个小节都认不出来（只有 ` |`）。这种输出
    // 会让下面的拍数核对因为「0 个可判小节」整行跳过，报告只剩一句「本次未做
    // 拍数核对」——谱面明明是空的，自检却说不出问题。v1.194.0 修的同 tick 倚音
    // 误判（整组音被当倚音连锅端）就是这样一份空谱拿到了「自检通过」。
    // 判据保守：只要有一个小节认得出（含整节休止 `0`）就不算空，绝不误伤。
    for (const auto& t : tracks) {
        if (t.noteCount < 1) continue;
        bool anyTone = false;
        for (const auto& b : t.bars) {
            if (b.ok || !b.text.empty()) { anyTone = true; break; }
        }
        if (!anyTone) r.emptyLines.push_back(t.header);
    }

    // 2) 逐行逐小节对
    //
    // 先把「全曲有多少小节」定下来：文本谱的每一行都从第 0 小节起、一小节一行，
    // 所以只有小节数与全曲一致的谱行才能确定「第 i 行就是第 i 小节」。
    // 不足这一条的行整行跳过，不去猜它的起点——`edge/short_meter.mid` 就是
    // 反例：开头 1/16 那一小节整节空白且短于休止门槛（div/2），谱面按设计
    // 根本不印它，那一行其实从第 1 小节开始。猜错的代价是报一个假问题，
    // 比少判一行严重得多。
    long maxEnd = 0;
    for (const auto& n : data.notes)
        maxEnd = std::max(maxEnd, n.startTicks + std::max<long>(n.durationTicks, 1));
    // 末音正好落在小节线上时，barIndex(maxEnd) 已经是下一小节，但书写器只在
    // 它自己那一小节里铺 token（续写循环 t < noteEnd 不成立），所以谱面的最后
    // 一行是 maxEnd-1 所在的小节。
    const long totalBars = grid.barIndex(maxEnd > 0 ? maxEnd - 1 : 0) + 1;

    // 把谱行与轨道对上：谱行小标题写着「(N 音符)」。单声部轨的 N 就是
    // 该轨的音数；同轨复调被 writer 拆成「· 声部k」多行，N 是该声部的
    // 音数，而且**印出的时值是 splitVoices 截短后的口径**（同声部同拍
    // 对齐、重叠音截短到下一个音头）。所以这里不能只数音——要按 writer
    // 的同一套流程（同轨分组 → splitVoices → 空声部丢弃）复刻出每一条
    // 谱行应有的音集，才能既对上行、又把允许量算在这行真正印出的音上。
    // 上一版只按整轨对行：声部行的 N 对不上任何整轨，模型退回全轨混算，
    // 被别的轨的音污染（r0389_min：混入 track1 的音，allowance 少算 30）。
    struct RowSpan {
        long count = 0;
        long end = 0;
        int track = -1;
        int voice = -1;          // 该行在 splitVoices 里的声部号（单声部轨为 0）
        bool isVoice = false;    // 对应「· 声部k」谱行
        std::vector<const NoteEvent*> notes;  // 该行实际印出的音（截短后）
    };
    std::vector<RowSpan> rows;
    const ExpressionMap expr(data);
    // 注意：notes 里存的是指向 byTrack 内 vector 元素的指针，byTrack 必须
    // 活到函数结束——放在块作用域里就是悬垂指针（ASan 实测 heap-use-after-free，
    // 且表现为「同一输入 rc 在 0/5 之间跳」的地址相关假缺陷，比崩溃更隐蔽）。
    std::map<int, std::vector<NoteEvent>> byTrack;
    for (const auto& n : data.notes) byTrack[n.track].push_back(n);
    for (auto& kv : byTrack) {
        auto& ns = kv.second;
        const std::vector<int> vo = splitVoices(
            ns, 3, [&](const NoteEvent& n) { return expr.isGraceNote(n.startTicks, n.channel); });
        int voiceCount = 0;
        for (int v : vo) voiceCount = std::max(voiceCount, v + 1);
        auto pushRow = [&](int voice, bool isVoice,
                           std::vector<const NoteEvent*>&& sel) {
            if (sel.empty()) return;          // writer 丢掉空声部
            RowSpan s;
            s.track = kv.first;
            s.voice = voice;
            s.isVoice = isVoice;
            for (const NoteEvent* n : sel) {
                s.count++;
                s.end = std::max(s.end,
                                 n->startTicks + std::max<long>(n->durationTicks, 1));
            }
            s.notes = std::move(sel);
            rows.push_back(std::move(s));
        };
        if (voiceCount <= 1) {
            std::vector<const NoteEvent*> sel;
            for (const auto& n : ns) sel.push_back(&n);
            pushRow(0, false, std::move(sel));
            continue;
        }
        for (int v = 0; v < voiceCount; v++) {
            std::vector<const NoteEvent*> sel;
            for (size_t i = 0; i < ns.size(); i++)
                if (vo[i] == v) sel.push_back(&ns[i]);
            pushRow(v, true, std::move(sel));
        }
    }
    // #163：writer（formatJianpu）的「同音不同字不合并」闸门要读同一份歌词
    // 归属。这里照它的顺序先定主旋律轨、再解歌词归属与每个音头的 wordVoice，
    // 否则列级模型会把两颗各带一个字的同音相邻音并成一颗长音，算出与实际
    // 谱面相反/不符的期望偏差，误报拍数不守恒（seed 55620 / min163.mid）。
    const int mainTrack = pickMelodyTrack(data, lyrics);
    LyricAssignment lyricAssign;
    if (mainTrack >= 0) lyricAssign = resolveLyrics(data, lyrics, mainTrack);
    std::map<long, int> wordVoice;
    if (mainTrack >= 0) {
        for (auto& kv : byTrack) {
            if (kv.first != mainTrack) continue;
            auto& ns = kv.second;
            const std::vector<int> vo = splitVoices(
                ns, 3, [&](const NoteEvent& n) {
                    return expr.isGraceNote(n.startTicks, n.channel);
                });
            for (size_t i = 0; i < ns.size(); i++) {
                auto wit = wordVoice.find(ns[i].startTicks);
                if (wit == wordVoice.end() || vo[i] < wit->second)
                    wordVoice[ns[i].startTicks] = vo[i];
            }
        }
    }

    for (size_t ti = 0; ti < tracks.size(); ti++) {
        const auto& bars = tracks[ti].bars;
        if (bars.empty()) continue;
        r.lines++;
        const RowSpan* rowSpan = nullptr;
        long want = totalBars;
        if (tracks[ti].noteCount >= 0) {
            // 打印顺序就是轨道顺序：writer 与上面的行构建都按 byTrack 升序
            // 遍历、跑同一套 splitVoices、同样丢掉空声部，所以第 ti 个谱行
            // 严格对应第 ti 条 RowSpan。行数一致且音数/声部标记都对得上时
            // 直接配对——单靠音数匹配会被「两条轨音数撞车」卡死
            // （sample.mid 的 Vocal/Piano 都是 15 音符，两行全都退化为
            // 整行不判，守恒覆盖凭空掉一半）。
            // v1.201.0 起小标题报的是**绘制后**的音头数：同音首尾相接合并成
            // 一颗长音时它比这里的原始事件数少（rows 还在按未合并的音建）。
            // 顺序与声部标记才是配对主判据，音数只作 sanity 门，所以放宽成
            // 「原始数 >= 声明数」——合并只会少印，不会凭空多印。
            if (rows.size() == tracks.size()
                && rows[ti].count >= tracks[ti].noteCount
                && rows[ti].isVoice == (tracks[ti].voiceTag > 0)) {
                rowSpan = &rows[ti];
            } else {
            int hit = 0;
            const RowSpan* found = nullptr;
            for (const auto& rs : rows) {
                // 声部行只对声部描述、整轨行只对整轨描述：同一份文件里
                // 完全可能出现「某声部 5 个音」与「另一条单声部轨 5 个音」，
                // 不按行类型过滤会互相撞车。
                if (rs.isVoice != (tracks[ti].voiceTag > 0)) continue;
                if (rs.count == tracks[ti].noteCount) {
                    hit++;
                    found = &rs;
                }
            }
            if (hit == 1) {
                rowSpan = found;
            }
            }
            if (rowSpan != nullptr) {
                want = grid.barIndex(rowSpan->end > 0 ? rowSpan->end - 1 : 0) + 1;
            }
        }
        if ((long)bars.size() != want) {
            // 起点无法确定，整行不判。这不是「按设计豁免」——是本次没核到，
            // 必须和弱起/末小节分开报（v1.211.0）。
            r.skipped += (int)bars.size();
            r.skipMisaligned += (int)bars.size();
            continue;
        }
        if (rowSpan == nullptr) {
            // 对不上唯一一条描述（音数撞车、或复刻流程与 writer 分叉）：
            // 允许量没法算在这行真正印出的音上，整行不判。猜错的代价是
            // 报一个假问题，比少判一行严重得多（与上面 want 的口径一致）。
            r.skipped += (int)bars.size();
            r.skipUnpaired += (int)bars.size();
            continue;
        }

        // 这一行（主旋律轨上歌词归属到本声部的音头）各自带一个字的 tick。
        // 与 formatTrack 的 ownedSyllables 同口径：只有这些音头参与「同音
        // 不同字不合并」，一字多音没有自己的 at 条目，照常合并。
        std::set<long> ownedSyllables;
        if (rowSpan->track == mainTrack)
            for (const NoteEvent* n : rowSpan->notes) {
                auto wit = wordVoice.find(n->startTicks);
                if (wit != wordVoice.end() && wit->second == rowSpan->voice &&
                    lyricAssign.at.find(n->startTicks) != lyricAssign.at.end())
                    ownedSyllables.insert(n->startTicks);
            }
        const std::set<long>* syllableTicks =
            ownedSyllables.empty() ? nullptr : &ownedSyllables;

        // ---- 列级模拟：逐列算「writer 印出的拍数 - 实际拍数」的期望偏差 ----
        //
        // 允许量不再是「每列一个吸附误差上界」的粗上界，而是把 writer 的
        // 逐列打印决策**完整复刻**一遍后得到的**精确期望偏差**：
        //   1. 同音相邻合并（writer 会把 `1 1` 合成 `1 -`；三连音、同拍多音、
        //      跨小节线不合并）；
        //   2. 同拍成组和弦（组时值取最短）；
        //   3. 休止空档按小节切段（短于门槛整段丢掉；最近档上取整观感优先，
        //      否则贪心拆段留小洞；延伸到小节末才许填满）；
        //   4. 音符列按「精确拆段 → 最近档 → smallOver 上取整 → 填满小节 →
        //      贪心拆段」的顺序决策，向下取整留下的**整段洞**可以比档距的
        //      一半还大（2.333 拍夹在 2 与 3 之间：nearest=2，洞 1/3 拍 > 1/4 拍）；
        //   5. 洞补给**同一小节**的下一列（能精确表达才补）；三连音列不印
        //      时值后缀，却也会把待补的洞吞掉；
        //   6. 三连音列在主口径下每个音只算 1/3 拍，与真实时值的差是字形
        //      本身的模糊。
        // 每一小节的期望偏差 = Σ(实际 - 印出)。判据变成：谱面实际差必须
        // **等于**期望偏差（而不是不超过某个上界）——writer 决策树有任何
        // 一处与模型分叉，这里都会现形。
        struct Col {
            long onset = 0;
            long dur = 0;
            bool trip = false;
            bool grace = false;
        };
        std::map<long, long> devByBar;
        {
            std::vector<NoteEvent> seq;
            seq.reserve(rowSpan->notes.size());
            for (const NoteEvent* n : rowSpan->notes) seq.push_back(*n);
            // v1.249.0：音高先折回弯音，与 writer 同口径。
            //
            // 下面第一步就是「同音相邻合并」，判的是 `seq[i].pitch ==
            // merged.back().pitch`；而 writer（formatJianpu / html / musicxml
            // 三处）都是先 `foldBendPitch(pitch, pitchBendOffset(...))` 再合并。
            // 这里若拿**未折回**的音高去比，模型与谱面就会在「两个音的弯音
            // 修正后到底同不同音」上分叉：
            //   `.probe/v1249/bend_p027.mid` 第 1 小节有两颗原音高都是 62 的
            //   相邻音（1840 tick / 80 tick），后一颗带 +1 半音弯音 → 谱面把
            //   它们当成 61 与 62 分开写（`b7,` + `7,%%`），模型却按 62 与 62
            //   合成一颗 560 tick 的音，于是 dev 多记了整整一档（120 vs 谱面
            //   实际的 60 tick），三连音小节又不吃「方向 + 量级」那层豁免，
            //   直接判成拍数不守恒——谱面一个记号都没写错（#6：派生视图不许
            //   重拍上游判断；上游已经把弯音折进音高了）。
            // 折回只影响「同不同音」，不改任何时值，所以无弯音的素材逐 tick
            // 不变（pitchBendOffset 返回 0 时 foldBendPitch 原样返回）。
            for (auto& n : seq) {
                long bs = 0, be = 0;
                bendWindow(n, &bs, &be);
                n.pitch = foldBendPitch(n.pitch,
                                        pitchBendOffset(data, bs, be, n.channel));
            }
            const std::vector<bool> trip0 = detectTriplets(seq, division, &grid);
            std::map<long, int> onsetCount;
            for (const auto& n : seq) onsetCount[n.startTicks]++;
            auto isSingle = [&](long tick) {
                auto it = onsetCount.find(tick);
                return it == onsetCount.end() || it->second <= 1;
            };
            std::vector<NoteEvent> merged;
            for (size_t i = 0; i < seq.size(); i++) {
                if (!merged.empty() && !trip0[i] && !trip0[i - 1] &&
                    seq[i].pitch == merged.back().pitch &&
                    seq[i].startTicks ==
                        merged.back().startTicks + merged.back().durationTicks &&
                    isSingle(seq[i].startTicks) && isSingle(merged.back().startTicks) &&
                    // 与 formatTrack 同一道「同音不同字不合并」闸门（#163）。
                    !(syllableTicks &&
                      (syllableTicks->count(seq[i].startTicks) ||
                       syllableTicks->count(merged.back().startTicks))) &&
                    grid.barIndex(seq[i].startTicks) == grid.barIndex(merged.back().startTicks)) {
                    merged.back().durationTicks += seq[i].durationTicks;
                    continue;
                }
                merged.push_back(seq[i]);
            }
            const std::vector<bool> triplets = detectTriplets(merged, division, &grid);
            std::vector<Col> cols;
            for (size_t idx = 0; idx < merged.size(); ) {
                size_t grpEnd = idx + 1;
                while (grpEnd < merged.size() &&
                       merged[grpEnd].startTicks == merged[idx].startTicks)
                    grpEnd++;
                long groupDur = std::max<long>(merged[idx].durationTicks, 1);
                for (size_t k = idx + 1; k < grpEnd; k++)
                    groupDur = std::min(groupDur,
                                        std::max<long>(merged[k].durationTicks, 1));
                Col c;
                c.onset = merged[idx].startTicks;
                c.dur = groupDur;
                c.trip = triplets[idx];
                c.grace = expr.isGraceNote(merged[idx].startTicks, merged[idx].channel);
                cols.push_back(c);
                idx = grpEnd;
            }

            const long gate = std::max<long>(1, division / 2);
            const long unit = std::max<long>(1, division / 8);
            auto addDev = [&](long bar, long d) { devByBar[bar] += d; };
            // 音符列（exactRest=false）的印出量：复刻 emitDurationTokens。
            auto notePrinted = [&](long ticks, long startTick, long barEndTick,
                                   bool mayFill) -> long {
                if (ticks <= 0) return 0;
                const long snapped = nearestNotatableTicks(ticks, division);
                const bool smallOver = snapped > ticks && (snapped - ticks) <= unit;
                if (snapped != ticks) {
                    const std::vector<long> parts = splitNotatableTicks(ticks, division);
                    if (!parts.empty()) return ticks;    // SPLIT：精确拆段
                }
                if (snapped <= ticks) return snapped;    // 最近档向下取整
                if (smallOver) return snapped;           // 上取整 ≤ 1/8 拍
                if (mayFill && startTick + snapped <= barEndTick)
                    return snapped;                      // 这一列是本小节最后一列：填满
                long left = ticks;                       // GREEDY：宁短不长
                bool any = false;
                while (left > 0) {
                    const long part = largestNotatableTicks(left, division);
                    if (part <= 0) break;
                    left -= part;
                    any = true;
                }
                return any ? ticks - left : snapped;     // SMALL：退回最近档
            };
            // 休止列（exactRest=true）：smallOver 优先于精确拆段，其余贪心拆段。
            // 「允许填满小节」只对**上取整**成立（v1.277.0，与 writer 同口径）：
            // 延伸小节末的休止若被吸附到更短的档位（2.5 拍 -> 半音符 2 拍），
            // 这一小节就凭空短半拍，而 MusicXML 仍是 1200 tick。旧模型复刻的是
            // 旧 writer（`!mayFill` 才拆），writer 改对之后模型还在算「该少印
            // 0.5 拍」，approxGrid 桶立刻非零——判据跟着实现漂这一条（#89 推论
            // ④），改实现必须同批改模型。
            auto restPrinted = [&](long ticks, long startTick, long barEndTick,
                                   bool mayFill) -> long {
                if (ticks <= 0) return 0;
                const long snapped = nearestNotatableTicks(ticks, division);
                const bool smallOver = snapped > ticks && (snapped - ticks) <= unit;
                const bool fillsUp = mayFill && snapped >= ticks;
                if (snapped == ticks) return snapped;
                if (!smallOver && !fillsUp) {
                    long left = ticks;
                    while (left > 0) {
                        const long part = largestNotatableTicks(left, division);
                        if (part <= 0) break;
                        left -= part;
                    }
                    if (left < ticks) return ticks - left;   // RESTSPLIT
                    return snapped;
                }
                if (snapped <= ticks) return snapped;
                if (smallOver) return snapped;           // 上取整 ≤ 1/8 拍
                if (mayFill && startTick + snapped <= barEndTick)
                    return snapped;                      // 延伸到小节末：填满
                long left = ticks;                       // GREEDY：宁短不长
                while (left > 0) {
                    const long part = largestNotatableTicks(left, division);
                    if (part <= 0) break;
                    left -= part;
                }
                return ticks - left;
            };
            // 洞记账：与 writer 同一套 holeTicks/holeBar（单洞，后洞覆盖前洞）。
            // 注意 pendingHole **只管补偿**，不承担偏差记账——每一段的偏差
            // （实际 - 印出）在打印时已经计入 devByBar；待补的洞若被下一列
            // 补上，那一列会多印一截、偏差自然为负，两边正好抵消；若一直没
            // 被补上，净偏差就是洞本身。这里若再手动加一遍就会双重记账。
            long pendingHole = 0, pendingHoleBar = -1;
            long prevEnd = 0;
            bool started = false;
            auto dropHole = [&](long bar, long hole) {
                pendingHole = hole;
                pendingHoleBar = bar;
            };
            // 休止空档 [prevEnd, endTick)：短于门槛整段丢掉；其余按小节切段。
            auto doRest = [&](long endTick) {
                const long gap = endTick - prevEnd;
                if (gap < gate) {
                    for (long t = prevEnd; t < endTick; ) {
                        const long b = grid.barIndex(t);
                        long seg = std::min(endTick, grid.barEnd(b)) - t;
                        if (seg <= 0) break;
                        addDev(b, seg);                  // 印不出来，整段是洞
                        t += seg;
                    }
                    return;
                }
                if (!started && endTick <= 0) return;
                long t = prevEnd;
                while (t < endTick) {
                    const long b = grid.barIndex(t);
                    const long seg = std::min(endTick, grid.barEnd(b)) - t;
                    if (seg <= 0) break;
                    const bool fills = (t + seg == grid.barEnd(b));
                    const long printed = restPrinted(seg, t, grid.barEnd(b), fills);
                    addDev(b, seg - printed);
                    if (printed < seg) dropHole(b, seg - printed);
                    t += seg;
                }
            };

            for (size_t ci = 0; ci < cols.size(); ++ci) {
                const Col& c = cols[ci];
                const long cbar = grid.barIndex(c.onset);
                const long barEndC = grid.barEnd(cbar);
                if (c.grace) {                           // 倚音：不印，只推 prevEnd
                    doRest(c.onset);
                    // v1.245.0：只记「真正多出来的那一段」。倚音不占字形，
                    // 但它可能压在前一颗音的尾巴上（同一轨里装饰音叠在
                    // 主音尾上是常见写法，随机小曲的生成器也这么造）。
                    // 重叠的那一截本来就被前一颗音占掉了，谱面并不因为
                    // 倚音再多短一截；旧版按整颗 dur 记账，重叠多少就多
                    // 记多少，于是「模型算的期望偏差」大于谱面实际差。
                    // 非三连音小节走「方向对上、量级不超」，多记一点仍
                    // 然放行，看不出来；三连音小节要求**逐 tick 相等**，
                    // 整类就被判成拍数不守恒（.probe/v1245 扩扫实测 4 份，
                    // 四份都含倚音、都多记 div/24）。
                    const long gEnd = c.onset + c.dur;
                    const long gFrom = std::max(prevEnd, c.onset);
                    // 与下一列重叠的那一截也不算：下一列从它的音头起
                    // 就把这段时间占住了（`(#5)5` 这种倚音压在主音头上的
                    // 写法在生成器与真实演奏里都常见）。
                    const long gNext = (ci + 1 < cols.size())
                                           ? cols[ci + 1].onset
                                           : (long)0x3fffffffffffffffLL;
                    const long gTo = gNext < gEnd ? gNext : gEnd;
                    addDev(cbar, gTo > gFrom ? gTo - gFrom : 0);
                    if (gEnd > prevEnd) prevEnd = gEnd;
                    started = true;
                    continue;
                }
                doRest(c.onset);
                if (c.trip) {
                    // 三连音列：只印音头，节奏由 3(...) 表达。补偿块照跑
                    // （writer 会把待补的洞清零却补不进字形——洞保持为净偏差，
                    // 偏差在洞产生的那一列已经计过，这里只清账）。
                    if (pendingHole > 0 && pendingHoleBar == cbar &&
                        canNotateExactly(c.dur + pendingHole, division)) {
                        pendingHole = 0;
                        pendingHoleBar = -1;
                    }
                    addDev(cbar, c.dur - division / 3);  // 主口径：每音 1/3 拍
                    prevEnd = c.onset + c.dur;
                    started = true;
                    continue;
                }
                const long noteEnd = c.onset + c.dur;
                if (noteEnd <= barEndC) {
                    long printDur = c.dur;
                    long printShift = 0;
                    if (pendingHole > 0 && pendingHoleBar == cbar) {
                        const long want = c.dur + pendingHole;
                        if (canNotateExactly(want, division)) {
                            printDur = want;
                            printShift = pendingHole;
                            pendingHole = 0;
                            pendingHoleBar = -1;
                        }
                    }
                    // 最后一列（本小节后面没有别的列）才许按最近档填满小节。
                    size_t next = static_cast<size_t>(&c - &cols[0]) + 1;
                    const bool lastInBar =
                        next >= cols.size() || cols[next].onset >= barEndC;
                    const long printed =
                        notePrinted(printDur, c.onset - printShift, barEndC, lastInBar);
                    addDev(cbar, c.dur - printed);
                    if (printed < printDur) dropHole(cbar, printDur - printed);
                } else {
                    // 跨小节：先写满本小节（mayFill=true），再逐小节续写。
                    // 注意：writer 的跨小节首段与续写（emitHeld）都**丢弃**
                    // emitDurationTokens 的返回值——洞不记账、不参与补偿，
                    // 这里也一律不 dropHole（偏差本身照记）。
                    const long firstSeg = barEndC - c.onset;
                    const long printed = notePrinted(firstSeg, c.onset, barEndC, true);
                    addDev(cbar, firstSeg - printed);
                    long t = barEndC;
                    while (t < noteEnd) {
                        const long b = grid.barIndex(t);
                        const long seg = std::min(noteEnd, grid.barEnd(b)) - t;
                        if (seg <= 0) break;
                        long printed2;
                        if (seg % division == 0) {
                            printed2 = seg;              // 整拍 "-"，一列不差
                        } else {
                            printed2 = notePrinted(seg, t, grid.barEnd(b),
                                                   t + seg == grid.barEnd(b));
                        }
                        addDev(b, seg - printed2);
                        t += seg;
                    }
                }
                prevEnd = c.onset + c.dur;
                started = true;
            }
        }

        for (size_t i = 0; i < bars.size(); i++) {
            const PrintedBar& pb = bars[i];
            const bool last = (i + 1 == bars.size());
            long barNo = (long)i;
            if (!pb.ok) {
                r.skipped++;
                r.skipUnparsed++;
                continue;
            }
            if (last) {                       // 尾上休止按设计不补，末节不判
                r.skipped++;
                r.skipLastBar++;
                continue;
            }
            // 网格里这一小节本身就不满（弱起 / 0x58 落在小节中间被截断），
            // 按设计就短，不判。
            const long fullLen =
                (long)std::llround(grid.sigForBar(barNo).barLengthTicks(division));
            if (fullLen <= 0 || grid.barSpan(barNo) != fullLen) {
                r.skipped++;
                r.skipShortBar++;
                continue;
            }
            const TimeSignature sig = grid.sigForBar(barNo);
            const double meterBeats =
                (double)sig.numerator * 4.0 / (double)(1 << sig.denomPow);
            r.bars++;
            if (std::fabs(pb.beats - meterBeats) <= kTol) continue;
            // 三连音单位在字形上不可见：换 2/3 拍再对一次（见 PrintedBar）。
            if (pb.okAlt && std::fabs(pb.beatsAlt - meterBeats) <= kTol)
                continue;
            TextBarIssue is;
            is.line = (int)ti + 1;
            is.bar = barNo;
            is.printed = pb.beats;
            is.want = meterBeats;
            is.text = pb.text;
            // 这一小节的差是不是「记谱本身的极限」。上面的列级模拟已经把
            // writer 的逐列打印决策完整复刻了一遍，得到这一小节**应有的**
            // 偏差（实际拍数 - 印出拍数，可正可负）。判据是「谱面实际差与
            // 期望偏差**同向且量级不超**」：方向对上了，才说明谱面少的正是
            // 模型早就说明会少的那一截；方向反了就是「模型说少印、谱面却多
            // 印」，那是 writer 与模型分叉，不是记谱极限。
            //
            // 旧版对期望偏差取绝对值（v1.225.0 修）：4/4 小节印成 4.25 拍
            // 时 deficit = -0.25 拍，只要 allowance = +0.5 拍就被记成近似
            // 记谱放行，与 text_verify.hpp「印多了（超过拍号）永远算缺陷」
            // 正好相反——同一份 MIDI 下「少印 0.25 拍」报 FAIL、「多印
            // 0.25 拍」却通过（.probe/v1225 实测）。
            const long dev = devByBar[barNo];
            const double deficit = meterBeats - pb.beats;
            const bool sameDir = dev != 0 && ((dev > 0) == (deficit > 0));
            // 三连音小节不给近似豁免。这条规矩 v1.158.0 就立了（`3(...)` 的
            // 音头本来就落在 1/3 拍网格上，「音头不在 1/8 拍网格」这条理由
            // 对它不成立），但 v1.159.0 把判据升级成列级模拟时只留下
            // PrintedBar::triplet 的赋值，读者丢了（v1.225.0 接回）。
            // v1.232.0：三连音小节也有一类「真的印不出来」的缺口——小节开头
            // （或小节中段）不足半拍的空档写不出休止符，那几 tick 既没有音符
            // 也没有休止符，谱面必然短一截。旧版把三连音小节整类排除在近似
            // 豁免之外（理由本身没错：3(...) 的音头就落在 1/3 拍网格上，
            // 「音头不在 1/8 拍网格」这条对它不成立），于是「人性化音头 +
            // 三连音」的合法 MIDI 一律被判不守恒、退出码 5，而谱面本身一个
            // 字都没写错（v1.232 随机小曲守卫实测：24 份里 6 份；开抖动版 3
            // 份，两个方向都有——印少的与印多的）。
            //
            // 这里不主张放宽判据，而是要求**逐 tick 对上账**：这一小节的差
            // 必须与模型算出的期望偏差（dev，逐列模拟 writer 的打印决策）
            // 一 tick 不差。approxGrid 用的是「方向对上、量级不超」，这一桶
            // 更严——三连音真被写坏（v1.190 那类）时少的量对不上这本账，
            // 照样进 issues。
            //
            // 两个方向都要认（v1.232.0 同一轮补上）：档位表里没有的音长会
            // 被**向上**取整，于是同一小节可能反过来「印多了」——20 tick 的
            // 跨小节尾巴印成 `-%%`（0.125 拍）、220 tick 收成 `4_`（0.5 拍），
            // 合计比拍号多 0.125 拍，而 dev 也正好是 -0.125 拍。那仍然是
            // 「模型早就说明会这样印」，不是分叉。反过来，v1.225.0 那条规矩
            // （模型说少印、谱面却多印 → 缺陷）靠 sameDir 守着：两边的符号
            // 必须一致，多印只有在 dev 也是负的时候才放行。
            // v1.244.0：--no-quantize 下也按**成因**分桶，不再一律倒进
            // approx。旧版把这一档整块当成「吸附到最近档」，实测却有
            // 不少小节的差额与模型算出的期望偏差**一 tick 不差**——那说明
            // 谱面短的正是模型早就说明会印不出来的那一截（空档 / 档位向上
            // 取整），与「原始时值被吸附」是两回事。分桶只改提示语与计数，
            // **不改变判据强度**：allowApprox 仍然不判缺陷、不影响 ok()。
            const bool magOk =
                sameDir && std::fabs(deficit) * (double)division
                               <= (double)std::labs(dev) + kTol;
            // 逐 tick 相等比「方向与量级」更严，先判；两者都按同一份
            // dev 记账，不另立第二套口径（#21）。
            const bool tickExact =
                sameDir && std::llround(std::fabs(deficit) * (double)division)
                               == std::labs(dev);
            // v1.245.0：两条路径的**分派顺序必须一致**。v1.244 只把
            // `--no-quantize` 那条路改成「先 tickExact」，量化这条路仍是
            // 「先 magOk」（注释还写着「顺序一位不动」），于是同一个小节、
            // 同一份谱面、同一份 dev 在两条路径下拿到两个不同的成因名字：
            // rest_hole_nextbar.mid 第 6 小节 dev=15 tick / 差 0.125 拍 /
            // tickExact 真，`--no-quantize` 报「印不出来的空档」、默认报
            // 「音头不在 1/8 拍网格」（.probe/v1245 实测）。归因是事实，
            // 不该随开关变。
            //
            // 顺序按「能精确解释的先认」：tickExact ⊂ magOk，逐 tick 对上
            // 账说明这一节的差额正好是模型算出的那一截，名字就叫「印不出
            // 来的空档」；只有对不上一 tick 的，才退到「方向与量级」这层
            // 粗略解释。三连音小节照样受 !pb.triplet 挡在 grid 之外，两条
            // 路径这一条也没变。
            if (tickExact) {
                r.approxHole.push_back(is);
            } else if (!pb.triplet && magOk) {
                r.approxGrid.push_back(is);
            } else if (allowApprox) {
                r.approx.push_back(is);
            } else {
                r.issues.push_back(is);
            }
        }
    }
    return r;
}

std::string formatTextVerifyReport(const TextVerifyReport& r,
                                  const std::string& label) {
    const std::string pfx = label.empty() ? std::string() : (label + ": ");
    std::string out;
    if (r.ok()) {
        const int unchecked = r.uncheckedSkipped();
        out = pfx + "文本谱核对 " + std::to_string(r.lines) + " 行 / "
            + std::to_string(r.bars) + " 小节";
        if (r.bars == 0) {
            // 一个小节都没真判（单小节文件整篇是「末小节」，或全部落在
            // 弱起/截短口径里）。这时说「守恒」是把没查说成查过——自检的
            // 可信度全靠这句话，宁可直说没核。
            out += "：没有可比对的小节，本次未做拍数核对";
        } else if (unchecked > 0) {
            // 有真核过的小节，也有本次没能核对的小节。这时说「每小节拍数
            // 守恒」与紧跟着的「不能据此说全谱守恒」自相矛盾——同一份报告
            // 给读者两个相反结论。通过行先把核过与未核的实测量分开说。
            //
            // v1.265.0：这一支还得把「精确 / 近似」再分开一次。旧版在这里
            // 直接写「N 小节拍数守恒」——N 是**核过**的小节数，其中可能有几
            // 小节只是近似记谱，紧接着的提示又明明白白写着「3 处小节……
            // 属记谱精度极限」，同一份报告里一句话说守恒、一句话说只能近似。
            // 为什么九年没露：良构素材上「有未核」与「有近似」几乎不共现，
            // 全部 133 份 × 两条路径 266 次里一次都没撞上；直到 v1.265.0 拿
            // 600 例字节突变跑分桶判据才第一次撞出来（.probe/v1265 的 k161）。
            // 措辞规则与下面那一支同一套：有近似就不能说守恒（#21）。
            const int loose = (int)(r.approx.size() + r.approxGrid.size()
                                    + r.approxHole.size());
            const int exactBars = r.bars - loose;
            if (loose > 0) {
                out += "，" + std::to_string(exactBars > 0 ? exactBars : 0)
                    + " 小节拍数精确守恒，" + std::to_string(loose)
                    + " 小节只能近似记谱（见提示），另有 "
                    + std::to_string(unchecked) + " 小节本次未核（成因见提示）";
            } else {
                out += "，" + std::to_string(r.bars) + " 小节拍数守恒，另有 "
                    + std::to_string(unchecked) + " 小节本次未核（成因见提示）";
            }
        } else if (r.approx.empty() && r.approxGrid.empty() && r.approxHole.empty()) {
            out += "，每小节拍数守恒";
        } else {
            // 有近似小节时不能说「每小节拍数守恒」——那就把「没精确核到」
            // 说成「核过了」。核过的与只能近似的必须分开说。
            const int loose = (int)(r.approx.size() + r.approxGrid.size()
                                    + r.approxHole.size());
            const int exactBars = r.bars - loose;
            out += "，" + std::to_string(exactBars > 0 ? exactBars : 0)
                + " 小节拍数精确守恒，" + std::to_string(loose)
                + " 小节只能近似记谱（见提示）";
        }
        // 跳过的原因必须分开报：弱起/截短/末小节是「按设计不判」，
        // 谱行对不上模型或 token 认不出是「本次没核到」。旧版把五项合成
        // 一句「按设计不判」，short_meter.mid 的 40 小节其实一行都没核，
        // 报告却让读者以为都是设计上豁免的（v1.211.0）。
        const int design = r.designSkipped();
        if (design > 0) {
            out += "（另有 " + std::to_string(design) + " 小节按设计不判：";
            bool first = true;
            if (r.skipLastBar > 0) {
                out += "末小节 " + std::to_string(r.skipLastBar);
                first = false;
            }
            if (r.skipShortBar > 0) {
                if (!first) out += "、";
                out += "弱起/截短 " + std::to_string(r.skipShortBar);
            }
            out += "）";
        }
        if (unchecked > 0) {
            out += "\n" + pfx + "提示：另有 " + std::to_string(unchecked)
                 + " 小节本次未能核对（不是按设计豁免）：";
            bool first = true;
            if (r.skipMisaligned > 0) {
                out += "谱行小节数与模型不符 " + std::to_string(r.skipMisaligned);
                first = false;
            }
            if (r.skipUnpaired > 0) {
                if (!first) out += "、";
                out += "谱行描述对不上唯一一条轨道 " + std::to_string(r.skipUnpaired);
                first = false;
            }
            if (r.skipUnparsed > 0) {
                if (!first) out += "、";
                out += "小节里有认不出的写法 " + std::to_string(r.skipUnparsed);
            }
            out += "；这些小节的拍数本次未核，不能据此说全谱守恒";
        }
    } else {
        out = pfx + "文本谱拍数不守恒 " + std::to_string(r.issues.size())
            + " 处：";
        for (const auto& it : r.issues) {
            out += "\n  [FAIL] 第 " + std::to_string(it.line) + " 行谱 第 "
                 + std::to_string(it.bar + 1) + " 小节：印出 "
                 + fmtBeats(it.printed) + " 拍 / 拍号应 " + fmtBeats(it.want)
                 + " 拍：`" + it.text + "`";
        }
    }
    // 空行单独说：一拍都没印出来的谱行，与「某小节少印几拍」是两回事，
    // 混在同一句里会让人以为只是排版差了几拍。
    if (!r.emptyLines.empty()) {
        std::string part = pfx + "文本谱有 " + std::to_string(r.emptyLines.size())
            + " 行一个小节都没印出来（谱面是空的）：";
        for (const auto& l : r.emptyLines)
            part += "\n  [FAIL] 印出 0 个音：" + l;
        out = r.issues.empty() ? part : (out + "\n" + part);
    }
    if (!r.approx.empty()) {
        out += "\n" + pfx + "提示：" + std::to_string(r.approx.size())
             + " 处小节拍数不满，差额与另外两种成因（档位吸附、印不出来的"
               "空档）都对不上账——"
               "--no-quantize 保留 MIDI 原始时值，音头/音尾会被写端按最近的"
               "可打印列位重新摆放，本程序算不出这一处应有的偏差，只能如实"
               "报差额；要严格对齐请去掉该开关";
    }
    if (!r.approxGrid.empty()) {
        out += "\n" + pfx + "提示：" + std::to_string(r.approxGrid.size())
             + " 处小节拍数不满——MIDI 里的音头 / 时值不在 1/8 拍网格上"
               "（如 1780 tick 这种位置），简谱最小只记到 1/8 拍，余下不足"
               " 1/8 拍的部分印不出来。这是记谱精度本身的极限，不是缺陷；"
               "要对得整整齐齐，请先在编曲软件里把音符量化到 1/8 拍网格";
    }
    if (!r.approxHole.empty()) {
        out += "\n" + pfx + "提示：" + std::to_string(r.approxHole.size())
             + " 处小节的拍数与拍号之差，正好等于「印不出来的空档」——"
               "不足半拍（八分休止）的空白一律不记休止符，那几 tick 既没有"
               "音符也没有休止符；反过来，档位表里没有的音长会向上取整、"
               "跨小节的尾巴也只留得下最短的一档，多出来的那几 tick 同样"
               "印不出来（小节开头晚进、门限收尾、时值吸附都可能留下这"
               "一小段）。缺口与空档的 tick 数逐一对上账，属记谱精度极限，"
               "不是谱面写错；要让这几小节也对得整整齐齐，请把音头与音尾"
               "都量化到 1/8 拍网格";
    }
    return out;
}

}  // namespace m2j
