#!/usr/bin/env python3
"""README / CI 里报的「当前总数」与真实产物是否一致。

为什么需要它：README 有两处报「当前总数」——开头的徽章行
（`- [x] 1924 项单元测试 + 171 组端到端冒烟测试 + …`）和「测试」那一条
（`内置断言 N 项单元测试 … M 组端到端冒烟`）。v1.192 → v1.197 六个版本里只改了
前者，后者一直停在「1891 项 / 167 组」，连着五个版本对读者报的是旧数字；
`.github/workflows/ci.yml` 里 14 个步骤名同时写着「122 份素材」，而素材早已是
128 份。数字靠人手多出同步就一定会漂，这里把它绑到产物上：

  * CLI 冒烟组数：数 `tests/smoke.py` 里的 `group("[N] …")`，静态可得；
  * 素材份数：数 `tests/fixtures/*.mid`，静态可得（`edge/` 单独一套，不计入）；
  * 单元测试数：只能跑出来——给了构建产物就核到底，没给就**明说没核**，
    退一步只查「README 两处写的数字彼此相等」（这一条不需要构建，漂移照样抓）。

WASM 冒烟组数过去刻意不核：README 里「N 组 WASM 冒烟」出现三次，其中两次是
历史 changelog 里的旧数字（60 / 83），静态分不清当前值与历史值。v1.202.0
把逐版本细节外置到 CHANGELOG.md 后，README 只剩两处当前值，于是新增「两处
彼此一致」这一条；WASM 组数本身仍没有静态可数的锚点（wasm_smoke.mjs 没有
group() 语法），所以只说核了两处一致，不说核到了产物。

v1.214.0 又补了三类同样会漂、而此前完全没人看的数字：

  * README「贡献」段 14 行命令后面的「全部 N 份素材」——ci.yml 那半早已是
    130，这半一直写着 118；
  * 各守卫脚本的自测项数：README 能力清单写 38、命令清单写 41、ci.yml 步骤名
    写 34，而 check_xml_structure.py 实跑就是 41（三处各写一遍，加一条自测
    要改三处，谁都不会记得）。现在直接跑 `--self-test` 取实际项数来对；
  * 跑不出项数的脚本进「未核」并点名，不许当成通过（v1.223.0 起
    check_html_hints 也印「自测 16 项」，20 个脚本全部可数；这条通路留着
    给将来数不出项数的脚本）。

v1.221.0 再收进第三、四个副本：BUILD.md 的 CI 流水线表（「`check_xml_beams.py`
39 项自测 + 130 份素材」，18 处）与 README「推送后」那句总结（同一批数字又
抄了一遍，已经漂成 18/79）。前者按「脚本名 + N 项自测」的句式钉住，并用一条
负向用例守着「表被改写到一条不剩 = 锚点失效，不是通过」；后者直接删掉逐条
数字、改为指向命令清单——同一事实抄第四遍，谁也看不住（v1.214.0 已确立
「不再另存一份」的规矩，这次只是把它执行到底）。

v1.231.0 收尾的是**核查面本身**：前面十几轮都在问「核到的那个数对不对」，
没人问「这次到底核到了几项」。实测两条静默通道（`.probe/v1231/`）：

  * `BUILD.md` 整个文件不在（改名 / 挪走 / 路径写错）时，`build_text is None`
    让四段分支一起消失——BUILD.md 的 10 处素材份数、35 处自测项数、2 处
    WASM 组数、1 处单测输出样例，一处都没核，输出仍是「文档计数与产物一致」、
    退出码 0；连一句「BUILD.md 未核」都没有。
  * 文件在、但「成功时输出 `共 N 项，失败 0 项」那行被改掉时，`m_build_unit`
    是 None，`all(v is not None …)` 为假，于是既不进 `checked` 也不进
    `skipped`——这一处锚点静默消失，同样没有任何提示。

现在 `coverage_errors()` 把「核到几项」也当成判据（0 项 / 少于下限 /
BUILD.md 缺席 / 自测项数一项没核成都报错），通过行改印「核过 N 项」，
两条静默通道各有一条自测钉住。这也是 #33 那句话的最后一处：**结论句不带
宾语，就永远容得下「一项都没核」。**

用法：
  python tests/check_doc_counts.py                 # 全量核对（有产物则连同单测数一起核）
  python tests/check_doc_counts.py --self-test     # 纯逻辑自测
  python tests/check_doc_counts.py --exe PATH      # 指定单元测试可执行文件
  python tests/check_doc_counts.py --no-unit       # 只核静态项，明确跳过单测数
  python tests/check_doc_counts.py --no-selftest   # 不跑各守卫的 --self-test（明说「未核」）
"""
import glob
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README = os.path.join(ROOT, "README.md")
BUILD = os.path.join(ROOT, "BUILD.md")
CI = os.path.join(ROOT, ".github", "workflows", "ci.yml")
SMOKE = os.path.join(ROOT, "tests", "smoke.py")
FIXTURES = os.path.join(ROOT, "tests", "fixtures")

