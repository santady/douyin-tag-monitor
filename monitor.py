#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dsp平台主题播放量 · 定时抓取 + 生成报告（GitHub Actions 专用，纯标准库零依赖）

2026-11-09 起：**正常抓取不推送**，只有异常才推（采集失败/断档/凭据失效，
统一走 alert.py）。全量榜单仍在 report.md、控制台与手机 App 里看。

抓取策略（接口优先，网页兜底）：
  1) 主题详情接口 aweme/v1/web/challenge/detail/
     约 0.33s/条、约 2KB、播放量是**精确整数**（不用取整到 0.1 亿）
     实测 2026-10-31 免登录即可用；若配了 DOUYIN_COOKIE 会一并带上，更稳
  2) 主题页 https://www.douyin.com/hashtag/<id>
     约 2.1s/条、831KB、免登录 —— 接口不通时自动退回（数值只精确到 0.1 亿）
  接口连续失败 3 次后本次运行不再尝试，直接走网页，避免每条白等超时。
  两条路都会回报官方主题名，可自动发现"绑错主题"。

产物（都由 workflow 提交回仓库，实现持久化）：
  history.json.gz   每次抓取的快照 [时间, 播放量, 参与人数]（gzip，体积约为明文 1/5）
  report.md         最新一次的可读报表（电脑关着也能直接在仓库里看）

合成图 combined_<分类>.png 已不在这里生成：2026-11-09 起dsp平台与note平台并行采集，
本脚本跑完时 xhs_history.json.gz 可能还是旧数据。改由 workflow 单独一步
`python combine_charts.py --auto` 在两个采集都结束后跑。

推送渠道（仓库 Settings → Secrets 里配置任意一个即可，可多选）：
  WECOM_WEBHOOK      企业微信群机器人 webhook
  PUSHPLUS_TOKEN     PushPlus token（推到微信公众号）
  TELEGRAM_TOKEN + TELEGRAM_CHAT_ID
  WEBHOOK_URL        通用：POST JSON {"text": 消息}
未配置任何渠道时只打印消息。

环境变量：
  DOUYIN_COOKIE   可选，dsp平台登录 Cookie（带上后接口成功率更高）
  REQ_GAP         可选，详情接口最小间隔秒数，默认 0.05
  PAGE_GAP        可选，主题页兜底时的间隔，默认 0.25（单页 831KB，放慢些）
  CONCURRENCY     可选，并发线程数，默认 6
