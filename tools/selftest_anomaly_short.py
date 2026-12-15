#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""短时异动纯内存测试（不读 history、不启动服务）。

2026-11-13 用户要求：类似「8-9 点 1h 环比 +652%」不能被「当天不足 6 个
区间」直接漏掉。这里锁住短时异动的四个关键边界：
  · +650%、本小时 120 万  → 命中（模拟 652% 那种脉冲）
  · +650%、本小时 75 万   → 不命中（绝对量不到 100 万）
  · +140%、本小时 120 万  → 不命中（环比不到 300%）
  · 上一小时增量为 0     → 不命中（百分比分母太小）

Run:
  python tools/selftest_anomaly_short.py
"""
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import monitor

CST = timezone(timedelta(hours=8))
T0 = int(datetime(2026, 11, 13, 0, 1, tzinfo=CST).timestamp())


def series(last_two):
    """前 8 个点不动，最后两个点用来构造最近一小时和上一小时的增量。"""
    vals = [100_000_000] * 8 + list(last_two)
    return [[T0 + i * 3600, v] for i, v in enumerate(vals)]


def check(name, snaps, expect_hit, **kwargs):
    got = monitor.short_move(snaps, **kwargs)
    hit = got is not None
    ok = hit == expect_hit
    if got is not None:
        detail = "%+.0f%% / %s" % (got["qoq"], "{:,}".format(got["delta"]))
    else:
        detail = "None"
    print("%s  %-34s  %s" % ("PASS" if ok else "FAIL", name, detail))
    return ok


def main():
    ok = True
    # 08:01→09:01 增 120 万，07:01→08:01 增 16 万，环比 650%。
    ok &= check("652% 脉冲：120 万，命中", series([100_160_000, 101_360_000]), True)
    # 同样 650%，但本小时只有 75 万，绝对量不够。
    ok &= check("650% 小单：75 万，不命中", series([100_160_000, 100_910_000]), False)
    # 本小时 120 万，但上一小时已经 50 万，环比只有 140%。
    ok &= check("120 万但环比 140%，不命中", series([100_500_000, 101_700_000]), False)
    # 上一小时没有增量，分母为 0，不能算百分比。
    ok &= check("上一小时 0 增量，不命中", series([100_000_000, 101_200_000]), False)
    # note平台量级：把绝对量门槛降到 10 万，75 万/650% 就应命中。
    ok &= check("note平台阈值 10 万，命中", series([100_160_000, 100_910_000]), True,
                min_delta=100_000)

    # 端到端：analyze() 应把短时异动放进 shorts，而不是混进 items。
    import server
    old_history, old_topics = server.history, server.load_topics
    fake = {"t1": series([100_160_000, 101_360_000])}
    try:
        server.history = lambda: fake
        server.load_topics = lambda: [{"ch_id": "t1", "name": "短时测试",
                                      "category": "测试"}]
        d = server.analyze()
        got = d["shorts"][0] if d.get("shorts") else None
        hit = got is not None and got["qoq"] == 650.0 and got["delta"] == 1_200_000
        print("%s  %-34s  %s" % ("PASS" if hit else "FAIL", "analyze() 输出 shorts",
                                 "%+.0f%% / %s" % (got["qoq"], "{:,}".format(got["delta"]))
                                 if got else "None"))
        ok &= hit
    finally:
        server.history, server.load_topics = old_history, old_topics

    if ok:
        print("ALL PASS")
        return 0
    print("FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())