# ci.yml 的三个锚点都限定在「步骤名」那一行：注释里也会出现「122 份素材」
# 这种追述历史的话，裸匹配会把守卫自己的注释也数进去。
# 锚点刻意用完整句式而不是裸数字：历史 changelog 里满是「单测 1917 → 1924」
# 「72 份素材」这类旧值，宽匹配只会把它们一起报红。
P_UNIT_BADGE = re.compile(r"内置断言 (\d+) 项单元测试")
P_TOP_LINE = re.compile(r"- \[x\] (\d+) 项单元测试 \+ (\d+) 组端到端冒烟测试")
P_README_CI_UNIT = re.compile(r"CMake 编译 \+ (\d+) 项单测")
P_README_WASM_BADGE = re.compile(r"(\d+) 组 WASM 产物一致性检查")
P_README_WASM_TEST = re.compile(r"以及 (\d+) 组 WASM 冒烟")
# BUILD.md 也有两处 WASM 组数：冒烟段开头「共 N 组，其中第 34 组…」与流水线
# 表「`wasm_smoke.mjs` N 组」。v1.216.0 之前这两处从未被核，一直写着 94 组
# 而实际已是 135 组——四处写同一个数，只核两处等于没核。
P_BUILD_WASM_TOTAL = re.compile(r"共 (\d+) 组，其中第")
P_BUILD_WASM_JOB = re.compile(r"`wasm_smoke\.mjs` (\d+) 组")
P_CI_FIXTURES = re.compile(r"^\s*- name: .*?(\d+) 份素材", re.M)
P_CI_UNIT = re.compile(r"^\s*- name: .*?单元测试（(\d+) 项）", re.M)
P_CI_SMOKE = re.compile(r"^\s*- name: .*?CLI 端到端冒烟（(\d+) 组）", re.M)

# README 的「贡献」段把每条守护命令都写了一遍，后面跟「# 全部 N 份素材」。
# 它和 ci.yml 的步骤名是同一个数，但两处各自维护：v1.198 起 ci.yml 已改成
# 130，README 这 14 行一直写着 118（v1.214.0 才发现）。锚点是完整句式
# 「全部 N 份素材」，不匹配裸数字。
P_README_FIXTURES = re.compile(r"全部 (\d+) 份素材")

# 各守卫脚本的自测项数：README 有两处（能力清单 / 命令清单）写着同一个数，
# ci.yml 的步骤名再写一遍。三处各自维护，于是 check_xml_structure 的自测
# 早就是 41 项了，README 能力清单还写 38、ci.yml 步骤名还写 34（v1.214.0）。
# 这里靠「脚本名 + --self-test + N 项」的相邻关系认锚点，两处写法都吃得下：
#   README 命令清单：python tests/check_x.py --self-test      # 29 项拍数守恒自测
#   README 能力清单：`tests/check_x.py --self-test` 29 项拍数守恒自测
P_README_SELFTEST = re.compile(r"tests/(\w+\.py)[`\s]*--self-test[`\s]*(?:#\s*)?(\d+)\s*项")
P_CI_STEP_TITLE_SELFTEST = re.compile(r"（(\d+) 项自测")
P_CI_STEP_SCRIPT = re.compile(r"tests/(\w+\.py)\s+--self-test")
# BUILD.md 的 CI 流水线表把每个脚本的自测项数又抄了一遍，句式是
# 「`check_x.py` 27 项自测 + 130 份素材」——脚本名带反引号、没有 `--self-test`，
# 与 README 命令清单的写法不同，所以 P_README_SELFTEST 一条都匹配不到。
# v1.221.0 实测：这张表 18 处条目此前零守护，其中 `check_xml_staff.py` 停在 32
# （实际 43）、`check_xml_tempo.py` 停在 10（实际 15），连着两个版本没人发现
# ——同一个事实的第三个副本没人看，就一定会漂（#21）。
P_TABLE_SELFTEST = re.compile(r"`(\w+\.py)`\s*(\d+)\s*项自测")
# BUILD.md 里给读者看的单测输出样例。
P_BUILD_UNIT = re.compile(r"共 (\d+) 项，失败 0 项")

# 自测输出取项数的四种句式（各脚本历史上写成了四种样子）。
P_SELFTEST_OUT = [
    re.compile(r"self-test:\s*(\d+) 项"),
    re.compile(r"自测[：:]\s*共\s*(\d+)\s*项"),      # fuzz_parse：自测：共 48 项
    re.compile(r"自测\s*(\d+)\s*项"),
    re.compile(r"自测通过[：:]\s*(\d+)\s*项"),
    re.compile(r"自测全部通过（(\d+) 项）"),
]

# 一次完整核对至少要核成几项（v1.231.0）。实测：BUILD.md 齐全 + 有产物时 12 项，
# 只跑静态项（--no-unit）时 11 项，再加 --no-selftest 时 9 项；下限放在 6，
# 低到只防「核查面塌掉」，不给正常用法添噪声——具体缺了哪一项，由
# 「BUILD.md 缺席」「自测项数 0 处记账」「某处锚点读不出」这些逐条判据点名。
MIN_CHECKED = 6


