// staff_svg.cpp - 从 MusicXML 生成自包含 SVG 五线谱（v1.299.0）
//
// 借鉴 E:/WorkBuddy_out/MidiSheetMusicC 的白键定位 / 调号 / 连梁思路，但
// 不搬它那套 GDI+ 画 JPEG 的代码：那是 Windows 专用、7k 行、且要重新判一遍
// 音名和节奏。这里只认 renderMusicXml() 已经写好的 MusicXML，SVG 走浏览器
// 原生渲染，CLI / WASM / 网页三端天然共用同一份结果。
#include "midi2jianpu/staff_svg.hpp"
#include "midi2jianpu/notation.hpp"   // displayName（v1.322.0，#134）

#include <algorithm>
#include <cctype>
#include <climits>
#include <cmath>
#include <cstdlib>
#include <map>
#include <sstream>
#include <string>
#include <vector>

namespace m2j {
namespace {

// ---------------- 极简 XML 读取（只认本项目自己生成的 MusicXML 子集） ----------------

struct Node {
    std::string name;
    std::map<std::string, std::string> attrs;
    std::string text;
    std::vector<Node> kids;
};

std::string decodeEntities(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size();) {
        if (s[i] != '&') { out += s[i++]; continue; }
        if (s.compare(i, 5, "&amp;") == 0) { out += '&'; i += 5; continue; }
        if (s.compare(i, 4, "&lt;") == 0)  { out += '<'; i += 4; continue; }
        if (s.compare(i, 4, "&gt;") == 0)  { out += '>'; i += 4; continue; }
        if (s.compare(i, 6, "&quot;") == 0) { out += '"'; i += 6; continue; }
        if (s.compare(i, 6, "&apos;") == 0) { out += '\''; i += 6; continue; }
        if (s.compare(i, 2, "&#") == 0) {
            size_t j = i + 2;
            if (j < s.size() && (s[j] == 'x' || s[j] == 'X')) ++j;
            const size_t b = j;
            while (j < s.size() && std::isxdigit((unsigned char)s[j])) ++j;
            if (j > b && j < s.size() && s[j] == ';') {
                const std::string num = s.substr(b, j - b);
                const int cp = (s[b - 1] == 'x' || s[b - 1] == 'X')
                             ? std::strtol(num.c_str(), nullptr, 16)
                             : std::strtol(num.c_str(), nullptr, 10);
                // 只处理 ASCII 实体；中文原本就是 UTF-8 字节，不需要转换。
                if (cp > 0 && cp < 128) out += (char)cp;
                i = j + 1;
                continue;
            }
        }
        out += s[i++];
    }
    return out;
}

// SVG 文本统一口径（v1.316.0）：控制字符在 <text> 里会拆行 / 变成不可见
// 噪声；与谱名 v1.315.0 一样折成空格，再走 XML 转义。MusicXML 与 HTML
// 走 notation::dropControlChars()（丢掉），SVG 这一端只负责自己的载体。
std::string foldControlChars(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (unsigned char c : s)
        out += (c < 0x20 || c == 0x7f) ? ' ' : (char)c;
    return out;
}

std::string xmlEscape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (char c : s) {
        switch (c) {
            case '&': out += "&amp;"; break;
            case '<': out += "&lt;"; break;
            case '>': out += "&gt;"; break;
            case '"': out += "&quot;"; break;
            default: out += c;
        }
    }
    return out;
}

std::string svgText(const std::string& s) {
    return xmlEscape(foldControlChars(s));
}

// 属性值（data-* 等）统一口径：与 <text> 文本一样先折控制字符再 XML 转义
// （v1.319.0）。此前 data-wedge 直接输出楔形 type 原文，MusicXML 里 type
// 带 < & " 时产出的 SVG 连严格解析都过不去；属性值也是"载体"，同一把尺子。
// 折完再走 XML 的「属性值归一」：制表/换行/回车在属性里会被解析器一律
// 折成空格（XML 1.0 3.3.3），不显式折掉的话输出的字节和别的解析器读到的
// 值对不上（data-wedge="a&#9;b" 别的库读出来是 a b）。三者直接写空格，
// 其余 <0x20 / 0x7f 没有对应字符、按 foldControlChars 口径也折空格。
std::string svgAttr(const std::string& s) {
    std::string f;
    f.reserve(s.size());
    for (unsigned char c : s)
        f += (c < 0x20 || c == 0x7f) ? ' ' : (char)c;
    return xmlEscape(f);
}

class XmlReader {
public:
    explicit XmlReader(const std::string& text) : s_(text) {}

    bool readRoot(Node& root) {
        for (;;) {
            skipSpace();
            if (i_ >= s_.size()) return false;
            if (s_.compare(i_, 2, "<?") == 0) { skipUntil("?>"); continue; }
            if (s_.compare(i_, 4, "<!--") == 0) { skipUntil("-->"); continue; }
            return readNode(root);
        }
    }

private:
    const std::string& s_;
    size_t i_ = 0;

    void skipSpace() {
        while (i_ < s_.size() && std::isspace((unsigned char)s_[i_])) ++i_;
    }
    void skipUntil(const char* end) {
        const size_t p = s_.find(end, i_);
        i_ = (p == std::string::npos) ? s_.size() : p + std::string(end).size();
    }
    std::string readName() {
        const size_t b = i_;
        while (i_ < s_.size()) {
            const unsigned char c = (unsigned char)s_[i_];
            // '=' 也必须停：否则 id="P1" 会被整段当成属性名读掉。
            if (std::isspace(c) || c == '>' || c == '/' || c == '=') break;
            ++i_;
        }
        return s_.substr(b, i_ - b);
    }

    bool readNode(Node& n) {
        if (i_ >= s_.size() || s_[i_] != '<') return false;
        ++i_;
        n.name = readName();
        if (n.name.empty()) return false;
        for (;;) {
            skipSpace();
            if (i_ >= s_.size()) return false;
            if (s_[i_] == '>') { ++i_; break; }
            if (s_[i_] == '/') {
                if (i_ + 1 >= s_.size() || s_[i_ + 1] != '>') return false;
                i_ += 2;
                return true;  // 自闭合
            }
            const std::string key = readName();
            if (key.empty()) return false;
            skipSpace();
            if (i_ >= s_.size() || s_[i_] != '=') return false;
            ++i_;
            skipSpace();
            if (i_ >= s_.size() || (s_[i_] != '"' && s_[i_] != '\'')) return false;
            const char q = s_[i_++];
            const size_t vb = i_;
            while (i_ < s_.size() && s_[i_] != q) ++i_;
            if (i_ >= s_.size()) return false;
            n.attrs[key] = decodeEntities(s_.substr(vb, i_ - vb));
            ++i_;
        }
        for (;;) {
            if (i_ >= s_.size()) return false;
            if (s_[i_] == '<') {
                if (s_.compare(i_, 2, "</") == 0) {
                    i_ += 2;  // 跳过 "</"，readName() 遇到 '/' 会停
                    const std::string close = readName();
                    skipSpace();
                    if (i_ >= s_.size() || s_[i_] != '>' || close != n.name) return false;
                    ++i_;
                    return true;
                }
                if (s_.compare(i_, 4, "<!--") == 0) { skipUntil("-->"); continue; }
                n.kids.emplace_back();
                if (!readNode(n.kids.back())) return false;
                continue;
            }
            const size_t tb = i_;
            while (i_ < s_.size() && s_[i_] != '<') ++i_;
            n.text += decodeEntities(s_.substr(tb, i_ - tb));
        }
    }
};

const Node* first(const Node& n, const char* name) {
    for (const auto& k : n.kids) if (k.name == name) return &k;
    return nullptr;
}
std::vector<const Node*> all(const Node& n, const char* name) {
    std::vector<const Node*> out;
    for (const auto& k : n.kids) if (k.name == name) out.push_back(&k);
    return out;
}
std::string text(const Node* n) {
    return n ? n->text : std::string();
}
std::string attr(const Node& n, const char* key) {
    auto it = n.attrs.find(key);
    return it == n.attrs.end() ? std::string() : it->second;
}
int attrInt(const Node& n, const char* key, int fallback = 0) {
    const std::string v = attr(n, key);
    if (v.empty()) return fallback;
    char* end = nullptr;
    const long x = std::strtol(v.c_str(), &end, 10);
    return end && *end == '\0' ? (int)x : fallback;
}

// ---------------- 五线谱模型 ----------------

struct SvgBeam {
    int number = 1;
    std::string state;
};
// 连音线（#122）：一条 slur 用 number 区分（嵌套时 1/2），placement 记
// above/below。旧版只压成 slurStart/slurStop 两个 bool 再按 voice 单键存，
// 同声部多条嵌套会互相覆盖、换行就清空。
struct SvgSlur {
    std::string type;       // start / stop
    int number = 1;
    std::string placement;  // above / below / ""（未写则按符干与歌词推）
};
// 歌词（v1.313.0）：一个音可挂多条 <lyric>（多段歌词按 number 分行）。
// 旧版 SvgNote 只存一条 string：同音多条 <lyric> 后一条覆盖前一条，前一段
// 整段丢失；且只有 text / extend 两个字段，分不出第几段。
struct SvgLyric {
    std::string text;   // <text>；为空且带 <extend/> 的是延音补位（画「—」）
    bool extend = false;
    int number = 1;     // <lyric number="N">
    int row = 0;        // 本小节里该段歌词的行号（按 number 首次出现顺序）
};
struct SvgNote {
    bool rest = false, chord = false, grace = false;
    std::string step;
    int alter = 0, octave = 4;
    long duration = 0;
    std::string type = "quarter";
    bool dot = false;
    int voice = 1, staff = 1;
    std::vector<SvgSlur> ties;
    std::vector<SvgSlur> slurs;
    std::vector<std::string> articulations;
    std::vector<SvgBeam> beams;
    std::vector<SvgLyric> lyrics;
};
// 小节注记（v1.313.0）：和弦名与方向记号统一成带拍位的注记。旧版
// harmonies 只存文字、<direction> 读了 <offset> 就丢，所有注记按「本节
// 第几个」排固定格位（方向 x+62+(i%4)*34、和弦 x+62+hi*40），与音符拍位
// 无关：小节中途的和弦/变速记号被画到小节头、offset 完全失效、四个以上
// 注记叠在谱表顶端。现在 tick = 小节游标（非和弦非倚音音符时值累计，
// 遇 <backup>/<forward> 倒退/前进）+ <offset>，供按拍位落 x 与分行避让。
enum class AnnKind { Harmony, Words, Tempo, Dynamics, Wedge };
const char* annKindName(AnnKind k) {
    switch (k) {
        case AnnKind::Harmony: return "harmony";
        case AnnKind::Words: return "words";
        case AnnKind::Tempo: return "tempo";
        case AnnKind::Dynamics: return "dynamics";
        case AnnKind::Wedge: return "wedge";
    }
    return "words";
}
struct SvgAnn {
    AnnKind kind = AnnKind::Words;
    long tick = 0;          // 小节内 tick（已计入 <offset>，下限 0）
    long offset = 0;        // 原始 <offset>（divisions）
    int order = 0;          // 小节内文档顺序（同 tick 时保持 XML 顺序）
    int staff = 1;          // <direction>/<harmony> 的 <staff>（缺省 1）
    std::string wedgeType;  // crescendo / diminuendo / stop
    int wedgeNumber = 1;
    std::string text;       // 显示文字（wedge 为空）
};
struct SvgMeasure {
    int number = 0;
    int divisions = 480, fifths = 0, beats = 4, beatType = 4, staves = 1;
    std::string clef1 = "G", clef2 = "F";
    int clef1Line = 2, clef2Line = 4;
    std::vector<SvgNote> notes;
    std::vector<SvgAnn> anns;
};
struct SvgPart {
    std::string id, name;
    std::vector<SvgMeasure> measures;
};

std::string harmonyText(const Node& h) {
    std::string out;
    const Node* root = first(h, "root");
    if (root) {
        const Node* st = first(*root, "root-step");
        if (st) out += text(st);
        const Node* al = first(*root, "root-alter");
        if (al && text(al) == "1") out += "#";
        else if (al && text(al) == "-1") out += "b";
    }
    const Node* kind = first(h, "kind");
    if (kind) {
        const std::string t = attr(*kind, "text");
        if (!t.empty()) out += t;
        else out += " " + text(kind);
    }
    const Node* bass = first(h, "bass");
    if (bass) {
        const Node* bs = first(*bass, "bass-step");
        if (bs) out += "/" + text(bs);
        const Node* ba = first(*bass, "bass-alter");
        if (ba && text(ba) == "1") out += "#";
        else if (ba && text(ba) == "-1") out += "b";
    }
    return out;
}

bool buildScore(const Node& root, std::vector<SvgPart>& parts) {
    if (root.name != "score-partwise") return false;
    std::map<std::string, std::string> names;
    const Node* pl = first(root, "part-list");
    if (pl) {
        for (const Node* sp : all(*pl, "score-part"))
            names[attr(*sp, "id")] = text(first(*sp, "part-name"));
    }
    bool anyMeasure = false;
    for (const Node* pn : all(root, "part")) {
        SvgPart p;
        p.id = attr(*pn, "id");
        auto nit = names.find(p.id);
        if (nit != names.end()) p.name = nit->second;
        int divisions = 480, fifths = 0, beats = 4, beatType = 4, staves = 1;
        std::string clef1 = "G", clef2 = "F";
        int clef1Line = 2, clef2Line = 4;
        for (const Node* mn : all(*pn, "measure")) {
            SvgMeasure m;
            m.number = attrInt(*mn, "number", (int)p.measures.size() + 1);
            m.divisions = divisions; m.fifths = fifths; m.beats = beats;
            m.beatType = beatType; m.staves = staves;
            m.clef1 = clef1; m.clef2 = clef2;
            m.clef1Line = clef1Line; m.clef2Line = clef2Line;
            if (const Node* at = first(*mn, "attributes")) {
                if (const Node* d = first(*at, "divisions")) {
                    const int v = std::atoi(text(d).c_str());
                    if (v > 0) m.divisions = divisions = v;
                }
                if (const Node* k = first(*at, "key")) {
                    if (const Node* f = first(*k, "fifths")) {
                        m.fifths = fifths = std::atoi(text(f).c_str());
                    }
                }
                if (const Node* tm = first(*at, "time")) {
                    if (const Node* b = first(*tm, "beats")) m.beats = beats = std::atoi(text(b).c_str());
                    if (const Node* b = first(*tm, "beat-type")) m.beatType = beatType = std::atoi(text(b).c_str());
                }
                if (const Node* st = first(*at, "staves")) {
                    const int v = std::atoi(text(st).c_str());
                    if (v > 0) m.staves = staves = v;
                }
                for (const Node* cf : all(*at, "clef")) {
                    const Node* sg = first(*cf, "sign");
                    const Node* ln = first(*cf, "line");
                    if (!sg) continue;
                    if (attr(*cf, "number") == "2") {
                        m.clef2 = clef2 = text(sg);
                        if (ln) m.clef2Line = clef2Line = std::atoi(text(ln).c_str());
                    } else {
                        m.clef1 = clef1 = text(sg);
                        if (ln) m.clef1Line = clef1Line = std::atoi(text(ln).c_str());
                    }
                }
            }
            // 小节游标（v1.313.0）：MusicXML 子元素顺序即时间顺序——<note>
            // （非和弦、非倚音）走过自己的 duration，<backup>/<forward> 倒退
            // / 前进，注记的 tick 取它出现时的游标 + <offset>。
            long cursor = 0;
            // (staff, lyric number) -> 本小节本谱表的行号（#135，v1.323.0：
            // 大谱表两行各自从 row 0 起，不互相顶行）。
            std::map<std::pair<int, int>, int> verseRow;
            for (const Node& k : mn->kids) {
                if (k.name == "backup" || k.name == "forward") {
                    const Node* du = first(k, "duration");
                    long v = du ? std::strtol(text(du).c_str(), nullptr, 10) : 0;
                    if (v < 0) v = 0;
                    if (k.name == "backup") cursor = (cursor > v) ? cursor - v : 0;
                    else cursor += v;
                    continue;
                }
                if (k.name == "direction") {
                    const Node* off = first(k, "offset");
                    const long offset = off ? std::strtol(text(off).c_str(), nullptr, 10) : 0;
                    int staff = 1;
                    if (const Node* st = first(k, "staff")) {
                        const int v = std::atoi(text(st).c_str());
                        if (v > 0) staff = v;
                    }
                    const long tick = std::max(0L, cursor + offset);
                    for (const Node* dt : all(k, "direction-type")) {
                        for (const Node& el : dt->kids) {
                            if (el.name.empty()) continue;
                            SvgAnn a;
                            a.tick = tick; a.offset = offset; a.staff = staff;
                            if (el.name == "words") {
                                a.kind = AnnKind::Words; a.text = el.text;
                            } else if (el.name == "metronome") {
                                a.kind = AnnKind::Tempo;
                                a.text = "♩=" + text(first(el, "per-minute"));
                            } else if (el.name == "dynamics") {
                                bool found = false;
                                for (const auto& dy : el.kids) {
                                    if (dy.name.empty()) continue;
                                    a.kind = AnnKind::Dynamics; a.text = dy.name;
                                    found = true; break;
                                }
                                if (!found) continue;
                            } else if (el.name == "wedge") {
                                a.kind = AnnKind::Wedge;
                                a.wedgeType = attr(el, "type");
                                if (a.wedgeType.empty()) continue;
                                a.wedgeNumber = attrInt(el, "number", 1);
                            } else {
                                continue;
                            }
                            a.order = (int)m.anns.size();
                            m.anns.push_back(a);
                        }
                    }
                    continue;
                }
                if (k.name == "harmony") {
                    const Node* off = first(k, "offset");
                    const long offset = off ? std::strtol(text(off).c_str(), nullptr, 10) : 0;
                    int staff = 1;
                    if (const Node* st = first(k, "staff")) {
                        const int v = std::atoi(text(st).c_str());
                        if (v > 0) staff = v;
                    }
                    SvgAnn a;
                    a.kind = AnnKind::Harmony;
                    a.tick = std::max(0L, cursor + offset);
                    a.offset = offset; a.staff = staff;
                    a.text = harmonyText(k);
                    a.order = (int)m.anns.size();
                    m.anns.push_back(a);
                    continue;
                }
                if (k.name != "note") continue;
                const Node* nn = &k;
                SvgNote n;
                n.rest = first(*nn, "rest") != nullptr;
                n.chord = first(*nn, "chord") != nullptr;
                n.grace = first(*nn, "grace") != nullptr;
                if (const Node* pi = first(*nn, "pitch")) {
                    n.step = text(first(*pi, "step"));
                    n.alter = std::atoi(text(first(*pi, "alter")).c_str());
                    n.octave = std::atoi(text(first(*pi, "octave")).c_str());
                }
                if (const Node* du = first(*nn, "duration"))
                    n.duration = std::strtol(text(du).c_str(), nullptr, 10);
                if (const Node* v = first(*nn, "voice")) n.voice = std::atoi(text(v).c_str());
                if (const Node* t = first(*nn, "type")) n.type = text(t);
                n.dot = first(*nn, "dot") != nullptr;
                // MusicXML 的 <staff> 是 <note> 的子元素（<staff>2</staff>），
                // 不是属性。此前误用 attrInt 读属性，恒取缺省 1，导致大谱表
                // 下行谱的音符被当成上行谱：音高按高音谱表映射、落位贴到
                // 上行谱，低音越低的音偏得越远。改读子元素，单谱表素材不含
                // 该元素时仍取 1，输出逐字节不变（#114）。
                if (const Node* st = first(*nn, "staff")) {
                    const int v = std::atoi(text(st).c_str());
                    if (v > 0) n.staff = v;
                }
                // 延音线（#123）：<tie> 是发声层面的连延，<tied> 是记谱层面
                // 的弧线（可带 number/placement）。本文产物两者成对写出，优先
                // 取 <tied>（信息更全），没有 notations 才退回 <tie>。
                if (const Node* no = first(*nn, "notations")) {
                    for (const Node* td : all(*no, "tied")) {
                        SvgSlur ev;
                        ev.type = attr(*td, "type");
                        ev.number = attrInt(*td, "number", 1);
                        ev.placement = attr(*td, "placement");
                        if (!ev.type.empty()) n.ties.push_back(ev);
                    }
                }
                if (n.ties.empty()) {
                    for (const Node* ti : all(*nn, "tie")) {
                        SvgSlur ev;
                        ev.type = attr(*ti, "type");
                        ev.number = attrInt(*ti, "number", 1);
                        ev.placement = attr(*ti, "placement");
                        if (!ev.type.empty()) n.ties.push_back(ev);
                    }
                }
                for (const Node* be : all(*nn, "beam")) {
                    SvgBeam b;
                    b.number = attrInt(*be, "number", 1);
                    b.state = text(be);
                    n.beams.push_back(b);
                }
                if (const Node* no = first(*nn, "notations")) {
                    for (const Node* sl : all(*no, "slur")) {
                        SvgSlur ev;
                        ev.type = attr(*sl, "type");
                        ev.number = attrInt(*sl, "number", 1);
                        ev.placement = attr(*sl, "placement");
                        if (!ev.type.empty()) n.slurs.push_back(ev);
                    }
                    // 一个音可以同时带多个演奏法记号（如断奏 + 重音），旧版用
                    // 单个 string 每次覆盖，只留下最后一个（#120）。这里按 XML
                    // 出现顺序全部收下；wavy-line 是颤音的波浪线本体、
                    // accidental-mark 是装饰升降号标记，不是可独立落位的记号。
                    for (const Node* ar : all(*no, "articulations"))
                        for (const auto& k : ar->kids)
                            if (!k.name.empty()) n.articulations.push_back(k.name);
                    for (const Node* orr : all(*no, "ornaments"))
                        for (const auto& k : orr->kids)
                            if (!k.name.empty() && k.name != "wavy-line" &&
                                k.name != "accidental-mark")
                                n.articulations.push_back(k.name);
                }
                for (const Node* ly : all(*nn, "lyric")) {
                    SvgLyric l;
                    if (const Node* tx = first(*ly, "text")) l.text = text(tx);
                    l.extend = first(*ly, "extend") != nullptr;
                    l.number = attrInt(*ly, "number", 1);
                    if (l.text.empty() && !l.extend) continue;
                    const auto vkey = std::make_pair(std::max(1, n.staff), l.number);
                    auto it = verseRow.find(vkey);
                    if (it == verseRow.end()) {
                        int cnt = 0;
                        for (const auto& kv : verseRow)
                            if (kv.first.first == vkey.first) ++cnt;
                        l.row = cnt;
                        verseRow[vkey] = l.row;
                    } else {
                        l.row = it->second;
                    }
                    n.lyrics.push_back(l);
                }
                if (!n.chord && !n.grace) cursor += n.duration;
                m.notes.push_back(n);
            }
            p.measures.push_back(m);
            anyMeasure = true;
        }
        if (!p.measures.empty()) parts.push_back(p);
    }
    return anyMeasure;
}

