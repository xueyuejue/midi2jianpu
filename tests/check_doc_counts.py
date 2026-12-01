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

用法：
  python tests/check_doc_counts.py                 # 全量核对（有产物则连同单测数一起核）
  python tests/check_doc_counts.py --self-test     # 纯逻辑自测
  python tests/check_doc_counts.py --exe PATH      # 指定单元测试可执行文件
  python tests/check_doc_counts.py --no-unit       # 只核静态项，明确跳过单测数
"""
import glob
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README = os.path.join(ROOT, "README.md")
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
P_CI_FIXTURES = re.compile(r"^\s*- name: .*?(\d+) 份素材", re.M)
P_CI_UNIT = re.compile(r"^\s*- name: .*?单元测试（(\d+) 项）", re.M)
P_CI_SMOKE = re.compile(r"^\s*- name: .*?CLI 端到端冒烟（(\d+) 组）", re.M)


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


def audit(readme_text, ci_text, smoke_groups, unit_count, fixtures):
    """返回 (errors, checked, skipped)。

    errors  : 需要让 CI 变红的文案列表
    checked : 真的核过的项（每条带实际值，方便对账）
    skipped : 明确没核的项（必须说清为什么没核）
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
        checked.append("README 两处 WASM 组数一致（%d，未核到产物）"
                       % int(m_wasm_badge.group(1)))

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
        named = [("README 文首徽章", top_unit), ("README 测试段", badge_unit),
                 ("README CI 说明", int(m_ci_desc.group(1)) if m_ci_desc else None),
                 ("ci.yml 步骤名", int(m_ci_unit.group(1)) if m_ci_unit else None)]
        bad = [(label, value) for label, value in named
               if value is not None and value != unit_count]
        for label, value in bad:
            errors.append("%s 说 %d 项单元测试，实际跑出 %d 项"
                          % (label, value, unit_count))
        if not bad and all(v is not None for _, v in named):
            checked.append("单元测试数 %d = test_basic 实跑结果（README 两处 + ci.yml）"
                           % unit_count)

    return errors, checked, skipped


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

    def readme(top_unit, top_smoke, badge_unit, wasm_groups=7, ci_unit=None):
        return ("- [x] %d 项单元测试 + %d 组端到端冒烟测试 + 28 项 CI 失败报告自测\n"
                "- 测试：内置断言 %d 项单元测试，另有解析层模糊测试\n"
                "- [x] %d 组 WASM 产物一致性检查\n"
                "推送后跑 CMake 编译 + %d 项单测，以及 %d 组 WASM 冒烟\n"
                % (top_unit, top_smoke, badge_unit, wasm_groups,
                   top_unit if ci_unit is None else ci_unit, wasm_groups))

    def ci(fix, unit, smoke, places=2):
        head = "      - name: 单元测试（%d 项）\n" % unit
        mid = "".join("      - name: 守卫（%d 份素材）\n" % fix for _ in range(places))
        tail = "      - name: CLI 端到端冒烟（%d 组）\n" % smoke
        return head + mid + tail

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
    smoke = count_smoke_groups()
    fixtures = count_fixtures()
    unit = read_unit_count(exe)

    errors, checked, skipped = audit(readme_text, ci_text, smoke, unit, fixtures)
    for line in checked:
        print("[ok] " + line)
    for line in skipped:
        print("[未核] " + line)
    if errors:
        for line in errors:
            print("[FAIL] " + line)
        print("文档计数与产物不一致：%d 处" % len(errors))
        return 1
    print("文档计数与产物一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
