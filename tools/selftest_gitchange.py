#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自检：`gitchange` 能不能把提交信息里的 FILES 尾巴解对（中文名不许带转义残渣）。

为什么专门测这个（2026-11-10 02:02 事故）：`git diff --cached --name-only` 默认
`core.quotePath=true`，中文文件名会被写成 `"week_\344\273\212..."`。这段转义串塞进
`FILES:` 尾巴后，Gitee 侧 `name not in files` 永远成立 → 周报帖换图判断失效
→ 图一直停在旧版本，且**全程静默**
（Gitee 日志只打一句「这轮没动…跳过」，看起来完全正常）。

两条防线都在这里兜：
  1. 生产者：monitor.yml 生成清单时 `-c core.quotePath=false`（不再产生转义）
  2. 消费者：gitchange._unquote_path 把旧格式还原（历史提交仍然解得出）

用法：python tools/selftest_gitchange.py   —— 全通过退出 0，否则 1。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import gitchange as g          # noqa: E402

FAILS = []


def check(name, got, want):
    ok = got == want
    print("%-46s %s" % (name, "OK" if ok else "FAIL got=%r want=%r" % (got, want)))
    if not ok:
        FAILS.append(name)


def main():
    # 1) 单个中文名的八进制转义（一个汉字 3 个 \NNN，必须拼成字节再解码）
    check("转义的中文名还原",
          g._unquote_path('"week_\\344\\273\\212\\345\\244\\251\\346\\230\\257'
                          '\\345\\244\\252\\351\\230\\263\\351\\233\\250.png"'),
          "week_今天是太阳雨.png")

    # 2) 纯 ASCII 名字本来就不带引号，别动它
    check("无引号原样返回", g._unquote_path("history.json.gz"), "history.json.gz")

    # 3) 带空格的 name 会被加引号，但没有转义
    check("带空格的引号名", g._unquote_path('"a b.png"'), "a b.png")

    # 4) 反斜杠与引号的转义
    check("引号/反斜杠转义", g._unquote_path('"a\\"b\\\\c.md"'), 'a"b\\c.md')

    # 5) 真仓库上的端到端：解出来的名字里不该再有引号或 \NNN 残渣
    files = g.last_commit_files()
    if files is None:
        print("%-46s SKIP（判不出，可能在非 git 目录）" % "当前 HEAD 的 FILES 端到端")
    else:
        dirty = [f for f in files if f.startswith('"') or "\\3" in f]
        check("当前 HEAD 的 FILES 端到端", dirty, [])
        print("     FILES = %s" % "、".join(files[:8]))

    if FAILS:
        print("\n!! %d 项没过：%s" % (len(FAILS), "、".join(FAILS)))
        return 1
    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