// ---------------- SVG 绘制 ----------------

const int BARS_PER_SYSTEM = 4;
const int MEAS_W = 210;
const int LEFT = 40;
const int LABEL = 110;
const int TOP = 40;
const int PART_H = 150;
const int STAFF_GAP = 64;
const int SYSTEM_GAP = 40;
const int LINE_STEP = 10;
const int TIE_GAP = 14;     // 延音线端点离符头 14px
const int TIE_ARCH = 14;    // 延音线控制点在两端更外一侧再外移 14px
const int TIE_EDGE = 12;    // 跨谱行续接段离小节边界 12px
const int BEAM_STEM = 34;   // 符干默认长度（连梁组统一对齐到梁线）
const int BEAM_STEP = 8;    // 多级梁每层向符头方向偏移 8px
const int BEAM_HOOK = 12;   // 钩形梁最大半距
const int BEAM_HOOK_MIN = 4;
const int SLUR_GAP = 20;    // 弧线端点离符头 20px
const int SLUR_ARCH = 16;   // 控制点在两端更外一侧再外移 16px
const int SLUR_EDGE = 12;   // 跨谱行续接弧离小节边界 12px
// 歌词 / 注记的纵向与横向几何（v1.313.0）：
// 歌词第一行基线离谱表顶线 62px，多段歌词每段下移 14px；
// 注记第 0 行基线离谱表顶线 22px，每多一行上移 14px；同一行相邻注记最小
// 间隙 3px、行右边界 = 小节宽 - 2；楔形记号宽 18px、开口半高 5px。
const int LYRIC_BASE = 62;
const int LYRIC_ROW_STEP = 14;
// 歌词字墨迹与避让间隙（v1.320.0，#132）：13px 歌词字顶约在基线 -12、
// 底约 +2；低音符头 / 下方加线 / 朝下符干可能伸到 staffY+50 以下，
// 歌词基线要整体下移到本谱表最低墨迹之下 LYRIC_CLEAR，且同一系统同一
// 谱表共用同一基线，不因小节跳上跳下。
const int LYRIC_INK_TOP = 12;
const int LYRIC_INK_BOT = 2;
const int LYRIC_CLEAR = 3;
const int ANN_BASE = 22;
const int ANN_ROW_STEP = 14;
const int ANN_GAP = 3;
const int ANN_RIGHT = MEAS_W - 2;
const int WEDGE_W = 18;
const int WEDGE_H = 5;
// 演奏法记号（#142，v1.330.0）：记号中心在符头外侧 16px（符干对侧），
// 各符号从中心向外的最大外伸——圆点 2、tenuto 线 1、多边形类（staccatissimo
// / accent / marcato / strong-accent）4、文字类（tr / 未知原名）5（基线 +3
// 再留 2px 字底）。drawArticulations 与四向墨迹预算共用这一把尺子。
const int ART_GAP = 16;
// #149：记号中心距符头中心不得超过 30px（否则视觉上不再归属该音，#120 判据
// 9..30），即纵向外推最多 ART_PUSH_MAX=14；超过时要改走横向让位（<=26px）。
const int ART_MAX_DY = 30;
const int ART_PUSH_MAX = ART_MAX_DY - ART_GAP;
const int ART_SHIFT_MAX = 20;
const int ART_SHIFT_STEP = 2;
int articExtent(const std::vector<std::string>& marks) {
    int ext = 0;
    for (const auto& name : marks) {
        // 文字类记号以 ay+3 为基线，判据盒上缘 ay-6、下缘 ay+5，故按 6
        // 计（旧 5 会漏掉 1px 边界碰撞，seed 18042）。
        int e = 6;
        if (name == "staccato") e = 2;
        else if (name == "tenuto") e = 1;
        else if (name == "staccatissimo" || name == "accent" ||
                 name == "strong-accent" || name == "marcato") e = 4;
        if (e > ext) ext = e;
    }
    return ext;
}
// 谱名标签可用宽度（v1.315.0）：标签区 LABEL=110，右侧留 8px 空白；
// 超长谱名会盖住第一小节的小节号与谱号，超限时按 utf8Width 口径截断并补 …。
const int PART_NAME_MAX = LABEL - 8;
const int ELLIPSIS_W = 7;
// 歌词可用宽度（v1.318.0）：歌词从符头下方 x-6 起排，小节点右边界是
// MEAS_W-2，可用总宽 = MEAS_W-2-6 = 362px；多段歌词各占一行、互不压字，
// 长音节（整句英文 / 长串）原本一路画到小节外压住下一小节符头，超限时
// 按同一把 utf8Width 尺子截断并补 …。
const int LYRIC_MAX = MEAS_W - 8;
// 调号 / 临时记号的横向几何（v1.314.0）：调号从 x+44 起每个符号横向排开
// 9px（旧版 x 不前进，多个升降号全叠在同一列、5px 间距互相压字）；拍号接在
// 调号实际宽度之后（44 + 9*|fifths| + 12，原公式已按 9px/枚预留宽度）；
// 临时记号左缘贴符头左侧 19px（字宽按 9px 计），基线与符头中心齐平（y+5），
// 同小节同谱表/八度/音名共用作用域；同一 x 上纵向会叠时再左移 9px。
const int KEY_X = 44;
const int KEY_STEP = 9;
// 拍号相对调号右缘的空隙（#145）：写拍号时用的同一个量，头部右缘与
// 临时记号避让共用这一把尺子（原先是字面 12）。
const int KEY_TS_GAP = 12;
// 拍号数字占位宽度（#146）：#145 把头部右缘里的拍号宽度写死成 10，
// 固定素材全是一位数拍号（4/4、6/8 等）所以全绿；随机小曲的 12/8 里
// 「12」按 13px 字宽实际占 14.3px，临时记号退回 tsx+10 正好压住它。
// 一位数沿用 10px 余量，两位数起按每位 8px 计（> 0.55em*13 = 7.15px）。
int timeSigWidth(int beats, int beatType) {
    const size_t digits = std::max(std::to_string(beats).size(),
                                   std::to_string(beatType).size());
    return std::max(10, (int)digits * 8);
}
const int ACC_OFF = 19;
const int ACC_W = 9;
const int ACC_STEP = 9;

std::string fitTextToWidth(const std::string& s, int maxWidth);
int utf8Width(const std::string& s);

// 歌词在单个视觉行内的落位结果（v1.321.0，#133）。
struct LyricSlot {
    int lx = 0;
    int w = 0;
    int row = 0;
    std::string shown;
};

// 在给定视觉行尝试放一条歌词；若余宽不足省略号（会产出空串丢字）返回 false，
// 由调用方换到下一视觉行，不修改 ranges。与旧版逐字节同口径（#130）。
static bool placeLyric(const std::string& text, bool dash, int lx0,
                       int measureLeft, int vrow,
                       std::map<int, std::vector<std::pair<int, int>>>& ranges,
                       LyricSlot& out) {
    // vrow 是「本谱表本视觉行」的键（stamp * 100 + row）：不同谱表的歌词
    // 各行其道，不共用避让容器（#135，v1.323.0）。
    const int right = measureLeft + MEAS_W - 2;
    const int maxLeft = right - LYRIC_MAX;
    int lx = lx0;
    std::string shown = dash ? std::string("—") : text;
    if (lx + utf8Width(shown) > right) {
        if (lx > maxLeft) lx = maxLeft;
        shown = fitTextToWidth(shown, right - lx);
        if (lx + utf8Width(shown) > right) {
            lx = maxLeft;
            shown = fitTextToWidth(shown, right - lx);
        }
    }
    int w = utf8Width(shown);
    auto& rs = ranges[vrow];
    // v1.324.0（#136）：右移到前段右缘 +1 后，新位置仍可能与另一段已占
    // 区间重叠（16 分音符密集双声部里每字仅隔 6px，右移一格就撞上下一个
    // 字）。反复扫完整张区间表直到收敛；越界则交调用方换到下一视觉行。
    for (size_t pass = 0; pass <= rs.size() + 1; ++pass) {
        bool moved = false;
        for (const auto& pr : rs) {
            const int a = pr.first, b = pr.second;
            if (lx >= b || lx + w <= a) continue;
            if (b + 1 + w <= right) {
                lx = b + 1;
                moved = true;
                continue;
            }
            lx = maxLeft;
            if (lx < b) {
                shown = fitTextToWidth(shown, right - (b + 1));
                lx = b + 1;
                w = utf8Width(shown);
                // 前段右缘之后只剩数 px、连省略号都放不下：本行放不下。
                if (lx + w > right) return false;
            }
            moved = true;
        }
        if (!moved) break;
        if (lx + w > right) return false;
    }
    if (!dash && !text.empty() && shown.empty()) return false;
    out = LyricSlot{lx, w, vrow, shown};
    return true;
}

long measureTicks(const SvgMeasure& m);
std::map<int, int> lyricVisualRows(const SvgMeasure& m, int measureLeft);

// 歌词绘制（v1.313.0）：文字在符头正下方偏左 6px（x-6），只有 <extend/> 没有
// <text> 的延音补位画「—」并偏左 4px；每段一行（data-verse = number，
// data-row = 行号）。休止符上的歌词也走这里（旧版只在 drawNote 里画）。
// 歌词落位（v1.318.0，#130）：右边界 right = 小节左缘 + MEAS_W - 2，可用总宽
// LYRIC_MAX。每条先夹进小节可用区间：左缘 clamp 到 right - LYRIC_MAX（原文
// 装得下时左缘不动），再按剩余宽度截断补 …（尺子与谱名/注记同一把）。再按
// 同一行已占区间避让：与前段重叠时先试右移到前段右缘 +1；放不下就夹回
// 可用区间左缘；仍与前段重叠才截断到前段右缘之后。ranges 按 row 记本小节
// 已占像素区间，随渲染顺序推进（karaoke.mid 的 "Hello" 让延音「—」）。
// 歌词落位（v1.321.0，#133）：同小节同行两条超宽歌词时，前条占满可用宽度
// 202px，次条在前段右缘之后只剩 5px、连省略号都放不下；旧版输出空 <text>
// 把整条歌词吞掉。现改为把次条溢出换到下一视觉行（data-row 与 y 同步下移），
// 每条歌词都至少印出「首字…」，既不叠字也不越小节右边界。
void drawLyrics(std::ostringstream& o, const SvgNote& n, int x, int staffY,
                int measureLeft,
                std::map<int, std::vector<std::pair<int, int>>>& ranges,
                int lyricDrop = 0) {
    // 本谱表的歌词只与同谱表同视觉行避让（#135，v1.323.0）：两行大谱表
    // 的歌词 y 不同、本来不会叠，共用 row 键会让它们彼此在 x 上被挤。
    const int st = std::max(1, n.staff);
    for (const auto& ly : n.lyrics) {
        const bool dash = ly.text.empty() && ly.extend;
        const int lx0 = x - (dash ? 4 : 6);
        LyricSlot sl;
        bool placed = false;
        for (int shift = 0; shift <= 32; ++shift) {
            if (placeLyric(ly.text, dash, lx0, measureLeft,
                           st * 100 + ly.row + shift, ranges, sl)) {
                sl.row = ly.row + shift;   // 键里带了 staff，行号本体要还原
                placed = true;
                break;
            }
        }
        if (!placed) {
            // 极端兜底（32 行仍放不下）：留在原行空串占位，不越界、不叠字。
            sl = LyricSlot{lx0, 0, ly.row, ""};
        }
        const int y = staffY + LYRIC_BASE + lyricDrop + sl.row * LYRIC_ROW_STEP;
        ranges[st * 100 + sl.row].push_back(std::make_pair(sl.lx, sl.lx + sl.w));
        o << "<text class=\"lyric\" x=\"" << sl.lx << "\" y=\""
          << y << "\" font-size=\"13\" data-verse=\"" << ly.number
          << "\" data-row=\"" << sl.row << "\">"
          << (dash ? sl.shown : svgText(sl.shown)) << "</text>\n";
    }
}

int stepIndex(const std::string& s) {
    if (s == "C") return 0;
    if (s == "D") return 1;
    if (s == "E") return 2;
    if (s == "F") return 3;
    if (s == "G") return 4;
    if (s == "A") return 5;
    if (s == "B") return 6;
    return 0;
}
int diatonic(const SvgNote& n) { return n.octave * 7 + stepIndex(n.step); }

// 五线谱纵坐标：高音谱表底线的 E4 / 低音谱表底线的 G2 为 y+40，
// 每上一个音级抬半格（5px）。与 MidiSheetMusicC 的 WhiteNote.dist 同思路。
int noteY(const SvgMeasure& m, const SvgNote& n, int staffY) {
    // 休止符没有音高：不能再按音高映射。此前休止符带着默认 step=""/octave=4
    // （diatonic=28）走这条路，高音谱表算出 staffY+50（谱表下方一加线），
    // 低音谱表算出 staffY-10（谱表上方一加线）——同一个休止符随谱号上下翻转，
    // 数量对账全绿却没一个画在谱表内（#115）。
    // v1.304 按类型区分方向是对的，但把全休止符挪到 staffY+30 反而挂到第二间；
    // v1.307 按规范重钉几何（#119）：五线谱的线从下往上数，全休止符挂在第四线
    // 下方——高音谱表第四线在 staffY+10，drawRest 的 whole 矩形起点 y-8，故中心
    // param 取 staffY+18（矩形正好 10..17，贴第 4 线向下挂在第三间）；二分休止符
    // 坐在第三线（中线 staffY+20）上，half 矩形终点 y+4，故取 staffY+16（矩形
    // 13..20，底边贴第 3 线）；其余以中线为中心（staffY+20）。
    if (n.rest) {
        if (n.type == "whole") return staffY + 18;
        if (n.type == "half") return staffY + 16;
        return staffY + 20;
    }
    const int bottomDia = (m.clef1 == "F" || (m.staves > 1 && n.staff == 2))
                        ? 2 * 7 + 4 : 4 * 7 + 2;
    return staffY + 40 - (diatonic(n) - bottomDia) * (LINE_STEP / 2);
}

// 五线谱规范：符头在中线及以上符干朝下，中线以下朝上；中线音惯例朝下。
// 中线 = staffY + 20（谱表顶线 + 两格）。
bool stemDown(int y, int staffY) { return y <= staffY + 20; }

void line(std::ostringstream& o, const char* cls, int x1, int y1, int x2, int y2,
          int width = 1) {
    o << "<line class=\"" << cls << "\" x1=\"" << x1 << "\" y1=\"" << y1
      << "\" x2=\"" << x2 << "\" y2=\"" << y2 << "\" stroke-width=\""
      << width << "\"/>\n";
}
void label(std::ostringstream& o, const char* cls, int x, int y,
           const std::string& s, int size = 12) {
    o << "<text class=\"" << cls << "\" x=\"" << x << "\" y=\"" << y
      << "\" font-size=\"" << size << "\">" << svgText(s) << "</text>\n";
}
// 注记文字（和弦名 / 方向记号）：带 data-kind / data-tick / data-offset /
// data-row / data-staff，供检查器按 XML 逐条核对落位与分行（v1.313.0）。
void labelAnn(std::ostringstream& o, const char* cls, int x, int y,
              const SvgAnn& a, int row, const std::string& text) {
    o << "<text class=\"" << cls << "\" x=\"" << x << "\" y=\"" << y
      << "\" font-size=\"11\" data-kind=\"" << annKindName(a.kind)
      << "\" data-tick=\"" << a.tick << "\" data-offset=\"" << a.offset
      << "\" data-row=\"" << row << "\" data-staff=\"" << a.staff
      << "\">" << svgText(text) << "</text>\n";
}

void dotMark(std::ostringstream& o, int cx, int cy) {
    o << "<circle class=\"dot\" cx=\"" << cx << "\" cy=\"" << cy << "\" r=\"2\"/>\n";
}

// 附点必须落在「间」里，不能压线：符头在线上（相对谱线偏移 0）时放到上方一间
// （y-5）；符头本身在间中（偏移 5）时留在同一间（y）。旧版一律 cy=y-3：在间
// 中的音偏 3px、线上的音偏 2px（低音谱表/加线音的偏移同由此式给出个 0 或 5）。
int dotSpaceY(int y, int staffY) {
    const int rel = ((y - staffY) % LINE_STEP + LINE_STEP) % LINE_STEP;
    return rel == 0 ? y - 5 : y;
}

void drawRest(std::ostringstream& o, const SvgNote& n, int x, int y, int staffY) {
    std::string d;
    if (n.type == "whole") d = "M" + std::to_string(x - 7) + " " + std::to_string(y - 8) +
                              "h14v7h-14z";
    else if (n.type == "half") d = "M" + std::to_string(x - 7) + " " + std::to_string(y - 3) +
                                 "h14v7h-14z";
    else {
        d = "M" + std::to_string(x - 5) + " " + std::to_string(y - 14) +
            "l9 7-8 7 8 7";
        if (n.type == "eighth" || n.type == "16th" || n.type == "32nd" || n.type == "64th")
            d += "M" + std::to_string(x + 4) + " " + std::to_string(y - 14) +
                 "q7 4 1 10";
    }
    o << "<path class=\"rest\" d=\"" << d << "\"/>\n";
    // 附点休止符此前整族丢点：n.dot 只在 drawNote() 里画，drawRest() 不认它，
    // 26 份素材 71 个 dotted rest 全无附点（#119）。休止符的附点统一落在第三间
    // （谱表顶线 +15）：全/二分休止符正处这一间，四分及以下以中线为中心、附点
    // 也取上方这一间；位置同样不能省成「按中线」或压在线上。
    if (n.dot) dotMark(o, x + 14, staffY + 15);
}

// 演奏法记号（#120）：旧版把 MusicXML 的元素名直接当文字印在谱面上（写着
// "staccatissimo"），且一颗音只能留一个记号（后一个覆盖前一个）。现在按五线谱
// 惯例画成符号并落到符干对侧：符干朝下（符头在中线及以上）记号在符头上方，
// 符干朝上则下方；同音多个记号沿 x 等距排开。每个元素带 data-mark=XML 原名，
// 供检查器按名配对；未识别的记号显式印原名并带 data-mark，不静默丢。
void drawArticulations(std::ostringstream& o, const SvgNote& n,
                       int x, int y, bool down, int push = 0, int dx = 0) {
    if (n.rest || n.articulations.empty()) return;
    // push（#142/#148）：同侧有弧线时把记号推到弧线外侧；dx（#149）为纵向
    // 外推超上限时的小幅横向让位，仍在本音的视觉归属范围内。
    const int ay = down ? y - ART_GAP - push : y + ART_GAP + push;
    const int cnt = (int)n.articulations.size();
    const int start = x + dx - ((cnt - 1) * 14) / 2;
    for (int i = 0; i < cnt; ++i) {
        const std::string& name = n.articulations[i];
        const int cx = start + i * 14;
        if (name == "staccato") {
            o << "<circle class=\"artic\" data-mark=\"staccato\" cx=\"" << cx
              << "\" cy=\"" << ay << "\" r=\"2\"/>\n";
        } else if (name == "staccatissimo") {
            // 楔形尖端朝向符头：记号在符头上方（down）尖朝下，在下方尖朝上。
            const int wide = down ? ay - 4 : ay + 4;
            const int tip = down ? ay + 4 : ay - 4;
            o << "<polygon class=\"artic\" data-mark=\"staccatissimo\" points=\""
              << (cx - 3) << "," << wide << " " << (cx + 3) << "," << wide
              << " " << cx << "," << tip << "\"/>\n";
        } else if (name == "tenuto") {
            o << "<line class=\"artic\" data-mark=\"tenuto\" x1=\"" << (cx - 5)
              << "\" y1=\"" << ay << "\" x2=\"" << (cx + 5) << "\" y2=\"" << ay
              << "\" stroke-width=\"2\"/>\n";
        } else if (name == "accent") {
            o << "<polyline class=\"artic\" data-mark=\"accent\" fill=\"none\" points=\""
              << (cx - 5) << "," << (ay - 4) << " " << (cx + 5) << "," << ay << " "
              << (cx - 5) << "," << (ay + 4) << "\"/>\n";
        } else if (name == "strong-accent" || name == "marcato") {
            o << "<polyline class=\"artic\" data-mark=\"" << svgAttr(name)
              << "\" fill=\"none\" points=\"" << (cx - 5) << "," << (ay + 4) << " "
              << cx << "," << (ay - 4) << " " << (cx + 5) << "," << (ay + 4)
              << "\"/>\n";
        } else if (name == "trill-mark") {
            o << "<text class=\"artic\" data-mark=\"trill-mark\" x=\"" << cx
              << "\" y=\"" << (ay + 3) << "\" font-size=\"11\">tr</text>\n";
        } else {
            o << "<text class=\"artic\" data-mark=\"" << svgAttr(name)
              << "\" x=\"" << cx << "\" y=\"" << (ay + 3)
              << "\" font-size=\"11\">" << svgText(name) << "</text>\n";
        }
    }
}

