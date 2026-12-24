# 构建与运行

项目为**纯 C++17、零第三方依赖**，只有一个 CMake 工程，产出命令行程序、单元测试与（可选的）WebAssembly 模块。

## 依赖

| 项目 | 要求 |
| --- | --- |
| 编译器 | MSVC 2019+ / GCC 9+ / Clang 10+（需 C++17） |
| CMake | 3.14 及以上 |
| Emscripten | 仅在编译网页版 WASM 时需要 |

无第三方库：SMF 解析、调性识别、和弦检测、HTML/MusicXML 生成全部手写在 `src/` 里。

## 命令行版

```bash
cmake -B build -S .
cmake --build build --config Release
```

产物位置：

- Linux / macOS：`build/midi2jianpu`
- Windows（Visual Studio 生成器，多配置）：`build/Release/midi2jianpu.exe`
- Windows（Ninja / NMake，单配置）：`build/midi2jianpu.exe`

```bash
./build/midi2jianpu 你的歌曲.mid
```

导出五线谱（SVG，自包含矢量图，不依赖 GDI+ 或第三方库）：

```bash
./build/midi2jianpu 你的歌曲.mid --svg 五线谱.svg
```

SVG 由 `renderStaffSvg()` 从同一份 MusicXML 渲染；网页版通过 `_midi2jianpu_staff_svg` 导出同一个结果，下载按钮与命令行同源。

> **中文乱码提示**：源码含中文注释与中文字面量。CMake 已为 MSVC 自动加上 `/utf-8`，若你手动调用 `cl.exe` 编译，请务必自行加 `/utf-8`，否则帮助信息与谱面标题会变乱码。

### 一键脚本（Windows，随仓库走）

`build/build_local.cmd`、`build/build_test_local.cmd`、`build/build_wasm.cmd` 是本机
沙箱里绕开 `vcvars64.bat`（它要查注册表，部分环境会被拦）的一键编译脚本，
`.gitignore` 单独放行 `build/*.cmd`，所以它们会随仓库一起 clone / 绿色复制。
脚本用 `cd /d "%~dp0.."` 从自身目录回到仓库根，**不再写死任何盘符或绝对路径**。

换电脑时若工具链位置不同，先设同名环境变量即可覆盖，不必改脚本：

| 变量 | 缺省值 | 用途 |
| --- | --- | --- |
| `VCT` / `SDK` / `SDKV` | 本机 VS2022 Community 与 Windows SDK 路径 | CLI 与单元测试 |
| `EMSDK` | 仓库上级 `../tools/emsdk` | WASM |

`EMSDK` 会经 `%%~fI` 规范化成绝对路径再进 `PATH`：路径里残留 `..\..` 会让
Emscripten 的 sanity 检查误判配置变化，清掉 sysroot 缓存并重编上千个系统库。

## 测试

### 单元测试（2587 项）

```bash
cd build && ctest --output-on-failure
# 或直接跑
./build/test_basic
```

成功时输出 `共 2587 项，失败 0 项 -> 全部通过`。

