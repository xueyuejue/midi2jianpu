#pragma once
// musicxml_writer.hpp - 把 MIDI 数据导出为 MusicXML（可被 MuseScore 打开）
#include "midi2jianpu/midifile.hpp"
#include "midi2jianpu/notation.hpp"
#include <string>

namespace m2j {

// 生成 MusicXML 3.1 文档
// lyricLines 非空时，旋律轨会写出 <lyric> 与一字多音的 <slur>。
// 默认 nullptr 保持「只导谱、不带词」的旧行为。
//
// octaveFolded 非空时，回填「低于 C0、被折回记谱的音数」。MusicXML 的
// <octave> 只允许 0~9，而 MIDI 音高 0~11 落在 C-1~B-1，格式里根本表示不了；
// writer 按整八度折回（音级不变），调用方据此如实提示，与 --transpose 的
// 折回口径一致。
//
// bendFolded 非空时，回填「弯音修正后越出 MIDI 音域（0~127）、被折回记谱的
// 音数」。RPN 弯音范围的规范上限是 48 半音，C8(108)+48=156 已经越界：旧实现
// 照原样传出，<octave> 写出 12（XSD 判整份文件非法）、文本谱写出 8 个八度点。
// 折回发生在 notation.cpp 的 foldBendPitch()，三端共用。
std::string renderMusicXml(const MidiData& data, const KeyEstimate& key,
                           const std::vector<LyricLine>* lyricLines = nullptr,
                           int* octaveFolded = nullptr,
                           int* bendFolded = nullptr);

} // namespace m2j
