#!/usr/bin/env python3
"""WASM 导出清单一致性守护（纯标准库，本地 / CI 都能跑）。

项目的硬约定：新增或改名一个 WASM 导出，必须同步
  build/build_wasm.cmd、CMakeLists.txt、docs/index.html、tests/wasm_smoke.mjs
外加 src/wasm_bindings.cpp 里的 extern "C" 定义。历史上出过「源码已加
_midi2jianpu_musicxml，但 docs/wasm/ 里还是旧产物」的静默回归——CLI 测试全绿、
网页按钮点了没反应。这个脚本不编译、不开 wasm，只做静态比对，把清单漂移挡在
编译之前：

  1. 两个构建入口（cmd / CMake）的 EXPORTED_FUNCTIONS 与 RUNTIME_METHODS 完全一致；
  2. 两处清单与源码 extern "C" 里的业务导出定义完全一致（排除 _malloc / _free）；
  3. 网页与 WASM 冒烟里静态、动态调用到的每个符号都在清单里；
  4. v1.230：反过来也要核——每个业务导出都得真有调用点，网页与冒烟
     各自的调用符号数不能是 0。清单彼此一致但调用点整段删掉时，旧版
     照样印「五处无漂移」，等于什么都没核（#33）。

用法：python3 tests/check_wasm_exports.py
      python3 tests/check_wasm_exports.py --self-test
退出码 0 = 一致，1 = 有漂移（差异会逐项打印）。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME = {"_malloc", "_free"}  # Emscripten 运行时函数，源码里没有定义

# v1.230：清单彼此一致但**没人调用**时也是空转。实测网页 / 冒烟各调用
# 46 个符号；阈值取 20，只挡「调用点被整段删掉」，不卡正常增删。
MIN_PAGE_SYMBOLS = 20
MIN_SMOKE_SYMBOLS = 20
REQUIRED_PAGE_CALLS = {
    "_midi2jianpu_parse", "_midi2jianpu_html", "_midi2jianpu_musicxml",
    "_midi2jianpu_get_notes_json", "_midi2jianpu_set_lyrics",
}

problems = []


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def s_list(text, key, where):
    """取出 -sKEY=['a','b'] / -sKEY=["a","b"] 里的名字集合。"""
    m = re.search(r"-s" + key + r"=\[([^\]]*)\]", text)
    if not m:
        problems.append(f"{where}: 找不到 -s{key}=[...]")
        return set()
    names = set(re.findall(r"['\"]([^'\"]+)['\"]", m.group(1)))
    if not names:
        problems.append(f"{where}: -s{key} 清单解析为空")
    return names


def source_definitions(text):
    """从 extern "C" { ... } // extern "C" 块里取函数定义名。"""
    m = re.search(r'extern "C" \{(.*?)\} // extern "C"', text, re.S)
    if not m:
        problems.append('src/wasm_bindings.cpp: 找不到 extern "C" 块')
        return set()
    names = set()
    for line in m.group(1).splitlines():
        if line.lstrip().startswith("//"):
            continue
        mm = re.match(r"^\s*(?:const\s+)?[\w:*&<> ]+\s+(midi2jianpu_[a-z0-9_]+)\s*\(", line)
        if mm:
            names.add("_" + mm.group(1))
    return names


def used_symbols(text):
    """网页 / 冒烟里调用到的符号：wasmMod._x、mod._x、callWasm('x')、call('x')。"""
    found = set(re.findall(r"(?:wasmMod|mod)\.(_[A-Za-z0-9_]+)", text))
    for name in re.findall(r"(?:callWasm|call)\(\s*['\"]([A-Za-z0-9_]+)['\"]", text):
        found.add("_" + name)
    return found


def compare(a, b, label_a, label_b):
    if a != b:
        if a - b:
            problems.append(f"{label_a} 独有（{label_b} 缺）: {sorted(a - b)}")
        if b - a:
            problems.append(f"{label_b} 独有（{label_a} 缺）: {sorted(b - a)}")


def coverage_errors(cmd_fns, page, wasm_test):
    """调用点空转 / 导出无人调用时报未核，清单之间一致不算通过。"""
    errs = []
    biz = cmd_fns - RUNTIME
    page_syms = used_symbols(page)
    smoke_syms = used_symbols(wasm_test)
    if not biz:
        errs.append("构建清单里没有业务导出，本次未核")
    if len(page_syms) < MIN_PAGE_SYMBOLS:
        errs.append("网页只调用到 %d 个符号（至少 %d 个），本次未核"
                    % (len(page_syms), MIN_PAGE_SYMBOLS))
    if len(smoke_syms) < MIN_SMOKE_SYMBOLS:
        errs.append("WASM 冒烟只调用到 %d 个符号（至少 %d 个），本次未核"
                    % (len(smoke_syms), MIN_SMOKE_SYMBOLS))
    unused = biz - (page_syms | smoke_syms)
    if unused:
        errs.append("%d 个导出在网页与冒烟里都没有调用点，本次未核：%s"
                    % (len(unused), sorted(unused)))
    missing = REQUIRED_PAGE_CALLS - page_syms
    if missing:
        errs.append("网页不再调用关键导出，本次未核：%s" % sorted(missing))
    return errs