覆盖范围：调性识别、各调八度基准、升降号书写（含降号调）、时值后缀、三连音、同音合并、和弦检测、移调、MusicXML 小节时长与 `<chord/>`，以及二十一组解析层回归——**鼓轨过滤**、**旋律轨判定**、**变速 tempo map 秒数换算**、**弱起小节网格**、**歌词分配与一字多音区间**、**MIDI 内置歌词规整与精确对齐**、**拍号 map 与逐小节网格**、**调号 map（中途转调 / KeyMap）**、**五声调式宫音判定（正音落音才报调式名 / 偏音落音说「不在五声内」/ 无音符时不冒充）**、**TempoTimeline 与 LRC 变速对齐（tick/秒往返、乱序去重、offset、多时间戳、旧签名对照）**、**ExpressionMap 演奏表情（力度六档 / 渐变 / 断奏 / 重音 / 滑音 / 颤音 / 段落 / 通道隔离 / 开关 / 节奏混合时不误判）与解析层 velocity、原始时值、多轨事件排序**、**GM 音色名（英文全名 / 中文译名覆盖）、`0xC0` 解析（通道 → GM 音色号）、声部乐器标注 `listParts` / `partSummary`、倚音检测与通道隔离、无 0xC0 / 等间隔流零标注回归**、**和弦转位（低音非根音才写斜杠 / 和弦外音不写）、`Bm7b5` 与 `G7sus4` 的类型扩充、`ChordMark` 的结构化字段（rootPc / kind / kindText / bassPc）**、**速度曲线折叠（`tempoMarksOf`：渐变 / 阶跃 / 抖动退化 / 5% 跨度阈值 / 一拍聚簇阈值 / 曲首独立阶跃 / 页眉文案）**、**长音跨小节（6 拍 / 10 拍时值不被截断、延音段写成 `-` 而非休止符、复调轨 4 拍和弦不被门限放大、断奏轨门限还原仍生效）**、**同轨复调（`splitVoices`：同拍同值算和弦 / 同拍不同值拆声部 / 重叠拆声部 / 超上限退化并截短 / 倚音 skip）、复调 MusicXML 的 `<backup>` 与逐小节时值守恒、单声部零 `<backup>` 回归**、**RPN 弯音范围（按通道隔离 / 中途改范围不倒灌 / 跨轨设定 / CC38 音分微调 / 同 tick 后写覆盖 / 非法值兜底 / 提示文案）**、**running status 生命周期（歌词 meta / SysEx / System Common 之后取消、0xF8 与 0xFE 实时消息不改变、省略状态字节按最后一条通道状态补回、补回 CC 的两字节数据、通道归属不变、规范写法零回归、提示文案）**、**MIDI Port / Channel Prefix（端口隔离踏板 / 弯音范围 / RPN 状态表、端口不跨轨继承、同轨中途改端口、FF 20 不重定向通道消息、端口 255 逻辑通道不越界、鼓轨按低 4 位、GM 音色与 CC11 归逻辑通道、无端口声明零回归、提示文案）**、**SysEx 鼓模式（GS/XG 把任意 part 设为鼓 / mode=0 普通乐器对照 / 三种 Reset 按时间撤销 / 末轨 SysEx / 通道 10 改回钢琴 / 无关 SysEx 零回归 / 同 tick 后写覆盖 / 端口隔离 / 提示文案）**、**Bank Select 与音色时间轴（CC0=127 指定 XG 鼓组 / 普通音色库对照 / CC0 改回 0 后恢复旋律 / 末轨 setup / GM Reset 撤销 / 端口隔离 / 缺 0xC0 不切鼓 / 通道 10 普通音色设定不改回旋律 / programAt 按 tick 取音色 / channelProgram 兼容回退 / 普通 GM 文件无提示）`、`--track` 全事件表隔离（默认不隔离 / 选中轨只留该轨音符 / 别轨歌词·CC11·CC7·CC64 踏板·弯音不串入 / 别轨踏板不给选中轨补长时值 / 全局速度·拍号·调号·Marker·RPN 弯音仍保留 / 空轨与越界报错 / format 2 选段 / 提示文案）**、**CC66 持音踏板（只保持踩下瞬间正按着的键 / 与 CC64 叠加 / 迟滞死区 / 通道隔离 / 同键重击 / 强制清音 / 未抬踏板收束 / --track 隔离 / 诊断文案）**、**渐强渐弱的通道归属（同 tick 相反渐变分列 / inRange 按通道过滤 / 全局段落名可见 / 不传通道保留全量 / 全局标记排序 / 力度档位与渐变一致）**、**CC67 软踏板（只衰减踩下区间内起音的 velocity / 时值不动 / CC11 力度表不动 / 通道隔离 / 迟滞死区 / 未抬踏板收束 / 别轨事件与 --track 隔离 / 与 CC64 同曲叠加 / 力度下限 / 诊断文案 / 无 CC67 零回归 / 系数可配：默认 0.7、scale=1.0 不衰减、scale=0.0 关闭、纯整数公式零漂移、CLI 与网页共用同一字段）**、**257 轨的音符归属（`active` 表的 key 里轨号占几位：挤在低 8 位会让轨 0 与轨 256 撞成同一个键）**、**VLQ 四字节上限（delta / meta 长度 / SysEx 长度三处入口：5 字节回绕不再凭空造音符或吞字节、4 字节前导零仍合法、半途截断照旧计一次）**、**极端移调按八度折回（±60 内推出 MIDI 音域按八度归位且只计音符数不计步数、折回保音级、整八度调号不动、midiNoteName / MusicXML 对负 pitch 向下取整）**、**SMF chunk 边界重同步（轨前 / 轨间私有块按长度跳过、长度少写 / 多写靠 EOT 锚点校正、歌词与 SysEx 里字面 MTrk 不误判、真截断与 chunk 修复的提示合并）**、**MusicXML 键盘大谱表（宽音域键盘声部声明两行谱、上下谱号各一、音符带 `<staff>` 归属、谱表间 `<backup>` 切游标、净时值守恒、非键盘音色与窄音域不误判）**、**MusicXML 小节中途变速（同小节多个阶跃全部保留、`<offset>` 标回小节内拍位、小节线上的速度不多写 `<offset>`、渐慢落定点带 offset）**、**MusicXML 小节中途换力度档（`dynamicStepsInside` 取小节内孤立换档、`<offset>` 标回拍位、小节线换档不写 offset、渐变段内部中间档位不重复印、被顶掉的档位不再整条丢失）**、**文本谱 / HTML 的同一处换档（`lastDynTick` 游标逐个音头印 `[p]`、HTML 浮标 `dynx` 挂到音头、CSS 仅在用到时随页输出、渐变段内部不逐点印）**、**文本谱同拍和弦并格（同拍三音印成 `1,+3,+5,`、时值只写一次、先后发音不并格、各音保留自己的八度记号、旧写法 `3, - - -` 不再出现）**、**时值折算（3.75 拍拆成 `0 - -` + `-_.`、音符与休止同口径、不越过小节线、未顶到小节线的零头仍记最近档不碎片化、倚音前面的休止照常印出）**、**门限空档并进前一个音（`restGateTicks()` 与三端共用同一门槛、400/480 的四分音符补成整拍、真四分休止不被并掉、16 分击打不被拉长、MusicXML 不再补出 16 分休止）**、**复调轨按声部补空档（贪心 lane 分组求本声部下一音头、左手全音符不被截断、复调轨里的真休止与 16 分击打仍守住、三端都是 4 拍）**、**复调轨门限因子按声部估（整轨音头切短 ioi 导致门限样本被丢、`laneGate` 只对被误丢的音生效、全局 `gate` 保持旧值、连奏声部与末音不虚增、单声部轨零影响、三端都是整拍）**、**MusicXML 休止符时值一致性（不规则间隙拆成标准时值之和、每个休止符 duration 与 type/dot 严格一致、小节总时长守恒、精确档逐字节不变、不足 64 分音符的余量保留旧兜底、全小节休止 measure=yes 豁免、10 tick 间隙不丢时长）**、**文本谱休止符精确拆段（小节中间 1.75 / 1.25 拍拆成 `0. -=` / `0 -=`、两小节各守恒 4 拍、小节末旧写法与精确档逐字节不变、0.958 拍零头保留兜底、末小节也不再少拍）**（都在内存里现构造最小 SMF，不依赖 fixture 文件）；另含外部歌词字节归一（UTF-16 LE/BE BOM、GBK、Shift-JIS、CP1252）、JSON 转义键名与裸控制字符的纯逻辑单测。

### 冒烟测试（端到端，验证 README 承诺的每个参数）

需要 Python 3（只用标准库）：

```bash
python tests/fixtures/make_fixture.py     # 生成 121 份 .mid 素材（含 tempolrc / expression / parts / chords / tempo_ramp / long_tie / polyphony / smpte / smpte_tempo0 / pitch0 / format2 / aftertouch / retrigger / dangling / twolyrics / pedal / allnotesoff / cc7volume / pedal_channels / pedal_hysteresis / bendrange_channels / bendrange_timeline / bendrange_crosstrack / running_meta / running_sysex / running_realtime / running_standard / port_pedal / port_bend / port_prefix / port_prefix_base / port_standard / sysex_gs_drum / sysex_xg_drum / sysex_gs_normal / sysex_gs_reset / sysex_gm_reset / sysex_xg_reset / sysex_conductor / sysex_ch9_normal / sysex_ch9_drum / sysex_unknown / sysex_port_drum / bank_xg_drum / bank_normal / bank_switch_back / bank_conductor / bank_port / bank_reset / bank_ch9_plain / bank_no_program / program_timeline / diag_consistency / track_pedal / track_rpn_setup / track_conductor / track_leak / track_leak_base / track_empty / track_fmt2 / truncated / sostenuto / dyn_channels / soft_pedal / chunk_resync / wedge_tracks / oversized_len / voice_trio / grand_staff / midtempo / dyn_step / transpose_key / overfull / gate_gap / poly_gap / poly_gate / rest_split / rest_midbar / html_dots / html_rests / beam_levels / beam_hooks / staff_switch / grand_staff_wedge / utf8_marker / legacy_gbk / legacy_sjis / legacy_utf8 / gbk_ext / huge_delta / stray_events / stray_pedal / stray_diag / late_note / absurd_meter / html_meta_inject / midbar_meter / octave_extremes / beam_octave / longbar / section_struct / odd_meter / offgrid_rest / rest_hole_nextbar / triplet_crossbar / grace_hole_dev）+ 3 份变速 LRC；另有 3 份 `edge/` 边界素材（`stray_lead.mid` 空谱、`short_meter.mid` 空首小节变拍号、`grace_bend_after.mid` 倚音弯音窗口）不参与逐份三端审计，由冒烟 / WASM 冒烟与 C++ 单测单独守护
python tests/smoke.py build/midi2jianpu   # Windows 换成 build\Release\midi2jianpu.exe
python tests/smoke.py --self-test        # 28 项 CI 失败报告自测（不编译也能跑）
python tests/check_xml_durations.py --self-test   # 27 项 MusicXML 时值自测（不编译也能跑）
python tests/check_xml_durations.py               # 全部 131 份素材逐个 note 校验
python tests/check_xml_beams.py --self-test       # 39 项 MusicXML 连梁自测
python tests/check_xml_beams.py                   # 全部 131 份素材 <beam> 结构审计
python tests/check_xml_staff.py --self-test      # 43 项大谱表方向记号自测
python tests/check_xml_staff.py                  # 全部 131 份素材方向记号谱表归属
python tests/check_bar_beats.py --self-test        # 52 项文本谱拍数自测（不编译也能跑）
python tests/check_bar_beats.py                    # 全部 131 份素材 + edge/ 1 份拍数守恒
python tests/check_decl_order.py --self-test      # 17 项声明顺序自测（不编译也能跑）
python tests/check_decl_order.py                  # 合成 5 份双轨声明(tick 0/480/960)取后写 + PLAY 表(tick,usec)顺序
python tests/check_html_dots.py --self-test         # 44 项 HTML 附点自测
python tests/check_html_dots.py                    # 全部 131 份素材 HTML 附点一致性
python tests/check_html_rests.py --self-test        # 96 项 HTML 休止符自测
python tests/check_html_rests.py                   # 全部 131 份素材 HTML 休止符精确性
python tests/check_three_way.py --self-test         # 19 项三端结构守卫自测
python tests/check_three_way.py                    # 全部 131 份素材三端结构一致性
python tests/check_random_score.py --self-test    # 88 项随机小曲守卫自测（不编译也能跑）
python tests/check_random_score.py                 # 随机生成 24 份合法小曲：三端结构一致且 --verify 不误判
python tests/check_pitch_truth.py --self-test      # 49 项源音高守卫自测（不编译也能跑）
python tests/check_pitch_truth.py                  # 谱面音高 vs 源 MIDI 音高（独立 SMF 读入器）
python tests/check_xml_structure.py --self-test    # 41 项 XML 结构守卫自测
python tests/check_xml_structure.py                # 全部 131 份素材严格解析 / 时值守恒 / 元素顺序 / HTML 配对
python tests/check_xml_player_pitch.py --self-test  # 43 项跨端音高守卫自测
python tests/check_xml_player_pitch.py              # 全部 131 份素材 + edge/ 3 份：MusicXML <pitch> 多重集 == 网页试听 PLAY 音高多重集，连音线合成后起点/时值逐个相等（带倚音的份不核）
python tests/check_utf8.py --self-test             # 28 项 UTF-8 守卫自测
python tests/check_utf8.py                         # 三端产物逐份严格 UTF-8 解码 + MusicXML 严格解析
python tests/check_cli_matrix.py --self-test       # 53 项 CLI 参数矩阵自测
python tests/check_cli_matrix.py                   # 全部 131 份素材参数矩阵 / 轨扫描 / 移调八度与调号不变量
python tests/check_key_spelling.py --self-test     # 38 项调名自洽自测（不编译也能跑）
python tests/check_key_spelling.py                 # 34 种 --key 写法自洽：页眉 1=X / <fifths> / 根音名
python tests/check_verify_buckets.py --self-test   # 41 项自检报告分桶自测（纯逻辑）
python tests/check_verify_buckets.py               # 全部 131 份素材 + edge/ 3 份 × 默认 / --no-quantize：三桶记账 + 空桶必须为空 + 洞的名单与拍数守卫对表
python tests/check_dyn_marks.py --self-test        # 58 项力度记号三端对账自测（纯逻辑）
python tests/check_dyn_marks.py                    # 全部 131 份素材 + edge/ 3 份 + 14 份内存生成的样本：三端同批 + 逐小节对位 + 声明与实印 + 三路负向
python tests/check_chord_marks.py --self-test        # 27 项和弦记号三端对账自测（纯逻辑）
python tests/check_chord_marks.py                    # 全部 131 份素材 + edge/ 3 份：三端同批 + 逐小节对位 + 词表闭合 + 声明与实印 + 两路选项
python tests/check_artic_marks.py --self-test      # 27 项演奏法记号三端对账自测（纯逻辑）
python tests/check_artic_marks.py                  # 全部 131 份素材 + edge/ 3 份：三端同批 + 逐小节对位 + 声明与实印 + 三条选项路
python tests/check_wedge_marks.py --self-test     # 26 项渐强渐弱楔形三端对账自测（纯逻辑）
python tests/check_wedge_marks.py                 # 全部 131 份素材 + edge/ 3 份：三端方向同批 + 含楔形小节数 + 声明与实印 + 三条选项路
python tests/check_section_marks.py --self-test    # 48 项段落名三端对账自测（纯逻辑）
python tests/check_section_marks.py                # 全部 131 份素材 + edge/ 3 份 + 1 份内存生成的「旋律不在第一条轨的段落名」：三端名字同批 + 归属行一致 + 小节位置 + 声明与实印 + 三条选项路
python tests/check_row_marks.py --self-test        # 41 项变拍号 / 转调逐行落点三端对账自测（纯逻辑）
python tests/check_row_marks.py                    # 全部 131 份素材 + edge/ 3 份 + 1 份内存生成的「中段同时变拍号与转调」：每条谱行都要标 + 三端同小节同取值 + 各 part 的 <fifths> 序列相同 + --no-dynamics 一个不少 + 三条选项路
python tests/check_tempo_marks.py --self-test      # 47 项速度记号三端对账自测（纯逻辑）
python tests/check_tempo_marks.py                  # 全部 131 份素材 + edge/ 3 份 + 3 份内存生成的「同小节三次变速 / 变速落在无音符小节 / 相邻两拍各变一次速」：页眉链 / HTML 标记行 / MusicXML 速度块三端同批 + 同小节位置 + 声明==实印 + --no-dynamics + 三条选项路
python tests/check_lyric_sync.py --self-test       # 24 项三端歌词守卫自测
python tests/check_lyric_sync.py                   # 和弦列 / 同音相接 / 同轨复调 / 倚音与合法 pitch 0 的 14 组素材
python tests/check_html_hints.py --self-test         # 17 项网页提示同源自测
python tests/check_html_hints.py                    # docs/index.html 的 29 组规则
python tests/fuzz_parse.py --self-test              # 53 项 fuzz 突变算子自测（含 player 脚本不变量与敌对矩阵结构）
python tests/fuzz_parse.py                          # 12 类突变 × 600 次（3 种子）+ 每个突变强制边界矩阵，零崩溃 / 零不变量
python tests/check_bar_beats.py --regress <旧版exe>  # 结构性零回归
```

覆盖 `--key` / `--track` / `--transpose` / `--musicxml` / `--html` / `--lyrics` / `--no-midi-lyrics` / `--pickup` / `--no-pickup` / `--no-key-changes` / `--gong` / `--no-pentatonic` / `--no-dynamics` / `--player` / `--bars` / `--output` / `--verify` / `--help` / `--version` 全部参数，并校验导出的 XML 里 `duration` 为整数、和弦音带 `<chord/>`，带歌词时 `<lyric>` / `<slur>` 成对且 `<notations>` 排在 `<lyric>` 之前，变拍号时只有变化小节重写 `<time>`、转调时只在变化小节重写 `<key>`（每个声部 `0 / 2 / -1` 三个 `<fifths>`）、五声调式时加一条 `<words>` 调式标记。

`--self-test` 是 CI 失败报告的自测（28 项，纯逻辑、不加载 CLI、不读 MIDI 素材）：校验 `tests/ci_report.py` 的注解转义、注解条数上限、step summary 全量清单、异常上报，以及「本地手工跑不产生任何 `::error` 行」。CI 里单独一步先跑它，保证「冒烟失败时能把失败项送到 annotations」这条诊断通道本身可靠；否则 CI 红了却拿不到 job 日志时，仍然只能看到一句 `Process completed with exit code 1.`。

其中 `drums.mid` 专测打击乐轨：鼓轨有 192 个音符（远超旋律的 8 个），谱面里不能出现 `[Drums]`、不能出现鼓的音高，旋律轨必须判给单声部的 Vocal。

`melisma.mid` 专测一字多音：一行 LRC 只有 4 个字，旋律却在两小节里唱 8 个音。四个字必须分到两小节（早先顺序分配会把它们全塞进第一小节，第二小节看着像漏词）；每个字还要在 HTML 里对应一条 `class='sgrp'` 的弧线、在 MusicXML 里对应一对 `begin`/`end` 与成对的 `<slur>`。

`karaoke.mid` 专测 MIDI 内置歌词（`0x05`）：事件流里混着 `@KMIDI` 元数据、`-`/`_` 延续符、`/` 换行、`+` 续行前缀、中文标点和英文单词 `Hello `，规整后应得到 5 个音节（你好世界Hello）、3 组一字多音；不带 `--lyrics` 也要在 HTML 和 MusicXML 里出词，`--no-midi-lyrics` 则完全无词，显式 `--lyrics` 时以 LRC 为准。伴奏是柱式和弦，顺便验证「歌词所在轨」能把旋律轨判对。

`harmony.mid` 专测和声粒度与变速：钢琴一小节换两次和弦（`| C Am | F G |`），conductor 轨在第 5 小节把速度从 120 改成 90。断言要求同一小节里同时出现 `[C]` 与 `[Am]`（小节起点和弦在标记行、第三拍和弦浮在音符上方各算一个），且速度标记只印在第一行谱上（两轨各印一遍会出 4 个而不是 2 个）。

减时线连通也在这一组里校验：三连音必须是「一条线 + 一个 3」，不能被时值表最近的 0.375 档误判成附点十六分（两条线加一个点）。

`meter.mid` 是**混合压力素材**，用来回答「分开测都过、混在一起会不会互相带偏」：4/4 ×2 → 3/4 ×2 → 6/8 ×2，同时在第 3 小节把 120 改成 90 BPM，伴奏轨重复声明同样的 `0x58`，通道 10 放 6 个鼓点，Vocal 轨每个音头写一个 `0x05` 歌词事件（其中 2 处 `-` 延续）。断言覆盖：曲首拍号是 4/4 而不是 6/8、页眉摘要、两个拍号标签、6 个小节时长为 `1920/1920/1440/1440/1440/1440`、MusicXML 只在第 1/3/5 小节写 `<time>`、24 个歌词字与 2 对 slur、鼓轨被丢弃、且**没有**误判出弱起。

`modulation.mid` 是**转调混合压力素材**：12 小节 4/4，第 1/5/9 小节依次把 `0x59` 调号写成 `sf=0 / +2 / -1`（`1=C → 1=D → 1=F`），第 5 小节同时把 120 降成 90 BPM，伴奏轨在 tick 0 和第 5 小节重复声明调号，通道 10 放 12 个鼓点，Vocal 轨每个音头写一个 `0x05` 歌词事件（2 处 `-` 延续）。**三段旋律每小节第一个音都是同一个 C4=60**，所以断言可以直接锁住「三段分别记作 `1` / `#6,` / `5,`」——唱名不随调变就等于功能没生效。其余断言覆盖页眉转调链、`[转1=D]` / `转 1=D` 标记、`--key G` 时整条链平移成 `1=G → 1=A → 1=C`、`--no-key-changes` 时全曲一个调、每声部在第 1/5/9 小节写 `<fifths>` 为 `0/2/-1`、以及降号调里 Bb 和弦不写成 A#。