// 符尾（#121）：时值短于四分又没连梁的音符必须在符干末端画符尾。旧版只在
// 休止符上画了八分休止的钩，音符一律只画符干不画符尾——143 颗八分/十六分/
// 三十二分音符（38 份素材）在谱面上长得跟四分音符一模一样，只靠符尾区分的
// 时值就丢了。条数由 <type> 决定（三连音只缩时长、不改名义时值）；带 <beam>
// 的音由连梁代替符尾，不画。
int flagCount(const SvgNote& n) {
    if (n.rest || !n.beams.empty()) return 0;
    if (n.type == "eighth") return 1;
    if (n.type == "16th") return 2;
    if (n.type == "32nd") return 3;
    if (n.type == "64th") return 4;
    if (n.type == "128th") return 5;
    return 0;
}

// 符尾永远挂在符干末端、朝右（符干朝上时向右下弯、朝下时向右上弯——五线谱
// 惯例，符尾不按符干镜像到左侧）；多条符尾沿符干朝符头方向每条挪 8px。
// data-flags 记条数、data-type 记原时值名，供检查器按 XML 逐颗核对。
void drawFlags(std::ostringstream& o, const SvgNote& n, int x, int y,
               int staffY, int flags) {
    const bool down = stemDown(y, staffY);
    const int sx = down ? x + 6 : x - 6;
    const int tip = down ? y + 34 : y - 34;
    const int dy = down ? -1 : 1;
    o << "<path class=\"flag\" data-flags=\"" << flags << "\" data-type=\""
      << svgAttr(n.type) << "\" d=\"";
    for (int i = 0; i < flags; ++i) {
        if (i) o << " ";
        o << "M" << sx << " " << (tip + dy * i * 8) << "q12 " << (5 * dy)
          << " 7 " << (13 * dy);
    }
    o << "\"/>\n";
}

// 连音线（#122）。旧版固定画在符头上方 y-20、控制点只拿起音的 y1-36：
// 不看符干方向（7 处素材起音符干全朝上，弧线直接从符干中间穿过去），
// 起止不等高时弧顶也被拉歪；起止只存两个 bool、已开列表只按 voice 作键，
// 同声部两条 number 不同的嵌套 slur 互相覆盖；换谱行清空列表，跨行 slur
// 只剩一段 nx-24 的幽灵弧。
struct SvgSlurOpen {
    int side = -1;      // -1 上方 / +1 下方
    int staff = 1;      // 起音所在谱表（跨行按相对顶线的高度续上）
    int lx = 0, ly = 0; // 当前段起点（起音符头或跨行续接点）
    int relY = 0;       // ly 相对本谱表顶线的偏移
};

// 落哪侧：placement 显式指定优先；起音带歌词（正文或 extend 都在 <lyric>
// 下）时下侧被歌词占住、一律上方；否则落在符干对侧（符干朝下→上方）。
int slurSide(const SvgNote& n, const std::string& placement, int y, int staffY) {
    if (placement == "above") return -1;
    if (placement == "below") return 1;
    if (!n.lyrics.empty()) return -1;
    return stemDown(y, staffY) ? -1 : 1;
}

// 一段弧的二次贝塞尔六值（#141）：两端各外移 GAP，控制点按两端更外的一侧
// 再外移 ARCH，横向取两端正中——起止不等高时弧顶也在正中。绘制与预排
// （系统上方避让）共用这一把尺子，避免两处各算一套弧顶。
struct ArcGeom { int x1, ay, qx, qy, x2, by; };
ArcGeom arcSegGeom(bool tie, int x1, int y1, int x2, int y2, int side) {
    const int gap = tie ? TIE_GAP : SLUR_GAP;
    const int arch = tie ? TIE_ARCH : SLUR_ARCH;
    const int ay = y1 + side * gap;
    const int by = y2 + side * gap;
    const int qx = (x1 + x2) / 2;
    const int qy = (side < 0) ? (std::min(ay, by) - arch)
                              : (std::max(ay, by) + arch);
    return ArcGeom{x1, ay, qx, qy, x2, by};
}

void drawSlurSeg(std::ostringstream& o, int x1, int y1, int x2, int y2, int side) {
    const ArcGeom g = arcSegGeom(false, x1, y1, x2, y2, side);
    o << "<path class=\"slur\" d=\"M" << g.x1 << " " << g.ay << " Q" << g.qx << " "
      << g.qy << " " << g.x2 << " " << g.by << "\"/>\n";
}

// 延音线（#123）。旧版固定画在符头 y-14 上方（符干朝上时弧线压住符干）、
// 起止只存两个 bool、已开列表按 voice 单键且每换一行就清空：跨谱行延音线
// 只剩一段 nx-24 的幽灵短线（130 份素材 68 段），和弦同声部多颗音共用
// voice 时后一颗把前一颗的起音顶掉（16 对）。
void drawTieSeg(std::ostringstream& o, int x1, int y1, int x2, int y2, int side) {
    const ArcGeom g = arcSegGeom(true, x1, y1, x2, y2, side);
    o << "<path class=\"tie\" d=\"M" << g.x1 << " " << g.ay << " Q" << g.qx << " "
      << g.qy << " " << g.x2 << " " << g.by << "\"/>\n";
}

// 延音线配对键：同一颗音可同时挂多条（和弦各音、number 不同），必须带
// number / 谱表 / 音高，否则和弦里后一颗会把前一颗顶掉、配对张冠李戴。
std::string tieKey(const SvgNote& n, int number) {
    return std::to_string(n.voice) + "|" + std::to_string(number) + "|" +
           std::to_string(std::max(1, n.staff)) + "|" + n.step + "|" +
           std::to_string(n.alter) + "|" + std::to_string(n.octave);
}

// 连梁（v1.312.0）：<beam> 的 begin/continue/end 是一组音的梁，不是「每颗音一条
// 22px 短线」。旧版把每个 <beam> 画成 [nx, nx+22] 的水平线：和弦同声部重复写
// 的 beam 叠在一起、多级梁全叠在同一条 y（十六分音符看不出两条梁）、组内各音
// 各画各的短线互不相连、符干朝上/朝下混在一组时梁和符干对不上。现在按 XML 语义
// 成组：同一 (staff, voice) 内 begin..end 连成一条横跨全组的梁（纵向取组内首尾
// 符干末端，组内更远的音把整条梁整体外移让开），组内所有音统一符干方向（取离
// 中线最远的那颗，平手取先出现者）并把符干伸到梁线；第 L 级梁向符头方向偏
// (L-1)*8px；forward/backward hook 从该音符干向组内邻音伸出 min(12, gap/2)（下限 4）。
struct SvgBeamSeg {
    int level = 1;
    std::string role;   // run / forward hook / backward hook
    int x1 = 0, y1 = 0, x2 = 0, y2 = 0;
};
struct SvgBeamPlan {
    std::vector<int> dir;    // 每颗音：0 不覆盖 / +1 朝下 / -1 朝上
    std::vector<int> tipY;   // 每颗音：符干末端（0 表示不覆盖）
    std::vector<SvgBeamSeg> segs;
};

std::string beamState(const SvgNote& n, int level) {
    for (const auto& b : n.beams)
        if (b.number == level) return b.state;
    return std::string();
}
int tdiv(int a, int b) { return b == 0 ? 0 : a / b; }   // 向零截断，与判据同口径

SvgBeamPlan planBeams(const SvgMeasure& m, const std::vector<int>& xs, int yTop,
                      int staffGap = STAFF_GAP) {
    SvgBeamPlan plan;
    const size_t N = m.notes.size();
    plan.dir.assign(N, 0);
    plan.tipY.assign(N, 0);
    std::vector<int> ys(N), sys(N);
    for (size_t i = 0; i < N; ++i) {
        const int staff = std::max(1, m.notes[i].staff);
        sys[i] = yTop + (staff - 1) * staffGap;
        ys[i] = noteY(m, m.notes[i], sys[i]);
    }
    std::vector<size_t> ev;
    for (size_t i = 0; i < N; ++i)
        if (!m.notes[i].chord && !m.notes[i].beams.empty()) ev.push_back(i);
    for (size_t e = 0; e < ev.size();) {
        const size_t a = ev[e];
        if (beamState(m.notes[a], 1) != "begin") { ++e; continue; }
        std::vector<size_t> grp;
        grp.push_back(a);
        size_t j = e + 1;
        const int gv = m.notes[a].voice, gst = std::max(1, m.notes[a].staff);
        while (j < ev.size()) {
            const size_t k = ev[j];
            if (m.notes[k].voice != gv || std::max(1, m.notes[k].staff) != gst) break;
            grp.push_back(k);
            if (beamState(m.notes[k], 1) == "end") { ++j; break; }
            ++j;
        }
        e = j;
        const int sy = sys[grp[0]], midY = sy + 20;
        size_t best = 0;
        int bestd = std::abs(ys[grp[0]] - midY);
        for (size_t t = 1; t < grp.size(); ++t) {
            const int d = std::abs(ys[grp[t]] - midY);
            if (d > bestd) { bestd = d; best = t; }
        }
        const bool down = ys[grp[best]] <= midY;
        auto stemX = [&](size_t k) -> int { return xs[k] + (down ? 6 : -6); };
        std::vector<int> tips(grp.size());
        for (size_t t = 0; t < grp.size(); ++t)
            tips[t] = ys[grp[t]] + (down ? BEAM_STEM : -BEAM_STEM);
        const int x0 = stemX(grp.front()), x1 = stemX(grp.back()), span = x1 - x0;
        auto raw = [&](int x) -> int {
            if (span <= 0) return tips.front();
            return tips.front() + tdiv((tips.back() - tips.front()) * (x - x0), span);
        };
        int shift = 0;
        for (size_t t = 0; t < grp.size(); ++t) {
            const int x = stemX(grp[t]);
            const int need = down ? ((ys[grp[t]] + BEAM_STEM) - raw(x))
                                  : (raw(x) - (ys[grp[t]] - BEAM_STEM));
            if (need > shift) shift = need;
        }
        auto base = [&](int x) -> int {
            return raw(x) + (down ? shift : -shift);
        };
        auto yL = [&](int L, int x) -> int {
            return base(x) + (down ? -(L - 1) * BEAM_STEP : (L - 1) * BEAM_STEP);
        };
        int maxL = 0;
        for (size_t k : grp) {
            plan.dir[k] = down ? 1 : -1;
            plan.tipY[k] = base(stemX(k));
            for (const auto& bb : m.notes[k].beams)
                maxL = std::max(maxL, bb.number);
        }
        for (int L = 1; L <= maxL; ++L) {
            size_t t = 0;
            while (t < grp.size()) {
                const std::string st = beamState(m.notes[grp[t]], L);
                if (st == "begin") {
                    size_t u = t;
                    while (u < grp.size() && beamState(m.notes[grp[u]], L) != "end") ++u;
                    if (u >= grp.size()) u = grp.size() - 1;
                    const int xa = stemX(grp[t]), xb = stemX(grp[u]);
                    SvgBeamSeg sg;
                    sg.level = L;
                    sg.role = "run";
                    sg.x1 = std::min(xa, xb);
                    sg.x2 = std::max(xa, xb);
                    sg.y1 = yL(L, sg.x1);
                    sg.y2 = yL(L, sg.x2);
                    plan.segs.push_back(sg);
                    t = u + 1;
                } else if (st == "forward hook" || st == "backward hook") {
                    const bool fwd = (st == "forward hook");
                    int gap = BEAM_HOOK;
                    if (fwd && t + 1 < grp.size()) gap = std::abs(stemX(grp[t + 1]) - stemX(grp[t]));
                    else if (!fwd && t > 0) gap = std::abs(stemX(grp[t]) - stemX(grp[t - 1]));
                    int len = gap / 2;
                    if (len < BEAM_HOOK_MIN) len = BEAM_HOOK_MIN;
                    if (len > BEAM_HOOK) len = BEAM_HOOK;
                    const int xa = stemX(grp[t]);
                    const int xb = xa + (fwd ? len : -len);
                    SvgBeamSeg sg;
                    sg.level = L;
                    sg.role = st;
                    sg.x1 = std::min(xa, xb);
                    sg.x2 = std::max(xa, xb);
                    sg.y1 = yL(L, sg.x1);
                    sg.y2 = yL(L, sg.x2);
                    plan.segs.push_back(sg);
                    ++t;
                } else {
                    ++t;
                }
            }
        }
    }
    return plan;
}

void drawNote(std::ostringstream& o, const SvgMeasure& m, const SvgNote& n,
              int x, int y, int staffY, int stemDir = 0, int beamTipY = 0,
              int artPush = 0, int artDx = 0) {
    const bool hollow = (n.type == "whole" || n.type == "half");
    o << "<ellipse class=\"notehead\" cx=\"" << x << "\" cy=\"" << y
      << "\" rx=\"6\" ry=\"4\" transform=\"rotate(-20 " << x << " " << y
      << ")\" fill=\"" << (hollow ? "none" : "currentColor") << "\"/>\n";
    // 加线：只画到符头压在的那条加线为止。符头悬在谱表外第一间（如高音谱表
    // G5=sy-5、D4=sy+45）不压任何线，不该补加线；旧版循环写成 ly >= y-5 /
    // ly <= y+5 的余量，把这类符头也补出一条假加线（118 份素材 374 条，#118）。
    if (y <= staffY - LINE_STEP)
        for (int ly = staffY - LINE_STEP; ly >= y; ly -= LINE_STEP)
            line(o, "ledger", x - 10, ly, x + 10, ly);
    if (y >= staffY + 50)
        for (int ly = staffY + 50; ly <= y; ly += LINE_STEP)
            line(o, "ledger", x - 10, ly, x + 10, ly);
    const bool down = stemDir ? (stemDir > 0) : stemDown(y, staffY);
    if (n.type != "whole") {
        // 符干朝下贴符头右侧，朝上贴左侧——与符头方向一致是五线谱基本要求。
        // 连梁组内由梁方向统一覆盖，并把符干伸到梁线（beamTipY）。
        if (down) line(o, "stem", x + 6, y, x + 6, beamTipY ? beamTipY : y + 34);
        else line(o, "stem", x - 6, y, x - 6, beamTipY ? beamTipY : y - 34);
    }
    const int flags = flagCount(n);
    if (flags > 0) drawFlags(o, n, x, y, staffY, flags);
    if (n.dot) dotMark(o, x + 14, dotSpaceY(y, staffY));
    // 临时记号不再在 drawNote 里按 alter 见一个画一个：是否该印由本小节
    // 有效调号与同音高临时记号作用域决定，位置由 layoutAccidentals() 统一排
    // （v1.314.0，见 render 中的 drawAccidental）。
    drawArticulations(o, n, x, y, down, artPush, artDx);
    (void)m;
}

// 调号升降号的落位（相对谱表顶线 sy 的偏移）：顺序固定为升 F C G D A E B、
// 降 B E A D G C F，高音谱表与低音谱表各有一套线/间坐标。此前只按 i%3 排成
// 一条螺旋，3 个降号时第二个就掉出谱表底线，低音谱表也照搬高音位置（#117）。
const int* keyOffsets(const std::string& clef, int fifths) {
    static const int trebleSharp[7] = {0, 15, -5, 10, 25, 5, 20};
    static const int trebleFlat[7]  = {20, 5, 25, 10, 30, 15, 35};
    static const int bassSharp[7]   = {10, 25, 5, 20, 35, 15, 30};
    static const int bassFlat[7]    = {30, 15, 35, 20, 40, 25, 45};
    if (clef == "F") return fifths > 0 ? bassSharp : bassFlat;
    return fifths > 0 ? trebleSharp : trebleFlat;
}

void drawKey(std::ostringstream& o, int x, int y, int fifths, const std::string& clef) {
    const int* off = keyOffsets(clef, fifths);
    for (int i = 0; i < std::abs(fifths) && i < 7; ++i) {
        // label 的 y 是文字基线；+5 让符号中心落在对应的线/间上（与临时记号同口径）。
        // v1.314.0：第 i 枚沿 x 右移 i*9px 横排，不再全部叠在同一列（#126）。
        label(o, "keysig", x + i * KEY_STEP, y + off[i] + 5,
              fifths > 0 ? "#" : "b", 14);
    }
}

// 调号隐含的 alteration（升序 F C G D A E B，降序 B E A D G C F，最多 7 个）。
int keyAlter(int fifths, const std::string& step) {
    static const char* sharpOrder = "FCGDAEB";
    static const char* flatOrder = "BEADGCF";
    const int n = std::min(std::abs(fifths), 7);
    if (step.size() != 1) return 0;
    if (fifths > 0) {
        for (int i = 0; i < n; ++i)
            if (step[0] == sharpOrder[i]) return 1;
    } else if (fifths < 0) {
        for (int i = 0; i < n; ++i)
            if (step[0] == flatOrder[i]) return -1;
    }
    return 0;
}

const char* accidentalName(int alt) {
    if (alt > 0) return alt >= 2 ? "double-sharp" : "sharp";
    if (alt < 0) return alt <= -2 ? "double-flat" : "flat";
    return "natural";
}

// 临时记号字形（#126）：升 # / 降 b / 还原 &#x266E; / 重升 &#x1D12A; /
// 重降 &#x1D12B;；带 data-acc 供检查器按字形与作用域逐条核对。旧版只有
// alter==±1 才画 #/b，还原号与被调号覆盖的升降号全错（见 layoutAccidentals）。
void drawAccidental(std::ostringstream& o, int x, int y, int alt) {
    o << "<text class=\"accidental\" x=\"" << x << "\" y=\"" << y
      << "\" font-size=\"15\" data-acc=\"" << accidentalName(alt) << "\">";
    if (alt >= 2) o << "&#x1D12A;";
    else if (alt == 1) o << "#";
    else if (alt == 0) o << "&#x266E;";
    else if (alt == -1) o << "b";
    else o << "&#x1D12B;";
    o << "</text>\n";
}

const int ACC_NONE = -100;

// 临时记号的小节作用域与排位（v1.314.0，#126）：
// 旧版只要 note 带 alter=±1 就在 x-20 画一个 # / b：调号已经表达的升降号
// 重复印、同小节第二次同音高再印一遍、该印还原号的地方（调号是升/降或前文
// 临时记号改过该音，本音回到自然）反而什么都不画；重升/重降直接丢；和弦
// 同 x 的两枚叠在一起。现在按文档顺序走一遍：状态键 = 谱表/八度/音名，缺省
// 为本小节有效调号的隐含 alteration；写成 alter 与当前状态不同才画并更新
// 状态，相同则省（调号已表达 / 本小节已印过）；同一 x 上纵向会叠的（和弦
// 二度等）循环左移 9px 让开。返回每颗音要画的 alter（不画为 ACC_NONE），
// axv 给出每颗音的落位 x。
std::vector<int> layoutAccidentals(const SvgMeasure& m,
                                   const std::vector<int>& nxv,
                                   const std::vector<int>& nyv,
                                   std::vector<int>& axv,
                                   const std::vector<int>& headerRight = {}) {
    std::vector<int> accv(m.notes.size(), ACC_NONE);
    axv.assign(m.notes.size(), 0);
    std::map<int, int> state;
    std::vector<std::pair<int, int>> placed;   // (左缘 x, 基线 y)
    for (size_t i = 0; i < m.notes.size(); ++i) {
        const SvgNote& n = m.notes[i];
        if (n.rest) continue;
        const int key = n.staff * 1000 + n.octave * 10 + stepIndex(n.step);
        const int implied = keyAlter(m.fifths, n.step);
        auto it = state.find(key);
        const int cur = it != state.end() ? it->second : implied;
        if (n.alter == cur) continue;
        state[key] = n.alter;
        int x = nxv[i] - ACC_OFF;
        const int y = nyv[i] + 5;
        bool moved = true;
        while (moved) {
            moved = false;
            for (const auto& b : placed) {
                if (x < b.first + ACC_W && x + ACC_W > b.first &&
                    y - 10 < b.second + 2 && y + 2 > b.second - 10) {
                    x -= ACC_STEP;
                    moved = true;
                    break;
                }
            }
        }
        // 头部占位（#145）：本谱表头部画了谱号 / 调号 / 拍号时，临时记号不得
        // 退回压进头部区；只在默认位置越界时右移到头部右缘，其余一律零改动。
        const int hrst = (n.staff < (int)headerRight.size()) ? headerRight[n.staff] : 0;
        if (hrst > 0 && x < hrst) x = hrst;
        placed.push_back(std::make_pair(x, y));
        accv[i] = n.alter;
        axv[i] = x;
    }
    return accv;
}

