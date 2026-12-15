#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""快照落库口径自检：topic_math.append_snapshot 的覆盖/追加/来源互顶规则。

2026-11-14 起主路与两个控制台的「取一次」共用这一个函数。曾经控制台手动
采集写三列（丢了来源标记）、覆盖窗口 30 秒和主路 45 分钟不一致——这些回归
由本文件挡住。纯离线，不联网。

2026-11-29 补一条：云端重试跨整点必须追加。16:01 被 16:35 覆盖、17:01 被
17:45 覆盖，两个整点会一起消失，PWA 看起来「没数据」但 Actions 全绿。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import topic_math  # noqa: E402

FAILED = []


def check(desc, got, want):
    ok = got == want
    print("  %s   %-38s got=%s want=%s" % ("OK " if ok else "FAIL", desc, got, want))
    if not ok:
        FAILED.append(desc)


# 云端轮次：同一整点内 45 分钟内的重试直接丢弃，保留正点第一条
base = 16 * 3600 + 60              # 16:01
s = [[base, 10, 5, 1]]
topic_math.append_snapshot(s, base + 34 * 60, 11, 6, 45 * 60, True, hour_bucket=True)
check("云端同小时 34 分钟重试被忽略", len(s), 1)
check("正点时间戳和值都不变", s[-1], [base, 10, 5, 1])
topic_math.append_snapshot(s, s[-1][0] + 46 * 60, 12, 7, 45 * 60, True, hour_bucket=True)
check("云端超过 45 分钟后追加", len(s), 2)

# 跨整点：哪怕只隔 26 分钟也追加，否则 16/17 两个整点会被重试轮吞掉
s = [[16 * 3600 + 35 * 60, 10, 5, 1]]       # 16:35
topic_math.append_snapshot(s, 17 * 3600 + 60, 11, 6, 45 * 60, True, hour_bucket=True)
check("云端跨整点 26 分钟仍追加", len(s), 2)
check("新整点保留自己的时间戳", s[-1][0], 17 * 3600 + 60)

# 手动采集：30 秒内覆盖自己，来源标记固定 0
s = [[2000, 10, 5, 0]]
topic_math.append_snapshot(s, 2015, 11, 6, 30, False)
check("手动 15 秒后覆盖不追加", len(s), 1)
check("手动覆盖后标记仍是 0", s[-1], [2015, 11, 6, 0])

# 不同来源不互顶：手动点绝不顶掉云端基准（否则 24h 增量少一档）
s = [[3000, 10, 5, 1]]
topic_math.append_snapshot(s, 3000 + 20, 11, 6, 30, False)
check("手动撞上云端点：追加而非覆盖", len(s), 2)
check("云端基准点原样保留", s[0], [3000, 10, 5, 1])
s = [[4000, 10, 5, 0]]
topic_math.append_snapshot(s, 4000 + 20, 11, 6, 45 * 60, True, hour_bucket=True)
check("云端撞上手动点：追加而非覆盖", len(s), 2)

# 老快照没有来源标记：分不清来源，宁可多一条
s = [[5000, 10, 5]]
topic_math.append_snapshot(s, 5000 + 10, 11, 6, 30, False)
check("无标记老快照不被覆盖", len(s), 2)
check("新点仍带完整四列", s[-1], [5010, 11, 6, 0])

# 空历史直接追加
s = []
topic_math.append_snapshot(s, 6000, 10, 5, 30, False)
check("空历史追加一条", s, [[6000, 10, 5, 0]])

# is_auto_ts 吃新口径：标记 0 的手动点即使分钟位落在自动窗口（1–8 分）也不算自动
ts_1007 = 10 * 3600 + 7 * 60 + 30
check("标记 0 优先于分钟位判据", topic_math.is_auto_ts([ts_1007, 10, 5, 0], 1, 8), False)
check("标记 1 直接判自动", topic_math.is_auto_ts([ts_1007, 10, 5, 1], 1, 8), True)

print()
if FAILED:
    print("快照落库自检未通过（%d 项）：%s" % (len(FAILED), "、".join(FAILED)))
    sys.exit(1)
print("快照落库口径自检通过（%d 项）" % 12)
