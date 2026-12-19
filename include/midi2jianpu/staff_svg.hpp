#pragma once
// staff_svg.hpp - 把本项目生成的 MusicXML 渲染成自包含 SVG 五线谱
//
// 设计要点（v1.299.0）：
//   1. 输入是 renderMusicXml() 的**产物文本**，不是 MidiData。五线谱的
//      音名拼写、跨小节连音、连梁、歌词音节、力度/演奏法、调号/拍号都在
//      MusicXML 里已经判过一遍；再开第二条从 MidiData 出发的判据只会
//      产生「两边各自对、合起来说谎」的分叉（#66 / #70）。
//   2. 输出是纯 SVG 文本：无外链、无脚本、无时间戳，同一输入逐字节同输出；
//      命令行落盘、WASM 导出、网页下载走的是同一个函数。
//   3. 解析失败返回空串，调用方必须当错误处理，不能把半张谱交出去。
#include <string>

namespace m2j {

std::string renderStaffSvg(const std::string& musicXml);

} // namespace m2j