long measureTicks(const SvgMeasure& m) {
    std::map<int, long> byVoice;
    for (const auto& n : m.notes) {
        if (!n.chord) byVoice[n.voice] += n.duration;
    }
    long best = 0;
    for (const auto& kv : byVoice) best = std::max(best, kv.second);
    return best > 0 ? best : 1;
}

// 注记宽度估算（v1.313.0，与 tests/check_staff_svg.py 的 _utf8_width 同口径）：
// CJK / 全角区（码点 >= U+2E80）每字 11px，其余每字符 7px；楔形记号定宽 18px。
int utf8Width(const std::string& s) {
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
}
int annWidth(const SvgAnn& a) {
    return a.kind == AnnKind::Wedge ? WEDGE_W : utf8Width(a.text);
}

// 共用截断尺子（v1.317.0）：同一 utf8Width 口径供谱名与长注记使用。
// 超宽时逐码点装到 budget，再补省略号；控制字符在调用前已折成空格。
std::string fitTextToWidth(const std::string& s, int maxWidth) {
    if (utf8Width(s) <= maxWidth) return s;
    const int budget = maxWidth - ELLIPSIS_W;
    std::string out;
    int w = 0;
    for (size_t i = 0; i < s.size();) {
        const unsigned char c = (unsigned char)s[i];
        size_t len = 1;
        if ((c & 0xE0) == 0xC0) len = 2;
        else if ((c & 0xF0) == 0xE0) len = 3;
        else if ((c & 0xF8) == 0xF0) len = 4;
        if (i + len > s.size()) len = 1;
        int cp = c;
        for (size_t k = 1; k < len; ++k)
            cp = (cp << 6) | ((unsigned char)s[i + k] & 0x3F);
        const int cw = (cp >= 0x2E80) ? 11 : 7;
        if (w + cw > budget) break;
        out.append(s, i, len);
        w += cw;
        i += len;
    }
    out += "\xE2\x80\xA6"; // …
    return out;
}

// 谱名显示文本（v1.315.0；v1.322.0 #134 改为与文本谱 / HTML / MusicXML 同一
// 口径）：先走 notation::displayName()（丢控制字符、空白压成单空格去首尾），
// 宽度超过 PART_NAME_MAX 时再按 utf8Width 逐字截断补省略号，避免压到第一小节。
std::string fitPartName(const std::string& s) {
    return fitTextToWidth(displayName(s), PART_NAME_MAX);
}

struct AnnPlace {
    int row = -1;   // -1 = 不画（楔形 stop 只收束不落笔）
    int xrel = 0;   // 相对小节原点的 x
    int width = 0;
    std::string text;  // 实际印出的文字（超宽按小节右边界截断并补省略号）
};

// 小节注记排布（v1.313.0）：两套独立行带——和弦名占最贴近谱表的下方行带，
// 方向记号排在它上面（混排会让和弦名与速度记号挤在同一行）。
// 同一行带内按文档顺序（tick 递增，同 tick 保持 XML 顺序）左到右摆：
// 锚点 = 96 + tick*100/total（与音符同一公式，同拍位的注记正好落在符头 x
// 上）；与左侧已占右边界冲突时右移到「已占右边界 + ANN_GAP」，超过行右
// 边界（ANN_RIGHT）换下一行；新行的首个注记从自己的锚点起排（锚点已贴近
// 小节右缘、注定放不下也留在这一行，不再往更上一行挤成无限循环）。
// 返回本小节用到的行数（0 = 无注记）。
int layoutMeasure(const SvgMeasure& m, std::vector<AnnPlace>& out) {
    out.assign(m.anns.size(), AnnPlace());
    const long total = measureTicks(m);
    const int usable = MEAS_W - 110;
    auto runLane = [&](bool harmony, int base) -> int {
        std::map<int, int> right;   // 行号 -> 本行已用到的最右 x（相对小节原点）
        int top = base;
        for (size_t i = 0; i < m.anns.size(); ++i) {
            const SvgAnn& a = m.anns[i];
            if ((a.kind == AnnKind::Harmony) != harmony) continue;
            if (a.kind == AnnKind::Wedge && a.wedgeType == "stop") continue;
            const long tk = std::min(a.tick, total);
            const int anchor = 96 + (int)(tk * usable / total);
            int w = annWidth(a);
            int r = base;
            int x = anchor;
            for (;;) {
                auto it = right.find(r);
                if (it == right.end()) { x = anchor; break; }
                x = std::max(anchor, it->second + ANN_GAP);
                if (x + w <= ANN_RIGHT) break;
                ++r;
            }
            // 空行从锚点起放不下时：宽度本身装得进小节就左移到刚好不越界，
            // 保留全文（短和弦名）；真的超长才按剩余宽度截断补省略号。
            // 楔形宽度固定不裁；有左邻的注记仍按原逻辑换行，不改既有避让。
            if (a.kind != AnnKind::Wedge && x + w > ANN_RIGHT) {
                if (w <= ANN_RIGHT - 96) {
                    x = ANN_RIGHT - w;
                    out[i].text = a.text;
                } else {
                    out[i].text = fitTextToWidth(a.text, ANN_RIGHT - x);
                    w = utf8Width(out[i].text);
                }
            } else {
                out[i].text = a.text;
            }
            right[r] = x + w;
            if (r + 1 > top) top = r + 1;
            out[i].row = r;
            out[i].xrel = x;
            out[i].width = w;
        }
        return top;
    };
    const int hRows = runLane(true, 0);
    const int dRows = runLane(false, hRows);
    return std::max(hRows, dRows);
}

// 系统上方留白（v1.313.0 / #140）：第 r 行注记基线 = yTop - lift - 22 -
// r*14，11px 字顶约再上 9px；顶谱表最高墨迹越出 yTop 的量为 inkTop，
// 与注记真碰撞时 lift = inkTop。系统上方可用高度 = 块内 20 + 顶部/系统
// 间距 40 = 60px，故总需求 = max(注记带 + lift, inkTop + 4)。
// lift=0 且 inkTop=0 时与旧公式逐位相同（仅 rows>=4 才额外下移）。
int sysExtraForTop(int rows, int inkTop, int lift) {
    const int annNeed = rows > 0
        ? (rows - 1) * ANN_ROW_STEP + ANN_BASE + 9 : 0;
    const int need = std::max(annNeed + lift, inkTop + 4);
    return need > 60 ? need - 60 : 0;
}

// 连音线 / 延音线事件（#141）：配对与跨行续接只在 planArcs 里做一遍，绘制
// 与系统上方避让共用同一份弧线计划；y 一律相对 yTop，绘制时加 yTop。
struct ArcEvent {
    bool tie = false;   // true=延音线 / false=连音线
    bool stop = false;  // true=画弧线段，false=登记起点
    int number = 1;
    int x1 = 0, y1 = 0, x2 = 0, y2 = 0, side = -1;
    int staff = 1;      // 弧所属谱表（向下弧取两端较低者，供歌词避让 #143）
    SvgSlurOpen open;
};
struct ArcPlan {
    std::vector<std::vector<std::vector<std::vector<std::vector<ArcEvent>>>>> notes; // [sys][pi][col][ni]
    std::vector<std::vector<std::vector<ArcEvent>>> tail;               // [sys][pi]
};

// 演奏法记号因同侧弧线外推的量（#142，#147 提成共用函数）：绘制、块底预算
// （staffLowestInk）与块顶预算（staffUpInk）共用这一把尺子。旧版只在绘制里
// 算外推，块高预算仍按未外推的 ART_GAP+ext，低音谱表下方带弧线的 trill-mark
// 会被推出块底（seed 18010：墨迹 384 > 块底 380）。
// #148：外推量按「弧线斜率」算，而不是一律按弧顶半高 ARCH/2——水平弧顶恰在
// 中段，ARCH/2 够；斜弧（起止符头不同高）的弧顶偏到高的一侧、且整条呈斜线，
// 记号落在弧下的沿段上弧面已经离两端余量很远了，还按 ARCH/2 会少推（seed
// 18095：accent 底 820、tie 在 x=243 处 y=819.25）。x 优先取弧的 stop 端
// （就是这颗音自己的弧端），否则才用 open 端的已知端点（起点 x、两端 y 都在）。
// 弧线「可预知」几何（#148）：同一小节里同一谱表上的所有弧（本音事件、
// 相邻音之间、跨小节续接段、行尾 tail）都可能从本音记号上方/下方扫过。
// 记号的外推量必须按「本音记号的整个 x 范围」与这些弧逐条算，而不能只看
// 本音自己的 ArcEvent（旧版 tSide != side 只看自身事件，且按 ARCH/2 固定
// 外推，斜弧会少推）。y 一律相对 yTop（同一谱表内的相对量）；x 为小节内
// 相对量。
struct ArcRig {
    bool tie = false;
    int x1 = 0, y1 = 0, x2 = 0, y2 = 0, side = -1;
};

// 弧在 x0 处的 y（二次贝塞尔，与 drawTieSeg / drawSlurSeg 同一参数化）。
static double arcYAt(const ArcRig& a, double x0, int gap, int arch) {
    const int cy = (a.side < 0) ? (std::min(a.y1, a.y2) + a.side * gap - arch)
                                : (std::max(a.y1, a.y2) + a.side * gap + arch);
    const double span = (double)(a.x2 - a.x1);
    if (span == 0.0) return a.y1 + a.side * gap + a.side * arch / 2.0;
    double t = (x0 - a.x1) / span;
    t = std::max(0.0, std::min(1.0, t));
    const double u = 1.0 - t;
    return u * u * (a.y1 + a.side * gap) + 2 * u * t * cy +
           t * t * (a.y2 + a.side * gap);
}

// #164：弧在 [xl,xr] 上的精确上下沿（y 向下为正）。旧版按 8 等分采样取极值，
// 短弧的峰顶常落在采样点之间：seed 56139 的 tie `M335 439 Q339 453 343 439`
// 只有 8px 长、峰顶在交叠区间的 4/5 处，采样最多读到 45.97，真实峰顶是 46.0
// → 外推量少 1px，accent 盒上沿恰好与弧顶相接（artic_arc_errors 闭区间当场
// 报「演奏法压住tie」）。二次贝塞尔的极值有解析解：端点 + 顶点 t*=-b/2a，
// 不再依赖采样密度。
static void arcYExtent(const ArcRig& a, double xl, double xr, int gap, int arch,
                       double* yLo, double* yHi) {
    double lo = 0.0, hi = 0.0;
    bool any = false;
    auto take = [&](double x) {
        const double y = arcYAt(a, x, gap, arch);
        if (!any) { lo = hi = y; any = true; return; }
        if (y < lo) lo = y;
        if (y > hi) hi = y;
    };
    take(xl);
    take(xr);
    const double span = (double)(a.x2 - a.x1);
    if (span != 0.0) {
        const double e1 = a.y1 + a.side * gap;
        const double e2 = a.y2 + a.side * gap;
        const double c = (a.side < 0) ? (std::min(a.y1, a.y2) + a.side * gap - arch)
                                      : (std::max(a.y1, a.y2) + a.side * gap + arch);
        const double qa = e1 - 2.0 * c + e2;   // t^2 系数
        const double qb = 2.0 * (c - e1);      // t 系数
        if (qa != 0.0) {
            const double t = -qb / (2.0 * qa);
            if (t > 0.0 && t < 1.0) {
                const double xv = a.x1 + t * span;
                if (xv > xl && xv < xr) take(xv);
            }
        }
    }
    *yLo = lo;
    *yHi = hi;
}

// #148：把弧线计划摊平成「每小节每谱表所有 stop 段」的几何表（x 相对小节
// 左缘、y 相对 yTop），供 artPushFor 按同谱表全部弧算外推——相邻音的弧、
// 跨小节续接段、行尾 tail 都在里面。→ [sys][pi][col][staff]。
std::vector<std::vector<std::vector<std::map<int, std::vector<ArcRig>>>>>
buildArcRigs(const ArcPlan& plan, const std::vector<SvgPart>& parts,
             int systems) {
    std::vector<std::vector<std::vector<std::map<int, std::vector<ArcRig>>>>>
        out(systems);
    for (int sys = 0; sys < systems; ++sys) {
        out[sys].resize(parts.size());
        for (size_t pi = 0; pi < parts.size(); ++pi) {
            const SvgPart& p = parts[pi];
            out[sys][pi].resize(BARS_PER_SYSTEM);
            // 一条弧的 x 区间可能跨两三个小节（跨小节续接、行尾 tail）：
            // 按与每个小节 [measureLeft, measureLeft+MEAS_W] 的重叠部分各登记
            // 一份，坐标分别换算成该小节自己的相对量。否则终点小节里的记号
            // 查不到这段弧（#148，seed 18030 的 tie M671→876 起点在 col2、
            // 终点在 col3，accent 在 col3）。
            auto pushEv = [&](const ArcEvent& ev) {
                if (ev.staff < 1) return;
                const int xa = std::min(ev.x1, ev.x2);
                const int xb = std::max(ev.x1, ev.x2);
                for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                    const int left = LEFT + LABEL + col * MEAS_W;
                    const int right = left + MEAS_W;
                    if (xb < left - 2 || xa > right + 2) continue;
                    ArcRig r;
                    r.tie = ev.tie; r.side = ev.side;
                    r.x1 = ev.x1 - left;
                    r.x2 = ev.x2 - left;
                    r.y1 = ev.y1; r.y2 = ev.y2;
                    out[sys][pi][col][ev.staff].push_back(r);
                }
            };
            for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                for (size_t ni = 0; ni < plan.notes[sys][pi][col].size(); ++ni)
                    for (const auto& ev : plan.notes[sys][pi][col][ni])
                        if (ev.stop) pushEv(ev);
            }
            for (const auto& ev : plan.tail[sys][pi]) pushEv(ev);
        }
    }
    return out;
}

// #159：rigs 按 staff 分键只是历史口径，ev.y 早已含 (staff-1)*gap 的谱表
// 偏移（part 级量纲）。演奏法避让必须看见**别的谱表**伸过来的弧——
// seed 50839：staff1 深音的下挂延音线（弧腹伸到 staff2 顶线附近）压住
// staff2 音符上方的 accent，staff2 的音按自己的键查 rigs 查不到它。
// 把同小节全部谱表的弧拼成一张表即可，无需换算 y。
std::vector<ArcRig> mergeStaffRigs(
    const std::map<int, std::vector<ArcRig>>& byStaff) {
    std::vector<ArcRig> out;
    for (const auto& kv : byStaff)
        out.insert(out.end(), kv.second.begin(), kv.second.end());
    return out;
}

// #149：记号在 SVG 上真实画出的盒（与判据 _svg_artic_box 同源）——
// 圆点 ±2、tenuto 线 ±1、多边形 ±4、文字 [cx, cx+utf8Width] × [ay-6, ay+5]。
// 旧版一律按 [nx±ext, ay±ext] 的对称盒算弧线碰撞，文字记号（tr）实际向右
// 占 14px、上沿 ay-6，横向让位时会误判「已让开」而仍压住弧（seed 18293）。
struct ArtBox { int x1, x2, y1, y2; };   // y1/y2 相对 ay

std::vector<ArtBox> artBoxes(const SvgNote& n, int nx, int dx = 0) {
    std::vector<ArtBox> out;
    if (n.rest || n.articulations.empty()) return out;
    const int cnt = (int)n.articulations.size();
    const int start = nx + dx - ((cnt - 1) * 14) / 2;
    for (int i = 0; i < cnt; ++i) {
        const std::string& name = n.articulations[i];
        const int cx = start + i * 14;
        if (name == "staccato") out.push_back({cx - 2, cx + 2, -2, 2});
        else if (name == "tenuto") out.push_back({cx - 6, cx + 6, -1, 1});
        else if (name == "staccatissimo") out.push_back({cx - 3, cx + 3, -4, 4});
        else if (name == "accent" || name == "strong-accent" ||
                 name == "marcato") out.push_back({cx - 5, cx + 5, -4, 4});
        else {
            const std::string& shown = (name == "trill-mark") ? "tr" : name;
            out.push_back({cx, cx + utf8Width(shown), -6, 5});
        }
    }
    return out;
}

// 一颗音的全部记号盒要让开同侧所有弧所需的外推量（#148 真实贝塞尔 + 不动点，
// #149 精确盒 + 上限 14px + 横向让位）。记号中心 y = ny + side*(ART_GAP+push)。
int artPushNeed(const std::vector<ArcRig>& rigs, bool down, int ny,
                const std::vector<ArtBox>& boxes, int gapAmt = ART_GAP) {
    const int side = down ? -1 : 1;
    int push = 0;
    for (int pass = 0; pass < 16; ++pass) {
      const int before = push;
      for (const auto& b : boxes) {
        for (const auto& a : rigs) {
          // #155：不按 a.side 过滤——低音上的上方弧可能从高音的下方演奏法
          // 记号带穿过（seed 50127：tie M340 469 Q398 455 456 469 是下方
          // 音符的 side<0 弧，却压到上方音符 side>0 的 accent）。直线按
          // 记号盒与真实弧面求交，只推真正相交的弧，不动其余素材。
          const int ax1 = std::min(a.x1, a.x2), ax2 = std::max(a.x1, a.x2);
          if (b.x2 < ax1 || b.x1 > ax2) continue;
          const int agap = a.tie ? TIE_GAP : SLUR_GAP;
          const int arch = a.tie ? TIE_ARCH : SLUR_ARCH;
          const double xl = std::max((double)ax1, (double)b.x1);
          const double xr = std::min((double)ax2, (double)b.x2);
          if (xl > xr) continue;
          double yLo = 0.0, yHi = 0.0;
          arcYExtent(a, xl, xr, agap, arch, &yLo, &yHi);
          const double ay = ny + side * (gapAmt + push);
          if (ay + b.y2 < yLo || ay + b.y1 > yHi) continue;
          const double need = (side > 0)
              ? std::ceil(yHi - ny - gapAmt - b.y1 + 3.0)
              : std::ceil(ny - yLo - gapAmt + b.y2 + 3.0);
          if (need > 0 && (int)need > push) push = (int)need;
        }
      }
      if (push == before) break;
    }
    return push;
}

// 演奏法记号因同侧弧线外推的量（#142，#147 提成共用函数）：绘制、块底预算
// （staffLowestInk）与块顶预算（staffUpInk）共用这一把尺子。旧版只在绘制里
// 算外推，块高预算仍按未外推的 ART_GAP+ext，低音谱表下方带弧线的 trill-mark
// 会被推出块底（seed 18010：墨迹 384 > 块底 380）。
// #148：外推量按同谱表所有弧的真实几何（斜率 + x 范围 + 弧高）算，而不是
// 一律按弧顶半高 ARCH/2——水平弧顶恰在中段，ARCH/2 够；斜弧（起止符头不
// 同高）的弧顶偏到高的一侧、整条呈斜线，记号落在沿段上弧面已离两端余量
// 很远，还按 ARCH/2 会少推（seed 18095：accent 底 820、tie 在 x=243 处
// y=819.25）。x 优先取弧的 stop 端（就是这颗音自己的弧端），否则才用 open
// 端的已知端点。gapAmt 给块顶预算用（按系统已撑开的谱表间距算，不能按
// 缺省 0 的谱表偏移外推，否则 xml_structure 外部 LRC 的注记会被多抬 32px）。
int artPushFor(const SvgNote& n, bool down, int /*ext*/, int nx, int ny,
               const std::vector<ArcRig>& rigs, int gapAmt = ART_GAP,
               int* dxOut = nullptr) {
    if (n.rest || n.articulations.empty()) {
        if (dxOut) *dxOut = 0;
        return 0;
    }
    const int p0 = artPushNeed(rigs, down, ny, artBoxes(n, nx), gapAmt);
    if (dxOut) *dxOut = 0;
    if (p0 <= ART_PUSH_MAX) return p0;
    // #149：叠置的邻音弧（和弦各声部各带一条 tie）会把记号一路推到 30px 以外
    //（seed 18293：trill-mark 中心 dy=32），视觉上脱离本音。改为按 |dx| 递增
    // 试小幅横向让位（先左后右），取第一处纵向外推 <= ART_PUSH_MAX 的位置。
    for (int d = ART_SHIFT_STEP; d <= ART_SHIFT_MAX; d += ART_SHIFT_STEP) {
        for (int sgn : {-1, 1}) {
            const int dx = sgn * d;
            const int p = artPushNeed(rigs, down, ny,
                                      artBoxes(n, nx, dx), gapAmt);
            if (p <= ART_PUSH_MAX) {
                if (dxOut) *dxOut = dx;
                return p;
            }
        }
    }
    return p0;   // 无解时保留原最小碰撞外推，不凭空截断
}

