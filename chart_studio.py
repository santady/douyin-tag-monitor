#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可视化图片生成：多主题对比 + 单主题分时。

用户 2026-11-13 的需求：
  · 两种模式独立选择：
      1) compare  —— 多选主题，按分类分组，对比各主题在指定维度上的差异；
      2) timeline —— 指定主题 + 日期，按小时/自定义小时粒度看当天各时段增量；
  · 主题、日期、粒度、维度、颜色、标签、标题、尺寸、格式、保存路径都可配置；
  · 未配置的项全部有合理默认值；
  · 图必须有完整标题、图例/平台标识、行列刻度、主题/日期标识；
  · 保存到本地后返回保存状态与文件路径。

实现刻意留在 Pillow + 现有数据口径上：不引入浏览器/Matplotlib 依赖，服务端出图
可以复用 chart_fonts 的中文字体，CLI 和网页接口共用同一份渲染代码。

CLI 用法：
    python chart_studio.py --mode compare --topics 杨超越 白鹿 赵露思 \
        --metric d1 --title "女明星 24 小时增长对比" --out charts/compare.png
    python chart_studio.py --mode timeline --topic 今天是太阳雨 \
        --date 2026-11-13 --step 2 --out charts/timeline.png

API / CLI 共用 generate(payload)；payload 字段见 normalize_options()。
"""
from __future__ import annotations

import argparse
import base64
import datetime as _dt
import json
import math
import os
import re
import sys
import threading
import time
from typing import Any

from chart_fonts import pick_font_factory, draw_num, num_advance
from chart_fonts import spaced as _draw_spaced   # 与榜单图家族共用一份字距绘制
from topic_math import CST

import common

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = os.path.join(HERE, "charts")

# ---------------- 设计令牌 ----------------
INK = (18, 20, 24)
MID = (110, 116, 126)
MUTED = (145, 151, 161)
FAINT = (218, 222, 230)
HAIR = (236, 239, 244)
BG = (255, 255, 255)
DY = "#2F6FEB"
XHS = "#D64B86"
QOQ_UP = (247, 63, 67)       # 与 combine_charts / 分类榜同一组涨跌色
QOQ_DOWN = (4, 195, 81)

# ---------------- 口径 ----------------
METRICS: dict[str, dict[str, Any]] = {
    "d1": {
        "label": "24 小时增量",
        "short": "24h 增量",
        "signed": False,
        "kind": "count",
    },
    "d12": {
        "label": "12 小时增量",
        "short": "12h 增量",
        "signed": False,
        "kind": "count",
    },
    "h1": {
        "label": "1 小时增量",
        "short": "1h 增量",
        "signed": False,
        "kind": "count",
    },
    "value": {
        "label": "总播放 / 浏览量",
        "short": "总量",
        "signed": False,
        "kind": "count",
    },
    "users": {
        "label": "参与 / 讨论人数",
        "short": "参与人数",
        "signed": False,
        "kind": "count",
    },
    "qoq": {
        "label": "24 小时环比",
        "short": "24h 环比",
        "signed": True,
        "kind": "percent",
    },
}
DEFAULT_METRIC = "d1"
DEFAULT_MODES = ("compare", "timeline", "curve")
DEFAULT_FORMATS = ("png",)
# 曲线模式的叠加上限：8 个主题 × 双平台 = 最多 16 条线，再多图例和配色都会糊掉
CURVE_TOPIC_LIMIT = 8
# 曲线模式的主题配色（第 9 个主题会循环回第一颗色）。黑灰由设计令牌管，这里只管线色。
CURVE_COLORS = ("#2F6FEB", "#D64B86", "#0E9F6E", "#D97706",
                "#7C3AED", "#0891B2", "#DC2626", "#65A30D")
DEFAULT_STEPS = (1, 2, 3, 4, 6, 12, 24)
DEFAULT_TOPIC_LIMIT = 24


# 三个出图模块原来各有一份相同的 _load_json；实现收到 common.load_json。
_load_json = common.load_json


def _rows_dy() -> list[dict[str, Any]]:
    """复用 server.overview 的口径（d1/d12/h1/qoq 与页面完全同源）。

    server 在本模块被路由懒加载时已经加载；CLI 导入它也不会启动 HTTP 服务
    （server.main 只在 __main__ 里跑）。
    """
    try:
        import server  # noqa: PLC0415  （故意懒加载，避免和 server 的懒导入成环）
        data = server.overview(include_spark=False)
        return list((data or {}).get("topics") or [])
    except Exception:
        return []


def _rows_xhs() -> list[dict[str, Any]]:
    try:
        import note_server  # noqa: PLC0415
        data = note_server.overview(include_spark=False)
        return list((data or {}).get("topics") or [])
    except Exception:
        return []


def _name_key(name: Any) -> str:
    return str(name or "").strip()


def _row_cat(row: dict[str, Any]) -> tuple[str, list[str]]:
    cats = row.get("cats") or []
    cat = str(row.get("cat") or (cats[0] if cats else "未分类"))
    cats = [str(c) for c in cats if str(c).strip()] or [cat]
    return cat, cats


def _better_row(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """同名同平台可能有多条（dsp平台允许两个 ch_id 同名）；保留数值大的那条。"""
    if old is None:
        return new
    oval = old.get("value") if old.get("value") is not None else old.get("views")
    nval = new.get("value") if new.get("value") is not None else new.get("views")
    try:
        if nval is not None and (oval is None or nval > oval):
            return new
    except TypeError:
        pass
    return old


def catalog() -> list[dict[str, Any]]:
    """合并两个平台的主题，返回给前端选择器用的轻量目录。"""
    by_name: dict[str, dict[str, Any]] = {}
    for platform, rows in (("dy", _rows_dy()), ("xhs", _rows_xhs())):
        for row in rows:
            name = _name_key(row.get("name"))
            if not name:
                continue
            item = by_name.setdefault(name, {
                "name": name,
                "cats": [],
                "cat": "",
                "platforms": [],
                "dy": None,
                "xhs": None,
                "latest_ts": 0,
            })
            cat, cats = _row_cat(row)
            if not item["cat"]:
                item["cat"] = cat
            for c in cats:
                if c not in item["cats"]:
                    item["cats"].append(c)
            item[platform] = _better_row(item.get(platform), row)
            if platform not in item["platforms"]:
                item["platforms"].append(platform)
            ts = row.get("ts")
            if isinstance(ts, (int, float)) and ts > item["latest_ts"]:
                item["latest_ts"] = int(ts)
    out = []
    for item in by_name.values():
        dy = item.get("dy") or {}
        xhs = item.get("xhs") or {}
        item["dy_value"] = dy.get("value")
        item["xhs_value"] = xhs.get("views")
        item["dy_users"] = dy.get("users")
        item["xhs_users"] = xhs.get("discuss_app") if xhs.get("discuss_app") is not None else xhs.get("discusses")
        item["latest_label"] = _stamp(item["latest_ts"]) if item["latest_ts"] else "—"
        # 前端排序用：先有数据的平台，再按最新时间
        item["sort_value"] = max(
            [v for v in (item.get("dy_value"), item.get("xhs_value")) if isinstance(v, (int, float))] or [0]
        )
        out.append(item)
    out.sort(key=lambda x: (-(x.get("sort_value") or 0), x["name"]))
    return out


def _stamp(ts: int | float | None) -> str:
    if not ts:
        return "—"
    return _dt.datetime.fromtimestamp(float(ts), CST).strftime("%m-%d %H:%M")


def _metric(metric: str) -> dict[str, Any]:
    key = str(metric or DEFAULT_METRIC).strip()
    if key not in METRICS:
        raise ValueError("不支持的对比维度：%s" % metric)
    return METRICS[key]


def _row_value(row: dict[str, Any] | None, platform: str, metric: str) -> float | None:
    if not row:
        return None
    if metric == "value":
        v = row.get("value") if platform == "dy" else row.get("views")
    elif metric == "users":
        v = row.get("users") if platform == "dy" else (
            row.get("discuss_app") if row.get("discuss_app") is not None else row.get("discusses")
        )
    elif metric == "qoq":
        v = row.get("qoq")
    else:
        v = row.get(metric)
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


_dates_cache: dict[str, Any] = {"key": None, "dates": None}
_dates_lock = threading.Lock()


def _history_dates(days: int = 60) -> list[str]:
    """有快照的北京时间日期，新的在前。只用于日期选择器的候选。

    mtime 缓存：options() 每次页面加载都调一次，原来每次全量解压两个
    history.json.gz；文件没变就直接复用上次的日期集合。
    """
    key = []
    for mod_name in ("monitor", "note_monitor"):
        try:
            mod = __import__(mod_name)
            key.append((mod_name, os.path.getmtime(mod.HISTORY_GZ)))
        except Exception:
            key.append((mod_name, 0.0))
    key = tuple(key) + (days,)
    with _dates_lock:
        if _dates_cache["key"] == key and _dates_cache["dates"] is not None:
            return list(_dates_cache["dates"])

    dates: set[str] = set()
    floor = _dt.datetime.now(CST) - _dt.timedelta(days=days)
    for mod_name in ("monitor", "note_monitor"):
        try:
            data = __import__(mod_name).load_history() or {}
        except Exception:
            data = {}
        for snaps in (data or {}).values():
            for snap in snaps or []:
                try:
                    d = _dt.datetime.fromtimestamp(float(snap[0]), CST)
                except Exception:
                    continue
                if d >= floor:
                    dates.add(d.strftime("%Y-%m-%d"))
    out = sorted(dates, reverse=True)
    with _dates_lock:
        _dates_cache.update(key=key, dates=out)
    return out


def _fmt_hours(hours: float) -> str:
    """"6 小时" / "1.5 小时" / "53 小时"：整点不带小数点。"""
    n = int(round(hours)) if abs(hours - round(hours)) < 1e-6 else round(hours, 1)
    return "%s 小时" % n


def categories() -> list[dict[str, Any]]:
    """分类清单（与合成图同一分组口径）：一个主题可属多个分类，按主题数从多到少。"""
    counts: dict[str, int] = {}
    for t in catalog():
        for cat in (t.get("cats") or [t.get("cat") or "未分类"]):
            name = str(cat).strip() or "未分类"
            counts[name] = counts.get(name, 0) + 1
    return [{"name": name, "count": count}
            for name, count in sorted(counts.items(), key=lambda kv: -kv[1])]


def options() -> dict[str, Any]:
    topics = catalog()
    dates = _history_dates()
    # 分类图只补历史：今天等于「最新滚动 24 小时」，没有「次日 00:00」可比，
    # 所以清单里剔掉今天和未来，只留真正能锚定窗口的过去日期。
    _today = _dt.datetime.now(CST).strftime("%Y-%m-%d")
    category_dates = [d for d in dates if d < _today]
    if dates:
        # 周表参考图的最后一列是「次日留白」（11-14）。允许区间结束选到
        # 最新数据日的次日，chart_week.gather 会把未来那一列画成空列。
        try:
            latest = _dt.datetime.strptime(dates[0], "%Y-%m-%d").date()
            extra = (latest + _dt.timedelta(days=1)).strftime("%Y-%m-%d")
            if extra not in dates:
                dates = [extra] + dates
        except ValueError:
            pass
    counts = {"dy": 0, "xhs": 0, "both": 0}
    for t in topics:
        if "dy" in t["platforms"]:
            counts["dy"] += 1
        if "xhs" in t["platforms"]:
            counts["xhs"] += 1
        if len(t["platforms"]) >= 2:
            counts["both"] += 1
    return {
        "ok": True,
        "modes": [
            # 2026-11-29 用户定：「多主题对比」与「分类图」本质是同一个功能——一份主题清单。
            # 点分类 = 整类加入/移出，点单个主题 = 只加减它；都出双平台增量合成榜。
            {"id": "category", "label": "分类图", "desc": "一份主题清单：点分类整类选，点主题单个选，出双平台增量合成榜"},
            {"id": "timeline", "label": "单主题分时", "desc": "指定主题与起止日期，按天分列展示dsp平台周分时表"},
            {"id": "curve", "label": "多主题曲线", "desc": "所选主题在日期区间内的累计总量走势，多主题叠加、双平台同图"},
        ],
        "metrics": [
            {"id": k, "label": v["label"], "short": v["short"], "kind": v["kind"]}
            for k, v in METRICS.items()
        ],
        "steps": list(DEFAULT_STEPS),
        "formats": list(DEFAULT_FORMATS),
        "colors": {"dy": DY, "xhs": XHS},
        "labels": {"dy": "dsp平台", "xhs": "note平台"},
        "defaults": {
            "mode": "category",
            "metric": DEFAULT_METRIC,
            "step": 2,
            "format": "png",
            "width": 1600,
            "height": 0,
            "title": "",
            "date": dates[0] if dates else _dt.datetime.now(CST).strftime("%Y-%m-%d"),
            "start_date": (dates[min(6, len(dates) - 1)] if dates
                           else _dt.datetime.now(CST).strftime("%Y-%m-%d")),
            "end_date": dates[0] if dates else _dt.datetime.now(CST).strftime("%Y-%m-%d"),
            "topics": [],
        },
        "topics": topics,
        "categories": categories(),
        "category_dates": category_dates[:15],
        "dates": dates,
        "counts": counts,
        "title": "可视化出图",
    }


# ---------------- 数据组装 ----------------

def _compare_rows(names: list[str], metric: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    chosen = []
    by_name = {t["name"]: t for t in catalog()}
    spans: list[tuple[float, float]] = []
    span_key = {"d1": "span1", "d12": "span12", "h1": "span1h"}.get(metric)
    for name in names:
        t = by_name.get(name)
        if not t:
            continue
        dy = _row_value(t.get("dy"), "dy", metric)
        xhs = _row_value(t.get("xhs"), "xhs", metric)
        if dy is None and xhs is None:
            continue
        for row in (t.get("dy"), t.get("xhs")):
            if not row:
                continue
            ts, span = row.get("ts"), (row.get(span_key) if span_key else None)
            if ts and span:
                spans.append((float(ts) - float(span) * 3600, float(ts)))
        cat, cats = t["cat"], t["cats"]
        chosen.append({
            "name": name,
            "cat": cat,
            "cats": cats,
            "dy": dy,
            "xhs": xhs,
            "dy_row": t.get("dy") or {},
            "xhs_row": t.get("xhs") or {},
            "max": max([v for v in (dy, xhs) if v is not None] or [0]),
        })
    if not chosen:
        raise ValueError("所选主题在该维度上都没有数据：先等一轮采集，或换一个维度")
    cat_order: list[str] = []
    for row in chosen:
        if row["cat"] not in cat_order:
            cat_order.append(row["cat"])
    groups = []
    for cat in cat_order:
        items = [r for r in chosen if r["cat"] == cat]
        items.sort(key=lambda r: (-(r["dy"] if r["dy"] is not None else (r["xhs"] or 0)), r["name"]))
        groups.append({"cat": cat, "rows": items})
    latest = max((t.get("latest_ts") or 0 for t in [by_name.get(n) or {} for n in names]), default=0)
    if spans:
        date_label = "%s - %s" % (_stamp(min(b for b, _ in spans)), _stamp(max(e for _, e in spans)))
    else:
        date_label = _stamp(latest)
    return chosen, {
        "groups": groups,
        "count": len(chosen),
        "metric": metric,
        "metric_label": _metric(metric)["label"],
        "date_label": date_label,
        "selected": names,
    }


def _timeline_week_data(name: str, start_date: str, end_date: str, step_hours: int) -> dict[str, Any]:
    """按 `chart_week.gather` 的周表口径取数：列是日期、行是时段，只做dsp平台播放量增量。

    复用现有周表生成器的快照配对规则（整点档、跨度 1.5h 容差、未来日期留白），
    这样工作台出图和 `week_今天是太阳雨.png` 是同一份数据、同一套版式。
    """
    step_hours = max(1, min(24, int(step_hours or 1)))
    try:
        start = _dt.datetime.strptime(start_date, "%Y-%m-%d").date()
        end = _dt.datetime.strptime(end_date, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("日期区间格式应为 YYYY-MM-DD")
    if end < start:
        raise ValueError("结束日期不能早于开始日期")
    days = (end - start).days + 1
    if days > 14:
        raise ValueError("分时区间最多 14 天")
    try:
        import chart_week  # noqa: PLC0415
    except Exception as e:
        raise ValueError("周分时生成器不可用：%s" % e)
    try:
        grid, meta = chart_week.gather(name, days=days, step=step_hours, from_date=start)
    except SystemExit as e:
        raise ValueError(str(e))
    except Exception as e:
        raise ValueError("读取周分时数据失败：%s" % e)
    if not grid:
        raise ValueError("「%s」在 %s 到 %s 没有可用的dsp平台快照" % (name, start_date, end_date))
    dates = list(meta.get("days") or [])
    if not dates:
        raise ValueError("周分时没有可画的日期列")
    if meta.get("start") and meta.get("end"):
        date_range = "%s - %s" % (_stamp(meta["start"]), _stamp(meta["end"]))
    else:
        date_range = "%s - %s" % (start_date, end_date)
    return {
        "name": name,
        "dates": dates,
        "grid": grid,
        "meta": meta,
        "cur_day": meta.get("cur_day") or dates[-1],
        "step_hours": step_hours,
        "metric": "d1",
        "metric_label": "24小时播放量增量",
        "date_range": date_range,
    }


# ---------------- 曲线模式 ----------------

def _hex_rgb(h: str) -> tuple[int, int, int]:
    s = str(h or "").lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _nice_num(span: float, round_: bool = False) -> float:
    """坐标轴取整步长（「nice number」算法，与前端 niceNum 同源）。"""
    if span <= 0:
        return 1.0
    exp = math.floor(math.log10(span))
    f = span / (10 ** exp)
    if round_:
        nf = 1 if f < 1.5 else 2 if f < 3 else 5 if f < 7 else 10
    else:
        nf = 1 if f <= 1 else 2 if f <= 2 else 5 if f <= 5 else 10
    return nf * (10 ** exp)


def _y_ticks(lo: float, hi: float, n: int = 5) -> tuple[float, float, list[float]]:
    span = hi - lo
    if span <= 0:
        span = 1.0
        hi = lo + span
    step = _nice_num(span / max(1, n), round_=True)
    lo2 = math.floor(lo / step) * step
    hi2 = math.ceil(hi / step) * step
    out, x = [], lo2
    while x <= hi2 + step * 1e-9:
        out.append(x)
        x += step
    return lo2, hi2, out


def _dashed_line(d, pts: list[tuple[float, float]], fill, width: int,
                 dash: float = 12.0, gap: float = 8.0) -> None:
    """沿折线按弧长交替落笔的虚线（PIL 原生没有 dashed line）。"""
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        seg = math.hypot(x2 - x1, y2 - y1)
        if seg <= 0:
            continue
        ux, uy = (x2 - x1) / seg, (y2 - y1) / seg
        pos, on = 0.0, True
        while pos < seg:
            end = min(pos + (dash if on else gap), seg)
            if on:
                d.line([x1 + ux * pos, y1 + uy * pos, x1 + ux * end, y1 + uy * end],
                       fill=fill, width=width)
            pos = end
            on = not on


def _curve_data(names: list[str], start_date: str, end_date: str,
                dy_hist=None, xhs_hist=None, dy_topics=None, xhs_topics=None) -> dict[str, Any]:
    """所选主题在日期区间内的累计总量走势。

    曲线画的是**快照里的累计值**（播放量/浏览量本身），不是增量 —— 总量天然单调、
    天然可比，增量曲线的锯齿交给控制台的趋势图。每个 (主题 × 平台) 一条线；
    同主题的note平台线用同色虚线（沿用「昨天 = 虚线」的对照惯例）。
    hist/topics 可注入，供离线自检造假数据。
    """
    try:
        d0 = _dt.datetime.strptime(start_date, "%Y-%m-%d").date()
        d1 = _dt.datetime.strptime(end_date, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("日期格式应为 YYYY-MM-DD")
    t0 = int(_dt.datetime.combine(d0, _dt.time(), tzinfo=CST).timestamp())
    t1 = int(_dt.datetime.combine(d1 + _dt.timedelta(days=1), _dt.time(), tzinfo=CST).timestamp())

    if dy_hist is None or dy_topics is None:
        try:
            import monitor  # noqa: PLC0415
            if dy_hist is None:
                dy_hist = monitor.load_history() or {}
            if dy_topics is None:
                dy_topics = _load_json(monitor.TOPICS_FILE) or []
        except Exception:
            dy_hist = dy_hist or {}
            dy_topics = dy_topics or []
    if xhs_hist is None or xhs_topics is None:
        try:
            import note_monitor  # noqa: PLC0415
            if xhs_hist is None:
                xhs_hist = note_monitor.load_history() or {}
            if xhs_topics is None:
                xhs_topics = _load_json(note_monitor.TOPICS_FILE) or []
        except Exception:
            xhs_hist = xhs_hist or {}
            xhs_topics = xhs_topics or []

    series: list[dict[str, Any]] = []
    for i, name in enumerate(names):
        t_dy = next((t for t in (dy_topics or [])
                     if (t.get("name") or "").strip() == name and t.get("ch_id")), None)
        t_xhs = next((t for t in (xhs_topics or [])
                      if (t.get("name") or "").strip() == name and t.get("page_id")), None)
        if t_dy:
            pts = [[int(s[0]), s[1]] for s in sorted(dy_hist.get(str(t_dy["ch_id"])) or [],
                                                     key=lambda s: s[0])
                   if t0 <= int(s[0]) < t1 and len(s) > 1 and s[1] is not None]
            if len(pts) >= 2:
                series.append({"name": name, "pf": "dy", "ci": i % len(CURVE_COLORS), "pts": pts})
        if t_xhs:
            pts = [[int(s[0]), s[1]] for s in sorted(xhs_hist.get(str(t_xhs["page_id"])) or [],
                                                     key=lambda s: s[0])
                   if t0 <= int(s[0]) < t1 and len(s) > 1 and s[1] is not None]
            if len(pts) >= 2:
                series.append({"name": name, "pf": "xhs", "ci": i % len(CURVE_COLORS), "pts": pts})
    if not series:
        raise ValueError("所选主题在 %s 到 %s 没有足够的快照（每条线至少要区间内两个点）"
                         % (start_date, end_date))
    return {"series": series, "t0": t0, "t1": t1,
            "metric_label": "累计总量",
            "date_range": "%s - %s" % (start_date, end_date)}


def render_curve(data: dict[str, Any], opts: dict[str, Any]) -> Any:
    """总量走势曲线。设计语言与 compare/timeline 同族：spaced kicker、64px 粗标题、
    3px 主横线、HAIR 网格、页脚「数据来源」+ observatrice。
    配色按主题走（CURVE_COLORS），同主题的note平台线用同色虚线区分。"""
    from PIL import Image, ImageDraw

    F = pick_font_factory()
    W = int(opts["width"])
    scale = max(0.72, min(1.35, W / 1600.0))
    S = lambda v: int(round(v * scale))  # noqa: E731
    M = S(88)
    RIGHT = W - M
    series = data["series"]
    labels = opts["labels"]
    has_dy = any(s["pf"] == "dy" for s in series)
    has_xhs = any(s["pf"] == "xhs" for s in series)
    names = {s["name"] for s in series}

    kicker = ("DOUYIN × XIAOHONGSHU · TREND" if has_dy and has_xhs
              else ("DOUYIN · TREND" if has_dy else "XIAOHONGSHU · TREND"))
    title = opts.get("title") or ("多主题走势 · 累计总量" if len(names) > 1
                                  else "%s · 累计总量" % next(iter(names)))

    # 纵轴范围与刻度
    vals = [v for s in series for _, v in s["pts"]]
    lo, hi = min(vals), max(vals)
    if hi <= lo:
        hi = lo + max(1.0, abs(lo) * 0.01)
    pad = (hi - lo) * 0.05
    ylo, yhi, yticks = _y_ticks(lo - pad, hi + pad, 5)
    if lo >= 0:
        # 累计总量不为负：下边距把轴拉到负区没有意义，钳回 0
        ylo = max(0.0, ylo)
        yticks = [t for t in yticks if t >= -1e-9]
    t0, t1 = data["t0"], data["t1"]

    # 图例：横向铺排自动换行
    f_leg = F(S(19))
    entries = []
    for s in series:
        text = "%s · %s" % (s["name"], labels[s["pf"]])
        swatch_w = S(30) if s["pf"] == "dy" else 0
        entries.append((s, text, int(f_leg.getlength(text)) + swatch_w + S(18)))
    rows_list, row_w = [[]], 0
    for e in entries:
        if row_w + e[2] > RIGHT - M and rows_list[-1]:
            rows_list.append([])
            row_w = 0
        rows_list[-1].append(e)
        row_w += e[2]
    legend_h = len(rows_list) * S(30)

    rule_y = S(286)
    plot_top = rule_y + legend_h + S(26)
    foot_h = S(94)
    if opts.get("height"):
        H = int(opts["height"])
        plot_bottom = H - foot_h - S(58)
    else:
        plot_bottom = plot_top + S(430)
        H = plot_bottom + S(58) + foot_h
    H = max(520, H)

    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)

    # 头部（与 compare/timeline 同一版式）
    _draw_spaced(d, M, S(116), kicker, F(S(19)), MUTED, spacing=S(3))
    tf = _fit_text(d, title, F, RIGHT - M - S(280), S(64), max(24, S(30)), True)
    d.text((M, S(196)), title, font=tf, fill=INK, anchor="lm")
    d.text((RIGHT, S(116)), data["date_range"], font=F(S(21), True),
           fill=(52, 56, 64), anchor="rm")
    d.line([M, rule_y, RIGHT, rule_y], fill=INK, width=3)

    # 图例
    f_leg_b = F(S(19))
    ly = rule_y + S(22)
    for row in rows_list:
        x = M
        for s, text, w in row:
            # note平台图例只留名称，不再画一段虚线，避免标签前出现「-」。
            text_x = x
            if s["pf"] == "dy":
                color = _hex_rgb(CURVE_COLORS[s["ci"]])
                d.line([x, ly, x + S(22), ly], fill=color, width=max(2, S(4)))
                text_x = x + S(28)
            d.text((text_x, ly), text, font=f_leg_b, fill=MID, anchor="lm")
            x += w
        ly += S(30)

    plot_h = plot_bottom - plot_top
    f_ax = F(S(20))

    def ypix(v: float) -> float:
        return plot_bottom - (v - ylo) / (yhi - ylo) * plot_h

    def xpix(ts: float) -> float:
        return M + (ts - t0) / max(1, t1 - t0) * (RIGHT - M)

    # 网格 + Y 刻度
    for v in yticks:
        y = ypix(v)
        if plot_top - 1 <= y <= plot_bottom + 1:
            d.line([M, y, RIGHT, y], fill=HAIR, width=1)
            d.text((M - S(10), y), _fmt_count(v), font=f_ax, fill=MID, anchor="rm")
    d.line([M, plot_bottom, RIGHT, plot_bottom], fill=MID, width=1)

    # X 刻度：区间 ≤2 天按 4 小时标 HH:MM，否则按天标 MM-DD
    if t1 - t0 <= 2 * 86400:
        step = 4 * 3600
        xt = list(range(int((t0 // step) * step) + step, t1, step))
        fmt = "%H:%M"
    else:
        xt = [t0 + i * 86400 for i in range((t1 - t0) // 86400 + 1)]
        fmt = "%m-%d"
    for ts in xt:
        x = xpix(ts)
        if M - 1 <= x <= RIGHT + 1:
            d.line([x, plot_bottom, x, plot_bottom + S(6)], fill=MID, width=1)
            d.text((x, plot_bottom + S(22)),
                   _dt.datetime.fromtimestamp(ts, CST).strftime(fmt),
                   font=f_ax, fill=MID, anchor="mm")

    # 数据线
    for s in series:
        color = _hex_rgb(CURVE_COLORS[s["ci"]])
        pts = [(xpix(t), ypix(v)) for t, v in s["pts"]]
        if s["pf"] == "dy":
            d.line(pts, fill=color, width=max(2, S(3)), joint="curve")
        else:
            _dashed_line(d, pts, color, width=max(2, S(3)), dash=S(12), gap=S(8))

    # 页脚
    fy = H - foot_h
    src = ("数据来源：dsp平台主题页 / note平台主题" if has_dy and has_xhs else
           ("数据来源：dsp平台主题页" if has_dy else "数据来源：note平台主题"))
    d.line([M, fy, RIGHT, fy], fill=INK, width=2)
    d.text((M, fy + S(34)), src, font=F(S(20)), fill=MUTED, anchor="lm")
    _draw_spaced(d, RIGHT, fy + S(34), "observatrice", F(S(19)),
                 (182, 186, 194), spacing=S(3), right=True)
    return img


# ---------------- 格式化 ----------------

def _fmt_count(value: float | None, signed: bool = False) -> str:
    if value is None:
        return "—"
    v = float(value)
    sign = ""
    if signed:
        sign = "+" if v > 0 else ("-" if v < 0 else "")
        v = abs(v)
    if abs(v) >= 1e8:
        text = ("%.2f" % (v / 1e8)).rstrip("0").rstrip(".") + "亿"
    elif abs(v) >= 1e4:
        text = ("%.1f" % (v / 1e4)).rstrip("0").rstrip(".") + "万"
    else:
        text = "{:,.0f}".format(v)
    return sign + text


def _fmt_value(value: float | None, metric: str, signed: bool | None = None) -> str:
    if value is None:
        return "—"
    m = _metric(metric)
    if m["kind"] == "percent":
        v = float(value)
        return ("+" if v > 0 else "") + ("%.1f" % v).rstrip("0").rstrip(".") + "%"
    return _fmt_count(value, signed=bool(signed if signed is not None else m["signed"]))


def _fit_text(d, text: str, font_fn, max_width: int, start: int, floor: int, bold: bool = True) -> Any:
    size = start
    while size > floor:
        f = font_fn(size, bold)
        if d.textlength(text, font=f) <= max_width:
            return f
        size -= 2
    return font_fn(floor, bold)


def _fit_hex(value: Any, fallback: str) -> str:
    s = str(value or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
        return s.upper()
    if re.fullmatch(r"#[0-9a-fA-F]{3}", s):
        return "#" + "".join(c * 2 for c in s[1:]).upper()
    return fallback


def _resolve_output(path_value: str | None, mode: str, fmt: str) -> str:
    ext = "jpg" if fmt in ("jpg", "jpeg") else fmt
    name = "chart_custom_%s_%s.%s" % (mode, _dt.datetime.now(CST).strftime("%Y%m%d_%H%M%S"), ext)
    raw = str(path_value or "").strip()
    if not raw:
        return os.path.join(DEFAULT_OUT, name)
    raw = os.path.expanduser(raw)
    if not os.path.isabs(raw):
        raw = os.path.join(HERE, raw)
    # 目录（已存在或路径末尾带分隔符）与文件路径都接受
    if os.path.isdir(raw) or raw.endswith(("/", "\\")):
        return os.path.join(raw, name)
    root, existing_ext = os.path.splitext(raw)
    if not existing_ext:
        return raw + "." + ext
    if existing_ext.lower() != "." + ext:
        # 允许用户指定 png 路径但选择 jpg：以用户填的路径为准，format 仍按扩展名保存
        return raw
    return raw


def _save_image(img, path: str, fmt: str) -> tuple[str, bytes]:
    fmt_norm = "JPEG" if fmt.lower() in ("jpg", "jpeg") else fmt.upper()
    ext = ".jpg" if fmt_norm == "JPEG" else "." + fmt.lower()
    root, old_ext = os.path.splitext(path)
    if old_ext.lower() != ext:
        path = root + ext
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    kwargs = {"quality": 92} if fmt_norm in ("JPEG", "WEBP") else {}
    img.save(path, format=fmt_norm, **kwargs)
    with open(path, "rb") as f:
        data = f.read()
    return os.path.abspath(path), data


# ---------------- 渲染 ----------------


def _strip_plus(text: str) -> str:
    return text[1:] if isinstance(text, str) and text.startswith("+") else text


def _qoq_compact(value: Any) -> str:
    """参考图的环比写法：整数百分比，正数带 +，负数带 -。"""
    if value is None:
        return ""
    q = int(round(float(value)))
    return ("+" if q >= 0 else "-") + str(abs(q)) + "%"


def _fmt_wan_metric(value: Any) -> str:
    """24h/12h/1h 增量用万位整数，和分类合成图一致；不用「亿」。"""
    if value is None:
        return "—"
    wan = float(value) / 10000.0
    if abs(wan) < 10:
        body = "%.1f" % abs(wan)
    else:
        body = "{:,}".format(int(round(abs(wan))))
    if float(value) < 0:
        return "-" + body + "万"
    return body + "万"


def _xhs_total_field(row: dict[str, Any] | None) -> float | None:
    if not row:
        return None
    v = row.get("discuss_app")
    return v if v is not None else row.get("discusses")


def _xhs_tail(rows: list[dict[str, Any]]) -> str:
    """参考图里的「笔记 / 讨论」二选一：多数行有讨论口径就写讨论。"""
    total = 0
    disc = 0
    for r in rows:
        row = r.get("xhs_row") or {}
        if not row:
            continue
        total += 1
        if row.get("discuss_app") is not None:
            disc += 1
    return "讨论" if disc * 2 > max(total, 1) else "笔记"


def _total_cell(row: dict[str, Any] | None, pf: str) -> str:
    """与分类合成图一致的「总量 / 参与」双段单元格。"""
    if not row:
        return "—"
    if pf == "dy":
        vol, users = row.get("value"), row.get("users")
    else:
        vol, users = row.get("views"), _xhs_total_field(row)
    vol_text = _fmt_value(vol, "value")
    user_text = _fmt_value(users, "users") if users is not None else "—"
    return vol_text + " / " + user_text


def _metric_cell(row: dict[str, Any] | None, pf: str, metric: str) -> tuple[str, str, str]:
    """返回 (主数字, 环比括号, 斜杠后的参与增量)。"""
    if not row:
        return "—", "", ""
    val = _row_value(row, pf, metric)
    if val is None:
        return "—", "", ""
    if metric in ("d1", "d12", "h1"):
        main = _fmt_wan_metric(val)
    elif metric == "qoq":
        main = _qoq_compact(val)
    else:
        main = _fmt_value(val, metric)
    pct = ""
    sub = ""
    if metric == "d1":
        q = row.get("qoq")
        if q is not None:
            pct = "(" + _qoq_compact(q) + ")"
        du1 = row.get("du1")
        if du1 is not None:
            sub = "/ " + _strip_plus(_fmt_count(du1, signed=True))
    return main, pct, sub


def _metric_header(metric: str, pf: str, tail: str) -> str:
    if metric == "qoq":
        return "24小时环比"
    if metric == "value":
        return "总播放量" if pf == "dy" else "总浏览量"
    if metric == "users":
        return "参与人数" if pf == "dy" else tail + "数"
    lead = {"d1": "24小时", "d12": "12小时", "h1": "1小时"}.get(metric, "所选维度")
    return lead + ("播放量/参与" if pf == "dy" else "浏览量/" + tail)


def _compare_default_title(metric: str) -> str:
    return {
        "d1": "24 小时增长",
        "d12": "12 小时增长",
        "h1": "1 小时增长",
        "value": "总量对比",
        "users": "参与人数对比",
        "qoq": "24 小时环比",
    }.get(metric, "多主题对比")


def render_compare(data: dict[str, Any], opts: dict[str, Any]) -> Any:
    """严格照 `combine_charts._render` / `combined_女明星.png` 的坐标渲染。

    参考图是 1483×2254：M=88、TOP=384、ROWH=86；平台组名居中在四列上方，
    列头居中，总量列居中，24h 单元格按「主数字｜环比｜/ 参与」整块居中。
    这里的画布先按参考图的原生坐标算宽，再整体缩放用户要求的宽度。
    """
    from PIL import Image, ImageDraw

    F = pick_font_factory()
    target_w = int(opts["width"])
    metric = data["metric"]
    rows = [r for g in data["groups"] for r in g["rows"]]
    xhs_tail = _xhs_tail(rows)
    title = opts.get("title") or _compare_default_title(metric)
    kicker = "DOUYIN × XIAOHONGSHU · GROWTH"
    if metric not in ("d1", "d12", "h1"):
        kicker = "DOUYIN × XIAOHONGSHU · COMPARISON"

    parts = []
    for group in data["groups"]:
        for r in group["rows"]:
            parts.append({
                "group": group["cat"],
                "name": r["name"],
                "dy_total": _total_cell(r.get("dy_row"), "dy"),
                "xhs_total": _total_cell(r.get("xhs_row"), "xhs"),
                "dy": _metric_cell(r.get("dy_row"), "dy", metric),
                "xhs": _metric_cell(r.get("xhs_row"), "xhs", metric),
                "dy_qoq": (r.get("dy_row") or {}).get("qoq"),
                "xhs_qoq": (r.get("xhs_row") or {}).get("qoq"),
            })

    # 参考图原生字号（未缩放）
    f_c1 = F(24)
    f_c2 = F(27, True)
    f_c3 = F(24)
    f_c4 = F(27, True)
    f_q = F(19, True)
    f_head = F(19)
    f_name = F(28)
    f_grp = F(27, True)
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))

    h1 = "总播放量/参与"
    h2 = _metric_header(metric, "dy", xhs_tail)
    h3 = "总浏览量/" + xhs_tail
    h4 = _metric_header(metric, "xhs", xhs_tail)

    w1 = max([num_advance(p["dy_total"], f_c1) for p in parts]
             + [probe.textlength(h1, font=f_head)])
    w3 = max([num_advance(p["xhs_total"], f_c3) for p in parts]
             + [probe.textlength(h3, font=f_head)])

    def side_width(side: str, header: str):
        mains = [p[side][0] for p in parts]
        pcts = [p[side][1] for p in parts]
        subs = [p[side][2] for p in parts]
        mm = max([num_advance(x, f_c2) for x in mains] + [0])
        mp = max([probe.textlength(x, font=f_q) for x in pcts] + [0])
        ms = max([num_advance(x, f_c2) for x in subs] + [0])
        dataw = mm + 8 + mp + 10 + ms
        return max(dataw, probe.textlength(header, font=f_head)), mm, mp, ms, dataw

    w2, w2m, w2p, w2s, d2w = side_width("dy", h2)
    w4, w4m, w4p, w4s, d4w = side_width("xhs", h4)
    name_w = max([probe.textlength(p["name"], font=f_name) for p in parts] + [0]) + 8

    M, PAD, GAP, NAME_GAP = 88, 14, 40, 44
    c1l = M + name_w + NAME_GAP
    c1r = c1l + w1
    c2l = c1r + GAP
    c2r = c2l + w2
    c3l = c2r + GAP
    c3r = c3l + w3
    c4l = c3r + GAP
    c4r = c4l + w4
    base_w = int(c4r + PAD + M)
    scale = target_w / max(1, base_w)
    m = M * scale
    right = target_w - m

    def S(v: float) -> float:
        return v * scale

    def font(size: int, bold: bool = False):
        return F(max(7, int(round(size * scale))), bold)

    n_groups = len(data["groups"])
    multi_group = n_groups > 1
    group_h = 44 if multi_group else 0
    top = S(384)
    natural_h = top + len(parts) * S(86) + (n_groups if multi_group else 0) * S(group_h) + S(150)
    if opts["height"]:
        H = int(opts["height"])
    else:
        H = int(natural_h)
    H = max(520, min(3600, H))

    if opts["height"] and parts:
        avail = H - top - S(150) - (n_groups if multi_group else 0) * S(group_h)
        row_h = max(18, min(S(86), avail / len(parts)))
    else:
        row_h = S(86)

    img = Image.new("RGB", (target_w, H), BG)
    d = ImageDraw.Draw(img)

    # 顶部：kicker + 实际数据跨度 + 大标题 + 粗横线
    _draw_spaced(d, m, S(128), kicker, font(19), MUTED, spacing=S(3))
    date_label = str(data.get("date_label") or "")
    date_size = 24
    date_f = font(date_size, True)
    avail_date = right - (m + probe.textlength(kicker, font=font(19)) + 26)
    while date_size > 7 and d.textlength(date_label, font=date_f) > avail_date:
        date_size -= 1
        date_f = font(date_size, True)
    d.text((right, S(128)), date_label, font=date_f, fill=(52, 52, 60), anchor="rm")
    d.text((m, S(232)), title, font=font(64, True), fill=INK, anchor="lm")
    d.line([m, S(312), right, S(312)], fill=INK, width=max(1, int(round(3 * scale))))

    # 平台组标签：参考图没有色块，居中在两列上方
    d.text(((S(c1l) + S(c2r)) / 2, S(292)), opts["labels"]["dy"],
           font=font(27, True), fill=(52, 52, 60), anchor="mm")
    d.text(((S(c3l) + S(c4r)) / 2, S(292)), opts["labels"]["xhs"],
           font=font(27, True), fill=(52, 52, 60), anchor="mm")

    # 列头：居中在各自列，参考图灰色总量、黑色主指标
    for cx, txt, fnt, fill in (
        ((S(c1l) + S(c1r)) / 2, h1, font(19), MUTED),
        ((S(c2l) + S(c2r)) / 2, h2, font(19, True), INK),
        ((S(c3l) + S(c3r)) / 2, h3, font(19), MUTED),
        ((S(c4l) + S(c4r)) / 2, h4, font(19, True), INK),
    ):
        d.text((cx, S(362)), txt, font=fnt, fill=fill, anchor="mm")

    def draw_metric(p, side: str, left: float, width: float, max_main: float,
                    max_pct: float, data_w: float, y: float, q: Any):
        main, pct, sub = p[side]
        x0 = left + (width - data_w) / 2
        draw_num(d, (x0, y), main, font(27, True),
                 FAINT if main == "—" else INK, anchor="lm")
        x1 = x0 + S(max_main) + S(8)
        if pct:
            d.text((x1, y + S(2)), pct, font=font(19, True),
                   fill=QOQ_UP if (q or 0) >= 0 else QOQ_DOWN, anchor="lm")
            x1 += S(max_pct) + S(10)
        if sub:
            draw_num(d, (x1, y), sub, font(27, True), INK, anchor="lm")

    f_cat = font(18, True)
    y = top
    for gi, group in enumerate(data["groups"]):
        if multi_group:
            d.text((m, y + S(20)), group["cat"], font=f_cat, fill=MID, anchor="lm")
            y += S(group_h)
        for ri, row in enumerate(group["rows"]):
            cy = y + row_h / 2
            p = next(x for x in parts if x["group"] == group["cat"] and x["name"] == row["name"])
            d.text((m, cy), p["name"], font=font(28), fill=INK, anchor="lm")
            draw_num(d, ((S(c1l) + S(c1r)) / 2, cy), p["dy_total"], font(24),
                     FAINT if p["dy_total"] == "—" else MID, anchor="mm")
            draw_num(d, ((S(c3l) + S(c3r)) / 2, cy), p["xhs_total"], font(24),
                     FAINT if p["xhs_total"] == "—" else MID, anchor="mm")
            draw_metric(p, "dy", S(c2l), S(w2), w2m, w2p, d2w, cy, p["dy_qoq"])
            draw_metric(p, "xhs", S(c4l), S(w4), w4m, w4p, d4w, cy, p["xhs_qoq"])
            if ri < len(group["rows"]) - 1:
                d.line([m, y + row_h - 1, right, y + row_h - 1], fill=HAIR, width=1)
            y += row_h
        if gi < n_groups - 1:
            d.line([m, y - 1, right, y - 1], fill=HAIR, width=1)

    fy = H - S(94)
    d.line([m, fy, right, fy], fill=INK, width=max(1, int(round(2 * scale))))
    src = "数据来源：dsp平台主题页 / note平台主题"
    d.text((m, H - S(60)), src, font=font(20), fill=MUTED, anchor="lm")
    sort_note = "· 按douyin24小时播放量排序" if metric == "d1" else ""
    if sort_note:
        d.text((m + d.textlength(src, font=font(20)) + S(18), H - S(60)),
               sort_note, font=font(20), fill=MUTED, anchor="lm")
    _draw_spaced(d, right, H - S(60), "observatrice", font(19),
                 (182, 182, 192), spacing=S(3), right=True)
    return img


def render_timeline(data: dict[str, Any], opts: dict[str, Any]) -> Any:
    """严格照 `chart_week.render` / `week_今天是太阳雨.png` 的周分时表。

    列是日期（MM-DD），行是时段（00-02、02-04 …），只写dsp平台播放量增量；
    数值按参考图右对齐、单位统一「万」、底部合计与页脚位置一致。
    """
    from PIL import Image, ImageDraw

    F = pick_font_factory()
    W = int(opts["width"])
    dates = list(data["dates"])
    grid = data["grid"]
    cur_day = data.get("cur_day") or dates[-1]
    step = int(data.get("step_hours") or 2)
    slots = list(range(0, 24, step))
    n = len(slots)
    scale = W / 1300.0
    M = 60 * scale
    RIGHT = W - M
    LBL = 86 * scale
    GAPC = 14 * scale
    colw = (RIGHT - (M + LBL + GAPC)) / len(dates) if dates else 1
    ROWH = 60 * scale
    LINE_Y = 288 * scale
    HEAD_BAND = 54 * scale
    RULE_Y = LINE_Y + HEAD_BAND
    HEAD_Y = (LINE_Y + RULE_Y) / 2
    # 与 chart_week 一致：上下留白各 15.5/12.5，合计线位置不变。
    TOP = RULE_Y + 15.5 * scale
    BODY_PAD = 12.5 * scale
    TOT_OFF = 30 * scale
    FOOT_OFF = 30 * scale
    FOOT_TXT = 32 * scale
    BOTTOM = 44 * scale
    footer_block = TOT_OFF + FOOT_OFF + FOOT_TXT + BOTTOM

    if opts["height"]:
        H = max(520, min(3600, int(opts["height"])))
        row_h = max(18, min(ROWH, (H - TOP - BODY_PAD - footer_block) / n)) if n else ROWH
        fixed = True
    else:
        row_h = ROWH
        H = max(520, min(3600, int(TOP + n * row_h + BODY_PAD + footer_block)))
        fixed = False

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    title = opts.get("title") or data["name"]
    date_range = data.get("date_range") or ""
    _draw_spaced(d, M, 116 * scale, "DOUYIN", F(int(20 * scale), False), MUTED, spacing=3 * scale)
    tf = _fit_text(d, title, F, int(RIGHT - M - 260 * scale), int(70 * scale),
                   max(28, int(30 * scale)), True)
    d.text((M, 214 * scale), title, font=tf, fill=INK, anchor="lm")
    df = F(int(26 * scale), True)
    while df.size > 12 and d.textlength(date_range, font=df) > RIGHT - (M + 300 * scale):
        df = F(max(12, df.size - 1), True)
    d.text((RIGHT, 116 * scale), date_range, font=df, fill=(52, 56, 62), anchor="rm")
    d.text((RIGHT, 252 * scale), "单位：万", font=F(int(18 * scale), False), fill=MUTED, anchor="rm")
    d.line([M, LINE_Y, RIGHT, LINE_Y], fill=INK,
           width=max(1, int(round(3 * scale))) if scale < 1.4 else 3)

    x_lbl = M + LBL / 2
    d.text((x_lbl, HEAD_Y), "时段", font=F(int(21 * scale), False), fill=MUTED, anchor="mm")
    for i, day in enumerate(dates):
        x = M + LBL + GAPC + colw * (i + 1)
        f = _fit_text(d, day, F, int(colw - 6 * scale), int(22 * scale),
                      max(12, int(14 * scale)), True)
        d.text((x, HEAD_Y), day, font=f, fill=(52, 56, 62), anchor="rm")
    d.line([M, RULE_Y, RIGHT, RULE_Y], fill=INK,
           width=max(1, int(round(2 * scale))) if scale < 1.4 else 2)

    try:
        import chart_week  # noqa: PLC0415
        fmt_week = chart_week._fmt_week
    except Exception:
        fmt_week = lambda v: "—" if v is None else _fmt_count(v).replace("万", "").replace(",", "")

    last_hh = max((grid.get(cur_day) or {-1}).keys(), default=-1)
    f_time = F(int(23 * scale), False)
    f_val = F(int(27 * scale), True)
    y = TOP
    for si, hh in enumerate(slots):
        cy = y + row_h / 2
        d.text((x_lbl, cy), "%02d-%02d" % (hh, hh + step), font=f_time,
               fill=MID, anchor="mm")
        for i, day in enumerate(dates):
            v = (grid.get(day) or {}).get(hh)
            x = M + LBL + GAPC + colw * (i + 1)
            if v is None:
                if day > cur_day:
                    continue
                if day == cur_day and hh > last_hh:
                    continue
                d.text((x, cy), "—", font=f_val, fill=FAINT, anchor="rm")
            else:
                draw_num(d, (x, cy), fmt_week(v), f_val, INK, anchor="rm")
        y += row_h
        if si < n - 1:
            d.line([M, y - 1, RIGHT, y - 1], fill=HAIR, width=1)

    total_y = y + BODY_PAD
    d.line([M, total_y, RIGHT, total_y], fill=INK,
           width=max(1, int(round(2 * scale))) if scale < 1.4 else 2)
    total_cy = total_y + TOT_OFF
    d.text((x_lbl, total_cy), "合计", font=F(int(26 * scale), True), fill=INK, anchor="mm")
    for i, day in enumerate(dates):
        if day > cur_day:
            continue
        vals = [v for v in (grid.get(day) or {}).values() if v is not None]
        x = M + LBL + GAPC + colw * (i + 1)
        draw_num(d, (x, total_cy), fmt_week(sum(vals)) if vals else "—",
                 F(int(29 * scale), True), INK, anchor="rm")

    fy = total_cy + FOOT_OFF
    d.line([M, fy, RIGHT, fy], fill=INK,
           width=max(1, int(round(2 * scale))) if scale < 1.4 else 2)
    d.text((M, fy + FOOT_TXT), "数据来源：dsp平台主题页", font=F(int(21 * scale), False),
           fill=MUTED, anchor="lm")
    _draw_spaced(d, RIGHT, fy + FOOT_TXT, "observatrice", F(int(19 * scale), False),
                 (182, 182, 192), spacing=3 * scale, right=True)
    return img


def normalize_options(payload: dict[str, Any] | None) -> dict[str, Any]:
    p = payload or {}
    mode = str(p.get("mode") or "compare").strip()
    if mode not in DEFAULT_MODES:
        raise ValueError("不支持的模式：%s" % mode)
    names = p.get("topics") or p.get("topic") or p.get("names") or []
    if isinstance(names, str):
        names = [x.strip() for x in re.split(r"[,，\n]", names) if x.strip()]
    names = [_name_key(n) for n in names if _name_key(n)]
    names = list(dict.fromkeys(names))
    if mode == "compare":
        if not names:
            raise ValueError("请至少选一个主题")
        if len(names) > DEFAULT_TOPIC_LIMIT:
            raise ValueError("最多对比 %d 个主题" % DEFAULT_TOPIC_LIMIT)
    elif mode == "curve":
        if not names:
            raise ValueError("请至少选一个主题")
        if len(names) > CURVE_TOPIC_LIMIT:
            raise ValueError("曲线最多叠加 %d 个主题" % CURVE_TOPIC_LIMIT)
    else:
        if len(names) != 1:
            raise ValueError("分时模式只选一个主题")
    metric = str(p.get("metric") or DEFAULT_METRIC).strip()
    _metric(metric)
    if mode == "timeline":
        metric = "d1"  # 周表固定dsp平台播放量增量，和参考图同口径
    if mode == "curve":
        metric = "value"  # 曲线画的是快照累计值，没有「增量维度」可选
    import datetime as _dtmod  # noqa: PLC0415
    raw_date = str(p.get("date") or "").strip()
    start_raw = str(p.get("start_date") or p.get("date_start") or p.get("from_date")
                    or raw_date).strip()
    end_raw = str(p.get("end_date") or p.get("date_end") or p.get("to_date")
                  or raw_date).strip()
    if not start_raw:
        start_raw = _dt.datetime.now(CST).strftime("%Y-%m-%d")
    if not end_raw:
        end_raw = start_raw
    try:
        start_date = _dtmod.datetime.strptime(start_raw, "%Y-%m-%d").date()
        end_date = _dtmod.datetime.strptime(end_raw, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("日期格式应为 YYYY-MM-DD")
    if end_date < start_date:
        raise ValueError("结束日期不能早于开始日期")
    if mode == "timeline" and (end_date - start_date).days + 1 > 14:
        raise ValueError("分时区间最多 14 天")
    if mode == "curve" and (end_date - start_date).days + 1 > 92:
        raise ValueError("曲线区间最多 92 天（太长日线密成一团，建议拆段出图）")
    date = end_date.strftime("%Y-%m-%d")
    try:
        step = int(p.get("step") or 1)
    except (TypeError, ValueError):
        step = 1
    step = max(1, min(24, step))
    width = int(p.get("width") or 1600)
    width = max(640, min(4096, width))
    height = int(p.get("height") or 0)
    height = max(0, min(4096, height))
    fmt = str(p.get("format") or "png").lower().strip()
    if fmt not in DEFAULT_FORMATS:
        raise ValueError("只支持 png")
    colors = p.get("colors") or {}
    labels = p.get("labels") or {}
    if not isinstance(colors, dict):
        colors = {}
    if not isinstance(labels, dict):
        labels = {}
    return {
        "mode": mode,
        "topics": names,
        "metric": metric,
        "date": date,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "step": step,
        "width": width,
        "height": height,
        "format": fmt,
        "title": str(p.get("title") or "").strip()[:120],
        "colors": {
            "dy": _fit_hex(colors.get("dy"), DY),
            "xhs": _fit_hex(colors.get("xhs"), XHS),
        },
        "labels": {
            "dy": str(labels.get("dy") or "dsp平台")[:30],
            "xhs": str(labels.get("xhs") or "note平台")[:30],
        },
        "path": str(p.get("path") or p.get("save_path") or "").strip(),
    }


def generate(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """生成并保存图片；返回 {ok, path, preview, ...}。"""
    t0 = time.time()
    opts = normalize_options(payload)
    if opts["mode"] == "compare":
        _, data = _compare_rows(opts["topics"], opts["metric"])
        img = render_compare(data, opts)
        metric_label = data["metric_label"]
    elif opts["mode"] == "curve":
        data = _curve_data(opts["topics"], opts["start_date"], opts["end_date"])
        img = render_curve(data, opts)
        metric_label = data["metric_label"]
    else:
        data = _timeline_week_data(opts["topics"][0], opts["start_date"], opts["end_date"], opts["step"])
        img = render_timeline(data, opts)
        metric_label = data["metric_label"]
    path = _resolve_output(opts["path"], opts["mode"], opts["format"])
    path, raw = _save_image(img, path, opts["format"])
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    mime = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}.get(ext, "image/png")
    preview = "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))
    result = {
        "ok": True,
        "mode": opts["mode"],
        "path": path,
        "filename": os.path.basename(path),
        "preview": preview,
        "format": ext,
        "width": img.width,
        "height": img.height,
        "bytes": len(raw),
        "elapsed_ms": int((time.time() - t0) * 1000),
        "title": opts["title"] or (_compare_default_title(opts["metric"]) if opts["mode"] == "compare"
                                    else ("多主题走势" if opts["mode"] == "curve" and len(opts["topics"]) > 1
                                          else opts["topics"][0])),
        "metric": opts["metric"],
        "metric_label": metric_label,
    }
    # 项目内 chart_ 命名的图片与 charts/ 子目录可由控制台 /file/ 直接打开；
    # 项目外的绝对路径仍只给 base64 预览，避免把任意文件暴露成 URL。
    try:
        rel = os.path.relpath(os.path.abspath(path), HERE).replace(os.sep, "/")
    except ValueError:
        rel = ""
    if rel and not rel.startswith("../") and rel != "..":
        if (rel.startswith("charts/") and "/" not in rel[len("charts/"):]
                and ext in ("png", "jpg", "jpeg", "webp")) or \
                (rel == os.path.basename(path) and os.path.basename(path).startswith("chart_")
                 and ext == "png"):
            result["url"] = "/file/" + rel
    return result


def generate_category(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """按分类或自选主题出图：生成 combined_<分类|自选>.png（双平台增量合成图）。

    与每天 0 点那轮、素材页「重出全部分类合成图」用的是同一个 combine_charts，
    保证图上数字与分类榜一致。

    选择对象二选一：
      · cat='分类'：只画该类的主题（每类前 20 名）；
      · topics=['主题', ...]：自选主题扁平榜（图上仍只列前 20 名），文件名 combined_自选.png。

    时间选择（三选一，都不填 = 最新滚动 24 小时）：
      · date='YYYY-MM-DD'：补历史那一天（窗口锚到次日 00:00），文件名带日期；
      · hours=N：近 N 小时（1–720，终点是最新快照），文件名带 Nh；
      · start/end='YYYY-MM-DD HH:MM'：自选起止，文件名带 起-止。
    非默认窗口一律另存，不覆盖当天那张。
    """
    t0 = time.time()
    data = dict(payload or {})
    cat = str(data.get("cat") or "").strip()
    names: list[str] = []
    for item in data.get("topics") or []:
        name = str(item).strip()
        if name and name not in names:
            names.append(name)
    if not cat and not names:
        raise ValueError("请先选择分类，或勾选要上榜的主题")
    if names:
        known_names = {item["name"] for item in catalog()}
        missing = [n for n in names if n not in known_names]
        if missing:
            raise ValueError("没有「%s」这个主题，刷新页面后再选" % "、".join(missing[:3]))
    else:
        known = {item["name"] for item in categories()}
        if cat not in known:
            raise ValueError("没有「%s」这个分类，刷新页面后再选" % cat)

    at = str(data.get("date") or "").strip()
    hours = data.get("hours")
    start = str(data.get("start") or "").strip()
    end = str(data.get("end") or "").strip()
    today = _dt.datetime.now(CST).strftime("%Y-%m-%d")
    win = {"mode": "live", "hours": 24.0, "start": "", "end": "", "label": "24 小时"}

    if start or end:
        if not (start and end):
            raise ValueError("自定义时间要同时给开始和结束")
        for text, name in ((start, "开始时间"), (end, "结束时间")):
            try:
                _dt.datetime.strptime(text.replace("T", " "), "%Y-%m-%d %H:%M")
            except ValueError:
                raise ValueError("%s格式应为 YYYY-MM-DD HH:MM" % name) from None
        s_ts = _dt.datetime.strptime(start.replace("T", " "), "%Y-%m-%d %H:%M").replace(tzinfo=CST)
        e_ts = _dt.datetime.strptime(end.replace("T", " "), "%Y-%m-%d %H:%M").replace(tzinfo=CST)
        now = _dt.datetime.now(CST)
        if e_ts <= s_ts:
            raise ValueError("结束时间要晚于开始时间")
        if e_ts > now + _dt.timedelta(hours=1):
            raise ValueError("结束时间不能晚于现在")
        span = (e_ts - s_ts).total_seconds() / 3600.0
        if span < 1:
            raise ValueError("时间范围至少 1 小时")
        if span > 720:
            raise ValueError("时间范围最多 30 天")
        dates = _history_dates()
        if dates and s_ts.strftime("%Y-%m-%d") < min(dates):
            raise ValueError("开始时间超出保留期：只保留最近 15 天，更早的请看归档")
        at = ""
        win = {"mode": "range", "hours": round(span, 2),
               "start": s_ts.strftime("%Y-%m-%d %H:%M"),
               "end": e_ts.strftime("%Y-%m-%d %H:%M"),
               "label": _fmt_hours(span)}
    elif hours not in (None, ""):
        try:
            h = float(hours)
        except (TypeError, ValueError):
            raise ValueError("小时数要是数字") from None
        if h < 1 or h > 720:
            raise ValueError("时间范围 1 小时到 30 天之间")
        at = ""
        win = {"mode": "hours", "hours": h, "start": "", "end": "",
               "label": _fmt_hours(h)}
    elif at:
        try:
            _dt.datetime.strptime(at, "%Y-%m-%d")
        except ValueError:
            raise ValueError("日期格式应为 YYYY-MM-DD") from None
        if at > today:
            raise ValueError("不能补未来日期的分类图")
        if at == today:
            at = ""            # 今天还没到次日 00:00，等同「最新」那张
        elif at not in _history_dates():
            raise ValueError("「%s」没有采集数据：只保留最近 15 天，更早的请看归档" % at)
        else:
            win = {"mode": "day", "hours": 24.0, "start": "", "end": "",
                   "label": "24 小时"}

    import combine_charts
    if names:
        paths = combine_charts.build(names=names, at=at or None,
                                     hours=(win["hours"] if win["mode"] == "hours" else None),
                                     start=(win["start"] or None),
                                     end=(win["end"] or None))
    else:
        paths = combine_charts.build(only=cat, at=at or None,
                                     hours=(win["hours"] if win["mode"] == "hours" else None),
                                     start=(win["start"] or None),
                                     end=(win["end"] or None))
    if not paths:
        target = "自选的主题" if names else "「%s」" % cat
        raise ValueError("%s在这段时间暂无可出图的数据：等一轮采集后再试，或换一个时间范围" % target)
    path = paths[0]
    with open(path, "rb") as f:
        raw = f.read()
    from PIL import Image
    with Image.open(path) as img:
        width, height = img.size
    tag = at or (win["start"] + " - " + win["end"] if win["mode"] == "range"
                 else ("近 %s" % win["label"] if win["mode"] == "hours" else ""))
    label = "自选" if names else cat
    result = {
        "ok": True,
        "mode": "category",
        "category": label,
        "topics": names,
        "date": at,
        "window": win,
        "tag": tag,
        "path": path,
        "filename": os.path.basename(path),
        "preview": "data:image/png;base64,%s" % base64.b64encode(raw).decode("ascii"),
        "format": "png",
        "width": width,
        "height": height,
        "bytes": len(raw),
        "elapsed_ms": int((time.time() - t0) * 1000),
        "title": ("%s · %s" % (label, tag)) if tag else label,
    }
    try:
        rel = os.path.relpath(os.path.abspath(path), HERE).replace(os.sep, "/")
    except ValueError:
        rel = ""
    # 根目录 combined_*.png 在 /file/ 白名单内；落到别处就只给 base64 预览
    if rel and not rel.startswith("../") and "/" not in rel:
        result["url"] = "/file/" + rel
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="多主题对比 / 单主题分时 出图")
    ap.add_argument("--mode", choices=DEFAULT_MODES, default="compare")
    ap.add_argument("--topics", nargs="*", default=[], help="compare 模式：多个主题名")
    ap.add_argument("--topic", default="", help="timeline 模式：单个主题名")
    ap.add_argument("--metric", choices=sorted(METRICS), default=DEFAULT_METRIC)
    ap.add_argument("--date", default="", help="timeline 模式：单日 YYYY-MM-DD（兼容旧用法）")
    ap.add_argument("--start-date", default="", help="timeline 模式：区间开始 YYYY-MM-DD")
    ap.add_argument("--end-date", default="", help="timeline 模式：区间结束 YYYY-MM-DD")
    ap.add_argument("--step", type=int, default=2, help="timeline 模式：小时粒度")
    ap.add_argument("--title", default="")
    ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--height", type=int, default=0)
    ap.add_argument("--format", choices=DEFAULT_FORMATS, default="png")
    ap.add_argument("--path", "--out", dest="path", default="")
    ap.add_argument("--color-dy", default=DY)
    ap.add_argument("--color-xhs", default=XHS)
    ap.add_argument("--label-dy", default="dsp平台")
    ap.add_argument("--label-xhs", default="note平台")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    ap.add_argument("--options", action="store_true", help="打印可选主题/日期后退出")
    a = ap.parse_args(argv)
    if a.options:
        opt = options()
        print(json.dumps(opt, ensure_ascii=False, indent=2))
        return 0
    topics = [a.topic] if a.mode == "timeline" and a.topic else a.topics
    payload = {
        "mode": a.mode, "topics": topics, "metric": a.metric,
        "date": a.date, "start_date": a.start_date, "end_date": a.end_date,
        "step": a.step, "title": a.title,
        "width": a.width, "height": a.height, "format": a.format,
        "path": a.path,
        "colors": {"dy": a.color_dy, "xhs": a.color_xhs},
        "labels": {"dy": a.label_dy, "xhs": a.label_xhs},
    }
    try:
        r = generate(payload)
    except Exception as e:
        if a.json:
            print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        else:
            print("出图失败：%s" % e, file=sys.stderr)
        return 1
    if a.json:
        r.pop("preview", None)
        print(json.dumps(r, ensure_ascii=False))
    else:
        print("已保存：%s" % r["path"])
        print("尺寸：%dx%d · %s · %d KB · 用时 %d ms" % (
            r["width"], r["height"], r["format"], max(1, r["bytes"] // 1024), r["elapsed_ms"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
