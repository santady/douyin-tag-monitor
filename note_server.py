#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""note平台业务模块（不再独立起 HTTP 服务）。

主控制台 server.py 在 8899 同时提供dsp平台 `/api/*` 和note平台 `/noteapi/*`，
这里只保留可复用的数据与业务函数：overview / series / anomaly / search_topics、
主题增删改、单主题采集和分类出图。独立的 8902 控制台已于 2026-11-25 移除。
"""
import json
import os
import sys
import threading
import time
from datetime import datetime

import anomaly_core
import common
import topic_math
import note_metric
import note_monitor as monitor

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = "2026-11-23.1"

DAY = monitor.DAY
CST = monitor.CST

_LOCK = threading.Lock()        # 采集/出图/改主题串行执行，别让两个请求同时写 history
_TOPIC_LOCK = threading.Lock()  # 主题列表的读改写事务，避免并发添加互相覆盖
_HCACHE = {"mtime": None, "data": {}}


# ---------------------------------------- 异常分析 / 名字搜索

def _day_start():
    """「当天」的起点：北京时间（东八区）0 点。异常分析只看今天（与 server.py 同口径）。"""
    return int((time.time() + 8 * 3600) // 86400 * 86400 - 8 * 3600)


def anomaly():
    """与dsp平台端「异常分析」（server.py analyze）同一套算法，阈值按note平台量级收一档。

    区间折算 / 基线 / 分段在 anomaly_core（与dsp平台端共用一份，2026-11-14 抽取；
    抽取顺带修了旧实现的一个 bug：回落段在 flush_decline 和 DROP_MIN 循环里
    各入列一次，同一段回落会在列表里出现两遍）。这里只保留阈值与输出形状。

    阈值：z≥2.5、≥常态 2 倍、段增量 ≥30 万（dsp平台是 300 万）；回落 ≥10 万（dsp平台 100 万）。
    短时异动另列：最近一小时环比 ≥300%，且本小时增量 ≥10 万（dsp平台 100 万），
    不要求已经攒够 6 个区间，专门抓上午样本少时的脉冲。
    """
    Z, MULT, MIN_DELTA, DROP_MIN = 2.5, 2.0, 300000, 100000
    SHORT_QOQ, SHORT_MIN_DELTA, SHORT_MIN_PREV = 300.0, 100000, 10000
    topics = {t["page_id"]: t for t in load_topics()}
    hist = history()
    segs, shorts = [], []
    judged = n_iv = n_drop_all = 0
    total = len(topics)      # 监控里的全部主题；judged 才是真正参与判定的
    for pid, t in topics.items():
        snaps = monitor.auto_snaps(hist.get(pid) or [])
        # 短时异动先算，不依赖 len(snaps) >= 8 / 6 个区间。
        sm = monitor.short_move(snaps, qoq=SHORT_QOQ,
                                min_delta=SHORT_MIN_DELTA,
                                min_prev=SHORT_MIN_PREV)
        if sm:
            sm.update({"page_id": pid, "name": t.get("name") or pid,
                       "cat": t.get("category") or "未分类",
                       "cats": list(t.get("categories")
                                    or [t.get("category") or "未分类"])})
            shorts.append(sm)
        if len(snaps) < 8:
            continue
        pts = [s for s in snaps if s[0] >= _day_start()]
        if len(pts) < 2:
            continue                               # 今天还没采到两个点，无从判定
        res = anomaly_core.analyze_snaps(
            pts, id_key="page_id", id_val=pid,
            name=t.get("name") or pid, cat=t.get("category") or "未分类",
            cats=list(t.get("categories") or [t.get("category") or "未分类"]),
            z=Z, mult=MULT, min_delta=MIN_DELTA, drop_min=DROP_MIN)
        if not res["judged"]:
            continue
        judged += 1
        n_iv += res["n_iv"]
        n_drop_all += len(res["raw_drops"])        # 界面拿它与列表 drop 段数相减，提示「不足 10 万未列」
        segs.extend(res["drops"])
        segs.extend(res["spikes"])

    # 同一时段有多少别的主题也在涨（回落不参与：几处同时掉更像采集抖动）
    for s in segs:
        if s.get("kind") == "drop":
            s["coincide"], s["globalish"] = 0, False
            continue
        s["coincide"] = sum(1 for o in segs
                            if o.get("kind") != "drop" and o["page_id"] != s["page_id"]
                            and o["start"] < s["end"] and s["start"] < o["end"])
        s["globalish"] = s["coincide"] >= max(3, judged * 0.3)
    segs.sort(key=lambda x: -x["excess"])
    shorts.sort(key=lambda x: (-x["qoq"], -x["delta"]))
    return {"rows": segs, "judged": judged, "total": total,
            "intervals": n_iv, "drop_count": n_drop_all,
            "shorts": shorts[:20], "short_count": len(shorts),
            "short_rule": {"qoq": SHORT_QOQ, "min_delta": int(SHORT_MIN_DELTA),
                           "min_prev": int(SHORT_MIN_PREV)}}


_SEARCH = {"lock": threading.Lock(), "signed": None, "cookie": None}


def search_topics(kw):
    """按名字搜note平台主题（创作平台联想接口，签名借 xhshow）。
    依赖 tools_note/resolve_names + tools_note/note_signed + ~/.xhs_cookie；
    任一缺失就明确报错 —— 贴链接添加始终可用，不依赖这些。"""
    kw = (kw or "").strip()
    if not kw:
        raise RuntimeError("先输入要搜的主题名")
    tools_dir = os.path.join(HERE, "tools_note")
    if not os.path.isdir(tools_dir):
        raise RuntimeError("找不到 tools_note（搜索依赖它）")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import resolve_names as rn
    with _SEARCH["lock"]:
        # cookie 文件变了就自动重载（用户覆盖 ~/.xhs_cookie 后不用重启服务）
        ck_mtime = 0
        try:
            ck_mtime = os.path.getmtime(rn.COOKIE_FILE)
        except OSError:
            pass
        if not _SEARCH["cookie"] or _SEARCH.get("cookie_mtime") != ck_mtime:
            blob = ""
            if os.path.isfile(rn.COOKIE_FILE):
                with open(rn.COOKIE_FILE, encoding="utf-8") as f:
                    blob = f.read()
            _SEARCH["cookie"] = rn.parse_cookie(blob)
            _SEARCH["cookie_mtime"] = ck_mtime
            _SEARCH["signed"] = None      # cookie 换了就重建签名客户端
        if not _SEARCH["cookie"]:
            raise RuntimeError("没有note平台 cookie（~/.xhs_cookie 缺失或为空）"
                               "—— 按名字搜索用不了，贴链接添加不受影响")
        if not _SEARCH["signed"]:
            try:
                import note_signed
            except Exception as e:
                raise RuntimeError("签名客户端加载失败（python -m pip install xhshow）：%r" % (e,))
            if not note_signed.available():
                raise RuntimeError("签名客户端不可用（python -m pip install xhshow）")
            _SEARCH["signed"] = note_signed.Signed(_SEARCH["cookie"])
        items, err = rn.creator_search(_SEARCH["signed"], kw)
    if err:
        if "-100" in err or "401" in err:
            raise RuntimeError("note平台 cookie 已过期（-100 登录已过期）：浏览器 F12 → Network → "
                               "点任意 api/sns 请求 → Copy as cURL (bash)，整段覆盖 ~/.xhs_cookie 后重试")
        raise RuntimeError("搜索失败：%s" % err)
    return {"rows": [{"name": n, "page_id": p, "views": v}
                     for (n, _tid, p, v) in items]}


# ---------------------------------------------------------------- 基础读写

# 与 server.py 原来各有一份逐行相同的实现；收在 common.parse_cats。
parse_cats = common.parse_cats


def load_topics():
    return monitor.load_topics()


def save_topics(topics):
    monitor.save_topics(topics)


def history():
    """带 mtime 缓存：Actions 拉下来新数据后 mtime 变了会自动重读"""
    try:
        mt = os.path.getmtime(monitor.HISTORY_GZ)
    except OSError:
        return {}
    if _HCACHE["mtime"] != mt:
        _HCACHE["data"] = monitor.load_history()
        _HCACHE["mtime"] = mt
    return _HCACHE["data"]


def stamp(ts=None):
    dt = datetime.fromtimestamp(ts, CST) if ts else datetime.now(CST)
    return dt.strftime("%Y-%m-%d %H:%M")


# 与 server.py 原来各有一份逐行相同的实现；收在 common.thin（列表迷你曲线采样）。
_thin = common.thin


# ---------------------------------------------------------------- 数据组装
def discuss_app_map():
    """xhs_topic_discuss.json → {page_id: 最新一轮记录}。

    「讨论（App 口径，参与人数）」由 note_topic_discuss.py 自建采集，唯一数据源
    是 App 网关（H5 兜底 2026-11-07 起移除）：discuss_comment_num，
    **精确到个位、不封顶**，记录里 precision=1、capped=False，
    附带 discuss_num（笔记数）和 view_num（浏览量）。
    历史里可能残留 H5 时代的旧行（precision=10000 / capped=True），
    页面照 discuss_text 原文显示，绝不把封顶值当成真实数字。
    """
    # 2026-11-09 起产物是 gzip（明文 1.7MB→~150KB）；旧明文保留兼容读取。
    # 读取统一走 note_metric.load_rounds()（mtime 缓存），别在这里再解析一遍。
    data = note_metric.load_rounds()
    if not isinstance(data, dict) or not data:
        return {}
    try:
        rounds = sorted(data, key=lambda k: int(k))
    except (ValueError, TypeError):
        return {}
    latest = rounds[-1]
    prev = rounds[-2] if len(rounds) >= 2 else None
    prev_map = {}
    if prev:
        for r in (data.get(prev) or []):
            pid0 = str(r.get("page_id") or "")
            if pid0:
                prev_map[pid0] = r
    out = {}
    for r in (data.get(latest) or []):
        pid = str(r.get("page_id") or "")
        if not pid:
            continue
        rec = dict(r)
        p = prev_map.get(pid) or {}
        # 两端都得是真数字才能算变化；封顶值（999万+）不参与，
        # 否则「999万+ → 999万+」会被算成 0，看着像没涨其实是被脱敏了
        a, b = r.get("discuss"), p.get("discuss")
        if (isinstance(a, int) and isinstance(b, int)
                and not r.get("capped") and not p.get("capped")):
            rec["delta"] = a - b
        else:
            rec["delta"] = None
        out[pid] = rec
    return out


def overview(include_spark=True):
    """把 history 摊成前端直接用的一张表（口径全部走 monitor，别在这里另算）"""
    topics = load_topics()
    hist = history()
    dmap = discuss_app_map()
    mseries = note_metric.app_series()      # 讨论数轮次，24h 增量用它算（只读一次）
    rows = []
    last_ts = 0
    for t in topics:
        pid = str(t.get("page_id") or "")
        snaps = sorted(hist.get(pid) or [], key=lambda s: s[0])
        if snaps:
            last_ts = max(last_ts, snaps[-1][0])
        # strict=False：页面口径。跨度上界（30 小时）不在这里作废 ——
        # 基准退到了好几天前时出图/报表会丢掉，但页面上把跨度带出去标注出来，
        # 比直接给一个「—」有用。下界照常生效：跨度太短就不算 24 小时增量。
        #
        # 同一主题的所有 delta_* 共用一份自动采集快照，避免每个窗口都重新
        # 扫一遍 is_auto_ts（几十个主题 × 10 个窗口，720 条快照滤一次不便宜）。
        auto = monitor.auto_snaps(snaps)
        auto_filter = lambda _snaps: auto  # noqa: E731
        d1, s1, base1 = monitor.delta_day(snaps, strict=False, auto_filter=auto_filter)
        # 列表页环比：口径与dsp平台端同一份（monitor.qoq_of），比的是浏览量 24h 增量
        d1p, s1p = monitor.prev_day_delta(snaps, base1, auto_filter=auto_filter)
        qoq, qoq_delta = monitor.qoq_of(d1, s1, d1p, s1p)
        du1, us1, _ = monitor.delta_discuss(snaps, strict=False, auto_filter=auto_filter)
        d12, s12, base12 = monitor.delta_half(snaps, strict=False, auto_filter=auto_filter)
        # 12h 环比：今天 12h 窗口 vs 紧接着的上一段 12h 窗口
        d12p, s12p = monitor.prev_window_delta(snaps, base12, 12 * 3600, 9, 15,
                                                strict=False, auto_filter=auto_filter)
        d12qoq, d12qoq_delta = monitor.qoq_of(d12, s12, d12p, s12p,
                                               span_lo=9, span_hi=15,
                                               min_prev=10000)
        # 1 小时增量：按最近一档整点快照算；跨度明显偏离 1 小时就留空，别拿 2 小时充数
        h1, s1h, base1h = monitor.delta_window(snaps, 3600, 0.75, 1.5, strict=True,
                                               auto_filter=auto_filter)
        h1p, s1hp = monitor.prev_window_delta(snaps, base1h, 3600, 0.75, 1.5,
                                               strict=True, auto_filter=auto_filter)
        h1qoq, h1qoq_delta = monitor.qoq_of(h1, s1h, h1p, s1hp,
                                             span_lo=0.75, span_hi=1.5,
                                             min_prev=1000)
        du12, us12, _ = monitor.delta_discuss(snaps, hours=12, lo=0, hi=15,
                                              strict=False, auto_filter=auto_filter)
        d7, s7, base7 = monitor.delta_window(snaps, 7 * DAY, 144, 216, strict=False,
                                             auto_filter=auto_filter)
        # 7d 环比：当前 7 天窗口 vs 紧挨着的上一段 7 天窗口
        d7p, s7p = monitor.prev_window_delta(snaps, base7, 7 * DAY, 144, 216,
                                            strict=False, auto_filter=auto_filter)
        d7qoq, d7qoq_delta = monitor.qoq_of(d7, s7, d7p, s7p,
                                             span_lo=144, span_hi=216,
                                             min_prev=10000)
        app_metrics = None
        app_series = mseries.get(pid) or []
        if app_series and not (dmap.get(pid) or {}).get("capped"):
            app_metrics = monitor.metric_windows(app_series)
        # 笔记数（history 第三列，官方字段 discuss_num）也有一套 1h/24h/7d 与环比，供总览页按笔记数排序
        discusses_series = [(s[0], s[2]) for s in snaps if len(s) > 2 and s[2] is not None]
        discusses_metrics = monitor.metric_windows(discusses_series) if discusses_series else None
        # 「24h 讨论数」：只有真跨度够长才算 24 小时口径（用户 11-06 定：覆盖不足
        # 退回笔记数；基准选法与下限 11-09 起统一走 note_metric——最接近 24h 的那一轮，
        # 爬坡期（≤11-10）下限放宽到 20h，之后恢复 23h）。
        dr = note_metric.discuss_row(pid, mseries)
        d_span = dr.get("span_h")
        d_floor = (note_metric.coverage_floor(dr["latest_ts"])
                   if dr.get("latest_ts") else note_metric.MIN_HOURS)
        d_ok = d_span is not None and d_floor <= d_span <= note_metric.MAX_HOURS
        dh = note_metric.discuss_window(pid, 1, mseries)
        dh12 = note_metric.discuss_window(pid, 12, mseries)
        row = {
            "name": t.get("name") or pid,
            "page_id": pid,
            "cat": t.get("category") or "未分类",
            "cats": list(t.get("categories") or [t.get("category") or "未分类"]),
            "views": snaps[-1][1] if snaps else None,
            # 笔记数（history 第三列）。字段名沿用官方 page_info.discuss_num，即 discusses。
            "discusses": (snaps[-1][2] if snaps and len(snaps[-1]) > 2 else None),
            # 笔记数（discuss_num）自己的一套 1h/24h/7d 与环比，供总览页按笔记数排序
            "discusses_metrics": discusses_metrics,
            # App 口径「讨论量」：自建免费采集，精度到万位；
            # 封顶主题 discuss 为 None，前端改用 discuss_text 原文显示
            "discuss_app": (dmap.get(pid) or {}).get("discuss"),
            "discuss_app_text": (dmap.get(pid) or {}).get("discuss_text"),
            "discuss_app_capped": bool((dmap.get(pid) or {}).get("capped")),
            "discuss_app_precision": (dmap.get(pid) or {}).get("precision"),
            "discuss_app_delta": (dmap.get(pid) or {}).get("delta"),
            "discuss_app_metrics": app_metrics,
            # 24 小时讨论数增量（App 网关精确值）。None = 覆盖不足 23h，
            # 前端这时退回显示 24 小时笔记数（du1），并在 title 里说明原因。
            "discuss_app_d1": (dr.get("delta") if d_ok else None),
            "discuss_app_d1_span": round(d_span, 1) if d_span else None,
            "discuss_app_d1_reason": "" if d_ok else (dr.get("reason")
                                                     or "讨论数覆盖不足 %.0f 小时" % d_floor),
            "discuss_app_h1": dh.get("delta"),
            "discuss_app_h1_span": round(dh["span_h"], 1) if dh.get("span_h") else None,
            "discuss_app_h1_reason": dh.get("reason") or "",
            "discuss_app_d12": dh12.get("delta"),
            "discuss_app_d12_span": round(dh12["span_h"], 1) if dh12.get("span_h") else None,
            "discuss_app_d12_reason": dh12.get("reason") or "",
            "discuss_app_at": (dmap.get(pid) or {}).get("at"),
            "ts": snaps[-1][0] if snaps else None,
            "d1": d1, "span1": round(s1, 1) if s1 else None,
            # 环比（今天 24h vs 昨天 24h）：算不出来就是 None，页面写「—」
            "d1_prev": d1p, "span_prev": round(s1p, 1) if s1p else None,
            "qoq": round(qoq, 1) if qoq is not None else None,
            "qoq_delta": qoq_delta,
            "du1": du1, "uspan1": round(us1, 1) if us1 else None,
            "d12": d12, "span12": round(s12, 1) if s12 else None,
            "d12_prev": d12p, "span12_prev": round(s12p, 1) if s12p else None,
            "d12qoq": round(d12qoq, 1) if d12qoq is not None else None,
            "d12qoq_delta": d12qoq_delta,
            "h1": h1, "span1h": round(s1h, 1) if s1h else None,
            "h1_prev": h1p, "span1h_prev": round(s1hp, 1) if s1hp else None,
            "h1qoq": round(h1qoq, 1) if h1qoq is not None else None,
            "h1qoq_delta": h1qoq_delta,
            "du12": du12, "uspan12": round(us12, 1) if us12 else None,
            "d7": d7, "span7": round(s7, 1) if s7 else None,
            "d7_prev": d7p, "span7_prev": round(s7p, 1) if s7p else None,
            "d7qoq": round(d7qoq, 1) if d7qoq is not None else None,
            "d7qoq_delta": d7qoq_delta,
            "n": len(snaps),
        }
        if include_spark:
            row["spark"] = _thin([[s[0], s[1]] for s in snaps[-120:]])
        rows.append(row)

    cats = []
    for r in rows:
        for c in (r.get("cats") or [r["cat"]]):
            if c not in cats:
                cats.append(c)

    ok = [r for r in rows if r["views"]]
    d1s = [r["d1"] for r in rows if r["d1"] is not None]
    dus = [r["du1"] for r in rows if r["du1"] is not None]
    dds = [r["discuss_app_d1"] for r in rows if r["discuss_app_d1"] is not None]
    pngs = sorted(f for f in os.listdir(HERE) if f.startswith("xhs_chart_") and f.endswith(".png"))

    def _mtime(f):
        try:
            return os.path.getmtime(os.path.join(HERE, f))
        except OSError:
            return 0

    return {
        "topics": rows,
        "cats": cats,
        "meta": {
            "last_ts": last_ts,
            "last_time": stamp(last_ts) if last_ts else "—",
            "report_time": stamp(os.path.getmtime(monitor.REPORT_FILE))
            if os.path.isfile(monitor.REPORT_FILE) else "—",
            "count": len(rows),
            "views_sum": sum(r["views"] or 0 for r in ok),
            "discusses_sum": sum(r["discusses"] or 0 for r in ok),
            "d1_sum": sum(d1s) if d1s else None,
            "du1_sum": sum(dus) if dus else None,
            "discuss_app_d1_sum": sum(dds) if dds else None,
            "discuss_app_d1_n": len(dds),
            "with_delta": len(d1s),
            "pngs": [{"f": f, "t": _mtime(f)} for f in pngs],
        },
    }


def series(page_ids, days, from_ts=None, to_ts=None):
    hist = history()
    topics = {str(t.get("page_id")): t for t in load_topics()}
    discuss_rounds = note_metric.app_series()
    out = {}
    for pid in page_ids:
        snaps = sorted(hist.get(pid) or [], key=lambda s: s[0])
        if snaps:
            if from_ts is not None:
                # 自定义起止：按真实时间裁剪，不再用「最新一条往前推 N 天」。
                end = to_ts if to_ts is not None else snaps[-1][0]
                snaps = [s for s in snaps if from_ts <= s[0] <= end]
            else:
                cutoff = snaps[-1][0] - days * DAY
                snaps = [s for s in snaps if s[0] >= cutoff - 3600]
        t = topics.get(pid) or {}
        du1, us1, _ = monitor.delta_discuss(snaps, strict=False)
        out[pid] = {
            "name": t.get("name") or pid,
            "cat": t.get("category") or "",
            "cats": list(t.get("categories") or [t.get("category") or "未分类"]),
            "du1": du1, "uspan1": round(us1, 1) if us1 else None,
            "discuss_points": discuss_rounds.get(pid) or [],
            "snaps": snaps,
        }
    return out


# ---------------------------------------------------------------- 动作

def add_topic(p):
    raw = str(p.get("raw") or p.get("page_id") or "").strip()
    if not raw:
        raise ValueError("请粘贴主题页链接或 24 位 ID")
    pid = monitor.parse_page_id(raw)
    if not pid:
        raise ValueError("认不出 page_id。粘主题页链接（…/page/topics/<24位>）或直接填那 24 位 ID。"
                         "note平台没有「按名字查 ID」的免登录办法，名字查不出来只能贴链接。")
    topics = load_topics()
    if any(str(t.get("page_id")) == pid for t in topics):
        raise ValueError("这个主题已经在监控列表里了")
    views, official, discusses = monitor.fetch_topic(pid)
    if views is None:
        raise ValueError("接口里取不到这个 ID 的数据（可能已失效），先不添加")
    name = (p.get("name") or "").strip() or official or pid
    cat = (p.get("category") or "未分类").strip() or "未分类"
    # 网络请求结束后重新读一次再改，避免两个并发添加各自基于旧列表追加。
    with _TOPIC_LOCK:
        topics = load_topics()
        if any(str(t.get("page_id")) == pid for t in topics):
            raise ValueError("这个主题已经在监控列表里了")
        if any((t.get("name") or "") == name for t in topics):
            raise ValueError("同名主题「%s」已存在" % name)
        topics.append({"name": name, "page_id": pid, "category": cat,
                       "categories": parse_cats(p.get("categories"), cat)})
        save_topics(topics)
    return {"ok": True, "page_id": pid, "name": name, "category": cat,
            "views": views, "discusses": discusses, "total": len(topics),
            "msg": "已加入监控：%s（%s）浏览量 %s" % (name, cat, monitor.fmt_wan(views))}


def update_topic(p):
    pid = str(p.get("page_id") or "").strip()
    if not pid:
        raise ValueError("缺少 page_id")
    with _TOPIC_LOCK:
        topics = load_topics()
        hit = None
        for t in topics:
            if str(t.get("page_id")) == pid:
                hit = t
                break
        if not hit:
            raise ValueError("列表里没有这个主题")
        name = (p.get("name") or "").strip()
        cat = (p.get("category") or "").strip()
        if name:
            if any(str(t.get("page_id")) != pid and (t.get("name") or "") == name for t in topics):
                raise ValueError("同名主题「%s」已存在" % name)
            hit["name"] = name
        if cat:
            hit["category"] = cat
            hit["categories"] = parse_cats(p.get("categories"), cat)
        save_topics(topics)
    return {"ok": True, "msg": "已更新「%s」" % hit.get("name")}


def remove_topic(pid):
    pid = (pid or "").strip()
    if not pid:
        raise ValueError("缺少 page_id")
    with _TOPIC_LOCK:
        topics = load_topics()
        gone = [t for t in topics if str(t.get("page_id")) == pid]
        keep = [t for t in topics if str(t.get("page_id")) != pid]
        if len(keep) == len(topics):
            raise ValueError("列表里没有这个主题")
        save_topics(keep)
    # 历史快照**不删**：万一只是误删，加回来趋势还在（history 每天自己会滚掉 15 天以前的）
    return {"ok": True, "name": (gone[0].get("name") if gone else "") or pid,
            "msg": "已移除，历史快照保留", "total": len(keep)}


def collect_now():
    """本机立刻抓一轮。注意：手动采集的分钟位是随机的，不进 24 小时口径。"""
    with _LOCK:
        topics = [t for t in load_topics() if t.get("page_id")]
        if not topics:
            raise ValueError("还没有任何主题，先加一个")
        hist = monitor.load_history()
        t0 = time.time()
        rows = monitor.collect(topics, hist, int(time.time()))
        took = time.time() - t0
        monitor.save_history(hist)
        _HCACHE["mtime"] = None                     # 让下一次 history() 重读
        st = monitor.now_label()
        with open(monitor.REPORT_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write(monitor.build_report(rows, st))
        ok = len([r for r in rows if r["ok"]])
        # 单平台图已停用（发帖只用合成图）；手动出图走「出图」按钮
        return {"ok": True, "took": round(took, 1), "ok_count": ok, "total": len(rows),
                "pngs": [], "chart_err": "",
                "msg": "采集完成 %d/%d，用时 %.1fs" % (ok, len(rows), took)}


def collect_one(page_id):
    """只抓一个主题并写一条快照（详情页「取一次」，与dsp平台端 /api/collect 对齐）。

    手动采集的分钟位是随机的，不进 24 小时口径；30 秒内重复点只更新最后一条，
    免得手抖刷出一串挨得极近的点把曲线顶出断口。
    """
    pid = str(page_id or "").strip()
    if not pid:
        raise ValueError("缺少 page_id")
    with _LOCK:
        views, name, users = monitor.fetch_topic(pid)
        if views is None:
            raise ValueError("抓取失败：主题页接口没返回浏览量（page_id 失效或被风控）")
        hist = monitor.load_history()
        snaps = sorted(hist.get(pid) or [], key=lambda s: s[0])
        now = int(time.time())
        # 手动采集写来源标记 0（分钟位随机，不进自动口径）；30 秒内连点只覆盖自己
        # 刚写的上一条，云端基准点绝不顶掉。裁剪与主路一致：按时间截断，不是按条数。
        topic_math.append_snapshot(snaps, now, views, users, 30, False)
        hist[pid] = [s for s in snaps if s[0] >= now - monitor.KEEP_DAYS * monitor.DAY]
        monitor.save_history(hist)
        _HCACHE["mtime"] = None
        return {"ok": True, "value": views, "users": users, "ts": now,
                "name": name or "", "msg": "已取到最新值 %s" % monitor.fmt_yi(views)}


def charts_now(cat=None):
    with _LOCK:
        try:
            import note_charts as charts_mod
        except Exception as e:
            raise ValueError("出图需要 Pillow：pip install pillow（%s）" % e)
        topics = [t for t in load_topics() if t.get("page_id")]
        if not topics:
            raise ValueError("还没有任何主题")
        rows = monitor.rows_from_history(topics, monitor.load_history())
        last = max([r["ts"] for r in rows if r.get("ts")] or [0])
        st = monitor.ts_label(last, full=True) if last else monitor.now_label()
        try:
            paths = charts_mod.render_charts(rows, st, HERE, only=cat)
        except Exception as e:
            raise ValueError("出图失败：%s: %s" % (type(e).__name__, e))
        if not paths:
            raise ValueError("没有可出的图：还没有主题算得出 24 小时增量"
                             "（新主题要等几轮采集；11-06 起还要攒够 23 小时才上图）")
        return {"ok": True, "pngs": [os.path.basename(p) for p in paths],
                "msg": "已生成 %d 张图：%s" % (len(paths),
                                             "、".join(os.path.basename(p) for p in paths))}