`pentatonic.mid` 是**五声调式对照素材**：8 小节全用 C 宫五声 `C D E G A`，终止音落在 G，且文件**故意不写 `0x59`**。KS 会把它判成 G 大调（`1=G`），校正后必须是 `1=C 大调 · G 徵调式（宫音 C）`，第一小节记作 `1 2 3 5`；`--no-pentatonic` 回到 `1=G`，`--gong F` 强制 `1=F`。另有两个对照轨分别塞进一个偏音（六声，仍应检出）和两个偏音（七声，必须交回 KS）。因为终止音是 G，`--gong D` 时 G 成了清角：标签必须改口成 `宫音 D（落音 G 是清角，不在五声内）`，不能写「G 宫调式（宫音 D）」——宫调式的主音必须就是宫音，这两句互相打架。12 个宫音里只有 C（徵）/ Eb（角）/ F（商）/ G（宫）/ Bb（羽）这 5 个能给出自洽标签，其余 7 个都是这条路径。

`tempolrc.mid` 是**变速歌词素材**：8 小节 4/4，前 4 小节 120 BPM、第 5 小节起 60 BPM，每小节 4 个四分音符。`tempolrc.lrc` 用真实秒写 8 行词（0 / 2 / 4 / 6 / 8 / 12 / 16 / 20 秒），正好落在各小节起点；逐小节校验 MusicXML 的 `<lyric>` 能同时证明「前半段没变、后半段没跑偏」。旧解析器会把 12 秒算成 tick 11520（差一整小节），16 / 20 秒更是超出曲终导致歌词消失。`tempolrc_offset.lrc` 把每个时间戳 +2 秒再用 `[offset:-2000]` 拉回，断言与主 LRC 完全等价；`tempolrc_multi.lrc` 用一行两个时间戳验证副歌重复句。

`expression.mid` 是**演奏表情混合压力素材**：8 小节 4/4，旋律是 32 个等间隔四分音符（断奏判定的前提），叠了 CC11 渐强 / 渐弱、每 8 个音一个高力度重音、两处极短门限、弯音上滑 / 下滑 / 颤音各一、两个 `0x06` 段落标记，另配一条柱式和弦伴奏轨。断言覆盖 CLI 计数（力度 11 · 渐强 1 · 渐弱 1 · 演奏法 6 · 弯音 3 · 段落 2）、文本 / HTML / MusicXML 三层记号齐全、`<wedge>` 与 `<slide>` 成对、伴奏轨不继承旋律的弯音记号，以及 `--no-dynamics` 让三层一起静默。

`parts.mid` 是**声部乐器标注 + 倚音混合压力素材**：4 条轨（Conductor + Vocal 长笛 `0xC0` 73 / Piano 钢琴 `0xC0` 0 / Bass 原声贝斯 `0xC0` 32），Vocal 轨在曲首放一个极短的 B3→C4 倚音。断言覆盖 CLI / HTML / MusicXML 三层都写出「声部：Vocal·长笛，Piano·钢琴，Bass·原声贝斯」、倚音在文本谱写成 `(7,)1`、HTML 用 `<span class='grace'>`、MusicXML 写 `<grace/>`，以及普通等间隔旋律不被误标倚音（判据按通道收紧）。

`chords.mid` 是**和弦转位 + 七和弦扩充素材**：四小节、每 960 tick 一个和声窗，依次是 `C/E`（E3 在低音）、`Bm7b5`（B D F A）、`G7sus4`（G C D F）、原位 `C`。旋律是八个上行四分音符（单声部、音域宽），确保旋律轨判定不会选中柱式和弦的伴奏轨。断言覆盖文本谱三处新和弦、原位 `[C]` 只出现一次（不写斜杠）、HTML 和弦带同步、MusicXML 写出 4 个 `<harmony>` 且转位带 `<bass-step>E</bass-step>`、`<kind text>` 保留 `m7b5` / `7sus4` 显示后缀。

`tempo_ramp.mid` 是**渐快渐慢素材**：8 小节 4/4，按 DAW 的真实写法造速度曲线——每半拍一个 `set_tempo` 自动化节点（`accel.` 13 个从 100 升到 140，`rit.` 13 个从 140 降到 80），中间夹恒定段，第 8 小节阶跃回 120。断言覆盖页眉折叠成 `♩=100 → accel. 100→140(第2小节) → rit. 140→80(第4小节) → 120(第8小节)`（分隔符只有 3 个，不是 26 个）、HTML 只有 4 个速度标记且具体 BPM 只有曲首 100 与 a tempo 120 两个、MusicXML 写出 `<words>rit.</words>` / `<words>accel.</words>` 且 `<metronome>` 不超过 6 个、以及单调速素材 `sample.mid` 不冒出任何 rit./accel.。

`long_tie.mid` 是**长音跨小节（延音线）素材**：9 小节 4/4，旋律轨在 bar4 放一个 **6 拍**长音（跨到下一小节第 2 拍）、在 bar7 放一个 **10 拍**长音（跨三小节），另配一条每小节一个 **4 拍柱式三和弦**的钢琴轨。断言覆盖文本谱 `3 - - -` 之后跟着 `- - 4 5`（不是 `0 - 4 5`）、每个小节正好 4 个 token（长音没被门限放大）、HTML 单独写出的延音线共 8 个、MusicXML 的 `<tie>` 起止成对 3/3 且 `<tied>` 同步；钢琴轨的 9 个和弦每行正好 12 个 token，锁住「复调轨长音不被放大」这条。

`polyphony.mid` 是**同轨复调（一条轨两个声部）素材**：4 小节 4/4，钢琴轨里右手走四分音符（`5 6 7 1'` / `2' 3' 4' 5'` / `6'(2) 5'(2)` / `- - 4' 3'`），左手长音铺底（全音符 ×2，第 3 小节第 3 拍起一个 4 拍音跨至下一小节）。断言覆盖文本谱拆成 `[Piano · 声部1]` / `[Piano · 声部2]` 两块且每行正好 4 个 token、第二声部从小节中段进入时先补休止、MusicXML 每个复调小节各一次 `<backup>` 与 `<voice>2</voice>`、逐小节总时值正好 1920 tick（`<chord/>` 不推进、`<backup>` 回退）、跨小节低音在声部内写成一对 `<tie>`、HTML 拆成两块 `.staff` 并标 `声部 2`，以及单声部素材不被误拆。

`smpte.mid` 是**SMPTE 时间基准素材**：`MThd` 的 division 写成 `0xE728`（= -25 fps × 40
tick/frame，即 1000 tick/秒），曲首 120BPM 使一拍正好 500 tick，共 16 拍 4 小节；
第 9 拍额外写一个 400BPM 的 `set_tempo`，用来验证「SMPTE 下 tempo 不改变绝对时间」
必须被归一。断言覆盖 `division == 500`（而不是无符号的 59176）、16 个音符不被拆成
假声部、第 9 拍落在 4.0 秒、`tempoChanges` 收成 1 点、小节线正好 4 条、MusicXML
`<divisions>500</divisions>` 且每小节 2000 tick。

`format2.mid` 是**format 2 独立序列素材**：两条轨分别是 SongA（4 小节 16 音）与
SongB（2 小节 8 音），彼此无关。断言覆盖默认只转 SongA（16 个音符、不含
`[SongB]`）、`format2SequenceCount == 2`、`--track 1` 能取到 SongB（8 个音符）、
`keepAllFormat2` 时保留全部 24 个音符，以及 MusicXML 只写 4 个小节且每小节 4 拍。

`aftertouch.mid` 是**复音触后素材**：16 个音每个都在中间插一个 `0xA0`（状态 + 音高
+ 压力 = 3 字节）。断言覆盖 16 个音符一个不少、时值不被吃掉、仍是 4 小节，另有
`0xD0`（通道触后，1 字节）的对照用例。旧版遇到第一个 `0xA0` 就与事件流错位，整条轨
报「未提取到音符」。

`retrigger.mid` 是**同音重触发素材**：第 1 拍按下 C4 后，第 2 拍又按一次 C4（前一个
音没有 note-off），第 3 拍才抬手。断言覆盖 8 个音符都在、前一个音在重触发点收尾
（1 拍）、后一个音用新力度 64、MusicXML 里两个 C4 各写一个四分音符且每小节 4 拍；
另有「同一 tick 重复按下只留一个音」的用例。

`dangling.mid` 是**轨尾悬挂音素材**：16 个音的 C 大调音阶，最后一个只按不抬，轨就以
一个 text 事件结束。断言覆盖 16 个音符、悬挂音收到本轨最后一个事件（1 拍）、
`estimateKey()` 主音仍是 C（旧版被带偏成 F / D 小调，还多判一个「弱起 3 拍」）。

`twolyrics.mid` 是**双歌词轨素材**：第一段词「春眠不觉晓处处闻啼鸟」写在第 1 轨，
第二段词「夜来风雨声花落知多少」在第 2 轨且错开半拍。断言覆盖只取第 1 轨的 10 个
音节、忽略第 2 轨的 10 个、规整结果恰为「春眠不觉晓处处闻啼鸟」、`midiLyricTrack`
在双段词文件里仍能认出人声轨，以及「和弦名轨（音节少）被忽略」。

`pedal.mid` 是**CC64 延音踏板素材**：两小节 C 大三和弦，每个键只按 1/4 拍，踏板从
tick 0 踩到第 8 拍（第 4 拍同键重按一次，用来验证「重按截断」）。断言覆盖 6 个音
都补成 1920 tick、同键重按把第一小节截在 1920、`rawDurationTicks` 仍是 120、
`pedalExtendedNotes == 6`、MusicXML 每小节 3 个和弦音共 4 拍（2 个 `<chord/>`），
以及「同 tick 踩放不产生零长区间」「踏板写在别的轨上也生效」。

`allnotesoff.mid` 是**强制清音素材**：第一个音只按不抬，tick 480 写一条 CC123，
之后 6 个正常四分音符。断言覆盖 7 个音符、首音截到 480 tick（含
`rawDurationTicks`）、不再拆出假声部、MusicXML 每小节「音符 + 休止」仍为 4 拍；
另有用例验证 CC120 All Sound Off 同样算清音。

`cc7volume.mid` 是**CC7 主音量素材**：8 个四分音符，每拍一条 CC7 从 20 渐强到
118，一个 CC11 都不写。断言覆盖 8 个力度点并入 `dynamics`、谱面印出
`[cresc.] [p] [mf]`、HTML 页眉写明补入数量；另有用例验证同一 tick 同时写
CC7 与 CC11 时 CC7 让位（不凭空多一档）。

`pedal_channels.mid` 是**踏板通道隔离素材**：通道 0 踩踏板、通道 1 全程不踩，
另含一个「抬踏板之后才松键」的音。断言覆盖 `pedalExtendedNotes == 1` 且四个音
时值为 `1920 / 120 / 120 / 120`。素材刻意稀疏，自动弱起判定会把小节网格左移，
冒烟测试统一加 `--no-pickup` 固定网格；网页端没有这个参数，对应断言改为检查
4 拍音被写成分段连音线。

`port_pedal.mid` / `port_bend.mid` 是 **FF 21 端口隔离素材**：port 0 ch0 与
port 1 ch0 复用同一个通道号。前者断言踏板只补长 port 0 的 2 个音（时值
`C4=1920 / D4=480 / E4=960` tick；第三条不写 `FF 21` 的轨归 port 0，验证端口
不跨轨继承），后者断言网页 MusicXML 是 C5 / E4 而不是两个都按 ±12 推成的
C5 / D5。`port_prefix.mid` 与 `port_prefix_base.mid` 的谱面正文逐字符一致，
锁住「FF 20 不重定向通道消息」；`port_standard.mid` 全程不写端口声明，页眉
不出现任何端口提示，时值与旧版完全相同。