def read_selftest_count(script, timeout=300):
    """跑一次 `tests/<script> --self-test`，返回 `(项数, 失败说明)`。

    这些自测都是纯逻辑（不需要构建产物），所以 CI 里可以直接跑。

    项数为 None 的**两种**情形要分开（v1.247.1）：

      * 「取不到」——脚本不在 / 起不来 / 输出里没有可数的项数（v1.223.0 之前
        check_html_hints 只说「…全过」，之后改印项数）。这类进「未核」并点名。
      * 「自测自己红了」——输出里有项数、退出码非 0。这一种**不能**记成未核：
        v1.247.0 给 check_random_score 加了两条覆盖下限，`full` 字典没跟着补，
        「覆盖齐全时不许报未核」当场红；而那时 `read_selftest_count` 把
        `rc != 0` 一律折成 None，于是这处红在本地全电池里只显示成一句
        「check_random_score.py 的项数未核」，整体结论仍是「文档计数与产物一致」、
        rc=0——推上去才被 CI 的 `--self-test` 那一步抓出来。**红的自测必须让
        文档计数一起红**（#36：跳过与通过要分开说；红与未核也是两件事）。
    """
    path = os.path.join(ROOT, "tests", script)
    if not os.path.exists(path):
        return None, ""
    try:
        r = subprocess.run([sys.executable, path, "--self-test"],
                           capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None, ""
    out = ((r.stdout or b"") + (r.stderr or b"")).decode("utf-8", "replace")
    for pat in P_SELFTEST_OUT:
        found = pat.findall(out)
        if found:
            if r.returncode != 0:
                # 红的结果不许拿来核文案，也不许降级成「未核」：原样报出来。
                # 优先报那条 [FAIL]（自测自己会说是哪一条），没有就报汇总行。
                lines = [l.strip() for l in out.splitlines() if l.strip()]
                fail = [l for l in lines if "[FAIL]" in l]
                note = (fail[0] if fail
                        else (lines[0] if lines else "退出码 %d" % r.returncode))
                return None, note[:200]
            return int(found[-1]), ""
    return None, ""


def selftest_anchors(readme_text, ci_text, build_text=None):
    """返回 [(来源, 脚本名, 写的项数), ...]。

    README 两处（能力清单 / 命令清单）+ BUILD.md 命令清单 + BUILD.md 流水线表
    + ci.yml 每步各一条。ci.yml 只看**步骤名那一行**：注释里也会追述
    「（34 项自测」这种历史话，宽匹配会把注释数进去。
    """
    out = [("README", m.group(1), int(m.group(2)))
           for m in P_README_SELFTEST.finditer(readme_text)]
    out += [("BUILD.md", m.group(1), int(m.group(2)))
            for m in P_README_SELFTEST.finditer(build_text or "")]
    # BUILD.md 流水线表是另一种句式（见 P_TABLE_SELFTEST 处的注释）
    out += [("BUILD.md 流水线表（自测）", m.group(1), int(m.group(2)))
            for m in P_TABLE_SELFTEST.finditer(build_text or "")]
    for block in re.split(r"\n\s*- name: ", ci_text or "")[1:]:
        title = block.split("\n", 1)[0]
        m_num = P_CI_STEP_TITLE_SELFTEST.search(title)
        m_script = P_CI_STEP_SCRIPT.search(block)
        if m_num and m_script:
            out.append(("ci.yml「%s」" % title.split("（")[0], m_script.group(1),
                        int(m_num.group(1))))
    return out


def count_smoke_groups(path=SMOKE):
    """CLI 冒烟的组数：`group("[N] ...")` 的条数。"""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return len(re.findall(r'^\s*group\("\[\d+\]', text, re.M))


def count_fixtures(path=FIXTURES):
    """`tests/fixtures/*.mid` 的份数（不递归，`edge/` 是另一套语料）。"""
    return len(glob.glob(os.path.join(path, "*.mid")))


def read_unit_count(exe):
    """跑一次单元测试可执行文件，取最后那行总结里的总数。取不到就返回 None。"""
    if not exe or not os.path.exists(exe):
        return None
    try:
        r = subprocess.run([exe], capture_output=True, timeout=900)
    except (OSError, subprocess.SubprocessError):
        return None
    out = (r.stdout or b"").decode("utf-8", "replace")
    # 只认最后那一行总结（`共 N 项，失败 0 项 -> 全部通过`）。用例消息里也有
    # 「带值选项表共 11 项」这种句子，宽匹配会把 11 当成总数。
    found = re.findall(r"共 (\d+) 项，失败 (\d+) 项", out)
    if not found:
        return None
    total, bad = found[-1]
    if r.returncode != 0 or bad != "0":
        # 单测本身红了是另一件事：这里只核数字，不能把它当「数字对上了」。
        return None
    return int(total)


def audit(readme_text, ci_text, smoke_groups, unit_count, fixtures, selftest=None,
          build_text=None, selftest_red=None):
    """返回 (errors, checked, skipped)。

    errors  : 需要让 CI 变红的文案列表
    checked : 真的核过的项（每条带实际值，方便对账）
    skipped : 明确没核的项（必须说清为什么没核）

    selftest: {脚本名: 实跑项数 或 None}。给了才核「各处写的自测项数」这一项；
              None 表示本调用不涉及（--self-test 的纯逻辑用例就不涉及）。
    build_text: BUILD.md 的内容。给了就一并核它的「全部 N 份素材」与自测项数
              ——同一类数字它也有 20 多处，没有理由只盯 README。
    selftest_red: {脚本名: 失败说明}——`--self-test` 自己报了失败的那些。它们
              不是「未核」，是**这条自测没通过**，必须进 errors（见
              read_selftest_count 的注释：v1.247.0 就是这样把一处红藏成一句
              「未核」的）。
    """
    errors, checked, skipped = [], [], []

    m_badge = P_UNIT_BADGE.search(readme_text)
    if not m_badge:
        errors.append("README 里找不到「内置断言 N 项单元测试」这一句："
                      "它被改写过就说明这个守卫的锚点失效了，得跟着改")
    m_top = P_TOP_LINE.search(readme_text)
    if not m_top:
        errors.append("README 里找不到「- [x] N 项单元测试 + M 组端到端冒烟测试」"
                      "这一行（文首徽章行），锚点失效")

    top_unit = int(m_top.group(1)) if m_top else None
    top_smoke = int(m_top.group(2)) if m_top else None
    badge_unit = int(m_badge.group(1)) if m_badge else None

    # ① 两处单元测试数必须相等 —— 不需要构建就能抓的那一条，历史上正是它漂了。
    if top_unit is not None and badge_unit is not None:
        if top_unit != badge_unit:
            errors.append("README 两处单元测试数不一致：文首写 %d、测试段写 %d"
                          % (top_unit, badge_unit))
        else:
            checked.append("README 两处单元测试数一致（%d）" % top_unit)

    # ①b README 的 CI 说明也报单测数（「CMake 编译 + N 项单测」）。它过去
    #    用另一种句式，守卫只看「内置断言」，于是 v1.201 漏改在这里躺了一轮。
    m_ci_desc = P_README_CI_UNIT.search(readme_text)
    if not m_ci_desc:
        errors.append("README 里找不到「CMake 编译 + N 项单测」这一句："
                      "CI 说明那处计数锚点失效了")
    elif top_unit is not None and int(m_ci_desc.group(1)) != top_unit:
        errors.append("README 的 CI 说明写 %d 项单测，文首徽章写 %d 项"
                      % (int(m_ci_desc.group(1)), top_unit))

    # ①c WASM 组数：历史值已在 CHANGELOG，README 只许有两处当前值且必须相等。
    m_wasm_badge = P_README_WASM_BADGE.search(readme_text)
    m_wasm_test = P_README_WASM_TEST.search(readme_text)
    if not m_wasm_badge or not m_wasm_test:
        errors.append("README 里找不到两处 WASM 组数（测试总览 / CI 说明）："
                      "外置 CHANGELOG 后这两处是唯一当前值，锚点不许失效")
    elif int(m_wasm_badge.group(1)) != int(m_wasm_test.group(1)):
        errors.append("README 两处 WASM 组数不一致：测试总览 %d、CI 说明 %d"
                      % (int(m_wasm_badge.group(1)), int(m_wasm_test.group(1))))
    else:
        wasm_n = int(m_wasm_badge.group(1))
        checked.append("README 两处 WASM 组数一致（%d，未核到产物）" % wasm_n)
        # v1.216.0：BUILD.md 也写着同一个数（两处），此前从没被核过——
        # 它一直停在 94 组，实际早已 135 组。同一事实写四处只核两处，
        # 剩下两处必定漂（#21 的原话）。
        if build_text is not None:
            for label, pat in (("BUILD.md 冒烟段", P_BUILD_WASM_TOTAL),
                               ("BUILD.md 流水线表", P_BUILD_WASM_JOB)):
                mm = pat.search(build_text)
                if not mm:
                    errors.append("%s 里找不到 WASM 组数（锚点 %r 失效）"
                                  % (label, pat.pattern))
                elif int(mm.group(1)) != wasm_n:
                    errors.append("%s 说 %d 组 WASM 冒烟，README 写 %d 组"
                                  % (label, int(mm.group(1)), wasm_n))
                else:
                    checked.append("%s %d 组 = README" % (label, wasm_n))

    # ② CLI 冒烟组数：静态可数，直接核。
    if top_smoke is not None:
        if top_smoke != smoke_groups:
            errors.append("README 说 %d 组端到端冒烟，tests/smoke.py 实际有 %d 组"
                          % (top_smoke, smoke_groups))
        else:
            checked.append("CLI 冒烟组数 %d = tests/smoke.py 的 group() 条数"
                           % smoke_groups)

    # ③ CI 步骤名里的素材份数：14 处都写着同一个数，静态可核。
    ci_fixtures = [int(x) for x in P_CI_FIXTURES.findall(ci_text or "")]
    if not ci_fixtures:
        errors.append("ci.yml 里找不到「N 份素材」这样的步骤名，锚点失效")
    else:
        wrong = sorted({n for n in ci_fixtures if n != fixtures})
        if wrong:
            errors.append("ci.yml 有 %d 处步骤名说「%s 份素材」，"
                          "tests/fixtures 实际有 %d 份"
                          % (len(ci_fixtures), " / ".join(map(str, wrong)), fixtures))
        else:
            checked.append("ci.yml %d 处「%d 份素材」= tests/fixtures 的实际份数"
                           % (len(ci_fixtures), fixtures))

    # ③b README 的「全部 N 份素材」（贡献段命令清单，14 处）：与 ci.yml 是同一个
    #     数，但两处各自维护。ci.yml 那半从 v1.198 起就是 130，README 这半一直
    #     写着 118，直到 v1.214.0 才发现——同一个事实写两处就一定会漂，两处都钉。
    readme_fixtures = [int(x) for x in P_README_FIXTURES.findall(readme_text)]
    if not readme_fixtures:
        errors.append("README 里找不到「全部 N 份素材」这样的句式，锚点失效")
    else:
        wrong = sorted({n for n in readme_fixtures if n != fixtures})
        if wrong:
            errors.append("README 有 %d 处「全部 %s 份素材」，"
                          "tests/fixtures 实际有 %d 份"
                          % (len(readme_fixtures), " / ".join(map(str, wrong)),
                             fixtures))
        else:
            checked.append("README %d 处「全部 %d 份素材」= 实际份数"
                           % (len(readme_fixtures), fixtures))

    # ③b' BUILD.md 的同一类句式（贡献段命令清单里 20 多处）。它没有 README 那么
    #      常被读，于是历史上落后得更远：整张 CI 流水线表还写着 121 份素材、
    #      ctest 1832 项、check_xml_structure 34 项自测（v1.214.0 一并对齐）。
    if build_text is not None:
        build_fixtures = [int(x) for x in P_README_FIXTURES.findall(build_text)]
        if not build_fixtures:
            # v1.231.0：这句以前只进 skipped。BUILD.md 的贡献段与流水线表各写了
            # 十几处「全部 N 份素材」，句式整批被改写就等于这一份副本没人核了
            # ——「没核」与「核过且一样」在结论句里长得一模一样，只能报锚点失效。
            errors.append("BUILD.md 里找不到「全部 N 份素材」这样的句式（实测 10 处）："
                          "这一份副本本次一处都没核，锚点失效")
        else:
            wrong = sorted({n for n in build_fixtures if n != fixtures})
            if wrong:
                errors.append("BUILD.md 有 %d 处「全部 %s 份素材」，"
                              "tests/fixtures 实际有 %d 份"
                              % (len(build_fixtures), " / ".join(map(str, wrong)),
                                 fixtures))
            else:
                checked.append("BUILD.md %d 处「全部 %d 份素材」= 实际份数"
                               % (len(build_fixtures), fixtures))

    # ③c 各守卫脚本的自测项数（README 两处 + BUILD.md + ci.yml 步骤名）。这是最
    #     容易漂的一类数字：加一条自测就要改四处，谁都不会记得。v1.214.0 实测
    #     check_xml_structure 已是 41 项，README 能力清单写 38、ci.yml 写 34。
    if selftest is not None:
        anchors = selftest_anchors(readme_text, ci_text or "", build_text)
        if not anchors:
            errors.append("找不到任何「<脚本> --self-test → N 项」的锚点，锚点失效")
        bad = []
        agree = 0
        unknowns = {}
        red = selftest_red or {}
        for script, note in sorted(red.items()):
            errors.append("%s 的 --self-test 自己报了失败（%s）——这不是「未核」，"
                          "是这条自测没通过" % (script, note))
        for src, script, claimed in anchors:
            actual = selftest.get(script)
            if actual is None:
                if script in red:      # 已经按「红」报过，不再记「未核」
                    continue
                unknowns[script] = src
                continue
            if actual != claimed:
                bad.append("%s 说 %s 自测 %d 项，实跑 %d 项"
                           % (src, script, claimed, actual))
            else:
                agree += 1
        errors.extend(bad)
        if agree:
            checked.append("%d 处自测项数 = 各脚本 --self-test 实跑结果（涉及 %d 个脚本）"
                           % (agree, len(set(s for _, s, _ in anchors) - set(unknowns))))
        # 流水线表是独立的一份副本，条目为 0 就是「没人核」而不是「都对」(#14)。
        table_n = sum(1 for a in anchors if a[0] == "BUILD.md 流水线表（自测）")
        if build_text is not None:
            if table_n == 0:
                errors.append("BUILD.md 流水线表里找不到「`<脚本>.py` N 项自测」条目："
                              "这张表的自测项数就没人核了，锚点失效")
            else:
                checked.append("BUILD.md 流水线表 %d 处自测项数纳入核对" % table_n)
        for script, src in sorted(unknowns.items()):
            skipped.append("%s 的项数未核（%s 提到它，但它的 --self-test 输出里"
                           "没有可数的项数）" % (script, src))

    # ④ 单测数：README 两处 + ci.yml 步骤名，有产物才核得动。
    m_ci_unit = P_CI_UNIT.search(ci_text or "")
    if not m_ci_unit:
        errors.append("ci.yml 里找不到「单元测试（N 项）」这个步骤名，锚点失效")
    m_ci_smoke = P_CI_SMOKE.search(ci_text or "")
    if not m_ci_smoke:
        errors.append("ci.yml 里找不到「CLI 端到端冒烟（N 组）」这个步骤名，锚点失效")
    if m_ci_smoke:
        n = int(m_ci_smoke.group(1))
        if n != smoke_groups:
            errors.append("ci.yml 的冒烟步骤名写 %d 组，实际 %d 组"
                          % (n, smoke_groups))
        else:
            checked.append("ci.yml 冒烟步骤名 %d 组 = 实际组数" % n)

    if unit_count is None:
        skipped.append("单测实际条数未核：没拿到可执行的 test_basic"
                       "（传 --exe 或先构建）；上面只验了 README 两处彼此相等")
    else:
        # BUILD.md 里有一行「成功时输出 `共 1832 项，失败 0 项 -> 全部通过`」，
        # 那是给读者看的样例；数字停在 v1.98 的量级，比 README 落后得更远。
        m_build_unit = (P_BUILD_UNIT.search(build_text)
                        if build_text is not None else None)
        if build_text is not None and m_build_unit is None:
            # v1.231.0：这一处以前是「读不出就当没这回事」——m_build_unit 为 None
            # 时 all(v is not None …) 不成立，于是既不核也不说，锚点静默消失。
            errors.append("BUILD.md 里找不到「共 N 项，失败 0 项」输出样例："
                          "这一处单测数锚点本次无从核对，锚点失效")
        named = [("README 文首徽章", top_unit), ("README 测试段", badge_unit),
                 ("README CI 说明", int(m_ci_desc.group(1)) if m_ci_desc else None),
                 ("ci.yml 步骤名", int(m_ci_unit.group(1)) if m_ci_unit else None),
                 ("BUILD.md 输出样例",
                  int(m_build_unit.group(1)) if m_build_unit else None)]
        bad = [(label, value) for label, value in named
               if value is not None and value != unit_count]
        for label, value in bad:
            errors.append("%s 说 %d 项单元测试，实际跑出 %d 项"
                          % (label, value, unit_count))
        if not bad and all(v is not None for _, v in named):
            checked.append("单元测试数 %d = test_basic 实跑结果"
                           "（README 两处 + ci.yml + BUILD.md）" % unit_count)

    return errors, checked, skipped


def coverage_errors(checked, skipped, build_text, want_selftest):
    """核查面本身的判据：这次到底核成了几项（v1.231.0）。

    `skipped` 目前只用来记事（「明说不核」不算失败），判据不读它——留着是因为
    调用点的语义完整，不是因为它有用；真要用它做判据，得先能区分「有意跳过」
    与「不知道该核」两类，那是另一件事。

    `audit()` 只回答「核到的那几项对不对」，它没法回答「核到了几项」——于是
    BUILD.md 整个文件缺席时，四段分支一起跳过，一份报告里 0 处提到 BUILD.md，
    结论句仍是「文档计数与产物一致」（#33 / #38 的最后一处：结论句不带宾语）。
    这几条把「没核」与「核过且一样」分开：核查面缩水就是错误，不是通过。
    """
    errs = []
    if build_text is None:
        errs.append("BUILD.md 不存在（或读不到）：它的素材份数 / 自测项数 / "
                    "WASM 组数 / 单测输出样例四类锚点（实测 48 处：素材份数 10 / "
                    "自测项数 35 / WASM 组数 2 / 单测样例 1）本次一处都没核"
                    "——缺文件不是通过")
    if not checked:
        errs.append("一项都没核成：0 个锚点对过，不能印「一致」")
    elif len(checked) < MIN_CHECKED:
        errs.append("只核成 %d 项（下限 %d 项）：核查面塌了，"
                    "没核到的锚点不会自己报错" % (len(checked), MIN_CHECKED))
    if want_selftest and not any("自测项数" in x for x in checked):
        errs.append("自测项数一处都没核成（要核这一项却 0 处记账）："
                    "各脚本的 --self-test 项数等于没人看")
    return errs


def default_exe():
    for name in ("test_basic.exe", "test_basic"):
        p = os.path.join(ROOT, "build", name)
        if os.path.exists(p):
            return p
    return ""


def self_test():
    total = fails = 0

    def ck(ok, label):
        nonlocal total, fails
        total += 1
        if not ok:
            fails += 1
            print("  [FAIL] " + label)
        else:
            print("  [PASS] " + label)

    def readme(top_unit, top_smoke, badge_unit, wasm_groups=7, ci_unit=None,
               fix=128, selftest=""):
        return ("- [x] %d 项单元测试 + %d 组端到端冒烟测试 + 28 项 CI 失败报告自测\n"
                "- 测试：内置断言 %d 项单元测试，另有解析层模糊测试\n"
                "- [x] %d 组 WASM 产物一致性检查\n"
                "推送后跑 CMake 编译 + %d 项单测，以及 %d 组 WASM 冒烟\n"
                "python tests/check_bar_beats.py   # 全部 %d 份素材拍数守恒\n"
                "%s"
                % (top_unit, top_smoke, badge_unit, wasm_groups,
                   top_unit if ci_unit is None else ci_unit, wasm_groups, fix,
                   selftest))

    def ci(fix, unit, smoke, places=2, selftest=""):
        head = "      - name: 单元测试（%d 项）\n" % unit
        mid = "".join("      - name: 守卫（%d 份素材）\n" % fix for _ in range(places))
        tail = "      - name: CLI 端到端冒烟（%d 组）\n" % smoke
        return head + mid + tail + selftest

    # 1. 全对
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128)
    ck(not e, "数字全对时不报错: %r" % (e,))
    ck(len(c) >= 4, "核过的项都记下来了: %r" % (c,))
    ck(not s, "有产物时不留下未核项: %r" % (s,))

    # 2. 测试段停在旧值（历史事故形状）
    e, c, s = audit(readme(90, 7, 80), ci(128, 90, 7), 7, None, 128)
    ck(any("两处单元测试数不一致" in x for x in e),
       "测试段停在旧值时，没有产物也能抓出来: %r" % (e,))
    ck(any("未核" in x for x in s), "没产物时明说单测数未核: %r" % (s,))

    # 3. 有产物时逐处核到底
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 91, 128)
    ck(any("实际跑出 91 项" in x for x in e), "两处都与实跑不符时都报: %r" % (e,))
    e, c, s = audit(readme(91, 7, 90), ci(128, 90, 7), 7, 90, 128)
    ck(any("README 文首徽章" in x and "91" in x for x in e),
       "只有文首写错时精确指到那一处: %r" % (e,))

    # 4. 冒烟组数不符（README 与 ci.yml 各一条）
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 6, 90, 128)
    ck(any("6 组" in x for x in e), "README 冒烟组数不符时报: %r" % (e,))
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 8), 7, 90, 128)
    ck(any("ci.yml" in x and "步骤名写 8 组" in x for x in e),
       "ci.yml 冒烟步骤名不符时报: %r" % (e,))

    # 5. 素材份数不符（历史上真漂过：122 vs 128）
    e, c, s = audit(readme(90, 7, 90), ci(122, 90, 7), 7, 90, 128)
    ck(any("份素材" in x and "128" in x for x in e),
       "ci.yml 素材份数停在旧值时报出来: %r" % (e,))

    # 5b. README 的 CI 说明单测数（v1.201 漏改那一处）
    e, c, s = audit(readme(90, 7, 90, ci_unit=80), ci(128, 90, 7), 7, 90, 128)
    ck(any("CI 说明写 80" in x for x in e),
       "README 的 CI 说明单测数停在旧值时报出来: %r" % (e,))
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 91, 128)
    ck(any("README CI 说明" in x and "90" in x for x in e),
       "有产物时 CI 说明那处也逐处核: %r" % (e,))

    # 5c. 两处 WASM 组数（历史值外置后只剩当前值，彼此必须一致）
    bad = readme(90, 7, 90).replace("以及 7 组 WASM 冒烟", "以及 8 组 WASM 冒烟")
    e, c, s = audit(bad, ci(128, 90, 7), 7, 90, 128)
    ck(any("两处 WASM 组数不一致" in x for x in e),
       "WASM 组数两处漂移时报出来，且不假装核到了产物: %r" % (e,))
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128)
    ck(any("未核到产物" in x for x in c),
       "WASM 组数核过的地方明说未核到产物: %r" % (c,))

    # 5d. README 的「全部 N 份素材」（v1.214.0）：与 ci.yml 是同一个事实、两处
    #     各写一遍，实测就一直停在 118。
    e, c, s = audit(readme(90, 7, 90, fix=118), ci(128, 90, 7), 7, 90, 128)
    ck(any("README 有 1 处「全部 118 份素材」" in x for x in e),
       "README 的「全部 118 份素材」停在旧值时报出来: %r" % (e,))
    e, c, s = audit(readme(90, 7, 90, fix=128), ci(128, 90, 7), 7, 90, 128)
    ck(not e, "README 素材份数对上时不报错: %r" % (e,))

    # 5e. 各脚本的自测项数：README 两处 + ci.yml 步骤名，三处各写一遍。
    st = {"check_x.py": 41}
    readme_ok = readme(90, 7, 90,
                       selftest="`tests/check_x.py --self-test` 41 项 XML 结构守卫自测\n")
    ci_ok = ci(128, 90, 7,
               selftest="      - name: 结构（41 项自测 + 128 份素材）\n"
                        "        run: |\n"
                        "          python3 tests/check_x.py --self-test\n")
    e, c, s = audit(readme_ok, ci_ok, 7, 90, 128, st)
    ck(not e, "自测项数三处一致时不报错: %r" % (e,))
    ck(any("2 处自测项数" in x for x in c),
       "两处锚点都核过并记账: %r" % (c,))

    e, c, s = audit(readme(90, 7, 90, selftest="`tests/check_x.py --self-test` 38 项自测\n"),
                    ci_ok, 7, 90, 128, st)
    ck(any("README 说 check_x.py 自测 38 项，实跑 41 项" in x for x in e),
       "README 写 38、实跑 41 时报出来: %r" % (e,))

    e, c, s = audit(readme_ok, ci_ok.replace("（41 项自测", "（34 项自测"),
                    7, 90, 128, st)
    ck(any("ci.yml" in x and "34 项" in x for x in e),
       "ci.yml 步骤名写 34、实跑 41 时报出来: %r" % (e,))

    # 跑不出项数的脚本必须进「未核」并点名，不许当成通过。
    e, c, s = audit(readme_ok, ci_ok, 7, 90, 128, {"check_x.py": None})
    ck(not e and any("check_x.py" in x and "未核" in x for x in s),
       "取不到实跑项数时进「未核」并点名脚本: %r" % (s,))

    # 自测**自己红了**不是「未核」：v1.247.0 就是这样把一处红藏成一句
    # 「check_random_score.py 的项数未核」的——本地全电池照绿，CI 的那一步才红。
    e, c, s = audit(readme_ok, ci_ok, 7, 90, 128, {"check_x.py": None},
                    None, {"check_x.py": "[FAIL] 覆盖齐全时不许报未核"})
    ck(any("check_x.py" in x and "自己报了失败" in x for x in e),
       "自测红了必须进 errors 而不是「未核」: %r" % (e,))
    ck(not any("check_x.py" in x and "未核" in x for x in s),
       "同一个脚本不许既报红又报未核: %r" % (s,))

    # selftest=None（--no-selftest）时不核这一项，也不冤枉旧数字。
    e, c, s = audit(readme(90, 7, 90, selftest="`tests/check_x.py --self-test` 38 项自测\n"),
                    ci_ok, 7, 90, 128, None)
    ck(not e, "不核自测项数时不因旧数字报错: %r" % (e,))

    # 5f. BUILD.md 的同类数字（v1.214.0）：素材份数、单测输出样例、自测项数
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128, None,
                    "python tests/check_bar_beats.py   # 全部 118 份素材\n"
                    "成功时输出 `共 1832 项，失败 0 项 -> 全部通过`。\n"
                    "共 7 组，其中第 34 组直接比对 version.hpp。\n"
                    "| `wasm` | `wasm_smoke.mjs` 7 组（含产物版本号）|\n")
    ck(any("BUILD.md 有 1 处「全部 118 份素材」" in x for x in e),
       "BUILD.md 素材份数停在旧值时报出来: %r" % (e,))
    ck(any("BUILD.md 输出样例 说 1832 项" in x for x in e),
       "BUILD.md 的单测输出样例也逐处核: %r" % (e,))
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128, None,
                    "python tests/check_bar_beats.py   # 全部 128 份素材\n"
                    "成功时输出 `共 90 项，失败 0 项 -> 全部通过`。\n"
                    "共 7 组，其中第 34 组直接比对 version.hpp。\n"
                    "| `wasm` | `wasm_smoke.mjs` 7 组（含产物版本号）|\n")
    ck(not e, "BUILD.md 数字对上时不报错: %r" % (e,))

    # 5g. BUILD.md 的 WASM 组数（v1.216.0）：这两处从没被核过，一直写着 94 组，
    #     而实际早已 135 组。四处写同一个数、只核两处，剩下两处必定漂。
    def build(wasm=7, wasm_job=None, fix=128, unit=90, table=None):
        text = ("python tests/check_bar_beats.py   # 全部 %d 份素材\n"
                "成功时输出 `共 %d 项，失败 0 项 -> 全部通过`。\n"
                "共 %d 组，其中第 34 组直接比对 version.hpp。\n"
                "| `wasm` | `wasm_smoke.mjs` %d 组（含产物版本号）|\n"
                % (fix, unit, wasm, wasm if wasm_job is None else wasm_job))
        if table is not None:
            text += ("| `cpp` | ctest（%d 项）→ `check_x.py` %d 项自测 + %d 份素材 |\n"
                     % (unit, table, fix))
        return text

    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128, None, build())
    ck(not e, "BUILD.md 两处 WASM 组数对上时不报错: %r" % (e,))
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128, None, build(94))
    ck(any("BUILD.md 冒烟段 说 94 组" in x for x in e),
       "BUILD.md 的 WASM 组数停在 94 时报出来: %r" % (e,))
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128, None,
                    build(7, wasm_job=94))
    ck(any("BUILD.md 流水线表 说 94 组" in x for x in e),
       "流水线表的 WASM 组数单独漂了也报: %r" % (e,))

    # 5h. BUILD.md 流水线表的自测项数（v1.221.0）：同一事实的第三个副本，句式
    #     带反引号、没有 --self-test，此前 18 处条目一条都没进过锚点。
    e, c, s = audit(readme_ok, ci_ok, 7, 90, 128, st, build(table=41))
    ck(not e, "流水线表的自测项数对上时不报错: %r" % (e,))
    ck(any("BUILD.md 流水线表 1 处自测项数纳入核对" in x for x in c),
       "流水线表的条目纳入核对并记账: %r" % (c,))
    e, c, s = audit(readme_ok, ci_ok, 7, 90, 128, st, build(table=32))
    ck(any("BUILD.md 流水线表（自测） 说 check_x.py 自测 32 项，实跑 41 项" in x
           for x in e),
       "流水线表停在旧值时按处报出来: %r" % (e,))
    # 表被整体改写、一条 `N 项自测` 都不剩时是「没人核」，不许当通过。
    e, c, s = audit(readme_ok, ci_ok, 7, 90, 128, st, build())
    ck(any("流水线表里找不到" in x for x in e),
       "流水线表句式被改写时报锚点失效: %r" % (e,))

    # 5i. 核查面本身（v1.231.0）：前三类判据都在问「核到的数对不对」，这一类
    #     问「核到了几项」。实测两条静默通道——BUILD.md 整个文件不在时四段分支
    #     一起消失（48 处锚点一处没核），输出样例那行被改掉时那一处锚点
    #     既不进 checked 也不进 skipped；两种都印「一致」。
    full_build = build()
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128, None, full_build)
    ck(not e, "BUILD.md 五类数字齐全时不报错: %r" % (e,))
    ck(len(c) >= MIN_CHECKED, "齐全时核成 %d 项（下限 %d）" % (len(c), MIN_CHECKED))
    ck(coverage_errors(c, s, full_build, False) == [],
       "核查面齐全时不报未核: %r" % (coverage_errors(c, s, full_build, False),))
    none_errs = coverage_errors(c, s, None, False)
    ck(len(none_errs) == 1 and "BUILD.md 不存在" in none_errs[0],
       "BUILD.md 缺席必须报「不在」，不能静默少核: %r" % (none_errs,))
    ck(len(coverage_errors([], [], full_build, False)) == 1,
       "一项都没核成时报错（0 项不是「一致」）: %r"
       % (coverage_errors([], [], full_build, False),))
    ck(any("自测项数" in x for x in
           coverage_errors(["某处"], [], full_build, True)),
       "要核自测项数却 0 处记账时报错")
    # 输出样例那行被删：这一处锚点以前「读不出就当没这回事」
    no_sample = "\n".join(ln for ln in full_build.splitlines()
                          if "成功时输出" not in ln)
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128, None, no_sample)
    ck(any("共 N 项，失败 0 项" in x for x in e),
       "BUILD.md 的单测输出样例被删时报锚点失效: %r" % (e,))
    # 「全部 N 份素材」句式整批改写：以前只印一句「未核」，结论仍是「一致」
    renamed = full_build.replace("全部 128 份素材", "128 份素材")
    e, c, s = audit(readme(90, 7, 90), ci(128, 90, 7), 7, 90, 128, None, renamed)
    ck(any("找不到「全部 N 份素材」" in x for x in e),
       "BUILD.md 素材份数句式被改写时报锚点失效: %r" % (e,))

    # 6. 锚点被改掉：不许静默通过
    e, c, s = audit("README 改得面目全非\n", "", 7, 90, 128)
    ck(len(e) >= 4 and all("找不到" in x for x in e),
       "锚点都丢了要逐条报: %r" % (e,))

    # 7. 真实文件上的静态计数可用
    n = count_smoke_groups()
    ck(n >= 100, "能从 tests/smoke.py 数出组数（%d）" % n)
    f = count_fixtures()
    ck(f >= 100, "能数出 tests/fixtures 的份数（%d）" % f)

    print("自测 %d 项，失败 %d 项" % (total, fails))
    return fails


