#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""douban_weekly 的窗口/标题数学自检（不联网、不发帖）"""
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

CST = timezone(timedelta(hours=8))
import douban_weekly as wk                      # noqa: E402

_n_fail = 0


def T(name, ok, extra=""):
    global _n_fail
    print(("ok   " if ok else "FAIL ") + name + (("  | %s" % extra) if extra else ""))
    if not ok:
        _n_fail += 1


def _ts(*a):
    return int(datetime(*a, tzinfo=CST).timestamp())


# 周一 00:30（cron 起跑时刻）：终点 = 今天 0 点 → 窗口 = 上周一 → 本周一
s, e, span = wk.week_window(datetime(2026, 11, 30, 0, 30, tzinfo=CST))
T("周一 0 点后：终点 = 本周一 00:00", e == _ts(2026, 11, 30), str(e))
T("周一 0 点后：起点 = 上周一 00:00", s == _ts(2026, 11, 23), str(s))
T("周一 0 点后：标签 11.23-11.29", span == "11.23-11.29", span)

# 周三下午补跑：还是刚结束的那一周
_, e2, sp2 = wk.week_window(datetime(2026, 12, 2, 15, 0, tzinfo=CST))
T("周三补跑：终点 = 本周一 00:00", e2 == _ts(2026, 11, 30) and sp2 == "11.23-11.29", sp2)

# 周日深夜补跑：终点 = 6 天前的周一
_, e3, sp3 = wk.week_window(datetime(2026, 12, 6, 23, 0, tzinfo=CST))
T("周日补跑：终点 = 本周一 00:00", e3 == _ts(2026, 11, 30) and sp3 == "11.23-11.29", sp3)

# 跨月：12.1 周二 → 窗口 11.23-11.29
_, _, sp4 = wk.week_window(datetime(2026, 12, 1, 9, 0, tzinfo=CST))
T("跨月标签：11.23-11.29", sp4 == "11.23-11.29", sp4)

# 下周一 cron 起跑：窗口滚到 11.30-12.06
_, _, sp5 = wk.week_window(datetime(2026, 12, 7, 0, 40, tzinfo=CST))
T("下周一：标签 11.30-12.06", sp5 == "11.30-12.06", sp5)

# 帖子标题模板（2026-11-30 定：斜杠两边留空格，不带「周」字）
T("周帖标题", wk.WEEK_TPL.format(md="11.23-11.29")
  == "11.23-11.29 部分明星dsp平台 / note平台增长", wk.WEEK_TPL)

# 就绪判定：终点前 30 分钟内的快照算到齐，更早的不算
floor = _ts(2026, 11, 30) - 1800
T("终点余量：END_SLACK = 30 分钟", wk.END_SLACK == 1800, str(wk.END_SLACK))

print("\n%d 项，失败 %d" % (8, _n_fail))
sys.exit(1 if _n_fail else 0)