路线图里的「更多真实 MIDI 样本校验」由这些混合素材配合 `die_yi_sui_xue_vocal.mid`（真实人声录音导出）完成：每次发布都用它做一次带 LRC 的全链路回归渲染，确认新的网格 / 调号 map / 调式校正 / 时间轴 / 表情分析没有改变已有曲目的输出（v1.20.0 的真实曲目 MusicXML 与 v1.19.0 **逐字节一致**，HTML 谱面内容也逐字节一致，仅内联 CSS 多了几条定义）。这份曲子音头间隔是 0.5 / 1 / 1.5 / 2 拍混合，正好用来守住「断奏不误判」这道闸门。

### 自检与守卫的分工：哪些判据在 C 里，哪些留在 Python

判据按「需不需要旧版基线」分两类，落到不同的地方，两边**实现独立、互不共享
代码**——Python 那侧是独立实现，正好能抓到 C 侧与 writer 一起犯的同一个错。

| 类别 | 问的问题 | 落在哪 | 为什么 |
| --- | --- | --- | --- |
| 自洽性 | 这份输出自己跟定义对不对得上 | 产品内建，`--verify`（`src/xml_verify.cpp` + `src/text_verify.cpp`） | 不需要基线，对**用户自己的 MIDI** 同样成立；数的是已生成的文本而不是 writer 的中间量，writer 算错时照得出来 |
| 回归性 | 这次改动有没有动到别的地方 | `tests/check_*.py --regress` | 要同时跑新旧两个可执行文件再逐字节比，subprocess + difflib 更合适 |
| 期望值断言 | 这份素材该输出成什么样 | `tests/smoke.py` 等 | 期望值每轮都在长，是数据不是判据 |
| 构建产物守门 | 改了源码有没有重编 wasm / 升版本 | `tests/check_wasm_*.py` | 要读 git 变更清单，属于仓库账簿 |

`--verify` 覆盖的自洽性判据（与 `check_xml_parts.py`、`check_bar_beats.py`、
`check_xml_structure.py`、`check_utf8.py` 同口径）：

* `part-list` 里的 `<score-part>` 与正文的 `<part>` 必须一一对应（双向）；
* 各 `<part>` 的小节数相同，且「第几个位置上的 `<measure number>`」逐项相同；
* 小节号逐个 +1（弱起从 0 起算也一样）；
* 非 `implicit="yes"` 小节的游标终点必须等于 `beats × 4 × divisions ÷ beat-type`：
  `<note>` 前进 `duration`（`<chord/>` 不计、`<grace/>` 没有 duration）、
  `<backup>` 后退、`<forward>` 前进；游标不许退到小节线之前；
* 每个 part 尾部连续「无实音」的小节必须含 `<rest measure="yes"/>`；
* 三端输出都不许出现 U+FFFD。

文本谱一侧由 `src/text_verify.cpp` 判（v1.148.0）：

* 一小节印出来的拍数必须等于 `BarGrid` 里这一小节的拍号。基准是**内部网格**，
  不是页眉那行摘要——摘要与谱面一起错时，拿摘要当尺子查不出来；
* 弱起小节、`0x58` 落在小节中间截断出来的短小节、每条谱行的末小节（尾上休止
  按设计不补）一律不判：这三类都由模型自己标明「本来就短」，不需要启发式；
* 谱行的小节数与该行应有的小节数对不上时整行不判（起点无法确定就不猜，
  `edge/short_meter.mid` 就会让开头那个整节空白且短于休止门槛的小节根本不印）；
* `--no-quantize` 保留 MIDI 原始时值，记谱只能吸附到最近档，拍数不满只作提示，
  不影响退出码。

刻意**没有** C 化的：`fuzz_parse.py`（突变算子每轮都在加）、`check_html_player.py`
（播放器 JS 的 773 组排版还没定稿）、`smoke.py`（期望值数据）、`xml_norm.py`
（跨版本比对的剥离规则，只服务 `--regress`）。把这些写成 C 只是把易变的判据
冻进二进制，改了还得重编、重发版。

### WASM 冒烟测试（校验提交进 docs/wasm/ 的产物是否与源码同步）

```bash
node tests/wasm_smoke.mjs                                  # 默认测 docs/wasm/
node tests/wasm_smoke.mjs build-wasm/midi2jianpu.js        # 或测新编的
node tests/check_wasm_parity.mjs                # 网页产物与 CLI 产物逐字节（需先编 CLI）
node tests/check_wasm_parity.mjs --self-test    # 纯逻辑自测（行尾归一 / 前言形状 / 首差异定位），不需要任何产物
node tests/check_wasm_keys.mjs                  # 手动调性跨端逐字节（28 调 × 16 份 × 三份产物 = 1344 份）
node tests/check_wasm_keys.mjs --self-test      # 纯逻辑自测（措辞归一形状 / 首差异定位），不需要任何产物
node tests/check_wasm_lyrics.mjs              # 外部歌词跨端逐字节（16 组歌词形状 × 三份产物）
node tests/check_wasm_lyrics.mjs --self-test  # 纯逻辑自测（前言形状 / 行尾 / 首差异 / 歌词字节数），不需要任何产物
node tests/check_wasm_play.mjs                # 试听数据跨端一致（131 份 × 每颗音符的起点/音高/时值/力度）
node tests/check_wasm_play.mjs --self-test    # 纯逻辑自测（secAt 分段换算 / 四字段注入 / 1ms 舍入带 / 同刻多音配对）
node tests/check_html_controls.mjs            # 网页控件层：7 个下拉 70 组取值 × 16 份 × 三产物 + 13 个默认态 + 调性 28 档完备性 + 轨道下拉与 --list-tracks 同口径（131 份 / 174 组逐轨出谱）
node tests/check_html_controls.mjs --self-test  # 纯逻辑自测（页面解析 / 标签→CLI 写法 / 默认态 / 未登记控件 / 轨名截断），不需要任何产物
```

需要 Node 18+。它走的是 `docs/index.html` 里 `callWasm()` 的同一条调用路径，
逐项检查网页每个按钮背后的导出符号是否存在、返回内容是否合法、坏数据会不会崩。
共 158 组，其中第 34 组直接比对 `version.hpp` 的 `M2J_VERSION` 与 WASM 生成的页脚版本号，第 35 组用 `pedal_hysteresis.mid` 校验网页端也带上了 CC64 迟滞修复，第 36 组用 `truncated.mid` 校验网页端遇到下载到一半的 MIDI 不会冒出幻影音符、且文件面板会报告数据被截断，第 37 组用 `sostenuto.mid` 校验网页端 CC66 只保持三个和弦音、`controller_info` 也会说明，第 38 组用 `dyn_channels.mid` 校验网页端 HTML 两个声部各印自己的渐变、MusicXML 按 `<voice>` 各写一份 dim. / cresc.（v1.45.0 起），第 39 组用 `soft_pedal.mid` 校验网页播放 JSON 的 velocity 已按软踏板衰减、MusicXML 只剩 1 个重音记号，`controller_info` 也会说明，第 40 组用 `chunk_resync.mid` 校验网页端遇到私有 chunk + 长度字段失准时仍读出 4 个音，`file_header_info` / HTML 页眉也会报告「文件结构提示」，合法 SMF 不误报；第 41 组用 `wedge_tracks.mid` 校验网页端两条轨各写自己的渐强渐弱（MusicXML 两个 part、HTML 两行谱），全局段落名 `Verse` 仍只出现一次；第 42 组用 `oversized_len.mid` 校验网页端遇到越过文件末尾的坏长度字段时仍按 EOT 锚点切开两轨、读出 4 个音、段落 #1 能选中旋律轨，`file_header_info` 与 HTML 页眉只报「重同步」而不误报「数据不完整」，真·截断文件的告警保持原样；第 43 组用 `voice_trio.mid` 校验网页端同轨三声部各写自己的力度与楔形、direction 带 `<voice>3</voice>`、wedge number 递增到 3，单声部不写多余的 `<voice>`。第 143 组（v1.284.0）用内嵌的三份合成 MIDI 校验转调 / 渐慢提示计数：同小节 C→G→C 与末小节之后的转调 `key_change_count` 都必须为 0、末小节之后那段 rit. 的 `tempo_ramp_count` 为 0（小节内真变速仍 1），并反向核 `modulation.mid` 仍报 2、`tempo_ramp.mid` 仍计 2，三端不出现 rit./accel.。第 144 组（v1.285.0）校验内置歌词的「挂上几字」提示：`twolyrics.mid` 提示栏与页眉都写出挂上 8 字 / 2 字没有音头可挂并与 HTML 实印 8 字一致、外部歌词在场时不报挂上数；内嵌的量化样本 `quant_lyric` 在量化开着时提示栏与页眉一起变成挂上 3 字、关掉量化回到 4 字全挂上且不追加后半句；`track_fmt2.mid` 默认段没词时不按全曲音头报数、选中有词段才说挂上 4 字。第 145 组（v1.286.0）校验外部歌词页眉的两个口径：贴 JSON 歌词（10 字配 8 个音头）时页眉写「歌词：外部 JSON（10 字，挂上 8 字，2 字没有音头可挂）」并与同页提示栏「按 JSON 解析 10 字，挂上 8 字」及 HTML 实印 8 字一致、JSON 全挂上时不追加挂上数、LRC 10 字同样报挂上数、LRC 全挂上保持旧文案、清空外部歌词回到内置标注。第 146 组（v1.287.0）用内嵌的合成 MIDI（1 拍弱起 + 1 整小节 5 音、尾后 tick 3000 写变速 60 / 转调 G / 段落 Tail）校验「弱起改末小节」时提示计数与同页谱面同源：自动弱起 1 拍时页眉与三个计数都裁掉尾后记号（key / tempo / expression 均 0）；选无弱起后页眉出现 `1=C 大调 → 1=G(第2小节)` / `♩=120 → 60(第2小节)` / `段落 1`，`key_change_count` 报 1、`tempo_change_count` 报 1（阶跃不算渐慢，`tempo_ramp_count` 仍 0）、`expression_count` 报 1；关掉转调开关后页眉不再印转调但 `key_change_count` 仍报 1（供提示栏说「已忽略」）。`check_html_hints.py` 同时把弱起下拉纳入「先推状态再刷提示」规则（28 → **29 组**），旧网页副本负向报 1 条规则空转。第 147 组（v1.288.0）用内嵌的两轨合成 MIDI（轨 0 八音 C 宫五声 C D E G A、轨 1 四音 F# A C# F# 自带 0x05 歌词）校验五声宫音校正提示与同页页眉同管线：默认内置歌词参与选轨时页眉判 A（F#小调）且不校正、`pentatonic_info` 报 0；关掉内置歌词后旋律轨回到五声轨，页眉改口 `1=C 大调 · C 宫调式（宫音 C）` / 「五声宫音校正」，`pentatonic_info` 报 1（终音 0 / 宫音 0 / 宫 1）；再移调 +2 时它报 20201 与页眉 `1=D 大调` / `D 宫调式` 一致；打开歌词后回 0。旧 WASM 除版本号外在这两条报 FAIL。第 148 组（v1.289.0）用 `karaoke.mid`（自带 5 个歌词音节）校验「外部歌词是否真的被采用」与渲染同源：空 / 全空白、零解析的纯文字、时间戳全越界的 LRC 都让新导出 `external_lyric_active` 判 0，其中贴零解析文字时页眉写 `歌词：MIDI 内置（5 音节）`、谱面仍印内置词（`你好世界Hello`）、提示栏说「此文件自带 5 个歌词音节（轨 1）」且**不说**「已让位」（旧口径直接传 1 会复现「已让位」分叉）；有效 LRC 与 JSON 都判 1，页眉分别写 `外部 LRC` / `外部 JSON`、提示栏说「MIDI 内置歌词已让位」、谱面印外部词「你好」；旧 WASM 缺该导出时 6 条报 FAIL。`check_html_hints.py` 的外部歌词标志规则同时要求过 `_midi2jianpu_external_lyric_active`（自测 16 → **17 项**），旧网页副本负向报 1 条规则空转。第 149 组（v1.290.0）用 `track_fmt2.mid`（format 2 两段独立序列：轨 0「SongA」无词、轨 1「SongB」有 8 个内置音节）校验选段建议：选轨 0 时提示指到「选到轨 1」而不再说「选回自动」（自动也只转第一段、谱面 0 字），自动模式同样点明「这些词在另一段」，选到轨 1 时提示「挂上 4 字」与谱面 4 字一致；`twolyrics.mid` 这类普通文件保留「选回自动」且自动模式确实印出 8 字，外部歌词在场时不给内置歌词的选段建议。旧 WASM 除版本号外 3 条 FAIL。第 150 组（v1.291.0）在 `track_fmt2.mid` 后面接一条带 1 个内置歌词的第三 MTrk，让「另 1 轨的 1 个音节已忽略」与「这些词在另一段」同时出现：自动模式提示必须写「已忽略；这些词在另一段」，不许拼出 v1.290.0 的「，；」；选中没词 / 有词 / 第三段的建议与挂上数保持原口径，`twolyrics.mid` 这类普通双歌词轨文件不误报选段建议，外部歌词在场时不给假建议。旧 WASM 除版本号外 2 条 FAIL。第 151 组（v1.292.0）把「已忽略 N 条内置歌词事件」改到与 CLI 同一口径：`twolyrics.mid` 选轨 1 时报 10 条而不是全曲 20 条，默认全曲仍是 20 条；`track_fmt2.mid` 默认只转第一段 SongA（无词）时一句都不说（既不报 0，也不谎称全曲没词、更不把第二段 SongB 的 4 条说成被忽略），选到轨 1 才报 4 条；`karaoke.mid` 的 9 条与开态的全曲定位提示不变，外部歌词在场且关内置歌词时同样按当前段数。旧 WASM 除版本号外 4 条 FAIL（新组 3 条，另有既有「关+无词轨」组 1 条）。第 152 组（v1.293.0）把「外部歌词优先，MIDI 内置歌词已让位」也改到与 CLI 同一口径：`track_fmt2.mid` 默认只转第一段 SongA（无词）时不再把第二段 SongB 的 8 个音节说成被顶掉，选轨 0 同理只说「轨 0 没有歌词；文件的 8 个音节在轨 1」，选到有词的轨 1 才照旧说让位；`track_leak.mid` 轨 0、`twolyrics.mid` 默认两组一并覆盖。第 118/149/150 组原有断言跟着改口；旧 WASM 除版本号外在这三处与新组共 6 条 FAIL。第 153 组（v1.294.0）用两份现场拼的单轨 SMF 分开两种「没有歌词」：4 条 0x05 事件全是 `@KMIDI` / `@TITLE` / `-` / `+` 元数据与延续前缀时，提示栏说「MIDI 内置歌词: 4 条事件里没有可唱音节（@KMIDI 等元数据与延续符不计）」，与 CLI 的同一句逐字相同，且不再谎称「此文件没有内置歌词」；一份连 0x05 都没有的对照文件仍维持「此文件没有内置歌词」，外部歌词在场时也如实报不可唱事件而不谎报让位。旧 WASM 除版本号外在新组 2 条 FAIL。第 155 组（v1.295.0）把「N 条事件里没有可唱音节」的条数也改到与 CLI builtinLyricEvents 同一口径：现场拼的 format 1 多轨样本（轨 0 两条、轨 1 三条不可唱 0x05，全曲五条）选轨 0 报 2 条、选轨 1 报 3 条、自动报 5 条；format 2 两段样本默认只转第一段报 2 条、选第二段报 3 条——旧版三种选择一律报全曲 5 条，与 CLI 的 2/3/5 分叉。关歌词那句「已忽略 N 个事件」沿用 v1.292 的同一份渲染口径数，行为不变。旧 WASM 除版本号外在新组 4 条 FAIL。第 155 组（v1.296.0）补上「0 条事件」这一支的三种「没有」：现场拼的 format 1 三轨样本里轨 0/1 全是不可唱的 0x05、轨 2 一条都没有，选轨 2 或外部歌词在场时提示栏一句都不说（CLI 的 builtinLyricEvents==0 也闭嘴），自动模式仍按全曲报 5 条；format 2 第一段无事件、第二段三条不可唱时，默认段不说、选第二段仍报 3 条——旧版在两种 0 条形状里都谎称「此文件没有内置歌词」。第 156 组（v1.297.0）把「选到没有旋律音符的轨」时的「旋律在哪条轨」改到与 CLI 同一把全曲口径：现场拼的 format 2 三段样本（轨 0 全空、轨 1 三音、轨 2 八音）选轨 0 时提示「旋律在轨 2（8 音）」，与 --list-tracks 和 CLI 出错路径一致；旧版 WASM 的 emptyTrackNote 用 keepAllFormat2=false 只留第一段，把旋律错指到轨 1（3 音）。第 157 组（v1.298.0）把「当前渲染范围有没有可唱音节」钉在渲染口径：现场拼的 format 1 两轨样本（轨 0 五字真词、轨 1 只有 @KMIDI / - / _ 三条不可唱事件）选轨 1 时提示必须含「3 条事件里没有可唱音节」且不含「轨 1 没有歌词」，自动模式与轨 0 维持原句；旧版拿全曲音节表判断，轨 1 会说「没有歌词」并劝用户选回自动（照做也印不出那三条事件）。第 39 组另含 sub-block 39b：用 `_midi2jianpu_set_soft_pedal_scale` 把系数依次设成 1.0 / 0.0 / 0.5，校验网页播放 JSON 的 velocity 随系数还原（1.0 还原成 110/60、0.0 仍不衰减、0.5 半衰减成 55/30）且 `controller_info` 在 1.0 时不报软踏板，结束后复位成默认 0.7 以免污染后续测试。

