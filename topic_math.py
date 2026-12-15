#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dsp平台 / note平台共用的增量与格式化口径（纯标准库，零依赖）。

两个采集脚本的 delta_*、环比、格式化原本是两份逐行同构的实现，改口径时靠
「记得两处一起改」。2026-11-11 抽到这里，monitor.py / note_monitor.py 只保留
薄包装；对外函数名、返回结构、阈值行为都不变。

两端的差异用参数表达，不在这里写死：
  · 「自动采集点优先」由调用方传 auto_filter（dsp平台分钟位 1–8，note平台 0–10）
  · 23 小时出图下界由调用方传 min_span（两端各有生效日宽限）
  · 讨论数/参与人数都读快照第三列，缺值时跳过；note平台多一个 fmt_yi

快照约定：升序数组，至少 [ts, 主指标]；第三列可为 None（网页兜底/抓取失败）。
"""
from datetime import datetime, timedelta, timezone

DAY = 86400
CST = timezone(timedelta(hours=8))   # 北京时间：Actions 里 time.localtime() 是 UTC


# ---------------------------------------------------------------- 自动采集判据

def is_auto_ts(snap, minute_lo, minute_hi):
    """这条快照是不是「自动采集」（云端轮次）产生的。

    采集时在快照第 4 列写入来源标记（1=云端 / 0=本机），判定优先用它；
    老快照没有标记，退回分钟位判据（两端窗口不同，由调用方传）。
    """
    if isinstance(snap, (list, tuple)):
        if len(snap) > 3 and snap[3] is not None:
            return bool(snap[3])
        ts = snap[0]
    else:
        ts = snap
    return minute_lo <= datetime.fromtimestamp(ts, CST).minute <= minute_hi


def auto_snaps(snaps, minute_lo, minute_hi, enabled=True):
    """只留自动采集的快照（顺序原样返回）；enabled=False 时原样返回。

    用途只有「挑基准」：端点（最新那条）不过滤 —— 手动「取一次」刚抓到的数据
    必须进增量，否则页面上的「近 24 小时」会拿一两小时前的数当「现在」。
    """
    if not enabled:
        return snaps
    return [s for s in snaps if is_auto_ts(s, minute_lo, minute_hi)]


# ---------------------------------------------------------------- 快照落库

def append_snapshot(snaps, ts, val, extra, min_gap, cloud, hour_bucket=False):
    """追加一条快照，统一落库口径：[时间, 主指标, 次指标, 来源标记]。

    同一来源且 min_gap 秒内：
      · hour_bucket=True 且落在同一整点 → **保留先到的正点快照，后来的重试直接丢弃**；
      · 其他情况 → 覆盖上一条（控制台手抖连点只留最后一次）。

    两个例外不覆盖：
      · 上一条没有来源标记（老快照）→ 分不清来源，宁可多一条；
      · 来源不同（本机「取一次」撞上刚拉下来的云端点）→ 手动点的分钟位是随机的，
        绝不能把云端基准顶掉，否则 24 小时增量直接少一档。
    跨整点（hour_bucket=True）一定追加，哪怕只隔 26 分钟。

    2026-11-29 的事故：16:01 成功后 16:35 又重试一轮，旧逻辑用 16:35 覆盖了
    16:01；17:01 又被 17:45 覆盖，最后 16、17 两个整点全空，PWA 看起来
    「没数据」但 Actions 全绿。正点是主数据，重试只补失败主题，不能改时间戳。

    cloud=True 写标记 1（云端轮次），False 写 0（本机）；主路 monitor.collect 与
    两个控制台的「取一次」都走这里，四列口径只有这一处。
    """
    mark = 1 if cloud else 0
    last = snaps[-1] if snaps else None
    same_src = (last is not None and len(last) > 3 and last[3] is not None
                and bool(last[3]) == bool(mark))
    if last is not None and ts - last[0] < min_gap and same_src:
        if hour_bucket:
            if ts // 3600 == last[0] // 3600:
                return snaps                # 同一整点的重试：保留正点第一条
            snaps.append([ts, val, extra, mark])   # 跨整点：一定追加
        else:
            snaps[-1] = [ts, val, extra, mark]
    else:
        snaps.append([ts, val, extra, mark])
    return snaps


# ---------------------------------------------------------------- 基准挑选

def nearest_snap(snaps, cutoff, need_value=False):
    """距 cutoff 最近的一条快照；同样近时取更早的那条（snaps 升序，先到先得）。

    24 小时前的那一刻几乎没有正好落在快照上（每小时一条，还会被 Actions 排队推歪）。
    只往前找会拿到 1–2 小时以外的旧点；两端都看，取最近的。
    """
    best, best_d = None, None
    for s in snaps:
        if need_value and (len(s) < 3 or s[2] is None):
            continue
        d = abs(s[0] - cutoff)
        if best_d is None or d < best_d:
            best, best_d = s, d
    return best


def pick_base(snaps, cutoff, need_value=False, auto_filter=None):
    """挑「24 小时前」那条基准快照。

    优先用**自动采集**的点：时刻规整，今天 22:01 对昨天 22:01，不会被手动点带歪。
    但如果自动点离 cutoff 超过半小时、而旁边正好有一条手动点更近，就用手动点 ——
    少算半小时，比多算两小时更接近「24 小时」。
    """
    auto = nearest_snap(auto_filter(snaps) if auto_filter else snaps,
                        cutoff, need_value)
    any_snap = nearest_snap(snaps, cutoff, need_value)
    if any_snap is None:
        return auto
    if auto is None:
        return any_snap
    if abs(any_snap[0] - cutoff) < abs(auto[0] - cutoff) - 30 * 60:
        return any_snap
    return auto


# ---------------------------------------------------------------- 增量核心

def delta_before(snaps, seconds, auto_filter=None):
    """返回 (增量, 实际跨度小时, 基准快照时间戳)。

    端点取**最新一条快照，不看它是不是自动采集**：手动「取一次」刚抓到的数据
    必须进来，否则会拿一两小时前的数当「现在」，图和列表对不上。
    基准见 pick_base：优先自动点，离得太远才用更近的手动点。
    """
    if len(snaps) < 2:
        return None, None, None
    latest = snaps[-1]
    prev = pick_base(snaps, latest[0] - seconds, auto_filter=auto_filter)
    if prev is None or prev[0] >= latest[0]:
        return None, None, None
    return latest[1] - prev[1], (latest[0] - prev[0]) / 3600.0, prev[0]


def delta_window(snaps, seconds, lo, hi, strict=True, auto_filter=None):
    """24 小时这一类增量（跨度窗口 lo~hi 小时）。

    **下界 lo 始终生效**，由调用方按路径给值：出图/报表（strict=True）传
    23 小时，页面（strict=False）传 0。7 天 / 30 天档也用 lo 表达
    「不足 6 天不算 7 天」这类语义。

    **上界 hi 由 strict 决定**：
      strict=True（出图/报表）—— 历史断档时基准会退到很多天前，算出来的是
      几十天的累计，数字看着合理其实是错的，宁缺勿错直接作废。
      strict=False（页面）—— 跨度超出上界也如实返回增量与真实跨度，
      由页面把跨度标注出来。

    返回 (增量, 实际跨度小时, 基准快照时间戳)。
    """
    v, span, base = delta_before(snaps, seconds, auto_filter)
    if v is None or span is None:
        return None, span, None
    if span < lo:
        return None, span, None
    if strict and span > hi:
        return None, span, None
    return v, span, base


def prev_day_delta(snaps, base_ts, auto_filter=None):
    """以「今天 24h 窗口的基准快照」为终点，再往前取 24h，得到昨天的 24h 增量。

    拿 base_ts 当终点两个窗口才真的接得上；另起一套「48 小时前」的基准，
    在漏采时会和今天那段错位。返回 (昨日增量, 昨日窗口跨度小时)。
    """
    if base_ts is None:
        return None, None
    prev = [s for s in snaps if s[0] <= base_ts]
    v, span, _ = delta_window(prev, DAY, 0, 30, strict=False,
                              auto_filter=auto_filter)
    return v, span


def qoq_of(d1, span1, d1_prev, span_prev,
           span_lo=18.0, span_hi=30.0, min_prev=10000):
    """列表页环比：返回 (百分比, 涨跌量)；数据不够干净就 (None, None)。

    三道闸：两个窗口跨度都要落在 18–30 小时、两个增量都得真带数、
    昨日增量不能小到让百分比失真。分母取绝对值 —— 昨天是负数时，
    用原值当分母会把涨跌符号弄反。
    """
    if d1 is None or d1_prev is None or span1 is None or span_prev is None:
        return None, None
    if not (span_lo <= span1 <= span_hi and span_lo <= span_prev <= span_hi):
        return None, None
    if abs(d1_prev) < min_prev:
        return None, None
    delta = d1 - d1_prev
    return delta / abs(d1_prev) * 100.0, delta


def prev_window_delta(snaps, base_ts, seconds, lo, hi, strict=False,
                      auto_filter=None):
    """以某个增量的基准快照为终点，再往前取同一窗口。

    1h / 12h 的环比需要两段首尾相接的窗口；24h 走 prev_day_delta
    （那里还有一条历史注释和测试依赖，不动）。base_ts 为空时直接返回空。
    """
    if base_ts is None:
        return None, None
    prev = [s for s in snaps if s[0] <= base_ts]
    v, span, _ = delta_window(prev, seconds, lo, hi, strict=strict,
                              auto_filter=auto_filter)
    return v, span


def short_move(snaps, auto_filter=None, qoq=300.0, min_delta=1e6, min_prev=10000,
               span_lo=0.75, span_hi=1.5):
    """最近一小时的「短时异动」：1h 环比够大，且绝对增量也够看。

    这是异常分析的补充，不是替换：
      · 不要求当天已经攒够 6 个区间，上午只有 4~5 段时也能用；
      · 只看最近两个首尾相接的 1h 窗口，抓「突然脉冲」；
      · 必须同时满足 qoq ≥ 300%（默认）和本小时增量 ≥ min_delta，
        避免上一小时只有几千播放量时把百分比放大成假信号；
      · 上一小时增量 <1 万直接作废，百分比没有意义。

    auto_filter 由调用方按平台传（dsp平台分钟位 1–8 / note平台 0–10）；
    note平台量级小，调用方把 min_delta 降到 10 万。

    返回 {start, end, hours, delta, prev, prev_hours, qoq, qoq_delta, kind="short"}；
    不满足阈值返回 None。
    """
    auto = auto_filter(snaps) if auto_filter else snaps
    if len(auto) < 2:
        return None
    # 已经过滤过自动点，传一个恒等过滤器，避免 delta_window 再过滤一遍。
    keep = lambda _snaps: auto  # noqa: E731
    h1, span1, base_ts = delta_window(auto, 3600, span_lo, span_hi,
                                      strict=True, auto_filter=keep)
    if h1 is None or span1 is None or base_ts is None:
        return None
    h1_prev, span_prev = prev_window_delta(auto, base_ts, 3600, span_lo, span_hi,
                                           strict=True, auto_filter=keep)
    q, qd = qoq_of(h1, span1, h1_prev, span_prev,
                   span_lo=span_lo, span_hi=span_hi, min_prev=min_prev)
    if q is None or q < qoq or h1 < min_delta:
        return None
    return {
        "start": base_ts,
        "end": auto[-1][0],
        "hours": round(span1, 1),
        "delta": int(h1),
        "prev": int(h1_prev),
        "prev_hours": round(span_prev, 1) if span_prev is not None else None,
        "qoq": round(q, 1),
        "qoq_delta": int(qd),
        "kind": "short",
    }


def aligned_window_pair(snaps, hours, end_ts=None, tol_h=None):
    """出图专用：任意长度窗口，终点取最新快照（或最接近 end_ts 的一条），
    基准取「终点 − hours 小时」最接近的一条。

    2026-11-29 用户要「灵活自定义时间」后加：出图工作台的分类图可以出
    近 1/6/12/48 小时、或自选起止，都走这一条；hours=24、end_ts=None 时
    与 aligned_day_pair 完全等价（默认那张图数字不变）。

    tol_h 默认按窗口长度取 25%（0.5–3 小时）：短窗口的容差必须收紧，否则
    6 小时的窗口会退成 9 小时，数字就是另一个口径了。
    """
    if not snaps:
        return None
    if tol_h is None:
        tol_h = max(0.5, min(3.0, hours * 0.25))
    if end_ts is None:
        end = snaps[-1]
    else:
        end = min(snaps, key=lambda s: abs(s[0] - end_ts))
        if abs(end[0] - end_ts) > tol_h * 3600:
            return None
    target = end[0] - hours * 3600
    best = min(snaps, key=lambda s: abs(s[0] - target))
    if abs(best[0] - target) > tol_h * 3600 or best[0] >= end[0]:
        return None
    return best, end


def aligned_day_pair(snaps, tol_h=3, end_ts=None):
    """出图专用：终点取最新快照，基准取「终点 − 24 小时」最接近的一条。

    这样图上永远是最新一轮数据，跨度≈24 小时、如实显示（23–25 小时都算正常）。
    基准找不到（首个快照晚于 21 小时前）返回 None，该主题不上图。

    end_ts 给了就改成「终点取最接近 end_ts 的那条」——出图工作台补历史某一天
    （D 00:00 → D+1 00:00 那一版）时把终点锚到 D+1 00:00 用；不给仍是老口径。
    """
    return aligned_window_pair(snaps, 24, end_ts=end_ts, tol_h=tol_h)


# ---------------------------------------------------------------- 分档包装

def delta_day(snaps, hours=24, strict=True, min_span=0, auto_filter=None):
    """24 小时增量。strict=True 时下界走 min_span（23 小时），页面不设下界。"""
    lo = min_span if strict else 0
    return delta_window(snaps, hours * 3600, lo, hours * 1.25,
                        strict=strict, auto_filter=auto_filter)


def delta_half(snaps, strict=True, auto_filter=None):
    """12 小时增量。窗口 9~15 小时（与 delta_day 的 ±25% 同比例）。"""
    lo = 9 if strict else 0
    return delta_window(snaps, 12 * 3600, lo, 15,
                        strict=strict, auto_filter=auto_filter)


def delta_third(snaps, hours=24, lo=0, hi=30, strict=True, min_span=0,
                floor_all=True, auto_filter=None):
    """第三列指标（dsp平台参与人数 / note平台讨论数）的增量。

    不能复用 delta_before：第三列可能是 null（网页兜底/抓取失败那一轮），
    而 delta_before 只看时间不看列。这里要求**两端都真带数**，任何一端缺就作废。

    floor_all=True（dsp平台）：strict 时一律抬到 min_span；
    floor_all=False（note平台）：只有 hours >= 24 才抬到 min_span，
    12 小时窗口**不吃** 23 小时地板（否则会被整个打死成「+0」）。
    """
    if strict and (floor_all or hours >= 24):
        lo = max(lo, min_span)
    if len(snaps) < 2:
        return None, None, None
    latest = snaps[-1]
    if len(latest) < 3 or latest[2] is None:
        return None, None, None
    prev = pick_base(snaps, latest[0] - hours * 3600, need_value=True,
                     auto_filter=auto_filter)
    if prev is None or prev[0] >= latest[0]:
        return None, None, None
    span = (latest[0] - prev[0]) / 3600.0
    if span < lo:
        return None, span, None
    if strict and span > hi:
        return None, span, None
    return latest[2] - prev[2], span, prev[0]


# ---------------------------------------------------------------- 格式化

def fmt_wan(v):
    """增量折成「万」：124000000 -> '12,400万'。"""
    n = abs(v) / 1e4
    if n == 0:
        return "0万"
    s = ("{:,.1f}" if n < 10 else "{:,.0f}").format(n)
    return s + "万"


def fmt_yi(v):
    """≥1 亿用「亿」，不足 1 亿退回「万」：3123700000 -> '31.24亿'。"""
    n = float(v or 0)
    if abs(n) < 1e8:
        return fmt_wan(n)
    s = ("%.2f" % (n / 1e8)).rstrip("0").rstrip(".")
    return s + "亿"


def fmt_period(v):
    """时段增量 → '+1,240万'"""
    if v is None:
        return "—"
    return ("+" if v >= 0 else "-") + fmt_wan(v)


def span_txt(h):
    """跨度写成人话：0.4 -> '24 分'，4.2 -> '4.2 小时'。"""
    if h is None:
        return ""
    return ("%.0f 分" % (h * 60)) if h < 1 else ("%.1f 小时" % h)


def delta_note(span):
    """正常是 24 小时基准，偏了就标在数字后面，免得把半周的量当成一天。"""
    return "（%s）" % span_txt(span) if span and abs(span - 24) > 2 else ""


def fmt_people(v):
    """第三列增量：不到一万按个位写，一万以上再折「万」，保留符号。

    播放量动辄几千万，用「万」才看得懂；参与人数一天可能只涨几千，
    拿同一把尺子会写成「+0.1 万」，等于把信息丢了。
    """
    if v is None:
        return "—"
    a = abs(v)
    sign = "+" if v >= 0 else "-"
    if a < 1e4:
        return "%s%s" % (sign, "{:,}".format(int(round(a))))
    n = a / 1e4
    return "%s%s万" % (sign, ("%.1f" % n).rstrip("0").rstrip("."))


def ts_label(ts, full=False):
    """时间戳 → 'MM-DD HH:MM'（北京时间）；full=True 带年份"""
    fmt = "%Y-%m-%d %H:%M" if full else "%m-%d %H:%M"
    return datetime.fromtimestamp(ts, CST).strftime(fmt)


def now_label():
    """当前时刻的 'YYYY-MM-DD HH:MM'（北京时间）"""
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M")
