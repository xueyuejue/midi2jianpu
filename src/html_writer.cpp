// html_writer.cpp - 简谱 -> 自包含 HTML 渲染
//
// 排版坐标约定（一个音符是一列）：
//
//     ·  ·      <- 上八度点（.oct 默认 12px 高，无点时留空占位；三个点起
//                  按需撑高，见 OctSpace）
//     5  -  -   <- 数字与延音线同行（.core 用 flex row）
//     ·         <- 下八度点（.oct.low，紧贴数字下方，不会被歌词压住）
//     风        <- 歌词
//
// 早先 .note 用 flex-direction:column 却把 `-` 直接作为子元素，导致延音线
// 掉到数字下一行、整份谱子看起来像一堆方块；低八度点用 absolute 定位在
// .note 底部，有歌词时会压在字上。这两处都是纯排版问题，改用分层结构解决。
#include "midi2jianpu/html_writer.hpp"
#include "midi2jianpu/notation.hpp"
#include "midi2jianpu/version.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <map>
#include <sstream>
#include <vector>

namespace m2j {

static std::string htmlEscape(const std::string& s) {
    std::string out;
    // C0 / DEL 在 HTML 里没有意义，解析器会静默丢弃：留着只会让页面源码
    // 里多出不可见字节（旧版把轨名里的 ESC 原样写进了页眉与 <h3>）。
    // 口径与 MusicXML 一致，都走 notation 的 dropControlChars()。
    for (char c : m2j::dropControlChars(s)) {
        if (c == '<') out += "&lt;";
        else if (c == '>') out += "&gt;";
        else if (c == '&') out += "&amp;";
        else out += c;
    }
    return out;
}

// 时值 -> CSS class + 延音线条数 + 减时线条数
struct DurStyle {
    const char* cls;
    bool dotted;
    int extLines;   // 延音线数量：二分 1 条、附点二分 2 条、全音符 3 条
    int beams;      // 减时线数量：八分 1 条、十六分 2 条、三十二分 3 条
};

static DurStyle durStyleOf(double beats) {
    // 超长音（小节内不切分、拍数超过表里最大的 6 拍）：表查不到就吸附到 6 拍，
    // 把 12 拍画成 5 条延长线（6 拍）——而文本谱 durationSuffix() 用
    // lround(beats)-1 条线、MusicXML 用精确 <duration>，三端就此分叉。
    // 大拍号（12/4、16/4）整小节一个长音就会踩到。这里按文本端同口径：
    // 超过 4.5 拍（表的 4 拍档与 6 拍档中点）就走「每多一拍加一条延长线」，
    // 到多长都能精确表达；4.5 拍及以下仍走原表，既有素材一个字节不变。
    if (beats > 4.5) {
        int lines = (int)std::lround(beats) - 1;
        return {"whole", false, lines > 0 ? lines : 0, 0};
    }
    static const struct { double beats; DurStyle st; } table[] = {
        {0.125, {"thirtysecond", false, 0, 3}},
        {0.25,  {"sixteenth",    false, 0, 2}},
        {0.375, {"sixteenth",    true,  0, 2}},
        {0.5,   {"eighth",       false, 0, 1}},
        {0.75,  {"eighth",       true,  0, 1}},
        {1.0,   {"quarter",      false, 0, 0}},
        {1.5,   {"quarter",      true,  0, 0}},
        {2.0,   {"half",         false, 1, 0}},
        // 3 拍 / 6 拍在简谱里靠延音线条数表达（5 - - / 5 - - - - -），
        // 与文本谱 DUR_TABLE 的 "--" / 延长线写法一致，不画附点。
        // dotted 的语义是「需要在数字右侧补一个点」，只留给 0.375 / 0.75 / 1.5 拍。
        {3.0,   {"half",         false, 2, 0}},
        {4.0,   {"whole",        false, 3, 0}},
        {6.0,   {"whole",        false, 5, 0}},
    };
    double best = 1e9;
    DurStyle out{"quarter", false, 0, 0};
    for (auto& t : table) {
        double d = std::abs(beats - t.beats);
        if (d < best) { best = d; out = t.st; }
    }
    return out;
}

// 三连音的时值不能按普通时值表取近似值。
// 三连音八分是 1/3 拍，而时值表里最近的档位是 0.375（附点十六分），
// 于是一个「三连八分」被画成附点十六分——两条减时线外加一个附点，
// 懂简谱的人一眼就看出错。三连音的真实档位只有 1/3、1/6、1/12 拍。
static DurStyle tripletStyleOf(double beats) {
    double r = beats * 3.0;      // 1/3 拍 -> 1.0，1/6 拍 -> 0.5，1/12 拍 -> 0.25
    if (r < 0.34) return {"thirtysecond", false, 0, 3};
    if (r < 0.75) return {"sixteenth",    false, 0, 2};
    return {"eighth", false, 0, 1};
}

// 休止符的「可精确显示」档位：与 durStyleOf() 表一一对应，拍数 * 16 = units。
// 间隙不是这些档位时 durStyleOf() 只能取最近档 —— 1.75 拍画成 1.5 拍、
// 1.25 拍画成 1 拍，读者数出来的拍数凭空少 0.25。文本谱 v1.59.0 的
// exactRest 与 MusicXML v1.58.0 的 splitRestDuration() 都已精确拆段，
// HTML 是三端里唯一还按最近档近似的一端。
struct RestStep {
    long units;      // 以 1/16 拍为单位
    double beats;
};
static const RestStep kExactRestSteps[] = {
    {96, 6.0}, {64, 4.0}, {48, 3.0}, {32, 2.0}, {24, 1.5},
    {16, 1.0}, {12, 0.75}, {8, 0.5}, {6, 0.375}, {4, 0.25}, {2, 0.125},
};

// 把间隙按整数单位贪心拆成若干可精确显示的休止符。
// 返回 false 表示拆不干净（余量不足 1/8 拍、或 gap 不是 1/16 拍的整数倍），
// 调用方保留旧的最近档单列兜底 —— 与另外两端的兜底口径一致。
// 单段也返回 false：精确档素材走旧路径，逐字节不变。
// 贪心拆段，**允许余量**：余下不足 1/8 拍（2 units）时停下，把那点留成
// 看不见的洞。返回 false 表示一段都拆不出来。
static bool greedyRestBeats(long gapTicks, int division, std::vector<double>& out) {
    out.clear();
    if (gapTicks <= 0 || division <= 0) return false;
    // 先向下取整到 1/16 拍：间隙不是 1/16 拍的整数倍时（1780 tick 这种），
    // 取整掉的那一点本来也画不出来，正好留成洞。
    long long rem = (1LL * gapTicks * 16) / division;
    while (rem > 0) {
        bool picked = false;
        for (const auto& st : kExactRestSteps) {
            if (st.units <= rem) {
                out.push_back(st.beats);
                rem -= st.units;
                picked = true;
                break;
            }
        }
        if (!picked) break;          // 余量不足 1/8 拍：留洞
    }
    return !out.empty();
}

// 最近的可显示档位（拍）。与 durStyleOf() 的吸附同口径：间隙是 0.958 拍时
// 最近档是 1.0 拍，只长出 0.042 拍——这种「一列干净的休止符」比拆成
// `0_. -%%` 两列好读，误差也在 1/8 拍的记谱精度以内。
static double nearestRestBeats(long gapTicks, int division) {
    const double want = (double)gapTicks / (double)division;
    if (want <= 0) return want;
    double best = want, bestD = 1e9;
    for (const auto& st : kExactRestSteps) {
        const double d = std::fabs(want - st.beats);
        if (d < bestD) { bestD = d; best = st.beats; }
    }
    return best;
}

// 精确拆完才返回 true（余量为 0 且不止一段）。
static bool splitRestBeats(long gapTicks, int division, std::vector<double>& out) {
    if (!greedyRestBeats(gapTicks, division, out)) return false;
    double sum = 0.0;
    for (double b : out) sum += b;
    const double want = (double)gapTicks / (double)division;
    if (std::fabs(sum - want) > 1e-9) { out.clear(); return false; }
    return out.size() > 1;
}

// 八度点容器的高度预算。
//
// CSS 里 .oct 写死 12px，正好塞满两个点（5px×2 + 2px 间隙）。第三个点起
// flex 会把这些点**压扁**：五个点时（MIDI 音高 127、C 调用 `5'''''`）每个
// 点只剩 0.8px 高，画出来是一排亚像素薄片，八度记号等于被抹掉——读谱的人
// 会把高八度当成原八度唱。低声区同理（音高 0 是 `1,,,,,`）。
//
// 这里按「这一声部最多要几个点」算出容器高度，用内联 style 覆盖 CSS。
// 0/1/2 个点返回 0 = 不写 style，沿用 CSS 默认值：既有 111 份素材里最多
// 只有两个点（0 点 2668 个音、1 点 162 个、2 点 15 个），所以它们的 HTML
// 一个字节都不变，零回归不需要开任何放行表。
//
// 高度按整个声部统一取最大值，不是按行、也不是按列：.row 用
// align-items:flex-start，同一行里各列顶部对齐，只有让一行之内每一列
// （包括休止符的 0）都拿到同一个容器高度，数字才会落在同一条基线上。
struct OctSpace {
    int highPx = 0;   // .oct 的内联高度，0 = 不写 style
    int lowPx = 0;    // .oct.low 同上
};

// 5px 点 + 2px 间隙，CSS 默认 12px 够 2 个：3 点 19px / 4 点 26px / 5 点 33px
static int staffOctPx(int dots) { return dots <= 2 ? 0 : 7 * dots - 2; }

// 和弦叠写里的 tone 用更小的点（.tone .oct i 是 4px + 1px 间隙），CSS 默认
// 8px 只够 1 个点，2 个点就要 9px。与单音列同理：点的容器写死高度时，多出来
// 的点被 flex-shrink 压成看不见的薄片，八度记号等于没写。
// 2 点 9px / 3 点 14px / 4 点 19px / 5 点 24px；0/1 点返回 0 沿用默认值。
// 高度按整个和弦列取最大值（见 chordColumn），让叠写的各行行距均匀。
static int chordOctPx(int dots) { return dots <= 1 ? 0 : 5 * dots - 1; }

// 把简谱音名拆成「数字 / 上点数 / 下点数」。
//
// 文本谱的 ' 、, 与 HTML 的 <i> 必须是同一个口径：这段拆法以前在音符列与
// 和弦列各抄了一遍，任一处改动就会让两端点数各说各话。单测里「文本谱点数
// == HTML 点数」正是钉这一条。
static void splitOctaveDots(const std::string& jp, std::string& num,
                            int& highDots, int& lowDots) {
    num.clear();
    highDots = 0;
    lowDots = 0;
    for (char c : jp) {
        if (c == '\'') highDots++;
        else if (c == ',') lowDots++;
        else num += c;
    }
}

// 生成一个音符的 HTML 列。
//
// 关键点：延音线不参与宽度计算（绝对定位挂在 .core 右侧），所以 .note 的
// 实际宽度由数字决定，八度点和歌词都对准数字中心——这是简谱的硬性要求，
// 否则 `1 - - -` 的低八度点会飘到整个音符的正中，偏离数字好远。
static std::string noteColumn(const std::string& numText, int highDots, int lowDots,
                              double beats, const std::string& lyric,
                              const std::string& extraClass = "",
                              const DurStyle* overrideStyle = nullptr,
                              const OctSpace& oct = OctSpace{}) {
    DurStyle ds = overrideStyle ? *overrideStyle : durStyleOf(beats);

    std::ostringstream os;
    // 附点档位必须在数字右侧补一个点，否则画出来就是基础时值：
    // 0.75 拍看成 0.5 拍、1.5 拍看成 1 拍，读者数出来的拍数凭空少 1/3。
    // CSS 的 .dotted .num::after 早就写好了，这里把它接上。
    os << "<span class='note " << ds.cls << (ds.dotted ? " dotted" : "")
       << extraClass << "'";
    // --n 是延音线条数，用来给 .note 预留右侧空间
    if (ds.extLines > 0) os << " style='--n:" << ds.extLines << "'";
    os << ">";

    // 上八度点：固定高度占位，保证各行音符顶部对齐。三个点起容器撑高
    // （见 OctSpace），否则点会被 flex 压成看不见的薄片。
    os << "<span class='oct'";
    if (oct.highPx > 0) os << " style='height:" << oct.highPx << "px'";
    os << ">";
    for (int i = 0; i < highDots; i++) os << "<i></i>";
    os << "</span>";

    // 数字（延音线绝对定位在其右侧，不撑宽）
    os << "<span class='core'><span class='num'>" << htmlEscape(numText) << "</span>";
    if (ds.extLines > 0) {
        os << "<span class='exts'>";
        for (int i = 0; i < ds.extLines; i++) os << "<span class='ext'>-</span>";
        os << "</span>";
    }
    os << "</span>";

    // 下八度点：紧跟数字下方、歌词之前
    os << "<span class='oct low'";
    if (oct.lowPx > 0) os << " style='height:" << oct.lowPx << "px'";
    os << ">";
    for (int i = 0; i < lowDots; i++) os << "<i></i>";
    os << "</span>";

    // 歌词：始终占位，保证同一行音符底部对齐
    os << "<span class='lyric'>" << htmlEscape(lyric) << "</span>";
    os << "</span>";
    return os.str();
}

// 把和弦标记挂到一个音符列的顶部。
//
// 不能另起一列：和弦标记若占宽度，同一拍的音符间距会被它撑开，
// 谱面看起来就是参差不齐的。这里塞进 .note 内部绝对定位，浮在数字上方，
// 与标记行里的和弦（小节起点那种）落在同一高度，视觉上是一条线。
static std::string withChord(const std::string& col, const std::string& chord) {
    if (chord.empty()) return col;
    size_t p = col.find('>');
    if (p == std::string::npos) return col;
    return col.substr(0, p + 1) +
           "<span class='chordx'>" + htmlEscape(chord) + "</span>" +
           col.substr(p + 1);
}

// 断音 / 重音 / 滑音记号同样浮在音符列里、不占宽度。
// 放在右上角而不是正中：上八度点占的是正中那 12px，两者会叠在一起。
static std::string withArticulation(const std::string& col, const std::string& art) {
    if (art.empty()) return col;
    size_t p = col.find('>');
    if (p == std::string::npos) return col;
    return col.substr(0, p + 1) +
           "<span class='artic'>" + htmlEscape(art) + "</span>" +
           col.substr(p + 1);
}

// 小节中途换力度档：同样浮在音符列顶部、不占宽度。
//
// 不能塞进标记行——标记行是一小节一条，写进去等于把「第 2 拍变弱」说成
// 「整小节都弱」，比不标更误导。挂到出事那个音头上才和听到的一致。
// 与和弦撞到同一列时加 .pair 往左让半个身位，两个标记各占半边。
static std::string withDyn(const std::string& col, const std::string& dyn) {
    if (dyn.empty()) return col;
    size_t p = col.find('>');
    if (p == std::string::npos) return col;
    const bool paired = col.find("chordx") != std::string::npos;
    return col.substr(0, p + 1) +
           "<span class='dynx" + std::string(paired ? " pair" : "") + "'>" +
           htmlEscape(dyn) + "</span>" + col.substr(p + 1);
}

// 生成一段间隙的休止符列：优先按精确档位之和拆列，拆不干净才退回旧单列。
// 拆列时和弦 / 力度标记只挂第一列 —— 标记标的是音头位置，挂到每一列
// 会把「第 2 拍变弱」重复标成好几次。
static std::string restColumns(long gapTicks, int division, double restBeats,
                               const std::string& chord, const std::string& dyn,
                               const OctSpace& oct = OctSpace{},
                               bool barFinal = true) {
    std::vector<double> parts;
    const bool exact = splitRestBeats(gapTicks, division, parts);
    // 拆不干净时只有两种情况按最近档画一列：
    //   * 这一段休止一直铺到小节末（barFinal）——填满小节只是观感；
    //   * 最近档只比真实值长出不到 1/8 拍（记谱精度以内），一列干净休止符
    //     比拆成两列好读。
    // 其余一律「宁短不长」，余量留成一个不足 1/8 拍的洞：上取整会把同一小节
    // 后面的列整体推后一位，读出来的拍数超过拍号（v1.158.0：MIDI 音头落在
    // 1780 tick 这类位置时天天遇到）。
    const double nearest = nearestRestBeats(gapTicks, division);
    const bool smallOver = nearest > restBeats && nearest - restBeats <= 0.125 + 1e-9;
    // 延伸到小节末（barFinal）也不许「填满」到误差超过 1/8 拍的档位：
    // 3/2 小节尾巴 335 tick（2.79 拍）吸到 3 拍，整小节读成 6.125 拍，
    // 文本谱 exactRest 那边拆成 2.75 拍、留一个不足 1/8 拍的洞。
    // 误差门槛与 smallOver 同源（v1.332.0）。
    if (!exact && smallOver)
        return withDyn(withChord(noteColumn("0", 0, 0, restBeats, "", "", nullptr, oct),
                                 chord), dyn);
    if (!exact && !greedyRestBeats(gapTicks, division, parts))
        return withDyn(withChord(noteColumn("0", 0, 0, restBeats, "", "", nullptr, oct),
                                 chord), dyn);
    std::string out;
    for (size_t i = 0; i < parts.size(); i++) {
        std::string col = noteColumn("0", 0, 0, parts[i], "", "", nullptr, oct);
        if (i == 0) col = withDyn(withChord(col, chord), dyn);
        out += col;
    }
    return out;
}

// 生成和弦列：同一时刻发声的多个音竖向叠写，共用一个时值线。
//
// 简谱里和弦就是上下对齐的几行数字。若不叠排而顺序输出，一个三音和弦会被
// 画成三个连续音符（4/4 小节看着像有 12 拍），完全误导。
static std::string chordColumn(const std::vector<std::pair<std::string, std::pair<int, int>>>& tones,
                               double beats, const std::string& lyric) {
    DurStyle ds = durStyleOf(beats);

    // 整列取最大：和弦各行叠写在同一列里，若逐行按自己的点数撑高，行距忽大
    // 忽小、数字上下不齐；统一高度才能让叠写的几行保持均匀间距。
    int highPx = 0, lowPx = 0;
    for (const auto& tn : tones) {
        highPx = std::max(highPx, chordOctPx(tn.second.first));
        lowPx = std::max(lowPx, chordOctPx(tn.second.second));
    }

    std::ostringstream os;
    os << "<span class='note chordcol " << ds.cls << "'";
    if (ds.extLines > 0) os << " style='--n:" << ds.extLines << "'";
    os << "><span class='core'><span class='stack'>";

    for (size_t ti = 0; ti < tones.size(); ti++) {
        const auto& tn = tones[ti];
        // 附点只画在最下面那个音右侧（与减时线只画最低音同口径）：
        // .dotted 挂在单个 tone 上，CSS 的 .dotted .num::after 就只命中它；
        // 若挂在整列上，叠写的每个音都会各画一个点，看起来像一串附点。
        const bool lastTone = (ti + 1 == tones.size());
        os << "<span class='tone" << (lastTone && ds.dotted ? " dotted" : "") << "'>";
        os << "<span class='oct'";
        if (highPx > 0) os << " style='height:" << highPx << "px'";
        os << ">";
        for (int i = 0; i < tn.second.first; i++) os << "<i></i>";
        os << "</span>";
        os << "<span class='num'>" << htmlEscape(tn.first) << "</span>";
        os << "<span class='oct low'";
        if (lowPx > 0) os << " style='height:" << lowPx << "px'";
        os << ">";
        for (int i = 0; i < tn.second.second; i++) os << "<i></i>";
        os << "</span>";
        os << "</span>";
    }

    os << "</span>";
    if (ds.extLines > 0) {
        os << "<span class='exts'>";
        for (int i = 0; i < ds.extLines; i++) os << "<span class='ext'>-</span>";
        os << "</span>";
    }
    os << "</span>";
    os << "<span class='lyric'>" << htmlEscape(lyric) << "</span>";
    os << "</span>";
    return os.str();
}

// 把属性注入音符列的 <span class='note ...'> 开标签。
//
// 试听播放器要高亮「此刻正在响的那个音」，就得让每列知道自己的起点 tick。
// 属性不能挂在包装层上（withChord / withDyn / withArticulation 都会在外面
// 再套一层 span），所以这里只找第一个 class='note 的开标签——那些包装层的
// class 都不是 note，不会误命中。
static std::string withTick(const std::string& col, long tick) {
    const std::string key = "<span class='note";
    size_t p = col.find(key);
    if (p == std::string::npos) return col;
    size_t gt = col.find('>', p);
    if (gt == std::string::npos) return col;
    return col.substr(0, gt) + " data-t='" + std::to_string(tick) + "'" + col.substr(gt);
}

// 试听播放器：工具条 + Web Audio 合成 + 当前音符高亮 + 点击定位起播。
//
// 为什么内联而不是外链 JS：导出的 HTML 要能离线双击打开、直接打印，也不能
// 依赖 CDN。旋律用三角波 + 指数包络合成，够听清音高与节奏；不做音色还原，
// 那是 MIDI 合成器的活。播放数据是 [起点tick, 时长tick, 音高, 轨号, 力度]
// 的扁平数组，配一张 tempo 分段表在浏览器里换算成秒（变速曲目才对得上）。
static std::string playerBlock(const std::string& playJson) {
    return "<div id='playerbar'>"
           "<button id='pp' type='button'>▶ 试听</button>"
           "<label class='spd'>速度 <select id='spd'>"
           "<option value='0.5'>0.5×</option>"
           "<option value='0.75'>0.75×</option>"
           "<option value='1' selected>1×</option>"
           "<option value='1.25'>1.25×</option>"
           "<option value='1.5'>1.5×</option>"
           "</select></label>"
           "<span id='pstat'></span>"
           "<span class='hint'>点谱面上任一音符即从该处起播</span>"
           "</div>"
           "<script>\n"
           "var M2J_PLAY = " + playJson + ";\n"
           R"JS((function () {
  var btn = document.getElementById('pp');
  var sel = document.getElementById('spd');
  var stat = document.getElementById('pstat');
  var P = M2J_PLAY;
  if (!btn || !P || !P.notes || !P.notes.length) return;
  var div = P.division > 0 ? P.division : 480;
  var tempo = (P.tempo && P.tempo.length) ? P.tempo : [[0, 500000]];

  // 速度分段表，与 C++ TempoTimeline 完全同源：曲首默认 500000us(120BPM)，
  // 每个速度点只在自己所在 tick 起生效，同 tick 后写覆盖，非法点丢弃。
  // 旧版把 tempo[0][1] 当曲首速度：曲首没有 set_tempo、第一个点落在 tick N>0 时，
  // 0..N 这段会被错按后面的速度换算，整首时长整体偏移（.probe/probe_secat_late.mjs）。
  var segs = (function () {
    var out = [[0, 0.0, 500000.0]];    // [tick, 该段起始秒, usPerQuarter]
    var uniq = [];
    for (var i = 0; i < tempo.length; i++) {
      var p = tempo[i];
      if (!(p[1] > 0) || p[0] < 0) continue;
      if (uniq.length && uniq[uniq.length - 1][0] === p[0]) uniq[uniq.length - 1] = p;
      else uniq.push(p);
    }
    var sec = 0.0, cur = 0;
    for (var i = 0; i < uniq.length; i++) {
      var t = uniq[i][0], us = uniq[i][1];
      sec += (t - cur) * out[out.length - 1][2] / 1e6 / div;
      cur = t;
      if (out[out.length - 1][0] === cur) out[out.length - 1][2] = us;
      else out.push([cur, sec, us]);
    }
    return out;
  })();

  function secAt(tick) {
    var head = segs[0];
    if (tick <= head.tick) return head[1] + (tick - head.tick) * head[2] / 1e6 / div;
    var lo = 0, hi = segs.length;
    while (lo + 1 < hi) {
      var mid = (lo + hi) >> 1;
      if (segs[mid][0] <= tick) lo = mid; else hi = mid;
    }
    var s = segs[lo];
    return s[1] + (tick - s[0]) * s[2] / 1e6 / div;
  }

  var lastEnd = 0;
  for (var i = 0; i < P.notes.length; i++) {
    var n = P.notes[i];
    if (n[0] + n[1] > lastEnd) lastEnd = n[0] + n[1];
  }

  var ctx = null, master = null, nodes = [], timers = [], raf = 0;
  // stopAt = 本轮真正要播的音符里「最晚结束」的那个时刻（相对起播点、已按
  // 速度缩放）。不能拿 evts[evts.length-1].end：evts 是按 start 排序的，
  // 曲首一条 16 秒的长音后面跟一条 10.5 秒的短音时，最后那个事件结束得
  // 更早，旧条件会让播放器在长音还剩 5 秒时就停掉（.probe/probe_player_stop.py）。
  var evts = [], cursor = 0, active = [], t0 = 0, speed = 1, playing = false,
      stopAt = 0, litAt = {};

  function mmss(sec) {
    var m = Math.floor(sec / 60), s = Math.round(sec - m * 60);
    if (s === 60) { m += 1; s = 0; }
    return m + ':' + (s < 10 ? '0' : '') + s;
  }
  if (stat) stat.textContent = P.notes.length + ' 个音 · 约 ' + mmss(secAt(lastEnd));

  function clearMarks() {
    for (var i = 0; i < active.length; i++) {
      for (var k = 0; k < active[i].els.length; k++)
        active[i].els[k].classList.remove('playing');
    }
    active = [];
    litAt = {};
  }

  function hush() {
    for (var i = 0; i < nodes.length; i++) {
      try { nodes[i].stop(0); } catch (e) {}
    }
    nodes = [];
    for (var j = 0; j < timers.length; j++) clearTimeout(timers[j]);
    timers = [];
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
  }

  function stop() {
    playing = false;
    hush();
    clearMarks();
    cursor = 0;
    if (btn) btn.textContent = '\u25b6 试听';
  }

  // 同一 tick 可能有多个音符（和弦，或同一轨不同声部的同起点音）。它们共用
  // data-t，querySelectorAll 会一次取到该 tick 的全部列；若按事件逐个 push，
  // 短音先到 end 时会把整列 playing 清掉，长音列就在还剩几秒时提前熄灯
  // （.probe/probe_hl_sametick.mjs：polyphony.mid 4 处提前消失）。所以这里
  // 按 tick 合并成一个活跃项，end 取该 tick 里最晚结束的那个。
  function mark(ev) {
    var cur = litAt[ev.tick];
    if (cur) {
      if (ev.end > cur.end) cur.end = ev.end;   // 同一列：只把熄灯时刻往后推
      return;
    }
    for (var k = 0; k < ev.els.length; k++) ev.els[k].classList.add('playing');
    var item = { tick: ev.tick, end: ev.end, els: ev.els };
    litAt[ev.tick] = item;
    active.push(item);
    // 只在这一列已经滚出视口时才滚回来，否则播放时页面会一直上下跳
    if (item.els.length) {
      var el = item.els[0], r = el.getBoundingClientRect();
      if (r.top < 60 || r.bottom > (window.innerHeight - 40)) {
        try { el.scrollIntoView({ block: 'center', behavior: 'smooth' }); }
        catch (e) { el.scrollIntoView(); }
      }
    }
  }

  // 力度 -> 峰值增益。note-on velocity 在解析层早就有了（演奏法判定要用它），
  // 以前只拿它判重音、没送进播放层，于是重音和弱起听起来一样响。线性映射
  // 让强弱能听出来；缺第 5 位（老数据）按 96 处理，等于原来的固定音量。
  function peak(vel) {
    var v = (vel > 0 && vel <= 127) ? vel : 96;
    return 0.04 + 0.26 * v / 127;
  }

  function tone(at, dur, pitch, vel) {
    var o = ctx.createOscillator(), g = ctx.createGain();
    o.type = 'triangle';
    o.frequency.value = 440 * Math.pow(2, (pitch - 69) / 12);
    var end = at + Math.max(dur, 0.06);
    g.gain.setValueAtTime(0.0001, at);
    g.gain.exponentialRampToValueAtTime(peak(vel), at + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, end);
    o.connect(g);
    g.connect(master);
    o.start(at);
    o.stop(end + 0.02);
    nodes.push(o);
  }

  function tick() {
    if (!playing) return;
    var now = ctx.currentTime - t0;
    while (cursor < evts.length && evts[cursor].start <= now) mark(evts[cursor++]);
    for (var i = active.length - 1; i >= 0; i--) {
      if (active[i].end <= now) {
        for (var k = 0; k < active[i].els.length; k++)
          active[i].els[k].classList.remove('playing');
        delete litAt[active[i].tick];
        active.splice(i, 1);
      }
    }
    // 判断放完要用 stopAt（全部音符的最大结束时刻），不能用数组末尾：
    // start 排序后末尾那个音可能比曲首的长音早结束得多。
    if (now > stopAt + 0.25) {
      stop();
      return;
    }
    raf = requestAnimationFrame(tick);
  }

  function start(from) {
    stop();
    if (!ctx) {
      var AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) { if (stat) stat.textContent = '此浏览器不支持 Web Audio，无法试听'; return; }
      ctx = new AC();
      master = ctx.createGain();
      master.gain.value = 0.6;
      master.connect(ctx.destination);
    }
    if (ctx.state === 'suspended') ctx.resume();
    speed = parseFloat(sel && sel.value) || 1;
    // from = 起播 tick：0 表示从曲子开头（保留弱起前的空白），点谱面时传该音
    // 的起点，于是「从这一小节开始听」不用真的等前面几十秒。
    from = from > 0 ? from : 0;
    var s0 = secAt(from);
    // 每个音一个事件；同一 tick 的多个音（和弦 / 多轨）共用同一批 DOM 列
    evts = [];
    stopAt = 0;
    for (var i = 0; i < P.notes.length; i++) {
      var n = P.notes[i];
      if (n[0] < from) continue;
      var s = (secAt(n[0]) - s0) / speed;
      var e = (secAt(n[0] + Math.max(n[1], 1)) - s0) / speed;
      if (e > stopAt) stopAt = e;
      var els = document.querySelectorAll("[data-t='" + n[0] + "']");
      evts.push({ start: s, end: e, tick: n[0], pitch: n[2],
                  vel: n.length > 4 ? n[4] : 96, els: els });
    }
    if (!evts.length) return;        // 点在最后一个音之后：没有可播的内容
    evts.sort(function (a, b) { return a.start - b.start || a.pitch - b.pitch; });
    cursor = 0;
    active = [];
    litAt = {};
    t0 = ctx.currentTime + 0.12;
    for (var j = 0; j < evts.length; j++) {
      var ev = evts[j];
      (function (ev) {
        var at = t0 + ev.start, dur = ev.end - ev.start;
        timers.push(setTimeout(function () { tone(at, dur, ev.pitch, ev.vel); },
                               Math.max(0, (at - ctx.currentTime) * 1000)));
      })(ev);
    }
    playing = true;
    if (btn) btn.textContent = '\u25a0 停止';
    raf = requestAnimationFrame(tick);
  }