第 44~58 组依次覆盖 v1.47.0~v1.70.0 的键盘大谱表、小节中途变速 / 换力度档、文本谱换档落位、调号链路、文本谱和弦并格、时值折算不撑爆小节、门限空档并进前一个音、复调轨按声部补空档、复调轨门限因子按声部估、MusicXML 休止符时值拆分、文本谱休止符精确拆段、HTML 附点标记、HTML 休止符精确拆列、大谱表跨谱表楔形起止同谱表——都是校验网页端与 CLI 共用同一份 core（详见 `tests/wasm_smoke.mjs`）。第 59 组用三份同源、只差文本编码的 `legacy_*.mid` 校验 WASM 也把 GBK / Shift-JIS 归一成 UTF-8，GBK 版与 UTF-8 版的 MusicXML 逐字节一致。第 60 组用 `stray_events.mid` 校验网页端也不再被越界点事件骗出变拍号 / 变速 / 转调：页眉如实报告「已丢弃 N 个越界事件」，4 个界内音符照常出谱。第 61 组用 `stray_pedal.mid` / `stray_diag.mid` 校验网页端也不再铺幽灵长音、不报幽灵诊断：HTML 从 615 KB 收到 12 KB，页眉的 SysEx / MIDI Port / CC7 / 音色库四行凭空统计全部消失。第 62 组用 `late_note.mid` 校验网页端也带上了 512 小节上限：HTML 从 2.46 MB 收到 11 KB，页眉从「已截断 2 个越界音符」改成如实的「已截断 1 个」，4 个界内音符照常出谱。第 63 组用 `absurd_meter.mid` / `edge/short_meter.mid` 校验网页端也带上了「固定 4/4 基准 cap + 离谱拍号校验」：HTML 从 49.5 MB 收到 212 KB，短拍号长曲的 160 个音一个不少。第 64 组用 `html_meta_inject.mid` 校验网页端页眉也逐段转义：0x03 轨名里的 `<script>alert(1)</script>` 变成实体，整份页面没有裸 script 标签。第 65 组用同一份素材经 `set_lyrics` 传 `[offset:999999999999]` 与巨大时间戳，校验网页端也不会把外部歌词错挂到曲首，正常 LRC 两个词照常出谱。第 66 组用同一份素材经 `set_lyrics` 传带 UTF-8 BOM 的 LRC 字符串，校验网页端也不丢首行「你」、不产 U+FFFD，无 BOM 对照照常出谱。第 67 组用同一份素材经 `set_lyrics` 传夹着裸 C0 / DEL 控制字符的 LRC，校验网页端 HTML / MusicXML 都不再印非法控制字节、中文照常出谱，并守住 v1.102.0 的 BOM 与无 BOM 对照。第 68 组直接用新增的 `_midi2jianpu_decode_lyric_file` 导出喂 GBK（`C4E3BAC3`）/ UTF-16LE BOM（`FFFE604F7D59`）/ 合法 UTF-8（`E4BDA0E5A5BD`）/ UTF-8 BOM（`EFBBBFE4BDA0E5A5BD`）/ UTF-32LE BOM（`FFFE0000`）原始字节，校验网页端歌词上传也按 CLI 读盘口径解码成正确中文、无 U+FFFD，UTF-32 空内容返回空串；v1.107.0 起另加 UTF-16 LE/BE **无 BOM** 的 LRC 原始字节（`5B003000…604F7D59`）与「奇数长度忽略残缺尾字节」三条断言。第 69 组用同一份素材直接调新增的 `_midi2jianpu_lyric_dropped` 导出，校验正常 LRC 丢弃 0 行、越界 offset 2 行、混合时间戳只丢 1 行、空歌词 0 行——把 CLI 的「已忽略 N 行歌词」口径搬到网页端提示栏，越界歌词不再静默消失。第 70 组用同一份素材经 `set_lyrics` 传双语 LRC（`[00:00.00]你好` + `[00:00.00]Hello` + `[00:02.00]再见`），校验网页端同戳的两行都出谱（旧版「你好」整行丢失，只剩 `Hell`）、MusicXML 的 `<text>` 顺序与 HTML 一致、单行歌词零回归（v1.108.0）。第 71 组用同一份素材经 `set_lyrics` 分别传 `[00:02:50]`（冒号式百分秒）、`[00:00:02.50]`（小时级）、`[ 00:01.00 ]`（括号内空格）与规范的 `[00:02.00]`，按「歌词落在第几个音」逐条校验——只断言「词出现过」抓不到错位（v1.109.0）。第 112 组把同一份 LRC 分别存成 `a.Lrc` / `b.lRc` / `c.txt` / `d`（无扩展名）/ `e.lrc.bak` / `f.lrc `（结尾空格）各跑一遍真 CLI，要求「歌词已加载: 2 行」且页面出词——旧版只认 `.lrc` / `.LRC` 两个字面量，这六种全部 0 行并回退成 MIDI 内置的「LY」音节；再反过来验 `.txt` 里的 JSON 仍按 JSON 解析，以及扩展名与内容写反时提示会点名「按 LRC / JSON 解析」并说明另一种格式能解析出几行（v1.110.0）。第 72 组把命令行那份 JSON 歌词 `[{"start_beat":N,"text":"…"}]` 直接贴进网页 `set_lyrics`，要求出词且不再回退 MIDI 内置的「LY」音节，并按「落在第几个音」校验 `start_beat` 的 beat→tick 换算；另验 MusicXML 带同一份词、越界 `start_beat` 计入 dropped、畸形 JSON 不崩、LRC 落点零回归（v1.111.0）。第 73 组直接调 `_midi2jianpu_lyric_info`，校验网页的歌词体检：LRC 报「按 LRC 解析 4 字」、JSON 报「按 JSON 解析 2 字」、单字 JSON 计 1 字（不按字节算 3 字）、无时间戳的纯文本明说「未识别出歌词行」并给出两种格式的字段要求、`[offset:999999999999]` 这类全部越界的点名「N 行全部越界被忽略」而不是让用户去改本来正确的 LRC、部分越界时字数与忽略行数一起报、忽略行数与 `lyric_dropped` 同口径、空与全空白返回空串；并静态守住网页确实调用了该导出、拖拽入口按「MThd 魔数 + `.lrc/.json/.txt` 扩展名」分流歌词与 MIDI（v1.112.0）。第 74 组锁住「解析出来 ≠ 挂得上去」：同一份 8 音头的素材配一行十字 LRC，要求回「按 LRC 解析 10 字，挂上 8 字（2 字没有音头可挂）」，并且页面上真有 8 个非空 lyric span、拼起来正好是前 8 个字；同戳 12 行只配 8 个音头时报「挂上 8 字 / 19 字没有音头可挂 / 4 行整行没挂上」；整行落在全曲最后一个音之后同样算「整行没挂上」；字与音头够用时只说「挂上 4 字」、不冒丢字提示（v1.113.0）。第 75 组把 `parts.mid` 的头部 16 位轨数改成 0 / 2 / 7（文件里的 4 个 MTrk 块一个不动）再调 `_midi2jianpu_track_list`，要求三种情况下都给出 4 条真实轨道、轨名与音数、乐器与 `--list-tracks` 同口径，且选中某一轨之后清单仍是全部轨（下拉框不能自己缩水）；另用一份手工构造的 SMF 把轨名写成 `a"b\c` + 换行 + 裸 C0，要求 JSON 仍可解析且字符原样往返——轨名是 0x03 里的自由文本，不转义会让整个下拉框变空（v1.114.0）。第 76 组改用 `twolyrics.mid`（两条歌词轨各 10 字）与 `karaoke.mid`（Vocal 轨 9 条 0x05 事件、真正能唱的 5 个字）校验网页的内置歌词提示：自动模式必须说出「此文件自带 10 个歌词音节（轨 1）」与「另 1 轨的 10 个音节已忽略」；选中没有词的 Conductor 轨时必须说「轨 0 没有歌词；文件的 10 个音节在轨 1」，**不能**说成「此文件没有内置歌词」；选中带词的轨时注明别的轨不参与；`track_list` 的歌词字段是可唱音节数（5）而不是事件数（9）；无内置歌词的文件照旧回一句实话；并静态守住网页优先走 `_midi2jianpu_midi_lyric_info`、`_midi2jianpu_midi_lyric_count` 只做旧 wasm 的兜底（v1.115.0）。第 77 组用 `twolyrics.mid`（轨 2 有 10 个歌词音节、0 个音符）与 `drums.mid`（轨 3 是鼓轨，全曲另有 32 个旋律音）校验网页的「这条轨没有旋律音符」提示：必须说出「该轨只有 10 个歌词音节，旋律在轨 1（8 音）」，鼓轨要报出 192 个鼓件音并指向音符最多的轨 2，**不能**再说成「文件里只有打击乐轨」；`midi2jianpu_html` 通道要给出同一句话且仍是完整的一段；不选轨时照常转换、不冒这句提示；并静态守住下拉框把「有词没音符」的轨标成「只有歌词 N 字」（v1.116.0）。第 78 组调 `_midi2jianpu_track_list` 校验网页下拉框也能说清「这条轨混了几个通道」：`voice_trio.mid` 的旋律轨（ch0/1/2 塞进同一条轨）要给出 `[0,1,2]` 且升序不重复，只有元数据的 conductor 轨给空数组而不是 `null`，`drums.mid` 的鼓轨通道是 `[9]`（鼓件音同样算一次 note-on，否则纯鼓轨会变成「没有任何通道」），老字段 `i/name/notes/drum/lyrics/inst` 一个都不能少（网页还在读），并静态守住下拉框对多通道轨补一句「· 通道 0,1」（v1.117.0）。第 79 组调同一导出校验逐通道乐器名：内联一份 ch0=钢琴 / ch1=小提琴 的同轨双音色 SMF，`track_list` 的 `insts` 必须是 `[{"c":0,"n":"钢琴"},{"c":1,"n":"小提琴"}]`，既有字段一个不少；`voice_trio.mid` 那种没有 0xC0 的多通道轨给空数组而不是编造乐器，网页下拉框把每条通道点成「0=钢琴,1=小提琴」（v1.118.0）。第 80 组用 `drums.mid` 校验被跳过鼓件的逐个点名：`track_list` 的 `druminsts` 必须是「开镲 64, 闭镲 64, 军鼓 32, 底鼓 32」（按次数降序、同族键位合并、表外回落成「鼓件 N」），非鼓轨是空串，老字段一个不少；网页下拉框把这份清单接在「跳过 N 鼓件音」后面，命令行与网页同口径（v1.119.0）。第 81 组用 `sysex_ch9_normal.mid` 校验完整诊断**列全**五种鼓件（`druminsts` 必须含「高音阿哥哥 1」且全表没有「等」字）：默认 4 项上限只给空轨提示，`--list-tracks` 与 `track_list` 传全量，第 5 种鼓件不再被吞成一个「等」（v1.120.0）。第 82 组用 `bank_no_program.mid`（两条旋律轨一个 Program Change 都没有）与 `parts.mid` 校验「没有音色声明」不再留一片空白：`track_list` 的 `inst` 必须写明「未指定（GM 默认为钢琴）」，没有音符的指挥轨 `inst` 仍是空串（不冒充钢琴），逐通道 `insts` 仍是空数组（它答的是「各通道声明了什么」），而每条轨都写了 0xC0 的 `parts.mid` 照旧只报「长笛」「钢琴」（v1.121.0）。第 83 组用 `hostile_name.mid`（轨名里塞了换行 / 引号 / ESC / 0x01 / DEL 与 80 个汉字）校验网页下拉框这条链路：`track_list` 返回的 **JSON 文本**里不许出现裸控制字符（必须是 `\u001b` / `\u0001` / `\u007f`），解析回来又要与文件里的字节一字不差，而命令行那张表的 40 字符截断**不施加**到网页下拉框（它要完整名字）（v1.122.0）。第 84 组现场拼一份 257 轨的 SMF（每轨同通道、同 tick、同音高），校验 `track_list` 给出 257 条、每条 1 个音，且选中第 256 段后网页谱面拿到自己那 1 个音——`active` 表的 key 里轨号原本只占低 8 位，第 256 条轨会和轨 0 撞成同一个 key（v1.124.0）。

