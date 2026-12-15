#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""决定「展示讨论数还是笔记数」。

用户规则（2026-11-06 定，2026-11-09 修订）：
  · 讨论数**覆盖时长足够**且数据完整 → 显示讨论数
  · 覆盖不足 / 取不到 → 退回显示笔记数
  · **H5 端数据一律不参与统计**（万精度、≥1 亿还会封顶成「999万+」）
  · **24 小时增量的基准 = 与「最新轮 − 24h」时间上最接近的那一轮**
    （2026-11-09 用户定。旧规则「不晚于 latest−23h 的最后一条」在覆盖略欠
    23h 时直接退回笔记数——董思成 21.9h 覆盖就被误显示成笔记数 24 万。）
  · **下限仍按 23 小时**（2026-11-09 用户定），仅爬坡期宽限：11-10（含）之前
    放宽到 20h——首日讨论数只覆盖到 21.9h，今天也要正常显示讨论数；
    之后恢复 23h 标准闸。上限 48h 不变（断流两天就不配叫 24 小时增量）。

数据源只认 `xhs_topic_discuss.json.gz` 里 `source` 标明 App 网关、`precision == 1`
且未封顶的记录；H5 那批（precision 10000 / capped）全部跳过。
"""
import datetime
import gzip
import json
import os
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
DISCUSS_GZ = os.path.join(HERE, "xhs_topic_discuss.json.gz")
DISCUSS_JSON = os.path.join(HERE, "xhs_topic_discuss.json")   # 旧明文，兼容读取
STATUS = os.path.join(HERE, "xhs_discuss_status.json")

MIN_HOURS = 23.0
MAX_HOURS = 48.0
TARGET_H = 24.0
# 爬坡期宽限：讨论数采集 11-08 凌晨才全量跑起来，首日覆盖只有 ~21.9h。
# 11-10（含）之前下限放宽到 20h，之后恢复 23h 标准闸（用户 2026-11-09 定）。
RAMP_FLOOR = 20.0
RAMP_UNTIL = datetime.date(2026, 11, 10)
CST = datetime.timezone(datetime.timedelta(hours=8))


def coverage_floor(latest_ts):
    """当前生效的跨度下限：爬坡期内 20h，之后 23h。按最新轮的北京时间判断。"""
    d = datetime.datetime.fromtimestamp(latest_ts, CST).date()
    return RAMP_FLOOR if d <= RAMP_UNTIL else MIN_HOURS


def _is_app(r):
    """这条记录是否来自 App 网关（精确到个位）。"""
    src = str(r.get("source") or "")
    return ("App 网关" in src) and r.get("precision") == 1 and not r.get("capped") \
        and isinstance(r.get("discuss"), int)


def _load_rounds_file(p):
    """读一份轮次数据（gz 或旧明文）。调用方负责捕获 OSError/ValueError/EOFError。"""
    if p.endswith(".gz"):
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return json.load(f) or {}
    with open(p, encoding="utf-8") as f:
        return json.load(f) or {}


_rounds_cache = {"mtime": None, "data": None}
_rounds_lock = threading.Lock()


def load_rounds():
    """{轮次ts: [记录]}（xhs_topic_discuss.json.gz / 旧明文），mtime 缓存。

    同一份轮次数据 overview 一次请求原来要解析三遍（app_series ×2 +
    discuss_app_map 各自 gzip+JSON 一遍，明文 1.7MB）；写它的采集器是
    独立进程，本进程内 mtime 不变即数据不变，缓存是安全的。
    """
    m = 0.0
    for p in (DISCUSS_GZ, DISCUSS_JSON):
        try:
            m = max(m, os.path.getmtime(p))
        except OSError:
            pass
    with _rounds_lock:
        if _rounds_cache["data"] is None or _rounds_cache["mtime"] != m:
            data = {}
            for p in (DISCUSS_GZ, DISCUSS_JSON):
                if not os.path.isfile(p):
                    continue
                try:
                    data = _load_rounds_file(p)
                    break
                except (OSError, ValueError, EOFError):
                    data = {}
            _rounds_cache.update(mtime=m, data=data if isinstance(data, dict) else {})
        return _rounds_cache["data"]


def app_series(path=None):
    """{page_id: [(ts, discuss), ...]}，只含 App 网关的轮次，按时间升序。

    path=None（全部调用方都是）走 load_rounds() 的 mtime 缓存；
    显式传 path 仅供对照/测试，直接读那份文件。
    """
    if path:
        try:
            hist = _load_rounds_file(path) if os.path.isfile(path) else {}
        except (OSError, ValueError, EOFError):
            hist = {}
    else:
        hist = load_rounds()
    if not hist:
        return {}
    out = {}
    for ts, rows in hist.items():
        try:
            t = int(ts)
        except (TypeError, ValueError):
            continue
        for r in rows or []:
            if not _is_app(r):
                continue
            pid = str(r.get("page_id") or "")
            if pid:
                out.setdefault(pid, []).append((t, r["discuss"]))
    for v in out.values():
        v.sort()
    return out


def base_near_24h(s, latest_ts):
    """基准 = 距「最新 − 24h」最近的那一轮；一样近取更早的（跨度略大，增量不吃亏）。"""
    target = latest_ts - TARGET_H * 3600
    return min(s, key=lambda p: (abs(p[0] - target), p[0]))


def pick(pid, note_value, note_delta, series=None, hours=24.0, end_ts=None, tol_h=None):
    """决定这一行显示哪个指标。

    参数 note_value / note_delta 是笔记数及其增量（调用方从 history 里算好的）。
    返回 dict：metric("讨论"/"笔记") / value / delta / span_h / reason

    2026-11-29（用户发现周图里的讨论增量还是 24 小时的数）：讨论增量跟着
    图表窗口走。默认 hours=24、不锚终点仍是老口径（基准 = 距「最新轮 − 24h」
    最近的那轮，23h 下限 / 48h 上限闸）；其它窗口按图表同一对齐口径取
    「终点轮 − 基准轮」：终点 = 距 end_ts 最近的轮次（不给 end_ts 就最新轮）、
    基准 = 距「终点 − hours」最近的轮次，容差（默认窗口长度 25%，0.5–3h，
    与 topic_math.aligned_window_pair 一致）内对不齐就退回笔记数——
    笔记增量本身按窗口算，不拿短跨度的讨论增量冒充整周。
    """
    s = (series if series is not None else app_series()).get(str(pid or "")) or []
    if len(s) < 2:
        return {"metric": "笔记", "value": note_value, "delta": note_delta,
                "span_h": None, "reason": "讨论数轮次不足"}
    latest_ts, latest_v = s[-1]
    hours = float(hours or 24.0)
    if abs(hours - 24.0) < 1e-6 and not end_ts:
        base = base_near_24h(s, latest_ts)
        span_h = (latest_ts - base[0]) / 3600.0
        floor = coverage_floor(latest_ts)
        if span_h < floor:
            return {"metric": "笔记", "value": note_value, "delta": note_delta,
                    "span_h": None, "reason": "讨论数覆盖不足 %.0f 小时" % floor}
        if span_h > MAX_HOURS:
            return {"metric": "笔记", "value": note_value, "delta": note_delta,
                    "span_h": span_h, "reason": "讨论数跨度 %.0f 小时过长" % span_h}
        return {"metric": "讨论", "value": latest_v, "delta": latest_v - base[1],
                "span_h": span_h, "reason": ""}

    tol = (float(tol_h) if tol_h else max(0.5, min(3.0, hours * 0.25))) * 3600
    end = min(s, key=lambda p: abs(p[0] - end_ts)) if end_ts else s[-1]
    if end_ts and abs(end[0] - end_ts) > tol:
        return {"metric": "笔记", "value": note_value, "delta": note_delta,
                "span_h": None, "reason": "讨论轮次对不上窗口终点"}
    target = end[0] - hours * 3600
    base = min(s, key=lambda p: abs(p[0] - target))
    span_h = (end[0] - base[0]) / 3600.0
    if base[0] >= end[0] or abs(base[0] - target) > tol:
        return {"metric": "笔记", "value": note_value, "delta": note_delta,
                "span_h": span_h, "reason": "讨论数覆盖不足 %.1f 小时" % span_h}
    return {"metric": "讨论", "value": latest_v, "delta": end[1] - base[1],
            "span_h": span_h, "reason": ""}


def discuss_row(pid, series=None):
    """讨论数这一行（2026-11-07 用户定：**报表照实显示，不做轮次/下限闸**——
    那道闸只在导出图里用，见 pick()；基准选法 2026-11-09 起与 pick() 一致，
    取最接近 24h 的那一轮。旧的「没有 24h 前的轮次就退较上一轮」会算出
    「+3719/0.9h」这种误导性数字，已删）：
      · value = 最新 App 轮的讨论数（有一轮就显示）；
      · delta = 与最接近 24h 那一轮的差，并标真实跨度；一轮都没有才给 reason。
    """
    s = (series if series is not None else app_series()).get(str(pid or "")) or []
    if not s:
        return {"value": None, "delta": None, "span_h": None,
                "latest_ts": None, "reason": "暂无讨论轮次"}
    latest_ts, latest_v = s[-1]
    if len(s) < 2:
        return {"value": latest_v, "delta": None, "span_h": None,
                "latest_ts": latest_ts, "reason": "只有一轮，算不出增量"}
    b_ts, b_v = base_near_24h(s, latest_ts)
    return {"value": latest_v, "delta": latest_v - b_v,
            "span_h": (latest_ts - b_ts) / 3600.0, "latest_ts": latest_ts,
            "reason": ""}


def discuss_window(pid, hours, series=None):
    """讨论数按指定窗口取增量（1h / 12h 用）。

    和 24h 的 discuss_row 同一个基准思路：取「最新轮 − hours」时间上最接近的一轮，
    再把真实跨度带回去；跨度偏离窗口太多就返回 None，不拿几小时的数据冒充 12h。
    """
    s = (series if series is not None else app_series()).get(str(pid or "")) or []
    if len(s) < 2:
        return {"delta": None, "span_h": None, "reason": "讨论数轮次不足"}
    latest_ts, latest_v = s[-1]
    target = latest_ts - hours * 3600
    base = min(s, key=lambda p: (abs(p[0] - target), p[0]))
    span_h = (latest_ts - base[0]) / 3600.0
    if hours <= 1.5:
        lo, hi = 0.75, 1.5
    elif hours <= 13:
        lo, hi = 9.0, 15.0
    else:
        lo, hi = MIN_HOURS, MAX_HOURS
    if span_h < lo:
        return {"delta": None, "span_h": span_h,
                "reason": "讨论数覆盖不足 %.1f 小时" % span_h}
    if span_h > hi:
        return {"delta": None, "span_h": span_h,
                "reason": "讨论数跨度 %.1f 小时过长" % span_h}
    return {"delta": latest_v - base[1], "span_h": span_h, "reason": ""}


def read_status():
    """读采集器写的「本轮讨论数数据源是否可用」。缺文件当作「未知」，不误报。"""
    try:
        with open(STATUS, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}
