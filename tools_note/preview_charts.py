#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线预览榜单图：造一份 24 小时的假历史直接出图，不联网、不碰真数据。

改版式（字号/间距/配色）时用它，别拿真采集反复试 —— 云端每小时采一轮、
合成图只在 0 点轮重画。

    python tools_note/preview_charts.py                  # 出到 _preview/
    python tools_note/preview_charts.py --out /tmp/x --rows 24

造的数是随机游走，量级照着真实主题来（浏览量十亿级、讨论数几十万级），
所以列宽、字号降档、截断这些位置和真实数据下的表现一致。
"""
import argparse
import os
import random
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import note_monitor as monitor  # noqa: E402
import note_charts as charts   # noqa: E402

NAMES = ["蔚来", "新年", "折月亮", "谷雨", "演唱会", "成都美食", "秋季穿搭", "考研", "露营", "猫",
         "健身打卡", "咖啡", "数码好物", "摄影", "手帐", "追剧", "旅行", "护肤", "读书", "烘焙",
         "二手车", "装修"]


def build(rows_n):
    rnd = random.Random(20261103)
    topics, history = [], {}
    base_ts = datetime(2026, 11, 3, 21, 7, tzinfo=monitor.CST).timestamp()
    for i in range(rows_n):
        name = NAMES[i % len(NAMES)] + ("" if i < len(NAMES) else str(i // len(NAMES) + 1))
        cat = "汽车" if i % 3 == 0 else ("节日" if i % 3 == 1 else "生活")
        pid = ("%024x" % (0x5bfd5dcb0af6350001652788 + i))[-24:]
        views = rnd.randint(2 * 10**8, 8 * 10**9)
        disc = rnd.randint(3 * 10**4, 4 * 10**6)
        step_v = views // rnd.randint(60, 400)
        step_d = max(1, disc // rnd.randint(80, 600))
        snaps = []
        for k in range(14):                       # 14 条 × 2 小时 = 26 小时
            ts = int(base_ts - (13 - k) * 7200)
            snaps.append([ts, views, disc])
            views += int(step_v * rnd.uniform(.6, 1.5))
            disc += int(step_d * rnd.uniform(.5, 1.6))
        topics.append({"name": name, "page_id": pid, "category": cat})
        history[pid] = snaps
    return topics, history


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "_preview"))
    ap.add_argument("--rows", type=int, default=22, help="造多少个主题（>20 可验证截断）")
    args = ap.parse_args()

    topics, history = build(args.rows)
    rows = monitor.rows_from_history(topics, history)
    stamp = monitor.ts_label(history[topics[0]["page_id"]][-1][0], full=True)
    os.makedirs(args.out, exist_ok=True)
    paths = charts.render_charts(rows, stamp, args.out)
    for p in paths:
        print("  %s  %.0fKB" % (p, os.path.getsize(p) / 1024.0))
    if not paths:
        print("没出图（正常，说明没有可算的增量）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
