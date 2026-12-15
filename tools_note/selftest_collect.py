#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""note平台采集容错自检（离线、纯内存，不联网）。

2026-11-11 修的坑：`fetch_topic` 没有捕获 `_get` 抛出的网络异常，`collect` 的
`ex.map` 也没有 per-topic try —— 一个主题连续两次超时，整轮 78 个主题一条都不写。
这里用假 `fetch_topic` 原样跑 `collect`，盯住三件事：

  1. 单主题异常只落一行失败，其余主题照常写快照
  2. 全失败时也不抛异常，交给上层告警 / 提交
  3. 失败行带齐 report / 控制台读的字段（d12、span12 等），别在渲染时 KeyError

2026-11-12 追加 `fetch_topic` 的软失败重试：200 但 success=false / 空 page_info /
非 JSON 响应都原地再问一次（章若楠 18:01 丢点就是这种），且只在空结果时重试。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import note_monitor as m                       # noqa: E402

PASS = []
FAIL = []


def T(name, ok, extra=""):
    print(("  OK  " if ok else "  FAIL") + "  " + name + ("  " + extra if extra else ""))
    (PASS if ok else FAIL).append(name)


ORIG = m.fetch_topic


def fake(pid):
    if pid == "bad":
        raise TimeoutError("simulated timeout")
    return 100, "官方名-" + pid, 10


def run(topics):
    m.fetch_topic = fake
    try:
        hist = {}
        rows = m.collect(topics, hist, 1700000000)
        return rows, hist
    finally:
        m.fetch_topic = ORIG


ORIG_GET = m._get
ORIG_SLEEP = m.time.sleep

GOOD = json.dumps({"success": True, "data": {"page_info": {
    "name": "官方名", "view_num": 12345, "discuss_num": 7}}}, ensure_ascii=False)
EMPTY = json.dumps({"success": False, "data": {}}, ensure_ascii=False)
NO_VIEW = json.dumps({"success": True, "data": {"page_info": {
    "name": "只有名字"}}}, ensure_ascii=False)


def fetch_with(responses):
    """把 _get 换成按顺序吐假响应的桩，返回 (fetch_topic 结果, 请求次数)"""
    calls = {"n": 0}

    def fake_get(url, **kw):
        i = min(calls["n"], len(responses) - 1)
        calls["n"] += 1
        return responses[i]

    m._get = fake_get
    m.time.sleep = lambda s: None          # 重试的 1.2s 别真等
    try:
        return m.fetch_topic("pid"), calls["n"]
    finally:
        m._get = ORIG_GET
        m.time.sleep = ORIG_SLEEP


def test_fetch_retry():
    r, n = fetch_with([GOOD])
    T("首次成功只发一次请求", n == 1 and r == (12345, "官方名", 7))

    r, n = fetch_with([EMPTY, GOOD])
    T("空结果重试一次后成功", n == 2 and r == (12345, "官方名", 7))

    r, n = fetch_with([EMPTY, EMPTY])
    T("连续两次空才判失败", n == 2 and r == (None, None, None))

    r, n = fetch_with(["<html>风控页</html>", GOOD])
    T("非 JSON 响应也走重试", n == 2 and r == (12345, "官方名", 7))

    r, n = fetch_with([NO_VIEW, EMPTY])
    T("有名字无浏览量时保住名字", r == (None, "只有名字", None) and n == 2)


def main():
    print("fetch_topic 软失败重试：")
    test_fetch_retry()
    print()
    print("collect 单主题容错：")
    rows, hist = run([
        {"name": "好", "page_id": "ok"},
        {"name": "坏", "page_id": "bad"},
    ])
    T("单主题异常不拖垮整轮", len(rows) == 2)
    good = [r for r in rows if r.get("ok")]
    bad = [r for r in rows if not r.get("ok")]
    T("好主题照常写快照", len(good) == 1 and good[0]["page_id"] == "ok"
      and "ok" in hist and len(hist["ok"]) == 1)
    T("坏主题只落一行失败", len(bad) == 1 and bad[0]["page_id"] == "bad")
    T("失败原因能看出是异常", "抓取异常" in (bad[0].get("warn") or "")
      and "TimeoutError" in (bad[0].get("warn") or ""))
    T("坏主题不写历史", "bad" not in hist)
    T("失败行字段齐全", all(k in bad[0] for k in
                       ("name", "page_id", "cat", "cats", "ok", "warn", "views",
                        "discusses", "d1", "du1", "d12", "du12", "span", "span12",
                        "duspan12", "base_ts", "text")))

    rows, hist = run([
        {"name": "坏一", "page_id": "bad"},
        {"name": "坏二", "page_id": "bad"},
    ])
    T("全失败也不抛异常", len(rows) == 2 and all(not r.get("ok") for r in rows))
    T("全失败时历史不变", hist == {})

    print()
    if FAIL:
        print("note平台采集容错自检失败 %d 项：%s" % (len(FAIL), ", ".join(FAIL)))
        return 1
    print("note平台采集容错自检通过（%d 项）" % len(PASS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
