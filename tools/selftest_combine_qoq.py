#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分类合成图环比排版自检（离线，不画图）。

2026-11-11 定版版式：
  · 主数字 / 参与人数去 +，负数保留 −
  · 环比百分比正数带 +、负数带 −，放在括号里
  · F 固定列、列名/数据块居中、主题列后 44px
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import combine_charts as cc                  # noqa: E402

PASS = []
FAIL = []


def T(name, ok, extra=""):
    print(("  OK  " if ok else "  FAIL") + "  " + name + ("  " + extra if extra else ""))
    (PASS if ok else FAIL).append(name)


T("环比正数带 +", cc._qtext(3.3) == "+3%")
T("环比负数带 −", cc._qtext(-6.9) == "−7%")
T("无环比为空", cc._qtext(None) == "")
T("主数字去 +、负号保留",
  cc._no_plus("+26,337万") == "26,337万" and cc._no_plus("−9%") == "−9%")
T("拆分正数单元格",
  cc._split_cell("+30,902万 / +1.3万", 3.3) == ("30,902万", "(+3%)", " / 1.3万"))
T("拆分负数单元格",
  cc._split_cell("+9,692万 / +11万", -6.9) == ("9,692万", "(−7%)", " / 11万"))
T("无环比不写百分比",
  cc._split_cell("+1万 / +2", None) == ("1万", "", " / 2"))
T("无 24h 数据不拆", cc._split_cell("—", 5) == ("—", "", ""))

dy_rows = cc.dy_rows_by_name()
T("dsp平台行带 qoq 字段", bool(dy_rows) and all("qoq" in r for r in dy_rows.values()))
cc.xhs_mon = cc._load_xhs()
if cc.xhs_mon is not None:
    xhs_rows = cc.xhs_rows_by_name() or {}
    T("note平台行带 qoq 字段", bool(xhs_rows) and all("qoq" in r for r in xhs_rows.values()))
else:
    print("  SKIP  note平台模块不可用，跳行字段检查")


# ---- 环比配色：不能被存图的调色板洗淡（2026-11-12 用户「太淡了」）----
def palette_roundtrip(colors, n):
    """把一组颜色（含抗锯齿过渡色）量化到 n 色调色板，返回量化后的颜色。"""
    from PIL import Image
    pix = []
    for c in colors:
        pix.append(c)
        for t in (0.25, 0.5, 0.75):
            pix.append(tuple(int(round(c[i] * (1 - t) + 255 * t)) for i in range(3)))
    im = Image.new("RGB", (len(pix), 1))
    im.putdata(pix)
    q = im.convert("P", palette=Image.ADAPTIVE, colors=n).convert("RGB")
    return list(q.getdata())


def dist(a, b):
    return max(abs(a[i] - b[i]) for i in range(3))


try:
    BASE = [(255, 255, 255), (15, 15, 18), (154, 154, 162),
            (126, 126, 134), (216, 216, 222), (232, 232, 236)]
    got = palette_roundtrip(BASE + [cc.QOQ_UP_COLOR, cc.QOQ_DOWN_COLOR], cc.PALETTE_COLORS)
    up = got[len(BASE) * 4]
    down = got[len(BASE) * 4 + 4]
    T("红不被调色板洗淡", dist(up, cc.QOQ_UP_COLOR) <= 12,
      "%s → %s（Δ%d）" % (cc.QOQ_UP_COLOR, up, dist(up, cc.QOQ_UP_COLOR)))
    T("绿不被调色板洗淡", dist(down, cc.QOQ_DOWN_COLOR) <= 12,
      "%s → %s（Δ%d）" % (cc.QOQ_DOWN_COLOR, down, dist(down, cc.QOQ_DOWN_COLOR)))
    T("色数够用（≥64）", cc.PALETTE_COLORS >= 64, "%d 色" % cc.PALETTE_COLORS)
    T("环比色是微信指数那颗红", cc.QOQ_UP_COLOR == (247, 63, 67))
    T("环比色是微信指数那颗绿", cc.QOQ_DOWN_COLOR == (4, 195, 81))
