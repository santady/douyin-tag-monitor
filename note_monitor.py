#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""note平台主题监控 · 定时抓取 + 增量报表（纯标准库，零依赖）

抓的是note平台的**主题**，两个数：
    浏览量（view_num）  —— 这个主题下所有笔记被看了多少次
    笔记数（discuss_num）—— 主题下的笔记数量（note平台 App 另有「讨论」= 参与人数，公开接口拿不到）

接口（免登录，实测 2026-11-03 可用）：
    POST https://www.xiaohongshu.com/web_api/sns/v3/page/topic
    body {"page_id": "<24 位小写 hex>"}
    → data.page_info {view_num, discuss_num, name}

主题页 HTML 整站要登录（302 跳 error_code=300011，连 /explore 也一样），
**只有这个接口不用登录**，而且数值精确到个位（不是「1.2 万」那种糊数）。

产物（都由 workflow 提交回仓库，实现持久化）：
    history.json.gz   每次抓取的快照 [时间, 浏览量, 笔记数]（gzip）
    report.md         最新一次的可读报表

用法：
    python monitor.py                     # 抓一轮，写 history 与 report
    python monitor.py --charts            # 抓一轮并出榜单图 chart_<分类>.png（需要 Pillow）
    python monitor.py --dry-run           # 只抓不落盘，用来验证配置
    python monitor.py --add <链接/ID> [--name 名字] [--category 分类]
    python monitor.py --list              # 列出当前主题

本地控制台（看趋势、加删主题、一键出图）：
    python server.py                      # 打开 http://127.0.0.1:8899（双平台统一入口）

环境变量：
    REQ_GAP     可选，两次请求之间的最小间隔秒数，默认 0.15
    CONCURRENCY 可选，并发线程数，默认 6
    AUTO_ONLY   可选，1（默认）= 增量只认「自动采集」的快照，0 = 全用
