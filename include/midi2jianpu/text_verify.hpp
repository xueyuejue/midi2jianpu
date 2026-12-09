// text_verify.hpp - 文本谱自检：一小节印出来的拍数必须等于这一小节的拍号
//
// 这是简谱最硬的约束。读者按 token 数拍子：一小节少印一拍，后面每个音头
// 的位置就整体前移，谱子按着唱会越唱越早。而这类错在文本谱上极难看出来
// ——`0.` 是 1.5 拍、`0` 是 1 拍，两者只差一个点，读谱的人未必当场发现。
//
// 判据的**基准是内部网格 BarGrid**，不是页眉文字：
//   * 页眉那行「拍号=4/4 → 3/4(第3小节)」是给人看的摘要，用它当尺子等于
//     拿被检查对象自己的说法当标准（tests/check_bar_beats.py 就是这么做的，
//     所以它只能抓「摘要与谱面不一致」，抓不到「两边一起错」）。
//   * BarGrid 是三个输出层共用的那一份网格（弱起、变拍号、0x58 落在小节
//     中间被截断，全都在里面），拿它当尺子才叫自洽性检查。
//
// 豁免完全由模型给出，不靠启发式：
//   * 这一小节在网格里本来就不满（弱起小节、变拍号截断小节）→ 不判；
//   * 每条谱行的最后一小节（尾上休止按设计不补）→ 不判；
//   * 认不出的 token（本行放弃判定）→ 不判。
// 只有「网格说这一小节是整整一小节、谱面却印出别的拍数」才报。
#ifndef M2J_TEXT_VERIFY_HPP
#define M2J_TEXT_VERIFY_HPP

#include <string>
#include <vector>

#include "midi2jianpu/midifile.hpp"

namespace m2j {

// 一小节的核对结果。track/bar 都从 1 起给人看。
struct TextBarIssue {
    int line = 1;        // 第几条谱行（输出顺序，从 1 起）
    long bar = 0;        // 网格里的小节序号（0 起；报告里 +1 显示）
    double printed = 0;  // 印出来的拍数
    double want = 0;     // 这一小节的拍号拍数
    std::string text;    // 该小节原文（过长会截断）
};

struct TextVerifyReport {
    int lines = 0;      // 认出来的谱行数
    int bars = 0;       // 核对过的小节数
    // skipped 是下面四项之和（保留旧口径）。v1.211.0 起按**成因**分开记：
    // 只有前两项是「按设计不判」，后三项是本次根本没能核对，报告必须分开说。
    int skipped = 0;
    int skipLastBar = 0;     // 每条谱行的末小节：尾上休止按设计不补
    int skipShortBar = 0;    // 网格里本节本来就不满（弱起 / 变拍号截短）
    int skipUnparsed = 0;    // 认不出的 token，本行放弃判定
    int skipMisaligned = 0;  // 谱行小节数与模型不一致，起点无法确定
    int skipUnpaired = 0;    // 谱行描述对不上唯一一条 RowSpan
    int designSkipped() const { return skipLastBar + skipShortBar; }
    int uncheckedSkipped() const {
        return skipUnparsed + skipMisaligned + skipUnpaired;
    }
    std::vector<TextBarIssue> issues;  // 真问题：网格说是整小节，谱面却不满
    // `--no-quantize` 保留 MIDI 原始时值，时值只能吸附到最近的记谱档
    // （0.975 拍印成 `1`），个别小节拍数不满是这种模式的必然结果，
    // 不是缺陷。放到这里单独提示，不影响 ok()。
    // v1.244.0 起这一桶只收「归不了因」的：差额与模型算出的期望偏差
    // 对不上账的那些。对上账的照样分进下面两桶（逐 tick 相等的空档、
    // 方向与量级都对得上的档位吸附），因为成因不同、提示语也不同——
    // 把三者混在一句「只能吸附到最近档」里，等于替用户猜了成因。
    std::vector<TextBarIssue> approx;
    // 音头 / 时值本身不在 1/8 拍网格上的小节（MIDI 里 1780 tick 这种位置，
    // 人性化演奏与晚进声部都很常见）：简谱能记到的最小单位是 1/8 拍，
    // 余下不足 1/8 拍的部分**印不出来**，这一小节必然短一截。判据不是
    // 「差多少都给过」——差多少必须落在模型算出来的洞的上界之内，且印多了
    // （超过拍号）永远算缺陷。与上面 --no-quantize 的 approx 分开记账，
    // 因为成因完全不同，提示语也不同。
    std::vector<TextBarIssue> approxGrid;
    // 「印不出来的空档」这一类（v1.232.0）：不足半拍（八分休止）的空白一律
    // 不记休止符，那几 tick 既没有音符也没有休止符，这一小节必然短一截；
    // 反方向的成因相同——档位表里没有的音长向上取整（20 tick 的跨小节尾巴
    // 印成 `-%%`、220 tick 收成 `4_`），这一小节又会多出几 tick。两个方向
    // 都进这一桶，因为判据是**逐 tick 对账**而不是「不许超」：差多少必须
    // 正好等于模型算出的期望偏差（含符号），对不上就是分叉、进 issues。
    // 与 approxGrid 分开记，因为**判据强度不同**：approxGrid 用的是
    // 「方向对上、量级不超」，这一桶要求逐 tick 相等，所以三连音小节也敢
    // 放进来——旧版对三连音整类不给近似豁免，于是「人性化音头 + 三连音」
    // 的合法 MIDI 被判不守恒、退出码 5，谱面却一个字都没写错。不影响 ok()。
    std::vector<TextBarIssue> approxHole;

    // 整行一个小节都没印出来（谱行小标题写着「N 音符」，行里却只有小节线）。
    // 存小标题原文，报告里直接指认是哪一行。v1.194.0 之前这类输出能拿到
    // 「本次未做拍数核对」的中性结论——谱面明明是空的，自检却说不出问题。
    std::vector<std::string> emptyLines;

    bool ok() const { return issues.empty() && emptyLines.empty(); }
};

// 体检一段文本简谱（含页眉与小标题，与写盘的那一份逐字相同）。
// allowApprox=true 表示这次是 --no-quantize：拍数不满**不判缺陷、不影响
// 退出码**，但成因照样分开记（v1.244.0）——能对账的进 approxHole /
// approxGrid，只有真归不了因的才留在 approx。
TextVerifyReport verifyTextScore(const std::string& text, const MidiData& data,
                                 bool allowApprox);

// 一屏能读懂的结论。label 是素材名（如 sample.mid）。
std::string formatTextVerifyReport(const TextVerifyReport& r,
                                  const std::string& label);

}  // namespace m2j

#endif  // M2J_TEXT_VERIFY_HPP
