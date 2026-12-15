#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自检：不联网，用构造的快照验证增量算法与解析逻辑。

    python tools/selftest.py

任何一条断言失败都会抛 AssertionError 并以非 0 退出，
方便放进 CI 当门禁（workflow 里的 selftest job 就是跑这个）。
"""
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import note_monitor as m  # noqa: E402

FAIL = []


def check(name, got, want):
    ok = got == want
    print("  %s %-52s got=%r want=%r" % ("OK  " if ok else "FAIL", name, got, want))
    if not ok:
        FAIL.append(name)


def ts(h, mi, day=0):
    """从 2026-11-03 00:00（北京时间）起 h 小时 + mi 分钟；day 是天数偏移。

    h 允许超过 23（跨天），直接按秒加，省得每次算日期。
    """
    base = datetime(2026, 11, 3, 0, 0, tzinfo=m.CST).timestamp()
    return int(base + day * 86400 + h * 3600 + mi * 60)


def main():
    print("== parse_page_id ==")
    pid = "5bfd5dcb0af6350001652788"
    check("主题页链接", m.parse_page_id("https://www.xiaohongshu.com/page/topics/" + pid), pid)
    check("App scheme", m.parse_page_id("xhsdiscover://page/topics/" + pid), pid)
    check("裸 ID 大写转小写", m.parse_page_id(pid.upper()), pid)
    check("前后空格", m.parse_page_id("  " + pid + "  "), pid)
    check("ids= 查询串", m.parse_page_id("xhsdiscover://post?ids=" + pid), pid)
    check(
        "URL 编码的 JSON 片段",
        m.parse_page_id("xhsdiscover://post?source=%7B%22ids%22%3A%22" + pid + "%22%7D"),
        pid,
    )
    check("认不出", m.parse_page_id("随便一句话"), "")
    check("空串", m.parse_page_id(None), "")

    print("\n== parse_page_id：2026-11 新版 App 分享链接 ==")
    # 真实形态：路径里带 id，rn_deeplink 里双层编码同一 id 与主题名
    share = ("https://www.xiaohongshu.com/topic/normal/" + pid +
             "?fullscreen=true&naviHidden=yes&rn_app=1&rn_deeplink="
             "xhsdiscover%253A%252F%252Frn%252Fsns-discover%252Ftopic%252Fnormal"
             "%253Fpre_source%253Dexplore%2526id%253D" + pid +
             "%2526rn_page_monitor_key%253D31%2526topic_name%253D%2525E9%252599%252588"
             "&xhsshare=CopyLink&appuid=6015617b000000000100ad63&state=wx_oauth")
    check("新主题页 /topic/normal/<id>", m.parse_page_id(share), pid)
    check("只有 deeplink（id= 双层编码）",
          m.parse_page_id("xhsdiscover%253A%252F%252Frn%252Fsns-discover%252Ftopic"
                          "%252Fnormal%253Fid%253D" + pid), pid)
    # appuid / share_id 也是长 hex，别被 [?&]id= 误吃
    check("deeplink 与 deeplink 里 state 不含数字串",
          m.parse_page_id("https://www.xiaohongshu.com/topic/normal/" + pid + "?state=wx_oauth"),
          pid)

    print("\n== auto_snaps（分钟位 0–10 才算自动采集）==")
    snaps = [
        [ts(0, 0), 50, 5],        # 自动（下界 0：整点那一轮，如 01:00:09）
        [ts(0, 3), 100, 10],      # 自动
        [ts(2, 26), 200, 20],     # 手动（分钟位 26）
        [ts(4, 2), 300, 30],      # 自动（Actions 排队推到 :02）
        [ts(6, 7), 400, 40],      # 自动
        [ts(8, 9), 500, 50],      # 自动（放宽后才收：原来 :09 被当手动）
        [ts(10, 10), 550, 55],    # 自动（正好上界 10）
        [ts(12, 11), 600, 60],    # 手动（11 超过上界）
    ]
    check("只留自动点（含 0 与 10 两个端点）", [s[0] for s in m.auto_snaps(snaps)],
          [ts(0, 0), ts(0, 3), ts(4, 2), ts(6, 7), ts(8, 9), ts(10, 10)])

    # 放宽窗口的初衷：整点全量轮次（分钟位 0，如 11-04 01:00:09）原来整轮被剔除
    onhour = [
        [ts(0, 0), 1000, 100],
        [ts(6, 1), 1300, 130],
        [ts(12, 1), 1600, 160],
        [ts(24, 0), 2200, 220],
    ]
    check("整点 :00 被认作自动采集", m.is_auto_ts(ts(0, 0)), True)
    check("整点 :00 留在自动点里", [s[0] for s in m.auto_snaps(onhour)],
          [ts(0, 0), ts(6, 1), ts(12, 1), ts(24, 0)])
    check("整点 :00 可作 24 小时增量的基准", m.delta_day(onhour)[2], ts(0, 0))

    print("\n== 出图门槛：23 小时下界（按生效日开关）==")
    _saved_from = m.CHART_MIN_SPAN_FROM
    try:
        def pair(h):
            return [[ts(0, 0), 1000, 100], [ts(h, 0), 2000, 200]]
        # 生效中（把生效日拨到过去）：不足 23 小时不上图
        m.CHART_MIN_SPAN_FROM = datetime(2020, 1, 1, tzinfo=m.CST)
        check("生效中 _chart_min_span = 23", m._chart_min_span(), 23)
        for h, want in ((22.9, None), (23, 1000), (23.5, 1000), (30, 1000), (31, None)):
            check("生效中 出图 跨度 %sh -> %s" % (h, "显示" if want else "不显示"),
                  m.delta_day(pair(h))[0], want)
        check("生效中 页面 跨度 22.9h 仍显示", m.delta_day(pair(22.9), strict=False)[0], 1000)
        check("生效中 出图 讨论数 22.9h 不显示", m.delta_discuss(pair(22.9))[0], None)
        check("生效中 页面 讨论数 22.9h 仍显示", m.delta_discuss(pair(22.9), strict=False)[0], 100)
        # 未生效（把生效日拨到未来）：出图先放开下界，昨天 1 点起有数据就上图
        m.CHART_MIN_SPAN_FROM = datetime(9999, 1, 1, tzinfo=m.CST)
        check("未生效 _chart_min_span = 0", m._chart_min_span(), 0)
        check("未生效 出图 跨度 22.9h 也上图", m.delta_day(pair(22.9))[0], 1000)
        check("未生效 出图 讨论数 22.9h 也算", m.delta_discuss(pair(22.9))[0], 100)
        check("未生效 页面 跨度 22.9h 仍显示", m.delta_day(pair(22.9), strict=False)[0], 1000)
    finally:
        m.CHART_MIN_SPAN_FROM = _saved_from

    print("\n== delta_day（24 小时增量）==")
    # 每 2 小时一条自动快照，覆盖 24 小时
    series = [[ts(h, 1), 1000 + h * 100, 100 + h] for h in range(0, 26, 2)]
    d1, span, base = m.delta_day(series)
    check("增量取基准到最新的差", d1, 2400)      # 24h 时 1000+2400
    check("跨度 24 小时", span, 24.0)
    check("基准是 24 小时前那条", base, ts(0, 1))

    # 手动点不该影响结果
    series2 = sorted(series + [[ts(11, 30), 99999, 9999]])
    d2, span2, _ = m.delta_day(series2)
    check("混入手动点后增量不变", d2, 2400)
    check("混入手动点后跨度不变", span2, 24.0)

    # 只有 18 小时历史：出图口径（strict=True）在门槛生效期不足 23 小时 → 作废；
    # 页面口径（strict=False）照实返回增量与真实跨度，由页面标注。
    short = [[ts(h, 1), 1000 + h * 100, 100 + h] for h in range(0, 20, 2)]
    m.CHART_MIN_SPAN_FROM = datetime(2020, 1, 1, tzinfo=m.CST)      # 拨到已生效
    check("生效期出图口径 18h 不足 23h 不算", m.delta_day(short), (None, 18.0, None))
    m.CHART_MIN_SPAN_FROM = _saved_from
    check("页面口径下 18h 照常显示",
          m.delta_day(short, strict=False), (1800, 18.0, ts(0, 1)))

    # 断档 50 小时：跨度超出 30 小时上界 → 作废，但**要带出真实跨度**
    gap = [[ts(0, 1, 1), 1000, 100], [ts(0, 1, 3), 2000, 200]]
    d3, span3, base3 = m.delta_day(gap)
    check("断档 48h 增量作废", d3, None)
    check("断档时仍带回真实跨度", span3, 48.0)
    check("断档时基准为 None", base3, None)

    print("\n== delta_discuss（讨论数增量）==")
    series3 = [[ts(h, 1), 1000 + h * 100, 100 + h * 10] for h in range(0, 26, 2)]
    du, dspan, _ = m.delta_discuss(series3)
    check("讨论数增量", du, 240)
    check("讨论数跨度", dspan, 24.0)

    # 基准那条讨论数是 null（网页兜底/抓取失败那一轮）→ 必须跳过它，
    # 取离「最新-24h」最近的一条**真带讨论数**的快照，并带回真实跨度。
    # 用页面口径验证「跳过」算法本身（出图口径还叠加了 23 小时门槛）
    broken = [list(s) for s in series3]
    broken[0][2] = None                     # 24 小时前那条没有讨论数
    du2, dspan2, base2 = m.delta_discuss(broken, strict=False)
    check("基准缺讨论数时跳过它", du2, 220)
    check("跳过后的真实跨度", dspan2, 22.0)
    check("跳过后基准是 2 小时那条", base2, ts(2, 1))
    m.CHART_MIN_SPAN_FROM = datetime(2020, 1, 1, tzinfo=m.CST)      # 拨到已生效
    check("生效期出图口径 22h 不足 23h 不算", m.delta_discuss(broken)[0], None)
    m.CHART_MIN_SPAN_FROM = _saved_from

    # 最新那条缺讨论数 → 也算不出
    broken2 = [list(s) for s in series3]
    broken2[-1][2] = None
    check("最新缺讨论数时不算", m.delta_discuss(broken2)[0], None)

    print("\n== 格式化 ==")
    check("fmt_wan 大数", m.fmt_wan(3123697085), "312,370万")
    check("fmt_wan 小数", m.fmt_wan(1234), "0.1万")
    check("fmt_wan 零", m.fmt_wan(0), "0万")
    check("fmt_period 负增量", m.fmt_period(-12000000), "-1,200万")
    check("fmt_period 小负增量", m.fmt_period(-1200), "-0.1万")
    check("fmt_period None", m.fmt_period(None), "—")
    check("fmt_yi 十亿级", m.fmt_yi(3123700000), "31.24亿")
    check("fmt_yi 亿内尾零去掉", m.fmt_yi(500000000), "5亿")
    check("fmt_yi 不足 1 亿退回万", m.fmt_yi(12000000), "1,200万")
    check("fmt_yi 零", m.fmt_yi(0), "0万")
    check("fmt_people 千级", m.fmt_people(5435), "+5,435")
    check("fmt_people 万级", m.fmt_people(12300), "+1.2万")
    check("fmt_people None", m.fmt_people(None), "—")

    print("\n== 快照压缩（MIN_GAP 内覆盖上一条）==")
    # 口径在 topic_math.append_snapshot（2026-11-14 统一）：同来源两条相隔
    # 10 分钟的快照，应该只留最新那条的值；不同来源不互顶 —— 本地手动轮
    # 绝不能覆盖云端基准点，否则 24 小时增量直接少一档。
    #
    # 这里必须把 CLOUD_RUN 钉住：它在 Actions 里由 GITHUB_ACTIONS 环境变量决定
    # （note_monitor.py），不钉的话同一份 fixture 在 CI 上会被当成云端轮次，
    # 来源标记对不上，4 条断言全反着来（2026-11-14 20:08 UTC 那轮就是这么红的）。
    saved_cloud = m.CLOUD_RUN
    m.CLOUD_RUN = False
    hist = {"p": [[ts(10, 1), 100, 10, 0]]}
    topics = [{"name": "x", "page_id": "p", "category": "t"}]
    orig = m.fetch_topic
    m.fetch_topic = lambda pid: (150, "x", 15)     # 假装抓到现在是 150
    try:
        rows = m.collect(topics, hist, ts(10, 20))  # 只隔 19 分钟 < 45 分钟
        check("19 分钟内同来源覆盖不追加", len(hist["p"]), 1)
        check("覆盖后值是最新的", hist["p"][0][1], 150)
        hist = {"p": [[ts(10, 1), 100, 10, 1]]}
        rows = m.collect(topics, hist, ts(10, 20))
        check("手动轮不顶掉云端点（追加）", len(hist["p"]), 2)
        check("云端基准点原样保留", hist["p"][0], [ts(10, 1), 100, 10, 1])
    finally:
        m.fetch_topic = orig
        m.CLOUD_RUN = saved_cloud

    # 云端轮次那一半单独断言（不经过 collect，免得再受环境变量影响）
    c1 = m.topic_math.append_snapshot([[ts(10, 1), 100, 10, 1]], ts(10, 20), 150, 15,
                                      m.MIN_GAP, True)
    check("云端同来源 19 分钟内覆盖", len(c1), 1)
    check("云端覆盖后值最新", c1[0][1], 150)
    c2 = m.topic_math.append_snapshot([[ts(10, 1), 100, 10, 0]], ts(10, 20), 150, 15,
                                      m.MIN_GAP, True)
    check("云端轮次不顶本机点", len(c2), 2)

    print("\n== import_links 批量导入的候选筛选 ==")
    sys.path.insert(0, HERE)
    import import_links as il

    # 一段脏文本：笔记分享（要跳过）+ 主题分享（要留下）+ 废话
    blob = (
        "97 白鹿发布了一篇笔记 https://www.xiaohongshu.com/explore/6ae57ee20000000018038dc7?xsec_token=AB\n"
        "主题「白鹿」 https://www.xiaohongshu.com/topic/normal/5be416d67fce36000196b8d6?xhsshare=CopyLink\n"
        "这是一句废话\n"
    )
    got = [pid for pid, _ in il.candidates(blob)]
    check("笔记链接被跳过、主题留下", got, ["5be416d67fce36000196b8d6"])
    check("废话不产出候选", il.candidates("随便聊聊今天天气"), [])
    # 同一个 ID 出现两次只算一条
    twice = ("https://www.xiaohongshu.com/topic/normal/5be416d67fce36000196b8d6\n"
             "https://www.xiaohongshu.com/page/topics/5be416d67fce36000196b8d6\n")
    check("同一 ID 两种链接只算一条", len(il.candidates(twice)), 1)
    check("dsp平台缺失名单不含note平台已有的",
          "陈都灵" in il.coverage(["陈都灵", "白鹿"],
                                  [{"name": "陈都灵", "page_id": "x"}]), False)

    print("\n== resolve_names 的 cookie 解析与 ID 抽取 ==")
    import resolve_names as rn

    curl = ("curl 'https://www.xiaohongshu.com/web_api/sns/v1/topic/search?keyword=x' \\\n"
            "  -H 'accept: application/json' \\\n"
            "  -H 'cookie: a1=19ab; web_session=040069b1c2' \\\n"
            "  -H 'user-agent: Mozilla/5.0'")
    check("cURL 里抠出 cookie", rn.parse_cookie(curl), "a1=19ab; web_session=040069b1c2")
    check("Cookie 行抠出 cookie", rn.parse_cookie("Cookie: a1=19ab; web_session=x"),
          "a1=19ab; web_session=x")
    check("不是 cookie 就返回空", rn.parse_cookie("随便一句话"), "")

    hit = ('{"items":[{"id":"5be416d67fce36000196b8d6","name":"陈都灵"},'
           '{"id":"6ae57ee20000000018038dc7","name":"陈都灵同款"}]}')
    check("结构化 id 能取到", "5be416d67fce36000196b8d6" in rn.ids_near(hit, "陈都灵"), True)
    check("笔记 URL 里的 id 被剔除",
          rn.ids_near('<a href="/explore/6ae57ee20000000018038dc7">陈都灵</a>', "陈都灵"), [])

    # 创作平台联想返回的 link 才是主题页 ID（与主题 ID 不同）
    check("从 deeplink 里取主题页 ID",
          rn.page_id_of("xhsdiscover://topic/v2/5c6642c0fe7d3d0001bfb4fe"),
          "5c6642c0fe7d3d0001bfb4fe")
    check("不是主题 deeplink 就返回 None",
          rn.page_id_of("xhsdiscover://rn/sns-discover/topic/normal?id=abc"), None)
    check("主题 ID 不会被当成主题页 ID",
          rn.page_id_of("xhsdiscover://topic/v2/5c6642c0000000000e014629"),
          "5c6642c0000000000e014629")

    print("\n== note_signed 的 cookie 解析 ==")
    import note_signed as xs

    d, hdr = xs.parse_cookie("a1=19ab; web_session=040069; gid=g1")
    check("解析成字典", d.get("web_session"), "040069")
    check("重组header顺序稳定", hdr, "a1=19ab; web_session=040069; gid=g1")
    check("-b 形式也能吃", xs.parse_cookie("-b 'a1=19ab; web_session=x'")[0].get("a1"), "19ab")

    print()
    if FAIL:
        print("!! %d 条不通过：%s" % (len(FAIL), "、".join(FAIL)))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