"""
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor

import common
import fetch_core as fc
import topic_math

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
API_DETAIL = "https://www.douyin.com/aweme/v1/web/challenge/detail/"
HASHTAG = "https://www.douyin.com/hashtag/%s"
DAY = 86400
CST = timezone(timedelta(hours=8))   # 北京时间：Actions 里 time.localtime() 是 UTC，别用
KEEP_DAYS = 15                       # 当前数据只留 15 天；更老的在数据仓库 archive/ 全量归档
MIN_GAP = 45 * 60                    # 同一主题两条快照的最小间隔，不够就覆盖上一条

# ---------------- 平台 ----------------
# 一个主题属于哪个平台，决定用哪个抓取器。**字段名统一叫 ch_id**，
# 不同平台的 ID 形态不同，实际不会撞，所以历史、列表、表格、图表全都不用改字段。
#
#  - dsp平台        dsp平台主题（现有，行为一个字没变）
#  - douyin_ref    dsp平台主题参考：内部**完全复用**dsp平台那套抓取与展示逻辑，
#                  字段命名与展示方式跟dsp平台一模一样，只是作为独立条目并列对比
#
# note平台那套（抓取器 / page_id 解析 / 搜狗反查）暂时**隔离在 xhs.py** 里，
# 这边一行都没有 —— 后续合并时再把它接进来。
PLATFORMS = ("douyin", "douyin_ref")
PLATFORM_LABEL = {
    "douyin": "dsp平台主题",
    "douyin_ref": "dsp平台主题参考",
}
# 各平台那个「主题数」在界面上的叫法
PLATFORM_METRIC = {
    "douyin": "播放量",
    "douyin_ref": "播放量",
}
def platform_of(topic):
    """取主题所属平台。老的 topics.json 没有 platform 字段，一律当dsp平台 ——
    这样加字段之前存的文件不用改，老行为也一点不变。"""
    p = (topic or {}).get("platform") or "douyin"
    return p if p in PLATFORMS else "douyin"


def platform_label(p):
    return PLATFORM_LABEL.get(p or "douyin", PLATFORM_LABEL["douyin"])


REQ_GAP = float(os.environ.get("REQ_GAP", "0.05"))      # 接口很小，可以密一点
PAGE_GAP = float(os.environ.get("PAGE_GAP", "0.25"))    # 主题页 831KB，退回去时放慢
CONCURRENCY = int(os.environ.get("CONCURRENCY", "6"))
CHART_MIN_SPAN = 23                  # 出图/报表（strict=True）的最小跨度：不足 23 小时不上图
# 门槛生效日：与 note_monitor 同一套宽限期 —— 生效前出图/报表不设下界，
# 之后自动恢复 23 小时筛选。两端必须同步，否则同一张合成图里dsp平台列空、note平台列有值。
CHART_MIN_SPAN_FROM = datetime(2026, 11, 6, 1, 0, tzinfo=CST)


def _chart_min_span():
    """出图下界：生效日之前放开为 0，之后是 CHART_MIN_SPAN（23 小时）"""
    return CHART_MIN_SPAN if datetime.now(CST) >= CHART_MIN_SPAN_FROM else 0

# 自动采集时刻的判据：北京时间（UTC+8）的**分钟位**落在 1–5 分算自动采集。
# 云端 cron 跑在 UTC 的 "1 */2 * * *"，落下来是北京时间的偶数整点 :01；
# Actions 偶尔排队会推到 :02/:03/:05，也算自动。剩下的（:10 :26 :44 这种）
# 是手动「取一次」或者外部定时器触发的，分钟位随机，靠这条线分开。
#
# 为什么要在增量计算里把手动点剔掉：手动点跟自动点挨着时，跨度会掉到 1 小时以下，
# 曲线按「跨度 1–8 小时才算数」的口径把那一段丢掉，**曲线就断口了**。
# 剔掉之后相邻自动点之间是 2–6 小时，曲线连成一条完整线，手动那次的变化
# 在「24h 明细」表里另有一行可查，不至于丢信息。
AUTO_MIN_LO = 1
# 上界取 8 而不是 5：workflow 里写的 cron 是 UTC 的「7 分」，真生效的话落在 :07；
# 现在实际跑的是外部定时器在 :01 触发的 workflow_dispatch（历史里 :01 有 1359 个点，
# :07 一个都没有），所以 :07 目前是「备用」。带上它是为了哪天 GitHub 的 schedule
# 真的开始跑了，那些点不会被当成手动采集过滤掉 —— 那样曲线会整段断掉。
# 手动采集轮次实测落在 :10 / :12 / :13 / :24 / :26 / :30 / :38 / :44 / :48 / :52，
# 每个只出现一次（一次点「取一次」），都在 8 分以外，不会被误认。
# （历史里只有 :01/:02/:03/:05 这四档在 1–8 内，所以放宽上界**不改变**现有数据的判定结果。）
AUTO_MIN_HI = 8

BASE = os.path.dirname(os.path.abspath(__file__))
TOPICS_FILE = os.path.join(BASE, "topics.json")
HISTORY_FILE = os.path.join(BASE, "history.json")
HISTORY_GZ = os.path.join(BASE, "history.json.gz")   # 实际保存用 gzip：体积约为明文 1/5
REPORT_FILE = os.path.join(BASE, "report.md")

def _load_cookie() -> str:
    """优先读环境变量；本地跑时回退读 dy_cookie.txt（已被 .gitignore 忽略，不会进仓库）。

    GitHub Actions 上没有该文件，走 secrets.DOUYIN_COOKIE，行为不变。
    """
    env = os.environ.get("DOUYIN_COOKIE", "").strip()
    if env:
        return env
    for p in (
        os.path.join(BASE, "dy_cookie.txt"),
        os.path.join(BASE, os.pardir, "dy_cookie.txt"),
    ):
        try:
            with open(p, encoding="utf-8") as f:
                ck = f.read().strip()
        except OSError:
            continue
        if ck:
            return ck
    return ""


COOKIE = _load_cookie()

# 2026-12-02：固定 gap 换成自适应（正常缓降回 REQ_GAP、被限流翻倍、恢复回落）。
# ADAPTIVE_THROTTLE=0 可完全退回旧行为，排障时用。
_THROTTLE = fc.AdaptiveThrottle(
    REQ_GAP,
    max_gap=float(os.environ.get("MAX_GAP", "0") or 0) or None,
    enabled=os.environ.get("ADAPTIVE_THROTTLE", "1") != "0",
)

# 本次运行的通路统计与熔断状态
STATS = {"api": 0, "page": 0, "browser": 0, "api_fail": 0}
API_GIVEUP = 3          # 接口连续失败这么多次就不再尝试（防止每条都白等超时）
API_GIVEUP_COOL = 300   # 熔断冷却：5 分钟后自动再给接口一次机会，别整场运行都降级到网页兜底
_api_open_at = [0.0]    # 熔断打开时刻
_stats_lock = threading.Lock()
_auth_warned = [False]  # Cookie 失效只提示一次，别刷满整轮日志


def throttle(gap=None):
    """全局节流闸门：保证整体请求频率不超过 1/gap。

    不传 gap 时走自适应（见 fetch_core.AdaptiveThrottle）；显式传 gap 是
    「页面兜底这种故意放慢」的固定间隔，不会污染自适应的内部状态。
    """
    _THROTTLE.wait(gap)


def fmt(v):
    """数字转中文计数单位：123456789 -> 1.2亿"""
    n = float(v or 0)
    if n >= 1e8:
        num, unit = n / 1e8, "亿"
    elif n >= 1e4:
        num, unit = n / 1e4, "万"
    else:
        return "%d" % n
    s = ("%.1f" % num).rstrip("0").rstrip(".")
    return (s or "0") + unit


def pad(s, width):
    """按显示宽度补空格（中日韩字符算 2 格），让消息列对齐"""
    w = sum(2 if ord(c) > 0x2E80 else 1 for c in str(s))
    return str(s) + " " * max(1, width - w)


def _get(url, cookie=None, timeout=25, tries=2, data=None, referer=None, extra=None,
         gap=None):
    """传输层：curl_cffi（Chrome TLS 指纹）优先，失败自动回退 urllib；
    限流/风控/登录失效由 fetch_core 分类并回馈给自适应闸门。

    节流统一在 fetch_core.fetch 里做（每次尝试前 wait），所以调用方**不要**
    再在外面 throttle 一次，否则间隔会翻倍。gap 传固定值用于页面兜底放慢。"""
    headers = {"User-Agent": UA, "Referer": referer or "https://www.douyin.com/",
               "Accept-Language": "zh-CN,zh;q=0.9"}
    if cookie:
        headers["Cookie"] = cookie
    if extra:
        headers.update(extra)
    text, _outcome, _status = fc.fetch(
        url, headers=headers, data=data, timeout=timeout, tries=tries,
        throttle=_THROTTLE, gap=gap, tag="douyin",
    )
    return text


def fetch_by_api(ch_id):
    """详情接口：快、精确、带官方名与参与人数。免登录一般可用，失败由 fetch_stats 退回主题页。
    返回 (值, 名字, 参与人数)；失败时三者皆 None"""
    with _stats_lock:
        if STATS["api_fail"] >= API_GIVEUP:      # 本次运行已放弃接口
            # 熔断必须能自愈：原来一旦打开，只有「接口成功」才会清零，可接口又被
            # 自己挡在门外，于是整场运行永久降到网页兜底（精度只到 0.1 亿）。
            if time.time() - _api_open_at[0] < API_GIVEUP_COOL:
                return None, None, None
            STATS["api_fail"] = 0                # 冷却结束，重新给接口一次机会
    q = urllib.parse.urlencode({"ch_id": ch_id, "aid": "6383",
                                "device_platform": "webapp", "channel": "channel_pc_web",
                                "pc_client_type": 1, "version_code": "170400"})
    # 返回 `{}`（2 字节的空对象）是dsp平台侧的偶发现象，与 Referer/Cookie/UA 都无关：
    # 同一 URL 重发一次往往就有数据。这里原地重试一次、不计入熔断——
    # 网页兜底只精确到 0.1 亿，用它替补会给两小时的增量塞进 ±0.05 亿（500 万）的噪声。
    # 2026-11-11：接口有时**有播放量但没有 user_count**（赵露思 23:01 那轮），
    # 这时再试一次，尽量把参与人数带回来；第二次仍没有就如实记为 None，不拿旧值冒充。
    best = (None, None, None)
    for attempt in range(2):
        val, name, users = None, None, None
        try:
            data = json.loads(_get(API_DETAIL + "?" + q, COOKIE or None, tries=1))
        except Exception:
            continue
        if data.get("status_code") not in (0, None):
            # 2483 = 搜索/详情要求登录（Cookie 失效）。这不是频率问题，
            # 加倍间隔没用，直接说清楚该换什么，别让它伪装成「网络抖动」。
            if data.get("status_code") == 2483:
                _THROTTLE.report(fc.AUTH, 0)
                if not _auth_warned[0]:
                    print("dsp平台 Cookie 已失效（status_code=2483）：请更新项目目录下的 dy_cookie.txt")
                    _auth_warned[0] = True
            continue
        info = data.get("ch_info") or {}
        for k in ("view_count", "play_count", "vv_count", "watch_count"):
            x = info.get(k)
            if isinstance(x, (int, float)) and x > 0:
                val = int(x)
                break
        if val is not None:
            name = info.get("cha_name") or None
            uc = info.get("user_count")            # 参与人数：页面兜底拿不到，只有接口有
            users = int(uc) if isinstance(uc, (int, float)) and uc > 0 else None
            best = (val, name, users)
            if users is not None or attempt == 1:
                break
    val, name, users = best
    if val is None:
        with _stats_lock:
            STATS["api_fail"] += 1
            if STATS["api_fail"] >= API_GIVEUP:
                _api_open_at[0] = time.time()
        return None, None, None
    with _stats_lock:
        STATS["api"] += 1
        STATS["api_fail"] = 0                    # 成功即重置熔断计数
    return val, name, users


def parse_page_html(html):
    """从主题页 HTML 抠 (播放量, 官方名)。页面兜底与浏览器兜底共用一套正则，
    解析口径只有一处，改版时不会两边不一致。"""
    m = re.search(r"([\d.]+)\s*(亿|万)?(?:<!-- -->)?次播放", html or "")
    nm = re.search(r'class="w1H3L_mV">#(?:<!-- -->)?([^<]{1,40})', html or "")
    name = nm.group(1) if nm else None
    if not m:
        return None, name
    num = float(m.group(1))
    if m.group(2) == "亿":
        num *= 1e8
    elif m.group(2) == "万":
        num *= 1e4
    return int(num), name


def fetch_by_page(ch_id):
    """主题页兜底：免登录，但慢（2s/条、831KB）且数值只精确到亿位。
    页面上没有参与人数，users 恒为 None"""
    html = _get(HASHTAG % ch_id, None, timeout=30, gap=PAGE_GAP)
    v, name = parse_page_html(html)
    return v, name, None


def fetch_stats(ch_id, platform="douyin"):
    """接口优先、页面兜底；返回 (值, 官方名, 参与人数, 通路)。
    通路是 'api'（精确到个位）/ 'page'（只到 0.1 亿）/ ''（都没取到）——
    控制台的实时列表要标出哪些数来自网页兜底，批量采集则只关心值。

    platform 目前只有dsp平台这一路：'douyin' 与 'douyin_ref' **完全同一套**逻辑
    （参考条目就是复用它，一个字没差）。note平台那套暂时隔离在 xhs.py，
    后续合并时再在这里加分支。"""
    v, nm, users = fetch_by_api(ch_id)
    if v is not None:
        return v, nm, users, "api"
    try:
        v, page_nm, _ = fetch_by_page(ch_id)
        nm = nm or page_nm
        if v is not None:
            with _stats_lock:
                STATS["page"] += 1
            return v, nm, None, "page"
    except Exception:
        pass
    # 第三级：隐身浏览器（默认关闭，BROWSER_FALLBACK=1 才启用）。
    # 接口和页面都被风控挡住时才值得开浏览器——它慢、吃内存，别常开。
    if os.environ.get("BROWSER_FALLBACK", "0") == "1":
        try:
            html = fc.browser_html(HASHTAG % ch_id)
            v, page_nm = parse_page_html(html)
            if v is not None:
                with _stats_lock:
                    STATS["browser"] += 1
                return v, (nm or page_nm), None, "browser"
        except Exception as e:
            print("浏览器兜底失败 %s: %s" % (ch_id, str(e)[:80]))
    return None, nm, None, ""


def fetch_view(ch_id, platform="douyin"):
    """只要 (值, 官方名)（控制台加主题时校验用）"""
    v, nm, _, _ = fetch_stats(ch_id, platform)
    return v, nm


CLOUD_RUN = os.environ.get("GITHUB_ACTIONS") == "true"


def auto_snaps(snaps):
    """只留自动采集的快照（顺序原样返回）。

    用途只有两个：**挑基准**、**画曲线**。端点（最新那条）不在这里过滤 ——
    手动「取一次」刚抓到的那条必须进增量，否则图上永远差一两个小时。
    """
    return topic_math.auto_snaps(snaps, AUTO_MIN_LO, AUTO_MIN_HI)


ts_label = topic_math.ts_label


now_label = topic_math.now_label


fmt_wan = topic_math.fmt_wan


fmt_people = topic_math.fmt_people


fmt_period = topic_math.fmt_period


def delta_window(snaps, seconds, lo, hi, strict=True, auto_filter=None):
    """24 小时这一类增量（跨度窗口 lo~hi 小时）。

    下界 lo 始终生效；上界 hi 只在 strict=True（出图/报表）时作废超界，
    strict=False（页面）如实返回真实跨度。见 topic_math.delta_window。

    auto_filter 可传入已经算好的可调用对象，避免 overview 对同一个主题
    反复过滤自动采集点；不传时保持原来的 auto_snaps 行为。
    """
    return topic_math.delta_window(snaps, seconds, lo, hi, strict=strict,
                                   auto_filter=auto_snaps if auto_filter is None else auto_filter)


# ---------------------------------------------------------------- 列表页「环比」
# 2026-11-11 用户定：主题列表在「24 小时增量」旁边显示环比 = 今天的 24h 增量
# 对比昨天同口径的 24h 增量。两个窗口**首尾相接**：今天那段是
# [昨天的终点, 最新]，昨天那段是 [前天的终点, 昨天的终点]，端点都取真实快照，
# 不按自然日 0 点切 —— 按自然日切会把 0 点前后那批数据算进两个不同的窗口。
QOQ_SPAN_LO, QOQ_SPAN_HI = 18.0, 30.0
QOQ_MIN_PREV = 10000          # 昨日增量小于 1 万时，百分比会被放大到没有意义
METRIC_QOQ_MIN_PREV = 1       # 参与人数/App 讨论量的绝对增量很小，不能套用播放量的 1 万门槛


def prev_day_delta(snaps, base_ts, auto_filter=None):
    """以「今天 24h 窗口的基准快照」为终点，再往前取 24h，得到昨天的 24h 增量。

    返回 (昨日增量, 昨日窗口跨度小时)；见 topic_math.prev_day_delta。
    """
    return topic_math.prev_day_delta(snaps, base_ts,
                                     auto_filter=auto_snaps if auto_filter is None else auto_filter)


def prev_window_delta(snaps, base_ts, seconds, lo, hi, strict=False, auto_filter=None):
    """以某个增量的基准快照为终点，再往前取同一窗口（实现见 topic_math）。"""
    return topic_math.prev_window_delta(
        snaps, base_ts, seconds, lo, hi, strict=strict,
        auto_filter=auto_snaps if auto_filter is None else auto_filter)


def qoq_of(d1, span1, d1_prev, span_prev,
           span_lo=None, span_hi=None, min_prev=None):
    """列表页环比：返回 (百分比, 涨跌量)；数据不够干净就 (None, None)。

    默认仍是 24h 口径：两个窗口 18–30 小时、昨日增量绝对值 ≥ 1 万。
    1h / 12h 由调用方传入对应窗口的跨度门槛和最小前窗增量。
    """
    return topic_math.qoq_of(
        d1, span1, d1_prev, span_prev,
        QOQ_SPAN_LO if span_lo is None else span_lo,
        QOQ_SPAN_HI if span_hi is None else span_hi,
        QOQ_MIN_PREV if min_prev is None else min_prev)


def metric_windows(snaps):
    """一串 (ts, value) 快照的 1h/24h/7d 增量与环比，供参与人数/App 讨论使用。"""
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


def short_move(snaps, qoq=300.0, min_delta=1e6, min_prev=10000,
               span_lo=0.75, span_hi=1.5):
    """最近一小时的「短时异动」；阈值与判据见 topic_math.short_move。

    dsp平台的绝对量门槛是 100 万（note平台 10 万），由这里的默认值表达。
    """
    return topic_math.short_move(snaps, auto_filter=auto_snaps,
                                 qoq=qoq, min_delta=min_delta, min_prev=min_prev,
                                 span_lo=span_lo, span_hi=span_hi)


def aligned_window_pair(snaps, hours, end_ts=None, tol_h=None):
    """出图专用：任意长度窗口（近 N 小时 / 自选起止），见 topic_math。"""
    return topic_math.aligned_window_pair(snaps, hours, end_ts=end_ts, tol_h=tol_h)


def aligned_day_pair(snaps, tol_h=3, end_ts=None):
    """出图专用：终点取最新快照（给了 end_ts 取最接近它的那条），
    基准取「终点 − 24 小时」最接近的一条。

    见 topic_math.aligned_day_pair。
    """
    return topic_math.aligned_day_pair(snaps, tol_h=tol_h, end_ts=end_ts)


def delta_day(snaps, hours=24, strict=True, auto_filter=None):
    """24 小时增量（云端出图与报表用这个，控制台的曲线另算逐次增量）。

    strict=True 时下界走 _chart_min_span()（23 小时），页面不设下界；
    上界 30 小时。见 topic_math.delta_day。
    """
    return topic_math.delta_day(snaps, hours, strict=strict,
                                min_span=_chart_min_span(),
                                auto_filter=auto_snaps if auto_filter is None else auto_filter)


def delta_half(snaps, strict=True, auto_filter=None):
    """12 小时增量。窗口 9~15 小时（与 delta_day 的 ±25% 同比例）。"""
    return topic_math.delta_half(snaps, strict=strict,
                                 auto_filter=auto_snaps if auto_filter is None else auto_filter)


def delta_users(snaps, hours=24, lo=0, hi=30, strict=True, auto_filter=None):
    """参与人数的近 24 小时新增，返回 (增量, 实际跨度小时, 基准时间戳)。

    要求**两端都真的带人数**，任何一端缺就作废；strict 下界与 delta_day 同一门槛。
    见 topic_math.delta_third。
    """
    return topic_math.delta_third(snaps, hours, lo, hi, strict=strict,
                                  min_span=_chart_min_span(), floor_all=True,
                                  auto_filter=auto_snaps if auto_filter is None else auto_filter)


def _blank_row(name, cat, warn="", platform="douyin", cats=None):
    """一行结果的基础形状。cats = 全部所属分类（多分类），cat 仍为主分类（兼容）"""
    return {"name": name, "value": None, "users": None,
            "du1": None, "du_span": None, "text": "—", "d1": None,
            "span": None, "base_ts": None, "ok": False, "cat": cat,
            "cats": cats or [cat], "warn": warn,
            "platform": platform, "d12": None, "span12": None}


def collect(topics, history, now):
    """并发抓取所有主题，返回 (rows, history)"""
    rows = [None] * len(topics)

    def work(i):
        t = topics[i]
        ch = t.get("ch_id")
        name = t.get("name") or ch
        cat = t.get("category") or "未分类"
        cats = list(t.get("categories") or [cat])
        plat = platform_of(t)
        if not ch:
            rows[i] = _blank_row(name, cat, "缺少主题ID", plat, cats)
            return
        val, page_name, users, _ = fetch_stats(ch, plat)
        if page_name:
            name = page_name                 # 以平台官方名为准
        warn = ""
        stored = t.get("name") or ""
        if page_name and stored and page_name.strip() != stored.strip():
            warn = "抓到的是「%s」，与库中名字不符，可能绑错主题" % page_name.strip()
        snaps = history.get(ch) or []
        if val is None:
            rows[i] = _blank_row(name, cat, warn or "抓取失败", plat, cats)
            return
        # 快照固定四列 [时间, 播放量, 参与人数, 来源标记]；参与人数只有详情接口有，
        # 走网页兜底的那一轮记 null，读的时候按「不知道」处理，别拿 0 冒充。
        #
        # 同一整点内的重试只保留正点第一条，不追加也不改时间戳：这个项目的触发
        # 有两条线 —— GitHub 自己的 schedule 和外部定时器。schedule 会严重迟到
        # （2026-11-02 实测 12:07 那班拖到 13:53），撞上正点班次时两轮只隔 7~28 分钟。
        # 过去是「覆盖上一条」，结果 16:35 顶掉 16:01、17:45 顶掉 17:01，两个整点
        # 一起消失（2026-11-29 事故）。现在正点是主数据，后续重试只补失败主题。
        # 跨整点一定追加；不同来源不互顶（手动点绝不覆盖云端基准）。
        # 口径见 topic_math.append_snapshot。
        topic_math.append_snapshot(snaps, now, val, users, MIN_GAP, CLOUD_RUN,
                                  hour_bucket=CLOUD_RUN)
        # 同一主题的三个窗口共用一份自动点过滤，别每个 delta 都重扫一遍
        # is_auto_ts（79 主题 × 每小时一轮，纯白算；口径同 server._build_overview）。
        auto = auto_snaps(snaps)
        auto_filter = lambda _snaps: auto  # noqa: E731
        d1, span, base_ts = delta_day(snaps, strict=False, auto_filter=auto_filter)   # 报表/推送用页面口径：不足 23h 也显示，delta_note 标真实跨度；出图由 charts 侧过滤
        # 参与人数：图上是**近 24 小时新增**（和播放量增量并列，才符合「24 小时增量」这个标题），
        # 控制台另外还要绝对值，那一个由 overview() 直接读快照第三列
        du1, du_span, _ = delta_users(snaps, strict=False, auto_filter=auto_filter)
        d12, span12, _ = delta_half(snaps, auto_filter=auto_filter)
        history[ch] = snaps
        row = _blank_row(name, cat, warn, plat, cats)
        row.update(value=val, users=users, du1=du1, du_span=du_span,
                   text=fmt(val),
                   d1=d1, span=span, base_ts=base_ts, ok=True,
                   d12=d12, span12=span12)
        rows[i] = row

    n = max(1, min(CONCURRENCY, len(topics))) if topics else 1
    with ThreadPoolExecutor(max_workers=n) as ex:
        list(ex.map(work, range(len(topics))))
    return [r for r in rows if r], history


span_txt = topic_math.span_txt
delta_note = topic_math.delta_note


def delta_missing(span):
    """算不出增量时的占位文字：说清是刚加入没基准，还是这一段跨度不对"""
    return "—（间隔 %s）" % span_txt(span) if span else "—"


def _by_delta(r):
    """增量从大到小，算不出的排最后"""
    return (r["d1"] is None, -(r["d1"] or 0))


def build_message(rows, stamp):
    """按分类分组的推送文本（24 小时增量，与控制台的每 2 小时分开）"""
    lines = ["主题采集任务", "记录时间 " + stamp, ""]
    groups = {}
    for r in rows:
        for c in (r.get("cats") or [r["cat"]]):
            groups.setdefault(c, []).append(r)
    for cat in sorted(groups, key=lambda c: (c == "未分类", c)):
        lines.append("【%s】" % cat)
        for r in sorted(groups[cat], key=_by_delta):
            if not r["ok"]:
                lines.append("  %s  抓取失败%s" % (pad(r["name"], 14), "（%s）" % r["warn"] if r["warn"] else ""))
                continue
            span = r.get("span")
            if r["d1"] is None:
                cell = delta_missing(span)
            else:
                arrow = "▲" if r["d1"] > 0 else ("▼" if r["d1"] < 0 else "·")
                cell = "%s%s%s" % (arrow, fmt_wan(r["d1"]), delta_note(span))
            lines.append("  %s%9s   %s%s" % (pad(r["name"], 14), r["text"], cell,
                                              "  ⚠" + r["warn"] if r["warn"] else ""))
        lines.append("")
    return "\n".join(lines).rstrip()


def via_desc():
    """本次运行实际走的几条路各多少条"""
    a, p, b = STATS["api"], STATS["page"], STATS.get("browser", 0)
    if a and not p and not b:
        return "全部走详情接口（精确值）"
    if p and not a and not b:
        return "接口不通，已全部退回主题页"
    if b:
        return "详情接口 %d 条 + 主题页 %d 条 + 浏览器兜底 %d 条" % (a, p, b)
    return "详情接口 %d 条 + 主题页 %d 条" % (a, p)


def build_report(rows, stamp):
    """生成仓库里的报表（电脑关着也能直接看）"""
    ok = [r for r in rows if r["ok"]]
    bad = [r for r in rows if not r["ok"]]
    warn = [r for r in rows if r.get("warn") and "可能绑错" in r["warn"]]
    out = ["# 主题采集任务", "",
           "- 记录时间：**%s**" % stamp,
           "- 主题数：%d（成功 %d / 失败 %d）" % (len(rows), len(ok), len(bad)),
           "- 增量口径：12 小时 / 24 小时（控制台曲线另算逐次增量）",
           "- 抓取方式：%s" % via_desc(),
           ""]
    if warn:
        out += ["> ⚠ 有 %d 个主题的官方名与库中名字不符，请检查是否绑错：" % len(warn),
                "> " + "、".join("%s→%s" % (r["name"], r["warn"].split("，")[0].replace("抓到的是", "").strip())
                                for r in warn[:12]), ""]
    # 分类列不进报表（用户 2026-11-08 定：看报表不用显示分类；分类信息在控制台/图上还有）
    out += ["## 12 / 24 小时增量", "",
            "| 主题 | 总播放量 | 近 12 小时新增 | 近 24 小时新增 |",
            "|---|---:|---:|---:|"]
    for r in sorted(ok, key=_by_delta):
        cell = delta_missing(r.get("span")) if r["d1"] is None \
            else fmt_period(r["d1"]) + delta_note(r.get("span"))
        cell12 = delta_missing(r.get("span12")) if r["d12"] is None \
            else fmt_period(r["d12"]) + delta_note(r.get("span12"))
        out.append("| %s | %s | %s | %s |" % (r["name"], r["text"], cell12, cell))

    off = [r for r in ok if r["d1"] is None]
    if off:
        out += ["", "> 注：有 %d 个主题这次算不出 24 小时增量（%s），记「—」，图片中也不列出。"
                    "跨度过长（超过 30 小时，历史断档）或刚加入还没满一天，都可能算不出来。"
                % (len(off), "、".join(r["name"] for r in off[:6]) + ("…" if len(off) > 6 else ""))]
    if bad:
        out += ["", "## 抓取失败", ""] + ["- %s：%s" % (r["name"], r["warn"] or "未知") for r in bad]
    out += ["", "---", "",
            "*由 GitHub Actions 自动生成，本地电脑无需开机。修改主题清单请编辑 `topics.json`。*", ""]
    return "\n".join(out)


def _http(url, payload=None, timeout=20, status_only=False):
    """GET（payload=None）/ POST JSON 一个 URL。

    推送渠道五花八门，但只需要两样东西：要么响应文本（用来判断 success 字段），
    要么一句「HTTP 200」。原来拆成 _post_json / _post_json_status / _get_text
    三个函数，其实只差这几个参数。
    """
    data, headers = None, {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if status_only:
            return "HTTP %s" % r.status
        return r.read().decode("utf-8", "replace")


def send(msg, title="dsp平台主题播放量"):
    """按已配置的渠道推送（可多选，并发发）；返回推送结果说明

    title 只影响 PushPlus 这类带标题的渠道。断流告警复用本函数时要传自己的标题，
    否则会出现「标题写dsp平台、内容讲note平台断流」这种驴唇不对马嘴的推送。

    渠道之间并发：每路 timeout=20s，串行时全慢的告警要等 4×20s 才返回，
    并发后总耗时 = 最慢一路；结果仍按配置顺序排列。
    """
    jobs = []
    wecom = os.environ.get("WECOM_WEBHOOK", "").strip()
    if wecom:
        jobs.append(("企业微信", lambda: _http(
            wecom, {"msgtype": "text", "text": {"content": msg}})))
    pp = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    if pp:
        jobs.append(("PushPlus", lambda: _http(
            "https://www.pushplus.plus/send",
            {"token": pp, "title": title, "content": msg, "template": "txt"})))
    tg = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if tg and chat:
        q = urllib.parse.urlencode({"chat_id": chat, "text": msg})
        jobs.append(("Telegram", lambda: _http(
            "https://api.telegram.org/bot%s/sendMessage?%s" % (tg, q))))
    hook = os.environ.get("WEBHOOK_URL", "").strip()
    if hook:
        jobs.append(("Webhook", lambda: _http(hook, {"text": msg}, status_only=True)))
    if not jobs:
        return ["（未配置推送渠道，仅打印）"]

    def run(job):
        label, fn = job
        try:
            return "%s: %s" % (label, fn()[:80])
        except Exception as e:
            return "%s失败: %s" % (label, repr(e)[:80])

    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        return list(ex.map(run, jobs))


# （单平台榜单图 render_charts 已于 2026-11-05 移除：发帖只用合成图，见 combine_charts.py）

def load_history():
    """读历史快照：优先 gzip 版，兼容旧的明文 history.json。

    读坏的处置（改名 .bad + 中止本轮）见 common.load_history —— 这里只绑路径。
    """
    return common.load_history(HISTORY_GZ, HISTORY_FILE)


def save_history(history):
    """写 gzip（体积约为明文 1/5，相同内容产生相同字节）；原子替换见 common.save_history。"""
    common.save_history(HISTORY_GZ, history)


def prune_history(history, topics, now):
    """清掉主题库里已经没有的键、以及超过 KEEP_DAYS 的快照。

    以前只在抓取成功的分支里顺手裁剪：主题从 topics.json 删掉后，它的键就
    再没人碰过，历史里永久留着几十天的孤儿数据；某轮抓失败的主题也不会被裁。
    """
    live = {str(t.get("ch_id")).strip() for t in topics if t.get("ch_id")}
    # 主题库读空/全被过滤时不能裁：live 为空会把每一个 key 都当孤儿 pop 掉，
    # 紧接着 save_history 原子写覆盖，几十天历史一次清空且无法回滚。
    # topics.json 被误覆盖、格式异常、或整轮 ch_id 缺失都会走到这里。
    if not live:
        print("!! 主题库为空或没有有效 ch_id，跳过本轮历史裁剪（保护历史）")
        return
    cutoff = now - KEEP_DAYS * DAY
    for ch in list(history):
        if ch not in live:
            history.pop(ch)
            continue
        snaps = [s for s in (history[ch] or [])
                 if isinstance(s, (list, tuple)) and s and s[0] >= cutoff]
        if snaps:
            history[ch] = snaps
        else:
            history.pop(ch)


def main():
    fc.init_capture()          # CAPTURE_DIR / REPLAY_DIR 有值才生效，平时是空操作
    topics = json.load(open(TOPICS_FILE, encoding="utf-8"))
    topics = [t for t in topics if t.get("ch_id")]
    history = load_history()

    t0 = time.time()
    now = int(time.time())
    rows, history = collect(topics, history, now)
    prune_history(history, topics, now)
    dt = time.time() - t0

    stamp = now_label()
    msg = build_message(rows, stamp)

    save_history(history)
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write(build_report(rows, stamp))

    # 单平台分类图（chart_*.png）2026-11-05 起停用：发帖只用双平台合成图。

    # 合并图（combined_<分类>.png）不在这里画了——2026-11-09 起dsp平台与note平台
    # **并行**采集，本脚本跑完时 xhs_history.json.gz 可能还是上一轮的旧数据，
    # 画出来是错图。改由 workflow 单独一步 `python combine_charts.py --auto`
    # 在两个采集都结束之后跑（出图时机判断也搬到了 combine_charts 里）。

    print(msg)
    print()
    ok = sum(1 for r in rows if r["ok"])
    m = fc.metrics_snapshot()
    print("抓取 %d 个主题耗时 %.1fs（并发 %d，间隔 %.2fs→%.2fs，%s）"
          % (len(rows), dt, CONCURRENCY, REQ_GAP, _THROTTLE.gap, via_desc()))
    print("成功 %d / 失败 %d ｜ 传输 curl %d / urllib %d ｜ 限流 %d 次 ｜ 平均 %.0fms"
          % (ok, len(rows) - ok, m["curl"], m["urllib"], m["rate"], m["avg_ms"]))
    failed_all = bool(rows) and ok == 0
    if failed_all:
        print()
        print("!! 全部失败的自诊断：")
        print("   1) 若提示需登录/风控 → 大概率是**运行机器的出口 IP 被dsp平台风控**（GitHub/Cloudflare 等境外节点常见）。")
        print("      解决：改用国内节点（腾讯云 SCF / 阿里云 FC），或在家中常开设备上跑。")
        print("   2) 若提示超时/网络错误 → 检查该平台是否允许访问外网。")
        print("   3) 若 topics.json 里的 ch_id 失效 → 去dsp平台网页确认主题 ID 是否还有效。")
    # 采集健康自查（2026-11-09）：全失败 / 成功率 <80% / 恢复，走统一告警。
    # 状态翻转才推送（见 alert.py）。放在提交之前 —— alert_state.json 会被
    # 后面「提交数据快照与报表」那一步带进仓库，状态才能跨轮记住、不刷屏。
    try:
        import alert
        total = len(rows)
        rate = (ok / float(total)) if total else 0.0
        bad = failed_all or (total and rate < 0.8)
        if failed_all:
            why = ("dsp平台**全部** %d 个主题抓取失败（风控 / 网络 / ch_id 失效，见上方自诊断）"
                   % total)
        elif bad:
            why = ("dsp平台本轮成功率 %.0f%%（%d/%d），低于 80%%：失败主题 %s"
                   % (rate * 100, ok, total,
                      "、".join(r["name"] for r in rows if not r["ok"])[:200]))
        else:
            why = "dsp平台本轮成功 %d/%d（%.0f%%）" % (ok, total, rate * 100)
        alert.flip("douyin_collect", ok=not bad, text=why, min_fail_hours=1.0)
    except Exception as e:                       # noqa: BLE001
        print("健康自查跳过：%r" % (e,))

    print("报表已写入 " + os.path.basename(REPORT_FILE))
    # 例行推送（每小时全量分类榜）2026-11-09 用户要求关闭：正常抓取不打扰，
    # **只有异常才推**（采集失败 / 断档 / 讨论数凭据，见 alert.py 与上面的健康自查）。
    # 全量数据仍照常写进 report.md、history 与控制台，需要看的时候随时能看。
    print("（例行推送已关闭：正常抓取不推送，仅异常走告警）")
    # 整轮全失败要让 Actions 步骤变红。退出 0 的话风控把主题全打挂时 CI 仍是绿勾，
    # 断了一轮也没人发现。部分失败不算失败：抓到的那些照常提交。
    return 1 if failed_all else 0


if __name__ == "__main__":
    sys.exit(main())