def self_test():
    total = failed = 0

    def ck(cond, label, extra=None):
        nonlocal total, failed
        total += 1
        if cond:
            print("  [PASS] " + label)
        else:
            failed += 1
            print("  [FAIL] " + label)
            if extra is not None:
                print("         %r" % (extra,))

    names = [f"_midi2jianpu_sym{i}" for i in range(20)]
    fns = set(names) | REQUIRED_PAGE_CALLS
    def call_site(name):
        return "wasmMod.%s();\n" % name

    full = "".join(call_site(n) for n in sorted(fns))
    ck(coverage_errors(fns, full, full) == [], "清单、网页、冒烟三方齐全时通过")
    ck(len(coverage_errors(fns, "", full)) >= 2, "网页调用点全删报未核")
    ck(len(coverage_errors(fns, "", "")) >= 3, "两侧调用点全删报未核")
    ck(any("没有调用点" in x for x in coverage_errors(
        fns | {"_midi2jianpu_unused"}, full, full)), "无人调用的导出报未核")
    no_parse = "".join(call_site(n) for n in sorted(fns) if n != "_midi2jianpu_parse")
    ck(any("关键导出" in x for x in coverage_errors(fns, no_parse, full)),
       "网页不调用关键导出报未核")
    ck(any("没有业务导出" in x for x in coverage_errors(set(), full, full)),
       "空清单报未核")
    print("自测 %d 项，失败 %d 项" % (total, failed))
    return 1 if failed else 0


def main():
    if "--self-test" in sys.argv:
        return self_test()
    cmd = read(os.path.join("build", "build_wasm.cmd"))
    cmake = read("CMakeLists.txt")
    src = read(os.path.join("src", "wasm_bindings.cpp"))
    page = read(os.path.join("docs", "index.html"))
    wasm_test = read(os.path.join("tests", "wasm_smoke.mjs"))

    cmd_fns = s_list(cmd, "EXPORTED_FUNCTIONS", "build/build_wasm.cmd")
    cmake_fns = s_list(cmake, "EXPORTED_FUNCTIONS", "CMakeLists.txt")
    compare(cmd_fns, cmake_fns, "build_wasm.cmd", "CMakeLists.txt")

    cmd_rt = s_list(cmd, "EXPORTED_RUNTIME_METHODS", "build/build_wasm.cmd")
    cmake_rt = s_list(cmake, "EXPORTED_RUNTIME_METHODS", "CMakeLists.txt")
    compare(cmd_rt, cmake_rt, "build_wasm.cmd(rt)", "CMakeLists.txt(rt)")

    src_fns = source_definitions(src)
    compare(cmd_fns - RUNTIME, src_fns, "构建清单(业务导出)", "wasm_bindings.cpp")

    for where, text in (("docs/index.html", page), ("tests/wasm_smoke.mjs", wasm_test)):
        missing = used_symbols(text) - cmd_fns - cmd_rt
        if missing:
            problems.append(f"{where} 调用了清单里没有的符号: {sorted(missing)}")
    problems.extend(coverage_errors(cmd_fns, page, wasm_test))

    if problems:
        print("X WASM 导出清单漂移：")
        for p in problems:
            print("  - " + p)
        print("\n新增 / 改名导出时，请同步 build/build_wasm.cmd、CMakeLists.txt、")
        print("src/wasm_bindings.cpp、docs/index.html、tests/wasm_smoke.mjs，并重编 docs/wasm/。")
        return 1
    n = len(cmd_fns - RUNTIME)
    n_page = len(used_symbols(page))
    n_smoke = len(used_symbols(wasm_test))
    print(f"OK WASM 导出清单一致：{n} 个业务导出 + {len(cmd_rt)} 个运行时方法，"
          f"网页核到 {n_page} 个调用符号 / 冒烟核到 {n_smoke} 个，")
    print("   build_wasm.cmd / CMakeLists.txt / wasm_bindings.cpp / 网页 / 冒烟 五处无漂移")
    return 0


if __name__ == "__main__":
    sys.exit(main())