"""
import argparse
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import common
import fetch_core as fc
import topic_math

HERE = os.path.dirname(os.path.abspath(__file__))

# 展示口径：讨论数（App 网关）优先，覆盖不足退回笔记数。缺模块时全部退回笔记数。
try:
    import note_metric
except Exception:                                    # noqa: BLE001
    note_metric = None
TOPICS_FILE = os.path.join(HERE, "xhs_topics.json")
HISTORY_GZ = os.path.join(HERE, "xhs_history.json.gz")
_TOPICS_LOCK = threading.Lock()
REPORT_FILE = os.path.join(HERE, "xhs_report.md")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
API_TOPIC = "https://www.xiaohongshu.com/web_api/sns/v3/page/topic"

DAY = 86400
CST = timezone(timedelta(hours=8))   # 北京时间：Actions 里 time.localtime() 是 UTC，别用
KEEP_DAYS = 15                       # 当前数据只留 15 天；更老的在数据仓库 archive/ 全量归档
MIN_GAP = 45 * 60                    # 同一主题两条快照的最小间隔，不够就覆盖上一条
CHART_MIN_SPAN = 23                  # 出图/报表（strict=True）的最小跨度：不足 23 小时不上图
# 门槛生效日：note平台 2026-11-04 01:00 才有第一轮全量快照，之前就收紧会让
# 整个榜单空转到 11-05 深夜。所以 2026-11-06 0 点前出图不设下界 ——
# 「昨天 1 点起有数据」的主题先上图（跨度照实画在图上），之后自动恢复 23 小时筛选。
CHART_MIN_SPAN_FROM = datetime(2026, 11, 6, 1, 0, tzinfo=CST)   # 宽限到明天凌晨 1 点（用户要求）


def _chart_min_span():
    """出图下界：生效日之前放开为 0，之后是 CHART_MIN_SPAN（23 小时）"""
    return CHART_MIN_SPAN if datetime.now(CST) >= CHART_MIN_SPAN_FROM else 0

# 「自动采集」判据：快照时刻的**分钟位**落在 0–10 分。
# 云端 cron 在整点后触发（Actions 排队会推到 :02/:05），手动跑的时刻随机 ——
# 手动点混进增量里会让曲线出现毫无意义的锯齿。
# 分钟位在整小时时区偏移下不变，所以这里用 CST 的 minute 与云端判定天然一致。
#
# 2026-11-04 把窗口从 1–8 放宽到 0–10：
#   下界含 0，是为了接住整点那一轮（实测 11-04 01:00:09 是首个全量轮次，
#     分钟位 0 原来被整轮剔除，24 小时增量只能退到更晚的基准）；
#   上界放到 10，是因为 Actions 排队 + 前置步骤能把落点推到 :07~:09，
#     留两分钟余量，免得明明采到了却被当成手动点丢掉。
# 代价：分钟位恰好落在 0–10 的手动采集会被算作自动点。前端保留「含手动采集」
# 开关，AUTO_ONLY=0 也可完全关闭这条判据（`auto_snaps` 原样返回）。
AUTO_MIN_LO, AUTO_MIN_HI = 0, 10
AUTO_ONLY = os.environ.get("AUTO_ONLY", "1") != "0"

REQ_GAP = float(os.environ.get("REQ_GAP", "0.15"))
CONCURRENCY = int(os.environ.get("CONCURRENCY", "6"))

# 2026-12-02：与dsp平台共用 fetch_core 的自适应限流。note平台对密集请求更敏感
# （461/空响应），所以基线 0.15s、被限流时翻倍，上限默认 1.2s。
_THROTTLE = fc.AdaptiveThrottle(
    REQ_GAP,
    max_gap=float(os.environ.get("MAX_GAP", "0") or 0) or REQ_GAP * 8,
    enabled=os.environ.get("ADAPTIVE_THROTTLE", "1") != "0",
)
_auth_warned = [False]


def _get(url, data=None, referer=None, extra=None, timeout=20, tries=2):
    """HTTP 请求：有 data 就是 POST，没有就是 GET。失败重试 tries 次。

    传输层走 fetch_core（curl_cffi 的 Chrome 指纹优先，装不上回退 urllib），
    限流/登录失效由分类结果回馈给自适应闸门；节流在这里统一做一次。"""
    headers = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if referer:
        headers["Referer"] = referer
    if extra:
        headers.update(extra)
    text, _outcome, _status = fc.fetch(
        url, headers=headers, data=data, timeout=timeout, tries=tries,
        throttle=_THROTTLE, tag="xhs",
    )
    return text


def throttle(gap=None):
    """兼容旧签名：不传 gap 走自适应；传 gap 是固定间隔（不吃自适应状态）。

    note平台对短时间内的密集请求会直接 461/空响应，宁可慢也别被封。
    """
    _THROTTLE.wait(gap)


# ---------------------------------------------------------------- 抓取

def fetch_topic(page_id):
    """抓一个主题：返回 (浏览量, 官方名, 笔记数)，失败时对应项为 None。

    接口对**不存在的 page_id** 返回 success=false（不是 404），
    这种情况返回 (None, None, None)，交给上层标记成「抓取失败」。

    2026-11-12：200 但空的**软失败**原地重试一次。章若楠 18:01 那轮就是这种
    （报表只写「抓取失败」，现场重抓 6 次全成功），原来 success=false 直接放弃，
    一轮就丢一个点。只重试空结果；名字不符的 warn 仍由 collect 处理。
    """
    body = json.dumps({"page_id": str(page_id)}).encode("utf-8")
    name_hint = None
    for attempt in range(2):
        raw = _get(API_TOPIC, data=body, timeout=20,
                   referer="https://www.xiaohongshu.com/",
                   extra={"Content-Type": "application/json;charset=UTF-8",
                          "Origin": "https://www.xiaohongshu.com"})
        try:
            payload = json.loads(raw)
        except Exception:
            payload = None
        info = ((payload or {}).get("data") or {}).get("page_info") or {}
        view = info.get("view_num")
        if payload and payload.get("success") and isinstance(view, (int, float)) and view > 0:
            discuss = info.get("discuss_num")
            users = int(discuss) if isinstance(discuss, (int, float)) and discuss > 0 else None
            return int(view), info.get("name") or None, users
        name_hint = info.get("name") or name_hint
        # -100 = 登录态失效。这不是「这条主题没数据」，重试也不会好，
        # 而且会伪装成全员抓取失败；明说一句，让人去换 cookie。
        if isinstance((payload or {}).get("code"), int) and payload.get("code") == -100:
            _THROTTLE.report(fc.AUTH, 0)
            if not _auth_warned[0]:
                print("note平台 Cookie 已过期（code=-100）：整轮数据都会失败，"
                      "请更新 ~/.xhs_cookie（浏览器 F12 复制 api/sns 请求的 Cookie）")
                _auth_warned[0] = True
            return None, name_hint, None
        if attempt == 0:
            print("!! %s 空响应，重试一次：%r" % (page_id, (raw or "")[:120]))
            time.sleep(1.2)
    return None, name_hint, None


def parse_page_id(raw):
    """从「裸 page_id / 主题页链接 / App 分享文案」里抠出 24 位 page_id。

    认识的形态：
        https://www.xiaohongshu.com/topic/normal/<24 hex>   ← 2026-11 起的 App 分享链接
        https://www.xiaohongshu.com/page/topics/<24 hex>    ← 老主题页链接
        xhsdiscover://page/topics/<24 hex>
        xhsdiscover://sns-discover/topic/normal?...id=<24 hex>
        xhsdiscover://post?...ids=<24 hex>                  （ids 常被 URL 编码）
        {"ids":"<24 hex>"}                                  （解码后的 JSON 片段）
        <24 hex>                                            （直接粘 ID）

    新的 App 分享链接长这样：路径里带 id，`rn_deeplink` 参数里还**双层 URL 编码**
    了同一个 id 和主题名 —— 所以逐层解码后再找，别只解一次。
    """
    s = str(raw or "").strip()
    if not s:
        return ""

    # 逐层解码：App 分享链接的 rn_deeplink 是双层编码，id 与主题名都藏在里面
    layers = [s]
    for _ in range(2):
        nxt = urllib.parse.unquote(layers[-1])
        if nxt == layers[-1]:
            break
        layers.append(nxt)

    pats = (
        r"page/topics/([0-9a-fA-F]{24})",     # 老主题页
        r"topic/normal/([0-9a-fA-F]{24})",    # 新主题页（/topic/normal/<id>）
        r"[?&]ids=([0-9a-fA-F]{24})",         # App 分享文案里的 ids=
        r"[?&]id=([0-9a-fA-F]{24})",          # deeplink 里的 id=（注意别误吃 appuid=/share_id=）
        r'"ids"\s*:\s*"([0-9a-fA-F]{24})"',   # 解码后的 JSON 片段
    )
    for text in layers:
        for pat in pats:
            m = re.search(pat, text)
            if m:
                return m.group(1).lower()

    last = layers[-1].strip()
    if re.fullmatch(r"[0-9a-fA-F]{24}", last):
        return last.lower()
    return ""


# ---------------------------------------------------------------- 增量

CLOUD_RUN = os.environ.get("GITHUB_ACTIONS") == "true"


def is_auto_ts(snap):
    """快照是否「自动采集」。第 4 列来源标记优先；老快照退回分钟位 0–10。

    dsp平台的窗口是 1–8，两端不是同一个窗口；见 topic_math.is_auto_ts。
    """
    return topic_math.is_auto_ts(snap, AUTO_MIN_LO, AUTO_MIN_HI)


def auto_snaps(snaps):
    """只留自动采集的快照；AUTO_ONLY=0 时原样返回。

    用途只有**挑基准**；端点（最新那条）不归它管。
    """
    return topic_math.auto_snaps(snaps, AUTO_MIN_LO, AUTO_MIN_HI,
                                 enabled=AUTO_ONLY)


def delta_window(snaps, seconds, lo, hi, strict=True, auto_filter=None):
    """24 小时这一类增量（窗口 lo~hi）；strict=True 时超上界作废。

    下界 lo 始终生效，页面路径传 0；见 topic_math.delta_window。
    """
    return topic_math.delta_window(snaps, seconds, lo, hi, strict=strict,
                                   auto_filter=auto_snaps if auto_filter is None else auto_filter)


# ---------------------------------------------------------------- 列表页「环比」
# 实现已收到 topic_math.prev_window_delta / qoq_of / short_move（2026-11-15），
# 与 monitor.py 的同名函数不再是两份逐行副本；改口径只改 topic_math 一处。
# 两端仍各自保留 QOQ_* 默认值（当前都是 18–30 小时、前窗 ≥1 万）。
QOQ_SPAN_LO, QOQ_SPAN_HI = 18.0, 30.0
QOQ_MIN_PREV = 10000
METRIC_QOQ_MIN_PREV = 1       # 参与人数/App 讨论量的绝对增量很小，不能套用播放量的 1 万门槛


def prev_day_delta(snaps, base_ts, auto_filter=None):
    """以今天 24h 窗口的基准快照为终点，再往前取 24h，得到昨天的 24h 增量。"""
    return topic_math.prev_day_delta(snaps, base_ts,
                                     auto_filter=auto_snaps if auto_filter is None else auto_filter)


def prev_window_delta(snaps, base_ts, seconds, lo, hi, strict=False, auto_filter=None):
    """以某个增量的基准快照为终点，再往前取同一窗口（实现见 topic_math）。"""
    return topic_math.prev_window_delta(
        snaps, base_ts, seconds, lo, hi, strict=strict,
        auto_filter=auto_snaps if auto_filter is None else auto_filter)


def qoq_of(d1, span1, d1_prev, span_prev,
           span_lo=None, span_hi=None, min_prev=None):
    """返回 (环比百分比, 涨跌量)；默认 18–30 小时、前窗 ≥1 万的口径。"""
    return topic_math.qoq_of(
        d1, span1, d1_prev, span_prev,
        QOQ_SPAN_LO if span_lo is None else span_lo,
        QOQ_SPAN_HI if span_hi is None else span_hi,
        QOQ_MIN_PREV if min_prev is None else min_prev)


def metric_windows(snaps):
    """一串 (ts, value) 快照的 1h/24h/7d 增量与环比，供 App 讨论使用。"""
    empty = {"h1": None, "h1qoq": None, "d1": None, "qoq": None, "d7": None, "d7qoq": None}
    if not snaps:
        return empty
    keep = lambda points: points  # noqa: E731 — 已经是单一指标序列，不再过滤来源
    d1, s1, base1 = delta_window(snaps, DAY, 0, 30, strict=False, auto_filter=keep)
    d1p, s1p = prev_window_delta(snaps, base1, DAY, 0, 30, strict=False, auto_filter=keep)
    qoq, _ = qoq_of(d1, s1, d1p, s1p, min_prev=METRIC_QOQ_MIN_PREV)
    h1, s1h, base1h = delta_window(snaps, 3600, 0.75, 1.5, strict=True, auto_filter=keep)
    h1p, s1hp = prev_window_delta(snaps, base1h, 3600, 0.75, 1.5, strict=True,
                                  auto_filter=keep)
    h1qoq, _ = qoq_of(h1, s1h, h1p, s1hp, span_lo=0.75, span_hi=1.5,
                      min_prev=METRIC_QOQ_MIN_PREV)
    d7, s7, base7 = delta_window(snaps, 7 * DAY, 144, 216, strict=False, auto_filter=keep)
    d7p, s7p = prev_window_delta(snaps, base7, 7 * DAY, 144, 216, strict=False,
                                 auto_filter=keep)
    d7qoq, _ = qoq_of(d7, s7, d7p, s7p, span_lo=144, span_hi=216,
                      min_prev=METRIC_QOQ_MIN_PREV)
    return {
        "h1": h1, "h1qoq": round(h1qoq, 1) if h1qoq is not None else None,
        "d1": d1, "qoq": round(qoq, 1) if qoq is not None else None,
        "d7": d7, "d7qoq": round(d7qoq, 1) if d7qoq is not None else None,
    }


def short_move(snaps, qoq=300.0, min_delta=100000, min_prev=10000,
               span_lo=0.75, span_hi=1.5):
    """最近一小时的短时异动；阈值与判据见 topic_math.short_move。

    note平台默认绝对量门槛 10 万（dsp平台 100 万）。
    """
    return topic_math.short_move(snaps, auto_filter=auto_snaps,
                                 qoq=qoq, min_delta=min_delta, min_prev=min_prev,
                                 span_lo=span_lo, span_hi=span_hi)


def aligned_window_pair(snaps, hours, end_ts=None, tol_h=None):
    """出图专用：任意长度窗口（近 N 小时 / 自选起止），见 topic_math。"""
    return topic_math.aligned_window_pair(snaps, hours, end_ts=end_ts, tol_h=tol_h)


def aligned_day_pair(snaps, tol_h=3, end_ts=None):
    """出图专用：终点取最新快照（给了 end_ts 取最接近它的那条），
    基准取「终点 − 24 小时」最接近的一条。"""
    return topic_math.aligned_day_pair(snaps, tol_h=tol_h, end_ts=end_ts)


def delta_day(snaps, hours=24, strict=True, auto_filter=None):
    """24 小时增量。strict=True 时下界走 _chart_min_span()，页面不设下界。"""
    return topic_math.delta_day(snaps, hours, strict=strict,
                                min_span=_chart_min_span(),
                                auto_filter=auto_snaps if auto_filter is None else auto_filter)


def delta_half(snaps, strict=True, auto_filter=None):
    """12 小时增量。窗口 9~15 小时（与 delta_day 的 ±25% 同比例）。"""
    return topic_math.delta_half(snaps, strict=strict,
                                 auto_filter=auto_snaps if auto_filter is None else auto_filter)


def delta_discuss(snaps, hours=24, lo=0, hi=30, strict=True, auto_filter=None):
    """笔记数的近 24 小时新增，返回 (增量, 实际跨度小时, 基准时间戳)。

    要求两端都真带笔记数；12 小时窗口不吃 23 小时地板（floor_all=False），
    否则会被整个打死成「+0」。见 topic_math.delta_third。
    """
    return topic_math.delta_third(snaps, hours, lo, hi, strict=strict,
                                  min_span=_chart_min_span(), floor_all=False,
                                  auto_filter=auto_snaps if auto_filter is None else auto_filter)


# ---------------------------------------------------------------- 格式化

fmt_wan = topic_math.fmt_wan


fmt_yi = topic_math.fmt_yi


fmt_period = topic_math.fmt_period


span_txt = topic_math.span_txt


delta_note = topic_math.delta_note


fmt_people = topic_math.fmt_people


ts_label = topic_math.ts_label


now_label = topic_math.now_label


# ---------------------------------------------------------------- 采集

def _fail_row(name, pid, cat, cats, warn):
    """单主题失败的统一行形状。

    以前 `collect` 只在「接口返回空值」时落失败行；一旦 `_get` 抛网络异常，
    整个 ex.map 会直接抛出去，78 个主题一条都不写。现在异常也归到这里，
    失败主题只占一行，其余照常落盘（见 tools_note/selftest_collect.py）。
    """
    return {"name": name, "page_id": pid, "cat": cat, "cats": cats, "ok": False,
            "warn": warn, "views": None, "discusses": None,
            "d1": None, "du1": None, "d12": None, "du12": None,
            "span": None, "span12": None, "duspan12": None,
            "base_ts": None, "text": "—"}


def collect(topics, history, now):
    """并发抓取所有主题，返回 rows（history 原地更新）"""
    rows = [None] * len(topics)

    def work(i):
        t = topics[i]
        pid = str(t.get("page_id") or "").strip()
        name = t.get("name") or pid
        cat = t.get("category") or "未分类"
        cats = list(t.get("categories") or [cat])
        if not pid:
            rows[i] = _fail_row(name, None, cat, cats, "缺少 page_id")
            return
        try:
            views, page_name, discusses = fetch_topic(pid)
        except Exception as e:               # noqa: BLE001
            why = "%s: %s" % (type(e).__name__, str(e)[:120])
            print("!! %s（%s）抓取异常：%s" % (name, pid, why))
            rows[i] = _fail_row(name, pid, cat, cats, "抓取异常：" + why)
            return
        if page_name:
            name = page_name                 # 以官方主题名为准
        warn = ""
        stored = (t.get("name") or "").strip()
        if page_name and stored and page_name.strip() != stored:
            warn = "抓到的是「%s」，与库中名字不符，可能绑错主题" % page_name.strip()
        snaps = history.get(pid) or []
        if views is None:
            rows[i] = _fail_row(name, pid, cat, cats, warn or "抓取失败")
            return

        # 快照固定四列 [时间, 浏览量, 笔记数, 来源标记]。同一整点内的重试只保留
        # 正点第一条（不覆盖、不改时间戳），跨整点一定追加；不同来源不互顶。
        # 否则 16:35 会顶掉 16:01、17:45 顶掉 17:01，整点成片消失。
        # 口径见 topic_math.append_snapshot。
        topic_math.append_snapshot(snaps, now, views, discusses, MIN_GAP, CLOUD_RUN,
                                  hour_bucket=CLOUD_RUN)

        # 同一主题的四个窗口共用一份自动点过滤，别每个 delta 都重扫一遍 is_auto_ts
        auto = auto_snaps(snaps)
        auto_filter = lambda _snaps: auto  # noqa: E731
        d1, span, base_ts = delta_day(snaps, strict=False, auto_filter=auto_filter)   # 报表/推送用页面口径：不足 23h 也显示，跨度列已标注；出图仍由 charts 侧过滤
        du1, du_span, _ = delta_discuss(snaps, strict=False, auto_filter=auto_filter)
        d12, span12, _ = delta_half(snaps, auto_filter=auto_filter)
        du12, du_span12, _ = delta_discuss(snaps, hours=12, lo=9, hi=15,
                                           auto_filter=auto_filter)
        history[pid] = snaps
        rows[i] = {"name": name, "page_id": pid, "cat": cat, "cats": cats, "ok": True, "warn": warn,
                   "views": views, "discusses": discusses,
                   "d1": d1, "du1": du1, "span": span, "base_ts": base_ts,
                   "d12": d12, "du12": du12, "span12": span12, "duspan12": du_span12,
                   "text": fmt_wan(views) if views else "—"}

    if not topics:
        return []
    n = max(1, min(CONCURRENCY, len(topics)))
    with ThreadPoolExecutor(max_workers=n) as ex:
        list(ex.map(work, range(len(topics))))
    return [r for r in rows if r]


def rows_from_history(topics, history):
    """只用本地历史算行（**不联网**）：控制台、离线出图、离线预览共用这一份口径。

    与 collect() 的差别只有两处：不抓新值、不动 history。所以增量必须走
    同一套 delta_day / delta_discuss —— 控制台上看到的数和图上画的数才是同一个数。
    """
    rows = []
    for t in topics:
        pid = str(t.get("page_id") or "").strip()
        name = t.get("name") or pid
        cat = t.get("category") or "未分类"
        cats = list(t.get("categories") or [cat])
        snaps = sorted(history.get(pid) or [], key=lambda s: s[0])
        if not pid or not snaps:
            rows.append({"name": name, "page_id": pid, "cat": cat, "cats": cats, "ok": False,
                         "warn": "缺少 page_id" if not pid else "还没有任何快照",
                         "views": None, "discusses": None, "d1": None, "du1": None,
                         "d12": None, "du12": None, "span12": None, "duspan12": None,
                         "span": None, "duspan": None, "base_ts": None,
                         "ts": None, "n": 0, "text": "—"})
            continue
        latest = snaps[-1]
        views = latest[1]
        # 老快照只有两列；缺笔记数记 None（不知道），不是 0
        discusses = latest[2] if len(latest) > 2 else None
        auto = auto_snaps(snaps)                 # 四个窗口共用一份自动点过滤
        auto_filter = lambda _snaps: auto  # noqa: E731
        d1, span, base_ts = delta_day(snaps, auto_filter=auto_filter)
        du1, dusp, _ = delta_discuss(snaps, auto_filter=auto_filter)
        d12, span12, _ = delta_half(snaps, auto_filter=auto_filter)
        du12, duspan12, _ = delta_discuss(snaps, hours=12, lo=9, hi=15,
                                          auto_filter=auto_filter)
        rows.append({"name": name, "page_id": pid, "cat": cat, "cats": cats,
                     "ok": views is not None, "warn": "",
                     "views": views, "discusses": discusses,
                     "d1": d1, "du1": du1, "span": span, "duspan": dusp,
                     "d12": d12, "du12": du12, "span12": span12, "duspan12": duspan12,
                     "base_ts": base_ts, "ts": latest[0], "n": len(snaps),
                     "text": fmt_wan(views) if views else "—"})
    return rows


def load_history():
    """读历史快照（gzip）。不存在返回空；读坏的处置见 common.load_history。"""
    return common.load_history(HISTORY_GZ)


def save_history(history):
    """写 gzip（相同内容产生相同字节）；原子替换见 common.save_history。"""
    common.save_history(HISTORY_GZ, history)


def prune_history(history, topics, now):
    """清掉主题库里已经没有的键、以及超过 KEEP_DAYS 的快照。

    以前只在抓取成功的分支里裁剪，主题删掉后它的键再没人碰，会在历史里
    永久留着几十天的孤儿数据；某轮抓失败的主题也不会被裁。
    """
    live = {str(t.get("page_id")).strip() for t in topics if t.get("page_id")}
    # 同 monitor.py：主题库为空时裁剪 = 把整份历史清空并原子覆盖，不可回滚。
    if not live:
        print("!! 主题列表为空或没有有效 page_id，跳过本轮历史裁剪（保护历史）")
        return
    cutoff = now - KEEP_DAYS * DAY
    for pid in list(history):
        if pid not in live:
            history.pop(pid)
            continue
        snaps = [s for s in (history[pid] or [])
                 if isinstance(s, (list, tuple)) and s and s[0] >= cutoff]
        if snaps:
            history[pid] = snaps
        else:
            history.pop(pid)


# ---------------------------------------------------------------- 报表

def build_report(rows, stamp):
    """生成 report.md：全部主题一张表，按 24 小时浏览量降序（不按分类分组）"""
    ok = [r for r in rows if r["ok"]]
    bad = [r for r in rows if not r["ok"]]

    lines = ["# note平台主题监控", "",
             "最近抓取：%s（北京时间）" % stamp, ""]

    # 讨论数断流要在抬头明说：App 网关是唯一数据源，断流时本轮不落盘，
    # 讨论数列会停在上一轮的值。报表是讨论数/笔记数两列并排（2026-11-07 起），
    # 不能再说「按规则显示笔记数」——那是两列二选一时代的措辞。
    if note_metric:
        st = note_metric.read_status()
        if st and not st.get("ok"):
            lines += ["> **讨论数数据不可用（本轮断流）**：%s" % (st.get("reason") or "数据源失效"),
                      "> 讨论数列停在上一轮、不是最新值；笔记数列不受影响。",
                      "> 恢复办法见 README「精确讨论量（App 口径）」。",
                      ""]


    total_v = sum(r["views"] or 0 for r in ok)
    total_d = sum(r["discusses"] or 0 for r in ok)
    with_d1 = [r for r in ok if r.get("d1") is not None]
    d1_sum = sum(r["d1"] for r in with_d1) if with_d1 else None
    du1_sum = sum(r["du1"] for r in with_d1 if r.get("du1") is not None) if with_d1 else None
    with_d12 = [r for r in ok if r.get("d12") is not None]
    d12_sum = sum(r["d12"] for r in with_d12) if with_d12 else None
    du12_sum = sum(r["du12"] for r in with_d12 if r.get("du12") is not None) if with_d12 else None

    lines += ["| 指标 | 数值 |", "|---|---|",
              "| 监控主题 | %d 个（成功 %d） |" % (len(rows), len(ok)),
              "| 浏览量合计 | %s |" % fmt_yi(total_v),
              "| 笔记数合计 | %s |" % "{:,}".format(total_d)]
    if d12_sum is not None:
        lines.append("| 近 12 小时浏览量增量 | %s |" % fmt_period(d12_sum))
    if du12_sum is not None:
        lines.append("| 近 12 小时笔记数增量 | %s |" % fmt_people(du12_sum))
    if d1_sum is not None:
        lines.append("| 近 24 小时浏览量增量 | %s |" % fmt_period(d1_sum))
    if du1_sum is not None:
        lines.append("| 近 24 小时笔记数增量 | %s |" % fmt_people(du1_sum))
    lines.append("")

    # 分类分组不进报表（用户 2026-11-08 定：看报表不用显示分类），全部主题一张表，
    # 按 24 小时浏览量降序（口径与原组内排序一致）。
    rows_sorted = sorted(ok, key=lambda r: (-(r["d1"] if r.get("d1") is not None else -1), -r["views"]))

    # 讨论数的 App 轮次一次读出来，逐行复用，别在循环里反复读文件
    series = note_metric.app_series() if note_metric else {}

    lines += ["| 主题 | 浏览量 | 讨论数 | 笔记数 | 24 小时浏览量 | 24 小时讨论数 | 24 小时笔记数 | 跨度 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rows_sorted:        # 2026-11-07 起讨论数与笔记数两列一起显示，不再按口径二选一（导出图仍按规则取）。
        # 讨论数只认 App 网关（精确到个位）；H5 旧行在 note_metric.app_series 里已被排除。
        dm = (note_metric.discuss_row(r.get("page_id"), series)
              if note_metric else {"value": None, "delta": None, "reason": ""})
        v_txt = fmt_wan(dm["value"]) if dm.get("value") else (
            "—（%s）" % dm["reason"] if dm.get("reason") else "—")
        d_txt = fmt_period(dm["delta"]) if dm.get("delta") is not None else (
            "—（%s）" % dm["reason"] if dm.get("reason") else "—")
        # 增量基准不足/超过 24h 时标真实跨度（与dsp平台报表同款，2026-11-07 用户定）
        if dm.get("delta") is not None and dm.get("span_h") and abs(dm["span_h"] - 24) > 1:
            d_txt += "（%.1f 小时）" % dm["span_h"]
        span = r.get("span")
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["name"],
            "{:,}".format(r["views"]) if r["views"] else "—",
            v_txt,
            "{:,}".format(r["discusses"]) if r["discusses"] else "—",
            fmt_period(r.get("d1")),
            d_txt,
            fmt_people(r.get("du1")),
            ("%.1fh" % span) if span else "—"))

    if bad:
        lines += ["## 抓取失败", "", "| 主题 | 原因 |", "|---|---|"]
        for r in bad:
            lines.append("| %s | %s |" % (r["name"], r.get("warn") or "未知"))
        lines.append("")

    lines += ["---", "",
              "数据来源：note平台主题接口（`web_api/sns/v3/page/topic`）。", ""]
    return "\n".join(lines)


def build_console(rows):
    ok = [r for r in rows if r["ok"]]
    with_d1 = sorted([r for r in ok if r.get("d1") is not None],
                     key=lambda r: -r["d1"])
    if not with_d1:
        print("本轮没有可算出的 24 小时增量（首次采集或历史不足）")
        return
    print("%-14s %-12s %-12s %-12s" % ("主题", "浏览量", "24h 增量", "24h 笔记"))
    for r in with_d1[:15]:
        print("%-14s %-12s %-12s %-12s" % (
            r["name"][:12], fmt_yi(r["views"]), fmt_period(r["d1"]),
            fmt_people(r.get("du1"))))


# ---------------------------------------------------------------- 出图

def render_charts(rows, stamp, only=None):
    """出榜单图。Pillow 缺失或画图出错都**不打断采集**：报表才是主产物。

    画图逻辑单独放在 note_charts.py，采集这条链仍然只用标准库 ——
    云端 workflow 不装 Pillow 时 `python monitor.py` 照样能跑通。
    """
    try:
        import note_charts as charts_mod
    except Exception as e:                          # 不是 ImportError 也可能是 Pillow 缺失
        print("跳过出图：%s" % e)
        return []
    try:
        paths = charts_mod.render_charts(rows, stamp, HERE, only=only)
    except Exception as e:
        print("出图失败（不影响采集）：%s: %s" % (type(e).__name__, e))
        return []
    print("已出图 %d 张：%s" % (len(paths),
                              "、".join(os.path.basename(p) for p in paths)))
    return paths


# ---------------------------------------------------------------- 主题管理

def load_topics():
    if not os.path.isfile(TOPICS_FILE):
        return []
    with open(TOPICS_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_topics(topics):
    # 不补末尾换行：仓库里 topics.json / xhs_topics.json 都是「LF、无末尾换行」，
    # 这里多写一个 \n 会让每次加主题的 git diff 多出一条 "No newline at end of file" 噪声
    out = json.dumps(topics, ensure_ascii=False, indent=2)
    path = TOPICS_FILE
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())
    with _TOPICS_LOCK:
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(out)
            os.replace(tmp, path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass


def add_topic(raw, name=None, category="未分类"):
    """加一个主题：只认链接/ID（主题名 → page_id 没有可靠的免登录办法）"""
    pid = parse_page_id(raw)
    if not pid:
        raise SystemExit("认不出 page_id。可以粘主题页链接"
                         "（…/page/topics/数字字母）或直接填那 24 位 ID。")
    topics = load_topics()
    if any(str(t.get("page_id")) == pid for t in topics):
        raise SystemExit("这个主题已经在列表里了：%s" % pid)
    try:
        views, official, discusses = fetch_topic(pid)
    except Exception as e:                   # noqa: BLE001
        raise SystemExit("抓取 %s 失败：%s: %s"
                         % (pid, type(e).__name__, str(e)[:160]))
    if views is None:
        raise SystemExit("主题 %s 在接口里取不到数据，确认 ID 是否正确。" % pid)
    topics.append({"name": name or official or pid, "page_id": pid,
                   "category": category, "categories": [category]})
    save_topics(topics)
    print("已添加：%s（%s）浏览量 %s、笔记数 %s、分类 %s"
          % (official or pid, pid, fmt_wan(views),
             "{:,}".format(discusses) if discusses else "—", category))


def main():
    ap = argparse.ArgumentParser(description="note平台主题监控")
    ap.add_argument("--dry-run", action="store_true", help="只抓不落盘")
    ap.add_argument("--add", nargs="+", metavar="链接或ID",
                    help="添加主题，可一次给多个（同一个 --category 归类）")
    ap.add_argument("--name", help="配合 --add 指定显示名（默认用官方名）")
    ap.add_argument("--category", default="未分类", help="配合 --add 指定分类")
    ap.add_argument("--list", action="store_true", help="列出当前主题")
    ap.add_argument("--charts", action="store_true", help="采集后出榜单图（需要 Pillow）")
    args = ap.parse_args()
    fc.init_capture()          # CAPTURE_DIR / REPLAY_DIR 有值才生效，平时是空操作

    if args.list:
        topics = load_topics()
        print("共 %d 个主题：" % len(topics))
        for t in topics:
            print("  %-16s %s  [%s]" % (t.get("name"), t.get("page_id"),
                                        t.get("category") or "未分类"))
        return
    if args.add:
        # 批量加的时候别让一条坏链接中断整批：逐条试，失败的列出来继续
        multi = len(args.add) > 1
        bad = 0
        for raw in args.add:
            try:
                add_topic(raw, None if multi else args.name, args.category)
            except SystemExit as e:
                bad += 1
                msg = e.code if isinstance(e.code, str) else "添加失败"
                print("跳过 %s：%s" % (raw[:60], msg))
        if bad == len(args.add):
            raise SystemExit(1)
        return

    topics = [t for t in load_topics() if t.get("page_id")]
    if not topics:
        raise SystemExit("topics.json 里没有主题，先用 --add 加一个。")
    history = load_history()

    t0 = time.time()
    now = int(time.time())
    rows = collect(topics, history, now)
    prune_history(history, topics, now)
    took = time.time() - t0

    stamp = now_label()
    build_console(rows)
    print("\n成功 %d / 共 %d，用时 %.1fs"
          % (len([r for r in rows if r["ok"]]), len(rows), took))

    if args.dry_run:
        print("（--dry-run：未写入 history.json.gz / report.md）")
        return

    save_history(history)
    with open(REPORT_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write(build_report(rows, stamp))
    print("已写入 history.json.gz 与 report.md")

    # 采集健康自查（2026-11-09）：与dsp平台同一套告警（翻转才推，状态进 alert_state.json，
    # 由 workflow 的提交步骤带进仓库）。--dry-run 在上面已经 return，不会误报。
    try:
        import alert
        ok_n = len([r for r in rows if r["ok"]])
        total = len(rows)
        rate = (ok_n / float(total)) if total else 0.0
        bad = ok_n == 0 or (total and rate < 0.8)
        if ok_n == 0:
            why = "note平台**全部** %d 个主题抓取失败（接口变更 / 网络 / page_id 失效）" % total
        elif bad:
            why = ("note平台本轮成功率 %.0f%%（%d/%d），低于 80%%：失败主题 %s"
                   % (rate * 100, ok_n, total,
                      "、".join(r["name"] for r in rows if not r["ok"])[:200]))
        else:
            why = "note平台本轮成功 %d/%d（%.0f%%）" % (ok_n, total, rate * 100)
        alert.flip("xhs_collect", ok=not bad, text=why, min_fail_hours=1.0)
    except Exception as e:                       # noqa: BLE001
        print("健康自查跳过：%r" % (e,))
    if args.charts:
        render_charts(rows, stamp)


if __name__ == "__main__":
    main()