  // 点击谱面任一音符从该处起播。用事件委托而不是逐个绑定：这段脚本插在
  // <body> 最前面，执行时下面的音符列还没解析出来，逐个绑定会一个都绑不上。
  document.addEventListener('click', function (ev) {
    var el = ev.target;
    while (el && el.getAttribute && !el.getAttribute('data-t')) {
      if (!el.parentNode) { el = null; break; }
      el = el.parentNode;
    }
    if (!el || !el.getAttribute) return;
    var tk = parseInt(el.getAttribute('data-t'), 10);
    if (!isNaN(tk)) start(tk);
  });

  btn.addEventListener('click', function () { if (playing) stop(); else start(0); });
  if (sel) sel.addEventListener('change', function () { if (playing) start(0); });
  window.addEventListener('beforeunload', hush);
})();
)JS"
           "</script>";
}

std::string renderHtml(const MidiData& data, const KeyEstimate& key,
                       const std::string& title,
                       const std::vector<LyricLine>* lyricLines,
                       bool player, int barsPerRow,
                       const std::string& keySourceNote,
                       LyricFormat externalLyricFormat) {
    std::string displayTitle = title.empty() ? "简谱" : title;
    const std::string lyricLabel =
        lyricSourceLabel(data, lyricLines, externalLyricFormat);
    // 调号来源：调用方知道就直接说调用方的（--key / --gong / --transpose /
    // 网页版选调），只有调用方无可奉告时才回落到「文件里有没有 0x59」这层
    // 旧判定。别让页眉把「用户指定的调」说成「MIDI调号」——那是两份完全
    // 不同的信息，终端页眉早在 v1.51 就分开说了，HTML 一直没跟上。
    const std::string keySource = keySourceNote.empty()
        ? (data.keySig.valid ? "MIDI调号"
           : (key.scaleLabel.empty() ? "自动猜测" : "五声宫音校正"))
        : keySourceNote;

    std::ostringstream body;
    // 小节网格（含弱起）。三个输出模块共用同一套换算，见 notation.hpp 的 BarGrid
    const BarGrid grid = barGridOf(data);
    const long barLen = grid.barLen;
    // 调性也和网格一样是「按位置查表」：中途转调后同一个 MIDI 音高的唱名
    // 要随所在小节重算，页眉与谱面标记都由它给出。
    const KeyMap keys(data, key);
    // 力度 / 渐强渐弱 / 断音 / 滑音 / 段落：三个输出层共用同一份判定结果。
    const ExpressionMap expr(data);

    // 和弦检测。按「和声窗」而不是整小节（4/4 半小节、6/8 附点四分），
    // 所以索引键是准确的 tick，同一小节里可以有多个和弦。
    auto chords = detectChords(data, key, lyricLines);
    std::map<long, std::string> chordAt;
    for (const auto& c : chords) chordAt[c.startTick] = c.name;

    // 速度标记：折叠后的记号（阶跃 / 渐快 / 渐慢），再把「记号落在第几小节」
    // 预先算成一张表。同一个小节里可以有多个记号——MIDI 的 tempo map 完全
    // 允许一小节内变几次速（产品自带 midtempo.mid 第 1 小节就是
    // 120→90→60），MusicXML 也把三条都写了、页眉链也列全了。旧版这里用
    // map<long,size_t> 只留第一个，HTML 标记行于是只印 ♩=120，中途两次
    // 变速整条消失；改成 vector 后每条都印（v1.272.0）。
    const std::vector<TempoMark> tempoMarks = tempoMarksOf(data);
    std::map<long, std::vector<size_t>> tempoAtBar;
    for (size_t i = 0; i < tempoMarks.size(); i++)
        tempoAtBar[grid.barIndex(tempoMarks[i].tick)].push_back(i);

    // 歌词分配：HTML 的连音线弧线和 MusicXML 的 syllabic/slur 共用同一份结果。
    // 早先这里自己拆字、自己算「第几个音领第几个字」，导出 MusicXML 时整份
    // 歌词就丢了；现在统一走 notation.cpp 的 assignLyrics。
    LyricAssignment lyrics;
    auto lyricForNote = [&](long tick) -> std::string {
        auto lit = lyrics.at.find(tick);
        return lit == lyrics.at.end() ? std::string() : lit->second.text;
    };

    std::map<int, std::vector<NoteEvent>> byTrack;
    int bendFolded = 0;
    for (auto n : data.notes) {
        // 弯音修正口径与文本谱 / MusicXML / 网页试听共用（v1.176.0）；
        // 加了偏移后必须折回 MIDI 音域（v1.210.0）——RPN 弯音范围最大 48
        // 半音，C8+48=156 会让八度点数与 <octave> 一起越界。
        bool folded = false;
        long bs = 0, be = 0;
        bendWindow(n, &bs, &be);
        n.pitch = foldBendPitch(n.pitch,
                                pitchBendOffset(data, bs, be, n.channel),
                                &folded);
        if (folded) ++bendFolded;
        byTrack[n.track].push_back(n);
    }

    // 旋律轨：和弦标记与歌词都只给它。判定见 notation.cpp 的 pickMelodyTrack——
    // 有歌词时「LRC 行首能否对齐」是最强证据，比"音符最多"可靠得多
    // （音符最多的那条轨在真实工程里通常是鼓或柱式和弦伴奏）。
    int mainTrack = pickMelodyTrack(data, lyricLines);

    // ---- 歌词对齐 ----
    // 一行 LRC 常常跨两小节、音多于字，要按行内音数均匀铺开；MIDI 自带的
    // 0x05 歌词则每个音节都带精确 tick，不能抹平。两种来源由 resolveLyrics
    // 统一成同一份 LyricAssignment（显式 --lyrics 优先，否则自动用内置歌词），
    // 下面画连音线、写歌词字都只读这份结果。
    if (mainTrack >= 0) lyrics = resolveLyrics(data, lyricLines, mainTrack);

    // 同轨复调：一条轨常常同时装着两个声部（钢琴左右手写在同一轨、伴奏垫在
    // 人声轨下面）。简谱一行写不下两个声部，所以按声部拆成独立谱行；
    // 单声部轨（绝大多数文件）与旧版输出逐字节一致。
    struct PartView {
        int track = 0;
        int voice = 0;
        int voiceCount = 1;
        int channel = -1;
        std::vector<NoteEvent> notes;
    };
    std::vector<PartView> parts;
    for (auto& [t, ns] : byTrack) {
        const std::vector<int> vo = splitVoices(
            ns, 3, [&](const NoteEvent& n) { return expr.isGraceNote(n.startTicks, n.channel); });
        int voiceCount = 0;
        for (int v : vo) voiceCount = std::max(voiceCount, v + 1);
        if (voiceCount <= 1) {
            const int ch = dominantChannel(ns);
            parts.push_back({t, 0, 1, ch, std::move(ns)});
            continue;
        }
        for (int v = 0; v < voiceCount; v++) {
            PartView pv;
            pv.track = t;
            pv.voice = v;
            pv.voiceCount = voiceCount;
            for (size_t i = 0; i < ns.size(); i++)
                if (vo[i] == v) pv.notes.push_back(ns[i]);
            pv.channel = dominantChannel(pv.notes);
            if (!pv.notes.empty()) parts.push_back(std::move(pv));
        }
    }

    // ---- 试听播放器的数据 ----
    // 直接从 parts 取音符：它就是谱面上真正画出来的那一份（已按声部拆开、
    // 已做同音合并前的基础集），播放与谱面不会各说各话。
    // 只给 --player 生成；不带开关时 playJson 保持空串，输出逐字节不变。
    std::string playJson;
    if (player) {
        std::ostringstream pj;
        pj << "{\"division\":" << (data.division > 0 ? data.division : 480)
           << ",\"tempo\":[";
        bool firstSeg = true;
        for (const auto& tp : data.tempoChanges) {
            if (!(tp.bpm > 0)) continue;
            if (!firstSeg) pj << ",";
            pj << "[" << tp.tick << ","
               << (long)std::llround(60000000.0 / tp.bpm) << "]";
            firstSeg = false;
        }
        if (firstSeg) pj << "[0,500000]";     // 没有 set_tempo 就是 120 BPM
        pj << "],\"notes\":[";
        bool firstNote = true;
        for (const auto& pv : parts) {
            for (const auto& n : pv.notes) {
                if (n.durationTicks <= 0) continue;
                int vel = n.velocity;
                if (vel < 1) vel = 1;
                if (vel > 127) vel = 127;
                if (!firstNote) pj << ",";
                pj << "[" << n.startTicks << "," << n.durationTicks << ","
                   << n.pitch << "," << pv.track << "," << vel << "]";
                firstNote = false;
            }
        }
        pj << "]}";
        playJson = pj.str();
    }

    // 歌词挂在哪个声部：每个音头归「该音头上最靠上的那一行」。
    //
    // 一条轨被拆成多行（同轨复调）后，同一个音头只会出现在其中一行里。早先
    // 只给声部 1 印词，其余声部的字就凭空消失——命令行照报「挂上 N 字」，
    // 谱面上却只剩声部 1 的那几个字（`track_pedal.mid` 8 字只印 3 字）。
    // 按音头归行之后：字随音走，一个都没少；同一个音头在两行上都有音时也只
    // 印一次（取最靠上的那行），不会把同一个字画两遍。MusicXML 用同一张表。
    std::map<long, int> wordVoice;
    if (mainTrack >= 0)
        for (const auto& pv : parts) {
            if (pv.track != mainTrack) continue;
            for (const auto& n : pv.notes) {
                auto wit = wordVoice.find(n.startTicks);
                if (wit == wordVoice.end() || pv.voice < wit->second)
                    wordVoice[n.startTicks] = pv.voice;
            }
        }

    for (size_t pi = 0; pi < parts.size(); pi++) {
        const int t = parts[pi].track;
        const auto& ns = parts[pi].notes;
        const int partChannel = parts[pi].channel;
        const int partVoice = parts[pi].voice;
        const bool isMain = (t == mainTrack);
        // 和弦记号按「事件」记，一条轨上只能印一次，仍只给最靠上的那一行。
        const bool isMainTop = (isMain && partVoice == 0);
        // 这个词位归不归本行：主旋律轨 + 该音头上最靠上的声部。
        auto ownsWord = [&](long tick) {
            if (!isMain) return false;
            auto wit = wordVoice.find(tick);
            return wit != wordVoice.end() && wit->second == partVoice;
        };
        // 速度标记属于整份谱，只在第一行谱上印一次。每轨都印一遍是噪音，
        // 而且同一页上会出现好几个一模一样的 ♩=90。
        const bool showTempo = (pi == 0);

        // ---- 同音合并：连续同音且首尾相接时并成一个长音 ----
        // 不合并的话同音重复会被画成 `5 - 5 -`，而简谱规范应写成 `5 - - -`。
        //
        // 但这里必须排除多声部：C 和弦的 5 和下一个 G 和弦的 5 音高相同、
        // 时间也相接，合并后 G 和弦就少了一个音。只在「该时刻只有一个音」时
        // 才允许合并。
        //
        // 也不能跨小节线合并：真实演奏里同音相邻几乎都是两次发音而不是延音，
        // 合并会把小节线上的音吞掉（第 15 小节开头的 6 变成 `-`）。
        //
        // 带词的同音更不合并（v1.138.0）：简谱一列只有一个词位，第二个音自带
        // 音节时并进 `-` 会让那个字无处可放——命令行照报「挂上 N 字」、
        // MusicXML 也照样写满 N 个 <text>，只有 HTML 少一行里的一个字。
        // 一字多音（第二个音只是继续唱同一个字）不受影响：那时 `lyrics.at`
        // 里没有它自己的条目，合并后正好是这个字的长音。
        auto triplets0 = detectTriplets(ns, data.division, &grid);
        std::map<long, int> onsetCount;
        for (const auto& n : ns) onsetCount[n.startTicks]++;
        auto isSingle = [&](long tick) {
            auto cit = onsetCount.find(tick);
            return cit == onsetCount.end() || cit->second <= 1;
        };
        auto ownsSyllable = [&](long tick) {
            return ownsWord(tick) && lyrics.at.find(tick) != lyrics.at.end();
        };

        std::vector<NoteEvent> merged;
        std::vector<bool> trip;
        for (size_t i = 0; i < ns.size(); i++) {
            if (i > 0 && !triplets0[i] && !triplets0[i - 1] && !merged.empty() &&
                ns[i].pitch == merged.back().pitch &&
                ns[i].startTicks == merged.back().startTicks + merged.back().durationTicks &&
                isSingle(ns[i].startTicks) && isSingle(merged.back().startTicks) &&
                !ownsSyllable(ns[i].startTicks) &&
                grid.barIndex(ns[i].startTicks) == grid.barIndex(merged.back().startTicks)) {
                merged.back().durationTicks += ns[i].durationTicks;
                merged.back().durationSeconds += ns[i].durationSeconds;
                continue;
            }
            merged.push_back(ns[i]);
            trip.push_back(triplets0[i]);
        }

        // 只有旋律轨、且真的存在一字多音时才抬高和弦带：其余谱面的行距
        // 保持原样，不因为一个新功能把整页撑高。
        bool partOwnsWord = false;
        for (const auto& n : ns)
            if (ownsWord(n.startTicks)) { partOwnsWord = true; break; }
        const bool hasSlur = (partOwnsWord && !lyrics.melismas.empty());
        body << "<div class='track'><h3>";
        auto it = data.trackNames.find(t);
        // 谱名显示口径与文本谱 / MusicXML <part-name> / SVG partname 同源（#134）：
        // 控制字符丢掉、任意空白串压成单空格。旧版把换行原样留在 <h3> 里，浏览器
        // 真把标题拆成两行；同一轨名在文本谱页眉是单行的。
        std::string shown;
        if (it != data.trackNames.end() && !it->second.empty())
            shown = m2j::displayName(it->second);
        if (!shown.empty()) body << htmlEscape(shown);
        else body << ((t == mainTrack) ? "旋律轨" : "伴奏轨 " + std::to_string(t));
        // 复调轨按声部拆成多行：标题要标清楚这是第几声部，否则同一轨名
        // 连着出现三四次，读者会以为是导出错了。
        if (parts[pi].voiceCount > 1)
            body << " <span class='voiceTag'>声部 " << (parts[pi].voice + 1) << "</span>";
        body << " <small>(" << merged.size() << " 音符)</small></h3><div class='staff"
             << (hasSlur ? " hasslur" : "") << "'><div class='row'>";

        // 每行放多少小节：按 16 拍折算（4/4 即 4 小节一行），与简谱歌本的习惯一致。
        // 原来靠 flex 自动换行，每行 3~4 小节不等，整页行宽参差。
        //
        // --bars N 直接指定行内小节数。变拍号曲目（4/4 转 6/8 之类）里自动折算
        // 只认第一小节的拍号，一个 N 套到底，6/8 段与 4/4 段的行宽就差得明显；
        // 这时用户能按自己的排版习惯压成统一的 N。
        double beatsPerBar = (double)barLen / data.division;
        int measuresPerRow = 1;
        if (beatsPerBar > 0) {
            int n = (int)std::lround(16.0 / beatsPerBar);
            measuresPerRow = n < 1 ? 1 : (n > 8 ? 8 : n);
        }
        if (barsPerRow > 0) measuresPerRow = barsPerRow;

        // ---- 按小节切分 ----
        // 简谱的 `-` 是「延长一拍」，不能跨过小节线：一个 6 拍的长音若整个画在
        // 一个小节里，该小节就凭空多出 2 拍，小节线位置随之全部错位。
        // 切分后首段照常写数字，后续段（cont）只画 `-`。
        struct HNote { NoteEvent n; bool cont; bool trip; bool grace; };
        std::vector<HNote> seq;
        for (size_t i = 0; i < merged.size(); i++) {
            const auto& n = merged[i];
            long s = n.startTicks;
            long e = s + std::max<long>(n.durationTicks, 1);
            bool cont = false;
            while (s < e) {
                long barEnd = grid.barEnd(grid.barIndex(s));
                long segEnd = std::min(e, barEnd);
                if (segEnd <= s) segEnd = e;   // 防御，避免死循环
                NoteEvent seg = n;
                seg.startTicks = s;
                seg.durationTicks = segEnd - s;
                // 倚音标记按**原始音符**判定（v1.332.0）：倚音跨小节切开后
                // 续段的 startTicks 已经挪到新小节，再按 seg.startTicks 去查
                // graceNotes_ 就查不到，续段会被当成普通音符画成一列 `-%%`
                // （parts.mid --pickup 1 第 2 小节读成 4.125 拍）。
                const bool segGrace = expr.isGraceNote(n.startTicks, n.channel);
                seq.push_back({seg, cont, cont ? false : (i < trip.size() ? trip[i] : false),
                               segGrace});
                s = segEnd;
                cont = true;
            }
        }

        // 按时间顺序重排分段：上面是按「音符」逐一切分小节的，于是同一音符跨
        // 小节会被拆成多个分段，不同音符的分段便按「音符」交错出现
        // （note1_bar0, note1_bar1, note2_bar0, note2_bar1 …）。而下面的渲染循环
        // 假设小节号单调推进，一旦遇到后面的音符把 bar 带回到前一小节
        // （bar 1 → bar 0），补齐空小节的循环就会把已经画过的小节再画一遍——
        // 钢琴轨于是冒出十几二十个小节，而文本谱 / MusicXML 只有 5 小节，三端
        // 结构就此分叉。这里按 startTicks 稳定排序，让分段以「小节」为主序、
        // 同小节内保留原有相对顺序，渲染循环便不会再回退重画。
        std::stable_sort(seq.begin(), seq.end(),
                         [](const HNote& a, const HNote& b) {
                             return a.n.startTicks < b.n.startTicks;
                         });

        // ---- 同拍分组：同一 startTicks 的音符属于同一个和弦 ----
        std::vector<std::vector<const HNote*>> groups;
        for (const auto& s : seq) {
            if (!groups.empty()) {
                const HNote* prev = groups.back().back();
                if (s.cont == prev->cont && s.n.startTicks == prev->n.startTicks) {
                    groups.back().push_back(&s);
                    continue;
                }
            }
            groups.push_back({&s});
        }

        // 这一声部最多要几个八度点：按整声部取最大值算容器高度（见 OctSpace）。
        // 只在 3 个点起才非 0，所以常见素材不会写任何 style。
        OctSpace octSpace;
        for (const auto& grp : groups) {
            std::string num;
            int hi = 0, lo = 0;
            splitOctaveDots(pitchToJianpu(grp[0]->n.pitch, keys.at(grp[0]->n.startTicks)),
                            num, hi, lo);
            octSpace.highPx = std::max(octSpace.highPx, staffOctPx(hi));
            octSpace.lowPx = std::max(octSpace.lowPx, staffOctPx(lo));
        }

        int curBar = -1;
        long prevEnd = 0;
        std::string lastDyn;
        std::string lastChord;
        size_t lastTempoIdx = (size_t)-1;
        bool inTriplet = false;
        int tripCount = 0;     // 当前「3」标记下已经画了几个三连音音头（每 3 音一组）

        // 和弦游标：按 tick 顺序推进。取「不晚于 tick 的最后一个还没标过的
        // 和弦」，于是小节内换和弦、以及和弦落在两个音之间（旋律正拖长音）
        // 这两种情况都不会漏标。
        auto chordIt = chordAt.begin();
        auto chordMarkFor = [&](long tick) -> std::string {
            if (!isMainTop) return std::string();
            std::string label;
            while (chordIt != chordAt.end() && chordIt->first <= tick) {
                if (chordIt->second != lastChord) label = chordIt->second;
                ++chordIt;
            }
            if (!label.empty()) lastChord = label;
            return label;
        };

        // 小节中途换力度档：与文本谱 / MusicXML 共用 dynamicStepsInside 的判定
        // （落在小节内、且不属于任何渐变段），先整份收出来，再按 tick 游标挂到
        // 出事那个音头上。旧实现只在 openBar 里取一次 dynamicAt，中途换档在
        // HTML 里同样整条丢失：第 2 拍的 ff→p 既不显示，后面还会把 p 顶到下一
        // 小节，谱面与听到的力度差三拍。渐变段内部的档位不在这里印。
        std::vector<ExpressionMark> midDyn;
        {
            long maxTick = 0;
            for (const auto& n : merged)
                maxTick = std::max(maxTick, n.startTicks + std::max<long>(n.durationTicks, 1));
            const int lastBar = (int)grid.barIndex(maxTick);
            for (int b = 0; b <= lastBar; b++)
                for (const auto& m : expr.dynamicStepsInside(grid.barStart(b),
                                                             grid.barEnd(b), partChannel))
                    midDyn.push_back(m);
        }
        size_t midDynIdx = 0;
        auto dynMarkFor = [&](long tick) -> std::string {
            std::string label;
            // 同名去重要按「这一段已经决定要印的最后一档」比（v1.281.0，#92）：
            // cur 跟着这一批 midDyn 逐条走，不能再拿入口时那把过期的 lastDyn。
            // 旧版 f→ff→f 往返时回返的 ff 与入口 lastDyn 同名被跳过，HTML 少档；
            // 文本谱与 MusicXML 按 tick 照印，三端不同批。
            std::string cur = lastDyn;
            while (midDynIdx < midDyn.size() && midDyn[midDynIdx].tick <= tick) {
                const std::string& d = midDyn[midDynIdx].dynamic;
                if (!d.empty() && d != cur) { label = d; cur = d; }
                ++midDynIdx;
            }
            if (!label.empty()) lastDyn = label;
            return label;
        };

        // 一颗长音在小节内画完时，它内部的记号（换和弦 / 换力度档）没有音头
        // 可挂：`chordMarkFor` 只能把记号挂到下一列，跨过多个时还原成「只留
        // 最后一个」，曲子结束在那里就整条丢掉。文本谱按 `pickMarkCut` 把时
        // 值流切开、MusicXML 按 tick 写 `<offset>`，只有 HTML 一直是「一列
        // 画到底」——三端于是不同批（v1.269.0）。
        //
        // 这里把这一列按记号 tick 切段：切点走文本谱同一把尺子（两段各自正
        // 好一档）；切不开就用记号原 tick，HTML 的列宽按真实 tick 折算，小
        // 节拍数不受影响（文本谱那边受记谱档位限制，才必须退到段头印）。
        // `partMark[k]` 记「第 k 列要挂哪个 tick 上的记号」，0 = 按列起点挂，
        // 与今天的口径完全一致——没有内部记号时这条路径一个字节都不变。
        auto planLongColumn = [&](long startTick, long durTicks, bool melodyRow,
                                  std::vector<long>& parts,
                                  std::vector<long>& partMark) {
            parts.clear();
            partMark.clear();
            const long endTick = startTick + durTicks;
            std::vector<long> marks;
            if (melodyRow) {
                for (auto it = chordAt.upper_bound(startTick);
                     it != chordAt.end() && it->first < endTick; ++it)
                    if (it->second != lastChord) marks.push_back(it->first);
            }
            // 与 dynMarkFor 同一把尺子（v1.281.0）：curDyn 先吃到段头那一档，
            // 段内再逐条推进。旧版拿入口 lastDyn 比，f→ff→f 往返里回返的 f
            // 与入口同名被跳过，那一档就没有自己的列——dynMarkFor 再被调用时
            // 已越过它的 tick，文本谱 / XML 的档位在 HTML 里整条消失。
            std::string curDyn = lastDyn;
            for (const auto& m : midDyn) {
                if (m.dynamic.empty()) continue;
                if (m.tick <= startTick) { curDyn = m.dynamic; continue; }
                if (m.tick >= endTick) break;
                if (m.dynamic == curDyn) continue;
                marks.push_back(m.tick);
                curDyn = m.dynamic;
            }
            if (marks.empty()) {           // 没有内部记号：沿用原来的拆段结果
                parts = splitNotatableTicks(durTicks, data.division);
                partMark.assign(parts.size(), 0);
                return;
            }
            std::sort(marks.begin(), marks.end());
            marks.erase(std::unique(marks.begin(), marks.end()), marks.end());
            std::vector<long> bounds{0};   // 相对 tick 的列边界
            for (long mk : marks) {
                const long rel = mk - startTick;
                size_t i = 0;
                while (i + 1 < bounds.size() && bounds[i + 1] <= rel) i++;
                const long hi = (i + 1 < bounds.size()) ? bounds[i + 1] : durTicks;
                if (rel <= bounds[i] || rel >= hi) continue;
                long c = pickMarkCut(startTick + bounds[i], startTick + hi, mk,
                                     data.division);
                if (c <= 0) c = mk;         // 切不开：按原 tick 切，拍数照样对
                if (c - startTick > bounds[i])
                    bounds.insert(bounds.begin() + i + 1, c - startTick);
            }
            if (bounds.back() != durTicks) bounds.push_back(durTicks);   // 尾段到音符尾
            for (size_t i = 0; i + 1 < bounds.size(); i++) {
                const long lo = startTick + bounds[i], hi = startTick + bounds[i + 1];
                long mk = 0;                // 这一段里落着哪个记号
                for (long t : marks)
                    if (t >= lo && t < hi) { mk = t; break; }
                const std::vector<long> sub = splitNotatableTicks(hi - lo, data.division);
                if (sub.empty()) {
                    parts.push_back(hi - lo);
                    partMark.push_back(mk);
                } else {
                    for (size_t k = 0; k < sub.size(); k++) {
                        parts.push_back(sub[k]);
                        partMark.push_back(k == 0 ? mk : 0);
                    }
                }
            }
            // 尾段可能不含记号（最后一段以音符尾为界），上面循环已按边界覆盖。
        };

        // 速度标记行：正常小节和「没有音符、由补齐路径造出来的空小节」
        // 必须用同一把尺子。旧版只在 openBar 里印，变速落在整小节静默处时
        // 页眉链与 MusicXML 都有那一条，HTML 谱面却一个字都没有（v1.273.0）。
        auto emitTempoMarks = [&](int bar) {
            if (!showTempo || tempoMarks.size() <= 1) return;
            auto tm = tempoAtBar.find(bar);
            if (tm == tempoAtBar.end()) return;
            // 同小节的多条记号按 tick 顺序全印；lastTempoIdx 只用来
            // 跳过同一记号被拆到多声部/分栏时的重复。
            for (size_t idx : tm->second) {
                if (idx == lastTempoIdx) continue;
                const TempoMark& m = tempoMarks[idx];
                if (m.kind == TempoMarkKind::Ritardando) {
                    body << "<span class='tempo ramp'>rit. " << m.bpm
                         << "→" << m.toBpm << "</span>";
                } else if (m.kind == TempoMarkKind::Accelerando) {
                    body << "<span class='tempo ramp'>accel. " << m.bpm
                         << "→" << m.toBpm << "</span>";
                } else {
                    body << "<span class='tempo'>♩=" << m.bpm << "</span>";
                }
                lastTempoIdx = idx;
            }
        };

        // 开一个小节：上面一行放标记（小节号 / 和弦 / 力度），下面才是音符。
        //
        // 早先把这三样直接塞进音符的 flex 流里，结果它们全挤在音符基线上：
        // 「Cmaj7 ff 1̇」看起来像一个词的三个字母，和弦与力度根本分不开。
        // 分成上下两层后，标记有固定的 17px 高度，各小节音符行也随之顶部对齐。
        // 小节起点的力度记号：正常小节与「整小节静默、由补齐路径造出来的
        // 空小节」必须用同一把尺子。旧版只在 openBar 里印，力度档位恰好在
        // 整小节静默处变化时，文本谱的 [p] 与 MusicXML 的 <dynamics> 都有
        // 那一条，HTML 谱面却一个字都没有（v1.274.0，同 v1.273.0 的速度）。
        // 两处共用 lastDyn 去重游标，与另两端「同档不重印」的口径一致。
        // tick 由调用方给：有音符的小节按第一个音头，静默小节按小节起点。
        auto emitBarStartDyn = [&](long tick, int channel) {
            const std::string dyn = expr.dynamicAt(tick, channel);
            if (!dyn.empty() && lastDyn != dyn) {
                body << "<span class='dyn'>" << dyn << "</span>";
                lastDyn = dyn;
            }
        };

        auto openBar = [&](int bar, long firstTick, int channel) {
            long barStart = grid.barStart(bar);
            if (prevEnd < barStart) prevEnd = barStart;
            body << "<span class='measure'><span class='marks'>";

            // 小节号：长谱子靠它定位，从第 2 小节起显示。
            // 弱起小节不编号，第一个完整小节才是 1（见 BarGrid::measureNumber）
            if (bar > 0) body << "<span class='barno'>" << grid.measureNumber(bar) << "</span>";

            // 中途变拍号：把新拍号标在变化那一小节的标记行，**每一行都标**。
            // 变拍号改变的是「这一行每小节有几拍」，伴奏行的小节线同样按新拍子
            // 划；旧版把这一条门控在 showTempo（第一行谱）上，第二行起只剩小节
            // 线变了却没有标签，而下面两行的转调标记一直是不门控的——同一个
            // 标记行里两条标记口径不一致（v1.271.0）。
            // 页眉的摘要说明「什么时候变」，这里说明「从哪一栏开始按新拍子数」。
            if (grid.meterChangedAt(bar))
                body << "<span class='meter'>" << grid.sigForBar(bar).toString() << "</span>";

            // 中途转调：同样**每一行都标**——简谱的数字是首调唱名，转调后同一串
            // 数字换了音高（`1,+3,+5,` 在 1=C 是 C 大三和弦、1=F 是 F 大三和弦），
            // 只看伴奏那一块也要知道 `1` 换了含义。页眉写完整链条，这里指出
            // 「从哪一栏起按新调唱」，与拍号 / 速度标记同在标记行。
            if (keys.keyChangedAtBar(bar, grid))
                body << "<span class='keychg'>转 "
                     << "1=" << keyName(keys.keyAtBar(bar, grid)) << "</span>";

            // 中途变速：标在速度变化落在的那一小节。单一速度已经写在页眉，
            // 谱面上再印一遍纯属噪音，所以只在有两个以上记号时显示。
            //
            // 旧实现是「每个小节采样一次当前速度」，遇到渐慢（MIDI 里几十个
            // 连续 set_tempo）会每一小节都冒出一个 ♩=116 / ♩=112 / ♩=108，
            // 满屏无意义数字。现在改走 tempoMarksOf 的折叠结果：阶跃标
            // `♩=90`，渐变标一次 `rit. 120→60`（只标起点，不再逐小节采样）。
            emitTempoMarks(bar);


            // 力度记号按通道取、变化时才写。分级表由 ExpressionMap 提供，
            // 与文本谱、MusicXML 完全一致（旧版这里自己写了一套阈值）。
            emitBarStartDyn(firstTick, channel);
            // 段落名是整份谱的全局标记，只印一次，而且要印在**旋律行**上：
            // 简谱读者在旋律行上看「[副歌] 从这里开始」，文本谱与 MusicXML
            // 都是这么排的。旧版用 showTempo（= 第一行谱）门控，旋律不在
            // 第一条轨时（DAW 常见：第 1 轨钢琴、第 2 轨人声）段落名就挂到
            // 伴奏行去了（v1.270.0）。渐强渐弱是通道级演奏表情，每一行谱都
            // 按自己的主导通道各印一次；旧版两者共用 showTempo，第二行起的
            // cresc./dim. 全被吞掉（v1.43.0 已修）。
            for (const auto& m : expr.inRange(grid.barStart(bar), grid.barEnd(bar), channel)) {
                if (isMainTop && !m.section.empty())
                    body << "<span class='section'>" << htmlEscape(m.section) << "</span>";
                if (m.wedge > 0) body << "<span class='wedge'>cresc.</span>";
                else if (m.wedge < 0) body << "<span class='wedge'>dim.</span>";
            }
            body << "</span><span class='notes'>";   // 标记行结束，音符行开始
        };

        // ---- 一字多音的连音线（slur）----
        // 一个字拖着好几个音唱时，简谱要在这些音上方画一条弧线。做法是
        // 把「同组且连续输出」的音符列攒进 slurBuf，组结束（换字、换小节、
        // 休止）时一次性包进 <span class='sgrp'>，用 ::before 画一条跨全组的
        // 弧线——和减时线组 bgrp 是同一个思路。
        //
        // 不能给每个音符各画一段弧：那样得到的是一串波浪而不是一条连音线；
        // 也不能用 JS 量坐标：HTML 要能离线打开、直接打印。
        std::vector<std::string> slurBuf;
        int curSlur = 0;
        auto flushSlur = [&]() {
            if (slurBuf.empty()) return;
            // 单个音画不出弧线（跨小节被切断时就剩一列），直接吐出去
            if (slurBuf.size() >= 2) {
                body << "<span class='sgrp'>";
                for (const auto& h : slurBuf) body << h;
                body << "</span>";
            } else {
                body << slurBuf.front();
            }
            slurBuf.clear();
        };
        auto emitWithGroup = [&](const std::string& colHtml, int g) {
            if (g != curSlur) { flushSlur(); curSlur = g; }
            if (g > 0) slurBuf.push_back(colHtml);
            else body << colHtml;
        };
        // forceBreak 给休止符用：歌词拖过休止时不把「0」也圈进连音线
        auto emit = [&](const std::string& colHtml, long tick, bool forceBreak = false) {
            emitWithGroup(colHtml, (hasSlur && !forceBreak) ? lyrics.groupAt(tick) : 0);
        };

        // ---- 减时线连通（beam）----
        // 简谱的减时线按「拍」连通：一拍里的两个八分音符共用一条横线，
        // 不是各画一小段。早先每个 .num 各带一条 border-bottom，被音符间距
        // 切开，八分音符看起来像一串断线，三连音更是三个孤立的短线。
        //
        // 做法：把能连成一条线的音符先攒进 beamBuf，遇到断点（换小节、休止、
        // 长音、三连音组结束）才一次性包进 <span class='bgrp'>。
        std::vector<std::string> beamBuf;
        int beamLevel = 0;
        int beamGroup = 0;      // 减时线组所属的一字多音组，避免一条线跨两个字
        long beamPrevEnd = -1;
        long beamBeat = -1;
        int beamBar = -1;
        bool beamTrip = false;

        auto flushBeam = [&]() {
            if (beamBuf.empty()) return;
            std::ostringstream g;
            g << "<span class='bgrp";
            if (beamLevel > 1) g << " b" << beamLevel;
            g << "'";
            // 减时线（.bgrp::after）的纵向位置写成 calc(--oct-h + 数字行高)。
            // v1.149 把 .oct 撑高后，连线组里的数字随之下移，若这里不同步，
            // 减时线会停在原处、浮到数字上方画进八度点区——高音区快速乐句
            // 就读错节奏。八度点没撑高（<=2 点、highPx==0）时不写，CSS 的
            // var 回退到默认 12px，既有素材一个字节不变。
            if (octSpace.highPx > 0)
                g << " style='--oct-h:" << octSpace.highPx << "px'";
            g << ">";
            for (const auto& h : beamBuf) g << h;
            g << "</span>";
            emitWithGroup(g.str(), beamGroup);
            beamBuf.clear();
            beamLevel = 0;
            beamGroup = 0;
            beamPrevEnd = -1;
        };

        // 间隙补休止：正常音与倚音共用。倚音本身不占列，但它前面那段空拍
        // 仍要补出来——文本谱的 emitRestUntil 与 MusicXML 都照实补，HTML 若
        // 因为「跳过倚音」而漏掉，这一小节就少列、拍数不够（parts.mid 的
        // 2 拍弱起只画出 1 拍，overfull.mid 第 3 小节少 1 拍）。
        auto fillGap = [&](long upto) {
            long gap = upto - prevEnd;
            if (gap < restGateTicks(data.division)) return;
            flushBeam();          // 休止符打断减时线
            // 休止里换和弦（v1.196.0）：restColumns 只把和弦标记挂到第一列，
            // 一段休止跨过多个和弦时后面的全丢（chordMarkFor 还会把它们一起
            // 推进游标，连后面都补不回来）。整段休止里没有任何音头，而文本谱
            // 与 MusicXML 现在都会把和弦补出来，HTML 不补就成三端不一致。
            // 按和弦 tick 把这一段切开，每段各自带自己的和弦。
            std::vector<long> cuts;
            if (isMainTop) {
                for (auto it2 = chordAt.upper_bound(prevEnd);
                     it2 != chordAt.end() && it2->first < upto; ++it2)
                    cuts.push_back(it2->first);
            }
            long start = prevEnd;
            for (size_t i = 0; i <= cuts.size(); i++) {
                const long end = (i < cuts.size()) ? cuts[i] : upto;
                if (end <= start) continue;
                double restBeats = (double)(end - start) / data.division;
                // 这一段休止是否一直铺到所属小节的末尾：只有那样的休止符按最近
                // 档「填满小节」才是纯观感问题，中间位置填满会把后面的列推后。
                const bool barFinal =
                    end >= grid.barEnd((int)grid.barIndex(start));
                emit(restColumns(end - start, data.division, restBeats,
                                 chordMarkFor(start), dynMarkFor(start), octSpace,
                                 barFinal),
                     start, true);
                start = end;
            }
        };

        bool firstNote = true;
        for (size_t gi = 0; gi < groups.size(); gi++) {
            const auto& grp = groups[gi];
            const NoteEvent& n = grp[0]->n;
            const bool cont = grp[0]->cont;
            int bar = (int)grid.barIndex(n.startTicks);

            // 倚音（装饰音）：本身不单独占一格，只在它后面的主音上用小字上标
            // 呈现。但「不占列」不等于「整组跳过」——小节线、空小节补齐、
            // 前面的休止都得照常走一遍，否则倚音前面那段空拍会被整段吞掉。
            const bool grace = grp[0]->grace;

            if (bar != curBar) {
                flushBeam();                                  // 小节线截断减时线
                flushSlur();                                  // 小节线同样截断连音线
                curSlur = 0;                                  // 跨小节的组各画各的一段弧

                // 跨小节收口：上一小节末尾若还有空拍（上一个音中途结束、
                // 下一音落在下一小节正拍），先把这段休止补进上一小节。否则
                // 后面 openBar 把 prevEnd 抬到新小节起点后，这段间隙会被整段
                // 吞掉——文本谱 / MusicXML 都按 emitRestUntil / splitRestDuration
                // 把这段尾休止补出来，HTML 若丢则三端不一致（parts/和弦素材
                // 里很常见：一句落在第 1 拍、下一句从下一小节正拍起）。
                if (curBar >= 0) {
                    long prevBarEnd = grid.barEnd(curBar);
                    long tailGap = prevBarEnd - prevEnd;
                    // 门限按**整段 gap**（prevEnd → 下一音头）判，与文本谱
                    // emitRestUntil 同口径（v1.332.0）：整段 >= 门限就进入，
                    // 逐小节切出来的那一段哪怕是 120 tick（0.25 拍）也要补。
                    // 旧版拿 tailGap 单独比门限，跨小节拆开后尾巴不足半拍就
                    // 被跳过，html_rests.mid --pickup 3 第 3 小节读成 3.75 拍。
                    const long wholeGap = n.startTicks - prevEnd;
                    if (tailGap > 0 && wholeGap >= restGateTicks(data.division)) {
                        double tailBeats = (double)tailGap / data.division;
                        emit(restColumns(tailGap, data.division, tailBeats,
                                         chordMarkFor(prevEnd), dynMarkFor(prevEnd), octSpace),
                             prevEnd, true);
                        prevEnd = prevBarEnd;                 // 收口，避免新小节再补一次
                    }
                }

                if (curBar >= 0) body << "</span></span>";   // 收尾上一个小节的音符行与小节

                // 补齐开头与中间完全空的小节。
                // 原来这里直接跳过，谱面第一小节标号是「5」、中途还会跳号，
                // 和 MusicXML（那边是补齐的）对不上，也不像一份能照着唱的谱子。
                int from = (curBar >= 0) ? curBar + 1 : 0;
                for (int b = from; b < bar; b++) {
                    if (b > 0 && b % measuresPerRow == 0) body << "</div><div class='row'>";
                    body << "<span class='measure'><span class='marks'>";
                    if (b > 0) body << "<span class='barno'>" << grid.measureNumber(b) << "</span>";
                    if (grid.meterChangedAt(b))
                        body << "<span class='meter'>" << grid.sigForBar(b).toString() << "</span>";
                    if (keys.keyChangedAtBar(b, grid))
                        body << "<span class='keychg'>转 "
                             << "1=" << keyName(keys.keyAtBar(b, grid)) << "</span>";
                    // 变速也可能落在整小节静默处：页眉链和 XML 都写了，
                    // 这里不补就只有 HTML 谱面缺一条（v1.273.0）。
                    emitTempoMarks(b);
                    // 段落标记也可能落在纯休止的前奏小节上；渐变按本行主导通道
                    // 取，与正常小节的 openBar 保持同一口径（不能用 n.channel，
                    // 它可能是同轨混进来的伴奏通道）。
                    for (const auto& m : expr.inRange(grid.barStart(b), grid.barEnd(b), partChannel)) {
                        if (isMainTop && !m.section.empty())
                            body << "<span class='section'>" << htmlEscape(m.section) << "</span>";
                        if (m.wedge > 0) body << "<span class='wedge'>cresc.</span>";
                        else if (m.wedge < 0) body << "<span class='wedge'>dim.</span>";
                    }
                    // 力度档位也可能落在整小节静默处：页眉与其余两端都在
                    // barStart 取到并印了，这里不补就只剩 HTML 谱面缺一条
                    // （v1.274.0）。与正常小节共用 emitBarStartDyn / lastDyn，
                    // 同档不重印；放在 dynMarkFor 之前，保证中途换档的游标
                    // 从正确的档位起算。
                    emitBarStartDyn(grid.barStart(b), partChannel);
                    // 旋律还没进来、伴奏已经在走的前奏小节：和弦照标，
                    // 否则开头的 4 小节就是四块空白，看不出和声进行。
                    // 休止时值按本小节的实际长度算——弱起小节比正常小节短。
                    // 一小节里有两个以上和弦时（v1.196.0）按和弦 tick 切开各占
                    // 一列：否则 chordMarkFor 只留最后一个，前面那个和弦连同它
                    // 的位置一起丢，小标题的「和弦: N 个」还把它算在内。
                    // 只有单个和弦时仍走原来那一列，输出逐字节不变。
                    body << "</span><span class='notes'>";
                    {
                        const long bstart = grid.barStart(b);
                        const long bend = grid.barEnd(b);
                        // 列边界：和弦换名与力度换档走同一条口径（v1.276.0）。
                        // 旧版只按和弦 tick 拆列，力度用 dynMarkFor(bend - 1)
                        // 一次吞掉整小节的档位、只留最后一档贴在第一列：一小
                        // 节换两次档时中间那档整条消失（文本谱 `0 - [p] 0 [ff] 0`
                        // 两条、XML 两条 <offset>，HTML 只剩 ff），换一次档时
                        // 位置也落在第一列而不是出事那一拍。档位 tick 直接进
                        // cuts，每列印该列起点生效的那一档。
                        std::vector<long> cuts;
                        for (auto it2 = chordAt.upper_bound(bstart);
                             it2 != chordAt.end() && it2->first < bend; ++it2)
                            cuts.push_back(it2->first);
                        std::string probeDyn = lastDyn;
                        for (const auto& m : expr.dynamicStepsInside(bstart, bend,
                                                                    partChannel)) {
                            if (m.dynamic.empty() || m.dynamic == probeDyn) continue;
                            cuts.push_back(m.tick);
                            probeDyn = m.dynamic;
                        }
                        std::sort(cuts.begin(), cuts.end());
                        cuts.erase(std::unique(cuts.begin(), cuts.end()), cuts.end());
                        double restBeats = (double)grid.barSpan(b) / data.division;
                        // 列长一律交给 restColumns 拆段（v1.277.0）。旧版直接
                        // 调 noteColumn(raw beats)：时值表里没有 2.5 / 3.5 拍这
                        // 两档，durStyleOf 会吸附到 2 / 3 拍，整小节于是凭空少
                        // 半拍（5/8 的空小节 HTML 读 2 拍、XML 是 1200 tick）。
                        if (cuts.empty()) {
                            body << restColumns(bend - bstart, data.division, restBeats,
                                                chordMarkFor(bstart), dynMarkFor(bstart),
                                                octSpace, true);
                        } else {
                            long s = bstart;
                            for (size_t i = 0; i <= cuts.size(); i++) {
                                const long e = (i < cuts.size()) ? cuts[i] : bend;
                                if (e <= s) continue;
                                double rb = (double)(e - s) / data.division;
                                body << restColumns(e - s, data.division, rb,
                                                    chordMarkFor(s), dynMarkFor(s),
                                                    octSpace, e == bend);
                                s = e;
                            }
                        }
                    }
                    body << "</span></span>";
                    prevEnd = std::max(prevEnd, grid.barEnd(b));
                }

                // 每 measuresPerRow 个小节换一行
                if (bar > 0 && bar % measuresPerRow == 0) body << "</div><div class='row'>";

                curBar = bar;
                openBar(bar, n.startTicks, partChannel);
            } else if (inTriplet && !grp[0]->trip) {
                inTriplet = false;
                tripCount = 0;
            }

            // 倚音到此为止：休止补完、把游标推到倚音尾部，音符列留给主音。
            if (grace) {
                fillGap(n.startTicks);
                prevEnd = std::max(prevEnd, n.startTicks + n.durationTicks);
                firstNote = false;
                continue;
            }

            // 三连音组的标记
            if (grp[0]->trip && !inTriplet) {
                flushBeam();
                flushSlur();          // 「3」是独立标记，不能混进连音线组
                curSlur = 0;
                body << "<span class='trip'>3</span>";
                inTriplet = true;
                tripCount = 0;
            }
            // 三连音每 3 个音独立开合，与文本谱的 `3(...) 3(...)` 一一对应。
            // 旧版一路连续画 12 个三连音只在开头写一个「3」，后 9 个音在
            // 谱面上变成没有标记的普通八分，读者按 0.5 拍数就整体错位；
            // 中间小节连守卫的「含三连音」判据都认不出来。
            if (grp[0]->trip && ++tripCount >= 3) {
                inTriplet = false;
                tripCount = 0;
            }

            // 间隙补休止符。原来这里多了一个 `prevEnd > 0` 条件，
            // 导致乐曲开头的休止符（第一个音不在 tick 0）永远不显示。
            fillGap(n.startTicks);

            // 整组的时值取最长那个音
            long durTicks = 0;
            for (const auto* h : grp) durTicks = std::max(durTicks, h->n.durationTicks);
            double beats = (double)durTicks / data.division;

            if (cont) {
                // 跨小节延续段：`-` 不能跨小节线，这里整段都落在同一个新小节里。
                // 整拍一直是一拍一个 1.0 拍的 `-`，保持原样（零回归）。
                // v1.182：非整拍续段不能再 llround——0.5 拍的续段被画成 1 拍，
                // 文本谱写 `-_`、MusicXML 写 240 tick + tie，只有 HTML 多算半拍。
                // 按可记时值档位拆段，与同小节续列（1376 行）同口径：短拍用
                // 带减时线 / 附点的 `-`，整拍仍是一列一个 quarter。
                flushBeam();          // 长音打断减时线
                if (durTicks % data.division == 0) {
                    const int cnt = (int)(durTicks / data.division);
                    for (int k = 0; k < cnt; k++) {
                        long tk = n.startTicks + (long)k * data.division;
                        emit(withDyn(withChord(noteColumn("-", 0, 0, 1.0, "", "", nullptr,
                                                          octSpace),
                                               chordMarkFor(tk)),
                                     dynMarkFor(tk)), tk);
                    }
                } else {
                    const std::vector<long> cparts =
                        splitNotatableTicks(durTicks, data.division);
                    if (cparts.empty()) {
                        // 拆不干净（如 400 tick 这类门限还原值）：吸附到最近档，
                        // 至少不再一律记成 1 拍。
                        emit(withDyn(withChord(noteColumn("-", 0, 0, beats, "", "", nullptr,
                                                          octSpace),
                                               chordMarkFor(n.startTicks)),
                                     dynMarkFor(n.startTicks)), n.startTicks);
                    } else {
                        long off = 0;
                        for (long part : cparts) {
                            long tk = n.startTicks + off;
                            emit(withDyn(withChord(noteColumn("-", 0, 0,
                                                              (double)part / data.division,
                                                              "", "", nullptr, octSpace),
                                                   chordMarkFor(tk)),
                                         dynMarkFor(tk)), tk, off > 0);
                            off += part;
                        }
                    }
                }
            } else if (grp.size() == 1) {
                std::string num;
                int highDots = 0, lowDots = 0;
                splitOctaveDots(pitchToJianpu(n.pitch, keys.at(n.startTicks)),
                                num, highDots, lowDots);
                // 倚音（装饰音）：先快速滑/弹一个音再落到主音，谱面上用小字上标
                // 写在主音数字前面，如 <sup>3</sup>5，不参与节奏计数。
                const NoteExpression ne = expr.noteAt(n.startTicks, n.channel);
                std::string graceHtml;
                if (ne.hasGrace())
                    graceHtml = "<span class='grace'>" +
                                htmlEscape(pitchToJianpu(
                                    correctedGracePitch(ne, data, n.channel),
                                    keys.at(n.startTicks))) +
                                "</span>";
                // 不要再排除第一个音：休止符是单独插入的列，本来就不参与歌词分配，
                // 多一个 !firstNote 只会把一句词的第一个字吞掉（"风霜染尽客行袍"
                // 变成"风霜染尽客行"+下一小节的"袍"）。
                // 也别拿 pitch == 0 当空列：MIDI 0 是合法的 C-1，不是休止符。
                // 早期渲染器用 pitch 0 占位写休止，才有过这个门槛；现在休止
                // 全部由 restColumns() 单独成列，倚音也在上面跳过了，剩下的
                // 每个音头都是真音——包括 --transpose -60 折回后的 pitch 0。
                // 旧门槛让命令行报「挂上 N 字」、MusicXML 写满 <text>，HTML
                // 却把这些字全吞掉。
                std::string syl = (ownsWord(n.startTicks) && !lyrics.empty())
                                  ? lyricForNote(n.startTicks) : std::string();
                // 三连音走单独的时值档位，避免 1/3 拍被当成附点十六分
                //
                // 时值表装不下的档位（1.25 / 1.75 / 2.5 / 3.5 / 4.5 拍）：
                // 单列画不出来（延音线一条就是一拍）。这里按可记谱档位拆成
                // 「首列 + 续列」，续列用 '-' 头带自己的减时线/延长线——
                // 与文本谱的 `1 -=`、MusicXML 的 <tie> 同一口径。不拆的话
                // 5/16、7/16、9/8 拍号里整小节一个音会少画 0.25~0.5 拍。
                // 精确时值不拆，既有素材一个字节不变。
                std::vector<long> parts;
                std::vector<long> partMark;
                if (!grp[0]->trip)
                    planLongColumn(n.startTicks, durTicks, isMainTop, parts, partMark);
                const long headMark = partMark.empty() ? 0 : partMark[0];
                const double headBeats = parts.empty() ? beats
                                                       : (double)parts[0] / data.division;
                DurStyle ds = grp[0]->trip ? tripletStyleOf(headBeats) : durStyleOf(headBeats);
                std::string col = graceHtml + withArticulation(
                    withDyn(withChord(noteColumn(num, highDots, lowDots, headBeats, syl, "",
                                                 &ds, octSpace),
                                      chordMarkFor(headMark > 0 ? headMark : n.startTicks)),
                            dynMarkFor(headMark > 0 ? headMark : n.startTicks)),
                    ne.symbol());
                // 试听播放器按这一列自己的起点 tick 找它（高亮用），
                // 延续段（"-"）与休止不需要，它们不是音头。
                if (player) col = withTick(col, n.startTicks);
                const int g = hasSlur ? lyrics.groupAt(n.startTicks) : 0;

                // 能否接上上一条减时线：同小节、首尾相接、减时线条数相同，
                // 且同属一个梁组（三连音组例外，它本来就跨组）。
                // 还要同属一个一字多音组：一条减时线跨两个字会把连音线切断。
                // 梁组边长由 TimeSignature::beamUnitTicks() 给：单拍子是一拍，
                // 复拍子（6/8 / 9/8 / 12/8）是附点拍。按「分母分之一」算的话
                // 6/8 的每个八分都自成一拍，六个音全部落在不同的拍上，
                // 一条减时线都画不出来。
                long beatLen = grid.sigForBar(bar).beamUnitTicks(data.division);
                long curBeat = beatLen > 0
                    ? (n.startTicks - grid.barStart(bar)) / beatLen : 0;
                long endTick = n.startTicks + (parts.empty()
                    ? std::max<long>(n.durationTicks, 1) : parts[0]);
                bool join = ds.beams > 0 && ds.beams == beamLevel && !beamBuf.empty() &&
                            bar == beamBar && n.startTicks == beamPrevEnd &&
                            grp[0]->trip == beamTrip && g == beamGroup &&
                            (beamTrip || curBeat == beamBeat);

                if (!parts.empty()) {
                    // 拆段的长音本来就打断减时线，先收口再逐列输出：
                    // 首列带音头/歌词/和弦/力度，续列只有 '-' 与自己的时值。
                    // 因记号而切出来的那一列还要把记号挂上（partMark[k] > 0）。
                    flushBeam();
                    emit(col, n.startTicks);
                    long off = parts[0];
                    for (size_t k = 1; k < parts.size(); k++) {
                        std::string ccol =
                            noteColumn("-", 0, 0, (double)parts[k] / data.division, "",
                                       "", nullptr, octSpace);
                        if (k < partMark.size() && partMark[k] > 0)
                            ccol = withDyn(withChord(ccol, chordMarkFor(partMark[k])),
                                           dynMarkFor(partMark[k]));
                        emit(ccol, n.startTicks + off, true);
                        off += parts[k];
                    }
                } else if (ds.beams > 0) {
                    if (!join) {
                        flushBeam();
                        beamLevel = ds.beams;
                        beamGroup = g;
                        beamBar = bar;
                        beamBeat = curBeat;
                        beamTrip = grp[0]->trip;
                    }
                    beamBuf.push_back(col);
                    beamPrevEnd = endTick;
                } else {
                    flushBeam();
                    emitWithGroup(col, g);
                }
            } else {
                flushBeam();          // 和弦自成一列，不与单音连线
                // 多声部：竖向叠写。按音高降序，高音在上、低音在下，
                // 与五线谱的视觉方向一致（反过来看会很不习惯）。
                std::vector<NoteEvent> sorted;
                for (const auto* h : grp) sorted.push_back(h->n);
                std::sort(sorted.begin(), sorted.end(),
                          [](const NoteEvent& a, const NoteEvent& b) { return a.pitch > b.pitch; });

                // 倚音（装饰音）：和弦前面的快速装饰音同样用小字上标呈现。
                const NoteExpression ne = expr.noteAt(n.startTicks, n.channel);
                std::string graceHtml;
                if (ne.hasGrace())
                    graceHtml = "<span class='grace'>" +
                                htmlEscape(pitchToJianpu(
                                    correctedGracePitch(ne, data, n.channel),
                                    keys.at(n.startTicks))) +
                                "</span>";

                std::vector<std::pair<std::string, std::pair<int, int>>> tones;
                for (const auto& t : sorted) {
                    std::string num;
                    int hi = 0, lo = 0;
                    splitOctaveDots(pitchToJianpu(t.pitch, keys.at(t.startTicks)),
                                    num, hi, lo);
                    tones.push_back({num, {hi, lo}});
                }
                // 和弦列也要挂歌词：简谱里一列只有一个词位，落点和 MusicXML
                // 一致（那边写在整列的第一个音上）。早先这里把歌词参数写死成
                // 空串，于是「主旋律轨本身就是和弦」的曲子（钢琴独奏、人声
                // 加一句双音、或者用 --track 指到伴奏轨）整行歌词在 HTML 里
                // 凭空消失，命令行却照样报「挂上 N 字」——三端里只有 MusicXML
                // 留下这些字。chordColumn() 从 v1.8.0 起就带着 lyric 形参，
                // 这个调用点一直没给它传过值。
                std::string csyl = (ownsWord(n.startTicks) && !lyrics.empty())
                                   ? lyricForNote(n.startTicks) : std::string();
                // 和弦列的时值与单音同一套口径：表外档位拆成「和弦列 + 续列」，
                // 否则 5/16 / 7/16 拍号里整小节一个和弦会少画一截。
                std::vector<long> cparts;
                std::vector<long> cpartMark;
                planLongColumn(n.startTicks, durTicks, isMainTop, cparts, cpartMark);
                const long cheadMark = cpartMark.empty() ? 0 : cpartMark[0];
                const double chead = cparts.empty() ? beats
                                                    : (double)cparts[0] / data.division;
                std::string ccol = graceHtml + withArticulation(
                         withDyn(withChord(chordColumn(tones, chead, csyl),
                                           chordMarkFor(cheadMark > 0 ? cheadMark
                                                                      : n.startTicks)),
                                 dynMarkFor(cheadMark > 0 ? cheadMark : n.startTicks)),
                         ne.symbol());
                if (player) ccol = withTick(ccol, n.startTicks);
                emit(ccol, n.startTicks);
                if (!cparts.empty()) {
                    long off = cparts[0];
                    for (size_t k = 1; k < cparts.size(); k++) {
                        std::string ctail =
                            noteColumn("-", 0, 0, (double)cparts[k] / data.division, "",
                                       "", nullptr, octSpace);
                        if (k < cpartMark.size() && cpartMark[k] > 0)
                            ctail = withDyn(withChord(ctail, chordMarkFor(cpartMark[k])),
                                            dynMarkFor(cpartMark[k]));
                        emit(ctail, n.startTicks + off, true);
                        off += cparts[k];
                    }
                }
            }

            for (const auto* h : grp) prevEnd = std::max(prevEnd, h->n.startTicks + h->n.durationTicks);
            firstNote = false;
        }

        flushBeam();   // 收尾：把最后一条减时线画完再闭合小节
        flushSlur();   // 连音线同理，否则最后一组会整段消失
        body << "</span></span><span class='final-bar'></span></div></div></div>";
    }

    std::ostringstream html;
    html << "<!DOCTYPE html><html lang='zh'><head><meta charset='utf-8'>"
         << "<meta name='viewport' content='width=device-width,initial-scale=1'>"
         << "<title>" << htmlEscape(displayTitle) << "</title>"
         << R"(<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='0.9em' font-size='90'>1</text></svg>"><style>
*{box-sizing:border-box}
body{font-family:"Noto Serif SC","Source Han Serif SC","SimSun",serif;max-width:960px;margin:36px auto;background:#fff;color:#222;padding:0 20px}
h1{font-size:26px;text-align:center;color:#b03030;margin:0 0 6px;font-weight:700}
.meta{color:#888;margin-bottom:26px;font-size:13px;text-align:center}

.track{padding:16px 0;margin-bottom:6px;border-bottom:1px dashed #eee}
.track:last-of-type{border-bottom:none}
.track h3{margin:0 0 10px;font-size:14px;color:#666;text-align:center;font-weight:600}
.track h3 small{color:#aaa;font-weight:normal;font-size:12px}

/* 谱面：每行固定若干小节，行内横排。原来用 flex 自动换行，行宽参差不齐。 */
.staff{display:block;font-size:26px;padding:4px 0}
.row{display:flex;align-items:flex-start;padding-top:10px}

/* 一个小节 = 上层标记行 + 下层音符行。
   早先小节号/和弦/力度和音符挤在同一条 flex 基线上，"Cmaj7 ff 1̇" 看起来
   像一个词的三个字母，和弦与力度根本分不开。分层后标记行高度固定 17px，
   各小节的音符行也随之顶部对齐。 */
.measure{display:flex;flex-direction:column;border-left:1.5px solid #bbb;
         padding:0 0 0 9px;margin:0 16px 0 0}
.marks{display:flex;align-items:flex-end;gap:8px;height:20px;padding-bottom:3px;
       line-height:1;white-space:nowrap}
.barno{font-size:10px;color:#c9c9c9;line-height:1;align-self:flex-start}
.dyn{font-size:14px;font-style:italic;color:#999;line-height:1}
/* 段落名（MIDI 0x06 marker）与渐强渐弱：和力度同在标记行，用颜色区分 */
.section{font-size:11px;font-weight:700;color:#2f7a5a;line-height:1;
         border:1px solid #cbe3d6;border-radius:3px;padding:1px 4px;background:#f3faf6}
.wedge{font-size:12px;font-style:italic;color:#a36a2a;line-height:1}
/* 断音/重音/滑音浮在音符列右上角：不占宽度，也不压住上八度点 */
.artic{position:absolute;right:-8px;top:-3px;font-size:14px;line-height:1;
       font-weight:700;color:#a33;white-space:nowrap;pointer-events:none}
.tempo{font-size:11px;font-weight:600;color:#4a6fa5;line-height:1;
       border:1px solid #cdd8e8;border-radius:3px;padding:1px 4px;background:#f4f7fc}
/* 渐快 / 渐慢：与阶跃变速同为速度记号，但用棕色区分——它不是一条
   「从这个速度开始」的指令，而是一整段的走向，读者扫谱时该分得开 */
.tempo.ramp{color:#8a5a2b;border-color:#e4d3bb;background:#fdf8f0}
.meter{font-size:11px;font-weight:700;color:#8a5a2b;line-height:1;
       border:1px solid #e4d3bb;border-radius:3px;padding:1px 4px;background:#fdf8f0}
/* 倚音（装饰音）：小字上标，写在主音数字前面，不参与节奏计数 */
.grace{font-size:11px;color:#a36a2a;vertical-align:super;margin-right:1px}
/* 转调标记与拍号/速度同为「谱面事件」，但用紫红色区分，扫一眼就知道
   这里不是节奏变了、而是整段唱名换了。 */
.keychg{font-size:11px;font-weight:700;color:#7a3f7d;line-height:1;
        border:1px solid #e0cbe1;border-radius:3px;padding:1px 4px;background:#fbf5fb}
/* 复调轨按声部拆行时的小标签：同一条轨会连着出现好几行，靠它区分 */
.voiceTag{font-size:12px;font-weight:400;color:#6b7a8d;margin-left:2px}

/* 和弦标记：浮在它所管的那个音符上方，不占宽度。
   位置必须跟音符走——标记行是从左往右排的，一旦前面多了一个速度标记，
   和弦就被顶右移，和第 3 拍的和弦叠在一起（`C` 与 `Am` 会糊成一团）。
   .notes 留 14px 上边距当和弦带，浮标底边贴住音符列上沿：
   上面是小节号/力度/速度那一行，下面是音符，三者互不侵入。
   也不能改成普通同行元素：那会把这一拍的音符间距撑开，谱面就参差不齐。 */
.chordx{position:absolute;bottom:calc(100% + 4px);left:50%;transform:translateX(-50%);
        font-size:13px;font-weight:600;font-style:normal;color:#b03030;
        line-height:1;white-space:nowrap;pointer-events:none}
.trip{font-size:12px;color:#666;align-self:flex-start;margin-right:2px;line-height:1.6}
.notes{display:flex;align-items:flex-start;padding-top:18px}

/* 一字多音的连音线：每个字拖着唱的那几个音共一条弧线。
   谱面上方从下到上分三层：数字 / 连音线 / 和弦字母。存在连音线时把
   .notes 的上留白从 18px 抬到 36px，和弦浮标相应抬高，弧线落在中间
   那 12px 里；三者各占一层，弧线不会压到高八度点，也不会和和弦粘连。
   只给有连音线的那一轨加 hasslur，其余谱面行距保持原样。 */
.hasslur .notes{padding-top:36px}
.hasslur .chordx{bottom:calc(100% + 22px)}
.sgrp{position:relative;display:inline-flex;align-items:flex-start}
.sgrp::before{content:"";position:absolute;left:3px;right:3px;top:-13px;height:9px;
              border-top:1.5px solid #555;border-radius:50% 50% 0 0 / 100% 100% 0 0;
              pointer-events:none}

/* ---- 音符列 ----
   .note 的宽度只由数字决定：延音线用绝对定位挂在 .core 右侧，并通过 --n
   给右侧预留 padding。这样 .oct（八度点）和 .lyric（歌词）都会精确对齐数字。 */
.note{display:inline-flex;flex-direction:column;align-items:center;position:relative;
      margin:0 6px;vertical-align:top;padding-right:calc(var(--n,0) * 1.15em)}
.oct{display:flex;flex-direction:column;align-items:center;gap:2px;height:12px;flex:none}
.oct.low{margin-top:2px}
.oct i{display:block;width:5px;height:5px;border-radius:50%;background:#222}
.core{position:relative;display:inline-block;line-height:1.15}
.num{font-weight:600;font-size:26px;line-height:1.15;display:inline-block}
.exts{position:absolute;left:100%;top:50%;transform:translateY(-42%);
      display:flex;white-space:nowrap}
.ext{font-size:26px;line-height:1;margin-left:7px;color:#222}
.lyric{font-size:14px;color:#666;margin-top:3px;min-height:18px;line-height:1.2;white-space:nowrap}

/* 和弦：同一时刻的多个音竖向叠写，共用一个时值线。
   行高比单音列高，所以整行会被撑高——这是简谱表示和弦的固有代价。 */
.chordcol .core{display:inline-block}
/* 和弦的延音线对齐整个和弦的底部（最低音那一行），而不是垂直居中：
   居中的话看起来像只有中间那个音在延长。 */
.chordcol .exts{top:auto;bottom:2px;transform:none}
.stack{display:flex;flex-direction:column;align-items:center}
.tone{display:flex;flex-direction:column;align-items:center;margin:-7px 0}
.tone .oct{height:8px;gap:1px}
.tone .oct i{width:4px;height:4px}
.tone .num{font-size:24px;line-height:1.05}

/* 减时线：八分 1 条、十六分 2 条、三十二分 3 条 */
.eighth .num,.sixteenth .num,.thirtysecond .num{border-bottom:2px solid #222;padding-bottom:1px}
.sixteenth .num{box-shadow:0 4px 0 #222}
.thirtysecond .num{box-shadow:0 4px 0 #222,0 8px 0 #222}

/* 连成一条的减时线：一拍内的同组音符共用一条横线，而不是各自一小段。
   .bgrp 里取消逐音符的短线，改用一条跨全组的绝对定位线；十六分/三十二分
   再向下每 4px 叠一条平行线。line 的纵向位置 = 八度点区 + 数字行高，
   与 .num 的 border-bottom 原本所在的位置对齐。八度点区默认 12px；三个点
   起 .oct 被撑高到 19/26/33px，flushBeam 会把实际高度写进 --oct-h，减时线
   随之下移，否则会浮到数字上方、画进八度点区。 */
.bgrp{position:relative;display:inline-flex;align-items:flex-start}
.bgrp>.note{margin:0 4px}
.bgrp .num{border-bottom:none;box-shadow:none}
.bgrp::after{content:"";position:absolute;left:1px;right:1px;
             top:calc(var(--oct-h, 12px) + 1.15em - 1px);height:2px;background:#222}
.bgrp.b2::after{box-shadow:0 4px 0 #222}
.bgrp.b3::after{box-shadow:0 4px 0 #222,0 8px 0 #222}

/* 和弦的减时线只画在最下面那个音上：叠写的每个音各画一条，看起来像十六分音符 */
.chordcol .tone .num{border-bottom:none;box-shadow:none}
.chordcol.eighth .tone:last-child .num,
.chordcol.sixteenth .tone:last-child .num,
.chordcol.thirtysecond .tone:last-child .num{border-bottom:2px solid #222;padding-bottom:1px}
.chordcol.sixteenth .tone:last-child .num{box-shadow:0 4px 0 #222}
.chordcol.thirtysecond .tone:last-child .num{box-shadow:0 4px 0 #222,0 8px 0 #222}
.dotted .num::after{content:"";display:inline-block;width:5px;height:5px;border-radius:50%;
                    background:#222;margin-left:4px;vertical-align:middle}

.final-bar{display:inline-block;width:2px;height:34px;background:#333;margin-left:10px;
           align-self:flex-start;margin-top:26px;position:relative}
.final-bar::after{content:"";position:absolute;left:5px;top:0;width:4px;height:34px;background:#333}
.footer{color:#bbb;font-size:12px;text-align:center;margin:24px 0 10px}

@media print{
  body{max-width:none;margin:0;padding:0}
  .track{page-break-inside:auto;border-bottom:none}
  .measure{page-break-inside:avoid}
  /* 白纸上的对比度：屏幕上 #c9c9c9 的小节号印出来几乎是一片空白，
     #ddd 更是等于消失；页脚的 #bbb 同理。打印档位统一压到深灰，
     既不抢谱面的眼，也能在纸上读出「这一行是第几小节」。 */
  .barno{color:#777}
  .footer{color:#888}
}
@media (max-width:600px){
  .staff{font-size:20px}
  .num,.ext{font-size:20px}
  .lyric{font-size:12px}
}
</style>)";
    // 小节中途的力度浮标只在真的出现过时才带样式：没有这种记号的谱子
    // 输出必须逐字节不变（既有素材的零回归靠这条守住，不能无条件塞 CSS）。
    if (body.str().find("dynx") != std::string::npos)
        html << "<style>"
             << ".dynx{position:absolute;bottom:calc(100% + 4px);left:50%;"
                "transform:translateX(-50%);font-size:12px;font-weight:600;"
                "font-style:italic;color:#2f6f4f;line-height:1;"
                "white-space:nowrap;pointer-events:none}"
             << ".dynx.pair{left:0;transform:translateX(-115%)}"
             << ".hasslur .dynx{bottom:calc(100% + 22px)}"
             << "</style>";
    // 试听播放器的样式也只在开关打开时才写：不带 --player 的页面（以及所有
    // 既有素材）必须逐字节不变，这条是零回归的底线。
    if (player) {
        html << "<style>"
             << "#playerbar{position:sticky;top:0;z-index:9;display:flex;gap:14px;"
                "align-items:center;justify-content:center;flex-wrap:wrap;"
                "padding:8px 12px;margin:0 0 14px;background:#fff;"
                "border-bottom:1px solid #eee;font-size:13px;color:#555}"
             << "#playerbar button{font:inherit;font-weight:600;color:#b03030;"
                "background:#fff;border:1px solid #e3c9c9;border-radius:16px;"
                "padding:5px 16px;cursor:pointer}"
             << "#playerbar button:hover{background:#fdf3f3}"
             << "#playerbar .spd select{font:inherit;padding:2px 4px;margin-left:4px}"
             << "#playerbar .hint{color:#bbb;font-size:12px}"
             << "#pstat{color:#aaa}"
             << ".note[data-t]{cursor:pointer}"
             << ".note.playing{background:rgba(176,48,48,.09);border-radius:5px}"
             << ".note.playing .num{color:#b03030}"
             << "@media print{#playerbar{display:none}}"
             << "</style>";
    }
    // 固定了每行小节数，就得保证那一行打印时不被分页撕开：只护住 .measure
    // （基础样式里已有）仍会把一行拆成两页，剩下的半行看着像漏印。
    if (barsPerRow > 0)
        html << "<style>@media print{.row{break-inside:avoid;"
                "page-break-inside:avoid}}</style>";
    html << R"(</head><body>
)";
    // 播放器必须紧跟在 <body> 之后：position:sticky 只有在元素位于文档流前部
    // 时才「粘」得住，放到页尾就变成一个只能滚到底才看得见的按钮。
    if (player) html << playerBlock(playJson);
    // v1.90.0: meta line is assembled from MIDI text (track names,
    // lyric source). Escape every fragment: a legal 0x03 track name
    // <script>alert(1)</script> used to inject executable JS into the
    // generated HTML (the Pages web build was directly exposed).
    // keys.summary() already escaped once - do not double-escape it.
    html << R"(<h1>)" << htmlEscape(displayTitle) << R"(</h1>
<div class="meta">)"
         << htmlEscape(keys.summary(grid))
         << " ｜ " << htmlEscape(meterSummary(data))
         << " ｜ " << htmlEscape(keySource)
         << (tempoSummary(data).empty() ? "" : " ｜ " + htmlEscape(tempoSummary(data)))
         << (partSummary(data).empty() ? "" : " ｜ " + htmlEscape(partSummary(data)))
         << (pickupLabel(data).empty() ? "" : " ｜ " + htmlEscape(pickupLabel(data)))
         << (truncationLabel(data).empty() ? "" : " ｜ " + htmlEscape(truncationLabel(data)))
         << (timeBaseLabel(data).empty() ? "" : " ｜ " + htmlEscape(timeBaseLabel(data)))
         << (formatLabel(data).empty() ? "" : " ｜ " + htmlEscape(formatLabel(data)))
         << (controllerLabel(data).empty() ? "" : " ｜ " + htmlEscape(controllerLabel(data)))
         << (bendRangeLabel(data).empty() ? "" : " ｜ " + htmlEscape(bendRangeLabel(data)))
         << (bendFolded > 0 ? " ｜ 弯音修正后有 " + std::to_string(bendFolded)
                                  + " 个音越出 MIDI 音域，已按八度折回" : "")
         << (runningStatusLabel(data).empty() ? "" : " ｜ " + htmlEscape(runningStatusLabel(data)))
         << (portLabel(data).empty() ? "" : " ｜ " + htmlEscape(portLabel(data)))
         << (sysExLabel(data).empty() ? "" : " ｜ " + htmlEscape(sysExLabel(data)))
         << (bankLabel(data).empty() ? "" : " ｜ " + htmlEscape(bankLabel(data)))
         << (trackLabel(data).empty() ? "" : " ｜ " + htmlEscape(trackLabel(data)))
         << (data.drumNotesSkipped > 0 ? " ｜ 已跳过鼓轨" : "")
         << (lyricLabel.empty() ? "" : " ｜ " + htmlEscape(lyricLabel))
         << (expr.summary().empty() ? "" : " ｜ " + htmlEscape(expr.summary()))
         << "</div>" << body.str()
         << "<footer class='footer'>由 midi2jianpu v" M2J_VERSION " 生成</footer>"
         << "</body></html>";
    return html.str();
}

} // namespace m2j
