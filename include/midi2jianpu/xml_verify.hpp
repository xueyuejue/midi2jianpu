// xml_verify.hpp - 输出自检：把「口径已经冻结」的自洽性判据收进产品
//
// 判据分两类，处置方式不同：
//
//   * **自洽性**（本模块）：一份输出自己跟定义对不对得上——各 part 等长、
//     每小节时值 == 拍号、小节号连续（MusicXML 与 HTML 两侧都查）、part-list
//     与正文一致、短轨尾节是整小节休止、正文里没有 U+FFFD。这类判据不需要
//     任何旧版基线，对**用户自己的 MIDI** 同样成立，所以随产品出厂，
//     `--verify` 现场就能查。
//   * **回归性**（留在 tests/*.py）：同一份素材，新版与旧版的输出应当逐字节
//     一致。这必须同时跑两个可执行文件再比对，Python 侧的 subprocess +
//     difflib 是更合适的工具，本模块不掺和。
//
// 换句话说：这里回答「这份谱对不对」，tests/check_*.py 回答「这次改动动了
// 别的地方没有」。两边判据互不替代，也互不共享代码——Python 那侧是独立
// 实现，正好能抓到本模块与 writer 一起犯的同一个错。
#ifndef M2J_XML_VERIFY_HPP
#define M2J_XML_VERIFY_HPP

#include <string>
#include <vector>

namespace m2j {

// 一处自检问题。where 定位到输出 / part / 小节，what 是判定结论。
struct VerifyIssue {
    std::string where;
    std::string what;
};

// 一次自检的结果。
struct VerifyReport {
    std::vector<VerifyIssue> issues;
    int parts = 0;             // MusicXML 里的 <part> 个数
    int measures = 0;          // 每个 part 的小节数（各 part 等长）
    int implicitMeasures = 0;  // 其中标了 implicit="yes" 的弱起 / 被截短小节
    bool htmlChecked = false;  // 本次真的拿到 HTML 并查过它的结构
    int htmlTracks = 0;        // HTML 里实际铺出来的谱轨条数
    int htmlBarnos = 0;        // 其中真正印出来的小节号个数（单小节曲子为 0）

    // 「小节号连续」是关系断言，必须有比较对。这两个数记的是**真比过几对**
    // 相邻号：单小节谱表一对都没有（v1.215.0 之前照样印「连续」，133 份
    // 素材里 49 份踩这条，见 formatVerifyReport 里的注释）。
    int xmlBarPairs = 0;       // MusicXML 侧比过的相邻小节号对数
    int htmlBarPairs = 0;      // HTML 侧比过的相邻小节号对数
    int xmlFirstBars = 0;      // 核过首小节号的 part 数（每个 part 一个）
    // number 是 xs:string，可以不是十进制（如 "R2"）。读不出来的号不能
    // 当「没有相邻两节」——那是两个数，一个是「核过」，一个是「没核到」。
    int xmlBarUnreadable = 0;  // 因节号读不出而没比成的相邻对数
    // 多 part 的「逐节号对齐」也是关系断言，必须有比较对：所有 part 都
    // 是零小节时一对都没比过，旧报告照样说「N 条谱表逐节号对齐」。
    int xmlPartAlign = 0;      // 各 part 与首个 part 比过的同位置小节号次数

    // 下面这些是「核到了多少」的实测量，结论句只说这些数，不说没数的
    // 结论（v1.210.0：旧结论句对 168 个 part 里的 159 个宣称「尾节均为
    // 整小节休止」，而那些 part 的末节全是实音，一个小节都没核到）。
    int emptyMeasures = 0;     // 无实音、按整小节休止核过的小节数
    int timeChecked = 0;       // 真核过「时值合计 == 拍号」的 (part,小节) 次数
    int fracMeasures = 0;      // 因含非零小数时值、按整 tick 无法核的小节数
                               // （v1.217.0：不能默默跳过——「核过 N 节」与
                               // 「有 M 节没核」必须分开说，v1.211 的口径）
    int lyricChecked = 0;      // 核过内容模型的 <lyric> 个数
    int dirVoiceChecked = 0;   // 核过「声部号有对应音符」的 <direction> 个数
    int twoStaffParts = 0;     // 声明了 <staves>2 的 part 数（跨谱表判据的前提）

    // v1.216.0：这两个也是「前提 ≠ 实测量」的两处遗留。原报告印
    // 「<octave> 在 0~9 内」是一句固定文案，一份全休止谱（一个 <pitch>
    // 都没有、自然一个 <octave> 都没有）照样说「在范围内」；「同一 <voice>
    // 不跨两行谱」用的是 twoStaffParts ——那只是「有几条 part 声明了两行谱」，
    // 一条声明了 <staves>2</staves> 却全是休止的谱表，一处都没核过。
    int octaveChecked = 0;     // 真按 xs:integer 词法核过范围的 <octave> 个数
    int voiceStaffChecked = 0; // 真核过「同一小节里 (voice, staff) 不冲突」的音符数

    bool ok() const { return issues.empty(); }
};

// 体检三端输出。任一参数传空串表示「本次没生成这端」，跳过它的检查。
//   text : 文本简谱（含页眉）
//   html : HTML 谱面
//   xml  : MusicXML
VerifyReport verifyOutputs(const std::string& text, const std::string& html,
                           const std::string& xml);

// 一屏能读懂的结论：通过时一行摘要，失败时逐条列出。
// label 是素材名（如 sample.mid），作为前缀进每条问题，便于对照。
std::string formatVerifyReport(const VerifyReport& r, const std::string& label);

}  // namespace m2j

#endif  // M2J_XML_VERIFY_HPP