**这个测试的存在理由**：仓库曾出现「源码加了 `_midi2jianpu_musicxml`，但
`docs/wasm/` 里还是旧产物」的静默回归——CLI 测试全绿，网页按钮点了没反应。
CLI 测试永远发现不了这类问题，只能由它兜住。改了 `src/` 一定要重编 wasm 并跑一遍。

升过 `version.hpp` 却忘了重编 wasm 时，第 34 组会直接报「页脚 v旧 / 源码 v新」——v1.35.0 ~ v1.37.0 的网页产物曾连续三版停在 1.34.0，这道守护就是为此加的。

### WASM 导出清单一致性守护

```bash
python3 tests/check_wasm_exports.py --self-test   # 6 项自测
python3 tests/check_wasm_exports.py
```

纯标准库、不编译、不加载 wasm。它把「新增 / 改名一个导出要同步四处」这条人工约定
自动化：比对 `build/build_wasm.cmd` 与 `CMakeLists.txt` 的 `EXPORTED_FUNCTIONS` /
`EXPORTED_RUNTIME_METHODS`，与 `src/wasm_bindings.cpp` 的 `extern "C"` 定义，
并检查 `docs/index.html` 与 `tests/wasm_smoke.mjs` 里静态（`wasmMod._x`）和动态
（`callWasm('x')` / `call('x')`）调用到的符号都在清单内。任一处漂移都会列出
「谁独有、谁缺了」并返回非 0。实测能拦住 cmd 单侧改名、源码新增导出漏登记、
网页 / 冒烟调用了未导出符号这几类问题。

### WASM 产物同步守护（改了源码必须重编）

```bash
python3 tests/check_wasm_sync.py --self-test     # 16 组纯逻辑自测
python3 tests/check_wasm_sync.py                 # 自动推 base..head 实跑
python3 tests/check_wasm_sync.py --base HEAD~3 --head HEAD
python3 tests/check_wasm_sync.py --changed src/midifile.cpp    # 本地演示「漏重编」
python3 tests/check_wasm_sync.py --changed docs/wasm/midi2jianpu.wasm \
    --allow-artifact-only                              # 显式放行的纯产物补提交
```

第 34 组的版本号比对有一个盲区：**改了 `src/` 却不升版本、也不重编 wasm**，
页脚版本与源码仍然一致，守护会静默放过。本脚本退到更下一层，纯 git 比对本次
变更文件：`src/**`、`include/**`、`cmake/**`、`CMakeLists.txt`、
`build/build_wasm.cmd` 任一变更都要求 `docs/wasm/midi2jianpu.wasm` 同时变更；
胶水层 `.js` 变了也要求 `.wasm` 一起变。v1.41.0 又补了**反向规则**：
`docs/wasm/midi2jianpu.wasm` 变了（说明确实重编过）却没动
`include/midi2jianpu/version.hpp`，一样报红——否则源码改了、产物也重编了，
页脚与源码版本仍然「一致」，第 34 组会放行，线上却拿到一个没有版本号的
二进制。极少数纯产物补提交用 `--allow-artifact-only` 显式放行（它不豁免
正向规则）。只改测试 / 文档 / CI 配置不要求重编，宁可多重编一次也不要
网页端静默滞后。CI 里 `actions/checkout` 必须带
`fetch-depth: 0`，否则 base commit 不在本地，脚本会明确报错而不是假装通过。

### GitHub Actions CI

`.github/workflows/ci.yml` 在 `push` / `pull_request` / 手动触发时跑两个 Ubuntu job：

