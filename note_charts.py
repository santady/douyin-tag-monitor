#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""note平台主题榜单图（极简杂志风，需要 Pillow）

版式与dsp平台侧**同构**，一格都没挪：1080 宽、页边距 100、行高 94、TOP=380，
右上角对比区间 24px 粗体，大标题 72px 粗体，第一列 24px 灰、第二列 30px 黑粗。
差别只在口径与文案：播放量 → 浏览量，参与人数 → 讨论数。

单独成文件而不是塞进 monitor.py：采集那条链仍然只用标准库，
云端没装 Pillow 时 `python monitor.py` 照样跑得通，`--charts` 才会 import 这里。

    python charts.py                 # 从 history.json.gz 出图，不联网
    python charts.py --only 汽车      # 只出一张
    python charts.py --out /tmp/x     # 换输出目录
"""
import argparse
import glob
import os
import sys
from collections import Counter
from datetime import datetime

import note_monitor as monitor

MAX_CHART_ROWS = 20                  # 每张图最多显示多少个主题（按 24 小时浏览量降序取前 N）

# 配色（与dsp平台侧一致：近黑 / 次要灰 / 装饰灰 / 极细分隔线）
INK = (15, 15, 18)          # 近黑：标题、主数据、粗线
GREY = (154, 154, 162)      # 次要：列头、数据来源
FAINT = (216, 216, 222)     # 装饰/置灰：缺数据的「—」
HAIR = (232, 232, 236)      # 行间分隔线
C1 = (126, 126, 134)        # 第一列数据：比 GREY 深一档，读得清又不抢

# 竖排节奏（改字号必须同步重排，详见 references/xhs.md）
W = 1080
M = 100                     # 页边距（大留白）
RIGHT = W - M
TOP = 380                   # 列表起点（上方留列头）
ROW = 94                    # 行高

TITLE = "24 小时增量"        # 口径固定写「24 小时」，不按真实跨度改写
KICKER = "XIAOHONGSHU  TOPIC  ·  GROWTH"
SOURCE = "数据来源：note平台主题"

from chart_fonts import pick_font_factory, draw_num, num_advance, \
    spaced as draw_spaced, spaced_width   # 与dsp平台榜/合成图共用一份候选与字距绘制


def _safe_filename(s):
    """分类名 → 文件名：去掉 Windows 上非法的那几个字符"""
    out = "".join("_" if c in '\\/:*?"<>|' or c.isspace() else c for c in (s or ""))
    return out.strip("_") or "未分类"


def _slot_ts(ts, max_lag_min=15):
    """把「几点几分抓到的」归到它所属的 :01 档，**只用于图上的区间文字**。

    快照名义上落在偶数整点的 :01，但抓一轮 60+ 个主题要几十秒到几分钟，
    落盘时刻常被推到 :03 ～ :10。图上写「00:10 - 00:09」读起来像随手划的区间，
    写「00:01 - 00:01」才是「这一档的 24 小时」的意思。

    只在**推后不超过 max_lag_min 分钟**时归一档；迟得多的（手动「立即采集」落在
    :20 :45）照实写 —— 把 23:45 写成 23:01 就不是归整，是编。
    """
    dt = datetime.fromtimestamp(ts, monitor.CST)
    if 0 <= dt.minute <= max_lag_min:
        return ts - dt.minute * 60 - dt.second + 60   # 归到该小时的 :01:00
    return ts


def _slot_label(stamp, max_lag_min=15):
    """stamp 字符串（YYYY-MM-DD HH:MM）归到所属的 :01 档。

    没有可用增量的分类（刚加入、全断档）图上退回写运行时刻，别让这一类图
    和别的图差着八九分钟 —— 同一批图，时间应该长一个样。
    """
    try:
        dt = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return stamp
    if 0 <= dt.minute <= max_lag_min:
        return dt.replace(minute=1).strftime("%Y-%m-%d %H:%M")
    return stamp


def chart_range(rows):
    """一组主题的对比区间 (起点, 终点)，两端都来自快照本身。

    终点 = 基准 + 跨度 = **最新一条快照**的时刻（手动刚抓的那条也算）。

    **不能拿本次运行时刻当终点**：一次「立即采集」里，抓取和出图之间还隔着几十秒，
    历史上的时刻是抓取那一刻，不是写图那一刻；早先直接写 stamp，还会和增量用的
    端点不是同一条快照，图上于是出现「说的是 A 时刻、算的是 B 时刻」。

    返回的是**真实时刻**；图上显示前再走一遍 _slot_ts 归到 :01 档，
    所以「00:10 - 00:09」会显示成「00:01 - 00:01」，数值仍按真实的两条快照算。

    取众数：同一轮采集几乎总落在同一条基准上，个别主题因断档取到别的点，
    不污染这一行说明。没有可用增量时返回 (None, None)，调用方退回显示运行时刻。
    """
    cand = [(r.get("base_ts"), r.get("span")) for r in rows
            if r.get("d1") is not None and r.get("base_ts") and r.get("span")]
    if not cand:
        return None, None
    base = Counter(b for b, _ in cand).most_common(1)[0][0]
    ends = Counter(int(round(b + s * 3600)) for b, s in cand)
    return base, ends.most_common(1)[0][0]


def render_charts(rows, stamp, out_dir, only=None):
    """每个分类一张榜单图，返回生成的文件路径列表。

    rows 用 monitor.collect() 或 monitor.rows_from_history() 的产物均可
    —— 两边字段口径一致，所以控制台手动出图和云端定时出图画出来是同一张。
    """
    from PIL import Image, ImageDraw

    ok = [r for r in rows if r.get("ok")]
    if not ok:
        return []

    groups = {}
    for r in ok:
        groups.setdefault(r["cat"] or "未分类", []).append(r)

    # 图上只列这一轮真算出了增量的主题：算不出的（刚加入、断档、跨度不足 23 小时、
    # 刚手动采过）不画 —— 否则「24 小时」会变成半天或几十天的累计值，
    # 数字看着合理其实是错的
    shown = {c: [r for r in g if r.get("d1") is not None] for c, g in groups.items()}
    for g in shown.values():
        g.sort(key=lambda r: -r["d1"])          # 24 小时浏览量降序
    order = sorted(groups, key=lambda c: (not shown[c],
                                          -max([x["d1"] for x in shown[c]] or [0])))

    if only:
        order = [c for c in order if c == only]
        if not order:
            return []

    # 清掉上一次生成的：分类改名/删空后别留旧图。只出单张时不动其他分类的图
    if not only:
        for f in glob.glob(os.path.join(out_dir, "xhs_chart_*.png")):
            try:
                os.remove(f)
            except OSError:
                pass

    F = pick_font_factory()

    # 增量到底在比哪两个时刻？**每个分类各算各的**：各分类断档情况不一样，
    # 区间跟着各自的真实快照走，不混用别的分类。两端都来自快照（见 chart_range）。
    paths = []
    for cat in order:
        items = shown[cat][:MAX_CHART_ROWS]
        n = len(items)
        if not items:          # 整个分类都不足 23 小时 → 不出空表图；全部空时 paths=[]，调用方报「没有可出的图」
            continue
        base_ts, end_ts = chart_range(items)

        H = TOP + max(n, 1) * ROW + 150
        img = Image.new("RGB", (W, H), (255, 255, 255))
        d = ImageDraw.Draw(img)

        # 顶部小标签 + 对比区间
        draw_spaced(d, M, 128, KICKER, F(19), GREY, spacing=3)
        # 右上角给**确切时刻**：想说「比的是哪一刻」抬头就能看到，不用翻页脚。
        # 口径词（近 24 小时）由大标题和列头承担，这里不重复。
        #
        # 左端是增量基准那条快照，右端是数据截止那条（不是运行时刻，理由见 chart_range）；
        # 两端都过一遍 _slot_ts 归到所属 :01 档，于是「00:10 - 00:09」显示成
        # 「00:01 - 00:01」—— 这一档 24 小时该有的样子。算不出的分类退回运行时刻，
        # 但同样归到 :01，别让同一批图的时间刻度差着八九分钟。
        tm = ("%s - %s" % (monitor.ts_label(_slot_ts(base_ts), full=True),
                           monitor.ts_label(_slot_ts(end_ts), full=True))
              if base_ts and end_ts else _slot_label(stamp))
        # 字号自适应：KICKER 加字距后宽 413px，24px 粗体的区间串宽 452px，
        # 两者在 1080 画布上只差 15px —— 会贴在一起。这里按剩余空间自动降档
        # （实测 24px 只剩 15px 空隙，降到 23px 得 39px），换文案后不用再手工量。
        # dsp平台侧 KICKER 短 5 个字符、空隙有 70px，这边偏紧一格，是标签长而不是排版错。
        avail = RIGHT - (M + spaced_width(d, KICKER, F(19), 3)) - 26
        fs = 24
        while fs > 18 and d.textlength(tm, font=F(fs, True)) > avail:
            fs -= 1
        d.text((RIGHT, 128), tm, font=F(fs, True), fill=(52, 52, 60), anchor="rm")

        # 大标题 + 满宽粗线
        d.text((M, 232), TITLE, font=F(72, True), fill=INK, anchor="lm")
        d.line([M, 312, RIGHT, 312], fill=INK, width=3)

        # 讨论数的有无按**绝对值**判断（增量要两端都有数才算得出，
        # 新加入的主题历史没攒够时那半列全是「—」，但格式固定不变，数据会自己长出来）
        has_d = any(r.get("discusses") for r in items)
        heads = ["总浏览量" + ("/讨论数" if has_d else ""),
                 "24 小时浏览量" + ("/讨论数" if has_d else "")]

        f_c1 = F(24)          # 列 1：累计绝对值，灰色次要信息
        f_c2 = F(30, True)    # 列 2：近 24 小时增量，主角，黑粗
        texts = []
        for r in items:
            # 总浏览量列用「亿」（几十亿级写「万」太长没有量感）
            a = monitor.fmt_yi(r["views"]) if r.get("views") else "—"
            if has_d:
                a += " / " + (monitor.fmt_wan(r["discusses"]) if r.get("discusses") else "—")
            b = monitor.fmt_period(r.get("d1"))
            if has_d:
                b += " / " + monitor.fmt_people(r.get("du1"))
            texts.append((a, b))

        # 按内容分配列宽（不各占一半）：列 2 是主角，它要多少给多少，列 1 拿剩下的
        w1 = max([num_advance(a, f_c1) for a, b in texts] or [0])
        w2 = max([num_advance(b, f_c2) for a, b in texts] or [0])

        GAP = 26                       # 两列之间的空隙
        PAD = 14                       # 最右列右缘到画布右边的留白
        c2_right = RIGHT - PAD
        c1_right = c2_right - w2 - GAP
        c1_left = c1_right - w1

        # 名字列宽度自适应：放不下先把名字字号降一档
        # （名字是次要信息，24 小时那列才是主角，必要时先牺牲名字）
        name_limit = c1_left - M - 28
        for ns in (34, 32, 30, 28, 26, 24):
            f_name = F(ns)
            if max([d.textlength(r["name"], font=f_name) for r in items] or [0]) <= name_limit:
                break

        if items:
            # 列头右缘跟着各自的**数据**右缘走，标题和数据严格对齐
            for i, (lab, cx) in enumerate(zip(heads, (c1_right, c2_right))):
                d.text((cx, 350), lab, font=F(22, i == len(heads) - 1),
                       fill=INK if i == len(heads) - 1 else GREY, anchor="rm")
        else:
            d.text((M, TOP + 6), "暂无有效的 24 小时对比", font=F(32), fill=GREY, anchor="lm")
            d.text((M, TOP + 58), "历史快照不足一天，等云端多采集几次再看；主题数据仍记录在 report.md",
                   font=F(19), fill=FAINT, anchor="lm")

        for j, r in enumerate(items):
            y = TOP + j * ROW
            nodata = r.get("views") is None      # 只按「有没有总量」判断，增量缺失只显示 —
            nm = r["name"]
            if d.textlength(nm, font=f_name) > name_limit:
                while nm and d.textlength(nm + "…", font=f_name) > name_limit:
                    nm = nm[:-1]
                nm += "…"
            d.text((M, y + 42), nm, font=f_name, fill=FAINT if nodata else INK, anchor="lm")

            a, b = texts[j]
            draw_num(d, (c1_right, y + 42), a, f_c1,
                     FAINT if a == "—" else C1, anchor="rm")
            draw_num(d, (c2_right, y + 42), b, f_c2,
                     FAINT if b == "—" else INK, anchor="rm")

            if j < n - 1:
                d.line([M, y + ROW - 1, RIGHT, y + ROW - 1], fill=HAIR, width=1)

        # 页脚：只有数据来源 + 右下署名，不加任何说明文字
        fy = TOP + max(n, 1) * ROW + 56
        d.line([M, fy, RIGHT, fy], fill=INK, width=2)
        d.text((M, fy + 34), SOURCE, font=F(20), fill=GREY, anchor="lm")
        draw_spaced(d, RIGHT, fy + 34, "observatrice", F(19), (182, 182, 192),
                    spacing=3, right=True)

        path = os.path.join(out_dir, "xhs_chart_%s.png" % _safe_filename(cat))
        # 32 色调色板：纯黑白的设计几乎无损，体积约为 RGB PNG 的 1/3.5
        img.convert("P", palette=Image.ADAPTIVE, colors=32).save(path, optimize=True)
        paths.append(path)

    return paths


def main():
    ap = argparse.ArgumentParser(description="note平台主题榜单图（离线，不联网）")
    ap.add_argument("--only", help="只出某个分类的图")
    ap.add_argument("--out", default=monitor.HERE, help="输出目录，默认仓库根目录")
    args = ap.parse_args()

    topics = [t for t in monitor.load_topics() if t.get("page_id")]
    if not topics:
        raise SystemExit("topics.json 里没有主题，先用 monitor.py --add 加一个。")
    history = monitor.load_history()
    rows = monitor.rows_from_history(topics, history)

    # 时间戳取历史里最新那条快照，而不是「现在」—— 离线出图不该假装是刚采的
    last = max([r["ts"] for r in rows if r.get("ts")] or [0])
    stamp = monitor.ts_label(last, full=True) if last else monitor.now_label()

    os.makedirs(args.out, exist_ok=True)
    paths = render_charts(rows, stamp, args.out, only=args.only)
    if not paths:
        raise SystemExit("没有可出的图（没有主题攒够 23 小时的 24 小时增量，或者分类名不存在）。")
    for p in paths:
        print("  %s  %.0fKB" % (p, os.path.getsize(p) / 1024.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
