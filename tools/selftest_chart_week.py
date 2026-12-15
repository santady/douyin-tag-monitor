#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""周报帖两层图自检（离线、合成快照，不联网）。

2026-11-11 用户定：第一层首周 11-08~11-14 固定；第二层固定当前周
（11-15~11-21，满 7 天后换下一周），两层同一张 PNG。

这里盯住三件最容易静默出错的事：
  1. 日期块按真实年份 / 天推进，跨年不把 12-28 解析成未来日期
  2. 新周还没有配齐两小时档时，第二层继续显示上一周（周一 0 点图不缺层）
  3. 两层渲染能真正出图，异常必须导致自检失败
"""
import datetime as dt
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import chart_week as cw                       # noqa: E402
from monitor import CST                       # noqa: E402

PASS = []
FAIL = []


def T(name, ok, extra=""):
    print(("  OK  " if ok else "  FAIL") + "  " + name + ("  " + extra if extra else ""))
    (PASS if ok else FAIL).append(name)


def snaps_between(start, end):
    """从 start 00:01 到 end（含）每 2 小时一条合成快照。"""
    t = dt.datetime.combine(start, dt.time(0, 1), tzinfo=CST)
    out, i = [], 0
    while t <= end:
        out.append([int(t.timestamp()), 10_000_000 + i * 5_000_000, 0, 1])
        t += dt.timedelta(hours=2)
        i += 1
    return out


def run_gather(snaps, **kwargs):
    orig_topic = cw.ch._load_json
    orig_hist = cw.dy.load_history
    cw.ch._load_json = lambda path: [{"name": "测试主题", "ch_id": "test",
                                      "category": "测试"}]
    cw.dy.load_history = lambda: {"test": snaps}
    try:
        return cw.gather("测试主题", **kwargs)
    finally:
        cw.ch._load_json = orig_topic
        cw.dy.load_history = orig_hist


def run_layers(snaps, now, first_day=cw.RECORD_FIRST_DAY):
    orig_topic = cw.ch._load_json
    orig_hist = cw.dy.load_history
    cw.ch._load_json = lambda path: [{"name": "测试主题", "ch_id": "test",
                                      "category": "测试"}]
    cw.dy.load_history = lambda: {"test": snaps}
    try:
        with tempfile.TemporaryDirectory() as td:
            return cw.build_week_layers("测试主题", first_day=first_day, now=now,
                                        archive_path=os.path.join(td, "week_archive.json"))
    finally:
        cw.ch._load_json = orig_topic
        cw.dy.load_history = orig_hist


def main():
    # 0. 太阳雨周图数字单位：单元格去「万」和千分位逗号，图头统一写「单位：万」
    T("周图数字去掉加号：正数", cw._fmt_week(12_000_000) == "1200", cw._fmt_week(12_000_000))
    T("周图数字保留负号：负数", cw._fmt_week(-12_000_000) == "-1200", cw._fmt_week(-12_000_000))
    T("周图数字去掉加号：零", cw._fmt_week(0) == "0", cw._fmt_week(0))
    T("周图数字去万：None", cw._fmt_week(None) == "—")
    _src = open(os.path.join(ROOT, "chart_week.py"), encoding="utf-8").read()
    T("图头标了「单位：万」", _src.count("单位：万") >= 2)
    T("逐格不再写万（fmt_period 只在单位函数里）", _src.count("dy.fmt_period(") == 1)
    T("多层图不再画「周报帖周图」",
      'd.text((RIGHT, 205), "周报帖周图"' not in _src)
    T("多层图只保留顶部总时间范围",
      'tr = "%s - %s" % (dy.ts_label(min(starts))' in _src)
    T("太阳雨门槛：偶数整点放行", cw.even_hour_gate(
        dt.datetime(2026, 11, 13, 16, 1, tzinfo=CST)))
    T("太阳雨门槛：奇数整点拦住", not cw.even_hour_gate(
        dt.datetime(2026, 11, 13, 15, 1, tzinfo=CST)))
    T("太阳雨门槛：UTC 时间也按北京时间判", not cw.even_hour_gate(
        dt.datetime(2026, 11, 13, 7, 1, tzinfo=dt.timezone.utc)))

    # 1. 跨年：12-28 起 7 天，真实日期应落到 2026，而不是 2027
    cross = snaps_between(dt.date(2026, 12, 28),
                          dt.datetime(2027, 1, 3, 22, 1, tzinfo=CST))
    grid, meta = run_gather(cross, days=7, from_date=dt.date(2026, 12, 28))
    T("from_date 跨年标签", meta["days"] == ["12-28", "12-29", "12-30", "12-31",
                                             "01-01", "01-02", "01-03"],
      "、".join(meta["days"]))
    T("跨年 cur_day / prev_day", meta["cur_day"] == "01-03" and meta["prev_day"] == "01-02",
      "%s / %s" % (meta["cur_day"], meta["prev_day"]))
    layers = run_layers(cross, dt.date(2027, 1, 3), first_day="12-28")
    T("跨年首周仍是一层", len(layers) == 1 and layers[0]["meta"]["days"][0] == "12-28",
      str([l["meta"]["days"][0] for l in layers]))

    base_end = dt.datetime(2026, 11, 21, 22, 1, tzinfo=CST)
    base = snaps_between(dt.date(2026, 11, 8), base_end)

    # 2. 11-11：只有第一层
    layers = run_layers(base, dt.date(2026, 11, 11))
    T("11-11 只有第一层", len(layers) == 1
      and layers[0]["meta"]["days"] == ["11-08"] + ["11-%02d" % d for d in range(9, 15)])

    # 3. 11-15 00:01：第二周还没有完整的 2 小时档 → 仍只有第一层
    early = snaps_between(dt.date(2026, 11, 8),
                          dt.datetime(2026, 11, 15, 0, 1, tzinfo=CST))
    layers = run_layers(early, dt.date(2026, 11, 15))
    T("11-15 00:01 不出现空白的第二层", len(layers) == 1)

    # 4. 11-15 02:01：出现第二层 11-15~11-21
    at15 = snaps_between(dt.date(2026, 11, 8),
                         dt.datetime(2026, 11, 15, 2, 1, tzinfo=CST))
    layers = run_layers(at15, dt.date(2026, 11, 15))
    T("11-15 02:01 出现第二层", len(layers) == 2
      and layers[1]["meta"]["days"][0] == "11-15"
      and layers[1]["meta"]["days"][-1] == "11-21",
      str([l["meta"]["days"] for l in layers]))

    # 5. 11-21：两层完整，第二层 11-15~11-21
    layers = run_layers(base, dt.date(2026, 11, 21))
    T("11-21 两层完整", len(layers) == 2
      and layers[0]["meta"]["days"][-1] == "11-14"
      and layers[1]["meta"]["days"] == ["11-15"] + ["11-%02d" % d for d in range(16, 22)])
    T("当前层是第二层", layers[-1]["meta"]["cur_day"] == "11-21")

    # 6. 11-22 00:01：新周还没有完整档 → 第二层保留上一周 11-15~11-21
    layers = run_layers(base, dt.date(2026, 11, 22))
    T("11-22 00:01 第二层保留上一周", len(layers) == 2
      and layers[1]["meta"]["days"][0] == "11-15"
      and layers[1]["meta"]["days"][-1] == "11-21",
      str([l["meta"]["days"] for l in layers]))

    # 7. 11-22 02:01：新周有完整档 → 第 3 周叠在第 2 周上方（第 2 周保留）
    at22 = snaps_between(dt.date(2026, 11, 8),
                         dt.datetime(2026, 11, 22, 2, 1, tzinfo=CST))
    layers = run_layers(at22, dt.date(2026, 11, 22))
    T("11-22 02:01 叠出第 3 周", len(layers) == 3
      and layers[1]["meta"]["days"][0] == "11-15"
      and layers[1]["meta"]["days"][-1] == "11-21"
      and layers[2]["meta"]["days"][0] == "11-22"
      and layers[2]["meta"]["days"][-1] == "11-28",
      str([l["meta"]["days"] for l in layers]))
    T("第 3 周标题跟周次", "第 3 周" in layers[2]["label"], layers[2]["label"])

    # 8. 多层渲染烟测：依赖缺失或渲染异常均失败，不能以 SKIP 掩盖。
    from chart_fonts import pick_font_factory
    from PIL import Image
    F = pick_font_factory()
    layers = run_layers(base, dt.date(2026, 11, 21))
    with tempfile.TemporaryDirectory() as td:
        path = cw.render_week_stack(list(reversed(layers)), td, F)
        T("多层渲染出图", os.path.isfile(path) and os.path.getsize(path) > 10000,
          "%d KB" % (os.path.getsize(path) // 1024))
        im = Image.open(path)
        width = im.size[0]
        im.close()
        T("多层图宽度收缩到 1000", width == 1000, "%dpx" % width)

    print()
    if FAIL:
        print("周报帖两层图自检失败 %d 项：%s" % (len(FAIL), ", ".join(FAIL)))
        return 1
    print("周报帖两层图自检通过（%d 项）" % len(PASS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