| job | 步骤 |
| --- | --- |
| `cpp` | CMake 编译 CLI 与单测 → `ctest`（2587 项）→ 全量重生成 131 份 `.mid` 并要求零 diff、无未跟踪素材 → `smoke.py --self-test` 28 项 → `check_xml_durations.py` 27 项自测 + 131 份素材 → `check_xml_beams.py` 39 项自测 + 131 份素材 → `check_xml_staff.py` 43 项自测 + 131 份素材 → `check_bar_beats.py` 52 项自测 + 131 份素材 + edge/ 1 份 → `check_decl_order.py` 17 项自测 + 5 份合成双轨声明（tick 0/480/960）→ `check_html_dots.py` 44 项自测 + 131 份素材 → `check_html_rests.py` 96 项自测 + 131 份素材 + 1 份内存生成的 5/8 空小节 → `check_html_bars.py` 21 项自测 + 131 份素材 → `check_xml_tempo.py` 15 项自测 + 131 份素材 → `check_xml_parts.py` 26 项自测 + 131 份素材 → `check_three_way.py` 19 项自测 + 131 份素材 → `check_random_score.py` 88 项自测 + 40 份随机小曲 + 40 份同轨双声部 + 40 份弯音小曲 + 40 份深侧调号 + 40 份回归锚点（每份都核源音高多重集与 MusicXML 的 `<pitch>`，以及文本谱 / 网页试听的音高） → `check_pitch_truth.py` 49 项自测 + 131 份素材 → `check_xml_structure.py` 41 项自测 + 131 份素材 → `check_html_player.py` 47 项自测 + 131 份素材 + 组合矩阵 → `check_xml_player_pitch.py` 43 项自测 + 131 份素材 + edge/ 3 份 → `check_utf8.py` 28 项自测 + 131 份素材 → `check_cli_matrix.py` 53 项自测（含退出码全集与 `src/main.cpp` 的 `return` 字面量三方对账）+ 131 份素材 → `check_lyric_sync.py` 24 项自测 + 14 组素材 + 18 份外部歌词页眉 → `check_html_hints.py` 17 项自测 + 29 组规则 → `smoke.py` 207 组 → `fuzz_parse.py` 53 项自测 + 12 类突变 × 3 种子 × 200 次 → `check_key_spelling.py` 38 项自测 + 34 种 `--key` 写法（页眉 1=X / `<fifths>` / 根音名自洽） → `check_verify_buckets.py` 41 项自测 + 全部 131 份素材 + edge/ 3 份 × 两条路径（空桶必须为空、洞的名单与拍数守卫对表）+ 600 例字节突变（rc=5 与 `approxGrid` 两条零样本出口，失败也要落盘） → `check_dyn_marks.py` 58 项自测 + 全部 131 份素材 + edge/ 3 份 + 14 份内存生成的「休止/长音内部换档 / 同小节长音内部换记号 / 整小节静默处换档 / 静默小节内部换档 / 换档落在休止段起点 / 静默小节里一段挤三条换档 / 跨小节长音首小节换档 / 同小节长音里三条挤在一起 / 补洞长音里三条挤在一起 / 静默小节里力度往返 / 四分音符列三次往返 / 长音段头两档挤一网格」（文本谱 `[mf]` / MusicXML `<dynamics>` / HTML `.dyn`+`.dynx` 三端同批、逐小节对位、页眉声明与实印互不矛盾，外加 `--no-dynamics` 与 `--track` 两路负向） → `check_chord_marks.py` 27 项自测 + 全部 131 份素材 + edge/ 3 份 + 1 份内存生成的「同小节长音内部换和弦」（文本谱 `[X]` / MusicXML `<harmony>` / HTML `.chordx` 三端同批、逐小节对位、声明与实印，外加 `--transpose` 与 `--pickup 1` 两路） → `check_artic_marks.py` 27 项自测 + 全部 131 份素材 + edge/ 3 份（文本谱 ▼/·/>/↗/↘/tr / MusicXML `<articulations>` / HTML `.artic` 三端同批、逐小节对位、页眉声明按事件数对账，外加 `--pickup` / `--transpose` / `--no-dynamics` 三路） → `check_wedge_marks.py` 26 项自测 + 全部 131 份素材 + edge/ 3 份（文本谱 `[cresc.]`/`[dim.]` / MusicXML `<wedge>` / HTML `.wedge` 三端方向同批、含楔形小节数对位、页眉声明与实印相等，外加 `--no-dynamics` / `--pickup` / `--transpose` / `--track` 四路） → `check_section_marks.py` 48 项自测 + 全部 131 份素材 + edge/ 3 份 + 1 份内存生成的「旋律不在第一条轨的段落名」（文本谱 `[副歌]` / MusicXML `<words>` / HTML `.section` 三端同批、归属行一致、小节位置对位、声明与实印，外加 `--no-dynamics` 与三条选项路） → `check_row_marks.py` 41 项自测 + 全部 131 份素材 + edge/ 3 份 + 2 份内存生成的「中段同时变拍号与转调」/「同小节 C→G→C 往返转调」（文本谱 `[3/4]`/`[转1=D]` / MusicXML `<time>`/`<key>` / HTML `.meter`/`.keychg` 每一条谱行都要标、三端同小节同取值、各 part 的 `<fifths>` 序列相同、往返样本正文无转调且 CLI 诊断不报计数，外加 `--transpose` / `--pickup` / `--track` 三路） → `check_tempo_marks.py` 47 项自测 + 全部 131 份素材 + edge/ 3 份 + 4 份内存生成的「同小节三次变速 / 变速落在无音符小节 / 相邻两拍各变一次速 / 曲尾之后的记号」（页眉链 / HTML 标记行 / MusicXML 速度块三端同批、同小节位置、声明==实印，外加 --transpose / --pickup / --track 三路与 --no-dynamics） → `check_staff_svg.py` 230 项自测 + 131 份素材（符头/休止/歌词/和弦/方向记号/连梁/延音线/谱线/谱号逐份与 MusicXML 对账，调号按本谱表线间落位、加线只画到符头所在加线、附点落在间里、演奏法记号按符号落在符干对侧、无梁短音按名义时值挂符尾、连音线按符干对侧且弧顶居中并跨行续接、延音线按音高配对且落符干对侧并跨行续接、连梁按语义成组（多级梁偏 8px、钩形梁朝组内、混向组统一符干、斜梁让开更高音）、歌词挂在符头正下方（x-6、多段按 number 分行、extend 补位「—」x-4）、和弦名与方向记号按拍位（含 `<offset>`）落位并同行避让、楔形按起止画两段斜线（stop 不落笔）、多行注记撑高系统（v1.313.0）、调号逐枚右移 9px 横排且拍号接在其后、临时记号按调号与同小节作用域决定印/省（还原号、重升重降）并避开同 x 叠置（v1.314.0）、谱名超宽截断避让且小节号与小节线按 XML 落位（v1.315.0）、SVG 文本族控制字符统一折空格（v1.316.0）、长注记按小节右边界左移保留或截断补省略号（v1.317.0）、歌词基线按谱表下方最低墨迹避让且同行叠字按 y 分组由独立几何尺子复核、同小节超宽歌词溢出换行（v1.320.0/v1.321.0）、歌词同行避让按 staff 分组且大谱表两行各自占位、判据 y 随动态布局对账（v1.323.0），加 --svg 不改 XML、SVG 逐字节可重现） → `check_doc_counts.py` 45 项自测（README / BUILD / ci.yml 三处计数与产物核对）|
| `wasm` | `check_wasm_sync.py --self-test`（16 组）+ 实跑（含反向版本守护）→ `check_wasm_exports.py` → `wasm_smoke.mjs` 158 组（含产物版本号与 `version.hpp` 比对）→ 当场编一个 Linux CLI 后跑 `check_wasm_parity.mjs`（顶层 131 份 + `edge/` 3 份边界素材 × 文本谱 / HTML / MusicXML 三份产物，网页 WASM 与 CLI 逐字节相同；空谱素材按两端一致拒绝判据）→ `check_wasm_keys.mjs`（28 调 × 16 份 × 三份产物 = 1344 份，网页选调的调号侧（Db 五降、Gb 六降、C# 七升、Eb 六降、Bb 五降、D# 六升、A# 七升）与 CLI `--key` 同名写法同源）→ `check_wasm_lyrics.mjs`（16 组歌词形状 × 三份产物，CLI 读盘与网页歌词框同一套字节归一）→ `check_wasm_play.mjs`（131 份 / 1864 颗音符，CLI `--player` 内嵌的 M2J_PLAY 与网页 `get_notes_json` 的起点/音高/时值/力度逐项相等，±1.2ms 舍入带按 snprintf %.3f 归一）→ `check_html_controls.mjs`（直接读 `docs/index.html`：7 个下拉 70 组取值 × 16 份 × 三份产物、13 个控件默认态与「不给开关」对齐、调性下拉 28 档完备性（缺档 / 多档 / 标签与取值不同音 / 同音级双档同侧）、轨道下拉与 `--list-tracks` 同口径且列出的每一轨都逐字节出谱，131 份 / 174 组）|

客户端可以忘了跑测试，这里在服务端兜底；**升过版本号却忘了重编 `docs/wasm/`，
第 34 组会红；连版本号都没升、只改了源码却没重编，产物同步守护会红**。两个 job 只依赖 runner 预装的 cmake / g++ / python 和
`setup-node` 提供的 Node 22，不需要 emsdk——CI 不重编 wasm，只校验提交的产物。
本地自查直接跑上面几条命令；Windows 上编 CLI 用 `build\build_local.cmd`。

### 提交署名守护（换电脑后必跑一次）

```bash
python tools/setup_repo_guard.py                          # 或双击 tools/setup_repo_guard.cmd
python tools/check_commit_attribution.py --history       # 自查全部历史提交
```

第一行把 `user.name` / `user.email` / `core.hooksPath=.githooks` 写进 `.git/config`，随目录绿色复制；之后每次 `git commit` 都会自动校验提交信息，禁止 `Co-Authored-By` 之类的 AI 署名行与非本人邮箱。CI 里的 `.github/workflows/commit-guard.yml` 是服务端兜底。动机与完整说明见 README「仓库维护约定」。

## 输出示例

```text
时值量化: 修正 1 个音符 (网格 20 tick, 门限 1)

共提取 32 个音符 (division=480, 拍号=4/4) (MIDI调号)

1=C 大调    4/4    ♩=120
----------------------------------------
[Vocal] (15 音符) · 和弦: 4 个
[C] [p] 1 2 3 4  |
[F] 5 - 6 7  |
[Cmaj7] [ff] 1' - 3' -  |
[F] [mf] 3(5 5 5 ) 0 6 7  |
[Piano] (15 音符)
1, - - - 3, - - - 5, - - -  |
4, - - - 6, - - - 1 - - -  |
1, - 3, - 5, - 5, - 7, - 2 -  |
4, - - - 6, - - - 1 - - -  |
[Pad] (2 音符)
0 - - 1, -  |
0 1 - - -  |
```

调性一律按**首调**记谱：小调写成 `1=关系大调`，主音落在 `6`。
上面这份 fixture 是大调，所以直接是 `1=C 大调`；换成 a 小调会显示 `1=C 小调 (A小调, 主音=6)`。

## 记谱约定

| 记号 | 含义 |
| --- | --- |
| `1`–`7` | 唱名（1 = do），随调性移动，数字本身不含绝对音高 |
| `'` / `,` | 高 / 低八度，可叠加（`1''`、`1,,`） |
| `#` / `b` | 升 / 降半音，写法跟调号走（降号调优先写 `b`） |
| `0` | 休止符 |
| `-` | 延长一拍（前一音符时值 +1 拍），一个四分音符长音符会显示成 `1 -` |
| `1+3+5` | 同一拍上的和弦并成一格，时值只写一次（`1,+3,+5, - - -` = 低八度 1-3-5 按住四拍） |
| `_` `.` `=` `%` | 时值后缀，见下表 |
| `3(...)` | 三连音 |
| `[C]` `[Am7]` | 和弦标记，只标在旋律轨 |
| `[p]` `[ff]` | 力度记号，只跟随所属通道 |

### HTML 附点

HTML 谱面用 CSS class 表达时值：`.quarter` / `.eighth` / `.sixteenth` 决定减时线与延音线，`.dotted` 决定数字右侧那个附点。三端口径必须与文本谱 `DUR_TABLE` 一致：

- 只有 **0.375 / 0.75 / 1.5 拍**需要画点（`=.` / `_.` / `.`）；
- **3 拍 / 6 拍**靠延音线条数表达（`5 - -` / `5 - - - - -`），`durStyleOf()` 里这两档的 `dotted` 必须为 `false`，否则会画成「两条延音线 + 一个附点」；
- 三连音走 `tripletStyleOf()`，永远不画点；
- 和弦列（`chordColumn()`）叠写了多个 `.num`，`.dotted .num::after` 会命中每一个，所以附点只挂在**最低音那个 `<span class='tone'>`** 上，整列不挂 `dotted`；
- CSS 内联进每份 HTML，改一行会让全部素材变色；能靠 C++ 拼 class 解决的就不要动 CSS。

`tests/check_html_dots.py` 对全部素材做审计与结构性零回归：新版 HTML 删除 ` dotted` 后必须与旧版逐字节一致，txt / xml 必须零变化。


### HTML 休止符精确拆列

与文本谱 `exactRest`、MusicXML `splitRestDuration()` 同口径：一段不规则间隙
（1.75 / 1.25 / 2.5 / 2.25 拍）在 HTML 里也必须拆成多个 `0` 列，每列的 CSS
class 都是 `durStyleOf()` 能精确还原的档位，各列拍数之和等于真实间隙。
精确档（0.75 / 1.0 拍）保持单列、不碎片化；拆不干净（余量不足 1/8 拍或
不是 1/16 拍整数倍）保留旧的最近档单列兜底。和弦 / 力度标记只挂第一列。

注意 HTML 的 `openBar()` 会重置 `prevEnd`，音头正好落在小节起点时跨小节的
间隙不补休止符——这是既有门控，构造素材时要把间隙与后音头都放在同一小节内。
`check_html_rests.py` 的跨端判据也只对「比 MusicXML 真实段少 0~0.5 拍」报错，
差得更多的属于 HTML 按小节切分长间隙的既有分段口径差异。

### 时值后缀

后缀紧跟在数字之后，可组合：

| 后缀 | 时值 | 说明 |
| --- | --- | --- |
| `%%` | 三十二分音符 | 三条减时线 |
| `=` | 十六分音符 | 两条减时线 |
| `=.` | 附点十六分音符 | |
| `_` | 八分音符 | 一条减时线 |
| `_.` | 附点八分音符 | |
| *(无)* | 四分音符 | |
| `.` | 附点四分音符 | |
| `-` | 二分音符 | 独立 token，写作 `1 -` |
| `--` / `---` | 附点二分 / 全音符 | 写作 `1 - -` / `1 - - -` |
| `-<后缀>` | 续写余量 | 后缀前多一条 `-`，表示「接着上一个音 / 休止」。表里放不下的时值（如 3.75 拍）拆成 `0 - -` + `-_.` 两段，总长必须**不大于**实际时值——向上取整会把小节撑过拍号 |