// 一小节每颗音的 #142 外推量（#147；#148 改按同谱表全部弧的几何算）：
// 与 staffLowestInk / staffUpInk 用同一套 nxv 与 planBeams 口径算出符干
// 方向，供块高预算与绘制共用。gapAmt 见 artPushFor。
std::vector<int> planArtPush(
    const SvgMeasure& m,
    const std::map<int, std::vector<ArcRig>>& rigsByStaff, int gap) {
    std::vector<int> out(m.notes.size(), 0);
    const long total = measureTicks(m);
    const int usable = MEAS_W - 110;
    std::map<int, long> pen, lastX;
    std::vector<int> nxv(m.notes.size());
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const auto& n = m.notes[ni];
        int nx = 96;
        if (n.chord) {
            auto li = lastX.find(n.voice);
            if (li != lastX.end()) nx = li->second;
        } else {
            nx = 96 + (int)(pen[n.voice] * usable / total);
            pen[n.voice] += n.duration;
            lastX[n.voice] = nx;
        }
        nxv[ni] = nx;
    }
    // #159：跨谱表弧合并进视野（同小节全部谱表，y 无需换算）。
    const std::vector<ArcRig> mergedRigs = mergeStaffRigs(rigsByStaff);
    // #164：符干方向必须与绘制侧（beamPlan.dir）同源。旧版只看单音
    // stemDown(ny, staffOff)，连梁把整组符干统一翻向时（如 B4/E4 组被
    // 拉到朝上），预算侧仍按单音方向把记号算到反侧：外推量取自另一侧的
    // 弧线，再被 staffLowestInk / staffUpInk 当作本侧记号墨迹，把谱表间
    // 距/块高多撑 2px（极端形状探针 seed 59351：B4 八分音符带 accent，
    // 单音向下（朝下）、连梁后朝上，预算推 12 → lowest 52 vs 判据 50，
    // gap 73 vs 71，整系统 442 项坐标偏 2px）。绘制侧一直按 beam 方向
    // 重算，故只是预算与画笔不同源，不是画错。
    const SvgBeamPlan bp = planBeams(m, nxv, 0, gap);
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const SvgNote& n = m.notes[ni];
        const int staffOff = (std::max(1, n.staff) - 1) * gap;
        // rigs 的 y 相对 yTop（含谱表偏移），故这里也要含 staffOff，
        // 与绘制侧的 nyRel 同量纲（否则第二谱表整体差一个 gap）。
        // #159：跨谱表弧合并进视野（同小节全部谱表，y 无需换算）。
        const int ny = noteY(m, n, staffOff);
        const bool down = bp.dir[ni] ? (bp.dir[ni] > 0) : stemDown(ny, staffOff);
        out[ni] = artPushFor(n, down, articExtent(n.articulations),
                             nxv[ni], ny, mergedRigs);
    }
    return out;
}

// 谱表下方最低墨迹（相对本谱表顶线 staffY，v1.320.0）：与 drawNote 同一
// 口径——符头下缘 +5、下方加线 +1、朝下符干末端 +1（含连梁统一后的梁线）。
// 只用于歌词基线避让，不改任何音符/加线/符干坐标；gap=0、yTop=0 时所有值
// 都相对各自谱表顶线，跨谱表互不影响。
// artPush 为 #142/#147 的同侧弧线外推量（按音符下标），与 drawNote 同源。
std::map<int, int> staffLowestInk(const SvgMeasure& m, int gap,
                                  const std::vector<int>& artPush = {}) {
    const long total = measureTicks(m);
    const int usable = MEAS_W - 110;
    std::map<int, long> pen, lastX;
    std::vector<int> nxv(m.notes.size());
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const auto& n = m.notes[ni];
        int nx = 96;
        if (n.chord) {
            auto li = lastX.find(n.voice);
            if (li != lastX.end()) nx = li->second;
        } else {
            nx = 96 + (int)(pen[n.voice] * usable / total);
            pen[n.voice] += n.duration;
            lastX[n.voice] = nx;
        }
        nxv[ni] = nx;
    }
    const SvgBeamPlan bp = planBeams(m, nxv, 0, gap);
    std::map<int, int> out;
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const SvgNote& n = m.notes[ni];
        const int st = std::max(1, n.staff);
        const int ny = noteY(m, n, 0);
        int bot = 0;
        if (!n.rest) {
            bot = std::max(bot, ny + 5);
            if (ny >= 50) {
                const int lastLedger = 50 + ((ny - 50) / LINE_STEP) * LINE_STEP;
                bot = std::max(bot, lastLedger + 1);
            }
            const bool down = bp.dir[ni] ? (bp.dir[ni] > 0) : stemDown(ny, 0);
            if (n.type != "whole") {
                const int tip = bp.tipY[ni] ? bp.tipY[ni]
                                            : ny + (down ? BEAM_STEM : -BEAM_STEM);
                if (down) bot = std::max(bot, tip + 1);
            }
            // 演奏法记号落符头下方（符干朝上）时也是墨迹（#142/#147）
            if (!down && !n.articulations.empty()) {
                const int ap = ni < artPush.size() ? artPush[ni] : 0;
                bot = std::max(bot, ny + ART_GAP + ap +
                                    articExtent(n.articulations));
            }
        }
        out[st] = std::max(out[st], bot);
    }
    return out;
}

// 一段越出谱表顶线的墨迹（#138）：x 为相对小节左缘的区间，top 为相对
// 本谱表顶线的上缘（越负越靠上）。
struct UpInk {
    int x1, x2, top;
};

// 谱表上方墨迹（相对本谱表顶线 staffY，v1.326.0 / #138）：staffLowestInk
// 的镜像——符头上缘 -5、上方加线 -1、朝上符干 -1（连梁统一后的梁线按
// planBeams 的 tipY 取）。每一音在 x±10 这一列里取全列最高（最小）的 top，
// 因为朝上符干从符头一路竖到顶线以上，光看末端会漏掉它穿过歌词带那一截。
//
// 只收 top < 0 的列（越过本谱表顶线）逐列返回；调用方再按 x 区间与上一
// 谱表的歌词字盒逐对求交，只对真交叠的列撑 gap——不能拿整谱表最高的
// 一个点去一刀切。注意这里必须用「相对顶线」的 top，不能掺 planBeams
// 的 tipY（那是带 staffY 的绝对值）：调用方会把 gap 当成下谱表顶线，
// 而 gap 恰好是跨谱表避让要改的量，掺进来就互相咬着（实测会把
// grand_lyric.mid 的 gap 从 71 连撑到 90）。planBeams 的 tipY 只取相对
// 部分：dir 与 tipY - staffY，再叠加到 0 上。
std::vector<UpInk> staffUpInk(const SvgMeasure& m, int staff,
                              const std::vector<int>& artPush = {}) {
    const long total = measureTicks(m);
    const int usable = MEAS_W - 110;
    std::map<int, long> pen, lastX;
    std::vector<int> nxv(m.notes.size());
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const auto& n = m.notes[ni];
        int nx = 96;
        if (n.chord) {
            auto li = lastX.find(n.voice);
            if (li != lastX.end()) nx = li->second;
        } else {
            nx = 96 + (int)(pen[n.voice] * usable / total);
            pen[n.voice] += n.duration;
            lastX[n.voice] = nx;
        }
        nxv[ni] = nx;
    }
    const SvgBeamPlan bp = planBeams(m, nxv, 0, 0);
    std::vector<UpInk> out;
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const SvgNote& n = m.notes[ni];
        if (n.rest) continue;
        // 只看下一行谱表自己的音：同一小节里两行谱表的音都在 m.notes 里，
        // 不滤会把本行（如第 1 小节高音谱表）的朝上符干当成「下一行」，把
        // 根本没交叠的素材（grand_lyric.mid 默认歌词）的 gap 撑开。
        if (std::max(1, n.staff) != staff) continue;
        const int ny = noteY(m, n, 0);
        const int nx = nxv[ni];
        int colTop = ny - 5;                        // 符头上缘
        if (ny <= -LINE_STEP)                       // 上方加线（x±10）
            colTop = std::min(colTop, -LINE_STEP - 1);
        const bool down = bp.dir[ni] ? (bp.dir[ni] > 0) : stemDown(ny, 0);
        if (n.type != "whole") {
            if (!down) {
                // planBeams 以 yTop=0、gap=0 调，tipY 已是相对顶线的量。
                const int tip = bp.tipY[ni] ? bp.tipY[ni] : ny - BEAM_STEM;
                colTop = std::min(colTop, tip - 1);
            }
        }
        // 演奏法记号落符头上方（符干朝下）时也是墨迹（#142/#147）
        if (down && !n.articulations.empty()) {
            const int ap = ni < artPush.size() ? artPush[ni] : 0;
            colTop = std::min(colTop, ny - ART_GAP - ap -
                                        articExtent(n.articulations));
        }
        if (colTop < 0) out.push_back(UpInk{nx - 10, nx + 10, colTop});
    }
    return out;
}

// 谱表下方墨迹列（#154）：staffUpInk 的向下镜像，x 相对小节左缘、bot 相对
// 本谱表顶线。按判据 system_top_errors 的四类墨迹盒同口径逐类取——符头
// [nx±6, ny+5]、下方加线 [nx±10, lastLedger+1]、朝下符干 [nx+5..nx+7,
// tip+1]、下方演奏法记号按 artBoxes 的真实盒。只用于「下一 part 的注记带
// 不得压住上一 part 底部谱表向下伸出的墨迹」跨声部避让，不改任何音符坐标。
struct DownInk {
    int x1, x2, bot;
};
std::vector<DownInk> staffDownInk(const SvgMeasure& m, int staff,
                                  const std::vector<int>& artPush = {}) {
    const long total = measureTicks(m);
    const int usable = MEAS_W - 110;
    std::map<int, long> pen, lastX;
    std::vector<int> nxv(m.notes.size());
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const auto& n = m.notes[ni];
        int nx = 96;
        if (n.chord) {
            auto li = lastX.find(n.voice);
            if (li != lastX.end()) nx = li->second;
        } else {
            nx = 96 + (int)(pen[n.voice] * usable / total);
            pen[n.voice] += n.duration;
            lastX[n.voice] = nx;
        }
        nxv[ni] = nx;
    }
    const SvgBeamPlan bp = planBeams(m, nxv, 0, 0);
    std::vector<DownInk> out;
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const SvgNote& n = m.notes[ni];
        if (n.rest || std::max(1, n.staff) != staff) continue;
        const int ny = noteY(m, n, 0);
        const int nx = nxv[ni];
        out.push_back(DownInk{nx - 6, nx + 6, ny + 5});
        if (ny >= 50) {
            const int lastLedger = 50 + ((ny - 50) / LINE_STEP) * LINE_STEP;
            out.push_back(DownInk{nx - 10, nx + 10, lastLedger + 1});
        }
        const bool down = bp.dir[ni] ? (bp.dir[ni] > 0) : stemDown(ny, 0);
        if (n.type != "whole" && down) {
            const int tip = bp.tipY[ni] ? bp.tipY[ni] : ny + BEAM_STEM;
            out.push_back(DownInk{nx + 5, nx + 7, tip + 1});
        }
        if (!down && !n.articulations.empty()) {
            const int ap = ni < artPush.size() ? artPush[ni] : 0;
            const int ay = ny + ART_GAP + ap;
            for (const auto& b : artBoxes(n, nx))
                out.push_back(DownInk{b.x1, b.x2, ay + b.y2});
        }
    }
    return out;
}

// 一段歌词的字盒（相对小节左缘的 x 区间 + 视觉行号，v1.326.0 / #138）：
// 复刻 drawLyrics → placeLyric 的落位（右移避让 / 右缘截断 / 换行），
// 给跨谱表避让提供「这一行的字到底占多宽」。返回 (x1, x2, row)。
struct LyricBox {
    int x1, x2, row, staff;
};
std::vector<LyricBox> lyricBoxes(const SvgMeasure& m, int measureLeft) {
    const long total = measureTicks(m);
    const int usable = MEAS_W - 110;
    const int right = measureLeft + MEAS_W - 2;
    const int maxLeft = right - LYRIC_MAX;
    std::map<int, long> pen, lastX;
    std::vector<int> nxv(m.notes.size());
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const auto& n = m.notes[ni];
        int nx = measureLeft + 96;
        if (n.chord) {
            auto li = lastX.find(n.voice);
            if (li != lastX.end()) nx = li->second;
        } else {
            nx = measureLeft + 96 + (int)(pen[n.voice] * usable / total);
            pen[n.voice] += n.duration;
            lastX[n.voice] = nx;
        }
        nxv[ni] = nx;
    }
    std::vector<LyricBox> out;
    std::map<int, std::vector<std::pair<int, int>>> ranges;
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const SvgNote& n = m.notes[ni];
        const int st = std::max(1, n.staff);
        for (const auto& ly : n.lyrics) {
            const bool dash = ly.text.empty() && ly.extend;
            const int lx0 = nxv[ni] - (dash ? 4 : 6);
            LyricSlot sl;
            bool placed = false;
            for (int shift = 0; shift <= 32; ++shift) {
                if (placeLyric(ly.text, dash, lx0, measureLeft,
                               st * 100 + ly.row + shift, ranges, sl)) {
                    sl.row = ly.row + shift;
                    placed = true;
                    break;
                }
            }
            if (!placed) sl = LyricSlot{lx0, 0, ly.row, ""};
            ranges[st * 100 + sl.row].push_back(
                std::make_pair(sl.lx, sl.lx + sl.w));
            out.push_back(LyricBox{sl.lx, sl.lx + sl.w, sl.row, st});
        }
    }
    return out;
}

// 本小节该谱表最多有几行歌词（按 <lyric number> 首次出现顺序分行，与
// buildScore 的 ly.row 同口径）。用于撑开下方空间，避免末行压到下一行谱表。
// 预排每小节各谱表的歌词视觉行数（#133）：复用 placeLyric 与 render 相同的
// nxv 公式，把溢出换行算进系统行高，避免换行后的歌词压到下一系统。
std::map<int, int> lyricVisualRows(const SvgMeasure& m, int measureLeft) {
    const long total = measureTicks(m);
    const int usable = MEAS_W - 110;
    std::vector<int> nxv(m.notes.size());
    std::map<int, long> pen, lastX;
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const auto& n = m.notes[ni];
        int nx = measureLeft + 96;
        if (n.chord) {
            auto li = lastX.find(n.voice);
            if (li != lastX.end()) nx = li->second;
        } else {
            nx = measureLeft + 96 + (int)(pen[n.voice] * usable / total);
            pen[n.voice] += n.duration;
            lastX[n.voice] = nx;
        }
        nxv[ni] = nx;
    }
    std::map<int, std::vector<std::pair<int, int>>> ranges;
    std::map<int, int> rows;
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const auto& n = m.notes[ni];
        for (const auto& ly : n.lyrics) {
            const bool dash = ly.text.empty() && ly.extend;
            const int lx0 = nxv[ni] - (dash ? 4 : 6);
            LyricSlot sl;
            const int st = std::max(1, n.staff);
            for (int shift = 0; shift <= 32; ++shift) {
                if (placeLyric(ly.text, dash, lx0, measureLeft,
                               st * 100 + ly.row + shift, ranges, sl)) {
                    sl.row = ly.row + shift;
                    break;
                }
            }
            rows[st] = std::max(rows[st], sl.row + 1);
            ranges[st * 100 + sl.row].push_back(
                std::make_pair(sl.lx, sl.lx + sl.w));
        }
    }
    return rows;
}

int maxLyricRows(const SvgMeasure& m, int staff) {
    std::map<int, int> verseRow;
    int mx = 0;
    for (const auto& n : m.notes) {
        if (std::max(1, n.staff) != staff) continue;
        for (const auto& ly : n.lyrics) {
            if (ly.text.empty() && !ly.extend) continue;
            if (!verseRow.count(ly.number)) verseRow[ly.number] = (int)verseRow.size();
            mx = std::max(mx, verseRow[ly.number] + 1);
        }
    }
    return mx;
}

// 音符几何（#141）：绘制与弧线预排共用，避免两处各算一次 x / y。
// nyRel 是相对本谱表顶线（yTop=0）的 y，绘制时直接加 yTop。
struct SvgNoteGeom {
    std::vector<int> nxv;   // 绝对 x
    std::vector<int> nyRel; // 相对 yTop 的 y
};
SvgNoteGeom planNoteGeom(const SvgMeasure& m, int x, int gap) {
    const long total = measureTicks(m);
    const int usable = MEAS_W - 110;
    std::map<int, long> pen, lastX;
    SvgNoteGeom g;
    g.nxv.resize(m.notes.size());
    g.nyRel.resize(m.notes.size());
    for (size_t ni = 0; ni < m.notes.size(); ++ni) {
        const SvgNote& n = m.notes[ni];
        int nx = x + 96;
        if (n.chord) {
            auto li = lastX.find(n.voice);
            if (li != lastX.end()) nx = li->second;
        } else {
            nx = x + 96 + (int)(pen[n.voice] * usable / total);
            pen[n.voice] += n.duration;
            lastX[n.voice] = nx;
        }
        g.nxv[ni] = nx;
        g.nyRel[ni] = noteY(m, n, (std::max(1, n.staff) - 1) * gap);
    }
    return g;
}

ArcPlan planArcs(const std::vector<SvgPart>& parts,
                 const std::vector<std::vector<int>>& staffGapSys) {
    const int systems = (int)staffGapSys.size();
    ArcPlan plan;
    plan.notes.resize(systems);
    plan.tail.resize(systems);
    // 未闭合弧按 part 跨谱行保留（与绘制循环旧口径一致）。
    std::vector<std::map<std::pair<int, int>, SvgSlurOpen>> slurOpen(parts.size());
    std::vector<std::map<std::string, SvgSlurOpen>> tieOpen(parts.size());
    // #148：跨小节延音线的「续接段」也登记到目标音符上（旧版只在行尾/行首
    // 画 tail，目标音符的 ArcEvent 里看不到它，演奏法外推与注记碰撞判据都
    // 不知道下一小节还有一段弧压过来）。这里按 (pi, sys, col) 记下本小节
    // 末未闭合的 tie，下一小节的首个音轮到谁配对就在谁的 evs 里补一条 stop。
    // key 用 tieKey(voice|number|staff|step|alter|octave) 与 tieOpen 同口径。
    // 存 (已跨界次数, open)：跨界次数 >= 1 表示从上一系统行续过来的 tie。
    // 行尾登记时上一行的 lx 是 edgeX（≈988），若不重设为本行左端，续接段
    // 会带 x1 > x2 的反序（下一系统行头只重定位 tieOpen，不管 pending），
    // arcUpInk 会把反序弧当成横跨整行 → sysTopInk 暴涨 → 注记整组下压
    // （#148，xml_structure 外部 LRC 16 处回归）。
    std::vector<std::vector<std::map<std::string, std::pair<int, SvgSlurOpen>>>>
        tiePending(parts.size(),
                   std::vector<std::map<std::string, std::pair<int, SvgSlurOpen>>>(
                       systems * BARS_PER_SYSTEM));
    for (int sys = 0; sys < systems; ++sys) {
        plan.notes[sys].resize(parts.size());
        plan.tail[sys].resize(parts.size());
        for (size_t pi = 0; pi < parts.size(); ++pi) {
            const SvgPart& p = parts[pi];
            const int gap = staffGapSys[sys][pi];
            plan.notes[sys][pi].resize(BARS_PER_SYSTEM);
            auto& slurs = slurOpen[pi];
            auto& ties = tieOpen[pi];
            // 跨谱行续接（相对 yTop）：新行左端起，高度按相对本谱表顶线的 relY。
            for (auto& kv : slurs) {
                const int syNew = (kv.second.staff - 1) * gap;
                kv.second.lx = LEFT + LABEL + 96 - SLUR_EDGE;
                kv.second.ly = syNew + kv.second.relY;
            }
            for (auto& kv : ties) {
                const int syNew = (kv.second.staff - 1) * gap;
                kv.second.lx = LEFT + LABEL + 96 - TIE_EDGE;
                kv.second.ly = syNew + kv.second.relY;
            }
            for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                const int mi = sys * BARS_PER_SYSTEM + col;
                if (mi >= (int)p.measures.size()) continue;
                const SvgMeasure& m = p.measures[mi];
                const int x = LEFT + LABEL + col * MEAS_W;
                const SvgNoteGeom g = planNoteGeom(m, x, gap);
                plan.notes[sys][pi][col].resize(m.notes.size());
                for (size_t ni = 0; ni < m.notes.size(); ++ni) {
                    const SvgNote& n = m.notes[ni];
                    const int nx = g.nxv[ni], ny = g.nyRel[ni];
                    const int sy = (std::max(1, n.staff) - 1) * gap;
                    auto& evs = plan.notes[sys][pi][col][ni];
                    auto& pend = tiePending[pi][sys * BARS_PER_SYSTEM + col];
                    for (const auto& tv : n.ties) {
                        if (tv.type != "stop") continue;
                        auto it = ties.find(tieKey(n, tv.number));
                        if (it == ties.end()) continue;
                        ArcEvent e; e.tie = true; e.stop = true; e.number = tv.number;
                        e.x1 = it->second.lx; e.y1 = it->second.ly;
                        e.x2 = nx; e.y2 = ny; e.side = it->second.side;
                        e.staff = std::max(it->second.staff, std::max(1, n.staff));
                        evs.push_back(e);
                        ties.erase(it);
                        pend.erase(tieKey(n, tv.number));
                    }
                    // #148：上一小节（或上一系统行）未闭合延音线在本音位置的续接段
                    // 也登记成 stop 事件——外推与注记避让要看到它。只有本音是
                    // 该 tie 的首个配对候选（tieKey 命中且本音有该音的 stop），
                    // 才唯一点名一次：用 pending 删键保证每小节最多一条。
                    for (const auto& tv : n.ties) {
                        if (tv.type != "stop") continue;
                        auto pit = pend.find(tieKey(n, tv.number));
                        if (pit == pend.end()) continue;
                        ArcEvent e; e.tie = true; e.stop = true; e.number = tv.number;
                        // x1/y1 相对 yTop；pit 的 ly 已是相对 yTop 的量。
                        // 跨界续接（first>0）时 lx 仍是上一行的 edgeX，重设成
                        // 本小节左端（与行头重定位同式），别让它 x1 >= x2。
                        e.x1 = pit->second.second.lx; e.y1 = pit->second.second.ly;
                        if (pit->second.first > 0 && e.x1 >= nx)
                            e.x1 = LEFT + LABEL + col * MEAS_W + 96 - TIE_EDGE;
                        e.x2 = nx; e.y2 = ny; e.side = pit->second.second.side;
                        e.staff = std::max(pit->second.second.staff, std::max(1, n.staff));
                        evs.push_back(e);
                        pend.erase(pit);
                    }
                    for (const auto& tv : n.ties) {
                        if (tv.type != "start") continue;
                        ArcEvent e; e.tie = true; e.stop = false; e.number = tv.number;
                        e.open.side = slurSide(n, tv.placement, ny, sy);
                        e.open.staff = std::max(1, n.staff);
                        e.staff = e.open.staff;
                        e.open.lx = nx; e.open.ly = ny; e.open.relY = ny - sy;
                        evs.push_back(e);
                        ties[tieKey(n, tv.number)] = e.open;
                    }
                    for (const auto& sv : n.slurs) {
                        if (sv.type != "stop") continue;
                        auto it = slurs.find(std::make_pair(n.voice, sv.number));
                        if (it == slurs.end()) continue;
                        ArcEvent e; e.tie = false; e.stop = true; e.number = sv.number;
                        e.x1 = it->second.lx; e.y1 = it->second.ly;
                        e.x2 = nx; e.y2 = ny; e.side = it->second.side;
                        e.staff = std::max(it->second.staff, std::max(1, n.staff));
                        evs.push_back(e);
                        slurs.erase(it);
                    }
                    for (const auto& sv : n.slurs) {
                        if (sv.type != "start") continue;
                        ArcEvent e; e.tie = false; e.stop = false; e.number = sv.number;
                        e.open.side = slurSide(n, sv.placement, ny, sy);
                        e.open.staff = std::max(1, n.staff);
                        e.staff = e.open.staff;
                        e.open.lx = nx; e.open.ly = ny; e.open.relY = ny - sy;
                        evs.push_back(e);
                        slurs[std::make_pair(n.voice, sv.number)] = e.open;
                    }
                }
            }
            int colsHere = (int)p.measures.size() - sys * BARS_PER_SYSTEM;
            if (colsHere > BARS_PER_SYSTEM) colsHere = BARS_PER_SYSTEM;
            if (colsHere > 0) {
                const int edgeX = LEFT + LABEL + colsHere * MEAS_W - SLUR_EDGE;
                for (auto& kv : slurs) {
                    ArcEvent e; e.tie = false; e.stop = true;
                    e.x1 = kv.second.lx; e.y1 = kv.second.ly;
                    e.x2 = edgeX; e.y2 = kv.second.ly; e.side = kv.second.side;
                    e.staff = kv.second.staff;
                    plan.tail[sys][pi].push_back(e);
                    kv.second.lx = edgeX;
                    kv.second.relY = kv.second.ly - (kv.second.staff - 1) * gap;
                }
                for (auto& kv : ties) {
                    ArcEvent e; e.tie = true; e.stop = true;
                    e.x1 = kv.second.lx; e.y1 = kv.second.ly;
                    e.x2 = edgeX; e.y2 = kv.second.ly; e.side = kv.second.side;
                    e.staff = kv.second.staff;
                    plan.tail[sys][pi].push_back(e);
                    // #148：行尾 tail 段的右端（edgeX）就是下一行左端续接段
                    // 的起点；跨界 pending 的 x1 也随之而定，高度按 relY 换算。
                    if (sys * BARS_PER_SYSTEM + colsHere < systems * BARS_PER_SYSTEM) {
                        SvgSlurOpen o = kv.second;
                        o.lx = edgeX;   // 高度 ly 保持相对 yTop
                        auto& slot = tiePending[pi][sys * BARS_PER_SYSTEM + colsHere];
                        int crossed = 0;
                        auto oit = slot.find(kv.first);
                        if (oit != slot.end()) crossed = oit->second.first;
                        slot[kv.first] = std::make_pair(crossed + 1, o);
                    }
                    kv.second.lx = edgeX;
                    kv.second.relY = kv.second.ly - (kv.second.staff - 1) * gap;
                }
            }
        }
    }
    return plan;
}

