#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""merge_history 的并集与孤儿键过滤自检（离线，纯内存，不碰真实历史）。

挂在 monitor.yml 采集之前：合并脚本是每轮提交前的最后一道数据闸，
既不能丢快照，也不能把已删主题从远端灌回来。
"""
import importlib.util
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "merge_history", os.path.join(HERE, "merge_history.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

PASS = []
FAIL = []


def T(name, ok):
    print(("  OK  " if ok else "  FAIL") + "  " + name)
    (PASS if ok else FAIL).append(name)


def snap(ts, v):
    return [ts, v]


LIVE = {"A", "B"}

# 1. 远端快照按时间戳并入并排序；2. 不修改调用方传进来的 local
base = {"A": [snap(1, 10), snap(3, 30)]}
local = {"A": [snap(2, 20)]}
out, added, dropped = m.merge(base, local, LIVE)
T("远端快照按时间戳并入并排序", added == 2 and
  [s[0] for s in out["A"]] == [1, 2, 3])
T("不修改传入的 local（纯函数）", [s[0] for s in local["A"]] == [2])

# 3. 远端有、本地整个主题键缺失，且主题仍活着 → 整键补回
out, added, dropped = m.merge({"B": [snap(1, 1)]},
                              {"A": [snap(1, 1)]}, LIVE)
T("活主题整键缺失 → 补回", "B" in out and added == 1)

# 4. 已删主题的整键不许从远端灌回来（2026-11-10 残留 116 条的根因）
out, added, dropped = m.merge(
    {"A": [snap(1, 1)], "GONE": [snap(1, 9), snap(2, 9)]},
    {"A": [snap(1, 1)]}, LIVE)
T("已删主题的整键不回灌", "GONE" not in out and added == 0)

# 5. 本地自己残留的孤儿键也要清掉
out, added, dropped = m.merge(
    {"A": [snap(1, 1)]},
    {"A": [snap(1, 1)], "GONE": [snap(1, 9)]}, LIVE)
T("本地残留的孤儿键被清掉", "GONE" not in out and dropped == 1)

# 6. live=None（主题库读不到/为空）→ 不过滤，保护历史
out, added, dropped = m.merge(
    {"A": [snap(1, 1)], "GONE": [snap(1, 9)]},
    {"A": [snap(1, 1)]}, None)
T("主题库不可用时不过滤（保护历史）", "GONE" in out and dropped == 0)

# 7. 同时间戳不重复、不覆盖本地已有；真实主题库可读
out, added, dropped = m.merge(
    {"A": [snap(1, 10), snap(2, 20)]},
    {"A": [snap(1, 10)]}, LIVE)
T("同时间戳不重复、不覆盖本地已有",
  len(out["A"]) == 2 and out["A"][0][1] == 10 and added == 1)
live = m.live_ids()
T("topics.json 可读且非空", live is not None and len(live) > 0)
xlive = m.live_ids(os.path.join(m.ROOT, "xhs_topics.json"), "page_id")
T("xhs_topics.json 可读且非空", xlive is not None and len(xlive) > 0)

# 8. 讨论数：同一轮按 page_id 并集，本地已有行优先
base = {"100": [{"page_id": "a", "discuss": 1},
                {"page_id": "b", "discuss": 2}]}
local = {"100": [{"page_id": "a", "discuss": 9}]}
out, added, dropped = m.merge_rounds(base, local)
T("讨论数同轮按 page_id 并集、本地优先",
  [r["page_id"] for r in out["100"]] == ["a", "b"]
  and out["100"][0]["discuss"] == 9 and added == 1 and dropped == 0)
T("讨论数不修改传入的 local", len(local["100"]) == 1)

# 9. 远端独有轮次整轮补回
out, added, dropped = m.merge_rounds(
    {"101": [{"page_id": "c", "discuss": 3}]},
    {"100": [{"page_id": "a", "discuss": 1}]})
T("讨论数新轮次补回", "101" in out and "100" in out and added == 1)

T("讨论数默认保留 360 轮（15 天）", m.DISCUSS_KEEP == 360)

# 10. 只保留最近 keep 轮（与 note_topic_discuss.KEEP_ROUNDS 同语义）
base = {str(i): [{"page_id": "x", "discuss": i}] for i in range(1, 6)}
out, added, dropped = m.merge_rounds(base, {}, keep=3)
T("讨论数只保留最近 keep 轮",
  set(out) == {"3", "4", "5"} and added == 5 and dropped == 2)

# 11. 单份文件的完整合并链路（假 ref + 临时目录，不碰真实数据）
with tempfile.TemporaryDirectory() as td:
    p = os.path.join(td, "t.json.gz")
    m.save_path(p, {"A": [snap(2, 20)]})
    orig_path, orig_ref, orig_live = m._path, m.load_ref, m.live_ids
    try:
        m._path = lambda f: os.path.join(td, f)
        m.load_ref = lambda ref, fname: {"A": [snap(1, 10), snap(2, 20)]}
        m.live_ids = lambda *a, **k: {"A"}
        spec = {"name": "t", "file": "t.json.gz", "topics": "topics.json",
                "id_field": "ch_id", "kind": "snapshots"}
        added, dropped, changed = m.apply_spec(spec, "fake-ref")
        out = m.load_path(p)
        T("apply_spec 端到端并集并写回",
          added == 1 and dropped == 0 and changed
          and [s[0] for s in out["A"]] == [1, 2])
    finally:
        m._path, m.load_ref, m.live_ids = orig_path, orig_ref, orig_live

# 12. 本地文件缺失 / 损坏 / gzip 确定性
with tempfile.TemporaryDirectory() as td:
    p = os.path.join(td, "x.json.gz")
    data = {"A": [snap(1, 1)]}
    m.save_path(p, data)
    b1 = open(p, "rb").read()
    m.save_path(p, data)
    b2 = open(p, "rb").read()
    T("gzip 写入确定性（mtime=0）", b1 == b2)
    T("save_path 可读回", m.load_path(p) == data)
    T("缺失文件返回空", m.load_path(os.path.join(td, "none.gz")) == {})
    bad = os.path.join(td, "bad.json.gz")
    with open(bad, "wb") as f:
        f.write(b"not gzip")
    try:
        m.load_path(bad)
        ok = False
    except SystemExit:
        ok = True
    T("损坏的本地文件中止（保护历史）", ok)

print()
if FAIL:
    print("merge_history 自检失败 %d 项：%s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("merge_history 自检通过（%d 项）" % len(PASS))