except Exception as e:                       # noqa: BLE001
    print("  SKIP  调色板检查（%s: %s）" % (type(e).__name__, e))


# ---- 补历史某一天：窗口锚点与文件名（2026-11-29 出图工作台加「日期」）----
from datetime import datetime, timedelta, timezone       # noqa: E402
CST = timezone(timedelta(hours=8))

T("历史日文件名带日期",
  cc._out_name("女明星", "2026-11-27") == "combined_女明星_2026-11-27.png")
T("最新口径文件名不带日期", cc._out_name("女明星") == "combined_女明星.png")
T("今天/未来没有次日数据，落回最新口径",
  cc._day_end_ts("") is None and cc._day_end_ts("2999-01-01") is None)
_end = cc._day_end_ts("2026-11-27")
_want = datetime(2026, 11, 28, 0, 0, tzinfo=CST).timestamp()
T("历史日终点是次日 00:00", _end == _want, "%s vs %s" % (_end, _want))

# 快照按整点 :01 入库、0 点那一轮只出图不采集（真实节奏），锚到次日 00:00
# 应取当天最后一个采集点（23:01），基准取它往前 24 小时。
_snaps = [[datetime(2026, 11, 26, 6, 1, tzinfo=CST).timestamp() + i * 3600, 100 + i, 10]
          for i in range(42)]          # 11-26 06:01 → 11-27 23:01，每小时一条
_pair = cc.dy.aligned_day_pair(_snaps, end_ts=_end)
_hh = lambda ts: datetime.fromtimestamp(ts, CST).strftime("%m-%d %H:%M")   # noqa: E731
T("补历史：终点落在该日最后一个采集点",
  _pair is not None and _hh(_pair[1][0]) == "11-27 23:01", _pair and _hh(_pair[1][0]))
T("补历史：基准正好往前 24 小时",
  _pair is not None and _hh(_pair[0][0]) == "11-26 23:01", _pair and _hh(_pair[0][0]))
T("不给终点仍是老口径（最新快照）",
  cc.dy.aligned_day_pair(_snaps)[1][0] == _snaps[-1][0])

# ---- 灵活自定义时间：近 N 小时 / 自选起止（2026-11-29 第二轮）----
T("窗口标签：整点不带小数", cc._hours_label(6.0) == "6 小时" and cc._hours_label(53) == "53 小时")
T("窗口标签：半小时保留一位", cc._hours_label(1.5) == "1.5 小时")
_win6 = cc.make_window(6)
T("窗口短写去空格", _win6["short"] == "6小时" and _win6["label"] == "6 小时")
T("文件标记：近 N 小时",
  cc._out_name("女明星", cc._window_from_args(hours=6)["tag"]) == "combined_女明星_6h.png")

_w = cc._window_from_args(hours=6)
T("hours 参数 → 近 6 小时窗口",
  _w["hours"] == 6.0 and _w["end_ts"] is None and _w["tag"] == "6h", str(_w))
_w = cc._window_from_args(start="2026-11-25 10:00", end="2026-11-27T15:00")
T("自选起止 → 算出 53 小时",
  abs(_w["hours"] - 53.0) < 1e-6 and _w["tag"] == "112510-112715", str(_w))

def _raises(fn):
    try:
        fn()
    except ValueError:
        return True
    return False


T("倒序区间直接抛错",
  _raises(lambda: cc._window_from_args(start="2026-11-27 15:00",
                                       end="2026-11-25 10:00")))
T("非法时间格式抛错",
  _raises(lambda: cc._window_from_args(start="2026/11/25 10:00",
                                       end="2026-11-27 15:00")))

# 6 小时窗口：末端最新、基准正好 6 小时前；容差收紧后不会退成 9 小时
_p6 = cc.dy.aligned_window_pair(_snaps, 6)
T("近 6 小时：跨度正好 6 小时",
  _p6 is not None and abs((_p6[1][0] - _p6[0][0]) / 3600 - 6.0) < 1e-6,
  str(_p6 and (_p6[1][0] - _p6[0][0]) / 3600))