// 弧线向上伸出的墨迹切片（#141，v1.329.0）：只对 side<0（上方）的弧，
// 沿二次贝塞尔按 t 切成 8 段、每段取最小 y（相对 yTop）；只留越过顶线
// （top<0）的段，交给系统上方避让按 x 区间逐对判，不用整条弧的包围盒
// 一刀切（#140 已证那样会误抬正常素材）。
void arcUpInk(bool tie, int x1, int y1, int x2, int y2, int side,
              std::vector<UpInk>& out) {
    if (side >= 0) return;
    const ArcGeom g = arcSegGeom(tie, x1, y1, x2, y2, side);
    const int N = 8;
    for (int i = 0; i < N; ++i) {
        const double t0 = (double)i / N, t1 = (double)(i + 1) / N;
        int xl = INT_MAX, xr = INT_MIN, top = INT_MAX;
        for (int k = 0; k <= 4; ++k) {
            const double t = t0 + (t1 - t0) * k / 4, u = 1 - t;
            const int xx = (int)std::llround(u * u * g.x1 + 2 * u * t * g.qx +
                                             t * t * g.x2);
            const int yy = (int)std::llround(u * u * g.ay + 2 * u * t * g.qy +
                                             t * t * g.by);
            xl = std::min(xl, xx); xr = std::max(xr, xx); top = std::min(top, yy);
        }
        if (top < 0) out.push_back(UpInk{xl, xr, top});
    }
}

// 向下弧线的墨迹切片（#154）：arcUpInk 的向下镜像，返回 (xl, xr, bot)，
// x 为绝对坐标、bot 相对本 part 顶谱表 yTop；供跨声部注记避让用，判据侧
// _arc_up_by_part(..., downward=True) 同口径。
void arcDownInk(bool tie, int x1, int y1, int x2, int y2, int side,
                std::vector<DownInk>& out) {
    if (side <= 0) return;
    const ArcGeom g = arcSegGeom(tie, x1, y1, x2, y2, side);
    const int N = 8;
    for (int i = 0; i < N; ++i) {
        const double t0 = (double)i / N, t1 = (double)(i + 1) / N;
        int xl = INT_MAX, xr = INT_MIN, bot = INT_MIN;
        for (int k = 0; k <= 4; ++k) {
            const double t = t0 + (t1 - t0) * k / 4, u = 1 - t;
            const int xx = (int)std::llround(u * u * g.x1 + 2 * u * t * g.qx +
                                             t * t * g.x2);
            const int yy = (int)std::llround(u * u * g.ay + 2 * u * t * g.qy +
                                             t * t * g.by);
            xl = std::min(xl, xx); xr = std::max(xr, xx); bot = std::max(bot, yy);
        }
        out.push_back(DownInk{xl, xr, bot});
    }
}

// 向下弧线的最低墨迹（#143，v1.331.0）：side>0 的弧在谱表下方，歌词带 /
// 系统块底原先只算符头/加线/符干/演奏法记号，看不到它——poly_triplet 与
// voice_trio 的外部 LRC 里有 8 个歌词字被下方延音线穿过。控制点取两端
// 更外侧再外移 ARCH，弧线最低点不超过「两端较高者 + GAP + ARCH/2」
// （凸组合上界，起止不等高时也成立，取整精确且与判据同一把尺子）；换算到
// 弧所属谱表（两端取较低谱表）相对顶线的量，并入该谱表 lowest。
int arcDownDepth(bool tie) {
    return tie ? TIE_GAP + TIE_ARCH / 2 : SLUR_GAP + SLUR_ARCH / 2;
}

