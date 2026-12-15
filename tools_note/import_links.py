#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量导入主题链接 —— 一次粘一堆，自动认名字、自动套分类。

背景：note平台的主题接口只认 24 位 page_id，**没有**免登录的「名字 → ID」反查
（web_api/sns/v1/topic/search 要登录态，Bing/搜索页 SSR 里也拿不到 ID）。
所以最快的路子是：App 里点进主题 → 分享 → 复制链接，攒一批粘过来。

用法：
    python tools_note/import_links.py links.txt          # 从文件读
    python tools_note/import_links.py                     # 从标准输入读（粘完 Ctrl+Z 回车）
    python tools_note/import_links.py --category 女明星 links.txt
    python tools_note/import_links.py --missing           # 只看dsp平台那边还差哪些没进note平台
    python tools_note/import_links.py --dry-run links.txt # 只报告，不写 topics.json

输入可以是任意脏东西：纯链接、带一堆参数的 App 分享链接、整段分享文案、
每行一条、一行好几条，都行。认不出 / 取不到数据的会跳过并单独列出来。

分类优先取 `--category`，否则拿主题名去比对dsp平台主题库（默认 ../douyin-tag-push/topics.json），
对得上就沿用dsp平台那边的分类，对不上记「未分类」。
"""

import argparse
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import note_monitor as monitor  # noqa: E402

DEFAULT_DOUYIN = os.path.normpath(os.path.join(HERE, "..", "douyin-tag-push", "topics.json"))

# 这些是「笔记」分享，不是主题页；提前剔掉能省一次请求
NOTE_HINTS = ("note_detail", "/explore/", "/discovery/item/", "noteid", "note_id=")


def read_input(path):
    if path and path != "-":
        with io.open(path, encoding="utf-8", errors="ignore") as f:
            return f.read()
    if sys.stdin.isatty():
        print("把分享链接/文案粘进来，粘完按 Ctrl+Z 再回车：", file=sys.stderr)
    return sys.stdin.read()


def douyin_map(path):
    """dsp平台主题库 → {主题名: 分类}"""
    try:
        with io.open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}, []
    m = {}
    for t in data:
        name = str(t.get("name") or "").strip()
        if name:
            m[name] = t.get("category") or "未分类"
    return m, [str(t.get("name") or "").strip() for t in data if t.get("name")]


def candidates(text):
    """从一坨文本里挑出候选 page_id（顺序保留、去重）。

    先整段试一次（分享链接里的 deeplink 可能跨行/带嵌套编码），
    再逐行试。笔记链接跳过。
    """
    out, seen = [], set()

    def push(pid, src):
        if not pid or pid in seen:
            return
        low = src.lower()
        if pid in low and any(h in low for h in NOTE_HINTS) and "topic" not in low:
            return
        seen.add(pid)
        out.append((pid, src))

    whole = text.strip()
    if whole:
        push(monitor.parse_page_id(whole), whole)
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        push(monitor.parse_page_id(line), line)
    return out


def coverage(names, topics):
    """dsp平台有、note平台还没有的名字。"""
    have = {str(t.get("name") or "").strip() for t in topics}
    return [n for n in names if n and n not in have]


def main():
    ap = argparse.ArgumentParser(description="批量导入note平台主题链接")
    ap.add_argument("file", nargs="?", help="链接文本文件（省略则从标准输入读）")
    ap.add_argument("--category", help="统一指定分类（默认按dsp平台主题库自动套）")
    ap.add_argument("--name", action="append", default=[],
                    help="按顺序给 --name 指定显示名，可重复（一般不用，官方名更准）")
    ap.add_argument("--douyin", default=DEFAULT_DOUYIN, help="dsp平台 topics.json 路径")
    ap.add_argument("--missing", action="store_true", help="只列还差哪些，不导入")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不写盘")
    args = ap.parse_args()

    topics = monitor.load_topics()
    dmap, dnames = douyin_map(args.douyin)

    if args.missing:
        miss = coverage(dnames, topics)
        print("dsp平台 %d 个主题，note平台已有 %d 个，还差 %d 个："
              % (len(dnames), len(dnames) - len(miss), len(miss)))
        by_cat = {}
        for n in miss:
            by_cat.setdefault(dmap.get(n, "未分类"), []).append(n)
        for cat in sorted(by_cat, key=lambda c: -len(by_cat[c])):
            print("\n  [%s] %d 个" % (cat, len(by_cat[cat])))
            print("    " + "、".join(by_cat[cat]))
        return

    text = read_input(args.file)
    if not text.strip():
        raise SystemExit("没有输入内容。")

    picked = candidates(text)
    if not picked:
        raise SystemExit("一条 page_id 都没认出来。确认粘的是主题页链接"
                         "（…/topic/normal/<24位> 或 …/page/topics/<24位>）。")

    have_ids = {str(t.get("page_id")) for t in topics}
    have_names = {str(t.get("name") or "").strip() for t in topics}

    added, dup, bad = [], [], []
    for i, (pid, src) in enumerate(picked):
        if pid in have_ids:
            dup.append((pid, "已在列表里"))
            continue
        views, official, discusses = monitor.fetch_topic(pid)
        if not official:
            bad.append((pid, "接口取不到数据（不是主题页，或 ID 有误）"))
            continue
        if official in have_names:
            dup.append((pid, "同名主题已有：%s" % official))
            continue
        name = args.name[i] if i < len(args.name) and args.name[i] else official
        cat = args.category or dmap.get(name) or dmap.get(official) or "未分类"
        topics.append({"name": name, "page_id": pid, "category": cat})
        have_ids.add(pid)
        have_names.add(name)
        added.append((name, pid, cat, views, discusses))

    print("认出 %d 个候选：新增 %d、跳过 %d、失败 %d"
          % (len(picked), len(added), len(dup), len(bad)))
    for name, pid, cat, views, discusses in added:
        print("  + %-10s %s  [%s]  %s / %s"
              % (name, pid, cat, monitor.fmt_wan(views),
                 "{:,}".format(discusses) if discusses else "—"))
    for pid, why in dup:
        print("  = %s  %s" % (pid, why))
    for pid, why in bad:
        print("  ! %s  %s" % (pid, why))

    if added and not args.dry_run:
        monitor.save_topics(topics)
        print("\n已写入 topics.json（共 %d 个主题）。" % len(topics))
    elif added:
        print("\n（--dry-run：未写入 topics.json）")

    miss = coverage(dnames, topics)
    if dnames:
        print("\ndouyin %d 个主题里，note平台还差 %d 个%s"
              % (len(dnames), len(miss),
                 "：" + "、".join(miss[:12]) + ("…" if len(miss) > 12 else "") if miss else "，已对齐。"))

    if bad:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