**休止门槛**：不足半拍（八分休止）的空档在谱面上写不出来，一律省略；量化层（`restGateTicks()`）会把这种空档并进前一个音，三端才同拍数。
**复调轨的空档按声部算**：`quantizeTiming()` 会用贪心 lane 把同轨音拆成互不重叠的声部，空档取「本声部下一个音头」，不能拿整轨下一个音头（那可能是左手按住的长音中途、或别的声部的八分音）。否则 `monophonic=false` 会让右手门限四分音符一小节只剩 3 拍。连奏判定与 `dur > ioi` 截短仍走整轨口径。
**门限因子按声部估**：第一遍 `dur/ioi` 的众数用的是整轨音头。复调轨里别的声部的音头会把 `ioi` 切短，本声部的门限音算出 `dur/ioi > 1` 被丢，连奏声部的 `1.0` 反而把众数锁死，`gate` 落到 1.0。修法是只对「整轨音头挡在本声部下一音头前面」的音另按本声部 `ioi` 估 `laneGate`；全局 `gate` 不动，其余音符走旧路径。本声部还原必须有下一音头作参照，末音/连奏音/长音一律不还原，否则 480 tick 会被虚增成 720、多出一小节。



**MusicXML 休止符时值必须精确**：音符时值经过 `quantizeTiming()` 吸附到标准档，休止符却是按两个音头之间的原始 tick 间隙原样输出的。旧版把 1.75 拍写成 `<duration>840</duration><type>half</type>`、3.75 拍写成 `<duration>1800</duration><type>whole</type>`——`<duration>` 精确而 `<type>` 只是 `durTypeDot()` 猜的近似值，MuseScore 按 type 画形状、按 duration 推进游标就会画错。`emitRest()` 现在调用 `splitRestDuration()`，以 64 分音符为单位把间隙贪心拆成 whole / half / quarter / eighth / 16th / 32nd / 64th 及其附点之和，每段严格一致、总和不变：840 = 附点四分 720 + 十六分 120，1800 = 附点二分 1440 + 附点八分 360。单段已精确的（如 3 拍附点二分）输出逐字节不变；不足一个 64 分音符的余量保留旧兜底；`<rest measure="yes"/>` 全小节休止是标准写法，不拆。`tests/check_xml_durations.py` 对全部素材逐个 note 校验，`--regress <旧版exe>` 还能证明差异只落在休止符块、总时长守恒。

**文本谱休止符必须精确拆段**：`emitRestUntil()` 按小节切出的间隙后面紧跟一个音头，时间位置是定死的。旧版把间隙交给 `emitDurationTokens()` 按最近档记，1.75 拍写成 `0.`（1.5 拍）、1.25 拍写成 `0`（1 拍），4/4 一小节只读出 3.5 拍。v1.59.0 起休止符走 `exactRest` 口径：只有 `snapped == ticks` 才照最近档记，其余先试算、能精确拆完才拆成「宁短不长」的多段（`0. -=` / `0 -=`）；余量不足最小时值时保留旧兜底。音符路径、小节末 3.75 拍的旧写法、精确档休止逐字节不变。`tests/check_bar_beats.py` 对全部素材逐个非末小节核对拍数，`--regress <旧版exe>` 额外证明差异只落在休止续写 token 的插入上。

**八度基准**随主音移动：`1` 代表主音所在八度，而不是固定以 C4 为基准。所以 `--key G` 时 C5 写作 `4` 而不是 `4'`。

## WebAssembly（网页版）

### 一、装 emsdk

**便携树已自带，通常无需安装**：绿色移交目录里的 `../tools/emsdk` 就是一套
完整可用的 emsdk（emcc 6.0.13 / clang 24 / Node 24 / Python 3.13），
`build\build_wasm.cmd` 用 `%~dp0..\..` 自动定位到它，直接运行该 .cmd 即可重编。
换电脑若 emsdk 放在别处，先 `set EMSDK=...` 覆盖，不要改脚本
（脚本注释保持纯 ASCII、行尾 CRLF）。

只有拿到一份不带 `tools/emsdk` 的裸仓库时才需要自己装：

```bash
git clone --depth 1 https://github.com/emscripten-core/emsdk.git
cd emsdk
./emsdk install latest        # Windows: emsdk.bat install latest
./emsdk activate latest
source ./emsdk_env.sh         # Windows: emsdk_env.bat
emcc -v                       # 应打印 6.0.x / clang 24
```

**Windows 上更省事的做法**：不要进 Git Bash 调 `emcc.bat`（MSYS 会把参数里的路径
改写掉），把命令写进一个 `.cmd` 再执行：

```bat
@echo off
setlocal
set "EMSDK=E:\path\to\emsdk"
set "EM_CONFIG=%EMSDK%\.emscripten"
set "PATH=%EMSDK%;%EMSDK%\upstream\emscripten;%EMSDK%\node\24.19.0_64bit;%PATH%"
emcc --version
```

`EM_CONFIG` 指向 `emsdk activate` 生成的 `.emscripten`，不设它 emcc 会去找
`%USERPROFILE%\.emscripten` 并报找不到配置。

**`emsdk install` 在沙箱/受限环境里会在最后一步失败**（`OSError: SHFileOperationW 失败: 0x78`）：
文件其实已经解压好了，只是清理下载缓存时把 `os.remove` 重定向到回收站，而无桌面
会话时回收站不可用。两个解决办法：

- 加 `EMSDK_KEEP_DOWNLOADS=1` 重跑 `install`，跳过删除缓存的步骤；
- 或者直接重跑 `install`（缓存 zip 还在，会复用），完成后 `activate` 就能通过。

### 二、编译

最省事的一键方式（自动定位便携 emsdk，导出清单以脚本为唯一真源）：

```bat
build\build_wasm.cmd
node tests/wasm_smoke.mjs build-wasm/midi2jianpu.js
copy build-wasm\midi2jianpu.js   docs\wasm\
copy build-wasm\midi2jianpu.wasm docs\wasm\
```

或者走 CMake：

```bash
emcmake cmake -B build-wasm -S . -DM2J_BUILD_WASM=ON
cmake --build build-wasm

# 先验证产物齐全，再覆盖到文档目录
node tests/wasm_smoke.mjs build-wasm/midi2jianpu.js

cp build-wasm/midi2jianpu.js   docs/wasm/
cp build-wasm/midi2jianpu.wasm docs/wasm/
```

> **Windows 上没有 ninja / make**：`emcmake cmake` 需要 Ninja 或 Make 生成器，
> MSVC 的默认生成器驱动不了 emcc。装一个 ninja（或 `pip install ninja`、
> `choco install ninja`）后用 `emcmake cmake -G Ninja -B build-wasm -S . -DM2J_BUILD_WASM=ON`；
> 实在装不上就直接跑 `build\build_wasm.cmd`（内部直接调 `em++`）。
>
> **不要再手抄 `-sEXPORTED_FUNCTIONS` 清单**：它以 `build/build_wasm.cmd` 与
> `CMakeLists.txt` 为准，两处都随新导出同步更新；文档里复制的旧清单曾长期缺
> `file_header_info` / `controller_info` / `track_info` 等 10 个导出，照抄会编出
> 一个网页按钮点不动的 wasm。

产物 `midi2jianpu.js` + `midi2jianpu.wasm`，`docs/index.html` 直接加载这两个文件。
两个链接参数有坑，改之前先看：

- `-sENVIRONMENT=web,node`：`web` 供浏览器，`node` 让冒烟测试能在命令行跑；只留 `web` 时 Node 加载会直接报环境不支持。
- `-sEXPORTED_RUNTIME_METHODS` 必须含 `HEAPU8`：新版 Emscripten 不再默认把内存视图挂到
  Module 上，而网页正是用 `wasmMod.HEAPU8.set(bytes, ptr)` 把 MIDI 写进 wasm 内存的。
  漏了它页面不报错、只是转换永远没结果——`wasm_smoke.mjs` 会先一步把这它测出来。

用 `file://` 打开会因浏览器跨域策略拒绝加载 `.wasm`，本地预览请起一个 HTTP 服务：

```bash
python -m http.server 8000 -d docs
```

### 三、国内下载 emsdk 的坑

emsdk 的二进制包全部放在 `storage.googleapis.com`，大文件传输很容易被中途重置
（`WinError 10054` / `curl: (35) Recv failure`）。两个实测有效的办法：

1. **curl 的 schannel 吊销检查会误报失败**，加 `--ssl-no-revoke` 即可：
   ```bash
   curl --ssl-no-revoke -O https://storage.googleapis.com/webassembly/...
   ```
2. **分块断点续传**：`tools/fetch.py` 把文件切成 2MB 一块，每块单独重试，
   中断后重跑会从 `.part` 续上。669MB 的主包靠它能稳定下完：
   ```bash
   python tools/fetch.py <url> tools/emsdk/downloads/wasm-binaries.zip --chunk 2097152
   ```
   下完再跑 `./emsdk install latest`，emsdk 会复用 `downloads/` 里的缓存不再重下。

导出的函数（`src/wasm_bindings.cpp`）：

```text
_midi2jianpu_parse          解析 MIDI，返回结果长度
_midi2jianpu_html           生成 HTML 谱面
_midi2jianpu_musicxml       生成 MusicXML
_midi2jianpu_set_lyrics     注入 LRC 歌词
_midi2jianpu_set_title      设置谱面标题（网页传文件名）
_midi2jianpu_set_use_midi_lyrics  网页「使用 MIDI 自带歌词」开关
_midi2jianpu_midi_lyric_count     查询文件自带的可唱音节数（供网页提示）
_midi2jianpu_get_notes_json 取音符数组（供在线播放）
_midi2jianpu_result_len     结果长度
_midi2jianpu_copy_result    拷出结果
_midi2jianpu_part_info      声部 / 乐器构成（文件面板提示，返回 char*）
_midi2jianpu_file_header_info   SMPTE 时间基准 / format 2 独立序列（char*）
_midi2jianpu_controller_info    延音 / 持音踏板 / 清音 / CC7 改了什么（char*）
_midi2jianpu_bend_range_info    RPN 弯音范围按通道与时间的设定（char*）
_midi2jianpu_running_status_info  省略状态字节补回了几处（char*）
_midi2jianpu_port_info          MIDI Port / Channel Prefix 的端口隔离说明（char*）
_midi2jianpu_sysex_info         GS/XG 鼓模式与 GM/GS/XG Reset 撤销说明（char*）
_midi2jianpu_bank_info          Bank Select / XG 鼓组 / 音色时间轴说明（char*）
_midi2jianpu_set_track           网页段落下拉框：设置只转换第 N 轨（-1 为全部）
_midi2jianpu_track_info          按轨隔离说明（char*）
```

> 返回 `char*` 的导出在网页里必须过 `UTF8ToString`；`tests/wasm_smoke.mjs` 会逐项
> 检查 `docs/index.html` 的调用形态与 `docs/wasm/` 里的产物是否同步。

> **注意**：网页上的「下载 MusicXML」按钮做了能力探测——若 `docs/wasm/midi2jianpu.wasm`
> 是在 `_midi2jianpu_musicxml` 导出加入之前编译的，会提示改用命令行版，而不是静默失败。
> 当前仓库里的产物已包含该导出（Emscripten 6.0.13 编译）。

## 常见问题

**MSVC 报 `crtdbg.h` 找不到**
`vcvars` 环境里的 `WindowsSDKVersion` 为空时会漏掉 SDK 的 ucrt 路径。用 `x64 Native Tools Command Prompt for VS 2022` 打开命令行，或重新安装 Windows 10/11 SDK。

如果当前环境里 `reg.exe` 不可用（沙箱、部分 CI 容器），`vcvars64.bat` 查不到 SDK 版本，同样是这个报错。此时手工把 SDK 路径并进环境变量即可，不必改系统配置：

```bat
call "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"
set "SDK=C:\Program Files (x86)\Windows Kits\10"
set "SDKV=10.0.26100.0"
set "INCLUDE=%SDK%\Include\%SDKV%\ucrt;%SDK%\Include\%SDKV%\um;%SDK%\Include\%SDKV%\shared;%INCLUDE%"
set "LIB=%SDK%\Lib\%SDKV%\ucrt\x64;%SDK%\Lib\%SDKV%\um\x64;%LIB%"
```

**链接时报 `LNK2019: 无法解析的外部符号`**
确认源文件列表包含全部四个核心文件：`midifile.cpp`、`notation.cpp`、`html_writer.cpp`、`musicxml_writer.cpp`。手写编译脚本时容易漏掉后两个。

**Git Bash / MSYS2 下 `cl /nologo` 报「无法识别的源文件类型」**
MSYS 会把 `/nologo` 当路径转换，先 `export MSYS2_ARG_CONV_EXCL='*'`。