def main():
    if "--self-test" in sys.argv:
        return 1 if self_test() else 0
    if "--no-unit" in sys.argv:
        exe = ""
    elif "--exe" in sys.argv:
        exe = sys.argv[sys.argv.index("--exe") + 1]
    else:
        exe = default_exe()

    with open(README, encoding="utf-8") as f:
        readme_text = f.read()
    with open(CI, encoding="utf-8") as f:
        ci_text = f.read()
    build_text = None
    if os.path.exists(BUILD):
        with open(BUILD, encoding="utf-8") as f:
            build_text = f.read()
    smoke = count_smoke_groups()
    fixtures = count_fixtures()
    unit = read_unit_count(exe)
    # 文档里提到项数的每个守卫脚本都实跑一次 --self-test（纯逻辑，不需要产物）。
    want_selftest = "--no-selftest" not in sys.argv
    selftest = None
    selftest_red = None
    if want_selftest:
        scripts = sorted({s for _, s, _ in
                          selftest_anchors(readme_text, ci_text, build_text)})
        selftest = {}
        selftest_red = {}
        for s in scripts:
            n, red = read_selftest_count(s)
            selftest[s] = n
            if red:
                selftest_red[s] = red

    errors, checked, skipped = audit(readme_text, ci_text, smoke, unit, fixtures,
                                     selftest, build_text, selftest_red)
    if not want_selftest:
        skipped.append("各处写的自测项数未核：显式给了 --no-selftest")
    # 核查面本身的判据（v1.231.0）：核成几项、BUILD.md 在不在、自测项数有没有
    # 真记账。这些不进 audit 的返回，是因为 audit 的自测用例大量用
    # build_text=None 构造「只核 README/CI」的场景，那是**有意**不核。
    cov = coverage_errors(checked, skipped, build_text, want_selftest)
    for line in checked:
        print("[ok] " + line)
    for line in skipped:
        print("[未核] " + line)
    if errors or cov:
        for line in errors:
            print("[FAIL] " + line)
        for line in cov:
            print("[FAIL] " + line)
        print("文档计数与产物不一致：%d 处" % (len(errors) + len(cov)))
        return 1
    msg = "文档计数与产物一致：核过 %d 项锚点" % len(checked)
    if skipped:
        msg += "，另有 %d 项未核（见上）" % len(skipped)
    print(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
