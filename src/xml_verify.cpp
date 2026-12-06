// xml_verify.cpp - 输出自检的实现：一个刻意「只读、不共享 writer 状态」的扫描器
//
// 为什么不复用 renderMusicXml() 内部的那套 Bookkeeping：那是**写**的时候顺手
// 记下的，写错了它自己也跟着错（v1.146.0 的尾节缺失就是这么漏过去的——循环
// 按片段推进，压根没有「全曲末节」这个概念）。自检必须从**已经生成的那份
// 文本**重新数一遍，用 MusicXML 的语义（游标 = note 前进 / backup 后退）而不是
// 生成时的中间量。这样 writer 的推算错位才照得出来。
//
// 代价是要自己扫字符串。好在输出是本程序自己写的，格式规整（一行一个元素、
// 无属性换行、无自闭合缩进变体），不需要通用的 XML 解析器；仓库也一直坚持
// 零第三方依赖。
#include "midi2jianpu/xml_verify.hpp"

#include <algorithm>
#include <cstddef>
#include <string>
#include <utility>
#include <vector>

namespace m2j {
namespace {

constexpr size_t kNpos = std::string::npos;

size_t litLen(const char* lit) { return std::char_traits<char>::length(lit); }

// 在 [from, to) 里找 lit。区间限定很重要：一个 part 的检查绝不能读到下一个
// part 的字节，否则「本 part 尾节是不是休止」会拿别人的音符来判定。
size_t findIn(const std::string& s, const char* lit, size_t from, size_t to) {
    if (from >= to || to > s.size()) return kNpos;
    const size_t p = s.find(lit, from);
    if (p == kNpos || p + litLen(lit) > to) return kNpos;
    return p;
}

// XML Schema 的 whiteSpace 折叠：元素内容两端的 space / tab / CR / LF 都算空白。
bool isXmlSpace(char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

// 读一段按 XML Schema 词法写的非负数：折叠两端空白、可选正号、整数部分、
// 可选小数部分，并且**必须正好读到末尾**。
//
// 为什么不逐字符判 '0'..'9'（v1.217.0）：tagLong() 服务的这几个元素在 schema
// 里类型各不相同，词法都比「一串数字」宽——
//   <duration> / <divisions> -> positive-divisions -> divisions -> xs:decimal
//                               两端空白 + 可选正负号 + 可选小数
//   <staff>                  -> xs:positiveInteger   两端空白 + 可选正号
//   <voice> / <beats> / <beat-type> -> xs:string     任意字符串（beats 有 "4+3"）
// 旧实现见到 '+'、空白或 '.' 就 break，合规文件被读成「没有这个值」：时值按 0
// 计、拍号沿用上一节、声部号整条丢弃。这既误报（+1920 报「时值合计 0」）也漏报
// （"4+3" 只读到 4、小数被截断还照样「守恒」）。
// 负数一律作废：调用方要的全是非负的量（时值 / 拍数 / 声部号 / 谱表号），
// -480 是坏值，不是「很小的值」，不能当 0 混过去。
// 尾部有杂字符也整值作废："480abc" 不是一个数，读成 480 比读不出来更危险。
bool readNonNegNumber(const std::string& s, size_t from, size_t to,
                      bool allowFraction, long* out, bool* nonIntegral) {
    size_t i = from, e = to;
    while (i < e && isXmlSpace(s[i])) ++i;
    while (e > i && isXmlSpace(s[e - 1])) --e;
    if (i >= e) return false;
    if (s[i] == '+') ++i;
    else if (s[i] == '-') return false;
    long n = 0;
    bool any = false;
    for (; i < e && s[i] >= '0' && s[i] <= '9'; ++i) {
        // 防御：畸形数字不许溢出成负数，溢出会让「差多少」这类报错变成噪音。
        if (n > 100000000L) return false;
        n = n * 10 + (s[i] - '0');
        any = true;
    }
    if (n > 100000000L) return false;
    bool fracNonZero = false;
    if (allowFraction && i < e && s[i] == '.') {
        ++i;
        const size_t fs = i;
        for (; i < e && s[i] >= '0' && s[i] <= '9'; ++i)
            if (s[i] != '0') fracNonZero = true;
        if (i == fs) return false;   // "480." 后面必须有数字
    }
    if (i != e || !any) return false;
    // ".0" 这类小数部分为零的值可以按整数记账；非零小数记不下整 tick，
    // 只回报「有小数」，由调用方决定这一节还能不能按时值核（见 auditMeasure）。
    if (fracNonZero && nonIntegral) *nonIntegral = true;
    if (out) *out = n;
    return true;
}

// 三态读取：1 = 读到了，0 = 没有这个标签，-1 = 标签在、但值读不出可用的数字。
// 缺标签与坏值必须分开：缺 <duration> 是 grace / 休止的正常形态，坏值是文件
// 真的坏了——把它当 0 混过去，报出来的是「时值合计少了一截」这种误导性结论。
int tagNumberState(const std::string& s, const char* open, const char* close,
                   size_t from, size_t to, bool allowFraction,
                   long* out, bool* nonIntegral) {
    const size_t a = findIn(s, open, from, to);
    if (a == kNpos) return 0;
    const size_t v = a + litLen(open);
    const size_t b = s.find(close, v);
    if (b == kNpos || b > to) return 0;
    long n = 0;
    if (!readNonNegNumber(s, v, b, allowFraction, &n, nonIntegral)) return -1;
    if (out) *out = n;
    return 1;
}

// <duration>480</duration> 这类「标签包一个数」的取值；没有 / 读不出来返回 -1。
long tagLong(const std::string& s, const char* open, const char* close,
             size_t from, size_t to, bool allowFraction = false,
             bool* nonIntegral = nullptr) {
    long n = 0;
    return tagNumberState(s, open, close, from, to, allowFraction, &n, nonIntegral) == 1
               ? n : -1;
}

// <beats> 是 xs:string，官方允许把复合拍号写在一个元素里（"3+2"、"3+2+2"）。
// 逐段求和；只允许一个前导空段（"+4" 的写法），其余空段作废（"4+"、"4++3"）。
long tagAdditiveLong(const std::string& s, const char* open, const char* close,
                     size_t from, size_t to) {
    const size_t a = findIn(s, open, from, to);
    if (a == kNpos) return -1;
    const size_t v = a + litLen(open);
    const size_t b = s.find(close, v);
    if (b == kNpos || b > to) return -1;
    long sum = 0;
    size_t seg = v;
    bool first = true;
    for (size_t i = v;; ++i) {
        if (i != b && s[i] != '+') continue;
        const bool empty = (i == seg);
        if (!(empty && first)) {
            long part = 0;
            if (!readNonNegNumber(s, seg, i, false, &part, nullptr)) return -1;
            sum += part;
            if (sum > 100000000L) return -1;
        }
        if (i == b) break;
        seg = i + 1;
        first = false;
    }
    return sum > 0 ? sum : -1;
}

struct Measure {
    std::string number;
    size_t bodyBegin = 0;
    size_t bodyEnd = 0;
    bool implicit = false;
};

struct Part {
    std::string id;
    std::vector<Measure> measures;
    size_t bodyBegin = 0;   // <part ...> 之后到 </part> 之前
    size_t bodyEnd = 0;
};

// 按文档顺序切出各 <part> 及其 <measure>。两者都不嵌套，非贪婪匹配到自己
// 的收尾即可；`</part>` 不会被 `</part-list>` 误命中（多一个 '-'）。
std::vector<Part> splitParts(const std::string& xml) {
    std::vector<Part> parts;
    size_t pos = 0;
    for (;;) {
        const size_t a = xml.find("<part id=\"", pos);
        if (a == kNpos) break;
        const size_t vb = a + 10;                     // strlen("<part id=\"")
        const size_t ve = xml.find('"', vb);
        if (ve == kNpos) break;
        const size_t headEnd = xml.find('>', ve);
        if (headEnd == kNpos) break;
        const size_t bodyEnd = xml.find("</part>", headEnd);
        if (bodyEnd == kNpos) break;

        Part p;
        p.id = xml.substr(vb, ve - vb);
        p.bodyBegin = headEnd + 1;
        p.bodyEnd = bodyEnd;

        size_t q = headEnd + 1;
        for (;;) {
            const size_t m = xml.find("<measure number=\"", q);
            if (m == kNpos || m >= bodyEnd) break;
            const size_t nb = m + 17;                 // strlen("<measure number=\"")
            const size_t ne = xml.find('"', nb);
            if (ne == kNpos || ne > bodyEnd) break;
            const size_t hEnd = xml.find('>', ne);
            if (hEnd == kNpos || hEnd > bodyEnd) break;
            const size_t mEnd = xml.find("</measure>", hEnd);
            if (mEnd == kNpos || mEnd > bodyEnd) break;

            Measure ms;
            ms.number = xml.substr(nb, ne - nb);
            ms.bodyBegin = hEnd + 1;
            ms.bodyEnd = mEnd;
            ms.implicit = xml.substr(ne, hEnd - ne).find("implicit=\"yes\"")
                          != kNpos;
            p.measures.push_back(ms);
            q = mEnd + 10;                            // strlen("</measure>")
        }
        parts.push_back(std::move(p));
        pos = bodyEnd + 7;                            // strlen("</part>")
    }
    return parts;
}

void add(std::vector<VerifyIssue>& v, std::string where, std::string what) {
    v.push_back(VerifyIssue{std::move(where), std::move(what)});
}

std::string num(long long n) { return std::to_string(n); }

// 一小节的时值守恒：游标从小节起点出发，结束时必须正好落在小节末尾。
//
// 这条口径与 tests/check_bar_beats.py / check_xml_structure.py 一致，但实现
// 完全独立——那边数文本谱的拍、这边按 MusicXML 的游标语义数 duration。
bool isWholeRest(const std::string& xml, const Measure& ms) {
    return findIn(xml, "<rest measure=\"yes\"/>", ms.bodyBegin, ms.bodyEnd)
           != kNpos;
}

bool hasTone(const std::string& xml, const Measure& ms) {
    return findIn(xml, "<pitch>", ms.bodyBegin, ms.bodyEnd) != kNpos
        || findIn(xml, "<unpitched>", ms.bodyBegin, ms.bodyEnd) != kNpos;
}

// 纯数字串 -> long；空串、含非数字、位数离谱都算解析失败。
bool parseDigits(const std::string& s, long& out) {
    if (s.empty()) return false;
    long n = 0;
    for (char c : s) {
        if (c < '0' || c > '9') return false;
        if (n > 100000000L) return false;
        n = n * 10 + (c - '0');
    }
    out = n;
    return true;
}

// ---- 标准合规：两条「XSD 直接判非法」的写法 ----
//
// 判据取自官方 musicxml.xsd（w3c/musicxml 仓库），取证时用 lxml + 该 XSD
// 逐份校验过 130 份素材。这里不引第三方库，只把本 writer 真会踩到的两条
// 写成字符串扫描——它们对**用户自己的 MIDI** 同样成立，所以随 --verify 出厂：
//
//   1) <octave> 的 minInclusive 是 0、上限是 9（C0~C9）。MIDI 音高 0~11 落在
//      C-1~B-1，<pitch> 里根本表示不了，写出 <octave>-1</octave> 就是非法；
//   2) <lyric> 的内容模型是 <xs:choice>：<extend/> 独占时不能再带 <syllabic>，
//      「有 syllabic 却没 text」两个分支都不占，同样非法。
//
// MuseScore 这两种都容忍，所以只看「我这儿能打开」发现不了；严格按 schema
// 校验的导入器（Finale / Sibelius / 各类转换服务）会拒收整份文件。
//
// v1.216.0：判据自己也得按 schema 的词法来读。<octave> 的类型是
// `<xs:restriction base="xs:integer">`，而 xs:integer 的词法是
// `(\+|-)?[0-9]+` 且 whiteSpace facet 是 collapse —— 所以 `+4`、` 4 `、
// `04`、`-0` 四个都合法（lxml + 官方 XSD 实测通过，见 .probe/v1216）。
// 旧版逐字符判 '0'..'9'，见到 '+' 或空格立刻 bad，把合规文件报成
// 「XSD 会拒收整份文件」——比漏报更容易把人带偏，因为用户改的正是这几处。
static bool xmlSpace(char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

void auditConformance(const std::string& xml, VerifyReport& r) {
    std::vector<VerifyIssue>& issues = r.issues;
    int badOctave = 0;
    std::string sample;
    size_t p = 0;
    while ((p = xml.find("<octave>", p)) != kNpos) {
        const size_t v = p + litLen("<octave>");
        const size_t e = xml.find("</octave>", v);
        if (e == kNpos) break;
        // 先按 whiteSpace=collapse 去掉两端空白，再吃可选符号——两步骤都是
        // xs:integer 词法的一部分，不是「宽容」，是照标准读。
        size_t i = v;
        while (i < e && xmlSpace(xml[i])) ++i;
        size_t j = e;
        while (j > i && xmlSpace(xml[j - 1])) --j;
        bool neg = false, any = false, bad = false;
        if (i < j && (xml[i] == '+' || xml[i] == '-')) { neg = (xml[i] == '-'); ++i; }
        long n = 0;
        for (; i < j; ++i) {
            const char c = xml[i];
            if (c < '0' || c > '9' || n > 1000) { bad = true; break; }
            n = n * 10 + (c - '0');
            any = true;
        }
        if (neg) n = -n;
        ++r.octaveChecked;   // 每遇到一个 <octave> 就是真核过一次
        if (bad || !any || n < 0 || n > 9) {
            ++badOctave;
            if (sample.empty()) sample = xml.substr(v, e - v);
        }
        p = e + litLen("</octave>");
    }
    if (badOctave > 0)
        add(issues, "MusicXML 音高",
            "有 " + num(badOctave) + " 处 <octave> 越出格式允许的 0~9（如 "
            + sample + "）：<pitch> 表示不了 C-1~B-1，严格按 schema 校验的"
            "导入器会拒收整份文件");

    int badLyric = 0;
    p = 0;
    while ((p = xml.find("<lyric", p)) != kNpos) {
        const size_t gt = xml.find('>', p);
        if (gt == kNpos) break;
        const size_t e = xml.find("</lyric>", gt);
        if (e == kNpos) break;
        const bool hasSyllabic = findIn(xml, "<syllabic>", gt, e) != kNpos;
        const bool hasText = findIn(xml, "<text", gt, e) != kNpos;
        ++r.lyricChecked;
        if (hasSyllabic && !hasText) ++badLyric;
        p = e + litLen("</lyric>");
    }
    if (badLyric > 0)
        add(issues, "MusicXML 歌词",
            "有 " + num(badLyric) + " 个 <lyric> 只写了 <syllabic> 没有 <text>："
            "XSD 只允许「extend 独占」或「text 打头」，这个组合不在任何分支里，"
            "严格校验的导入器会拒收整份文件");

    // 3) XSD 不禁止、但语义上不能成立：同一个 <voice> 在同一小节里同时
    //    出现在两行谱上。大谱表按音高把一条轨拆成上下两行、中间用 <backup>
    //    退回小节开头；若两行都写 <voice>1</voice>，按 voice 组织音符的
    //    导入器会把左右手并成一条声部，谱面从左到右全乱。
    int badVoiceStaff = 0;
    std::string voiceSample;
    for (const Part& part : splitParts(xml)) {
        for (const Measure& ms : part.measures) {
            std::vector<std::pair<long, long>> seen;  // voice -> staff
            size_t np = ms.bodyBegin;
            while ((np = xml.find("<note>", np)) != kNpos && np < ms.bodyEnd) {
                const size_t ne = xml.find("</note>", np);
                if (ne == kNpos || ne > ms.bodyEnd) break;
                const long voice = tagLong(xml, "<voice>", "</voice>", np, ne);
                if (voice > 0) {
                    ++r.voiceStaffChecked;   // 真核过一个带声部号的音符
                    const long st0 = tagLong(xml, "<staff>", "</staff>", np, ne);
                    const long st = st0 > 0 ? st0 : 1;
                    bool clash = false;
                    for (const auto& e : seen)
                        if (e.first == voice && e.second != st) { clash = true; break; }
                    if (clash) {
                        ++badVoiceStaff;
                        if (voiceSample.empty())
                            voiceSample = "P" + part.id + " 第" + ms.number
                                        + "小节 voice=" + num(voice);
                    } else {
                        seen.emplace_back(voice, st);
                    }
                }
                np = ne + litLen("</note>");
            }
        }
    }
    if (badVoiceStaff > 0)
        add(issues, "MusicXML 声部",
            "有 " + num(badVoiceStaff) + " 处 <voice> 在同一小节里同时写在两行谱上"
            "（如 " + voiceSample + "）：<backup> 退回后两条时间线共用一个声部号，"
            "按 voice 组织音符的导入器会把左右手并成一条");

    // 4) 同一条 <direction> 的 <voice> 与 <staff> 必须配套：它标的声部号
    //    要在那行谱上真有音符。v1.206 给跨两行谱的声部下行谱另编了 voice 号，
    //    v1.207 之前力度/楔形仍写上行谱的 v+1，于是在 staff 2 上出现一个
    //    「没有任何音符使用」的 voice —— 导入器按 voice 组织时记号落在空
    //    时间线上，实际发声的声部反而看不到力度。
    int badDirVoice = 0;
    std::string dirSample;
    for (const Part& part : splitParts(xml)) {
        for (const Measure& ms : part.measures) {
            // 先收集本小节每个 (voice, staff) 组合上是否有真音符。
            std::vector<std::pair<long, long>> noteVS;
            size_t np = ms.bodyBegin;
            while ((np = xml.find("<note>", np)) != kNpos && np < ms.bodyEnd) {
                const size_t ne = xml.find("</note>", np);
                if (ne == kNpos || ne > ms.bodyEnd) break;
                if (xml.find("<rest", np) == kNpos || xml.find("<rest", np) > ne) {
                    const long voice = tagLong(xml, "<voice>", "</voice>", np, ne);
                    const long st0 = tagLong(xml, "<staff>", "</staff>", np, ne);
                    const long st = st0 > 0 ? st0 : 1;
                    if (voice > 0) noteVS.emplace_back(voice, st);
                }
                np = ne + litLen("</note>");
            }
            // 再看每条带 voice+staff 的方向记号，它的 (voice, staff) 必须出现。
            size_t dp = ms.bodyBegin;
            while ((dp = xml.find("<direction", dp)) != kNpos && dp < ms.bodyEnd) {
                const size_t de = xml.find("</direction>", dp);
                if (de == kNpos || de > ms.bodyEnd) break;
                const long voice = tagLong(xml, "<voice>", "</voice>", dp, de);
                const long st0 = tagLong(xml, "<staff>", "</staff>", dp, de);
                if (voice > 0 && st0 > 0) {
                    ++r.dirVoiceChecked;
                    bool found = false;
                    for (const auto& e : noteVS)
                        if (e.first == voice && e.second == st0) { found = true; break; }
                    if (!found) {
                        ++badDirVoice;
                        if (dirSample.empty())
                            dirSample = "P" + part.id + " 第" + ms.number
                                      + "小节 voice=" + num(voice) + "/staff=" + num(st0);
                    }
                }
                dp = de + litLen("</direction>");
            }
        }
    }
    if (badDirVoice > 0)
        add(issues, "MusicXML 方向记号声部",
            "有 " + num(badDirVoice) + " 处 <direction> 的 <voice>/<staff> 组合"
            "在本小节没有对应的音符（如 " + dirSample + "）：记号落在空时间线上，"
            "导入器按 voice 组织时力度/楔形与发声的声部错开");
}

void auditMeasure(const std::string& xml, const std::string& pid,
                  const Measure& ms, long& div, long& beats, long& beatType,
                  VerifyReport& r) {
    std::vector<VerifyIssue>& issues = r.issues;
    // <attributes> 只在第一小节和「真的有变化」时才写，divisions 与拍号必须
    // 沿用上一小节（MusicXML 的继承语义），不能每小节重置成默认值。
    // <divisions> 同样是 xs:decimal：非零小数截成整数会让整小节的 tick 基准
    // 都不准，所以与 <duration> 一样记进 fractional、这一节不判。
    bool fractional = false;   // 本小节有非零小数时值或 divisions（整 tick 记不下）
    const long d = tagLong(xml, "<divisions>", "</divisions>", ms.bodyBegin,
                           ms.bodyEnd, /*allowFraction=*/true, &fractional);
    if (d > 0) div = d;
    // beats 是 xs:string，复合拍号写成 "3+2"；按加号逐段求和才是它的语义。
    const long b = tagAdditiveLong(xml, "<beats>", "</beats>", ms.bodyBegin, ms.bodyEnd);
    if (b > 0) beats = b;
    const long bt = tagLong(xml, "<beat-type>", "</beat-type>", ms.bodyBegin, ms.bodyEnd);
    if (bt > 0) beatType = bt;

    long long cursor = 0;
    long long lowest = 0;
    bool badDuration = false;  // 有 <duration> 读不出可用的数字
    std::string badSample;
    // 只取 <duration> 的内容、且把换行折成空格——报告是一行话，别被原始 XML 拆断。
    auto durText = [&](size_t from, size_t to) -> std::string {
        const size_t a = findIn(xml, "<duration>", from, to);
        if (a == kNpos) return "?";
        const size_t v = a + litLen("<duration>");
        const size_t b = xml.find("</duration>", v);
        if (b == kNpos || b > to) return "?";
        std::string t = xml.substr(v, std::min<size_t>(b - v, 24));
        for (char& c : t)
            if (c == '\n' || c == '\r' || c == '\t') c = ' ';
        return t;
    };
    size_t i = ms.bodyBegin;
    while (i < ms.bodyEnd) {
        const size_t nNote = findIn(xml, "<note", i, ms.bodyEnd);
        const size_t nBack = findIn(xml, "<backup", i, ms.bodyEnd);
        const size_t nFwd  = findIn(xml, "<forward", i, ms.bodyEnd);
        size_t k = kNpos;
        if (nNote != kNpos) k = nNote;
        if (nBack != kNpos && (k == kNpos || nBack < k)) k = nBack;
        if (nFwd  != kNpos && (k == kNpos || nFwd  < k)) k = nFwd;
        if (k == kNpos) break;

        if (k == nBack) {
            const size_t e = xml.find("</backup>", k);
            const size_t end = (e == kNpos || e > ms.bodyEnd) ? ms.bodyEnd : e;
            long len = 0;
            const int st = tagNumberState(xml, "<duration>", "</duration>", k, end,
                                          /*allowFraction=*/true, &len, &fractional);
            if (st < 0) { badDuration = true; if (badSample.empty()) badSample = durText(k, end); }
            cursor -= (st == 1 ? len : 0);
            if (cursor < lowest) lowest = cursor;
            i = (end == ms.bodyEnd) ? ms.bodyEnd : end + 9;   // strlen("</backup>")
        } else if (k == nFwd) {
            const size_t e = xml.find("</forward>", k);
            const size_t end = (e == kNpos || e > ms.bodyEnd) ? ms.bodyEnd : e;
            long len = 0;
            const int st = tagNumberState(xml, "<duration>", "</duration>", k, end,
                                          /*allowFraction=*/true, &len, &fractional);
            if (st < 0) { badDuration = true; if (badSample.empty()) badSample = durText(k, end); }
            if (st == 1) cursor += len;
            i = (end == ms.bodyEnd) ? ms.bodyEnd : end + 10;  // strlen("</forward>")
        } else {
            const size_t e = xml.find("</note>", k);
            const size_t end = (e == kNpos || e > ms.bodyEnd) ? ms.bodyEnd : e;
            // 和弦成员与前面的音同拍发声，不再推进游标；<grace/> 没有
            // <duration>，按 MusicXML 语义也不占时值。
            const bool chord = findIn(xml, "<chord/>", k, end) != kNpos;
            if (!chord) {
                long len = 0;
                const int st = tagNumberState(xml, "<duration>", "</duration>", k, end,
                                              /*allowFraction=*/true, &len, &fractional);
                if (st < 0) { badDuration = true; if (badSample.empty()) badSample = durText(k, end); }
                if (st == 1) cursor += len;
            }
            i = (end == ms.bodyEnd) ? ms.bodyEnd : end + 7;    // strlen("</note>")
        }
    }

    const std::string where = pid + " 第 " + ms.number + " 小节";
    if (lowest < 0)
        add(issues, where,
            "<backup> 把游标退到了小节线之前（最低 " + num(lowest)
            + " tick）：多退一次会让下一条声部从负时间开始排");

    // 读不出数的 <duration> 不当 0：当 0 会把「这里坏了一个数」说成
    // 「本小节时值合计少了一截」，指错方向比不报更糟。
    if (badDuration) {
        add(issues, where,
            "<duration> 读不出可用的数字（" + badSample + "）：时值要靠它累加，"
            "这里坏了整小节的拍数就无从核对，先修这一处再看后面的结论");
        return;
    }

    // 弱起 / 被 0x58 截短的短小节按设计就短，用 implicit="yes" 声明，
    // 它的时值**不该**等于拍号——这正是 implicit 存在的意义。
    if (ms.implicit) return;
    if (div <= 0 || beats <= 0 || beatType <= 0) return;   // 没见过拍号，无从判定
    // 非零小数时值：<duration> 是 positive-divisions → xs:decimal，"480.5" 合规。
    // 游标是整 tick 的累加器，记不下半个 tick；比下去就是拿截断值当真值——
    // 旧实现把 480.5 读成 480 后照样「守恒」，等于用错数据得出正确结论。
    // 这一节如实记一份「按整 tick 无法核」，既不进 timeChecked 也不报错。
    if (fractional) {
        ++r.fracMeasures;
        return;
    }
    const long long perBeat = 4LL * div;
    if (perBeat % beatType != 0) return;   // 一小节不是整 tick，断言不成立
    const long long want = (long long)beats * (perBeat / beatType);
    ++r.timeChecked;   // 只有走到这里才算真核过一节
    if (cursor != want)
        add(issues, where,
            "时值合计 " + num(cursor) + " tick，拍号 " + num(beats) + "/"
            + num(beatType) + " 要求 " + num(want) + " tick（差 "
            + num(cursor - want) + "）：导入器会按拍号补一串休止把小节撑满");
}

// HTML 谱面：每条谱轨的小节号必须是连续的自然数（首个印出来的号可以是 1
// 或 2——没有弱起时第一小节的号不印，第二个小节起从 2 开始）。
//
// 为什么只查这些：HTML 的音符列不带 tick，时间信息全在 CSS 的视觉排布里，
// 按拍核对得把列宽、减时线、连梁重新反推一遍，那不是「自检」而是第二套
// writer，误报会淹没真问题。小节号则是字符串里现成的结构量，跳号就说明
// writer 少铺或多铺了一小节——谱面从那里开始整条错位，是真正会让用户
// 拿到坏谱的那类问题。此前 HTML 只被查过「有没有 U+FFFD」。
//
// v1.197.0：这里还要如实回报**核到了多少**。单小节曲子按设计不印首节号，
// `.barno` 一个都没有，旧版照样把 htmlChecked 置真、报告印「MusicXML 与
// HTML 的小节号均连续」——核了个空还宣称核过（128 份素材里 48 份踩这条，
// 用户拿一段 4 拍的小样试也是）。同样的道理，一条谱轨连 `.measure` 都没
// 铺出来时必须报问题（文本谱侧 v1.154.0 已补过同款判据，HTML 侧一直没有）。
struct HtmlAudit {
    int tracks = 0;
    int barnos = 0;
    // 真比过的相邻号对数（barnos 里有几个「非首个」就是几对）。单小节曲子
    // 印不出任何号，两小节曲子只有 1 个号可比——「连续」说得出口，靠的是它。
    int barPairs = 0;
    // 逐条谱轨的「每个声部行铺了几个小节」。HTML 把复调拆成多条 `.staff`，
    // 每条各自铺满小节，所以小节数要按声部行核，不能按轨累加。
    std::vector<int> measuresPerStaff;
};

HtmlAudit auditHtmlBars(const std::string& html, std::vector<VerifyIssue>& issues) {
    HtmlAudit out;
    const std::string trackKey = "<div class='track'>";
    const std::string barnoKey = "<span class='barno'>";
    const std::string measureKey = "<span class='measure'>";
    size_t pos = 0;
    long trackNo = 0;
    while (true) {
        const size_t t = html.find(trackKey, pos);
        if (t == kNpos) break;
        const size_t next = html.find(trackKey, t + trackKey.size());
        const size_t end = (next == kNpos) ? html.size() : next;
        ++trackNo;
        ++out.tracks;

        long prev = 0;
        bool first = true;
        size_t q = t;

        // 先按 `.staff` 切开，逐条声部行数小节：复调轨会拆成多条 staff，
        // 累加会把 2 声部 × 4 小节读成 8 小节，误报「铺多了」。
        const std::string staffKey = "<div class='staff'>";
        std::vector<std::pair<size_t, size_t>> staves;
        for (size_t s = t; s < end;) {
            const size_t st = html.find(staffKey, s);
            if (st == kNpos || st >= end) break;
            staves.push_back({st, size_t(0)});
            s = st + staffKey.size();
        }
        // 没有 `.staff` 包裹时（手写的片段、旧版页面）把整条轨当作一条声部行，
        // 免得「一个小节都没铺」这条判据被结构差异悄悄跳过。
        if (staves.empty()) staves.push_back({t, size_t(0)});
        for (size_t i = 0; i < staves.size(); ++i) {
            const size_t from = staves[i].first;
            const size_t to = (i + 1 < staves.size()) ? staves[i + 1].first : end;
            int measuresHere = 0;
            for (size_t s = from;;) {
                const size_t m = html.find(measureKey, s);
                if (m == kNpos || m >= to) break;
                ++measuresHere;
                s = m + measureKey.size();
            }
            if (measuresHere == 0)
                add(issues, "HTML 谱面 第 " + num(trackNo) + " 条谱轨",
                    "有一条声部行一个小节都没铺出来：这条声部的音符无处可写，"
                    "屏幕上是一片空白");
            out.measuresPerStaff.push_back(measuresHere);
        }

        while (true) {
            const size_t b = html.find(barnoKey, q);
            if (b == kNpos || b >= end) break;
            const size_t v = b + barnoKey.size();
            const size_t e = html.find("</span>", v);
            if (e == kNpos || e > end) break;
            long n = 0;
            if (parseDigits(html.substr(v, e - v), n)) {
                ++out.barnos;
                const std::string where = "HTML 谱面 第 " + num(trackNo) + " 条谱轨";
                if (first) {
                    if (n != 1 && n != 2)
                        add(issues, where,
                            "第一个小节号是 " + num(n) + "，应该是 1 或 2"
                            "（没有弱起时第一小节的号不印）");
                } else {
                    ++out.barPairs;
                    if (n != prev + 1)
                        add(issues, where,
                            "小节号从 " + num(prev) + " 跳到 " + num(n)
                            + "：中间的小节没有铺出来，后面的谱面会整体错位");
                }
                prev = n;
                first = false;
            }
            q = e + 7;   // strlen("</span>")
        }
        pos = end;
    }
    return out;
}

}  // namespace

VerifyReport verifyOutputs(const std::string& text, const std::string& html,
                           const std::string& xml) {
    VerifyReport r;

    // ---- 1. 编码：三端都不许出现 U+FFFD ----
    // 出现它就说明某个环节「猜错了字符集还硬转」，用户看到的是一串问号。
    // 这是 tests/check_utf8.py 守的那条口径；放到产品里，用户自己的 MIDI
    // 也能当场查出来。
    struct { const char* label; const std::string* body; } outs[] = {
        {"文本谱", &text}, {"HTML 谱面", &html}, {"MusicXML", &xml}
    };
    for (const auto& o : outs) {
        if (o.body->empty()) continue;   // 本次没生成这一端
        if (o.body->find("\xEF\xBF\xBD") != kNpos)
            add(r.issues, o.label,
                "出现了 U+FFFD 替换字符：转换链路里有一步按错误的字符集硬转，"
                "原文变成了问号");
    }

    // ---- 2. HTML 结构：小节号必须连续 ----
    HtmlAudit htmlAudit;
    if (!html.empty()) {
        htmlAudit = auditHtmlBars(html, r.issues);
        r.htmlTracks = htmlAudit.tracks;
        r.htmlBarnos = htmlAudit.barnos;
        r.htmlBarPairs = htmlAudit.barPairs;
        // 一条谱轨都没有 = 这份 HTML 不是谱面（或 writer 把轨全吞了），
        // 那就没资格说「HTML 的小节号核过了」。
        r.htmlChecked = (htmlAudit.tracks > 0);
    }

    // ---- 3. MusicXML 结构 ----
    if (xml.empty()) return r;
    const std::vector<Part> parts = splitParts(xml);
    if (parts.empty()) {
        add(r.issues, "MusicXML", "没有任何 <part>：导入器会得到一张空谱");
        return r;
    }
    r.parts = (int)parts.size();
    r.measures = (int)parts.front().measures.size();
    auditConformance(xml, r);

    // 2b) HTML 的谱轨只能比全曲少小节（尾休止按设计不补），绝不能多——多铺
    //     出来的空小节会让后续列与正文整体错位（v1.61.0 那类「小节重画」）。
    if (r.htmlChecked && r.measures > 0) {
        for (size_t i = 0; i < htmlAudit.measuresPerStaff.size(); ++i) {
            const int got = htmlAudit.measuresPerStaff[i];
            if (got > r.measures)
                add(r.issues, "HTML 谱面 第 " + num((long long)i + 1) + " 条声部行",
                    "铺了 " + num(got) + " 个小节，全曲只有 " + num(r.measures)
                    + " 小节：多铺出来的小节会让后面的列整体错位");
        }
    }

    // 3a) part-list 与正文必须一一对应。声明了却没有 <part>，导入后少一条
    //     谱表；有 <part> 却没声明，多数据入器直接把它丢掉。
    std::vector<std::string> declared;
    {
        const size_t listEnd = xml.find("</part-list>");
        size_t p = 0;
        for (;;) {
            const size_t a = xml.find("<score-part id=\"", p);
            if (a == kNpos || (listEnd != kNpos && a > listEnd)) break;
            const size_t vb = a + 16;   // strlen("<score-part id=\"")
            const size_t ve = xml.find('"', vb);
            if (ve == kNpos) break;
            declared.push_back(xml.substr(vb, ve - vb));
            p = ve + 1;
        }
    }
    for (const auto& p : parts) {
        if (std::find(declared.begin(), declared.end(), p.id) == declared.end())
            add(r.issues, p.id,
                "<part> 没有在 part-list 里声明：多数导入器会直接忽略这条谱表");
    }
    for (const auto& id : declared) {
        const bool present = std::any_of(
            parts.begin(), parts.end(),
            [&](const Part& p) { return p.id == id; });
        if (!present)
            add(r.issues, "part-list",
                "声明了 " + id + "，正文却没有对应的 <part>：导入后少一条谱表");
    }

    // 3b) 各 part 的小节数与小节号序列必须完全相同——score-partwise 是矩形谱，
    //     小节靠「在自己 part 里的第几个」对齐，长短不一就整条谱表错位。
    const Part& base = parts.front();
    for (size_t i = 1; i < parts.size(); ++i) {
        const Part& p = parts[i];
        if (p.measures.size() != base.measures.size()) {
            add(r.issues, p.id,
                "小节数与 " + base.id + " 不同（" + num((long long)p.measures.size())
                + " 节 vs " + num((long long)base.measures.size())
                + " 节）：矩形谱要求各 part 等长，否则这条谱表末尾会与其它声部错位");
            continue;
        }
        for (size_t k = 0; k < p.measures.size(); ++k) {
            // 只有真比过这一对号，结论句才有资格说「逐节号对齐」。零小节
            // 的谱表一对都不比，这个数就是 0——不然一句固定文案会把没核
            // 说成核过（#17、#24）。
            ++r.xmlPartAlign;
            if (p.measures[k].number != base.measures[k].number) {
                add(r.issues, p.id,
                    "第 " + num((long long)k + 1) + " 个位置的小节号是 "
                    + p.measures[k].number + "，" + base.id + " 却是 "
                    + base.measures[k].number + "：同一位置的小节号必须一致");
                break;
            }
        }
    }

    // 3c) 逐个 part 查：小节号连续、尾节是整小节休止、每小节时值守恒。
    for (const auto& p : parts) {
        // 首小节号从来没被核过（v1.215.0）：下面的循环从 k=1 起，只比**相邻
        // 两个号**，第一个号不在任何比较对里。于是 `<measure number="7">`
        // 打头的输出照样「自检通过」，报告还印着「小节号连续」——133 份素材
        // 里 49 份的每个谱表只有 1 节，这一句话一对都没比过。
        //
        // 首节号只有两种合法写法：`number="1"`（没有弱起），或
        // `number="0" implicit="yes"`（弱起/被截短的首节）。第二种的
        // implicit 标志不是装饰——缺了它，导入器会把这一节当成正式的第 0
        // 小节印出来，谱面凭空多一行号。133 份素材的 174 个 part 实测只有
        // 这两种写法（19 个 "0"+implicit、155 个 "1"），加了这条判据零误报。
        if (!p.measures.empty()) {
            const Measure& head = p.measures.front();
            ++r.xmlFirstBars;
            if (head.number != "0" && head.number != "1") {
                add(r.issues, p.id + " 第 1 个 <measure>",
                    "首小节号是 \"" + head.number
                    + "\"，只能是 1（无弱起）或 0（弱起）");
            } else if (head.number == "0" && !head.implicit) {
                add(r.issues, p.id + " 第 1 个 <measure>",
                    "小节号是 0 却没写 implicit=\"yes\"：导入器会把它当成"
                    "正式的第 0 小节印出来，谱面凭空多一小节");
            }
        }
        for (size_t k = 1; k < p.measures.size(); ++k) {
            const std::string& prev = p.measures[k - 1].number;
            const std::string& cur = p.measures[k].number;
            // 自己数而不是 std::stol：数字离谱时 stol 会抛 out_of_range，
            // 自检工具不该因为一份坏文件把自己弄崩。
            long a = 0, b = 0;
            if (!parseDigits(prev, a) || !parseDigits(cur, b)) {
                // number 的类型是 xs:string，"R2" 合规；读不出就是没核到，
                // 不是「这里只有一节」。分开记账，结论句照实说。
                ++r.xmlBarUnreadable;
                continue;
            }
            // 只有两个号都拿到手才算「比过一对」——数不出来就没结论，
            // 不该记进对数里（记了就是把「没看懂」说成「核过了」）。
            ++r.xmlBarPairs;
            if (b != a + 1)
                add(r.issues, p.id,
                    "小节号跳变 " + prev + " -> " + cur
                    + "：中间的小节没有占位，导入器会把它当成同一节的延续");
        }

        // 「无实音」的小节一律必须是整小节休止（<rest measure="yes"/>）。
        // 写成普通休止时导入器会按拍号去凑，谱面凭空多出一串休止符。
        //
        // v1.210.0：判据从「只看尾部连续几节」扩到**整条谱表**。旧写法先数
        // 尾部有几节没实音，再核那几节——末节本身有实音时 tail==0，一节都
        // 没核，结论句却照样印「尾节均为整小节休止」（130 份素材的 168 个
        // part 里 159 个是这种情况，用户拿任意一首正常的歌都是）。中间的
        // 空小节（长前奏、间奏、声部后来才进）与尾节是同一个导入问题，
        // 也一并核进来。
        for (const auto& ms : p.measures) {
            if (hasTone(xml, ms)) continue;
            ++r.emptyMeasures;
            if (!isWholeRest(xml, ms))
                add(r.issues, p.id + " 第 " + ms.number + " 小节",
                    "这一小节没有实音，却不是整小节休止（缺 "
                    "<rest measure=\"yes\"/>）：导入器会按拍号补休止符，"
                    "谱面比简谱多出几拍");
        }

        long div = 0, beats = 0, beatType = 0;
        for (const auto& ms : p.measures) {
            if (ms.implicit) ++r.implicitMeasures;
            auditMeasure(xml, p.id, ms, div, beats, beatType, r);
        }
        // 跨谱表判据只在真的排了两行谱的 part 上有内容可说。
        if (findIn(xml, "<staves>2</staves>", p.bodyBegin, p.bodyEnd) != kNpos)
            ++r.twoStaffParts;
    }

    return r;
}

std::string formatVerifyReport(const VerifyReport& r, const std::string& label) {
    const std::string pfx = label.empty() ? std::string() : (label + ": ");
    // 空串按接口约定表示「本次没生成这一端，跳过检查」——跳过不是通过。
    // 三端全空时旧版仍印「输出自检通过：0 个 part × 0 小节，单条谱表…
    // 全谱无空小节」，把没核说成核过（#30 / #35）。这里按有没有可核的
    // 输出说话；ok() 的语义不变（只说「已核的那些没有问题」）。
    const bool xmlSeen = r.parts > 0;
    const bool htmlSeen = r.htmlChecked;
    if (r.ok() && !xmlSeen && !htmlSeen)
        return pfx + "本次没有可核的 MusicXML / HTML 输出，未做自检（不是自检通过）";
    if (r.ok()) {
        std::string out = xmlSeen
            ? pfx + "输出自检通过：" + num(r.parts) + " 个 part × "
              + num(r.measures) + " 小节"
            : pfx + "输出自检通过（本次未生成 MusicXML，未核其结构）";
        if (xmlSeen && r.implicitMeasures > 0)
            out += "（含 " + num(r.implicitMeasures) + " 个弱起/截短小节）";
        // 每一个分句都只说「这次真核到了什么」。v1.210.0 之前这一行是固定
        // 文案：168 个 part 里 159 个的末节全是实音，尾节判据一节都没核，
        // 照样印「尾节均为整小节休止」；单 part 文件印「各 part 等长」、
        // 无词文件印「<lyric> 写法合法」、无方向记号的文件印「声部号有对应
        // 音符」，都是同一类「把没核说成核过」。
        out += !xmlSeen ? "，未核谱表对齐"
             : r.parts > 1
             ? (r.xmlPartAlign > 0
                    ? "，" + num(r.parts) + " 条谱表逐节号对齐（核过 "
                      + num(r.xmlPartAlign) + " 处同位置号）"
                    : "，" + num(r.parts)
                      + " 条谱表，但没有可比对的同位置小节号")
             : "，单条谱表（不涉及多谱表对齐）";
        out += "、";
        if (r.timeChecked > 0)
            out += num(r.timeChecked) + " 小节时值守恒";
        else
            out += !xmlSeen ? "未生成 MusicXML，未核时值守恒"
                            : "没有可核时值的小节，本次未核时值守恒";
        // 小数时值不是缺陷（positive-divisions 允许），但也不是「核过」：
        // 整 tick 的游标记不下半个 tick，这一节只能不判。说了核过多少，
        // 还得说有多少没核，否则 N 会被读成「全部」。
        if (r.fracMeasures > 0)
            out += "（另有 " + num(r.fracMeasures)
                 + " 小节含非零小数时值，按整 tick 无法核）";
        out += "、";
        // 已核与未核必须分开说：单小节曲子不印首节号，HTML 里一个小节号都
        // 没有，此时只能说「没有可比对的号」，不能说「小节号连续」。
        //
        // v1.215.0：这条口径此前只落在 HTML 侧（v1.197.0），MusicXML 侧压根
        // 没有「有没有比较对」的概念——133 份素材里 49 份的每个谱表只有 1 节
        // （parts × (小节-1) == 0），一对都没比过，报告照样印「小节号连续」。
        // 现在两侧各自按**真比过几对**说话：有对才说「连续」，没有就明说
        // 「没有相邻两节」，并把首节号这一项核过的实情报出来。
        //
        // 两侧的对数天然不等：MusicXML 从第 1 节起就有号，HTML 按设计不印
        // 首个号，所以同样 N 节时 HTML 少一对。把两个数都印出来，读者才不
        // 会以为「HTML 也核了同样多」。
        {
            std::vector<std::string> clauses;
            if (r.parts > 0) {
                // 固定文案「每个谱表只有 1 节、首节号已核」两处都可能是假的：
                // 零小节的谱表一个号都没有；两节而第二节号是 xs:string（如
                // "R2"）时读不出，也没核成一对。这里一律按实测量说话。
                if (r.measures == 0)
                    clauses.push_back(
                        "MusicXML 没有任何小节，首节号与相邻节号本次均未核");
                else if (r.xmlFirstBars == 0)
                    clauses.push_back("MusicXML 有 " + num(r.measures)
                                      + " 小节，但一个首节号都没核到");
                else if (r.xmlBarPairs > 0) {
                    clauses.push_back("MusicXML " + num(r.xmlBarPairs)
                                      + " 对小节号连续（" + num(r.xmlFirstBars)
                                      + " 个 part 首节号已核）");
                    if (r.xmlBarUnreadable > 0)
                        clauses.back() += "，另有 " + num(r.xmlBarUnreadable)
                                          + " 对相邻节号读不出、本次未核";
                } else if (r.xmlBarUnreadable > 0)
                    clauses.push_back("MusicXML " + num(r.xmlFirstBars)
                                      + " 个 part 首节号已核，另有 "
                                      + num(r.xmlBarUnreadable)
                                      + " 对相邻节号读不出、本次未核");
                else
                    clauses.push_back("MusicXML " + num(r.xmlFirstBars)
                                      + " 个 part 首节号已核，没有相邻两节可比");
            }
            if (r.htmlChecked) {
                if (r.htmlBarPairs > 0)
                    clauses.push_back("HTML " + num(r.htmlBarPairs) +
                                      " 对小节号连续");
                else if (r.htmlBarnos > 0)
                    clauses.push_back(
                        "HTML 谱面只有首节号（已核是 1 或 2）、"
                        "没有相邻对可比");
                else
                    clauses.push_back(
                        "HTML 谱面 " + num(r.htmlTracks) +
                        " 条谱轨均为单小节、首节号按设计不印、没有可比对的号"
                        "（已核每条谱轨都铺出了小节）");
            }
            if (clauses.empty())
                clauses.push_back(!xmlSeen ? "未生成 MusicXML，未核节号"
                                           : "没有可比对的号");
            for (size_t i = 0; i < clauses.size(); ++i) {
                if (i) out += "；";
                out += clauses[i];
            }
        }
        // 空小节：核了就报核过几节，全谱无空小节时也得说清「这是没有」而
        // 不是「都合格」。
        if (r.emptyMeasures > 0)
            out += "、无实音小节 " + num(r.emptyMeasures) + " 个均为整小节休止";
        else if (!xmlSeen)
            out += "、未生成 MusicXML，未核空小节";
        else if (r.measures == 0)
            out += "、没有小节，本次未核空小节";
        else
            out += "、全谱无空小节（每节都有实音）";
        // 这条是 v1.204 新收进来的：<octave> 的取值区间与 <lyric> 的内容模型
        // 都由 XSD 定死，越界就是「整份文件非法」，不是排版好不好看的问题。
        //
        // v1.216.0：「在 0~9 内」原本是固定文案，一个 <octave> 都没核过也照印
        // （全休止谱一个 <pitch> 都没有）。现在按真核过的个数说话。
        out += "，";
        out += r.octaveChecked > 0
             ? "<octave> " + num(r.octaveChecked) + " 处在 0~9 内"
             : !xmlSeen ? "未生成 MusicXML，未核音高范围"
                        : "谱中没有 <octave>（未见音高），本次未核音高范围";
        out += "、";
        out += r.lyricChecked > 0
             ? "<lyric> 写法合法（" + num(r.lyricChecked) + " 处）"
             : !xmlSeen ? "未生成 MusicXML，未核歌词"
                        : "谱中无歌词";
        out += "、";
        // v1.216.0：这里原来只看 twoStaffParts（声明了 <staves>2</staves> 的
        // part 数），那是**前提**不是核过的量——一条声明了两行谱却全是休止的
        // 谱表，一个带 <voice> 的音符都没有，判据一处都没走过，报告照样说
        // 「同一 <voice> 不跨两行谱」。与 v1.210.0 修「尾节均为整小节休止」
        // 是同一个形状。
        if (r.voiceStaffChecked > 0) {
            out += "同一 <voice> 不跨两行谱（核过 "
                 + num(r.voiceStaffChecked) + " 个带声部号的音符";
            if (r.twoStaffParts > 0)
                out += "、" + num(r.twoStaffParts) + " 条两行谱表";
            out += "）";
        } else if (r.twoStaffParts > 0) {
            out += "有 " + num(r.twoStaffParts) + " 条两行谱表，但没有带 <voice> 的音符，"
                   "跨谱表判据本次未核";
        } else if (!xmlSeen) {
            out += "未生成 MusicXML，未核跨谱表声部";
        } else {
            out += "单行谱表（无跨谱表声部）";
        }
        out += "、";
        out += r.dirVoiceChecked > 0
             ? "方向记号的声部号有对应音符（" + num(r.dirVoiceChecked) + " 处）"
             : !xmlSeen ? "未生成 MusicXML，未核方向记号"
                        : "无带声部号的方向记号";
        return out;
    }
    std::string out = pfx + "输出自检发现 " + num((long long)r.issues.size())
                    + " 处问题：";
    for (const auto& it : r.issues)
        out += "\n  [FAIL] "
             + (it.where.empty() ? std::string() : (it.where + "：")) + it.what;
    return out;
}

}  // namespace m2j