std::string render(const std::vector<SvgPart>& parts) {
    int bars = 0;
    for (const auto& p : parts) bars = std::max(bars, (int)p.measures.size());
    const int systems = std::max(1, (bars + BARS_PER_SYSTEM - 1) / BARS_PER_SYSTEM);
    // 歌词基线避让预排（v1.320.0，#132）：每个系统×声部×谱表共用同一个
    // 下移量，让本系统最低的符头/加线/朝下符干与第一行歌词字顶留出
    // LYRIC_CLEAR；需要更多下方空间时只局部撑开本系统的谱表间距/块高，
    // 默认不撑开，其余谱面逐字节零回归。
    std::vector<std::vector<int>> staffGapSys(systems,
        std::vector<int>(parts.size(), STAFF_GAP));
    std::vector<std::vector<int>> partHSys(systems,
        std::vector<int>(parts.size(), PART_H));
    std::vector<std::vector<std::map<int, int>>> lyricDrop(
        systems, std::vector<std::map<int, int>>(parts.size()));
    // 向下弧线预排（#143）：先用初始间距规划一次弧线，取每个系统×part×
    // 谱表下方弧线最低墨迹（相对该谱表顶线）。同一谱表内弧线相对本谱表的
    // 深度与谱表间距无关（间距平移同时作用于符头与弧线），预排用初始 gap
    // 与最终 gap 同值，因此并入 lowest 后不会因歌词自身撑开 gap 而失效。
    const ArcPlan preArcs = planArcs(parts, staffGapSys);
    std::vector<std::vector<std::map<int, int>>> arcDown(
        systems, std::vector<std::map<int, int>>(parts.size()));
    for (int sys = 0; sys < systems; ++sys) {
        for (size_t pi = 0; pi < parts.size(); ++pi) {
            const int gap = staffGapSys[sys][pi];
            (void)gap;
            auto pushDown = [&](const ArcEvent& ev) {
                if (!ev.stop || ev.side <= 0) return;
                // #157：preArcs 用初始 STAFF_GAP 一次性规划（此时 gap 还在
                // 预排中被逐段撑大），ev.y 已含 (staff-1)*STAFF_GAP 偏移；
                // 弧随谱表整体移动，相对本谱表顶线的深度与最终 gap 无关，
                // 所以这里只减 (staff-1)*STAFF_GAP。旧版减当前 gap，一旦
                // 前面小节把 gap 撑过 64，staff≥2 的向下弧 rel 被多减
                // (staff-1)*(gap-64)，歌词避让低估弧线真实位置。
                const int rel = std::max(ev.y1, ev.y2) + arcDownDepth(ev.tie) -
                                (ev.staff - 1) * STAFF_GAP;
                auto& m = arcDown[sys][pi];
                auto it = m.find(ev.staff);
                if (it == m.end() || rel > it->second) m[ev.staff] = rel;
            };
            for (int col = 0; col < BARS_PER_SYSTEM; ++col)
                for (size_t ni = 0; ni < preArcs.notes[sys][pi][col].size(); ++ni)
                    for (const auto& ev : preArcs.notes[sys][pi][col][ni])
                        pushDown(ev);
            for (const auto& ev : preArcs.tail[sys][pi]) pushDown(ev);
        }
    }
    // 向上弧线按所属谱表切片（#155）：弧线相对本谱表顶线的形状与 staffGapSys
    // 无关（preArcs 用初始 STAFF_GAP 规划，减掉对应谱表偏移后与最终 gap 同值）。
    // 只留越过本谱表顶线（top<0）的切片，x 为绝对坐标，供跨谱表避让按 x
    // 区间逐对判——上方弧线可能越过本谱表顶线、钻进上一谱表的歌词带或下方
    // 演奏法记号带（seed 50044 / 50188 / 50104）。
    std::vector<std::vector<std::vector<std::vector<UpInk>>>> arcUpStaff(
        systems, std::vector<std::vector<std::vector<UpInk>>>(parts.size()));
    for (int sys = 0; sys < systems; ++sys) {
        for (size_t pi = 0; pi < parts.size(); ++pi) {
            int maxSt = 1;
            for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                const int mi = sys * BARS_PER_SYSTEM + col;
                if (mi < (int)parts[pi].measures.size())
                    maxSt = std::max(maxSt, parts[pi].measures[mi].staves);
            }
            arcUpStaff[sys][pi].resize(maxSt + 1);
            auto addUp = [&](const ArcEvent& ev) {
                if (!ev.stop || ev.side >= 0 || ev.staff < 1) return;
                const ArcGeom g =
                    arcSegGeom(ev.tie, ev.x1, ev.y1, ev.x2, ev.y2, ev.side);
                const int off = (ev.staff - 1) * STAFF_GAP;
                const int N = 8;
                for (int i = 0; i < N; ++i) {
                    const double t0 = (double)i / N, t1 = (double)(i + 1) / N;
                    int xl = INT_MAX, xr = INT_MIN, top = INT_MAX;
                    for (int k = 0; k <= 4; ++k) {
                        const double t = t0 + (t1 - t0) * k / 4, u = 1 - t;
                        const int xx = (int)std::llround(
                            u * u * g.x1 + 2 * u * t * g.qx + t * t * g.x2);
                        const int yy = (int)std::llround(
                            u * u * g.ay + 2 * u * t * g.qy + t * t * g.by) - off;
                        xl = std::min(xl, xx);
                        xr = std::max(xr, xx);
                        top = std::min(top, yy);
                    }
                    if (top < 0)
                        arcUpStaff[sys][pi][ev.staff - 1].push_back(
                            UpInk{xl, xr, top});
                }
            };
            for (int col = 0; col < BARS_PER_SYSTEM; ++col)
                for (size_t ni = 0;
                     ni < preArcs.notes[sys][pi][col].size(); ++ni)
                    for (const auto& ev : preArcs.notes[sys][pi][col][ni])
                        addUp(ev);
            for (const auto& ev : preArcs.tail[sys][pi]) addUp(ev);
        }
    }
    // #147：演奏法记号外推量在块高预算与绘制之间共用一把尺子（artPushFor）。
    // 预算用 preArcs（外推只取 side/tie，与最终 arcs 同值），避免把被外推
    // 出去的 trill-mark 等记号留在块底/块顶之外。
    std::vector<std::vector<std::vector<std::vector<int>>>> artPushSys(systems);
    using RigTable = std::vector<std::vector<std::vector<std::map<int, std::vector<ArcRig>>>>>;
    const RigTable preRigs = buildArcRigs(preArcs, parts, systems);
    // #161：gap 被歌词/墨迹撑大后，弧线随 (staff-1)*gap 下移，跨谱表 rig
    // 与演奏法记号的碰撞关系跟着变（seed 51398：预算期 staff1 的弧贴着
    // staff2 的 accent 走横移让位、纵推 0；绘制期弧已远离，同谱表 tie 让
    // accent 纵推 12 落进上一谱表歌词带）。把「外推量 → 歌词基线 →
    // #138/#155 gap 撑开 → #139 块底 → #151/#159 跨 part 块高」整段抽成
    // solveBands，按 preRigs → midRigs（第一遍撑完的 gap 重规划弧线）→
    // drawRigs 三遍求解：推落量随 gap 单调不增，后一遍只会把前一遍的
    // 结论改小或维持，max 语义下收敛；最后一遍的 artPushSys 与绘制同源
    // （同一份 drawRigs），#140/#152/#159 的后续块吃到与画笔一致的量。
    auto solveBands = [&](const RigTable& rigsSrc) {
        for (int sys = 0; sys < systems; ++sys) {
            artPushSys[sys].resize(parts.size());
            for (size_t pi = 0; pi < parts.size(); ++pi) {
                const SvgPart& p = parts[pi];
                artPushSys[sys][pi].resize(BARS_PER_SYSTEM);
                for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                    const int mi = sys * BARS_PER_SYSTEM + col;
                    if (mi >= (int)p.measures.size()) continue;
                    artPushSys[sys][pi][col] = planArtPush(
                        p.measures[mi], rigsSrc[sys][pi][col], staffGapSys[sys][pi]);
                }
            }
        }
        for (int sys = 0; sys < systems; ++sys) {
            for (size_t pi = 0; pi < parts.size(); ++pi) {
                const SvgPart& p = parts[pi];
                std::map<int, int> lowest, rows;
                int staffCount = 1;
                for (int mi = sys * BARS_PER_SYSTEM;
                     mi < (int)p.measures.size() && mi < (sys + 1) * BARS_PER_SYSTEM; ++mi) {
                    const SvgMeasure& m = p.measures[mi];
                    staffCount = std::max(staffCount, m.staves);
                    for (const auto& kv :
                         staffLowestInk(m, 0, artPushSys[sys][pi][mi % BARS_PER_SYSTEM]))
                        lowest[kv.first] = std::max(lowest[kv.first], kv.second);
                    const auto vrows = lyricVisualRows(
                        m, LEFT + LABEL + (mi % BARS_PER_SYSTEM) * MEAS_W);
                    for (const auto& kv : vrows)
                        rows[kv.first] = std::max(rows[kv.first], kv.second);
                }
                // 向下弧线计入本系统该谱表的最低墨迹（#143）。
                for (const auto& kv : arcDown[sys][pi])
                    lowest[kv.first] = std::max(lowest[kv.first], kv.second);
                int maxStaves = 1;
                for (const auto& kv : rows) maxStaves = std::max(maxStaves, kv.first);
                for (int st = 1; st <= maxStaves; ++st) {
                    if (rows[st] <= 0) { lyricDrop[sys][pi][st] = 0; continue; }
                    const int drop = std::max(0, lowest[st] + LYRIC_CLEAR +
                                                 LYRIC_INK_TOP - LYRIC_BASE);
                    lyricDrop[sys][pi][st] = drop;
                    if (st < staffCount) {
                        const int rowsBottom = LYRIC_BASE + drop +
                            (rows[st] - 1) * LYRIC_ROW_STEP + LYRIC_INK_BOT;
                        staffGapSys[sys][pi] = std::max(staffGapSys[sys][pi],
                                                        rowsBottom + 4);
                    }
                }
                // 跨谱表避让（v1.326.0 / #138）：上一行谱表的歌词不能撞上下一行
                // 谱表**向上**伸出的墨迹（低音谱表的朝上符干 / 符头 / 上方加线）。
                // staffLowestInk 只管往下伸的那一侧，所以旧的 gap 公式对「歌词带
                // 下沿 vs 第二谱表向上墨迹」没有任何约束：grand_staff.mid 加
                // --lyrics melisma.lrc 时「五」被第二谱表 C2 的朝上符干穿过、
                // 「七」压住 G2 符头，xml_structure.mid 同形各 2 处。
                //
                // 判定必须按 x 区间逐对做（不能拿整谱表最高的一个点）：
                // grand_staff_wedge.mid / staff_switch.mid 的 gap 已由旧公式撑到
                // 71，向上墨迹（朝上符干）横向落在第 1 小节 x≈525、歌词在
                // x=450..527 末行且基线 221，两者根本没交叠；若只看「最高墨迹」
                // 会把它们的 gap 再撑到 80，导致第二谱表歌词基线整体下移 9px。
                //
                // 注意 staffCount 取本系统所有小节的 m.staves，不能用 maxStaves：
                // 后者只数「有歌词的谱表」，外部 LRC 全部词挂在第一谱表时它是 1，
                // 循环一次都不跑（修复后实测仍碰撞即此因）。
                for (int st = 1; st < staffCount; ++st) {
                    if (rows[st] <= 0) continue;
                    for (int mi = sys * BARS_PER_SYSTEM;
                         mi < (int)p.measures.size() && mi < (sys + 1) * BARS_PER_SYSTEM; ++mi) {
                        const SvgMeasure& m = p.measures[mi];
                        if (m.staves <= st) continue;
                        const int col = mi % BARS_PER_SYSTEM;
                        const int measureLeft = LEFT + LABEL + col * MEAS_W;
                        const std::vector<UpInk> up =
                            staffUpInk(m, st + 1, artPushSys[sys][pi][col]);
                        const std::vector<LyricBox> boxes = lyricBoxes(m, measureLeft);
                        for (const auto& b : boxes) {
                            if (b.staff != st) continue;
                            const int lx1 = b.x1 - measureLeft;
                            const int lx2 = b.x2 - measureLeft;
                            // #151：按本字盒自己的视觉行算带底，不再拿本谱表末行
                            // 深度一刀切（旧版 rows[st]-1 让 50005 的 row-0 字盒被
                            // 末行深度多顶 14px，方向修正后凭 1px 误撑 4px）。字盒
                            // 的 x 区间各自独立，只有该字盒所在行才与墨迹谈避让。
                            const int boxBand = LYRIC_BASE + lyricDrop[sys][pi][st] +
                                b.row * LYRIC_ROW_STEP + LYRIC_INK_BOT;
                            for (const auto& ink : up) {
                                if (lx1 >= ink.x2 || lx2 <= ink.x1) continue;   // 横向不交叠
                                // 墨迹顶 = 下谱表顶线(gap) + ink.top。歌词带底 + CLEAR
                                // 仍低于墨迹顶才不撑（#151 修正方向：旧版写成
                                // lyricBottom <= inkTopAbs + CLEAR，允许 3px 重叠仍跳过）。
                                const int inkTopAbs = staffGapSys[sys][pi] + ink.top;
                                if (boxBand + LYRIC_CLEAR <= inkTopAbs) continue;
                                staffGapSys[sys][pi] = std::max(staffGapSys[sys][pi],
                                                                boxBand + LYRIC_CLEAR - ink.top);
                            }
                        }
                        // #155：下一谱表越过顶线的上方弧线（side<0、top<0）也可能
                        // 钻进上一谱表的歌词带（seed 50044 / 50188）。弧面判据是
                        // 与歌词字盒零相交（闭区间），故只需 1px 净空，不沿用
                        // staffUpInk 的 LYRIC_CLEAR=3，避免把 1px 余量的素材多撑。
                        if (st + 1 < (int)arcUpStaff[sys][pi].size()) {
                            for (const auto& ink : arcUpStaff[sys][pi][st]) {
                                if (ink.x2 < measureLeft ||
                                    ink.x1 > measureLeft + MEAS_W) continue;
                                for (const auto& b : boxes) {
                                    if (b.staff != st) continue;
                                    // #157：弧面判据（lyric_arc_errors）是字盒与
                                    // 弧面零相交的**闭区间**——tie 终点 x 恰落在
                                    // 字盒边缘也算压住（seed 50520/50472）。旧版
                                    // 开区间把这种端点相接的组合跳过，SVG 里留
                                    // 真实相交。
                                    if (b.x1 > ink.x2 || b.x2 < ink.x1) continue;
                                    const int boxBand = LYRIC_BASE +
                                        lyricDrop[sys][pi][st] +
                                        b.row * LYRIC_ROW_STEP + LYRIC_INK_BOT;
                                    const int need = boxBand + 1 - ink.top;
                                    if (need > staffGapSys[sys][pi])
                                        staffGapSys[sys][pi] = need;
                                }
                            }
                        }
                    }
                }
                // #155：下一谱表越过顶线的上方弧线也不得压住上一谱表落在符头
                // 下方的演奏法记号（seed 50104）。与 #138 歌词避让同一把尺子：
                // 弧线按 x 区间逐对判，只对真交叠的记号盒撑 gap；记号盒用与绘制
                // 同源的 artPushFor（外推量按本遍 rigsSrc 取，#161）。
                for (int st = 1; st < staffCount; ++st) {
                    if (st + 1 >= (int)arcUpStaff[sys][pi].size() ||
                        arcUpStaff[sys][pi][st].empty()) continue;
                    for (int mi = sys * BARS_PER_SYSTEM;
                         mi < (int)p.measures.size() && mi < (sys + 1) * BARS_PER_SYSTEM; ++mi) {
                        const SvgMeasure& m = p.measures[mi];
                        if (m.staves <= st) continue;
                        const int col = mi % BARS_PER_SYSTEM;
                        const int measureLeft = LEFT + LABEL + col * MEAS_W;
                        std::vector<UpInk> local;
                        for (const auto& ink : arcUpStaff[sys][pi][st]) {
                            if (ink.x2 < measureLeft ||
                                ink.x1 > measureLeft + MEAS_W) continue;
                            local.push_back(UpInk{ink.x1, ink.x2, ink.top});
                        }
                        if (local.empty()) continue;
                        const long total = measureTicks(m);
                        const int usable = MEAS_W - 110;
                        std::map<int, long> pen, lastX;
                        std::vector<int> nxv(m.notes.size());
                        for (size_t ni = 0; ni < m.notes.size(); ++ni) {
                            const auto& n = m.notes[ni];
                            int nx = 96;
                            if (n.chord) {
                                auto li = lastX.find(n.voice);
                                if (li != lastX.end()) nx = li->second;
                            } else {
                                nx = 96 + (int)(pen[n.voice] * usable / total);
                                pen[n.voice] += n.duration;
                                lastX[n.voice] = nx;
                            }
                            nxv[ni] = nx;
                        }
                        const SvgBeamPlan bp = planBeams(m, nxv, 0, staffGapSys[sys][pi]);
                        // #159：与 planArtPush / 绘制同一把合并尺子，外推量三处
                        // 同源（此处算出的 ay 才是绘制时的真实位置）。
                        const std::vector<ArcRig> mergedRigs =
                            mergeStaffRigs(rigsSrc[sys][pi][col]);
                        for (size_t ni = 0; ni < m.notes.size(); ++ni) {
                            const auto& n = m.notes[ni];
                            if (n.rest || n.articulations.empty() ||
                                std::max(1, n.staff) != st) continue;
                            const int nx = nxv[ni];
                            const int ny = noteY(m, n, 0);
                            const bool down = bp.dir[ni] ? (bp.dir[ni] > 0)
                                                         : stemDown(ny, 0);
                            if (down) continue;   // 朝下记号才落在谱表下方
                            int artDx = 0;
                            const int artPush = artPushFor(
                                n, false, articExtent(n.articulations), nx, ny,
                                mergedRigs, ART_GAP, &artDx);
                            const int ay = ny + ART_GAP + artPush;
                            for (const auto& b :
                                 artBoxes(n, measureLeft + nx, artDx)) {
                                for (const auto& ink : local) {
                                    // #157：与 artic_arc_errors 的闭区间口径一致，
                                    // 记号盒与弧面端点相接也算压住。
                                    if (b.x1 > ink.x2 || b.x2 < ink.x1) continue;
                                    const int need = ay + b.y2 + 1 - ink.top;
                                    if (need > staffGapSys[sys][pi])
                                        staffGapSys[sys][pi] = need;
                                }
                            }
                        }
                    }
                }
                // 块高必须兜住最底下一行谱表的墨迹（#139，v1.327.0）。
                // 旧式只在「底部谱表自己有歌词且 drop>0」时才重算 part_h：
                //   * #138 撑开 gap 后底部谱表整块随 gap 下移，外部 LRC 全部词挂
                //     staff 1 时底谱表没词，part_h 仍是默认 150，低音 C2 的下加线
                //     掉到块底 190 之外（实测 y=200），压进 SYSTEM_GAP；
                //   * 极低音（pitch0 / octave_extremes / bend_octave / grand_staff_wedge）
                //     的下加线本来就超过 150 的默认块高（最多越出 65px）。
                // 现在一律按 staffCount 与底谱表真实下沿（最低墨迹、有歌词时取
                // 歌词带下沿的较大者）算一次，取 max 保留默认 PART_H 的余量。
                //
                // staffCount 而不是 maxStaves：maxStaves 只数「有歌词的谱表」，
                // 外部 LRC 下它是 1，底部谱表（staff 2）根本不在其中。
                {
                    const int bottomSt = staffCount;
                    int bottomExtent = 0;
                    auto li = lowest.find(bottomSt);
                    if (li != lowest.end()) bottomExtent = li->second;
                    if (rows[bottomSt] > 0) {
                        const int rb = LYRIC_BASE + lyricDrop[sys][pi][bottomSt] +
                            (rows[bottomSt] - 1) * LYRIC_ROW_STEP + LYRIC_INK_BOT;
                        bottomExtent = std::max(bottomExtent, rb);
                    }
                    partHSys[sys][pi] = std::max(partHSys[sys][pi],
                        20 + (staffCount - 1) * staffGapSys[sys][pi] + bottomExtent + 4);
                }
            }
        }
        // 跨声部避让（#151，v1.339.0）：上一声部的歌词带不得压住下一声部
        // 顶谱表向上伸出的墨迹（符头 / 加线 / 朝上符干 / 演奏法 / 上方弧线）。
        // #138 只处理同一 part 内的相邻谱表；part 与 part 的边界此前只有
        // part_h 的固定算式（20 + ... + 4 或 PART_H），上一 part 底部谱表的
        // 歌词带会落进下一 part 向上伸出的墨迹里（丰富随机探针 seed 50031 /
        // 50007 / 50029 共 22 处：歌词压住 tie 8 / 符干 5 / 符头 5 / 加线 4）。
        // 判定与 #138 同一把尺子：只对 x 区间真交叠、且当前 part_h 下确被压住
        // 的组合撑开；撑法是把上一 part 的块高提到 need，下一 part 及其后整体
        // 下移——没交叠或已有 LYRIC_CLEAR 余量的素材逐字节不变。
        if (parts.size() > 1) {
            // 上方弧线按 part 预排一次（相对本 part 的 yTop、含最终 gap）：
            // preArcs 用初始 STAFF_GAP 规划，弧线相对本谱表顶线的深度与 gap
            // 无关，这里把谱表偏移从 STAFF_GAP 换算到最终 gap。
            std::vector<std::vector<std::vector<UpInk>>> arcUp(
                systems, std::vector<std::vector<UpInk>>(parts.size()));
            for (int sys = 0; sys < systems; ++sys) {
                for (size_t pi = 0; pi < parts.size(); ++pi) {
                    const int gap = staffGapSys[sys][pi];
                    std::vector<UpInk> tmp;
                    auto addEv = [&](const ArcEvent& ev) {
                        if (!ev.stop || ev.side >= 0) return;
                        tmp.clear();
                        arcUpInk(ev.tie, ev.x1, ev.y1, ev.x2, ev.y2, ev.side, tmp);
                        const int off = (ev.staff - 1) * (gap - STAFF_GAP);
                        for (const auto& ink : tmp)
                            arcUp[sys][pi].push_back(
                                UpInk{ink.x1, ink.x2, ink.top + off});
                    };
                    for (int col = 0; col < BARS_PER_SYSTEM; ++col)
                        for (size_t ni = 0;
                             ni < preArcs.notes[sys][pi][col].size(); ++ni)
                            for (const auto& ev : preArcs.notes[sys][pi][col][ni])
                                addEv(ev);
                    for (const auto& ev : preArcs.tail[sys][pi]) addEv(ev);
                }
            }
            for (int sys = 0; sys < systems; ++sys) {
                for (size_t pi = 1; pi < parts.size(); ++pi) {
                    const SvgPart& prev = parts[pi - 1];
                    const SvgPart& next = parts[pi];
                    const int gapPrev = staffGapSys[sys][pi - 1];
                    const int gapNext = staffGapSys[sys][pi];
                    std::vector<UpInk> up;
                    for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                        const int mi = sys * BARS_PER_SYSTEM + col;
                        if (mi >= (int)next.measures.size()) continue;
                        const SvgMeasure& m = next.measures[mi];
                        const int mleft = LEFT + LABEL + col * MEAS_W;
                        for (int st = 1; st <= m.staves; ++st)
                            for (const auto& ink : staffUpInk(
                                     m, st, artPushSys[sys][pi][col]))
                                up.push_back(
                                    UpInk{mleft + ink.x1, mleft + ink.x2,
                                          (st - 1) * gapNext + ink.top});
                    }
                    for (const auto& ink : arcUp[sys][pi]) up.push_back(ink);
                    if (up.empty()) continue;
                    for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                        const int mi = sys * BARS_PER_SYSTEM + col;
                        if (mi >= (int)prev.measures.size()) continue;
                        const SvgMeasure& m = prev.measures[mi];
                        const int mleft = LEFT + LABEL + col * MEAS_W;
                        for (const auto& b : lyricBoxes(m, mleft)) {
                            auto di = lyricDrop[sys][pi - 1].find(b.staff);
                            const int drop =
                                di == lyricDrop[sys][pi - 1].end() ? 0 : di->second;
                            const int band = (b.staff - 1) * gapPrev + LYRIC_BASE +
                                drop + b.row * LYRIC_ROW_STEP + LYRIC_INK_BOT;
                            for (const auto& ink : up) {
                                // #157：弧面也是闭区间零相交（lyric_arc_errors），
                                // 跨声部弧线端点与字盒边缘相接同样算压住。
                                if (b.x1 > ink.x2 || b.x2 < ink.x1) continue;
                                const int need = band + LYRIC_CLEAR - ink.top;
                                if (need > partHSys[sys][pi - 1])
                                    partHSys[sys][pi - 1] = need;
                            }
                        }
                    }
                }
            }
        }
    };
    solveBands(preRigs);
    // 系统块顶必须兜住顶谱表向上伸出的墨迹（v1.328.0 / #140）：与 #139 的
    // 底沿对称，旧版只按「注记行数」算系统上方留白（可用 20 + 40 = 60px），
    // 完全没算高音谱表的上方加线 / 符头 / 朝上符干。beam_octave.mid /
    // bend_octave.mid / octave_extremes.mid 最高墨迹越过 yTop 达 150px，
    // 画布顶部负到 y=-90，被 viewBox 裁掉，还穿过 y=24/38 的注记行。
    // 用 staffUpInk（#138 的镜像尺子）按本系统已撑开的 gap 取每谱表最高
    // 上沿，换算到相对 yTop 的伸出量；默认没有越出顶线的素材全为 0，
    // 注记位置与整张谱逐字节不变。
    // 弧线计划（#141）：与绘制共用同一份配对/续接/几何，y 相对 yTop。
    ArcPlan arcs = planArcs(parts, staffGapSys);
    RigTable drawRigs = buildArcRigs(arcs, parts, systems);
    // 收敛循环（#161）：每遍按当前 gap 规划的弧线重解布局；跨谱表 rig 与
    // 演奏法的碰撞关系随 gap 变（seed 51398：预算期 staff1 的弧贴着 staff2
    // 的 accent 走横移让位、纵推 0，弧随 gap 远去后同谱表 tie 让它纵推 12
    // 落进歌词带），max 语义下只增不减，通常一两遍收敛。收口时 drawRigs
    // 与最终 gap 同源，artPushSys 与画笔一致，#140/#152/#159 的后续块与
    // 绘制吃同一份外推量。
    for (int pass = 0; pass < 4; ++pass) {
        const std::vector<std::vector<int>> gapBefore = staffGapSys;
        solveBands(drawRigs);
        if (staffGapSys == gapBefore) break;
        arcs = planArcs(parts, staffGapSys);
        drawRigs = buildArcRigs(arcs, parts, systems);
    }
    // 弧线 y 相对各自 part 的 yTop（#152）：按 (sys, pi) 分开存，不混进
    // 系统级容器。产品与判据两侧同口径——
    //   * 判「注记是否真被本 part 向上墨迹压住」只取本 (sys, pi) 的弧；
    //   * 判「本系统最高上沿」取各 part 弧顶 + 本 part 的 partOffset（统一
    //     到系统顶谱表 yTop 基准）后的最大值。
    // 旧版只建一个系统级 arcInk[sys] 并把 partOffset 烘进 top，注记抬升段
    // 再按 part 去迭代它：part 1 的弧顶（绝对位）被 part 2 的 partOffset
    // 减成 -166，令 pTop 暴涨、sysExtraForTop 误判整系统下移 137px（seed
    // 50041，v1.340.0 回归）。
    std::vector<std::vector<std::vector<UpInk>>> arcInkPi(
        systems, std::vector<std::vector<UpInk>>(parts.size()));
    for (int sys = 0; sys < systems; ++sys) {
        for (size_t pi = 0; pi < parts.size(); ++pi) {
            auto pushArc = [&](const ArcEvent& ev) {
                if (!ev.stop) return;
                arcUpInk(ev.tie, ev.x1, ev.y1, ev.x2, ev.y2,
                         ev.side, arcInkPi[sys][pi]);
            };
            for (int col = 0; col < BARS_PER_SYSTEM; ++col)
                for (size_t ni = 0; ni < arcs.notes[sys][pi][col].size(); ++ni)
                    for (const auto& ev : arcs.notes[sys][pi][col][ni])
                        pushArc(ev);
            for (const auto& ev : arcs.tail[sys][pi]) pushArc(ev);
        }
    }
    std::vector<int> sysTopInk(systems, 0);
    for (int sys = 0; sys < systems; ++sys) {
        for (size_t pi = 0; pi < parts.size(); ++pi) {
            int partOffset = 0;
            for (size_t q = 0; q < pi; ++q) partOffset += partHSys[sys][q];
            for (const auto& ink : arcInkPi[sys][pi]) {
                const int up = -(ink.top + partOffset);
                if (up > sysTopInk[sys]) sysTopInk[sys] = up;
            }
        }
        for (size_t pi = 0; pi < parts.size(); ++pi) {
            const SvgPart& p = parts[pi];
            const int gap = staffGapSys[sys][pi];
            for (int mi = sys * BARS_PER_SYSTEM;
                 mi < (int)p.measures.size() && mi < (sys + 1) * BARS_PER_SYSTEM; ++mi) {
                const SvgMeasure& m = p.measures[mi];
                for (int st = 1; st <= m.staves; ++st) {
                    for (const auto& ink : staffUpInk(
                             m, st, artPushSys[sys][pi][mi % BARS_PER_SYSTEM])) {
                        const int up = -((st - 1) * gap + ink.top);
                        if (up > sysTopInk[sys]) sysTopInk[sys] = up;
                    }
                }
            }
        }
    }
    std::vector<int> blockHSys(systems, SYSTEM_GAP), blockStart(systems, 0);
    for (int sys = 0; sys < systems; ++sys) {
        for (size_t pi = 0; pi < parts.size(); ++pi)
            blockHSys[sys] += partHSys[sys][pi];
        if (sys > 0) blockStart[sys] = blockStart[sys - 1] + blockHSys[sys - 1];
    }
    // 注记预排（v1.313.0）：每小节先按拍位落 x 并分行；系统上方行数决定
    // 该系统整体下移多少（所有 y 由 blockY 派生，一处生效）。预排与绘制
    // 共用同一份 layoutMeasure，不会各算一套。
    std::vector<std::vector<std::vector<AnnPlace>>> annPlace(parts.size());
    std::vector<int> sysRows(systems, 0);
    for (size_t pi = 0; pi < parts.size(); ++pi) {
        const SvgPart& p = parts[pi];
        annPlace[pi].resize(p.measures.size());
        for (size_t mi = 0; mi < p.measures.size(); ++mi) {
            const int rows = layoutMeasure(p.measures[mi], annPlace[pi][mi]);
            const int sys = (int)(mi / BARS_PER_SYSTEM);
            if (sys < systems) sysRows[sys] = std::max(sysRows[sys], rows);
        }
    }
    // 注记与顶谱表向上墨迹的碰撞判定（#140 / #152）：按 x 区间逐对判，
    // 只有真交叠才抬注记；抬升量改为「本 part 自身」的向上墨迹（#152：
    // 旧版用整个系统的 sysTopInk，part 1 的注记会被 part 0 的墨迹抬走
    // 反而压住自己 part 的音符——seed 50031 的 ff 被抬 40 后落到 230，
    // 压住本 part 符头/加线；seed 50037 的 p 被抬 40 压住本 part tie）。
    std::vector<std::vector<int>> annLiftPi(parts.size());
    for (size_t pi = 0; pi < parts.size(); ++pi)
        annLiftPi[pi].assign(systems, 0);
    for (int sys = 0; sys < systems; ++sys) {
        for (size_t pi = 0; pi < parts.size(); ++pi) {
            const SvgPart& p = parts[pi];
            const int gap = staffGapSys[sys][pi];
            // 本 part 在本系统的向上墨迹切片：x 绝对，top 相对本 part yTop
            std::vector<UpInk> up;
            int pTop = 0;
            for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                const int mi = sys * BARS_PER_SYSTEM + col;
                if (mi >= (int)p.measures.size()) continue;
                const SvgMeasure& m = p.measures[mi];
                const int mleft = LEFT + LABEL + col * MEAS_W;
                for (int st = 1; st <= m.staves; ++st) {
                    for (const auto& ink : staffUpInk(
                             m, st, artPushSys[sys][pi][mi % BARS_PER_SYSTEM])) {
                        const int top = (st - 1) * gap + ink.top;
                        if (top >= 0) continue;
                        up.push_back(UpInk{mleft + ink.x1, mleft + ink.x2, top});
                        if (-top > pTop) pTop = -top;
                    }
                }
            }
            // 只取本 part 自己的上方弧线（top 相对本 part yTop，与判据
            // _arc_up_by_part 同口径）；系统级容器不能拿来按 part 用。
            for (const auto& ink : arcInkPi[sys][pi]) {
                const int top = ink.top;
                if (top >= 0) continue;
                up.push_back(UpInk{ink.x1, ink.x2, top});
                if (-top > pTop) pTop = -top;
            }
            if (pTop <= 0) continue;
            for (int col = 0; col < BARS_PER_SYSTEM && !annLiftPi[pi][sys]; ++col) {
                const int mi = sys * BARS_PER_SYSTEM + col;
                if (mi >= (int)p.measures.size()) continue;
                const SvgMeasure& m = p.measures[mi];
                const int mleft = LEFT + LABEL + col * MEAS_W;
                for (const auto& pl : annPlace[pi][mi]) {
                    if (pl.row < 0) continue;
                    // 注记字盒下沿相对 yTop；上墨迹占 [top, 0]
                    const int ayBottom = -ANN_BASE - pl.row * ANN_ROW_STEP + 2;
                    const int ax1 = mleft + pl.xrel, ax2 = mleft + pl.xrel + pl.width;
                    for (const auto& ink : up) {
                        // 判据是「含端点」的闭区间相交（判据尺子 80 点采样，
                        // 端点 x=456 恰落在注记左缘 456 上）：边界相接也算压住，
                        // 故用严格 > / < 判分离（#148，seed 18041/18074）。
                        if (ax1 > ink.x2 || ax2 < ink.x1) continue;
                        if (ayBottom > ink.top) {
                            annLiftPi[pi][sys] = pTop;
                            break;
                        }
                    }
                    if (annLiftPi[pi][sys]) break;
                }
            }
        }
    }
    // 跨声部避让（#154，v1.341.0）：下一 part 的注记带不得压住上一 part
    // 底部谱表向下伸出的墨迹（符头 / 加线 / 朝下符干 / 演奏法）。#151 管的是
    // 反向（上一 part 歌词 vs 下一 part 向上墨迹），注记带此前只由
    // sysExtraForTop 在系统顶整体下移，同一系统块内 part 边界却没有避让：
    // 丰富随机探针 seed 50048 的 part1「Chorus 2」压住 part0 低音谱表的
    // 符头 / 下加线 / 符干 / 演奏法共 22 处。与 #151 同口径：逐对 x 交叠才
    // 撑，撑法是把上一 part 块高 partHSys[sys][pi-1] 提到 need，下一 part
    // 及其后整体下移；没交叠或已有 ANN_CLEAR 余量的谱面逐字节不变。
    const int ANN_CLEAR = LYRIC_CLEAR;
    for (int sys = 0; sys < systems; ++sys) {
        for (size_t pi = 1; pi < parts.size(); ++pi) {
            const SvgPart& prev = parts[pi - 1];
            const SvgPart& next = parts[pi];
            const int gapPrev = staffGapSys[sys][pi - 1];
            const int lift = annLiftPi[pi][sys];
            // 按系统聚合上一 part 的向下墨迹与向下弧线：跨小节的延音线把
            // stop 事件登记在后一小节，按列配对会漏掉前一小节的注记（seed
            // 50116）。与 staffDownInk 同基准（bot 相对上一 part 顶谱表）。
            std::vector<DownInk> down;
            auto pushDownArc = [&](const ArcEvent& ev) {
                if (!ev.stop) return;
                // #157：preArcs 的 y 按初始 STAFF_GAP 规划（含
                // (staff-1)*STAFF_GAP 偏移），而本段比较用的 staffDownInk
                // 项按最终 gapPrev 偏移；弧线随谱表移动，真实位置应换算到
                // 最终 gap。旧版直接用 64 规划的 y，gap 撑大后 staff≥2 的
                // 向下弧 bot 少 (staff-1)*(gapPrev-64)，注记避让低估
                // （seed 50517 系统 0 少 55px，注记盒真压弧线）。
                const size_t base = down.size();
                arcDownInk(ev.tie, ev.x1, ev.y1, ev.x2, ev.y2, ev.side, down);
                const int off = (ev.staff - 1) * (gapPrev - STAFF_GAP);
                for (size_t k = base; k < down.size(); ++k) down[k].bot += off;
            };
            for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                const int mi = sys * BARS_PER_SYSTEM + col;
                if (mi < (int)prev.measures.size()) {
                    const int mleft = LEFT + LABEL + col * MEAS_W;
                    for (int st = 1; st <= prev.measures[mi].staves; ++st)
                        for (const auto& ink : staffDownInk(
                                 prev.measures[mi], st,
                                 artPushSys[sys][pi - 1][col]))
                            down.push_back(DownInk{
                                mleft + ink.x1, mleft + ink.x2,
                                (st - 1) * gapPrev + ink.bot});
                }
                for (const auto& ni : preArcs.notes[sys][pi - 1][col])
                    for (const auto& ev : ni) pushDownArc(ev);
            }
            for (const auto& ev : preArcs.tail[sys][pi - 1]) pushDownArc(ev);
            if (down.empty()) continue;
            for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                const int mi = sys * BARS_PER_SYSTEM + col;
                if (mi >= (int)next.measures.size()) continue;
                const int mleft = LEFT + LABEL + col * MEAS_W;
                for (const auto& pl : annPlace[pi][mi]) {
                    if (pl.row < 0) continue;
                    const int ax1 = mleft + pl.xrel;
                    const int ax2 = ax1 + pl.width;
                    const int annTop = -ANN_BASE - pl.row * ANN_ROW_STEP - 9 - lift;
                    for (const auto& ink : down) {
                        if (ax1 > ink.x2 || ax2 < ink.x1) continue;
                        const int need = ink.bot + ANN_CLEAR - annTop;
                        if (need > partHSys[sys][pi - 1])
                            partHSys[sys][pi - 1] = need;
                    }
                }
            }
        }
    }
    // 跨声部避让（#159，v1.346.0）：上一 part 底部伸出的墨迹（符头 / 加线 /
    // 符干 / 演奏法 / 向下弧线）不得压住下一 part 顶谱表向上伸出的墨迹
    // （符头 / 加线 / 朝上符干 / 演奏法 / 上方弧线）。#151 只管上一 part 的
    // 歌词带，#154 只管下一 part 的注记带——上一 part 底谱表的**演奏法**
    // 落进下一 part 顶谱表**上挂延音线**的弧面里时，两侧都没人管（丰富
    // 随机探针 seed 50992：part0 staff2 的 accent 压住 part1 staff1 和弦
    // 上挂延音线 2 处，演奏法上方是本 part 自己的符头、纵向推不动，只有
    // 撑开 part 边界一条路）。与 #151/#154 同口径：逐对 x 交叠才撑，撑法
    // 是把上一 part 块高提到 need，下一 part 及其后整体下移；没交叠或已
    // 有 LYRIC_CLEAR 余量的素材逐字节不变。
    if (parts.size() > 1) {
        std::vector<std::vector<std::vector<UpInk>>> arcUpX(
            systems, std::vector<std::vector<UpInk>>(parts.size()));
        for (int sys = 0; sys < systems; ++sys) {
            for (size_t pi = 0; pi < parts.size(); ++pi) {
                const int gap = staffGapSys[sys][pi];
                std::vector<UpInk> tmp;
                auto addEv = [&](const ArcEvent& ev) {
                    if (!ev.stop || ev.side >= 0) return;
                    tmp.clear();
                    arcUpInk(ev.tie, ev.x1, ev.y1, ev.x2, ev.y2, ev.side, tmp);
                    const int off = (ev.staff - 1) * (gap - STAFF_GAP);
                    for (const auto& ink : tmp)
                        arcUpX[sys][pi].push_back(
                            UpInk{ink.x1, ink.x2, ink.top + off});
                };
                for (int col = 0; col < BARS_PER_SYSTEM; ++col)
                    for (size_t ni = 0;
                         ni < preArcs.notes[sys][pi][col].size(); ++ni)
                        for (const auto& ev : preArcs.notes[sys][pi][col][ni])
                            addEv(ev);
                for (const auto& ev : preArcs.tail[sys][pi]) addEv(ev);
            }
        }
        for (int sys = 0; sys < systems; ++sys) {
            for (size_t pi = 1; pi < parts.size(); ++pi) {
                const SvgPart& prev = parts[pi - 1];
                const SvgPart& next = parts[pi];
                const int gapPrev = staffGapSys[sys][pi - 1];
                const int gapNext = staffGapSys[sys][pi];
                std::vector<UpInk> up;
                for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                    const int mi = sys * BARS_PER_SYSTEM + col;
                    if (mi >= (int)next.measures.size()) continue;
                    const SvgMeasure& m = next.measures[mi];
                    const int mleft = LEFT + LABEL + col * MEAS_W;
                    for (int st = 1; st <= m.staves; ++st)
                        for (const auto& ink : staffUpInk(
                                 m, st, artPushSys[sys][pi][col]))
                            up.push_back(
                                UpInk{mleft + ink.x1, mleft + ink.x2,
                                      (st - 1) * gapNext + ink.top});
                }
                for (const auto& ink : arcUpX[sys][pi]) up.push_back(ink);
                if (up.empty()) continue;
                std::vector<DownInk> down;
                auto pushDownArc = [&](const ArcEvent& ev) {
                    if (!ev.stop) return;
                    const size_t base = down.size();
                    arcDownInk(ev.tie, ev.x1, ev.y1, ev.x2, ev.y2, ev.side,
                               down);
                    const int off = (ev.staff - 1) * (gapPrev - STAFF_GAP);
                    for (size_t k = base; k < down.size(); ++k)
                        down[k].bot += off;
                };
                for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                    const int mi = sys * BARS_PER_SYSTEM + col;
                    if (mi < (int)prev.measures.size()) {
                        const int mleft = LEFT + LABEL + col * MEAS_W;
                        for (int st = 1; st <= prev.measures[mi].staves; ++st)
                            for (const auto& ink : staffDownInk(
                                     prev.measures[mi], st,
                                     artPushSys[sys][pi - 1][col]))
                                down.push_back(DownInk{
                                    mleft + ink.x1, mleft + ink.x2,
                                    (st - 1) * gapPrev + ink.bot});
                    }
                    for (const auto& ni : preArcs.notes[sys][pi - 1][col])
                        for (const auto& ev : ni) pushDownArc(ev);
                }
                for (const auto& ev : preArcs.tail[sys][pi - 1])
                    pushDownArc(ev);
                for (const auto& din : down) {
                    for (const auto& ink : up) {
                        // #157：闭区间口径，端点相接也算压住。
                        if (din.x1 > ink.x2 || din.x2 < ink.x1) continue;
                        const int need = din.bot + LYRIC_CLEAR - ink.top;
                        if (need > partHSys[sys][pi - 1])
                            partHSys[sys][pi - 1] = need;
                    }
                }
            }
        }
    }
    for (int sys = 0; sys < systems; ++sys) {
        blockHSys[sys] = SYSTEM_GAP;
        for (size_t pi = 0; pi < parts.size(); ++pi)
            blockHSys[sys] += partHSys[sys][pi];
        if (sys > 0) blockStart[sys] = blockStart[sys - 1] + blockHSys[sys - 1];
    }
    // 每个系统下移「自身及之前各系统所需留白」之和：系统 s 的顶部离上
    // 一系统块底 = SYSTEM_GAP + 本系统所需留白，上一系统内容不会被压。
    // 注记抬升量取本系统各 part 的最大值（#152：旧版是一把系统级 annLift）。
    std::vector<int> sysShift(systems, 0);
    int extraTotal = 0;
    for (int s = 0; s < systems; ++s) {
        int lift = 0;
        for (size_t pi = 0; pi < parts.size(); ++pi)
            if (annLiftPi[pi][s] > lift) lift = annLiftPi[pi][s];
        extraTotal += sysExtraForTop(sysRows[s], sysTopInk[s], lift);
        sysShift[s] = extraTotal;
    }
    const int W = LEFT + LABEL + BARS_PER_SYSTEM * MEAS_W + LEFT;
    int blocksTotal = 0;
    for (int sys = 0; sys < systems; ++sys) blocksTotal += blockHSys[sys];
    const int H = TOP + blocksTotal + extraTotal + TOP;

    std::ostringstream o;
    o << "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
      << "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"" << W << "\" height=\""
      << H << "\" viewBox=\"0 0 " << W << " " << H << "\" role=\"img\">\n"
      << "<title>五线谱</title>\n"
      << "<rect class=\"paper\" x=\"0\" y=\"0\" width=\"" << W << "\" height=\""
      << H << "\" fill=\"#fff\"/>\n"
      << "<g class=\"score\" fill=\"#111\" stroke=\"#111\">\n";

    for (int sys = 0; sys < systems; ++sys) {
        for (size_t pi = 0; pi < parts.size(); ++pi) {
            const SvgPart& p = parts[pi];
            int partOffset = 0;
            for (size_t q = 0; q < pi; ++q) partOffset += partHSys[sys][q];
            const int gap = staffGapSys[sys][pi];
            const int blockY = TOP + blockStart[sys] + sysShift[sys] + partOffset;
            const int yTop = blockY + 20;
            label(o, "partname", LEFT, blockY + 26, fitPartName(p.name), 13);
            // 谱号 / 调号 / 拍号按乐谱惯例只在「本行首小节」以及「记号发生
            // 变化的小节」画，不能每小节重复贴一遍。游标活在本行本声部内：
            // 换行后无任何记号也要重画首小节，中途变拍号 / 变调号 / 换谱表
            // 则就地补画，缺一都会让后面小节的读谱口径失真（#87 同族）。
            bool atLineStart = true;
            int lastFifths = 0, lastBeats = 0, lastBeatType = 0;
            std::string lastClef1, lastClef2;
            bool haveHeader = false;
            for (int col = 0; col < BARS_PER_SYSTEM; ++col) {
                const int mi = sys * BARS_PER_SYSTEM + col;
                if (mi >= (int)p.measures.size()) continue;
                const SvgMeasure& m = p.measures[mi];
                const int x = LEFT + LABEL + col * MEAS_W;
                label(o, "measureno", x + 4, yTop - 8, std::to_string(m.number), 10);
                const bool header = atLineStart || !haveHeader ||
                    m.fifths != lastFifths || m.beats != lastBeats ||
                    m.beatType != lastBeatType || m.clef1 != lastClef1 ||
                    (m.staves > 1 && m.clef2 != lastClef2);

                for (int st = 1; st <= m.staves; ++st) {
                    const int sy = yTop + (st - 1) * gap;
                    for (int l = 0; l < 5; ++l)
                        line(o, "staff", x, sy + l * LINE_STEP, x + MEAS_W, sy + l * LINE_STEP);
                    if (!header) continue;
                    const std::string clef = (st == 1) ? m.clef1 : m.clef2;
                    const int cline = (st == 1) ? m.clef1Line : m.clef2Line;
                    o << "<text class=\"clef\" x=\"" << (x + 10) << "\" y=\""
                      << (sy + (cline == 4 ? 40 : 32)) << "\" font-size=\"36\">"
                      << (clef == "F" ? "&#x1D122;" : "&#x1D11E;") << "</text>\n";
                    // 大谱表两行各有自己的调号与拍号，不能只画在第一行。
                    // 调号位置还依赖本行谱号：低音谱表不能照搬高音谱表的线间（#117）。
                    drawKey(o, x + KEY_X, sy, m.fifths, clef);
                    const int tsx = x + KEY_X + std::abs(m.fifths) * KEY_STEP + KEY_TS_GAP;
                    label(o, "timesig", tsx, sy + 20, std::to_string(m.beats), 13);
                    label(o, "timesig", tsx, sy + 38, std::to_string(m.beatType), 13);
                }
                atLineStart = false;
                haveHeader = true;
                lastFifths = m.fifths; lastBeats = m.beats; lastBeatType = m.beatType;
                lastClef1 = m.clef1; lastClef2 = m.clef2;

                // 注记（和弦名 / 方向记号）：按拍位落 x、按行号向上排开；
                // 和弦名占最贴近谱表的行带，方向记号在其上（v1.313.0）。
                for (size_t ai = 0; ai < m.anns.size(); ++ai) {
                    const AnnPlace& pl = annPlace[pi][mi][ai];
                    if (pl.row < 0) continue;
                    const SvgAnn& a = m.anns[ai];
                    const int ax = x + pl.xrel;
                    // 注记排在本 part 最高墨迹之上（lift=0 时与旧版逐位相同；
                    // #152 起按 part 自身墨迹算，不再被同系统其它 part 抬走）
                    const int ay = yTop - annLiftPi[pi][sys] - ANN_BASE
                                   - pl.row * ANN_ROW_STEP;
                    if (a.kind == AnnKind::Wedge) {
                        // 渐强「<」左窄右宽、渐弱「>」左宽右窄；中轴在基线
                        // 上方 4px（与 11px 文字视觉居中），开口半高 5px。
                        const int my = ay - 4;
                        o << "<path class=\"wedge\" data-kind=\"wedge\" data-wedge=\""
                          << svgAttr(a.wedgeType) << "\" data-tick=\"" << a.tick
                          << "\" data-offset=\"" << a.offset << "\" data-row=\""
                          << pl.row << "\" data-staff=\"" << a.staff
                          << "\" fill=\"none\" d=\"";
                        if (a.wedgeType == "crescendo")
                            o << "M" << ax << " " << my << " L" << (ax + WEDGE_W)
                              << " " << (my - WEDGE_H) << " M" << ax << " " << my
                              << " L" << (ax + WEDGE_W) << " " << (my + WEDGE_H);
                        else
                            o << "M" << ax << " " << (my - WEDGE_H) << " L"
                              << (ax + WEDGE_W) << " " << my << " M" << ax << " "
                              << (my + WEDGE_H) << " L" << (ax + WEDGE_W) << " " << my;
                        o << "\"/>\n";
                    } else {
                        labelAnn(o, a.kind == AnnKind::Harmony ? "harmony" : "direction",
                                 ax, ay, a, pl.row, pl.text);
                    }
                }

                const SvgNoteGeom geom = planNoteGeom(m, x, gap);
                const std::vector<int>& nxv = geom.nxv;
                std::vector<int> nyv(m.notes.size());
                for (size_t ni = 0; ni < m.notes.size(); ++ni)
                    nyv[ni] = yTop + geom.nyRel[ni];
                std::map<int, std::vector<std::pair<int, int>>> lyricRanges;
                std::vector<int> axv;
                // 头部占位（v1.333.0，#145）：本小节若画了谱号 / 调号 / 拍号，
                // 临时记号不许退回压进头部区（track_rpn_setup.mid 第 1 小节
                // 首音 C5 偏 19px 的还原号落 x=227，压住拍号「4」）。
                // 只看「与临时记号同一谱表」的头部：大谱表两行各有自己的
                // 谱号 / 调号 / 拍号，按 staff 精确算（不做跨谱表 max，否则
                // 大谱表首音会被第一行的拍号推到 x=243 而盖住自己的符头）。
                std::vector<int> headerRightByStaff((size_t)m.staves + 1, 0);
                if (header) {
                    for (int hst = 1; hst <= m.staves; ++hst) {
                        const int hcline = (hst == 1) ? m.clef1Line : m.clef2Line;
                        int hr = x + 10 + (hcline == 4 ? 19 : 16);   // 谱号占位
                        if (m.fifths != 0)
                            hr = std::max(hr, x + KEY_X +
                                               (std::min(std::abs(m.fifths), 7) - 1) * KEY_STEP + ACC_W);
                        hr = std::max(hr, x + KEY_X + std::abs(m.fifths) * KEY_STEP +
                                          KEY_TS_GAP + timeSigWidth(m.beats, m.beatType));
                        headerRightByStaff[hst] = hr;
                    }
                }
                const std::vector<int> accv =
                    layoutAccidentals(m, nxv, nyv, axv, headerRightByStaff);
                const SvgBeamPlan beamPlan = planBeams(m, nxv, yTop, gap);
                // 弧线（延音线 / 连音线）与演奏法记号同侧时，记号推到弧线
                // 外侧（#142）：共用 artPushFor（#147），与块底/块顶预算同一
                // 把尺子。弧线在记号整个 x 范围内的最外沿不超过「端点
                // 离符头 GAP + 弧顶半高 ARCH/2」，记号内缘再留 3px，故外推
                // 量 = GAP + ARCH/2 + 3 + 记号外伸 - ART_GAP；无同侧弧线时
                // 外推量为 0，逐字节不变。
                // #159：跨谱表弧合并进视野（同小节全部谱表，y 无需换算）。
                const std::vector<ArcRig> mergedRigs =
                    mergeStaffRigs(drawRigs[sys][pi][col]);
                int artDx = 0;
                for (size_t ni = 0; ni < m.notes.size(); ++ni) {
                    const auto& n = m.notes[ni];
                    const int nx = nxv[ni];
                    const int sy = yTop + (std::max(1, n.staff) - 1) * gap;
                    const int ny = nyv[ni];
                    const int nyRel = geom.nyRel[ni];
                    const int syRel = (std::max(1, n.staff) - 1) * gap;
                    const bool down = beamPlan.dir[ni]
                        ? (beamPlan.dir[ni] > 0) : stemDown(nyRel, syRel);
                    if (n.rest) drawRest(o, n, nx, ny, sy);
                    else {
                        // #159：跨谱表弧合并进视野（同小节全部谱表）。
                        const int artPush = artPushFor(
                            n, down, articExtent(n.articulations),
                            nx - (LEFT + LABEL + col * MEAS_W), nyRel,
                            mergedRigs, ART_GAP, &artDx);
                        drawNote(o, m, n, nx, ny, sy, beamPlan.dir[ni],
                                 beamPlan.tipY[ni], artPush, artDx);
                    }
                    if (!n.rest && accv[ni] != ACC_NONE)
                        drawAccidental(o, axv[ni], ny + 5, accv[ni]);
                    drawLyrics(o, n, nx, sy, x, lyricRanges,
                               lyricDrop[sys][pi][std::max(1, n.staff)]);
                    // 弧线事件由 planArcs 按「先 stop 再 start」排好；绘制只
                    // 消费其中的 stop 段，不再另写一份配对状态机（#141）。
                    for (const auto& ev : arcs.notes[sys][pi][col][ni]) {
                        if (!ev.stop) continue;
                        if (ev.tie)
                            drawTieSeg(o, ev.x1, ev.y1 + yTop, ev.x2,
                                       ev.y2 + yTop, ev.side);
                        else
                            drawSlurSeg(o, ev.x1, ev.y1 + yTop, ev.x2,
                                        ev.y2 + yTop, ev.side);
                    }
                }
                for (const auto& sg : beamPlan.segs) {
                    o << "<line class=\"beam\" data-level=\"" << sg.level
                      << "\" data-role=\"" << sg.role << "\" x1=\"" << sg.x1
                      << "\" y1=\"" << sg.y1 << "\" x2=\"" << sg.x2
                      << "\" y2=\"" << sg.y2 << "\" stroke-width=\"4\"/>\n";
                }
                const int bottom = yTop + (m.staves - 1) * gap + 40;
                line(o, "barline", x + MEAS_W, yTop, x + MEAS_W, bottom,
                     mi + 1 == bars ? 3 : 1);
                if (mi + 1 == bars) line(o, "barline", x + MEAS_W - 5, yTop,
                                         x + MEAS_W - 5, bottom, 1);
            }
            // 行末仍未闭合的弧线：按 planArcs 计划画到本行右边界。
            for (const auto& ev : arcs.tail[sys][pi]) {
                if (ev.tie)
                    drawTieSeg(o, ev.x1, ev.y1 + yTop, ev.x2, ev.y2 + yTop,
                               ev.side);
                else
                    drawSlurSeg(o, ev.x1, ev.y1 + yTop, ev.x2, ev.y2 + yTop,
                                ev.side);
            }
        }
    }
    o << "</g>\n</svg>\n";
    return o.str();
}

} // namespace

std::string renderStaffSvg(const std::string& musicXml) {
    Node root;
    XmlReader reader(musicXml);
    if (!reader.readRoot(root)) return std::string();
    std::vector<SvgPart> parts;
    if (!buildScore(root, parts)) return std::string();
    return render(parts);
}

} // namespace m2j
