#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dsp平台详情接口「有播放量但缺参与人数」重试自检（离线，不联网）。

2026-11-11 赵露思 23:01 那轮：接口返回了播放量，但 user_count 缺失，
采集把参与人数记成 None，图上的参与量变成「—」。现在接口若第一次缺
user_count，会原地再试一次；第二次仍缺才如实记 None，不拿旧值冒充。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import monitor as m                         # noqa: E402

PASS = []
FAIL = []


def T(name, ok, extra=""):
    print(("  OK  " if ok else "  FAIL") + "  " + name + ("  " + extra if extra else ""))
    (PASS if ok else FAIL).append(name)


class FakeGet:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        if not self.payloads:
            raise RuntimeError("no more payloads")
        p = self.payloads.pop(0)
        return json.dumps(p)


def run(payloads):
    orig_get, orig_throttle = m._get, m.throttle
    with m._stats_lock:
        m.STATS["api_fail"] = 0
        m.STATS["api"] = 0
    fake = FakeGet(payloads)
    m._get = fake
    m.throttle = lambda *a, **k: None
    try:
        return m.fetch_by_api("123"), fake.calls
    finally:
        m._get, m.throttle = orig_get, orig_throttle


base = {"status_code": 0, "ch_info": {"view_count": 100, "cha_name": "甲"}}
with_users = {"status_code": 0, "ch_info": {"view_count": 100, "cha_name": "甲",
                                            "user_count": 123}}
no_users2 = {"status_code": 0, "ch_info": {"view_count": 100, "cha_name": "甲"}}

(v, n, u), calls = run([base, with_users])
T("第一次缺 user_count → 第二次补回", (v, n, u) == (100, "甲", 123) and calls == 2,
  "calls=%d" % calls)

(v, n, u), calls = run([with_users])
T("第一次就有 user_count → 不重试", (v, n, u) == (100, "甲", 123) and calls == 1,
  "calls=%d" % calls)

(v, n, u), calls = run([base, no_users2])
T("两次都缺 → 保留播放量、人数为 None", (v, n, u) == (100, "甲", None) and calls == 2,
  "calls=%d" % calls)

(v, n, u), calls = run([{}, {}])
T("两次都没有播放量 → 整体失败", (v, n, u) == (None, None, None) and calls == 2,
  "calls=%d" % calls)

print()
if FAIL:
    print("dsp平台参与人数重试自检失败 %d 项：%s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("dsp平台参与人数重试自检通过（%d 项）" % len(PASS))