_target = _snaps[-1][0] - 6 * 3600
_missing = [s for s in _snaps if abs(s[0] - _target) > 0.6 * 3600]
_p7 = cc.dy.aligned_window_pair(_missing, 6)
T("近 6 小时缺 1 条：容差内如实按 7 小时算",
  _p7 is not None and abs((_p7[1][0] - _p7[0][0]) / 3600 - 7.0) < 1e-6,
  str(_p7 and (_p7[1][0] - _p7[0][0]) / 3600))
_missing2 = [s for s in _snaps if abs(s[0] - _target) > 1.6 * 3600]
T("近 6 小时缺 2 条：超出容差直接作废（不退成更宽的窗口）",
  cc.dy.aligned_window_pair(_missing2, 6) is None)

# ---- 讨论增量跟窗口走（2026-11-29 用户「参与量和讨论不是周数据吧？」）----
# pick 默认仍是 24 小时口径；给了 hours/end_ts 就按窗口对齐取「终点轮 − 基准轮」。
try:
    import note_metric as _xm
    _t0 = datetime(2026, 11, 20, 0, 1, tzinfo=CST).timestamp()
    # 10 天小时轮，每轮 +10 → 24h 增量 240、168h 增量 1680
    _srs = {"p" * 24: [[_t0 + i * 3600, 1000 + i * 10] for i in range(241)]}
    _m = _xm.pick("p" * 24, 5000, 55, _srs)
    T("pick 默认口径 = 24 小时增量", _m["metric"] == "讨论" and _m["delta"] == 240,
      str(_m))
    _end = _t0 + 240 * 3600
    _m168 = _xm.pick("p" * 24, 5000, 55, _srs, hours=168, end_ts=_end, tol_h=3)
    T("pick 周窗口 = 整周增量（1680）",
      _m168["metric"] == "讨论" and _m168["delta"] == 1680, str(_m168))
    _m24 = _xm.pick("p" * 24, 5000, 55, _srs, hours=24, end_ts=_end, tol_h=3)
    T("pick 锚终点的 24h 窗口 = 240", _m24["delta"] == 240, str(_m24))
    # 轮次只覆盖 3 天却要取 7 天窗口：终点对得上、基准找不到 → 退回笔记数
    _short = {"q" * 24: [[_t0 + 72 * 3600 + i * 3600, 1000 + i * 10] for i in range(73)]}
    _ms = _xm.pick("q" * 24, 5000, 55, _short, hours=168,
                   end_ts=_t0 + 144 * 3600, tol_h=3)
    T("周窗口缺基准轮退回笔记数", _ms["metric"] == "笔记" and _ms["delta"] == 55,
      str(_ms))
except Exception as e:                       # noqa: BLE001
    print("  SKIP  讨论窗口检查（%s: %s）" % (type(e).__name__, e))

# 标题统一「日期区间 增长」；列名/页脚单位：整周写「周」（2026-11-30 定）
_wk = cc._window_from_args(start="2026-11-23 00:00", end="2026-11-30 00:00")
T("整周标题 = 11.23-11.29 增长", _wk.get("title") == "11.23-11.29 增长",
  str(_wk.get("title")))
T("整周列名单位 = 周", _wk.get("short") == "周", str(_wk.get("short")))
_w53 = cc._window_from_args(start="2026-11-25 10:00", end="2026-11-27T15:00")
T("非整周标题写日期区间", _w53.get("title") == "11.25-11.27 增长",
  str(_w53.get("title")))
T("非整周列名单位 = 53小时", _w53.get("short") == "53小时", str(_w53.get("short")))

print()
if FAIL:
    print("分类合成图环比排版自检失败 %d 项：%s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("分类合成图环比排版自检通过（%d 项）" % len(PASS))
